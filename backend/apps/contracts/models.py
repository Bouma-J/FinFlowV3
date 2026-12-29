"""Modèles de contrats paramétrables par filiale et contrats générés.

Chaque filiale (tenant) gère librement son propre catalogue de modèles
(`ContractTemplate`) : elle ajoute, retire ou désactive les contrats selon
sa réalité. La mise en forme des documents est préservée : on n'injecte que
les données du dossier dans le modèle Word/Excel d'origine (voir
``rendering.py``).
"""
from django.db import models

from apps.common.files import safe_filename
from apps.common.models import AuthoredModel, TenantScopedModel
from apps.credits.storage_paths import credit_storage_path
from .deletion import preserve_contract_history


def _tenant_segment(instance) -> str:
    """Identifiant filiale pour le chemin S3 (jamais la chaîne littérale « None »)."""
    tenant_id = getattr(instance, "tenant_id", None)
    if tenant_id:
        return str(tenant_id)
    application = getattr(instance, "application", None)
    if application is not None and getattr(application, "tenant_id", None):
        return str(application.tenant_id)
    template = getattr(instance, "template", None)
    if template is not None and getattr(template, "tenant_id", None):
        return str(template.tenant_id)
    return "unscoped"


def template_file_path(instance, filename):
    """Chemin de stockage d'un modèle de contrat (par filiale)."""
    return (
        f"contracts/{_tenant_segment(instance)}/templates/"
        f"{safe_filename(filename)}"
    )


def generated_file_path(instance, filename):
    """Chemin de stockage d'un contrat généré (par filiale et dossier)."""
    return credit_storage_path(instance.application, f"contrats/generes/{instance.pk}", filename,
                               tenant_id=instance.tenant_id)


def signed_file_path(instance, filename):
    """Chemin de stockage du scan signé d'un contrat."""
    return credit_storage_path(instance.application, f"contrats/signes/{instance.pk}", filename,
                               tenant_id=instance.tenant_id)


class ContractCategory(models.TextChoices):
    """Suggestions de catégories (indicatives, non restrictives)."""

    NOTIFICATION = "NOTIFICATION", "Notification de crédit"
    LOAN = "LOAN", "Contrat de prêt"
    SURETY = "SURETY", "Cautionnement"
    PLEDGE_VEHICLE = "PLEDGE_VEHICLE", "Gage véhicule"
    PLEDGE_JEWELRY = "PLEDGE_JEWELRY", "Gage bijoux"
    PLEDGE_SHARES = "PLEDGE_SHARES", "Nantissement d'actions"
    SALARY_ASSIGNMENT = "SALARY_ASSIGNMENT", "Cession sur salaire"
    PROMISSORY_NOTE = "PROMISSORY_NOTE", "Billet à ordre"
    FIDUCIARY_TRANSFER = "FIDUCIARY_TRANSFER", "Transfert fiduciaire"
    OTHER = "OTHER", "Autre"


