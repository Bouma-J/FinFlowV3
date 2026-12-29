from django.urls import path
from rest_framework.routers import DefaultRouter

from .attachment_storage import AttachmentStorageTestView, AttachmentStorageView
from .backups import BackupRunView, BackupSettingsView, BackupTestView
from .server_location import ServerLocationView
from .views import ConfigurationProfileViewSet

router = DefaultRouter()
router.register("configuration-profiles", ConfigurationProfileViewSet, basename="configuration-profile")
urlpatterns = [
    path("backup-settings/", BackupSettingsView.as_view(), name="backup-settings"),
    path("backup-settings/test/", BackupTestView.as_view(), name="backup-test"),
    path("backup-settings/run/", BackupRunView.as_view(), name="backup-run"),
    path("attachment-storage/server-location/", ServerLocationView.as_view(), name="server-location"),
    path("attachment-storage/", AttachmentStorageView.as_view(), name="attachment-storage"),
    path("attachment-storage/test/", AttachmentStorageTestView.as_view(), name="attachment-storage-test"),
] + router.urls
