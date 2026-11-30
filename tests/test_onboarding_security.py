"""Production onboarding security (24 Oct 2026).

1. Google sign-in never silently takes over an account: tokens for another
   client ID are refused, password accounts and accounts linked to another
   Google ID are not auto-linked, provider errors are not reflected.
2. The internal CAI research loop is staff-only on the server.
3. Two users cannot read or change each other's objects by changing a URL ID
   or a request payload, and protected endpoints refuse anonymous requests.
All broker / network calls are mocked; no real orders or payments.
"""
import base64
import json
import time
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core import signing
from django.test import Client, override_settings

CID = "test-client.apps.googleusercontent.com"
User = get_user_model()


# ── 1. Google sign-in ──────────────────────────────────────────────────────

def _tokeninfo(**over):
    d = {"aud": CID, "sub": "g-111", "email": "person@example.com", "email_verified": "true", "name": "P Q"}
    d.update(over)
    return d


def _google_auth(info):
    resp = mock.Mock()
    resp.json.return_value = info
    c = Client()
    with mock.patch("accounts.views.requests.post", return_value=resp):
        r = c.post("/auth/google/", json.dumps({"credential": "x"}), content_type="application/json")
    return c, r


def _logged_in(client):
    return "_auth_user_id" in client.session


@pytest.mark.django_db
class TestGoogleAuthLinking:
    @pytest.fixture(autouse=True)
    def _client_id(self, settings):
        settings.GOOGLE_CLIENT_ID = CID

    def test_token_minted_for_another_client_is_refused(self):
        c, r = _google_auth(_tokeninfo(aud="someone-elses-app.apps.googleusercontent.com"))
        assert r.status_code == 401 and not _logged_in(c)
        assert not User.objects.filter(email="person@example.com").exists()

    @override_settings(GOOGLE_CLIENT_ID="")
    def test_refused_when_client_id_not_configured(self):
        c, r = _google_auth(_tokeninfo(aud=""))
        assert r.status_code == 401 and not _logged_in(c)

    def test_new_google_user_has_no_password(self):
        c, r = _google_auth(_tokeninfo())
        assert r.status_code == 200 and _logged_in(c)
        u = User.objects.get(email="person@example.com")
        assert not u.has_usable_password() and u.profile.google_id == "g-111"

    def test_existing_password_account_is_not_taken_over(self):
        victim = User.objects.create_user("someone", email="person@example.com", password="pw-123456")
        c, r = _google_auth(_tokeninfo())
        assert r.status_code == 409 and not _logged_in(c)
        from accounts.models import UserProfile
        assert not UserProfile.objects.filter(user=victim, google_id="g-111").exists()

    def test_email_case_variant_password_account_is_not_taken_over(self):
        User.objects.create_user("someone", email="Person@Example.com", password="pw-123456")
        c, r = _google_auth(_tokeninfo())
        assert r.status_code == 409 and not _logged_in(c)

    def test_account_linked_to_a_different_google_id_is_refused(self):
        from accounts.models import UserProfile
        u = User.objects.create_user("gl", email="person@example.com")
        u.set_unusable_password(); u.save()
        UserProfile.objects.update_or_create(user=u, defaults={"google_id": "g-OTHER"})
        c, r = _google_auth(_tokeninfo())
        assert r.status_code == 409 and not _logged_in(c)
        assert UserProfile.objects.get(user=u).google_id == "g-OTHER"

    def test_passwordless_account_is_linked_by_verified_email(self):
        u = User.objects.create_user("invited", email="person@example.com")
        u.set_unusable_password(); u.save()
        c, r = _google_auth(_tokeninfo())
        assert r.status_code == 200 and int(c.session["_auth_user_id"]) == u.id

    def test_returning_google_user_matched_by_google_id(self):
        _google_auth(_tokeninfo())
        c, r = _google_auth(_tokeninfo(email="changed@example.com"))
        assert r.status_code == 200
        assert User.objects.get(pk=c.session["_auth_user_id"]).email == "person@example.com"

    def test_missing_subject_is_refused(self):
        c, r = _google_auth(_tokeninfo(sub=""))
        assert r.status_code == 409 and not _logged_in(c)

    def test_unverified_email_is_refused(self):
        c, r = _google_auth(_tokeninfo(email_verified="false"))
        assert r.status_code == 401 and not _logged_in(c)

    def test_network_failure_does_not_leak_details(self):
        with mock.patch("accounts.views.requests.post", side_effect=Exception("internal-detail-xyz")):
            r = Client().post("/auth/google/", json.dumps({"credential": "x"}), content_type="application/json")
        assert r.status_code == 502 and b"internal-detail-xyz" not in r.content


