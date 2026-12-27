"""
Logique métier du moteur de workflow (démarrage, décisions, réserves).
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db import transaction, models
from django.utils import timezone

from .models import (
    ApprovalCondition,
    ApprovalStep,
    ApprovalTask,
    WorkflowDefinition,
    WorkflowInstance,
)


class WorkflowError(Exception):
    """Erreur métier du moteur de workflow."""


def get_active_definition(tenant_id, target_type):
    return (
        WorkflowDefinition.all_tenants.filter(
            tenant_id=tenant_id, target_type=target_type, is_active=True
        )
        .order_by("-version")
        .first()
    )


def select_definition(
    tenant_id,
    target_type,
    amount,
    risk_level=None,
    product=None,
    currency=None,
):
    """Choisit le circuit adapté au dossier parmi les circuits actifs.

    Critères de matching (tous optionnels, combinables) :
    - tranche de montant du circuit (min/max)
    - produit précis ou famille de produits
    - au moins une étape applicable au couple (montant, risque)

    Priorité si plusieurs circuits matchent :
    1. spécificité (montant+produit > produit > famille > montant > générique)
    2. dernière version du même code ; les codes concurrents sont signalés
    """
    definitions = list(
        WorkflowDefinition.all_tenants.filter(
            tenant_id=tenant_id, target_type=target_type, is_active=True
        )
        .select_related("product", "product_category", "tenant")
        .prefetch_related("steps")
        .order_by("-version")
    )
    candidates = []
    for definition in definitions:
        if target_type == WorkflowDefinition.TargetType.CREDIT and not definition.matches_credit_currency(currency or getattr(product, "currency", None)):
            continue
        if not definition.matches(amount, product=product):
            continue
        if not _applicable_steps(definition, amount, risk_level):
            continue
        candidates.append(definition)
    if not candidates:
        return None
    rank = max(d.specificity_score() for d in candidates)
    finalists = [d for d in candidates if d.specificity_score() == rank]
    codes = sorted({d.code for d in finalists})
    if len(codes) > 1:
        raise WorkflowError(f"Circuits de même priorité pour ce dossier ({', '.join(codes)}). Précisez leurs critères.")
    return max(finalists, key=lambda d: d.version)


def assert_distinct_routing(definition):
    """Deux codes actifs de même priorité ne peuvent couvrir la même tranche."""
    overlaps = WorkflowDefinition.all_tenants.filter(
        tenant_id=definition.tenant_id, target_type=definition.target_type, is_active=True,
        product_id=definition.product_id,
    ).exclude(code=definition.code)
    if not definition.product_id:
        overlaps = overlaps.filter(product_category_id=definition.product_category_id)
    if definition.min_amount is not None:
        overlaps = overlaps.filter(models.Q(max_amount__isnull=True) | models.Q(max_amount__gte=definition.min_amount))
    if definition.max_amount is not None:
        overlaps = overlaps.filter(models.Q(min_amount__isnull=True) | models.Q(min_amount__lte=definition.max_amount))
    for other in overlaps:
        if other.specificity_score() == definition.specificity_score():
            raise WorkflowError(f"Le circuit actif {other} couvre la même cible avec la même priorité. Ajustez les bornes ou le produit.")


def definition_is_used(definition):
    """Indique si le circuit a déjà servi pour au moins un dossier."""
    return WorkflowInstance.all_tenants.filter(tenant_id=definition.tenant_id, definition=definition).exists()


def ensure_definition_editable(definition):
    """Bloque la modification structurelle d'un circuit déjà utilisé."""
    if definition_is_used(definition):
        raise WorkflowError(
            "Ce circuit a déjà été utilisé dans des dossiers. "
            "Créez une nouvelle version pour ajouter, modifier ou supprimer "
            "des étapes."
        )


def _applicable_steps(definition, amount, risk_level):
    steps = definition.steps.order_by("order")
    return [s for s in steps if s.applies_to(amount, risk_level)]


def assert_workflow_structure(definition, steps=None):
    steps = list(steps if steps is not None else definition.steps.all())
    if any(step.sla_mode == "BUSINESS" for step in steps):
        if not definition.business_calendar_id:
            raise WorkflowError("Le circuit nécessite un calendrier pour les délais ouvrés.")
        calendar = definition.business_calendar
        if calendar.tenant_id != definition.tenant_id or not calendar.is_active:
            raise WorkflowError("Le calendrier doit être actif et appartenir à la filiale du circuit.")
        from .calendars import capture_calendar
        try:
            capture_calendar(calendar)
        except (ValueError, TypeError) as exc:
            raise WorkflowError(str(exc))
    if definition.execution_mode != "EXPLICIT_MODE":
        return
    for index, left in enumerate(steps):
        for right in steps[index + 1:]:
            if left.order != right.order or left.mode == right.mode == "PARALLEL":
                continue
            lower = max(value for value in [Decimal("0"), definition.min_amount, left.min_amount, right.min_amount] if value is not None)
            uppers = [value for value in [definition.max_amount, left.max_amount, right.max_amount] if value is not None]
            if not uppers or lower <= min(uppers):
                raise WorkflowError(f"L'ordre {left.order} contient des étapes simultanées : elles doivent toutes être parallèles, ou avoir des tranches de montant disjointes.")


# Plus petit écart de montant distinguable : sert à exprimer « juste au-dessus
# du plafond d'une étape », les montants étant stockés à deux décimales.
DECISION_GAP_EPSILON = Decimal("0.01")


def compute_decision_gaps(definition, steps=None):
    """Tranches de montant qu'aucune étape décisionnelle ne couvre.

    Un dossier tombant dans une telle tranche est approuvé sur les seuls avis
    consultatifs : aucun décideur n'intervient formellement. Le circuit
    fonctionne, mais la gouvernance est absente — d'où ce diagnostic.

    Seules les étapes décisionnelles inconditionnelles en risque sont retenues :
    une étape soumise à un `min_risk_level` ne peut pas garantir qu'un décideur
    intervienne pour les dossiers moins risqués.

    Retourne une liste de tuples ``(borne_basse, borne_haute_incluse_ou_None)``.
    `steps` permet de réutiliser un prefetch et d'éviter une requête.
    """
    steps = list(definition.steps.all() if steps is None else steps)
    if not steps:
        # Circuit sans étape : en cours de création, rien à diagnostiquer.
        return []

    deciders = [
        s
        for s in steps
        if s.step_kind == ApprovalStep.StepKind.DECISIONAL
        and s.min_risk_level in (None, 0)
    ]

    # L'applicabilité d'une étape ne change qu'en deux points : à son
    # `min_amount` (elle devient applicable) et juste après son `max_amount`
    # (elle cesse de l'être). Ces bornes découpent l'axe des montants en
    # tranches sur lesquelles l'ensemble des étapes applicables est constant.
    floor = max(Decimal("0"), definition.min_amount or Decimal("0"))
    ceiling = definition.max_amount
    breakpoints = {floor}
    for step in steps:
        if step.min_amount is not None and step.min_amount > floor and (ceiling is None or step.min_amount <= ceiling):
            breakpoints.add(step.min_amount)
        if step.max_amount is not None and step.max_amount + DECISION_GAP_EPSILON > floor and (ceiling is None or step.max_amount + DECISION_GAP_EPSILON <= ceiling):
            breakpoints.add(step.max_amount + DECISION_GAP_EPSILON)
    ordered = sorted(breakpoints)

    gaps = []
    for index, low in enumerate(ordered):
        next_low = ordered[index + 1] if index + 1 < len(ordered) else None
        if any(d.applies_to(low, None) for d in deciders):
            continue
        high = ceiling if next_low is None else next_low - DECISION_GAP_EPSILON
        # Fusionne avec la tranche précédente si elles se touchent, pour ne pas
        # présenter à l'administrateur un trou unique découpé en morceaux.
        previous = gaps[-1] if gaps else None
        contiguous = (
            previous is not None
            and previous[1] is not None
            and previous[1] + DECISION_GAP_EPSILON == low
        )
        if contiguous:
            previous[1] = high
        else:
            gaps.append([low, high])

    return [(low, high) for low, high in gaps]


