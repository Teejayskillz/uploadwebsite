"""Staff-only administration for the storage service.

Everything here is gated by ``is_staff`` (Django admin). The public download
gateway never touches these models directly through admin URLs.
"""

import secrets

from django.contrib import admin, messages
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils.html import format_html

from .models import (
    AdPlacement,
    ApiClient,
    ApiNonce,
    AuditLog,
    BrandRule,
    DownloadEvent,
    DownloadSession,
    ImportJob,
    JobLog,
    PremiumAssertion,
    SiteSetting,
    Video,
)
from .services.api_auth import derive_key


@admin.register(SiteSetting)
class SiteSettingAdmin(admin.ModelAdmin):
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
        # Jobs are created through the API/queue, never by hand.
        return False


@admin.register(DownloadSession)
class DownloadSessionAdmin(admin.ModelAdmin):
    list_display = (
        "public_id",
        "video",
        "is_premium",
        "status",
        "range_requests",
        "bytes_served",
        "created_at",
    )
    list_filter = ("status", "is_premium")
    search_fields = ("public_id", "video__stored_filename", "premium_subject")
    readonly_fields = ("public_id", "created_at", "visitor_hash")


@admin.register(DownloadEvent)
class DownloadEventAdmin(admin.ModelAdmin):
    list_display = ("kind", "video", "bytes_count", "is_range_request", "created_at")
    list_filter = ("kind", "is_range_request")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False


@admin.register(ApiClient)
class ApiClientAdmin(admin.ModelAdmin):
    change_form_template = "admin/uploader/apiclient/change_form.html"
    list_display = ("name", "key_id", "is_active", "last_used_at", "request_count", "rotate_action")
    list_filter = ("is_active",)
    readonly_fields = ("key_id", "secret_hash", "last_used_at", "request_count")
    fields = ("name", "key_id", "permissions", "is_active", "secret_hash", "last_used_at", "request_count")

    @admin.display(description="Actions")
    def rotate_action(self, obj: ApiClient):
        rotate_url = reverse("admin:uploader_apiclient_rotate", args=[obj.pk])
        return format_html(
            '<form action="{}" method="post" style="display:inline;" '
            'onsubmit="return confirm(\'Generate a new secret for {}? The previous secret will stop working immediately.\');">'
            '{}<button type="submit" class="button" style="padding: 2px 8px; font-size: 11px;">Rotate Secret</button></form>',
            rotate_url,
            obj.name,
            format_html('<input type="hidden" name="csrfmiddlewaretoken" value="">')
        )

    def get_readonly_fields(self, request, obj=None):
        # On creation, secret_hash and key_id are auto-generated
        if obj is None:
            return ("secret_hash", "last_used_at", "request_count")
        return self.readonly_fields

    def get_fields(self, request, obj=None):
        if obj is None:
            return ("name", "key_id", "permissions", "is_active")
        return self.fields

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "<path:object_id>/rotate/",
                self.admin_site.admin_view(self.rotate_secret_view),
                name="uploader_apiclient_rotate",
            ),
            path(
                "<path:object_id>/credentials/",
                self.admin_site.admin_view(self.credentials_view),
                name="uploader_apiclient_credentials",
            ),
        ]
        return custom_urls + urls

    def save_model(self, request, obj, form, change):
        if not change:
            # Creating a new API client: generate random key_id if blank, and generate secret
            if not obj.key_id:
                obj.key_id = secrets.token_hex(8)
            raw_secret = secrets.token_urlsafe(32)
            obj.secret_hash = derive_key(raw_secret)
            if not obj.permissions:
                obj.permissions = ["import", "status"]
            super().save_model(request, obj, form, change)
            request.session[f"_new_api_secret_{obj.pk}"] = raw_secret
        else:
            super().save_model(request, obj, form, change)

    def response_add(self, request, obj, post_url_continue=None):
        if f"_new_api_secret_{obj.pk}" in request.session:
            return HttpResponseRedirect(
                reverse("admin:uploader_apiclient_credentials", args=[obj.pk])
            )
        return super().response_add(request, obj, post_url_continue)

    def rotate_secret_view(self, request, object_id):
        if request.method != "POST":
            return HttpResponseRedirect(reverse("admin:uploader_apiclient_change", args=[object_id]))
        client = get_object_or_404(ApiClient, pk=object_id)
        raw_secret = secrets.token_urlsafe(32)
        client.secret_hash = derive_key(raw_secret)
        client.save(update_fields=["secret_hash"])
        request.session[f"_new_api_secret_{client.pk}"] = raw_secret
        messages.success(request, f"New secret generated for {client.name}.")
        return HttpResponseRedirect(
            reverse("admin:uploader_apiclient_credentials", args=[client.pk])
        )

    def credentials_view(self, request, object_id):
        client = get_object_or_404(ApiClient, pk=object_id)
        session_key = f"_new_api_secret_{client.pk}"
        raw_secret = request.session.pop(session_key, None)
        if not raw_secret:
            messages.warning(
                request,
                "The secret is only displayed once upon generation and is no longer available in session. "
                "You can rotate the secret to generate a new one anytime."
            )
            return HttpResponseRedirect(reverse("admin:uploader_apiclient_change", args=[client.pk]))

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "client": client,
            "raw_secret": raw_secret,
            "title": f"API Credentials: {client.name}",
        }
        return render(request, "admin/uploader/apiclient/secret_display.html", context)


@admin.register(ApiNonce)
class ApiNonceAdmin(admin.ModelAdmin):
    list_display = ("key_id", "nonce", "created_at", "expires_at")
    readonly_fields = ("key_id", "nonce", "created_at", "expires_at")


@admin.register(PremiumAssertion)
class PremiumAssertionAdmin(admin.ModelAdmin):
    list_display = ("subject_id", "is_premium", "expires_at", "verified_at")
    list_filter = ("is_premium",)
    readonly_fields = ("verified_at",)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("action", "target_type", "target_id", "actor", "created_at")
    list_filter = ("action",)
    readonly_fields = ("actor", "action", "target_type", "target_id", "detail", "created_at")

    def has_add_permission(self, request):
        return False
