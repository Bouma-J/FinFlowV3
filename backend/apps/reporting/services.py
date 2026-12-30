"""
Agrégations pour le reporting.

Deux niveaux :
- opérationnel (filiale) : périmètre d'un seul tenant ;
- consolidé Groupe : agrégation multi-filiales avec filtres combinables
  (filiale, pays, zone, produit, segment, devise, période, statut…).

Les vues consolidées s'appuient sur le manager `all_tenants` puis
appliquent des filtres explicites (l'isolation implicite est levée
uniquement pour les utilisateurs de niveau Groupe habilités).
"""
from datetime import date, timedelta

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db.models import (
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    Min,
    Q,
    Sum,
)
from django.db.models.functions import TruncMonth
from django.utils import timezone
from dateutil.relativedelta import relativedelta

from apps.clients.models import Client
from apps.collections.models import CollectionCase
from apps.common.access import apply_data_scope
from apps.common.list_filters import apply_or_lookups
from apps.contracts.models import GeneratedContract
from apps.corebanking.models import IntegrationLog
from apps.credits.amounts import APPROVED_STATUSES
from apps.credits.models import CreditApplication, Installment, Loan
from apps.guarantees.models import Guarantee
from apps.workflow.models import ApprovalCondition, ApprovalTask, WorkflowInstance

# Axes de filtrage supportés
FILTER_FIELDS = {
    "tenant": "tenant_id",
    "country": "tenant__country",
    "zone": "tenant__zone",
    "product": "product_id",
    "product_category": "product__category_id",
    "client_type": "client__client_type",
    "currency": "currency",
    "agency": "agency_id",
    "status": "status",
    "risk_level": "risk_level",
    "owner": "created_by_id",
    "created_by": "created_by_id",
}

DISBURSED_STATUSES = (CreditApplication.Status.DISBURSED, CreditApplication.Status.CLOSED)

PENDING_STATUSES = [
    CreditApplication.Status.DRAFT,
    CreditApplication.Status.SUBMITTED,
    CreditApplication.Status.IN_APPROVAL,
    CreditApplication.Status.RETURNED,
]

OPEN_INSTALLMENT_STATUSES = [
    Installment.Status.PENDING,
    Installment.Status.PARTIAL,
    Installment.Status.OVERDUE,
]

TREND_MONTHS = 6
RECENT_LIMIT = 8
TOP_PRODUCTS = 6


def _param(params, key):
    if params is None:
        return None
    getter = getattr(params, "get", None)
    if callable(getter):
        return getter(key)
    return params.get(key) if isinstance(params, dict) else None


def _apply_filters(qs, params):
    """Applique les filtres d'axes présents dans les paramètres de requête."""
    for key, field in FILTER_FIELDS.items():
        value = _param(params, key)
        if value:
            qs = qs.filter(**{field: value})
    gestionnaire = _param(params, "gestionnaire")
    if gestionnaire:
        qs = apply_or_lookups(
            qs, gestionnaire, "created_by_id", "submitted_by_id"
        )
    date_from = _param(params, "date_from")
    date_to = _param(params, "date_to")
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    return qs


def _apply_user_scope(applications, user):
    """Honore data_scope pour les utilisateurs filiale (pas Groupe)."""
    if not user or not user.is_authenticated:
        return applications
    if getattr(user, "is_group_level", False):
        return applications
    return apply_data_scope(applications, user, agency_field="agency", owner_field="created_by")


