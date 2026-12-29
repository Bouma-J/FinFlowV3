from django.core.management.base import BaseCommand, CommandError
from django.contrib.contenttypes.models import ContentType
from django.db.models import Exists, OuterRef
from rest_framework.exceptions import ValidationError

from apps.common.tenancy import tenant_context
from apps.credits.models import CreditApplication, CreditDocument
from apps.documents.ged_bridge import mirror_credit_document_to_ged
from apps.documents.models import Document
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Rapproche les anciennes pièces dossier et GED en conservant leur historique."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", metavar="CODE", help="Limiter le contrôle à une filiale.")
        parser.add_argument("--apply", action="store_true", help="Réindexer effectivement les pièces candidates.")

    def handle(self, *args, **options):
        errors = 0
        current = Document.all_tenants.filter(
            content_type=ContentType.objects.get_for_model(CreditApplication),
            tenant_id=OuterRef("tenant_id"), object_id=OuterRef("application_id"),
            file=OuterRef("file"), origin_key__startswith="credits.CreditDocument:",
        )
        documents = CreditDocument.all_tenants.exclude(file="").filter(~Exists(current))
        if options.get("tenant"):
            try:
                tenant = Tenant.objects.get(code=options["tenant"])
            except Tenant.DoesNotExist as exc:
                raise CommandError(f"Filiale inconnue : {options['tenant']}.") from exc
            documents = documents.filter(tenant=tenant)
        if not options["apply"]:
            self.stdout.write(f"Pièces à comparer avec le stockage : {documents.count()}. "
                              "Utilisez reconcile_credit_documents --apply pour effectuer le rapprochement.")
            return
        for doc in documents.order_by("pk").iterator():
            try:
                with tenant_context(doc.tenant_id):
                    mirror_credit_document_to_ged(doc)
            except (OSError, ValidationError) as exc:
                self.stderr.write(f"Pièce {doc.pk} à rapprocher manuellement : {exc}")
                errors += 1
        if errors:
            raise CommandError(f"{errors} pièce(s) nécessitent un rapprochement.")
