import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("autotrade", "0011_multilestrategy"),
    ]

    operations = [
        migrations.CreateModel(
            name="AlgoLeaderboardEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=100)),
                ("index", models.CharField(
                    choices=[("NIFTY", "NIFTY"), ("SENSEX", "SENSEX"), ("BANKNIFTY", "BANKNIFTY"), ("ALL", "All")],
                    default="NIFTY", max_length=20,
                )),
                ("strategy_type", models.CharField(default="Directional", max_length=50)),
                ("period_days", models.IntegerField(default=30)),
                ("total_trades", models.IntegerField(default=0)),
                ("win_rate", models.FloatField(default=0)),
                ("avg_return_pct", models.FloatField(default=0)),
                ("max_drawdown_pct", models.FloatField(default=0)),
                ("sharpe_ratio", models.FloatField(blank=True, null=True)),
                ("verified", models.BooleanField(default=False)),
                ("live_since", models.DateField(blank=True, null=True)),
                ("description", models.TextField(blank=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("algo", models.ForeignKey(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name="leaderboard_entries",
                    to="autotrade.prebuiltalgo",
                )),
            ],
            options={"ordering": ["-avg_return_pct"]},
        ),
    ]
