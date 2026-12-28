from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import override_settings
from django.utils import timezone

from apps.collections.models import CollectionCase
from apps.collections.services import send_collection_reminder, send_due_collection_reminders
from apps.common.tenancy import tenant_context
from apps.notifications.models import SmsDispatch, TenantNotificationSettings
from tests.test_restructure_writeoff_decision import _api, _loan

pytestmark = pytest.mark.django_db


@override_settings(FEATURE_SMS=True)
def test_provider_handoff_consent_receipts_and_retry(tenant_a, tenant_b, product_a, client_a):
    operator = get_user_model().objects.create_user(username="ops-sms", tenant=tenant_a, is_superuser=True)
    foreign = get_user_model().objects.create_user(username="other-sms", tenant=tenant_b, is_superuser=True)
    api = _api(operator, tenant_a)
    today = timezone.localdate()
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="SMS-1")
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan, overdue_amount=12000, days_overdue=12,
            next_action_type="SMS", next_action_date=today)
        prefs = TenantNotificationSettings.for_tenant(tenant_a)
        prefs.notify_collection_sms=True
        prefs.sms_policy, prefs.sms_provider="POL-SMS/1", "Prestataire fictif"
        prefs.save()
        client_a.phone="+12025550142"
        client_a.save(update_fields=["phone"])
        # Le robot conserve la prochaine action pendant l'absence d'accord.
        assert send_due_collection_reminders()["skipped"] == 1
        case.refresh_from_db()
        assert case.next_action_date == today and not SmsDispatch.objects.exists()
    base = f"/api/v1/collection-cases/{case.pk}/"
    assert _api(foreign,tenant_b).get(base+"sms-tracking/").status_code == 404
    def consent(granted,ref):
        return api.post(base+"sms-consent/",{"granted":granted,"reference":ref},format="json")
    assert consent(True,"ACCORD-01").status_code == 200
    with tenant_context(tenant_a.pk):
        assert send_due_collection_reminders()["sms_prepared"] == 1
        case.refresh_from_db()
        assert not case.next_action_date
        queued = send_collection_reminder(case,channel="SMS",force=True)
        assert queued["status"] == "PENDING" and SmsDispatch.objects.count() == 1
    target = queued["dispatch_id"]
    def event(state,ref,**extra):
        data = {"state":state,"reference":ref,"dispatch":target,**extra}
        if state not in ["RETRY","HANDOFF","CANCEL"]:
            data.setdefault("occurred_at",timezone.now().isoformat())
        return api.post(base+"sms-delivery/",data,format="json")
    assert consent(False,"OPPOSITION").status_code == 200
    assert event("HANDOFF","RETRAIT-1").status_code == 400
    assert consent(True,"NOUVEL-ACCORD").status_code == 200
    handed = event("HANDOFF","RETRAIT-1")
    assert handed.status_code == 200, handed.content
    assert handed.data["payload"]["dispatch_id"] == target
    assert handed.data["payload"]["phone"] == client_a.phone
    assert "12000" not in handed.data["payload"]["message"]
    assert "payload" not in event("HANDOFF","RETRAIT-1").data
    assert event("HANDOFF","RETRAIT-2").status_code == 400
    assert event("AMBIGUOUS","DOSSIER-PRESTATAIRE").data["status"] == "AMBIGUOUS"
    assert event("RETRY","IMPATIENT").status_code == 400
    assert event("REJECTED","NON-PRIS-EN-CHARGE").data["status"] == "REJECTED"
    assert event("RETRY","VISA-REPRISE").data["status"] == "PENDING"
    assert event("HANDOFF","RETRAIT-2").data["payload"]["dispatch_id"] == target
    assert event("ACCEPTED","ACC-1").status_code == 400
    assert event("ACCEPTED","ACC-1",provider_id="EXT-42").data["status"] == "ACCEPTED"
    assert event("DELIVERED","DLR-01",provider_id="AUTRE").status_code == 400
    stamp = timezone.now().isoformat()
    for _ in range(2):
        received = event("DELIVERED","DLR-01",provider_id="EXT-42",occurred_at=stamp)
        assert received.status_code == 200 and received.data["status"] == "DELIVERED", received.content
    assert event("RETRY","IMPOSSIBLE").status_code == 400
    tracking = api.get(base+"sms-tracking/")
    assert tracking.status_code == 200 and tracking.data["count"] == 1
    assert client_a.phone not in tracking.content.decode()
    with tenant_context(tenant_a.pk):
        row = SmsDispatch.objects.get(pk=target)
        assert row.log.attempts == 2 and row.log.status == "DELIVERED"
        assert not row.log.retry_at


