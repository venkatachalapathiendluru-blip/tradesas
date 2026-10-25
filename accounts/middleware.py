from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import reverse, resolve
from django.http import HttpResponseRedirect


class DemoUserMiddleware:
    """
    Restricts the 'demo' account to only the War Room page.
    Any other URL is redirected to /marketdata/war-room/.
    Login/logout/static/admin are always allowed through.
    """

    ALLOWED_PATHS = {
        "/marketdata/war-room/",
        "/accounts/logout/",
        "/logout/",
        "/login/",
        "/accounts/login/",
        "/marketdata/history/",
    }
    ALLOWED_PREFIXES = (
        "/static/",
        "/media/",
        "/favicon",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and request.user.username == "demo":
            path = request.path_info
            allowed = path in self.ALLOWED_PATHS or any(
                path.startswith(p) for p in self.ALLOWED_PREFIXES
            )
            if not allowed:
                return HttpResponseRedirect("/marketdata/war-room/")
        return self.get_response(request)


class SingleSessionMiddleware:
    """
    Enforces one active login per user account.
    When a user logs in on a new device/browser, the old session is
    invalidated and the old device is redirected to the login page.
    Superusers are exempt (admin can use multiple devices).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not request.user.is_superuser:
            try:
                profile = request.user.profile
                current_key = request.session.session_key
                if (
                    profile.session_key
                    and current_key
                    and profile.session_key != current_key
                ):
                    logout(request)
                    login_url = reverse("accounts:login")
                    return redirect(f"{login_url}?kicked=1")
            except Exception:
                pass
        return self.get_response(request)
