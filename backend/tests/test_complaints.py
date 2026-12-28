from datetime import date, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.utils import timezone

from apps.common.tenancy import tenant_context
from apps.customer_care.models import ComplaintPolicy
from apps.customer_care.views import due_date
from apps.tenants.models import Agency
from tests.test_restructure_writeoff_decision import _api, _loan

pytestmark = pytest.mark.django_db
url = "/api/v1/complaints/"
policies = "/api/v1/complaint-policies/"


def actor(tenant, name, *perms, scope="TENANT"):
    user = get_user_model().objects.create_user(username=name, tenant=tenant, data_scope=scope)
    user.user_permissions.add(*Permission.objects.filter(content_type__app_label="customer_care", codename__in=perms))
    return user, _api(user, tenant)


def test_filing_policy_receipt_independent_response_appeal_and_scope(tenant_a, tenant_b, product_a, client_a):
    rights = ("view_complaint", "add_complaint", "respond_complaint", "export_complaint",
              "view_complaintpolicy", "add_complaintpolicy", "approve_complaintpolicy")
    maker, clerk = actor(tenant_a, "intake", *rights)
    _, resolver = actor(tenant_a, "resolver", *rights)
    _, outsider = actor(tenant_b, "foreign", *rights)
    _, viewer = actor(tenant_a, "self-only", "view_complaint", scope="OWN")
    now = timezone.now()
    filed = now - timedelta(days=15)
    payload = {"claimant_reference": "CLI-1", "service": "CREDIT", "channel": "BRANCH", "subject": "=OBJ",
               "filed_at": filed.isoformat()}
    assert viewer.post(url, payload, format="json").status_code == 403
    assert clerk.post(url, {**payload,"filed_at":(now+timedelta(days=1)).isoformat()}, format="json").status_code == 400
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="CLAIM-LOAN")
    assert outsider.post(url, {**payload,"application":str(loan.application_id)}, format="json").status_code == 400
    res = clerk.post(url, payload, format="json")
    assert res.status_code == 201, res.content
    assert res.data["policy"] is None
    target = url + str(res.data["id"]) + "/"
    assert outsider.get(target).status_code == 404
    assert viewer.get(target).status_code == 404
    assert resolver.post(target+"apply-policy/").status_code == 400
    policy = {"reference":"REG-1","framework":"INTERNAL","effective_from":(filed.date()-timedelta(days=1)).isoformat(),
              "receipt_days":2, "credit_days":5, "payment_days":2, "response_from_receipt":True}
    draft = clerk.post(policies, policy, format="json")
    assert draft.status_code == 201, draft.content
    draft_url = policies + str(draft.data["id"]) + "/"
    assert clerk.post(draft_url+"approve/").status_code == 403
    assert resolver.post(draft_url+"revise/",policy,format="json").status_code == 403
    assert clerk.post(draft_url+"revise/",policy,format="json").status_code == 200
    assert resolver.post(draft_url+"approve/").status_code == 200
    assert clerk.post(draft_url+"revise/",policy,format="json").status_code == 400
    bound = resolver.post(target+"apply-policy/")
    assert bound.status_code == 200, bound.content
    assert bound.data["receipt_due"] == (filed.date()+timedelta(days=2)).isoformat()
    assert bound.data["response_due"] is None
    stamp = filed+timedelta(days=3)
    def event(api, kind, ref, at, note="Référence de remise vérifiée"):
        return api.post(target+"record/",{"kind":kind,"occurred_at":at.isoformat(),"reference":ref,"note":note},format="json")
    assert event(resolver,"RESPONSE","rep",stamp).status_code == 400
    assert event(clerk,"RECEIPT","docR",stamp,"").status_code == 400
    receipt = event(clerk,"RECEIPT","docR",stamp)
    assert receipt.status_code == 200, receipt.content
    assert receipt.data["response_due"] == (stamp.date()+timedelta(days=5)).isoformat()
    assert receipt.data["deadlines"]["receipt"] == {"late_days":1,"delivered":True}
    assert event(clerk,"RECEIPT","docR",stamp).status_code == 200
    assert event(clerk,"RECEIPT","docR",stamp,"autre texte").status_code == 400
    assert event(clerk,"RESPONSE","rep",stamp).status_code == 403
    assert event(resolver,"RESPONSE","rep",stamp-timedelta(hours=1)).status_code == 400
    assert event(resolver,"RESPONSE","rep",stamp+timedelta(days=6)).data["deadlines"]["response"]["late_days"] == 1
    assert event(clerk,"APPEAL","app",stamp+timedelta(days=7)).data["status"] == "APPEALED"
    assert event(resolver,"RESPONSE","rep-2",stamp+timedelta(days=8)).data["status"] == "ANSWERED"
    assert event(resolver,"CLOSE","closure",now).data["status"] == "CLOSED"
    csv = resolver.get(url+"export/?status=CLOSED")
    assert csv.status_code == 200 and "docR" in csv.content.decode() and "'=OBJ" in csv.content.decode()
    assert "CLI-1" not in outsider.get(url+"export/").content.decode()
    assert viewer.get(url+"export/").status_code == 403


