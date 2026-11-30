"""Live signals are a paid product: locked for anonymous / free / expired viewers in market hours."""
import datetime
import json

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.http import JsonResponse
from django.test import RequestFactory
from django.utils import timezone

from marketdata import live_lock as ll

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _user(name, plan=False, staff=False):
    from accounts.models import Subscription

    u = User.objects.create_user(name, f"{name}@example.com", "pw", is_staff=staff)
    if plan:
        Subscription.objects.update_or_create(
            user=u, defaults={"plan": "monthly", "status": "active", "active_until": timezone.now() + datetime.timedelta(days=9)})
    return u


@pytest.fixture(autouse=True)
def _c(db):
    cache.clear()


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(ll, "market_live_now", lambda now=None: True)


def _req(user=None):
    r = RequestFactory().get("/x/")
    from django.contrib.auth.models import AnonymousUser

    r.user = user or AnonymousUser()
    return r


# ── who is locked, and when ──────────────────────────────────────────────────

def test_market_hours_window():
    mon = datetime.datetime(2026, 10, 5, 10, 0, tzinfo=IST)
    assert ll.market_live_now(mon) and not ll.market_live_now(mon.replace(hour=16))
    assert not ll.market_live_now(mon.replace(hour=9, minute=0)) and not ll.market_live_now(datetime.datetime(2026, 10, 3, 11, 0, tzinfo=IST))  # Saturday


def test_anonymous_free_and_expired_are_locked_paid_and_admin_are_not(live):
    from accounts.models import Subscription

    assert ll.viewer_locked(_req())                                   # anonymous
    assert ll.viewer_locked(_req(_user("free")))                      # no subscription
    expired = _user("exp", plan=True)
    Subscription.objects.filter(user=expired).update(active_until=timezone.now() - datetime.timedelta(days=1))
    cache.clear()
    assert ll.viewer_locked(_req(expired))                            # lapsed (cache refreshed by the save signal)
    assert not ll.viewer_locked(_req(_user("paid", plan=True)))
    assert not ll.viewer_locked(_req(_user("adm", staff=True)))


def test_outside_market_hours_history_is_open_but_unresolved_signals_stay_locked(monkeypatch):
    from accounts.models import TradeSignal

    monkeypatch.setattr(ll, "market_live_now", lambda now=None: False)
    assert not ll.viewer_locked(_req())                                 # nothing open: pure history
    TradeSignal.objects.create(
        index="NIFTY", direction="PE", confidence="HIGH", strategy_source="NIGHTPLAN", outcome="PENDING", spot=1, atm=1, strike=22400,
        entry_lo=100, entry_hi=105, target1=120, target2=140, stop_loss=80, valid_until=timezone.now())
    cache.clear()
    assert ll.viewer_locked(_req())                                     # the overnight plan is still open
    assert not ll.viewer_locked(_req(_user("paid_night", plan=True)))   # paying members still see it
    assert ll.open_signals_exist("NIFTY") and not ll.open_signals_exist("SENSEX")


# ── maskers ──────────────────────────────────────────────────────────────────

def _state():
    return {
        "has_signal": True, "direction": "PE", "trade_side": "PE", "strike": 22400, "entry_lo": 100.5, "entry_hi": 106.7,
        "stop_loss": 77.7, "target1": 139.9, "target2": 170.9, "premium": 103.6, "ai_coach": "buy it", "rr": 1.4,
        "conditions": [{"label": "x"}], "conditions_met": 1, "setup_gate": True, "latest_signal": {"id": 1},
        "latest_by_strategy": {"TREND": {"id": 1}}, "spot": 22421.9, "vix": 14.4, "pcr": 0.69, "bull_score": 6, "bear_score": 6,
        "signal_cards": [
            {"status": "ACTIVE", "strategy_source": "SCALP", "strategy_label": "Quick Scalp", "side": "PE", "strike": 22350,
             "entry_lo": 134, "t1": 144.9, "sl": 127.3, "win_rate": 22, "win_rate_count": 9, "lot": 65},
            {"status": "WAIT", "strategy_source": "HARMONICS", "wait_reason": "none"}],
        "recent_signals": [{"outcome": "PENDING", "strike": 22400, "entry_lo": 100.5}, {"outcome": "LOSS", "strike": 22350, "entry_lo": 134.0}],
        "signal_stats": {"win_rate": 60},
    }


