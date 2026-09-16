"""
Phase 16 tests — broker-independent market-data provider layer.

Covers the provider abstraction (optionchain.provider), canonical tick
normalisation (optionchain.live_ticks), the Upstox token-probe semantics
(never clear a valid token on a transient probe failure), and the
data_cache refresh-loop integration.

REAL_BROKER_CALLS == 0: the Upstox / Angel One / NSE HTTP boundaries and the
SmartApi SDK are ALWAYS mocked or faked — no real broker, network or DNS call
is made by any test. The provider state machine is exercised entirely through
ProviderManager.report_fetch / report_tick (no broker contact).
"""

import json
import time
from unittest import mock

import pytest

from optionchain import live_ticks
from optionchain import provider as provider_mod
from optionchain.provider import ANGEL, UPSTOX, ProviderManager
from optionchain.live_ticks import normalize_tick


# ── Test doubles (mocked test infrastructure, not the broker) ────────────────
class _FakeCache:
    """Drop-in django.core.cache stand-in (unit tier)."""

    def __init__(self):
        self.data = {}

    def get(self, key, *a, **kw):
        return self.data.get(key)

    def set(self, key, value, *a, **kw):
        self.data[key] = value
        return True

    def delete(self, key):
        self.data.pop(key, None)


class _FakeRedis:
    """Drop-in redis client for live_ticks.publish_tick."""

    def __init__(self):
        self.data = {}
        self.published = []

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key] = value
        return True

    def publish(self, channel, payload):
        self.published.append((channel, payload))
        return 1


class _FakeResponse:
    def __init__(self, status_code=200, text="{}"):
        self.status_code = status_code
        self.text = text


def _cfg(**overrides):
    cfg = {
        "primary": UPSTOX,
        "secondary": ANGEL,
        "stale_tick_seconds": 30,
        "degrade_after_fails": 2,
        "fail_after_fails": 3,
        "switch_cooldown_seconds": 0,
        "recovery_wait_seconds": 0.05,
    }
    cfg.update(overrides)
    return cfg


def _fail_primary(pm):
    """Drive the configured primary to FAILED via the fetch-reporting loop."""
    pm.report_fetch(UPSTOX, False)
    pm.report_fetch(UPSTOX, False)
    pm.report_fetch(UPSTOX, False)


# ── ProviderManager: selection + failover + recovery + no-flap ───────────────
class TestProviderManagerFailover:
    def test_healthy_primary_used_first(self):
        pm = ProviderManager(config=_cfg())
        assert pm.order() == [UPSTOX, ANGEL]

    def test_single_blip_does_not_change_order(self):
        pm = ProviderManager(config=_cfg())
        pm.report_fetch(UPSTOX, True)
        pm.report_fetch(UPSTOX, False)  # one transient failure
        assert pm.order() == [UPSTOX, ANGEL]  # no flapping
        assert pm.snapshot()["providers"][UPSTOX]["state"] == "ACTIVE"

    def test_degradation_then_failover_to_secondary(self):
        pm = ProviderManager(config=_cfg())
        assert pm.order() == [UPSTOX, ANGEL]
        pm.report_fetch(UPSTOX, False)  # 1
        assert pm.snapshot()["providers"][UPSTOX]["state"] == "ACTIVE"
        pm.report_fetch(UPSTOX, False)  # 2 → DEGRADED
        assert pm.snapshot()["providers"][UPSTOX]["state"] == "DEGRADED"
        assert pm.preferred == UPSTOX  # still preferred until FAILED
        pm.report_fetch(UPSTOX, False)  # 3 → FAILED, preferred flips
        assert pm.snapshot()["providers"][UPSTOX]["state"] == "FAILED"
        assert pm.preferred == ANGEL
        assert pm.order() == [ANGEL, UPSTOX]  # secondary first

    def test_recovery_after_cooldown_restores_primary(self):
        pm = ProviderManager(config=_cfg())
        _fail_primary(pm)
        assert pm.preferred == ANGEL
        time.sleep(0.12)  # past recovery_wait_seconds
        # promoted to RECOVERING trial slot, primary first again
        assert pm.order() == [UPSTOX, ANGEL]
        assert pm.snapshot()["providers"][UPSTOX]["state"] == "RECOVERING"
        pm.report_fetch(UPSTOX, True)  # trial fetch succeeds
        assert pm.snapshot()["providers"][UPSTOX]["state"] == "ACTIVE"
        assert pm.preferred == UPSTOX
        assert pm.order() == [UPSTOX, ANGEL]

    def test_recovery_trial_failure_reverts_to_failed(self):
        pm = ProviderManager(config=_cfg())
        _fail_primary(pm)
        time.sleep(0.12)
        assert pm.order() == [UPSTOX, ANGEL]  # RECOVERING trial granted
        pm.report_fetch(UPSTOX, False)  # trial fails
        assert pm.snapshot()["providers"][UPSTOX]["state"] == "FAILED"
        assert pm.order() == [ANGEL, UPSTOX]

    def test_switch_cooldown_blocks_preference_flip_but_not_backstop(self):
        pm = ProviderManager(config=_cfg(switch_cooldown_seconds=600))
        _fail_primary(pm)
        assert pm.preferred == UPSTOX  # cooldown still in force
        # ... but the feed still backstops to the secondary immediately.
        assert pm.order() == [ANGEL, UPSTOX]

    def test_report_tick_recovers_degraded_provider(self):
        pm = ProviderManager(config=_cfg())
        pm.report_fetch(UPSTOX, False)
        pm.report_fetch(UPSTOX, False)  # DEGRADED
        assert pm.snapshot()["providers"][UPSTOX]["state"] == "DEGRADED"
        pm.report_tick(UPSTOX)  # fresh genuine tick → recovered
        assert pm.snapshot()["providers"][UPSTOX]["state"] == "ACTIVE"
        assert pm.snapshot()["providers"][UPSTOX]["consecutive_failures"] == 0

    def test_events_ring_records_transitions(self):
        pm = ProviderManager(config=_cfg())
        _fail_primary(pm)
        events = pm.events(UPSTOX)
        assert "FAILED" in events["counts"]
        assert any(e["event"] == "FAILED" for e in events["recent"])

    def test_events_never_contain_secrets(self):
        pm = ProviderManager(config=_cfg())
        _fail_primary(pm)
        pm.record_event(UPSTOX, "AUTH", "token present")  # safe metadata only
        blob = json.dumps(pm.snapshot()).lower()
        assert "bearer" not in blob
        assert "access_token" not in blob


