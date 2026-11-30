"""
Telegram bot service for TradeAssist.

Bot: @Venkat1996_bot
Commands:
  /start       → register + welcome + index selection keyboard
  /subscribe   → choose indices (NIFTY / SENSEX)
  /my          → show current subscriptions
  /nifty       → NIFTY live status
  /sensex      → SENSEX live status
  /status      → live status for all subscribed indices
  /setup       → today's F&O setup for subscribed indices
  /alert       → generate new trade alert
  /chain       → ATM±3 option chain snapshot
  /help        → command list

Auto-notifications (filtered to each user's subscribed indices):
  • BUY signal fired         → entry range, targets, SL
  • Stop loss hit            → exit immediately
  • Target 1 hit             → book 50%, trail SL
  • Target 2 hit             → exit full
  • Market open 9:15 AM      → morning setup
  • ATM IV spikes above 22   → danger warning
"""

import logging
import os
import threading
import time
import datetime

import requests as _req
from optionchain import vix as _vixmod

logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"
POLL_TIMEOUT = 20

VALID_INDICES = {"NIFTY", "SENSEX"}

# ── In-memory state ────────────────────────────────────────────────────────────
_chat_prefs: dict = {}  # chat_id (str) → set of subscribed indices
_prefs_lock = threading.Lock()
_prefs_loaded = False
_last_update_id = 0


# ── Core send functions ────────────────────────────────────────────────────────


def _pts(entry, level):
    """'+55 pts' from entry to level (accounts.signal_pnl); '—' when unknown."""
    from accounts.signal_pnl import fmt_points, points

    try:
        return fmt_points(points(float(entry or 0), float(level or 0))) or "—"
    except (TypeError, ValueError):
        return "—"

def _vix_txt(payload):
    """VIX for a message: the current reading to 1 dp, else 'N/A' — a 0 or a
    stale value is never sent as today's VIX (optionchain/vix.py)."""
    try:
        f = _vixmod.display_fields(_vixmod.from_payload(payload))
        return _vixmod.format_value(f["vix"], f["vix_status"], 1)
    except Exception:
        return "N/A"

def send(chat_id, text: str, parse_mode: str = "HTML") -> bool:
    """Send one message. Never raises.

    * legacy ``parse_mode="Markdown"`` callers are converted to safe HTML (the
      Telegram Markdown parser rejects any stray _ * ` in dynamic text);
    * HTTP 400 on HTML -> resent as plain text instead of dropping the alert;
    * HTTP 429 -> waits the advised time (max 5 s) and retries;
    * HTTP 403 (user blocked the bot) -> chat is skipped for a day.
    """
    if not BOT_TOKEN:
        return False
    from accounts import telegram_access as _acc
    from accounts import telegram_format as _fmt

    if _acc.is_blocked(chat_id):
        return False
    if parse_mode == "Markdown":
        text, parse_mode = _fmt.markdown_to_html(text), "HTML"
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    for _ in range(3):
        try:
            r = _req.post(f"{API_BASE}/sendMessage", json=payload, timeout=8)
        except Exception as e:
            logger.warning("Telegram send failed: %s", e)
            return False
        if r.status_code == 200:
            return True
        try:
            body = r.json()
        except Exception:
            body = {}
        desc = str(body.get("description", ""))
        if r.status_code == 429:
            time.sleep(min(float((body.get("parameters") or {}).get("retry_after", 1)), 5))
            continue
        if r.status_code == 403:
            _acc.mark_blocked(chat_id)
            logger.warning("Telegram chat %s blocked the bot - paused for 24h", chat_id)
            return False
        if r.status_code == 400 and payload.get("parse_mode") and "parse" in desc.lower():
            payload = {"chat_id": chat_id, "text": _fmt.strip_tags(text), "disable_web_page_preview": True}
            continue
        logger.warning("Telegram send rejected for %s: HTTP %s %s", chat_id, r.status_code, desc[:120])
        return False
    return False


def _send_keyboard(
    chat_id, text: str, keyboard: dict, parse_mode: str = "HTML"
) -> dict:
    if not BOT_TOKEN:
        return {}
    try:
        r = _req.post(
            f"{API_BASE}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": parse_mode,
                "reply_markup": keyboard,
                "disable_web_page_preview": True,
            },
            timeout=8,
        )
        return r.json()
    except Exception as e:
        logger.warning("Telegram sendKeyboard failed: %s", e)
        return {}


def _edit_message_keyboard(
    chat_id, message_id: int, text: str, keyboard: dict, parse_mode: str = "HTML"
):
    if not BOT_TOKEN:
        return
    try:
        _req.post(
            f"{API_BASE}/editMessageText",
            json={
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "parse_mode": parse_mode,
                "reply_markup": keyboard,
                "disable_web_page_preview": True,
            },
            timeout=8,
        )
    except Exception as e:
        logger.warning("Telegram editMessage failed: %s", e)


def _answer_callback(callback_id: str, text: str = ""):
    if not BOT_TOKEN:
        return
    try:
        _req.post(
            f"{API_BASE}/answerCallbackQuery",
            json={"callback_query_id": callback_id, "text": text},
            timeout=5,
        )
    except Exception:
        pass


MUTED_CACHE_KEY = "tg_muted_chat_ids"


def muted_chat_ids() -> set:
    """Chat IDs whose owner turned off Telegram or signal alerts on the
    Trader Profile page. Cached 60s; the settings save clears the cache.
    Fail-open (empty set) so a DB hiccup never silences everyone."""
    try:
        from django.core.cache import cache

        cached = cache.get(MUTED_CACHE_KEY)
        if cached is not None:
            return set(cached)
        from django.db.models import Q

        from accounts.models import UserProfile

        ids = {
            str(c)
            for c in UserProfile.objects.exclude(telegram_chat_id="")
            .exclude(telegram_chat_id__isnull=True)
            .filter(Q(notify_telegram=False) | Q(notify_signals=False))
            .values_list("telegram_chat_id", flat=True)
        }
        cache.set(MUTED_CACHE_KEY, list(ids), 60)
        return ids
    except Exception:
        return set()


def _fan_out(index, text: str, parse_mode: str):
    """One watermarked copy per recipient (owner chat gets the plain text)."""
    from accounts import telegram_access as _acc
    from accounts.sharing_risk import watermark_tag
    from accounts.telegram_format import apply_watermark

    sent = set()
    for cid, uid in _acc.recipients(index, with_users=True):
        body = apply_watermark(text, watermark_tag(uid)) if parse_mode == "HTML" else text
        send(cid, body, parse_mode)
        sent.add(cid)
    owner = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip()
    if owner and owner not in sent:
        send(owner, text, parse_mode)


