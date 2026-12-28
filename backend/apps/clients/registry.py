"""Registre daté des relations du client et des preuves de vigilance."""
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from rest_framework import serializers

from apps.common.access import apply_data_scope
from apps.credits.models import CreditApplication
from apps.documents.models import Document
from .models import Client, ClientControlEntry


class MemberDebt(serializers.Serializer):
    lender = serializers.CharField(max_length=120)
    reference = serializers.CharField(max_length=120)
    monthly_payment = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=0)
    currency = serializers.RegexField(r"^[A-Z]{3}$")


class ControlInput(serializers.Serializer):
    solidarity_terms = serializers.CharField(max_length=1600, required=False, allow_blank=True)
    member_debts = serializers.ListField(child=MemberDebt(), required=False, max_length=100)
    kind = serializers.ChoiceField(choices=ClientControlEntry.Kind.choices)
    outcome = serializers.ChoiceField(choices=ClientControlEntry.Outcome.choices)
    effective_on = serializers.DateField()
    valid_until = serializers.DateField(required=False, allow_null=True)
    person = serializers.UUIDField(required=False, allow_null=True)
    application = serializers.UUIDField(required=False, allow_null=True)
    evidence = serializers.UUIDField()
    source_reference = serializers.CharField(max_length=180)
    detail = serializers.CharField(max_length=2400)


class ControlReading(serializers.ModelSerializer):
    person_name = serializers.CharField(source="person.display_name", default=None, read_only=True)
    client_name = serializers.CharField(source="client.display_name", read_only=True)

    class Meta:
        model = ClientControlEntry
        fields = ("id", "client", "client_name", "kind", "outcome", "effective_on", "valid_until", "person", "person_name", "application",
                  "evidence", "evidence_version", "source_reference", "detail", "solidarity_terms", "member_debts", "created_by", "created_at")


def confirmed(entry, on):
    return bool(entry and entry.outcome == "CONFIRMED" and (not entry.valid_until or entry.valid_until >= on)
                and not entry.evidence.is_deleted and entry.evidence.verification_status == "VERIFIED"
                and entry.evidence.sha256 == entry.evidence_sha256 and entry.evidence.version == entry.evidence_version
                and (not entry.evidence.expiry_date or entry.evidence.expiry_date >= on))


def required_control_errors(client, rules, on, application=None):
    if not client.pk or client._state.adding:
        entries = ClientControlEntry.all_tenants.none()
    else:
        entries = ClientControlEntry.all_tenants.filter(tenant_id=client.tenant_id, client=client, effective_on__lte=on).select_related("evidence")
    errors = []
    if getattr(client, "reference_under_review", False):
        errors.append("Identité : le matricule historique doit être rapproché.")
    for flag, kind, label in (("require_screening", "SCREENING", "filtrage actualisé"),
                              ("require_bic", "CONSENT", "consentement BIC en cours"),
                              ("require_bic", "REPORT", "rapport BIC daté du dossier")):
        if not rules.get(flag) or flag == "require_bic" and application is None:
            continue
        rows = entries.filter(kind=kind)
        if kind == "REPORT":
            rows = rows.filter(application=application)
        if kind == "REPORT":
            correction = entries.filter(kind="CORRECTION", application=application).first()
            if correction and correction.outcome == "REVIEW":
                errors.append("BIC : une demande de rectification de ce dossier attend une décision.")
        if not confirmed(rows.first(), on):
            errors.append(f"KYC : {label} requis sur justificatif.")
    if rules.get("require_relations") and client.client_type in ("PROFESSIONAL", "CORPORATE"):
        kind = "MEMBER" if client.client_type == "PROFESSIONAL" else "OWNER"
        current = {}
        for entry in entries.filter(kind=kind):
            current.setdefault(entry.person_id, entry)
        members = [entry for entry in current.values() if confirmed(entry, on)]
        if kind == "MEMBER" and application:
            from apps.credits.models import FinancialAnalysis
            analysis = FinancialAnalysis.reference_for(application)
            if analysis and analysis.members_count and analysis.members_count != len(members):
                errors.append("KYC : rapprochez l’effectif de l’analyse financière avec les membres actifs documentés.")
        if not members:
            errors.append("KYC : le registre des membres ou des bénéficiaires effectifs doit être justifié.")
    return errors


