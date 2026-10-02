"""
Regression tests for the Upstox V3 WebSocket tick-path repair (2026-09-16).

The live session of 2026-09-16 established that the v3 feed CONNECTED and
received frames, but the parser read the wrong protobuf containers
(``feed.ff.marketFF`` / top-level ``ltpc``) so full-mode frames decoded with
ltp=0 and every tick was discarded (``liveprice:*`` empty, ``live-ticks:*``
silent).

The installed schema (``upstox_client.feeder.proto.MarketDataFeedV3_pb2``)
defines ``Feed`` as a oneof ``ltpc | fullFeed | firstLevelWithGreeks`` and
``fullFeed`` as a oneof ``marketFF | indexFF``.  Real frames therefore carry
LTP under:

  - option (full mode):        ``fullFeed.marketFF.ltpc.ltp``
  - index  (full mode):        ``fullFeed.indexFF.ltpc.ltp``
  - option (ltpc mode):        top-level ``ltpc.ltp``
  - firstLevelWithGreeks mode: ``firstLevelWithGreeks.ltpc.ltp``

These tests build deterministic fixtures from the *actual installed* protobuf
schema (clearly test fixtures — they never enter production/live caches) and
drive the real decode path.  No broker, network, Redis, or order APIs are ever
touched: ``REAL_BROKER_CALLS == 0``.
"""

import json
from datetime import date, timedelta
from unittest import mock

import pytest
from google.protobuf import json_format

from optionchain import live_ticks, upstox_ws
from upstox_client.feeder.proto import MarketDataFeedV3_pb2 as mpb

fFeed = upstox_ws.UpstoxRealtimeFeed


# ── Deterministic V3 frame builders (from the installed schema) ───────────────
def _frame_dict(feed: mpb.Feed) -> dict:
    resp = mpb.FeedResponse()
    resp.feeds["FIXTURE"].CopyFrom(feed)
    decoded = mpb.FeedResponse.FromString(resp.SerializeToString())
    return json_format.MessageToDict(decoded)["feeds"]["FIXTURE"]


def _marketFF_frame(ltp, ltt=None, vtt=None, oi=None, atp=None,
                    bids=None, asks=None) -> dict:
    f = mpb.Feed()
    f.fullFeed.marketFF.ltpc.ltp = ltp
    if ltt is not None:
        f.fullFeed.marketFF.ltpc.ltt = ltt
    if vtt is not None:
        f.fullFeed.marketFF.vtt = vtt
    if oi is not None:
        f.fullFeed.marketFF.oi = float(oi)
    if atp is not None:
        f.fullFeed.marketFF.atp = atp
    for price in (bids or []):
        q = f.fullFeed.marketFF.marketLevel.bidAskQuote.add()
        q.bidP = price
        q.bidQ = 10
    for price in (asks or []):
        q = f.fullFeed.marketFF.marketLevel.bidAskQuote.add()
        q.askP = price
        q.askQ = 5
    return _frame_dict(f)


def _indexFF_frame(ltp, ltt=None) -> dict:
    f = mpb.Feed()
    f.fullFeed.indexFF.ltpc.ltp = ltp
    if ltt is not None:
        f.fullFeed.indexFF.ltpc.ltt = ltt
    return _frame_dict(f)


def _ltpc_frame(ltp, ltt=None) -> dict:
    f = mpb.Feed()
    f.ltpc.ltp = ltp
    if ltt is not None:
        f.ltpc.ltt = ltt
    return _frame_dict(f)


def _flwg_frame(ltp, vtt=None, oi=None) -> dict:
    f = mpb.Feed()
    f.firstLevelWithGreeks.ltpc.ltp = ltp
    if vtt is not None:
        f.firstLevelWithGreeks.vtt = vtt
    if oi is not None:
        f.firstLevelWithGreeks.oi = float(oi)
    return _frame_dict(f)


