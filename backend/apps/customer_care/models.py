from django.conf import settings
from django.db import models
from apps.common.models import TenantScopedModel


class ComplaintPolicy(TenantScopedModel):
    reference = models.CharField(max_length=120)
    effective_from = models.DateField()
    framework = models.CharField(max_length=16, choices=[("INTERNAL", "Politique de la filiale"), ("UMOA_2027", "Circulaire 005-2026/CB/CS")])
    receipt_days = models.PositiveSmallIntegerField()
    credit_days = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Vide pour un mois calendaire")
    payment_days = models.PositiveSmallIntegerField()
    response_from_receipt = models.BooleanField(default=True)
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    approved_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "effective_from"], name="unique_complaint_policy_date")]
        ordering = ["-effective_from"]
        permissions = [("approve_complaintpolicy", "Publier une politique de réclamations")]


class Complaint(TenantScopedModel):
    application = models.ForeignKey("credits.CreditApplication", null=True, blank=True, on_delete=models.PROTECT, related_name="complaints")
    agency = models.ForeignKey("tenants.Agency", null=True, on_delete=models.PROTECT)
    claimant_reference = models.CharField(max_length=160)
    service = models.CharField(max_length=16, choices=[("CREDIT", "Crédit"), ("PAYMENT", "Paiement ou monnaie électronique"), ("OTHER", "Autre service")])
    channel = models.CharField(max_length=16, choices=[("BRANCH", "Agence"), ("PHONE", "Téléphone"), ("MAIL", "Courrier ou courriel"), ("EXTERNAL", "Service externe")])
    subject = models.CharField(max_length=255)
    filed_at = models.DateTimeField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    policy = models.ForeignKey(ComplaintPolicy, null=True, on_delete=models.PROTECT)
    receipt_due = models.DateField(null=True)
    response_due = models.DateField(null=True)
    status = models.CharField(max_length=12, default="FILED", choices=[
        ("FILED", "Déposée"), ("RECEIVED", "Récépissé délivré"), ("ANSWERED", "Réponse remise"),
        ("APPEALED", "Recours en cours"), ("CLOSED", "Clôturée")])

    class Meta:
        ordering = ["-filed_at", "pk"]
        permissions = [("respond_complaint", "Instruire et clore une réclamation"), ("export_complaint", "Exporter le registre des réclamations")]


class ComplaintEvent(TenantScopedModel):
    complaint = models.ForeignKey(Complaint, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=12, choices=[
        ("RECEIPT", "Récépissé délivré"), ("RESPONSE", "Réponse remise"), ("APPEAL", "Recours"), ("CLOSE", "Clôture")])
    occurred_at = models.DateTimeField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reference = models.CharField(max_length=160)
    note = models.CharField(max_length=500)

    class Meta:
        ordering = ["occurred_at", "created_at"]
        constraints = [models.UniqueConstraint(fields=["complaint", "kind", "reference"], name="unique_complaint_delivery")]
