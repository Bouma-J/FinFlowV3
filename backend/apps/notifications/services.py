"""
Envoi des alertes e-mail liées aux circuits d'approbation.

- Étape suivante : utilisateurs du rôle de l'étape qui vient d'être ouverte.
  Pour le rôle Chef d'agence : limité à l'agence du dossier.
- Fin de circuit : initiateur + tous les intervenants ayant agi.
"""
from __future__ import annotations

import logging
import smtplib
import socket
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.html import escape

from .email_brand import branded_shell, colors_for_tenant, readable_text
from .mail import send_email_for_tenant
from .models import NotificationLog, TenantNotificationSettings

logger = logging.getLogger("finflow")
User = get_user_model()
SLA_SUBJECT = "[FIN_FLOW] Délai dépassé"


def recent_sla_alerts(now):
    return NotificationLog.all_tenants.filter(
        Q(subject__startswith=SLA_SUBJECT) | Q(subject__startswith="[FIN_FLOW][SLA]"),
        kind=NotificationLog.Kind.STEP, created_at__gte=now - timedelta(hours=24),
    )


def _settings_for(tenant) -> TenantNotificationSettings | None:
    if tenant is None:
        return None
    return TenantNotificationSettings.for_tenant(tenant)


def _frontend_base() -> str:
    return (getattr(settings, "FRONTEND_BASE_URL", None) or "http://localhost").rstrip(
        "/"
    )


def _format_money(amount, currency: str = "XOF") -> str:
    if amount is None:
        return "—"
    try:
        integer, _, fraction = format(Decimal(str(amount)), ",f").partition(".")
        value = integer.replace(",", " ")
        fraction = fraction.rstrip("0")
        if fraction:
            value += "," + fraction
    except (InvalidOperation, TypeError, ValueError):
        value = str(amount)
    return f"{value} {currency}".strip()


def _client_nom_prenom(client) -> str:
    """Nom puis prénom (personne physique) ou raison sociale."""
    if client is None:
        return ""
    last = (getattr(client, "last_name", "") or "").strip()
    first = (getattr(client, "first_name", "") or "").strip()
    if last or first:
        return f"{last} {first}".strip()
    return (getattr(client, "display_name", None) or str(client) or "").strip()


_PROCESS_SUBJECT_LABEL = {
    "MAIN_LEVEE": "Main levée",
    "DATION": "Dation",
}


def _client_name_from_meta(meta: dict) -> str:
    return (
        meta.get("client_nom_prenom") or meta.get("client_display") or ""
    ).strip()


def _format_when(value) -> str:
    """Date ou heure locale, lisible dans un e-mail."""
    if not value:
        return "—"
    if getattr(value, "tzinfo", None) is not None:
        value = timezone.localtime(value)
    if hasattr(value, "hour"):
        return value.strftime("%d/%m/%Y à %H:%M")
    return value.strftime("%d/%m/%Y")


def _with_reference(head: str, reference: str) -> str:
    reference = (reference or "").strip()
    if head and reference and reference not in head:
        return f"{head} — {reference}"
    return head or reference


def _subject_tail(meta: dict, fallback: str = "") -> str:
    """Crédit : client, montant et référence. Les autres dossiers gardent le client."""
    fallback = fallback or meta.get("reference") or meta.get("process_label") or "dossier"
    kind = meta.get("kind") or ""
    name = _client_name_from_meta(meta)
    reference = (meta.get("reference") or "").strip()
    if kind == "CREDIT":
        amount = (meta.get("amount_label") or "").strip()
        if amount in {"", "—"}:
            amount = ""
        parts = [part for part in (name, amount) if part]
        return _with_reference(" - ".join(parts), reference) or fallback
    if kind == "COLLECTION":
        return _with_reference(name, reference) or fallback
    label = _PROCESS_SUBJECT_LABEL.get(kind)
    if label:
        head = f"{label} - {name}" if name else label
        return _with_reference(head, reference)
    return fallback


def _alert_subject(prefix: str, meta: dict, fallback: str = "") -> str:
    return f"{prefix} — {_subject_tail(meta, fallback)}"[:255]


