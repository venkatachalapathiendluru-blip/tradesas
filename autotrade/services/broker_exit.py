"""
Exit orders for positions held at Upstox — including trades placed in the
Upstox app — from the Open Trades page: set a target, set a stop-loss, exit
now, cancel a pending exit.

Why this exists (2026-10-22): the broker card was read-only, so a manual
position (NIFTY 23050 CE ×260) could only be protected from the Upstox app.
A test exit the same morning showed the real danger: a forgotten LIMIT SELL
@261 was still open on ITC — a market exit on top of it would have left the
account SHORT once the limit filled.

Safety rules (enforced here, not in the page):
  * every action re-reads the position and orders from Upstox (no cache);
  * long positions only, full held quantity, the position's own product;
  * pending SELL quantity may never exceed the held quantity. Upstox has no
    OCO for a target + stop on the same lots (both could fill → sold twice),
    so "both" = the STOP rests at Upstox (protects even if this computer,
    Celery or the proxy is down) and the app WATCHES the target: when the
    price reaches it, the same stop order is modified into a market sell —
    still one order, never two;
  * "Change" modifies the waiting order in place (no gap, no duplicate);
  * a target must be above the live price, a stop below it (otherwise it
    fills at once — that's "Exit now");
  * "Exit now" first cancels every pending SELL on the contract, confirms the
    cancels, and only then sends the market SELL. A failed cancel aborts.
  * an UNCLEAR broker reply (timeout, 5xx, success without an order id) is
    not a refusal: the order may exist. Nothing is put back or re-sent, and
    the contract is held until that order's own tag is listed in the Upstox
    order book (or the close). (Live-readiness audit B1, 24 Oct 2026.)
  * before ANY new SELL (target, stop, exit, swap, put-back, watched-target
    fallback) ``_sell_guard`` re-reads the book and the position and refuses
    unless they agree: no unclear order held on the contract, every SELL
    this tool placed today is listed in the book, the position's
    ``day_sell_quantity`` already counts every SELL fill the book shows (a
    stale positions reply — e.g. a target that filled just before "Exit
    now" cancelled it — would otherwise sell the lots twice), and the new
    quantity fits beside the SELLs still pending. If the quantity can't be
    established, nothing is sent. Cancel and the watched-target fire honour
    the same hold. (rev5, 24 Oct 2026.)
  * the hold lives in the shared cache, which silently returns nothing when
    Redis is down (IGNORE_EXCEPTIONS) — so every SELL first proves the cache
    can store and read a value, and refuses otherwise; a hold that can't be
    read back after an unclear reply raises a safety alert. Every step that
    can leave a position without a stop (stop cancelled, then an unclear or
    aborted SELL) raises a safety alert with recovery steps
    (services.safety_alerts). (24 Oct 2026.)
"""
from __future__ import annotations

import logging
import math
import time

from django.core.cache import cache

logger = logging.getLogger(__name__)

TICK = 0.05
STOP_LIMIT_GAP_PCT = 5.0   # SL order's limit sits this far below its trigger
DONE = {"complete", "cancelled", "rejected"}


class ExitError(Exception):
    """Refusal with a message the page can show as-is."""


class ExitUncertain(Exception):
    """Upstox gave no clear reply — the order may exist. Deliberately NOT an
    ExitError, so no "put it back" / fallback branch runs after it."""


UNCLEAR_MSG = ("Upstox did not confirm whether the order was placed — it may exist. Check the Upstox "
               "app; nothing more is sent on this contract until that order shows in the order book.")


def _tick_down(v):
    return round(math.floor(round(v / TICK, 6)) * TICK, 2)


def _tick_up(v):
    return round(math.ceil(round(v / TICK, 6)) * TICK, 2)


def _friendly(resp):
    msg = str(resp.get("message") or resp.get("errors") or resp)
    if "proxy" in msg.lower():
        return ("Order route is down (static-IP proxy unreachable) — nothing was sent. "
                "Run scripts/upstox_proxy_allow_ip.sh, then try again.")
    if resp.get("http_status") == 401:
        return "Upstox session expired — reconnect Upstox, then try again."
    return f"Upstox refused the order: {msg[:300]}"


