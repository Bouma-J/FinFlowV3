"""Ciblage des mails d'étape : Chef d'agence limité à l'agence du dossier."""
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType

from apps.accounts.models import User
from apps.accounts.services import (
    CHEF_AGENCE_ROLE_NAME,
    CREDIT_COMMITTEE_FILIALE_ROLE_NAME,
    ensure_default_role_packs,
    get_or_create_tenant_role,
)
from apps.common.tenancy import tenant_context
from apps.credits.models import CreditApplication
from apps.notifications.models import TenantNotificationSettings
from apps.notifications.services import (
    _emails,
    _target_agency_id,
    _users_for_step,
    notify_step_opened,
)
from apps.tenants.models import Agency
from apps.workflow.models import ApprovalStep, WorkflowDefinition, WorkflowInstance

pytestmark = pytest.mark.django_db


def _chef(tenant, username, email, agency):
    ensure_default_role_packs(tenant)
    group, _ = get_or_create_tenant_role(tenant, CHEF_AGENCE_ROLE_NAME)
    user = User.objects.create_user(
        username=username,
        password="x",
        email=email,
        tenant=tenant,
        agency=agency,
        is_staff=True,
    )
    user.groups.add(group)
    user.agencies.add(agency)
    return user, group


def _app(tenant, client, product, agency, *, ref):
    return CreditApplication.objects.create(
        tenant=tenant,
        reference=ref,
        client=client,
        product=product,
        agency=agency,
        amount_requested=Decimal("1000000"),
        duration_months=12,
        status=CreditApplication.Status.IN_APPROVAL,
    )


def test_step_mail_delegates_follow_the_approved_mandate(tenant_a, product_a, client_a):
    from datetime import timedelta
    from django.utils import timezone
    from apps.accounts.models import Delegation

    today = timezone.localdate()
    with tenant_context(tenant_a.id):
        agency = Agency.objects.create(tenant=tenant_a, code="ACT", name="Agence active")
        chef, role = _chef(tenant_a, "chef-mandat", "chef@example.test", agency)
        app = _app(tenant_a, client_a, product_a, agency, ref="MANDAT")
        definition = WorkflowDefinition.objects.create(tenant=tenant_a, code="MANDAT", version=1)
        step = ApprovalStep.objects.create(tenant=tenant_a, definition=definition, name="Décision",
            order=1, required_group=role, step_kind="DECISIONAL")
        instance = WorkflowInstance.objects.create(tenant=tenant_a, definition=definition,
            content_type=ContentType.objects.get_for_model(app), object_id=app.pk, amount=app.amount_requested)
        for name, limits in (
            ("autorise", {"max_amount": app.amount_requested}), ("trop-bas", {"max_amount": 100}),
            ("en-attente", {"approval_required": True}), ("avis", {"step_kind": "CONSULTATIVE"}),
        ):
            user = User.objects.create(username=name, email=f"{name}@example.test", tenant=tenant_a, agency=agency)
            from django.contrib.auth.models import Permission
            user.user_permissions.add(Permission.objects.get(codename="view_creditapplication"))
            Delegation.objects.create(delegator=chef, delegate=user, start_date=today, end_date=today + timedelta(days=2), **limits)
        assert set(_emails(_users_for_step(instance, step))) == {"chef@example.test", "autorise@example.test"}


def test_step_mail_only_chef_of_dossier_agency(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.id):
        ag_a = Agency.objects.create(tenant=tenant_a, code="AGA", name="Agence A")
        ag_b = Agency.objects.create(tenant=tenant_a, code="AGB", name="Agence B")
        chef_a, group = _chef(tenant_a, "chef_a", "chef.a@example.com", ag_a)
        chef_b, _ = _chef(tenant_a, "chef_b", "chef.b@example.com", ag_b)
        app = _app(tenant_a, client_a, product_a, ag_a, ref="DOS-MAIL-AG")
        definition = WorkflowDefinition.objects.create(
            tenant=tenant_a,
            code="WF-MAIL",
            name="Circuit mail",
            version=1,
            is_active=True,
            target_type=WorkflowDefinition.TargetType.CREDIT,
        )
        step = ApprovalStep.objects.create(
            tenant=tenant_a,
            definition=definition,
            name="Chef",
            order=1,
            required_group=group,
            sla_hours=24,
            step_kind=ApprovalStep.StepKind.DECISIONAL,
        )
        ct = ContentType.objects.get_for_model(CreditApplication)
        instance = WorkflowInstance.objects.create(
            tenant=tenant_a,
            definition=definition,
            content_type=ct,
            object_id=app.id,
            amount=app.amount_requested,
            risk_level=1,
            current_order=1,
            status=WorkflowInstance.Status.IN_PROGRESS,
        )
        prefs = TenantNotificationSettings.for_tenant(tenant_a)
        prefs.enabled = True
        prefs.notify_on_step = True
        prefs.save()

        users = list(_users_for_step(instance, step))
        emails = _emails(users)
        assert chef_a.email in emails
        assert chef_b.email not in emails
        assert _target_agency_id(instance) == ag_a.id

        with patch(
            "apps.notifications.services.send_email_for_tenant",
            return_value=None,
        ) as send:
            notify_step_opened(instance, step)
        assert send.called
        assert send.call_args.kwargs["recipients"] == ["chef.a@example.com"]


