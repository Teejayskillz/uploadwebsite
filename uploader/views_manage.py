"""Staff-only dashboards and catalogue management views."""

from __future__ import annotations

import logging
from functools import wraps
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate, TruncMonth
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from uploader.forms import MovieURLForm, SeasonForm, SeriesForm, VideoForm
from uploader.models import (
    AdPlacement,
    AuditLog,
    DownloadEvent,
    DownloadSession,
    ImportJob,
    Season,
    Series,
    SiteSetting,
    UploadSession,
    Video,
)
from uploader.services import queue, storage_admin, uploads, urlcheck

logger = logging.getLogger("uploader")
VIDEO_PAGE_SIZE = 25
SERIES_PAGE_SIZE = 20


def staff_required(view_func):
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/login/?next={request.path}")
        if not request.user.is_staff:
            return HttpResponseForbidden("Administrator access is required.")
        return view_func(request, *args, **kwargs)
    return wrapped


def _actor(request) -> str:
    return getattr(request.user, "username", "") or ""


def _video_queryset():
    return Video.objects.select_related("season", "season__series").prefetch_related("tags")


@require_GET
@staff_required
def dashboard(request):
    setting = SiteSetting.load()
    stats = storage_admin.stats()
    query = request.GET.get("q", "").strip()
    publication_status = request.GET.get("status", "").strip()
    videos = _video_queryset().exclude(status=Video.Status.DELETED)
    if query:
        videos = videos.filter(
            Q(title__icontains=query)
            | Q(description__icontains=query)
            | Q(stored_filename__icontains=query)
            | Q(original_filename__icontains=query)
            | Q(tags__name__icontains=query)
        ).distinct()
    if publication_status in Video.PublicationStatus.values:
        videos = videos.filter(publication_status=publication_status)

    page_obj = Paginator(videos.order_by("-created_at"), VIDEO_PAGE_SIZE).get_page(
        request.GET.get("page")
    )
    live_videos = Video.objects.exclude(status=Video.Status.DELETED)
    context = {
        "stats": stats,
        "orphans": storage_admin.find_orphans()[:25],
        "missing": storage_admin.find_missing_files()[:20],
        "partials": storage_admin.find_partials()[:20],
        "duplicates": storage_admin.duplicate_hashes()[:20],
        "recent_jobs": ImportJob.objects.select_related("video").order_by("-created_at")[:10],
        "recent_uploads": _video_queryset().order_by("-created_at")[:8],
        "ads_enabled": setting.ads_enabled_globally,
        "setting": setting,
        "now": timezone.now(),
        "page_obj": page_obj,
        "query": query,
        "publication_status": publication_status,
        "series_count": Series.objects.count(),
        "season_count": Season.objects.count(),
        "episode_count": live_videos.filter(season__isnull=False).count(),
        "processing_jobs": ImportJob.objects.filter(status__in=ImportJob.ACTIVE_STATUSES).count(),
        "failed_jobs": ImportJob.objects.filter(status=ImportJob.Status.FAILED).count(),
        "draft_count": live_videos.filter(
            publication_status=Video.PublicationStatus.DRAFT
        ).count(),
        "published_count": live_videos.filter(
            publication_status=Video.PublicationStatus.PUBLISHED
        ).count(),
        "video_count": live_videos.count(),
    }
    return render(request, "uploader/manage_dashboard_premium.html", context)


@require_GET
@staff_required
def analytics(request):
    now = timezone.now()
    since = now - timedelta(days=30)
    sessions = DownloadSession.objects.all()
    completed = sessions.filter(status=DownloadSession.Status.COMPLETED)

    totals = {
        "sessions": sessions.count(),
        "completed": completed.count(),
        "bytes_served": sessions.aggregate(total=Sum("bytes_served"))["total"] or 0,
        "range_requests": sessions.aggregate(total=Sum("range_requests"))["total"] or 0,
        "failed": sessions.filter(status=DownloadSession.Status.FAILED).count(),
    }
    conversion = (totals["completed"] / totals["sessions"] * 100) if totals["sessions"] else 0.0
    daily = (
        sessions.filter(created_at__gte=since)
        .annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(total=Count("id"), done=Count("id", filter=Q(status="completed")))
        .order_by("day")
    )
    monthly = (
        sessions.annotate(month=TruncMonth("created_at"))
        .values("month")
        .annotate(total=Count("id"))
        .order_by("-month")[:6]
    )
    top_videos = (
        Video.objects.annotate(
            download_count=Count("sessions", filter=Q(sessions__status="completed")),
            bytes_served=Sum("sessions__bytes_served"),
        )
        .filter(download_count__gt=0)
        .order_by("-download_count")[:10]
    )
    errors = (
        DownloadEvent.objects.filter(
            kind__in=[
                DownloadEvent.Kind.FAILED,
                DownloadEvent.Kind.TOKEN_EXPIRED,
                DownloadEvent.Kind.TOKEN_INVALID,
            ]
        )
        .order_by("-created_at")[:20]
    )
    return render(
        request,
        "uploader/manage_analytics.html",
        {
            "totals": totals,
            "conversion": round(conversion, 1),
            "daily": list(daily),
            "monthly": list(monthly),
            "top_videos": top_videos,
            "errors": errors,
            "since": since,
            "now": now,
        },
    )


