from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.test import APIClient

from apps.common.tenancy import tenant_context
from apps.configuration.pricing_catalog import pricing_defaults, validate_pricing
from apps.configuration.services import application_configuration
from apps.credits.models import CreditApplication
from apps.credits.pricing import quote_pricing
from apps.credits.regulated_offer import _unit, actuarial_rate, require_delivered_offer
from apps.documents.models import Document, DocumentCategory
from apps.workflow.services import WorkflowError

pytestmark = pytest.mark.django_db
D = Decimal


def qualified(**kwargs):
    return {
        "country": "CI",
        "licence": "BANK",
        "from": "2026-06-01",
        "until": "2030-05-31",
        "qualification": "CONFORMITE-CI-test",
        "charges_complete": True,
        **kwargs,
    }


def configuration(app, rule=None, **fields):
    config = application_configuration(app)
    config["pricing"] = pricing_defaults(app.product) | validate_pricing(
        {
            "tariff": {
                "engine": "CONFIGURED",
                "currency": "XOF",
                "regulated_offer": qualified() if rule is None else rule,
                **fields,
            }
        }
    )
    return config


@pytest.fixture
def credit(tenant_a, product_a, client_a):
    with tenant_context(tenant_a.id):
        yield CreditApplication.objects.create(
            tenant=tenant_a,
            product=product_a,
            client=client_a,
            currency="XOF",
            reference="OFFRE-1",
            amount_requested=D(100000),
            amount_approved=D(100000),
            status="APPROVED",
            duration_months=12,
            periodicity="MONTHLY",
            repayment_mechanism="DEGRESSIVE",
            interest_rate=D("5"),
            fees_rate=D("0"),
        )


@pytest.mark.parametrize(
    ("annual", "allowed"), [("12", True), ("24", True), ("24.00001", False)]
)
def test_proportional_annual_rate_and_unrounded_limit(annual, allowed):
    pay = D(100000) * (1 + D(annual) / 1200)
    period, effective, ok = actuarial_rate(D(100000), [pay], [D(1)], D(12), D(24))
    assert abs(effective - D(annual)) < D(".00000001")
    assert abs(effective - period * 12) < D(".00000001")
    assert ok is allowed


def test_irregular_schedule_uses_smallest_repayment_interval_and_calendar_floor():
    basis, multiplier, terms = _unit(
        date(2026, 8, 1),
        [date(2026, 8, 2), date(2026, 10, 2), date(2026, 12, 3)],
        "MONTHLY",
    )
    assert basis == "2 mois" and multiplier == 6
    basis, multiplier, terms = _unit(
        date(2026, 6, 1),
        [date(2026, 7, 1), date(2026, 7, 9), date(2026, 8, 1)],
        "MONTHLY",
    )
    assert basis == "1 mois civil" and multiplier == 12
    assert terms[0] == 1 and terms[-1] == 2


def test_charge_tax_exclusions_currency_country_period_and_savings(credit):
    credit.insurance_premium = D("200")
    day = date(2027, 2, 1)

    def fee(code, value):
        return dict(
            code=code,
            label=code,
            mode="AMOUNT",
            value=value,
            tax_rate="0",
            min_amount=None,
            max_amount=None,
        )

    config = configuration(
        credit,
        qualified(insurance_fee_code="INS", exempt_fee_codes=["COMPTE"]),
        charges=[fee("INS", "200"), fee("COMPTE", "40")],
        processing_tax_rate="18",
    )
    credit.fees_rate = D("0.5")
    quote = quote_pricing(credit, configuration=config, as_of=day)
    assert not quote["failures"], quote["failures"]
    offer = quote["regulated_offer"]
    assert D(offer["initial_for_rate"]) == D(99300)
    assert D(offer["net_received"]) == D(99170)
    assert D(offer["fees"][0]["tax"]) == 90
    assert offer["within_cap"] and len(offer["flows"]) == 12
    assert (
        offer["fingerprint"]
        == quote_pricing(credit, configuration=config, as_of=day)["regulated_offer"][
            "fingerprint"
        ]
    )
    credit.mandatory_savings_rate = D("0.1")
    assert (
        "restitution"
        in quote_pricing(credit, configuration=config, as_of=day)["failures"][0]
    )
    config["pricing"]["tariff"]["regulated_offer"]["savings_at_maturity"] = True
    offer2 = quote_pricing(credit, configuration=config, as_of=day)["regulated_offer"]
    assert D(offer2["flows"][-1]["returned_savings"]) == D("1200")
    assert offer2["fingerprint"] != offer["fingerprint"]
    credit.insurance_premium += 1
    assert (
        "assurance"
        in quote_pricing(credit, configuration=config, as_of=day)["failures"][0]
    )
    assert (
        "qualification"
        in quote_pricing(credit, configuration=config, as_of=date(2026, 5, 31))[
            "failures"
        ][0]
    )
    config["pricing"]["tariff"]["regulated_offer"]["country"] = "SN"
    assert (
        "Pays" in quote_pricing(credit, configuration=config, as_of=day)["failures"][0]
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"country": "FR"},
        {"licence": ""},
        {"until": "2026-04-01"},
        {"charges_complete": False},
        {"insurance_fee_code": "ABSENT"},
        {"qualification": ""},
    ],
)
def test_incomplete_qualification_cannot_be_published(credit, overrides):
    with pytest.raises(ValidationError):
        configuration(credit, qualified(**overrides))