def _id_token(**claims):
    payload = {"iss": "https://accounts.google.com", "aud": CID, "exp": int(time.time()) + 300,
               "sub": "g-111", "email": "person@example.com", "email_verified": True}
    payload.update(claims)
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{enc({'alg': 'RS256'})}.{enc(payload)}.sig"


def _callback(id_token=None, token_error=None, **params):
    resp = mock.Mock()
    resp.json.return_value = {"error": token_error} if token_error else {"id_token": id_token}
    c = Client()
    with mock.patch("accounts.views.requests.post", return_value=resp):
        r = c.get("/auth/google/callback/", params)
    return c, r


def _state():
    return signing.dumps({"nonce": "n"}, salt="google-oauth-state")


@pytest.mark.django_db
class TestGoogleCallback:
    @pytest.fixture(autouse=True)
    def _client_id(self, settings):
        settings.GOOGLE_CLIENT_ID, settings.GOOGLE_CLIENT_SECRET = CID, "s"

    def test_cancelled_sign_in(self):
        c, r = _callback(error="access_denied")
        assert r.status_code == 302 and r["Location"].endswith("google_error=cancelled")

    def test_provider_error_text_is_not_reflected(self):
        c, r = _callback(error="<b>Call 555 now</b>")
        assert r["Location"].endswith("google_error=provider_error") and "555" not in r["Location"]

    def test_invalid_state(self):
        c, r = _callback(code="c", state="forged")
        assert r["Location"].endswith("google_error=state_mismatch") and not _logged_in(c)

    def test_token_endpoint_error_is_not_reflected(self):
        c, r = _callback(code="c", state=_state(), token_error="weird<script>")
        assert r["Location"].endswith("google_error=token_error")

    def test_wrong_audience_refused(self):
        c, r = _callback(id_token=_id_token(aud="other"), code="c", state=_state())
        assert r["Location"].endswith("google_error=verification_failed") and not _logged_in(c)

    def test_password_account_not_taken_over_via_callback(self):
        User.objects.create_user("someone", email="person@example.com", password="pw-123456")
        c, r = _callback(id_token=_id_token(), code="c", state=_state())
        assert r["Location"].endswith("google_error=link_required") and not _logged_in(c)

    def test_successful_new_sign_in(self):
        c, r = _callback(id_token=_id_token(), code="c", state=_state())
        assert r.status_code == 302 and r["Location"].startswith("/onboarding/") and _logged_in(c)


# ── 2. CAI is staff-only ───────────────────────────────────────────────────

CAI_GET = ["/cai/dashboard/", "/cai/findings/", "/cai/finding/1/", "/cai/engine-status/", "/cai/training-data/"]
CAI_POST = ["/cai/run-audit/", "/cai/validation/create/1/", "/cai/validation/run/VR-1/", "/cai/validation/decide/VR-1/"]


@pytest.mark.django_db
@pytest.mark.parametrize("method,url", [("get", u) for u in CAI_GET] + [("post", u) for u in CAI_POST])
def test_cai_refuses_non_staff(method, url):
    c = Client()
    c.force_login(User.objects.create_user("plain", password="pw"))
    with mock.patch("cai.tasks.run_single_validation.delay") as queued:
        r = getattr(c, method)(url, {"status": "VALIDATED"} if method == "post" else None)
    assert r.status_code == 302 and "/admin/login/" in r["Location"]
    assert not queued.called


