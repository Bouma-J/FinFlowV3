from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.common.tenancy import tenant_context
from apps.notifications.models import NotificationLog, TenantNotificationSettings
from .access import visible_documents
from .models import Document, DocumentRenewal


def can_follow(document, user):
    return bool(user and user.is_active and (user.is_group_level or user.tenant_id == document.tenant_id)
                and user.has_perms(["documents.view_document", "documents.change_document"])
                and visible_documents(Document.all_tenants, document.tenant_id, user).filter(pk=document.pk).exists())


def required_labels(document):
    from apps.catalog.models import ChecklistItem
    from apps.credits.governance import checklist_labels
    from apps.credits.models import CreditApplication

    if document.content_type_id != ContentType.objects.get_for_model(CreditApplication).pk:
        return set()
    dossier = document.related_object
    if not dossier or dossier.tenant_id != document.tenant_id:
        return set()
    labels = ChecklistItem.all_tenants.filter(tenant_id=document.tenant_id, product_id=dossier.product_id,
                                              is_mandatory=True).values_list("label", flat=True)
    return checklist_labels(document) & {label.strip().casefold() for label in labels}


def valid_replacement(item, candidate):
    from apps.credits.governance import checklist_labels
    from apps.credits.instruction_policy import get_instruction_policy
    from apps.documents.verification import independent_verifier

    doc = item.document
    if candidate.verification_status != "VERIFIED" or not candidate.file or not candidate.sha256:
        return False
    if (not candidate.expiry_date or candidate.expiry_date <= max(item.due_date, timezone.localdate())
            or candidate.tenant_id != item.tenant_id or candidate.sha256 == item.original_hash):
        return False
    if candidate.pk == doc.pk and not item.original_hash:
        return False
    if candidate.pk != doc.pk and (not doc.object_id or candidate.object_id != doc.object_id
                                   or candidate.content_type_id != doc.content_type_id
                                   or candidate.category_id != doc.category_id):
        return False
    labels = required_labels(doc)
    if labels and not labels.intersection(checklist_labels(candidate)):
        return False
    if doc.content_type_id and doc.content_type.app_label == "credits" and doc.content_type.model == "creditapplication":
        policy = get_instruction_policy(doc.tenant_id, application=doc.related_object)
        if policy.require_independent_document_verifier and not independent_verifier(candidate, candidate.verified_by_id):
            return False
    return True


@transaction.atomic
def handle_renewal(documents, item_id, user, replacement_id=None):
    item = DocumentRenewal.objects.select_for_update().filter(pk=item_id, document__in=documents).first()
    if not item or item.completed_at:
        raise ValidationError("Ce renouvellement est indisponible ou déjà clôturé.")
    if item.acknowledged_at and item.owner_id != user.pk and can_follow(item.document, item.owner):
        raise ValidationError("Ce renouvellement est déjà pris en charge.")
    if replacement_id:
        proof = documents.select_for_update(of=("self",)).filter(pk=replacement_id).first()
        if not proof or not valid_replacement(item, proof):
            raise ValidationError("Choisissez une nouvelle pièce vérifiée et valide du même dossier et de même nature.")
        item.replacement = proof
        item.completed_at = timezone.now()
    if item.owner_id != user.pk:
        item.reminded_on = None
    item.owner = user
    item.acknowledged_at = item.acknowledged_at or timezone.now()
    item.save()
    return item


def notify_owner(item, prefs, today):
    from apps.notifications.services import _send_email

    owner = item.owner
    if not (prefs.enabled and prefs.document_repeat_days and owner and owner.email and can_follow(item.document, owner)):
        return
    if item.reminded_on and (today - item.reminded_on).days < prefs.document_repeat_days:
        return
    # Une seule réservation par date, même si deux tâches planifiées se chevauchent.
    if not DocumentRenewal.objects.filter(pk=item.pk, owner=owner, reminded_on=item.reminded_on,
                                         completed_at__isnull=True).update(reminded_on=today):
        return
    note = "Consultez les renouvellements à votre charge dans la GED FinFlow."
    _send_email(tenant=item.tenant, prefs=prefs, kind=NotificationLog.Kind.DOCUMENT_RENEWAL,
                subject="FinFlow · Pièce à renouveler", recipients=[owner.email],
                text_body=note, html_body=f"<p>{note}</p>")


def track_expiry(doc, horizon=None):
    if not doc.file or not doc.expiry_date:
        return
    if horizon is None:
        prefs = TenantNotificationSettings.for_tenant(doc.tenant)
        horizon = timezone.localdate() + timedelta(days=prefs.document_reminder_days)
    if doc.expiry_date > horizon:
        return
    mandatory = bool(required_labels(doc))
    if not mandatory and not doc.category.tracks_expiry:
        return
    item, _ = DocumentRenewal.objects.get_or_create(document=doc, due_date=doc.expiry_date, defaults={
        "tenant_id": doc.tenant_id, "mandatory": mandatory, "original_hash": doc.sha256,
        "owner": doc.uploaded_by if can_follow(doc, doc.uploaded_by) else None,
    })
    if item.mandatory != mandatory:
        item.mandatory = mandatory
        item.save(update_fields=["mandatory"])


def refresh_renewals():
    from apps.tenants.models import Tenant

    today = timezone.localdate()
    count = 0
    for tenant in Tenant.objects.filter(is_active=True).iterator():
        with tenant_context(tenant.pk):
            prefs = TenantNotificationSettings.for_tenant(tenant)
            horizon = today + timedelta(days=prefs.document_reminder_days)
            docs = Document.objects.filter(expiry_date__lte=horizon).exclude(file="").select_related(
                "category", "uploaded_by", "content_type")
            for doc in docs.iterator():
                track_expiry(doc, horizon)
            open_items = DocumentRenewal.objects.filter(completed_at__isnull=True, document__is_deleted=False).select_related(
                "document__category", "document__content_type", "owner", "tenant")
            for item in open_items.iterator():
                if valid_replacement(item, item.document):
                    DocumentRenewal.objects.filter(pk=item.pk, completed_at__isnull=True).update(
                        replacement=item.document, completed_at=timezone.now())
                    continue
                notify_owner(item, prefs, today)
                count += 1
    return count
