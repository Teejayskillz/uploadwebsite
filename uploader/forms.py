"""Staff forms for direct video, series, and season management."""

from __future__ import annotations

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError

from uploader.models import ImportJob, Season, Series, SiteSetting, Video


class MovieURLForm(forms.Form):
    source_url = forms.URLField(label="Movie URL", help_text="Direct HTTP(S) movie file URL")
    title = forms.CharField(max_length=255)
    description = forms.CharField(required=False, widget=forms.Textarea)
    thumbnail = forms.FileField(required=False, label="Poster / thumbnail")
    publication_status = forms.ChoiceField(
        choices=Video.PublicationStatus.choices,
        initial=Video.PublicationStatus.PUBLISHED,
    )
    tags_text = forms.CharField(required=False, max_length=1000, label="Tags")
    requested_filename = forms.CharField(required=False, max_length=255)
    season = forms.ModelChoiceField(
        queryset=Season.objects.select_related("series").order_by("series__title", "season_number"),
        required=False,
        empty_label="Standalone movie",
    )
    episode_number = forms.IntegerField(required=False, min_value=1, max_value=9999)
    episode_title = forms.CharField(required=False, max_length=255)

    def clean_thumbnail(self):
        upload = self.cleaned_data.get("thumbnail")
        if upload is not None:
            limit = getattr(settings, "MAX_POSTER_SIZE_BYTES", 10 * 1024 * 1024)
            if upload.size <= 0 or upload.size > limit:
                raise ValidationError("Poster is empty or exceeds the configured size limit.")
        return upload

    def clean(self):
        cleaned = super().clean()
        season = cleaned.get("season")
        number = cleaned.get("episode_number")
        if season and not number:
            self.add_error("episode_number", "An episode number is required for a season.")
        if season and number:
            if Video.objects.filter(season=season, episode_number=number).exists():
                self.add_error("episode_number", "That episode number already exists in this season.")
        if not season and number:
            self.add_error("season", "Select a season for an episode number.")
        return cleaned


class VideoForm(forms.Form):
    video_file = forms.FileField(required=False)
    title = forms.CharField(max_length=255)
    description = forms.CharField(required=False, widget=forms.Textarea)
    requested_filename = forms.CharField(
        required=False,
        max_length=255,
        label="Stored filename (optional)",
        help_text="A clean filename is generated from the title if left blank.",
    )
    thumbnail = forms.FileField(required=False, label="Poster image (optional)")
    publication_status = forms.ChoiceField(choices=Video.PublicationStatus.choices)
    tags_text = forms.CharField(
        required=False,
        max_length=1000,
        label="Tags",
        help_text="Separate tags with commas.",
    )
    season = forms.ModelChoiceField(
        queryset=Season.objects.select_related("series").order_by("series__title", "season_number"),
        required=False,
        empty_label="Standalone video",
    )
    episode_number = forms.IntegerField(required=False, min_value=1, max_value=9999)
    episode_title = forms.CharField(required=False, max_length=255)
    original_filename = forms.CharField(required=False, widget=forms.HiddenInput)
    expected_size = forms.IntegerField(required=False, min_value=1, widget=forms.HiddenInput)

    def __init__(self, *args, require_file: bool = False, instance: Video | None = None, **kwargs):
        self.instance = instance
        super().__init__(*args, **kwargs)
        self.fields["video_file"].required = require_file
        if instance is not None:
            self.initial.setdefault("title", instance.title)
            self.initial.setdefault("description", instance.description)
            self.initial.setdefault("publication_status", instance.publication_status)
            self.initial.setdefault("requested_filename", instance.stored_filename)
            self.initial.setdefault("tags_text", ", ".join(instance.tags.values_list("name", flat=True)))
            self.initial.setdefault("season", instance.season_id)
            self.initial.setdefault("episode_number", instance.episode_number)
            self.initial.setdefault("episode_title", instance.episode_title)
        else:
            self.initial.setdefault("publication_status", Video.PublicationStatus.PUBLISHED)
        if instance is None and self.initial.get("season") and not self.initial.get("episode_number"):
            try:
                season = Season.objects.get(pk=self.initial["season"])
            except (Season.DoesNotExist, TypeError, ValueError):
                return
            self.initial["episode_number"] = season.next_episode_number

    def clean_video_file(self):
        upload = self.cleaned_data.get("video_file")
        if upload is not None:
            limit = SiteSetting.load().max_file_size_bytes
            if upload.size <= 0 or upload.size > limit:
                raise ValidationError("Video is empty or larger than the configured size limit.")
        return upload

    def clean_thumbnail(self):
        upload = self.cleaned_data.get("thumbnail")
        if upload is not None and upload.size > settings.MAX_POSTER_SIZE_BYTES:
            raise ValidationError("Poster image exceeds the configured size limit.")
        return upload

    def clean(self):
        cleaned = super().clean()
        season = cleaned.get("season")
        number = cleaned.get("episode_number")
        if season and not number:
            self.add_error("episode_number", "An episode number is required for a season.")
        if not season and number:
            self.add_error("season", "Select a season for an episode number.")
        if season and number:
            matching = Video.objects.filter(season=season, episode_number=number)
            if self.instance is not None:
                matching = matching.exclude(pk=self.instance.pk)
            if matching.exists():
                self.add_error("episode_number", "That episode number already exists in this season.")
        return cleaned


class SeriesForm(forms.Form):
    title = forms.CharField(max_length=255)
    description = forms.CharField(required=False, widget=forms.Textarea)
    poster = forms.FileField(required=False, label="Series poster (optional)")
    is_published = forms.BooleanField(required=False, initial=True)

    def __init__(self, *args, instance: Series | None = None, **kwargs):
        self.instance = instance
        super().__init__(*args, **kwargs)
        if instance is not None:
            self.initial.setdefault("title", instance.title)
            self.initial.setdefault("description", instance.description)
            self.initial.setdefault("is_published", instance.is_published)

    def clean_poster(self):
        upload = self.cleaned_data.get("poster")
        if upload is not None and upload.size > settings.MAX_POSTER_SIZE_BYTES:
            raise ValidationError("Series poster exceeds the configured size limit.")
        return upload


class SeasonForm(forms.Form):
    season_number = forms.IntegerField(min_value=1, max_value=999)
    title = forms.CharField(required=False, max_length=255)
    description = forms.CharField(required=False, widget=forms.Textarea)

    def __init__(self, *args, series: Series, instance: Season | None = None, **kwargs):
        self.series = series
        self.instance = instance
        super().__init__(*args, **kwargs)
        if instance is not None:
            self.initial.setdefault("season_number", instance.season_number)
            self.initial.setdefault("title", instance.title)
            self.initial.setdefault("description", instance.description)

    def clean_season_number(self):
        number = self.cleaned_data["season_number"]
        duplicate = Season.objects.filter(series=self.series, season_number=number)
        if self.instance is not None:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        if duplicate.exists():
            raise ValidationError("This series already has that season number.")
        return number