@pytest.mark.django_db
def test_cai_findings_open_to_staff():
    c = Client()
    c.force_login(User.objects.create_user("staffer", password="pw", is_staff=True))
    assert c.get("/cai/findings/").status_code == 200


# ── 3. Cross-user isolation ────────────────────────────────────────────────

def _user(name):
    from accounts.models import Subscription
    u = User.objects.create_user(name, password="pw-123456")
    sub, _ = Subscription.objects.get_or_create(user=u)
    sub.start_trial(days=7)  # pass pro gates so the ownership check is what is tested
    return u


@pytest.fixture
def two_users(db):
    from accounts.models import OutboundWebhook, TradeJournalEntry
    from autotrade.models import AutoTrade, MultiLegStrategy, StrategyDeployment
    from strategy.models import Strategy

    a, b = _user("qa_a"), _user("qa_b")
    objs = {}
    for u, tag in ((a, "A"), (b, "B")):
        objs[tag] = {
            "wh": OutboundWebhook.objects.create(user=u, name=f"{tag}-SECRET-HOOK", url="https://example.invalid/hook"),
            "je": TradeJournalEntry.objects.create(user=u, lessons=f"{tag}-SECRET-LESSON"),
            "trade": AutoTrade.objects.create(user=u, index="NIFTY", strike=31337 if tag == "B" else 22222,
                                              option_type="CE", status="OPEN", paper_trade=True,
                                              entry_price=100, sl_price=80, target_price=150, lots=1, lot_size=65, quantity=65),
            "dep": StrategyDeployment.objects.create(user=u, name=f"{tag}-SECRET-DEP"),
            "strat": Strategy.objects.create(user=u, name=f"{tag}-SECRET-STRAT"),
            "ml": MultiLegStrategy.objects.create(user=u, name=f"{tag}-SECRET-ML", status="draft"),
        }
    return a, b, objs


def _attack_urls(o):
    t, d, s = o["trade"].id, o["dep"].id, o["strat"].id
    return [
        ("post", f"/webhooks/{o['wh'].id}/delete/", None),
        ("post", f"/webhooks/{o['wh'].id}/test/", None),
        ("post", f"/journal/{o['je'].id}/delete/", None),
        ("get", f"/autotrade/journal/{t}/", None),
        ("json", "/autotrade/journal/save/", {"trade_id": t, "lessons": "overwritten-by-A"}),
        ("get", f"/autotrade/trade/{t}/explain/", None),
        ("get", f"/autotrade/api/trade/{t}/detail/", None),
        ("post", f"/autotrade/api/close-trade/{t}/", None),
        ("post", f"/autotrade/exit/{t}/", None),
        ("post", f"/autotrade/api/position/{t}/update-sl/", {"sl": "1"}),
        ("post", f"/autotrade/api/position/{t}/update-target/", {"target": "1"}),
        ("post", f"/autotrade/api/position/{t}/average/", None),
        ("get", f"/autotrade/strategy/{d}/", None),
        ("get", f"/autotrade/api/positions/{d}/", None),
        ("get", f"/autotrade/api/strategy/{d}/analytics/", None),
        ("get", f"/autotrade/api/strategy/{d}/transactions/", None),
        ("post", f"/autotrade/api/deployments/{d}/pause/", None),
        ("post", f"/autotrade/api/deployments/{d}/stop/", None),
        ("post", f"/autotrade/api/deployments/{d}/squareoff/", None),
        ("post", f"/autotrade/api/deployment/{d}/restart/", None),
        ("post", f"/autotrade/api/multi-leg/{o['ml'].id}/delete/", None),
        ("post", f"/autotrade/api/multi-leg/{o['ml'].id}/deploy/", None),
        ("get", f"/strategy/{s}/", None),
        ("post", f"/strategy/{s}/status/", {"status": "ARCHIVED"}),
        ("post", f"/strategy/{s}/deploy/", None),
    ]