def _format_amount(value):
    return f"{value:,.2f}".replace(",", " ")


def format_decision_gaps(gaps):
    """Rend les tranches non couvertes lisibles pour un administrateur."""
    parts = []
    for low, high in gaps:
        if high is None:
            parts.append(f"à partir de {_format_amount(low)}")
        else:
            parts.append(f"de {_format_amount(low)} à {_format_amount(high)}")
    return ", ".join(parts)


def assert_decision_coverage(definition, steps=None):
    """Refuse un circuit laissant une tranche de montant sans décideur."""
    steps = list(definition.steps.all() if steps is None else steps)
    if not steps:
        raise WorkflowError("Ajoutez au moins une étape décisionnelle avant d'activer ce circuit.")
    gaps = compute_decision_gaps(definition, steps=steps)
    if gaps:
        raise WorkflowError(
            "Ce circuit laisse des montants sans étape décisionnelle "
            f"({format_decision_gaps(gaps)}) : les dossiers concernés seraient "
            "approuvés sur de simples avis consultatifs. Passez une étape en "
            "« Décisionnelle » ou ajustez les seuils."
        )


def _get_credit_application(instance):
    target = instance.target
    if target is None:
        return None
    from apps.credits.models import CreditApplication

    return target if isinstance(target, CreditApplication) else None


def latest_credit_cycle(application):
    """Le cycle le plus récent porte les réserves jusqu'à la mise en place."""
    content_type = ContentType.objects.get_for_model(application.__class__)
    return (
        WorkflowInstance.all_tenants.filter(
            content_type=content_type,
            object_id=application.pk,
            tenant_id=application.tenant_id,
        )
        .order_by("-created_at", "-pk")
        .first()
    )


def _pending_conditions_exist(application, instance=None, *, stages=(ApprovalCondition.Stage.APPROVAL,)):
    """Réserves non validées rattachées au cycle d'approbation actif.

    On ne considère que les réserves du cycle en cours : celles d'un cycle
    abandonné (dossier renvoyé puis re-soumis, soumission annulée) ne doivent
    pas bloquer le nouveau circuit.
    """
    instance = instance or latest_credit_cycle(application)
    if instance is None or instance.status not in {
        WorkflowInstance.Status.IN_PROGRESS,
        WorkflowInstance.Status.AWAITING_CONDITIONS,
        WorkflowInstance.Status.APPROVED,
    }:
        return False
    if instance.status == WorkflowInstance.Status.APPROVED and application.status in ("DRAFT", "RETURNED", "CANCELLED"):
        return False
    return ApprovalCondition.objects.filter(application=application, task__instance=instance, stage__in=stages).exclude(
        status=ApprovalCondition.Status.VALIDATED
    ).exists()


def _create_conditions(task, application, user, reserves):
    now = timezone.now()
    for reserve in reserves:
        ApprovalCondition.objects.create(
            tenant_id=application.tenant_id,
            application=application,
            task=task,
            description=reserve["description"],
            stage=reserve.get("stage", ApprovalCondition.Stage.APPROVAL),
            responsible_id=application.submitted_by_id or application.created_by_id,
            due_date=reserve.get("due_date"),
            expected_evidence=reserve.get("expected_evidence", ""),
            evidence_required=reserve.get("evidence_required", bool(reserve.get("expected_evidence"))),
            issued_by=user,
            issued_at=now,
        )


@transaction.atomic
def start_workflow(target, amount, risk_level=None, definition=None, target_type=None):
    """Démarre un circuit d'approbation pour l'objet cible."""
    tenant_id = target.tenant_id
    if target_type is None:
        if definition is not None:
            target_type = definition.target_type
        else:
            target_type = WorkflowDefinition.TargetType.CREDIT
    product = None
    if target_type == WorkflowDefinition.TargetType.CREDIT:
        product = getattr(target, "product", None)
    if definition is None:
        definition = select_definition(
            tenant_id,
            target_type,
            amount,
            risk_level,
            product=product,
            currency=getattr(target, "currency", None),
        )
    if definition is None:
        # On distingue « aucun circuit actif » de « aucun circuit ne couvre le
        # montant / produit » pour guider le paramétrage.
        has_active = WorkflowDefinition.all_tenants.filter(
            tenant_id=tenant_id,
            target_type=target_type,
            is_active=True,
        ).exists()
        label = dict(WorkflowDefinition.TargetType.choices).get(
            target_type, target_type
        )
        if not has_active:
            raise WorkflowError(
                f"Aucun circuit d'approbation actif ({label}) pour cette filiale."
            )
        raise WorkflowError(
            f"Aucun circuit d'approbation ({label}) ne couvre ce dossier "
            "(montant, devise ou produit). Vérifiez les critères des circuits "
            "configurés."
        )

    # Le même verrou protège l'édition structurelle et le premier démarrage.
    definition = WorkflowDefinition.all_tenants.select_for_update().get(pk=definition.pk, tenant_id=tenant_id)
    if target_type == WorkflowDefinition.TargetType.CREDIT and not definition.matches_credit_currency(target.currency):
        raise WorkflowError("La devise du dossier ne correspond pas à celle du circuit de crédit.")
    if definition.target_type != target_type or not definition.is_active or not definition.matches(amount, product):
        raise WorkflowError("Ce circuit n'est plus applicable. Relancez la soumission.")
    assert_workflow_structure(definition)
    from .calendars import capture_calendar
    try:
        calendar_snapshot = capture_calendar(definition.business_calendar)
    except (ValueError, TypeError) as exc:
        raise WorkflowError(str(exc))
    steps = _applicable_steps(definition, amount, risk_level)
    if not steps:
        raise WorkflowError("Aucune étape applicable pour ce dossier.")
    if not any(step.step_kind == ApprovalStep.StepKind.DECISIONAL for step in steps):
        raise WorkflowError("Ce dossier ne dispose d'aucune étape décisionnelle applicable. Complétez le circuit.")

    instance = WorkflowInstance.objects.create(
        definition=definition,
        content_type=ContentType.objects.get_for_model(target.__class__),
        object_id=target.pk,
        amount=amount,
        risk_level=risk_level,
        status=WorkflowInstance.Status.IN_PROGRESS,
        current_order=steps[0].order,
        calendar_snapshot=calendar_snapshot,
    )
    _open_tasks_for_order(instance, steps, steps[0].order)
    return instance


