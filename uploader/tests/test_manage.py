"""Staff dashboard tests: access control, deletion, orphan cleanup, analytics."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.utils import timezone

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from uploader.models import DownloadSession, ImportJob, Season, Series, SiteSetting, Video
from uploader.tests.support import make_scratch_dir, remove_scratch_dir


@override_settings(SECURE_SSL_REDIRECT=False)
class ManageBase(TestCase):
    def setUp(self):
        self.root = make_scratch_dir()
        self.addCleanup(remove_scratch_dir, self.root)
        self.videos = self.root / "videos"
        self.tmp = self.root / "tmp"
        (self.videos / "2026" / "11").mkdir(parents=True, exist_ok=True)
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.overrides = override_settings(
            VIDEO_ROOT=str(self.videos),
            TEMP_ROOT=str(self.tmp),
            MEDIA_TOOLING_REQUIRED=False,
        )
        self.overrides.enable()
        self.addCleanup(self.overrides.disable)
        SiteSetting.objects.update_or_create(pk=1, defaults={"ads_enabled_globally": True})

        (self.videos / "2026" / "11" / "movie.mp4").write_bytes(b"x" * 100)
        (self.videos / "orphan.bin").write_bytes(b"y" * 40)
        (self.tmp / "leftover.part").write_bytes(b"z" * 10)

        self.video = Video.objects.create(
            title="Movie",
            original_filename="movie.mp4",
            stored_filename="movie | NZDWorld.com.mp4",
            relative_path="2026/11/movie.mp4",
            extension="mp4",
            size_bytes=100,
            status=Video.Status.READY,
        )

        self.staff = User.objects.create_user("staff", "s@example.com", "pw", is_staff=True)
        self.plain = User.objects.create_user("plain", "p@example.com", "pw")

    def as_staff(self):
        self.client.force_login(self.staff)


class AccessTests(ManageBase):
    def test_anonymous_is_redirected_to_frontend_login(self):
        response = self.client.get(reverse("manage_dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/?next=/manage/", response["Location"])

    def test_non_staff_is_refused(self):
        self.client.force_login(self.plain)
        response = self.client.get(reverse("manage_dashboard"))
        self.assertEqual(response.status_code, 403)

    def test_staff_sees_the_dashboard(self):
        self.as_staff()
        response = self.client.get(reverse("manage_dashboard"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("Dashboard", body)
        self.assertIn("CinemaFlow", body)
        self.assertIn("Movie", body)
        self.assertIn("Storage used", body)
        # Absolute paths must never reach the browser.
        self.assertNotIn(str(self.videos), body)

    def test_frontend_login_uses_django_authentication(self):
        response = self.client.post(reverse("frontend_login"), {
            "username": "staff", "password": "pw", "next": "/manage/"
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/manage/")
        response = self.client.post(reverse("frontend_logout"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/login/")

    def test_completed_queue_shows_copy_and_open_public_page_actions(self):
        video = Video.objects.create(
            title="Completed movie",
            original_filename="completed.mp4",
            stored_filename="completed.mp4",
            relative_path="2026/12/completed.mp4",
            extension="mp4",
            size_bytes=100,
            publication_status=Video.PublicationStatus.PUBLISHED,
            status=Video.Status.READY,
        )
        job = ImportJob.objects.create(
            source_url="https://example.com/completed.mp4",
            title_hint="Completed movie",
            status=ImportJob.Status.COMPLETED,
            video=video,
            progress_percent=100,
        )
        self.as_staff()
        response = self.client.get(reverse("manage_queue"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Upload completed")
        self.assertContains(response, "Copy Download Link")
        self.assertContains(response, "Open Public Page")
        self.assertContains(response, video.absolute_public_url)

    def test_queue_page_marks_old_undispatched_job_as_failed(self):
        job = ImportJob.objects.create(
            source_url="https://example.com/never-imported.mp4",
            title_hint="Never imported",
            status=ImportJob.Status.QUEUED,
        )
        ImportJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(minutes=31))
        self.as_staff()
        response = self.client.get(reverse("manage_queue"))
        self.assertEqual(response.status_code, 200)
        job.refresh_from_db()
        self.assertEqual(job.status, ImportJob.Status.FAILED)
        self.assertEqual(job.error_code, "not_dispatched")
        self.assertContains(response, "not_dispatched")

    def test_process_queue_now_endpoint_accepts_request(self):
        ImportJob.objects.create(
            source_url="https://example.com/queued.mp4",
            title_hint="Queued",
            status=ImportJob.Status.QUEUED,
        )
        self.as_staff()
        response = self.client.post(reverse("manage_queue_dispatch"))
        self.assertEqual(response.status_code, 302)

    def test_url_import_queues_existing_pipeline_with_movie_metadata(self):
        series = Series.objects.create(title="Test Series")
        season = Season.objects.create(series=series, season_number=1)
        self.as_staff()
        from uploader.services.urlcheck import UrlCheck
        with mock.patch("uploader.views_manage.urlcheck.verify_url", return_value=UrlCheck(status="valid", reason="looks valid")):
            response = self.client.post(reverse("manage_movie_upload"), {
                "source_url": "https://example.com/movie.mp4",
                "title": "Queued Movie",
                "description": "A real URL import",
                "publication_status": "published",
                "tags_text": "Action, 2026",
                "requested_filename": "",
                "season": season.pk,
                "episode_number": "1",
                "episode_title": "Pilot",
            })
        self.assertEqual(response.status_code, 302)
        job = ImportJob.objects.get(title_hint="Queued Movie")
        self.assertEqual(job.source_url, "https://example.com/movie.mp4")
        self.assertEqual(job.publication_status, "published")
        self.assertEqual(job.description, "A real URL import")
        self.assertEqual(job.season_id, season.pk)
        self.assertEqual(job.episode_number, 1)

    def test_draft_movie_can_be_published_and_copied_from_library(self):
        self.video.publication_status = Video.PublicationStatus.DRAFT
        self.video.save(update_fields=["publication_status"])
        self.as_staff()
        response = self.client.post(reverse("manage_publish_video", args=[self.video.public_id]), follow=True)
        self.assertEqual(response.status_code, 200)
        self.video.refresh_from_db()
        self.assertEqual(self.video.publication_status, Video.PublicationStatus.PUBLISHED)
        self.assertTrue(self.video.download_page_url.endswith(self.video.public_url))
        public_response = self.client.get(self.video.public_url)
        self.assertEqual(public_response.status_code, 200)

    def test_movie_library_contains_copy_and_open_actions(self):
        self.video.publication_status = Video.PublicationStatus.PUBLISHED
        self.video.save(update_fields=["publication_status"])
        self.as_staff()
        response = self.client.get(reverse("manage_movies"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Copy link")
        self.assertContains(response, self.video.absolute_public_url)
        self.assertContains(response, "Open")

    def test_staff_sees_analytics(self):
        self.as_staff()
        response = self.client.get(reverse("manage_analytics"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("Download analytics", response.content.decode())


class DeletionTests(ManageBase):
    def test_deleting_a_video_removes_the_file_and_marks_the_row(self):
        self.as_staff()
        response = self.client.post(
            reverse("manage_delete_video", args=[self.video.public_id]), follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse((self.videos / "2026" / "11" / "movie.mp4").exists())
        self.video.refresh_from_db()
        self.assertEqual(self.video.status, Video.Status.DELETED)
        self.assertIsNotNone(self.video.deleted_at)
        # Row is kept for history/analytics.
        self.assertTrue(Video.objects.filter(pk=self.video.pk).exists())

    def test_orphan_delete_only_touches_unreferenced_files(self):
        self.as_staff()
        self.client.post(reverse("manage_delete_orphan"), {"relative": "orphan.bin"})
        self.assertFalse((self.videos / "orphan.bin").exists())

        self.client.post(
            reverse("manage_delete_orphan"), {"relative": "2026/11/movie.mp4"}
        )
        self.assertTrue((self.videos / "2026" / "11" / "movie.mp4").exists())

    def test_orphan_delete_cannot_escape_the_root(self):
        self.as_staff()
        self.client.post(reverse("manage_delete_orphan"), {"relative": "../../../etc/passwd"})
        # Nothing outside the root is ever touched.
        self.assertTrue((self.videos / "2026" / "11" / "movie.mp4").exists())

    def test_partial_cleanup(self):
        self.as_staff()
        self.client.post(reverse("manage_cleanup_partials"))
        self.assertFalse((self.tmp / "leftover.part").exists())

    def test_ads_toggle(self):
        self.as_staff()
        self.assertTrue(SiteSetting.load().ads_enabled_globally)
        self.client.post(reverse("manage_toggle_ads"))
        self.assertFalse(SiteSetting.load().ads_enabled_globally)


class AnalyticsDataTests(ManageBase):
    def test_completed_sessions_and_bandwidth_are_reported(self):
        DownloadSession.objects.create(
            video=self.video,
            is_premium=True,
            expires_at=self.video.created_at,
            status=DownloadSession.Status.COMPLETED,
            bytes_served=5000,
            range_requests=2,
        )
        self.as_staff()
        response = self.client.get(reverse("manage_analytics"))
        body = response.content.decode()
        self.assertIn("4.9", body)  # 5000 bytes, filesizeformat uses a narrow nbsp
        self.assertIn("100.0%", body)  # completion rate