def test_state_mask_removes_every_level_but_keeps_market_data_and_history():
    out = ll._lock_state(_state())
    live_only = {k: v for k, v in out.items() if k != "recent_signals"}          # history rows may keep their levels
    blob = json.dumps(live_only)
    for secret in ("22400", "100.5", "106.7", "77.7", "139.9", "170.9", "103.6", "buy it", "144.9", "127.3", "22350", '"side"'):
        assert secret not in blob, secret
    assert out["has_signal"] is False and out["direction"] == "WAIT" and out["locked"] is True
    assert out["spot"] == 22421.9 and out["pcr"] == 0.69 and out["signal_stats"] == {"win_rate": 60}
    active = out["signal_cards"][0]
    assert active["status"] == "WAIT" and active["locked"] and active["win_rate"] == 22 and "side" not in active and "strike" not in active
    assert out["signal_cards"][1]["strategy_source"] == "HARMONICS"
    assert [r["outcome"] for r in out["recent_signals"]] == ["LOSS"]            # open signal withheld, history kept


def test_other_maskers():
    assert ll._lock_live_setup({"direction": "CE", "entry_lo": 1, "entry_hi": 2, "sl": 3, "t1": 4, "t2": 5, "spot": 9}) == {
        "direction": "WAIT", "entry_lo": None, "entry_hi": None, "sl": None, "t1": None, "t2": None, "spot": 9, "locked": True}
    n = ll._lock_night_plan({"status": "ok", "plan": {"trade": {"side": "PE"}, "trade_permission": "BUY_PE", "spot": 5, "signal_details": {"a": 1}}})
    assert n["plan"]["trade"] is None and n["plan"]["trade_permission"] == "LOCKED" and n["plan"]["spot"] == 5
    s = ll._lock_sniper({"signal": "CE", "trade_plan": {"entry": 1}, "levels": {"a": 1}, "trigger_reason": "x"})
    assert s["signal"] is None and s["trade_plan"] is None and s["levels"] == {"a": 1}
    p = ll._lock_news_predict({"option": "BUY_PE", "option_label": "Buy Puts", "setup": "buy 22400 PE", "direction": "DOWN"})
    assert p["option"] == "LOCKED" and p["setup"] == "" and p["direction"] == "DOWN"


# ── decorator behaviour ──────────────────────────────────────────────────────

def test_decorator_masks_for_locked_viewers_only_and_fails_closed(live):
    @ll.locked_json("live_setup")
    def view(request):
        return JsonResponse({"direction": "CE", "entry_lo": 1, "spot": 5})

    assert json.loads(view(_req()).content)["direction"] == "WAIT"
    assert json.loads(view(_req(_user("payer", plan=True))).content)["direction"] == "CE"

    @ll.locked_json("state")
    def broken(request):
        from django.http import HttpResponse
        return HttpResponse(b"not json", content_type="application/json")

    out = json.loads(broken(_req()).content)
    assert out["locked"] is True and out["has_signal"] is False                  # fail CLOSED
    assert broken(_req(_user("payer2", plan=True))).content == b"not json"       # paid viewers untouched


# ── page context ─────────────────────────────────────────────────────────────

def test_page_context_loses_the_hero_trade_and_live_cards():
    ctx = {"decision": {"short_term_trade": {"strike": 22400}, "action_code": "BUY_PE", "conf_pct": 60},
           "buyer_setup": {"identity": {"strike": 22400}}, "next_week_trade": {"x": 1}, "other_active_signals": [{"a": 1}],
           "expert_plan": {"lot_risk": 5}, "top_buys": [{"s": 1}], "signal_cards": _state()["signal_cards"],
           "recent_signals": _state()["recent_signals"], "wr_news_predict": {"option": "BUY_PE", "setup": "x"}, "index": "NIFTY"}
    out = ll.lock_page_context(ctx)
    assert out["buyer_setup"] is None and out["decision"]["short_term_trade"] is None and out["decision"]["action_code"] == "WAIT"
    assert out["top_buys"] == [] and out["other_active_signals"] == [] and out["live_locked"] is True
    assert "22400" not in json.dumps(out)
    assert ctx["buyer_setup"] is not None                                          # the input was not mutated


# ── real endpoints ───────────────────────────────────────────────────────────

def test_real_war_room_page_shows_the_lock_banner_to_visitors_not_to_paid(client, live):
    assert b"Live signals are for Pro members" in client.get("/marketdata/war-room/?index=NIFTY").content
    client.force_login(_user("pg_free"))
    assert b"live-lock-banner" in client.get("/marketdata/war-room/?index=NIFTY").content
    client.force_login(_user("pg_paid", plan=True))
    assert b"live-lock-banner" not in client.get("/marketdata/war-room/?index=NIFTY").content


def test_real_json_endpoints_are_masked_for_anonymous_visitors(client, live):
    d = client.get("/marketdata/api/night-plan/?index=NIFTY").json()
    assert d.get("locked") is True and d["plan"]["trade"] is None
    d = client.get("/marketdata/api/live-setup/?index=NIFTY").json()
    assert d["direction"] == "WAIT" and d["entry_lo"] is None
    d = client.get("/sniper/intraday/api/?index=NIFTY").json()
    assert d["signal"] is None and d["trade_plan"] is None
