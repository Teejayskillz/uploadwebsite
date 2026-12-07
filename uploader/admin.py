"""Staff-only administration for the standalone video hosting service.

Everything here is gated by ``is_staff`` (Django admin). The public download
gateway never touches these models directly through admin URLs.
"""

from django.contrib import admin

from .models import (
    AdPlacement,
    AuditLog,
    BrandRule,
    DownloadEvent,
    DownloadSession,
    ImportJob,
    JobLog,
    Season,
    Series,
    SiteSetting,
    Video,
    VideoTag,
    UploadSession,
)


@admin.register(SiteSetting)
class SiteSettingAdmin(admin.ModelAdmin):
    exclude = ("premium_assertion_ttl_minutes",)

    def has_add_permission(self, request):
        # Singleton: the row is created by SiteSetting.load().
        return not SiteSetting.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BrandRule)
class BrandRuleAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "pattern", "is_active", "display_order")
    list_filter = ("kind", "is_active")
    list_editable = ("is_active", "display_order")
    search_fields = ("name", "pattern")


@admin.register(AdPlacement)
class AdPlacementAdmin(admin.ModelAdmin):
    list_display = ("name", "slot", "is_active", "display_order")
    list_filter = ("slot", "is_active")
    list_editable = ("is_active", "display_order")


@admin.register(Video)
class VideoAdmin(admin.ModelAdmin):
    list_display = (
        "stored_filename",
        "status",
        "human_size",
        "duration_seconds",
        "metadata_status",
        "created_at",
    )
    list_filter = ("status", "metadata_status", "extension")
    search_fields = ("stored_filename", "title", "original_filename", "sha256")
    readonly_fields = (
        "public_id",
        "relative_path",
        "sha256",
        "size_bytes",
        "probe",
        "streams",
        "created_at",
        "updated_at",
    )
    date_hierarchy = "created_at"

    @admin.display(description="Size")
    def human_size(self, obj: Video) -> str:
        size = float(obj.size_bytes or 0)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024 or unit == "TB":
                return f"{size:.1f} {unit}"
            size /= 1024
        return f"{obj.size_bytes} B"


class JobLogInline(admin.TabularInline):
    model = JobLog
    extra = 0
    can_delete = False
    readonly_fields = ("level", "message", "created_at")


@admin.register(ImportJob)
class ImportJobAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "status",
        "progress_percent",
        "final_filename",
        "created_by",
        "attempts",
        "created_at",
    )
    list_filter = ("status", "url_type", "filename_mode")
    search_fields = ("source_url", "final_filename", "title_hint")
    readonly_fields = (
        "public_id",
        "active_dedupe_key",
        "dedupe_key",
        "bytes_downloaded",
        "worker_pid",
        "locked_at",
        "heartbeat_at",
        "started_at",
        "finished_at",
        "created_at",
        "updated_at",
    )
    inlines = [JobLogInline]
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        # URL-import jobs are created by the legacy queue, never by hand.
        return False


@admin.register(DownloadSession)
class DownloadSessionAdmin(admin.ModelAdmin):
    list_display = (
        "public_id",
        "video",
        "status",
        "range_requests",
        "bytes_served",
        "created_at",
    )
    list_filter = ("status",)
    search_fields = ("public_id", "video__stored_filename")
    exclude = ("is_premium", "premium_subject")
    readonly_fields = ("public_id", "created_at", "visitor_hash")


@admin.register(DownloadEvent)
class DownloadEventAdmin(admin.ModelAdmin):
    list_display = ("kind", "video", "bytes_count", "is_range_request", "created_at")
    list_filter = ("kind", "is_range_request")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False


@admin.register(Series)
class SeriesAdmin(admin.ModelAdmin):
    list_display = ("title", "is_published", "updated_at")
    list_filter = ("is_published",)
    search_fields = ("title", "description")
    prepopulated_fields = {"slug": ("title",)}


@admin.register(Season)
class SeasonAdmin(admin.ModelAdmin):
    list_display = ("series", "season_number", "title", "updated_at")
    list_filter = ("series",)
    search_fields = ("series__title", "title")


@admin.register(VideoTag)
class VideoTagAdmin(admin.ModelAdmin):
    list_display = ("name", "slug")
    search_fields = ("name",)
    prepopulated_fields = {"slug": ("name",)}


@admin.register(UploadSession)
class UploadSessionAdmin(admin.ModelAdmin):
    list_display = ("title", "owner", "status", "bytes_received", "expected_size", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("title", "original_filename", "owner__username")
    readonly_fields = (
        "public_id",
        "owner",
        "title",
        "original_filename",
        "expected_size",
        "bytes_received",
        "status",
        "video",
        "error_message",
        "created_at",
        "updated_at",
    )
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("action", "target_type", "target_id", "actor", "created_at")
    list_filter = ("action",)
    readonly_fields = ("actor", "action", "target_type", "target_id", "detail", "created_at")

    def has_add_permission(self, request):
        return False
