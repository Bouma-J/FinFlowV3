from pathlib import Path

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection

from apps.common.tenancy import tenant_context
from apps.contracts.models import GeneratedContract
from apps.credits.models import CreditApplication
from apps.documents.models import Document, DocumentCategory


@pytest.mark.django_db
def test_restore_query_finds_current_dossier_evidence_and_contracts(tenant_a, client_a, product_a):
    if connection.vendor != "postgresql":
        pytest.skip("La requête d'exploitation est exécutée sur PostgreSQL.")
    with tenant_context(tenant_a.pk):
        dossier = CreditApplication.objects.create(
            tenant=tenant_a, client=client_a, product=product_a, amount_requested=10000, duration_months=6,
        )
        category = DocumentCategory.objects.create(tenant=tenant_a, code="RECETTE", label="Attestation")
        evidence = Document.objects.create(tenant=tenant_a, name="Preuve de recette", category=category,
            file="recette/preuve.pdf", sha256="a" * 64,
            content_type=ContentType.objects.get_for_model(dossier), object_id=dossier.pk)
        Document.including_deleted.create(tenant=tenant_a, name="Ancienne pièce", category=category,
            file="recette/remplacee.pdf", is_deleted=True, content_type=evidence.content_type, object_id=dossier.pk)
        held = Document.including_deleted.create(tenant=tenant_a, name="Pièce retirée et gelée", category=category,
            file="recette/litige.pdf", is_deleted=True, hold_reason="Litige", sha256="b"*64,
            content_type=evidence.content_type, object_id=dossier.pk)
        contract = GeneratedContract.objects.create(tenant=tenant_a, application=dossier, template_name="Acte",
            status="SIGNED", file="recette/contrat.docx", signed_file="recette/contrat-signe.pdf")
        sql = Path(__file__).resolve().parents[2] / "deploy/backup/dossier-files.sql"
        with connection.cursor() as cursor:
            cursor.execute(sql.read_text(encoding="utf-8"))
            rows, = cursor.fetchone()
        assert {(row["kind"], row["dossier"], row["file"], row["sha256"]) for row in rows} == {
            ("GED", str(dossier.pk), evidence.file.name, evidence.sha256),
            ("GED", str(dossier.pk), held.file.name, held.sha256),
            ("contrat", str(dossier.pk), contract.file.name, ""),
            ("contrat", str(dossier.pk), contract.signed_file.name, ""),
        }
