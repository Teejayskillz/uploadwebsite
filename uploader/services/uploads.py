"""Chunked, disk-backed video uploads and their final storage workflow."""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils.text import slugify

from uploader.models import SiteSetting, UploadSession, Video, VideoTag
from uploader.services import media
from uploader.services.downloader import ensure_directory
from uploader.services.pipeline import allowed_extensions, check_capacity

logger = logging.getLogger("uploader")

CHUNK_SIZE = 64 * 1024
IMAGE_SIGNATURES = {
    ".jpg": lambda head: head.startswith(b"\xff\xd8\xff"),
    ".jpeg": lambda head: head.startswith(b"\xff\xd8\xff"),
    ".png": lambda head: head.startswith(b"\x89PNG\r\n\x1a\n"),
    ".gif": lambda head: head.startswith((b"GIF87a", b"GIF89a")),
    ".webp": lambda head: len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP",
}


class UploadError(Exception):
    """A validation, storage, or upload-state failure safe to show to staff."""


def _rooted_path(root: Path, relative: str) -> Path:
    root = root.resolve()
    path = (root / relative).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise UploadError("The upload path is invalid.") from exc
    return path


def _basename(name: str) -> str:
    return (name or "").replace("\\", "/").rsplit("/", 1)[-1][:255]


def _poster_extension(upload) -> str:
    extension = Path(_basename(upload.name)).suffix.lower()
    signature = IMAGE_SIGNATURES.get(extension)
    if not signature:
        raise UploadError("Poster must be a JPEG, PNG, GIF, or WebP image.")
    head = upload.read(16)
    upload.seek(0)
    if not signature(head):
        raise UploadError("Poster content does not match its image file type.")
    if upload.size <= 0 or upload.size > settings.MAX_POSTER_SIZE_BYTES:
        raise UploadError("Poster is empty or larger than the configured size limit.")
    return ".jpg" if extension == ".jpeg" else extension


