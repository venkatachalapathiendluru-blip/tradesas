from django.contrib import admin
from .models import UserProfile, Subscription, TradeSignal, EventCalendar, PricingPlan


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ["user", "google_id", "phone", "telegram_chat_id", "created_at"]
    search_fields = ["user__email", "phone", "telegram_chat_id"]


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = [
        "user",
        "plan",
        "status",
        "active_until",
        "signals_used_today",
        "created_at",
    ]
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
        "index",
        "direction",
        "confidence",
        "confidence_score",
        "spot",
        "strike",
        "entry_lo",
        "stop_loss",
        "target1",
        "generated_at",
    ]
    list_filter = ["index", "direction", "confidence", "is_premium"]
    search_fields = ["reason"]
    ordering = ["-generated_at"]


@admin.register(EventCalendar)
class EventCalendarAdmin(admin.ModelAdmin):
    list_display = ["date", "title", "event_type", "impact", "index_affected"]
    list_filter = ["event_type", "impact"]
    search_fields = ["title"]
    ordering = ["date"]


@admin.register(PricingPlan)
class PricingPlanAdmin(admin.ModelAdmin):
    list_display = [
        "display_name", "monthly_price", "yearly_price", "monthly_plan_key",
        "yearly_plan_key", "algo_slots", "is_featured", "is_contact_sales",
        "sort_order", "is_active",
    ]
    list_editable = ["monthly_price", "yearly_price", "sort_order", "is_active", "is_featured"]
    list_filter = ["is_active", "is_featured", "is_contact_sales"]
    ordering = ["sort_order"]
    fieldsets = (
        ("Display", {"fields": ("key", "display_name", "tagline", "badge_label", "color_hex", "sort_order", "is_active", "is_featured", "is_contact_sales")}),
        ("Pricing (₹ INR)", {"fields": ("monthly_price", "yearly_price")}),
        ("Plan Keys (maps to Subscription model)", {"fields": ("monthly_plan_key", "yearly_plan_key")}),
        ("Limits", {"fields": ("algo_slots",)}),
        ("Features (JSON list)", {"fields": ("features",), "classes": ("collapse",)}),
    )


from accounts.models import Coupon, ReferralCode, ReferralSignup, UserAuditLog


@admin.register(ReferralCode)
class ReferralCodeAdmin(admin.ModelAdmin):
    list_display = ["user", "code", "credit_balance", "created_at"]
    search_fields = ["user__username", "user__email", "code"]
    readonly_fields = ["code", "created_at"]


@admin.register(ReferralSignup)
class ReferralSignupAdmin(admin.ModelAdmin):
    list_display = ["referrer", "referred", "code_used", "credit_awarded", "created_at"]
    list_filter = ["credit_awarded"]
    search_fields = ["referrer__username", "referred__username", "code_used"]
    readonly_fields = ["created_at"]


@admin.register(UserAuditLog)
class UserAuditLogAdmin(admin.ModelAdmin):
    list_display = ["created_at", "action", "user", "ip_address", "success"]
    list_filter = ["action", "success"]
    search_fields = ["user__username", "ip_address", "detail"]
    readonly_fields = ["user", "action", "ip_address", "user_agent", "detail", "success", "created_at"]
    ordering = ["-created_at"]

    def has_add_permission(self, request):
        return False  # immutable log — no manual creates

    def has_change_permission(self, request, obj=None):
        return False  # immutable log — no edits


@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):
    list_display = ["code", "discount_type", "discount_value", "used_count", "max_uses", "is_active", "valid_until"]
    list_filter = ["discount_type", "is_active"]
    search_fields = ["code"]
    readonly_fields = ["used_count", "created_at"]
