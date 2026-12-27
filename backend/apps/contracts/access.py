"""Périmètre des dossiers accessibles lors de la contractualisation."""
from apps.common.access import apply_data_scope
from apps.common.tenancy import get_current_tenant_id
from apps.credits.models import CreditApplication


def visible_contract_applications(user):
    tenant_id = get_current_tenant_id()
    applications = CreditApplication.all_tenants.filter(tenant_id=tenant_id)
    if not tenant_id or not user or not user.has_perm("credits.view_creditapplication"):
        return applications.none()
    if not user.is_group_level and str(user.tenant_id) != str(tenant_id):
        return applications.none()
    return apply_data_scope(applications, user)


def can_read_contract_evidence(user):
    return bool(user and user.has_perms((
        "credits.view_creditapplication", "contracts.view_generatedcontract",
    )))


def credit_evidence_for_reader(application, user):
    """Projette les preuves à afficher sans toucher aux copies faisant foi."""
    approval = application.approval_snapshot or {}
    review = application.setup_review or {}
    if not can_read_contract_evidence(user):
        approval = {key: value for key, value in approval.items()
                    if key not in {"contracts", "required_contract_revisions", "baseline_contracts"}}
        snapshot = review.get("snapshot")
        if isinstance(snapshot, dict) and "contracts" in snapshot:
            review = {
                **review,
                "snapshot": {key: value for key, value in snapshot.items() if key != "contracts"},
            }
    return approval, review