def _write_upload(upload, destination: Path, *, max_bytes: int) -> tuple[int, str, bytes]:
    ensure_directory(destination.parent)
    digest = hashlib.sha256()
    size = 0
    head = b""
    try:
        with destination.open("wb") as target:
            for chunk in upload.chunks(CHUNK_SIZE):
                if not chunk:
                    continue
                size += len(chunk)
                if size > max_bytes:
                    raise UploadError("File exceeds the configured size limit.")
                if len(head) < 512:
                    head += chunk[:512 - len(head)]
                digest.update(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return size, digest.hexdigest(), head


def save_temporary_poster(upload, public_id: str) -> str:
    extension = _poster_extension(upload)
    relative = f"uploads/{public_id}.poster{extension}"
    path = _rooted_path(Path(settings.TEMP_ROOT), relative)
    try:
        _write_upload(upload, path, max_bytes=settings.MAX_POSTER_SIZE_BYTES)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return relative


def save_public_poster(upload, name_prefix: str) -> str:
    extension = _poster_extension(upload)
    now = datetime.now()
    relative = (
        f"posters/{now:%Y}/{now:%m}/"
        f"{slugify(name_prefix)[:80] or 'poster'}-{uuid.uuid4().hex[:8]}{extension}"
    )
    path = _rooted_path(Path(settings.VIDEO_ROOT), relative)
    try:
        _write_upload(upload, path, max_bytes=settings.MAX_POSTER_SIZE_BYTES)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return relative


def write_complete_upload(session: UploadSession, upload) -> Video:
    path = _rooted_path(Path(settings.TEMP_ROOT), session.temp_relative_path)
    size, _digest, _head = _write_upload(
        upload, path, max_bytes=session.expected_size
    )
    if size != session.expected_size:
        fail_upload(session, "The uploaded file size did not match the declared size.")
        raise UploadError("The uploaded file size did not match the declared size.")
    session.bytes_received = size
    session.save(update_fields=["bytes_received", "updated_at"])
    return finalize_upload(session)


def create_upload_session(*, owner, data: dict, poster=None) -> UploadSession:
    expected_size = int(data["expected_size"])
    setting = SiteSetting.load()
    if expected_size <= 0 or expected_size > setting.max_file_size_bytes:
        raise UploadError("Video is empty or larger than the configured size limit.")
    check_capacity(expected_size, setting)

    public_id = uuid.uuid4().hex
    relative = f"uploads/{public_id}.part"
    temp_path = _rooted_path(Path(settings.TEMP_ROOT), relative)
    ensure_directory(temp_path.parent)
    temp_path.touch(exist_ok=False)

    poster_relative = ""
    try:
        if poster is not None:
            poster_relative = save_temporary_poster(poster, public_id)
        session = UploadSession.objects.create(
            public_id=public_id,
            owner=owner,
            title=data["title"].strip()[:255],
            description=data.get("description", ""),
            original_filename=_basename(data["original_filename"]),
            requested_filename=_basename(data.get("requested_filename", "")),
            publication_status=data.get("publication_status", "draft"),
            tags_text=data.get("tags_text", ""),
            season=data.get("season"),
            episode_number=data.get("episode_number"),
            episode_title=data.get("episode_title", ""),
            expected_size=expected_size,
            temp_relative_path=relative,
            poster_temp_path=poster_relative,
        )
    except Exception:
        temp_path.unlink(missing_ok=True)
        if poster_relative:
            _rooted_path(Path(settings.TEMP_ROOT), poster_relative).unlink(missing_ok=True)
        raise
    return session


def receive_chunk(session: UploadSession, chunk, *, offset: int) -> int:
    if session.status != UploadSession.Status.UPLOADING:
        raise UploadError("This upload is no longer active.")
    expected_offset = int(session.bytes_received)
    if offset != expected_offset:
        raise UploadError(f"Upload offset mismatch; expected {expected_offset}.")
    chunk_limit = int(getattr(settings, "UPLOAD_CHUNK_SIZE_BYTES", 4 * 1024**2))
    if chunk.size <= 0 or chunk.size > chunk_limit:
        raise UploadError("Upload chunk is empty or exceeds the configured chunk size.")
    if expected_offset + chunk.size > session.expected_size:
        raise UploadError("Upload chunk exceeds the declared video size.")

    path = _rooted_path(Path(settings.TEMP_ROOT), session.temp_relative_path)
    ensure_directory(path.parent)
    actual_size = path.stat().st_size if path.exists() else 0
    if actual_size < expected_offset:
        raise UploadError("Stored upload is incomplete; restart the upload.")
    try:
        with transaction.atomic():
            locked = UploadSession.objects.select_for_update().get(pk=session.pk)
            if locked.status != UploadSession.Status.UPLOADING or locked.bytes_received != offset:
                raise UploadError("This upload was already advanced by another request.")
            mode = "r+b" if path.exists() else "wb"
            with path.open(mode) as target:
                target.truncate(offset)
                target.seek(offset)
                written = 0
                for data in chunk.chunks(CHUNK_SIZE):
                    written += len(data)
                    if written > chunk_limit:
                        raise UploadError("Upload chunk exceeds the configured chunk size.")
                    target.write(data)
                if written != chunk.size:
                    raise UploadError("Upload chunk size did not match its contents.")
                target.flush()
                os.fsync(target.fileno())
            locked.bytes_received += written
            locked.save(update_fields=["bytes_received", "updated_at"])
            return locked.bytes_received
    except Exception:
        raise


def _video_filename(session: UploadSession, extension: str) -> str:
    requested = session.requested_filename or session.original_filename
    stem = Path(_basename(requested)).stem
    clean_stem = slugify(stem)[:180] or slugify(session.title)[:180] or "video"
    return f"{clean_stem}-{session.public_id[:8]}.{extension}"


def _poster_destination(session: UploadSession, now: datetime) -> tuple[str, Path] | tuple[str, None]:
    if not session.poster_temp_path:
        return "", None
    temp = _rooted_path(Path(settings.TEMP_ROOT), session.poster_temp_path)
    extension = temp.suffix.lower()
    relative = f"posters/{now:%Y}/{now:%m}/{session.public_id}{extension}"
    destination = _rooted_path(Path(settings.VIDEO_ROOT), relative)
    ensure_directory(destination.parent)
    shutil.move(str(temp), str(destination))
    return relative, destination


def save_tags(video: Video, raw_tags: str) -> None:
    tags = []
    seen = set()
    for raw in (raw_tags or "").replace("\n", ",").split(","):
        name = raw.strip()[:80]
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        tag = VideoTag.objects.filter(name__iexact=name).first()
        if tag is None:
            base = slugify(name)[:80] or uuid.uuid4().hex[:12]
            slug = base
            if VideoTag.objects.filter(slug=slug).exists():
                slug = f"{base}-{hashlib.sha1(name.encode()).hexdigest()[:8]}"
            tag = VideoTag.objects.create(name=name, slug=slug)
        tags.append(tag)
    video.tags.set(tags)


def finalize_upload(session: UploadSession) -> Video:
    with transaction.atomic():
        session = (
            UploadSession.objects.select_for_update()
            .select_related("season", "season__series")
            .get(pk=session.pk)
        )
        if session.status != UploadSession.Status.UPLOADING:
            raise UploadError("This upload is no longer active.")
        session.status = UploadSession.Status.PROCESSING
        session.save(update_fields=["status", "updated_at"])
    source = _rooted_path(Path(settings.TEMP_ROOT), session.temp_relative_path)
    if (
        session.bytes_received != session.expected_size
        or not source.is_file()
        or source.stat().st_size != session.expected_size
    ):
        raise UploadError("The uploaded file is incomplete.")

    with source.open("rb") as handle:
        head = handle.read(512)
    from uploader.services.downloader import sniff_container

    container = sniff_container(head)
    if not container or container == "html":
        raise UploadError("The file does not contain a supported video.")
    extension = {"mpeg": "mpg"}.get(container, container)
    setting = SiteSetting.load()
    if extension not in allowed_extensions(setting):
        raise UploadError(f"The {extension.upper()} video format is not enabled.")
    check_capacity(session.expected_size, setting)

    probe = None
    if media.tooling_available():
        try:
            probe = media.probe(source)
        except media.MediaToolingError as exc:
            if settings.MEDIA_TOOLING_REQUIRED:
                raise UploadError(f"Video validation failed: {exc.message}") from exc
            logger.warning("Video probe failed for upload %s: %s", session.public_id, exc.code)
    elif settings.MEDIA_TOOLING_REQUIRED:
        raise UploadError("Video processing tools are unavailable.")

    now = datetime.now()
    directory = Path(settings.VIDEO_ROOT) / f"{now:%Y}" / f"{now:%m}"
    ensure_directory(directory)
    filename = _video_filename(session, extension)
    destination = directory / filename
    relative_path = destination.relative_to(Path(settings.VIDEO_ROOT)).as_posix()
    size = 0
    digest = hashlib.sha256()
    with source.open("rb") as handle:
        for data in iter(lambda: handle.read(1024 * 1024), b""):
            size += len(data)
            digest.update(data)

    thumbnail_relative, poster_destination = _poster_destination(session, now)
    thumbnail_destination = None
    moved_video = False
    try:
        shutil.move(str(source), str(destination))
        moved_video = True
        if not thumbnail_relative and probe is not None:
            thumb_relative = f"thumbs/{now:%Y}/{now:%m}/{session.public_id}.jpg"
            thumb_path = _rooted_path(Path(settings.VIDEO_ROOT), thumb_relative)
            try:
                media.make_thumbnail(destination, thumb_path)
                thumbnail_relative = thumb_relative
                thumbnail_destination = thumb_path
            except media.MediaToolingError as exc:
                logger.warning("Thumbnail generation failed for upload %s: %s", session.public_id, exc.code)

        try:
            with transaction.atomic():
                video = Video.objects.create(
                    title=session.title,
                    description=session.description,
                    original_filename=session.original_filename,
                    stored_filename=filename,
                    relative_path=relative_path,
                    extension=extension,
                    mime_type=mimetypes.guess_type(filename)[0] or f"video/{container}",
                    size_bytes=size,
                    sha256=digest.hexdigest(),
                    duration_seconds=probe.duration if probe else None,
                    width=probe.width if probe else None,
                    height=probe.height if probe else None,
                    frame_rate=probe.frame_rate if probe else None,
                    video_codec=probe.video_codec if probe else "",
                    audio_codec=probe.audio_codec if probe else "",
                    stream_count=probe.stream_count if probe else 0,
                    streams=probe.summary() if probe else [],
                    probe=probe.raw_format if probe else {},
                    source_type="upload",
                    publication_status=session.publication_status,
                    season=session.season,
                    episode_number=session.episode_number,
                    episode_title=session.episode_title,
                    thumbnail_path=thumbnail_relative,
                    thumbnail_at_seconds=None,
                )
                save_tags(video, session.tags_text)
                video.download_page_url = video.absolute_public_url
                video.save(update_fields=["download_page_url", "updated_at"])
                session.status = UploadSession.Status.COMPLETED
                session.video = video
                session.error_message = ""
                session.poster_temp_path = ""
                session.save(
                    update_fields=[
                        "status",
                        "video",
                        "poster_temp_path",
                        "error_message",
                        "updated_at",
                    ]
                )
        except IntegrityError as exc:
            raise UploadError("That episode number is already used in this season.") from exc
    except Exception:
        if moved_video:
            destination.unlink(missing_ok=True)
        if poster_destination:
            poster_destination.unlink(missing_ok=True)
        if thumbnail_destination:
            thumbnail_destination.unlink(missing_ok=True)
        raise
    return video


def fail_upload(session: UploadSession, message: str) -> None:
    session.status = UploadSession.Status.FAILED
    session.error_message = message[:500]
    session.save(update_fields=["status", "error_message", "updated_at"])
    for relative in (session.temp_relative_path, session.poster_temp_path):
        if relative:
            _rooted_path(Path(settings.TEMP_ROOT), relative).unlink(missing_ok=True)
