"""manage.py vix_feed_check: read-only, never prints secrets, never claims a
live feed without a current Upstox VIX. All provider calls mocked."""
from types import SimpleNamespace

import pytest
from django.core.management import call_command

from optionchain import vix as V

TOKEN = "eyJsecret-token-value-1234567890"
T0 = 1_791_867_600.0


@pytest.fixture
def env(monkeypatch):
    from django.core.cache import cache

    from optionchain import services as S
    from optionchain import upstox as U

    cache.delete("vix_fallback:nse")
    monkeypatch.setattr(V, "_clock", lambda: T0)
    monkeypatch.setattr(U, "get_access_token", lambda: TOKEN)
    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: None)
    monkeypatch.setattr(S.requests, "get", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("NSE down")))
    st = {"quotes": None, "raw": {"status": "error", "errors": [{"errorCode": "UDAPI100050", "message": f"Invalid token Bearer {TOKEN}"}]}, "code": 401}

    class _S:
        def get(self, url, params=None, headers=None, timeout=None):
            return SimpleNamespace(status_code=st["code"], json=lambda: st["raw"])

    monkeypatch.setattr(U, "fetch_market_quotes", lambda idx: st["quotes"])
    monkeypatch.setattr(U, "_session", lambda: _S())
    monkeypatch.setattr(U, "_headers", lambda: {"Authorization": f"Bearer {TOKEN}"})
    yield st
    cache.delete("vix_fallback:nse")


def _run(capsys):
    with pytest.raises(SystemExit) as e:
        call_command("vix_feed_check")
    return e.value.code, capsys.readouterr().out


def test_verified_only_with_a_current_upstox_vix(env, capsys):
    env["quotes"] = {"spot": 22550.0, "vix": 14.04, "vix_observed_at": T0 - 3}
    call_command("vix_feed_check")
    out = capsys.readouterr().out
    assert "Upstox VIX: 14.04" in out and "status available" in out and "RESULT: VERIFIED" in out
    assert TOKEN not in out


def test_stale_upstox_vix_is_not_verified(env, capsys):
    env["quotes"] = {"spot": 22550.0, "vix": 14.04, "vix_observed_at": T0 - 3600}
    code, out = _run(capsys)
    assert code == 1 and "status stale" in out and "NOT VERIFIED" in out


def test_provider_error_prints_only_non_secret_details(env, capsys):
    env["quotes"] = None
    code, out = _run(capsys)
    assert code == 1 and "HTTP 401" in out and "UDAPI100050" in out
    assert TOKEN not in out and "[redacted]" in out


def test_no_token_stops_without_login(env, capsys, monkeypatch):
    from optionchain import upstox as U

    monkeypatch.setattr(U, "get_access_token", lambda: None)
    called = []
    monkeypatch.setattr(U, "fetch_market_quotes", lambda idx: called.append(idx))
    code, out = _run(capsys)
    assert code == 2 and "NOT PRESENT" in out and called == []