def create_control(client, user, data):
    form = ControlInput(data=data)
    form.is_valid(raise_exception=True)
    values = dict(form.validated_data)
    day, until = values["effective_on"], values.get("valid_until")
    if day > timezone.localdate() or until and until < day:
        raise serializers.ValidationError("Les dates du contrôle sont incohérentes.")
    app_id, person_id = values.pop("application", None), values.pop("person", None)
    kind = values["kind"]
    if kind == "MEMBER":
        if values["outcome"] == "CONFIRMED" and ("member_debts" not in values or not values.get("solidarity_terms")):
            raise serializers.ValidationError("Documentez l’étendue de la solidarité et les emprunts du membre, y compris la déclaration sans emprunt.")
        for debt in values.get("member_debts", []):
            debt["monthly_payment"] = str(debt["monthly_payment"])
    elif "member_debts" in values or "solidarity_terms" in values:
        raise serializers.ValidationError("Les engagements d’un membre concernent uniquement les groupements.")
    if kind in ("MEMBER", "OWNER"):
        expected = "PROFESSIONAL" if kind == "MEMBER" else "CORPORATE"
        people = apply_data_scope(Client.all_tenants.filter(tenant_id=client.tenant_id, client_type="INDIVIDUAL"), user)
        if client.client_type != expected or person_id == client.pk or not people.filter(pk=person_id).exists():
            raise serializers.ValidationError("Sélectionnez une personne physique accessible pour cette relation.")
    elif person_id:
        raise serializers.ValidationError("Ce contrôle porte directement sur le client.")
    if kind in ("REPORT", "CORRECTION"):
        apps = apply_data_scope(CreditApplication.all_tenants.filter(tenant_id=client.tenant_id, client=client), user)
        if not user.has_perm("credits.view_creditapplication") or not apps.filter(pk=app_id).exists():
            raise serializers.ValidationError("Le rapport BIC nécessite un dossier de ce client dans votre périmètre.")
        if kind == "REPORT":
            consent = client.control_entries.filter(kind="CONSENT", effective_on__lte=day).select_related("evidence").first()
            if not confirmed(consent, day):
                raise serializers.ValidationError("Un consentement BIC documenté et valable à la consultation est nécessaire.")
    elif app_id:
        raise serializers.ValidationError("Ce contrôle est enregistré au niveau du client.")
    if kind == "CORRECTION" and not client.control_entries.filter(kind="REPORT", application_id=app_id, effective_on__lte=day).exists():
        raise serializers.ValidationError("Un rapport BIC antérieur est requis pour enregistrer une rectification.")
    document = Document.all_tenants.select_for_update().filter(pk=values.pop("evidence"), tenant_id=client.tenant_id,
        verification_status="VERIFIED", is_deleted=False).first()
    if not document or not document.file or not document.sha256 or (document.expiry_date and document.expiry_date < day):
        raise serializers.ValidationError("Choisissez une pièce GED vérifiée et valide.")
    belongs = document.content_type_id == ContentType.objects.get_for_model(Client).pk and document.object_id == client.pk
    if app_id:
        belongs |= document.content_type_id == ContentType.objects.get_for_model(CreditApplication).pk and document.object_id == app_id
    if not belongs:
        raise serializers.ValidationError("La preuve doit être rattachée au client ou à son dossier concerné.")
    return ClientControlEntry.objects.create(client=client, person_id=person_id, application_id=app_id,
        tenant_id=client.tenant_id, created_by=user, evidence=document, evidence_version=document.version,
        evidence_sha256=document.sha256, **values)
