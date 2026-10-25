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


V6 = (10, 1, 6, "", ("2406:da1a::1", 443))   # AF_INET6 == 10 on Linux
V4 = (2, 1, 6, "", ("10.0.0.5", 443))        # AF_INET == 2


def _ws_lookup(monkeypatch, addrinfo, reachable):
    """Run websocket-client's lookup inside the context with a fake resolver
    and a fake TCP probe that only connects for `reachable` families."""
    from websocket import _http as ws_http

    monkeypatch.setattr(ws_http, "_get_addrinfo_list", lambda h, p, s, x: (list(addrinfo), False, None))

    class FakeSock:
        def __init__(self, fam, *_):
            self.fam = fam

        def settimeout(self, _):
            pass

        def connect(self, _):
            if self.fam not in reachable:
                raise OSError(110, "timed out")

        def close(self):
            pass

    monkeypatch.setattr(upstox_ws.socket, "socket", FakeSock)
    upstox_ws._family_cache.clear()
    with upstox_ws._prefer_reachable_family():
        return ws_http._get_addrinfo_list("wsfeeder-api.upstox.com", 443, True, None)[0]


def test_feed_uses_ipv4_when_ipv6_is_blackholed(monkeypatch):
    """Earlier failure: AAAA first, IPv6 route dead → every reconnect hung."""
    assert _ws_lookup(monkeypatch, [V6, V4], reachable={2})[0] == V4


def test_feed_uses_ipv6_when_ipv4_is_blackholed(monkeypatch):
    """19 Oct 2026: IPv4 to Upstox timed out; the old IPv4-only patch broke the feed."""
    assert _ws_lookup(monkeypatch, [V4, V6], reachable={10})[0] == V6


def test_feed_keeps_resolver_order_when_nothing_probes(monkeypatch):
    assert _ws_lookup(monkeypatch, [V6, V4], reachable=set()) == [V6, V4]


def test_feed_context_never_touches_process_resolver(monkeypatch):
    """The old patch replaced socket.getaddrinfo for the whole Daphne process,
    so a dead IPv4 route hung every Upstox REST call (pages took 30-60 s)."""
    import socket as socket_mod
    from websocket import _http as ws_http

    before, ws_before = socket_mod.getaddrinfo, ws_http._get_addrinfo_list
    with upstox_ws._prefer_reachable_family():
        assert socket_mod.getaddrinfo is before
    assert ws_http._get_addrinfo_list is ws_before