def _run_process_completion(complete_fn, target):
    """Clôture métier après approbation.

    Un refus ProcessError laisse le dossier APPROVED (acte manquant, etc.).
    Un échec CBS (statut BLOCKED) annule la finalisation du circuit : l'appelant
    est dans une transaction, le rollback remet la tâche en attente.
    """
    from apps.guarantees.models import (
        DationRequest,
        GuaranteeReleaseRequest,
    )
    from apps.guarantees.process_services import ProcessError

    try:
        complete_fn(target)
    except ProcessError:
        return
    target.refresh_from_db()
    blocked = (
        DationRequest.Status.BLOCKED,
        GuaranteeReleaseRequest.Status.BLOCKED,
    )
    if target.status in blocked:
        from apps.guarantees.process_services import cbs_block_message

        raise WorkflowError(cbs_block_message(target))


def _sync_target_status(instance):
    """Répercute l'état du circuit sur l'objet cible."""
    target = instance.target
    if target is None:
        return
    from apps.credits.models import CreditApplication
    from apps.guarantees.formalization_services import complete_formalization_request
    from apps.guarantees.models import (
        DationRequest,
        GuaranteeFormalizationRequest,
        GuaranteeReleaseRequest,
    )
    from apps.guarantees.process_services import (
        complete_dation_request,
        complete_release_request,
    )

    if isinstance(target, CreditApplication):
        mapping = {
            WorkflowInstance.Status.APPROVED: CreditApplication.Status.APPROVED,
            WorkflowInstance.Status.REJECTED: CreditApplication.Status.REJECTED,
            WorkflowInstance.Status.RETURNED: CreditApplication.Status.RETURNED,
        }
        new_status = mapping.get(instance.status)
        if new_status:
            target.status = new_status
            if new_status == CreditApplication.Status.APPROVED:
                target.decision_date = timezone.now().date()
                target.amount_approved = instance.amount
                if target.interest_rate is None:
                    target.interest_rate = target.product.interest_rate
            target.save()
            if new_status == CreditApplication.Status.APPROVED:
                from apps.credits.governance import freeze_approval

                freeze_approval(target)
        return

    if isinstance(target, GuaranteeReleaseRequest):
        mapping = {
            WorkflowInstance.Status.REJECTED: GuaranteeReleaseRequest.Status.REJECTED,
            WorkflowInstance.Status.RETURNED: GuaranteeReleaseRequest.Status.RETURNED,
        }
        if instance.status == WorkflowInstance.Status.APPROVED:
            target.status = GuaranteeReleaseRequest.Status.APPROVED
            target.save(update_fields=["status", "updated_at"])
            # Clôture uniquement si l'acte signé est déjà déposé (règle A).
            if target.has_signed_acte():
                _run_process_completion(complete_release_request, target)
            return
        new_status = mapping.get(instance.status)
        if new_status:
            target.status = new_status
            target.save(update_fields=["status", "updated_at"])
        return

    if isinstance(target, DationRequest):
        mapping = {
            WorkflowInstance.Status.REJECTED: DationRequest.Status.REJECTED,
            WorkflowInstance.Status.RETURNED: DationRequest.Status.RETURNED,
        }
        if instance.status == WorkflowInstance.Status.APPROVED:
            target.status = DationRequest.Status.APPROVED
            target.save(update_fields=["status", "updated_at"])
            _run_process_completion(complete_dation_request, target)
            return
        new_status = mapping.get(instance.status)
        if new_status:
            target.status = new_status
            target.save(update_fields=["status", "updated_at"])
        return

    if isinstance(target, GuaranteeFormalizationRequest):
        mapping = {
            WorkflowInstance.Status.REJECTED: (
                GuaranteeFormalizationRequest.Status.REJECTED
            ),
            WorkflowInstance.Status.RETURNED: (
                GuaranteeFormalizationRequest.Status.RETURNED
            ),
        }
        if instance.status == WorkflowInstance.Status.APPROVED:
            target.status = GuaranteeFormalizationRequest.Status.APPROVED
            target.save(update_fields=["status", "updated_at"])
            from apps.guarantees.process_services import ProcessError

            try:
                complete_formalization_request(target)
            except ProcessError:
                # Étape juridique incomplète : le dossier reste APPROVED.
                pass
            return
        new_status = mapping.get(instance.status)
        if new_status:
            target.status = new_status
            target.save(update_fields=["status", "updated_at"])
        return


def _apply_proposed_amount(instance, proposed_amount):
    if proposed_amount <= 0:
        raise WorkflowError("Le montant proposé doit être strictement positif.")
    if proposed_amount > instance.amount and instance.tasks.filter(status="APPROVED", step__step_kind="DECISIONAL").exists():
        raise WorkflowError("Une augmentation après décision exige un retour et un nouveau circuit d'approbation.")
    target = instance.target
    if target is not None and hasattr(target, "amount_proposed"):
        target.amount_proposed = proposed_amount
        update_fields = ["amount_proposed"]
        if hasattr(target, "updated_at"):
            update_fields.append("updated_at")
        target.save(update_fields=update_fields)
    # Les étapes suivantes (tranches de montant) suivent le montant proposé.
    instance.amount = proposed_amount
    instance.save(update_fields=["amount", "updated_at"])
    if target is not None:
        from apps.credits.analysis_validation import refresh_reference_analysis

        refresh_reference_analysis(target)


def _revise_credit_decision(task, application, amount, user, comment, opinion, reserves, authority_exception):
    """Rejoue les contrôles sur le montant révisé avant de compter un vote."""
    from apps.credits.analysis_validation import assert_analysis_ready_for_submission
    from apps.credits.eligibility import assert_configured_rules
    from apps.credits.exposure import assert_exposure
    from apps.credits.instruction_policy import assert_policy_submit_gates
    from apps.credits.risk import risk_level_from_analysis

    instance = task.instance
    product = application.product
    if product.amount_min is not None and amount < product.amount_min:
        raise WorkflowError("Le montant proposé est inférieur au minimum du produit.")
    if product.amount_max is not None and amount > product.amount_max:
        raise WorkflowError("Le montant proposé dépasse le maximum du produit.")
    prior_amount = instance.amount
    _apply_proposed_amount(instance, amount)
    reference = assert_analysis_ready_for_submission(application)
    assert_configured_rules(application, "SUBMIT")
    assert_exposure(application, "SUBMIT")
    assert_policy_submit_gates(application)
    risk = risk_level_from_analysis(reference) or instance.risk_level
    selected = select_definition(
        application.tenant_id, WorkflowDefinition.TargetType.CREDIT, amount, risk, product=product, currency=application.currency,
    )
    if selected is None:
        raise WorkflowError("Aucun circuit de crédit ne couvre le montant proposé.")

    steps = _applicable_steps(selected, amount, risk)
    if not any(step.step_kind == ApprovalStep.StepKind.DECISIONAL for step in steps):
        raise WorkflowError("Le montant proposé ne dispose d'aucune étape décisionnelle.")
    prior_steps = _applicable_steps(instance.definition, prior_amount, instance.risk_level)
    previous_or_current = {step.pk for step in prior_steps if step.order <= instance.current_order}
    required = {step.pk for step in steps if step.order <= instance.current_order}
    if application.risk_level != risk:
        application.risk_level = risk
        application.save(update_fields=["risk_level", "updated_at"])
    if selected.pk == instance.definition_id and previous_or_current == required:
        if risk != instance.risk_level:
            instance.risk_level = risk
            instance.save(update_fields=["risk_level", "updated_at"])
        return None

    # Le nouvel ordre a ses propres avis et votes. Garder la proposition et
    # l'ancien montant sur le cycle historique sans y enregistrer un accord.
    from apps.credits.governance import snapshot
    task.proposed_amount = amount
    task.acted_by = user
    task.acted_at = timezone.now()
    task.status = ApprovalTask.Status.RETURNED
    task.opinion = opinion
    task.decision_comment = f"Réorientation vers le circuit « {selected.name} » pour {amount}. {comment}".strip()
    if opinion == ApprovalTask.Opinion.FAVORABLE_SOUS_RESERVE:
        _create_conditions(task, application, user, reserves)
    task.decision_snapshot = snapshot(application)
    if authority_exception:
        task.decision_snapshot["authority_exception"] = authority_exception
    task.save()
    instance.tasks.filter(status=ApprovalTask.Status.PENDING).update(status=ApprovalTask.Status.SKIPPED)
    instance.status = WorkflowInstance.Status.RETURNED
    instance.amount = prior_amount
    instance.save(update_fields=["status", "amount", "updated_at"])
    replacement = start_workflow(application, amount, risk, definition=selected)
    from apps.audit.events import log_workflow_event
    log_workflow_event(application, "REROUTED", detail=task.decision_comment, user=user)
    return replacement