def broadcast(text: str, parse_mode: str = "HTML"):
    """Send to every entitled, linked chat, each copy watermarked (see telegram_access)."""
    _fan_out(None, text, parse_mode)


def broadcast_to_index(index: str, text: str, parse_mode: str = "HTML"):
    """Send only to entitled chats subscribed to this index, each copy watermarked."""
    _fan_out(index, text, parse_mode)


def notify_user(user, text: str, kind: str = "order", parse_mode: str = "HTML") -> bool:
    """
    Telegram message to ONE user, honouring their notification settings.
      kind="order"    → needs notify_telegram AND notify_order_alerts
      kind="critical" → always sent (positions that could not be closed etc.)
    Returns True when a message was sent.
    """
    try:
        from accounts.models import UserProfile

        p = UserProfile.objects.filter(user=user).first()
        if not p or not p.telegram_chat_id:
            return False
        if kind != "critical":
            if not p.notify_telegram:
                return False
            if kind == "order" and not p.notify_order_alerts:
                return False
        return bool(send(p.telegram_chat_id, text, parse_mode))
    except Exception as e:
        logger.warning("notify_user failed for %s: %s", getattr(user, "pk", user), e)
        return False


# ── Subscription / preference management ──────────────────────────────────────
def _ensure_prefs_loaded():
    global _prefs_loaded
    if _prefs_loaded:
        return
    _load_prefs_from_db()


def _load_prefs_from_db():
    global _prefs_loaded
    owner = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip()
    try:
        from accounts.models import UserProfile

        profiles = (
            UserProfile.objects.exclude(telegram_chat_id="")
            .exclude(telegram_chat_id__isnull=True)
            .values_list("telegram_chat_id", "telegram_indices")
        )
        with _prefs_lock:
            for chat_id, indices_str in profiles:
                raw = (indices_str or "NIFTY,SENSEX").split(",")
                subs = {i.strip().upper() for i in raw if i.strip()} & VALID_INDICES
                _chat_prefs[str(chat_id)] = subs or {"NIFTY", "SENSEX"}
        _prefs_loaded = True
    except Exception:
        pass
    if owner:
        with _prefs_lock:
            if owner not in _chat_prefs:
                _chat_prefs[owner] = {"NIFTY", "SENSEX"}


def _get_user_indices(chat_id: str) -> set:
    from accounts import telegram_access as _acc

    prof = _acc.chat_profile(chat_id)
    if prof is None:
        return {"NIFTY", "SENSEX"}
    return _acc.user_indices(prof) & VALID_INDICES


def _set_user_indices(chat_id: str, indices: set):
    """Persist the chosen indices on the linked profile."""
    indices = indices & VALID_INDICES
    try:
        from accounts.models import UserProfile

        profile = UserProfile.objects.filter(telegram_chat_id=str(chat_id)).first()
        if profile:
            profile.telegram_indices = ",".join(sorted(indices))
            profile.save(update_fields=["telegram_indices"])
    except Exception as e:
        logger.warning("Could not save telegram_indices: %s", e)


def _register_chat_id(chat_id: str, username: str = ""):
    """Retired. Chats were auto-registered here (and the first superuser's chat id
    was overwritten) for anyone who sent /start. Linking now happens only through
    the logged-in website (telegram_access.link_chat)."""
    logger.info("Ignoring unlinked /start from chat %s", chat_id)


# ── Inline keyboard builders ───────────────────────────────────────────────────
def _subscription_keyboard_data(indices: set) -> tuple:
    """Return (text, keyboard_dict) for the index selection UI."""

    def btn(idx):
        mark = "✅" if idx in indices else "⬜"
        return {"text": f"{mark} {idx}", "callback_data": f"toggle_{idx}"}

    text = (
        "<b>📊 Choose your alert indices:</b>\n\n"
        "Tap to toggle on/off.\n"
        "Press <b>Done</b> when finished."
    )
    keyboard = {
        "inline_keyboard": [
            [btn("NIFTY"), btn("SENSEX")],
            [{"text": "💾 Done", "callback_data": "sub_done"}],
        ]
    }
    return text, keyboard


# ── Number formatter ───────────────────────────────────────────────────────────
def _r(n, dec: int = 0) -> str:
    try:
        return f"₹{float(n):,.{dec}f}"
    except Exception:
        return str(n)


# ── Message formatters ─────────────────────────────────────────────────────────
def _grade_from_conf(conf_int: int, vix: float = 15.0, dte: int = 5) -> str:
    """Compute quality grade A+/A/B/C/D from confidence + risk factors."""
    adj = conf_int
    if vix > 22:
        adj -= 10
    if dte == 0:
        adj -= 8
    elif dte <= 2:
        adj -= 4
    adj = max(0, adj)
    if adj >= 82:
        return "A+"
    if adj >= 68:
        return "A"
    if adj >= 52:
        return "B"
    if adj >= 38:
        return "C"
    return "D"


def _grade_label(grade: str) -> str:
    return {
        "A+": "INSTITUTIONAL",
        "A": "STRONG",
        "B": "TRADABLE",
        "C": "RISKY",
        "D": "AVOID",
    }.get(grade, grade)