class ContractTemplate(TenantScopedModel, AuthoredModel):
    """Modèle de contrat d'une filiale, prêt à être rempli avec un dossier."""

    class Engine(models.TextChoices):
        DOCX = "DOCX", "Word (.docx)"
        XLSX = "XLSX", "Excel (.xlsx)"

    class AppliesTo(models.TextChoices):
        ANY = "ANY", "Tous les clients"
        INDIVIDUAL = "INDIVIDUAL", "Particuliers uniquement"
        CORPORATE = "CORPORATE", "Entreprises et groupements"
        COMPANY = "COMPANY", "Personnes morales uniquement"
        GROUP = "GROUP", "Groupements uniquement"

    code = models.CharField("code", max_length=40, blank=True)
    name = models.CharField("intitulé du contrat", max_length=200)
    category = models.CharField(
        "catégorie",
        max_length=30,
        choices=ContractCategory.choices,
        default=ContractCategory.OTHER,
        blank=True,
    )
    description = models.TextField("description", blank=True)
    engine = models.CharField(
        "moteur", max_length=10, choices=Engine.choices, default=Engine.DOCX
    )
    file = models.FileField(
        "modèle", upload_to=template_file_path, max_length=255
    )

    # --- Règles d'applicabilité (proposition automatique par dossier) ----- #
    applies_to = models.CharField(
        "s'applique à", max_length=15,
        choices=AppliesTo.choices, default=AppliesTo.ANY,
    )
    surety_type = models.CharField(
        "profil de la caution", max_length=10, default="ANY",
        choices=[("ANY", "Toutes les cautions"), ("PHYSICAL", "Personne physique"), ("MORAL", "Personne morale")],
    )
    product = models.ForeignKey(
        "catalog.CreditProduct",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contract_templates",
        verbose_name="produit (optionnel)",
        help_text="Limiter ce modèle à un produit de crédit précis.",
    )
    amount_min = models.DecimalField(
        "montant minimum", max_digits=18, decimal_places=2, null=True, blank=True
    )
    amount_max = models.DecimalField(
        "montant maximum", max_digits=18, decimal_places=2, null=True, blank=True
    )

    # --- Variables saisies manuellement à la génération ------------------- #
    extra_fields = models.JSONField(
        "champs additionnels", default=list, blank=True,
        help_text=(
            "Liste [{key, label, type}] de variables saisies à la génération "
            "(ex. nom d'un témoin, mention spéciale)."
        ),
    )
    required_variables = models.JSONField(
        "variables obligatoires", default=list, blank=True,
        help_text="Balises à utiliser dans le modèle et à renseigner avant sa génération.",
    )

    is_required = models.BooleanField(
        "obligatoire avant mise en place", default=False,
        help_text="Le dossier ne pourra être mis en place qu'une fois ce contrat généré.",
    )
    is_active = models.BooleanField("actif", default=True)
    ordering = models.PositiveIntegerField("ordre d'affichage", default=0)

    class Meta:
        verbose_name = "modèle de contrat"
        verbose_name_plural = "modèles de contrats"
        ordering = ["ordering", "name"]
        indexes = [
            models.Index(fields=["tenant", "is_active"]),
        ]

    def __str__(self):
        return self.name

    def applies_to_application(self, application, *, engagement=None) -> bool:
        """Indique si ce modèle est pertinent pour un dossier donné."""
        if getattr(self, "approved_digest", None):
            return engagement is None
        if not self.is_active:
            return False
        if self.category == ContractCategory.SURETY and self.surety_type != "ANY":
            if not engagement or engagement.surety.surety_type != self.surety_type:
                return False
        client = getattr(application, "client", None)
        is_legal_entity = bool(getattr(client, "is_legal_entity", False))
        if self.applies_to == self.AppliesTo.INDIVIDUAL and is_legal_entity:
            return False
        if self.applies_to == self.AppliesTo.CORPORATE and not is_legal_entity:
            return False
        if self.applies_to == self.AppliesTo.COMPANY and getattr(client, "client_type", None) != "CORPORATE":
            return False
        if self.applies_to == self.AppliesTo.GROUP and getattr(client, "client_type", None) != "PROFESSIONAL":
            return False
        if self.product_id and self.product_id != application.product_id:
            return False
        from apps.credits.amounts import reference_amount

        amount = reference_amount(application) or 0
        if self.amount_min is not None and amount < self.amount_min:
            return False
        if self.amount_max is not None and amount > self.amount_max:
            return False
        return True


class ContractTemplateRevision(models.Model):
    """Configuration de rendu conservée pour les obligations déjà approuvées."""
    template = models.ForeignKey(ContractTemplate, on_delete=models.PROTECT, related_name="approved_revisions")
    digest = models.CharField(max_length=64)
    spec = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["template", "digest"], name="unique_approved_template_revision")]


class GeneratedContract(TenantScopedModel, AuthoredModel):
    """Contrat produit pour un dossier de crédit à partir d'un modèle."""

    class Status(models.TextChoices):
        GENERATED = "GENERATED", "Généré"
        SIGNED = "SIGNED", "Signé"
        CANCELLED = "CANCELLED", "Annulé"

    application = models.ForeignKey(
        "credits.CreditApplication",
        on_delete=preserve_contract_history,
        related_name="generated_contracts",
        verbose_name="dossier",
    )
    surety_engagement = models.ForeignKey(
        "sureties.SuretyEngagement",
        on_delete=preserve_contract_history,
        null=True,
        blank=True,
        related_name="generated_contracts",
        verbose_name="engagement de caution",
        help_text="Renseigné pour les contrats de cautionnement liés à une caution.",
    )
    template = models.ForeignKey(
        ContractTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_contracts",
        verbose_name="modèle",
    )
    template_name = models.CharField("intitulé", max_length=200)
    category = models.CharField("catégorie", max_length=30, blank=True)
    file = models.FileField(
        "document généré", upload_to=generated_file_path, max_length=255
    )
    context_snapshot = models.JSONField(
        "variables utilisées", default=dict, blank=True
    )
    extra_values = models.JSONField(
        "valeurs saisies manuellement", default=dict, blank=True
    )
    status = models.CharField(
        max_length=15, choices=Status.choices, default=Status.GENERATED
    )
    signed_file = models.FileField(
        "scan signé", upload_to=signed_file_path, max_length=255, blank=True
    )
    signed_at = models.DateTimeField("exemplaire signé enregistré le", null=True, blank=True)
    signature_date = models.DateField("date de signature portée sur l’acte", null=True, blank=True)
    notes = models.TextField("observations", blank=True)
    replaces = models.ForeignKey(
        "self", on_delete=models.RESTRICT, related_name="revisions",
        null=True, blank=True, verbose_name="version précédente",
    )
    revision_reason = models.TextField("motif de rectification", blank=True)

    class Meta:
        verbose_name = "contrat généré"
        verbose_name_plural = "contrats générés"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "application"]),
        ]

    def __str__(self):
        return f"{self.template_name} — {self.application_id}"

    @property
    def has_signature(self):
        """Protège aussi les actes historiques présentant une preuve de signature partielle."""
        return bool(self.signed_file or self.signed_at or self.status == self.Status.SIGNED)