LISTS = ["/webhooks/", "/journal/", "/autotrade/journal/api/", "/autotrade/api/deployments/",
         "/autotrade/api/order-history/", "/strategy/"]


def _snapshot(o):
    from accounts.models import OutboundWebhook, TradeJournalEntry
    from autotrade.models import AutoTrade, MultiLegStrategy, StrategyDeployment
    from strategy.models import Strategy
    t = AutoTrade.objects.filter(pk=o["trade"].pk).values("status", "sl_price", "target_price", "quantity", "exit_price").first()
    return {
        "wh": OutboundWebhook.objects.filter(pk=o["wh"].pk).exists(),
        "je": TradeJournalEntry.objects.filter(pk=o["je"].pk).values_list("lessons", flat=True).first(),
        "trade": t,
        "dep": StrategyDeployment.objects.filter(pk=o["dep"].pk).values("state", "paused_at", "stopped_at").first(),
        "strat": Strategy.objects.filter(pk=o["strat"].pk).values("status").first(),
        "ml": MultiLegStrategy.objects.filter(pk=o["ml"].pk).values("status").first(),
    }


@pytest.mark.parametrize("attacker,victim", [("A", "B"), ("B", "A")])
def test_user_cannot_touch_other_users_objects(two_users, attacker, victim):
    a, b, objs = two_users
    c = Client()
    c.force_login(a if attacker == "A" else b)
    before = _snapshot(objs[victim])
    with mock.patch("accounts.views.requests.post") as outbound, \
         mock.patch("requests.post") as outbound2, mock.patch("requests.get"):
        for method, url, data in _attack_urls(objs[victim]):
            if method == "json":
                r = c.post(url, json.dumps(data), content_type="application/json")
            else:
                r = getattr(c, method)(url, data or {})
            body = r.content.decode(errors="ignore")
            assert f"{victim}-SECRET" not in body, url
            if victim == "B":
                assert "31337" not in body, url
            assert r.status_code != 500, url
        for url in LISTS:
            body = c.get(url).content.decode(errors="ignore")
            assert f"{victim}-SECRET" not in body, url
        assert not outbound.called and not outbound2.called
    assert _snapshot(objs[victim]) == before


def test_owner_can_reach_own_objects(two_users):
    """Positive control: the refusals above are ownership checks, not broken endpoints."""
    a, b, objs = two_users
    c = Client()
    c.force_login(a)
    r = c.get(f"/autotrade/api/trade/{objs['A']['trade'].id}/detail/")
    assert r.status_code == 200 and b"22222" in r.content
    assert b"A-SECRET-HOOK" in c.get("/webhooks/").content
    r = c.post(f"/webhooks/{objs['A']['wh'].id}/delete/")
    from accounts.models import OutboundWebhook
    assert not OutboundWebhook.objects.filter(pk=objs["A"]["wh"].pk).exists()


@pytest.mark.parametrize("method,url", [
    ("get", "/autotrade/api/deployments/"), ("get", "/autotrade/api/order-history/"),
    ("get", "/autotrade/api/broker-status/"), ("post", "/autotrade/api/quick-execute/"),
    ("post", "/autotrade/api/squareoff-all/"), ("post", "/autotrade/api/stop-all/"),
    ("get", "/webhooks/"), ("get", "/journal/"), ("get", "/profile/"),
    ("post", "/api/delete-account/"), ("get", "/api/tokens/"), ("get", "/strategy/"),
])
@pytest.mark.django_db
def test_protected_endpoints_refuse_anonymous(method, url):
    r = getattr(Client(), method)(url)
    assert r.status_code in (302, 401, 403), (url, r.status_code)
    if r.status_code == 302:
        assert "login" in r["Location"], (url, r["Location"])