def fmt_entry_signal(alert) -> str:
    """Premium institutional-style BUY signal for option buyers."""
    if hasattr(alert, "index"):
        idx = alert.index
        side = alert.direction
        strike = alert.strike
        entry_lo = float(alert.entry_lo)
        entry_hi = float(alert.entry_hi)
        t1 = float(alert.target1)
        t2 = float(alert.target2)
        sl = float(alert.stop_loss)
        conf = alert.confidence
        vix = float(alert.vix_at_signal) if alert.vix_at_signal else 15.0
        trigger = getattr(alert, "trigger_rule", "") or ""
        avoid = getattr(alert, "avoid_rule", "") or ""
        rr = float(alert.rr_ratio)
        dte = getattr(alert, "dte", 5) or 5
    else:
        d = dict(alert)
        idx, side, strike = d["index"], d["direction"], d["strike"]
        entry_lo = float(d.get("entry_lo", 0))
        entry_hi = float(d.get("entry_hi", 0))
        t1, t2, sl = (
            float(d.get("target1", 0)),
            float(d.get("target2", 0)),
            float(d.get("stop_loss", 0)),
        )
        conf = d.get("confidence", 50)
        vix = float(d.get("vix", 15.0))
        trigger, avoid, rr = "", "", float(d.get("rr_ratio", 0))
        dte = int(d.get("dte", 5))

    import pytz, datetime as _dt

    ist = pytz.timezone("Asia/Kolkata")
    now = _dt.datetime.now(ist).strftime("%I:%M %p IST")

    conf_int = int(conf) if isinstance(conf, (int, float)) else 50
    bar = "█" * (conf_int // 10) + "░" * (10 - conf_int // 10)
    entry_mid = (entry_lo + entry_hi) / 2
    grade = _grade_from_conf(conf_int, vix, dte)
    glabel = _grade_label(grade)

    side_emoji = "🟢" if side == "CE" else "🔴"
    action = f"BUY {strike} {'CALL' if side=='CE' else 'PUT'} ({side})"

    # Entry status based on midpoint
    entry_status = "✅ VALID ENTRY"  # default — alert engine checks this before sending

    def pct(v):
        return round((v - entry_mid) / entry_mid * 100, 1) if entry_mid else 0

    lines = [
        "🔥 <b>TRADEASSIST PRO — SIGNAL</b>",
        "─" * 24,
        f"<b>INDEX:</b>  {idx}",
        f"<b>ACTION:</b> {side_emoji} {action}",
        "",
        f"<b>ENTRY ZONE</b>",
        f"  {_r(entry_lo, 1)} – {_r(entry_hi, 1)}",
        "",
        f"<b>STOP LOSS:</b>  {_r(sl, 1)}  <i>({pct(sl):.0f}% · {_pts(entry_mid, sl)})</i>",
        "",
        f"<b>TARGETS</b>",
        f"  T1 {_r(t1, 1)}  <i>(+{pct(t1):.0f}% · {_pts(entry_mid, t1)})</i>  → Book 50%",
        f"  T2 {_r(t2, 1)}  <i>(+{pct(t2):.0f}% · {_pts(entry_mid, t2)})</i>  → Exit full",
        "",
        f"<b>CONFIDENCE:</b>  {conf_int}%",
        f"<code>{bar}</code>",
        "",
        f"<b>QUALITY:</b>  {grade} GRADE — {glabel}",
        f"<b>STATUS:</b>   {entry_status}",
        f"<b>VIX:</b>      {vix:.1f}",
        f"<b>TIME:</b>     {now}",
    ]
    if trigger:
        lines += ["", f"⚡ <b>Enter when:</b> {trigger[:140]}"]
    if avoid:
        lines += [f"🛡 <b>Avoid if:</b> {avoid[:140]}"]
    lines += [
        "",
        "─" * 24,
        f"<i>R:R = 1:{rr:.1f} | Expiry in {dte}d</i>",
        "<i>Book T1 quickly. Trail SL after T1 hit.</i>",
    ]
    return "\n".join(lines)


# Keep for backwards-compat
fmt_alert = fmt_entry_signal


def fmt_sl_hit(alert, current_price: float) -> str:
    """EXIT alert — stop loss hit. Premium format."""
    import pytz, datetime as _dt

    ist = pytz.timezone("Asia/Kolkata")
    now = _dt.datetime.now(ist).strftime("%I:%M %p IST")

    idx = getattr(alert, "index", "NIFTY")
    side = getattr(alert, "direction", "CE")
    strike = getattr(alert, "strike", 0)
    sl = float(getattr(alert, "stop_loss", 0))
    entry_hi = float(getattr(alert, "entry_hi", 0))
    loss_pct = round((current_price - entry_hi) / entry_hi * 100, 1) if entry_hi else 0

    return "\n".join(
        [
            "🚨 <b>STOP LOSS HIT — EXIT NOW</b>",
            "─" * 24,
            f"<b>INDEX:</b>  {idx}",
            f"<b>POSITION:</b> {strike} {side}",
            "",
            f"<b>EXIT PRICE:</b>  {_r(current_price, 1)}",
            f"<b>SL LEVEL:</b>   {_r(sl, 1)}",
            f"<b>LOSS:</b>        {loss_pct:.1f}%",
            "",
            "🔴 <b>Close this position immediately.</b>",
            "🛡 Do NOT average. Capital first.",
            "📊 Wait for next clean setup.",
            "",
            f"<i>{now}</i>",
        ]
    )


def fmt_target_hit(alert, level: str, current_price: float) -> str:
    """Book-profit alert — T1 or T2 hit. Premium format."""
    import pytz, datetime as _dt

    ist = pytz.timezone("Asia/Kolkata")
    now = _dt.datetime.now(ist).strftime("%I:%M %p IST")

    idx = getattr(alert, "index", "NIFTY")
    side = getattr(alert, "direction", "CE")
    strike = getattr(alert, "strike", 0)
    t2 = float(getattr(alert, "target2", 0))
    entry_hi = float(getattr(alert, "entry_hi", 0))
    gain_pct = round((current_price - entry_hi) / entry_hi * 100, 1) if entry_hi else 0

    is_t2 = level in ("TARGET2", "T2")

    if is_t2:
        header = "🏆 <b>TARGET 2 HIT — FULL EXIT</b>"
        action_lines = [
            "🎉 <b>Exit full position NOW.</b>",
            f"<b>+{gain_pct:.1f}% GAIN LOCKED IN!</b>",
            "",
            "Outstanding trade. Capital back to base.",
        ]
    else:
        header = "✅ <b>TARGET 1 HIT — BOOK PROFIT</b>"
        action_lines = [
            "📌 <b>Book 50% of your position now.</b>",
            f"Move SL to entry {_r(entry_hi, 1)} — risk-free trade.",
            f"Hold rest for Target 2 → {_r(t2, 1)}",
        ]

    lines = (
        [
            header,
            "─" * 24,
            f"<b>INDEX:</b>    {idx}",
            f"<b>POSITION:</b> {strike} {side}",
            f"<b>HIT AT:</b>   {_r(current_price, 1)}",
            f"<b>GAIN:</b>     +{gain_pct:.1f}%  ·  {_pts(entry_hi, current_price)}",
            "",
        ]
        + action_lines
        + ["", f"<i>{now}</i>"]
    )
    return "\n".join(lines)


def fmt_setup_summary(index: str, data: dict) -> str:
    """Clean morning setup message for Telegram."""
    sig = data.get("signal", {})
    bias = sig.get("direction_bias") or sig.get("bias", "NEUTRAL")
    side = sig.get("direction", "WAIT")
    strike = sig.get("strike", 0)
    prem = sig.get("premium", 0)
    conf = sig.get("confidence", 50)
    cl = sig.get("confidence_label", "LOW")
    sl = sig.get("sl", 0)
    t1 = sig.get("t1", 0)
    t2 = sig.get("t2", 0)
    be = sig.get("breakeven", 0)
    ce_w = data.get("ce_wall") or sig.get("ce_wall", 0)
    pe_w = data.get("pe_wall") or sig.get("pe_wall", 0)

    BIAS_EMOJI = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "🟡"}
    SIDE_EMOJI = {"CE": "📈", "PE": "📉", "WAIT": "⏸"}
    be_icon = BIAS_EMOJI.get(bias, "🟡")
    se_icon = SIDE_EMOJI.get(side, "⏸")
    now = datetime.datetime.now().strftime("%d %b %Y  %H:%M IST")

    trade_line = (
        f"{se_icon} <b>BUY {index} {strike} {side}  @  {_r(prem, 2)}</b>"
        if side != "WAIT"
        else "⏸ <b>WAIT</b> — signals not aligned"
    )

    return "\n".join(
        [
            f"<b>🔔 {index} Morning Setup  —  {now}</b>",
            "━" * 26,
            f"{be_icon} <b>Bias: {bias}</b>  ·  {cl}  ·  {conf}%",
            "",
            f"  Spot      <b>{_r(data.get('spot', 0), 0)}</b>",
            f"  VIX       <b>{_vix_txt(data)}</b>",
            f"  PCR       <b>{data.get('pcr', 0):.2f}</b>",
            f"  Max Pain  <b>{data.get('max_pain', 0):,}</b>",
            "",
            trade_line,
            f"  Stop Loss   <b>{_r(sl, 2)}</b>  ({_pts(prem, sl)})",
            f"  Target 1    <b>{_r(t1, 2)}</b>  ({_pts(prem, t1)})",
            f"  Target 2    <b>{_r(t2, 2)}</b>  ({_pts(prem, t2)})",
            f"  Break-even  <b>{be:,.0f}</b>",
            "",
            f"  🧱 Resistance  <b>{ce_w:,}</b>  ·  🛡 Support  <b>{pe_w:,}</b>",
            f"  Straddle: {_r(data.get('straddle', 0), 2)}  ·  IV: {data.get('atm_iv', 0):.1f}%",
        ]
    )