@require_http_methods(["GET", "POST"])
@staff_required
def movie_upload(request):
    initial = {}
    season_id = request.GET.get("season")
    if season_id:
        season = Season.objects.filter(pk=season_id).first()
        if season:
            initial.update(season=season.pk, episode_number=season.next_episode_number)
    form = MovieURLForm(initial=initial)
    url_result = None
    if request.method == "POST":
        form = MovieURLForm(request.POST, request.FILES)
        if form.is_valid():
            data = form.cleaned_data
            url_result = urlcheck.verify_url(data["source_url"])
            if url_result.status == "invalid":
                form.add_error("source_url", url_result.reason)
            else:
                try:
                    job = queue.enqueue_import(
                        source_url=data["source_url"].strip(),
                        title_hint=data["title"].strip(),
                        filename_mode=(ImportJob.FilenameMode.MANUAL if data["requested_filename"].strip() else ImportJob.FilenameMode.AUTO),
                        requested_filename=data["requested_filename"].strip(),
                        created_by=_actor(request),
                        description=data["description"],
                        publication_status=data["publication_status"],
                        tags_text=data["tags_text"],
                        season=data["season"],
                        episode_number=data["episode_number"],
                        episode_title=data["episode_title"],
                    )
                    if data.get("thumbnail"):
                        job.poster_temp_path = uploads.save_temporary_poster(data["thumbnail"], job.public_id)
                        job.save(update_fields=["poster_temp_path", "updated_at"])
                except (queue.DuplicateImport, queue.QueueError, uploads.UploadError) as exc:
                    form.add_error(None, str(exc))
                else:
                    launched, dispatch_message = queue.start_worker(max_jobs=1)
                    if launched:
                        messages.success(request, "Movie import queued and a queue worker was launched.")
                    else:
                        messages.warning(request, dispatch_message)
                    return redirect("manage_queue")
    return render(request, "uploader/manage_movie_upload.html", {"form": form, "url_result": url_result})


@require_http_methods(["GET", "POST"])
@staff_required
def video_create(request):
    initial = {}
    season_id = request.GET.get("season")
    if season_id:
        season = Season.objects.filter(pk=season_id).first()
        if season is not None:
            initial.update(season=season.pk, episode_number=season.next_episode_number)
    form = VideoForm(initial=initial)
    if request.method == "POST":
        form = VideoForm(request.POST, request.FILES, require_file=True)
        if form.is_valid():
            upload = form.cleaned_data["video_file"]
            data = dict(form.cleaned_data)
            data["original_filename"] = upload.name
            data["expected_size"] = upload.size
            session = None
            try:
                session = uploads.create_upload_session(
                    owner=request.user,
                    data=data,
                    poster=form.cleaned_data.get("thumbnail"),
                )
                video = uploads.write_complete_upload(session, upload)
            except (uploads.UploadError, IntegrityError) as exc:
                if session is not None:
                    uploads.fail_upload(session, str(exc))
                form.add_error(None, str(exc))
            else:
                messages.success(request, f"Uploaded “{video.title}”.")
                if video.publication_status == Video.PublicationStatus.PUBLISHED:
                    return redirect(video.public_url)
                return redirect("manage_video_edit", slug=video.slug)
    return render(
        request,
        "uploader/manage_video_form.html",
        {"form": form, "is_new": True, "page_title": "Upload a video"},
    )