def credit_kpis(application_qs):
    """Indicateurs synthétiques sur un ensemble de dossiers."""
    requested = Sum("amount_requested")
    approved = Sum("amount_approved", filter=Q(status__in=APPROVED_STATUSES))
    disbursed = Sum("amount_approved", filter=Q(status__in=DISBURSED_STATUSES))
    pending = Sum("amount_approved", filter=Q(status=CreditApplication.Status.DISBURSEMENT_PENDING))
    amounts = list(application_qs.values("currency").order_by("currency").annotate(
        requested=requested, approved=approved, disbursed=disbursed, pending=pending,
    ))
    agg = application_qs.aggregate(
        total=Count("id"),
        approved_count=Count("id", filter=Q(status__in=APPROVED_STATUSES)),
        rejected_count=Count(
            "id", filter=Q(status=CreditApplication.Status.REJECTED)
        ),
        returned_count=Count(
            "id", filter=Q(status=CreditApplication.Status.RETURNED)
        ),
        draft_count=Count(
            "id", filter=Q(status=CreditApplication.Status.DRAFT)
        ),
        disbursed_count=Count(
            "id", filter=Q(status__in=DISBURSED_STATUSES)
        ),
        pending_count=Count("id", filter=Q(status__in=PENDING_STATUSES)),
        in_approval_count=Count(
            "id", filter=Q(status=CreditApplication.Status.IN_APPROVAL)
        ),
        contract_generated_count=Count(
            "id",
            filter=Q(status=CreditApplication.Status.CONTRACT_GENERATED),
        ),
        disbursement_pending_count=Count(
            "id",
            filter=Q(status=CreditApplication.Status.DISBURSEMENT_PENDING),
        ),
    )
    single = amounts[0] if len(amounts) == 1 else {}
    agg.update(amount_requested=single.get("requested"), amount_approved=single.get("approved"),
               disbursed_amount=single.get("disbursed"), disbursement_pending_amount=single.get("pending"))
    by_status = list(
        application_qs.values("status", "currency")
        .annotate(count=Count("id"), amount=Sum("amount_requested"))
        .order_by("-count")
    )
    by_product = list(
        application_qs.exclude(product__isnull=True)
        .values("product__label", "currency")
        .annotate(count=Count("id"), amount=Sum("amount_requested"))
        .order_by("-count")[:TOP_PRODUCTS]
    )
    by_product = [
        {
            "product": row["product__label"],
            "currency": row["currency"],
            "count": row["count"],
            "amount": row["amount"],
        }
        for row in by_product
    ]
    by_agency = list(
        application_qs.exclude(agency__isnull=True)
        .values("agency_id", "agency__name", "agency__code", "currency")
        .annotate(count=Count("id"), amount=Sum("amount_requested"))
        .order_by("-count")[:8]
    )
    by_agency = [
        {
            "agency_id": str(row["agency_id"]),
            "currency": row["currency"],
            "agency": row["agency__name"] or row["agency__code"] or "—",
            "count": row["count"],
            "amount": row["amount"],
        }
        for row in by_agency
    ]
    return {
        "summary": agg,
        "amounts_by_currency": amounts,
        "by_status": by_status,
        "by_product": by_product,
        "by_agency": by_agency,
    }


def monthly_trend(application_qs):
    """Nombre de dossiers et montant demandé par mois (N derniers mois)."""
    today = date.today()
    start = (today.replace(day=1)) - relativedelta(months=TREND_MONTHS - 1)
    rows = (
        application_qs.filter(created_at__date__gte=start)
        .annotate(month=TruncMonth("created_at"))
        .values("month")
        .annotate(count=Count("id"), amount=Sum("amount_requested"), currencies=Count("currency", distinct=True),
                  currency=Min("currency"))
        .order_by("month")
    )
    indexed = {}
    for row in rows:
        month = row["month"]
        key = f"{month.year:04d}-{month.month:02d}"
        indexed[key] = {"count": row["count"], "amount": row["amount"] if row["currencies"] == 1 else None,
                        "currency": row["currency"] if row["currencies"] == 1 else None}
    series = []
    for i in range(TREND_MONTHS):
        m = start + relativedelta(months=i)
        key = f"{m.year:04d}-{m.month:02d}"
        entry = indexed.get(key, {"count": 0, "amount": 0})
        series.append(
            {"month": key, **entry}
        )
    return series


def _user_display(user):
    if not user:
        return "—"
    name = (user.get_full_name() or "").strip()
    return name or user.get_username()


def recent_applications(application_qs):
    """Derniers dossiers créés (fil d'activité)."""
    rows = application_qs.select_related(
        "client", "product", "created_by", "agency"
    ).order_by("-created_at")[:RECENT_LIMIT]
    result = []
    for app in rows:
        result.append({
            "id": str(app.id),
            "reference": app.reference,
            "client": app.client.display_name if app.client_id else "—",
            "product": app.product.label if app.product_id else "—",
            "amount": app.amount_requested,
            "currency": app.currency,
            "status": app.status,
            "created_at": app.created_at,
            "owner": _user_display(app.created_by),
            "agency": (
                f"{app.agency.code} — {app.agency.name}"
                if app.agency_id
                else "—"
            ),
        })
    return result