def fmt_status(index: str = "NIFTY") -> str:
    """Live market status message."""
    try:
        from optionchain.data_cache import get as cache_get

        data = cache_get(index)
        if not data:
            from optionchain.services import _fetch_live_spot_and_vix

            spot, vix = _fetch_live_spot_and_vix(index)
            return (
                f"<b>{index} Live Status</b>\n"
                f"Spot: {_r(spot, 0)}  VIX: {vix:.1f}\n"
                f"<i>(cache warming — try again in 5s)</i>"
            )
        sig = data.get("signal", {})
        bias = sig.get("direction_bias") or sig.get("bias", "NEUTRAL")
        side = sig.get("direction", "WAIT")
        be = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "🟡"}.get(bias, "🟡")
        ts = data.get("ts", "")
        if hasattr(ts, "strftime"):
            ts = ts.strftime("%H:%M IST")

        return "\n".join(
            [
                f"<b>📊 {index} Live  —  {ts}</b>",
                "━" * 24,
                f"  Spot     <b>{_r(data['spot'], 0)}</b>",
                f"  ATM      <b>{data['atm']:,}</b>",
                f"  VIX      <b>{_vix_txt(data)}</b>",
                f"  PCR      <b>{data['pcr']:.2f}</b>",
                f"  Max Pain <b>{data['max_pain']:,}</b>",
                "",
                f"{be} <b>{bias}</b>  ·  {sig.get('confidence', 0)}%  ({sig.get('confidence_label', 'LOW')})",
                f"  Signal: {side} {sig.get('strike', '')}  @  {_r(sig.get('premium', 0), 2)}",
                f"  SL {_r(sig.get('sl', 0), 2)}  ·  T1 {_r(sig.get('t1', 0), 2)}",
                "",
                f"  🧱 CE wall  {data.get('ce_wall', 0):,}  ·  🛡 PE wall  {data.get('pe_wall', 0):,}",
                f"  ATM CE {_r(data['atm_ce'], 2)}  ·  ATM PE {_r(data['atm_pe'], 2)}",
            ]
        )
    except Exception as e:
        return f"⚠️ Could not fetch {index} status: {e}"


def fmt_chain(index: str = "NIFTY") -> str:
    """ATM ±3 option chain snapshot."""
    try:
        from optionchain.data_cache import get as cache_get

        data = cache_get(index)
        if not data:
            return "⏳ Cache warming — try again in a few seconds."
        spot = data["spot"]
        atm = data["atm"]
        chain = data["chain"]
        step = {"NIFTY": 50, "SENSEX": 100}.get(index, 50)
        ts = data.get("ts", "")
        if hasattr(ts, "strftime"):
            ts = ts.strftime("%H:%M IST")

        lines = [
            f"<b>📋 {index} Option Chain  [{ts}]</b>",
            f"Spot: {_r(spot, 0)}  |  ATM: {atm:,}",
            "",
            f"<pre>{'Strike':>7}  {'CE LTP':>8}  {'PE LTP':>8}  {'CE OI':>10}</pre>",
        ]
        for i in range(-3, 4):
            k = atm + i * step
            row = chain.get(k, {})
            ce = row.get("ce", 0)
            pe = row.get("pe", 0)
            oi = row.get("ce_oi", 0)
            oi_s = f"{oi // 100000:.1f}L" if oi >= 100000 else str(oi)
            marker = " ◄ ATM" if k == atm else ""
            lines.append(
                f"<pre>{k:>7}  {ce:>8.2f}  {pe:>8.2f}  {oi_s:>10}{marker}</pre>"
            )
        straddle_str = _r(data.get("straddle", 0), 2)
        lines.append(f"\nStraddle: {straddle_str}  |  PCR: {data.get('pcr', 0):.2f}")
        return "\n".join(lines)
    except Exception as e:
        return f"⚠️ Chain error: {e}"