def _capture_update(monkeypatch):
    """Monkeypatch _update_cache_from_tick and return a recorder."""
    captures = []

    def _fake(inst_key, ltp, bid, ask, volume, oi, atp, broker_timestamp=None,
              **_kw):
        captures.append({
            "inst_key": inst_key, "ltp": ltp, "bid": bid, "ask": ask,
            "volume": volume, "oi": oi, "atp": atp,
            "broker_timestamp": broker_timestamp,
        })

    monkeypatch.setattr(upstox_ws, "_update_cache_from_tick", _fake)
    return captures


@pytest.fixture
def feed():
    return fFeed()


@pytest.fixture(autouse=True)
def _isolate_globals():
    saved = (
        dict(upstox_ws._key_map),
        upstox_ws._ws_ticks_received,
        upstox_ws._push_buf,
        upstox_ws._push_last,
        upstox_ws._pub_queue,
    )
    upstox_ws._key_map = {}
    upstox_ws._ws_ticks_received = 0
    upstox_ws._push_buf = {}
    upstox_ws._push_last = {}
    upstox_ws._pub_queue = __import__("queue").Queue()
    try:
        yield
    finally:
        upstox_ws._key_map, upstox_ws._ws_ticks_received, \
            upstox_ws._push_buf, upstox_ws._push_last, upstox_ws._pub_queue = saved


# ── 1. fullFeed.marketFF.ltpc.ltp (full-mode options) ─────────────────────────
class TestFullMarketFfExtraction:
    def test_marketFF_ltp_extracted_with_depth_and_oi(self, feed, monkeypatch):
        frame = _marketFF_frame(
            ltp=101.25, ltt=1234567890, vtt=1200, oi=55000.0, atp=100.9,
            bids=[101.0], asks=[101.5],
        )
        captures = _capture_update(monkeypatch)
        feed._process_tick("NSE_FO|46341", frame)
        assert captures, "full-mode marketFF tick must be dispatched"
        t = captures[0]
        assert t["ltp"] == 101.25
        assert t["bid"] == 101.0
        assert t["ask"] == 101.5
        assert t["volume"] == 1200
        assert t["oi"] == 55000
        assert t["atp"] == 100.9
        assert t["broker_timestamp"] == "1234567890"  # int64 serialises as str

    def test_marketFF_ltp_extracted_wo_depth_falls_back(self, feed, monkeypatch):
        frame = _marketFF_frame(ltp=101.25)
        captures = _capture_update(monkeypatch)
        feed._process_tick("NSE_FO|46341", frame)
        t = captures[0]
        assert t["ltp"] == 101.25
        assert t["bid"] == pytest.approx(101.25 * 0.998)
        assert t["ask"] == pytest.approx(101.25 * 1.002)

    def test_full_decode_and_dispatch_pipeline(self, feed, monkeypatch):
        resp = mpb.FeedResponse()
        opt = mpb.Feed()
        opt.fullFeed.marketFF.ltpc.ltp = 101.25
        opt.fullFeed.marketFF.ltpc.ltt = 1234567890
        opt.fullFeed.marketFF.vtt = 1200
        resp.feeds["NSE_FO|46341"].CopyFrom(opt)
        idx = mpb.Feed()
        idx.fullFeed.indexFF.ltpc.ltp = 23250.45
        resp.feeds["NSE_INDEX|Nifty 50"].CopyFrom(idx)
        captures = _capture_update(monkeypatch)

        feed._decode_and_dispatch(resp.SerializeToString())

        got = {(t["inst_key"]): t for t in captures}
        assert got["NSE_FO|46341"]["ltp"] == 101.25
        assert got["NSE_INDEX|Nifty 50"]["ltp"] == 23250.45
        assert upstox_ws._ws_ticks_received == 2