def test_regime_date_caps_and_calendar_month(tenant_a):
    _, api = actor(tenant_a,"policy_author","add_complaintpolicy","view_complaintpolicy")
    data = {"reference":"Nouvelle procédure", "framework":"UMOA_2027", "effective_from":"2027-01-01",
            "receipt_days":7,"payment_days":10,"credit_days":None,"response_from_receipt":True}
    for invalid in ({"effective_from":"2026-12-31"},{"receipt_days":8},{"payment_days":11},{"response_from_receipt":False}):
        assert api.post(policies,{**data,**invalid},format="json").status_code == 400
    result = api.post(policies,data,format="json")
    assert result.status_code == 201, result.content
    policy = ComplaintPolicy.all_tenants.get(pk=result.data["id"])
    assert due_date(policy,date(2027,1,31),"CREDIT") == date(2027,2,28)
    assert due_date(policy,date(2028,1,31),"CREDIT") == date(2028,2,29)
    policy.credit_days = 45
    assert due_date(policy,date(2027,1,31),"OTHER") == date(2027,2,28)
    assert due_date(policy,date(2027,1,31),"PAYMENT") == date(2027,2,10)


def test_agency_intake_and_dossier_owner_are_scoped(tenant_a, product_a, client_a):
    rights = ("view_complaint", "add_complaint", "respond_complaint")
    clerk, api = actor(tenant_a, "ca-with-agencies", *rights, scope="AGENCY")
    owner, owner_api = actor(tenant_a, "loan-owner", *rights)
    _, resolver = actor(tenant_a, "independent-resolver", *rights)
    with tenant_context(tenant_a.pk):
        agency = Agency.objects.create(tenant=tenant_a, code="C1", name="Agence 1")
        other = Agency.objects.create(tenant=tenant_a, code="C2", name="Agence 2")
        clerk.agencies.add(agency)
        loan = _loan(tenant_a, product_a, client_a, ref="DOSS-CLAIM")
        loan.application.agency, loan.application.created_by = agency, owner
        loan.application.save(update_fields=["agency", "created_by"])
    clerk.user_permissions.add(Permission.objects.get(content_type__app_label="credits", codename="view_creditapplication"))
    stamp = timezone.now() - timedelta(hours=2)
    filing = {"service":"CREDIT", "claimant_reference":"CL", "channel":"BRANCH", "subject":"Frais", "filed_at": stamp}
    assert api.post(url,{**filing,"intake_agency":str(other.pk)},format="json").status_code == 400
    loose = api.post(url, filing, format="json")
    assert loose.status_code == 201 and str(loose.data["agency"]) == str(agency.pk)
    row = api.post(url, {**filing, "application":str(loan.application_id)}, format="json")
    assert row.status_code == 201, row.content
    record = url+str(row.data["id"])+"/record/"
    delivery = {"occurred_at":stamp,"reference":"EXT-1","note":"Remise au réclamant"}
    assert api.post(record,{**delivery,"kind":"RECEIPT"},format="json").status_code == 200
    assert owner_api.post(record,{**delivery,"kind":"RESPONSE"},format="json").status_code == 403
    assert resolver.post(record,{**delivery,"kind":"RESPONSE"},format="json").status_code == 200