# ── Welcome / help text ────────────────────────────────────────────────────────
WELCOME = (
    "👋 <b>Welcome to TradeAssist!</b>\n\n"
    "Real-time F&amp;O signals for Indian option buyers.\n\n"
    "<b>Commands:</b>\n"
    "/predict   — 🔮 NIFTY prediction now (master engine)\n"
    "/nifty     — NIFTY live status + signal\n"
    "/sensex    — SENSEX live status + signal\n"
    "/status    — All subscribed indices\n"
    "/setup     — Today's full F&amp;O setup\n"
    "/alert     — Generate trade signal now\n"
    "/chain     — Option chain snapshot (ATM ±3)\n"
    "/subscribe — Choose alert indices\n"
    "/my        — Your subscriptions\n"
    "/help      — This message\n\n"
    "🔔 <b>Auto-alerts when:</b>\n"
    "• BUY signal fires — entry, SL, targets\n"
    "• Stop loss hit — exit alert\n"
    "• Target 1/T2 hit — book profit\n"
    "• IV spikes &gt; 22 — danger warning"
)


# ── Command handler ────────────────────────────────────────────────────────────
def esc_site(url: str) -> str:
    return str(url).replace("&", "&amp;").replace("<", "&lt;")


def _site() -> str:
    try:
        from django.conf import settings

        return str(getattr(settings, "SITE_URL", "") or "").rstrip("/")
    except Exception:
        return ""


def _authorized(chat_id):
    """(profile | None, allowed). Allowed = linked to an account with an active
    plan (or admin), or the owner chat from the environment."""
    from accounts import telegram_access as _acc

    prof = _acc.chat_profile(chat_id)
    if _acc.is_owner_chat(chat_id):
        return prof, True
    if prof is None:
        return None, False
    return prof, _acc.is_entitled(prof.user)


_LINK_FAIL = {
    "bad_token": "⚠️ That link expired or was already used. Start again from <b>Profile → Connect Telegram</b>.",
    "not_private": "⚠️ Link TradeAssist in a <b>private chat</b> with the bot, not in a group or channel.",
    "taken": "⚠️ This Telegram account is already linked to another TradeAssist account. Each account needs its own Telegram.",
}


def handle_command(chat_id: str, text: str, username: str = "", chat_type: str = "private"):
    from accounts import telegram_access as _acc

    parts = (text or "").strip().split()
    if not parts:
        return
    cmd = parts[0].lower().split("@")[0]
    args = parts[1:]

    # /start <token>: the ONLY way a chat gets linked (token issued to a logged-in user).
    if cmd in ("/start", "start") and args:
        ok, code = _acc.link_chat(args[0], chat_id, chat_type)
        if not ok:
            send(chat_id, _LINK_FAIL.get(code, _LINK_FAIL["bad_token"]))
            return
        send(chat_id, "✅ <b>Telegram connected</b> to your TradeAssist account.")
        prof, allowed = _authorized(chat_id)
        if allowed:
            send(chat_id, WELCOME)
            kb_text, kb = _subscription_keyboard_data(_get_user_indices(chat_id))
            _send_keyboard(chat_id, kb_text, kb)
        else:
            send(chat_id, f"⭐ Your plan doesn't include Telegram alerts yet. Upgrade at {esc_site(_site())}/pricing/ to start receiving them.")
        return

    prof, allowed = _authorized(chat_id)
    if not allowed:
        if prof is None:
            send(chat_id, "🔒 <b>This bot is private.</b>\nSign in on the website, open <b>Profile → Connect Telegram</b> and tap the link there to receive your alerts.\n" + esc_site(_site()) + "/profile/")
        else:
            send(chat_id, f"⭐ <b>Your plan doesn't include Telegram alerts.</b>\nUpgrade at {esc_site(_site())}/pricing/ to receive signals and trade alerts here.")
        return

    if cmd in ("/start", "start"):
        _register_chat_id(chat_id, username)
        send(chat_id, WELCOME)
        indices = _get_user_indices(chat_id)
        kb_text, kb = _subscription_keyboard_data(indices)
        _send_keyboard(chat_id, kb_text, kb)
        # Immediately send NIFTY prediction
        send(chat_id, fmt_master_prediction("NIFTY"))

    elif cmd in ("/subscribe", "/sub"):
        indices = _get_user_indices(chat_id)
        kb_text, kb = _subscription_keyboard_data(indices)
        _send_keyboard(chat_id, kb_text, kb)

    elif cmd in ("/my", "/mysubs"):
        indices = _get_user_indices(chat_id)
        if indices:
            subs_str = "  ".join(f"✅ <b>{i}</b>" for i in sorted(indices))
            send(
                chat_id,
                f"📊 <b>Your subscriptions:</b>\n\n{subs_str}\n\nSend /subscribe to change.",
            )
        else:
            send(chat_id, "⚠️ No indices selected. Send /subscribe to choose.")

    elif cmd == "/predict":
        # /predict [NIFTY|SENSEX]
        if args and args[0].upper() in VALID_INDICES:
            idx = args[0].upper()
        else:
            idx = "NIFTY"
        send(chat_id, fmt_master_prediction(idx))

    elif cmd == "/nifty":
        send(chat_id, fmt_master_prediction("NIFTY"))

    elif cmd == "/sensex":
        send(chat_id, fmt_master_prediction("SENSEX"))

    elif cmd == "/status":
        indices = _get_user_indices(chat_id) or {"NIFTY"}
        for idx in sorted(indices):
            send(chat_id, fmt_master_prediction(idx))

    elif cmd == "/setup":
        indices = _get_user_indices(chat_id) or {"NIFTY"}
        for idx in sorted(indices):
            send(chat_id, fmt_master_prediction(idx))

    elif cmd == "/chain":
        indices = _get_user_indices(chat_id) or {"NIFTY"}
        idx = "NIFTY" if "NIFTY" in indices else sorted(indices)[0]
        send(chat_id, fmt_chain(idx))

    elif cmd == "/alert":
        indices = _get_user_indices(chat_id) or {"NIFTY"}
        for idx in sorted(indices):
            _generate_and_send_alert(chat_id, idx)

    elif cmd == "/help":
        send(chat_id, WELCOME)

    else:
        send(
            chat_id,
            (
                "❓ Unknown command.\n\n"
                "Try: /predict /nifty /sensex\n"
                "/alert /setup /chain /status /help"
            ),
        )


