"""Déclarations des variables manuelles et noms réservés aux données du dossier."""
import re

from jinja2.defaults import DEFAULT_NAMESPACE
from rest_framework.exceptions import ValidationError


_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SIGNATURE_VARIABLES = {"signataires", "signataires_texte", "mode_signature"}
SURETY_SIGNATURE_VARIABLES = {"caution_signataires", "caution_signataires_texte", "caution_mode_signature"}


def automatic_variables(tenant_id=None):
    from .context import VARIABLE_CATALOG

    names = {key for group in VARIABLE_CATALOG for key, _ in group["items"]}
    # Ces clés existent aussi dans des modèles créés avant leur documentation.
    names.update({"tarification", "surety_terms", "caution_type_engagement_code", "garantie_proprietaires",
                  "setup_schedule", "rendered_variables"})
    for prefix in ("caution", "garantie", "responsable"):
        fields = {
            key.removeprefix(prefix + "_") for key in names - SURETY_SIGNATURE_VARIABLES
            if key.startswith(prefix + "_")
        }
        if prefix == "responsable":
            fields.update({"poste", "nom", "prenom", "telephone", "nom_complet"})
        names.update(f"{prefix}{index}_{field}" for index in ("", 1, 2, 3, 4, 5) for field in fields)
    names.update(SIGNATURE_VARIABLES | SURETY_SIGNATURE_VARIABLES)
    if tenant_id:
        from .kyc_variables import kyc_variable_catalog

        names.update(key for key, _ in kyc_variable_catalog(tenant_id))
    return names


def validate_declarations(extra_fields, required_variables, automatic):
    if not isinstance(extra_fields, list):
        raise ValidationError({"extra_fields": "Fournissez une liste de champs manuels."})
    manual = set()
    for field in extra_fields:
        key = field.get("key") if isinstance(field, dict) else None
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise ValidationError({"extra_fields": "Chaque champ doit avoir une clé sans espace, commençant par une lettre ou un souligné."})
        reserved_signature = re.fullmatch(r"caution[1-5]?_(signataires(?:_texte)?|mode_signature)", key)
        if key in automatic or key in DEFAULT_NAMESPACE or key.startswith(("kyc_client_", "signataire")) or reserved_signature:
            raise ValidationError({"extra_fields": f"« {key} » est une variable réservée. Renommez le champ manuel."})
        if key in manual:
            raise ValidationError({"extra_fields": f"Le champ manuel « {key} » est déclaré plusieurs fois."})
        manual.add(key)

    if not isinstance(required_variables, list) or any(not isinstance(key, str) for key in required_variables):
        raise ValidationError({"required_variables": "Fournissez une liste de noms de variables obligatoires."})
    unknown = set(required_variables) - automatic - manual
    if unknown:
        raise ValidationError({"required_variables": "Variables obligatoires inconnues : " + ", ".join(sorted(unknown))})
    return manual


def apply_manual_values(context, template, values):
    automatic = automatic_variables() | context.keys()
    manual = validate_declarations(
        template.extra_fields if template else [], template.required_variables if template else [], automatic,
    )
    if not isinstance(values, dict):
        raise ValidationError({"extra_values": "Fournissez les valeurs manuelles sous forme d’objet."})
    unexpected = values.keys() - manual
    if unexpected:
        raise ValidationError({"extra_values": "Champs manuels non déclarés ou réservés : " + ", ".join(sorted(unexpected))})
    for key in manual:
        value = values.get(key)
        if value is not None and not isinstance(value, (str, bool, int, float)):
            raise ValidationError({"extra_values": f"Valeur non prise en charge pour « {key} »."})
        context[key] = "" if value is None else value


def is_missing(value):
    if isinstance(value, str):
        return not value.strip()
    return value is None or value == [] or value == {}
