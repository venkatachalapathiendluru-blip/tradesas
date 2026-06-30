from django.contrib import admin
from .models import OptionReversal, OptionTrade


@admin.register(OptionReversal)
class OptionReversalAdmin(admin.ModelAdmin):
    list_display = [
        "reversal_date",
        "index",
        "interval",
        "from_trend",
        "to_trend",
        "momentum_bias",
        "confidence_score",
        "otm_strike",
        "risk_reward_ratio",
    ]
    list_filter = ["index", "interval", "momentum_bias", "to_trend", "reversal_date"]
    search_fields = ["index", "remarks"]
    date_hierarchy = "reversal_date"
    readonly_fields = ["updated_at"]

    fieldsets = (
        (
            "Basic Info",
            {
                "fields": (
                    "index",
                    "interval",
                    "reversal_date",
                    "from_trend",
                    "to_trend",
                    "momentum_bias",
                )
            },
        ),
        (
            "Streak & Change",
            {
                "fields": (
                    "prev_streak_days",
                    "new_streak_days",
                    "prev_change",
                    "new_change",
                )
            },
        ),
        (
            "Strike Recommendations",
            {
                "fields": (
                    "spot_price",
                    "atm_strike",
                    "itm_strike",
                    "otm_strike",
                    "deep_otm_strike",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Entry & Exit",
            {
                "fields": (
                    "entry_price_min",
                    "entry_price_max",
                    "target_1",
                    "target_2",
                    "target_3",
                    "stop_loss",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Risk/Reward",
            {
                "fields": (
                    "risk_amount",
                    "reward_amount",
                    "risk_reward_ratio",
                    "confidence_score",
                    "win_rate",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Expiry & Greeks",
            {
                "fields": (
                    "recommended_expiry",
                    "days_to_expiry",
                    "delta",
                    "theta",
                    "vega",
                    "gamma",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Market Structure",
            {
                "fields": ("pcr_ratio", "max_pain_strike", "iv_percentile"),
                "classes": ("collapse",),
            },
        ),
        (
            "Pivot Levels",
            {
                "fields": (
                    "pivot",
                    "resistance_1",
                    "resistance_2",
                    "support_1",
                    "support_2",
                ),
                "classes": ("collapse",),
            },
        ),
        ("Notes", {"fields": ("remarks", "updated_at")}),
    )


@admin.register(OptionTrade)
class OptionTradeAdmin(admin.ModelAdmin):
    list_display = [
        "entry_date",
        "reversal",
        "option_type",
        "strike_price",
        "entry_premium",
        "exit_premium",
        "profit_loss",
        "profit_loss_percent",
        "status",
    ]
    list_filter = ["status", "option_type", "reversal__index", "entry_date"]
    search_fields = ["reversal__index", "entry_notes", "exit_notes"]
    date_hierarchy = "entry_date"
    readonly_fields = ["created_at", "updated_at", "profit_loss", "profit_loss_percent"]

    fieldsets = (
        (
            "Trade Details",
            {
                "fields": (
                    "reversal",
                    "option_type",
                    "strike_price",
                    "expiry_date",
                    "quantity",
                )
            },
        ),
        (
            "Entry",
            {"fields": ("entry_date", "entry_time", "entry_premium", "entry_notes")},
        ),
        ("Exit", {"fields": ("exit_date", "exit_time", "exit_premium", "exit_notes")}),
        ("P&L", {"fields": ("profit_loss", "profit_loss_percent", "status")}),
        ("Learning", {"fields": ("lessons_learned",)}),
        (
            "Metadata",
            {"fields": ("created_at", "updated_at"), "classes": ("collapse",)},
        ),
    )
