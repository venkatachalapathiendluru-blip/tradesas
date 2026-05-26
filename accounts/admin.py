from django.contrib import admin
from .models import UserProfile, Subscription, TradeSignal


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ["user", "google_id", "phone", "telegram_chat_id", "created_at"]
    search_fields = ["user__email", "phone", "telegram_chat_id"]


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ["user", "plan", "status", "active_until", "signals_used_today", "created_at"]
    list_filter = ["plan", "status"]
    search_fields = ["user__email", "razorpay_subscription_id"]
    actions = ["activate_monthly", "activate_yearly", "set_expired"]

    @admin.action(description="Activate Monthly Pro (30 days)")
    def activate_monthly(self, request, queryset):
        for sub in queryset:
            sub.activate("monthly", days=30)

    @admin.action(description="Activate Yearly Pro (365 days)")
    def activate_yearly(self, request, queryset):
        for sub in queryset:
            sub.activate("yearly", days=365)

    @admin.action(description="Set Expired")
    def set_expired(self, request, queryset):
        queryset.update(status="expired")


@admin.register(TradeSignal)
class TradeSignalAdmin(admin.ModelAdmin):
    list_display = [
        "index", "direction", "confidence", "confidence_score",
        "spot", "strike", "entry_lo", "stop_loss", "target1", "generated_at",
    ]
    list_filter = ["index", "direction", "confidence", "is_premium"]
    search_fields = ["reason"]
    ordering = ["-generated_at"]
