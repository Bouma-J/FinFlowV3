"""Rapprocher une transmission Perfect avant de comptabiliser le prêt."""
from datetime import date
from decimal import Decimal, InvalidOperation
import json

from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone
from django.db import transaction

from apps.audit.events import log_workflow_event
from apps.credits.models import CreditApplication, Loan
from apps.credits.services import apply_cbs_disbursement_refs_to_application, book_confirmed_loan


FAILED = {"FAILED", "FAILURE", "REJECTED", "REFUSED", "DECLINED", "CANCELLED", "REFUSE", "ECHEC"}
FUNDED = {"DEBLOQUE", "DÉBLOQUÉ", "DISBURSED", "FUNDED"}
PENDING_STATES = {"CBS_PENDING", "CBS_REVIEW", "CBS_DECLINED"}


def outcome(body):
    signals = {str(body.get(key) or "").strip().upper() for key in ("status", "context")}
    code = str(body.get("responseCode") or "")
    if signals & FAILED or (code.isdecimal() and int(code) >= 400):
        return "FAILED"
    if signals & FUNDED:
        return "FUNDED"
    return "RECEIVED"


def mark(application, status, reason, user=None):
    state = application.cbs_settlement
    changed = application.status != status or state.get("reason") != reason
    state["reason"] = reason
    application.status = status
    application.save(update_fields=["cbs_settlement", "status", "updated_at"])
    if changed:
        log_workflow_event(application, status, user=user, detail=reason)
    return application


def normalized_refs(application, body):
    return {
        "raw": body,
        "external_id": application.cbs_settlement.get("external_id") or str(application.pk),
        "num_contrat": body.get("numContrat") or application.cbs_contract_number,
        "num_demande": body.get("numDemande") or application.cbs_demande_number,
        "ref_demande": body.get("refDemande") or application.cbs_demande_ref,
    }


def restore_schedule(application):
    plan = dict(application.cbs_settlement["plan"])
    plan["first_due"] = date.fromisoformat(plan["first_due"])
    plan["schedule"] = [dict(row, due_date=date.fromisoformat(row["due_date"])) for row in plan["schedule"]]
    return plan


def execute_real(application, connector, plan, start_date, user):
    """Réserver durablement la transmission avant tout effet bancaire."""
    from .disbursement import (
        build_credit_disbursement_payload, payload_fingerprint, submission_attempts,
        submit_credit_to_cbs, target_fingerprint,
    )
    from .services import CoreBankingError
    from apps.credits.services import _assert_disbursement_prerequisites
    from apps.credits.setup_authorization import assert_setup_authorization
    from apps.credits.simulation import prepare_setup_schedule
    from apps.workflow.services import WorkflowError

    with transaction.atomic():
        locked = CreditApplication.objects.select_for_update().get(pk=application.pk)
        if locked.status in PENDING_STATES:
            return locked
        if locked.status == "DISBURSED":
            return Loan.objects.get(application=locked)
        if locked.status != application.status:
            raise WorkflowError("Le dossier a changé depuis le début de l'exécution.")
        _assert_disbursement_prerequisites(locked, funding_on=start_date)
        assert_setup_authorization(locked, user=user)
        if locked.setup_authorization != application.setup_authorization:
            raise WorkflowError("L'autorisation de décaissement a changé.")
        try:
            payload = build_credit_disbursement_payload(locked, connector=connector)
        except CoreBankingError as exc:
            raise WorkflowError(str(exc)) from exc
        # Le plan préalable doit encore être celui des conditions verrouillées.
        if prepare_setup_schedule(locked, start_date) != plan:
            raise WorkflowError("L'échéancier du dossier a changé avant sa transmission.")
        from apps.credits.fees import build_fees_breakdown
        fees = build_fees_breakdown(locked)
        locked.cbs_settlement = {
            "plan": json.loads(json.dumps(plan, cls=DjangoJSONEncoder)),
            "start_date": start_date.isoformat(), "executor_id": str(user.pk),
            "connector_id": str(connector.pk), "external_id": payload["externalId"],
            "wire_currency": payload["codeDevise"], "periods": payload["nombreEcheance"],
            "charges": {"fees": fees["total"], "net": fees["net_after_fees"]},
            "payload_fingerprint": payload_fingerprint(payload), "destination": target_fingerprint(connector),
            "authorization": locked.setup_authorization.get("authorized_at"),
        }
        previous = submission_attempts(locked).first()
        if previous:
            if previous.connector_id != connector.pk or previous.request_payload != payload:
                locked.cbs_settlement.pop("plan")
            return mark(locked, "CBS_REVIEW", "Une transmission antérieure doit être rapprochée.", user)
        mark(locked, "CBS_PENDING", "Transmission réservée. En attente de confirmation du versement.", user)

    try:
        result = submit_credit_to_cbs(locked, connector=connector)
    except CoreBankingError:
        result = None
    with transaction.atomic():
        locked = CreditApplication.objects.select_for_update().get(pk=application.pk)
        if result:
            return settle(locked, result.get("raw") or {})
        attempt = submission_attempts(locked).filter(connector=connector).first()
        if attempt and attempt.response_payload.get("funding_outcome") == "FAILED":
            return settle(locked, {"status": "FAILED"})
        if locked.status != "CBS_PENDING":
            return Loan.objects.get(application=locked) if locked.status == "DISBURSED" else locked
        return mark(locked, "CBS_REVIEW", "Transmission incertaine. Vérifiez le mouvement dans le CBS.", user)