def _svc(profile):
    from autotrade.services.upstox_orders import UpstoxOrderService

    if not (profile and profile.broker == "upstox" and profile.upstox_access_token):
        raise ExitError("Upstox is not connected.")
    return UpstoxOrderService(profile.upstox_access_token)


def _forget_cache(profile):
    cache.delete(f"broker_positions:{profile.user_id}")
    cache.delete(f"broker_orders:{profile.user_id}")


def _position(svc, key):
    resp = svc._get("/portfolio/short-term-positions")
    if resp.get("status") != "success":
        raise ExitError(_friendly(resp))
    pos = next((p for p in resp.get("data") or [] if p.get("instrument_token") == key), None)
    if not pos or int(pos.get("quantity") or 0) <= 0:
        raise ExitError("No open long position in this contract at Upstox.")
    return pos


def _orders(svc):
    resp = svc._get("/order/retrieve-all")
    if resp.get("status") != "success":
        raise ExitError(_friendly(resp))
    return resp.get("data") or []


def pending_sells(orders, key):
    return [o for o in orders
            if o.get("instrument_token") == key and o.get("transaction_type") == "SELL"
            and str(o.get("status") or "").lower() not in DONE]


def _pending_qty(o):
    return int(o.get("pending_quantity") if o.get("pending_quantity") is not None else o.get("quantity") or 0)


def _is_stop(o):
    return (o.get("order_type") or "").upper() in ("SL", "SL-M")


def _only_order(pos, orders, key):
    """The single waiting exit order covering the whole position, or None.
    Anything else (several, partial) is refused — the user sorts it in Upstox."""
    pend = pending_sells(orders, key)
    if not pend:
        return None
    if len(pend) == 1 and _pending_qty(pend[0]) == int(pos["quantity"]):
        return pend[0]
    raise ExitError("This position has several or partial sell orders waiting — sort them out in the "
                    "Upstox app first, so the same lots can never be sold twice.")


def _ltp(svc, key, pos=None):
    resp = svc._get("/market-quote/ltp", {"instrument_key": key})
    for v in ((resp.get("data") or {}).values() if resp.get("status") == "success" else []):
        if v.get("instrument_token") == key and v.get("last_price"):
            return float(v["last_price"])
    return float((pos or {}).get("last_price") or 0) or None


def _modify(svc, o, order_type, price=0.0, trigger=0.0):
    from autotrade.services.order_outcome import UNKNOWN, classify_exception, classify_http
    from autotrade.services.upstox_orders import BASE, _session

    try:
        r = _session().put(f"{BASE}/order/modify", headers=svc.headers, timeout=10, json={
            "order_id": o["order_id"], "quantity": int(o.get("quantity") or _pending_qty(o)),
            "validity": "DAY", "price": price, "order_type": order_type,
            "trigger_price": trigger, "disclosed_quantity": 0,
        })
        try:
            resp = r.json() if r.content else {}
        except ValueError:
            resp = {"status": "error", "message": "unreadable broker reply", "outcome": UNKNOWN}
        if r.status_code >= 400:
            resp = {"status": "error", "http_status": r.status_code, "message": f"HTTP {r.status_code}: {resp}",
                    "outcome": classify_http(r.status_code)}
    except Exception as exc:  # noqa: BLE001
        resp = {"status": "error", "message": str(exc), "outcome": classify_exception(exc)}
    if resp.get("status") != "success":
        if resp.get("outcome") == UNKNOWN:
            # The modify may have been applied (e.g. the stop is now MARKET):
            # no cancel + market fallback on top of it.
            raise ExitUncertain(UNCLEAR_MSG)
        raise ExitError(_friendly(resp))


def _stop_limit(trigger):
    return max(TICK, _tick_down(trigger * (1 - STOP_LIMIT_GAP_PCT / 100)))


# ── watched targets (target alongside a resting stop) ──────────────────────
# Kept in the shared cache until the close — the stop order itself is DAY
# too. Redis lost ⇒ only the target is lost; the stop still protects.
WATCH_USERS = "bx_watch:users"


def _watch_key(uid):
    return f"bx_watch:{uid}"


def _ttl_to_close():
    import pytz
    from django.utils import timezone

    now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    close = now.replace(hour=15, minute=35, second=0, microsecond=0)
    return max(60, int((close - now).total_seconds()))


def watches(user_id):
    return cache.get(_watch_key(user_id)) or {}


