# Standalone video hosting platform

This Django site independently uploads, stores, organizes, and serves videos.
It does not require the main blog, a shared database, a blog login, or an API
credential. Staff manage the catalogue at `/manage/`; public video pages,
series, seasons, and episodes are served by this site.

## Existing architecture and compatibility

- Video records and protected media files remain in the uploader's own
  database and `VIDEO_ROOT`. The catalogue migration adds metadata and slugs;
  it does not delete or move existing video rows or files.
- The legacy `/d/<public_id>/` download page and signed `/dl/<token>/` delivery
  flow remain available. New catalogue links use `/watch/<slug>/` and the
  `/upload/<slug>/` alias.
- Old API client, import, and premium-history database models are retained for
  migration compatibility, but no blog API route, callback, authentication
  client, or premium handoff is active.
- Existing URL-based import jobs remain optional legacy functionality. Browser
  uploads and catalogue management do not use that queue.

## Upload and catalogue workflow

1. Create a staff account with `python manage.py createsuperuser`.
2. Open `/` or `/login/` and sign in with the existing Django administrator username and password. Management pages redirect ordinary users or anonymous visitors to this frontend login.
3. Use **Upload Movie** to submit a direct movie URL through the existing import queue. Set the title, description, optional poster, tags, publication status, and episode metadata. URL downloads are streamed to protected disk storage and processed by the existing cron worker. The legacy browser-chunk fallback remains available on its existing management route.
4. Create a series and seasons from **Manage series**. Use **Upload episode N**
   on a season to preselect it and suggest the next available episode number.
5. Public pages are available at `/watch/<video-slug>/`,
   `/series/<series-slug>/`, and
   `/series/<series-slug>/season-<number>/`. Each published episode also has an
   individual page.

Episode numbers are unique within a season. Draft videos and videos in
unpublished series are not publicly accessible. Removing a season or series
only removes its grouping; video records and files are preserved as standalone
videos. Deleting a video from the management dashboard is a separate explicit
action that removes its file but retains its database record for history.

## Local development and tests

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:DJANGO_ENV = "test"
python manage.py check
python manage.py migrate
python manage.py test uploader
python manage.py runserver 8001
```

Tests use SQLite when database environment variables are unset and temporary
storage roots, so they do not touch production data. Media-tool tests skip when
FFmpeg/FFprobe are unavailable.

## Deployment

Configure `.env` using `.env.example`. `VIDEO_ROOT` must remain outside the
document root and be writable by the Django process. `TEMP_ROOT` must also be
writable; it is used for upload chunks before finalization. Run migrations
after taking a database backup. The migration is additive, but deployment
should still be tested against a database copy first.

For cPanel/shared hosting, the browser defaults to 4 MiB sequential upload
requests (`UPLOAD_CHUNK_SIZE_BYTES`), which avoids sending the entire video in a
single Passenger request. `SiteSetting.max_file_size_bytes` controls the
maximum video size. The deployment web server must still allow request bodies
large enough for one chunk plus multipart overhead.

Typical deployment checks:

```sh
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py createsuperuser
python manage.py test uploader
python manage.py media_selftest
```

Do not configure `BLOG_API_BASE_URL`, `API_SHARED_SECRET`, or blog-side upload
clients; they are not used by this application.