def conflicting_evidence(application, loan, body):
    state = application.cbs_settlement
    mismatch = any(
        body.get(key) and value and str(body[key]).strip() != str(value)
        for key, value in (("externalId", state.get("external_id")),
                           ("numDemande", application.cbs_demande_number),
                           ("numContrat", application.cbs_contract_number),
                           ("refDemande", application.cbs_demande_ref))
    )
    if body.get("montant") is not None:
        try:
            mismatch |= Decimal(str(body["montant"])) != Decimal(str((state.get("plan") or {}).get("principal", loan.principal if loan else 0)))
        except (InvalidOperation, ValueError):
            mismatch = True
    mismatch |= bool(body.get("codeDevise") and str(body["codeDevise"]) not in {
        str(application.currency), str(state.get("wire_currency"))
    })
    if "nombreEcheance" in body and state.get("periods") is not None:
        mismatch |= str(body["nombreEcheance"]) != str(state["periods"])
    plan = state.get("plan") or {}
    if plan:
        for key, expected in (("datePremiereEcheance", plan["first_due"]),
                              ("dateDerniereEcheance", plan["schedule"][-1]["due_date"])):
            if body.get(key):
                mismatch |= str(body[key])[:10] != expected
    if outcome(body) == "FUNDED" and body.get("dateOperation"):
        expected = state.get("start_date") or (loan.disbursed_at.isoformat() if loan else None)
        if expected:
            mismatch |= str(body["dateOperation"])[:10] != expected
    return mismatch


def confirmed_terms_match(state, body):
    """Only book on affirmative evidence of the actual cash flows and payment plan."""
    plan = state.get("plan") or {}
    charges = state.get("charges")
    rows = body.get("datas")
    if not plan or not charges or not isinstance(rows, list) or len(rows) != len(plan["schedule"]):
        return False
    required = ("montant", "codeDevise", "nombreEcheance", "dateOperation")
    if any(body.get(k) in (None, "") for k in required):
        return False
    try:
        if (Decimal(str(body.get("montantNetVerse"))) != Decimal(charges["net"])
                or Decimal(str(body.get("totalFraisPreleves"))) != Decimal(charges["fees"])):
            return False
        for bank, approved in zip(rows, plan["schedule"]):
            if not isinstance(bank, dict) or str(bank.get("date"))[:10] != str(approved["due_date"]):
                return False
            for src, dst in (("montantCapital", "principal"), ("montantInteret", "interest"),
                             ("montantEpargne", "savings"), ("montantTotal", "total")):
                expected = Decimal(str(approved.get(dst, 0)))
                if src == "montantEpargne" and src not in bank and not expected:
                    continue
                if Decimal(str(bank.get(src))) != expected:
                    return False
    except (InvalidOperation, ValueError, TypeError):
        return False
    return True


