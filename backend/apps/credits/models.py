"""Dossiers de crédit et cycle de vie associé."""
import math
from functools import partial
from .exposure_models import BorrowerGroup, CreditExposureObservation  # noqa: F401
from .local_statement_models import LocalLoanStatement  # noqa: F401
from dateutil.relativedelta import relativedelta
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.contenttypes.fields import GenericRelation
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.utils import timezone

from apps.common.models import AuthoredModel, TenantScopedModel
from apps.common.tenancy import get_current_tenant_id
from .storage_paths import credit_storage_path, distinct_directory, initial_storage_directory, tenant_segment


def credit_file_path(instance, filename):
    if isinstance(instance, FinancialDocument):
        application = instance.analysis.application
        rubrique = f"analyse-financiere/{instance.analysis_id}/{instance.pk}"
    elif isinstance(instance, CreditApplication):
        application, rubrique = instance, "demande"
    else:
        application = instance.application
        section = {
            "stockphoto": "stock",
            "externalbankaccount": "comptes-externes",
            "creditdocument": "pieces-jointes",
        }[instance._meta.model_name]
        rubrique = f"{section}/{instance.pk}"
    return credit_storage_path(application, rubrique, filename, tenant_id=instance.tenant_id)


def activity_registration_file_path(registration, instance, filename):
    return credit_storage_path(instance, f"activite/{registration}", filename)


class CreditWriteReceipt(models.Model):
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE)
    actor = models.ForeignKey("accounts.User", on_delete=models.CASCADE)
    key = models.UUIDField()
    digest = models.CharField(max_length=64)
    object_id = models.UUIDField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "actor", "key"], name="unique_credit_write_receipt")]


class CreditStorageNamespace(models.Model):
    """Nom stable du répertoire filiale, y compris après un changement de code."""
    tenant = models.OneToOneField("tenants.Tenant", primary_key=True, on_delete=models.CASCADE)
    segment = models.CharField(max_length=64, unique=True, editable=False)
    pending_reference = models.CharField(max_length=30, blank=True, editable=False)


class Periodicity(models.TextChoices):
    DAILY = "DAILY", "Journalier"
    WEEKLY = "WEEKLY", "Hebdomadaire"
    BIMONTHLY = "BIMONTHLY", "Bimensuelle"
    MONTHLY = "MONTHLY", "Mensuelle"
    QUARTERLY = "QUARTERLY", "Trimestrielle"
    SEMIANNUAL = "SEMIANNUAL", "Semestrielle"
    ANNUAL = "ANNUAL", "Annuelle"


class RepaymentMechanism(models.TextChoices):
    DEGRESSIVE = "DEGRESSIVE", "Amortissement dégressif"
    IN_FINE = "IN_FINE", "In fine (capital à terme)"
    BULLET = "BULLET", "Remboursement unique (bullet)"
    # Conservé pour les dossiers historiques (plus proposé à la saisie).
    CONSTANT = "CONSTANT", "Échéances constantes (historique)"


class TaxRegime(models.TextChoices):
    SYNTHETIC = "SYNTHETIC", "Impôt synthétique"
    REAL = "REAL", "Régime réel"
    SPECIFIC_EXEMPTION = "SPECIFIC_EXEMPTION", "Exonérations spécifiques"
    INFORMAL = "INFORMAL", "Secteur informel"


class CatchmentArea(models.TextChoices):
    LOCAL = "LOCAL", "Local"
    NATIONAL = "NATIONAL", "National"
    EXPORT = "EXPORT", "Export"


class PremisesStatus(models.TextChoices):
    OWNER = "OWNER", "Propriétaire"
    TENANT = "TENANT", "Locataire"


class PurposeType(models.TextChoices):
    WORKING_CAPITAL = "WORKING_CAPITAL", "Fonds de roulement"
    EQUIPMENT = "EQUIPMENT", "Investissement / équipement"
    STOCK = "STOCK", "Achat de stock"
    REAL_ESTATE = "REAL_ESTATE", "Immobilier"
    TREASURY = "TREASURY", "Trésorerie"
    CONSUMPTION = "CONSUMPTION", "Consommation"
    OTHER = "OTHER", "Autre"


class ContractType(models.TextChoices):
    CDI = "CDI", "CDI"
    CDD = "CDD", "CDD"
    CIVIL_SERVANT = "CIVIL_SERVANT", "Fonctionnaire"
    DAILY = "DAILY", "Journalier"
    INDEPENDENT = "INDEPENDENT", "Indépendant"
    RETIRED = "RETIRED", "Retraité"
    OTHER = "OTHER", "Autre"


class EarningPath(models.TextChoices):
    SALARIE = "SALARIE", "Salarié"
    INDEPENDANT = "INDEPENDANT", "Activité"
    MIXTE = "MIXTE", "Les deux"


class MaritalRegime(models.TextChoices):
    COMMUNITY = "COMMUNITY", "Communauté"
    SEPARATION = "SEPARATION", "Séparation de biens"
    OTHER = "OTHER", "Autre"


class HousingStatus(models.TextChoices):
    OWNER = "OWNER", "Propriétaire"
    TENANT = "TENANT", "Locataire"
    HOSTED = "HOSTED", "Hébergé"


class ActivityPremises(models.TextChoices):
    OWNER = "OWNER", "Propriétaire"
    TENANT = "TENANT", "Locataire"
    HOSTED = "HOSTED", "Hébergé"
    STALL = "STALL", "Étal ou marché"
    ITINERANT = "ITINERANT", "Ambulant, sans local fixe"
    FAMILY_LAND = "FAMILY_LAND", "Terre ou exploitation familiale"


class ActivityNature(models.TextChoices):
    TRADE = "TRADE", "Commerce"
    CRAFT = "CRAFT", "Transformation ou artisanat"
    SERVICE = "SERVICE", "Service"
    AGRICULTURE = "AGRICULTURE", "Agriculture ou élevage"
    OTHER = "OTHER", "Autre"


class ActivityOperation(models.TextChoices):
    SOLO = "SOLO", "Seul"
    FAMILY = "FAMILY", "Avec une aide familiale"
    EMPLOYEES = "EMPLOYEES", "Avec des salariés"


class ActivityAuthorization(models.TextChoices):
    NONE = "NONE", "Aucune"
    PATENT = "PATENT", "Patente"
    STALL_RIGHT = "STALL_RIGHT", "Droit de place"
    OTHER = "OTHER", "Autre"


class RiskClass(models.TextChoices):
    A = "A", "A — Excellent"
    B = "B", "B — Bon"
    C = "C", "C — Moyen"
    D = "D", "D — Faible"
    E = "E", "E — Très risqué"


# ---- Analyse sectorielle & environnementale/sociale (E&S) ----
class RiskLevel(models.TextChoices):
    LOW = "LOW", "Faible"
    MEDIUM = "MEDIUM", "Moyen"
    HIGH = "HIGH", "Élevé"


class QualityLevel(models.TextChoices):
    GOOD = "GOOD", "Satisfaisante"
    IMPROVE = "IMPROVE", "À améliorer"
    BAD = "BAD", "Problématique"


class ActivitySector(models.TextChoices):
    AGRICULTURE = "AGRICULTURE", "Agriculture / élevage / pêche"
    COMMERCE = "COMMERCE", "Commerce / négoce"
    INDUSTRY = "INDUSTRY", "Industrie / transformation"
    CONSTRUCTION = "CONSTRUCTION", "BTP / construction"
    TRANSPORT = "TRANSPORT", "Transport / logistique"
    SERVICES = "SERVICES", "Services"
    CRAFTS = "CRAFTS", "Artisanat"
    ICT = "ICT", "TIC / numérique"
    TOURISM = "TOURISM", "Tourisme / hôtellerie / restauration"
    HEALTH = "HEALTH", "Santé"
    EDUCATION = "EDUCATION", "Éducation"
    ENERGY = "ENERGY", "Énergie / mines"
    OTHER = "OTHER", "Autre"


class ValueChainPosition(models.TextChoices):
    INPUTS = "INPUTS", "Intrants / approvisionnement"
    PRODUCTION = "PRODUCTION", "Production"
    PROCESSING = "PROCESSING", "Transformation"
    DISTRIBUTION = "DISTRIBUTION", "Distribution / commerce"
    SERVICES = "SERVICES", "Services"


class MarketDynamic(models.TextChoices):
    GROWTH = "GROWTH", "En croissance"
    MATURE = "MATURE", "Mature / stable"
    DECLINE = "DECLINE", "En déclin"


class ESCategory(models.TextChoices):
    A = "A", "A — Risque élevé"
    B = "B", "B — Risque moyen"
    C = "C", "C — Risque faible"


# Nombre de périodes de remboursement par an, par périodicité.
_PERIODS_PER_YEAR = {
    Periodicity.DAILY: 360,
    Periodicity.WEEKLY: 52,
    Periodicity.BIMONTHLY: 24,
    Periodicity.MONTHLY: 12,
    Periodicity.QUARTERLY: 4,
    Periodicity.SEMIANNUAL: 2,
    Periodicity.ANNUAL: 1,
}


def period_count_for_frequency(duration_months, periods_per_year):
    """Arrondit une seule fois, après multiplication, même pour deux mois bimensuels."""
    return max(1, math.ceil(Decimal(duration_months) * Decimal(periods_per_year) / 12))


def compute_last_due_date(first_due_date, periodicity, duration_months, tenant_id=None):
    """Calcule la date de dernière échéance selon la périodicité et la durée."""
    if not (first_due_date and periodicity and duration_months):
        return None
    per_year = _PERIODS_PER_YEAR.get(periodicity)
    if tenant_id is not None:
        from apps.catalog.cbs_resolve import resolve_periodicity_periods_per_year

        per_year = resolve_periodicity_periods_per_year(
            tenant_id, periodicity, default=per_year or 12
        )
    if not per_year:
        return None
    count = period_count_for_frequency(duration_months, per_year)
    steps = count - 1
    if periodicity == Periodicity.DAILY:
        return first_due_date + timedelta(days=steps)
    if periodicity == Periodicity.WEEKLY:
        return first_due_date + timedelta(weeks=steps)
    if periodicity == Periodicity.BIMONTHLY:
        # Deux échéances par mois ≈ 15 jours calendaires.
        return first_due_date + timedelta(days=15 * steps)
    months_map = {
        Periodicity.MONTHLY: 1,
        Periodicity.QUARTERLY: 3,
        Periodicity.SEMIANNUAL: 6,
        Periodicity.ANNUAL: 12,
    }
    months = months_map.get(periodicity)
    if months is None:
        months = max(1, round(12 / int(per_year)))
    return first_due_date + relativedelta(months=months * steps)


