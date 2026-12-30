"""Contrôle et rendu des mêmes balises pour les modèles Word et Excel."""
import io
import re

from django.core.files.base import ContentFile
from django.db.models.fields.files import FieldFile
from jinja2 import Undefined, meta, nodes
from jinja2.sandbox import SandboxedEnvironment
from jinja2.visitor import NodeVisitor
from rest_framework.exceptions import ValidationError

from .variable_validation import (
    SIGNATURE_VARIABLES, SURETY_SIGNATURE_VARIABLES, automatic_variables, is_missing,
    validate_declarations,
)

_TOKEN_RE = re.compile(r"{{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*}}")
_SIGNER_MESSAGE = "Sélectionnez les signataires et leurs pouvoirs pour cet acte."
_SURETY_SIGNER_MESSAGE = "Sélectionnez les signataires et leurs pouvoirs pour la caution de cet acte."


class ContractRenderError(Exception):
    """Erreur lisible pour l'administrateur du modèle ou le gestionnaire de crédit."""


class _ContractUndefined(Undefined):
    def _check_value(self):
        if self._undefined_name in SIGNATURE_VARIABLES:
            raise ContractRenderError(_SIGNER_MESSAGE)
        if self._undefined_name in SURETY_SIGNATURE_VARIABLES:
            raise ContractRenderError(_SURETY_SIGNER_MESSAGE)
        if isinstance(self._undefined_obj, dict):
            raise ContractRenderError(f"Champ de liste ou de dictionnaire inconnu : {self._undefined_name}.")

    def __str__(self):
        self._check_value()
        return super().__str__()

    def __iter__(self):
        self._check_value()
        return super().__iter__()


def _read_file(file):
    if isinstance(file, FieldFile) and file._committed:
        if not file.name:
            raise ContractRenderError("Ajoutez un fichier au modèle de contrat avant de le générer.")
        try:
            with file.storage.open(file.name, "rb") as source:
                return io.BytesIO(source.read())
        except OSError as exc:
            raise ContractRenderError("Le fichier du modèle est inaccessible dans le stockage documentaire.") from exc
    position = file.tell()
    try:
        file.seek(0)
        return io.BytesIO(file.read())
    finally:
        file.seek(position)


def _list_fields(automatic):
    schemas = {
        plural: {key.removeprefix(prefix) for key in automatic - SURETY_SIGNATURE_VARIABLES if key.startswith(prefix)}
        for plural, prefix in (("garanties", "garantie_"), ("responsables", "responsable_"), ("cautions", "caution_"))
    }
    schemas["echeancier"] = {"numero", "date", "capital", "interet", "epargne", "total", "solde"}
    schemas["signataires"] = {"nom_complet", "qualite", "reference_pouvoir", "debut_pouvoir", "fin_pouvoir", "mode_signature"}
    schemas["caution_signataires"] = schemas["signataires"]
    schemas.update({key: {"nature", "poids", "description"} for key in automatic if re.fullmatch(r"garantie[1-5]?_bijoux", key)})
    return schemas


class _LoopFields(NodeVisitor):
    """Vérifie les attributs statiquement identifiables dans les boucles documentées."""
    def __init__(self, schemas):
        self.schemas = schemas
        self.records = {}

    def visit_For(self, node):
        self.visit(node.iter)
        saved = self.records.copy()
        if isinstance(node.target, nodes.Name):
            key = node.target.name
            self.records.pop(key, None)
            if isinstance(node.iter, nodes.Name) and node.iter.name in self.schemas:
                self.records[key] = self.schemas[node.iter.name]
        for child in node.body:
            self.visit(child)
        self.records = saved
        for child in node.else_:
            self.visit(child)

    def _check(self, obj, field):
        if isinstance(obj, nodes.Name):
            name, fields = obj.name, self.records.get(obj.name)
        elif isinstance(obj, nodes.Getitem) and isinstance(obj.node, nodes.Name) and isinstance(obj.arg, nodes.Const) and isinstance(obj.arg.value, int):
            name, fields = obj.node.name, self.schemas.get(obj.node.name)
        else:
            return
        if fields is not None and field not in fields and field not in dir(dict):
            raise ContractRenderError(f"Champ de liste inconnu : {name}.{field}.")

    def visit_Getattr(self, node):
        self._check(node.node, node.attr)
        self.generic_visit(node)

    def visit_Getitem(self, node):
        if isinstance(node.arg, nodes.Const) and isinstance(node.arg.value, str):
            self._check(node.node, node.arg.value)
        self.generic_visit(node)


def _word_names(doc, env, schemas):
    doc.init_docx()
    parts = [doc.get_xml()]
    for uri in (doc.HEADER_URI, doc.FOOTER_URI):
        parts.extend(doc.get_part_xml(part) for _, part in doc.get_headers_footers(uri))
    parts.extend(
        part.blob.decode("utf-8") for part in doc.docx.part.package.parts
        if part.content_type.endswith(".footnotes+xml")
    )
    sources = [doc.patch_xml(xml) for xml in parts]
    # docxtpl rend également ces propriétés textuelles du document.
    properties = ("author", "comments", "identifier", "language", "subject", "title")
    sources.extend(getattr(doc.docx.core_properties, key) or "" for key in properties)
    names = set()
    for source in sources:
        tree = env.parse(source)
        names.update(meta.find_undeclared_variables(tree))
        _LoopFields(schemas).visit(tree)
    return names


def _excel_cells(book):
    for sheet in book.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and any(tag in cell.value for tag in ("{{", "{%", "{#")):
                    yield cell