def _latest_decision_comment(instance) -> str:
    """Dernier commentaire de rejet ou de renvoi, tronqué pour l'e-mail."""
    from apps.workflow.models import ApprovalTask

    comment = (
        ApprovalTask.all_tenants.filter(instance_id=instance.pk, acted_at__isnull=False)
        .exclude(decision_comment="")
        .order_by("-acted_at")
        .values_list("decision_comment", flat=True)
        .first()
    )
    text = " ".join((comment or "").split())
    if len(text) > 500:
        return text[:497] + "…"
    return text


def _describe_target(instance) -> dict:
    """Résumé métier de la cible du circuit (détails crédit inclus)."""
    target = instance.target
    definition = instance.definition
    process_label = (
        definition.get_target_type_display()
        if definition
        else "Processus"
    )
    reference = getattr(target, "reference", None) or str(getattr(target, "pk", ""))
    detail_path = None
    client_display = ""
    client_nom_prenom = ""
    amount_label = ""
    details: list[tuple[str, str]] = []
    kind = definition.target_type if definition else ""

    if target is None:
        return {
            "kind": kind,
            "process_label": process_label,
            "reference": reference,
            "detail_path": None,
            "client_display": "",
            "client_nom_prenom": "",
            "amount_label": "",
            "details": details,
            "detail_url": _frontend_base(),
        }

    from apps.credits.models import CreditApplication
    from apps.guarantees.models import DationRequest, GuaranteeReleaseRequest

    if isinstance(target, CreditApplication):
        detail_path = f"/dossiers/{target.id}"
        client = target.client
        client_display = getattr(client, "display_name", str(client))
        client_nom_prenom = _client_nom_prenom(client)
        currency = getattr(target, "currency", None) or "XOF"
        product = getattr(target, "product", None)
        agency = getattr(target, "agency", None)
        amount = (
            target.amount_approved
            or target.amount_proposed
            or target.amount_requested
        )
        amount_label = _format_money(amount, currency)
        details = [
            ("Produit", product.label if product else "—"),
            ("Montant", _format_money(amount, currency)),
            ("Montant demandé", _format_money(target.amount_requested, currency)),
            (
                "Durée",
                f"{target.duration_months} mois"
                if target.duration_months
                else "—",
            ),
            ("Agence", agency.name if agency else "—"),
            (
                "Statut dossier",
                target.get_status_display()
                if hasattr(target, "get_status_display")
                else target.status,
            ),
        ]
        if target.purpose:
            purpose = " ".join(str(target.purpose).split())
            if len(purpose) > 160:
                purpose = purpose[:157] + "…"
            details.append(("Objet", purpose))
    elif isinstance(target, GuaranteeReleaseRequest):
        detail_path = f"/mains-levees/{target.id}"
        client = target.guarantee.client if target.guarantee_id else None
        client_display = getattr(client, "display_name", str(client)) if client else ""
        client_nom_prenom = _client_nom_prenom(client)
        if target.guarantee_id:
            details.append(("Garantie", target.guarantee.reference or str(target.guarantee_id)))
    elif isinstance(target, DationRequest):
        detail_path = f"/dations/{target.id}"
        client = target.client
        client_display = getattr(client, "display_name", str(client))
        client_nom_prenom = _client_nom_prenom(client)

    return {
        "kind": kind,
        "process_label": process_label,
        "reference": reference,
        "detail_path": detail_path,
        "client_display": client_display or "",
        "client_nom_prenom": client_nom_prenom or "",
        "amount_label": amount_label,
        "details": details,
        "detail_url": (
            f"{_frontend_base()}{detail_path}" if detail_path else _frontend_base()
        ),
    }


def _group_is_chef_agence(group) -> bool:
    from apps.accounts.capabilities import AGENCY_MANAGER, group_has_capability

    return group_has_capability(group, AGENCY_MANAGER)


def _target_agency_id(instance):
    """Agence métier du dossier / processus (crédits, ML, dation, formalisation)."""
    target = getattr(instance, "target", None)
    if target is None:
        return None
    agency_id = getattr(target, "agency_id", None)
    if agency_id:
        return agency_id
    application = getattr(target, "application", None)
    if application is not None:
        return getattr(application, "agency_id", None)
    guarantee = getattr(target, "guarantee", None)
    if guarantee is not None:
        agency_id = getattr(guarantee, "agency_id", None)
        if agency_id:
            return agency_id
        app = getattr(guarantee, "application", None)
        if app is not None:
            return getattr(app, "agency_id", None)
    return None


