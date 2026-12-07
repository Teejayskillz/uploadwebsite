from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("uploader", "0004_standalone_catalogue")]

    operations = [
        migrations.AddField(model_name="importjob", name="description", field=models.TextField(blank=True, default="")),
        migrations.AddField(model_name="importjob", name="publication_status", field=models.CharField(choices=[("draft", "Draft"), ("published", "Published")], db_index=True, default="draft", max_length=12)),
        migrations.AddField(model_name="importjob", name="tags_text", field=models.TextField(blank=True, default="")),
        migrations.AddField(model_name="importjob", name="poster_temp_path", field=models.CharField(blank=True, default="", max_length=512)),
        migrations.AddField(model_name="importjob", name="episode_number", field=models.PositiveSmallIntegerField(blank=True, null=True)),
        migrations.AddField(model_name="importjob", name="episode_title", field=models.CharField(blank=True, default="", max_length=255)),
        migrations.AddField(model_name="importjob", name="season", field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="import_jobs", to="uploader.season")),
    ]