class CreditApplication(TenantScopedModel, AuthoredModel):
    """Demande de crédit et son suivi tout au long du cycle de vie."""

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Brouillon"
        SUBMITTED = "SUBMITTED", "Soumis"
        IN_APPROVAL = "IN_APPROVAL", "En cours d'approbation"
        APPROVED = "APPROVED", "Approuvé"
        REJECTED = "REJECTED", "Rejeté"
        RETURNED = "RETURNED", "Retourné pour correction"
        CONTRACT_GENERATED = "CONTRACT_GENERATED", "Contrat généré"
        DISBURSEMENT_PENDING = (
            "DISBURSEMENT_PENDING",
            "Mise en place en attente",
        )
        CBS_PENDING = "CBS_PENDING", "En attente de confirmation CBS"
        CBS_REVIEW = "CBS_REVIEW", "Décaissement CBS à rapprocher"
        CBS_DECLINED = "CBS_DECLINED", "Décaissement refusé par le CBS"
        DISBURSED = "DISBURSED", "Mis en place"
        CLOSED = "CLOSED", "Clôturé"
        CANCELLED = "CANCELLED", "Annulé"

    reference = models.CharField("référence dossier", max_length=30, blank=True, db_index=True)
    storage_directory = models.CharField(
        "répertoire documentaire", max_length=160, unique=True, null=True, editable=False,
    )
    client = models.ForeignKey(
        "clients.Client",
        on_delete=models.PROTECT,
        related_name="credit_applications",
        verbose_name="client",
    )
    product = models.ForeignKey(
        "catalog.CreditProduct",
        on_delete=models.PROTECT,
        related_name="credit_applications",
        verbose_name="produit (type de crédit)",
    )
    agency = models.ForeignKey(
        "tenants.Agency",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="credit_applications",
        verbose_name="agence",
    )

    # ------------------------------------------------------------------ #
    # Conditions du crédit
    # ------------------------------------------------------------------ #
    amount_requested = models.DecimalField("montant demandé", max_digits=18, decimal_places=2)
    amount_proposed = models.DecimalField(
        "montant proposé", max_digits=18, decimal_places=2, null=True, blank=True
    )
    fees_rate = models.DecimalField(
        "frais de dossier (%)", max_digits=6, decimal_places=3, null=True, blank=True
    )
    mandatory_savings_rate = models.DecimalField(
        "taux d'épargne obligatoire (%)", max_digits=6, decimal_places=3,
        null=True, blank=True,
        help_text="% du capital prélevé en épargne à chaque échéance (0 = non applicable).",
    )
    periodicity = models.CharField(
        "périodicité",
        max_length=32,
        default=Periodicity.MONTHLY,
        help_text="Code du référentiel LoanPeriodicity (ex. MONTHLY).",
    )
    duration_months = models.PositiveIntegerField("durée (mois)")
    first_due_date = models.DateField("date de première échéance", null=True, blank=True)
    last_due_date = models.DateField(
        "date de dernière échéance", null=True, blank=True,
        help_text="Calculée automatiquement.",
    )
    repayment_mechanism = models.CharField(
        "mécanisme de remboursement",
        max_length=32,
        blank=True,
        help_text="Code du référentiel RepaymentMethod (ex. DEGRESSIVE).",
    )
    currency = models.CharField(
        "devise",
        max_length=8,
        default="XOF",
        help_text="Code du référentiel Currency (ex. XOF).",
    )
    purpose_type = models.CharField(
        "objet du financement", max_length=20, choices=PurposeType.choices, blank=True
    )
    financing_object = models.ForeignKey(
        "catalog.FinancingObject", on_delete=models.PROTECT, null=True, blank=True,
        related_name="credit_applications", verbose_name="objet de financement CBS exact",
    )
    purpose = models.TextField("détails de la demande", blank=True)
    request_letter_scan = models.FileField(
        "scan de la lettre de demande", upload_to=credit_file_path,
        max_length=255, blank=True,
    )

    # ------------------------------------------------------------------ #
    # Plan de financement
    # ------------------------------------------------------------------ #
    project_total_cost = models.DecimalField(
        "coût total du projet", max_digits=18, decimal_places=2,
        null=True, blank=True,
    )
    personal_contribution = models.DecimalField(
        "apport personnel", max_digits=18, decimal_places=2,
        null=True, blank=True,
    )
    verified_contribution = models.DecimalField(
        "apport propre vérifié", max_digits=18, decimal_places=2,
        validators=[MinValueValidator(0)], null=True, blank=True,
    )
    confirmed_cofinancing = models.DecimalField(
        "autres financements confirmés", max_digits=18, decimal_places=2,
        validators=[MinValueValidator(0)], null=True, blank=True,
    )
    funding_evidence = models.CharField("origine et référence des fonds vérifiés", max_length=500, blank=True)
    funding_verified_on = models.DateField("date de vérification des fonds", null=True, blank=True)
    financed_quota = models.DecimalField(
        "quotité financée (%)", max_digits=6, decimal_places=2,
        null=True, blank=True,
        help_text="Calculée automatiquement : montant de référence / coût total.",
    )

    # ------------------------------------------------------------------ #
    # Activité du client (contexte opérationnel — le diagnostic sectoriel
    # et concurrentiel est porté par l'analyse financière)
    # ------------------------------------------------------------------ #
    activity_start_date = models.DateField(
        "date de création de l'activité", null=True, blank=True
    )
    exact_address = models.CharField("adresse exacte", max_length=255, blank=True)
    clientele = models.CharField("clientèle", max_length=255, blank=True)
    tax_regime = models.CharField(
        "régime fiscal", max_length=20, choices=TaxRegime.choices, blank=True
    )
    avg_client_payment_days = models.PositiveIntegerField(
        "délai moyen de paiement clients (jours)", null=True, blank=True
    )
    avg_supplier_payment_days = models.PositiveIntegerField(
        "délai moyen de paiement fournisseurs (jours)", null=True, blank=True
    )

    # ------------------------------------------------------------------ #
    # Environnement commercial
    # ------------------------------------------------------------------ #
    catchment_area = models.CharField(
        "zone de chalandise", max_length=15, choices=CatchmentArea.choices, blank=True
    )

    # ------------------------------------------------------------------ #
    # Patrimoine et engagements financiers
    # ------------------------------------------------------------------ #
    premises_status = models.CharField(
        "statut d'occupation des locaux", max_length=15,
        choices=PremisesStatus.choices, blank=True,
    )

    # ------------------------------------------------------------------ #
    # Demandeur & emploi (surtout particulier)
    # ------------------------------------------------------------------ #
    employer_name = models.CharField("employeur", max_length=200, blank=True)
    contract_type = models.CharField(
        "type de contrat", max_length=20, choices=ContractType.choices, blank=True
    )
    contract_end_date = models.DateField(
        "date de fin du contrat", null=True, blank=True,
    )
    salary_domiciliation = models.BooleanField(
        "domiciliation du salaire dans l'institution", default=False
    )
    dependents_count = models.PositiveIntegerField(
        "nombre de personnes à charge", null=True, blank=True
    )
    earning_path = models.CharField(
        "parcours de revenu", max_length=20, choices=EarningPath.choices, blank=True,
    )
    marital_regime = models.CharField(
        "régime matrimonial", max_length=20, choices=MaritalRegime.choices, blank=True,
    )
    spouse_has_income = models.BooleanField(
        "le conjoint a un revenu", null=True, blank=True,
    )
    children_count = models.PositiveIntegerField(
        "enfants à charge", null=True, blank=True,
    )
    housing_status = models.CharField(
        "statut du logement", max_length=15, choices=HousingStatus.choices, blank=True,
    )
    housing_seniority_months = models.PositiveIntegerField(
        "ancienneté dans le logement (mois)", null=True, blank=True,
    )
    employer_address = models.CharField("adresse de l'employeur", max_length=255, blank=True)
    employer_phone = models.CharField("téléphone de l'employeur", max_length=50, blank=True)
    employer_sector = models.CharField("secteur de l'employeur", max_length=150, blank=True)
    employment_profession = models.CharField("profession", max_length=150, blank=True)
    job_title = models.CharField("poste occupé", max_length=150, blank=True)
    job_seniority_months = models.PositiveIntegerField(
        "ancienneté dans l'emploi (mois)", null=True, blank=True,
    )
    career_seniority_months = models.PositiveIntegerField(
        "ancienneté professionnelle totale (mois)", null=True, blank=True,
    )
    activity_name = models.CharField("nom de l'activité", max_length=200, blank=True)
    activity_trade = models.CharField("métier de l'activité", max_length=150, blank=True)
    activity_sector = models.CharField("secteur de l'activité", max_length=150, blank=True)
    activity_premises_status = models.CharField(
        "statut du local d'activité", max_length=15,
        choices=ActivityPremises.choices, blank=True,
    )
    activity_ifu = models.CharField("IFU de l'activité", max_length=50, blank=True)
    activity_rccm = models.CharField("RCCM de l'activité", max_length=50, blank=True)
    activity_ninea = models.CharField("NINEA de l'activité", max_length=50, blank=True)
    activity_ifu_scan = models.FileField(
        "fichier IFU", upload_to=partial(activity_registration_file_path, "ifu"), max_length=255, blank=True,
    )
    activity_rccm_scan = models.FileField(
        "fichier RCCM", upload_to=partial(activity_registration_file_path, "rccm"), max_length=255, blank=True,
    )
    activity_ninea_scan = models.FileField(
        "fichier NINEA", upload_to=partial(activity_registration_file_path, "ninea"), max_length=255, blank=True,
    )
    activity_nature = models.CharField(
        "nature de l'activité", max_length=20,
        choices=ActivityNature.choices, blank=True,
    )
    activity_offer = models.CharField("offre principale", max_length=255, blank=True)
    activity_operation = models.CharField(
        "mode d'exploitation", max_length=20,
        choices=ActivityOperation.choices, blank=True,
    )
    activity_supply = models.CharField("approvisionnement", max_length=255, blank=True)
    activity_authorization = models.CharField(
        "autorisation d'exercer", max_length=20,
        choices=ActivityAuthorization.choices, blank=True,
    )
    activity_authorization_ref = models.CharField(
        "référence de l'autorisation", max_length=80, blank=True,
    )

    # ------------------------------------------------------------------ #
    # Relation bancaire
    # ------------------------------------------------------------------ #
    client_account_number = models.CharField(
        "numéro de compte dans l'institution", max_length=50, blank=True
    )
    relationship_start_date = models.DateField(
        "début de la relation", null=True, blank=True
    )
    avg_monthly_credit_movements = models.DecimalField(
        "mouvements créditeurs mensuels moyens", max_digits=18, decimal_places=2,
        null=True, blank=True,
    )

    # ------------------------------------------------------------------ #
    # Assurance
    # ------------------------------------------------------------------ #
    has_credit_insurance = models.BooleanField(
        "assurance décès-invalidité (ADI)", default=False
    )
    insurance_company = models.CharField(
        "compagnie d'assurance", max_length=200, blank=True
    )
    insurance_premium = models.DecimalField(
        "prime d'assurance", max_digits=18, decimal_places=2, null=True, blank=True
    )
    insurance_policy_number = models.CharField("numéro de police", max_length=100, blank=True)
    insurance_expiry_date = models.DateField("fin de couverture assurance", null=True, blank=True)

    # ------------------------------------------------------------------ #
    # Conditions particulières
    # ------------------------------------------------------------------ #
    special_conditions = models.TextField("conditions particulières", blank=True)
    suspensive_conditions = models.TextField(
        "conditions suspensives (avant mise en place)", blank=True
    )

    # ------------------------------------------------------------------ #
    # Conformité (LBC-FT)
    # ------------------------------------------------------------------ #
    beneficial_owner = models.CharField(
        "bénéficiaire effectif", max_length=200, blank=True
    )
    is_pep = models.BooleanField("personne politiquement exposée (PPE)", default=False)
    pep_details = models.TextField("explication PPE", blank=True)
    funds_origin = models.CharField("origine des fonds / apport", max_length=255, blank=True)

    # ------------------------------------------------------------------ #
    # Complétude documentaire (checklist des pièces)
    # ------------------------------------------------------------------ #
    document_checklist = models.JSONField(
        "pièces du dossier", default=list, blank=True,
        help_text="Liste [{label, provided}] des pièces obligatoires.",
    )

    status = models.CharField(
        max_length=32, choices=Status.choices, default=Status.DRAFT, db_index=True
    )

    # Niveau de risque dérivé de l'analyse de référence à la soumission (1-5)
    risk_level = models.PositiveIntegerField(
        "niveau de risque (1-5)", null=True, blank=True,
        help_text="Dérivé de l'analyse financière de référence à la soumission.",
    )

    # Décision
    amount_approved = models.DecimalField(
        "montant approuvé", max_digits=18, decimal_places=2, null=True, blank=True
    )
    interest_rate = models.DecimalField(
        "taux d'intérêt (%)", max_digits=6, decimal_places=3, null=True, blank=True
    )
    decision_date = models.DateField("date de décision", null=True, blank=True)

    submitted_at = models.DateTimeField("soumis le", null=True, blank=True)
    submitted_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="soumis par",
    )
    disbursed_at = models.DateTimeField("mis en place le", null=True, blank=True)
    disbursement_requested_at = models.DateTimeField(
        "mise en place demandé le", null=True, blank=True
    )
    disbursement_requested_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="mise en place demandé par",
    )
    disbursement_previous_status = models.CharField(
        "statut avant demande de mise en place",
        max_length=32,
        blank=True,
        default="",
    )
    approval_snapshot = models.JSONField(default=dict, blank=True)
    approval_fingerprint = models.CharField(max_length=64, blank=True)
    setup_review = models.JSONField(default=dict, blank=True)
    setup_authorization = models.JSONField(default=dict, blank=True)
    cbs_settlement = models.JSONField(default=dict, blank=True, editable=False)
    configuration_snapshot = models.JSONField("configuration métier à la soumission", default=dict, blank=True)
    # Références CBS après mise en place réussi (crd/simple)
    cbs_demande_number = models.CharField(
        "n° demande CBS (numDemande)", max_length=100, blank=True, default=""
    )
    cbs_demande_ref = models.CharField(
        "réf. demande CBS (refDemande)", max_length=100, blank=True, default=""
    )
    cbs_contract_number = models.CharField(
        "n° contrat CBS (numContrat)", max_length=100, blank=True, default=""
    )
    cbs_operation_date = models.DateField(
        "date opération CBS (dateOperation)", null=True, blank=True
    )

    workflow_instances = GenericRelation(
        "workflow.WorkflowInstance",
        content_type_field="content_type",
        object_id_field="object_id",
    )

    class Meta:
        verbose_name = "dossier de crédit"
        verbose_name_plural = "dossiers de crédit"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status"]),
            models.Index(fields=["tenant", "-created_at"]),
            models.Index(fields=["tenant", "reference"]),
        ]
        permissions = [
            ("review_setup_creditapplication", "Peut contrôler le dossier avant mise en place"),
            ("authorize_setup_creditapplication", "Peut autoriser ou révoquer la mise en place"),
            ("execute_setup_creditadmin", "Peut transmettre au CBS au titre de l'administration crédit"),
            ("execute_setup_operations", "Peut transmettre au CBS au titre des opérations"),
            (
                "disburse_creditapplication",
                "Peut valider / exécuter la mise en place d'un dossier",
            ),
            (
                "initiate_disburse_creditapplication",
                "Peut initier une demande de mise en place",
            ),
        ]

    def __str__(self):
        return self.reference or f"Dossier {self.pk}"

    @property
    def current_workflow(self):
        return self.workflow_instances.order_by("-created_at").first()

    def _generate_reference(self):
        """Génère une référence unique par filiale (ex. CR-2026-00001)."""
        base = f"CR-{timezone.now().year}-"
        existing = CreditApplication.all_tenants.filter(
            tenant_id=self.tenant_id, reference__startswith=base
        ).count()
        seq = existing + 1
        # Un dépôt FieldFile explicite peut précéder l'INSERT du dossier.
        # Ne pas réattribuer le numéro déjà réservé à ce dépôt entre-temps.
        pending = CreditStorageNamespace.objects.filter(tenant_id=self.tenant_id).values_list("pending_reference", flat=True).first()
        if pending and pending.startswith(base):
            seq = max(seq, int(pending[len(base):]) + 1)
        ref = f"{base}{seq:05d}"
        while CreditApplication.all_tenants.filter(
            tenant_id=self.tenant_id, reference=ref
        ).exists():
            seq += 1
            ref = f"{base}{seq:05d}"
        return ref

    def assign_storage_directory(self, *, early=False):
        from apps.tenants.models import Tenant

        if self.tenant_id is None:
            self.tenant_id = get_current_tenant_id()
        applications = CreditApplication.all_tenants
        if not self._state.adding:
            # Un dépôt et une modification de dossier peuvent avoir chargé
            # simultanément un ancien import créé sans passer par save().
            directory, reference = applications.select_for_update().filter(tenant_id=self.tenant_id).values_list(
                "storage_directory", "reference",
            ).get(pk=self.pk)
            if not self.reference:
                self.reference = reference
            if directory:
                self.storage_directory = directory
                return
        # Les appels sont transactionnels. Le verrou sérialise les références
        # et la première réservation du répertoire de cette filiale.
        code = Tenant.objects.select_for_update(no_key=True).values_list("code", flat=True).get(pk=self.tenant_id)
        segment = tenant_segment(self.tenant_id, code, reserve=True)
        if self._state.adding:
            if not self.reference:
                self.reference = self._generate_reference()
                if early:
                    CreditStorageNamespace.objects.filter(tenant_id=self.tenant_id).update(pending_reference=self.reference)
            reference = self.reference
        directory = initial_storage_directory(segment, reference, self.pk)
        # Avant l'insertion (écriture explicite FieldFile) et pour les insertions
        # en masse, l'identifiant distingue aussi deux réservations simultanées.
        if early or not self._state.adding or applications.filter(storage_directory=directory).exists():
            directory = distinct_directory(directory, self.pk)
        self.storage_directory = directory
        if not self._state.adding:
            applications.filter(pk=self.pk).update(storage_directory=directory)

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.tenant_id is None:
            current = get_current_tenant_id()
            if current is not None:
                self.tenant_id = current
        if not self.storage_directory:
            self.assign_storage_directory()
        if not self.reference:
            # L'import de masse peut avoir reçu ses pièces avant qu'un agent
            # ne complète le dossier et ne lui fasse attribuer sa référence.
            from apps.tenants.models import Tenant

            self.reference = CreditApplication.all_tenants.select_for_update().filter(pk=self.pk).values_list(
                "reference", flat=True,
            ).first()
            if not self.reference:
                Tenant.objects.select_for_update(no_key=True).only("pk").get(pk=self.tenant_id)
                self.reference = self._generate_reference()
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = set(kwargs["update_fields"]) | {"reference"}
        # La fréquence d'un échéancier configuré est conservée à la soumission.
        conventions = (self.configuration_snapshot or {}).get("simulation", {}).get("conventions", {})
        configured = conventions.get("engine") == "CONFIGURED"
        self.last_due_date = compute_last_due_date(
            self.first_due_date,
            self.periodicity,
            self.duration_months,
            tenant_id=None if configured else self.tenant_id,
        )
        if self.last_due_date and configured and conventions.get("due_adjustment", "NONE") != "NONE":
            from .simulation import adjust_due_date
            self.last_due_date = adjust_due_date(self.last_due_date, conventions)
        elif (self.last_due_date and not configured and self.periodicity == Periodicity.DAILY
              and self.repayment_mechanism != RepaymentMechanism.BULLET
              and (self.last_due_date - self.first_due_date).days >= 2):
            from .services import _next_business_day
            prior_due = _next_business_day(self.last_due_date - timedelta(days=1))
            self.last_due_date = max(self.last_due_date, prior_due)
        # Quotité financée = montant de référence / coût total du projet.
        from .amounts import reference_amount

        base = reference_amount(self)
        if self.project_total_cost and self.project_total_cost > 0 and base:
            quota = Decimal(base) / Decimal(self.project_total_cost) * Decimal("100")
            self.financed_quota = min(quota, Decimal("9999.99"))
        else:
            self.financed_quota = None
        if kwargs.get("update_fields") is not None:
            updates = set(kwargs["update_fields"])
            if updates.intersection({"amount_requested", "amount_proposed", "amount_approved", "status", "project_total_cost"}):
                updates.add("financed_quota")
            if updates.intersection({"first_due_date", "periodicity", "duration_months", "repayment_mechanism", "configuration_snapshot"}):
                updates.add("last_due_date")
            kwargs["update_fields"] = updates
        if self.tax_regime == "INFORMAL":
            from apps.documents.quotas import delete_unused_file_after_commit
            updates = kwargs.get("update_fields")
            for name in ("activity_ifu", "activity_rccm", "activity_ninea"):
                scan_name = f"{name}_scan"
                if updates is not None and not {"tax_regime", name, scan_name}.intersection(updates):
                    continue
                scan = getattr(self, scan_name)
                if scan and scan._committed:
                    delete_unused_file_after_commit(scan)
                setattr(self, name, "")
                setattr(self, scan_name, None)
                if updates is not None:
                    updates.update({name, scan_name})
        super().save(*args, **kwargs)