def portfolio_kpis(loan_qs, installment_qs):
    """Encours et santé du portefeuille de prêts."""
    from apps.collections.models import CollectionFinancialPosting, WriteOff, WriteOffRelease
    losses = WriteOff.all_tenants.filter(loan__in=loan_qs).values("loan__application__currency").order_by().annotate(
        authorized=Sum("amount", filter=Q(status=WriteOff.Status.AUTHORIZED)),
        booked=Sum("amount", filter=Q(status=WriteOff.Status.BOOKED)),
        historical=Sum("amount", filter=Q(status=WriteOff.Status.APPLIED)),
    )
    recovery = CollectionFinancialPosting.all_tenants.filter(write_off__loan__in=loan_qs,
        kind=CollectionFinancialPosting.Kind.RECOVERY).values("currency").order_by().annotate(total=Sum("amount"))
    recovered = {row["currency"]: row["total"] for row in recovery}
    waived = dict(WriteOffRelease.all_tenants.filter(write_off__loan__in=loan_qs, status=WriteOffRelease.Status.APPROVED)
                  .values("currency").order_by().annotate(total=Sum("amount")).values_list("currency","total"))
    loss_register = []
    for row in losses:
        unit = row["loan__application__currency"]
        booked = row["booked"] or 0
        paid, released = recovered.get(unit, 0), waived.get(unit, 0)
        loss_register.append({"currency":unit, "authorized":row["authorized"] or 0, "booked":booked,
                              "historical":row["historical"] or 0, "recovered":paid, "waived":released,
                              "remaining":booked-paid-released})
    installment_qs = installment_qs.filter(loan__status=Loan.Status.ACTIVE)
    remaining = installment_qs.filter(
        status__in=OPEN_INSTALLMENT_STATUSES, total_due__gt=F("amount_paid"),
    ).values("loan__application__currency").order_by().annotate(
        total=Sum(
            ExpressionWrapper(
                F("total_due") - F("amount_paid"),
                output_field=DecimalField(max_digits=20, decimal_places=2),
            )
        )
    )
    remaining_by_currency = {row["loan__application__currency"]: row["total"] for row in remaining}
    balances = []
    for row in loan_qs.values("application__currency").order_by("application__currency").annotate(
        disbursed_principal=Sum("principal", filter=~Q(cbs_disbursement_status="IMPORTED"), default=0),
        imported=Count("id", filter=Q(cbs_disbursement_status="IMPORTED")),
        local_unverified=Count("id", filter=Q(cbs_disbursement_status="LOCAL",local_funding_posting__isnull=True)),
        local_unverified_capital=Sum("principal", filter=Q(cbs_disbursement_status="LOCAL",local_funding_posting__isnull=True), default=0),
        local_verified=Count("id", filter=Q(cbs_disbursement_status="LOCAL",local_funding_posting__isnull=False)),
        loans=Count("id"), active=Count("id", filter=Q(status=Loan.Status.ACTIVE)),
    ):
        currency = row["application__currency"]
        balances.append({"currency": currency, "disbursed": row["disbursed_principal"], "imported_loans": row["imported"],
                         "local_funding_pending":row["local_unverified"],"local_pending_principal":row["local_unverified_capital"],
                         "local_funding_reconciled":row["local_verified"],
                         "outstanding": remaining_by_currency.get(currency, 0), "active": row["active"], "loans": row["loans"]})
    from .performance import portfolio_cohorts

    return {
        "cohorts": portfolio_cohorts(loan_qs),
        "loss_register": loss_register,
        "balances_by_currency": balances,
        "active_loans": sum(row["active"] for row in balances),
        "total_loans": sum(row["loans"] for row in balances),
        "disbursed_total": None if len(balances) > 1 else sum(row["disbursed"] for row in balances),
        "outstanding": None if len(balances) > 1 else sum(row["outstanding"] for row in balances),
        "overdue_installments": installment_qs.filter(
            status=Installment.Status.OVERDUE, total_due__gt=F("amount_paid"),
        ).count(),
    }


