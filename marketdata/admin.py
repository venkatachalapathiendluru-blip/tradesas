from django.contrib import admin
from .models import RegimeRecord, RegimeAccuracy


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