class CreditApplicationFee(TenantScopedModel):
    """Frais additionnels rattachés à un dossier (hors frais de dossier %)."""

    class Mode(models.TextChoices):
        PERCENT = "PERCENT", "Pourcentage"
        AMOUNT = "AMOUNT", "Montant"

    application = models.ForeignKey(
        CreditApplication,
        on_delete=models.CASCADE,
        related_name="extra_fees",
        verbose_name="dossier",
    )
    label = models.CharField("intitulé", max_length=150)
    mode = models.CharField(
        "mode", max_length=10, choices=Mode.choices, default=Mode.AMOUNT
    )
    value = models.DecimalField(
        "valeur",
        max_digits=18,
        decimal_places=3,
        help_text="Pourcentage du montant proposé, ou montant fixe.",
    )
    sort_order = models.PositiveIntegerField("ordre", default=0)

    class Meta:
        verbose_name = "frais de dossier additionnel"
        verbose_name_plural = "frais de dossier additionnels"
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.label


class StockPhoto(TenantScopedModel):
    """Photo du stock d'un client, rattachée à un dossier de crédit."""

    application = models.ForeignKey(
        CreditApplication,
        on_delete=models.CASCADE,
        related_name="stock_photos",
        verbose_name="dossier",
    )
    image = models.ImageField(
        "photo du stock", upload_to=credit_file_path, max_length=255
    )
    caption = models.CharField("légende", max_length=150, blank=True)

    class Meta:
        verbose_name = "photo de stock"
        verbose_name_plural = "photos de stock"
        ordering = ["created_at"]

    def __str__(self):
        return self.caption or f"Photo {self.pk}"


class ExternalBankAccount(TenantScopedModel):
    """Compte tenu dans une autre institution, joint au dossier."""

    application = models.ForeignKey(
        CreditApplication,
        on_delete=models.CASCADE,
        related_name="external_accounts",
        verbose_name="dossier",
    )
    institution_name = models.CharField("nom de l'institution", max_length=200, blank=True)
    opened_on = models.DateField("date d'ouverture", null=True, blank=True)
    account_number = models.CharField("numéro de compte", max_length=50, blank=True)
    credit_movement_count = models.PositiveIntegerField(
        "mouvements créditeurs sur 3 mois", null=True, blank=True,
    )
    credit_movement_volume = models.DecimalField(
        "volume des mouvements créditeurs",
        max_digits=18, decimal_places=2, null=True, blank=True,
    )
    statement = models.FileField(
        "relevé de compte", upload_to=credit_file_path, max_length=255, blank=True,
    )

    class Meta:
        verbose_name = "compte hors institution"
        verbose_name_plural = "comptes hors institution"
        ordering = ["created_at"]

    def __str__(self):
        return self.institution_name or self.account_number or "Compte hors institution"


class CreditDocument(TenantScopedModel):
    """Pièce scannée rattachée à un dossier de crédit (checklist des pièces)."""

    application = models.ForeignKey(
        CreditApplication,
        on_delete=models.CASCADE,
        related_name="documents",
        verbose_name="dossier",
    )
    file = models.FileField(
        "fichier scanné", upload_to=credit_file_path, max_length=255
    )
    label = models.CharField("libellé de la pièce", max_length=150, blank=True)

    class Meta:
        verbose_name = "pièce du dossier"
        verbose_name_plural = "pièces du dossier"
        ordering = ["created_at"]

    def __str__(self):
        return self.label or f"Pièce {self.pk}"


# Seuils standards utilisés pour les drapeaux d'alerte.
MAX_DEBT_RATIO = Decimal("40")      # taux d'endettement max (particulier), en %
MIN_DSCR = Decimal("1.2")           # couverture minimale du service de la dette
MAX_LEVERAGE_RATIO = Decimal("70")  # ratio d'endettement max (entreprise), en %


def _dec(value):
    """Convertit en Decimal en tolérant None."""
    return Decimal(value) if value is not None else Decimal("0")


# Valeurs par défaut des seuils normatifs (paramétrables par filiale).
DEFAULT_THRESHOLDS = {
    "max_debt_ratio": Decimal("40"),
    "min_dscr": Decimal("1.2"),
    "max_leverage_ratio": Decimal("70"),
    "min_living_wage_per_capita": Decimal("0"),
    "min_interest_coverage": Decimal("3"),
    "max_gearing": Decimal("1.5"),
    "min_financial_autonomy": Decimal("20"),
    "min_current_ratio": Decimal("1"),
    "min_guarantee_coverage": Decimal("100"),
    "stress_pct": Decimal("20"),
    "transferable_quota_fraction": Decimal("33.33"),
    "informal_income_weight": Decimal("70"),
    # Décotes filiale (% retranché de la valeur brute retenue).
    "haircut_mortgage": Decimal("0"),
    "haircut_vehicle": Decimal("30"),
    "haircut_jewelry": Decimal("20"),
    "haircut_financial_deposit": Decimal("0"),
    "haircut_financial_security": Decimal("10"),
    "haircut_other": Decimal("20"),
}


