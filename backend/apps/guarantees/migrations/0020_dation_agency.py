from django.db import migrations
from django.db.models import OuterRef, Subquery
from django.db.models.functions import Coalesce


def restore_dation_agencies(apps, schema_editor):
    dations = apps.get_model("guarantees", "DationRequest")
    credits = apps.get_model("credits", "CreditApplication")
    clients = apps.get_model("clients", "Client")
    db = schema_editor.connection.alias
    credit_agency = credits._base_manager.using(db).filter(pk=OuterRef("application_id"), tenant_id=OuterRef("tenant_id"))
    client_agency = clients._base_manager.using(db).filter(pk=OuterRef("client_id"), tenant_id=OuterRef("tenant_id"))
    dations._base_manager.using(db).filter(agency__isnull=True).update(
        agency_id=Coalesce(Subquery(credit_agency.values("agency_id")[:1]), Subquery(client_agency.values("agency_id")[:1]))
    )


class Migration(migrations.Migration):
    dependencies = [("guarantees", "0019_guarantee_net_valuation")]
    operations = [migrations.RunPython(restore_dation_agencies, migrations.RunPython.noop)]