def _save_watch(uid, key, value):
    w = watches(uid)
    if value is None:
        w.pop(key, None)
    else:
        w[key] = value
    ttl = _ttl_to_close()
    cache.set(_watch_key(uid), w, ttl)
    users = set(cache.get(WATCH_USERS) or [])
    users = users | {uid} if w else users - {uid}
    cache.set(WATCH_USERS, sorted(users), ttl)


def _unclear_key(uid, key):
    return f"bx_unclear:{uid}:{key}"


def _new_tag():
    # Per-order tag so a lost reply can be found in the order book. Short:
    # Upstox documents no tag length limit (unverified), same as order_tag.
    return f"TAM{time.time_ns() // 1_000 % 10**14}"


def _check_unclear(svc, profile, key):
    """Refuse while an earlier unclear order on this contract is not listed."""
    tag = cache.get(_unclear_key(profile.user_id, key))
    if not tag:
        return
    if any(o.get("tag") == tag for o in _orders(svc)):
        cache.delete(_unclear_key(profile.user_id, key))   # the book now shows it
        return
    raise ExitError("An earlier order on this contract got no clear reply from Upstox and is not in the "
                    "order book yet — check the Upstox app. Nothing more is sent on this contract until "
                    "it shows (or after today's close).")


def _sent_key(uid, key):
    return f"bx_sent:{uid}:{key}"


def _int_field(row, name):
    try:
        v = row[name]
        if v is None or isinstance(v, bool) or int(v) != float(v) or int(v) < 0:
            raise ValueError
        return int(v)
    except (KeyError, TypeError, ValueError):
        return None


def _cache_works() -> bool:
    probe = f"bx_probe:{time.time_ns()}"
    try:
        cache.set(probe, 1, 30)
        ok = cache.get(probe) == 1
        cache.delete(probe)
        return ok
    except Exception:  # noqa: BLE001
        return False


def _alert(profile, key, what):
    from autotrade.services.safety_alerts import RECOVERY_STOP, safety_alert

    safety_alert(
        f"bx:{profile.user_id}:{key}:{what[:40]}",
        f"Upstox position {key} (user {profile.user_id}): {what}. The position may have NO working "
        "stop-loss. " + RECOVERY_STOP.format(tag="TAM…"),
        user=getattr(profile, "user", None),
    )


def _sell_guard(svc, profile, key):
    """(position, orders, room) for a new SELL on this contract — read fresh
    from Upstox — or ExitError. ``room`` = held quantity minus SELLs still
    pending. Refuses whenever the remaining quantity can't be established."""
    if not _cache_works():
        raise ExitError("The app's order-safety store (Redis) is not reachable, so an earlier unclear order "
                        "can't be ruled out — nothing sent. Use the Upstox app, or try again shortly.")
    _check_unclear(svc, profile, key)
    orders = _orders(svc)
    listed = {str(o.get("order_id") or "") for o in orders}
    missing = [oid for oid in cache.get(_sent_key(profile.user_id, key)) or [] if oid not in listed]
    if missing:
        raise ExitError(f"Order {', '.join(missing)} sent from here is not in the Upstox order book yet — "
                        "nothing more is sent on this contract until it shows. Refresh in a moment.")
    pos = _position(svc, key)
    sold_in_book = 0
    for o in orders:
        if o.get("instrument_token") != key or o.get("transaction_type") != "SELL":
            continue
        f = _int_field(o, "filled_quantity")
        if f is None:
            raise ExitError("A sell order's filled quantity can't be read from Upstox — nothing sent, so "
                            "the same lots can never be sold twice. Check the Upstox app.")
        sold_in_book += f
    sold_in_pos = _int_field(pos, "day_sell_quantity")
    if sold_in_pos is None:
        raise ExitError("Upstox's position doesn't show today's sold quantity — nothing sent, because the "
                        "lots still held can't be confirmed. Check the Upstox app.")
    if sold_in_book > sold_in_pos:
        logger.critical("broker_exit STALE positions user=%s key=%s book_sold=%s pos_sold=%s — SELL refused",
                        profile.user_id, key, sold_in_book, sold_in_pos)
        raise ExitError(f"Upstox's position hasn't caught up with sells that already filled ({sold_in_book} "
                        f"sold per the order book, {sold_in_pos} per the position) — NOT sending another "
                        "sell. Refresh in a moment.")
    held = _int_field(pos, "quantity") or 0
    room = held - sum(_pending_qty(o) for o in pending_sells(orders, key))
    return pos, orders, room


