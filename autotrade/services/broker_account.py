"""
Live broker account for the Open Trades page: available balance and the
positions actually held at Upstox — including trades placed outside this app.

Why this exists (2026-10-08): a connected user saw neither balance nor broker
positions. The page only listed AutoTrade rows; the margin refresh task ran
only for enabled LIVE profiles; Upstox's funds API is closed 00:00–05:30 IST
(HTTP 423) and those failures could be saved as a ₹0 balance.

Rules:
  * a failed or unavailable funds call never overwrites the stored balance —
    the last known value is shown with its time and the reason;
  * positions are cached briefly per user (Upstox rate limits);
  * read-only — never places or modifies orders (exit actions live in
    services/broker_exit.py).
"""
from __future__ import annotations

import logging

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

POSITIONS_TTL = 15     # seconds
FUNDS_TTL = 60


def _svc(profile):
    from autotrade.services.upstox_orders import UpstoxOrderService

    return UpstoxOrderService(profile.upstox_access_token)


def _reason(resp):
    """Human reason for a failed Upstox call."""
    status = resp.get("http_status")
    msg = str(resp.get("message") or "")
    if status == 401:
        return "token_expired", "Upstox session expired — reconnect Upstox (tokens last one trading day)."
    if status == 423 or "UDAPI100072" in msg:
        return "funds_closed", "Upstox's funds service is closed from 12:00 AM to 5:30 AM IST — showing the last known balance."
    if status == 429:
        return "rate_limited", "Upstox rate limit hit — retrying shortly."
    return "error", "Upstox did not return data right now."


def _pre_open(now=None):
    """Before 09:15 IST on any day: Upstox's start-of-day (BOD) batch may
    still be rebuilding positions/funds and answers with empty/zero data."""
    import pytz

    now = (now or timezone.now()).astimezone(pytz.timezone("Asia/Kolkata"))
    return now.hour * 60 + now.minute < 555


BOD_MESSAGE = ("Upstox is still preparing today's account (start-of-day update) — "
               "it reports empty positions and ₹0 funds until about 9:00 AM. "
               "Showing the last real figures.")


def is_connected(profile):
    return bool(profile and profile.broker == "upstox" and profile.upstox_access_token)


def refresh_funds(profile, force=False):
    """Fetch funds; persist only a genuine value. Returns a funds dict."""
    key = f"broker_funds:{profile.user_id}"
    if not force:
        hit = cache.get(key)
        if hit is not None:
            return hit
    out = {"ok": False, "available": None, "used": None, "code": "", "message": ""}
    try:
        resp = _svc(profile)._get("/user/get-funds-and-margin", {"segment": "SEC"})
    except Exception as exc:  # noqa: BLE001
        logger.warning("funds fetch failed for %s: %s", profile.user_id, exc)
        resp = {"status": "error"}
    eq = ((resp.get("data") or {}).get("equity") or {}) if resp.get("status") == "success" else {}
    all_zero = bool(eq) and not any(float(v or 0) for v in eq.values() if isinstance(v, (int, float)))
    if all_zero and _pre_open():
        # 2026-10-08 05:44: an all-zero BOD reply was saved as a ₹0 balance.
        out["code"], out["message"] = "bod_pending", BOD_MESSAGE
    elif eq.get("available_margin") is not None:
        out.update(ok=True, available=float(eq["available_margin"]), used=float(eq.get("used_margin") or 0))
        profile.margin_available = out["available"]
        profile.margin_refreshed_at = timezone.now()
        profile.save(update_fields=["margin_available", "margin_refreshed_at"])
    else:
        out["code"], out["message"] = _reason(resp)
    cache.set(key, out, FUNDS_TTL if out["ok"] else 30)
    return out


def fetch_positions(profile):
    """Broker positions, newest state, open ones first."""
    key = f"broker_positions:{profile.user_id}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    try:
        resp = _svc(profile)._get("/portfolio/short-term-positions")
    except Exception as exc:  # noqa: BLE001
        logger.warning("positions fetch failed for %s: %s", profile.user_id, exc)
        resp = {"status": "error"}
    if resp.get("status") != "success":
        code, msg = _reason(resp)
        out = {"ok": False, "code": code, "message": msg, "rows": []}
        cache.set(key, out, 10)
        return out

    if not (resp.get("data") or []) and _pre_open():
        out = {"ok": True, "code": "bod_pending", "message": BOD_MESSAGE, "rows": [],
               "open_count": 0, "day_pnl": 0.0, "realised": 0.0, "unrealised": 0.0,
               "fetched_at": timezone.localtime().strftime("%H:%M:%S")}
        cache.set(key, out, 60)
        return out

    rows = []
    for r in resp.get("data") or []:
        qty = int(r.get("quantity") or 0)
        rows.append({
            "symbol": r.get("trading_symbol") or r.get("tradingsymbol") or r.get("instrument_token"),
            "exchange": r.get("exchange") or "",
            "product": {"I": "Intraday", "D": "Delivery/NRML", "CO": "Cover", "MTF": "MTF"}.get(r.get("product"), r.get("product") or ""),
            "qty": qty,
            "is_open": qty != 0,
            "side": "LONG" if qty > 0 else "SHORT" if qty < 0 else "CLOSED",
            "avg_price": float(r.get("average_price") or r.get("buy_price") or 0),
            "buy_price": float(r.get("buy_price") or 0),
            "sell_price": float(r.get("sell_price") or 0),
            "bought": int(r.get("day_buy_quantity") or 0) + int(r.get("overnight_buy_quantity") or 0),
            "sold": int(r.get("day_sell_quantity") or 0) + int(r.get("overnight_sell_quantity") or 0),
            "ltp": float(r.get("last_price") or 0),
            "realised": float(r.get("realised") or 0),
            "unrealised": float(r.get("unrealised") or 0),
            "pnl": float(r.get("pnl") or 0),
            "instrument_key": r.get("instrument_token") or "",
        })
    rows.sort(key=lambda x: (not x["is_open"], -abs(x["pnl"])))
    out = {
        "ok": True, "code": "", "message": "", "rows": rows,
        "open_count": sum(1 for x in rows if x["is_open"]),
        "day_pnl": round(sum(x["pnl"] for x in rows), 2),
        "realised": round(sum(x["realised"] for x in rows), 2),
        "unrealised": round(sum(x["unrealised"] for x in rows), 2),
        "fetched_at": timezone.localtime().strftime("%H:%M:%S"),
    }
    cache.set(key, out, POSITIONS_TTL)
    return out


