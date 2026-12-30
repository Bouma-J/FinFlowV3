"""Classe les fichiers existants sans supprimer les originaux ni recréer les pièces GED."""
import hashlib
from collections import defaultdict
from contextlib import nullcontext
from pathlib import PurePosixPath

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import models, transaction
from django.db.models import Q

from apps.audit.events import log_workflow_event
from apps.collections.models import CollectionAction
from apps.common.attachment_storage import AttachmentStorage, file_reference, save_to_destination, split_reference
from apps.common.tenancy import tenant_context
from apps.contracts.models import GeneratedContract
from apps.credits.governance import digest_evidence, setup_evidence
from apps.credits.models import (
    CreditApplication, CreditDocument, ExternalBankAccount, FieldVisit, FieldVisitPhoto,
    FinancialDocument, StockPhoto,
)
from apps.credits.storage_paths import credit_storage_root, preview_credit_storage_paths
from apps.credits.setup_authorization import ELIGIBLE_STATUSES, review_evidence_changed
from apps.documents.credit_storage import CREDIT_DOCUMENT_TARGETS
from apps.documents.ged_bridge import credit_document_origin_key
from apps.documents.models import Document
from apps.guarantees.models import GuaranteeFormalizationRequest, GuaranteeReleaseRequest
from apps.tenants.models import Tenant


# Uniquement les pièces dont la relation détermine un dossier de crédit unique.
RELATED_FILES = (
    (StockPhoto, "application"),
    (ExternalBankAccount, "application"),
    (CreditDocument, "application"),
    (FinancialDocument, "analysis__application"),
    (FieldVisit, "application"),
    (FieldVisitPhoto, "visit__application"),
    (GeneratedContract, "application"),
    (CollectionAction, "case__loan__application"),
    (GuaranteeReleaseRequest, "application"),
    (GuaranteeFormalizationRequest, "application"),
)


def locked(queryset, apply):
    return queryset.select_for_update(of=("self",)) if apply else queryset


def related_records(application, apply):
    yield application
    for model, relation in RELATED_FILES:
        rows = model.all_tenants.filter(tenant_id=application.tenant_id, **{relation: application})
        yield from locked(rows.select_related(relation).order_by("pk"), apply)


def credit_documents(application, apply):
    # Inclut les versions conservées après retrait, et les pièces GED créées
    # directement sur un prêt, une dation ou une autre entité liée au dossier.
    targets = Q()
    for label, (relation, _) in CREDIT_DOCUMENT_TARGETS.items():
        app_label, model_name = label.split(".")
        target = Q(content_type__app_label=app_label, content_type__model=model_name)
        if relation:
            related = apps.get_model(label).all_tenants.filter(
                tenant_id=application.tenant_id, **{relation: application},
            )
            target &= Q(object_id__in=related.values("pk"))
        else:
            target &= Q(object_id=application.pk)
        targets |= target
    rows = Document.including_deleted.filter(targets, tenant_id=application.tenant_id).exclude(file="")
    return locked(rows.select_related("content_type", "category").order_by("pk"), apply)