def step_requires_group_committee(step):
    """Une étape réservée au comité Groupe ne peut pas être assurée au titre de l'administration locale."""
    from apps.accounts.capabilities import GROUP_CREDIT_COMMITTEE, group_has_capability
    from apps.accounts.services import GROUP_CREDIT_COMMITTEE_DJANGO_GROUP

    group = step.required_group
    return group is not None and (
        group.name == GROUP_CREDIT_COMMITTEE_DJANGO_GROUP
        or getattr(getattr(group, "tenant_role", None), "pack_code", None) == GROUP_CREDIT_COMMITTEE
        or group_has_capability(group, GROUP_CREDIT_COMMITTEE)
    )


def applicable_delegations(step, application, amount):
    """Mandats actifs pour la tâche, son périmètre et sa devise."""
    from django.db.models import Q
    from apps.accounts.models import Delegation

    today = timezone.localdate()

    grants = Delegation.objects.filter(
        is_active=True, delegator__is_active=True, delegator__groups=step.required_group_id,
        start_date__lte=today, end_date__gte=today,
    ).filter(Q(approval_required=False) | Q(approved_by__isnull=False)).filter(
        Q(step_kind="") | Q(step_kind=step.step_kind)
    )
    if application is None:
        grants = grants.filter(product__isnull=True, agency__isnull=True)
    else:
        grants = grants.filter(Q(product__isnull=True) | Q(product_id=application.product_id)).filter(
            Q(agency__isnull=True) | Q(agency_id=application.agency_id)
        ).filter(
            Q(max_amount__isnull=True) | Q(product__currency=application.currency)
            | Q(product__isnull=True, delegator__tenant__currency=application.currency)
        )
    if amount is None:
        return grants.filter(max_amount__isnull=True)
    return grants.filter(Q(max_amount__isnull=True) | Q(max_amount__gte=amount))


def user_can_act(user, step, application=None, amount=None):
    """Indique si l'utilisateur est habilité à décider sur cette étape.

    Prend en compte les délégations actives : le délégataire peut agir si
    le délégant appartient au groupe requis par l'étape.

    Comité de crédit groupe : un utilisateur Groupe membre du groupe
    transverse peut statuer sur les étapes « Comité de crédit groupe »
    même si le ``required_group`` est le TenantRole de la filiale.
    """
    if not (user and user.is_authenticated):
        return False
    if not user.is_active:
        return False
    if user.is_superuser:
        return True
    from apps.accounts.capabilities import (
        GROUP_CREDIT_COMMITTEE, group_has_capability, is_tenant_administrator, user_has_capability,
    )

    if (
        is_tenant_administrator(user)
        and not user.is_group_level
        and user.tenant_id == step.tenant_id
        and not step_requires_group_committee(step)
    ):
        return True
    if not user.is_group_level and user.tenant_id != step.tenant_id:
        return False
    if application is not None and application.agency_id and not user.is_group_level:
        from apps.common.access import apply_data_scope
        from apps.credits.models import CreditApplication

        if not apply_data_scope(CreditApplication.all_tenants.filter(pk=application.pk), user).exists():
            return False
    if step.required_group_id is None:
        return False
    if user.groups.filter(pk=step.required_group_id).exists():
        return True
    if applicable_delegations(step, application, amount).filter(delegate=user).exists():
        return True

    if (
        getattr(user, "is_group_level", False)
        and group_has_capability(getattr(step, "required_group", None), GROUP_CREDIT_COMMITTEE)
        and user_has_capability(user, GROUP_CREDIT_COMMITTEE)
    ):
        return True

    # Admin Groupe (staff) conserve la capacité transverse de supervision.
    if getattr(user, "is_group_level", False) and user.is_staff:
        return True
    return False


def is_credit_committee_step(step) -> bool:
    """Étape dont le rôle habilité est un comité de crédit (filiale ou groupe)."""
    from apps.accounts.capabilities import (
        CREDIT_COMMITTEE, GROUP_CREDIT_COMMITTEE, group_has_capability,
    )
    group = getattr(step, "required_group", None)
    return step.committee_enabled or any(
        group_has_capability(group, code)
        for code in (CREDIT_COMMITTEE, GROUP_CREDIT_COMMITTEE)
    )


def _committee_documents(application):
    from apps.documents.models import Document

    ct = ContentType.objects.get_for_model(application.__class__)
    documents = Document.all_tenants.filter(
        tenant_id=application.tenant_id,
        content_type=ct,
        object_id=application.pk,
        category__code="PV_COMITE",
        is_deleted=False,
    ).exclude(file="").exclude(verification_status="REJECTED")
    today = timezone.localdate()
    documents = documents.filter(models.Q(expiry_date__isnull=True) | models.Q(expiry_date__gte=today))
    from apps.credits.instruction_policy import get_instruction_policy

    policy = get_instruction_policy(application.tenant_id, application=application)
    if policy.require_verified_documents:
        from apps.documents.verification import required_verified_documents
        return required_verified_documents(documents, policy)
    return documents


def application_has_committee_pv(application) -> bool:
    return _committee_documents(application).exists()


def available_committee_minutes(task, application):
    # Les PV préparés pendant l'instruction restent sélectionnables dans le cycle.
    # Pour un cycle commencé avant migration, les pièces antérieures à un vote
    # comité sans lien explicite pourraient avoir déjà servi pour cette séance.
    legacy_vote = task.instance.tasks.filter(
        status=ApprovalTask.Status.APPROVED, committee_minutes__isnull=True,
        step__committee_pv_required=True,
    ).exclude(committee_record={}).aggregate(at=models.Max("acted_at"))["at"]
    return _committee_documents(application).filter(
        created_at__gte=legacy_vote or task.instance.created_at, committee_task__isnull=True,
    ).order_by("-created_at", "pk")


