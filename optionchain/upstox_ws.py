"""
Upstox Real-Time WebSocket Feed — upgrades from 15s REST polling to tick-level updates.

Subscribes to ATM±8 option strikes in "full" mode.
Every tick updates LTP, bid, ask, volume, OI in data_cache.
CVD engine then gets accurate bid/ask aggression data on every 1-min capture.

Auto-reconnects on disconnect. Falls back gracefully when token not available.
"""

import logging
import socket
import os
import threading
import time
from contextlib import contextmanager
from datetime import date
from typing import Optional

from optionchain import data_cache
from optionchain.services import STEP_MAP

logger = logging.getLogger(__name__)

INDEX_KEYS = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX",
}

ATM_RADIUS = 8  # strikes either side of ATM to subscribe
RECONNECT_DELAY = 3       # seconds before first reconnect
MAX_RECONNECTS = 10       # before exponential back-off kicks in
CIRCUIT_BREAKER_LIMIT = 20  # total failures before dead-man alert fires
ALERT_INTERVAL = 600      # re-alert every 10 min while circuit is open


_FAMILY_TTL = 300  # seconds a probed address family stays preferred
_FAMILY_PROBE_TIMEOUT = 2.0
_family_cache: dict = {}


def _reachable_family(host, addrinfo, timeout=_FAMILY_PROBE_TIMEOUT):
    """First address family (resolver order) that accepts a TCP connect, or
    None. Cached per host for _FAMILY_TTL so reconnects don't re-probe."""
    hit = _family_cache.get(host)
    if hit and time.time() - hit[1] < _FAMILY_TTL:
        return hit[0]
    found, tried = None, set()
    for entry in addrinfo:
        fam = entry[0]
        if fam in tried:
            continue
        tried.add(fam)
        probe = socket.socket(fam, socket.SOCK_STREAM)
        probe.settimeout(timeout)
        try:
            probe.connect(entry[4])
            found = fam
            break
        except OSError:
            continue
        finally:
            probe.close()
    _family_cache[host] = (found, time.time())
    return found


@contextmanager
def _prefer_reachable_family():
    """Order the feed host's addresses so a reachable family is tried first.

    One of the two routes is sometimes blackholed on this host: IPv6 earlier
    (every feed reconnect hung with ``[Errno 110]``), IPv4 on 19 Oct 2026. The
    old fix swapped ``socket.getaddrinfo`` for an IPv4-only resolver for the
    whole ``run_forever`` — i.e. process-wide, forever — so when IPv4 broke
    every Upstox REST call in Daphne hung too and pages took 30–60 s.
    This patches only websocket-client's own lookup and picks the family by
    probing, so neither failure mode can leak into the rest of the process.
    """
    from websocket import _http as _ws_http

    original = _ws_http._get_addrinfo_list

    def ordered(hostname, port, is_secure, proxy):
        addrinfo, need_tunnel, auth = original(hostname, port, is_secure, proxy)
        fam = _reachable_family(hostname, addrinfo)
        if fam is not None:
            addrinfo = [a for a in addrinfo if a[0] == fam] + [a for a in addrinfo if a[0] != fam]
        return addrinfo, need_tunnel, auth

    _ws_http._get_addrinfo_list = ordered
    try:
        yield
    finally:
        _ws_http._get_addrinfo_list = original

# Process-lifetime WS health counters (Step 15 diagnostics).
_ws_reconnects = 0
_ws_reset_count = 0
_ws_ticks_received = 0
_ws_last_tick_at = None
_ws_last_error = None
_ws_state = "DISCONNECTED"


def ws_diagnostics() -> dict:
    """Per-process producer-loop health snapshot."""
    return {
        "state": _ws_state,
        "connected": _ws_state == "CONNECTED",
        "reconnects": _ws_reconnects,
        "success_resets": _ws_reset_count,
        "ticks_received": _ws_ticks_received,
        "last_tick_at": _ws_last_tick_at,
        "last_error": _ws_last_error,
        "status": "HEALTHY" if _ws_state == "CONNECTED" else _ws_state,
    }


# ── Single-leader lock (one Upstox WebSocket per account) ──────────────────────
# 2026-10-15 05:20–05:24: Daphne was started several times within a minute;
# every HTTP process opened its own Upstox WebSocket with the same token, Upstox
# dropped them, the reconnect storm followed and from 05:24 every handshake was
# refused with 403 for the rest of the day (REST kept working). Paper entries
# need REAL_LIVE ticks, so no paper trade could open all session. Only the
# process holding this key may connect; others stand by. Redis errors fail
# OPEN (connect as before) so the lock can never be the reason the feed is off.
WS_LEADER_KEY = "upstox_ws:leader"
WS_LEADER_TTL_S = 90
WS_LEADER_RENEW_S = 30


def _leader_id() -> str:
    import socket

    return f"{socket.gethostname()}:{os.getpid()}"


def _leader_redis():
    from django_redis import get_redis_connection

    return get_redis_connection("default")


