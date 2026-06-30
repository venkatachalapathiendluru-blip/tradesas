from django.db import models

# Create your models here.
from django.contrib.auth.models import User
from django.db import models
import secrets


class APIKey(models.Model):
    """
    API key for the public REST API v1.
    Each user gets one key per plan tier.
    Rate limit = requests_per_day based on plan.
    """
    TIER_CHOICES = [
        ("free",          "Free (100 req/day)"),
        ("trader",        "Trader (1,000 req/day)"),
        ("pro",           "Pro (10,000 req/day)"),
        ("institutional", "Institutional (unlimited)"),
    ]
    DAILY_LIMITS = {
        "free": 100,
        "trader": 1_000,
        "pro": 10_000,
        "institutional": 10_000_000,
    }

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="api_key")
    key = models.CharField(max_length=64, unique=True, db_index=True)
    tier = models.CharField(max_length=16, choices=TIER_CHOICES, default="free")
    is_active = models.BooleanField(default=True)
    requests_today = models.IntegerField(default=0)
    requests_total = models.IntegerField(default=0)
    last_reset_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"APIKey({self.user.username} [{self.tier}])"

    @classmethod
    def generate(cls, user, tier="free") -> "APIKey":
        key_str = f"sk-{secrets.token_urlsafe(40)}"
        return cls.objects.create(user=user, key=key_str, tier=tier)

    @property
    def daily_limit(self) -> int:
        return self.DAILY_LIMITS.get(self.tier, 100)

    @property
    def is_rate_limited(self) -> bool:
        return self.requests_today >= self.daily_limit

    def record_request(self):
        from django.utils import timezone
        today = timezone.now().date()
        if self.last_reset_date != today:
            self.requests_today = 0
            self.last_reset_date = today
        self.requests_today += 1
        self.requests_total += 1
        self.last_used_at = timezone.now()
        self.save(update_fields=["requests_today", "requests_total", "last_reset_date", "last_used_at"])
