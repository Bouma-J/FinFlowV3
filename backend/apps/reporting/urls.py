from django.urls import path
from rest_framework.routers import SimpleRouter
from .closes import PortfolioCloseViewSet

from .views import (
    AfterSalesHubView,
    GroupBreakdownView,
    GroupConsolidationView,
    OperationalDashboardView,
)

urlpatterns = [
    path("reporting/dashboard/", OperationalDashboardView.as_view(), name="dashboard"),
    path(
        "reporting/after-sales-hub/",
        AfterSalesHubView.as_view(),
        name="after-sales-hub",
    ),
    path(
        "reporting/group-consolidation/",
        GroupConsolidationView.as_view(),
        name="group-consolidation",
    ),
    path(
        "reporting/group-breakdown/",
        GroupBreakdownView.as_view(),
        name="group-breakdown",
    ),
]

router = SimpleRouter()
router.register("reporting/portfolio-closes", PortfolioCloseViewSet, basename="portfolio-close")
urlpatterns += router.urls