def settle(application, body, *, manual=False):
    """Appelé sous verrou dossier. Un accusé technique seul ne matérialise aucun prêt."""
    from apps.accounts.models import User

    state = application.cbs_settlement or {}
    application.cbs_settlement = state
    loan = Loan.all_tenants.select_for_update().filter(application=application).first()
    event = outcome(body)
    if not state.get("plan") and loan is None and not manual:
        return mark(application, "CBS_REVIEW", "Transmission historique sans conditions d'exécution conservées.")
    if event == "RECEIVED" and application.status in {"DISBURSED", "CBS_REVIEW", "CBS_DECLINED"}:
        return loan if application.status == "DISBURSED" and loan else application
    if application.status == "CBS_REVIEW" and not manual:
        return application
    if application.status == "CBS_DECLINED" and event == "FAILED":
        return application
    mismatch = conflicting_evidence(application, loan, body)
    conflicting = ((event == "FAILED" and loan is not None)
                   or (event == "FUNDED" and application.status == "CBS_DECLINED"))
    if (mismatch or conflicting) and not manual:
        if loan and loan.status == Loan.Status.ACTIVE:
            loan.status = Loan.Status.CBS_REVIEW
            loan.save(update_fields=["status", "updated_at"])
        return mark(application, "CBS_REVIEW", "Informations CBS contradictoires. Vérifiez le mouvement de fonds.")

    refs = normalized_refs(application, body)
    # La date d'un accusé de réception peut être une simple date de saisie.
    if event != "FUNDED":
        refs["raw"] = {key: value for key, value in body.items() if key != "dateOperation"}
    updates = apply_cbs_disbursement_refs_to_application(application, refs)
    if updates:
        application.save(update_fields=[*updates, "updated_at"])
    if event == "FAILED":
        return mark(application, "CBS_DECLINED", "Le CBS a refusé le décaissement.")
    if event != "FUNDED":
        return mark(application, "CBS_PENDING", "Demande reçue. En attente de confirmation du versement.")
    if not manual and loan is None and not confirmed_terms_match(state, body):
        return mark(application, "CBS_REVIEW", "Fonds signalés. Rapprochez le montant net versé, les frais et chaque échéance avec le décompte bancaire.")
    if loan:
        if not manual and any(key in body for key in ("datas", "montantNetVerse", "totalFraisPreleves")) and not confirmed_terms_match(state, body):
            if loan.status == Loan.Status.ACTIVE:
                loan.status = Loan.Status.CBS_REVIEW
                loan.save(update_fields=["status", "updated_at"])
            return mark(application, "CBS_REVIEW", "La confirmation reçue diffère des conditions du premier versement.")
        if loan.status == Loan.Status.CBS_REVIEW and not manual:
            return mark(application, "CBS_REVIEW", "Le prêt historique doit être rapproché.")
        loan.cbs_disbursement_status = "CONFIRMED"
        if not loan.cbs_disbursement_payload or confirmed_terms_match(state, body):
            loan.cbs_disbursement_payload = body
        loan.cbs_contract_number = application.cbs_contract_number
        loan.core_banking_reference = loan.cbs_contract_number or loan.core_banking_reference
        if loan.status == Loan.Status.CBS_REVIEW:
            loan.status = Loan.Status.ACTIVE
        loan.save(update_fields=["status", "cbs_disbursement_status", "cbs_disbursement_payload",
                                 "cbs_contract_number", "core_banking_reference", "updated_at"])
        if application.status != "DISBURSED":
            mark(application, "DISBURSED", "Versement rapproché avec le CBS.")
        return loan

    if not manual and not any((refs["num_contrat"], refs["num_demande"], refs["ref_demande"])):
        return mark(application, "CBS_REVIEW", "La confirmation du versement doit être rapprochée avec sa référence bancaire.")
    from apps.credits.simulation import reserved_setup_schedule
    try:
        booked, plan = reserved_setup_schedule(application)
    except ValueError as exc:
        return mark(application, "CBS_REVIEW", f"Échéancier réservé à rapprocher avant comptabilisation : {exc}")
    from apps.contracts.services import schedule_review_failures
    contract_issues = schedule_review_failures(application, funding_on=booked)
    if contract_issues:
        return mark(application, "CBS_REVIEW", "Échéancier contractuel à rapprocher avant comptabilisation. "
                    + " ".join(contract_issues))
    if not body.get("dateOperation") and timezone.localdate() != booked:
        return mark(application, "CBS_REVIEW", "La confirmation différée doit préciser la date de valeur.")
    if body.get("dateOperation"):
        try:
            effective = date.fromisoformat(str(body["dateOperation"])[:10])
        except ValueError:
            return mark(application, "CBS_REVIEW", "Date de valeur bancaire invalide.")
        if effective != booked:
            return mark(application, "CBS_REVIEW", "La date de valeur bancaire diffère de la date d'effet autorisée.")
    if not manual:
        from apps.credits.setup_authorization import review_is_current
        authorization = application.setup_authorization or {}
        if (authorization.get("status") != "AUTHORIZED" or authorization.get("authorized_at") != state.get("authorization")
                or not review_is_current(application)):
            return mark(application, "CBS_REVIEW", "Le dossier ou son autorisation a changé depuis l’envoi.")
    executor = User.objects.filter(pk=state["executor_id"]).first()
    if executor is None:
        return mark(application, "CBS_REVIEW", "L’exécutant de la transmission n’est plus identifiable.")
    return book_confirmed_loan(application, plan, booked, refs, "CBS", executor)