class AnalysisThreshold(TenantScopedModel):
    """Seuils normatifs d'analyse financière, paramétrables par filiale."""

    max_debt_ratio = models.DecimalField(
        "taux d'endettement max — particulier (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["max_debt_ratio"],
    )
    min_dscr = models.DecimalField(
        "DSCR minimum", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["min_dscr"],
    )
    max_leverage_ratio = models.DecimalField(
        "ratio d'endettement max — entreprise (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["max_leverage_ratio"],
    )
    min_living_wage_per_capita = models.DecimalField(
        "reste à vivre minimum par personne", max_digits=18, decimal_places=2,
        default=DEFAULT_THRESHOLDS["min_living_wage_per_capita"],
    )
    min_interest_coverage = models.DecimalField(
        "couverture minimale des charges financières (x)", max_digits=6,
        decimal_places=2, default=DEFAULT_THRESHOLDS["min_interest_coverage"],
    )
    max_gearing = models.DecimalField(
        "gearing max (dettes fin. / capitaux propres)", max_digits=6,
        decimal_places=2, default=DEFAULT_THRESHOLDS["max_gearing"],
    )
    min_financial_autonomy = models.DecimalField(
        "autonomie financière minimale (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["min_financial_autonomy"],
    )
    min_current_ratio = models.DecimalField(
        "liquidité générale minimale", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["min_current_ratio"],
    )
    min_guarantee_coverage = models.DecimalField(
        "couverture minimale par les garanties (%)", max_digits=6,
        decimal_places=2, default=DEFAULT_THRESHOLDS["min_guarantee_coverage"],
    )
    stress_pct = models.DecimalField(
        "baisse appliquée au stress test (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["stress_pct"],
    )
    transferable_quota_fraction = models.DecimalField(
        "quotité cessible du salaire (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["transferable_quota_fraction"],
    )
    informal_income_weight = models.DecimalField(
        "pondération des revenus informels (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["informal_income_weight"],
    )
    haircut_mortgage = models.DecimalField(
        "décote hypothèque (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["haircut_mortgage"],
    )
    haircut_vehicle = models.DecimalField(
        "décote véhicule (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["haircut_vehicle"],
    )
    haircut_jewelry = models.DecimalField(
        "décote bijoux / objets (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["haircut_jewelry"],
    )
    haircut_financial_deposit = models.DecimalField(
        "décote DAT / épargne (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["haircut_financial_deposit"],
    )
    haircut_financial_security = models.DecimalField(
        "décote titres (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["haircut_financial_security"],
    )
    haircut_other = models.DecimalField(
        "décote autres garanties (%)", max_digits=6, decimal_places=2,
        default=DEFAULT_THRESHOLDS["haircut_other"],
    )

    class Meta:
        verbose_name = "seuils d'analyse financière"
        verbose_name_plural = "seuils d'analyse financière"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant"], name="unique_analysis_threshold_per_tenant"
            )
        ]

    def __str__(self):
        return f"Seuils d'analyse — {self.tenant_id}"

    @classmethod
    def for_application(cls, application, *, individual_profile=None):
        from apps.configuration.services import effective_thresholds

        return effective_thresholds(application, individual_profile=individual_profile)

    @classmethod
    def for_tenant(cls, tenant_id):
        """Renvoie les seuils de la filiale, ou des seuils par défaut non persistés."""
        obj = cls.all_tenants.filter(tenant_id=tenant_id).first()
        if obj is not None:
            return obj
        return cls(tenant_id=tenant_id, **DEFAULT_THRESHOLDS)


class CreditInstructionPolicy(TenantScopedModel):
    """Politique d'instruction crédit paramétrable par filiale.

    Les défauts reproduisent le comportement historique (souple) :
    alertes sans blocage couverture, visite optionnelle, analyse
    défavorable soumissible, etc.
    """

    class CoverageMode(models.TextChoices):
        ALERT = "ALERT", "Alerte uniquement"
        BLOCK_SUBMIT = "BLOCK_SUBMIT", "Bloquer la soumission"
        BLOCK_APPROVE = "BLOCK_APPROVE", "Bloquer l'approbation finale"

    class RiskMode(models.TextChoices):
        RECOMMENDATION = "RECOMMENDATION", "Avis de l'analyste"
        SCORE = "SCORE", "Score financier"
        CONSERVATIVE = "CONSERVATIVE", "Le plus prudent du score et de l'avis"

    require_credit_contracts = models.BooleanField(default=True)
    require_credit_signed_contracts = models.BooleanField(default=False)
    require_surety_contracts = models.BooleanField(default=True)
    require_setup_request = models.BooleanField(default=False)
    require_setup_four_eyes = models.BooleanField(default=False)
    risk_mode = models.CharField(max_length=20, choices=RiskMode.choices, default=RiskMode.RECOMMENDATION)
    approval_validity_days = models.PositiveIntegerField(default=0)
    max_analysis_age_days = models.PositiveIntegerField(default=0)
    # Conservé pour compatibilité API ; le contrôle précède toujours l'autorisation.
    require_final_review = models.BooleanField(default=True, editable=False)
    class SetupExecutionRole(models.TextChoices):
        CREDIT_ADMIN = "CREDIT_ADMIN", "Administrateur crédit"
        OPERATIONS = "OPERATIONS", "Opérations"

    setup_execution_role = models.CharField(max_length=20, choices=SetupExecutionRole.choices, default=SetupExecutionRole.OPERATIONS)
    require_setup_authorizer_separation = models.BooleanField(default=False)
    recheck_kyc_on_setup = models.BooleanField(default=True)
    require_verified_documents = models.BooleanField(default=False)
    require_independent_document_verifier = models.BooleanField(
        "visa des pièces du dossier par une personne distincte du déposant et du dernier remplaçant",
        default=False,
    )

    class AmountApprovedMode(models.TextChoices):
        ALLOW = "ALLOW", "Saisissable dès l'instruction"
        FORBID = "FORBID", "Uniquement à la décision du circuit"

    class KycGate(models.TextChoices):
        ON_SUBMIT = "ON_SUBMIT", "À la soumission uniquement"
        ON_CREATE = "ON_CREATE", "Dès la création du dossier"

    class BoundsGate(models.TextChoices):
        ON_SUBMIT = "ON_SUBMIT", "À la soumission uniquement"
        ON_SAVE = "ON_SAVE", "À chaque enregistrement"

    collateral_coverage_mode = models.CharField(
        "contrôle couverture garanties",
        max_length=20,
        choices=CoverageMode.choices,
        default=CoverageMode.ALERT,
    )
    require_field_visit = models.BooleanField(
        "visite terrain obligatoire avant soumission",
        default=False,
    )
    allow_unfavorable_analysis_submit = models.BooleanField(
        "autoriser la soumission si analyse défavorable",
        default=True,
    )
    require_product_checklist = models.BooleanField(
        "exiger les pièces obligatoires du produit",
        default=False,
    )
    match_product_client_type = models.BooleanField(
        "contrôler la cohérence type client / produit",
        default=False,
    )
    kyc_gate = models.CharField(
        "exigence KYC",
        max_length=20,
        choices=KycGate.choices,
        default=KycGate.ON_SUBMIT,
    )
    product_bounds_gate = models.CharField(
        "contrôle bornes produit (montant / durée)",
        max_length=20,
        choices=BoundsGate.choices,
        default=BoundsGate.ON_SUBMIT,
    )
    amount_approved_mode = models.CharField(
        "saisie du montant approuvé",
        max_length=20,
        choices=AmountApprovedMode.choices,
        default=AmountApprovedMode.ALLOW,
    )
    show_readiness_checklist = models.BooleanField(
        "afficher la checklist de readiness avant soumission",
        default=True,
    )
    enable_cancel_status = models.BooleanField(
        "autoriser l'annulation formelle du dossier (CANCELLED)",
        default=False,
    )
    allow_collateral_during_approval = models.BooleanField(
        "autoriser le rattachement de garanties pendant le circuit",
        default=False,
    )
    require_surety_signed_contracts = models.BooleanField(
        "exiger un contrat de cautionnement signé avant mise en place",
        default=True,
        help_text=(
            "Si le dossier a des engagements de caution actifs, chaque caution "
            "doit avoir un contrat SURETY généré et signé avant mise en place."
        ),
    )
    require_formalization_before_disbursement = models.BooleanField(
        "exiger la formalisation des garanties avant mise en place",
        default=False,
        help_text=(
            "Si activé, les garanties hypothécaires / gages / nantissements "
            "rattachés au dossier doivent être formalisées (formalized_at) "
            "avant mise en place. Désactivé par défaut (processus parallèle)."
        ),
    )

    class Meta:
        verbose_name = "politique d'instruction crédit"
        verbose_name_plural = "politiques d'instruction crédit"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant"],
                name="unique_credit_instruction_policy_per_tenant",
            )
        ]

    def __str__(self):
        return f"Politique instruction — {self.tenant_id}"

    @classmethod
    def for_tenant(cls, tenant_id):
        """Politique persistée de la filiale, ou défauts non persistés."""
        if not tenant_id:
            return cls()
        obj = cls.all_tenants.filter(tenant_id=tenant_id).first()
        if obj is not None:
            return obj
        return cls(tenant_id=tenant_id)


