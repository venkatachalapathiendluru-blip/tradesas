"""DRF views for API token management."""

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from accounts.models import APIToken


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def list_api_tokens(request):
    """List API tokens for the current user."""
    token, _ = APIToken.objects.get_or_create(user=request.user)
    return Response(
        {
            "key": token.key[-8:] if token.key else None,
            "key_prefix": token.key[:8] + "..." if token.key else None,
            "scope": token.scope,
            "rate_limit": token.rate_limit or "1000/hour",
            "is_active": token.is_active,
            "expires_at": token.expires_at.isoformat() if token.expires_at else None,
            "last_used": token.last_used.isoformat() if token.last_used else None,
            "created_at": token.created_at.isoformat() if token.created_at else None,
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def regenerate_api_token(request):
    """Regenerate the API key."""
    token, _ = APIToken.objects.get_or_create(user=request.user)
    old_prefix = token.key[:8] if token.key else ""
    token.regenerate()
    return Response(
        {
            "ok": True,
            "key": token.key,
            "previous_key_prefix": old_prefix + "...",
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def toggle_api_token(request):
    """Activate or deactivate the API token."""
    token, _ = APIToken.objects.get_or_create(user=request.user)
    token.is_active = not token.is_active
    token.save(update_fields=["is_active"])
    return Response(
        {
            "ok": True,
            "is_active": token.is_active,
        }
    )
