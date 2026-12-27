"""Périmètre Mes validations : CA / chef d'agence / file / étape."""
from decimal import Decimal

import pytest
from django.contrib.contenttypes.models import ContentType
from rest_framework.test import APIClient

from apps.accounts.models import DataScope, User
from apps.accounts.services import (
    CHARGE_AFFAIRE_ROLE_NAME,
    CHEF_AGENCE_ROLE_NAME,
    CREDIT_COMMITTEE_GROUP_ROLE_NAME,
    FILIALE_ADMIN_ROLE_NAME,
    ensure_default_role_packs,
    get_or_create_tenant_role,
)
from apps.common.tenancy import tenant_context
from apps.credits.models import CreditApplication
from apps.tenants.models import Agency
from apps.workflow.models import (
    ApprovalStep,
    ApprovalTask,
    WorkflowDefinition,
    WorkflowInstance,
)

pytestmark = pytest.mark.django_db


def _auth(user, tenant):
    api = APIClient()
    api.force_authenticate(user)
    return api, {"HTTP_X_TENANT_ID": str(tenant.id), "HTTP_HOST": "localhost"}


def _role_user(tenant, username, role_name, *, agency=None):
    ensure_default_role_packs(tenant)
    group, _ = get_or_create_tenant_role(tenant, role_name)
    user = User.objects.create_user(
        username=username,
        password="x",
        tenant=tenant,
        agency=agency,
        data_scope=DataScope.AGENCY if agency else DataScope.TENANT,
        is_staff=True,
    )
    user.groups.add(group)
    if agency is not None:
        user.agencies.add(agency)
    return user, group


def _dossier(tenant, client, product, *, ref, agency, submitter, status="IN_APPROVAL"):
    return CreditApplication.objects.create(
        tenant=tenant,
        reference=ref,
        client=client,
        product=product,
        agency=agency,
        amount_requested=Decimal("1000000"),
        duration_months=12,
        status=status,
        created_by=submitter,
        submitted_by=submitter,
    )


def _task(tenant, target, group, code, *, committee=False):
    definition = WorkflowDefinition.objects.create(tenant=tenant, name=code, code=code)
    step = ApprovalStep.objects.create(
        tenant=tenant, definition=definition, name=code, order=1,
        required_group=group, committee_enabled=committee, step_kind="DECISIONAL",
    )
    instance = WorkflowInstance.objects.create(
        tenant=tenant, definition=definition, target=target, current_order=1, status="IN_PROGRESS",
        amount=getattr(target, "amount_requested", 0),
    )
    return ApprovalTask.objects.create(tenant=tenant, instance=instance, step=step)