class FinancialAnalysis(TenantScopedModel, AuthoredModel):
    """Analyse financière complète rattachée à un dossier de crédit.

    Un seul modèle couvre le particulier (revenus/charges du ménage) et
    l'entreprise (compte d'exploitation + bilan simplifié). Le type est
    déduit automatiquement du client et détermine les blocs pertinents.
    Les indicateurs clés sont recalculés à chaque enregistrement.
    """

    class ReferencePeriod(models.TextChoices):
        MONTHLY = "MONTHLY", "Mensuelle"
        QUARTERLY = "QUARTERLY", "Trimestrielle"
        ANNUAL = "ANNUAL", "Annuelle"

    class Recommendation(models.TextChoices):
        FAVORABLE = "FAVORABLE", "Favorable"
        CONDITIONAL = "CONDITIONAL", "Favorable sous conditions"
        UNFAVORABLE = "UNFAVORABLE", "Défavorable"

    class IndividualProfile(models.TextChoices):
        SALARIE = "SALARIE", "Salarié"
        INDEPENDANT = "INDEPENDANT", "Indépendant"
        MIXTE = "MIXTE", "Mixte (salarié + activité)"

    class InformationQuality(models.TextChoices):
        DECLARED = "DECLARED", "Déclarée par le client"
        PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED", "Partiellement vérifiée"
        VERIFIED = "VERIFIED", "Vérifiée sur pièces / visite"
        AUDITED = "AUDITED", "Comptes certifiés / audités"

    class EmploymentType(models.TextChoices):
        PERMANENT = "PERMANENT", "CDI / fonctionnaire"
        FIXED_TERM = "FIXED_TERM", "CDD / contrat à terme"
        RETIRED = "RETIRED", "Retraité"
        DAILY = "DAILY", "Journalier / intermittent"
        OTHER = "OTHER", "Autre situation"

    application = models.ForeignKey(
        CreditApplication,
        on_delete=models.CASCADE,
        related_name="financial_analyses",
        verbose_name="dossier",
    )
    author_role = models.CharField(
        "profil de l'auteur", max_length=150, blank=True,
        help_text="Rôle/profil de l'auteur figé au moment de l'analyse.",
    )
    is_reference = models.BooleanField(
        "analyse de référence",
        default=False,
        help_text="Une seule analyse de référence par dossier (score, risque, comité).",
    )
    is_draft = models.BooleanField(
        "brouillon",
        default=False,
        help_text="Analyse enregistrée pour être reprise. Elle ne sert ni à la soumission ni au comité.",
    )
    client_type = models.CharField(
        "type de client", max_length=20, blank=True,
        help_text="Renseigné automatiquement d'après le client.",
    )
    individual_profile = models.CharField(
        "profil particulier",
        max_length=20,
        choices=IndividualProfile.choices,
        blank=True,
        help_text=(
            "Salarié, indépendant ou mixte — oriente les blocs de l'analyse "
            "pour les personnes physiques."
        ),
    )
    reference_period = models.CharField(
        "période de référence", max_length=15,
        choices=ReferencePeriod.choices, default=ReferencePeriod.MONTHLY,
    )
    analysis_date = models.DateField("date de l'analyse", null=True, blank=True)
    custom_fields = models.JSONField("champs complémentaires", default=dict, blank=True)
    analysis_details = models.JSONField(
        "détail de la reconstitution financière", default=dict, blank=True,
        help_text="Produits, stocks, dettes, historique et plan de trésorerie détaillés.",
    )

    # ------------------------------------------------------------------ #
    # CADRE DE L'ANALYSE — traçabilité et fiabilité des données
    # ------------------------------------------------------------------ #
    information_quality = models.CharField(
        "niveau de fiabilité des informations",
        max_length=25,
        choices=InformationQuality.choices,
        default=InformationQuality.DECLARED,
    )
    financial_statement_date = models.DateField(
        "date d'arrêté des données financières", null=True, blank=True
    )
    bank_statement_months = models.PositiveIntegerField(
        "nombre de mois de relevés examinés", null=True, blank=True
    )
    financial_documents_verified = models.BooleanField(
        "pièces financières vérifiées", default=False
    )
    field_visit_confirmed = models.BooleanField(
        "visite terrain prise en compte", default=False
    )
    stock_count_verified = models.BooleanField(
        "stock vérifié / inventorié", default=False
    )
    cash_position_verified = models.BooleanField(
        "caisse et banques vérifiées", default=False
    )
    verification_comment = models.TextField(
        "commentaire de vérification et écarts constatés", blank=True
    )
    primary_repayment_source = models.CharField(
        "source principale de remboursement", max_length=250, blank=True
    )

    # ------------------------------------------------------------------ #
    # PARTICULIER — revenus du ménage (période de référence)
    # ------------------------------------------------------------------ #
    salary_income = models.DecimalField(
        "salaire net", max_digits=18, decimal_places=2, default=0
    )
    spouse_income = models.DecimalField(
        "revenus du conjoint", max_digits=18, decimal_places=2, default=0
    )
    rental_income = models.DecimalField(
        "revenus locatifs / rente", max_digits=18, decimal_places=2, default=0
    )
    other_activity_income = models.DecimalField(
        "revenus d'activité (hors bloc dédié)", max_digits=18, decimal_places=2, default=0
    )
    other_income = models.DecimalField(
        "autres revenus", max_digits=18, decimal_places=2, default=0
    )

    # PARTICULIER — charges du ménage
    rent_expense = models.DecimalField(
        "loyer / logement", max_digits=18, decimal_places=2, default=0
    )
    food_expense = models.DecimalField(
        "alimentation", max_digits=18, decimal_places=2, default=0
    )
    utilities_expense = models.DecimalField(
        "eau / électricité / téléphone", max_digits=18, decimal_places=2, default=0
    )
    transport_expense = models.DecimalField(
        "transport", max_digits=18, decimal_places=2, default=0
    )
    education_expense = models.DecimalField(
        "scolarité / éducation", max_digits=18, decimal_places=2, default=0
    )
    health_expense = models.DecimalField(
        "santé", max_digits=18, decimal_places=2, default=0
    )
    other_household_expenses = models.DecimalField(
        "autres charges du ménage", max_digits=18, decimal_places=2, default=0
    )

    # PARTICULIER — charges informelles complémentaires
    tontine_expense = models.DecimalField(
        "tontines / cotisations d'épargne", max_digits=18, decimal_places=2,
        default=0,
    )
    social_contributions = models.DecimalField(
        "cotisations sociales / assurances", max_digits=18, decimal_places=2,
        default=0,
    )
    family_support_expense = models.DecimalField(
        "soutien familial / transferts", max_digits=18, decimal_places=2,
        default=0,
    )

    # PARTICULIER — stabilité & quotité cessible (salarié / fonctionnaire)
    net_salary = models.DecimalField(
        "salaire net (base quotité cessible)", max_digits=18, decimal_places=2,
        default=0,
    )
    salary_deductions = models.DecimalField(
        "retenues déjà prélevées à la source", max_digits=18, decimal_places=2,
        default=0,
    )
    employment_seniority_months = models.PositiveIntegerField(
        "ancienneté dans l'emploi / l'activité (mois)", null=True, blank=True
    )
    informal_income_weight = models.DecimalField(
        "pondération appliquée aux revenus informels (%)", max_digits=6,
        decimal_places=2, null=True, blank=True,
        help_text="Laisser vide pour utiliser le seuil de la filiale.",
    )
    employment_type = models.CharField(
        "type d'emploi", max_length=20, choices=EmploymentType.choices,
        blank=True,
    )
    employer_name = models.CharField("employeur", max_length=250, blank=True)
    employer_sector = models.CharField(
        "secteur de l'employeur", max_length=150, blank=True
    )
    salary_paid_through_bank = models.BooleanField(
        "salaire domicilié / traçable en banque", default=False
    )
    salary_verified = models.BooleanField(
        "salaire vérifié sur bulletin ou relevé", default=False
    )
    variable_income = models.DecimalField(
        "primes et revenus variables récurrents", max_digits=18,
        decimal_places=2, default=0,
    )
    pension_income = models.DecimalField(
        "pension / retraite", max_digits=18, decimal_places=2, default=0
    )
    other_monthly_obligations = models.DecimalField(
        "autres obligations récurrentes", max_digits=18, decimal_places=2,
        default=0,
        help_text="Pensions, loyers dus, assurances, engagements non bancaires.",
    )
    personal_savings = models.DecimalField(
        "épargne disponible du ménage", max_digits=18, decimal_places=2,
        default=0,
    )
    personal_real_estate_value = models.DecimalField(
        "valeur immobilière nette du ménage", max_digits=18,
        decimal_places=2, default=0,
    )
    personal_vehicle_value = models.DecimalField(
        "valeur des véhicules du ménage", max_digits=18, decimal_places=2,
        default=0,
    )
    personal_productive_assets = models.DecimalField(
        "valeur des actifs productifs du ménage", max_digits=18,
        decimal_places=2, default=0,
    )

    # ------------------------------------------------------------------ #
    # ENTREPRISE — compte d'exploitation (période de référence)
    # ------------------------------------------------------------------ #
    turnover = models.DecimalField(
        "chiffre d'affaires", max_digits=18, decimal_places=2, default=0
    )
    cogs = models.DecimalField(
        "coût d'achat des marchandises vendues", max_digits=18, decimal_places=2,
        default=0,
    )
    op_rent = models.DecimalField(
        "loyer", max_digits=18, decimal_places=2, default=0
    )
    op_salaries = models.DecimalField(
        "salaires", max_digits=18, decimal_places=2, default=0
    )
    op_utilities = models.DecimalField(
        "eau / électricité", max_digits=18, decimal_places=2, default=0
    )
    op_transport = models.DecimalField(
        "transport / carburant", max_digits=18, decimal_places=2, default=0
    )
    op_telecom = models.DecimalField(
        "téléphone / internet", max_digits=18, decimal_places=2, default=0
    )
    op_taxes = models.DecimalField(
        "impôts & patente", max_digits=18, decimal_places=2, default=0
    )
    op_maintenance = models.DecimalField(
        "entretien", max_digits=18, decimal_places=2, default=0
    )
    op_other = models.DecimalField(
        "autres charges d'exploitation", max_digits=18, decimal_places=2, default=0
    )
    depreciation = models.DecimalField(
        "amortissements", max_digits=18, decimal_places=2, default=0
    )
    financial_charges = models.DecimalField(
        "charges financières", max_digits=18, decimal_places=2, default=0
    )
    other_operating_income = models.DecimalField(
        "autres produits d'exploitation", max_digits=18, decimal_places=2,
        default=0,
    )

    # ENTREPRISE — bilan simplifié
    stock_value = models.DecimalField(
        "stock", max_digits=18, decimal_places=2, default=0
    )
    receivables = models.DecimalField(
        "créances clients", max_digits=18, decimal_places=2, default=0
    )
    cash_available = models.DecimalField(
        "trésorerie (caisse + banque)", max_digits=18, decimal_places=2, default=0
    )
    fixed_assets = models.DecimalField(
        "immobilisations", max_digits=18, decimal_places=2, default=0
    )
    supplier_debt = models.DecimalField(
        "dettes fournisseurs", max_digits=18, decimal_places=2, default=0
    )
    ongoing_credit_balance = models.DecimalField(
        "encours crédits en cours (dettes financières)", max_digits=18,
        decimal_places=2, default=0,
    )
    short_term_debt = models.DecimalField(
        "autres dettes court terme (fiscales, sociales…)", max_digits=18,
        decimal_places=2, default=0,
    )
    cash_in_hand = models.DecimalField(
        "caisse", max_digits=18, decimal_places=2, default=0
    )
    bank_balance = models.DecimalField(
        "solde bancaire disponible", max_digits=18, decimal_places=2, default=0
    )
    other_current_assets = models.DecimalField(
        "autres actifs courants", max_digits=18, decimal_places=2, default=0
    )
    land_building_value = models.DecimalField(
        "terrains et bâtiments", max_digits=18, decimal_places=2, default=0
    )
    equipment_value = models.DecimalField(
        "matériel et équipements", max_digits=18, decimal_places=2, default=0
    )
    vehicle_value = models.DecimalField(
        "véhicules d'exploitation", max_digits=18, decimal_places=2, default=0
    )
    other_fixed_assets = models.DecimalField(
        "autres immobilisations", max_digits=18, decimal_places=2, default=0
    )
    tax_social_debt = models.DecimalField(
        "dettes fiscales et sociales", max_digits=18, decimal_places=2, default=0
    )
    other_current_debt = models.DecimalField(
        "autres dettes d'exploitation", max_digits=18, decimal_places=2, default=0
    )
    long_term_debt = models.DecimalField(
        "dettes financières long terme", max_digits=18, decimal_places=2, default=0
    )
    shareholder_debt = models.DecimalField(
        "comptes courants d'associés", max_digits=18, decimal_places=2, default=0
    )

    # ENTREPRISE — période précédente (N-1) pour l'analyse de tendance
    turnover_prev = models.DecimalField(
        "chiffre d'affaires N-1", max_digits=18, decimal_places=2, default=0
    )
    net_result_prev = models.DecimalField(
        "résultat net N-1", max_digits=18, decimal_places=2, default=0
    )

    # ------------------------------------------------------------------ #
    # Trésorerie prévisionnelle (sur la période de référence)
    # ------------------------------------------------------------------ #
    projected_monthly_inflows = models.DecimalField(
        "encaissements prévisionnels", max_digits=18, decimal_places=2, default=0
    )
    projected_monthly_outflows = models.DecimalField(
        "sorties de trésorerie prévisionnelles", max_digits=18, decimal_places=2, default=0
    )
    cashflow_comment = models.TextField(
        "commentaire sur la trésorerie prévisionnelle", blank=True
    )

    # ------------------------------------------------------------------ #
    # Commun
    # ------------------------------------------------------------------ #
    existing_debt_institution = models.CharField(
        "institution du crédit en cours", max_length=200, blank=True
    )
    existing_debt_initial_amount = models.DecimalField(
        "montant initial du crédit en cours", max_digits=18, decimal_places=2,
        default=0,
    )
    existing_debt_monthly = models.DecimalField(
        "mensualités des crédits en cours (total consolidé)", max_digits=18,
        decimal_places=2, default=0, null=True, blank=True,
    )

    # ------------------------------------------------------------------ #
    # Endettement consolidé & centrale des risques (contre-analyse)
    # ------------------------------------------------------------------ #
    active_loans_count = models.PositiveIntegerField(
        "nombre de crédits actifs (tous prêteurs)", default=0
    )
    credit_bureau_checked = models.BooleanField(
        "centrale des risques / BIC consultée", default=False
    )
    credit_bureau_date = models.DateField(
        "date de consultation centrale des risques", null=True, blank=True
    )
    has_payment_incidents = models.BooleanField(
        "incidents de paiement recensés", default=False
    )
    max_days_late = models.PositiveIntegerField(
        "retard maximum constaté (jours)", null=True, blank=True
    )
    incidents_comment = models.TextField(
        "détails des incidents / engagements externes", blank=True
    )

    # ------------------------------------------------------------------ #
    # Historique interne de remboursement (client déjà emprunteur)
    # ------------------------------------------------------------------ #
    prior_loans_count = models.PositiveIntegerField(
        "nombre de crédits antérieurs dans l'institution", default=0
    )
    prior_repayment_rate = models.DecimalField(
        "taux de remboursement historique (%)", max_digits=6, decimal_places=2,
        null=True, blank=True,
    )
    prior_max_delay_days = models.PositiveIntegerField(
        "retard maximum historique interne (jours)", null=True, blank=True
    )

    # Indicateurs recalculés automatiquement
    new_installment = models.DecimalField(
        "échéance institution (hors épargne)", max_digits=18, decimal_places=2,
        null=True, blank=True,
    )
    repayment_capacity = models.DecimalField(
        "capacité de remboursement", max_digits=18, decimal_places=2,
        null=True, blank=True,
    )
    debt_ratio = models.DecimalField(
        "taux d'endettement (%)", max_digits=8, decimal_places=2,
        null=True, blank=True,
    )
    dscr = models.DecimalField(
        "couverture du service de la dette (DSCR)", max_digits=8, decimal_places=2,
        null=True, blank=True,
    )
    # Sensibilité (stress test) recalculée automatiquement
    debt_ratio_stress = models.DecimalField(
        "taux d'endettement sous stress (%)", max_digits=8, decimal_places=2,
        null=True, blank=True,
    )
    dscr_stress = models.DecimalField(
        "DSCR sous stress", max_digits=8, decimal_places=2, null=True, blank=True
    )
    guarantee_coverage = models.DecimalField(
        "couverture par les garanties (%)", max_digits=8, decimal_places=2,
        null=True, blank=True,
    )

    # ------------------------------------------------------------------ #
    # Analyse sectorielle
    # ------------------------------------------------------------------ #
    sector = models.CharField(
        "secteur d'activité", max_length=20, choices=ActivitySector.choices,
        blank=True,
    )
    sub_sector = models.CharField(
        "sous-secteur / filière", max_length=200, blank=True
    )
    value_chain_position = models.CharField(
        "position dans la chaîne de valeur", max_length=20,
        choices=ValueChainPosition.choices, blank=True,
    )
    market_dynamic = models.CharField(
        "dynamique du marché", max_length=10, choices=MarketDynamic.choices,
        blank=True,
    )
    seasonality_level = models.CharField(
        "intensité de la saisonnalité", max_length=10,
        choices=RiskLevel.choices, blank=True,
    )
    competition_intensity = models.CharField(
        "intensité concurrentielle", max_length=10, choices=RiskLevel.choices,
        blank=True,
    )
    supplier_dependency = models.CharField(
        "dépendance aux fournisseurs", max_length=10, choices=RiskLevel.choices,
        blank=True,
    )
    client_concentration = models.CharField(
        "concentration de la clientèle", max_length=10,
        choices=RiskLevel.choices, blank=True,
    )
    input_price_sensitivity = models.CharField(
        "sensibilité au prix des intrants", max_length=10,
        choices=RiskLevel.choices, blank=True,
    )
    fx_exposure = models.CharField(
        "exposition aux devises / importations", max_length=10,
        choices=RiskLevel.choices, blank=True,
    )
    regulatory_sensitivity = models.CharField(
        "sensibilité réglementaire / fiscale", max_length=10,
        choices=RiskLevel.choices, blank=True,
    )
    climate_sensitivity = models.CharField(
        "sensibilité climatique", max_length=10, choices=RiskLevel.choices,
        blank=True,
    )
    sector_risk_level = models.CharField(
        "niveau de risque sectoriel", max_length=10, choices=RiskLevel.choices,
        blank=True,
    )
    sector_outlook = models.TextField("perspectives du secteur", blank=True)
    sector_comment = models.TextField("commentaire sectoriel", blank=True)

    # ------------------------------------------------------------------ #
    # Analyse environnementale & sociale (E&S)
    # ------------------------------------------------------------------ #
    es_category = models.CharField(
        "catégorie de risque E&S", max_length=1, choices=ESCategory.choices,
        blank=True,
    )
    exclusion_list_ok = models.BooleanField(
        "activité hors liste d'exclusion", default=False
    )
    env_permit_required = models.BooleanField(
        "autorisation environnementale requise", default=False
    )
    env_permit_obtained = models.BooleanField(
        "autorisation environnementale obtenue", default=False
    )
    permit_reference = models.CharField(
        "référence de l'autorisation", max_length=150, blank=True
    )
    eia_required = models.BooleanField(
        "étude d'impact environnemental requise", default=False
    )
    eia_done = models.BooleanField(
        "étude d'impact environnemental réalisée", default=False
    )
    es_regulatory_compliance = models.BooleanField(
        "conformité réglementaire E&S", default=False
    )
    # Impacts environnementaux
    waste_management = models.CharField(
        "gestion des déchets / effluents", max_length=10,
        choices=QualityLevel.choices, blank=True,
    )
    resource_use = models.CharField(
        "usage de l'eau / énergie", max_length=10, choices=QualityLevel.choices,
        blank=True,
    )
    chemicals_pesticides = models.CharField(
        "usage produits chimiques / pesticides", max_length=10,
        choices=QualityLevel.choices, blank=True,
    )
    nuisances_emissions = models.CharField(
        "nuisances / émissions / pollution", max_length=10,
        choices=QualityLevel.choices, blank=True,
    )
    # Impacts sociaux
    working_conditions = models.CharField(
        "conditions de travail", max_length=10, choices=QualityLevel.choices,
        blank=True,
    )
    occupational_safety = models.CharField(
        "sécurité & santé au travail", max_length=10,
        choices=QualityLevel.choices, blank=True,
    )
    child_forced_labor_risk = models.CharField(
        "risque travail des enfants / forcé", max_length=10,
        choices=RiskLevel.choices, blank=True,
    )
    community_impact = models.CharField(
        "impact sur les communautés riveraines", max_length=10,
        choices=QualityLevel.choices, blank=True,
    )
    land_resettlement_risk = models.CharField(
        "enjeux fonciers / réinstallation", max_length=10,
        choices=RiskLevel.choices, blank=True,
    )
    jobs_created = models.PositiveIntegerField(
        "emplois créés", null=True, blank=True
    )
    jobs_maintained = models.PositiveIntegerField(
        "emplois maintenus", null=True, blank=True
    )
    jobs_women = models.PositiveIntegerField(
        "dont emplois féminins", null=True, blank=True
    )
    jobs_youth = models.PositiveIntegerField(
        "dont emplois jeunes", null=True, blank=True
    )
    workforce_count = models.PositiveIntegerField(
        "effectif actuel (nombre d'employés)", null=True, blank=True
    )
    es_mitigation_plan = models.TextField(
        "plan d'action / mesures d'atténuation (PGES)", blank=True
    )
    es_action_required = models.BooleanField(
        "plan d'action E&S exigé", default=False
    )
    es_insurance = models.BooleanField(
        "assurances E&S (pollution / RC)", default=False
    )
    es_risk_level = models.CharField(
        "niveau de risque E&S global", max_length=10, choices=RiskLevel.choices,
        blank=True,
    )
    es_comment = models.TextField("commentaire E&S", blank=True)

    # ------------------------------------------------------------------ #
    # Personne physique — activité génératrice de revenus
    # ------------------------------------------------------------------ #
    has_side_activity = models.BooleanField(
        "exerce une activité génératrice de revenus", default=False
    )
    activity_turnover = models.DecimalField(
        "CA / recettes activité", max_digits=18, decimal_places=2,
        default=0,
    )
    activity_expenses = models.DecimalField(
        "charges activité", max_digits=18, decimal_places=2, null=True, blank=True,
    )
    activity_comment = models.TextField("commentaire activité", blank=True)
    activity_name = models.CharField(
        "activité principale", max_length=250, blank=True
    )
    activity_business_age_months = models.PositiveIntegerField(
        "ancienneté de l'activité (mois)", null=True, blank=True
    )
    activity_sales_days = models.PositiveIntegerField(
        "jours de vente sur la période", null=True, blank=True
    )
    activity_purchases = models.DecimalField(
        "achats / approvisionnements activité", max_digits=18,
        decimal_places=2, default=0,
    )
    activity_stock_value = models.DecimalField(
        "stock de l'activité", max_digits=18, decimal_places=2, default=0
    )
    activity_receivables = models.DecimalField(
        "créances clients de l'activité", max_digits=18, decimal_places=2,
        default=0,
    )
    activity_cash_available = models.DecimalField(
        "trésorerie disponible de l'activité", max_digits=18,
        decimal_places=2, default=0,
    )
    activity_fixed_assets = models.DecimalField(
        "actifs productifs de l'activité", max_digits=18,
        decimal_places=2, default=0,
    )
    activity_supplier_debt = models.DecimalField(
        "dettes fournisseurs de l'activité", max_digits=18,
        decimal_places=2, default=0,
    )
    activity_is_formal = models.BooleanField(
        "activité formalisée", default=False
    )
    activity_records_available = models.BooleanField(
        "cahier de caisse / pièces d'activité disponibles", default=False
    )

    # ------------------------------------------------------------------ #
    # Groupement (PROFESSIONAL)
    # ------------------------------------------------------------------ #
    members_count = models.PositiveIntegerField(
        "nombre de membres", null=True, blank=True
    )
    active_contributing_members = models.PositiveIntegerField(
        "membres cotisants actifs", null=True, blank=True
    )
    solidarity_commitment = models.BooleanField(
        "engagement de solidarité entre membres", default=False
    )
    collective_contributions = models.DecimalField(
        "cotisations périodiques collectées", max_digits=18, decimal_places=2,
        default=0,
    )
    collective_savings = models.DecimalField(
        "épargne du groupement", max_digits=18, decimal_places=2, default=0,
    )
    collective_other_income = models.DecimalField(
        "autres recettes collectives", max_digits=18, decimal_places=2, default=0,
    )
    collective_operating_expenses = models.DecimalField(
        "charges de fonctionnement collectives", max_digits=18, decimal_places=2,
        default=0,
    )
    group_activity_turnover = models.DecimalField(
        "CA activité commune (si applicable)", max_digits=18, decimal_places=2,
        default=0,
    )
    group_activity_expenses = models.DecimalField(
        "charges activité commune", max_digits=18, decimal_places=2, default=0,
    )
    group_comment = models.TextField("commentaire groupement", blank=True)
    group_age_months = models.PositiveIntegerField(
        "ancienneté du groupement (mois)", null=True, blank=True
    )
    members_with_arrears = models.PositiveIntegerField(
        "membres en retard de cotisation", null=True, blank=True
    )
    group_records_verified = models.BooleanField(
        "registres et épargne du groupement vérifiés", default=False
    )
    collective_savings_locked = models.BooleanField(
        "épargne collective mobilisable / nantie", default=False
    )

    # Décision & synthèse structurée
    internal_score = models.DecimalField(
        "score interne (/100)", max_digits=6, decimal_places=2, null=True, blank=True
    )
    score_breakdown = models.JSONField(
        "détail du score", default=dict, blank=True
    )
    strengths = models.TextField("points forts", blank=True)
    weaknesses = models.TextField("points de vigilance", blank=True)
    recommended_conditions = models.TextField(
        "conditions / recommandations proposées", blank=True
    )
    recommendation = models.CharField(
        "recommandation", max_length=15, choices=Recommendation.choices, blank=True
    )
    comment = models.TextField("avis / commentaire de l'analyste", blank=True)

    class Meta:
        verbose_name = "analyse financière"
        verbose_name_plural = "analyses financières"
        ordering = ["created_at"]

    def __str__(self):
        return f"Analyse {self.application}"

    # -------------------- valeurs dérivées (particulier) --------------- #
    @property
    def total_income(self):
        outside_activity = Decimal("0") if self.has_side_activity else _dec(self.other_activity_income)
        base = (
            _dec(self.salary_income) + _dec(self.spouse_income)
            + _dec(self.rental_income) + outside_activity
            + _dec(self.other_income) + _dec(self.variable_income)
            + _dec(self.pension_income)
        )
        from .analysis_details import extra_activity_net, extra_line_total
        base += extra_line_total(self.analysis_details, "extra_income")
        base += extra_activity_net(self.analysis_details)
        if self.has_side_activity:
            base += self.activity_net
        return base

    @property
    def reference_statement_period(self):
        from .analysis_details import statement_period
        return statement_period(self.analysis_details) if self.is_corporate else None

    @property
    def reference_periods_per_year(self):
        period = self.reference_statement_period
        if period and period["months"] is not None:
            return Decimal("12") / period["months"]
        return {
            self.ReferencePeriod.MONTHLY: Decimal("12"),
            self.ReferencePeriod.QUARTERLY: Decimal("4"),
            self.ReferencePeriod.ANNUAL: Decimal("1"),
        }.get(self.reference_period, Decimal("12"))

    @property
    def monthly_total_income(self):
        return self.total_income * self.reference_periods_per_year / Decimal("12")

    @property
    def activity_net(self):
        if self.activity_expenses is None:
            return Decimal("0")
        return _dec(self.activity_turnover) - _dec(self.activity_expenses)

    @property
    def monthly_activity_net(self):
        return self.activity_net * self.reference_periods_per_year / Decimal("12")

    @property
    def uses_group_activity(self):
        """L'activité commune n'entre dans la source que si elle est ouverte.

        Un dossier déjà saisi sans la case reste ouvert dès qu'un montant
        d'activité est présent. L'épargne n'est jamais un revenu.
        """
        flag = (self.analysis_details or {}).get("group_has_activity")
        if flag == "yes":
            return True
        if flag == "no":
            return False
        return _dec(self.group_activity_turnover) > 0 or _dec(self.group_activity_expenses) > 0

    @property
    def has_activity_path(self):
        """Entreprise, groupement, ou personne physique qui a une activité."""
        if self.is_corporate or self.is_groupement:
            return True
        return self.individual_profile in (
            self.IndividualProfile.INDEPENDANT,
            self.IndividualProfile.MIXTE,
        ) or self.has_side_activity

    @property
    def uses_campaign(self):
        """La campagne ne remplace le mois ordinaire que si la case est ouverte."""
        if (self.analysis_details or {}).get("campaign_open") != "yes":
            return False
        return self.has_activity_path

    @property
    def uses_creation(self):
        """Création : pas d'historique exigé, le DSCR s'appuie sur la prévision."""
        if (self.analysis_details or {}).get("activity_creation") != "yes":
            return False
        return self.has_activity_path

    @property
    def collective_capacity(self):
        """Capacité nette d'un groupement (hors service dette existant)."""
        activity_turnover = _dec(self.group_activity_turnover) if self.uses_group_activity else Decimal("0")
        activity_expenses = _dec(self.group_activity_expenses) if self.uses_group_activity else Decimal("0")
        return (
            _dec(self.collective_contributions)
            + _dec(self.collective_other_income)
            + activity_turnover
            - _dec(self.collective_operating_expenses)
            - activity_expenses
        )

    @property
    def total_household_charges(self):
        from .analysis_details import extra_line_total
        return (
            _dec(self.rent_expense) + _dec(self.food_expense)
            + _dec(self.utilities_expense) + _dec(self.transport_expense)
            + _dec(self.education_expense) + _dec(self.health_expense)
            + _dec(self.tontine_expense) + _dec(self.social_contributions)
            + _dec(self.family_support_expense)
            + _dec(self.other_monthly_obligations)
            + extra_line_total(self.analysis_details, "extra_charges")
        )

    @property
    def monthly_household_charges(self):
        return (
            self.total_household_charges * self.reference_periods_per_year
            / Decimal("12")
        )

    @property
    def disposable_income(self):
        return (
            self.monthly_total_income - self.monthly_household_charges
            - _dec(self.existing_debt_monthly)
        )

    @property
    def monthly_disposable_income(self):
        return self.disposable_income

    @property
    def dependents_count(self):
        app = self.application
        return getattr(app, "dependents_count", None) if app else None

    @property
    def disposable_per_capita(self):
        """Reste à vivre par personne du ménage (demandeur + personnes à charge)."""
        count = self.dependents_count
        if count is None:
            return None
        return self.disposable_income / (Decimal(count) + Decimal("1"))

    @property
    def projected_monthly_surplus(self):
        return (
            _dec(self.projected_monthly_inflows)
            - _dec(self.projected_monthly_outflows)
        )

    # -------------------- valeurs dérivées (entreprise) ---------------- #
    @property
    def gross_margin(self):
        return _dec(self.turnover) - _dec(self.cogs)

    @property
    def total_operating_expenses(self):
        return (
            _dec(self.op_rent) + _dec(self.op_salaries) + _dec(self.op_utilities)
            + _dec(self.op_transport) + _dec(self.op_telecom) + _dec(self.op_taxes)
            + _dec(self.op_maintenance) + _dec(self.op_other)
        )

    @property
    def ebe(self):
        return (
            self.gross_margin + _dec(self.other_operating_income)
            - self.total_operating_expenses
        )

    @property
    def net_result(self):
        from .analysis_details import detail_amount, ordered_statement_exercises, statement_result
        if self.is_corporate:
            exercises = ordered_statement_exercises(self.analysis_details)
            if exercises:
                result = statement_result(exercises[0].get("income") or {})
                if result is not None:
                    return result
        return (self.ebe - _dec(self.depreciation) - _dec(self.financial_charges)
                - detail_amount(self, "income_tax_expense") - detail_amount(self, "provision_expense")
                + detail_amount(self, "provision_reversal") + detail_amount(self, "exceptional_income")
                - detail_amount(self, "exceptional_expense"))

    @property
    def cash_flow(self):
        from .analysis_details import detail_amount
        return (self.net_result + _dec(self.depreciation) + detail_amount(self, "provision_expense")
                - detail_amount(self, "provision_reversal"))

    @property
    def effective_cash_available(self):
        """Détail caisse + banque, avec repli pour les analyses historiques."""
        detailed = _dec(self.cash_in_hand) + _dec(self.bank_balance)
        mode = (self.analysis_details or {}).get("cash_detail_mode")
        if mode == "DETAIL":
            return detailed
        if mode == "LEGACY":
            return _dec(self.cash_available)
        return detailed if detailed else _dec(self.cash_available)

    @property
    def effective_fixed_assets(self):
        """Détail des immobilisations, avec repli pour les analyses historiques."""
        detailed = (
            _dec(self.land_building_value) + _dec(self.equipment_value)
            + _dec(self.vehicle_value) + _dec(self.other_fixed_assets)
        )
        mode = (self.analysis_details or {}).get("fixed_assets_detail_mode")
        if mode == "DETAIL":
            return detailed
        if mode == "LEGACY":
            return _dec(self.fixed_assets)
        return detailed if detailed else _dec(self.fixed_assets)

    @property
    def total_assets(self):
        return (
            _dec(self.stock_value) + _dec(self.receivables)
            + self.effective_cash_available + _dec(self.other_current_assets)
            + self.effective_fixed_assets
        )

    @property
    def total_debts(self):
        return (
            _dec(self.supplier_debt)
            + _dec(self.ongoing_credit_balance)
            + _dec(self.short_term_debt)
            + _dec(self.tax_social_debt) + _dec(self.other_current_debt)
            + _dec(self.shareholder_debt)
        )

    @property
    def equity(self):
        return self.total_assets - self.total_debts

    @property
    def bfr(self):
        from .analysis_details import statement_customer_advances
        # Les avances figurent déjà au passif court terme de l'état et financent l'exploitation.
        advances = statement_customer_advances(self.analysis_details) if self.is_corporate else Decimal("0")
        return (
            _dec(self.stock_value) + _dec(self.receivables)
            + _dec(self.other_current_assets) - _dec(self.supplier_debt)
            - _dec(self.tax_social_debt) - _dec(self.other_current_debt) - advances
        )

    @property
    def monthly_cash_flow(self):
        return self.cash_flow * self.reference_periods_per_year / Decimal("12")

    @property
    def monthly_collective_capacity(self):
        return (
            self.collective_capacity * self.reference_periods_per_year
            / Decimal("12")
        )

    @property
    def monthly_new_installment(self):
        """Échéance convertie en effort mensuel pour comparer les capacités."""
        app = self.application
        if app.repayment_mechanism in {RepaymentMechanism.IN_FINE, RepaymentMechanism.BULLET} and app.duration_months:
            schedule = getattr(self, "_financial_schedule", None)
            if schedule is None and self.new_installment is not None:
                schedule = self._compute_loan_schedule()
                self._financial_schedule = schedule
            if schedule:
                total = sum((row["principal"] + row["interest"] for row in schedule), Decimal("0"))
                return total / app.duration_months
        periods_per_year = {
            Periodicity.DAILY: Decimal("360"),
            Periodicity.WEEKLY: Decimal("52"),
            Periodicity.BIMONTHLY: Decimal("24"),
            Periodicity.MONTHLY: Decimal("12"),
            Periodicity.QUARTERLY: Decimal("4"),
            Periodicity.SEMIANNUAL: Decimal("2"),
            Periodicity.ANNUAL: Decimal("1"),
        }.get(getattr(app, "periodicity", None), Decimal("12"))
        conventions = getattr(self, "_effective_simulation_conventions", None) or (
            app.configuration_snapshot or {}
        ).get("simulation", {}).get("conventions", {})
        if conventions.get("engine") == "CONFIGURED":
            periods_per_year = Decimal(str(conventions.get("periods_per_year", {}).get(
                app.periodicity, _PERIODS_PER_YEAR.get(app.periodicity, 12)
            )))
        elif app.tenant_id:
            from apps.catalog.cbs_resolve import resolve_periodicity_periods_per_year

            periods_per_year = Decimal(str(resolve_periodicity_periods_per_year(
                app.tenant_id, app.periodicity, default=int(periods_per_year)
            )))
        return _dec(self.new_installment) * periods_per_year / Decimal("12")

    @property
    def gross_margin_pct(self):
        t = _dec(self.turnover)
        return (self.gross_margin / t * Decimal("100")) if t else None

    @property
    def net_margin_pct(self):
        t = _dec(self.turnover)
        return (self.net_result / t * Decimal("100")) if t else None

    @property
    def is_corporate(self):
        return self.client_type == "CORPORATE"

    @property
    def is_groupement(self):
        return self.client_type == "PROFESSIONAL"

    @property
    def is_individual(self):
        return self.client_type == "INDIVIDUAL" or (
            self.client_type not in ("CORPORATE", "PROFESSIONAL")
        )

    def _compute_loan_schedule(self, configuration=None):
        """Un échéancier partagé pour la dette, l'épargne et les prévisions."""
        from apps.credits.amounts import reference_amount
        from apps.credits.services import compute_amortization_schedule
        from apps.credits.simulation import conventions_for_application

        app = self.application
        amount = reference_amount(app)
        months = app.duration_months
        if not (amount and months):
            return None
        from apps.configuration.services import application_configuration
        from .pricing import quote_pricing
        from datetime import date, datetime

        config = configuration if configuration is not None else application_configuration(app, individual_profile=self.individual_profile)
        self._effective_simulation_conventions = conventions_for_application(app, config)
        quote = quote_pricing(app, configuration=config)
        self._financial_rates = quote["rates"]
        rate = quote["rates"]["interest_rate"]
        captured = config.get("captured_at") or (app.configuration_snapshot or {}).get("captured_at")
        origin = (datetime.fromisoformat(captured).date() if config.get("schema_version", 1) >= 3 and captured
                  else self.analysis_date or (self.created_at.date() if self.created_at else date.today()))
        self._financial_schedule_origin = origin
        try:
            schedule = compute_amortization_schedule(
                amount,
                rate or 0,
                months,
                periodicity=app.periodicity or "MONTHLY",
                first_due_date=app.first_due_date,
                start_date=origin,
                savings_rate=quote["rates"].get("mandatory_savings_rate") or 0,
                mechanism=app.repayment_mechanism or "DEGRESSIVE",
                tenant_id=app.tenant_id,
                conventions=self._effective_simulation_conventions,
            )
        except Exception:
            return None
        return schedule

    def _compute_new_installment(self, configuration=None):
        """Échéance institution maximale, hors épargne obligatoire."""
        schedule = self._compute_loan_schedule(configuration)
        self._financial_schedule = schedule
        if not schedule:
            return None
        # Hors épargne : ce qui revient à l'institution.
        return max(
            row.get("institution_due", row["principal"] + row["interest"])
            for row in schedule
        )

    @staticmethod
    def _clamp(value, max_digits, decimal_places):
        """Borne une valeur pour respecter les contraintes du champ."""
        if value is None:
            return None
        limit = Decimal(10) ** (max_digits - decimal_places) - Decimal(1)
        value = Decimal(value)
        if value > limit:
            return limit
        if value < -limit:
            return -limit
        return value

    def _apply_dossier_profile(self):
        """Recopie le profil du dossier. Sans parcours, l'analyse garde ses propres faits."""
        app = self.application if self.application_id else None
        path = getattr(app, "earning_path", "") or ""
        if not self.is_individual or path not in {"SALARIE", "INDEPENDANT", "MIXTE"}:
            return False
        self.individual_profile = path
        self.has_side_activity = path in {"INDEPENDANT", "MIXTE"}
        self.employer_name = (app.employer_name or "")[:250]
        self.employer_sector = app.employer_sector or ""
        self.employment_seniority_months = app.job_seniority_months
        self.salary_paid_through_bank = bool(app.salary_domiciliation)
        employment = {
            "CDI": self.EmploymentType.PERMANENT,
            "CIVIL_SERVANT": self.EmploymentType.PERMANENT,
            "CDD": self.EmploymentType.FIXED_TERM,
            "RETIRED": self.EmploymentType.RETIRED,
            "DAILY": self.EmploymentType.DAILY,
            "INDEPENDENT": self.EmploymentType.OTHER,
            "OTHER": self.EmploymentType.OTHER,
        }.get(app.contract_type or "")
        if app.contract_type:
            self.employment_type = employment or ""
        self.activity_name = (app.activity_name or "")[:250]
        if app.tax_regime:
            self.activity_is_formal = app.tax_regime != "INFORMAL"
        if app.activity_start_date:
            today = timezone.localdate()
            months = (today.year - app.activity_start_date.year) * 12 + (
                today.month - app.activity_start_date.month
            )
            if today.day < app.activity_start_date.day:
                months -= 1
            self.activity_business_age_months = max(months, 0)
        return True

    def apply_statement_inputs(self):
        """Reprend les rubriques des états également pour les analyses antérieures."""
        from .analysis_details import apply_reference_statement

        if not self.is_corporate or not (self.analysis_details or {}).get("financial_statements"):
            return set()
        attrs = {"analysis_details": dict(self.analysis_details)}
        apply_reference_statement(attrs, client_type=self.client_type)
        changed = set()
        for name, value in attrs.items():
            if getattr(self, name) != value:
                setattr(self, name, value)
                changed.add(name)
        return changed

    @staticmethod
    def reference_for(application):
        """Analyse utilisée pour la soumission et le comité. Un brouillon n'en fait pas partie."""
        if application is None or not getattr(application, "pk", None):
            return None
        related = application.financial_analyses
        return (
            related.filter(is_reference=True, is_draft=False).first()
            or related.filter(is_draft=False).order_by("-created_at").first()
        )

    @transaction.atomic
    def save(self, *args, **kwargs):
        # Sérialiser la désignation de référence sur le dossier parent.
        if self.application_id:
            CreditApplication.all_tenants.select_for_update().get(pk=self.application_id)
        # Affecte tôt le tenant pour récupérer les bons seuils.
        if self.tenant_id is None:
            from apps.common.tenancy import get_current_tenant_id

            current = get_current_tenant_id()
            if current is not None:
                self.tenant_id = current

        # Type de client : toujours celui de la fiche client du dossier.
        if self.application_id:
            live_type = getattr(self.application.client, "client_type", "") or ""
            if live_type:
                self.client_type = live_type

        # Profil particulier : heuristique si non renseigné.
        if self.is_individual and not self.individual_profile:
            has_salary = _dec(self.salary_income) > 0 or _dec(self.net_salary) > 0
            has_activity = self.has_side_activity or _dec(self.activity_turnover) > 0
            if has_salary and has_activity:
                self.individual_profile = self.IndividualProfile.MIXTE
            elif has_activity:
                self.individual_profile = self.IndividualProfile.INDEPENDANT
            elif has_salary:
                self.individual_profile = self.IndividualProfile.SALARIE

        # Aligner has_side_activity sur le profil (indépendant / mixte).
        if self.individual_profile in (
            self.IndividualProfile.INDEPENDANT,
            self.IndividualProfile.MIXTE,
        ):
            self.has_side_activity = True

        # Le parcours saisi sur le dossier prime sur la ressaisie dans l'analyse.
        dossier_profile_applied = self._apply_dossier_profile()

        # Période de référence : défaut selon le type de client.
        if not self.reference_period:
            if self.client_type == "CORPORATE":
                self.reference_period = self.ReferencePeriod.ANNUAL
            else:
                self.reference_period = self.ReferencePeriod.MONTHLY

        # Un seul salaire net saisi : synchronise la base quotité.
        self.net_salary = self.salary_income

        # Une seule source pour la consultation et les indicateurs persistés.
        from .analytics import compute_metrics, compute_score
        statement_fields = self.apply_statement_inputs()
        self.new_installment = self._compute_new_installment()
        th = AnalysisThreshold.for_application(self.application, individual_profile=self.individual_profile)
        metrics = compute_metrics(self, th)
        self.repayment_capacity = self._clamp(metrics.get("repayment_capacity"), 18, 2)
        self.debt_ratio = self._clamp(metrics.get("solvency_ratio") if self.is_corporate else metrics.get("debt_ratio"), 8, 2)
        self.dscr = self._clamp(metrics.get("global_dscr"), 8, 2) if not self.is_individual else None
        self.dscr_stress = self._clamp(metrics.get("dscr_stress"), 8, 2) if self.is_corporate else None
        self.debt_ratio_stress = self._clamp(metrics.get("debt_ratio_stress"), 8, 2) if not self.is_corporate else None
        self.new_installment = self._clamp(metrics.get("contractual_installment"), 18, 2)
        self.guarantee_coverage = self._clamp(metrics.get("guarantee_coverage"), 8, 2)
        score, breakdown = compute_score(self, metrics, th)
        self.internal_score = self._clamp(score, 6, 2)
        self.score_breakdown = breakdown
        if self.is_draft:
            self.is_reference = False

        if kwargs.get("update_fields") is not None:
            extra = {
                "client_type", "individual_profile", "has_side_activity", "net_salary",
                "new_installment", "repayment_capacity", "debt_ratio", "dscr",
                "debt_ratio_stress", "dscr_stress", "guarantee_coverage",
                "internal_score", "score_breakdown",
            }
            if dossier_profile_applied:
                extra |= {
                    "employer_name", "employer_sector", "employment_type",
                    "employment_seniority_months", "salary_paid_through_bank",
                    "activity_name", "activity_is_formal", "activity_business_age_months",
                }
            if self.is_draft:
                extra.add("is_reference")
            kwargs["update_fields"] = set(kwargs["update_fields"]) | extra | statement_fields
        super().save(*args, **kwargs)

        if self.is_draft or not self.application_id:
            return

        # Une seule analyse de référence par dossier.
        if self.is_reference and self.application_id:
            type(self).objects.filter(application_id=self.application_id).exclude(
                pk=self.pk
            ).update(is_reference=False)
        elif self.application_id and not type(self).objects.filter(
            application_id=self.application_id, is_reference=True
        ).exists():
            type(self).objects.filter(pk=self.pk).update(is_reference=True)
            self.is_reference = True