def _require_committee_pv(task, application, decision, minutes_id):
    """Impose le dépôt du PV avant validation d'une étape comité."""
    if decision != ApprovalTask.Status.APPROVED:
        return
    if application is None:
        return
    if not is_credit_committee_step(task.step):
        return
    if not task.step.committee_pv_required:
        return
    documents = available_committee_minutes(task, application).select_for_update(of=("self",))
    if minutes_id is not None:
        documents = documents.filter(pk=minutes_id)
    candidates = list(documents[:2])
    if len(candidates) == 1:
        minutes = candidates[0]
        if minutes_id is None and minutes.created_at < task.created_at:
            raise WorkflowError("Sélectionnez le procès-verbal préparé pour cette séance.")
        if not minutes.sha256:
            try:
                with minutes.file.open("rb"):
                    minutes.compute_hash()
            except OSError as exc:
                raise WorkflowError("Le fichier du procès-verbal est illisible.") from exc
            minutes.save(update_fields=["sha256", "size_bytes"])
        return minutes
    if candidates:
        raise WorkflowError("Sélectionnez le procès-verbal correspondant à cette séance.")
    raise WorkflowError(
        "Le procès-verbal de comité de crédit (catégorie PV_COMITE) doit "
        "être déposé pour cette séance dans le cycle d'approbation en cours."
    )


def effective_group_ids(user) -> set[int]:
    """Groupes dont l'utilisateur est membre, ou via délégation active.

    Utilisé pour les boîtes de tâches, KPIs et (côté décision) ``user_can_act``.

    Les membres du comité de crédit Groupe (groupe Django transverse) voient
    aussi les étapes filiales « Comité de crédit groupe ».
    """
    if not (user and getattr(user, "is_authenticated", False) and user.is_active):
        return set()
    ids = set(user.groups.values_list("id", flat=True))
    from apps.accounts.models import Delegation
    from apps.accounts.capabilities import (
        GROUP_CREDIT_COMMITTEE, user_has_capability,
    )

    today = timezone.now().date()
    delegated = Delegation.objects.filter(
        delegate_id=user.id,
        delegator__is_active=True,
        delegator__tenant_id=user.tenant_id,
        is_active=True,
        start_date__lte=today,
        end_date__gte=today,
    ).filter(models.Q(approval_required=False) | models.Q(approved_by__isnull=False)).values_list("delegator__groups__id", flat=True)
    ids.update(gid for gid in delegated if gid is not None)

    if user.is_group_level and user_has_capability(user, GROUP_CREDIT_COMMITTEE):
        from apps.accounts.models import TenantRole

        ids.update(
            TenantRole.objects.filter(
                group__permissions__content_type__app_label="accounts",
                group__permissions__codename="business_group_credit_committee",
            ).values_list("group_id", flat=True)
        )
    return ids


def cancel_active_workflows_for_target(target) -> int:
    """Annule les circuits en cours d'une cible et ignore les tâches PENDING.

    Retourne le nombre d'instances annulées.
    """
    content_type = ContentType.objects.get_for_model(target.__class__)
    instances = list(
        WorkflowInstance.all_tenants.filter(
            content_type=content_type,
            object_id=target.pk,
            status__in=[
                WorkflowInstance.Status.IN_PROGRESS,
                WorkflowInstance.Status.AWAITING_CONDITIONS,
            ],
        )
    )
    for instance in instances:
        instance.tasks.filter(status=ApprovalTask.Status.PENDING).update(
            status=ApprovalTask.Status.SKIPPED
        )
        instance.status = WorkflowInstance.Status.CANCELLED
        instance.save(update_fields=["status", "updated_at"])
    return len(instances)


@transaction.atomic
def clone_workflow_definition(source, *, user=None, deactivate_source=False):
    """Crée une nouvelle version du circuit avec copie des étapes."""
    from django.db.models import Max

    tenant_id = source.tenant_id
    from apps.tenants.models import Tenant
    Tenant.objects.select_for_update().get(pk=tenant_id)
    source = WorkflowDefinition.all_tenants.select_for_update().get(pk=source.pk, tenant_id=tenant_id)
    max_version = (
        WorkflowDefinition.all_tenants.filter(
            tenant_id=tenant_id, code=source.code
        ).aggregate(m=Max("version"))["m"]
        or source.version
    )
    clone = WorkflowDefinition.all_tenants.create(
        tenant_id=tenant_id,
        code=source.code,
        name=source.name,
        target_type=source.target_type,
        version=max_version + 1,
        is_active=bool(deactivate_source),
        execution_mode=source.execution_mode,
        business_calendar_id=source.business_calendar_id,
        min_amount=source.min_amount,
        max_amount=source.max_amount,
        product_id=source.product_id,
        product_category_id=source.product_category_id,
    )
    if deactivate_source and source.is_active:
        source.is_active = False
        source.save(update_fields=["is_active", "updated_at"])

    for step in source.steps.all().order_by("order", "created_at"):
        ApprovalStep.all_tenants.create(
            tenant_id=tenant_id,
            definition=clone,
            name=step.name,
            order=step.order,
            required_group_id=step.required_group_id,
            mode=step.mode,
            step_kind=step.step_kind,
            min_amount=step.min_amount,
            max_amount=step.max_amount,
            min_risk_level=step.min_risk_level,
            sla_hours=step.sla_hours,
            allow_return=step.allow_return,
            committee_quorum=step.committee_quorum,
            **{name: getattr(step, name) for name in (
                "sla_mode", "committee_enabled", "committee_majority", "committee_majority_numerator",
                "committee_majority_denominator", "committee_abstentions", "committee_record_required", "committee_pv_required",
            )},
        )
    if clone.is_active:
        assert_distinct_routing(clone)
        assert_workflow_structure(clone)
        assert_decision_coverage(clone)
    return (
        WorkflowDefinition.all_tenants.prefetch_related("steps")
        .get(pk=clone.pk)
    )


def _self_validation_error(user, target):
    if user.is_superuser:
        return
    from apps.credits.models import CreditApplication

    if isinstance(target, CreditApplication):
        if target.submitted_by_id == user.pk:
            return "Vous ne pouvez pas statuer sur un dossier que vous avez soumis."
    elif getattr(target, "created_by_id", None) == user.pk:
        return "Vous ne pouvez pas statuer sur un processus que vous avez initié."


def actionable_task_candidates(queryset, user):
    """Présélection des tâches à évaluer dans le périmètre de lecture de l'appelant."""
    from apps.accounts.capabilities import is_tenant_administrator

    candidates = queryset.filter(
        status=ApprovalTask.Status.PENDING,
        step__order=models.F("instance__current_order"),
        instance__status__in=(WorkflowInstance.Status.IN_PROGRESS, WorkflowInstance.Status.AWAITING_CONDITIONS),
    )
    if user.is_superuser or user.is_group_level or is_tenant_administrator(user):
        return candidates
    return candidates.filter(step__required_group_id__in=effective_group_ids(user))


def task_is_actionable(task, user, *, target=None):
    """Habilitation effective sur la tâche courante, y compris la séparation des fonctions."""
    from apps.credits.models import CreditApplication

    instance = task.instance
    if (
        task.status != ApprovalTask.Status.PENDING
        or task.step.order != instance.current_order
        or instance.status not in (WorkflowInstance.Status.IN_PROGRESS, WorkflowInstance.Status.AWAITING_CONDITIONS)
    ):
        return False
    target = target if target is not None else instance.target
    application = target if isinstance(target, CreditApplication) else None
    return not _self_validation_error(user, target) and user_can_act(user, task.step, application, instance.amount)


