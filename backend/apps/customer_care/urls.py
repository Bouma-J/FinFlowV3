from rest_framework.routers import SimpleRouter
from .views import ComplaintPolicyViewSet, ComplaintViewSet

router = SimpleRouter()
router.register("complaints", ComplaintViewSet, basename="complaint")
router.register("complaint-policies", ComplaintPolicyViewSet, basename="complaint-policy")
urlpatterns = router.urls