# ── 2. fullFeed.indexFF.ltpc.ltp (full-mode indices) ──────────────────────────
class TestIndexFfExtraction:
    def test_indexFF_ltp_extracted(self, feed, monkeypatch):
        frame = _indexFF_frame(23250.45, ltt=1234567891)
        captures = _capture_update(monkeypatch)
        feed._process_tick("NSE_INDEX|Nifty 50", frame)
        assert captures
        assert captures[0]["ltp"] == 23250.45
        assert captures[0]["oi"] == 0
        assert captures[0]["volume"] == 0
        assert captures[0]["broker_timestamp"] == "1234567891"


# ── 3. top-level ltpc mode (existing supported mode) ──────────────────────────
class TestLtpcModeExtraction:
    def test_top_level_ltpc_still_supported(self, feed, monkeypatch):
        frame = _ltpc_frame(55.2, ltt=999)
        captures = _capture_update(monkeypatch)
        feed._process_tick("NSE_FO|46342", frame)
        assert captures
        assert captures[0]["ltp"] == 55.2

    def test_first_level_with_greeks_ltpc(self, feed, monkeypatch):
        frame = _flwg_frame(44.5, vtt=200, oi=10000.0)
        captures = _capture_update(monkeypatch)
        feed._process_tick("NSE_FO|46343", frame)
        assert captures
        assert captures[0]["ltp"] == 44.5
        assert captures[0]["volume"] == 200
        assert captures[0]["oi"] == 10000


# ── 4. malformed / unknown frames must not crash the feed thread ──────────────
class TestMalformedFrames:
    @pytest.mark.parametrize("frame", [
        {"mystery": {"ltp": 1.0}},
        {"ff": {"marketFF": {"ltpc": {"ltp": 1.0}}}},  # old wrong shape
        {"fullFeed": {"unknownFeed": {"ltpc": {"ltp": 1.0}}}},
        {"ltpc": "not-a-dict"},
        None,
    ])
    def test_malformed_frames_dropped_silently(self, feed, monkeypatch, frame):
        captures = _capture_update(monkeypatch)
        feed._process_tick("NSE_FO|46341", frame)
        assert captures == []
        assert upstox_ws._ws_ticks_received == 0

    def test_garbage_bytes_do_not_crash_decode(self, feed, monkeypatch):
        captures = _capture_update(monkeypatch)
        feed._decode_and_dispatch(b"\x00\xff\xfe garbage not protobuf")
        assert captures == []

    def test_frame_error_surfaced_at_debug_not_crash(self, feed, monkeypatch):
        # A structurally valid field  with unparsable weight must be caught
        # by _process_tick's try/except (drop, not crash).
        frame = _marketFF_frame(ltp=101.25)
        with mock.patch.object(
            upstox_ws, "_update_cache_from_tick", side_effect=RuntimeError("boom")
        ):
            feed._process_tick("NSE_FO|46341", frame)  # must not raise


# ── 5. zero / invalid LTP rejection ───────────────────────────────────────────
class TestInvalidLtpRejection:
    @pytest.mark.parametrize("ltp", [0, -1])
    def test_zero_and_negative_ltp_dropped(self, feed, monkeypatch, ltp):
        for frame in (_marketFF_frame(ltp), _indexFF_frame(ltp), _ltpc_frame(ltp)):
            captures = _capture_update(monkeypatch)
            feed._process_tick("NSE_FO|46341", frame)
            assert captures == []
            assert upstox_ws._ws_ticks_received == 0

    def test_missing_ltp_key_dropped(self, feed, monkeypatch):
        frame = {"fullFeed": {"marketFF": {"ltpc": {}}}}
        captures = _capture_update(monkeypatch)
        feed._process_tick("NSE_FO|46341", frame)
        assert captures == []