def acquire_ws_leader() -> bool:
    """True when this process holds (or just took) the feed lock."""
    try:
        r = _leader_redis()
        me = _leader_id()
        if r.set(WS_LEADER_KEY, me, nx=True, ex=WS_LEADER_TTL_S):
            return True
        cur = r.get(WS_LEADER_KEY)
        cur = cur.decode() if isinstance(cur, bytes) else cur
        if cur == me:
            r.expire(WS_LEADER_KEY, WS_LEADER_TTL_S)
            return True
        return False
    except Exception as exc:
        logger.debug("[WS-FEED] leader lock unavailable (%s) — connecting anyway", type(exc).__name__)
        return True


def renew_ws_leader() -> None:
    try:
        r = _leader_redis()
        cur = r.get(WS_LEADER_KEY)
        cur = cur.decode() if isinstance(cur, bytes) else cur
        if cur == _leader_id():
            r.expire(WS_LEADER_KEY, WS_LEADER_TTL_S)
    except Exception:
        pass


def release_ws_leader() -> None:
    try:
        r = _leader_redis()
        cur = r.get(WS_LEADER_KEY)
        cur = cur.decode() if isinstance(cur, bytes) else cur
        if cur == _leader_id():
            r.delete(WS_LEADER_KEY)
    except Exception:
        pass


