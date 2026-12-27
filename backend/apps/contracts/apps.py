from django.apps import AppConfig


class ContractsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.contracts"
    verbose_name = "Contrats"

    def ready(self):
        from .deletion import connect_contract_deletion_checks
        connect_contract_deletion_checks()