def _fits(qty, room):
    if qty <= 0 or qty > room:
        raise ExitError(f"Selling {qty} would exceed the {max(room, 0)} lots not already covered by a "
                        "waiting sell order — nothing sent.")


def _place(svc, key, qty, product, order_type, price=0.0, trigger=0.0, tag=None, user_id=None):
    from autotrade.services.order_outcome import UNKNOWN, classify_reply

    tag = tag or _new_tag()
    resp = svc._post("/order/place", {
        "quantity": qty, "product": product, "validity": "DAY",
        "price": price, "trigger_price": trigger, "tag": tag,
        "instrument_token": key, "order_type": order_type,
        "transaction_type": "SELL", "disclosed_quantity": 0, "is_amo": False,
    })
    oid, outcome = classify_reply(resp)
    if not oid:
        if outcome == UNKNOWN:
            if user_id is not None:
                cache.set(_unclear_key(user_id, key), tag, _ttl_to_close())
                if cache.get(_unclear_key(user_id, key)) != tag:
                    from autotrade.services.safety_alerts import safety_alert

                    safety_alert(f"bx_hold_lost:{user_id}:{key}",
                                 f"Unclear {order_type} SELL {tag} on {key} (user {user_id}) and the safety hold "
                                 "could NOT be stored — the app may allow another SELL. Do not use the app's "
                                 "exit buttons on this contract; check the order in the Upstox app.")
            logger.critical("broker_exit UNCLEAR %s SELL user=%s key=%s qty=%s tag=%s: %s",
                            order_type, user_id, key, qty, tag, str(resp.get("message") or resp)[:200])
            raise ExitUncertain(UNCLEAR_MSG)
        raise ExitError(_friendly(resp))
    if user_id is not None:
        sent = cache.get(_sent_key(user_id, key)) or []
        cache.set(_sent_key(user_id, key), (sent + [str(oid)])[-50:], _ttl_to_close())
    return oid


def _order_state(svc, oid, wait_s=3.0):
    """Poll the order until it leaves a transient state (or time runs out)."""
    deadline = time.monotonic() + wait_s
    o = {}
    while True:
        o = next((x for x in _orders(svc) if x.get("order_id") == oid), {}) or {}
        st = str(o.get("status") or "").lower()
        if st in DONE or st in ("open", "trigger pending") or time.monotonic() >= deadline:
            return o
        time.sleep(0.5)


def _result(o, oid, text):
    return {"ok": True, "order_id": oid, "status": o.get("status") or "sent",
            "status_message": o.get("status_message") or "", "message": text,
            "avg_price": o.get("average_price")}


def set_target(profile, key, price):
    svc = _svc(profile)
    pos, orders, room = _sell_guard(svc, profile, key)
    ltp = _ltp(svc, key, pos)
    price = _tick_up(float(price))
    if ltp and price <= ltp:
        raise ExitError(f"Target ₹{price:.2f} is not above the live price ₹{ltp:.2f} — it would sell "
                        "immediately. Use Exit now instead.")
    existing = _only_order(pos, orders, key)
    qty = int(pos["quantity"])
    if existing and not _is_stop(existing):
        raise ExitError("A target order is already waiting — use Change to move it.")
    if existing:   # a stop rests at Upstox → the app watches the target
        if price <= float(existing.get("trigger_price") or 0):
            raise ExitError("Target must be above your stop-loss.")
        _save_watch(profile.user_id, key, {"target": price, "sl_order_id": existing["order_id"], "qty": qty})
        _forget_cache(profile)
        logger.info("broker_exit watch-target user=%s key=%s target=%s sl=%s",
                    profile.user_id, key, price, existing["order_id"])
        return {"ok": True, "order_id": existing["order_id"], "status": "watching",
                "message": f"Target ₹{price:.2f} saved. Your stop-loss stays at Upstox; when the price "
                           f"reaches ₹{price:.2f} the app turns that stop into a market sell of {qty}."}
    _fits(qty, room)
    oid = _place(svc, key, qty, pos.get("product") or "D", "LIMIT", price=price, user_id=profile.user_id)
    _forget_cache(profile)
    logger.info("broker_exit target user=%s key=%s qty=%s price=%s oid=%s",
                profile.user_id, key, qty, price, oid)
    o = _order_state(svc, oid)
    return _result(o, oid, f"Target set: sell {qty} at ₹{price:.2f} (valid today).")


