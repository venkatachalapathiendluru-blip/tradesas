from django.contrib import admin
from .models import TraderProfile, CopySubscription, CopiedTrade


@admin.register(TraderProfile)
class TraderProfileAdmin(admin.ModelAdmin):
    list_display = ["user", "is_verified", "is_public"]
    list_filter = ["is_verified", "is_public"]
    search_fields = ["user__username"]
    list_editable = ["is_verified", "is_public"]


@admin.register(CopySubscription)
class CopySubscriptionAdmin(admin.ModelAdmin):
    list_display = ["follower", "leader", "status", "risk_multiplier", "paper_mode", "total_trades_copied"]
    list_filter = ["status", "paper_mode"]
    search_fields = ["follower__username"]


@admin.register(CopiedTrade)
class CopiedTradeAdmin(admin.ModelAdmin):
    list_display = ["subscription", "index", "direction", "strike", "lots", "entry_price"]
    list_filter = ["direction", "index"]
    ordering = ["-id"]
