from django.contrib import admin
from .models import RegimeRecord, RegimeAccuracy, IndexConfig, clear_index_config_cache


@admin.register(RegimeRecord)
class RegimeRecordAdmin(admin.ModelAdmin):
    list_display = ("timestamp", "index", "regime", "vix", "pcr", "stability_label")
    list_filter = ("index", "regime", "stability_label")
    search_fields = ("index", "regime")
    date_hierarchy = "date"
    ordering = ("-timestamp",)


@admin.register(RegimeAccuracy)
class RegimeAccuracyAdmin(admin.ModelAdmin):
    list_display = ("index", "regime", "sample_size", "win_rate", "avg_pnl_pct")
    list_filter = ("index", "regime")


@admin.register(IndexConfig)
class IndexConfigAdmin(admin.ModelAdmin):
    list_display = ("index", "lot_size", "strike_step", "expiry_weekday",
                    "expiry_frequency", "is_active", "updated_at", "notes")
    list_editable = ("lot_size", "strike_step", "is_active")
    ordering = ("index",)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        clear_index_config_cache()
        self.message_user(request, f"IndexConfig saved — in-memory cache cleared. New lot size active immediately.")
