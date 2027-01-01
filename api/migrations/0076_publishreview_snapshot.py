from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0075_publishreview_action_publishreview_request_note"),
    ]

    operations = [
        migrations.AddField(
            model_name="publishreview",
            name="snapshot",
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
    ]
