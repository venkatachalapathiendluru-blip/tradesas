import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("autotrade", "0010_add_algo_beginner_fields"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MultiLegStrategy",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=100)),
                ("index", models.CharField(default="NIFTY", max_length=20)),
                ("template", models.CharField(
                    choices=[
                        ("custom", "Custom"), ("long_straddle", "Long Straddle"),
                        ("short_straddle", "Short Straddle"), ("long_strangle", "Long Strangle"),
                        ("short_strangle", "Short Strangle"), ("bull_call_spread", "Bull Call Spread"),
                        ("bear_put_spread", "Bear Put Spread"), ("iron_condor", "Iron Condor"),
                        ("iron_butterfly", "Iron Butterfly"),
                    ],
                    default="custom", max_length=30,
                )),
                ("status", models.CharField(
                    choices=[("draft", "Draft"), ("deployed", "Deployed"), ("closed", "Closed")],
                    default="draft", max_length=10,
                )),
                ("paper_mode", models.BooleanField(default=True)),
                ("net_premium", models.FloatField(default=0)),
                ("max_loss", models.FloatField(blank=True, null=True)),
                ("max_profit", models.FloatField(blank=True, null=True)),
                ("net_delta", models.FloatField(default=0)),
                ("net_theta", models.FloatField(default=0)),
                ("deployed_at", models.DateTimeField(blank=True, null=True)),
                ("closed_at", models.DateTimeField(blank=True, null=True)),
                ("realised_pnl", models.FloatField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("user", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="multi_leg_strategies",
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="MultiLegPosition",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("leg_number", models.IntegerField(default=1)),
                ("option_type", models.CharField(choices=[("CE", "Call"), ("PE", "Put")], max_length=2)),
                ("action", models.CharField(choices=[("BUY", "Buy"), ("SELL", "Sell")], max_length=4)),
                ("strike", models.IntegerField()),
                ("expiry", models.DateField(blank=True, null=True)),
                ("lots", models.IntegerField(default=1)),
                ("premium", models.FloatField(blank=True, null=True)),
                ("order_id", models.CharField(blank=True, max_length=100)),
                ("fill_price", models.FloatField(blank=True, null=True)),
                ("delta", models.FloatField(blank=True, null=True)),
                ("gamma", models.FloatField(blank=True, null=True)),
                ("theta", models.FloatField(blank=True, null=True)),
                ("vega", models.FloatField(blank=True, null=True)),
                ("strategy", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="legs",
                    to="autotrade.multilegstrategy",
                )),
            ],
            options={"ordering": ["leg_number"]},
        ),
    ]