@transaction.atomic
def reconcile(application, user, *, document, funded, reference, operation_date, comment,
              principal=None, currency=None, first_due=None, maturity=None, payments=None, bank_loan_reference="",
              net_received=None, fees_charged=None, schedule_verified=False):
    from django.contrib.contenttypes.models import ContentType
    from apps.credits.setup_authorization import assert_actor
    from apps.documents.access import visible_documents
    from apps.documents.models import Document
    from apps.documents.verification import independent_verifier
    from apps.workflow.services import WorkflowError

    application = CreditApplication.objects.select_for_update().get(pk=application.pk)
    assert_actor(application, user, "credits.authorize_setup_creditapplication")
    if application.status not in PENDING_STATES:
        raise WorkflowError("Ce dossier ne présente aucun décaissement à rapprocher.")
    state = application.cbs_settlement
    executor = state.get("executor_id") or (application.setup_authorization or {}).get("executed_by")
    if str(user.pk) == executor:
        raise WorkflowError("Le rapprochement doit être validé par une autre personne que l’exécutant.")
    evidence = visible_documents(Document.objects.select_for_update(of=("self",)), application.tenant_id, user).filter(
        pk=document, content_type=ContentType.objects.get_for_model(application), object_id=application.pk,
        verification_status="VERIFIED",
    ).first()
    if (not evidence or not evidence.file or not evidence.sha256
            or not independent_verifier(evidence, evidence.verified_by_id)
            or evidence.verified_by_id == user.pk
            or (evidence.expiry_date and evidence.expiry_date < timezone.localdate())):
        raise WorkflowError("Choisissez un justificatif bancaire valide du dossier, vérifié par un autre utilisateur.")
    if operation_date > timezone.localdate():
        raise WorkflowError("La date de valeur bancaire ne peut pas être future.")
    loan = Loan.objects.filter(application=application).first()
    if loan and not funded:
        raise WorkflowError("Une mise en place existe déjà. Rapprochez sa régularisation comptable avant de constater l’absence de versement.")
    if funded:
        charges = state.get("charges")
        if not charges:
            from apps.credits.fees import build_fees_breakdown
            fees = build_fees_breakdown(application)
            charges = {"fees": fees["total"], "net": fees["net_after_fees"]}
        if (not schedule_verified or fees_charged is None or net_received is None or principal is None
                or fees_charged + net_received != principal
                or charges["fees"] is not None and fees_charged != Decimal(charges["fees"])
                or charges["net"] is not None and net_received != Decimal(charges["net"])):
            raise WorkflowError("Vérifiez le détail de chaque échéance, le montant net versé et les frais prélevés sur le justificatif bancaire.")
        known_refs = {x for x in (application.cbs_contract_number, application.cbs_demande_number,
                                  application.cbs_demande_ref) if x}
        if not bank_loan_reference or known_refs and bank_loan_reference not in known_refs:
            raise WorkflowError("La référence du crédit sur le relevé doit correspondre à celle du dossier CBS.")
        if loan:
            rows = loan.installments.order_by("number")
            last = rows.last()
            expected = (loan.principal, application.currency, loan.disbursed_at, loan.first_due_date,
                        last.due_date if last else None, rows.count())
        elif state.get("plan"):
            plan = restore_schedule(application)
            expected = (Decimal(plan["principal"]), application.currency, date.fromisoformat(state["start_date"]),
                        plan["first_due"], plan["schedule"][-1]["due_date"], len(plan["schedule"]))
        else:
            raise WorkflowError("Les conditions d'exécution à rapprocher sont manquantes.")
        if (principal, currency, operation_date, first_due, maturity, payments) != expected:
            raise WorkflowError("Le montant, la devise, la date de valeur ou les échéances bancaires diffèrent des conditions du dossier. Régularisez la divergence avant de confirmer.")
    decision = {
        "checked_by": str(user.pk), "checked_at": timezone.now().isoformat(),
        "document": str(evidence.pk), "sha256": evidence.sha256, "version": evidence.version,
        "funded": funded, "reference": reference, "date": operation_date.isoformat(), "comment": comment,
        "bank_loan_reference": bank_loan_reference, "principal": str(principal) if funded else None,
        "currency": currency, "first_due": first_due.isoformat() if funded else None,
        "maturity": maturity.isoformat() if funded else None, "payments": payments,
        "schedule_verified": schedule_verified if funded else None,
        "net_received": str(net_received) if funded else None, "fees_charged": str(fees_charged) if funded else None,
    }
    state["reconciliations"] = [*state.get("reconciliations", []), decision]
    application.save(update_fields=["cbs_settlement", "updated_at"])
    result = settle(application, {"status": "FUNDED" if funded else "FAILED",
                                  "dateOperation": operation_date.isoformat()}, manual=True)
    if funded and not isinstance(result, Loan):
        raise WorkflowError("Le versement ne peut pas être comptabilisé avec les conditions conservées.")
    if funded and not result.core_banking_reference:
        result.core_banking_reference = bank_loan_reference
        result.save(update_fields=["core_banking_reference", "updated_at"])
    log_workflow_event(application, "CBS_RECONCILED", user=user, detail=comment)
    return application