def _check_names(names, known, required, context):
    unknown = names - known
    if unknown:
        raise ContractRenderError("Balises inconnues ou indisponibles : " + ", ".join(sorted(unknown)))
    absent = set(required) - names
    if absent:
        raise ContractRenderError("Variables obligatoires absentes du modèle : " + ", ".join(sorted(absent)))
    if context is not None:
        from .context import schedule_variables
        schedule_keys = set(schedule_variables([])) | {"date_mise_a_disposition"}
        if "echeancier" in context and not context["echeancier"] and names & schedule_keys:
            raise ContractRenderError("L'échéancier doit être complété pour générer ce document.")
        missing = [key for key in required if is_missing(context.get(key))]
        if missing:
            raise ContractRenderError("Variables obligatoires à renseigner : " + ", ".join(missing))


def process_template(file, engine, tenant_id, extra_fields, required, *, context=None, generate=False, used_variables=None):
    """Même inspection au dépôt, avant la mise en file et lors de la production de l'acte."""
    # Au dépôt : dictionnaire de la filiale. À la génération : uniquement les
    # champs KYC autorisés par la configuration effectivement rattachée au dossier.
    if context is None:
        automatic = automatic_variables(tenant_id)
    else:
        automatic = automatic_variables() | {key for key in context if key.startswith("kyc_client_")}
    manual = validate_declarations(extra_fields, required, automatic)
    known = automatic | manual
    schemas = _list_fields(automatic)
    try:
        buffer = _read_file(file)
        if engine == "XLSX":
            from openpyxl import load_workbook

            book = load_workbook(buffer)
            names = set()
            for cell in _excel_cells(book):
                remaining = _TOKEN_RE.sub("", cell.value)
                if any(tag in remaining for tag in ("{{", "{%", "{#")):
                    raise ContractRenderError(f"Balise Excel invalide dans {cell.parent.title}!{cell.coordinate}. Exemple accepté : {{{{ client_nom }}}}.")
                names.update(_TOKEN_RE.findall(cell.value))
            _check_names(names, known, required, context)
            if used_variables is not None:
                used_variables.update(names)
            lists = names & (schemas.keys() | {"tarification", "surety_terms", "frais_detail"})
            if lists:
                raise ContractRenderError("Excel attend une valeur simple pour chaque balise : " + ", ".join(sorted(lists)))
            if context is not None and names & SIGNATURE_VARIABLES and not context.get("signataires"):
                raise ContractRenderError(_SIGNER_MESSAGE)
            if context is not None and names & SURETY_SIGNATURE_VARIABLES and not context.get("caution_signataires"):
                raise ContractRenderError(_SURETY_SIGNER_MESSAGE)
            if generate:
                values = {key: "" if context.get(key) is None else str(context[key]) for key in names}
                for cell in _excel_cells(book):
                    original_type = cell.data_type
                    cell.value = _TOKEN_RE.sub(lambda match: values[match[1]], cell.value)
                    if original_type != "f" and cell.data_type in {"f", "e"}:
                        cell.data_type = "s"
                out = io.BytesIO()
                book.save(out)
                return out.getvalue()
        else:
            from docxtpl import DocxTemplate

            class ContractWordTemplate(DocxTemplate):
                def render_properties(self, context, jinja_env=None):
                    # python-docx échappe les propriétés lorsqu'il les écrit en XML.
                    super().render_properties(context, jinja_env.overlay(autoescape=False))

            doc = ContractWordTemplate(buffer)
            env = SandboxedEnvironment(undefined=_ContractUndefined, autoescape=True)
            names = _word_names(doc, env, schemas)
            _check_names(names, known, required, context)
            if used_variables is not None:
                used_variables.update(names)
            unavailable = set()
            if context is not None:
                if not context.get("signataires"):
                    unavailable.update(names & SIGNATURE_VARIABLES)
                if not context.get("caution_signataires"):
                    unavailable.update(names & SURETY_SIGNATURE_VARIABLES)
            if generate or unavailable:
                word_context = {key: value for key, value in context.items() if key not in unavailable}
                doc.render(word_context, jinja_env=env)
                if generate:
                    out = io.BytesIO()
                    doc.save(out)
                    return out.getvalue()
    except ContractRenderError:
        raise
    except Exception as exc:
        raise ContractRenderError(f"Impossible de lire ou de produire le modèle {engine} : {exc}") from exc


def _stored_engine(template):
    return "XLSX" if template.engine == "XLSX" or (template.file.name or "").lower().endswith(".xlsx") else "DOCX"


def _render_with_context(file, context, engine):
    automatic = automatic_variables()
    extra = [{"key": key} for key in context if key not in automatic and not key.startswith("kyc_client_")]
    return process_template(file, engine, None, extra, [], context=context, generate=True)


def render_docx(template_file, context):
    """Rendu autonome d'un modèle Word à partir d'un contexte déjà assemblé."""
    return _render_with_context(template_file, context, "DOCX")


def render_xlsx(template_file, context):
    """Rendu autonome d'un modèle Excel à partir d'un contexte déjà assemblé."""
    return _render_with_context(template_file, context, "XLSX")


def inspect_contract(template, context):
    try:
        process_template(
            template.file, _stored_engine(template), template.tenant_id, template.extra_fields,
            template.required_variables, context=context,
        )
    except ContractRenderError as exc:
        raise ValidationError({"detail": str(exc)}) from exc


def render_template(template, context):
    """Produit le document à partir de la même configuration que la validation."""
    engine = _stored_engine(template)
    used_variables = set()
    data = process_template(
        template.file, engine, template.tenant_id, template.extra_fields,
        template.required_variables, context=context, generate=True, used_variables=used_variables,
    )
    ref = context.get("dossier_reference") or "dossier"
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", template.name).strip("_") or "contrat"
    rendered = ContentFile(data, name=f"{slug}_{ref}.{engine.lower()}")
    rendered.used_variables = sorted(used_variables)
    return rendered