def _open_tasks_for_order(instance, steps, order):
    from .calendars import business_due_at
    now = timezone.now()
    for step in steps:
        if step.order == order:
            due_at = None
            if step.sla_hours or instance.definition.execution_mode == "LEGACY_ORDER":
                try:
                    due_at = business_due_at(now, step.sla_hours, instance.calendar_snapshot) if step.sla_mode == "BUSINESS" else now + timedelta(hours=step.sla_hours)
                except (ValueError, TypeError, KeyError) as exc:
                    raise WorkflowError(f"Calcul du délai impossible : {exc}")
            ApprovalTask.objects.create(
                instance=instance,
                step=step,
                status=ApprovalTask.Status.PENDING,
                due_at=due_at,
            )
    try:
        from apps.notifications.services import schedule_step_notifications

        schedule_step_notifications(instance, order)
    except Exception:  # noqa: BLE001
        # Les notifications ne doivent jamais faire échouer le circuit.
        import logging

        logging.getLogger("finflow").exception(
            "Échec de planification des notifications d'étape"
        )


def credit_authority_exception(user, task, application, amount):
    """Précise quand une décision utilise le pouvoir de substitution administratif."""
    from apps.accounts.capabilities import GROUP_CREDIT_COMMITTEE, user_has_capability, is_tenant_administrator

    if not application or not user or not user.is_authenticated:
        return ""
    if user.is_superuser and user.pk == application.submitted_by_id:
        return "superutilisateur sur son propre dossier"
    if not (user.is_superuser or (user.is_group_level and user.is_staff) or is_tenant_administrator(user)):
        return ""
    if user.groups.filter(pk=task.step.required_group_id).exists():
        return ""
    if applicable_delegations(task.step, application, amount).filter(delegate=user).exists():
        return ""
    if user.is_group_level and step_requires_group_committee(task.step) and not user.is_superuser and user_has_capability(user, GROUP_CREDIT_COMMITTEE):
        return ""
    if user.is_superuser:
        return "superutilisateur"
    if user.is_group_level:
        return "administration Groupe"
    return "administration de la filiale"


def _validate_opinion(task, decision, opinion, reserves):
    """Contrôle la cohérence avis / décision / type d'étape."""
    step_kind = task.step.step_kind

    if decision == ApprovalTask.Status.APPROVED:
        if not opinion:
            raise WorkflowError("L'avis est obligatoire pour valider.")
        if opinion == ApprovalTask.Opinion.FAVORABLE_SOUS_RESERVE:
            if not reserves:
                raise WorkflowError(
                    "Les réserves sont obligatoires pour un avis favorable sous réserve."
                )
        if (
            opinion == ApprovalTask.Opinion.DEFAVORABLE
            and step_kind == ApprovalStep.StepKind.DECISIONAL
        ):
            raise WorkflowError(
                "Un avis défavorable à une étape décisionnelle doit conduire "
                "à un rejet ou un renvoi, pas à une validation."
            )
        return opinion

    if decision == ApprovalTask.Status.REJECTED:
        return opinion or ApprovalTask.Opinion.DEFAVORABLE

    return opinion or ""


def _complete_workflow(instance):
    """Finalise le circuit ou le place en attente de réserves."""
    application = _get_credit_application(instance)
    if application and _pending_conditions_exist(application, instance):
        instance.status = WorkflowInstance.Status.AWAITING_CONDITIONS
        instance.save(update_fields=["status", "updated_at"])
        application.status = application.Status.IN_APPROVAL
        application.save(update_fields=["status", "updated_at"])
        return instance

    if application:
        from apps.credits.instruction_policy import assert_coverage_for_approval

        assert_coverage_for_approval(application)

    instance.status = WorkflowInstance.Status.APPROVED
    instance.save(update_fields=["status", "updated_at"])
    _sync_target_status(instance)
    try:
        from apps.notifications.services import schedule_outcome_notification

        schedule_outcome_notification(instance, "APPROVED")
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("finflow").exception(
            "Échec de planification de la notification de fin de circuit"
        )
    return instance


def has_pending_conditions(application):
    """Indique si le dossier a des réserves non encore validées."""
    return _pending_conditions_exist(application, stages=(ApprovalCondition.Stage.APPROVAL, ApprovalCondition.Stage.DISBURSEMENT))


@transaction.atomic
def try_finalize_approval(application):
    """Passe le dossier en approuvé si toutes les réserves sont validées."""
    content_type = ContentType.objects.get_for_model(application.__class__)
    instance = (
        WorkflowInstance.all_tenants.select_for_update().filter(
            content_type=content_type,
            object_id=application.pk,
            status=WorkflowInstance.Status.AWAITING_CONDITIONS,
        )
        .order_by("-created_at")
        .first()
    )
    if instance is None or _pending_conditions_exist(application, instance):
        return None

    if (application.amount_proposed or application.amount_requested) != instance.amount:
        raise WorkflowError("Le montant du dossier a changé depuis le vote. Un nouvel accord est nécessaire.")

    from apps.credits.instruction_policy import assert_coverage_for_approval

    assert_coverage_for_approval(application)

    instance.status = WorkflowInstance.Status.APPROVED
    instance.save(update_fields=["status", "updated_at"])
    _sync_target_status(instance)
    try:
        from apps.notifications.services import schedule_outcome_notification

        schedule_outcome_notification(instance, "APPROVED")
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("finflow").exception(
            "Échec de planification de la notification (finalisation réserves)"
        )
    return instance


def _lock_open_condition(condition):
    # Même ordre de verrous que le traitement d'une décision et d'une soumission.
    from apps.credits.models import CreditApplication
    CreditApplication.all_tenants.select_for_update().get(pk=condition.application_id, tenant_id=condition.tenant_id)
    WorkflowInstance.all_tenants.select_for_update().get(pk=condition.task.instance_id)
    condition = ApprovalCondition.objects.select_for_update().get(pk=condition.pk)
    if not condition.actionable_cycle:
        raise WorkflowError("Cette réserve appartient à un circuit clos.")
    return condition


def conditions_with_visible_evidence(conditions, user):
    """Exposer les références de pièces suivant le périmètre GED du lecteur."""
    if not user or not user.has_perm("documents.view_document"):
        return conditions.annotate(evidence_visible=models.Value(False))
    from apps.common.access import apply_data_scope
    from apps.credits.models import CreditApplication
    from apps.documents.models import Document

    applications = apply_data_scope(CreditApplication.all_tenants.all(), user)
    evidence = Document.all_tenants.filter(
        pk=models.OuterRef("evidence_document_id"), tenant_id=models.OuterRef("tenant_id"),
        content_type=ContentType.objects.get_for_model(CreditApplication), object_id=models.OuterRef("application_id"),
        object_id__in=applications.values("pk"),
    )
    return conditions.annotate(evidence_visible=models.Exists(evidence))


def _valid_evidence_documents(application, policy):
    from apps.documents.models import Document

    documents = Document.all_tenants.filter(
        tenant_id=application.tenant_id, object_id=application.pk,
        content_type=ContentType.objects.get_for_model(application),
    ).exclude(file="").exclude(verification_status="REJECTED")
    documents = documents.filter(models.Q(expiry_date__isnull=True) | models.Q(expiry_date__gte=timezone.localdate()))
    if policy.require_verified_documents:
        from apps.documents.verification import required_verified_documents
        return required_verified_documents(documents, policy)
    return documents


