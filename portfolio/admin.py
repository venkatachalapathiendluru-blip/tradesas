from django.contrib import admin
from .models import Portfolio, DailyPnL


@admin.register(Portfolio)
class PortfolioAdmin(admin.ModelAdmin):
    list_display = [
        "user",
        "initial_capital",
        "current_value",
        "total_pnl",
        "win_rate",
        "sharpe_ratio",
        "max_drawdown",
        "updated_at",
    ]
    search_fields = ["user__username"]
    readonly_fields = ["updated_at"]


@admin.register(DailyPnL)
class DailyPnLAdmin(admin.ModelAdmin):
    list_display = ["user", "date", "pnl", "trades", "win_trades", "cumulative"]
    list_filter = ["date"]
    search_fields = ["user__username"]
