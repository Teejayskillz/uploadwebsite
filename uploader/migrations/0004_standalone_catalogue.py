# Add standalone catalogue metadata without changing existing video rows or files.
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
from django.utils.text import slugify
import uploader.models


def backfill_video_slugs(apps, schema_editor):
    Video = apps.get_model("uploader", "Video")
    for video in Video.objects.all().iterator():
        base = slugify(video.title)[:210] or "video"
        suffix = (video.public_id or str(video.pk))[:12]
        video.slug = f"{base}-{suffix}"[:255]
        video.save(update_fields=["slug"])


class Migration(migrations.Migration):

    dependencies = [
        ("uploader", "0003_alter_downloadevent_video"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Series",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("title", models.CharField(max_length=255)),
                ("slug", models.SlugField(max_length=255, unique=True)),
                ("description", models.TextField(blank=True, default="")),
                ("poster_path", models.CharField(blank=True, default="", max_length=512)),
                ("is_published", models.BooleanField(db_index=True, default=True)),
            ],
            options={"ordering": ["title"], "verbose_name_plural": "series"},
        ),
        migrations.CreateModel(
            name="Season",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("season_number", models.PositiveSmallIntegerField()),
                ("title", models.CharField(blank=True, default="", max_length=255)),
                ("description", models.TextField(blank=True, default="")),
                ("series", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="seasons", to="uploader.series")),
            ],
            options={"ordering": ["season_number"]},
        ),
        migrations.CreateModel(
            name="VideoTag",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=80, unique=True)),
                ("slug", models.SlugField(max_length=100, unique=True)),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.AddField(
            model_name="video",
            name="description",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="video",
            name="publication_status",
            field=models.CharField(
                choices=[("draft", "Draft"), ("published", "Published")],
                db_index=True,
                default="published",
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="video",
            name="slug",
            field=models.SlugField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="video",
            name="season",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="episodes",
                to="uploader.season",
            ),
        ),
        migrations.AddField(
            model_name="video",
            name="episode_number",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="video",
            name="episode_title",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="video",
            name="tags",
            field=models.ManyToManyField(blank=True, related_name="videos", to="uploader.videotag"),
        ),
        migrations.CreateModel(
            name="UploadSession",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("public_id", models.CharField(default=uploader.models.new_public_id, editable=False, max_length=32, unique=True)),
                ("title", models.CharField(max_length=255)),
                ("description", models.TextField(blank=True, default="")),
                ("original_filename", models.CharField(max_length=255)),
                ("requested_filename", models.CharField(blank=True, default="", max_length=255)),
                ("publication_status", models.CharField(choices=[("draft", "Draft"), ("published", "Published")], default="draft", max_length=12)),
                ("tags_text", models.TextField(blank=True, default="")),
                ("episode_number", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("episode_title", models.CharField(blank=True, default="", max_length=255)),
                ("expected_size", models.BigIntegerField()),
                ("bytes_received", models.BigIntegerField(default=0)),
                ("temp_relative_path", models.CharField(max_length=512, unique=True)),
                ("poster_temp_path", models.CharField(blank=True, default="", max_length=512)),
                ("status", models.CharField(choices=[("uploading", "Uploading"), ("processing", "Processing"), ("completed", "Completed"), ("failed", "Failed")], db_index=True, default="uploading", max_length=12)),
                ("error_message", models.CharField(blank=True, default="", max_length=500)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="video_uploads", to=settings.AUTH_USER_MODEL)),
                ("season", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to="uploader.season")),
                ("video", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="upload_session", to="uploader.video")),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.RunPython(backfill_video_slugs, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="video",
            name="slug",
            field=models.SlugField(blank=True, max_length=255, unique=True),
        ),
        migrations.AddIndex(
            model_name="video",
            index=models.Index(fields=["publication_status", "-created_at"], name="uploader_video_publish_idx"),
        ),
        migrations.AddConstraint(
            model_name="season",
            constraint=models.UniqueConstraint(fields=("series", "season_number"), name="uploader_unique_season_number_per_series"),
        ),
        migrations.AddConstraint(
            model_name="video",
            constraint=models.UniqueConstraint(fields=("season", "episode_number"), name="uploader_unique_episode_number_per_season"),
        ),
    ]