def test_filiale_admin_queues_decisions_and_group_committee(tenant_a, client_a, product_a):
    from django.utils import timezone
    from apps.accounts.models import Delegation
    from apps.accounts.services import ensure_group_credit_committee_role

    with tenant_context(tenant_a.pk):
        admin, _ = _role_user(tenant_a, "local-admin", FILIALE_ADMIN_ROLE_NAME)
        submitter, local = _role_user(tenant_a, "local-reviewer", CHEF_AGENCE_ROLE_NAME)
        group_step_role, _ = get_or_create_tenant_role(tenant_a, CREDIT_COMMITTEE_GROUP_ROLE_NAME)
        group_member = User.objects.create(username="group-voter", is_group_level=True)
        group_member.groups.add(ensure_group_credit_committee_role())
        work = {}
        for code, owner, role in (("LOCAL", submitter, local), ("GROUPE", submitter, group_step_role), ("SOUMIS", admin, local)):
            application = _dossier(tenant_a, client_a, product_a, ref=code, agency=None, submitter=owner)
            work[code] = _task(tenant_a, application, role, code, committee=True)

    api, headers = _auth(admin, tenant_a)
    base = "/api/v1/approval-tasks/"
    send_back = {"decision": "RETURNED", "comment": "Compléter le dossier avant le prochain examen."}
    pending = api.get(base + "my_pending/", **headers)
    assert pending.status_code == 200, pending.content
    assert {row["id"] for row in pending.json()["results"]} == {str(work["LOCAL"].pk)}
    dashboard = api.get("/api/v1/reporting/dashboard/", {"live": 1}, **headers)
    assert dashboard.status_code == 200, dashboard.content
    assert dashboard.json()["workflow"]["my_pending_tasks"] == pending.json()["count"]
    for task in work.values():
        detail = api.get(base + "my_pending/", {"application": task.instance.object_id}, **headers)
        assert detail.json()["count"] == int(task == work["LOCAL"])
    rows = api.get(base + "my_dossiers/", {"queue": "all"}, **headers).json()["results"]
    assert {row["reference"]: row["is_actionable"] for row in rows} == {"LOCAL": True, "GROUPE": False, "SOUMIS": False}
    for code in ("GROUPE", "SOUMIS"):
        refused = api.post(f"{base}{work[code].pk}/decide/", send_back, **headers)
        assert refused.status_code == 400, refused.content
        assert ("habilité" if code == "GROUPE" else "soumis") in str(refused.json()["errors"])
        work[code].refresh_from_db()
        assert work[code].status == "PENDING"
    chosen = api.get(f"{base}{work['LOCAL'].pk}/committee_participants/", **headers)
    assert str(admin.pk) in {row["id"] for row in chosen.json()}
    group_api, group_headers = _auth(group_member, tenant_a)
    members = group_api.get(f"{base}{work['GROUPE'].pk}/committee_participants/", **group_headers)
    assert members.status_code == 200, members.content
    member_ids = {row["id"] for row in members.json()}
    assert str(group_member.pk) in member_ids and str(admin.pk) not in member_ids
    mandatory = work["GROUPE"]
    with tenant_context(tenant_a.pk):
        grantor = User.objects.create(username="local-group-member", tenant=tenant_a)
        grantor.groups.add(group_step_role)
        today = timezone.localdate()
        grant = Delegation.objects.create(
            delegator=grantor, delegate=admin, start_date=today, end_date=today, approval_required=False,
            max_amount=mandatory.instance.amount - 1,
        )
    group_filter = {"application": str(mandatory.instance.object_id)}
    assert api.get(base + "my_pending/", group_filter, **headers).json()["count"] == 0
    grant.max_amount = mandatory.instance.amount
    grant.save(update_fields=["max_amount"])
    assert api.get(base + "my_pending/", group_filter, **headers).json()["count"] == 1
    grant.is_active = False
    grant.save(update_fields=["is_active"])
    assert api.get(base + "my_pending/", group_filter, **headers).json()["count"] == 0
    declined = api.post(f"{base}{work['LOCAL'].pk}/decide/", {"decision": "APPROVED", "opinion": "FAVORABLE"}, **headers)
    assert declined.status_code == 400 and "exceptionnelle" in str(declined.data)
    for actor_api, actor_headers, code in ((api, headers, "LOCAL"), (group_api, group_headers, "GROUPE")):
        returned = actor_api.post(f"{base}{work[code].pk}/decide/", send_back, **actor_headers)
        assert returned.status_code == 200, returned.content
    work["LOCAL"].refresh_from_db()
    work["GROUPE"].refresh_from_db()
    assert "Intervention exceptionnelle (administration de la filiale)" in work["LOCAL"].decision_comment
    assert send_back["comment"] in work["LOCAL"].decision_comment
    assert work["GROUPE"].decision_comment == send_back["comment"]
    assert work["LOCAL"].decision_snapshot["authority_exception"]["reason"] == send_back["comment"]
    assert "authority_exception" not in work["GROUPE"].decision_snapshot
    history = api.get(base + "my_dossiers/", {"queue": "treated"}, **headers)
    assert "LOCAL" in {row["reference"] for row in history.json()["results"]}


def test_collateral_workflow_endpoints_respect_request_agencies(tenant_a, client_a):
    from django.contrib.auth.models import Permission
    from apps.guarantees.models import DationRequest, Guarantee, GuaranteeFormalizationRequest, GuaranteeReleaseRequest

    with tenant_context(tenant_a.pk):
        agency = Agency.objects.create(tenant=tenant_a, code="AA", name="Agence A")
        other = Agency.objects.create(tenant=tenant_a, code="AB", name="Agence B")
        reviewer, role = _role_user(tenant_a, "agency-reviewer", CHEF_AGENCE_ROLE_NAME, agency=agency)
        reviewer.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="workflow", codename__in=("view_workflowinstance", "view_approvaltask"),
        ))
        guarantee = Guarantee.objects.create(tenant=tenant_a, client=client_a, guarantee_type="PLEDGE", current_value=1000)
        visible, hidden = [], []
        for code, model, attrs in (
            ("ML", GuaranteeReleaseRequest, {"guarantee": guarantee}),
            ("DA", DationRequest, {"client": client_a}),
            ("FO", GuaranteeFormalizationRequest, {"guarantee": guarantee}),
        ):
            for branch, dest in ((agency, visible), (other, hidden)):
                ref = f"{code}-{branch.code}"
                process = model.objects.create(tenant=tenant_a, agency=branch, reference=ref, status="IN_APPROVAL", **attrs)
                dest.append(_task(tenant_a, process, role, ref))
    api, headers = _auth(reviewer, tenant_a)
    base = "/api/v1/approval-tasks/"
    pending = api.get(base + "my_pending/", **headers)
    assert pending.status_code == 200, pending.content
    assert {row["id"] for row in pending.json()["results"]} == {str(task.pk) for task in visible}
    rows = api.get(base + "my_dossiers/", {"queue": "actionable"}, **headers).json()["results"]
    assert {row["id"] for row in rows} == {str(task.instance.object_id) for task in visible}
    for task in hidden:
        assert api.get(f"/api/v1/workflow-instances/{task.instance_id}/", **headers).status_code == 404
        assert api.get(f"{base}{task.pk}/", **headers).status_code == 404
        assert api.post(f"{base}{task.pk}/decide/", {"decision": "RETURNED"}, **headers).status_code == 404
    reviewer.data_scope = DataScope.OWN
    reviewer.save(update_fields=["data_scope"])
    for task in hidden:
        process = task.instance.target
        process.created_by = reviewer
        process.save(update_fields=["created_by"])
        assert api.get(f"/api/v1/workflow-instances/{task.instance_id}/", **headers).status_code == 200
        refused = api.post(f"{base}{task.pk}/decide/", {"decision": "RETURNED", "comment": "À compléter."}, **headers)
        assert refused.status_code == 400, refused.content
        assert "initié" in str(refused.json()["errors"])
    assert api.get(base + "my_pending/", **headers).json()["count"] == 0
    assert api.get(f"{base}{visible[0].pk}/", **headers).status_code == 404