def fetch_pending_orders(profile):
    """Orders still waiting at Upstox (target / stop-loss / unfilled limits)."""
    from autotrade.services.broker_exit import DONE

    key = f"broker_orders:{profile.user_id}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    try:
        resp = _svc(profile)._get("/order/retrieve-all")
    except Exception:  # noqa: BLE001
        resp = {"status": "error"}
    if resp.get("status") != "success":
        code, msg = _reason(resp)
        out = {"ok": False, "code": code, "message": msg, "rows": []}
    else:
        rows = []
        for o in resp.get("data") or []:
            if str(o.get("status") or "").lower() in DONE:
                continue
            otype = (o.get("order_type") or "").upper()
            side = (o.get("transaction_type") or "").upper()
            rows.append({
                "order_id": o.get("order_id") or "",
                "instrument_key": o.get("instrument_token") or "",
                "symbol": o.get("trading_symbol") or o.get("tradingsymbol") or "",
                "side": side,
                "order_type": otype,
                "kind": ("Stop-loss" if otype in ("SL", "SL-M") else "Target" if otype == "LIMIT" else otype.title())
                        if side == "SELL" else f"Buy {otype.lower()}",
                "qty": int(o.get("pending_quantity") if o.get("pending_quantity") is not None else o.get("quantity") or 0),
                "price": float(o.get("price") or 0),
                "trigger": float(o.get("trigger_price") or 0),
                "status": o.get("status") or "",
                "placed": str(o.get("order_timestamp") or "")[11:16],
            })
        out = {"ok": True, "code": "", "message": "", "rows": rows}
    cache.set(key, out, POSITIONS_TTL)
    return out


def fetch_holdings(profile):
    """Demat holdings (shares/ETFs) — separate from F&O positions."""
    key = f"broker_holdings:{profile.user_id}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    try:
        resp = _svc(profile)._get("/portfolio/long-term-holdings")
    except Exception:  # noqa: BLE001
        resp = {"status": "error"}
    if resp.get("status") != "success":
        code, msg = _reason(resp)
        out = {"ok": False, "code": code, "message": msg, "rows": []}
    else:
        rows = []
        for r in resp.get("data") or []:
            qty = int(r.get("quantity") or 0)
            avg, ltp = float(r.get("average_price") or 0), float(r.get("last_price") or 0)
            rows.append({"symbol": r.get("trading_symbol") or r.get("tradingsymbol") or "", "qty": qty,
                         "avg_price": avg, "ltp": ltp, "value": round(ltp * qty, 2),
                         "pnl": float(r.get("pnl") if r.get("pnl") is not None else (ltp - avg) * qty)})
        rows.sort(key=lambda x: -x["value"])
        out = {"ok": True, "code": "", "message": "", "rows": rows,
               "value": round(sum(x["value"] for x in rows), 2), "pnl": round(sum(x["pnl"] for x in rows), 2)}
    cache.set(key, out, 120)
    return out


def _live_watches(profile, orders):
    """Targets the app watches next to a resting stop; one whose stop is no
    longer waiting (filled / cancelled in the Upstox app) is dropped."""
    from autotrade.services import broker_exit as bx

    w = bx.watches(profile.user_id)
    if not w or not orders.get("ok"):
        return {k: v["target"] for k, v in w.items()}
    waiting = {o["order_id"] for o in orders.get("rows") or []}
    for key, v in list(w.items()):
        if v.get("sl_order_id") not in waiting:
            bx._save_watch(profile.user_id, key, None)
            w.pop(key)
    return {k: v["target"] for k, v in w.items()}


def snapshot(user, force=False):
    """Everything the page's broker card needs, as JSON-safe data."""
    from autotrade.models import AutoTradeProfile

    profile = AutoTradeProfile.objects.filter(user=user).first()
    if not is_connected(profile):
        return {"connected": False}
    if force:
        cache.delete_many([f"broker_positions:{profile.user_id}", f"broker_orders:{profile.user_id}"])
    funds = refresh_funds(profile, force=force)
    orders = fetch_pending_orders(profile)
    last = profile.margin_available
    return {
        "connected": True,
        "broker": "Upstox",
        "funds": {
            **funds,
            "last_known": float(last) if last is not None else None,
            "last_known_at": (
                timezone.localtime(profile.margin_refreshed_at).strftime("%d %b %H:%M")
                if profile.margin_refreshed_at else None
            ),
        },
        "positions": fetch_positions(profile),
        "orders": orders,
        "watches": _live_watches(profile, orders),
        "holdings": fetch_holdings(profile),
    }