class FinancialDocument(TenantScopedModel):
    """Pièce justificative rattachée à une analyse financière."""

    analysis = models.ForeignKey(
        FinancialAnalysis,
        on_delete=models.CASCADE,
        related_name="documents",
        verbose_name="analyse",
    )
    file = models.FileField(
        "fichier", upload_to=credit_file_path, max_length=255
    )
    label = models.CharField("libellé", max_length=150, blank=True)

    class Meta:
        verbose_name = "pièce justificative (analyse)"
        verbose_name_plural = "pièces justificatives (analyse)"
        ordering = ["created_at"]

    def __str__(self):
        return self.label or f"Document {self.pk}"


def visit_file_path(instance, filename):
    return credit_storage_path(instance.application, f"visites/{instance.pk}", filename, tenant_id=instance.tenant_id)


class FieldVisit(TenantScopedModel):
    """Compte rendu de visite terrain."""

    class Place(models.TextChoices):
        HOME = "HOME", "Domicile"
        ACTIVITY = "ACTIVITY", "Lieu d'activité"
        GUARANTEE = "GUARANTEE", "Bien donné en garantie"

    class PersonMet(models.TextChoices):
        CLIENT = "CLIENT", "Le client"
        OTHER = "OTHER", "Quelqu'un d'autre"
        ABSENT = "ABSENT", "Personne"

    class Conclusion(models.TextChoices):
        COHERENT = "COHERENT", "Conforme au dossier"
        GAP = "GAP", "Écart constaté"

    application = models.ForeignKey(
        CreditApplication,
        on_delete=models.CASCADE,
        related_name="field_visits",
        verbose_name="dossier",
    )
    visit_date = models.DateField("date de visite")
    visited_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="field_visits",
    )
    visitor_role = models.CharField(
        "profil de l'auteur", max_length=150, blank=True,
        help_text="Rôle/profil de l'auteur figé au moment de la visite.",
    )
    geo_coordinates = models.CharField(
        "coordonnées géographiques",
        max_length=120,
        blank=True,
        help_text="Ex. 5.359952, -4.008256 (collé depuis Maps).",
    )
    visited_places = models.JSONField("lieux visités", default=list, blank=True)
    person_met = models.CharField(
        "personne rencontrée", max_length=20, choices=PersonMet.choices, blank=True,
    )
    conclusion = models.CharField(
        "conclusion", max_length=20, choices=Conclusion.choices, blank=True,
    )
    report = models.TextField("compte rendu", blank=True)
    minutes = models.FileField(
        "PV de visite", upload_to=visit_file_path, max_length=255, blank=True,
    )

    class Meta:
        verbose_name = "visite terrain"
        verbose_name_plural = "visites terrain"
        ordering = ["-visit_date"]

    def __str__(self):
        return f"Visite {self.application} — {self.visit_date}"


