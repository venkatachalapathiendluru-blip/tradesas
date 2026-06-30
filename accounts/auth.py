"""
Custom DRF authentication + throttling for API key access.
"""

from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.throttling import SimpleRateThrottle


class APIKeyAuthentication(BaseAuthentication):
    """Authenticate via X-API-Key header against the APIToken model."""

    keyword = "ApiKey"

    def authenticate(self, request):
        api_key = request.META.get("HTTP_X_API_KEY")
        if not api_key:
            return None

        from accounts.models import APIToken

        try:
            token = APIToken.objects.select_related("user").get(
                key=api_key, is_active=True
            )
        except APIToken.DoesNotExist:
            raise AuthenticationFailed("Invalid or inactive API key")

        token.last_used = timezone.now()
        token.save(update_fields=["last_used"])
        return (token.user, token)

    def authenticate_header(self, request):
        return "ApiKey"


class APIKeyRateThrottle(SimpleRateThrottle):
    """
    Rate limiting scoped to API key.
    Falls back to user rate limit if no API key is provided.
    """

    scope = "apikey"

    def get_cache_key(self, request, view):
        api_key = request.META.get("HTTP_X_API_KEY")
        if api_key:
            return self.cache_format % {"scope": self.scope, "ident": api_key}
        if request.user.is_authenticated:
            return self.cache_format % {"scope": "user", "ident": request.user.pk}
        return self.get_ident(request)

    def allow_request(self, request, view):
        api_key = request.META.get("HTTP_X_API_KEY")
        if api_key:
            from accounts.models import APIToken

            try:
                token = APIToken.objects.get(key=api_key, is_active=True)
                if token.rate_limit:
                    self.scope = f"apikey_{token.pk}"
                    self.THROTTLE_RATES[self.scope] = token.rate_limit
            except APIToken.DoesNotExist:
                pass
        return super().allow_request(request, view)