def client_kpis(client_qs, params=None):
    """Répartition et acquisition de la clientèle."""
    date_from = _param(params, "date_from")
    date_to = _param(params, "date_to")
    if date_from or date_to:
        period_qs = client_qs
        if date_from:
            period_qs = period_qs.filter(created_at__date__gte=date_from)
        if date_to:
            period_qs = period_qs.filter(created_at__date__lte=date_to)
        new_in_period = period_qs.count()
        new_label = "period"
    else:
        first_of_month = date.today().replace(day=1)
        new_in_period = client_qs.filter(
            created_at__date__gte=first_of_month
        ).count()
        new_label = "month"
    by_type = list(
        client_qs.values("client_type")
        .annotate(count=Count("id"))
        .order_by("-count")
    )
    return {
        "total": client_qs.count(),
        "by_type": by_type,
        "new_this_month": new_in_period,
        "new_period_label": new_label,
    }


def par_kpis(case_qs):
    """Répartition du portefeuille à risque + signaux opérationnels."""
    from apps.collections.models import PaymentPromise

    today = timezone.localdate()
    open_cases = case_qs.exclude(stage=CollectionCase.Stage.CLOSED)
    followups_due = open_cases.filter(
        next_action_date__isnull=False,
        next_action_date__lte=today,
    ).count()
    broken_promises = PaymentPromise.all_tenants.filter(
        case__in=open_cases,
        status=PaymentPromise.Status.BROKEN,
        promised_date__gte=today - timedelta(days=30),
    ).count()
    pending_promises = PaymentPromise.all_tenants.filter(
        case__in=open_cases,
        status=PaymentPromise.Status.PENDING,
    ).count()
    overdue = list(open_cases.values(currency=F("loan__application__currency")).order_by("currency")
                   .annotate(amount=Sum("overdue_amount")))
    return {
        "by_par_class": list(
            open_cases.values("par_class", currency=F("loan__application__currency"))
            .annotate(count=Count("id"), amount=Sum("overdue_amount"))
            .order_by("par_class")
        ),
        "by_stage": list(
            open_cases.values("stage", currency=F("loan__application__currency"))
            .annotate(count=Count("id"), amount=Sum("overdue_amount"))
            .order_by("stage")
        ),
        "open_cases": open_cases.count(),
        "overdue_by_currency": overdue,
        "total_overdue": overdue[0]["amount"] if len(overdue) == 1 else (None if overdue else 0),
        "followups_due": followups_due,
        "pending_promises": pending_promises,
        "broken_promises_30d": broken_promises,
    }


def guarantee_kpis(guarantee_qs):
    active = Q(status=Guarantee.Status.ACTIVE)
    known_currency = ~Q(valuation_currency="")
    rows = list(guarantee_qs.values(currency=F("valuation_currency")).order_by("currency").annotate(
        count=Count("pk"), active_count=Count("pk", filter=active),
        total_value=Sum("current_value", filter=known_currency),
        active_value=Sum("current_value", filter=active & known_currency),
    ))
    active_rows = [row for row in rows if row["active_count"]]
    # Les clients historiques peuvent encore consulter le total en devise unique.
    return {
        "count": sum(row["count"] for row in rows),
        "active_count": sum(row["active_count"] for row in rows),
        "total_current_value": rows[0]["total_value"] if len(rows) == 1 else (None if rows else 0),
        "active_value": active_rows[0]["active_value"] if len(active_rows) == 1 else (None if active_rows else 0),
        "by_currency": rows,
    }


def contract_kpis(contract_qs):
    return {
        "generated": contract_qs.filter(
            status=GeneratedContract.Status.GENERATED
        ).count(),
        "signed": contract_qs.filter(
            status=GeneratedContract.Status.SIGNED
        ).count(),
        "total": contract_qs.exclude(
            status=GeneratedContract.Status.CANCELLED
        ).count(),
    }