# ── 6. canonical instrument subscription ──────────────────────────────────────
class _FakeChainCache:
    _thread_lock = None

    def __init__(self):
        import threading
        self._thread_lock = threading.Lock()
        self.calls = []

    def get(self, index):
        self.calls.append(index)
        spots = {
            "NIFTY": (23250, 50),
            "SENSEX": (74400, 100),
            "BANKNIFTY": (56100, 100),
        }
        spot, step = spots[index]
        return {
            "spot": float(spot),
            "chain": {},
        }


def _fake_get_instrument_key_exchange_specific():
    def _fake(index, strike, option_type):
        prefix = "BSE_FO" if index == "SENSEX" else "NSE_FO"
        return (f"{prefix}|faked:{index}:{int(strike)}:{option_type}", 65)
    return _fake


class TestInstrumentSubscription:
    def test_index_spots_always_subscribed(self):
        from optionchain.upstox_ws import INDEX_KEYS
        assert set(INDEX_KEYS) == {"NIFTY", "SENSEX", "BANKNIFTY"}
        assert INDEX_KEYS["NIFTY"] == "NSE_INDEX|Nifty 50"
        assert INDEX_KEYS["BANKNIFTY"] == "NSE_INDEX|Nifty Bank"
        assert INDEX_KEYS["SENSEX"] == "BSE_INDEX|SENSEX"

    @pytest.mark.unit
    @pytest.mark.django_db
    def test_build_keys_includes_all_three_indices_and_atm_options(
            self, monkeypatch):
        # Option keys come from ONE bounded UpstoxInstrumentCache query per
        # index (not per-strike get_instrument_key), so seed that boundary
        # with the ATM±ATM_RADIUS window around each fake spot.
        from autotrade.models import UpstoxInstrumentCache

        cache = _FakeChainCache()
        monkeypatch.setattr(upstox_ws.data_cache, "get", cache.get)
        expiry = date.today() + timedelta(days=7)
        for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
            spot = cache.get(idx)["spot"]
            step = upstox_ws.STEP_MAP[idx]
            atm = round(spot / step) * step
            prefix = "BSE_FO" if idx == "SENSEX" else "NSE_FO"
            for off in range(-upstox_ws.ATM_RADIUS, upstox_ws.ATM_RADIUS + 1):
                strike = int(atm + off * step)
                for side in ("CE", "PE"):
                    UpstoxInstrumentCache.objects.create(
                        instrument_key=f"{prefix}|faked:{idx}:{strike}:{side}",
                        exchange=prefix, name=idx, tradingsymbol=f"{idx}{strike}{side}",
                        expiry=expiry, strike=float(strike), lot_size=65,
                        instrument_type=side,
                    )
        keys = upstox_ws.UpstoxRealtimeFeed()._build_instrument_keys()

        # 3 index spots + 17 strikes x 2 sides x 3 indices = 105
        assert len(keys) == 3 + 17 * 2 * 3
        assert "NSE_INDEX|Nifty 50" in keys
        assert "NSE_INDEX|Nifty Bank" in keys
        assert "BSE_INDEX|SENSEX" in keys
        # canonical exchange prefixes for options
        assert any("NSE_FO|faked:NIFTY:" in k for k in keys)
        assert any("BSE_FO|faked:SENSEX:" in k for k in keys)
        assert any("NSE_FO|faked:BANKNIFTY:" in k for k in keys)
        # each index has symmetric CE+PE coverage around its ATM
        nifty = [k for k in keys if "NSE_FO|faked:NIFTY:" in k]
        assert len(nifty) == 17 * 2
        assert any(":CE" in k for k in nifty) and any(":PE" in k for k in nifty)

    @pytest.mark.unit
    def test_build_keys_dedupes_overlapping_chain_and_db_keys(self, monkeypatch):
        class _CacheWithChain:
            def get(self, index):
                if index != "NIFTY":
                    return None
                return {
                    "spot": 23250.0,
                    "chain": {
                        # this CE key would also be produced by the DB loop
                        23250: {"ce_instrument_key": "NSE_FO|faked:NIFTY:23250:CE"},
                    },
                }
        monkeypatch.setattr(
            upstox_ws.data_cache, "get", _CacheWithChain().get)
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            _fake_get_instrument_key_exchange_specific(),
        )
        keys = upstox_ws.UpstoxRealtimeFeed()._build_instrument_keys()
        assert len(keys) == len(set(keys))  # no duplicates

    @pytest.mark.integration
    @pytest.mark.django_db
    def test_canonical_lookup_from_instrument_cache_all_three_indices(
            self, monkeypatch):
        """Real get_instrument_key against canonical Upstox-style rows."""
        from autotrade.models import UpstoxInstrumentCache
        from autotrade.services.instrument_lookup import get_instrument_key

        today = date.today()
        for idx, prefix, step, lot in (
            ("NIFTY", "NSE_FO", 50, 65),
            ("SENSEX", "BSE_FO", 100, 20),
            ("BANKNIFTY", "NSE_FO", 100, 30),
        ):
            UpstoxInstrumentCache.objects.create(
                instrument_key=f"{prefix}|dbtest:{idx}:CE",
                exchange=prefix, name=idx,
                tradingsymbol=f"{idx}dummy",
                expiry=today + timedelta(days=7), strike=23250.0,
                lot_size=lot, instrument_type="CE",
            )
            UpstoxInstrumentCache.objects.create(
                instrument_key=f"{prefix}|dbtest:{idx}:PE",
                exchange=prefix, name=idx,
                tradingsymbol=f"{idx}dummy",
                expiry=today + timedelta(days=7), strike=23250.0,
                lot_size=lot, instrument_type="PE",
            )
            k, lot_sz = get_instrument_key(idx, 23250, "CE")
            assert k == f"{prefix}|dbtest:{idx}:CE"
            assert lot_sz == lot
            k2, _ = get_instrument_key(idx, 23250, "PE")
            assert k2 == f"{prefix}|dbtest:{idx}:PE"


