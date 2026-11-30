"""Real GIFT Nifty from Upstox (GLOBAL_INDEX|SGX NIFTY) — display + next-open read.

Until 2026-10-12 the War Room's "GIFT Nifty est." was NIFTY close × ½ × the
US-futures move since India's close. That read +0.23% while real GIFT Nifty
was −0.13% since India's close (22,604.5 at 15:30 → 22,574.5): the US rally
was already in GIFT, and something else (bearish news) pulled it back.

Upstox serves the GIFT Nifty quote and its 30-minute candles with the
platform data token, so:
  since_close(close_ts) → GIFT now vs GIFT at India's close (the gap NIFTY
                          should open with), plus the last trade time.
Returns None when Upstox is not logged in or GIFT has no candle at the close;
callers fall back to the US-futures estimate.
"""
from __future__ import annotations

import datetime as _dt
import logging
from urllib.parse import quote as _q

import pytz
from django.core.cache import cache

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")
KEY = "GLOBAL_INDEX|SGX NIFTY"
QUOTE_TTL = 60


def _get(path, params=None):
    from optionchain.upstox import _headers, _session

    hdrs = _headers()
    if not hdrs:
        return None
    return _session().get(f"https://api.upstox.com/v2/{path}", params=params, headers=hdrs, timeout=8).json()


NSEIX_URL = "https://www.nseix.com/api/market-rate?type=derivatives"


def _nseix_quote():
    """Near-month GIFT Nifty future from NSE IX's own public market-rate feed.

    Upstox's GIFT feed stops around midnight IST (2026-10-12: last trade Fri
    23:58 while GIFT traded until 02:30), so the exchange's feed is primary."""
    import requests

    r = requests.get(NSEIX_URL, timeout=8, headers={
        "User-Agent": "Mozilla/5.0", "Accept": "application/json", "Referer": "https://www.nseix.com/"})
    rows = [x for x in (r.json() or {}).get("data") or []
            if x.get("SYMBOL") == "NIFTY" and x.get("INSTRUMENTTYPE") == "FUTIDX" and x.get("LASTPRICE")]
    if not rows:
        return None
    # Near month = earliest expiry (the GIFT Nifty quote everyone shows)
    row = min(rows, key=lambda x: _dt.datetime.strptime(x["EXPIRYDATE"], "%d-%b-%Y"))
    at = IST.localize(_dt.datetime.strptime(row["TIMESTMP"], "%d-%b-%Y %H:%M:%S")) if row.get("TIMESTMP") else None
    return {"price": float(row["LASTPRICE"]), "day_chg": float(row.get("DAYCHANGE_1") or row.get("DAYCHANGE") or 0),
            "at": at, "feed": "NSE IX"}


def _upstox_quote():
    raw = _get("market-quote/quotes", [("instrument_key", KEY)])
    q = next(iter((raw or {}).get("data", {}).values()), None)
    if not q or not q.get("last_price"):
        return None
    ltt = q.get("last_trade_time")
    at = _dt.datetime.fromtimestamp(int(ltt) / 1000, IST) if ltt else None
    return {"price": float(q["last_price"]), "day_chg": float(q.get("net_change") or 0), "at": at, "feed": "Upstox"}


def live_quote():
    """{price, day_chg, at (IST datetime of last trade), feed} or None.

    NSE IX first; Upstox as fallback; whichever traded more recently wins."""
    hit = cache.get("gift_nifty:quote:v2")
    if hit:
        return hit
    found = []
    for fn in (_nseix_quote, _upstox_quote):
        try:
            q = fn()
            if q:
                found.append(q)
        except Exception as exc:
            logger.debug("GIFT Nifty quote via %s failed: %s", fn.__name__, exc)
    if not found:
        return None
    floor = IST.localize(_dt.datetime(2000, 1, 1))
    out = max(found, key=lambda q: q["at"] or floor)
    cache.set("gift_nifty:quote:v2", out, QUOTE_TTL)
    return out


def price_at(ts):
    """GIFT Nifty price at ``ts`` (close of the 30-min candle ending there)."""
    ck = f"gift_nifty:at:{ts:%Y%m%d%H%M}"
    hit = cache.get(ck)
    if hit:
        return hit
    try:
        d = ts.date()
        raw = _get(f"historical-candle/{_q(KEY, safe='')}/30minute/{d + _dt.timedelta(days=1)}/{d}")
        best = None
        for c in (raw or {}).get("data", {}).get("candles") or []:
            start = _dt.datetime.fromisoformat(c[0]).astimezone(IST)
            if start + _dt.timedelta(minutes=30) <= ts and (best is None or start > best[0]):
                best = (start, float(c[4]))
        if best and ts - (best[0] + _dt.timedelta(minutes=30)) <= _dt.timedelta(hours=2):
            cache.set(ck, best[1], 3 * 24 * 3600)
            return best[1]
    except Exception as exc:
        logger.debug("GIFT Nifty candles failed: %s", exc)
    return None


def since_close(close_ts):
    """{price, ref, pts, pct, at, at_label, day_chg} — GIFT move since India's close."""
    q = live_quote()
    if not q:
        return None
    # A quote last traded before India's close says nothing about the move
    # since it (22 Oct 2026: a 20 Oct quote stuck in cache read "+1.23%").
    if q.get("at") and q["at"] <= close_ts:
        return None
    ref = price_at(close_ts)
    if not ref:
        return None
    pts = q["price"] - ref
    at = q["at"]
    return {
        "price": round(q["price"], 1), "ref": round(ref, 1), "pts": round(pts, 1),
        "pct": round(pts / ref * 100, 2), "day_chg": q["day_chg"],
        "at": at, "at_label": at.strftime("%a %d %b %H:%M") if at else "",
        "source": f"GIFT Nifty ({q.get('feed', 'Upstox')})",
    }
