from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0023_add_coupon"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OutboundWebhook",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False)),
                ("user", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="outbound_webhooks",
                    to=settings.AUTH_USER_MODEL,
                )),
                ("name", models.CharField(max_length=80, help_text="Friendly label, e.g. 'My Trading Bot'")),
                ("url", models.URLField(max_length=500, help_text="HTTPS endpoint that receives POST events")),
                ("secret", models.CharField(
                    max_length=64, blank=True,
                    help_text="Optional HMAC-SHA256 signing secret. Sent as X-Webhook-Signature header.",
                )),
                ("events", models.CharField(
                    max_length=200, default="signal.new",
                    help_text="Comma-separated events: signal.new, signal.resolved, autotrade.opened, autotrade.closed",
                )),
                ("is_active", models.BooleanField(default=True)),
                ("last_fired_at", models.DateTimeField(null=True, blank=True)),
                ("last_status_code", models.PositiveSmallIntegerField(null=True, blank=True)),
                ("failure_count", models.PositiveSmallIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(fields=["user", "is_active"], name="webhook_user_active_idx"),
                ],
            },
        ),
    ]