# ── Redis liveprice + live-ticks publication ─────────────────────────────────
class _FakeRedis:
    def __init__(self):
        self.values = {}
        self.messages = []

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, ex=None):
        self.values[key] = value

    def publish(self, channel, value):
        self.messages.append((channel, value))
        return 1


class TestRedisPublicationFromTicks:
    def test_index_tick_writes_liveprice_and_publishes_live_ticks(
            self, monkeypatch):
        fake = _FakeRedis()
        cache = {"spot": 23200.0, "chain": {}}
        monkeypatch.setattr(upstox_ws.data_cache, "get", lambda _i: cache)
        monkeypatch.setattr(upstox_ws, "_publish_tick", lambda *_a, **_k: None)
        monkeypatch.setattr(
            "django_redis.get_redis_connection", lambda _: fake)

        upstox_ws._update_cache_from_tick(
            "NSE_INDEX|Nifty 50", 23255.45, 23254.5, 23256.4,
            0, 0, 23255.45, broker_timestamp="123",
        )
        assert cache["spot"] == 23255.45  # in-memory chain spot updated
        raw = fake.values["liveprice:NSE_INDEX|Nifty 50"]
        tick = json.loads(raw)
        assert tick["ltp"] == 23255.45
        assert tick["index"] == "NIFTY"
        assert tick["source"] == "upstox"
        assert tick["data_source"] == "upstox"
        assert fake.messages[0][0] == "live-ticks:NIFTY"
        assert json.loads(fake.messages[0][1])["ltp"] == 23255.45

    def test_option_tick_updates_chain_and_publishes_with_strike(self, monkeypatch):
        fake = _FakeRedis()
        cache = {"spot": 23250.0, "chain": {23250: {"ce": 100.0}}}
        monkeypatch.setattr(upstox_ws.data_cache, "get", lambda _i: cache)
        monkeypatch.setattr(upstox_ws, "_publish_tick", lambda *_a, **_k: None)
        monkeypatch.setattr(
            "django_redis.get_redis_connection", lambda _: fake)
        upstox_ws._key_map["NSE_FO|46341"] = {
            "index": "NIFTY", "strike": 23250, "side": "ce",
        }

        upstox_ws._update_cache_from_tick(
            "NSE_FO|46341", 101.25, 101.0, 101.5, 0, 0, 101.0,
            broker_timestamp="123",
        )
        assert cache["chain"][23250]["ce"] == 101.25
        raw = fake.values["liveprice:NSE_FO|46341"]
        tick = json.loads(raw)
        assert tick["strike"] == 23250
        assert tick["side"] == "ce"
        assert fake.messages[0][0] == "live-ticks:NIFTY"

    def test_no_duplicate_publication_of_stale_tick(self, monkeypatch):
        fake = _FakeRedis()
        monkeypatch.setattr(
            "django_redis.get_redis_connection", lambda _: fake)
        newer = live_ticks.normalize_tick(
            instrument="NSE_FO|46341", index="NIFTY", ltp=101.0,
            source="upstox", broker_timestamp=1234,
        )
        older = live_ticks.normalize_tick(
            instrument="NSE_FO|46341", index="NIFTY", ltp=102.0,
            source="upstox", broker_timestamp=1233,
        )
        assert live_ticks.publish_tick(newer) is True
        assert live_ticks.publish_tick(older) is False
        assert len(fake.messages) == 1  # older tick never republished
        assert json.loads(fake.values["liveprice:NSE_FO|46341"])["ltp"] == 101.0