def set_stop(profile, key, trigger):
    svc = _svc(profile)
    pos, orders, room = _sell_guard(svc, profile, key)
    ltp = _ltp(svc, key, pos)
    trigger = _tick_down(float(trigger))
    if trigger <= 0:
        raise ExitError("Stop-loss must be above ₹0.")
    if ltp and trigger >= ltp:
        raise ExitError(f"Stop ₹{trigger:.2f} is not below the live price ₹{ltp:.2f} — it would sell "
                        "immediately. Use Exit now instead.")
    limit = _stop_limit(trigger)
    existing = _only_order(pos, orders, key)
    qty = int(pos["quantity"])
    product = pos.get("product") or "D"
    if existing and _is_stop(existing):
        raise ExitError("A stop-loss is already waiting — use Change to move it.")
    target = None
    if existing:
        # Target LIMIT resting → swap it for the stop and watch the target.
        # Gap of about a second with no order; if the stop can't be placed the
        # target is put back, so the position never ends up with neither.
        target = float(existing.get("price") or 0)
        if trigger >= target:
            raise ExitError("Stop-loss must be below your target.")
        _cancel_confirmed(svc, existing["order_id"])
        # The target may have (part-)filled before the cancel: size from a
        # fresh, consistent read, never from the quantity read before.
        pos, _orders_now, room = _sell_guard(svc, profile, key)
        qty = int(pos["quantity"])
        _fits(qty, room)
        try:
            oid = _place(svc, key, qty, product, "SL", price=limit, trigger=trigger, user_id=profile.user_id)
        except ExitUncertain:
            _alert(profile, key, "target was cancelled to set a stop and the stop order got no clear reply")
            raise
        except ExitError as exc:
            # A definite refusal only (an unclear reply is ExitUncertain and
            # puts nothing back). The put-back passes the same guard.
            try:
                _pos2, _o2, room2 = _sell_guard(svc, profile, key)
                _fits(int(_pos2["quantity"]), room2)
                _place(svc, key, int(_pos2["quantity"]), product, "LIMIT", price=target, user_id=profile.user_id)
                back = "Your target order was put back."
            except ExitError as exc2:
                back = f"Your target order could NOT be put back ({exc2}) — set it again now."
                logger.error("broker_exit stop-swap lost target user=%s key=%s", profile.user_id, key)
            raise ExitError(f"{exc} {back}")
        _save_watch(profile.user_id, key, {"target": target, "sl_order_id": oid, "qty": qty})
    else:
        _fits(qty, room)
        oid = _place(svc, key, qty, product, "SL", price=limit, trigger=trigger, user_id=profile.user_id)
    _forget_cache(profile)
    logger.info("broker_exit stop user=%s key=%s qty=%s trigger=%s limit=%s oid=%s target=%s",
                profile.user_id, key, qty, trigger, limit, oid, target)
    o = _order_state(svc, oid)
    text = (f"Stop-loss set: if price falls to ₹{trigger:.2f}, sell {qty} "
            f"(no lower than ₹{limit:.2f}). Valid today.")
    if target:
        text += f" Your ₹{target:.2f} target is now watched by the app."
    return _result(o, oid, text)


