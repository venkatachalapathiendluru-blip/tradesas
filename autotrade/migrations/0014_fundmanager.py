import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("autotrade", "0013_fyers_angelone_icici_fields"),
        ("accounts", "0016_eventcalendar"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="FundManagerProfile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("display_name", models.CharField(max_length=100)),
                ("sebi_ra_number", models.CharField(blank=True, help_text="SEBI RA Registration Number", max_length=30)),
                ("is_active", models.BooleanField(default=True)),
                ("max_clients", models.IntegerField(default=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="fund_manager_profile", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="ManagedClient",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("client_name", models.CharField(max_length=100)),
                ("client_email", models.EmailField(blank=True)),
                ("broker", models.CharField(default="upstox", max_length=10)),
                ("broker_access_token", models.TextField(blank=True)),
                ("broker_client_id", models.CharField(blank=True, max_length=64)),
                ("allocated_capital", models.DecimalField(decimal_places=2, default=100000, max_digits=14)),
                ("risk_multiplier", models.FloatField(default=1.0, help_text="Lot multiplier vs reference portfolio")),
                ("realised_pnl", models.DecimalField(decimal_places=2, default=0, max_digits=14)),
                ("status", models.CharField(choices=[("active", "Active"), ("paused", "Paused"), ("terminated", "Terminated")], default="active", max_length=20)),
                ("is_active", models.BooleanField(default=True)),
                ("added_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("fund_manager", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="managed_clients", to="autotrade.fundmanagerprofile")),
                ("client_user", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="managed_by", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-added_at"]},
        ),
        migrations.CreateModel(
            name="FundTrade",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("index", models.CharField(max_length=20)),
                ("direction", models.CharField(max_length=4)),
                ("strike", models.IntegerField()),
                ("lots_reference", models.IntegerField(default=1, help_text="Reference lots — each client scales by their risk_multiplier")),
                ("status", models.CharField(choices=[("pending", "Pending"), ("partial", "Partial"), ("complete", "Complete"), ("failed", "Failed")], default="pending", max_length=20)),
                ("clients_total", models.IntegerField(default=0)),
                ("clients_filled", models.IntegerField(default=0)),
                ("total_pnl", models.DecimalField(blank=True, decimal_places=2, max_digits=14, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("closed_at", models.DateTimeField(blank=True, null=True)),
                ("fund_manager", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="fund_trades", to="autotrade.fundmanagerprofile")),
                ("signal_ref", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to="accounts.tradesignal")),
            ],
            options={"ordering": ["-created_at"]},
        ),
    ]
