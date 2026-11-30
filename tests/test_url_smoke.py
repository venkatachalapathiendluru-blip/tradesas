"""Every page URL returns 2xx and references only assets that exist.

Built from an audit of all concrete (parameter-free) routes: each was fetched
as a logged-in superuser and checked for raised exceptions, non-2xx statuses,
and dead static references.

What counts as a failure here, and what does not:
  - 2xx                     -> must pass
  - 3xx redirect            -> allowed. Deliberate legacy aliases, e.g.
                               /marketdata/backtest/ -> /marketdata/strategy-lab/
  - 405 Method Not Allowed  -> allowed. POST-only endpoints answer GET that way
  - 400 Bad Request         -> allowed. Endpoints requiring query params
                               (/marketdata/summary_api?date=...) reject a bare GET
  - any 5xx, or an exception -> FAIL

The exception path is the important one. A raised TemplateSyntaxError in a
lazily-rendered partial does not surface on a GET that skips that branch, so
status codes alone miss it. tests/test_template_integrity.py covers parse
errors globally; this file catches live render failures.

Slow: walks the whole URLconf and issues ~180 requests. Run with
  pytest tests/test_url_smoke.py -m slow
"""
import re

import pytest
from django.contrib.staticfiles import finders
from django.urls import URLPattern, URLResolver, get_resolver
from django.urls.resolvers import RegexPattern

# Routes we deliberately never walk.
SKIP_PREFIXES = ("admin/", "static/", "media/", "django-rq/")

# GET on these would mutate state or reach the broker/exchange.
MUTATING = (
    "logout", "delete", "remove", "cancel", "toggle", "disconnect", "revoke",
    "webhook", "callback", "oauth", "connect", "execute", "close_all",
    "trigger", "force", "reset", "sync", "send_", "notify", "kill",
    "start", "stop", "run_", "download", "export", "import", "upgrade",
    "downgrade", "pay", "subscribe", "unsubscribe", "verify", "confirm",
    "activate", "deactivate", "forgot", "_api_", "scan",
)

# Feature-flagged endpoints that intentionally 404 while the flag is off.
# live_shadow_views.live_ai_panel returns JsonResponse({"error": "disabled"},
# status=404) when the flag is unset.
EXPECTED_404 = {"/marketdata/live-ai/panel/", "/marketdata/live-ai/api/"}

# Data-gated JSON endpoint: JsonResponse({"error": "no snapshot"}, 404) until a
# MarketSnapshot row exists.
EXPECTED_404_PREFIXES = ("/marketdata/live-ai/", "/marketdata/api/monitor/")

# /api/v1/* is Bearer-token auth by design (publicapi.views._authenticate), so a
# session-authenticated browser request correctly gets 401, not 200.
TOKEN_AUTH_PREFIXES = ("/api/v1/",)

ASSET_RE = re.compile(
    r'<(?:link[^>]*href|script[^>]*src|img[^>]*src)\s*=\s*["\']([^"\']+)["\']',
    re.I,
)


def _valid_static_paths():
    """Every path a rendered /static/ URL may legitimately point at.

    Under DEBUG=False (which is what pytest-django does) {% static %} goes
    through ManifestStaticFilesStorage and emits HASHED names like
    design-system.906248c497ca.css. Those exist only in STATIC_ROOT, so a plain
    finders.find() on the rendered href always misses. Collect both the source
    names and the manifest's hashed names.
    """
    import pathlib

    from django.conf import settings
    from django.contrib.staticfiles.storage import staticfiles_storage

    paths = set()
    for finder in finders.get_finders():
        for path, _storage in finder.list(None):
            paths.add(path)

    hashed = getattr(staticfiles_storage, "hashed_files", None) or {}
    paths.update(hashed.values())

    static_root = getattr(settings, "STATIC_ROOT", None)
    if static_root and pathlib.Path(static_root).is_dir():
        root = pathlib.Path(static_root)
        for f in root.rglob("*"):
            if f.is_file():
                paths.add(str(f.relative_to(root)))
    return paths




def _pattern_str(entry):
    """Render a URL pattern as a request path.

    DRF's router registers RegexPatterns, whose str() keeps the anchors — that
    turned /api/vix/latest/ into the bogus path '/api/^vix/latest/$'.
    """
    text = str(entry.pattern)
    if isinstance(entry.pattern, RegexPattern):
        text = text.lstrip("^").rstrip("$")
    return text


def _walk(resolver, prefix=""):
    out = []
    for entry in resolver.url_patterns:
        pattern = prefix + _pattern_str(entry)
        if isinstance(entry, URLResolver):
            if any(pattern.startswith(skip) for skip in SKIP_PREFIXES):
                continue
            out += _walk(entry, pattern)
        elif isinstance(entry, URLPattern):
            out.append("/" + pattern.lstrip("/"))
    return out