def modify(profile, key, order_id, price):
    """Change a waiting target (limit price) or stop (trigger) in place."""
    svc = _svc(profile)
    _check_unclear(svc, profile, key)
    pos = _position(svc, key)
    o = next((x for x in pending_sells(_orders(svc), key) if x.get("order_id") == order_id), None)
    if not o:
        raise ExitError("That order is no longer waiting — refresh.")
    ltp = _ltp(svc, key, pos)
    if _is_stop(o):
        trigger = _tick_down(float(price))
        if trigger <= 0 or (ltp and trigger >= ltp):
            raise ExitError(f"Stop must be above ₹0 and below the live price ₹{ltp:.2f}.")
        w = watches(profile.user_id).get(key)
        if w and trigger >= w["target"]:
            raise ExitError("Stop-loss must be below your target.")
        limit = _stop_limit(trigger)
        _modify(svc, o, "SL", price=limit, trigger=trigger)
        text = f"Stop-loss moved to ₹{trigger:.2f} (fills no lower than ₹{limit:.2f})."
    else:
        new = _tick_up(float(price))
        if ltp and new <= ltp:
            raise ExitError(f"Target must be above the live price ₹{ltp:.2f} — otherwise use Exit now.")
        _modify(svc, o, "LIMIT", price=new)
        text = f"Target moved to ₹{new:.2f}."
    _forget_cache(profile)
    logger.info("broker_exit modify user=%s key=%s oid=%s price=%s", profile.user_id, key, order_id, price)
    return {"ok": True, "order_id": order_id, "status": "modified", "message": text}


def unwatch(profile, key):
    _save_watch(profile.user_id, key, None)
    _forget_cache(profile)
    return {"ok": True, "status": "removed", "message": "Target removed. Your stop-loss stays at Upstox."}


def _cancel_confirmed(svc, order_id):
    resp = svc.cancel_order(order_id)
    if resp.get("status") != "success":
        raise ExitError(_friendly(resp))
    o = _order_state(svc, order_id)
    if str(o.get("status") or "").lower() != "cancelled":
        raise ExitError(f"Cancel sent but Upstox still shows '{o.get('status')}'. Refresh in a moment.")


def cancel(profile, key, order_id):
    svc = _svc(profile)
    _check_unclear(svc, profile, key)
    mine = next((o for o in pending_sells(_orders(svc), key) if o.get("order_id") == order_id), None)
    if not mine:
        raise ExitError("That order is no longer pending.")
    _cancel_confirmed(svc, order_id)
    _forget_cache(profile)
    logger.info("broker_exit cancel user=%s key=%s oid=%s", profile.user_id, key, order_id)
    text = "Order cancelled."
    w = watches(profile.user_id).get(key)
    if w and w.get("sl_order_id") == order_id:
        _save_watch(profile.user_id, key, None)
        try:   # the stop carried the watched target — keep the target as a real order
            pos, _orders_now, room = _sell_guard(svc, profile, key)
            _fits(int(pos["quantity"]), room)
            _place(svc, key, int(pos["quantity"]), pos.get("product") or "D", "LIMIT", price=w["target"],
                   user_id=profile.user_id)
            text = f"Stop-loss cancelled. Your ₹{w['target']:.2f} target is now a normal Upstox order."
        except ExitError as exc:
            text = f"Stop-loss cancelled, but the ₹{w['target']:.2f} target could not be placed: {exc}"
    return {"ok": True, "order_id": order_id, "status": "cancelled", "message": text}


def exit_now(profile, key):
    svc = _svc(profile)
    _pos, orders, _room = _sell_guard(svc, profile, key)
    for o in pending_sells(orders, key):
        resp = svc.cancel_order(o["order_id"])
        if resp.get("status") != "success":
            raise ExitError("Could not cancel the waiting sell order — NOT exiting, to avoid selling "
                            f"twice. {_friendly(resp)}")
    if pending_sells(_orders(svc), key):
        time.sleep(1.0)
        left = pending_sells(_orders(svc), key)
        if left:
            raise ExitError("A waiting sell order is still not cancelled — NOT exiting, to avoid "
                            "selling twice. Try again in a moment.")
    # Quantity may have changed meanwhile (a cancelled order may have filled
    # first): only a consistent fresh read sizes the market sell.
    pos, _orders_now, room = _sell_guard(svc, profile, key)
    qty = int(pos["quantity"])
    _fits(qty, room)
    _save_watch(profile.user_id, key, None)
    try:
        oid = _place(svc, key, qty, pos.get("product") or "D", "MARKET", user_id=profile.user_id)
    except ExitUncertain:
        _alert(profile, key, "Exit now: waiting sell orders were cancelled and the market SELL got no clear reply")
        raise
    _forget_cache(profile)
    logger.info("broker_exit market user=%s key=%s qty=%s oid=%s", profile.user_id, key, qty, oid)
    o = _order_state(svc, oid)
    st = str(o.get("status") or "").lower()
    if st == "complete":
        text = f"Exited: sold {qty} at ₹{float(o.get('average_price') or 0):.2f}."
    elif st == "rejected":
        raise ExitError(f"Upstox rejected the exit: {o.get('status_message') or 'no reason given'}")
    else:
        text = f"Exit sent for {qty} (status: {o.get('status') or 'sent'}). Check again in a moment."
    return _result(o, oid, text)