def visit_photo_path(instance, filename):
    visit = instance.visit
    return credit_storage_path(visit.application, f"visites/{visit.pk}/photos/{instance.pk}", filename,
                               tenant_id=instance.tenant_id)


class FieldVisitPhoto(TenantScopedModel):
    """Photo prise pendant une visite terrain."""

    visit = models.ForeignKey(
        FieldVisit,
        on_delete=models.CASCADE,
        related_name="photos",
        verbose_name="visite",
    )
    image = models.ImageField("photo", upload_to=visit_photo_path, max_length=255)

    class Meta:
        verbose_name = "photo de visite"
        verbose_name_plural = "photos de visite"
        ordering = ["created_at"]

    def __str__(self):
        return f"Photo {self.visit_id}"


class Loan(TenantScopedModel):
    """Prêt mis en place après mise en place d'un dossier approuvé."""

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "En cours"
        CBS_REVIEW = "CBS_REVIEW", "Décaissement à rapprocher"
        CLOSED = "CLOSED", "Soldé"
        DEFAULTED = "DEFAULTED", "Passé en perte / défaut"

    application = models.OneToOneField(
        CreditApplication,
        on_delete=models.PROTECT,
        related_name="loan",
        verbose_name="dossier",
    )
    principal = models.DecimalField("capital", max_digits=18, decimal_places=2)
    interest_rate = models.DecimalField("taux (%)", max_digits=6, decimal_places=3)
    mandatory_savings_rate = models.DecimalField(
        "taux d'épargne obligatoire (%)", max_digits=6, decimal_places=3, default=0
    )
    duration_months = models.PositiveIntegerField("durée (mois)")
    disbursed_at = models.DateField("date de mise en place")
    first_due_date = models.DateField("première échéance")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)

    # Référence dans le Core Banking de la filiale
    core_banking_reference = models.CharField(max_length=100, blank=True)
    cbs_external_id = models.CharField(
        "identifiant externe CBS (externalId)", max_length=100, blank=True
    )
    cbs_demande_number = models.CharField(
        "n° demande CBS (numDemande)", max_length=100, blank=True
    )
    cbs_demande_ref = models.CharField(
        "réf. demande CBS (refDemande)", max_length=100, blank=True
    )
    cbs_contract_number = models.CharField(
        "n° contrat CBS (numContrat)", max_length=100, blank=True
    )
    cbs_disbursement_status = models.CharField(
        "statut mise en place CBS",
        max_length=40,
        blank=True,
        default="",
        help_text="SUBMITTED / CONFIRMED / FAILED / … (callbacks Perfect).",
    )
    cbs_disbursement_payload = models.JSONField(
        "dernier payload CBS mise en place", default=dict, blank=True
    )

    class Meta:
        verbose_name = "prêt"
        verbose_name_plural = "prêts"

    def __str__(self):
        return f"Prêt {self.application}"


