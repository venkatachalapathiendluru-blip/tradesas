import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_outcome_tracking"),
    ]

    operations = [
        # ── New fields on TradeSignal ──────────────────────────────────────────
        migrations.AddField(
            model_name="tradesignal",
            name="trap_type",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "None"),
                    ("STOP_HUNT", "Stop Hunt — Big Players"),
                    ("BULL_TRAP", "Bull Trap — PCR Extreme"),
                    ("BEAR_TRAP", "Bear Trap — PCR Extreme"),
                    ("NEWS_IMPACT", "News / Event Impact"),
                    ("OI_WALL", "OI Wall at Strike"),
                    ("IV_CRUSH", "IV Crush on Expiry"),
                    ("MAX_PAIN", "Max Pain Pull"),
                    ("TECHNICAL", "Technical Failure"),
                ],
                default="",
                max_length=15,
            ),
        ),
        migrations.AddField(
            model_name="tradesignal",
            name="failure_reason",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="tradesignal",
            name="event_risk",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        # ── MarketEvent model ─────────────────────────────────────────────────
        migrations.CreateModel(
            name="MarketEvent",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("date", models.DateField(db_index=True)),
                (
                    "event_type",
                    models.CharField(
                        choices=[
                            ("RBI_MPC", "RBI Monetary Policy Committee"),
                            ("US_FED", "US Federal Reserve FOMC"),
                            ("US_CPI", "US CPI Inflation Data"),
                            ("US_NFP", "US Non-Farm Payrolls"),
                            ("INDIA_CPI", "India CPI Inflation Data"),
                            ("INDIA_GDP", "India GDP Data"),
                            ("INDIA_BUDGET", "Union Budget"),
                            ("EXPIRY_MONTHLY", "Monthly F&O Expiry"),
                            ("EXPIRY_WEEKLY", "Weekly F&O Expiry"),
                            ("ELECTION", "Election Results"),
                            ("GLOBAL", "Global Risk Event"),
                            ("OTHER", "Other"),
                        ],
                        max_length=20,
                    ),
                ),
                ("title", models.CharField(max_length=200)),
                (
                    "severity",
                    models.CharField(
                        choices=[
                            ("HIGH", "High — ±2 % move likely"),
                            ("MEDIUM", "Medium — ±1 % move likely"),
                            ("LOW", "Low — < 0.5 % move"),
                        ],
                        default="HIGH",
                        max_length=10,
                    ),
                ),
                (
                    "expected_bias",
                    models.CharField(
                        default="VOLATILE",
                        max_length=20,
                        help_text="BULLISH / BEARISH / VOLATILE / UNKNOWN",
                    ),
                ),
                (
                    "actual_nifty_move_pct",
                    models.FloatField(
                        blank=True,
                        null=True,
                        help_text="Filled in post-event by resolve task",
                    ),
                ),
                ("notes", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "ordering": ["date"],
            },
        ),
        migrations.AddIndex(
            model_name="marketevent",
            index=models.Index(
                fields=["date", "severity"], name="accounts_ma_date_sev_idx"
            ),
        ),
    ]
