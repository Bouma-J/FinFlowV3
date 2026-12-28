"""Snapshots de reporting matérialisés (consolidation Groupe à grande échelle)."""
import uuid

from django.db import models
from apps.common.models import TenantScopedModel


class LoanPerformanceObservation(models.Model):
    """Indicateurs déduits d'une situation réelle, à la date de son observation."""

    loan = models.ForeignKey("credits.Loan", on_delete=models.CASCADE, related_name="performance_observations")
    source_log = models.UUIDField(unique=True)
    local_statement = models.OneToOneField("credits.LocalLoanStatement", null=True, blank=True, on_delete=models.PROTECT)
    observed_on = models.DateField(db_index=True)
    observed_at = models.DateTimeField()
    days_overdue = models.PositiveIntegerField()
    principal_balance = models.DecimalField(max_digits=18, decimal_places=2, null=True)
    first_payment_late = models.BooleanField(null=True)

    class Meta:
        indexes = [
            models.Index(fields=["loan", "observed_on", "-observed_at", "-id"], name="reporting_loan_perf_idx"),
            models.Index(fields=["loan", "-observed_at", "-id"], condition=models.Q(first_payment_late__isnull=False),
                         name="reporting_loan_first_due_idx"),
        ]


class ReportingSnapshot(models.Model):
    """
    Agrégat pré-calculé pour éviter les full-scans live multi-filiales.

    scope=TENANT → un tableau de bord filiale
    scope=GROUP  → consolidation Groupe (tenant null)
    """

    class Scope(models.TextChoices):
        TENANT = "TENANT", "Filiale"
        GROUP = "GROUP", "Groupe"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scope = models.CharField(max_length=10, choices=Scope.choices, db_index=True)
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="reporting_snapshots",
    )
    kind = models.CharField(
        "type",
        max_length=64,
        default="dashboard",
        help_text="dashboard | breakdown:<dimension>",
        db_index=True,
    )
    params_hash = models.CharField(
        "empreinte filtres",
        max_length=64,
        blank=True,
        default="",
        help_text="Hash des filtres (vide = sans filtre).",
    )
    payload = models.JSONField(default=dict)
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "snapshot reporting"
        verbose_name_plural = "snapshots reporting"
        permissions = [
            ("view_dashboard", "Consulter le tableau de bord / reporting"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "tenant", "kind", "params_hash"],
                name="uniq_reporting_snapshot",
            )
        ]
        indexes = [
            models.Index(fields=["scope", "kind", "-computed_at"]),
        ]

    def __str__(self):
        target = self.tenant_id or "GROUP"
        return f"{self.scope}/{self.kind} @ {target} ({self.computed_at})"


class PortfolioClose(TenantScopedModel):
    as_of = models.DateField()
    currency = models.CharField(max_length=3)
    version = models.PositiveIntegerField()
    reason = models.CharField(max_length=255)
    ledger_reference = models.CharField(max_length=100)
    ledger_principal = models.DecimalField(max_digits=20, decimal_places=2)
    evidence = models.ForeignKey("documents.Document", related_name="portfolio_closes", on_delete=models.PROTECT)
    evidence_sha256 = models.CharField(max_length=64)
    evidence_version = models.PositiveIntegerField()
    prepared_by = models.ForeignKey("accounts.User", related_name="+", on_delete=models.PROTECT)
    approved_by = models.ForeignKey("accounts.User", related_name="+", null=True, on_delete=models.PROTECT)
    approved_at = models.DateTimeField(null=True)
    inventory = models.JSONField()
    summary = models.JSONField()

    class Meta:
        ordering = ["-as_of", "currency", "-version"]
        constraints = [models.UniqueConstraint(fields=["tenant", "as_of", "currency", "version"], name="unique_portfolio_close")]
        permissions = [("approve_portfolioclose", "Viser un arrêté du portefeuille rapproché")]
