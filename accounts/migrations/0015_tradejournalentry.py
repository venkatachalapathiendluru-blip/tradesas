from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0014_subscription_algo_slots_alter_subscription_plan"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="TradeJournalEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("entry_reason", models.TextField(blank=True, help_text="Why did you take this trade?")),
                ("exit_reason", models.TextField(blank=True, help_text="Why did you exit?")),
                ("lessons", models.TextField(blank=True, help_text="What did you learn?")),
                ("mood", models.CharField(
                    blank=True,
                    choices=[
                        ("calm", "Calm & Focused"),
                        ("anxious", "Anxious"),
                        ("fomo", "FOMO"),
                        ("revenge", "Revenge Trade"),
                        ("confident", "Confident"),
                        ("uncertain", "Uncertain"),
                    ],
                    max_length=20,
                )),
                ("tags", models.JSONField(default=list, help_text="List of tag keys")),
                ("rating", models.IntegerField(blank=True, help_text="Trade quality 1-5", null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="journal_entries",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "signal",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="journal_entry",
                        to="accounts.tradesignal",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
                "indexes": [models.Index(fields=["user", "-created_at"], name="accounts_journal_user_idx")],
            },
        ),
    ]
