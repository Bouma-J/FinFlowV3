"""Données KYC que la configuration autorise à utiliser dans les contrats."""
from datetime import date

from apps.configuration.services import active_profiles


def kyc_variable_catalog(tenant_id):
    """Clés publiées dans un profil groupe ou filiale, avant choix d'un dossier."""
    profiles = active_profiles(None)
    if tenant_id:
        profiles += active_profiles(tenant_id)
    labels = {}
    for profile in profiles:
        for field in profile.overrides.get("forms", {}).get("client_fields", []):
            if field.get("contract_variable"):
                labels["kyc_client_" + field["id"]] = field["label"]
    return sorted(labels.items())


def custom_kyc_values(configuration, client):
    result = {}
    for field in configuration["forms"]["client_fields"]:
        if not field.get("contract_variable"):
            continue
        value = (client.custom_fields or {}).get(field["id"])
        if value is None or value == "":
            value = ""
        elif isinstance(value, bool):
            value = "Oui" if value else "Non"
        elif field["type"] == "date":
            try:
                value = date.fromisoformat(str(value)).strftime("%d/%m/%Y")
            except ValueError:
                value = ""
        result["kyc_client_" + field["id"]] = value
    return result