# ── Callback query handler (inline keyboard presses) ──────────────────────────
def handle_callback(
    callback_id: str, chat_id: str, data: str, username: str = "", msg_id: int = None
):
    _answer_callback(callback_id)
    _prof, _allowed = _authorized(chat_id)
    if not _allowed:
        return                                   # unlinked / lapsed chats cannot change settings

    if data.startswith("toggle_"):
        index = data[7:].upper()
        if index not in VALID_INDICES:
            return
        indices = _get_user_indices(chat_id)
        if index in indices:
            indices.discard(index)
        else:
            indices.add(index)
        _set_user_indices(chat_id, indices)
        if msg_id:
            kb_text, kb = _subscription_keyboard_data(indices)
            _edit_message_keyboard(chat_id, msg_id, kb_text, kb)

    elif data == "sub_done":
        indices = _get_user_indices(chat_id)
        if indices:
            subs_str = ", ".join(sorted(indices))
            send(chat_id, f"✅ <b>Saved!</b> Alerts enabled for: <b>{subs_str}</b>")
        else:
            send(
                chat_id,
                "⚠️ No indices selected. You won't receive any alerts.\nSend /subscribe to choose.",
            )


# ── Internal helpers ───────────────────────────────────────────────────────────
def _send_setup_for(chat_id: str, index: str):
    try:
        from optionchain.data_cache import get as cache_get, _refresh_one

        data = cache_get(index)
        if not data:
            send(chat_id, "⏳ Fetching setup — please wait...")
            _refresh_one(index)
            data = cache_get(index)
        if data:
            send(chat_id, fmt_setup_summary(index, data))
        else:
            send(chat_id, "⚠️ Could not fetch setup. Markets may be closed.")
    except Exception as e:
        send(chat_id, f"⚠️ Setup error: {e}")


def fmt_master_prediction(index: str) -> str:
    """Format a prediction message from the master signal engine."""
    import pytz, datetime as _dt

    ist = pytz.timezone("Asia/Kolkata")
    now_str = _dt.datetime.now(ist).strftime("%d %b %Y  %I:%M %p IST")

    try:
        from marketdata.master_signal_engine import generate_trade_signal_for_index

        sig = generate_trade_signal_for_index(index)
    except Exception as e:
        return f"⚠️ Could not compute {index} signal: {e}"

    if not sig:
        # Fall back to cache signal
        try:
            from optionchain.data_cache import get as _cg

            dc = _cg(index)
            if dc:
                s = dc.get("signal", {})
                return (
                    f"<b>🔮 {index} Prediction  —  {now_str}</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"Spot: <b>{_r(dc.get('spot', 0), 0)}</b>  VIX: <b>{_vix_txt(dc)}</b>\n"
                    f"Signal: <b>WAIT</b> — market too neutral, no clear edge.\n"
                    f"PCR {dc.get('pcr', 0):.2f} · Max Pain {dc.get('max_pain', 0):,}\n"
                    f"<i>Try again after 10:30 AM when noise settles.</i>"
                )
        except Exception:
            pass
        return f"⚠️ {index}: No signal — market closed or data unavailable."

    side = sig["trade_side"]
    strike = sig["strike"]
    entry_lo = sig["entry_lo"]
    entry_hi = sig["entry_hi"]
    stop_loss = sig["stop_loss"]
    t1 = sig["target1"]
    t2 = sig["target2"]
    conf_score = sig["confidence_score"]
    conf = sig["confidence"]
    grade = sig.get("quality_grade", "?")
    glabel = sig.get("quality_label", "")
    spot = sig["spot"]
    vix = sig["vix"]
    pcr = sig["pcr"]
    dte = sig.get("dte", 0)
    ai_coach = sig.get("ai_coach", "")
    direction = sig.get("direction", "")

    side_emoji = "📈" if side == "CE" else "📉"
    conf_bar = "█" * (conf_score // 10) + "░" * (10 - conf_score // 10)
    grade_emoji = {"A+": "🏆", "A": "✅", "B": "📊", "C": "⚠️", "D": "❌"}.get(
        grade, "📊"
    )

    lines = [
        f"<b>🔮 {index} PREDICTION  —  {now_str}</b>",
        "━" * 26,
        f"{side_emoji} <b>BUY {index} {strike} {'CALL' if side == 'CE' else 'PUT'} ({side})</b>",
        f"",
        f"  Entry  <b>{_r(entry_lo, 1)} – {_r(entry_hi, 1)}</b>",
        f"  SL     <b>{_r(stop_loss, 1)}</b>  ({round((entry_lo - stop_loss) / entry_lo * 100, 0):.0f}% risk)",
        f"  T1     <b>{_r(t1, 1)}</b> ({_pts((entry_lo + entry_hi) / 2, t1)})  T2 <b>{_r(t2, 1)}</b> ({_pts((entry_lo + entry_hi) / 2, t2)})",
        f"",
        f"  Confidence  <b>{conf_score}%</b> [{conf}]",
        f"  {conf_bar}",
        f"  Grade   {grade_emoji} <b>{grade}</b> — {glabel}",
        f"",
        f"  Spot {_r(spot, 0)}  ·  VIX {_vixmod.format_value(vix, sig.get('vix_status', 'available'), 1)}  ·  PCR {pcr:.2f}  ·  DTE {dte}d",
    ]

    # 3 scenarios
    scenarios = sig.get("scenarios", [])
    if scenarios:
        lines.append("")
        lines.append("<b>3 Entry Scenarios:</b>")
        sc_emoji = {"NOW": "⚡", "PULLBACK": "🎯", "REVERSAL": "🔄"}
        for sc in scenarios:
            em = sc_emoji.get(sc["label"], "•")
            wait = sc["wait"]
            option_type = "CALL" if sc["side"] == "CE" else "PUT"
            lines.append(
                f"  {em} <b>{sc['label']}</b>: {sc['strike']} {option_type}  @  {_r(sc['entry_lo'], 1)}–{_r(sc['entry_hi'], 1)}  [{wait}]"
            )

    # AI coach (first 160 chars)
    if ai_coach and conf_score > 0:
        coach_short = ai_coach[:200].rsplit(" ", 1)[0]
        lines += ["", f"<i>📖 {coach_short}…</i>"]

    # Live news sentiment (top 3 headlines)
    try:
        from marketdata.news_engine import fetch_news

        news = fetch_news(max_items=3)
        if news:
            lines.append("")
            lines.append("<b>📰 Latest News:</b>")
            sent_icon = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "⚪"}
            for n in news:
                icon = sent_icon.get(n["sentiment"], "⚪")
                lines.append(f"  {icon} {n['title'][:90]}")
    except Exception:
        pass

    lines.append(f"\n<i>TradeAssist — {now_str}</i>")
    return "\n".join(lines)