def workflow_kpis(application_qs, user=None):
    """Tâches et réserves liées aux dossiers du périmètre."""
    app_ids = application_qs.values_list("id", flat=True)
    ct = ContentType.objects.get_for_model(CreditApplication)
    instances = WorkflowInstance.all_tenants.filter(
        content_type=ct,
        object_id__in=app_ids,
        status__in=[
            WorkflowInstance.Status.IN_PROGRESS,
            WorkflowInstance.Status.AWAITING_CONDITIONS,
        ],
    )
    pending_tasks = ApprovalTask.all_tenants.filter(
        instance__in=instances,
        status=ApprovalTask.Status.PENDING,
    )
    now = timezone.now()
    overdue_tasks = pending_tasks.filter(due_at__isnull=False, due_at__lt=now)
    my_pending = 0
    my_overdue = 0
    if user and user.is_authenticated and user.has_perm("workflow.view_approvaltask"):
        from apps.workflow.services import actionable_task_candidates, task_is_actionable
        from apps.common.tenancy import tenant_context

        with tenant_context(user.tenant_id, group=user.is_group_level):
            tasks = list(actionable_task_candidates(pending_tasks, user).select_related("instance", "step__required_group"))
            targets = application_qs.in_bulk(t.instance.object_id for t in tasks)
            for task in tasks:
                if task_is_actionable(task, user, target=targets.get(task.instance.object_id)):
                    my_pending += 1
                    my_overdue += int(task.due_at is not None and task.due_at < now)
    conditions_pending = ApprovalCondition.all_tenants.filter(
        application_id__in=app_ids,
        status__in=[
            ApprovalCondition.Status.PENDING,
            ApprovalCondition.Status.LIFTED,
        ],
    ).count()
    return {
        "pending_tasks": pending_tasks.count(),
        "overdue_tasks": overdue_tasks.count(),
        "my_pending_tasks": my_pending,
        "my_overdue_tasks": my_overdue,
        "conditions_pending": conditions_pending,
    }


def funnel_kpis(application_qs):
    """Tunnel commercial : soumission → décision → mise en place."""
    submitted = application_qs.exclude(
        status__in=[
            CreditApplication.Status.DRAFT,
            CreditApplication.Status.CANCELLED,
        ]
    ).count()
    in_approval = application_qs.filter(
        status=CreditApplication.Status.IN_APPROVAL
    ).count()
    approved = application_qs.filter(status__in=APPROVED_STATUSES).count()
    disbursed = application_qs.filter(status__in=DISBURSED_STATUSES).count()
    rejected = application_qs.filter(
        status=CreditApplication.Status.REJECTED
    ).count()
    returned = application_qs.filter(
        status=CreditApplication.Status.RETURNED
    ).count()
    bank_states = application_qs.aggregate(
        cbs_pending=Count("id", filter=Q(status=CreditApplication.Status.CBS_PENDING)),
        cbs_review=Count("id", filter=Q(status=CreditApplication.Status.CBS_REVIEW)),
        cbs_declined=Count("id", filter=Q(status=CreditApplication.Status.CBS_DECLINED)),
    )
    decided = approved + rejected
    return {
        "submitted": submitted,
        "in_approval": in_approval,
        **bank_states,
        "approved": approved,
        "disbursed": disbursed,
        "rejected": rejected,
        "returned": returned,
        "approval_rate_pct": round((approved / decided) * 100, 1)
        if decided
        else None,
        "disbursement_rate_pct": round((disbursed / approved) * 100, 1)
        if approved
        else None,
    }


def quality_kpis(application_qs, client_qs):
    """Alertes qualité dossier / KYC."""
    kyc_pending = client_qs.filter(kyc_status=Client.KycStatus.PENDING).count()
    kyc_rejected = client_qs.filter(kyc_status=Client.KycStatus.REJECTED).count()
    pipeline = application_qs.filter(
        status__in=[
            CreditApplication.Status.DRAFT,
            CreditApplication.Status.SUBMITTED,
            CreditApplication.Status.IN_APPROVAL,
            CreditApplication.Status.RETURNED,
            CreditApplication.Status.APPROVED,
            CreditApplication.Status.CONTRACT_GENERATED,
            CreditApplication.Status.DISBURSEMENT_PENDING,
        ]
    )
    without_guarantee = (
        pipeline.exclude(guarantees__status=Guarantee.Status.ACTIVE)
        .distinct()
        .count()
    )
    return {
        "kyc_pending": kyc_pending,
        "kyc_rejected": kyc_rejected,
        "pipeline_without_active_guarantee": without_guarantee,
    }