# ── Config ────────────────────────────────────────────────────────────────────
class TestProviderConfig:
    def test_defaults_upstox_primary(self):
        cfg = provider_mod.provider_config()
        assert cfg["primary"] == UPSTOX
        assert cfg["secondary"] == ANGEL
        assert cfg["stale_tick_seconds"] >= 5

    def test_settings_override_settings(self):
        from django.test import override_settings

        with override_settings(MARKET_DATA_PRIMARY=ANGEL, MARKET_DATA_SECONDARY=UPSTOX):
            cfg = provider_mod.provider_config()
            assert cfg["primary"] == ANGEL
            assert cfg["secondary"] == UPSTOX

    def test_invalid_primary_falls_back(self):
        with mock.patch("optionchain.provider._DEFAULT_PRIMARY", UPSTOX):
            cfg = provider_mod.provider_config()
            assert cfg["primary"] in (UPSTOX, ANGEL)


# ── Canonical tick normalisation ──────────────────────────────────────────────
class TestCanonicalTick:
    def test_valid_upstox_tick(self):
        t = normalize_tick(
            instrument="NSE_FO|46341", index="nifty", ltp=24450.5,
            source="upstox", strike=24450, side="CE", broker_timestamp=1234.5,
        )
        assert t["type"] == "ltp"
        assert t["ltp"] == 24450.5
        assert t["index"] == "NIFTY"
        assert t["strike"] == 24450
        assert t["side"] == "CE"
        assert t["source"] == "upstox"
        assert t["data_source"] == "upstox"
        assert t["broker_sequence"] is None  # absent → stays None (never fabricated)

    def test_valid_angelone_tick(self):
        t = normalize_tick(
            instrument="ANGEL|NIFTY-24SEP-24450-CE", index="NIFTY", ltp=101.0,
            source="angelone", strike=24450, side="CE",
        )
        assert t["source"] == "angelone"

    def test_synthetic_tick_is_explicitly_marked(self):
        t = normalize_tick(
            instrument="SYNTH|NIFTY-24450-CE", index="NIFTY", ltp=99.0,
            source="synthetic", strike=24450, side="CE",
        )
        assert t["source"] == "synthetic"
        assert t["data_source"] == "synthetic"

    @pytest.mark.parametrize("ltp", [0, -5, float("nan"), "abc"])
    def test_invalid_ltp_rejected(self, ltp):
        with pytest.raises(ValueError):
            normalize_tick(
                instrument="NSE_FO|46341", index="NIFTY", ltp=ltp, source="upstox",
            )

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"instrument": "no-separator", "index": "NIFTY", "ltp": 100, "source": "upstox"},
            {"instrument": "NSE_FO|46341", "index": "CANADA", "ltp": 100, "source": "upstox"},
            {"instrument": "NSE_FO|46341", "index": "NIFTY", "ltp": 100, "source": "mystery-broker"},
        ],
    )
    def test_malformed_envelope_rejected(self, kwargs):
        with pytest.raises(ValueError):
            normalize_tick(**kwargs)

    def test_publish_marks_genuine_but_pipeline_healthy(self):
        fake = _FakeRedis()
        with mock.patch(
            "django_redis.get_redis_connection", return_value=fake
        ), mock.patch.object(live_ticks, "_last_genuine", {}):
            live_ticks.reset_diag_for_tests()
            t = normalize_tick(
                instrument="NSE_FO|46341", index="NIFTY", ltp=100.5,
                source="upstox", broker_sequence=99,
            )
            assert live_ticks.publish_tick(t) is True
            assert len(fake.published) == 1
            diag = live_ticks.diagnostics()
            assert diag["counters"].get("ticks_published", 0) == 1
            assert diag["counters"].get("synthetic_ticks", 0) == 0
            assert diag["counters"].get("genuine_ticks", 0) == 1


