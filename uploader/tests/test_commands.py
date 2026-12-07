"""Tests for the deployment helper commands."""

from __future__ import annotations

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from uploader.models import BrandRule, SiteSetting


class BootstrapTests(TestCase):
    def test_bootstrap_creates_settings_and_rules(self):
        out = StringIO()
        call_command("bootstrap_uploader", stdout=out)
        setting = SiteSetting.load()
        self.assertIn("mp4", setting.allowed_formats)
        self.assertGreater(setting.max_file_size_bytes, 0)
        self.assertGreater(BrandRule.objects.count(), 0)
        self.assertIn("bootstrap_uploader finished", out.getvalue())

    def test_bootstrap_is_idempotent(self):
        call_command("bootstrap_uploader", stdout=StringIO())
        rules_after_first = BrandRule.objects.count()
        call_command("bootstrap_uploader", stdout=StringIO())
        self.assertEqual(BrandRule.objects.count(), rules_after_first)

    def test_bootstrap_respects_concurrency_option(self):
        call_command("bootstrap_uploader", "--concurrency", "2", stdout=StringIO())
        self.assertEqual(SiteSetting.load().max_concurrent_jobs, 2)