def _fire(profile, key, w, ltp):
    """Target reached: turn the resting stop into a market sell (same order).
    Fallback if Upstox refuses the modify: cancel (confirmed) → market sell;
    if that sell fails, the stop is put back."""
    svc = _svc(profile)
    _check_unclear(svc, profile, key)   # an unclear SELL may exist: the stop stays a stop
    sl = next((o for o in pending_sells(_orders(svc), key) if o.get("order_id") == w["sl_order_id"]), None)
    if not sl:   # stop already filled or cancelled in the Upstox app
        _save_watch(profile.user_id, key, None)
        return "stop gone"
    try:
        _modify(svc, sl, "MARKET")
        how = "modify"
    except ExitError as exc:
        logger.warning("broker_exit target modify refused (%s) — cancel + market", exc)
        _sell_guard(svc, profile, key)       # books must agree BEFORE the stop is cancelled
        _cancel_confirmed(svc, sl["order_id"])
        try:
            pos, _orders_now, room = _sell_guard(svc, profile, key)
            _fits(int(pos["quantity"]), room)
        except ExitError:
            # Quantity can't be established: no market sell AND no blind
            # stop re-place. The stop is cancelled — say so loudly.
            logger.critical("broker_exit target fallback ABORTED user=%s key=%s: stop %s cancelled, "
                            "remaining quantity unknown — position may be UNPROTECTED", profile.user_id,
                            key, sl["order_id"])
            _save_watch(profile.user_id, key, None)
            _alert(profile, key, "target reached: the stop was cancelled but the remaining quantity could not "
                                 "be confirmed, so no market SELL was sent")
            raise
        try:
            _place(svc, key, int(pos["quantity"]), pos.get("product") or "D", "MARKET", user_id=profile.user_id)
        except ExitUncertain:
            logger.critical("broker_exit target market sell UNCLEAR user=%s key=%s: stop %s cancelled — "
                            "contract held; position may be UNPROTECTED until confirmed", profile.user_id,
                            key, sl["order_id"])
            _save_watch(profile.user_id, key, None)
            _alert(profile, key, "target reached: the stop was cancelled and the market SELL got no clear reply")
            raise
        except ExitError:
            # Definite refusal: put the stop back, through the same guard.
            try:
                pos, _orders_now, room = _sell_guard(svc, profile, key)
                _fits(int(pos["quantity"]), room)
                _place(svc, key, int(pos["quantity"]), pos.get("product") or "D", "SL",
                       price=float(sl.get("price") or 0), trigger=float(sl.get("trigger_price") or 0),
                       user_id=profile.user_id)
            except (ExitError, ExitUncertain) as exc2:
                _alert(profile, key, f"target reached: market SELL refused and the stop could not be put back ({exc2})")
            raise
        how = "cancel+market"
    _save_watch(profile.user_id, key, None)
    _forget_cache(profile)
    logger.info("broker_exit target HIT user=%s key=%s target=%s ltp=%s via=%s",
                profile.user_id, key, w["target"], ltp, how)
    return "fired"


def check_watched_targets():
    """Called every second from fast_exit_check. Cheap when nothing is watched."""
    users = cache.get(WATCH_USERS) or []
    if not users:
        return 0
    from autotrade.models import AutoTradeProfile

    fired = 0
    for profile in AutoTradeProfile.objects.filter(user_id__in=users):
        for key, w in list(watches(profile.user_id).items()):
            try:
                svc = _svc(profile)
                ltp = _ltp(svc, key)
                if not ltp or ltp < w["target"]:
                    continue
                if not cache.add(f"bx_fire:{profile.user_id}:{key}", 1, 30):
                    continue
                if _fire(profile, key, w, ltp) == "fired":
                    fired += 1
            except Exception as exc:  # noqa: BLE001 - never break the exit loop
                logger.error("broker_exit watch %s/%s failed: %s", profile.user_id, key, exc)
    return fired
