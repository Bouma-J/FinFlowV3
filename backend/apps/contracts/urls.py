from django.urls import path
from rest_framework.routers import DefaultRouter

from .downloads import download_local_contract
from .views import ContractTemplateViewSet, GeneratedContractViewSet

router = DefaultRouter()
router.register("contract-templates", ContractTemplateViewSet, basename="contract-template")
router.register("generated-contracts", GeneratedContractViewSet, basename="generated-contract")

urlpatterns = [path("contract-files/<str:token>/", download_local_contract, name="local-contract-file"), *router.urls]
