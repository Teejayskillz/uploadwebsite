from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("uploader", "0005_import_metadata")]

    operations = [
        migrations.AlterField(
            model_name="importjob",
            name="publication_status",
            field=models.CharField(choices=[("draft", "Draft"), ("published", "Published")], db_index=True, default="published", max_length=12),
        ),
    ]
