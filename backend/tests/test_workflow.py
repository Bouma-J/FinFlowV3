"""Test du moteur de workflow (approbation d'un dossier)."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.accounts.models import Delegation, User
from apps.credits.models import CreditApplication, FinancialAnalysis
from apps.credits.services import submit_application
from apps.common.tenancy import tenant_context
from apps.workflow.models import (
    ApprovalCondition,
    ApprovalStep,
    ApprovalTask,
    WorkflowDefinition,
    WorkflowInstance,
)
from apps.workflow.services import (
    WorkflowError,
    lift_condition,
    process_decision,
    user_can_act,
    validate_condition,
)

pytestmark = pytest.mark.django_db


def _ready_application(tenant, client, product, *, reference, submitter=None):
    application = CreditApplication.objects.create(
        tenant=tenant,
        reference=reference,
        client=client,
        product=product,
        purpose_type="CONSUMPTION",
        amount_requested=Decimal("500000"),
        duration_months=12,
        risk_level=1,
        submitted_by=submitter,
    )
    FinancialAnalysis.objects.create(
        tenant=tenant,
        application=application,
        is_reference=True,
        recommendation=FinancialAnalysis.Recommendation.FAVORABLE,
        salary_income=Decimal("300000"),
        client_type=getattr(client, "client_type", "") or "INDIVIDUAL",
    )
    return application


def test_sla_batch_advances_beyond_recent_alerts(tenant_a, product_a, client_a, monkeypatch):
    from django.contrib.contenttypes.models import ContentType
    from apps.notifications.models import NotificationLog
    from apps.notifications.services import notify_sla_breach
    from apps.workflow.tasks import flag_sla_breaches

    now = timezone.now()
    role = Group.objects.create(name="Recette délais")
    from django.contrib.auth.models import Permission
    recipient = User.objects.create(username="recette_delais", tenant=tenant_a, email="workflow@example.test", data_scope="TENANT")
    recipient.user_permissions.add(Permission.objects.get(codename="view_creditapplication"))
    recipient.groups.add(role)
    with tenant_context(tenant_a.id):
        wf = WorkflowDefinition.objects.create(tenant=tenant_a, code="DELAIS", version=1)
        step = ApprovalStep.objects.create(tenant=tenant_a, definition=wf, name="Décision", order=1, required_group=role)
        app = _ready_application(tenant_a, client_a, product_a, reference="DELAIS")
        instance = WorkflowInstance.objects.create(tenant=tenant_a, definition=wf,
            content_type=ContentType.objects.get_for_model(app), object_id=app.pk)
        old = ApprovalTask.objects.bulk_create([ApprovalTask(tenant=tenant_a, step=step, instance=instance,
            due_at=now - timedelta(days=2)) for _ in range(200)])
        NotificationLog.objects.bulk_create([NotificationLog(tenant=tenant_a, approval_task_id=row.pk,
            kind="STEP", status="SENT", subject="[FIN_FLOW] Délai dépassé — dossier précédent") for row in old])
        pending = ApprovalTask.objects.create(tenant=tenant_a, step=step, instance=instance, due_at=now - timedelta(days=1))
    sent = []
    monkeypatch.setattr("apps.notifications.services.send_email_for_tenant", lambda **kw: sent.append(kw["recipients"]))
    assert flag_sla_breaches() == 1
    assert flag_sla_breaches() == 0
    assert notify_sla_breach(pending) is None
    assert sent == [[recipient.email]]


def test_single_step_approval(tenant_a, product_a, client_a):
    role = Group.objects.create(name="Validateur A")
    validator = User.objects.create(username="val_a", tenant=tenant_a)
    validator.groups.add(role)

    submitter = User.objects.create(username="sub_a", tenant=tenant_a)

    with tenant_context(tenant_a.id):
        definition = WorkflowDefinition.objects.create(
            tenant=tenant_a, code="WF", version=1, is_active=True
        )
        ApprovalStep.objects.create(
            tenant=tenant_a, definition=definition, name="Validation",
            order=1, required_group=role, sla_hours=24,
            step_kind=ApprovalStep.StepKind.DECISIONAL,
        )
        application = _ready_application(
            tenant_a, client_a, product_a, reference="D1", submitter=submitter,
        )

        submit_application(application, submitter)
        application.refresh_from_db()
        assert application.status == CreditApplication.Status.IN_APPROVAL

        task = ApprovalTask.objects.get(instance__object_id=application.id)
        process_decision(
            task, validator, ApprovalTask.Status.APPROVED,
            opinion=ApprovalTask.Opinion.FAVORABLE,
        )

        application.refresh_from_db()
        assert application.status == CreditApplication.Status.APPROVED


def test_self_validation_blocked(tenant_a, product_a, client_a):
    role = Group.objects.create(name="Validateur B")
    user = User.objects.create(username="val_b", tenant=tenant_a)
    user.groups.add(role)

    with tenant_context(tenant_a.id):
        definition = WorkflowDefinition.objects.create(
            tenant=tenant_a, code="WF2", version=1, is_active=True
        )
        ApprovalStep.objects.create(
            tenant=tenant_a, definition=definition, name="Validation",
            order=1, required_group=role, sla_hours=24,
            step_kind=ApprovalStep.StepKind.DECISIONAL,
        )
        application = _ready_application(
            tenant_a, client_a, product_a, reference="D2",
        )
        submit_application(application, user)
        task = ApprovalTask.objects.get(instance__object_id=application.id)

        with pytest.raises(WorkflowError):
            process_decision(
                task, user, ApprovalTask.Status.APPROVED,
                opinion=ApprovalTask.Opinion.FAVORABLE,
            )


def test_reserve_blocks_final_approval(tenant_a, product_a, client_a):
    role = Group.objects.create(name="Validateur C")
    validator = User.objects.create(username="val_c", tenant=tenant_a)
    validator.groups.add(role)
    submitter = User.objects.create(username="sub_c", tenant=tenant_a)

    with tenant_context(tenant_a.id):
        definition = WorkflowDefinition.objects.create(
            tenant=tenant_a, code="WF3", version=1, is_active=True
        )
        ApprovalStep.objects.create(
            tenant=tenant_a, definition=definition, name="Comité",
            order=1, required_group=role, sla_hours=24,
            step_kind=ApprovalStep.StepKind.DECISIONAL,
        )
        application = _ready_application(
            tenant_a, client_a, product_a, reference="D3", submitter=submitter,
        )
        submit_application(application, submitter)
        task = ApprovalTask.objects.get(instance__object_id=application.id)

        process_decision(
            task, validator, ApprovalTask.Status.APPROVED,
            opinion=ApprovalTask.Opinion.FAVORABLE_SOUS_RESERVE,
            reserves=["Fournir garantie complémentaire"],
        )

        application.refresh_from_db()
        assert application.status == CreditApplication.Status.IN_APPROVAL
        instance = WorkflowInstance.objects.get(object_id=application.id)
        assert instance.status == WorkflowInstance.Status.AWAITING_CONDITIONS

        condition = ApprovalCondition.objects.get(application=application)
        lift_condition(condition, submitter, comment="Garantie fournie")
        validate_condition(condition, validator, comment="Conforme")

        application.refresh_from_db()
        assert application.status == CreditApplication.Status.APPROVED


def test_submit_requires_validated_kyc(tenant_a, product_a, client_a):
    from apps.clients.models import Client

    client_a.kyc_status = Client.KycStatus.PENDING
    client_a.save(update_fields=["kyc_status"])
    submitter = User.objects.create(username="sub_kyc", tenant=tenant_a)

    with tenant_context(tenant_a.id):
        WorkflowDefinition.objects.create(
            tenant=tenant_a, code="WF_KYC", version=1, is_active=True
        )
        application = _ready_application(
            tenant_a, client_a, product_a, reference="D_KYC", submitter=submitter,
        )
        with pytest.raises(WorkflowError, match="KYC"):
            submit_application(application, submitter)


def test_submit_rejects_amount_outside_product_bounds(tenant_a, product_a, client_a):
    submitter = User.objects.create(username="sub_bounds", tenant=tenant_a)

    with tenant_context(tenant_a.id):
        WorkflowDefinition.objects.create(
            tenant=tenant_a, code="WF_BOUNDS", version=1, is_active=True
        )
        application = CreditApplication.objects.create(
            tenant=tenant_a,
            reference="D_BOUNDS",
            client=client_a,
            product=product_a,
            amount_requested=Decimal("50"),  # < amount_min 1000
            duration_months=12,
            risk_level=1,
            submitted_by=submitter,
        )
        FinancialAnalysis.objects.create(
            tenant=tenant_a, application=application, is_reference=True,
        )
        with pytest.raises(WorkflowError, match="minimum"):
            submit_application(application, submitter)


def test_delegation_allows_user_can_act(tenant_a):
    role = Group.objects.create(name="Comité délégation")
    delegator = User.objects.create(username="delegator", tenant=tenant_a)
    delegator.groups.add(role)
    delegate = User.objects.create(username="delegate", tenant=tenant_a)
    outsider = User.objects.create(username="outsider", tenant=tenant_a)

    today = timezone.localdate()
    Delegation.objects.create(
        delegator=delegator,
        delegate=delegate,
        start_date=today - timedelta(days=1),
        end_date=today + timedelta(days=7),
        is_active=True,
    )

    with tenant_context(tenant_a.id):
        definition = WorkflowDefinition.objects.create(
            tenant=tenant_a, code="WF_DEL", version=1, is_active=True
        )
        step = ApprovalStep.objects.create(
            tenant=tenant_a,
            definition=definition,
            name="Comité",
            order=1,
            required_group=role,
            sla_hours=24,
        )

    assert user_can_act(delegator, step) is True
    assert user_can_act(delegate, step) is True
    assert user_can_act(outsider, step) is False


def test_apply_proposed_amount_updates_workflow_instance(
    tenant_a, product_a, client_a,
):
    from django.contrib.contenttypes.models import ContentType

    from apps.workflow.services import _apply_proposed_amount

    with tenant_context(tenant_a.id):
        definition = WorkflowDefinition.objects.create(
            tenant=tenant_a, code="WF_AMT", version=1, is_active=True
        )
        application = CreditApplication.objects.create(
            tenant=tenant_a,
            reference="D-AMT",
            client=client_a,
            product=product_a,
            amount_requested=Decimal("15000000"),
            duration_months=12,
            risk_level=1,
        )
        instance = WorkflowInstance.objects.create(
            tenant=tenant_a,
            definition=definition,
            content_type=ContentType.objects.get_for_model(CreditApplication),
            object_id=application.id,
            amount=application.amount_requested,
            risk_level=1,
        )
        _apply_proposed_amount(instance, Decimal("5000000"))
        instance.refresh_from_db()
        application.refresh_from_db()
        assert instance.amount == Decimal("5000000")
        assert application.amount_proposed == Decimal("5000000")


def test_amount_revision_restarts_applicable_circuit_and_sets_voted_amount(tenant_a, product_a, client_a):
    role = Group.objects.create(name="Validateur révision")
    validator = User.objects.create(username="revision_val", tenant=tenant_a)
    validator.groups.add(role)
    submitter = User.objects.create(username="revision_sub", tenant=tenant_a)
    with tenant_context(tenant_a.pk):
        first = WorkflowDefinition.objects.create(
            code="LOCAL", name="Agence", tenant=tenant_a, max_amount=Decimal("500000"),
        )
        second = WorkflowDefinition.objects.create(
            code="HIGH", name="Filiale", tenant=tenant_a, min_amount=Decimal("500000.01"),
        )
        for definition in (first, second):
            ApprovalStep.objects.create(tenant=tenant_a, definition=definition, name="Accord",
                                        order=1, required_group=role, step_kind="DECISIONAL")
        application = _ready_application(tenant_a, client_a, product_a, reference="WF-REV", submitter=submitter)
        application.amount_approved = Decimal("900000")
        application.save(update_fields=["amount_approved"])
        original = submit_application(application, submitter)
        proposed = Decimal("600000")
        delegate = User.objects.create(username="revision_adj", tenant=tenant_a)
        today = timezone.localdate()
        Delegation.objects.create(
            delegator=validator, delegate=delegate, is_active=True, max_amount=Decimal("550000"),
            start_date=today, end_date=today + timedelta(days=2),
        )
        with pytest.raises(WorkflowError, match="habilité.*montant proposé"):
            process_decision(original.tasks.get(), delegate, "APPROVED", proposed_amount=proposed, opinion="FAVORABLE")
        assert original.tasks.get().status == "PENDING"
        replacement = process_decision(original.tasks.get(), validator, "APPROVED",
                                       proposed_amount=proposed, opinion="FAVORABLE")
        original.refresh_from_db()
        assert original.status == "RETURNED"
        assert original.tasks.get().status == "RETURNED"
        assert original.amount == Decimal("500000")
        assert replacement.definition == second
        assert replacement.status == "IN_PROGRESS"
        application.refresh_from_db()
        assert application.status == "IN_APPROVAL"
        process_decision(replacement.tasks.get(), validator, "APPROVED", opinion="FAVORABLE")
        application.refresh_from_db()
        assert application.amount_approved == proposed
        assert application.status == "APPROVED"


def test_reserved_then_returned_cycle_is_archived_after_new_approval(tenant_a, product_a, client_a):
    from apps.workflow.services import has_pending_conditions

    role = Group.objects.create(name="Validation réexamen")
    validator = User.objects.create(username="reserve_val", tenant=tenant_a)
    validator.groups.add(role)
    submitter = User.objects.create(username="reserve_sub", tenant=tenant_a)
    with tenant_context(tenant_a.pk):
        definition = WorkflowDefinition.objects.create(code="REEXAM", tenant=tenant_a)
        for order, kind in [(1, "CONSULTATIVE"), (2, "DECISIONAL")]:
            ApprovalStep.objects.create(tenant=tenant_a, definition=definition, name=kind,
                                        order=order, required_group=role, step_kind=kind, allow_return=True)
        application = _ready_application(tenant_a, client_a, product_a, reference="WF-REEXAM", submitter=submitter)
        original = submit_application(application, submitter)
        process_decision(original.tasks.get(), validator, "APPROVED", opinion="FAVORABLE_SOUS_RESERVE",
                         reserves=["Justifier le stock"])
        process_decision(original.tasks.get(status="PENDING"), validator, "RETURNED", return_to_submitter=True,
                         comment="Modifier le plan de financement.")
        application.refresh_from_db()
        replacement = submit_application(application, submitter)
        for order in (1, 2):
            process_decision(replacement.tasks.get(step__order=order), validator, "APPROVED", opinion="FAVORABLE")
        application.refresh_from_db()
        assert application.status == "APPROVED"
        assert not has_pending_conditions(application)
        with pytest.raises(WorkflowError, match="circuit clos"):
            lift_condition(ApprovalCondition.objects.get(application=application), submitter)


@pytest.mark.parametrize("independent_verifier", [False, True])
def test_conditions_follow_their_stage_and_record_evidence(tenant_a, product_a, client_a, independent_verifier):
    from django.contrib.auth.models import Permission
    from django.contrib.contenttypes.models import ContentType
    from apps.documents.models import Document, DocumentCategory
    from apps.workflow.services import has_pending_conditions

    role = Group.objects.create(name="Comité des réserves")
    validator = User.objects.create(username="stages_val", tenant=tenant_a)
    validator.groups.add(role)
    officer = User.objects.create(username="stages_agent", tenant=tenant_a)
    with tenant_context(tenant_a.pk):
        from apps.credits.models import CreditInstructionPolicy
        CreditInstructionPolicy.objects.create(tenant=tenant_a, require_verified_documents=True,
                                               require_independent_document_verifier=independent_verifier)
        definition = WorkflowDefinition.objects.create(code="STAGES", tenant=tenant_a)
        ApprovalStep.objects.create(tenant=tenant_a, definition=definition, name="Décision",
                                    order=1, required_group=role, step_kind="DECISIONAL")
        app = _ready_application(tenant_a, client_a, product_a, reference="WF-STAGES", submitter=officer)
        cycle = submit_application(app, officer)
        process_decision(cycle.tasks.get(), validator, "APPROVED", opinion="FAVORABLE_SOUS_RESERVE", reserves=[
            {"description": "Apport", "stage": "DISBURSEMENT", "expected_evidence": "Reçu de versement",
             "due_date": "2027-02-01"},
            {"description": "Visite après installation", "stage": "MONITORING", "expected_evidence": "Photo si disponible", "evidence_required": False},
        ])
        app.refresh_from_db()
        assert app.status == "APPROVED" and has_pending_conditions(app)
        assert app.approval_snapshot["approval_cycle"] == str(cycle.pk)
        assert {row["stage"] for row in app.approval_snapshot["approval_conditions"]} == {"MONITORING", "DISBURSEMENT"}
        before = app.approval_conditions.get(stage="DISBURSEMENT")
        assert before.responsible == officer and before.due_date.isoformat() == "2027-02-01"
        document = Document.objects.create(
            tenant=tenant_a, category=DocumentCategory.objects.create(tenant=tenant_a, code="APPORT", label="Apport"),
            content_type=ContentType.objects.get_for_model(app), object_id=app.pk, name="Reçu", file="recette/recu.pdf", uploaded_by=officer,
        )
        assert before.evidence_required
        with pytest.raises(WorkflowError, match="obligatoire"):
            lift_condition(before, officer)
        with pytest.raises(WorkflowError, match="habilitation documentaire"):
            lift_condition(before, officer, evidence_document_id=document.pk)
        document_permission = Permission.objects.get(codename="view_document", content_type__app_label="documents")
        for actor in (officer, validator):
            actor.user_permissions.add(document_permission)
            actor.data_scope = "TENANT"
            actor.save(update_fields=["data_scope"])
        officer, validator = User.objects.get(pk=officer.pk), User.objects.get(pk=validator.pk)
        with pytest.raises(WorkflowError, match="vérifiée"):
            lift_condition(before, officer, evidence_document_id=document.pk)
        Document.objects.filter(pk=document.pk).update(verification_status="VERIFIED", verified_by=officer)
        if independent_verifier:
            with pytest.raises(WorkflowError, match="vérifiée"):
                lift_condition(before, officer, evidence_document_id=document.pk)
            Document.objects.filter(pk=document.pk).update(verified_by=validator)
        lift_condition(before, officer, evidence_document_id=document.pk)
        Document.objects.filter(pk=document.pk).update(version=2, last_file_author=officer)
        with pytest.raises(WorkflowError, match="version"):
            validate_condition(before, validator)
        from apps.workflow.services import return_lift
        return_lift(before, validator, comment="Présenter la nouvelle version.")
        lift_condition(before, officer, evidence_document_id=document.pk)
        from datetime import timedelta
        from django.utils import timezone
        Document.objects.filter(pk=document.pk).update(expiry_date=timezone.localdate() - timedelta(days=1))
        with pytest.raises(WorkflowError, match="valide"):
            validate_condition(before, validator)
        Document.objects.filter(pk=document.pk).update(expiry_date=None)
        validate_condition(before, validator)
        before.refresh_from_db()
        assert before.evidence_document == document
        from apps.workflow.services import unproven_setup_conditions
        from apps.credits.instruction_policy import get_instruction_policy
        policy = get_instruction_policy(tenant_a.pk, application=app)
        assert unproven_setup_conditions(app, policy) == []
        ApprovalCondition.objects.filter(pk=before.pk).update(evidence_document=None)
        assert unproven_setup_conditions(app, policy) == ["Apport"]
        ApprovalCondition.objects.filter(pk=before.pk).update(evidence_document=document)
        assert not has_pending_conditions(app)
        after = app.approval_conditions.get(stage="MONITORING")
        lift_condition(after, officer)
        assert validate_condition(after, validator).status == "VALIDATED"
        from apps.credits.dossier_pdf import _collect, build_dossier_pdf

        reader = User.objects.create(username="stages_lecture", tenant=tenant_a, data_scope="TENANT")
        reader.user_permissions.add(
            Permission.objects.get(content_type__app_label="credits", codename="view_creditapplication"),
            Permission.objects.get(content_type__app_label="workflow", codename="view_approvalcondition"),
        )
        printed_conditions = str(_collect(app, reader)["conditions"])
        assert "Avant mise en place" in printed_conditions
        assert "Pièce obligatoire" in printed_conditions
        assert "Pièce facultative" in printed_conditions
        assert "Pièce présentée" not in printed_conditions
        from rest_framework.test import APIClient

        api = APIClient()
        api.force_authenticate(reader)
        detail = f"/api/v1/approval-conditions/{before.pk}/"
        assert api.get(detail).data["evidence_document"] is None
        reader.user_permissions.add(document_permission)
        reader = User.objects.get(pk=reader.pk)
        api.force_authenticate(reader)
        visible = api.get(detail).data
        assert str(visible["evidence_document"]) == str(document.pk)
        assert visible["evidence_document_display"] == "Reçu"
        printed_conditions = str(_collect(app, reader)["conditions"])
        assert "Pièce présentée : Reçu" in printed_conditions
        assert visible["evidence_version"] == 2
        assert "Version présentée : 2" in printed_conditions
        assert build_dossier_pdf(app, reader).startswith(b"%PDF")


@pytest.mark.parametrize("divergence_reason", ["", "Plafond d’engagement atteint depuis l’avis favorable."])
def test_credit_rejection_preserves_prior_advice_and_requires_active_tenant_reason(tenant_a, tenant_b, product_a, client_a, divergence_reason):
    from apps.catalog.models import RejectReason
    from django.contrib.auth.models import Permission
    from rest_framework.test import APIClient

    with tenant_context(tenant_a.pk):
        role = Group.objects.create(name="Avis et décision")
        validator = User.objects.create(username="decision_rejet", tenant=tenant_a, data_scope="TENANT")
        validator.groups.add(role)
        validator.user_permissions.add(Permission.objects.get(codename="view_creditapplication", content_type__app_label="credits"))
        officer = User.objects.create(username="agent_rejet", tenant=tenant_a)
        wf = WorkflowDefinition.objects.create(tenant=tenant_a, code="WF-REJET")
        for order, kind in ((1, "CONSULTATIVE"), (2, "DECISIONAL")):
            ApprovalStep.objects.create(tenant=tenant_a, definition=wf, required_group=role, order=order, step_kind=kind)
        app = _ready_application(tenant_a, client_a, product_a, reference="REJET", submitter=officer)
        cycle = submit_application(app, officer)
        process_decision(cycle.tasks.get(step__order=1), validator, "APPROVED", opinion="FAVORABLE")
        task = cycle.tasks.get(step__order=2)
        active = RejectReason.objects.create(tenant=tenant_a, code="RISQUE", label="Risque")
        other = RejectReason.all_tenants.create(tenant=tenant_b, code="AUTRE", label="Autre")
        inactive = RejectReason.objects.create(tenant=tenant_a, code="HIST", label="Ancien", is_active=False)
        for invalid in (None, inactive, other):
            with pytest.raises(WorkflowError, match="motif de rejet actif"):
                process_decision(task, validator, "REJECTED", comment="Rejet motivé", reject_reason=invalid)
        with pytest.raises(WorkflowError, match="Justifiez séparément"):
            process_decision(task, validator, "REJECTED", comment="Rejet motivé", opinion="FAVORABLE", reject_reason=active)
        api = APIClient()
        api.force_authenticate(validator)
        payload = {"decision": "REJECTED", "comment": "Rejet motivé", "reject_reason": str(active.pk)}
        if divergence_reason:
            payload.update(opinion="FAVORABLE", opinion_divergence_reason=divergence_reason)
        response = api.post(f"/api/v1/approval-tasks/{task.pk}/decide/", payload, format="json")
        assert response.status_code == 200, response.data
        task.refresh_from_db()
        assert task.reject_reason == active and task.opinion == payload.get("opinion", "DEFAVORABLE")
        if divergence_reason:
            assert task.decision_snapshot["opinion_divergence"] == {
                "opinion": "FAVORABLE", "decision": "REJECTED", "reason": divergence_reason,
            }
            assert divergence_reason in task.decision_comment
            history = api.get(f"/api/v1/credit-applications/{app.pk}/timeline/").data["results"]
            rejection = next(row for row in history if row["kind"] == "DECISION" and row["event"] == "REJECTED")
            assert rejection["opinion_divergence"] == task.decision_snapshot["opinion_divergence"]
        assert cycle.tasks.get(step__order=1).opinion == "FAVORABLE"
