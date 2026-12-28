from django.conf import settings
from django.db import models

from apps.common.models import TenantScopedModel


class LocalLoanStatement(TenantScopedModel):
    """Arrêté de caisse ou bancaire rapproché du prêt et de sa pièce GED."""

    loan = models.ForeignKey("credits.Loan", on_delete=models.PROTECT, related_name="local_statements")
    reference = models.CharField(max_length=100)
    as_of = models.DateField()
    currency = models.CharField(max_length=3)
    principal_balance = models.DecimalField(max_digits=18, decimal_places=2)
    total_balance = models.DecimalField(max_digits=18, decimal_places=2)
    overdue_amount = models.DecimalField(max_digits=18, decimal_places=2)
    oldest_due = models.DateField(null=True, blank=True)
    evidence = models.ForeignKey("documents.Document", on_delete=models.PROTECT)
    evidence_version = models.PositiveIntegerField()
    evidence_sha256 = models.CharField(max_length=64)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    movements = models.JSONField(default=list)

    class Meta:
        ordering = ["-as_of", "-created_at"]
        constraints = [models.UniqueConstraint(fields=["loan", "reference"], name="unique_local_statement_ref")]


class LocalStatementPosting(models.Model):
    statement = models.ForeignKey(LocalLoanStatement, on_delete=models.PROTECT, related_name="postings")
    repayment = models.OneToOneField("collections.Repayment", on_delete=models.PROTECT, related_name="statement_posting")