def _can_read_target(user, target):
    from apps.common.access import apply_data_scope

    if target is None or not user.is_active:
        return False
    if not user.is_group_level and user.tenant_id != target.tenant_id:
        return False
    meta = target._meta
    if not user.has_perm(f"{meta.app_label}.view_{meta.model_name}"):
        return False
    return apply_data_scope(type(target).all_tenants.filter(pk=target.pk, tenant_id=target.tenant_id), user).exists()


def _users_for_step(instance, step):
    """Destinataires directs et suppléants pouvant consulter et traiter le dossier."""
    from apps.credits.models import CreditApplication
    from apps.workflow.services import applicable_delegations, user_can_act, _self_validation_error, step_requires_group_committee

    group = step.required_group
    if group is None:
        return User.objects.none()
    target = instance.target
    application = target if isinstance(target, CreditApplication) else None
    within_tenant = Q(tenant_id=instance.tenant_id) | Q(is_group_level=True)
    members = User.objects.filter(within_tenant, groups=group, is_active=True)
    agency_id = _target_agency_id(instance) if _group_is_chef_agence(group) else None
    if agency_id:
        members = members.filter(Q(agency_id=agency_id) | Q(agencies=agency_id)).distinct()

    delegates = applicable_delegations(step, application, instance.amount).filter(delegator__in=members)
    selected = Q(pk__in=members.values("pk")) | Q(pk__in=delegates.values("delegate_id"))
    if step_requires_group_committee(step):
        from apps.accounts.capabilities import GROUP_CREDIT_COMMITTEE, users_with_capability, user_has_capability
        group_officers = users_with_capability(User.objects.filter(is_group_level=True, is_active=True), GROUP_CREDIT_COMMITTEE)
        selected |= Q(pk__in=[user.pk for user in group_officers if user_has_capability(user, GROUP_CREDIT_COMMITTEE)])
    candidates = User.objects.filter(within_tenant, selected, is_active=True).exclude(email="")
    eligible = [user.pk for user in candidates if _can_read_target(user, target)
                and not _self_validation_error(user, target)
                and user_can_act(user, step, application, instance.amount)]
    return User.objects.filter(pk__in=eligible)


def _emails(users) -> list[str]:
    seen = set()
    out = []
    for u in users:
        email = (u.email or "").strip()
        if email and email.lower() not in seen:
            seen.add(email.lower())
            out.append(email)
    return out


def _initiator_users(instance):
    """Soumissionnaire puis créateur du dossier (pas le dernier modificateur)."""
    target = instance.target
    users = []
    if target is None:
        return users
    seen = set()
    for attr in ("submitted_by", "created_by"):
        user = getattr(target, attr, None)
        if user is None:
            continue
        if user.pk in seen:
            continue
        if not (getattr(user, "email", None) or "").strip():
            continue
        if not getattr(user, "is_active", True):
            continue
        seen.add(user.pk)
        users.append(user)
    return users


def _participant_users(instance):
    """Initiateur + utilisateurs ayant déjà agi sur le circuit."""
    from apps.workflow.models import ApprovalTask

    users = list(_initiator_users(instance))
    seen = {u.pk for u in users}
    # all_tenants : hors requête HTTP, le related manager `instance.tasks` est vide.
    for task in ApprovalTask.all_tenants.filter(instance=instance).select_related(
        "acted_by"
    ):
        actor = task.acted_by
        if (
            actor
            and actor.pk not in seen
            and (actor.email or "").strip()
            and actor.is_active
        ):
            seen.add(actor.pk)
            users.append(actor)
    return users


def _is_credit_application(instance) -> bool:
    from apps.credits.models import CreditApplication

    return isinstance(instance.target, CreditApplication)