class UpstoxRealtimeFeed:
    """
    Background WebSocket thread that pushes tick data into data_cache.

    Usage:
        feed = UpstoxRealtimeFeed()
        feed.start()          # starts background thread, connects when token ready
        feed.stop()           # clean shutdown
    """

    def __init__(self):
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._ws_app = None
        self._connected = False
        self._reconnects = 0          # resets on successful connect
        self._total_failures = 0      # never resets — circuit breaker counter
        self._circuit_open = False    # True when failure limit reached
        self._last_alert_ts = 0.0     # epoch of last dead-man alert
        self._subscribed_keys: set = set()
        self._lock = threading.Lock()

    # ── Public API ──────────────────────────────────────────────────────────

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="upstox-ws-feed", daemon=True
        )
        self._thread.start()
        self._start_resub_timer()
        threading.Thread(target=self._renew_leader_loop, name="upstox-ws-leader", daemon=True).start()
        logger.info("[WS-FEED] Started background thread")

    def _renew_leader_loop(self):
        while not self._stop_event.wait(WS_LEADER_RENEW_S):
            renew_ws_leader()

    def stop(self):
        self._stop_event.set()
        self._disconnect()
        release_ws_leader()
        logger.info("[WS-FEED] Stopped")

    @property
    def is_connected(self) -> bool:
        return self._connected

    def resubscribe(self, instrument_keys: list[str], mode: str = "full"):
        """Apply only subscription changes; Upstox retains removed keys otherwise."""
        if not self._ws_app or not self._connected:
            return
        try:
            import json
            import websocket as _ws

            wanted = set(instrument_keys)
            removed = self._subscribed_keys - wanted
            added = wanted - self._subscribed_keys
            for method, changes in (("unsub", removed), ("sub", added)):
                _spots = [k for k in changes if "_INDEX|" in k]
                _opts = [k for k in changes if "_INDEX|" not in k]
                for _mode, _keys in (("full", _spots), ("ltpc", _opts)):
                    if not _keys:
                        continue
                    msg = {
                        "guid": f"ws-feed-{method}-{time.monotonic_ns()}",
                        "method": method,
                        "data": {"mode": _mode, "instrumentKeys": _keys},
                    }
                    self._ws_app.send(
                        json.dumps(msg).encode("utf-8"), opcode=_ws.ABNF.OPCODE_BINARY
                    )
            self._subscribed_keys = wanted
        except Exception as e:
            logger.debug("[WS-FEED] Resubscribe error: %s", e)

    _auth_failed = False  # set True on 403 — stops reconnect loop

    # ── Core loop ───────────────────────────────────────────────────────────

    def _run_loop(self):
        while not self._stop_event.is_set():
            # Reset auth-failed flag and refresh token on each attempt
            self._auth_failed = False
            token = self._get_access_token()
            if not token:
                logger.debug("[WS-FEED] No Upstox token yet — checking again in 2s")
                self._stop_event.wait(2)
                continue

            keys = self._build_instrument_keys()
            if not keys:
                logger.debug("[WS-FEED] No instrument keys yet — checking again in 5s")
                self._stop_event.wait(5)
                continue

            if not acquire_ws_leader():
                if not getattr(self, "_standby_logged", False):
                    logger.info("[WS-FEED] Another process holds the Upstox feed — standing by")
                    self._standby_logged = True
                self._stop_event.wait(WS_LEADER_RENEW_S)
                continue
            self._standby_logged = False

            logger.info(
                "[WS-FEED] Connecting (%d keys, reconnect #%d)",
                len(keys),
                self._reconnects,
            )
            try:
                self._connect(token, keys)
                # _connect blocks until disconnect
            except Exception as e:
                err = str(e)
                if "403" in err or "Forbidden" in err:
                    logger.warning(
                        "[WS-FEED] 403 Forbidden — token invalid or expired. "
                        "Re-authenticate at /marketdata/upstox/auth/ then wait 5min"
                    )
                    self._stop_event.wait(300)  # 5 min back-off on auth failure
                    continue
                logger.warning("[WS-FEED] Connection error: %s", e)

            self._connected = False
            if self._stop_event.is_set():
                break
            if self._auth_failed:
                logger.warning(
                    "[WS-FEED] Auth failed (403) — backing off 5 min before retry"
                )
                self._stop_event.wait(300)
                self._auth_failed = False
                self._reconnects = 0
                continue

            self._reconnects += 1
            self._total_failures += 1
            global _ws_reconnects
            _ws_reconnects = self._reconnects

            # ── Circuit breaker ──────────────────────────────────────────────
            if self._total_failures >= CIRCUIT_BREAKER_LIMIT:
                if not self._circuit_open:
                    self._circuit_open = True
                    logger.error(
                        "[WS-FEED] CIRCUIT OPEN — %d consecutive failures. "
                        "Option chain data is STALE. Re-authenticate at "
                        "/marketdata/upstox/auth/ to restore live feed.",
                        self._total_failures,
                    )
                self._send_dead_man_alert()
                # Keep backing off at max interval while circuit is open
                self._stop_event.wait(300)
                continue

            # ── Normal exponential back-off ──────────────────────────────────
            if self._reconnects > MAX_RECONNECTS:
                logger.warning("[WS-FEED] Max reconnects reached — backing off 5 min")
                self._stop_event.wait(300)
                self._reconnects = 0
            else:
                wait = min(RECONNECT_DELAY * self._reconnects, 120)
                logger.info("[WS-FEED] Reconnecting in %ds (attempt #%d)", wait, self._reconnects)
                self._stop_event.wait(wait)

    @staticmethod
    def _get_authorized_ws_url(access_token: str) -> str:
        """
        Upstox v3 feed requires a two-step handshake: this REST call exchanges
        the access_token for a single-use signed wss:// URL, which is what
        actually accepts the WebSocket upgrade. Connecting straight to the
        static wss://api.upstox.com/v3/feed/market-data-feed URL (the old
        pattern) now 403s — verified 2026-07-29 against both the static URL
        and the SDK's own connection code.
        """
        import requests

        resp = requests.get(
            "https://api.upstox.com/v3/feed/market-data-feed/authorize",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()["data"]
        return data.get("authorized_redirect_uri") or data["authorizedRedirectUri"]

    def _connect(self, access_token: str, instrument_keys: list[str]):
        """
        Connect to Upstox v3 market data feed.
        Exchanges access_token for a signed wss:// URL via the /authorize
        endpoint, then connects to that URL (required as of the 2026-07
        regulatory-change rollout — see _get_authorized_ws_url).
        SSL verification disabled (required by Upstox SDK — see market_data_feeder_v3.py).
        """
        import ssl
        import websocket as _ws
        import json as _json

        WS_URL = self._get_authorized_ws_url(access_token)
        self._subscribed_keys = set(instrument_keys)

        def on_open(wsapp):
            self._on_open()
            # Upstox v3 quota: "full" mode allows only ~50 instruments per
            # connection — subscribing 105 in full mode silently dropped the
            # option strikes (spot ticked, premiums froze). Split: index
            # spots in full (depth/oi), option strikes in ltpc (LTP-only,
            # quota in the thousands) — LTP is all the premium display needs.
            _spot_keys = [k for k in instrument_keys if "_INDEX|" in k]
            _opt_keys = [k for k in instrument_keys if "_INDEX|" not in k]
            if _spot_keys:
                wsapp.send(
                    _json.dumps({
                        "guid": "ws-feed-sub-full",
                        "method": "sub",
                        "data": {"mode": "full", "instrumentKeys": _spot_keys},
                    }).encode("utf-8"),
                    opcode=_ws.ABNF.OPCODE_BINARY,
                )
            if _opt_keys:
                wsapp.send(
                    _json.dumps({
                        "guid": "ws-feed-sub-ltpc",
                        "method": "sub",
                        "data": {"mode": "ltpc", "instrumentKeys": _opt_keys},
                    }).encode("utf-8"),
                    opcode=_ws.ABNF.OPCODE_BINARY,
                )

        def on_message(wsapp, raw):
            try:
                self._decode_and_dispatch(raw)
            except Exception as e:
                logger.debug("[WS-FEED] Message error: %s", e)

        def on_error(wsapp, error):
            self._on_error(error)

        def on_close(wsapp, code, msg):
            self._on_close(code, msg)

        self._ws_app = _ws.WebSocketApp(
            WS_URL,
            header={"Authorization": f"Bearer {access_token}"},
            on_open=on_open,
            on_message=on_message,
            on_error=on_error,
            on_close=on_close,
        )
        sslopt = {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
        with _prefer_reachable_family():
            self._ws_app.run_forever(sslopt=sslopt, ping_interval=20, ping_timeout=10)

    def _disconnect(self):
        try:
            if self._ws_app:
                self._ws_app.close()
        except Exception:
            pass
        self._connected = False

    def _decode_and_dispatch(self, raw):
        """Decode v3 protobuf message using the Upstox SDK decoder."""
        try:
            from upstox_client.feeder.proto import MarketDataFeedV3_pb2
            from google.protobuf import json_format

            decoded = MarketDataFeedV3_pb2.FeedResponse.FromString(raw)
            data = json_format.MessageToDict(decoded)
            feeds = data.get("feeds", {})
            for inst_key, feed_data in feeds.items():
                self._process_tick(inst_key, feed_data)
        except Exception as e:
            logger.debug("[WS-FEED] Decode error: %s", e)

    # ── WebSocket callbacks ─────────────────────────────────────────────────

    def _on_open(self):
        global _ws_reset_count, _ws_state, _ws_last_error
        self._connected = True
        self._reconnects = 0
        self._total_failures = 0   # reset circuit breaker on successful connect
        self._circuit_open = False
        _ws_reset_count += 1
        _ws_state = "CONNECTED"
        _ws_last_error = None
        logger.info(
            "[WS-FEED] Connected (v3) — %d instruments subscribed",
            len(self._subscribed_keys),
        )

    def _send_dead_man_alert(self):
        """Send Telegram alert to owner once per ALERT_INTERVAL seconds."""
        now = time.time()
        if now - self._last_alert_ts < ALERT_INTERVAL:
            return
        self._last_alert_ts = now
        try:
            from trading_assistant.celery import _alert_owner
            _alert_owner(
                task_name="upstox_ws_feed",
                exception=RuntimeError(
                    f"WS circuit breaker open: {self._total_failures} consecutive failures. "
                    "Option chain data is STALE. Re-auth at /marketdata/upstox/auth/"
                ),
            )
        except Exception as exc:
            logger.debug("[WS-FEED] Dead-man alert failed: %s", exc)

    def _on_error(self, error):
        global _ws_last_error, _ws_state
        err = str(error)
        _ws_last_error = type(error).__name__ + (f": {err}" if err else "")
        _ws_state = "DISCONNECTED"
        if "403" in err or "Forbidden" in err:
            self._auth_failed = True
            self._connected = False
            logger.warning("[WS-FEED] 403 Forbidden — token rejected. Back off 5 min.")
            try:
                self._ws_app.close()
            except Exception:
                pass
            return
        logger.warning("[WS-FEED] Error: %s", error)

    def _on_close(self, close_status_code=None, close_msg=None):
        global _ws_state
        self._connected = False
        _ws_state = "DISCONNECTED"
        logger.info("[WS-FEED] Disconnected (code=%s)", close_status_code)

    # ── Tick processing ─────────────────────────────────────────────────────

    @staticmethod
    def _extract_ltpc(feed_data: dict) -> tuple:
        """
        Resolve (ltpc, fullMarketFF) from a decoded V3 ``Feed`` dict.

        ``Feed`` is a oneof (``ltpc`` | ``fullFeed`` | ``firstLevelWithGreeks``);
        ``fullFeed`` is itself a oneof (``marketFF`` | ``indexFF``). Genuine
        frames in the modes this project subscribes to therefore carry LTP at:

          - option (full mode):            ``fullFeed.marketFF.ltpc.ltp``
          - index  (full mode):            ``fullFeed.indexFF.ltpc.ltp``
          - option (ltpc mode):            ``ltpc.ltp`` (top level)
          - firstLevelWithGreeks mode:     ``firstLevelWithGreeks.ltpc.ltp``

        The previous handler read ``feed.ff.marketFF`` and the top-level
        ``ltpc`` only, so full-mode frames decoded with ltp=0 and were
        discarded. Unknown/malformed frames resolve to ({}, None) rather than
        raising — a malformed frame can never crash the feed thread.
        """
        if not isinstance(feed_data, dict):
            return {}, None

        full = feed_data.get("fullFeed")
        if isinstance(full, dict):
            market_ff = full.get("marketFF")
            if isinstance(market_ff, dict):
                ltpc = market_ff.get("ltpc")
                return (ltpc if isinstance(ltpc, dict) else {}), market_ff
            index_ff = full.get("indexFF")
            if isinstance(index_ff, dict):
                ltpc = index_ff.get("ltpc")
                return (ltpc if isinstance(ltpc, dict) else {}), None

        ltpc = feed_data.get("ltpc")
        if isinstance(ltpc, dict):
            return ltpc, None

        flw = feed_data.get("firstLevelWithGreeks")
        if isinstance(flw, dict):
            ltpc = flw.get("ltpc")
            return (ltpc if isinstance(ltpc, dict) else {}), None

        return {}, None

    def _process_tick(self, inst_key: str, feed_data: dict):
        """
        Extract LTP, bid, ask, volume, OI from a single instrument tick.
        Updates the in-memory data_cache for that strike/side.
        """
        try:
            global _ws_ticks_received, _ws_last_tick_at
            ltpc, full_market = self._extract_ltpc(feed_data)
            ltp = float(ltpc.get("ltp", 0) or 0)
            if ltp <= 0:
                return
            _ws_ticks_received += 1
            _ws_last_tick_at = time.time()
            # Exchange → server lag from Upstox's last-trade time (epoch ms).
            try:
                _ltt = int(ltpc.get("ltt") or 0)
                if _ltt:
                    _lag = _ws_last_tick_at * 1000 - _ltt
                    if 0 <= _lag < 600000:
                        from optionchain.live_ticks import _mark_latency

                        _mark_latency("exchange_to_server", _lag)
            except (TypeError, ValueError):
                pass

            volume = 0
            oi = 0
            atp = ltp
            bids = []
            asks = []
            if full_market:
                # full-mode: vtt/oi/atp live on MarketFullFeed itself
                volume = int(full_market.get("vtt", 0) or 0)
                oi = int(full_market.get("oi", 0) or 0)
                atp = float(full_market.get("atp", ltp) or ltp)
                quotes = (full_market.get("marketLevel") or {}).get("bidAskQuote") or []
                bids = [q for q in quotes if q.get("bidP")]
                asks = [q for q in quotes if q.get("askP")]
            else:
                flw = feed_data.get("firstLevelWithGreeks")
                if isinstance(flw, dict):
                    volume = int(flw.get("vtt", 0) or 0)
                    oi = int(flw.get("oi", 0) or 0)

            bid1 = float(bids[0]["bidP"]) if bids else ltp * 0.998
            ask1 = float(asks[0]["askP"]) if asks else ltp * 1.002

            # Parse instrument key: "NSE_FO|12345" or "NSE_INDEX|Nifty 50"
            _update_cache_from_tick(
                inst_key, ltp, bid1, ask1, volume, oi, atp,
                broker_timestamp=ltpc.get("ltt"),
            )

        except Exception as e:
            logger.debug("[WS-FEED] Tick parse error for %s: %s", inst_key, e)

    # ── Instrument key management ───────────────────────────────────────────

    def _build_instrument_keys(self) -> list[str]:
        """
        Build instrument keys for:
          - Index spots (always subscribe)
          - ATM±ATM_RADIUS option strikes for each index
        Returns empty list if chain data not yet available.
        """
        keys = list(INDEX_KEYS.values())

        for index in ("NIFTY", "SENSEX", "BANKNIFTY"):
            dc = data_cache.get(index)
            if not dc or not dc.get("spot"):
                continue
            spot = float(dc["spot"])
            step = STEP_MAP.get(index, 50)
            atm = round(spot / step) * step
            chain = dc.get("chain", {})

            for row in chain.values():
                ce_key = row.get("ce_instrument_key") or row.get("instrument_key_ce")
                pe_key = row.get("pe_instrument_key") or row.get("instrument_key_pe")
                strike = int(row.get("strikePrice", 0) or row.get("strike", 0) or 0)
                if not strike:
                    continue
                if abs(strike - atm) <= ATM_RADIUS * step:
                    if ce_key:
                        keys.append(ce_key)
                    if pe_key:
                        keys.append(pe_key)

            # ── DB-backed option keys (the real source) ─────────────────
            # Chain rows built from REST responses carry NO instrument keys,
            # so this feed spent its life subscribed to 3 index spots only —
            # option premiums stepped at the 15-21s REST refresh cadence
            # while users compared us against tick-level broker apps.
            # UpstoxInstrumentCache has every key; subscribe ATM±RADIUS and
            # pre-register the reverse map so ticks resolve instantly.
            try:
                from autotrade.models import UpstoxInstrumentCache
                strikes = [int(atm + off * step) for off in range(-ATM_RADIUS, ATM_RADIUS + 1)]
                # One bounded query per index per subscription refresh. A
                # per-strike lookup here would issue 102 DB queries every 10s.
                records = UpstoxInstrumentCache.objects.filter(
                    name=index,
                    strike__in=strikes,
                    instrument_type__in=("CE", "PE"),
                    expiry__gte=date.today(),
                ).order_by("expiry").values_list(
                    "instrument_key", "strike", "instrument_type"
                )
                mapped = set()
                for ikey, key_strike, key_side in records:
                    identity = (int(float(key_strike)), key_side.upper())
                    if identity in mapped:
                        continue
                    mapped.add(identity)
                    keys.append(ikey)
                    _key_map[ikey] = {
                        "index": index,
                        "strike": identity[0],
                        "side": identity[1].lower(),
                    }
            except Exception as _ik_exc:
                logger.debug("[WS-FEED] instrument key lookup failed: %s", _ik_exc)

        # Keep every currently open position on the broker tick stream even
        # when it has moved outside the rolling ATM window.
        try:
            from autotrade.models import AutoTrade

            for trade in AutoTrade.objects.filter(status="OPEN").only(
                "index", "strike", "option_type", "instrument_token", "expiry"
            ).iterator():
                key = (trade.instrument_token or "").strip()
                index = (trade.index or "").upper()
                side = (trade.option_type or "").lower()
                if not key and trade.expiry:
                    # Resolve against the trade's immutable contract expiry;
                    # nearest-expiry lookup can silently stream another option.
                    from autotrade.models import UpstoxInstrumentCache

                    key = (
                        UpstoxInstrumentCache.objects.filter(
                            name=index,
                            strike=float(trade.strike),
                            instrument_type=side.upper(),
                            expiry=trade.expiry,
                        )
                        .values_list("instrument_key", flat=True)
                        .first()
                        or ""
                    )
                if (
                    index in ("NIFTY", "SENSEX", "BANKNIFTY")
                    and side in ("ce", "pe")
                    and key.startswith(("NSE_FO|", "BSE_FO|"))
                ):
                    keys.append(key)
                    _key_map[key] = {
                        "index": index,
                        "strike": int(trade.strike),
                        "side": side,
                    }
        except Exception as exc:
            logger.debug("[WS-FEED] open-position subscriptions unavailable: %s", exc)

        # Deduplicate
        return list(dict.fromkeys(k for k in keys if k))

    def _refresh_subscriptions(self):
        """Periodically re-subscribe to updated ATM strikes."""
        new_keys = self._build_instrument_keys()
        if set(new_keys) != self._subscribed_keys:
            _new = set(new_keys)
            logger.info(
                "[WS-FEED] ATM drift — resubscribing (%d → %d keys, +%d −%d: +%s −%s)",
                len(self._subscribed_keys), len(new_keys),
                len(_new - self._subscribed_keys), len(self._subscribed_keys - _new),
                sorted(_new - self._subscribed_keys)[:4], sorted(self._subscribed_keys - _new)[:4],
            )
            self.resubscribe(new_keys, "full")

    def _start_resub_timer(self):
        """ATM-follow loop — _refresh_subscriptions was never wired before,
        so subscriptions could not track the market even when they existed."""
        def _loop():
            while not self._stop_event.is_set():
                self._stop_event.wait(10)
                if self._stop_event.is_set():
                    break
                try:
                    if self.is_connected:
                        self._refresh_subscriptions()
                except Exception as e:
                    logger.debug("[WS-FEED] resub timer error: %s", e)

        t = threading.Thread(target=_loop, daemon=True, name="ws-feed-resub")
        t.start()

    # ── Helpers ─────────────────────────────────────────────────────────────

    @staticmethod
    def _get_access_token() -> Optional[str]:
        try:
            from django.core.cache import cache

            return cache.get("upstox_access_token")
        except Exception:
            return None


# ── VPIE Tick Listener Registry ─────────────────────────────────────────────
# Purely additive — existing feed behaviour is completely unchanged.
# The VPIE module registers itself via register_vpie_tick_listener() at startup.
# Each listener receives (index: str, ltp: float, timestamp_s: float).
# Errors in listeners are silently caught so they can never break the WS feed.

_tick_listeners: list = []


def register_vpie_tick_listener(fn) -> None:
    """Register a VPIE tick consumer for index spot prices."""
    if fn not in _tick_listeners:
        _tick_listeners.append(fn)


def unregister_vpie_tick_listener(fn) -> None:
    """Unregister a previously registered VPIE tick consumer."""
    if fn in _tick_listeners:
        _tick_listeners.remove(fn)


# ── Cache update from WebSocket tick ────────────────────────────────────────

# Mapping: instrument_key → (index, strike, side)
# Populated lazily as ticks arrive
_key_map: dict = {}  # inst_key → {"index": str, "strike": int, "side": "ce"/"pe"}


# ── Browser tick fan-out (broker-app streaming) ────────────────────────────
# Every tick is batched per index and pushed to the Channels group
# trade_<INDEX> at most once per 250ms — browsers on ws/trade/<index>/ get
# near-tick prices instead of polling. TradeConsumer.trade_update delivers.
# 100ms (was 250ms) and a trailing-edge flush: a tick that landed inside the
# window used to wait for the NEXT tick of that index before it was pushed —
# seconds of staleness on a quiet strike (2026-10-08 "data updates late").
_WS_PUSH_INTERVAL = 0.10
_push_buf: dict = {}
_push_last: dict = {}
_push_dirty: dict = {}
_flusher_started = False
_push_lock = threading.Lock()
_push_ok = 0
_push_err = 0

# Dedicated publisher: one persistent event loop + its OWN channel layer.
# async_to_sync(group_send) from worker threads "succeeded" but never
# reached same-process consumers — the layer singleton must not be shared
# across event loops (each async_to_sync call spun up a throwaway loop).
# A fresh layer on a long-lived loop behaves exactly like a separate
# process, which is the configuration that provably delivers.
import queue as _queue

_pub_queue: "_queue.Queue" = _queue.Queue(maxsize=2000)
_pub_thread_started = False


def _ensure_publisher_thread():
    global _pub_thread_started
    if _pub_thread_started:
        return
    _pub_thread_started = True

    def _run():
        # The ONLY send pattern proven to deliver: the configured singleton
        # via async_to_sync, per call. Both a hand-built RedisChannelLayer
        # AND run_until_complete on a manual loop in this thread "send"
        # without error yet consumers never receive (verified repeatedly
        # 2026-07-10). Batching (250ms/index) caps this at ~4 calls/s/index,
        # so per-call async_to_sync overhead is fine.
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer

            layer = get_channel_layer()
            if layer is None:
                raise RuntimeError("no channel layer configured")
        except Exception as e:
            logger.warning("[TICK-PUB] layer init failed: %s", e)
            return

        # Plain blocking get in THIS daemon thread — run_in_executor spawns
        # NON-daemon pool threads that block process exit (hung pytest/shell).
        global _push_ok, _push_err
        while True:
            item = _pub_queue.get()
            if item is None:
                return
            group, payload = item
            try:
                async_to_sync(layer.group_send)(
                    group, {"type": "trade_update", "data": payload}
                )
                _push_ok += 1
                try:
                    from optionchain.live_ticks import _mark_latency

                    _mark_latency("server_push", (time.time() - float(payload.get("ts") or 0)) * 1000)
                except Exception:
                    pass
            except Exception as e:
                _push_err += 1
                if _push_err <= 5 or _push_err % 200 == 0:
                    logger.warning("[TICK-PUB] send failed (#%d): %s", _push_err, e)

    threading.Thread(target=_run, daemon=True, name="tick-publisher").start()


def _take_payload(index, now):
    """Build + reset the pending batch for ``index`` (caller holds _push_lock)."""
    buf = _push_buf.get(index)
    if not buf or not _push_dirty.get(index):
        return None
    _push_last[index] = now
    _push_dirty[index] = False
    payload = {
        "type": "ticks",
        "index": index,
        "spot": buf["spot"],
        "ltps": {str(k): v for k, v in buf["ltps"].items()},
        "instruments": buf["instruments"],
        "ts": round(now, 3),
    }
    _push_buf[index] = {"spot": buf["spot"], "ltps": {}, "instruments": {}}
    return payload


def _enqueue_payload(index, payload):
    try:
        _ensure_publisher_thread()
        _pub_queue.put_nowait((f"trade_{index}", payload))
    except _queue.Full:
        pass  # drop under backpressure — next batch supersedes anyway
    except Exception as e:
        logger.debug("[TICK-PUB] enqueue failed: %s", e)


def _publish_tick(index, spot=None, strike=None, side=None, ltp=None, instrument=None):
    payload = None
    with _push_lock:
        buf = _push_buf.setdefault(index, {"spot": None, "ltps": {}, "instruments": {}})
        if spot is not None:
            buf["spot"] = spot
            _push_dirty[index] = True
        if strike is not None and side and ltp:
            buf["ltps"].setdefault(int(strike), {})[side] = ltp
            if instrument:
                buf["instruments"][instrument] = ltp
            _push_dirty[index] = True
        now = time.time()
        if now - _push_last.get(index, 0) >= _WS_PUSH_INTERVAL:
            payload = _take_payload(index, now)
    if payload is not None:
        _enqueue_payload(index, payload)


def _ensure_flusher_thread():
    """Trailing-edge flush: push any batch that has waited a full interval
    even if no newer tick arrives for that index."""
    global _flusher_started
    if _flusher_started:
        return
    _flusher_started = True

    def _run():
        while True:
            time.sleep(_WS_PUSH_INTERVAL / 2)
            due = []
            now = time.time()
            with _push_lock:
                for index in list(_push_buf):
                    if _push_dirty.get(index) and now - _push_last.get(index, 0) >= _WS_PUSH_INTERVAL:
                        payload = _take_payload(index, now)
                        if payload is not None:
                            due.append((index, payload))
            for index, payload in due:
                _enqueue_payload(index, payload)

    threading.Thread(target=_run, daemon=True, name="tick-flusher").start()


def _update_cache_from_tick(
    inst_key: str,
    ltp: float,
    bid: float,
    ask: float,
    volume: int,
    oi: int,
    atp: float,
    broker_timestamp=None,
):
    """
    Update data_cache chain entry for this instrument.
    Also updates spot price for INDEX instruments.
    """
    # Index spot update (always available)
    for idx, idx_key in INDEX_KEYS.items():
        if inst_key == idx_key:
            cached = data_cache.get(idx)
            if cached:
                with data_cache._lock:
                    cached["spot"] = ltp
                    step = STEP_MAP.get(idx, 50)
                    cached["atm"] = round(ltp / step) * step
                    prev_close = cached.get("prev_close") or cached.get("close")
                    try:
                        prev_close = float(prev_close)
                    except (TypeError, ValueError):
                        prev_close = 0
                    if prev_close > 0:
                        cached["change"] = ltp - prev_close
                        cached["change_pct"] = (ltp - prev_close) / prev_close * 100
            # Notify VPIE listeners — zero-overhead when none registered
            if _tick_listeners:
                import time as _t

                _ts = _t.time()
                for _fn in list(_tick_listeners):
                    try:
                        _fn(idx, ltp, _ts)
                    except Exception:
                        pass
            _publish_tick(idx, spot=ltp)
            from optionchain.live_ticks import normalize_tick
            _persist_tick(normalize_tick(
                instrument=inst_key, index=idx, ltp=ltp, source="upstox",
                broker_timestamp=broker_timestamp,
            ))
            return

    # Option chain update — find which index/strike this belongs to
    info = _resolve_instrument(inst_key)
    if not info:
        return

    index = info["index"]
    strike = info["strike"]
    side = info["side"]  # "ce" or "pe"

    # Fan out to browser listeners even if this strike is outside the cached
    # display chain. Open positions still need their exact contract price.
    _publish_tick(index, strike=strike, side=side, ltp=ltp, instrument=inst_key)

    cached = data_cache.get(index)
    if not cached:
        _record_live_option_tick(inst_key, index, strike, side, ltp, broker_timestamp)
        return

    chain = cached.get("chain", {})
    row = chain.get(strike, chain.get(str(strike)))
    if row is None:
        _record_live_option_tick(inst_key, index, strike, side, ltp, broker_timestamp)
        return

    # ltpc-mode ticks carry no depth/vol/oi — never overwrite the REST
    # chain's real values with zeros
    with data_cache._lock:
        if side == "ce":
            row["ce"] = ltp
            row["ce_ltp"] = ltp
            row["call_bid"] = bid
            row["call_ask"] = ask
            if volume:
                row["call_vol"] = volume
            if oi:
                row["ce_oi"] = oi
        else:
            row["pe"] = ltp
            row["pe_ltp"] = ltp
            row["put_bid"] = bid
            row["put_ask"] = ask
            if volume:
                row["put_vol"] = volume
            if oi:
                row["pe_oi"] = oi

    _record_live_option_tick(inst_key, index, strike, side, ltp, broker_timestamp)


def _record_live_option_tick(inst_key, index, strike, side, ltp, broker_timestamp):
    """Persist the canonical tick after cache mutation; Redis errors are isolated."""
    try:
        from optionchain.live_ticks import normalize_tick

        _persist_tick(normalize_tick(
            instrument=inst_key, index=index, ltp=ltp, source="upstox",
            broker_timestamp=broker_timestamp, strike=strike, side=side,
        ))
    except Exception as exc:
        logger.debug("[WS-FEED] Canonical tick persistence failed: %s", exc)


# ── Background tick persistence ──────────────────────────────────────────────
# live_ticks.publish_tick costs 3-5 Redis round trips. Done on the socket
# thread it delayed every following tick and starved the ping/pong reply
# (12 "ping/pong timed out" disconnects on 2026-10-07). With the live feed
# running, ticks are handed to one persister thread that keeps only the newest
# tick per instrument (publish_tick rejects older ones anyway). Without a
# running feed (tests, shells) persistence stays synchronous.
_persist_async = False
_persist_latest: dict = {}
_persist_lock = threading.Lock()
_persist_event = threading.Event()


def _persist_tick(tick: dict) -> None:
    from optionchain.live_ticks import publish_tick

    if not _persist_async:
        publish_tick(tick)
        return
    with _persist_lock:
        _persist_latest[tick["instrument"]] = tick
    _persist_event.set()


def _start_persister():
    global _persist_async
    if _persist_async:
        return

    def _run():
        from optionchain.live_ticks import publish_tick

        while True:
            _persist_event.wait()
            _persist_event.clear()
            with _persist_lock:
                batch = list(_persist_latest.values())
                _persist_latest.clear()
            for tick in batch:
                try:
                    publish_tick(tick)
                except Exception as exc:
                    logger.debug("[WS-FEED] persist failed: %s", exc)

    threading.Thread(target=_run, daemon=True, name="tick-persister").start()
    _persist_async = True


def persister_backlog() -> int:
    with _persist_lock:
        return len(_persist_latest)

def _resolve_instrument(inst_key: str) -> Optional[dict]:
    """
    Find index + strike + side for an instrument key.
    First checks the lazy cache, then scans all chain data.
    """
    if inst_key in _key_map:
        return _key_map[inst_key]

    for index in ("NIFTY", "SENSEX", "BANKNIFTY"):
        dc = data_cache.get(index)
        if not dc:
            continue
        chain = dc.get("chain", {})
        for row in chain.values():
            for side_key, side in [
                ("ce_instrument_key", "ce"),
                ("instrument_key_ce", "ce"),
                ("pe_instrument_key", "pe"),
                ("instrument_key_pe", "pe"),
            ]:
                if row.get(side_key) == inst_key:
                    strike = int(row.get("strikePrice", 0) or row.get("strike", 0) or 0)
                    if strike:
                        result = {"index": index, "strike": strike, "side": side}
                        _key_map[inst_key] = result
                        return result
    return None


# ── Module-level singleton ────────────────────────────────────────────────────
_feed: Optional[UpstoxRealtimeFeed] = None


def get_feed() -> UpstoxRealtimeFeed:
    global _feed
    if _feed is None:
        _feed = UpstoxRealtimeFeed()
    return _feed


def start_feed():
    """Start the global WebSocket feed. Called from apps.py AppConfig.ready()."""
    _start_persister()
    _ensure_flusher_thread()
    get_feed().start()
