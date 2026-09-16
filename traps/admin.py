from django.contrib import admin

from .models import CaptureSession, OISnapshot, OrderFlowBar, SmartMoneyLevel, TrapSignal


@admin.register(OISnapshot)
class OISnapshotAdmin(admin.ModelAdmin):
    list_display = ("index", "strike", "timestamp", "call_ltp", "put_ltp", "provenance")
    list_filter = ("index", "provenance")
    search_fields = ("index", "strike")
    date_hierarchy = "timestamp"


@admin.register(OrderFlowBar)
class OrderFlowBarAdmin(admin.ModelAdmin):
    list_display = ("index", "strike", "side", "timestamp", "ltp", "delta", "provenance")
    list_filter = ("index", "side", "provenance")
    search_fields = ("index", "strike")
    date_hierarchy = "timestamp"


@admin.register(TrapSignal)
class TrapSignalAdmin(admin.ModelAdmin):
    list_display = ("index", "trap_type", "action", "status", "strike", "confidence", "created_at")
    list_filter = ("index", "trap_type", "status")
    search_fields = ("index", "strike")
    date_hierarchy = "created_at"


@admin.register(SmartMoneyLevel)
class SmartMoneyLevelAdmin(admin.ModelAdmin):
    list_display = ("index", "date", "level_type", "price", "strength", "is_active")
    list_filter = ("index", "level_type", "is_active")
    date_hierarchy = "date"


@admin.register(CaptureSession)
class CaptureSessionAdmin(admin.ModelAdmin):
    list_display = (
        "index",
        "session_date",
        "status",
        "expected_minutes",
        "observed_minutes",
        "completeness_pct",
    )
    list_filter = ("index", "status")
    date_hierarchy = "session_date"