def _build_bodies(
    *,
    title: str,
    intro: str,
    meta: dict,
    tenant=None,
    extra: str = "",
    cta_label: str = "Ouvrir le dossier",
) -> tuple[str, str]:
    details = list(meta.get("details") or [])
    lines = [
        title,
        "",
        intro,
        "",
        f"Processus : {meta['process_label']}",
        f"Référence : {meta['reference']}",
    ]
    if meta.get("client_display"):
        lines.append(f"Client : {meta['client_display']}")
    for label, value in details:
        if value and value != "—":
            lines.append(f"{label} : {value}")
    if extra:
        lines.extend(["", extra])
    lines.extend(
        [
            "",
            f"Ouvrir dans Fin Flow : {meta['detail_url']}",
            "",
            "— FIN_FLOW",
        ]
    )
    text = "\n".join(lines)

    colors = colors_for_tenant(tenant)
    button_text = readable_text(colors["primary"], colors["sidebar_text"])
    html_extra = "".join(
        f"<p>{escape(line)}</p>" for line in (extra or "").split("\n") if line.strip()
    )
    client_html = (
        f"<li><strong>Client :</strong> {escape(meta['client_display'])}</li>"
        if meta.get("client_display")
        else ""
    )
    details_html = "".join(
        f"<li><strong>{escape(label)} :</strong> {escape(str(value))}</li>"
        for label, value in details
        if value and value != "—"
    )
    inner = f"""
      <h2 style="margin:0 0 12px;color:{colors['primary']};">{escape(title)}</h2>
      <p>{escape(intro)}</p>
      <ul>
        <li><strong>Processus :</strong> {escape(meta['process_label'])}</li>
        <li><strong>Référence :</strong> {escape(meta['reference'])}</li>
        {client_html}
        {details_html}
      </ul>
      {html_extra}
      <p><a href="{escape(meta['detail_url'])}"
            style="display:inline-block;padding:10px 16px;background:{colors['primary']};
                   color:{button_text};text-decoration:none;border-radius:8px;">
        {escape(cta_label)}
      </a></p>
      <p style="color:{colors['secondary']};font-size:12px;">— FIN_FLOW</p>
    """
    return text, branded_shell(tenant, inner)


