from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0005_apitoken"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="telegram_indices",
            field=models.CharField(
                blank=True,
                default="NIFTY,SENSEX",
                help_text="Comma-separated indices the user wants Telegram alerts for",
                max_length=100,
            ),
        ),
    ]