def test_my_dossiers_scopes_ca_chef_and_queue(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.id):
        ag_a = Agency.objects.create(tenant=tenant_a, code="VA", name="Val A")
        ag_b = Agency.objects.create(tenant=tenant_a, code="VB", name="Val B")
        ca, _ = _role_user(tenant_a, "ca_val", CHARGE_AFFAIRE_ROLE_NAME, agency=ag_a)
        chef, chef_group = _role_user(
            tenant_a, "chef_val", CHEF_AGENCE_ROLE_NAME, agency=ag_a
        )
        other_ca, _ = _role_user(
            tenant_a, "ca_other", CHARGE_AFFAIRE_ROLE_NAME, agency=ag_b
        )

        definition = WorkflowDefinition.objects.create(
            tenant=tenant_a,
            code="WF-VAL",
            name="Circuit validations",
            version=1,
            is_active=True,
            target_type=WorkflowDefinition.TargetType.CREDIT,
        )
        step = ApprovalStep.objects.create(
            tenant=tenant_a,
            definition=definition,
            name="Validation chef",
            order=1,
            required_group=chef_group,
            sla_hours=24,
            step_kind=ApprovalStep.StepKind.DECISIONAL,
        )

        mine = _dossier(
            tenant_a, client_a, product_a, ref="DOS-CA-1", agency=ag_a, submitter=ca
        )
        other = _dossier(
            tenant_a,
            client_a,
            product_a,
            ref="DOS-CA-2",
            agency=ag_b,
            submitter=other_ca,
        )
        draft = _dossier(
            tenant_a,
            client_a,
            product_a,
            ref="DOS-DRAFT",
            agency=ag_a,
            submitter=ca,
            status="DRAFT",
        )
        ct = ContentType.objects.get_for_model(CreditApplication)
        for app in (mine, other, draft):
            inst = WorkflowInstance.objects.create(
                tenant=tenant_a,
                definition=definition,
                content_type=ct,
                object_id=app.id,
                amount=app.amount_requested,
                current_order=1,
                status=WorkflowInstance.Status.IN_PROGRESS,
            )
            if app.status != "DRAFT":
                ApprovalTask.objects.create(
                    tenant=tenant_a,
                    instance=inst,
                    step=step,
                    status=ApprovalTask.Status.PENDING,
                )

    ca_api, ca_headers = _auth(ca, tenant_a)
    ca_all = ca_api.get(
        "/api/v1/approval-tasks/my_dossiers/", {"queue": "all"}, **ca_headers
    )
    assert ca_all.status_code == 200, ca_all.content
    ca_refs = {r["reference"] for r in ca_all.json()["results"]}
    assert ca_refs == {"DOS-CA-1"}
    assert "DOS-DRAFT" not in ca_refs

    chef_api, chef_headers = _auth(chef, tenant_a)
    chef_all = chef_api.get(
        "/api/v1/approval-tasks/my_dossiers/", {"queue": "all"}, **chef_headers
    )
    assert chef_all.status_code == 200, chef_all.content
    chef_refs = {r["reference"] for r in chef_all.json()["results"]}
    assert chef_refs == {"DOS-CA-1"}

    chef_todo = chef_api.get(
        "/api/v1/approval-tasks/my_dossiers/",
        {"queue": "actionable"},
        **chef_headers,
    )
    assert {r["reference"] for r in chef_todo.json()["results"]} == {"DOS-CA-1"}
    row = chef_todo.json()["results"][0]
    assert row["is_actionable"] is True
    assert row["current_step_role"] == CHEF_AGENCE_ROLE_NAME
    assert "Chef" in (row["current_step_label"] or row["current_step_role"])

    by_step = chef_api.get(
        "/api/v1/approval-tasks/my_dossiers/",
        {"queue": "all", "step_role": CHEF_AGENCE_ROLE_NAME},
        **chef_headers,
    )
    assert {r["reference"] for r in by_step.json()["results"]} == {"DOS-CA-1"}
    assert any(
        opt["value"] == CHEF_AGENCE_ROLE_NAME
        for opt in by_step.json().get("step_options", [])
    )
