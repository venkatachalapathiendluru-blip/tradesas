import json
import queue

import pytest

from optionchain import live_ticks, upstox_ws


def test_normalize_tick_preserves_provenance_and_unavailable_broker_time():
    tick = live_ticks.normalize_tick(
        instrument="NSE_FO|123",
        index="nifty",
        ltp=32.5,
        source="upstox",
    )

    assert tick["index"] == "NIFTY"
    assert tick["ltp"] == 32.5
    assert tick["source"] == "upstox"
    assert tick["data_source"] == "upstox"
    assert tick["broker_timestamp"] is None
    assert tick["sequence"] > 0


def test_synthetic_tick_remains_explicitly_synthetic():
    tick = live_ticks.normalize_tick(
        instrument="NSE_FO|123", index="NIFTY", ltp=32.5, source="synthetic"
    )
    assert tick["source"] == "synthetic"


@pytest.mark.parametrize("ltp", [0, -1, float("nan"), float("inf")])
def test_invalid_ltp_is_rejected(ltp):
    with pytest.raises(ValueError):
        live_ticks.normalize_tick(
            instrument="NSE_FO|123", index="NIFTY", ltp=ltp, source="upstox"
        )


def test_publish_updates_latest_state_and_channel(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.values = {}
            self.messages = []

        def get(self, key):
            return self.values.get(key, (None,))[0]

        def set(self, key, value, ex=None):
            self.values[key] = (value, ex)

        def publish(self, channel, value):
            self.messages.append((channel, value))

    fake = FakeRedis()
    monkeypatch.setattr("django_redis.get_redis_connection", lambda _: fake)
    tick = live_ticks.normalize_tick(
        instrument="NSE_FO|123", index="NIFTY", ltp=32.5, source="upstox"
    )
    live_ticks.publish_tick(tick)

    raw, ttl = fake.values["liveprice:NSE_FO|123"]
    assert ttl == live_ticks.STATE_TTL_SECONDS
    assert json.loads(raw)["source"] == "upstox"
    assert fake.messages[0][0] == "live-ticks:NIFTY"


def test_older_tick_cannot_overwrite_newer_tick(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.values = {}
        def get(self, key):
            return self.values.get(key)
        def set(self, key, value, ex=None):
            self.values[key] = value
        def publish(self, *_):
            pass

    fake = FakeRedis()
    monkeypatch.setattr("django_redis.get_redis_connection", lambda _: fake)
    newer = live_ticks.normalize_tick(
        instrument="NSE_FO|123", index="NIFTY", ltp=33, source="upstox", broker_timestamp=200
    )
    older = live_ticks.normalize_tick(
        instrument="NSE_FO|123", index="NIFTY", ltp=32, source="upstox", broker_timestamp=100
    )
    assert live_ticks.publish_tick(newer) is True
    assert live_ticks.publish_tick(older) is False
    assert json.loads(fake.values["liveprice:NSE_FO|123"])["ltp"] == 33


def test_channels_tick_payload_uses_string_strike_keys(monkeypatch):
    outbound = queue.Queue()
    monkeypatch.setattr(upstox_ws, "_pub_queue", outbound)
    monkeypatch.setattr(upstox_ws, "_push_buf", {})
    monkeypatch.setattr(upstox_ws, "_push_last", {})
    monkeypatch.setattr(upstox_ws, "_ensure_publisher_thread", lambda: None)

    upstox_ws._publish_tick("NIFTY", strike=23650, side="pe", ltp=32.5)
    _, payload = outbound.get_nowait()

    assert list(payload["ltps"]) == ["23650"]
