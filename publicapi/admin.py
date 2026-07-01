from django.contrib import admin
from .models import APIKey


@admin.register(APIKey)
class APIKeyAdmin(admin.ModelAdmin):
    list_display = ["user", "key_preview", "tier", "is_active", "requests_today", "created_at"]
    list_filter = ["is_active", "tier"]
    search_fields = ["user__username"]
    readonly_fields = ["key", "created_at", "requests_today"]

    def key_preview(self, obj):
        return obj.key[:16] + "…" if obj.key else "—"
    key_preview.short_description = "API Key"