def _generate_and_send_alert(chat_id: str, index: str):
    """Generate and send a trade signal using the master engine."""
    try:
        send(chat_id, f"⚡ Generating {index} signal…")
        msg = fmt_master_prediction(index)
        send(chat_id, msg)
    except Exception as e:
        send(chat_id, f"⚠️ Alert error: {e}")


# ── Public notification triggers ───────────────────────────────────────────────
def notify_alert(alert):
    """Call when a new TradeAlert is created — sends BUY signal to subscribed users."""
    idx = getattr(alert, "index", None) or (
        alert.get("index") if isinstance(alert, dict) else ""
    )
    if not idx:
        return
    try:
        if BOT_TOKEN:
            broadcast_to_index(idx, fmt_entry_signal(alert))
            logger.info(
                "Telegram BUY alert sent for %s %s",
                idx,
                getattr(alert, "direction", ""),
            )
        from accounts.sms_service import notify_sms_alert

        notify_sms_alert(alert)
    except Exception as e:
        logger.warning("notify_alert failed: %s", e)


def notify_sl_hit(alert, current_price: float):
    """Call when a triggered alert hits its stop loss."""
    idx = getattr(alert, "index", None) or ""
    if not idx:
        return
    try:
        if BOT_TOKEN:
            broadcast_to_index(idx, fmt_sl_hit(alert, current_price))
            logger.info(
                "Telegram SL-hit sent for %s %s @ %s",
                idx,
                getattr(alert, "direction", ""),
                current_price,
            )
    except Exception as e:
        logger.warning("notify_sl_hit failed: %s", e)


def notify_target_hit(alert, level: str, current_price: float):
    """Call when T1 or T2 is hit. level = 'TARGET1' or 'TARGET2'."""
    idx = getattr(alert, "index", None) or ""
    if not idx:
        return
    try:
        if BOT_TOKEN:
            broadcast_to_index(idx, fmt_target_hit(alert, level, current_price))
            logger.info(
                "Telegram %s-hit sent for %s %s @ %s",
                level,
                idx,
                getattr(alert, "direction", ""),
                current_price,
            )
    except Exception as e:
        logger.warning("notify_target_hit failed: %s", e)


def notify_trailing_sl(alert, old_sl: float, new_sl: float, reason: str = ""):
    """Send trailing SL update notification after T1 hit."""
    import pytz, datetime as _dt

    ist = pytz.timezone("Asia/Kolkata")
    now = _dt.datetime.now(ist).strftime("%I:%M %p IST")
    idx = getattr(alert, "index", "NIFTY")
    side = getattr(alert, "direction", "CE")
    strike = getattr(alert, "strike", 0)

    msg = "\n".join(
        [
            "🔄 <b>TRAILING STOP UPDATED</b>",
            "─" * 24,
            f"<b>INDEX:</b>    {idx}",
            f"<b>POSITION:</b> {strike} {side}",
            "",
            f"<b>Previous SL:</b>  {_r(old_sl, 1)}",
            f"<b>New SL:</b>      {_r(new_sl, 1)}  <i>(Cost Locked)</i>",
            "",
            f"<b>Reason:</b> {reason or 'Target 1 achieved'}",
            "",
            "🛡 Your position is now <b>risk-free.</b>",
            "📈 Hold for Target 2 or trail further.",
            "",
            f"<i>{now}</i>",
        ]
    )
    idx_key = idx
    try:
        if BOT_TOKEN:
            broadcast_to_index(idx_key, msg)
    except Exception as e:
        logger.warning("notify_trailing_sl failed: %s", e)


def notify_eod_report(results_by_index: dict):
    """
    Send end-of-day trade summary report.
    results_by_index = {
        "NIFTY": {"wins": 2, "losses": 1, "avoided": 1, "best_gain": 68.0, "best_trade": "24050 CE"},
        ...
    }
    """
    import pytz, datetime as _dt

    ist = pytz.timezone("Asia/Kolkata")
    today = _dt.datetime.now(ist).strftime("%d %b %Y")

    for index, data in results_by_index.items():
        wins = data.get("wins", 0)
        losses = data.get("losses", 0)
        avoided = data.get("avoided", 0)
        total = wins + losses
        winrate = round(wins / total * 100) if total else 0
        best_trade = data.get("best_trade", "—")
        best_gain = data.get("best_gain", 0)
        tomorrow_bias = data.get("tomorrow_bias", "NEUTRAL")

        grade_emoji = "🏆" if winrate >= 70 else ("✅" if winrate >= 50 else "📊")
        lines = [
            f"📊 <b>TRADEASSIST — DAILY REPORT</b>",
            f"<i>{today}  |  {index}</i>",
            "─" * 24,
            f"<b>Signals Today:</b>  {total}",
            f"<b>Wins:</b>          {wins}  ✅",
            f"<b>Losses:</b>        {losses}  ❌",
            f"<b>Win Rate:</b>      {winrate}%  {grade_emoji}",
        ]
        if avoided:
            lines.append(f"<b>Avoided:</b>       {avoided} chase-risk setups 🛡")
        if best_trade and best_gain > 0:
            lines.append(f"\n<b>Best Trade:</b>")
            lines.append(f"  {index} {best_trade}  <b>+{best_gain:.0f}%</b> 🎯")
        lines += [
            "",
            f"<b>Tomorrow Bias:</b>  {tomorrow_bias}",
            "",
            "─" * 24,
            "<i>Stay disciplined. Only A/B grade setups tomorrow.</i>",
        ]
        msg = "\n".join(lines)
        try:
            if BOT_TOKEN:
                broadcast_to_index(index, msg)
                logger.info("EOD report sent for %s", index)
        except Exception as e:
            logger.warning("notify_eod_report failed for %s: %s", index, e)


