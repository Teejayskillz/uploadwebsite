"""Public (unauthenticated) views that are safe to expose."""

from __future__ import annotations

import shutil
from pathlib import Path

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST


@never_cache
@require_http_methods(["GET", "POST"])
def frontend_login(request):
    if request.user.is_authenticated:
        if request.user.is_staff:
            return redirect("manage_dashboard")
        logout(request)
    error = ""
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_active and user.is_staff:
            login(request, user)
            return redirect(request.POST.get("next") or "manage_dashboard")
        error = "Invalid administrator credentials."
    return render(request, "uploader/frontend_login.html", {"error": error, "next": request.GET.get("next", "")})


@require_POST
def frontend_logout(request):
    logout(request)
    return redirect("frontend_login")


@never_cache
@require_GET
def healthz(request):
    """
    Liveness/readiness probe.

    Reports only coarse booleans and byte counts: never hostnames, paths,
    secrets or error text, because this endpoint is world-readable.

    ``storage_ready`` exists because a missing ``VIDEO_ROOT`` used to surface as
    ``free_bytes: 0``, which looks like a full disk instead of a misconfiguration.
    """
    db_ok = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        db_ok = False

    video_root = Path(settings.VIDEO_ROOT)
    storage_ready = video_root.is_dir()
    free_bytes: int | None = None
    if storage_ready:
        try:
            free_bytes = shutil.disk_usage(str(video_root)).free
        except OSError:
            storage_ready = False

    tooling = {
        "ffmpeg": Path(settings.FFMPEG_BINARY).is_file(),
        "ffprobe": Path(settings.FFPROBE_BINARY).is_file(),
    }

    return JsonResponse(
        {
            "ok": db_ok and storage_ready,
            "database": db_ok,
            "storage_ready": storage_ready,
            "free_bytes": free_bytes,
            "media_tooling": tooling,
            "service": "nzdworld-uploader",
        }
    )
