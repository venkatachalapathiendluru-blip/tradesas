from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0034_userprofile_notify_morning_digest_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="marketevent",
            name="release_time",
            field=models.TimeField(
                blank=True,
                help_text="Release time in IST (e.g. 18:00). Blank = the standard time for this event type, if any.",
                null=True,
            ),
        ),
    ]