@require_http_methods(["GET", "POST"])
@staff_required
def video_edit(request, slug: str):
    video = get_object_or_404(_video_queryset(), slug=slug)
    form = VideoForm(instance=video)
    if request.method == "POST":
        form = VideoForm(request.POST, request.FILES, instance=video)
        if form.is_valid():
            if form.cleaned_data.get("video_file"):
                form.add_error("video_file", "Video files are not replaced from the edit screen.")
            else:
                new_poster = ""
                try:
                    if form.cleaned_data.get("thumbnail"):
                        new_poster = uploads.save_public_poster(
                            form.cleaned_data["thumbnail"], video.public_id
                        )
                    with transaction.atomic():
                        locked = Video.objects.select_for_update().get(pk=video.pk)
                        locked.title = form.cleaned_data["title"].strip()
                        locked.description = form.cleaned_data["description"]
                        locked.publication_status = form.cleaned_data["publication_status"]
                        locked.season = form.cleaned_data["season"]
                        locked.episode_number = form.cleaned_data["episode_number"]
                        locked.episode_title = form.cleaned_data["episode_title"]
                        if locked.season is None:
                            locked.episode_number = None
                            locked.episode_title = ""
                        if new_poster:
                            locked.thumbnail_path = new_poster
                        locked.save()
                        uploads.save_tags(locked, form.cleaned_data["tags_text"])
                    messages.success(request, "Video details saved.")
                    return redirect("manage_dashboard")
                except (uploads.UploadError, IntegrityError) as exc:
                    if new_poster:
                        (Path(settings.VIDEO_ROOT) / new_poster).unlink(missing_ok=True)
                    form.add_error(None, str(exc))
    return render(
        request,
        "uploader/manage_video_form.html",
        {
            "form": form,
            "is_new": False,
            "video": video,
            "page_title": f"Edit {video.title}",
        },
    )