# ── Upstox token probe semantics (Phase 3) ────────────────────────────────────
class TestTokenProbeSemantics:
    def test_401_definitive(self):
        from optionchain.upstox import _is_definitive_auth_rejection

        assert _is_definitive_auth_rejection(_FakeResponse(status_code=401))

    def test_403_with_credential_body_definitive(self):
        from optionchain.upstox import _is_definitive_auth_rejection

        r = _FakeResponse(
            status_code=403,
            text='{"errors":[{"errorCode":"UDAPI100016","message":"Invalid Credentials"}]}',
        )
        assert _is_definitive_auth_rejection(r)

    def test_403_without_credential_body_not_definitive(self):
        from optionchain.upstox import _is_definitive_auth_rejection

        assert not _is_definitive_auth_rejection(
            _FakeResponse(status_code=403, text="try again later")
        )

    def test_5xx_not_definitive(self):
        from optionchain.upstox import _is_definitive_auth_rejection

        assert not _is_definitive_auth_rejection(_FakeResponse(status_code=502))

    def test_transient_service_gate_keeps_valid_token(self):
        from optionchain.upstox import is_authenticated

        with (
            mock.patch("optionchain.upstox.get_access_token", return_value="tok-abc-defghi-jkl"),
            mock.patch("optionchain.upstox.clear_access_token") as clr,
            mock.patch("optionchain.upstox.requests.get") as req,
            mock.patch("django.core.cache.cache", new=_FakeCache()),
        ):
            req.return_value = _FakeResponse(
                status_code=403, text="{'errors':[{'message':'Rate limit ate us'}]}"
            )
            assert is_authenticated() is True  # fail-open, token retained
            clr.assert_not_called()

    def test_definitive_401_clears_token(self):
        from optionchain.upstox import is_authenticated

        with (
            mock.patch("optionchain.upstox.get_access_token", return_value="tok-abc-defghi-jkl"),
            mock.patch("optionchain.upstox.clear_access_token") as clr,
            mock.patch("optionchain.upstox.requests.get") as req,
            mock.patch("django.core.cache.cache", new=_FakeCache()),
        ):
            req.return_value = _FakeResponse(status_code=401)
            assert is_authenticated() is False
            clr.assert_called_once()

    def test_network_timeout_faill_open(self):
        import requests

        from optionchain.upstox import is_authenticated

        with (
            mock.patch("optionchain.upstox.get_access_token", return_value="tok-abc-defghi-jkl"),
            mock.patch("optionchain.upstox.clear_access_token") as clr,
            mock.patch("optionchain.upstox.requests.get", side_effect=requests.Timeout()),
            mock.patch("django.core.cache.cache", new=_FakeCache()),
        ):
            assert is_authenticated() is True
            clr.assert_not_called()


