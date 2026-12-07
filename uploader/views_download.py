"""
Public download gateway (brief sections 10, 11 and 14).

Three URLs, deliberately small:

* ``/d/<public_id>/``        the download page (info, ads, one button)
* ``/d/<public_id>/start/``  mint a session + signed link, then redirect
* ``/dl/<token>/``           verify and stream bytes (Range supported)
* ``/t/<public_id>/``        poster frame, cacheable

Nothing here exposes a filesystem path, and every byte served is re-authorised
from the token and the stored session on each request.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

from django.conf import settings
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from uploader.models import AdPlacement, DownloadEvent, Season, Series, SiteSetting, Video
from uploader.services import delivery

SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")


def human_size(value: int) -> str:
    size = float(value or 0)
    for unit in SIZE_UNITS:
        if size < 1024 or unit == SIZE_UNITS[-1]:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def human_duration(seconds: float | None) -> str:
    if not seconds:
        return ""
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def _available_video(public_id: str) -> Video:
    video = get_object_or_404(Video, public_id=public_id)
    if not video.is_public:
        raise Http404("This video is not available.")
    return video


def _active_ads() -> dict[str, list[AdPlacement]]:
    setting = SiteSetting.load()
    if not setting.ads_enabled_globally:
        return {}
    grouped: dict[str, list[AdPlacement]] = {}
    for ad in AdPlacement.objects.filter(is_active=True).order_by("slot", "display_order"):
        grouped.setdefault(ad.slot, []).append(ad)
    return grouped


@require_GET
def download_page(request, public_id: str):
    video = _available_video(public_id)
    context = {
        "video": video,
        "is_premium": False,
        "ads": _active_ads(),
        "size_label": human_size(video.size_bytes),
        "duration_label": human_duration(video.duration_seconds),
        "brand_name": getattr(settings, "DOWNLOAD_BRAND_NAME", ""),
        "token_ttl_minutes": int(SiteSetting.load().download_token_ttl_minutes or 30),
        "has_thumbnail": bool(video.thumbnail_path),
    }
    response = render(request, "uploader/download_page.html", context)
    response["Cache-Control"] = "no-store"
    return response


@require_POST
def start_download(request, public_id: str):
    """Create the session, then hand the browser a signed, expiring URL."""
    video = _available_video(public_id)
    session = delivery.create_session(
        video, is_premium=False, request=request
    )
    token = delivery.issue_token(session)
    response = redirect("download_file", token=token)
    response["Cache-Control"] = "no-store"
    return response


@require_GET
def download_file(request, token: str):
    try:
        session = delivery.verify_token(token)
    except delivery.TokenExpired:
        payload = delivery.peek_token(token)
        video = (
            Video.objects.filter(public_id=payload.video_id).first() if payload else None
        )
        if video is not None:
            delivery.record_expired(video, "token expired")
            # Brief section 10: expired links return to the page that can mint a
            # fresh one, never to a dead end.
            return redirect("download_page", public_id=video.public_id)
        return render(request, "uploader/link_invalid.html", status=410)
    except delivery.TokenInvalid as exc:
        delivery.record_invalid(None, str(exc))
        return render(request, "uploader/link_invalid.html", status=410)

    try:
        response = delivery.serve_video(request, session)
    except delivery.DeliveryError as exc:
        delivery.record_failure(session, exc.code)
        return render(
            request,
            "uploader/link_invalid.html",
            {"detail": "The stored file could not be read."},
            status=404,
        )
    response["Cache-Control"] = "private, no-store"
    return response


@require_GET
def serve_thumbnail(request, public_id: str):
    video = get_object_or_404(Video, public_id=public_id, publication_status="published")
    if not video.is_public:
        raise Http404("No thumbnail.")
    if not video.thumbnail_path:
        raise Http404("No thumbnail.")
    return _serve_image(video.thumbnail_path)


def _serve_image(relative_path: str):
    root = Path(settings.VIDEO_ROOT).resolve()
    path = (root / relative_path).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise Http404("No image.") from exc
    if not path.is_file():
        raise Http404("No image.")
    content_type = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    if content_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
        raise Http404("No image.")
    response = FileResponse(path.open("rb"), content_type=content_type)
    response["Cache-Control"] = "public, max-age=86400"
    return response


def _public_video_context(request, video: Video, *, series=None, season=None):
    return {
        "video": video,
        "series": series or (season.series if season else None),
        "season": season or video.season,
        "is_premium": False,
        "ads": _active_ads(),
        "size_label": human_size(video.size_bytes),
        "duration_label": human_duration(video.duration_seconds),
        "brand_name": getattr(settings, "DOWNLOAD_BRAND_NAME", ""),
        "token_ttl_minutes": int(SiteSetting.load().download_token_ttl_minutes or 30),
        "has_thumbnail": bool(video.thumbnail_path),
    }


@require_GET
def video_page(request, slug: str):
    video = (
        Video.objects.select_related("season", "season__series")
        .prefetch_related("tags")
        .filter(slug=slug)
        .first()
    )
    if video is None:
        video = (
            Video.objects.select_related("season", "season__series")
            .prefetch_related("tags")
            .filter(public_id=slug)
            .first()
        )
    if video is None:
        video = (
            Video.objects.select_related("season", "season__series")
            .prefetch_related("tags")
            .filter(slug__startswith=f"{slug}-")
            .order_by("-created_at")
            .first()
        )
    if video is None:
        raise Http404("This video is not available.")

    if request.resolver_match.url_name in {"video_page_movie_alias", "video_page_alias"}:
        if video.is_public:
            return redirect(video.public_url)
    elif slug == video.public_id and video.is_public:
        return redirect(video.public_url)

    if not video.is_public:        raise Http404("This video is not available.")
    response = render(
        request,
        "uploader/download_page.html",
        _public_video_context(request, video),
    )
    response["Cache-Control"] = "no-store"
    return response


@require_GET
def series_page(request, slug: str):
    series = get_object_or_404(Series, slug=slug, is_published=True)
    seasons = series.seasons.order_by("season_number")
    for season in seasons:
        episodes = season.episodes.filter(
            status=Video.Status.READY,
            deleted_at__isnull=True,
            publication_status="published",
        ).order_by("episode_number", "title")
        season.public_episode_page = Paginator(episodes, 20).get_page(
            request.GET.get(f"season_{season.pk}")
        )
    return render(
        request,
        "uploader/series_page.html",
        {"series": series, "seasons": seasons},
    )


@require_GET
def season_page(request, slug: str, season_number: int):
    season = get_object_or_404(
        Season.objects.select_related("series"),
        series__slug=slug,
        series__is_published=True,
        season_number=season_number,
    )
    episodes = season.episodes.filter(
        status=Video.Status.READY,
        deleted_at__isnull=True,
        publication_status="published",
    ).order_by("episode_number", "title")
    return render(
        request,
        "uploader/season_page.html",
        {
            "series": season.series,
            "season": season,
            "episode_page": Paginator(episodes, 50).get_page(request.GET.get("page")),
        },
    )


@require_GET
def episode_page(request, slug: str, season_number: int, episode_number: int):
    video = get_object_or_404(
        Video.objects.select_related("season", "season__series").prefetch_related("tags"),
        season__series__slug=slug,
        season__series__is_published=True,
        season__season_number=season_number,
        episode_number=episode_number,
        publication_status="published",
        status=Video.Status.READY,
        deleted_at__isnull=True,
    )
    response = render(
        request,
        "uploader/download_page.html",
        _public_video_context(request, video, season=video.season),
    )
    response["Cache-Control"] = "no-store"
    return response


@require_GET
def serve_series_poster(request, slug: str):
    series = get_object_or_404(Series, slug=slug, is_published=True)
    if not series.poster_path:
        raise Http404("No poster.")
    return _serve_image(series.poster_path)
