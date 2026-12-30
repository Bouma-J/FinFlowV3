from pathlib import Path
import re

import pytest
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import FileField

from apps.common.tenancy import tenant_context
from apps.contracts.models import GeneratedContract
from apps.credits.models import CreditApplication
from apps.documents.models import Document, DocumentCategory


SQL = Path(__file__).resolve().parents[2] / "deploy/backup/dossier-files.sql"


def test_restore_catalog_covers_every_model_file_field():
    catalog = {table: set(columns.split()) for table, columns in re.findall(
        r"\('([a-z_]+)', '[^']+', '([a-z_ ]+)', '[a-z_]*'\)", SQL.read_text(encoding="utf-8")
    )}
    for model in apps.get_models():
        fields = {field.column for field in model._meta.fields if isinstance(field, FileField)}
        assert fields <= catalog.get(model._meta.db_table, set()), model._meta.label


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
        retained = Document.including_deleted.create(tenant=tenant_a, name="Ancienne pièce", category=category,
            file="recette/remplacee.pdf", is_deleted=True, content_type=evidence.content_type, object_id=dossier.pk)
        held = Document.including_deleted.create(tenant=tenant_a, name="Pièce retirée et gelée", category=category,
            file="recette/litige.pdf", is_deleted=True, hold_reason="Litige", sha256="b"*64,
            content_type=evidence.content_type, object_id=dossier.pk)
        contract = GeneratedContract.objects.create(tenant=tenant_a, application=dossier, template_name="Acte",
            status="SIGNED", file="recette/contrat.docx", signed_file="recette/contrat-signe.pdf")
        client_a.id_document_scan = "~nas/kyc/identite.pdf"
        client_a.save(update_fields=["id_document_scan"])
        dossier.approval_snapshot = {"analysis_documents": [{"file": "archive/analyse.pdf"}]}
        dossier.save(update_fields=["approval_snapshot"])
        with connection.cursor() as cursor:
            definition, query = SQL.read_text(encoding="utf-8").rsplit("$files$;", 1)
            cursor.execute(definition + "$files$;")
            cursor.execute(query)
            rows = [row for row, in cursor.fetchall()]
        assert {(row["kind"], row["dossier"], row["file"], row["sha256"]) for row in rows} == {
            ("GED", str(dossier.pk), evidence.file.name, evidence.sha256),
            ("GED", str(dossier.pk), retained.file.name, ""),
            ("GED", str(dossier.pk), held.file.name, held.sha256),
            ("contrat", str(dossier.pk), contract.file.name, ""),
            ("contrat", str(dossier.pk), contract.signed_file.name, ""),
            ("KYC client", str(client_a.pk), client_a.id_document_scan.name, ""),
            ("décision / analyse financière", str(dossier.pk), "archive/analyse.pdf", ""),
        }