def after_sales_kpis(*, tenant_id=None, user=None, application_qs, params):
    """Compteurs après-vente alignés sur le hub (ouverts / en circuit)."""
    from apps.guarantees.models import (
        DationRequest,
        GuaranteeFormalizationRequest,
        GuaranteeReleaseRequest,
    )

    closed = ("COMPLETED", "CANCELLED", "REJECTED")
    access = _after_sales_module_access(user=user)
    organisation = ("tenant", "country", "zone", "agency")
    operation_filters = {
        FILTER_FIELDS[key]: _param(params, key) for key in organisation if _param(params, key)
    }
    dossier_filters = (set(FILTER_FIELDS) - set(organisation)) | {"gestionnaire", "date_from", "date_to"}
    filter_by_dossier = any(_param(params, key) for key in dossier_filters)

    def _scope(qs):
        if tenant_id:
            qs = qs.filter(tenant_id=tenant_id)
        qs = qs.filter(**operation_filters)
        if filter_by_dossier:
            qs = qs.filter(application_id__in=application_qs.values("pk"))
        if user:
            qs = apply_data_scope(qs, user)
        return qs

    out = {"access": access}
    if access["main_levee"]:
        ml = _scope(GuaranteeReleaseRequest.all_tenants.all())
        out["main_levee"] = {
            "open": ml.exclude(status__in=closed).count(),
            "in_approval": ml.filter(
                status=GuaranteeReleaseRequest.Status.IN_APPROVAL
            ).count(),
        }
    if access["dation"]:
        dt = _scope(DationRequest.all_tenants.all())
        out["dation"] = {
            "open": dt.exclude(status__in=closed).count(),
            "in_approval": dt.filter(
                status=DationRequest.Status.IN_APPROVAL
            ).count(),
        }
    if access["formalisation"]:
        fm = _scope(GuaranteeFormalizationRequest.all_tenants.all())
        out["formalisation"] = {
            "open": fm.exclude(status__in=closed).count(),
            "in_approval": fm.filter(
                status=GuaranteeFormalizationRequest.Status.IN_APPROVAL
            ).count(),
        }
    return out


def cbs_kpis(tenant_id, params=None):
    qs = IntegrationLog.all_tenants.all()
    if tenant_id:
        qs = qs.filter(tenant_id=tenant_id)
    for key in ("tenant", "country", "zone"):
        if value := _param(params, key):
            qs = qs.filter(**{FILTER_FIELDS[key]: value})
    return {
        "failed": qs.filter(status=IntegrationLog.Status.FAILED).count(),
        "pending": qs.filter(status=IntegrationLog.Status.PENDING).count(),
        "retry": qs.filter(status=IntegrationLog.Status.RETRY).count(),
    }


