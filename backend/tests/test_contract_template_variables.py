import io

import pytest
from django.core.files.base import ContentFile
from docx import Document
from openpyxl import Workbook, load_workbook
from rest_framework.exceptions import ValidationError

from apps.contracts.models import ContractTemplate
from apps.contracts.rendering import ContractRenderError, process_template
from apps.contracts.serializers import ContractTemplateSerializer
from apps.contracts.variable_validation import apply_manual_values


def template_file(text, engine="DOCX", header=None):
    stream = io.BytesIO()
    if engine == "DOCX":
        doc = Document()
        doc.add_paragraph(text)
        if header:
            doc.sections[0].header.paragraphs[0].text = header
        doc.save(stream)
    else:
        book = Workbook()
        book.active["A1"] = text
        book.save(stream)
    return ContentFile(stream.getvalue(), name=f"acte.{engine.lower()}")


@pytest.mark.parametrize("engine", ("DOCX", "XLSX"))
def test_unknown_names_and_upload_position(engine):
    file = template_file("{{ client_inconnu }}", engine)
    serializer = ContractTemplateSerializer(data={"name": "Acte", "file": file})
    assert not serializer.is_valid()
    assert "client_inconnu" in str(serializer.errors["file"])
    assert not file.closed and file.tell() == 0
    file.seek(2)
    with pytest.raises(ContractRenderError, match="client_inconnu"):
        process_template(file, engine, None, [], [], context={}, generate=True)
    assert file.tell() == 2


@pytest.mark.parametrize("key", [
    "client_cni", "garantie5_chassis", "responsable_nom", "caution4_nom",
    "kyc_client_test", "signataires_texte", "caution_signataires", "caution2_signataires", "tarification",
])
def test_automatic_keys_cannot_be_declared_or_supplied_as_manual(key):
    template = ContractTemplate(extra_fields=[{"key": key}], required_variables=[])
    with pytest.raises(ValidationError, match=key):
        apply_manual_values({}, template, {key: "test"})
    template.extra_fields = []
    with pytest.raises(ValidationError, match=key):
        apply_manual_values({}, template, {key: "test"})


@pytest.mark.parametrize("value", [0, False, "Choix"])
def test_required_manual_values_include_zero_and_false(value):
    template = ContractTemplate(extra_fields=[{"key": "temoin"}], required_variables=["temoin"])
    ctx = {}
    apply_manual_values(ctx, template, {"temoin": value})
    file = template_file("{{ temoin }}", "XLSX")
    binary = process_template(file, "XLSX", None, template.extra_fields, template.required_variables, context=ctx, generate=True)
    assert load_workbook(io.BytesIO(binary)).active["A1"].value == str(value)
    with pytest.raises(ContractRenderError, match="à renseigner : temoin"):
        process_template(file, "XLSX", None, template.extra_fields, template.required_variables, context={"temoin": "  "})
    with pytest.raises(ContractRenderError, match="absentes du modèle"):
        process_template(file, "XLSX", None, template.extra_fields, ["client_nom"])


def test_word_loops_and_headers_are_validated():
    source = "{% for c in cautions %}{{ c.nom|upper }}{% endfor %} {{ caution4_nom }}"
    render = process_template(template_file(source), "DOCX", None, [], [], context={"cautions": [{"nom": "Exemple"}]}, generate=True)
    assert Document(io.BytesIO(render)).paragraphs[0].text.strip() == "EXEMPLE"
    with pytest.raises(ContractRenderError, match="c.nomm"):
        process_template(template_file(source.replace("c.nom|", "c.nomm|")), "DOCX", None, [], [])
    with pytest.raises(ContractRenderError, match="erreur_entete"):
        process_template(template_file(source, header="{{ erreur_entete }}"), "DOCX", None, [], [])
    with pytest.raises(ContractRenderError, match="cautions.nomm"):
        process_template(template_file("{{ cautions[0].nomm }}"), "DOCX", None, [], [])


def test_word_table_row_loop_keeps_its_local_variable():
    doc = Document()
    table = doc.add_table(rows=3, cols=1)
    for index, tag in enumerate(("{%tr for c in cautions %}", "{{ c.nom }}", "{%tr endfor %}")):
        table.cell(index, 0).text = tag
    stream = io.BytesIO()
    doc.save(stream)
    rendered = process_template(
        ContentFile(stream.getvalue()), "DOCX", None, [], [],
        context={"cautions": [{"nom": "A"}, {"nom": "B"}]}, generate=True,
    )
    assert [row.cells[0].text for row in Document(io.BytesIO(rendered)).tables[0].rows] == ["A", "B"]