class Installment(TenantScopedModel):
    """Échéance d'un prêt (échéancier d'amortissement)."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "À échoir"
        PAID = "PAID", "Payée"
        PARTIAL = "PARTIAL", "Partielle"
        OVERDUE = "OVERDUE", "En retard"

    loan = models.ForeignKey(
        Loan,
        on_delete=models.CASCADE,
        related_name="installments",
        verbose_name="prêt",
    )
    number = models.PositiveIntegerField("n° d'échéance")
    due_date = models.DateField("date d'échéance", db_index=True)
    principal_due = models.DecimalField(max_digits=18, decimal_places=2)
    interest_due = models.DecimalField(max_digits=18, decimal_places=2)
    savings_due = models.DecimalField(
        "épargne obligatoire", max_digits=18, decimal_places=2, default=0
    )
    total_due = models.DecimalField(max_digits=18, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True
    )

    class Meta:
        verbose_name = "échéance"
        verbose_name_plural = "échéances"
        ordering = ["loan", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["loan", "number"], name="unique_installment_number_per_loan"
            )
        ]

    def __str__(self):
        return f"Échéance {self.number} — {self.loan}"

    @property
    def balance(self):
        return self.total_due - self.amount_paid

class CreditOfferReceipt(TenantScopedModel):
    """Offre réglementée remise au client et justificatif de réception."""
    application = models.ForeignKey(CreditApplication, on_delete=models.PROTECT, related_name="offer_receipts")
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="credit_offer_receipts")
    version = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    terms = models.JSONField()
    fingerprint = models.CharField(max_length=64)
    received_on = models.DateField()
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["application","document","version","fingerprint"], name="unique_credit_offer_receipt")]
