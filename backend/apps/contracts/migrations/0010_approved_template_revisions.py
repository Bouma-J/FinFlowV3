import hashlib
import json

from django.db import migrations, models
from django.utils import timezone


def baseline(apps, schema_editor):
    Application = apps.get_model("credits", "CreditApplication")
    Template = apps.get_model("contracts", "ContractTemplate")
    Revision = apps.get_model("contracts", "ContractTemplateRevision")
    Contract = apps.get_model("contracts", "GeneratedContract")
    baseline_at = timezone.now().isoformat()
    drafts = Application._base_manager.filter(
        status__in=["APPROVED", "CONTRACT_GENERATED", "DISBURSEMENT_PENDING"],
    ).select_related("client")
    for app in drafts.iterator():
        amount = app.amount_approved or app.amount_proposed or app.amount_requested or 0
        allowed = {"ANY", "INDIVIDUAL"} if app.client.client_type == "INDIVIDUAL" else {
            "ANY", "CORPORATE", "COMPANY" if app.client.client_type == "CORPORATE" else "GROUP",
        }
        templates = Template._base_manager.filter(
            tenant_id=app.tenant_id, is_required=True, is_active=True, applies_to__in=allowed,
        ).exclude(category="SURETY")
        revisions = []
        for template in templates:
            if (template.product_id and template.product_id != app.product_id or
                    template.amount_min is not None and amount < template.amount_min or
                    template.amount_max is not None and amount > template.amount_max):
                continue
            fields = ("name", "code", "category", "description", "engine", "extra_fields", "required_variables",
                      "applies_to", "product_id", "amount_min", "amount_max", "ordering")
            spec = {key: getattr(template, key) for key in fields}
            spec["file"] = template.file.name or ""
            spec = json.loads(json.dumps(spec, default=str))
            digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
            revision, _ = Revision.objects.get_or_create(template=template, digest=digest, defaults={"spec": spec})
            revisions.append(revision.pk)
        snapshot = dict(app.approval_snapshot or {})
        snapshot.update(required_contract_revisions=revisions, contract_baseline_at=baseline_at,
                        baseline_contracts=[str(pk) for pk in Contract._base_manager.filter(application=app)
                                            .exclude(status="CANCELLED").values_list("pk", flat=True)])
        Application._base_manager.filter(pk=app.pk).update(approval_snapshot=snapshot)


def remove_snapshot_revision_pointers(apps, schema_editor):
    Application = apps.get_model("credits", "CreditApplication")
    for app in Application._base_manager.exclude(approval_snapshot={}).only("approval_snapshot").iterator():
        snapshot = dict(app.approval_snapshot or {})
        if "required_contract_revisions" in snapshot:
            for key in ("required_contract_revisions", "contract_baseline_at", "baseline_contracts"):
                snapshot.pop(key, None)
            Application._base_manager.filter(pk=app.pk).update(approval_snapshot=snapshot)


class Migration(migrations.Migration):
    dependencies = [("contracts", "0009_company_and_group_scope"), ("credits", "0056_disbursement_pending_label")]
    operations = [
        migrations.CreateModel(
            name="ContractTemplateRevision",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("digest", models.CharField(max_length=64)), ("spec", models.JSONField()),
                ("template", models.ForeignKey(on_delete=models.PROTECT, related_name="approved_revisions", to="contracts.contracttemplate")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=["template", "digest"], name="unique_approved_template_revision")]},
        ),
        migrations.RunPython(baseline, remove_snapshot_revision_pointers),
    ]