def test_legacy_template_can_be_withdrawn_repaired_and_reactivated():
    template = ContractTemplate(name="Acte", file=template_file("{{ ancienne_coquille }}"), is_active=True)
    disabling = ContractTemplateSerializer(template, data={"is_active": False}, partial=True)
    assert disabling.is_valid(), disabling.errors
    template.is_active = False
    activating = ContractTemplateSerializer(template, data={"is_active": True}, partial=True)
    assert not activating.is_valid() and "ancienne_coquille" in str(activating.errors)
    repair = ContractTemplateSerializer(template, data={"is_active": True, "file": template_file("{{ client_nom }}")}, partial=True)
    assert repair.is_valid(), repair.errors


def test_custom_kyc_tags_use_tenant_catalog_on_import_then_context_of_actual_file(monkeypatch):
    from apps.contracts import kyc_variables

    key = "kyc_client_test"
    monkeypatch.setattr(kyc_variables, "kyc_variable_catalog", lambda tenant: [(key, "Test")] if tenant == "A" else [])
    file = template_file("{{ " + key + " }}")
    process_template(file, "DOCX", "A", [], [key])
    with pytest.raises(ContractRenderError, match=key):
        process_template(file, "DOCX", "B", [], [])
    with pytest.raises(ContractRenderError, match=key):
        process_template(file, "DOCX", "A", [], [], context={})
    blob = process_template(file, "DOCX", "A", [], [key], context={key: "Valide"}, generate=True)
    assert Document(io.BytesIO(blob)).paragraphs[0].text == "Valide"


def test_signatories_required_for_direct_output_and_loop_but_optional_in_conditional():
    for text in ("{{ signataires_texte }}", "{% for s in signataires %}{{ s.nom_complet }}{% endfor %}"):
        with pytest.raises(ContractRenderError, match="Sélectionnez les signataires"):
            process_template(template_file(text), "DOCX", None, [], [], context={"signataires": []})
    optional = "{% if signataires %}{{ signataires_texte }}{% else %}Emprunteur{% endif %}"
    result = process_template(template_file(optional), "DOCX", None, [], [], context={"signataires": []}, generate=True)
    assert Document(io.BytesIO(result)).paragraphs[0].text == "Emprunteur"


@pytest.mark.parametrize("engine", ("DOCX", "XLSX"))
def test_surety_signers_are_independent_of_borrower(engine):
    file = template_file("{{ caution_signataires_texte }}", engine)
    borrower = {"signataires": [{"nom_complet": "Emprunteur"}], "signataires_texte": "Emprunteur"}
    with pytest.raises(ContractRenderError, match="caution de cet acte"):
        process_template(file, engine, None, [], [], context=borrower)
    surety = {"caution_signataires": [{"nom_complet": "Mandataire"}], "caution_signataires_texte": "Mandataire"}
    blob = process_template(file, engine, None, [], [], context=surety, generate=True)
    if engine == "DOCX":
        assert Document(io.BytesIO(blob)).paragraphs[0].text == "Mandataire"
    else:
        assert load_workbook(io.BytesIO(blob)).active["A1"].value == "Mandataire"
    with pytest.raises(ContractRenderError, match="Sélectionnez les signataires"):
        process_template(template_file("{{ signataires_texte }}", engine), engine, None, [], [], context=surety)
    with pytest.raises(ContractRenderError, match="caution2_signataires"):
        process_template(template_file("{{ caution2_signataires }}", engine), engine, None, [], [])


@pytest.mark.parametrize("text", ["{{ signataires }}", "{{ frais_detail }}", "{% for s in signataires %}", "{{ s.nom }}", "{{ client_nom"])
def test_excel_accepts_only_scalar_tags(text):
    with pytest.raises(ContractRenderError):
        process_template(template_file(text, "XLSX"), "XLSX", None, [], [])


def test_word_preserves_xml_characters_in_company_name():
    label = "Exemple <Services> & Associés"
    doc = Document()
    doc.add_paragraph("{{ societe_nom }}")
    doc.core_properties.title = "{{ societe_nom }}"
    stream = io.BytesIO()
    doc.save(stream)
    blob = process_template(ContentFile(stream.getvalue()), "DOCX", None, [], [], context={"societe_nom": label}, generate=True)
    rendered = Document(io.BytesIO(blob))
    assert rendered.paragraphs[0].text == rendered.core_properties.title == label


def test_excel_keeps_identity_as_text_and_preserves_existing_formula_type():
    file = template_file("{{ societe_nom }}", "XLSX")
    book = load_workbook(file)
    book.active["A2"] = "=1+{{ nombre_cautions }}"
    stream = io.BytesIO()
    book.save(stream)
    ctx = {"societe_nom": "=Exemple", "nombre_cautions": 1}
    result = process_template(ContentFile(stream.getvalue()), "XLSX", None, [], [], context=ctx, generate=True)
    sheet = load_workbook(io.BytesIO(result)).active
    assert (sheet["A1"].value, sheet["A1"].data_type) == ("=Exemple", "s")
    assert (sheet["A2"].value, sheet["A2"].data_type) == ("=1+1", "f")
