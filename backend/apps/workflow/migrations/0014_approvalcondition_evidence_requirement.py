from django.db import migrations, models


def backfill_evidence(apps, schema_editor):
    Condition = apps.get_model("workflow", "ApprovalCondition")
    Document = apps.get_model("documents", "Document")
    db = schema_editor.connection.alias
    conditions = Condition._base_manager.using(db)
    conditions.exclude(expected_evidence="").update(evidence_required=True)
    documents = Document._base_manager.using(db).filter(pk=models.OuterRef("evidence_document_id"))
    conditions.filter(evidence_document__isnull=False).update(evidence_version=models.Subquery(documents.values("version")[:1]))


class Migration(migrations.Migration):
    dependencies = [("workflow", "0013_credit_condition_followup")]
    operations = [
        migrations.AddField(
            model_name="approvalcondition", name="evidence_required",
            field=models.BooleanField(default=False, verbose_name="pièce obligatoire"),
        ),
        migrations.AddField(
            model_name="approvalcondition", name="evidence_version",
            field=models.PositiveIntegerField(null=True, blank=True, verbose_name="version présentée"),
        ),
        migrations.RunPython(backfill_evidence, migrations.RunPython.noop),
    ]
