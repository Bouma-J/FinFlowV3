"""Protection des pièces utilisées dans les opérations financières."""

from apps.credits.models import CreditApplication


def preservation_reason(document):
    if document.hold_reason:
        return "Cette pièce est sous gel de conservation."
    if hasattr(document, "committee_task") or document.credit_conditions.exists():
        return "Cette pièce a servi à une décision ou à la levée d’une réserve."
    from .models import DocumentRenewal
    if DocumentRenewal.all_tenants.filter(replacement=document, completed_at__isnull=False).exists():
        return "Cette version justifie un renouvellement clôturé."
    if document.localloanstatement_set.exists() or document.collection_postings.exists():
        return "Cette version justifie un mouvement ou un arrêté de prêt."
    if document.local_funding_payments.exists() or document.local_funding_terms.exists():
        return "Cette version justifie le versement initial du prêt."
    if document.write_off_releases.exists():
        return "Cette version justifie un acte de remise de créance."
    if document.exposure_observations.exclude(status="DRAFT").exists():
        return "Cette version justifie une situation d’engagements."
    if document.dation_settlements.exists() or document.dation_settlement_bases.exists():
        return "Cette version justifie une cession ou une répartition du produit d’une dation."
    if document.client_controls.exists():
        return "Cette version justifie le registre de vigilance ou de relations du client."
    if hasattr(document, "portfolio_closes") and document.portfolio_closes.exists():
        return "Cette version justifie un arrêté de portefeuille."
    if hasattr(document, "credit_offer_receipts") and document.credit_offer_receipts.exists():
        return "Cette version justifie la remise des conditions au client."
    if document.content_type_id and document.content_type.natural_key() == ("credits", "creditapplication"):
        evidence = CreditApplication.all_tenants.filter(
            tenant_id=document.tenant_id, pk=document.object_id,
        ).values("cbs_settlement", "approval_snapshot__documents").first() or {}
        state = evidence.get("cbs_settlement") or {}
        if any(row.get("document") == str(document.pk) for row in state.get("reconciliations", [])):
            return "Cette version justifie un rapprochement bancaire."
        def recorded(rows):
            return any(isinstance(row, dict) and row.get("id") == str(document.pk)
                       for row in (rows or []))
        if recorded(evidence.get("approval_snapshot__documents")):
            return "Cette version figure dans les pièces conservées à l’accord."
        from apps.workflow.models import ApprovalTask
        decisions = ApprovalTask.all_tenants.filter(
            tenant_id=document.tenant_id, instance__content_type_id=document.content_type_id,
            instance__object_id=document.object_id, decision_snapshot__has_key="documents",
        ).values_list("decision_snapshot__documents", flat=True)
        if any(recorded(rows) for rows in decisions):
            return "Cette version figure dans les pièces présentées à une décision du circuit."
    return ""