def fingerprint(storage, key):
    digest = hashlib.sha256()
    size = 0
    with storage.open(key, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def canonical_key(field, row, old):
    destination, key = split_reference(old)
    source = PurePosixPath(key)
    # Les clés enregistrées par storage.save sont toujours en notation POSIX,
    # y compris lorsque Django prépare le nom sous Windows.
    target = field.generate_filename(row, source.name).replace("\\", "/")
    # storage.save peut avoir suffixé ou tronqué le nom après upload.
    # Un fichier déjà dans sa rubrique conserve son nom effectif.
    if source.parent == PurePosixPath(target).parent:
        return old
    reference = file_reference(destination, target)
    path = PurePosixPath(reference)
    excess = len(reference) - field.max_length
    if excess > 0 and len(path.stem) > excess:
        return str(path.with_name(path.stem[:-excess] + path.suffix))
    return reference


def file_plan(application, apply):
    mirrors = {}
    shared_keys = defaultdict(set)
    for row in related_records(application, apply):
        for field in row._meta.fields:
            if not isinstance(field, models.FileField):
                continue
            old = getattr(row, field.name).name
            if not old:
                continue
            target = canonical_key(field, row, old)
            # Un contrat et un enregistrement GED autonome peuvent être retirés
            # séparément. La GED obtient sa propre copie (et son propre lien).
            if not isinstance(row, GeneratedContract):
                shared_keys[old].add(target)
            if isinstance(row, CreditDocument):
                mirrors[credit_document_origin_key(row)] = (old, target)
            yield row, field, old, target

    field = Document._meta.get_field("file")
    for doc in credit_documents(application, apply):
        old = doc.file.name
        mirror = mirrors.get(doc.origin_key)
        if mirror:
            if mirror[0] != old:
                raise CommandError(f"Pièce GED {doc.pk} : le fichier diffère de celui de la pièce crédit liée.")
            target = mirror[1]
        elif len(shared_keys[old]) == 1:
            # Rattachement historique à un original métier déjà partagé.
            target = next(iter(shared_keys[old]))
        else:
            target = canonical_key(field, doc, old)
        yield doc, field, old, target


def resolve_names(plan):
    # Réserver d'abord les objets déjà référencés à destination. Des pièces
    # indépendantes ayant porté le même nom restent distinctes, même si leurs
    # octets sont identiques. Un miroir de la même source suit son original.
    plan = list(plan)
    owners = {target: old for _, _, old, target in plan if old == target}
    resolved = {}
    for row, field, old, desired in plan:
        key = (old, desired)
        if key not in resolved:
            target = desired
            if target in owners and owners[target] != old:
                path = PurePosixPath(desired)
                filename = f"migre-{row.pk.hex}-{field.name}{path.suffix}"
                target = str(path.with_name(filename))
                if target in owners and owners[target] != old:
                    raise CommandError(f"Conflit entre les pièces référencées sous {target}.")
            resolved[key] = target
            owners[target] = old
        yield row, field, old, resolved[key]


def verify_copy(field, old, target, source_digest, apply):
    storage = field.storage
    if target == old:
        return source_digest
    if not storage.exists(target):
        if not apply:
            return source_digest
        with storage.open(old, "rb") as stream:
            if isinstance(storage, AttachmentStorage):
                destination, key = split_reference(target)
                name = save_to_destination(destination, key, stream, field.max_length)
            else:
                name = storage.save(target, stream, max_length=field.max_length)
        if name != target:
            raise CommandError(f"Nom attribué différent de la destination prévue : {name}.")
    return fingerprint(storage, target)


def preserve_setup_evidence(application, changes):
    review = application.setup_review or {}
    if review.get("status") != "VALIDATED" or not review.get("evidence_fingerprint"):
        return
    sections = {CreditDocument: "credit_documents", FinancialDocument: "analysis_documents",
                GeneratedContract: "contracts"}
    old_paths = {(sections[type(row)], str(row.pk), field.name, target): old
                 for row, field, old, target in changes if type(row) in sections}
    if not old_paths:
        return
    with tenant_context(application.tenant_id):
        evidence = setup_evidence(application)
    current_digest = digest_evidence(evidence)
    # Reconstituer la preuve antérieure sur la même lecture : seuls les liens
    # dont la copie a été vérifiée octet pour octet peuvent être neutralisés.
    for section in sections.values():
        for entry in evidence[section]:
            for field in ("file", "signed_file"):
                old = old_paths.get((section, entry["id"], field, entry.get(field)))
                if old is not None:
                    entry[field] = old
    old_digest = digest_evidence(evidence)
    if old_digest == current_digest or review["evidence_fingerprint"] != old_digest:
        return
    updates = {"setup_review": {**review, "evidence_fingerprint": current_digest}}
    visa = application.setup_authorization or {}
    if (visa.get("status") == "AUTHORIZED" and visa.get("reviewed_at") == review.get("reviewed_at")
            and visa.get("evidence_fingerprint") == old_digest):
        updates["setup_authorization"] = {**visa, "evidence_fingerprint": current_digest}
    CreditApplication.all_tenants.filter(pk=application.pk).update(**updates)
    application.setup_review = updates["setup_review"]
    log_workflow_event(application, "RECLASSEMENT_PIECES",
                       f"Reclassement vérifié à contenu identique. Empreinte {old_digest} → {current_digest}.")


@transaction.atomic
def migrate_application(app_id, apply, report):
    application = locked(CreditApplication.all_tenants.select_related("tenant"), apply).get(pk=app_id)
    prefix = credit_storage_root(application) + "/"
    # Un seul lot par dossier. En cas d'échec, les chemins en base restent
    # cohérents. Les copies vérifiables peuvent être reprises lors du rejeu.
    changes = []
    fingerprints = {}
    destinations = {}
    checked = 0
    for row, field, old, target in resolve_names(file_plan(application, apply)):
        checked += 1
        _, object_key = split_reference(target)
        if not object_key.startswith(prefix) or len(target) > field.max_length:
            raise CommandError(f"Destination invalide pour {row._meta.label} {row.pk}, champ {field.name}.")
        storage = field.storage
        if old not in fingerprints:
            fingerprints[old] = fingerprint(storage, old)
        source_digest = fingerprints[old]
        if isinstance(row, Document):
            if row.sha256 and row.sha256.lower() != source_digest[0]:
                raise CommandError(f"Empreinte GED incorrecte pour le document {row.pk}.")
            if row.size_bytes and row.size_bytes != source_digest[1]:
                raise CommandError(f"Taille GED incorrecte pour le document {row.pk}.")

        if target not in destinations:
            destinations[target] = verify_copy(field, old, target, source_digest, apply)
        if destinations[target] != source_digest:
            raise CommandError(f"Le contenu de la destination diffère de la source : {target}.")
        if old != target:
            changes.append((row, field, old, target))
            report(old, target)

    if apply:
        for row, field, old, target in changes:
            manager = Document.including_deleted if isinstance(row, Document) else type(row).all_tenants
            # Mise à jour technique : préserver versions, auteurs, gels, quotas
            # et dates de vérification sans déclencher un remplacement de pièce.
            updated = manager.filter(pk=row.pk, **{field.name: old}).update(**{field.name: target})
            if updated != 1:
                raise CommandError(f"Modification concurrente sur {row._meta.label} {row.pk}.")
        preserve_setup_evidence(application, changes)
    with tenant_context(application.tenant_id):
        pending_review = application.status in ELIGIBLE_STATUSES and review_evidence_changed(application)
    return checked, len(changes), application.reference if pending_review else None


class Command(BaseCommand):
    help = "Vérifie et reclasse les fichiers crédit et GED par filiale, référence du dossier et rubrique."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", metavar="CODE", help="Limiter le traitement à une filiale.")
        parser.add_argument("--apply", action="store_true", help="Copier les fichiers puis actualiser leurs liens.")

    def handle(self, *args, **options):
        apply = options["apply"]
        queryset = CreditApplication.all_tenants.all()
        if options["tenant"]:
            try:
                tenant = Tenant.objects.get(code=options["tenant"])
            except Tenant.DoesNotExist as exc:
                raise CommandError(f"Filiale inconnue : {options['tenant']}.") from exc
            queryset = queryset.filter(tenant=tenant)

        def report(old, target):
            if options["verbosity"] >= 2:
                self.stdout.write(f"{old} -> {target}")

        total = changed = errors = 0
        for app_id in queryset.order_by("pk").values_list("pk", flat=True).iterator():
            try:
                with nullcontext() if apply else preview_credit_storage_paths():
                    checked, moves, pending_review = migrate_application(app_id, apply, report)
            except Exception as exc:
                # Le stockage peut être local ou distant (erreurs spécifiques au fournisseur).
                self.stderr.write(f"Dossier {app_id} : {exc}")
                errors += 1
                continue
            total += checked
            changed += moves
            if pending_review is not None:
                self.stdout.write(f"Contrôle final à renouveler : {pending_review} ({app_id}). "
                                  "Les preuves diffèrent de celles du dernier contrôle validé.")
        mode = "Application" if apply else "Simulation"
        self.stdout.write(f"{mode} : {total} lien(s) vérifié(s) dans les dossiers traités, "
                          f"{changed} lien(s) {'reclassé(s)' if apply else 'à reclasser'}.")
        if errors:
            raise CommandError(f"{errors} dossier(s) en erreur. Leurs liens n’ont pas été modifiés.")