def unproven_setup_conditions(application, policy):
    """Contrôle les preuves exigibles du dernier accord au jour de la mise en place."""
    cycle = latest_credit_cycle(application)
    if not cycle or cycle.status != WorkflowInstance.Status.APPROVED:
        return []
    required = ApprovalCondition.all_tenants.filter(
        tenant_id=application.tenant_id, application=application, task__instance=cycle,
        stage__in=[ApprovalCondition.Stage.APPROVAL, ApprovalCondition.Stage.DISBURSEMENT],
        status=ApprovalCondition.Status.VALIDATED, evidence_required=True,
    )
    valid = _valid_evidence_documents(application, policy)
    proven = models.Exists(valid.filter(pk=models.OuterRef("evidence_document_id"), version=models.OuterRef("evidence_version")))
    return list(required.filter(~proven).values_list("description", flat=True))


def _condition_evidence(condition, document_id, user):
    if document_id is None:
        if condition.evidence_required:
            raise WorkflowError("Une pièce du dossier est obligatoire pour lever cette réserve.")
        return None
    from apps.credits.instruction_policy import get_instruction_policy
    from apps.common.access import apply_data_scope

    application = condition.application
    if not user.has_perm("documents.view_document") or not apply_data_scope(
        type(application).all_tenants.filter(pk=application.pk), user
    ).exists():
        raise WorkflowError("La consultation de cette pièce du dossier requiert une habilitation documentaire.")
    policy = get_instruction_policy(condition.tenant_id, application=application)
    evidence = _valid_evidence_documents(application, policy).select_for_update(of=("self",)).filter(pk=document_id).first()
    if evidence is None:
        raise WorkflowError("La pièce doit être disponible sur ce dossier, valide et vérifiée lorsque la politique l’exige.")
    return evidence


@transaction.atomic
def lift_condition(condition, user, comment="", evidence_document_id=None):
    """Marque une réserve comme levée (chargé de dossier)."""
    condition = _lock_open_condition(condition)
    if condition.status != ApprovalCondition.Status.PENDING:
        raise WorkflowError("Cette réserve n'est pas en attente de levée.")

    application = condition.application
    submitter_id = application.submitted_by_id
    creator_id = application.created_by_id
    allowed = (
        user.is_superuser
        or (user.is_group_level and user.is_staff)
        or user.id in {submitter_id, creator_id, condition.responsible_id}
    )
    if not allowed:
        raise WorkflowError(
            "Seul le chargé de dossier peut marquer une réserve comme levée."
        )

    evidence = _condition_evidence(condition, evidence_document_id, user)
    condition.evidence_document = evidence
    condition.evidence_version = evidence.version if evidence else None
    condition.status = ApprovalCondition.Status.LIFTED
    condition.lifted_by = user
    condition.lifted_at = timezone.now()
    condition.lift_comment = comment
    condition.save()
    return condition


@transaction.atomic
def validate_condition(condition, user, comment=""):
    """Valide la levée d'une réserve (émetteur uniquement)."""
    condition = _lock_open_condition(condition)
    if condition.status != ApprovalCondition.Status.LIFTED:
        raise WorkflowError(
            "Seule une réserve levée peut être validée par son émetteur."
        )

    if not user.is_superuser and condition.issued_by_id != user.id:
        raise WorkflowError(
            "Seul le validateur ayant émis la réserve peut confirmer sa levée."
        )

    evidence = _condition_evidence(condition, condition.evidence_document_id, user)
    if evidence and condition.evidence_version != evidence.version:
        raise WorkflowError("La version de la pièce a changé. Renvoyez la réserve pour une nouvelle présentation.")
    condition.status = ApprovalCondition.Status.VALIDATED
    condition.validated_by = user
    condition.validated_at = timezone.now()
    condition.validation_comment = comment
    condition.save()

    try_finalize_approval(condition.application)
    return condition


@transaction.atomic
def return_lift(condition, user, comment=""):
    """Renvoie une levée au chargé de dossier (émetteur non satisfait).

    Permet l'aller-retour : l'émetteur de la réserve peut, au lieu de confirmer,
    demander un complément. La réserve repasse « en attente de levée » et le
    chargé de dossier peut de nouveau commenter puis re-soumettre la levée,
    autant de fois que nécessaire, jusqu'à confirmation finale.
    """
    condition = _lock_open_condition(condition)
    if condition.status != ApprovalCondition.Status.LIFTED:
        raise WorkflowError(
            "Seule une réserve en attente de confirmation peut être renvoyée."
        )

    if not user.is_superuser and condition.issued_by_id != user.id:
        raise WorkflowError(
            "Seul le validateur ayant émis la réserve peut renvoyer la levée."
        )

    condition.status = ApprovalCondition.Status.PENDING
    # On conserve la demande de complément de l'émetteur pour le chargé de dossier
    # et on réinitialise la levée précédente (à refaire).
    condition.validation_comment = comment
    condition.validated_by = None
    condition.validated_at = None
    condition.lifted_by = None
    condition.lifted_at = None
    condition.lift_comment = ""
    condition.save()
    return condition