def test_committee_step_respects_each_members_credit_scope(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.id):
        ag_a = Agency.objects.create(tenant=tenant_a, code="AGA2", name="Agence A2")
        ag_b = Agency.objects.create(tenant=tenant_a, code="AGB2", name="Agence B2")
        ensure_default_role_packs(tenant_a)
        group, _ = get_or_create_tenant_role(tenant_a, CREDIT_COMMITTEE_FILIALE_ROLE_NAME)
        u1 = User.objects.create_user(
            username="com1",
            password="x",
            email="com1@example.com",
            tenant=tenant_a,
            agency=ag_a,
        )
        u2 = User.objects.create_user(
            username="com2",
            password="x",
            email="com2@example.com",
            tenant=tenant_a,
            agency=ag_b,
        )
        u1.groups.add(group)
        u2.groups.add(group)
        app = _app(tenant_a, client_a, product_a, ag_a, ref="DOS-MAIL-COM")
        definition = WorkflowDefinition.objects.create(
            tenant=tenant_a,
            code="WF-COM",
            name="Circuit comité",
            version=1,
            is_active=True,
            target_type=WorkflowDefinition.TargetType.CREDIT,
        )
        step = ApprovalStep.objects.create(
            tenant=tenant_a,
            definition=definition,
            name="Comité",
            order=1,
            required_group=group,
            sla_hours=24,
            step_kind=ApprovalStep.StepKind.DECISIONAL,
        )
        ct = ContentType.objects.get_for_model(CreditApplication)
        instance = WorkflowInstance.objects.create(
            tenant=tenant_a,
            definition=definition,
            content_type=ct,
            object_id=app.id,
            amount=app.amount_requested,
            risk_level=1,
            current_order=1,
            status=WorkflowInstance.Status.IN_PROGRESS,
        )
        emails = set(_emails(_users_for_step(instance, step)))
        assert emails == {"com1@example.com"}
        u2.data_scope = "TENANT"
        u2.save(update_fields=["data_scope"])
        assert set(_emails(_users_for_step(instance, step))) == {"com1@example.com", "com2@example.com"}
        from apps.accounts.services import CREDIT_COMMITTEE_GROUP_ROLE_NAME, ensure_group_credit_committee_role
        local_group, _ = get_or_create_tenant_role(tenant_a, CREDIT_COMMITTEE_GROUP_ROLE_NAME)
        step.required_group = local_group
        step.save(update_fields=["required_group"])
        transverse = User.objects.create_user(username="comite-groupe", is_group_level=True, email="groupe@example.test")
        transverse.groups.add(ensure_group_credit_committee_role())
        assert set(_emails(_users_for_step(instance, step))) == {transverse.email}


def test_no_out_of_scope_fallback_when_agency_has_no_recipient(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.id):
        ag_a = Agency.objects.create(tenant=tenant_a, code="AGA3", name="Agence A3")
        ag_b = Agency.objects.create(tenant=tenant_a, code="AGB3", name="Agence B3")
        chef_b, group = _chef(tenant_a, "chef_only_b", "chef.only.b@example.com", ag_b)
        app = _app(tenant_a, client_a, product_a, ag_a, ref="DOS-MAIL-FB")
        definition = WorkflowDefinition.objects.create(
            tenant=tenant_a,
            code="WF-FB",
            name="Circuit fallback",
            version=1,
            is_active=True,
            target_type=WorkflowDefinition.TargetType.CREDIT,
        )
        step = ApprovalStep.objects.create(
            tenant=tenant_a,
            definition=definition,
            name="Chef",
            order=1,
            required_group=group,
            sla_hours=24,
            step_kind=ApprovalStep.StepKind.DECISIONAL,
        )
        ct = ContentType.objects.get_for_model(CreditApplication)
        instance = WorkflowInstance.objects.create(
            tenant=tenant_a,
            definition=definition,
            content_type=ct,
            object_id=app.id,
            amount=app.amount_requested,
            risk_level=1,
            current_order=1,
            status=WorkflowInstance.Status.IN_PROGRESS,
        )
        emails = _emails(_users_for_step(instance, step))
        assert emails == []
        tenant_a.email = "suivi@example.test"
        tenant_a.save(update_fields=["email"])
        prefs = TenantNotificationSettings.for_tenant(tenant_a)
        prefs.notify_on_step = prefs.enabled = prefs.cc_tenant_email = True
        prefs.save()
        with patch("apps.notifications.services.send_email_for_tenant") as send:
            result = notify_step_opened(instance, step)
        assert result.status == "SKIPPED"
        send.assert_called_once()
        notice = send.call_args.kwargs
        assert notice["recipients"] == [tenant_a.email] and not notice["cc"]
        assert "Aucun destinataire" in notice["text_body"]
        assert app.reference not in str(notice["subject"]) + notice["text_body"] + notice["html_body"]