@require_POST
@staff_required
def upload_start(request):
    form = VideoForm(request.POST, request.FILES)
    if not form.is_valid():
        errors = "; ".join(
            error for field_errors in form.errors.values() for error in field_errors
        )
        return JsonResponse({"error": errors}, status=400)
    data = dict(form.cleaned_data)
    data["original_filename"] = form.cleaned_data["original_filename"]
    data["expected_size"] = form.cleaned_data["expected_size"]
    if not data["original_filename"] or not data["expected_size"]:
        return JsonResponse({"error": "Select a video file before uploading."}, status=400)
    try:
        session = uploads.create_upload_session(
            owner=request.user,
            data=data,
            poster=form.cleaned_data.get("thumbnail"),
        )
    except (uploads.UploadError, IntegrityError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(
        {
            "upload_id": session.public_id,
            "chunk_size": settings.UPLOAD_CHUNK_SIZE_BYTES,
            "chunk_url": f"/manage/uploads/{session.public_id}/chunk/",
            "finish_url": f"/manage/uploads/{session.public_id}/finish/",
        },
        status=201,
    )


@require_POST
@staff_required
def upload_chunk(request, public_id: str):
    session = get_object_or_404(UploadSession, public_id=public_id, owner=request.user)
    chunk = request.FILES.get("chunk")
    try:
        offset = int(request.POST.get("offset", ""))
    except ValueError:
        return JsonResponse({"error": "A valid upload offset is required."}, status=400)
    if chunk is None:
        return JsonResponse({"error": "Upload chunk is missing."}, status=400)
    try:
        received = uploads.receive_chunk(session, chunk, offset=offset)
    except uploads.UploadError as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    return JsonResponse({"bytes_received": received, "expected_size": session.expected_size})


@require_POST
@staff_required
def upload_finish(request, public_id: str):
    session = get_object_or_404(UploadSession, public_id=public_id, owner=request.user)
    try:
        video = uploads.finalize_upload(session)
    except (uploads.UploadError, IntegrityError) as exc:
        uploads.fail_upload(session, str(exc))
        return JsonResponse({"error": str(exc)}, status=400)
    except Exception:
        logger.exception("Unexpected error finalizing upload %s", public_id)
        uploads.fail_upload(session, "The video could not be stored.")
        return JsonResponse({"error": "The video could not be stored."}, status=500)
    destination = (
        video.public_url
        if video.publication_status == Video.PublicationStatus.PUBLISHED
        else f"/manage/videos/{video.slug}/edit/"
    )
    return JsonResponse({"url": destination, "video_id": video.public_id}, status=201)


@require_GET
@staff_required
def movie_library(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    sort = request.GET.get("sort", "recent")
    movies = _video_queryset().exclude(status=Video.Status.DELETED)
    if query:
        movies = movies.filter(
            Q(title__icontains=query) | Q(description__icontains=query) |
            Q(stored_filename__icontains=query) | Q(tags__name__icontains=query)
        ).distinct()
    if status in Video.PublicationStatus.values:
        movies = movies.filter(publication_status=status)
    if sort == "title":
        movies = movies.order_by("title")
    elif sort == "size":
        movies = movies.order_by("-size_bytes")
    else:
        movies = movies.order_by("-created_at")
    page_obj = Paginator(movies, 24).get_page(request.GET.get("page"))
    return render(request, "uploader/manage_movie_library.html", {
        "page_obj": page_obj, "query": query, "status": status, "sort": sort
    })


@require_GET
@staff_required
def upload_queue(request):
    queue.recover_stuck_queued_jobs(age_minutes=30)
    jobs = ImportJob.objects.select_related("video").order_by("-created_at")
    status = request.GET.get("status", "").strip()
    if status:
        jobs = jobs.filter(status=status)
    page_obj = Paginator(jobs, 25).get_page(request.GET.get("page"))
    completed_job = (
        ImportJob.objects.select_related("video")
        .filter(status=ImportJob.Status.COMPLETED, video__isnull=False)
        .order_by("-updated_at")
        .first()
    )
    completed_public_url = ""
    if completed_job and completed_job.video:
        completed_public_url = completed_job.video.absolute_public_url
    return render(request, "uploader/manage_queue.html", {
        "page_obj": page_obj, "status": status,
        "statuses": ImportJob.Status.choices,
        "completed_job": completed_job,
        "completed_public_url": completed_public_url,
    })


@require_POST
@staff_required
def dispatch_queue(request):
    queued_count = ImportJob.objects.filter(status=ImportJob.Status.QUEUED).count()
    if queued_count == 0:
        messages.info(request, "There are no queued movie imports.")
        return redirect("manage_queue")
    launched, dispatch_message = queue.start_worker(max_jobs=queued_count)
    if launched:
        messages.success(request, f"Queue worker launched for {queued_count} queued import(s).")
    else:
        messages.warning(request, dispatch_message)
    return redirect("manage_queue")


@require_POST
@staff_required
def cancel_job(request, public_id: str):
    job = get_object_or_404(ImportJob, public_id=public_id)
    try:
        queue.request_cancel(job)
        messages.success(request, "Import cancellation requested.")
    except queue.QueueError as exc:
        messages.error(request, str(exc))
    return redirect("manage_queue")


@require_GET
@staff_required
def storage(request):
    stats = storage_admin.stats()
    return render(request, "uploader/manage_storage.html", {
        "stats": stats,
        "missing": storage_admin.find_missing_files()[:50],
        "orphans": storage_admin.find_orphans()[:50],
        "partials": storage_admin.find_partials()[:50],
        "duplicates": storage_admin.duplicate_hashes()[:50],
    })


@require_http_methods(["GET", "POST"])
@staff_required
def account(request):
    if request.method == "POST":
        first_name = (request.POST.get("first_name") or "")[:150]
        last_name = (request.POST.get("last_name") or "")[:150]
        email = (request.POST.get("email") or "")[:254]
        request.user.first_name = first_name
        request.user.last_name = last_name
        request.user.email = email
        request.user.save(update_fields=["first_name", "last_name", "email"])
        password = request.POST.get("new_password") or ""
        if password:
            request.user.set_password(password)
            request.user.save(update_fields=["password"])
            messages.success(request, "Account and password updated. Sign in again with the new password.")
            return redirect("frontend_login")
        messages.success(request, "Account details updated.")
    return render(request, "uploader/manage_account.html", {"account_user": request.user})


@require_http_methods(["GET", "POST"])
@staff_required
def system_settings(request):
    setting = SiteSetting.load()
    if request.method == "POST":
        setting.ads_enabled_globally = request.POST.get("ads_enabled") == "on"
        try:
            setting.max_file_size_bytes = max(1, int(float(request.POST.get("max_file_gb", "4")) * 1024**3))
        except (TypeError, ValueError):
            pass
        setting.brand_suffix = (request.POST.get("brand_suffix") or "").strip()[:64]
        setting.save()
        messages.success(request, "Platform settings saved.")
        return redirect("manage_settings")
    max_file_gb = max(1, round(setting.max_file_size_bytes / (1024**3), 2))
    return render(request, "uploader/manage_settings.html", {"setting": setting, "max_file_gb": max_file_gb})


@require_GET
@staff_required
def series_list(request):
    query = request.GET.get("q", "").strip()
    series = Series.objects.annotate(
        season_count=Count("seasons", distinct=True),
        episode_count=Count("seasons__episodes", distinct=True),
    )
    if query:
        series = series.filter(Q(title__icontains=query) | Q(description__icontains=query))
    page_obj = Paginator(series.order_by("title"), SERIES_PAGE_SIZE).get_page(
        request.GET.get("page")
    )
    return render(
        request,
        "uploader/manage_series_list.html",
        {"page_obj": page_obj, "query": query},
    )


@require_http_methods(["GET", "POST"])
@staff_required
def series_create(request):
    form = SeriesForm()
    if request.method == "POST":
        form = SeriesForm(request.POST, request.FILES)
        if form.is_valid():
            poster_path = ""
            try:
                if form.cleaned_data.get("poster"):
                    poster_path = uploads.save_public_poster(
                        form.cleaned_data["poster"], form.cleaned_data["title"]
                    )
                with transaction.atomic():
                    series = Series(
                        title=form.cleaned_data["title"].strip(),
                        description=form.cleaned_data["description"],
                        is_published=form.cleaned_data["is_published"],
                        poster_path=poster_path,
                    )
                    series.save()
                messages.success(request, "Series created.")
                return redirect("manage_series_edit", slug=series.slug)
            except (uploads.UploadError, IntegrityError) as exc:
                if poster_path:
                    (Path(settings.VIDEO_ROOT) / poster_path).unlink(missing_ok=True)
                form.add_error(None, str(exc))
    return render(
        request,
        "uploader/manage_series_form.html",
        {"form": form, "is_new": True, "page_title": "Create a series"},
    )


@require_http_methods(["GET", "POST"])
@staff_required
def series_edit(request, slug: str):
    series = get_object_or_404(Series, slug=slug)
    form = SeriesForm(instance=series)
    if request.method == "POST":
        form = SeriesForm(request.POST, request.FILES, instance=series)
        if form.is_valid():
            poster_path = ""
            try:
                if form.cleaned_data.get("poster"):
                    poster_path = uploads.save_public_poster(
                        form.cleaned_data["poster"], series.slug
                    )
                with transaction.atomic():
                    locked = Series.objects.select_for_update().get(pk=series.pk)
                    locked.title = form.cleaned_data["title"].strip()
                    locked.description = form.cleaned_data["description"]
                    locked.is_published = form.cleaned_data["is_published"]
                    if poster_path:
                        locked.poster_path = poster_path
                    locked.save()
                messages.success(request, "Series details saved.")
                return redirect("manage_series_edit", slug=series.slug)
            except (uploads.UploadError, IntegrityError) as exc:
                if poster_path:
                    (Path(settings.VIDEO_ROOT) / poster_path).unlink(missing_ok=True)
                form.add_error(None, str(exc))
    seasons = series.seasons.order_by("season_number")
    for season in seasons:
        season.episode_page = Paginator(
            season.episodes.order_by("episode_number", "title"), 20
        ).get_page(request.GET.get(f"season_{season.pk}"))
    return render(
        request,
        "uploader/manage_series_form.html",
        {
            "form": form,
            "is_new": False,
            "series": series,
            "seasons": seasons,
            "page_title": f"Manage {series.title}",
        },
    )


@require_POST
@staff_required
def series_delete(request, slug: str):
    series = get_object_or_404(Series, slug=slug)
    poster = series.poster_path
    series_id, series_title = series.pk, series.title
    with transaction.atomic():
        Video.objects.filter(season__series=series).update(
            season=None, episode_number=None, episode_title=""
        )
        series.delete()
        AuditLog.objects.create(
            actor=_actor(request),
            action="series_deleted",
            target_type="Series",
            target_id=str(series_id),
            detail={"title": series_title, "video_files_preserved": True},
        )
    if poster:
        path = (Path(settings.VIDEO_ROOT) / poster).resolve()
        root = Path(settings.VIDEO_ROOT).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            logger.warning("Skipped unsafe series poster path for series %s", series_id)
        else:
            path.unlink(missing_ok=True)
    messages.success(request, "Series removed. Existing video files and video records were kept.")
    return redirect("manage_series_list")


@require_http_methods(["GET", "POST"])
@staff_required
def season_create(request, slug: str):
    series = get_object_or_404(Series, slug=slug)
    form = SeasonForm(series=series)
    if request.method == "POST":
        form = SeasonForm(request.POST, series=series)
        if form.is_valid():
            season = Season(
                series=series,
                season_number=form.cleaned_data["season_number"],
                title=form.cleaned_data["title"],
                description=form.cleaned_data["description"],
            )
            try:
                with transaction.atomic():
                    season.save()
            except IntegrityError:
                form.add_error("season_number", "This series already has that season number.")
            else:
                messages.success(request, "Season created.")
                return redirect("manage_series_edit", slug=series.slug)
    return render(
        request,
        "uploader/manage_season_form.html",
        {"form": form, "series": series, "is_new": True, "page_title": "Add a season"},
    )


@require_http_methods(["GET", "POST"])
@staff_required
def season_edit(request, slug: str, season_number: int):
    series = get_object_or_404(Series, slug=slug)
    season = get_object_or_404(Season, series=series, season_number=season_number)
    form = SeasonForm(series=series, instance=season)
    if request.method == "POST":
        form = SeasonForm(request.POST, series=series, instance=season)
        if form.is_valid():
            season.season_number = form.cleaned_data["season_number"]
            season.title = form.cleaned_data["title"]
            season.description = form.cleaned_data["description"]
            try:
                with transaction.atomic():
                    season.save()
            except IntegrityError:
                form.add_error("season_number", "This series already has that season number.")
            else:
                messages.success(request, "Season details saved.")
                return redirect("manage_series_edit", slug=series.slug)
    return render(
        request,
        "uploader/manage_season_form.html",
        {
            "form": form,
            "series": series,
            "season": season,
            "is_new": False,
            "page_title": f"Edit {season}",
        },
    )


@require_POST
@staff_required
def season_delete(request, slug: str, season_number: int):
    series = get_object_or_404(Series, slug=slug)
    season = get_object_or_404(Season, series=series, season_number=season_number)
    episode_count = season.episodes.count()
    with transaction.atomic():
        season.episodes.update(season=None, episode_number=None, episode_title="")
        season.delete()
    messages.success(
        request,
        f"Season removed; {episode_count} episode record(s) and their files were preserved as standalone videos.",
    )
    return redirect("manage_series_edit", slug=series.slug)


@require_POST
@staff_required
def publish_video(request, public_id: str):
    video = get_object_or_404(Video, public_id=public_id)
    if not video.is_available:
        messages.error(request, "A deleted or unavailable movie cannot be published.")
        return redirect("manage_movies")
    video.publication_status = Video.PublicationStatus.PUBLISHED
    video.save(update_fields=["publication_status", "updated_at"])
    video.download_page_url = video.absolute_public_url
    video.save(update_fields=["download_page_url", "updated_at"])
    messages.success(request, f"Published “{video.title}”.")
    return redirect("manage_video_edit", slug=video.slug)


@require_POST
@staff_required
def delete_video(request, public_id: str):
    video = get_object_or_404(Video, public_id=public_id)
    storage_admin.delete_video(video, actor=_actor(request))
    messages.success(request, "Video file removed; its record remains in the catalogue history.")
    return redirect("manage_dashboard")


@require_POST
@staff_required
def delete_orphan(request):
    relative = (request.POST.get("relative") or "").strip()
    if relative:
        try:
            storage_admin.delete_orphan(relative, actor=_actor(request))
        except ValueError:
            messages.error(request, "That file path is outside the protected storage root.")
        else:
            messages.success(request, "Unreferenced file removed.")
    return redirect("manage_dashboard")


@require_POST
@staff_required
def cleanup_partials(request):
    removed = storage_admin.cleanup_partials()
    messages.success(request, f"Removed {removed} abandoned partial file(s).")
    return redirect("manage_dashboard")


@require_POST
@staff_required
def toggle_ads(request):
    setting = SiteSetting.load()
    setting.ads_enabled_globally = not setting.ads_enabled_globally
    setting.save(update_fields=["ads_enabled_globally", "updated_at"])
    return redirect("manage_dashboard")


@require_POST
@staff_required
def retry_job(request, public_id: str):
    from uploader.services import queue

    job = get_object_or_404(ImportJob, public_id=public_id)
    try:
        queue.retry_job(job)
    except (queue.QueueError, queue.DuplicateImport) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Import job queued again.")
    return redirect("manage_dashboard")
