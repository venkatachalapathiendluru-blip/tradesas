"""
Live-signal paywall for the War Room and its JSON feeds.

Anyone could open /marketdata/war-room/ (even logged out) and read every
engine's live signal with entry, stop and targets, so there was nothing left to
sell. Rule now:

  * During market hours, viewers WITHOUT an active plan (anonymous, free,
    expired) see the page and the track record, but live signals are locked:
    no side, strike, entry, stop, targets or premium.
  * Outside market hours everything is history and stays visible.
  * Paid, trial and admin accounts see everything.

The lock is applied to the server-side data (page context and JSON), never just
hidden in CSS, so the values are not in the HTML either. Every masker fails
CLOSED: any error returns the locked version.
"""
from __future__ import annotations

import datetime as _dt
import functools
import json
import logging

logger = logging.getLogger(__name__)

LOCK_MESSAGE = "Live signals are for Pro members. Past signals and results stay visible."


def market_live_now(now=None) -> bool:
    import pytz

    now = now or _dt.datetime.now(pytz.timezone("Asia/Kolkata"))
    mins = now.hour * 60 + now.minute
    return now.weekday() < 5 and 555 <= mins <= 940          # 09:15 - 15:40 IST


def open_signals_exist(index=None) -> bool:
    """True while an unresolved CE/PE signal exists (e.g. the overnight plan, or a
    weekend leftover). Cached 30 s; ignores zombies older than 4 days."""
    from django.core.cache import cache

    key = f"live_lock_open:{(index or 'ALL').upper()}"
    hit = cache.get(key)
    if hit is None:
        try:
            from django.utils import timezone

            from accounts.models import TradeSignal

            qs = TradeSignal.objects.filter(
                outcome="PENDING", direction__in=["CE", "PE"], generated_at__gte=timezone.now() - _dt.timedelta(days=4))
            if index and index.upper() in ("NIFTY", "SENSEX", "BANKNIFTY"):
                qs = qs.filter(index=index.upper())
            hit = qs.exists()
        except Exception:
            hit = True                      # fail closed
        cache.set(key, hit, 30)
    return bool(hit)


def viewer_locked(request, now=None, index=None) -> bool:
    """Unentitled viewer AND (market open OR an unresolved signal exists)."""
    from accounts.telegram_access import is_entitled

    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and is_entitled(user):
        return False
    if market_live_now(now):
        return True
    idx = index or getattr(request, "GET", {}).get("index")
    return open_signals_exist(idx)


# ── cards / rows ─────────────────────────────────────────────────────────────
def lock_card(card: dict) -> dict:
    """An ACTIVE signal card becomes a plain 'waiting' card with no levels."""
    if card.get("status") != "ACTIVE":
        return card
    keep = {k: card.get(k) for k in ("strategy_source", "strategy_label", "lot", "win_rate", "win_rate_count", "avg_pnl")}
    keep.update(status="WAIT", wait_reason="A live signal is active — available to Pro members", checked_at=card.get("checked_at", ""), locked=True)
    return keep


def lock_cards(cards):
    return [lock_card(c) for c in (cards or [])]


def lock_recent(rows):
    """Past results stay; signals still open are withheld."""
    return [r for r in (rows or []) if str(r.get("outcome", "")).upper() != "PENDING"]


# ── JSON payloads ────────────────────────────────────────────────────────────
_STATE_HERO_NONE = (
    "strike", "entry_lo", "entry_hi", "stop_loss", "target1", "target2", "premium", "trade_side", "trade_action",
    "ai_coach", "lot_risk", "lot_t1", "lot_t2", "capital_needed", "rr", "latest_signal", "quality_grade",
)


def _lock_state(d: dict) -> dict:
    d = dict(d)
    for k in _STATE_HERO_NONE:
        if k in d:
            d[k] = None
    d.update(has_signal=False, direction="WAIT", conditions=[], conditions_met=0, setup_gate=False,
             latest_by_strategy={}, no_trade_reason=LOCK_MESSAGE, locked=True)
    d["signal_cards"] = lock_cards(d.get("signal_cards"))
    d["recent_signals"] = lock_recent(d.get("recent_signals"))
    d["post_market"] = lock_recent(d.get("post_market")) if isinstance(d.get("post_market"), list) else d.get("post_market")
    return d


def _lock_live_setup(d: dict) -> dict:
    d = dict(d)
    for k in ("entry_lo", "entry_hi", "sl", "t1", "t2"):
        if k in d:
            d[k] = None
    d["direction"] = "WAIT"
    d["locked"] = True
    return d


def _lock_night_plan(d: dict) -> dict:
    d = dict(d)
    plan = dict(d.get("plan") or {})
    plan.update(trade=None, trade_permission="LOCKED", signal_details=None, wait_reason=LOCK_MESSAGE)
    d["plan"] = plan
    # yesterday's plan is today's still-open overnight signal: only settled predictions stay visible
    d["last_predictions"] = [p for p in (d.get("last_predictions") or []) if str(p.get("outcome") or "").upper() not in ("", "PENDING")]
    d["locked"] = True
    return d


def _lock_sniper(d: dict) -> dict:
    d = dict(d)
    d.update(signal=None, trade_plan=None, trigger_reason=LOCK_MESSAGE, locked=True)
    return d


def _lock_news_predict(d: dict) -> dict:
    d = dict(d)
    d.update(option="LOCKED", option_label="Pro", setup="", locked=True)
    return d


_MASKERS = {
    "state": _lock_state,
    "live_setup": _lock_live_setup,
    "night_plan": _lock_night_plan,
    "sniper": _lock_sniper,
    "news_predict": _lock_news_predict,
}


def locked_json(kind: str):
    """Decorator for JSON views: masks the payload for locked viewers, fail-closed."""
    masker = _MASKERS[kind]

    def deco(view):
        @functools.wraps(view)
        def wrapper(request, *args, **kwargs):
            resp = view(request, *args, **kwargs)
            try:
                if getattr(resp, "status_code", 200) != 200 or not hasattr(resp, "content"):
                    return resp
                if not viewer_locked(request):
                    return resp
                from django.http import JsonResponse

                return JsonResponse(masker(json.loads(resp.content)))
            except Exception:
                logger.exception("live lock masker failed (%s) - returning locked response", kind)
                from django.http import JsonResponse

                return JsonResponse({"locked": True, "has_signal": False, "message": LOCK_MESSAGE})
        return wrapper
    return deco


# ── server-rendered page ─────────────────────────────────────────────────────
def lock_page_context(ctx: dict) -> dict:
    ctx = dict(ctx)
    try:
        decision = dict(ctx.get("decision") or {})
        decision.update(short_term_trade=None, action_code="WAIT")
        ctx.update(
            decision=decision, buyer_setup=None, next_week_trade=None, other_active_signals=[],
            expert_plan={}, top_buys=[],
            signal_cards=lock_cards(ctx.get("signal_cards")),
            recent_signals=lock_recent(ctx.get("recent_signals")),
            live_locked=True, live_lock_message=LOCK_MESSAGE,
        )
        wnp = ctx.get("wr_news_predict")
        if isinstance(wnp, dict):
            ctx["wr_news_predict"] = _lock_news_predict(wnp)
    except Exception:
        logger.exception("live lock page masker failed - dropping the whole context")
        ctx = {"active_nav": ctx.get("active_nav"), "index": ctx.get("index"), "live_locked": True, "live_lock_message": LOCK_MESSAGE}
    return ctx
