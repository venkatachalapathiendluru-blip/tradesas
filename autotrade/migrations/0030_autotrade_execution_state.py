from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("autotrade", "0029_alter_autotrade_exit_reason_alter_autotrade_status")]

    operations = [
        migrations.AddField(
            model_name="autotrade",
            name="execution_state",
            field=models.CharField(
                choices=[
                    ("VALIDATING", "Validating"),
                    ("SUBMITTING", "Submitting"),
                    ("ACCEPTED", "Accepted"),
                    ("PARTIALLY_FILLED", "Partially filled"),
                    ("FILLED", "Filled"),
                    ("REJECTED", "Rejected"),
                    ("CANCELLED", "Cancelled"),
                    ("FAILED", "Failed"),
                ],
                db_index=True,
                default="FILLED",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="autotrade",
            name="idempotency_key",
            field=models.CharField(blank=True, max_length=128, null=True, unique=True),
        ),
    ]
