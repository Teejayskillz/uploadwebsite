#storage & uploader service 

A separate Django deployment that imports videos, stores them outside every
document root, and serves them through short-lived signed links. It shares no
database, session, filesystem path or virtualenv with `djangoblog2`.

## Verified target (from the Phase 1 audit)

| | |
|---|---|
| Python | **3.11.10** (cPanel / CloudLinux venv) |
| Django | **5.2 LTS** (code is also 4.2-compatible; nothing 5.x-only is used) |
| Database | **MariaDB 10.11** |
| Web server | **LiteSpeed 6.3.7** (Passenger app, like the other 16 apps on this account) |
| FFmpeg | **7.0.2-static** at `/home/jaraflix/bin/{ffmpeg,ffprobe}` |
| Queue trigger | **cron**, 1-minute granularity |
| Storage | `~/videos` - outside `~/my.nzdworld.com` and every other docroot |

## Layout

```
upload_website/
  config/                 project settings, urls, wsgi/asgi
  uploader/
    models.py             storage, queue, delivery, access, audit tables
    admin.py              staff-only administration
    views.py              public health probe
    api.py                HMAC-authenticated blog API
    services/
      api_auth.py         request signing, nonce replay protection
      queue.py            claim / heartbeat / cancel / retry / stale recovery
      downloader.py       SSRF-pinned streaming download
      netguard.py         URL and DNS validation
      naming.py           filename cleaning + " | NZDWorld.com" branding
      media.py            FFprobe metadata, stream copy, thumbnails, opt-in transcode
      pipeline.py         one job end to end
    management/commands/
      process_queue.py    cron worker
      media_selftest.py   proves FFmpeg works from the Django environment
    tests/                180 tests, no network required
  requirements.txt
  .env.example
```

## Local commands

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py test
python manage.py runserver 8001
```

Tests use SQLite automatically when `DB_NAME`/`DB_HOST` are unset, so they never
touch production data. The three real-FFmpeg tests skip when the binaries are
absent; they must pass on the server.

## Why FFmpeg lives here and not in the blog

The blog serves 4,273 public pages from the same cPanel account. Encoding there
would put a 400 MB binary and long-running subprocesses in the request path. The
uploader owns the queue and the files, so it owns the processing; the blog only
links to the resulting download page.

## Three model decisions worth knowing

1. **`ImportJob.active_dedupe_key`** is a *nullable unique* column. MariaDB treats
   each `NULL` as distinct, so "at most one active job per source URL" is enforced
   by the database while finished jobs keep their history (MariaDB has no partial
   unique indexes).
2. **`Video.relative_path`** is never exposed. Public URLs use `public_id`
   (32-char random hex) and every file access resolves the path server-side.
3. **The display name and the on-disk name differ on purpose**: the download
   filename keeps `| NZDWorld.com`, the stored file replaces `|` with `-` because
   that character is illegal on Windows and must not break a storage backup.

## Production notes

* `SECRET_KEY` and `API_SHARED_SECRET` come from `.env` only; the app refuses to
  boot without `SECRET_KEY` when `DEBUG=False`.
* `VIDEO_ROOT` must be outside the docroot, and `~/my.nzdworld.com/.htaccess`
  must keep `Options -Indexes` so the directory can never be listed.
* `MEDIA_TOOLING_REQUIRED=True` makes an import fail loudly if FFmpeg cannot run,
  instead of storing an un-branded file.
* The cron worker runs
  `python manage.py process_queue --max-seconds 50` every minute.
* `python manage.py media_selftest` proves the binaries work *inside* Django.

## Status

| Phase | State |
|---|---|
| 1 Audit | complete - see `../PHASE1_AUDIT.md` |
| 2 Storage app, models, API auth, queue | **complete** - models, HMAC auth, queue, downloader, pipeline, blog API, 180 tests |
| 3 Importing, branding, metadata, storage mgmt | **in progress** - FFmpeg layer (probe / stream copy / thumbnail / opt-in transcode) verified on the server; storage dashboard next |
| 4 Blog integration | not started |
| 5 Download gateway | not started |
| 6 Premium + ads | not started |
| 7 Analytics + hardening + full tests | not started |
| 8 Deploy | not started |