def test_threshold_by_licence(credit):
    credit.interest_rate = D(18)
    day = date(2027, 2, 1)
    bank = quote_pricing(credit, configuration=configuration(credit), as_of=day)
    micro = quote_pricing(
        credit,
        configuration=configuration(credit, qualified(licence="MICROFINANCE")),
        as_of=day,
    )
    assert bank["failures"] and not bank["regulated_offer"]["within_cap"]
    assert not micro["failures"] and micro["regulated_offer"]["cap_pct"] == "24"


def test_remise_verifiee_same_offer_and_recalculation(credit, django_user_model):
    from django.contrib.auth.models import Permission

    today = timezone.localdate()
    rule = qualified(until=str(max(today, date(2030, 5, 31))))
    credit.configuration_snapshot = configuration(credit, rule)
    credit.save(update_fields=["configuration_snapshot"])
    user = django_user_model.objects.create_user(
        username="redacteur-offre", tenant=credit.tenant, data_scope="TENANT"
    )
    checker = django_user_model.objects.create_user(
        username="verificateur-offre", tenant=credit.tenant, data_scope="TENANT"
    )
    perms = Permission.objects.filter(
        codename__in=[
            "view_creditapplication",
            "view_document",
            "change_creditapplication",
        ]
    )
    user.user_permissions.add(*perms)
    api = APIClient()
    api.force_authenticate(user)
    base = f"/api/v1/credit-applications/{credit.pk}/"
    result = api.get(base + "offer-quote/")
    assert result.status_code == 200, result.content
    offer = result.data["quote"]["regulated_offer"]
    assert not result.data["received_on"]
    with pytest.raises(WorkflowError, match="preuve"):
        require_delivered_offer(credit)
    category, _ = DocumentCategory.objects.get_or_create(
        tenant=credit.tenant, code="OFFRE_CREDIT", defaults={"label": "Offre"}
    )
    doc = Document.objects.create(
        tenant=credit.tenant,
        category=category,
        name="Offre reçue",
        content_type=ContentType.objects.get_for_model(credit),
        object_id=credit.pk,
        file="offer-test.pdf",
        sha256="a" * 64,
        uploaded_by=user,
        verified_by=user,
        verification_status="VERIFIED",
    )
    payload = dict(
        document=str(doc.pk),
        received_on=str(today),
        funding_on=str(today),
        fingerprint=offer["fingerprint"],
    )
    url = base + "offer-receipt/"
    assert api.post(url, payload, format="json").status_code == 400
    doc.verified_by = checker
    doc.save(update_fields=["verified_by"])
    assert (
        api.post(url, dict(payload, fingerprint="b" * 64), format="json").status_code
        == 400
    )
    assert api.post(url, payload, format="json").status_code == 201
    assert api.post(url, payload, format="json").status_code == 200
    assert credit.offer_receipts.count() == 1
    require_delivered_offer(credit)
    with pytest.raises(WorkflowError, match="preuve"):
        require_delivered_offer(credit, funding_on=today + timedelta(days=1))
    doc.verification_status = "REJECTED"
    doc.save(update_fields=["verification_status"])
    with pytest.raises(WorkflowError, match="preuve"):
        require_delivered_offer(credit)