def notify_morning_setup(index: str = "NIFTY"):
    """Send morning setup to users subscribed to this index."""
    try:
        from optionchain.data_cache import get as cache_get, _refresh_one

        data = cache_get(index)
        if not data:
            _refresh_one(index)
            data = cache_get(index)
        if not data:
            return
        if BOT_TOKEN:
            broadcast_to_index(index, fmt_setup_summary(index, data))
            logger.info("Telegram morning setup sent for %s", index)
        from accounts.sms_service import notify_sms_morning

        notify_sms_morning(index, data)
    except Exception as e:
        logger.warning("notify_morning_setup failed: %s", e)


def notify_iv_spike(index: str, iv: float, spot: float):
    """Broadcast when ATM IV spikes into the danger zone."""
    tg_msg = (
        f"<b>🚨 IV SPIKE — {index}</b>\n"
        "━" * 24 + "\n"
        f"ATM IV just hit <b>{iv:.1f}%</b> — options are expensive!\n"
        f"Spot: {_r(spot, 0)}\n\n"
        "⚠️ <b>Avoid buying options now.</b>\n"
        "Wait for IV to cool below 18% before entering."
    )
    try:
        if BOT_TOKEN:
            broadcast_to_index(index, tg_msg)
        from accounts.sms_service import notify_sms_iv_spike

        notify_sms_iv_spike(index, iv, spot)
    except Exception as e:
        logger.warning("notify_iv_spike failed: %s", e)


# ── Background polling loop ────────────────────────────────────────────────────
_polling_started = False
_polling_lock = threading.Lock()


def _poll_loop():
    global _last_update_id
    logger.info("Telegram polling loop started.")
    while True:
        try:
            if not BOT_TOKEN:
                time.sleep(30)
                continue
            r = _req.get(
                f"{API_BASE}/getUpdates",
                params={
                    "offset": _last_update_id + 1,
                    "timeout": POLL_TIMEOUT,
                    "allowed_updates": ["message", "callback_query"],
                },
                timeout=POLL_TIMEOUT + 5,
            )
            if r.status_code != 200:
                time.sleep(5)
                continue

            for upd in r.json().get("result", []):
                _last_update_id = upd["update_id"]
                try:
                    _handle_update(upd)
                except Exception as e:
                    logger.warning("Update handle error: %s", e)

        except Exception as e:
            logger.debug("Telegram poll error: %s", e)
            time.sleep(10)


def _rate_limited(chat_id: str, limit: int = 20) -> bool:
    """More than ``limit`` commands a minute from one chat are ignored."""
    try:
        from django.core.cache import cache

        key = f"tg_rl:{chat_id}"
        n = cache.get(key) or 0
        cache.set(key, n + 1, 60)
        return n >= limit
    except Exception:
        return False


def _handle_update(upd: dict):
    """Dispatch a single Telegram update."""
    msg = upd.get("message", {})
    cb = upd.get("callback_query", {})

    if msg:
        chat = msg.get("chat", {})
        chat_id = str(chat.get("id", ""))
        username = msg.get("from", {}).get("username", "")
        text = msg.get("text", "")
        if not chat_id or not (text and text.startswith("/")):
            return
        if _rate_limited(chat_id):
            return
        if chat.get("type") != "private":
            # Alerts are never delivered to groups or channels (one paid account must not
            # feed a whole group). Say so once a minute, then stay silent.
            from django.core.cache import cache

            if cache.add(f"tg_group_note:{chat_id}", 1, 60):
                send(chat_id, "ℹ️ TradeAssist works only in a private chat with the bot.")
            return
        handle_command(chat_id, text, username, chat.get("type", "private"))

    elif cb:
        from_info = cb.get("from", {})
        chat_id = str(from_info.get("id", ""))
        username = from_info.get("username", "")
        callback_id = cb["id"]
        data = cb.get("data", "")
        msg_id = cb.get("message", {}).get("message_id")
        handle_callback(callback_id, chat_id, data, username, msg_id)


def start_polling():
    """Start background polling thread. Safe to call multiple times."""
    global _polling_started
    with _polling_lock:
        if _polling_started:
            return
        _polling_started = True
    t = threading.Thread(target=_poll_loop, name="tg-poll", daemon=True)
    t.start()
    logger.info("Telegram polling thread started (bot: @Venkat1996_bot).")


def notify_ai_eod_summary(summaries: list, trade_date) -> None:
    """
    Send AI-generated EOD narrative to Pro subscribers only.

    summaries: [{"index": str, "narrative": str, "context": dict}, ...]
    trade_date: datetime.date
    """
    import pytz, datetime as _dt

    ist = pytz.timezone("Asia/Kolkata")
    date_str = trade_date.strftime("%d %b %Y") if hasattr(trade_date, "strftime") else str(trade_date)

    try:
        from accounts.models import UserProfile, entitled_user_ids

        # Pro telegram IDs (paid, trial, admins). The old filter joined
        # `user__userprofile`, but the reverse accessor is `profile`, so it
        # raised and nobody got the EOD summary.
        pro_chat_ids = [
            cid
            for cid in UserProfile.objects.filter(user_id__in=entitled_user_ids())
            .exclude(telegram_chat_id__isnull=True)
            .exclude(telegram_chat_id="")
            .values_list("telegram_chat_id", flat=True)
            if cid
        ]
    except Exception as e:
        logger.warning("notify_ai_eod_summary: could not fetch Pro users: %s", e)
        pro_chat_ids = []

    for item in summaries:
        index     = item.get("index", "NIFTY")
        narrative = item.get("narrative", "No narrative available.")
        ctx       = item.get("context", {})
        wins      = ctx.get("wins_today", 0)
        total     = ctx.get("signals_today", 0)
        grade     = ctx.get("quality_grade", "—")

        header = (
            f"🤖 <b>AI MARKET SUMMARY — {index}</b>\n"
            f"<i>{date_str}</i>\n"
            "━" * 20 + "\n"
            f"📊 Signals: {total}  |  ✅ Wins: {wins}  |  Grade: {grade}\n\n"
            f"{narrative}\n\n"
            "<i>AI analysis for Pro subscribers. Not financial advice.</i>"
        )

        if not BOT_TOKEN:
            logger.debug("notify_ai_eod_summary: BOT_TOKEN not set, skipping send")
            continue

        for chat_id in pro_chat_ids:
            try:
                send(chat_id, header)
            except Exception as exc:
                logger.warning("notify_ai_eod_summary send failed: %s", exc)

        logger.info("AI EOD summary sent for %s to %d Pro users", index, len(pro_chat_ids))
