from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("autotrade", "0012_algoleaderboardentry"),
    ]

    operations = [
        migrations.AddField(
            model_name="autotradeprofile",
            name="fyers_app_id",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="fyers_app_secret",
            field=models.CharField(blank=True, max_length=128),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="fyers_access_token",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="fyers_connected_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="angel_one_api_key",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="angel_one_client_id",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="angel_one_pin",
            field=models.CharField(blank=True, max_length=8),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="angel_one_totp_secret",
            field=models.CharField(blank=True, help_text="TOTP secret for 2FA", max_length=64),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="angel_one_access_token",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="angel_one_connected_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="icici_api_key",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="icici_api_secret",
            field=models.CharField(blank=True, max_length=128),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="icici_access_token",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="autotradeprofile",
            name="icici_connected_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="autotradeprofile",
            name="broker",
            field=models.CharField(
                blank=True,
                choices=[
                    ("upstox", "Upstox"),
                    ("kite", "Zerodha Kite"),
                    ("dhan", "Dhan"),
                    ("fyers", "Fyers"),
                    ("angelone", "Angel One"),
                    ("icici", "ICICI Breeze"),
                ],
                default="upstox",
                max_length=10,
            ),
        ),
    ]