def _page_urls():
    urls = {u for u in _walk(get_resolver()) if "<" not in u}
    return sorted(u for u in urls if not any(m in u for m in MUTATING))


PAGES = _page_urls()


def test_page_inventory_is_not_empty():
    """If the walker breaks, every test below would vacuously pass."""
    assert len(PAGES) > 150, f"only resolved {len(PAGES)} page URLs — walker broke?"


# Pages whose correct answer WITHOUT a credential is 503 "not configured".
# The sweep removes the credential so the result never depends on a real key
# in .env: url -> env var the view reads.
UNCONFIGURED_503 = {
    "/marketdata/upstox/auth/": "UPSTOX_API_KEY",   # optionchain.upstox._creds()
}


@pytest.mark.slow
@pytest.mark.parametrize("url", PAGES)
def test_page_renders(url, client, django_user_model, monkeypatch):
    if url in UNCONFIGURED_503:
        monkeypatch.delenv(UNCONFIGURED_503[url], raising=False)
    user = django_user_model.objects.create_user(
        username="url_smoke_admin",
        email="url_smoke@example.com",
        password="pw-for-tests-only",
        is_staff=True,
        is_superuser=True,
    )
    client.force_login(user)

    try:
        response = client.get(url, follow=False)
    except Exception as exc:  # noqa: BLE001 - an exception IS the finding
        pytest.fail(f"{url} raised {type(exc).__name__}: {exc}")

    status = response.status_code
    is_html = "html" in response.headers.get("Content-Type", "")

    if url in UNCONFIGURED_503:
        assert status == 503, f"{url} without {UNCONFIGURED_503[url]} -> {status}, expected 503"
        return

    if status >= 500:
        pytest.fail(f"{url} -> {status}")

    if not is_html:
        # JSON endpoints legitimately 401 (Bearer auth) or 404 (flag/data gated);
        # the meaningful contract there is "no 5xx, no exception", checked above.
        return

    if url in EXPECTED_404 or url.startswith(EXPECTED_404_PREFIXES):
        assert status == 404, f"{url} -> {status} (expected flag/data-gated 404)"
        return
    if url.startswith(TOKEN_AUTH_PREFIXES) and status == 401:
        return
    if status in (400, 405):
        # 400: endpoint requires query params. 405: POST-only endpoint.
        return
    if 400 <= status < 500:
        pytest.fail(f"{url} -> {status} (unexplained 4xx)")

    body = response.content.decode("utf-8", "ignore")
    valid = _valid_static_paths()
    missing = []
    for ref in set(ASSET_RE.findall(body)):
        if not ref.startswith(("/", "static/")):
            continue  # external CDN — reachability is not this test's job
        path = ref.split("?")[0].split("#")[0]
        if path.startswith("/static/"):
            path = path[len("/static/"):]
        else:
            path = path[len("static/"):]
        if path and path not in valid:
            missing.append(ref)
    assert not missing, f"{url} references missing static files: {sorted(missing)}"


# ── Upstox platform auth: explicit credential behaviour (no key, no network) ──

@pytest.fixture
def staff_client(client, django_user_model):
    """Platform Upstox auth is staff-only (tests/test_upstox_platform_oauth.py)."""
    staff = django_user_model.objects.create_user("upx_staff", password="pw-for-tests-only", is_staff=True)
    client.force_login(staff)
    return client


def test_upstox_auth_without_api_key_is_503_not_configured(staff_client, monkeypatch):
    """Missing UPSTOX_API_KEY must answer 503 'not set' — never a redirect with
    an empty client_id and never an exception."""
    client = staff_client
    monkeypatch.delenv("UPSTOX_API_KEY", raising=False)
    response = client.get("/marketdata/upstox/auth/", follow=False)
    assert response.status_code == 503
    assert b"UPSTOX_API_KEY not set" in response.content


def test_upstox_auth_with_test_key_redirects_to_upstox_login(staff_client, monkeypatch):
    """With a (test-only) key the view only builds the authorize URL locally
    and redirects; no request leaves the process."""
    from urllib.parse import parse_qs, urlsplit

    from optionchain.upstox import AUTH_URL

    client = staff_client
    monkeypatch.setenv("UPSTOX_API_KEY", "test-only-upstox-key")
    response = client.get("/marketdata/upstox/auth/", follow=False)
    assert response.status_code == 302
    loc = urlsplit(response["Location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == AUTH_URL
    assert parse_qs(loc.query)["client_id"] == ["test-only-upstox-key"]