@override_settings(FEATURE_SMS=True)
def test_no_forced_send_after_number_or_policy_change(tenant_a, product_a, client_a):
    from apps.notifications.sms import queue_reminder, record_choice, record_receipt
    from rest_framework.exceptions import ValidationError
    user=get_user_model().objects.create_user(username="suivi-sms",tenant=tenant_a)
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a,product_a,client_a,ref="SMS-2")
        case = CollectionCase.objects.create(tenant=tenant_a,loan=loan,overdue_amount=12000)
        client_a.phone = "+12025550148"
        client_a.save(update_fields=["phone"])
        prefs=TenantNotificationSettings.for_tenant(tenant_a)
        prefs.sms_provider,prefs.sms_policy,prefs.sms_consent_required="Prestataire fictif","PRO-2",False
        prefs.save()
        assert send_collection_reminder(case,channel="SMS",force=True)["status"] == "SKIPPED"
        prefs.notify_collection_sms=True
        prefs.save()
        row=queue_reminder(case,day=timezone.localdate())
        assert row["status"]=="PENDING"
        with pytest.raises(ValidationError):
            record_receipt(case,user,{"dispatch":row["dispatch_id"],"state":"DELIVERED","reference":"FUTUR",
                                      "occurred_at":timezone.now()+timedelta(days=1)})
        record_choice(case,user,{"granted":False,"reference":"STOP"})
        assert queue_reminder(case,day=timezone.localdate())["status"] == "SKIPPED"
        client_a.phone = "+12025550149"
        client_a.save(update_fields=["phone"])
        with pytest.raises(ValidationError,match="numéro"):
            record_receipt(case,user,{"dispatch":row["dispatch_id"],"state":"HANDOFF","reference":"NOUVEAU"})


@override_settings(FEATURE_SMS=True)
@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_handoffs_yield_one_payload(tenant_a, product_a, client_a):
    from apps.notifications.sms import queue_reminder, record_receipt
    from rest_framework.exceptions import ValidationError
    if connection.vendor != "postgresql":
        pytest.skip("Le retrait concurrent nécessite le verrou PostgreSQL.")
    with tenant_context(tenant_a.pk):
        user = get_user_model().objects.create_user(username="sms-dispatch",tenant=tenant_a)
        loan = _loan(tenant_a,product_a,client_a,ref="SMS-CONCURRENT")
        case = CollectionCase.objects.create(tenant=tenant_a, loan=loan, overdue_amount=12000)
        client_a.phone = "+12025550145"
        client_a.save(update_fields=["phone"])
        prefs = TenantNotificationSettings.for_tenant(tenant_a)
        prefs.sms_provider, prefs.sms_policy, prefs.sms_consent_required = "Prestataire fictif", "P-3", False
        prefs.notify_collection_sms = True
        prefs.save()
        dispatch = queue_reminder(case,day=timezone.localdate())["dispatch_id"]
    barrier = Barrier(2)
    def handoff(n):
        close_old_connections()
        try:
            with tenant_context(tenant_a.pk):
                barrier.wait(timeout=15)
                try:
                    return "payload" in record_receipt(case,user,{"dispatch":dispatch,"state":"HANDOFF","reference":f"R-{n}"})
                except ValidationError:
                    return False
        finally:
            close_old_connections()
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(handoff, range(2))) == [False, True]
