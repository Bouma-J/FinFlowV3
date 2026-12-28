"""Bordereaux de remise SMS et rapprochement des accusés d'un prestataire externe."""
import re

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apps.clients.models import Client
from apps.collections.models import CollectionAction, CollectionCase
from .models import NotificationLog, SmsContactChoice, SmsDispatch, TenantNotificationSettings

Status = NotificationLog.Status


def phone_number(client):
    phone = re.sub(r"[\s().-]", "", client.phone or "")
    return phone if re.fullmatch(r"\+[1-9]\d{6,14}", phone) else ""


def eligible(case, client, prefs):
    if not getattr(settings, "FEATURE_SMS", False):
        return "Canal SMS désactivé (FEATURE_SMS=0)."
    if not prefs.enabled or not prefs.notify_collection_sms:
        return "Relances SMS désactivées pour cette filiale."
    if not prefs.sms_provider.strip() or not prefs.sms_policy.strip():
        return "Renseignez le prestataire SMS et la politique de contact de la filiale."
    if not phone_number(client):
        return "Renseignez le numéro international du client."
    if case.loan.status != "ACTIVE" or case.stage == "CLOSED" or case.overdue_amount <= 0:
        return "Le dossier ne présente plus de créance active à relancer."
    choice = SmsContactChoice.objects.filter(client=client, phone=phone_number(client)).first()
    if choice and not choice.granted:
        return "Le client s’est opposé aux relances SMS sur ce numéro."
    if prefs.sms_consent_required and not choice:
        return "Enregistrez la référence de l’accord du client pour ce numéro."
    return ""


def mask(phone):
    return "•••• " + phone[-4:] if phone else ""


def result(row):
    return {"status": row.log.status, "dispatch_id": str(row.pk), "log_id": str(row.log_id), "channel": "SMS"}


def locked_case_client(case):
    case = CollectionCase.objects.select_for_update(of=("self",)).select_related("loan__application", "tenant").get(pk=case.pk)
    client = Client.objects.select_for_update().get(pk=case.loan.application.client_id)
    return case, client


def contact_settings(tenant):
    prefs = TenantNotificationSettings.for_tenant(tenant)
    return TenantNotificationSettings.objects.select_for_update().get(pk=prefs.pk)


@transaction.atomic
def queue_reminder(case, *, day, user=None):
    case, client = locked_case_client(case)
    prefs = contact_settings(case.tenant)
    reason = eligible(case, client, prefs)
    if reason:
        log, _ = NotificationLog.objects.get_or_create(tenant_id=case.tenant_id,
            event_key=f"sms-blocked:{case.pk}:{day}:{timezone.localdate()}",
            defaults={"kind":"COLLECTION_REMINDER","status":Status.SKIPPED,"subject":"Préparation SMS bloquée",
                      "error_message":reason,"created_by":user})
        if log.error_message != reason:
            log.error_message = reason
            log.save(update_fields=["error_message","updated_at"])
        return {"status":"SKIPPED", "reason":reason, "channel":"SMS", "log_id":str(log.pk)}
    prior = SmsDispatch.objects.filter(case=case, day=day).select_related("log").first()
    if (prior and prior.log.status == Status.SKIPPED and not prior.log.attempts
            and not SmsDispatch.objects.filter(case=case, created_at__gt=prior.created_at).exists()):
        phone = phone_number(client)
        prior.phone, prior.provider, prior.policy = phone, prefs.sms_provider.strip(), prefs.sms_policy.strip()
        prior.contact_choice = SmsContactChoice.objects.filter(client=client, phone=phone).first()
        stamp = timezone.now().isoformat()
        prior.events = [*prior.events, {"state":"PENDING","reference":prior.policy,"provider_id":"",
            "actor":str(user.pk) if user else None, "occurred_at":stamp,"recorded_at":stamp}]
        prior.log.status, prior.log.recipients = Status.PENDING, [mask(phone)]
        prior.log.save(update_fields=["status","recipients","updated_at"])
        prior.save(update_fields=["phone","provider","policy","contact_choice","events","updated_at"])
    if prior:
        return result(prior)
    pending = SmsDispatch.objects.filter(case=case, log__status__in=[
        Status.PENDING, Status.HANDOFF, Status.ACCEPTED, Status.AMBIGUOUS]).select_related("log").first()
    if pending:
        return {**result(pending), "reason":"Un envoi précédent reste à rapprocher.", "previous":True}
    phone = phone_number(client)
    log = NotificationLog.objects.create(tenant_id=case.tenant_id, kind="COLLECTION_REMINDER", status=Status.PENDING,
        event_key=f"sms:{case.pk}:{day}", subject="Relance SMS à remettre", recipients=[mask(phone)],
        body_preview=f"Merci de contacter votre agence {case.tenant.name}."[:160], created_by=user)
    row = SmsDispatch.objects.create(tenant_id=case.tenant_id, case=case, day=day, log=log, phone=phone,
        provider=prefs.sms_provider.strip(), policy=prefs.sms_policy.strip(),
        contact_choice=SmsContactChoice.objects.filter(client=client, phone=phone).first())
    CollectionAction.objects.create(tenant_id=case.tenant_id, case=case, action_type="SMS", action_date=timezone.localdate(),
                                   result="Bordereau SMS préparé", comment=str(row.pk))
    return result(row)


class ContactInput(serializers.Serializer):
    granted = serializers.BooleanField()
    reference = serializers.CharField(max_length=160)