def build_dashboard(tenant_id=None, params=None, user=None):
    """Construit un tableau de bord (filiale si tenant_id fourni, sinon Groupe)."""
    params = params or {}
    applications = CreditApplication.all_tenants.all()
    guarantees = Guarantee.all_tenants.all()
    cases = CollectionCase.all_tenants.exclude(loan__status=Loan.Status.CBS_REVIEW)
    clients = Client.all_tenants.all()
    loans = Loan.all_tenants.exclude(status=Loan.Status.CBS_REVIEW)
    installments = Installment.all_tenants.exclude(loan__status=Loan.Status.CBS_REVIEW)
    contracts = GeneratedContract.all_tenants.all()

    if tenant_id is not None:
        applications = applications.filter(tenant_id=tenant_id)
        guarantees = guarantees.filter(tenant_id=tenant_id)
        cases = cases.filter(tenant_id=tenant_id)
        clients = clients.filter(tenant_id=tenant_id)
        loans = loans.filter(tenant_id=tenant_id)
        installments = installments.filter(tenant_id=tenant_id)
        contracts = contracts.filter(tenant_id=tenant_id)

    for key in ("tenant", "country", "zone"):
        value = _param(params, key)
        if value:
            scope = {FILTER_FIELDS[key]: value}
            guarantees = guarantees.filter(**scope)
            clients = clients.filter(**scope)
    if user and not user.is_group_level:
        guarantees = apply_data_scope(guarantees, user)
        clients = apply_data_scope(clients, user)

    applications = _apply_user_scope(applications, user)
    applications = _apply_filters(applications, params)

    # Cascade des filtres dossiers → objets liés
    app_subq = applications.values("id")
    loans = loans.filter(application_id__in=app_subq)
    installments = installments.filter(loan__application_id__in=app_subq)
    contracts = contracts.filter(application_id__in=app_subq)
    cases = cases.filter(loan__application_id__in=app_subq)

    agency = _param(params, "agency")
    client_type = _param(params, "client_type")
    if agency:
        guarantees = guarantees.filter(
            Q(agency_id=agency) | Q(application_id__in=app_subq)
        )
        clients = clients.filter(agency_id=agency)
    else:
        guarantees = guarantees.filter(
            Q(application_id__in=app_subq) | Q(application__isnull=True)
        )
    if client_type:
        clients = clients.filter(client_type=client_type)
        guarantees = guarantees.filter(client__client_type=client_type)

    if user:
        from apps.collections.access import scoped_collection_cases
        cases = scoped_collection_cases(cases, user)

    originations = applications.exclude(loan__cbs_disbursement_status="IMPORTED")
    credits = credit_kpis(originations)
    if tenant_id is None:
        preferred = settings.GROUP_CONSOLIDATION_CURRENCY
        credits["amounts_by_currency"].sort(key=lambda row: (row["currency"] != preferred, row["currency"]))
    credits["monthly"] = monthly_trend(originations)
    credits["recent"] = (
        recent_applications(originations)
        if user is None or user.has_perm("credits.view_creditapplication")
        else []
    )
    credits["funnel"] = funnel_kpis(originations)

    include_cbs = bool(
        user
        and (
            getattr(user, "is_superuser", False)
            or user.has_perm("corebanking.view_integrationlog")
        )
    )

    payload = {
        "scope": "FILIALE" if tenant_id else "GROUPE",
        "filters_applied": {
            k: _param(params, k)
            for k in (
                "tenant",
                "country",
                "zone",
                "date_from",
                "date_to",
                "agency",
                "gestionnaire",
                "owner",
                "created_by",
                "status",
                "product",
                "product_category",
                "client_type",
                "currency",
                "risk_level",
            )
            if _param(params, k)
        },
        "credits": credits,
        "portfolio": portfolio_kpis(loans, installments),
        "clients": client_kpis(clients, params),
        "guarantees": guarantee_kpis(guarantees),
        "contracts": contract_kpis(contracts),
        "workflow": workflow_kpis(applications, user=user),
        "risk": par_kpis(cases),
        "quality": quality_kpis(applications, clients),
        "after_sales": after_sales_kpis(
            tenant_id=tenant_id, user=user, application_qs=applications, params=params
        ),
    }
    if include_cbs:
        payload["cbs"] = cbs_kpis(tenant_id, params)
    return payload


def build_group_breakdown(params, dimension="tenant"):
    """Décomposition consolidée Groupe selon un axe (drill-down)."""
    field = FILTER_FIELDS.get(dimension, "tenant_id")
    qs = _apply_filters(CreditApplication.all_tenants.exclude(loan__cbs_disbursement_status="IMPORTED"), params)
    dimensions = ["currency"] if field == "currency" else [field, "currency"]
    return list(qs.values(*dimensions).annotate(
            count=Count("id"),
            amount_requested=Sum("amount_requested"),
            amount_approved=Sum(
                "amount_approved", filter=Q(status__in=APPROVED_STATUSES)
            ),
        ).order_by("-count", *dimensions))


_CLOSED_PROCESS = ("COMPLETED", "CANCELLED", "REJECTED")


def _after_sales_module_access(*, user) -> dict[str, bool]:
    """Aligné sur PERM_RELEASES / DATIONS / FORMALIZATIONS / COLLECTIONS du front."""
    if user is None or getattr(user, "is_superuser", False):
        return {
            "main_levee": True,
            "dation": True,
            "formalisation": True,
            "collection": True,
        }

    def _any(*codes: str) -> bool:
        return any(user.has_perm(c) for c in codes)

    return {
        "main_levee": _any(
            "guarantees.view_guaranteereleaserequest",
            "guarantees.initiate_guaranteereleaserequest",
        ),
        "dation": _any(
            "guarantees.view_dationrequest",
            "guarantees.initiate_dationrequest",
        ),
        "formalisation": _any(
            "guarantees.view_guaranteeformalizationrequest",
            "guarantees.initiate_guaranteeformalizationrequest",
        ),
        "collection": _any("collections.view_collectioncase"),
    }