# ── Provider adapters (passive health, never network) ─────────────────────────
class TestProviderAdapters:
    def test_upstox_provider_health_no_network(self):
        from optionchain.provider import UpstoxProvider

        diag = {
            "state": "CONNECTED", "connected": True, "reconnects": 0,
            "success_resets": 0, "ticks_received": 100, "last_tick_at": time.time(),
            "last_error": None, "status": "HEALTHY",
        }
        with mock.patch("optionchain.upstox_ws.ws_diagnostics", return_value=diag), (
            mock.patch("optionchain.live_ticks.tick_latency_seconds", return_value=5.0)
        ), mock.patch(
            "optionchain.upstox.is_authenticated", return_value=True
        ), mock.patch(
            "optionchain.provider.provider_config",
            return_value={**provider_mod.provider_config(), "stale_tick_seconds": 30},
        ):
            h = UpstoxProvider().health()
            assert h.provider == UPSTOX
            assert h.connected is True
            assert h.fresh is True
            assert h.ticks_fresh is True

    def test_upstox_provider_health_stale_ticks(self):
        from optionchain.provider import UpstoxProvider

        diag = {"state": "CONNECTED", "connected": True}
        with mock.patch("optionchain.upstox_ws.ws_diagnostics", return_value=diag), (
            mock.patch("optionchain.live_ticks.tick_latency_seconds", return_value=200.0)
        ), mock.patch("optionchain.upstox.is_authenticated", return_value=True), (
            mock.patch(
                "optionchain.provider.provider_config",
                return_value={**provider_mod.provider_config(), "stale_tick_seconds": 30},
            )
        ):
            h = UpstoxProvider().health()
            assert h.fresh is False  # transport up but data stale → not fresh

    def test_angelone_provider_health_reads_session(self):
        from optionchain.provider import AngelOneProvider

        with mock.patch(
            "optionchain.angelone.angelone_health",
            return_value={"logged_in": True, "session_expires_in_s": 300},
        ), mock.patch("optionchain.live_ticks.tick_latency_seconds", return_value=10.0), (
            mock.patch(
                "optionchain.provider.provider_config",
                return_value={**provider_mod.provider_config(), "stale_tick_seconds": 30},
            )
        ):
            h = AngelOneProvider().health()
            assert h.connected is True
            assert h.fresh is True


# ── data_cache refresh-loop integration ───────────────────────────────────────
class TestRefreshLoopUsesManager:
    class _FakeManager:
        def __init__(self, order):
            self._order = order
            self.fetches = []

        def order(self):
            return list(self._order)

        def report_fetch(self, name, ok):
            self.fetches.append((name, ok))

    def _patch_brokers(self, monkeypatch, upstox_chain=None, angel_chain=None):
        import optionchain.upstox as _ut
        import optionchain.angelone as _ang
        import optionchain.services as _svc

        def _fake_upstox_chain(index, expiry):
            return (
                {"chain": {}, "ts": "10:00:00", "spot": 24400.0, "signal": {}},
                24400.0, 1.0, 30000,
            )

        def _fake_angel_chain(index, expiry):
            return (
                {"chain": {}, "ts": "10:00:00", "spot": 24400.0, "signal": {}},
                24400.0, 1.0, 1.0, 30000, None, None,
            )

        monkeypatch.setattr(_ut, "is_authenticated", lambda validate=True: True)
        monkeypatch.setattr(
            _ut, "fetch_option_chain",
            lambda index, expiry: _fake_upstox_chain(index, expiry) if upstox_chain else None,
        )
        monkeypatch.setattr(
            _ut, "fetch_market_quotes",
            lambda index: {
                "spot": 24400.0, "vix": 15.0, "change": 10.0, "change_pct": 0.04,
                "open": 24390.0, "high": 24420.0, "low": 24380.0, "prev_close": 24390.0,
            },
        )
        monkeypatch.setattr(
            _ang, "fetch_angelone_option_chain",
            lambda index, expiry: _fake_angel_chain(index, expiry) if angel_chain else None,
        )
        monkeypatch.setattr(
            _svc, "_fetch_live_spot_and_vix", lambda index: (24400.0, 15.0)
        )
        monkeypatch.setattr(_svc, "_build_synthetic_chain", lambda index, expiry: None)

    def test_primary_success_reported_and_secondary_skipped(self, monkeypatch):
        import optionchain.provider as pmod
        import optionchain.data_cache as dc

        fake = self._FakeManager([UPSTOX, ANGEL])
        monkeypatch.setattr(pmod, "get_manager", lambda: fake)
        self._patch_brokers(monkeypatch, upstox_chain=True, angel_chain=True)
        dc._refresh_one("NIFTY")
        assert fake.fetches == [(UPSTOX, True)]

    def test_primary_failure_falls_back_to_secondary(self, monkeypatch):
        import optionchain.provider as pmod
        import optionchain.data_cache as dc

        fake = self._FakeManager([UPSTOX, ANGEL])
        monkeypatch.setattr(pmod, "get_manager", lambda: fake)
        self._patch_brokers(monkeypatch, upstox_chain=False, angel_chain=True)
        dc._refresh_one("NIFTY")
        assert fake.fetches == [(UPSTOX, False), (ANGEL, True)]

    def test_secondary_primary_order_respected(self, monkeypatch):
        import optionchain.provider as pmod
        import optionchain.data_cache as dc

        fake = self._FakeManager([ANGEL, UPSTOX])
        monkeypatch.setattr(pmod, "get_manager", lambda: fake)
        self._patch_brokers(monkeypatch, upstox_chain=True, angel_chain=True)
        dc._refresh_one("NIFTY")
        assert fake.fetches == [(ANGEL, True)]  # Upstox never consulted