@transaction.atomic
def record_choice(case, user, data):
    case, client = locked_case_client(case)
    phone = phone_number(client)
    if not phone:
        raise ValidationError("Vérifiez le numéro international du client avant de saisir son choix.")
    last = SmsContactChoice.objects.filter(client=client, phone=phone).first()
    if not last or (last.reference, last.granted) != (data["reference"], data["granted"]):
        SmsContactChoice.objects.create(tenant_id=case.tenant_id, client=client, phone=phone, recorded_by=user, **data)


class ReceiptInput(serializers.Serializer):
    dispatch = serializers.UUIDField()
    state = serializers.ChoiceField(choices=["HANDOFF", "ACCEPTED", "DELIVERED", "REJECTED", "AMBIGUOUS", "RETRY", "CANCEL"])
    reference = serializers.CharField(max_length=160)
    provider_id = serializers.CharField(max_length=120, required=False)
    occurred_at = serializers.DateTimeField(required=False)


def details(row):
    return {**result(row), "day":row.day, "policy":row.policy, "provider":row.provider, "phone":mask(row.phone),
            "provider_id":row.provider_id, "events":row.events, "label":row.log.get_status_display()}


@transaction.atomic
def record_receipt(case, user, data):
    case, client = locked_case_client(case)
    row = SmsDispatch.objects.select_for_update(of=("self",)).filter(case=case, pk=data["dispatch"]).select_related("log").first()
    if not row:
        raise ValidationError("Ce bordereau est introuvable dans le dossier.")
    now, state = timezone.now(), data["state"]
    at = data.get("occurred_at") or now
    if state not in ("HANDOFF", "RETRY", "CANCEL") and "occurred_at" not in data:
        raise ValidationError("Indiquez la date et l’heure de l’accusé externe.")
    provider_id = data.get("provider_id") or row.provider_id
    recorded = next((e for e in row.events if e["reference"] == data["reference"] and e["state"] == state), None)
    if recorded:
        if ("occurred_at" in data and at.isoformat() != recorded["occurred_at"]) or recorded["provider_id"] != provider_id:
            raise ValidationError("Cette référence identifie déjà un accusé différent.")
        return details(row)
    allowed = {"HANDOFF": [Status.PENDING], "ACCEPTED": [Status.HANDOFF, Status.AMBIGUOUS],
               "DELIVERED": [Status.HANDOFF, Status.ACCEPTED, Status.AMBIGUOUS],
               "REJECTED": [Status.HANDOFF, Status.ACCEPTED, Status.AMBIGUOUS],
               "AMBIGUOUS": [Status.HANDOFF, Status.ACCEPTED], "RETRY": [Status.REJECTED], "CANCEL": [Status.PENDING]}
    if row.log.status not in allowed[state]:
        raise ValidationError("La situation de remise ne permet pas cette opération.")
    if state == "RETRY" and SmsDispatch.objects.filter(case=case, created_at__gt=row.created_at).exists():
        raise ValidationError("Un bordereau plus récent existe. Rapprochez les envois avant toute nouvelle remise.")
    if at > now or at < row.created_at or (row.events and at < timezone.datetime.fromisoformat(row.events[-1]["occurred_at"])):
        raise ValidationError("La date de l’événement doit suivre la chronologie du bordereau.")
    if state == "HANDOFF" or state == "RETRY":
        prefs = contact_settings(case.tenant)
        reason = eligible(case, client, prefs)
        if reason:
            raise ValidationError(reason)
        if (phone_number(client), prefs.sms_provider.strip(), prefs.sms_policy.strip()) != (row.phone, row.provider, row.policy):
            raise ValidationError("Le numéro, le prestataire ou la politique a changé depuis la préparation du bordereau.")
        if case.loan.cbs_disbursement_status == "LOCAL":
            from apps.collections.services import loan_cbs_reference
            from apps.credits.local_statements import latest_statement
            if not loan_cbs_reference(case.loan):
                statement = latest_statement(case.loan, on_date=timezone.localdate())
                if not statement or statement.overdue_amount != case.overdue_amount:
                    raise ValidationError("Actualisez l’impayé local sur un arrêté du jour avant la remise.")
        row.contact_choice = SmsContactChoice.objects.filter(client=client, phone=row.phone).first()
    if state in ("ACCEPTED", "DELIVERED") and not provider_id:
        raise ValidationError("Renseignez l’identifiant du message chez le prestataire.")
    if row.provider_id and provider_id != row.provider_id:
        raise ValidationError("L’accusé désigne un autre message chez le prestataire.")
    row.events = [*row.events, {"state":state, "reference":data["reference"], "provider_id":provider_id,
                                "consent":str(row.contact_choice_id) if row.contact_choice_id else None,
                                "actor":str(user.pk), "occurred_at":at.isoformat(), "recorded_at":now.isoformat()}]
    row.provider_id = provider_id
    row.log.status = {"RETRY":Status.PENDING, "CANCEL":Status.SKIPPED}.get(state, state)
    if state == "HANDOFF":
        row.log.attempts += 1
    row.log.save(update_fields=["status","attempts","updated_at"])
    try:
        with transaction.atomic():
            row.save(update_fields=["provider_id","contact_choice","events","updated_at"])
    except IntegrityError as error:
        raise ValidationError("Ce numéro d’envoi est déjà rattaché à un autre bordereau du prestataire.") from error
    reply = details(row)
    if state == "HANDOFF":
        reply["payload"] = {"dispatch_id":str(row.pk), "provider":row.provider, "phone":row.phone, "message":row.log.body_preview}
    return reply