@transaction.atomic
def process_decision(
    task,
    user,
    decision,
    comment="",
    reject_reason=None,
    proposed_amount=None,
    opinion=None,
    reserves=None,
    return_to_submitter=False,
    committee_record=None,
    committee_minutes_id=None,
    opinion_divergence_reason="",
):
    """Traite une décision sur une tâche d'approbation."""
    from apps.credits.models import CreditApplication

    if task.instance.content_type_id == ContentType.objects.get_for_model(CreditApplication).pk:
        CreditApplication.all_tenants.select_for_update().get(pk=task.instance.object_id, tenant_id=task.tenant_id)
    # Sérialise les décisions des branches parallèles avant de verrouiller la tâche.
    WorkflowInstance.all_tenants.select_for_update().get(pk=task.instance_id, tenant_id=task.tenant_id)
    task = (
        ApprovalTask.objects.select_for_update()
        .select_related("instance", "step", "instance__definition")
        .get(pk=task.pk)
    )

    if task.status != ApprovalTask.Status.PENDING:
        raise WorkflowError("Cette tâche a déjà été traitée.")

    instance = task.instance
    if task.step.order != instance.current_order:
        raise WorkflowError("Cette tâche ne correspond plus à l'étape courante.")
    if instance.status not in (
        WorkflowInstance.Status.IN_PROGRESS,
        WorkflowInstance.Status.AWAITING_CONDITIONS,
    ):
        raise WorkflowError("Le circuit n'est plus en cours.")

    application = _get_credit_application(instance)
    if not user_can_act(user, task.step, application=application, amount=instance.amount):
        raise WorkflowError(
            "Vous n'êtes pas habilité à statuer sur cette étape."
        )

    separation_error = _self_validation_error(user, instance.target)
    if separation_error:
        raise WorkflowError(separation_error)
    authority = credit_authority_exception(user, task, application, instance.amount)
    if application and proposed_amount is not None and proposed_amount != instance.amount and not authority:
        authority = credit_authority_exception(user, task, application, proposed_amount)
    authority_exception = None
    if authority:
        if not comment.strip():
            raise WorkflowError("Motivez l’intervention exceptionnelle dans le commentaire de décision.")
        authority_exception = {"authority": authority, "reason": comment.strip(), "required_group": task.step.required_group_id}
        comment = f"Intervention exceptionnelle ({authority}) — {comment.strip()}"
    if reserves:
        from .serializers import ReserveInputSerializer
        payload = ReserveInputSerializer(data=reserves, many=True)
        if not payload.is_valid():
            raise WorkflowError("Vérifiez la description, le stade et la date des réserves.")
        reserves = payload.validated_data
    validated_opinion = _validate_opinion(task, decision, opinion, reserves)
    divergence = None
    if (application is not None and decision == ApprovalTask.Status.REJECTED
            and validated_opinion != ApprovalTask.Opinion.DEFAVORABLE):
        if not opinion_divergence_reason.strip():
            raise WorkflowError("Justifiez séparément le rejet d’un dossier ayant reçu un avis favorable lors de cette décision.")
        divergence = {"opinion": validated_opinion, "decision": decision, "reason": opinion_divergence_reason.strip()}
    if application is not None and decision == ApprovalTask.Status.APPROVED:
        amount = proposed_amount if proposed_amount is not None else application.amount_proposed
        if amount is None:
            amount = application.amount_requested
        if amount is None or amount <= 0:
            raise WorkflowError("Le montant examiné doit être strictement positif.")
        if amount != instance.amount:
            if not user_can_act(user, task.step, application=application, amount=amount):
                raise WorkflowError("Vous n'êtes pas habilité à statuer sur le montant proposé.")
            replacement = _revise_credit_decision(task, application, amount, user, comment, validated_opinion, reserves, authority_exception)
            if replacement is not None:
                return replacement
        if proposed_amount is not None and application.amount_proposed != proposed_amount:
            _apply_proposed_amount(instance, proposed_amount)
        task.proposed_amount = instance.amount
    minutes = _require_committee_pv(task, application, decision, committee_minutes_id)
    if application is not None:
        from apps.credits.governance import snapshot

        task.decision_snapshot = snapshot(application)
        task.decision_snapshot["examined_amount"] = str(instance.amount)
        if divergence:
            task.decision_snapshot["opinion_divergence"] = divergence
        if authority_exception:
            task.decision_snapshot["authority_exception"] = authority_exception
    if is_credit_committee_step(task.step) and decision != "RETURNED":
        from .committee import validate_committee

        unfavorable = decision == "REJECTED" or opinion == ApprovalTask.Opinion.DEFAVORABLE
        record = validate_committee(task, user, committee_record or {}, approve=not unfavorable, reject=unfavorable)
        if minutes is not None:
            task.committee_minutes = minutes
            record["minutes"] = {
                "id": str(minutes.pk), "name": minutes.name, "version": minutes.version,
                "sha256": minutes.sha256, "amount": str(instance.amount), "task": str(task.pk),
            }
        task.committee_record = record

    if (
        validated_opinion == ApprovalTask.Opinion.FAVORABLE_SOUS_RESERVE
        and application is None
    ):
        raise WorkflowError(
            "Les réserves (avis favorable sous réserve) ne s'appliquent "
            "qu'aux dossiers de crédit."
        )

    task.acted_by = user
    task.acted_at = timezone.now()
    task.decision_comment = comment
    if divergence:
        task.decision_comment = f"{comment}\nDivergence entre avis et rejet : {divergence['reason']}"
    if validated_opinion:
        task.opinion = validated_opinion

    if decision == ApprovalTask.Status.REJECTED:
        if not comment.strip():
            raise WorkflowError(
                "Un commentaire détaillé est requis pour rejeter le dossier."
            )
        if application is not None or reject_reason is not None:
            from apps.catalog.models import RejectReason
            reject_reason = RejectReason.all_tenants.select_for_update().filter(
                pk=getattr(reject_reason, "pk", reject_reason), tenant_id=task.tenant_id, is_active=True,
            ).first()
            if reject_reason is None:
                raise WorkflowError("Choisissez un motif de rejet actif de la filiale.")
        task.status = ApprovalTask.Status.REJECTED
        task.reject_reason = reject_reason
        task.save()
        instance.status = WorkflowInstance.Status.REJECTED
        instance.save(update_fields=["status", "updated_at"])
        for pending in instance.tasks.filter(status=ApprovalTask.Status.PENDING):
            pending.status = ApprovalTask.Status.SKIPPED
            pending.save(update_fields=["status", "updated_at"])
        _sync_target_status(instance)
        try:
            from apps.notifications.services import schedule_outcome_notification

            schedule_outcome_notification(instance, "REJECTED")
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger("finflow").exception(
                "Échec de planification de la notification de rejet"
            )
        return instance

    if decision == ApprovalTask.Status.RETURNED:
        if not comment.strip():
            raise WorkflowError(
                "Un commentaire est requis pour renvoyer le dossier."
            )
        if not task.step.allow_return:
            raise WorkflowError("Le retour n'est pas autorisé à cette étape.")
        task.status = ApprovalTask.Status.RETURNED
        task.save()

        from apps.audit.events import (
            RETURNED_STEP,
            RETURNED_SUBMITTER,
            log_workflow_event,
        )

        steps = _applicable_steps(
            instance.definition, instance.amount, instance.risk_level
        )
        prev_orders = sorted(
            {s.order for s in steps if s.order < instance.current_order}
        )
        # Renvoi direct au soumissionnaire : à la demande du validateur, ou
        # faute d'étape inférieure (on est déjà à la première étape).
        if return_to_submitter or not prev_orders:
            instance.tasks.filter(
                status=ApprovalTask.Status.PENDING,
            ).update(status=ApprovalTask.Status.SKIPPED)
            instance.status = WorkflowInstance.Status.RETURNED
            instance.save(update_fields=["status", "updated_at"])
            _sync_target_status(instance)
            if application:
                log_workflow_event(
                    application, RETURNED_SUBMITTER, detail=comment, user=user
                )
            try:
                from apps.notifications.services import schedule_outcome_notification

                schedule_outcome_notification(instance, "RETURNED")
            except Exception:  # noqa: BLE001
                import logging

                logging.getLogger("finflow").exception(
                    "Échec de planification de la notification de renvoi"
                )
        else:
            instance.tasks.filter(
                step__order=instance.current_order,
                status=ApprovalTask.Status.PENDING,
            ).update(status=ApprovalTask.Status.SKIPPED)
            previous_order = prev_orders[-1]
            instance.current_order = previous_order
            instance.save(update_fields=["current_order", "updated_at"])
            _open_tasks_for_order(instance, steps, previous_order)
            if application:
                log_workflow_event(
                    application,
                    RETURNED_STEP,
                    detail=f"Renvoi à l'étape {previous_order}. {comment}".strip(),
                    user=user,
                )
        return instance

    if decision != ApprovalTask.Status.APPROVED:
        raise WorkflowError("Décision inconnue.")

    task.status = ApprovalTask.Status.APPROVED
    task.save()

    if (
        validated_opinion == ApprovalTask.Opinion.FAVORABLE_SOUS_RESERVE
        and application
    ):
        _create_conditions(task, application, user, reserves)

    current_tasks = instance.tasks.filter(step__order=instance.current_order)
    if current_tasks.filter(status=ApprovalTask.Status.PENDING).exists():
        return instance

    steps = _applicable_steps(
        instance.definition, instance.amount, instance.risk_level
    )
    next_orders = sorted(
        {s.order for s in steps if s.order > instance.current_order}
    )
    if next_orders:
        instance.current_order = next_orders[0]
        instance.save(update_fields=["current_order", "updated_at"])
        _open_tasks_for_order(instance, steps, next_orders[0])
    else:
        _complete_workflow(instance)
    return instance