def build_after_sales_hub(*, tenant_id=None, user=None) -> dict:
    """Synthèse après-vente : ML, dation, formalisation, recouvrement."""
    from apps.collections.models import PaymentPromise
    from apps.guarantees.models import (
        DationRequest,
        GuaranteeFormalizationRequest,
        GuaranteeReleaseRequest,
    )

    today = timezone.localdate()
    access = _after_sales_module_access(user=user)

    def _scope(qs):
        if tenant_id:
            qs = qs.filter(tenant_id=tenant_id)
        if user is not None and getattr(user, "is_authenticated", False) is True and qs.model is not CollectionCase:
            qs = apply_data_scope(qs, user)
        return qs

    modules: dict = {}
    recent: list[dict] = []

    def _push(kind, path_prefix, qs):
        for obj in qs.order_by("-updated_at")[:5]:
            client = None
            if kind in ("MAIN_LEVEE", "FORMALISATION"):
                g = getattr(obj, "guarantee", None)
                client = getattr(g, "client", None) if g else None
            elif kind == "DATION":
                client = getattr(obj, "client", None)
            elif kind == "COLLECTION":
                app = getattr(getattr(obj, "loan", None), "application", None)
                client = getattr(app, "client", None) if app else None
            recent.append(
                {
                    "kind": kind,
                    "id": str(obj.id),
                    "reference": getattr(obj, "reference", "") or "",
                    "status": getattr(obj, "status", None)
                    or getattr(obj, "stage", ""),
                    "status_display": (
                        obj.get_status_display()
                        if hasattr(obj, "get_status_display")
                        else (
                            obj.get_stage_display()
                            if hasattr(obj, "get_stage_display")
                            else ""
                        )
                    ),
                    "client_name": client.display_name if client else "—",
                    "detail_path": f"{path_prefix}/{obj.id}",
                    "updated_at": (
                        obj.updated_at.isoformat()
                        if getattr(obj, "updated_at", None)
                        else None
                    ),
                }
            )

    if access["main_levee"]:
        ml = _scope(GuaranteeReleaseRequest.all_tenants.all())
        ml_open = ml.exclude(status__in=_CLOSED_PROCESS)
        modules["main_levee"] = {
            "open": ml_open.count(),
            "in_approval": ml.filter(
                status=GuaranteeReleaseRequest.Status.IN_APPROVAL
            ).count(),
            "total": ml.count(),
        }
        _push(
            "MAIN_LEVEE",
            "/mains-levees",
            ml_open.select_related("guarantee__client"),
        )

    if access["dation"]:
        dation = _scope(DationRequest.all_tenants.all())
        dation_open = dation.exclude(status__in=_CLOSED_PROCESS)
        modules["dation"] = {
            "open": dation_open.count(),
            "in_approval": dation.filter(
                status=DationRequest.Status.IN_APPROVAL
            ).count(),
            "total": dation.count(),
        }
        _push("DATION", "/dations", dation_open.select_related("client"))

    if access["formalisation"]:
        formz = _scope(GuaranteeFormalizationRequest.all_tenants.all())
        form_open = formz.exclude(status__in=_CLOSED_PROCESS)
        modules["formalisation"] = {
            "open": form_open.count(),
            "in_approval": formz.filter(
                status=GuaranteeFormalizationRequest.Status.IN_APPROVAL
            ).count(),
            "total": formz.count(),
        }
        _push(
            "FORMALISATION",
            "/formalisations",
            form_open.select_related("guarantee__client"),
        )

    if access["collection"]:
        cases = _scope(CollectionCase.all_tenants.exclude(loan__status=Loan.Status.CBS_REVIEW))
        if user is not None and getattr(user, "is_authenticated", False) is True:
            from apps.collections.access import scoped_collection_cases

            cases = scoped_collection_cases(cases, user)
        cases = cases.exclude(stage=CollectionCase.Stage.CLOSED)
        followups = cases.filter(
            next_action_date__isnull=False,
            next_action_date__lte=today,
        ).count()
        broken = PaymentPromise.all_tenants.filter(
            case__in=cases,
            status=PaymentPromise.Status.BROKEN,
            promised_date__gte=today - timedelta(days=30),
        ).count()
        modules["collection"] = {
            "open": cases.count(),
            "followups_due": followups,
            "broken_promises_30d": broken,
            "unassigned": cases.filter(assigned_to__isnull=True).count(),
        }
        _push(
            "COLLECTION",
            "/recouvrement",
            cases.select_related("loan__application__client"),
        )

    recent.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    recent = recent[:12]

    return {
        "modules": modules,
        "recent": recent,
        "as_of": today.isoformat(),
    }