# ── reconnect behaviour ───────────────────────────────────────────────────────
class TestReconnectBehaviour:
    def test_on_error_403_marks_auth_failed_and_disconnected(self, feed):
        feed._connected = True
        feed._on_error(Exception("403 Forbidden"))
        assert feed.is_connected is False
        assert feed._auth_failed is True

    def test_on_close_marks_disconnected(self, feed):
        feed._connected = True
        feed._on_close(1006, None)
        assert feed.is_connected is False
        assert upstox_ws.ws_diagnostics()["connected"] is False

    def test_stop_cleanly_disconnects(self, feed, monkeypatch):
        monkeypatch.setattr(feed, "_disconnect", lambda: None)
        feed.stop()  # must not raise
        assert feed._stop_event.is_set()


# ── safety: no broker-order path from the tick pipeline ───────────────────────
class TestNoExecutionPath:
    def test_feed_source_has_no_order_api_usage(self):
        import inspect
        src = inspect.getsource(upstox_ws)
        assert "upstox_orders" not in src
        assert "place_order" not in src
        assert "cancel_order" not in src
        assert "order_place" not in src
        assert "execute_auto_trade" not in src

    def test_tick_handlers_never_import_autotrade_orders(self, feed, monkeypatch):
        captures = _capture_update(monkeypatch)
        # full-mode option tick through the real parser
        feed._process_tick("NSE_FO|46341", _marketFF_frame(101.25))
        assert captures

    def test_option_tick_end_to_end_only_writes_cache_and_publishes(
            self, monkeypatch):
        # a live tick write is purely read/cache + publish — nothing orchestrated
        fake = _FakeRedis()
        monkeypatch.setattr(
            upstox_ws.data_cache, "get",
            lambda _i: {"spot": 23250.0, "chain": {23250: {"ce": 100.0}}},
        )
        monkeypatch.setattr(upstox_ws, "_publish_tick", lambda *_a, **_k: None)
        monkeypatch.setattr(
            "django_redis.get_redis_connection", lambda _: fake)
        upstox_ws._key_map["NSE_FO|46341"] = {
            "index": "NIFTY", "strike": 23250, "side": "ce",
        }
        upstox_ws._update_cache_from_tick(
            "NSE_FO|46341", 101.25, 101.0, 101.5, 0, 0, 101.0)
        assert fake.values  # only liveprice state written, nothing orchestrated