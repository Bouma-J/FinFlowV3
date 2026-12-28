"""Repérage en lecture seule des anciennes décisions financières à rapprocher."""
from django.core.management.base import BaseCommand, CommandError

from apps.collections.models import PaymentPromise, WriteOff
from apps.guarantees.models import DationRequest
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Recense les dations, pertes et promesses historiques dont le justificatif financier doit être revu."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True, help="Code de la filiale.")
        parser.add_argument("--details", action="store_true", help="Afficher les identifiants et statuts des dossiers à revoir.")

    def handle(self, *args, **options):
        tenant = Tenant.objects.filter(code=options["tenant"]).first()
        if tenant is None:
            raise CommandError("Filiale introuvable.")
        losses = WriteOff.all_tenants.filter(tenant=tenant)
        checks = (
            ("Dations dont le dernier encours conservé est simulé",
             DationRequest.all_tenants.filter(tenant=tenant, cbs_raw__simulated=True)),
            ("Pertes appliquées sans arrêté de validation conservé",
             losses.filter(status="APPLIED").exclude(balance_evidence__has_key="approved")),
            ("Demandes de perte en attente sans arrêté initial",
             losses.filter(status="PENDING").exclude(balance_evidence__has_key="requested")),
            ("Promesses tenues sans imputation conservée",
             PaymentPromise.all_tenants.filter(tenant=tenant, status="KEPT", allocations__isnull=True)),
        )
        for label, records in checks:
            self.stdout.write(f"{label} : {records.count()}")
            if options["details"]:
                for identifier, status in records.values_list("pk", "status").order_by("pk").iterator():
                    self.stdout.write(f"  {identifier}  {status}")
