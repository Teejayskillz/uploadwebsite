"""URL routes for the standalone video hosting service.

Public surface:

* ``/healthz`` ........... liveness
* ``/d/<id>/`` ........... download page
* ``/d/<id>/start/`` ..... mint a session + signed link
* ``/dl/<token>/`` ....... authorised byte delivery (Range supported)
* ``/t/<id>/`` ........... poster frame
* ``/manage/...`` ........ staff dashboards (admin login required)
* ``/admin/`` ............ Django admin
"""

from django.contrib import admin
from django.urls import path

from uploader import views, views_download, views_manage

urlpatterns = [
    path("", views.frontend_login, name="frontend_login"),
    path("login/", views.frontend_login, name="frontend_login"),
    path("logout/", views.frontend_logout, name="frontend_logout"),
    path("healthz", views.healthz, name="healthz"),
    # Legacy public download gateway (kept so existing links continue to work)
    path("d/<str:public_id>/", views_download.download_page, name="download_page"),
    path("d/<str:public_id>/start/", views_download.start_download, name="start_download"),
    path("dl/<str:token>/", views_download.download_file, name="download_file"),
    path("t/<str:public_id>/", views_download.serve_thumbnail, name="thumbnail"),
    # New public catalogue
    path("watch/<slug:slug>/", views_download.video_page, name="video_page"),
    path("movie/<slug:slug>/", views_download.video_page, name="video_page_movie_alias"),
    path("upload/<slug:slug>/", views_download.video_page, name="video_page_alias"),
    path("series/<slug:slug>/", views_download.series_page, name="series_page"),
    path(
        "series/<slug:slug>/poster/",
        views_download.serve_series_poster,
        name="series_poster",
    ),
    path(
        "series/<slug:slug>/season-<int:season_number>/",
        views_download.season_page,
        name="season_page",
    ),
    path(
        "series/<slug:slug>/season-<int:season_number>/episode-<int:episode_number>/",
        views_download.episode_page,
        name="episode_page",
    ),
    # Staff dashboards
    path("manage/", views_manage.dashboard, name="manage_dashboard"),
    path("manage/movies/", views_manage.movie_library, name="manage_movies"),
    path("manage/upload/", views_manage.movie_upload, name="manage_movie_upload"),
    path("manage/queue/", views_manage.upload_queue, name="manage_queue"),
    path("manage/storage/", views_manage.storage, name="manage_storage"),
    path("manage/settings/", views_manage.system_settings, name="manage_settings"),
    path("manage/account/", views_manage.account, name="manage_account"),
    path("manage/queue/dispatch/", views_manage.dispatch_queue, name="manage_queue_dispatch"),
    path("manage/jobs/<str:public_id>/cancel/", views_manage.cancel_job, name="manage_cancel_job"),
    path("manage/analytics/", views_manage.analytics, name="manage_analytics"),
    path("manage/videos/new/", views_manage.video_create, name="manage_video_create"),
    path(
        "manage/videos/<slug:slug>/edit/",
        views_manage.video_edit,
        name="manage_video_edit",
    ),
    path("manage/uploads/start/", views_manage.upload_start, name="manage_upload_start"),
    path(
        "manage/uploads/<str:public_id>/chunk/",
        views_manage.upload_chunk,
        name="manage_upload_chunk",
    ),
    path(
        "manage/uploads/<str:public_id>/finish/",
        views_manage.upload_finish,
        name="manage_upload_finish",
    ),
    path("manage/series/", views_manage.series_list, name="manage_series_list"),
    path("manage/series/new/", views_manage.series_create, name="manage_series_create"),
    path(
        "manage/series/<slug:slug>/",
        views_manage.series_edit,
        name="manage_series_edit",
    ),
    path(
        "manage/series/<slug:slug>/delete/",
        views_manage.series_delete,
        name="manage_series_delete",
    ),
    path(
        "manage/series/<slug:slug>/seasons/new/",
        views_manage.season_create,
        name="manage_season_create",
    ),
    path(
        "manage/series/<slug:slug>/seasons/<int:season_number>/edit/",
        views_manage.season_edit,
        name="manage_season_edit",
    ),
    path(
        "manage/series/<slug:slug>/seasons/<int:season_number>/delete/",
        views_manage.season_delete,
        name="manage_season_delete",
    ),
    path(
        "manage/videos/<str:public_id>/publish/",
        views_manage.publish_video,
        name="manage_publish_video",
    ),
    path(
        "manage/videos/<str:public_id>/delete/",
        views_manage.delete_video,
        name="manage_delete_video",
    ),
    path("manage/orphans/delete/", views_manage.delete_orphan, name="manage_delete_orphan"),
    path(
        "manage/partials/cleanup/",
        views_manage.cleanup_partials,
        name="manage_cleanup_partials",
    ),
    path("manage/ads/toggle/", views_manage.toggle_ads, name="manage_toggle_ads"),
    path(
        "manage/jobs/<str:public_id>/retry/",
        views_manage.retry_job,
        name="manage_retry_job",
    ),
    path("admin/", admin.site.urls),
]
