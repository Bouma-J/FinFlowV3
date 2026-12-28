from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connection
from django.utils import timezone

from apps.collections import services
from apps.collections.models import (
    CollectionCase,
    CollectionFinancialPosting,
    WriteOffRelease,
)
from apps.common.tenancy import tenant_context
from apps.credits.models import Installment, Loan
from apps.documents.models import Document, DocumentCategory
from apps.documents.preservation import preservation_reason
from apps.reporting.closes import close_inventory, close_summary
from apps.reporting.services import portfolio_kpis
from tests.setup_helpers import local_write_off_statement, loss_actors, posting_fixture
from tests.test_credit_dossier_export_pdf import download, printed_text, reader_for
from tests.test_restructure_writeoff_decision import _api, _loan

pytestmark = pytest.mark.django_db


@pytest.fixture
def scenario(tenant_a, product_a, client_a, django_user_model, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    with tenant_context(tenant_a.pk):
        loan = _loan(tenant_a, product_a, client_a, ref="RADIATION")
        case = CollectionCase.objects.create(
            tenant=tenant_a, loan=loan, overdue_amount=12000
        )
        maker, checker = loss_actors(loan)
        local_write_off_statement(loan)
        loss = services.approve_write_off(
            services.propose_write_off(case, user=maker, reason="Défaut"), user=checker
        )
        accountant, booking = posting_fixture(loan)
        writer, reviewer = (
            django_user_model.objects.create_user(
                username=name, tenant=tenant_a, data_scope="TENANT"
            )
            for name in ("juriste", "responsable-juridique")
        )
        for actor in (writer, reviewer):
            actor.user_permissions.add(
                *Permission.objects.filter(
                    codename__in=[
                        "view_document",
                        "view_writeoff",
                        "add_writeoffrelease",
                        "authorize_writeoffrelease",
                    ]
                )
            )
        category, _ = DocumentCategory.objects.get_or_create(
            tenant=tenant_a, code="REMISE_CREANCE", defaults={"label": "Remise"}
        )

        def act(ref):
            doc = Document.objects.create(
                tenant=tenant_a,
                category=category,
                name=ref,
                content_type=ContentType.objects.get_for_model(loan.application),
                object_id=loan.application_id,
                file=SimpleUploadedFile("acte.txt", ("Acte signé " + ref).encode()),
                uploaded_by=maker,
                verified_by=checker,
                verification_status="VERIFIED",
            )
            doc.compute_hash()
            doc.save(update_fields=["sha256", "size_bytes"])
            return {
                "authority": "Commission habilitée · délégation D-18",
                "reference": ref,
                "effect_on": timezone.localdate(),
                "evidence": str(doc.pk),
                "amount": "3000",
                "currency": "XOF",
            }, doc

        yield loan, loss, accountant, booking, writer, reviewer, act


def test_12000_radiated_3000_waived_2000_recovered(tenant_a, scenario):
    loan, loss, accountant, booking, writer, reviewer, act = scenario
    accounting, legal, second = [
        _api(actor, tenant_a) for actor in (accountant, writer, reviewer)
    ]
    base = f"/api/v1/write-offs/{loss.pk}/"
    submit, review, receipt = [
        base + suffix + "/" for suffix in ("release", "review-release", "recover")
    ]
    data, doc = act("acte-0001")
    post = lambda client, path, fields: client.post(path, fields, format="json")
    assert post(legal, submit, data).status_code == 400
    assert post(accounting, base + "confirm/", booking).status_code == 200
    assert post(accounting, submit, data).status_code == 403
    for bad in (
        {"currency": "EUR"},
        {"effect_on": timezone.localdate() + timedelta(days=1)},
        {"effect_on": timezone.localdate() - timedelta(days=1)},
        {"amount": "12001"},
        {"evidence": booking["evidence"]},
    ):
        assert post(legal, submit, {**data, **bad}).status_code == 400
    created = post(legal, submit, data)
    assert created.status_code == 201, created.data
    assert post(legal, submit, data).status_code == 200
    assert post(legal, submit, {**data, "amount": "2999"}).status_code == 400
    assert post(legal, submit, {**data, "reference": "AUTRE"}).status_code == 400
    assert preservation_reason(doc)
    decision = {
        "release": created.data["id"],
        "approve": True,
        "comment": "Signataire et délégation contrôlés sur l’acte signé.",
    }
    assert Decimal(legal.get(base).data["post_loss"]["remaining"]) == 12000
    assert post(legal, review, decision).status_code == 403
    assert post(accounting, review, decision).status_code == 403
    assert post(second, review, decision).status_code == 200
    assert post(second, review, decision).status_code == 200
    assert post(second, review, {**decision, "approve": False}).status_code == 400
    assert CollectionFinancialPosting.objects.count() == 1
    _, movement = posting_fixture(loan, ref="RECU-001")
    movement["amount"] = "2000"
    assert (
        post(accounting, receipt, {**movement, "evidence": doc.pk}).status_code == 400
    )
    assert post(accounting, receipt, movement).status_code == 200
    assert (
        post(
            accounting, receipt, {**movement, "reference": "TROP", "amount": "7000.01"}
        ).status_code
        == 400
    )
    totals = legal.get(base).data["post_loss"]
    assert {key: Decimal(value) for key, value in totals.items()} == {
        "booked": 12000,
        "recovered": 2000,
        "waived": 3000,
        "remaining": 7000,
    }
    dossier_reader = reader_for(tenant_a, "view_creditapplication")
    dossier = dossier_reader.get(f"/api/v1/credit-applications/{loan.application_id}/")
    assert dossier.status_code == 200, dossier.data
    assert {
        key: Decimal(value) for key, value in dossier.data["post_loss"].items()
    } == {"booked": 12000, "recovered": 2000, "waived": 3000, "remaining": 7000}
    printed = printed_text(download(dossier_reader, loan.application))
    for label in (
        "capital radié comptabilisé",
        "capital encaissé après radiation",
        "capital remis par acte juridique",
        "capital restant dû après radiation",
    ):
        assert label in printed
    dashboard = portfolio_kpis(
        Loan.objects.filter(pk=loan.pk), Installment.objects.filter(loan=loan)
    )
    assert dashboard["outstanding"] == 0
    assert dashboard["loss_register"] == [
        {
            "currency": "XOF",
            "authorized": 0,
            "booked": 12000,
            "historical": 0,
            "recovered": 2000,
            "waived": 3000,
            "remaining": 7000,
        }
    ]
    rows = close_inventory(tenant_a.pk, "XOF", timezone.localdate(), None)
    close = close_summary(rows, Decimal(0))
    assert [act["reference"] for act in rows[0]["legal_releases"]] == ["ACTE-0001"]
    assert [p["kind"] for p in rows[0]["loss_postings"]] == ["LOSS", "RECOVERY"]
    assert list(
        map(
            Decimal,
            [
                close[k]
                for k in (
                    "observed_principal",
                    "booked_loss",
                    "post_loss_waived",
                    "post_loss_recovery",
                    "post_loss_remaining",
                )
            ],
        )
    ) == [0, 12000, 3000, 2000, 7000]
    other, _ = act("ACTE-0002")
    draft = post(legal, submit, {**other, "amount": "7000"})
    assert draft.status_code == 201
    assert (
        post(
            second, review, {**decision, "release": draft.data["id"], "approve": False}
        ).status_code
        == 200
    )
    assert Decimal(legal.get(base).data["post_loss"]["remaining"]) == 7000
    final_doc, _ = act("ACTE-0003")
    full = post(legal, submit, {**final_doc, "amount": "7000"})
    assert (
        post(second, review, {**decision, "release": full.data["id"]}).status_code
        == 200
    )
    assert Decimal(legal.get(base).data["post_loss"]["remaining"]) == 0
    assert (
        post(
            accounting, receipt, {**movement, "reference": "TARDIF", "amount": "0.01"}
        ).status_code
        == 400
    )


@pytest.mark.django_db(transaction=True)
def test_racing_receipt_and_legal_release_share_remaining_capital(tenant_a, scenario):
    if connection.vendor != "postgresql":
        pytest.skip("Ce test nécessite les verrous PostgreSQL.")
    loan, loss, accountant, booking, writer, reviewer, act = scenario
    base = f"/api/v1/write-offs/{loss.pk}/"
    assert (
        _api(accountant, tenant_a)
        .post(base + "confirm/", booking, format="json")
        .status_code
        == 200
    )
    data, _ = act("Acte-total")
    draft = _api(writer, tenant_a).post(
        base + "release/", {**data, "amount": 12000}, format="json"
    )
    assert draft.status_code == 201
    _, movement = posting_fixture(loan, ref="RECU-TOTAL")
    barrier = Barrier(2)

    def apply(args):
        actor, url, fields = args
        close_old_connections()
        try:
            with tenant_context(tenant_a.pk):
                barrier.wait(timeout=15)
                return (
                    _api(actor, tenant_a)
                    .post(base + url, fields, format="json")
                    .status_code
                )
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                apply,
                [
                    (accountant, "recover/", movement),
                    (
                        reviewer,
                        "review-release/",
                        {
                            "release": draft.data["id"],
                            "approve": True,
                            "comment": "Contrôle de délégation.",
                        },
                    ),
                ],
            )
        )
    assert sorted(responses) == [200, 400]
    assert Decimal(_api(writer, tenant_a).get(base).data["post_loss"]["remaining"]) == 0
    assert (
        loss.postings.filter(kind="RECOVERY").count()
        + loss.releases.filter(status=WriteOffRelease.Status.APPROVED).count()
    ) == 1
