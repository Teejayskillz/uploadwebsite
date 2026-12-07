"""Standalone upload, catalogue, and public-page workflow tests."""

from __future__ import annotations

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from uploader.forms import VideoForm
from uploader.models import Season, Series, SiteSetting, UploadSession, Video
from uploader.tests.support import make_scratch_dir, remove_scratch_dir

VIDEO_BYTES = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64


@override_settings(
    SECURE_SSL_REDIRECT=False,
    MEDIA_TOOLING_REQUIRED=False,
    UPLOAD_CHUNK_SIZE_BYTES=1024,
    MAX_POSTER_SIZE_BYTES=1024,
)
class StandaloneWorkflowTests(TestCase):
    def setUp(self):
        self.root = make_scratch_dir()
        self.addCleanup(remove_scratch_dir, self.root)
        self.video_root = self.root / "protected"
        self.temp_root = self.root / "temporary"
        self.video_root.mkdir()
        self.temp_root.mkdir()
        self.settings_override = override_settings(
            VIDEO_ROOT=self.video_root,
            TEMP_ROOT=self.temp_root,
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        SiteSetting.objects.update_or_create(
            pk=1,
            defaults={
                "allowed_formats": ["mp4", "mkv"],
                "max_file_size_bytes": 1024 * 1024,
                "low_storage_reserve_bytes": 0,
            },
        )
        self.staff = User.objects.create_user("manager", password="test-pass", is_staff=True)
        self.client.force_login(self.staff)

    def _start_upload(self, *, title="A video", file_bytes=VIDEO_BYTES, **extra):
        data = {
            "title": title,
            "description": extra.pop("description", "A standalone upload."),
            "publication_status": extra.pop("publication_status", "published"),
            "tags_text": extra.pop("tags_text", "Drama, weekly"),
            "original_filename": extra.pop("original_filename", f"{title}.mp4"),
            "expected_size": str(len(file_bytes)),
            "requested_filename": extra.pop("requested_filename", ""),
            "season": extra.pop("season", ""),
            "episode_number": extra.pop("episode_number", ""),
            "episode_title": extra.pop("episode_title", ""),
        }
        data.update(extra)
        started = self.client.post(reverse("manage_upload_start"), data)
        self.assertEqual(started.status_code, 201, started.content.decode())
        payload = started.json()
        chunked = self.client.post(
            payload["chunk_url"],
            {
                "offset": "0",
                "chunk": SimpleUploadedFile("part.bin", file_bytes),
            },
        )
        self.assertEqual(chunked.status_code, 200, chunked.content.decode())
        finished = self.client.post(payload["finish_url"])
        self.assertEqual(finished.status_code, 201, finished.content.decode())
        return Video.objects.get(public_id=finished.json()["video_id"]), finished

    def test_api_is_gone_and_legacy_download_route_remains(self):
        response = self.client.post(
            "/api/v1/imports/", data="{}", content_type="application/json"
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(reverse("download_page", args=["a" * 32]), "/d/" + "a" * 32 + "/")

    def test_chunked_upload_streams_to_protected_storage_and_generates_public_page(self):
        video, result = self._start_upload(title="The Pilot")
        self.assertEqual(video.publication_status, Video.PublicationStatus.PUBLISHED)
        self.assertEqual(video.source_type, "upload")
        self.assertEqual(video.size_bytes, len(VIDEO_BYTES))
        self.assertEqual(video.tags.count(), 2)
        self.assertEqual((self.video_root / video.relative_path).read_bytes(), VIDEO_BYTES)
        self.assertEqual(result.json()["url"], video.public_url)

        page = self.client.get(video.public_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "The Pilot")
        self.assertContains(page, "A standalone upload.")
        self.assertContains(page, "Download now")
        self.assertEqual(self.client.get(video.download_url).status_code, 200)

    def test_public_page_slug_public_id_and_alias_routes_work_for_visitor(self):
        video, _ = self._start_upload(title="Visitor page")
        self.assertTrue(video.download_page_url.endswith(video.public_url))
        self.assertEqual(video.absolute_public_url, f"https://server.watchmoi.com{video.public_url}")

        self.client.logout()
        self.assertEqual(self.client.get(video.public_url).status_code, 200)
        self.assertEqual(self.client.get(f"/movie/{video.slug}/").status_code, 302)
        self.assertEqual(self.client.get(f"/watch/{video.public_id}/").status_code, 302)

    def test_slug_collision_and_public_id_fallback_find_published_movie(self):
        video = Video.objects.create(
            title="Licence to Kill 1999",
            original_filename="licence.mp4",
            stored_filename="licence.mp4",
            relative_path="licence-kill.mp4",
            extension="mp4",
            publication_status=Video.PublicationStatus.PUBLISHED,
            slug="licence-to-kill-1999-abcdef123456",
        )
        self.client.logout()
        page = self.client.get("/watch/licence-to-kill-1999/")
        self.assertEqual(page.status_code, 200)
        public_id_page = self.client.get(f"/watch/{video.public_id}/")
        self.assertEqual(public_id_page.status_code, 302)
        self.assertEqual(public_id_page["Location"], video.public_url)
        self.assertEqual(public_id_page["Location"], video.public_url)

    def test_uploaded_poster_is_saved_and_served_by_opaque_route(self):
        poster = SimpleUploadedFile(
            "cover.jpg", b"\xff\xd8\xff" + b"\x00" * 20, content_type="image/jpeg"
        )
        started = self.client.post(
            reverse("manage_upload_start"),
            {
                "title": "Poster test",
                "description": "",
                "publication_status": "published",
                "tags_text": "",
                "original_filename": "poster-test.mp4",
                "expected_size": str(len(VIDEO_BYTES)),
                "thumbnail": poster,
            },
        )
        self.assertEqual(started.status_code, 201, started.content.decode())
        payload = started.json()
        chunked = self.client.post(
            payload["chunk_url"],
            {"offset": "0", "chunk": SimpleUploadedFile("chunk.bin", VIDEO_BYTES)},
        )
        self.assertEqual(chunked.status_code, 200)
        finished = self.client.post(payload["finish_url"])
        self.assertEqual(finished.status_code, 201, finished.content.decode())
        video = Video.objects.get(public_id=finished.json()["video_id"])
        self.assertTrue(video.thumbnail_path)
        response = self.client.get(reverse("thumbnail", args=[video.public_id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"\xff\xd8\xff" + b"\x00" * 20)

    def test_multipart_upload_fallback_works_without_chunked_javascript(self):
        response = self.client.post(
            reverse("manage_video_create"),
            {
                "title": "Multipart fallback",
                "description": "Uploaded from the normal form.",
                "publication_status": "published",
                "tags_text": "",
                "video_file": SimpleUploadedFile("fallback.mp4", VIDEO_BYTES),
            },
        )

        self.assertEqual(response.status_code, 302)
        video = Video.objects.get(title="Multipart fallback")
        self.assertEqual(response["Location"], video.public_url)
        self.assertEqual((self.video_root / video.relative_path).read_bytes(), VIDEO_BYTES)

    def test_draft_is_editable_but_not_public(self):
        video, result = self._start_upload(
            title="Unpublished", publication_status=Video.PublicationStatus.DRAFT
        )
        self.assertEqual(result.json()["url"], f"/manage/videos/{video.slug}/edit/")
        self.assertEqual(self.client.get(video.public_url).status_code, 404)
        self.assertEqual(self.client.get(video.download_url).status_code, 404)

        response = self.client.post(
            reverse("manage_video_edit", args=[video.slug]),
            {
                "title": "Published later",
                "description": "Updated details",
                "publication_status": "published",
                "tags_text": "new tag",
                "season": "",
                "episode_number": "",
                "episode_title": "",
                "requested_filename": video.stored_filename,
            },
        )
        self.assertEqual(response.status_code, 302)
        video.refresh_from_db()
        self.assertEqual(video.title, "Published later")
        self.assertEqual(video.publication_status, Video.PublicationStatus.PUBLISHED)
        self.assertEqual(video.tags.get().name, "new tag")
        self.assertEqual(self.client.get(video.public_url).status_code, 200)

    def test_series_season_episode_pages_order_episodes_and_suggest_next_number(self):
        series_response = self.client.post(
            reverse("manage_series_create"),
            {"title": "The Example Show", "description": "A weekly story", "is_published": "on"},
        )
        self.assertEqual(series_response.status_code, 302)
        series = Series.objects.get(title="The Example Show")
        season_response = self.client.post(
            reverse("manage_season_create", args=[series.slug]),
            {"season_number": "1", "title": "First season", "description": ""},
        )
        self.assertEqual(season_response.status_code, 302)
        season = Season.objects.get(series=series, season_number=1)

        second, _ = self._start_upload(
            title="Second chapter",
            season=str(season.pk),
            episode_number="2",
            episode_title="The Journey",
        )
        first, _ = self._start_upload(
            title="First chapter",
            season=str(season.pk),
            episode_number="1",
            episode_title="Pilot",
        )

        series_page = self.client.get(reverse("series_page", args=[series.slug]))
        self.assertEqual(series_page.status_code, 200)
        body = series_page.content.decode()
        self.assertLess(body.index("Episode 1 — Pilot"), body.index("Episode 2 — The Journey"))
        self.assertEqual(
            self.client.get(reverse("season_page", args=[series.slug, 1])).status_code,
            200,
        )
        episode_page = self.client.get(reverse("episode_page", args=[series.slug, 1, 1]))
        self.assertEqual(episode_page.status_code, 200)
        self.assertContains(episode_page, "Pilot")
        self.assertEqual(season.next_episode_number, 3)
        manager_page = self.client.get(reverse("manage_series_edit", args=[series.slug]))
        self.assertContains(manager_page, "Upload episode 3")
        manager_body = manager_page.content.decode()
        self.assertLess(manager_body.index("E1 — Pilot"), manager_body.index("E2 — The Journey"))
        self.assertEqual(second.season_id, first.season_id)

    def test_deleting_season_preserves_video_file_and_leaves_editable_standalone_video(self):
        series = Series.objects.create(title="Preserved Show", description="")
        season = Season.objects.create(series=series, season_number=1)
        video, _ = self._start_upload(
            title="Preserved episode",
            season=str(season.pk),
            episode_number="1",
            episode_title="Pilot",
        )
        stored_file = self.video_root / video.relative_path

        response = self.client.post(
            reverse("manage_season_delete", args=[series.slug, season.season_number])
        )

        self.assertEqual(response.status_code, 302)
        video.refresh_from_db()
        self.assertIsNone(video.season_id)
        self.assertIsNone(video.episode_number)
        self.assertTrue(stored_file.is_file())
        edit_response = self.client.get(reverse("manage_video_edit", args=[video.slug]))
        self.assertEqual(edit_response.status_code, 200)

    def test_video_delete_removes_file_but_retains_record(self):
        video, _ = self._start_upload(title="Delete me")
        stored_file = self.video_root / video.relative_path

        response = self.client.post(
            reverse("manage_delete_video", args=[video.public_id])
        )

        self.assertEqual(response.status_code, 302)
        video.refresh_from_db()
        self.assertEqual(video.status, Video.Status.DELETED)
        self.assertFalse(stored_file.exists())
        self.assertEqual(self.client.get(video.public_url).status_code, 404)

    def test_deleting_series_preserves_episode_records_and_files(self):
        series = Series.objects.create(title="Preserved Series", description="")
        season = Season.objects.create(series=series, season_number=1)
        video, _ = self._start_upload(
            title="Series episode",
            season=str(season.pk),
            episode_number="1",
            episode_title="Opening",
        )
        stored_file = self.video_root / video.relative_path

        response = self.client.post(reverse("manage_series_delete", args=[series.slug]))

        self.assertEqual(response.status_code, 302)
        video.refresh_from_db()
        self.assertIsNone(video.season_id)
        self.assertIsNone(video.episode_number)
        self.assertTrue(stored_file.is_file())
        self.assertFalse(Series.objects.filter(pk=series.pk).exists())

    def test_public_episode_collections_are_paginated_in_episode_order(self):
        series = Series.objects.create(title="Long Running Show", description="")
        season = Season.objects.create(series=series, season_number=1)
        for number in range(1, 52):
            Video.objects.create(
                title=f"Catalogue episode {number}",
                original_filename=f"episode-{number}.mp4",
                stored_filename=f"episode-{number}.mp4",
                relative_path=f"episodes/{number}.mp4",
                extension="mp4",
                season=season,
                episode_number=number,
                episode_title=f"Episode {number}",
            )

        first_page = self.client.get(reverse("series_page", args=[series.slug]))
        self.assertContains(first_page, "Episode 1")
        self.assertNotContains(first_page, "Episode 21")
        second_page = self.client.get(
            reverse("series_page", args=[series.slug]),
            {f"season_{season.pk}": "2"},
        )
        self.assertContains(second_page, "Episode 21")
        self.assertNotContains(second_page, "Episode 1")
        season_page = self.client.get(
            reverse("season_page", args=[series.slug, season.season_number]),
            {"page": "2"},
        )
        self.assertContains(season_page, "Episode 51")
        self.assertNotContains(season_page, "Episode 1")

    def test_episode_number_and_season_number_duplicates_are_rejected(self):
        series = Series.objects.create(title="Duplicate Show", description="")
        season = Season.objects.create(series=series, season_number=1)
        Video.objects.create(
            title="Existing",
            original_filename="existing.mp4",
            stored_filename="existing.mp4",
            relative_path="existing.mp4",
            extension="mp4",
            season=season,
            episode_number=1,
        )
        form = VideoForm(
            {
                "title": "Duplicate episode",
                "description": "",
                "publication_status": "draft",
                "tags_text": "",
                "season": season.pk,
                "episode_number": 1,
                "episode_title": "",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("already exists", str(form.errors))
        duplicate_season = self.client.post(
            reverse("manage_season_create", args=[series.slug]),
            {"season_number": "1", "title": "", "description": ""},
        )
        self.assertEqual(duplicate_season.status_code, 200)
        self.assertContains(duplicate_season, "already has that season number")

    def test_invalid_video_bytes_are_rejected_and_partial_file_removed(self):
        invalid = b"<html>not a video</html>"
        response = self.client.post(
            reverse("manage_upload_start"),
            {
                "title": "Not a video",
                "description": "",
                "publication_status": "draft",
                "tags_text": "",
                "original_filename": "fake.mp4",
                "expected_size": str(len(invalid)),
            },
        )
        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.client.post(
            data["chunk_url"],
            {"offset": "0", "chunk": SimpleUploadedFile("bad.bin", invalid)},
        )
        result = self.client.post(data["finish_url"])
        self.assertEqual(result.status_code, 400)
        self.assertFalse(Video.objects.filter(title="Not a video").exists())
        upload = UploadSession.objects.get(public_id=data["upload_id"])
        self.assertEqual(upload.status, UploadSession.Status.FAILED)
        self.assertFalse((self.temp_root / upload.temp_relative_path).exists())

    def test_next_episode_duplicate_is_rejected_during_upload_start(self):
        series = Series.objects.create(title="Weekly Show", description="")
        season = Season.objects.create(series=series, season_number=1)
        self._start_upload(title="Episode one", season=str(season.pk), episode_number="1")
        response = self.client.post(
            reverse("manage_upload_start"),
            {
                "title": "Episode one again",
                "description": "",
                "publication_status": "draft",
                "tags_text": "",
                "original_filename": "duplicate.mp4",
                "expected_size": str(len(VIDEO_BYTES)),
                "season": str(season.pk),
                "episode_number": "1",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("already exists", response.json()["error"])