def _send_email(
    *,
    tenant,
    prefs: TenantNotificationSettings,
    kind: str,
    subject: str,
    recipients: list[str],
    text_body: str,
    html_body: str,
    workflow_instance_id=None,
    approval_task_id=None,
    sla_reminder=False,
    event_key=None,
) -> NotificationLog | None:
    # all_tenants : création hors requête HTTP (Celery / batchs).
    log = NotificationLog(
        tenant=tenant,
        kind=kind,
        status=NotificationLog.Status.PENDING,
        subject=subject,
        recipients=recipients,
        body_preview=text_body[:2000],
        workflow_instance_id=workflow_instance_id,
        approval_task_id=approval_task_id,
    )
    if event_key:
        with transaction.atomic():
            log, created = NotificationLog.all_tenants.select_for_update().get_or_create(
                event_key=event_key, defaults={
                    "tenant": tenant, "kind": kind, "workflow_instance_id": workflow_instance_id,
                    "approval_task_id": approval_task_id,
                },
            )
            now = timezone.now()
            if not created and (log.status != NotificationLog.Status.FAILED or
                                log.retry_at is None or log.retry_at > now or log.attempts >= 3):
                return log
            log.attempts += 1
            log.status = NotificationLog.Status.PENDING
            log.retry_at = None
            log.error_message = ""
            log.subject, log.recipients, log.body_preview = subject, recipients, text_body[:2000]
            log.save()
    elif sla_reminder:
        from apps.workflow.models import ApprovalTask

        # Réserver le rappel sous verrou, puis libérer la tâche avant le transport SMTP.
        with transaction.atomic():
            now = timezone.now()
            overdue = ApprovalTask.all_tenants.select_for_update(of=("self",)).filter(
                pk=approval_task_id, tenant=tenant, status=ApprovalTask.Status.PENDING,
                instance__status="IN_PROGRESS", due_at__lt=now,
            ).first()
            if not overdue or recent_sla_alerts(now).filter(approval_task_id=approval_task_id).exists():
                return None
            log.save(force_insert=True)
    else:
        log.save(force_insert=True)
    if not recipients:
        log.status = NotificationLog.Status.SKIPPED
        log.error_message = "Aucun destinataire avec adresse e-mail."
        log.save(update_fields=["status", "error_message", "updated_at"])
        return log

    from_email = None  # résolu dans send_email_for_tenant
    cc = []
    if prefs.cc_tenant_email and tenant.email and not workflow_instance_id:
        cc.append(tenant.email)
    reply_to = [prefs.reply_to] if prefs.reply_to else None

    try:
        send_email_for_tenant(
            tenant=tenant,
            prefs=prefs,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            recipients=recipients,
            reply_to=reply_to,
            cc=cc or None,
            from_email=from_email,
        )
        log.status = NotificationLog.Status.SENT
        log.save(update_fields=["status", "updated_at"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("Échec d'envoi de notification e-mail")
        log.status = NotificationLog.Status.FAILED
        log.error_message = str(exc)
        # Après une perte de connexion pendant DATA, le serveur a pu accepter le mail.
        # Réserver les reprises aux échecs dont le refus de livraison est certain.
        retryable = isinstance(exc, (ConnectionRefusedError, socket.gaierror)) or (
            isinstance(exc, smtplib.SMTPResponseException) and 400 <= exc.smtp_code < 500
        ) or (
            isinstance(exc, smtplib.SMTPRecipientsRefused) and bool(exc.recipients)
            and all(400 <= code < 500 for code, _ in exc.recipients.values())
        )
        if event_key and retryable and log.attempts < 3:
            log.retry_at = timezone.now() + timedelta(minutes=5 * log.attempts)
        log.save(update_fields=["status", "error_message", "retry_at", "updated_at"])
    return log


def _send_workflow_email(*, tenant, prefs, recipients, **message):
    # Le journal d'origine garde le résultat de l'envoi aux acteurs habilités.
    log = _send_email(tenant=tenant, prefs=prefs, recipients=recipients, **message)
    if log and prefs.cc_tenant_email and tenant.email and tenant.email.lower() not in {addr.lower() for addr in recipients}:
        text = (
            "Une notification de circuit est disponible dans FinFlow."
            if recipients else
            "Aucun destinataire habilité avec une adresse e-mail pour cette notification. Vérifiez le rôle, ses affectations et les délégations dans FinFlow."
        )
        _send_email(
            tenant=tenant, prefs=prefs, kind=message["kind"], recipients=[tenant.email],
            subject="[FIN_FLOW] Suivi des notifications de circuit",
            text_body=text, html_body=f"<p>{escape(text)}</p>",
            workflow_instance_id=message["workflow_instance_id"],
            approval_task_id=message.get("approval_task_id"),
            event_key=(message["event_key"] + ":copy") if message.get("event_key") else None,
        )
    return log


def notify_step_opened(instance, step, task=None):
    """Alerte les utilisateurs du rôle de l'étape nouvellement ouverte.

    Déclenché à la soumission (1ʳᵉ étape) et à chaque validation qui ouvre
    l'étape suivante du circuit.
    """
    tenant = instance.tenant
    prefs = _settings_for(tenant)
    if not prefs or not prefs.enabled or not prefs.notify_on_step:
        return None

    users = _users_for_step(instance, step)
    recipients = _emails(users)
    meta = _describe_target(instance)
    subject = _alert_subject(
        "[FIN_FLOW] Dossier en attente",
        meta,
        fallback=meta["reference"] or meta["process_label"],
    )
    client_bit = (
        f" concernant {meta['client_display']}"
        if meta.get("client_display")
        else ""
    )
    intro = (
        f"Un dossier{client_bit} attend votre intervention "
        f"à l'étape « {step.name} ». "
        "Connectez-vous à Fin Flow pour le traiter."
    )
    text, html = _build_bodies(
        title="Dossier en attente de votre intervention",
        intro=intro,
        meta=meta,
        tenant=tenant,
        extra=f"Étape à traiter : {step.name}",
    )
    return _send_workflow_email(
        tenant=tenant,
        prefs=prefs,
        kind=NotificationLog.Kind.STEP,
        subject=subject,
        recipients=recipients,
        text_body=text,
        html_body=html,
        workflow_instance_id=instance.id,
        approval_task_id=getattr(task, "id", None),
        event_key=f"step:{task.pk}" if task is not None else None,
    )


def notify_workflow_outcome(instance, outcome: str):
    """
    Informe l'initiateur (et les intervenants) de la fin / issue du circuit.

    outcome: APPROVED | REJECTED | RETURNED

    Pour un dossier crédit :
    - APPROVED : invitation à générer les contrats ;
    - REJECTED / RETURNED : information claire à l'initiateur pour suite à donner.
    """
    tenant = instance.tenant
    prefs = _settings_for(tenant)
    if not prefs or not prefs.enabled:
        return None

    if outcome == "APPROVED" and not prefs.notify_on_completion:
        return None
    if outcome == "REJECTED" and not prefs.notify_on_rejection:
        return None
    if outcome == "RETURNED" and not prefs.notify_on_return:
        return None

    is_credit = _is_credit_application(instance)
    # Initiateur en premier, puis les autres acteurs du circuit.
    recipients = _emails(user for user in _participant_users(instance) if _can_read_target(user, instance.target))

    meta = _describe_target(instance)
    client_bit = (
        f" concernant {meta['client_display']}"
        if meta.get("client_display")
        else ""
    )
    ref = meta["reference"] or meta["process_label"]
    extra = ""
    cta_label = "Ouvrir le dossier"

    if outcome == "APPROVED" and is_credit:
        title = "Dossier validé — contrats à générer"
        intro = (
            f"Votre dossier{client_bit} a été validé en fin de circuit d'approbation. "
            "Vous pouvez maintenant générer les contrats et les faire signer par le client."
        )
        extra = (
            "Prochaine étape : ouvrez le dossier, section Contrats, "
            "générez les documents puis déposez l'exemplaire signé."
        )
        cta_label = "Générer les contrats"
        subject = _alert_subject(
            "[FIN_FLOW] Dossier validé — générez les contrats",
            meta,
            fallback=ref,
        )
    elif outcome == "REJECTED" and is_credit:
        title = "Dossier rejeté"
        intro = (
            f"Votre dossier{client_bit} a été rejeté au cours du circuit d'approbation. "
            "Le motif saisi par le validateur est repris ci-dessous."
        )
        extra = (
            "Aucune suite n'est attendue sur ce dossier tant qu'une nouvelle "
            "demande n'est pas créée, sauf consignes contraires de votre hiérarchie."
        )
        motif = _latest_decision_comment(instance)
        if motif:
            extra = f"{extra}\nMotif indiqué par le validateur : {motif}"
        cta_label = "Voir le dossier rejeté"
        subject = _alert_subject("[FIN_FLOW] Dossier rejeté", meta, fallback=ref)
    elif outcome == "RETURNED" and is_credit:
        title = "Dossier renvoyé pour correction"
        intro = (
            f"Votre dossier{client_bit} vous a été renvoyé pour correction. "
            "Modifiez les éléments demandés puis soumettez-le à nouveau."
        )
        extra = (
            "Ouvrez le dossier, consultez les commentaires des validateurs, "
            "apportez les corrections puis resoumettez le circuit."
        )
        cta_label = "Corriger et resoumettre"
        subject = _alert_subject(
            "[FIN_FLOW] Dossier renvoyé pour correction",
            meta,
            fallback=ref,
        )
        motif = _latest_decision_comment(instance)
        if motif:
            extra = (
                f"{extra}\n"
                f"Commentaire du validateur : {motif}"
            )
    else:
        labels = {
            "APPROVED": ("Circuit approuvé", "Le circuit a été approuvé."),
            "REJECTED": ("Circuit rejeté", "Le circuit a été rejeté."),
            "RETURNED": (
                "Dossier renvoyé",
                "Le dossier a été renvoyé pour correction.",
            ),
        }
        title, intro = labels.get(
            outcome, ("Mise à jour du circuit", "Le circuit a été mis à jour.")
        )
        subject = _alert_subject(
            f"[FIN_FLOW] {title}",
            meta,
            fallback=f"{meta['process_label']} {meta['reference']}".strip(),
        )
        if outcome in {"REJECTED", "RETURNED"}:
            motif = _latest_decision_comment(instance)
            if motif:
                extra = f"Commentaire du validateur : {motif}"

    kind = {
        "APPROVED": NotificationLog.Kind.COMPLETION,
        "REJECTED": NotificationLog.Kind.REJECTION,
        "RETURNED": NotificationLog.Kind.RETURN,
    }.get(outcome, NotificationLog.Kind.COMPLETION)

    text, html = _build_bodies(
        title=title,
        intro=intro,
        meta=meta,
        tenant=tenant,
        extra=extra,
        cta_label=cta_label,
    )
    return _send_workflow_email(
        tenant=tenant,
        prefs=prefs,
        kind=kind,
        subject=subject,
        recipients=recipients,
        text_body=text,
        html_body=html,
        workflow_instance_id=instance.id,
        event_key=f"outcome:{instance.id}:{outcome}",
    )


def schedule_step_notifications(instance, order):
    """À appeler après ouverture des tâches d'un ordre donné."""
    from apps.workflow.models import ApprovalTask

    tasks = list(
        ApprovalTask.all_tenants.filter(
            instance=instance,
            step__order=order,
            status=ApprovalTask.Status.PENDING,
        ).select_related("step", "step__required_group")
    )
    if not tasks:
        return

    def _send():
        from .tasks import send_step_opened_emails

        send_step_opened_emails.delay(str(instance.id), order)

    transaction.on_commit(_send)


def schedule_outcome_notification(instance, outcome: str):
    instance_id = str(instance.id)

    def _send():
        from .tasks import send_workflow_outcome_email

        send_workflow_outcome_email.delay(instance_id, outcome)

    transaction.on_commit(_send)


def notify_sla_breach(task):
    """Alerte le rôle de l'étape qu'une tâche a dépassé son SLA."""
    instance = task.instance
    step = task.step
    tenant = instance.tenant
    prefs = _settings_for(tenant)
    if not prefs or not prefs.enabled:
        return None

    users = _users_for_step(instance, step)
    recipients = _emails(users)
    meta = _describe_target(instance)
    due = _format_when(task.due_at)
    subject = _alert_subject(
        SLA_SUBJECT,
        meta,
        fallback=f"{meta['process_label']} {meta['reference']}".strip(),
    )
    intro = (
        f"L'étape « {step.name} » a dépassé son délai. "
        f"Échéance : {due}."
    )
    text, html = _build_bodies(
        title="Délai dépassé",
        intro=intro,
        meta=meta,
        tenant=tenant,
        extra=f"Étape : {step.name}",
    )
    return _send_workflow_email(
        tenant=tenant,
        prefs=prefs,
        kind=NotificationLog.Kind.STEP,
        subject=subject,
        recipients=recipients,
        text_body=text,
        html_body=html,
        workflow_instance_id=instance.id,
        approval_task_id=task.id,
        sla_reminder=True,
    )


def _collection_case_meta(case) -> dict:
    from apps.collections.services import _loan_application

    app = _loan_application(case)
    client = getattr(app, "client", None) if app else None
    client_display = ""
    if client is not None:
        client_display = getattr(client, "display_name", None) or str(client)
    reference = (getattr(app, "reference", None) if app else None) or str(case.id)
    currency = app.currency if app else ""
    details = [
        ("Retard", f"{case.days_overdue} j"),
        ("Impayé", _format_money(case.overdue_amount, currency)),
    ]
    tranche = getattr(case, "tranche", None)
    if tranche is not None:
        details.append(("Tranche", tranche.name))
    return {
        "kind": "COLLECTION",
        "process_label": "Recouvrement",
        "reference": reference,
        "client_display": client_display,
        "client_nom_prenom": _client_nom_prenom(client) if client else "",
        "detail_path": f"/recouvrement/{case.id}",
        "detail_url": f"{_frontend_base()}/recouvrement/{case.id}",
        "details": details,
        "amount_label": "",
    }


def _collection_recipient_users(case, *, extra_users=(), exclude_ids=None):
    from apps.collections.access import users_for_tranche_owner

    exclude_ids = {pk for pk in (exclude_ids or set()) if pk}
    seen = set()
    users = []
    for user in extra_users:
        if user is None or not getattr(user, "id", None):
            continue
        if user.id in exclude_ids or user.id in seen:
            continue
        if not (getattr(user, "email", None) or "").strip():
            continue
        if not getattr(user, "is_active", True):
            continue
        seen.add(user.id)
        users.append(user)
    assigned = getattr(case, "assigned_to", None)
    if assigned is not None and assigned.id not in seen and assigned.id not in exclude_ids:
        if (assigned.email or "").strip() and assigned.is_active:
            seen.add(assigned.id)
            users.append(assigned)
    for user in users_for_tranche_owner(
        case.tenant_id, getattr(case.tranche, "owner_kind", None), case=case
    ):
        if user.id in seen or user.id in exclude_ids:
            continue
        seen.add(user.id)
        users.append(user)
    return users


def notify_collection_tranche_transfer(case, *, from_tranche=None, to_tranche=None):
    """Alerte les responsables de la tranche d'arrivée."""
    from apps.collections.models import CollectionCase

    case = (
        CollectionCase.objects.select_related(
            "tenant",
            "tranche",
            "assigned_to",
            "loan__application__client",
            "loan__application__submitted_by",
            "loan__application__created_by",
        )
        .get(pk=case.pk)
    )
    tenant = getattr(case, "tenant", None)
    prefs = _settings_for(tenant)
    if not prefs or not prefs.enabled or not prefs.notify_collection_transfer:
        return None
    to_tranche = to_tranche or case.tranche
    extra = []
    assigned = getattr(case, "assigned_to", None)
    if assigned is not None:
        extra.append(assigned)
    users = _collection_recipient_users(case, extra_users=extra)
    recipients = _emails(users)
    meta = _collection_case_meta(case)
    from_label = getattr(from_tranche, "name", None) or "—"
    to_label = getattr(to_tranche, "name", None) or "—"
    subject = (
        f"[FIN_FLOW] Dossier transmis — {to_label} — "
        f"{_subject_tail(meta, meta['reference'])}"
    )[:255]
    intro = (
        f"Un dossier de recouvrement a été transmis de « {from_label} » "
        f"vers « {to_label} ». Connectez-vous à Fin Flow pour le prendre en charge."
    )
    text, html = _build_bodies(
        title="Dossier transmis à votre tranche",
        intro=intro,
        meta=meta,
        tenant=tenant,
        extra=f"Transfert : {from_label} → {to_label}",
        cta_label="Ouvrir le dossier de recouvrement",
    )
    return _send_email(
        tenant=tenant,
        prefs=prefs,
        kind=NotificationLog.Kind.COLLECTION_TRANSFER,
        subject=subject,
        recipients=recipients,
        text_body=text,
        html_body=html,
    )


def notify_collection_dialogue(message):
    """Alerte l'équipe de la tranche (et l'agent affecté) d'un nouveau message."""
    case = getattr(message, "case", None)
    if case is None:
        return None
    from apps.collections.models import CollectionCase

    case = (
        CollectionCase.objects.select_related(
            "tenant",
            "tranche",
            "assigned_to",
            "loan__application__client",
            "loan__application__submitted_by",
            "loan__application__created_by",
        )
        .get(pk=case.pk)
    )
    tenant = getattr(case, "tenant", None)
    prefs = _settings_for(tenant)
    if not prefs or not prefs.enabled or not prefs.notify_collection_dialogue:
        return None
    author = getattr(message, "created_by", None)
    extra = []
    assigned = getattr(case, "assigned_to", None)
    if assigned is not None:
        extra.append(assigned)
    app = getattr(getattr(case, "loan", None), "application", None)
    if app is not None:
        extra.append(getattr(app, "submitted_by", None))
        extra.append(getattr(app, "created_by", None))
    if assigned is None:
        users = _collection_recipient_users(
            case,
            extra_users=extra,
            exclude_ids={getattr(author, "id", None)},
        )
    else:
        users = []
        exclude_id = getattr(author, "id", None)
        for user in extra:
            if user is None or user.id == exclude_id:
                continue
            if not getattr(user, "is_active", True):
                continue
            if not (getattr(user, "email", None) or "").strip():
                continue
            if user.id in {u.id for u in users}:
                continue
            users.append(user)
    recipients = _emails(users)
    meta = _collection_case_meta(case)
    kind_label = message.get_kind_display()
    author_name = ""
    if author is not None:
        author_name = author.get_full_name() or author.username
    subject = (
        f"[FIN_FLOW] {kind_label} — {_subject_tail(meta, meta['reference'])}"
    )[:255]
    intro = (
        f"{author_name or 'Un collègue'} a déposé une {kind_label.lower()} "
        "sur un dossier de recouvrement."
    )
    preview = (message.body or "").strip()
    if len(preview) > 400:
        preview = preview[:397] + "…"
    text, html = _build_bodies(
        title=kind_label,
        intro=intro,
        meta=meta,
        tenant=tenant,
        extra=preview,
        cta_label="Ouvrir le dossier de recouvrement",
    )
    return _send_email(
        tenant=tenant,
        prefs=prefs,
        kind=NotificationLog.Kind.COLLECTION_DIALOGUE,
        subject=subject,
        recipients=recipients,
        text_body=text,
        html_body=html,
    )
