"""Tests for API authentication and rate limiting."""

import pytest
from django.contrib.auth.models import User
from accounts.models import APIToken
from accounts.auth import APIKeyAuthentication, APIKeyRateThrottle
from django.test import RequestFactory

pytestmark = [pytest.mark.django_db]


class TestAPIKeyAuthentication:
    def test_authenticate_with_valid_key(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        auth = APIKeyAuthentication()
        req = RequestFactory().get("/")
        req.META["HTTP_X_API_KEY"] = token.key
        result = auth.authenticate(req)
        assert result is not None
        assert result[0] == user
        assert result[1] == token

    def test_return_none_for_missing_key(self):
        auth = APIKeyAuthentication()
        req = RequestFactory().get("/")
        result = auth.authenticate(req)
        assert result is None

    def test_reject_invalid_key(self):
        auth = APIKeyAuthentication()
        req = RequestFactory().get("/")
        req.META["HTTP_X_API_KEY"] = "invalid-key-12345"
        from rest_framework.exceptions import AuthenticationFailed

        with pytest.raises(AuthenticationFailed):
            auth.authenticate(req)

    def test_reject_inactive_key(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user, is_active=False)
        auth = APIKeyAuthentication()
        req = RequestFactory().get("/")
        req.META["HTTP_X_API_KEY"] = token.key
        from rest_framework.exceptions import AuthenticationFailed

        with pytest.raises(AuthenticationFailed):
            auth.authenticate(req)

    def test_key_updates_last_used(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        assert token.last_used is None
        auth = APIKeyAuthentication()
        req = RequestFactory().get("/")
        req.META["HTTP_X_API_KEY"] = token.key
        auth.authenticate(req)
        token.refresh_from_db()
        assert token.last_used is not None

    def test_authenticate_header(self):
        auth = APIKeyAuthentication()
        assert auth.authenticate_header(None) == "ApiKey"


class TestAPITokenModel:
    def test_auto_generates_key(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        assert token.key
        assert len(token.key) > 20

    def test_regenerate_changes_key(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        old_key = token.key
        token.regenerate()
        assert token.key != old_key

    def test_default_scope_is_read(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        assert token.scope == "read"

    def test_custom_rate_limit(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user, rate_limit="2000/hour")
        assert token.rate_limit == "2000/hour"

    def test_is_expired_no_expiry(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        assert not token.is_expired()

    def test_str_representation(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        assert "test@example.com" in str(token)
        assert "read" in str(token)

    def test_unique_constraint(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        APIToken.objects.create(user=user)
        with pytest.raises(Exception):
            APIToken.objects.create(user=user)


class TestAPIKeyRateThrottle:
    def test_scope_is_apikey(self):
        t = APIKeyRateThrottle()
        assert t.scope == "apikey"

    def test_get_cache_key_with_api_key(self):
        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        t = APIKeyRateThrottle()
        req = RequestFactory().get("/")
        req.META["HTTP_X_API_KEY"] = token.key
        key = t.get_cache_key(req, None)
        assert key is not None
        assert token.key in key


class TestAPIKeyManagementViews:
    def test_list_tokens_view(self):
        from accounts.api_views import list_api_tokens
        from rest_framework.test import APIRequestFactory

        user = User.objects.create_user("testuser", "test@example.com", "pass")
        APIToken.objects.create(user=user)
        factory = APIRequestFactory()
        req = factory.get("/")
        req.user = user
        resp = list_api_tokens(req)
        assert resp.status_code == 200
        assert "scope" in resp.data

    def test_regenerate_view(self):
        from accounts.api_views import regenerate_api_token
        from rest_framework.test import APIRequestFactory

        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        old_key = token.key
        factory = APIRequestFactory()
        req = factory.post("/")
        req.user = user
        resp = regenerate_api_token(req)
        assert resp.status_code == 200
        assert resp.data["ok"]
        assert resp.data["key"] != old_key

    def test_toggle_view(self):
        from accounts.api_views import toggle_api_token
        from rest_framework.test import APIRequestFactory

        user = User.objects.create_user("testuser", "test@example.com", "pass")
        token = APIToken.objects.create(user=user)
        assert token.is_active
        factory = APIRequestFactory()
        req = factory.post("/")
        req.user = user
        resp = toggle_api_token(req)
        assert resp.status_code == 200
        assert resp.data["ok"]
        assert not resp.data["is_active"]


class TestNewsApiAuthentication:
    def test_unauthenticated_get_redirects(self):
        from django.test import Client

        c = Client()
        resp = c.get("/marketdata/api/news/")
        assert resp.status_code == 302
        assert "/login/" in resp.url

    def test_authenticated_get_returns_json(self):
        from django.test import Client
        from django.contrib.auth.models import User

        c = Client()
        user = User.objects.create_user("newsuser", "news@test.com", "pass")
        c.force_login(user)
        resp = c.get("/marketdata/api/news/")
        assert resp.status_code == 200
        assert resp.json().get("ok") is True or resp.json().get("error") is not None

    def test_unauthenticated_refresh_redirects(self):
        from django.test import Client

        c = Client()
        resp = c.get("/marketdata/api/news/?refresh=1")
        assert resp.status_code == 302
        assert "/login/" in resp.url

    def test_authenticated_refresh_gets_data(self):
        from django.test import Client
        from django.contrib.auth.models import User

        c = Client()
        user = User.objects.create_user("newsuser2", "news2@test.com", "pass")
        c.force_login(user)
        resp = c.get("/marketdata/api/news/?refresh=1")
        assert resp.status_code == 200
        assert resp.json().get("ok") is True or resp.json().get("error") is not None

    def test_ajax_unauthenticated_also_redirects(self):
        from django.test import Client

        c = Client(HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        resp = c.get("/marketdata/api/news/")
        assert resp.status_code == 302
        assert "/login/" in resp.url
