"""Inventaire en lecture seule des actes signés à rapprocher."""
from django.core.management.base import BaseCommand, CommandError

from apps.common.tenancy import tenant_context
from apps.contracts.services import schedule_review_failures
from apps.credits.models import CreditApplication
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "Signale les dossiers dont les variables contractuelles historiques appellent une revue."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True, help="Code de la filiale à contrôler.")

    def handle(self, *args, **options):
        tenant = Tenant.objects.filter(code=options["tenant"]).first()
        if tenant is None:
            raise CommandError("Code filiale inconnu.")
        checked = flagged = 0
        with tenant_context(tenant.pk):
            applications = CreditApplication.objects.filter(
                tenant=tenant, generated_contracts__status="SIGNED",
            ).select_related("tenant", "product", "client", "loan").distinct().order_by("reference")
            for application in applications.iterator(chunk_size=200):
                checked += 1
                failures = schedule_review_failures(application, signed_only=True)
                if failures:
                    flagged += 1
                    self.stdout.write(f"{application.reference} — {' '.join(failures)}")
        self.stdout.write(f"{tenant.code} — {checked} dossier(s) avec acte signé, {flagged} à rapprocher.")
