import datetime
import json

from autotrade.services import quote_gate


class FakeRedis:
    def __init__(self, payload=None):
        self.payload = payload

    def get(self, _key):
        return json.dumps(self.payload).encode() if self.payload is not None else None


def _quote(**overrides):
    value = {
        "type": "ltp",
        "instrument": "NSE_FO|123",
        "index": "NIFTY",
        "ltp": 102.0,
        "broker_timestamp": None,
        "received_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "source": "upstox",
        "data_source": "upstox",
    }
    value.update(overrides)
    return value


def test_genuine_quote_is_allowed(monkeypatch):
    monkeypatch.setattr("django_redis.get_redis_connection", lambda _: FakeRedis(_quote()))
    decision = quote_gate.get_live_quote("NSE_FO|123", "NIFTY")
    assert decision.allowed is True
    assert decision.ltp == 102.0


def test_synthetic_missing_and_unknown_provenance_are_blocked(monkeypatch):
    for source in ("synthetic", "", "unknown"):
        monkeypatch.setattr(
            "django_redis.get_redis_connection",
            lambda _, source=source: FakeRedis(_quote(source=source, data_source=source)),
        )
        assert quote_gate.get_live_quote("NSE_FO|123", "NIFTY").allowed is False


def test_stale_quote_is_blocked(monkeypatch):
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=181)).isoformat()
    monkeypatch.setattr("django_redis.get_redis_connection", lambda _: FakeRedis(_quote(received_at=old)))
    decision = quote_gate.get_live_quote("NSE_FO|123", "NIFTY")
    assert decision.allowed is False
    assert "stale" in decision.reason


def test_idempotency_claim_is_atomic(monkeypatch):
    claimed = set()

    class Cache:
        def add(self, key, value, timeout):
            if key in claimed:
                return False
            claimed.add(key)
            return True

    monkeypatch.setattr("django.core.cache.cache", Cache())
    assert quote_gate.claim_idempotency("user-1", "req-1") is True
    assert quote_gate.claim_idempotency("user-1", "req-1") is False
