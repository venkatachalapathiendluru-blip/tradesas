"""
Telegram bot service for TradeAssist.

Bot: @Venkat1996_bot
Commands:
  /start      → register chat_id + welcome
  /status     → live NIFTY spot, VIX, PCR, signal
  /nifty      → NIFTY live status
  /sensex     → SENSEX live status
  /setup      → today's full F&O setup summary
  /alert      → generate + send new trade alert
  /chain      → ATM±3 option chain snapshot
  /help       → command list

Auto-notifications (NIFTY & SENSEX only):
  • Morning 9:15 AM market open summary  →  Telegram + SMS
  • New trade alert generated            →  Telegram + SMS
  • ATM IV spikes above 22 (danger)      →  Telegram + SMS
"""

import logging
import os
import threading
import time
import datetime

import requests as _req

logger = logging.getLogger(__name__)

BOT_TOKEN   = os.environ.get("TELEGRAM_BOT_TOKEN", "")
API_BASE    = f"https://api.telegram.org/bot{BOT_TOKEN}"
POLL_TIMEOUT = 20   # long-poll timeout in seconds

# ── Registered chat IDs (loaded from DB on first use) ─────────────────────────
_chat_ids: set = set()
_chat_ids_loaded = False
_chat_lock = threading.Lock()
_last_update_id = 0


# ── Core send ──────────────────────────────────────────────────────────────────
def send(chat_id: str | int, text: str, parse_mode: str = "HTML") -> bool:
    if not BOT_TOKEN:
        return False
    try:
        r = _req.post(
            f"{API_BASE}/sendMessage",
            json={"chat_id": chat_id, "text": text,
                  "parse_mode": parse_mode, "disable_web_page_preview": True},
            timeout=8,
        )
        return r.status_code == 200
    except Exception as e:
        logger.warning("Telegram send failed: %s", e)
        return False


def broadcast(text: str, parse_mode: str = "HTML"):
    """Send to all registered chat IDs."""
    ids = _get_all_chat_ids()
    for cid in ids:
        send(cid, text, parse_mode)


def _get_all_chat_ids() -> list:
    """Return all chat_ids from DB + runtime set + env owner."""
    global _chat_ids, _chat_ids_loaded

    # Always include owner chat ID from env
    owner = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip()
    if owner:
        with _chat_lock:
            _chat_ids.add(owner)

    if not _chat_ids_loaded:
        try:
            from accounts.models import UserProfile
            db_ids = set(
                UserProfile.objects.exclude(telegram_chat_id="")
                .exclude(telegram_chat_id__isnull=True)
                .values_list("telegram_chat_id", flat=True)
            )
            with _chat_lock:
                _chat_ids.update(db_ids)
            _chat_ids_loaded = True
        except Exception:
            pass
    with _chat_lock:
        return list(_chat_ids)


def _register_chat_id(chat_id: str, username: str = ""):
    """Save chat_id to UserProfile of the first superuser or create standalone record."""
    with _chat_lock:
        if str(chat_id) in _chat_ids:
            return
        _chat_ids.add(str(chat_id))

    try:
        from django.contrib.auth.models import User
        from accounts.models import UserProfile
        superusers = User.objects.filter(is_superuser=True).order_by("id")
        if superusers.exists():
            profile, _ = UserProfile.objects.get_or_create(user=superusers.first())
            profile.telegram_chat_id = str(chat_id)
            profile.save(update_fields=["telegram_chat_id"])
            logger.info("Saved Telegram chat_id %s for superuser", chat_id)
        else:
            # No superuser — just keep in memory for this session
            logger.info("No superuser found; keeping chat_id %s in memory", chat_id)
    except Exception as e:
        logger.warning("Could not save chat_id: %s", e)


# Only send notifications for these indices
NOTIFY_INDICES = {"NIFTY", "SENSEX"}

# ── Message formatters ─────────────────────────────────────────────────────────
def _r(n, dec=0):
    """Format number as ₹ with commas."""
    try:
        v = float(n)
        return f"₹{v:,.{dec}f}"
    except Exception:
        return str(n)


def fmt_setup_summary(index: str, data: dict) -> str:
    """Clean morning setup message for Telegram."""
    sig    = data.get("signal", {})
    bias   = sig.get("direction_bias") or sig.get("bias", "NEUTRAL")
    side   = sig.get("direction", "WAIT")
    strike = sig.get("strike", 0)
    prem   = sig.get("premium", 0)
    conf   = sig.get("confidence", 50)
    cl     = sig.get("confidence_label", "LOW")
    sl     = sig.get("sl", 0)
    t1     = sig.get("t1", 0)
    t2     = sig.get("t2", 0)
    be     = sig.get("breakeven", 0)
    ce_w   = data.get("ce_wall") or sig.get("ce_wall", 0)
    pe_w   = data.get("pe_wall") or sig.get("pe_wall", 0)

    BIAS_EMOJI = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "🟡"}
    SIDE_EMOJI = {"CE": "📈", "PE": "📉", "WAIT": "⏸"}
    be_icon = BIAS_EMOJI.get(bias, "🟡")
    se_icon = SIDE_EMOJI.get(side, "⏸")
    now = datetime.datetime.now().strftime("%d %b %Y  %H:%M IST")

    trade_line = (
        f"{se_icon} <b>BUY {index} {strike} {side}  @  {_r(prem, 2)}</b>"
        if side != "WAIT" else
        "⏸ <b>WAIT</b> — signals not aligned"
    )

    lines = [
        f"<b>🔔 {index} F&amp;O Setup  —  {now}</b>",
        "─" * 28,
        f"{be_icon} <b>Bias: {bias}</b>  ·  {cl} confidence  ·  {conf}%",
        "",
        f"  Spot      <b>{_r(data.get('spot', 0), 0)}</b>",
        f"  VIX       <b>{data.get('vix', 0):.1f}</b>",
        f"  PCR       <b>{data.get('pcr', 0):.2f}</b>",
        f"  Max Pain  <b>{data.get('max_pain', 0):,}</b>",
        "",
        trade_line,
        f"  Stop Loss  <b>{_r(sl, 2)}</b>",
        f"  Target 1   <b>{_r(t1, 2)}</b>",
        f"  Target 2   <b>{_r(t2, 2)}</b>",
        f"  Break-even <b>{be:,.0f}</b>",
        "",
        f"  🧱 CE wall (resist.)  <b>{ce_w:,}</b>",
        f"  🛡 PE wall (support)  <b>{pe_w:,}</b>",
        "",
        f"  Straddle: {_r(data.get('straddle', 0), 2)}  ·  IV: {data.get('atm_iv', 0):.1f}%",
    ]
    return "\n".join(lines)


def fmt_alert(alert) -> str:
    """Clean trade alert message for Telegram."""
    if hasattr(alert, "__dict__"):
        d = {
            "index":     alert.index,
            "direction": alert.direction,
            "strike":    alert.strike,
            "entry_lo":  float(alert.entry_lo),
            "entry_hi":  float(alert.entry_hi),
            "target1":   float(alert.target1),
            "target2":   float(alert.target2),
            "stop_loss": float(alert.stop_loss),
            "confidence": alert.confidence,
            "bias":      alert.bias,
            "rr_ratio":  float(alert.rr_ratio),
            "reason":    alert.reason or "",
            "vix":       float(alert.vix_at_signal) if alert.vix_at_signal else 0,
        }
    else:
        d = dict(alert)

    side  = d["direction"]
    emoji = "🟢 BUY CALL (CE)" if side == "CE" else "🔴 BUY PUT (PE)"
    conf  = d.get("confidence", 0)
    bar   = "█" * (conf // 10) + "░" * (10 - conf // 10) if isinstance(conf, int) else ""
    now   = datetime.datetime.now().strftime("%H:%M IST")

    lines = [
        f"<b>⚡ TRADE ALERT  —  {d['index']}  [{now}]</b>",
        "─" * 28,
        emoji,
        f"<b>Strike: {d['strike']}</b>",
        "",
        f"  Entry     <b>{_r(d['entry_lo'], 2)} – {_r(d['entry_hi'], 2)}</b>",
        f"  Target 1  <b>{_r(d['target1'], 2)}</b>",
        f"  Target 2  <b>{_r(d['target2'], 2)}</b>",
        f"  Stop Loss <b>{_r(d['stop_loss'], 2)}</b>",
        f"  R:R       1 : {d.get('rr_ratio', 0):.1f}",
        "",
        f"  {bar}  {conf}% confidence",
        f"  Bias: {d.get('bias', '—')}  ·  VIX: {d.get('vix', 0):.1f}",
        "",
        f"📌 <i>{d.get('reason', '')[:140]}</i>",
    ]
    return "\n".join(lines)


def fmt_status(index: str = "NIFTY") -> str:
    """Clean live status message for Telegram."""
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
        sig  = data.get("signal", {})
        bias = sig.get("direction_bias") or sig.get("bias", "NEUTRAL")
        side = sig.get("direction", "WAIT")
        BIAS_EMOJI = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "🟡"}
        be   = BIAS_EMOJI.get(bias, "🟡")

        lines = [
            f"<b>📊 {index} Live  —  {data['ts']}</b>",
            "─" * 24,
            f"  Spot     <b>{_r(data['spot'], 0)}</b>",
            f"  ATM      <b>{data['atm']:,}</b>",
            f"  VIX      <b>{data['vix']:.1f}</b>",
            f"  PCR      <b>{data['pcr']:.2f}</b>",
            f"  Max Pain <b>{data['max_pain']:,}</b>",
            "",
            f"{be} <b>{bias}</b>  ·  {sig.get('confidence', 0)}%  ({sig.get('confidence_label','LOW')})",
            f"  Signal: {side} {sig.get('strike','')}  @  {_r(sig.get('premium',0), 2)}",
            f"  SL {_r(sig.get('sl',0), 2)}  ·  T1 {_r(sig.get('t1',0), 2)}",
            "",
            f"  🧱 CE wall  {data.get('ce_wall',0):,}  ·  🛡 PE wall  {data.get('pe_wall',0):,}",
            f"  ATM CE {_r(data['atm_ce'], 2)}  ·  ATM PE {_r(data['atm_pe'], 2)}",
        ]
        return "\n".join(lines)
    except Exception as e:
        return f"⚠️ Could not fetch status: {e}"


def fmt_chain(index: str = "NIFTY") -> str:
    """ATM ±3 option chain snapshot."""
    try:
        from optionchain.data_cache import get as cache_get
        data = cache_get(index)
        if not data:
            return "⏳ Cache warming — try again in a few seconds."
        spot  = data["spot"]
        atm   = data["atm"]
        chain = data["chain"]
        step  = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)

        lines = [
            f"<b>📋 {index} Option Chain  [{data['ts']}]</b>",
            f"Spot: {_fmt_rupee(spot)}  |  ATM: {atm:,}",
            "",
            f"<pre>{'Strike':>7}  {'CE LTP':>8}  {'PE LTP':>8}  {'CE OI':>10}</pre>",
        ]
        for i in range(-3, 4):
            k = atm + i * step
            row = chain.get(k, {})
            ce  = row.get("ce", 0)
            pe  = row.get("pe", 0)
            oi  = row.get("ce_oi", 0)
            oi_s = f"{oi//100000:.1f}L" if oi >= 100000 else str(oi)
            atm_marker = " ◄ ATM" if k == atm else ""
            lines.append(
                f"<pre>{k:>7}  {ce:>8.2f}  {pe:>8.2f}  {oi_s:>10}{atm_marker}</pre>"
            )
        lines.append(f"\nStraddle: {_fmt_rupee(data['straddle'])}  |  PCR: {data['pcr']}")
        return "\n".join(lines)
    except Exception as e:
        return f"⚠️ Chain error: {e}"


# ── Command handler ────────────────────────────────────────────────────────────
WELCOME = (
    "👋 <b>Welcome to TradeAssist Bot!</b>\n\n"
    "You're now registered for live F&O alerts.\n\n"
    "<b>Commands:</b>\n"
    "/status  — Live spot, VIX, PCR, signal\n"
    "/setup   — Today's full F&O setup\n"
    "/alert   — Generate new trade alert\n"
    "/chain   — ATM option chain snapshot\n"
    "/nifty   — NIFTY status\n"
    "/banknifty — BANKNIFTY status\n"
    "/sensex  — SENSEX status\n"
    "/help    — This message\n\n"
    "🔔 You'll receive automatic alerts when:\n"
    "• A new trade alert is generated\n"
    "• Market opens (9:15 AM daily)\n"
    "• IV spikes above 22 (danger zone)"
)


def handle_command(chat_id: str, text: str, username: str = ""):
    text = (text or "").strip().lower().split()[0]   # just the command word
    if text in ("/start", "start"):
        _register_chat_id(chat_id, username)
        send(chat_id, WELCOME)

    elif text in ("/status", "status", "/nifty"):
        send(chat_id, fmt_status("NIFTY"))

    elif text in ("/banknifty",):
        send(chat_id, fmt_status("BANKNIFTY"))

    elif text in ("/sensex",):
        send(chat_id, fmt_status("SENSEX"))

    elif text in ("/setup",):
        _send_setup_for(chat_id, "NIFTY")

    elif text in ("/chain",):
        send(chat_id, fmt_chain("NIFTY"))

    elif text in ("/alert",):
        _generate_and_send_alert(chat_id, "NIFTY")

    elif text in ("/help",):
        send(chat_id, WELCOME)

    else:
        send(chat_id, "❓ Unknown command. Send /help to see all commands.")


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


def _generate_and_send_alert(chat_id: str, index: str):
    try:
        from marketdata.alert_engine import generate_alert
        send(chat_id, f"⚡ Generating {index} alert...")
        alert = generate_alert(index=index, timeframe="INTRADAY")
        if alert:
            send(chat_id, fmt_alert(alert))
        else:
            send(chat_id, "ℹ️ Signal confidence below threshold — no alert generated.")
    except Exception as e:
        send(chat_id, f"⚠️ Alert error: {e}")


# ── Public notification triggers (NIFTY & SENSEX only) ───────────────────────
def notify_alert(alert):
    """Call this when a new TradeAlert is created (NIFTY & SENSEX only)."""
    idx = getattr(alert, "index", None) or (alert.get("index") if isinstance(alert, dict) else "")
    if idx not in NOTIFY_INDICES:
        return
    try:
        if BOT_TOKEN:
            broadcast(fmt_alert(alert))
            logger.info("Telegram alert sent for %s %s", idx, getattr(alert, "direction", ""))
        # SMS
        from accounts.sms_service import notify_sms_alert
        notify_sms_alert(alert)
    except Exception as e:
        logger.warning("notify_alert failed: %s", e)


def notify_morning_setup(index: str = "NIFTY"):
    """Call at 9:15 AM — send today's setup via Telegram + SMS (NIFTY & SENSEX only)."""
    if index not in NOTIFY_INDICES:
        return
    try:
        from optionchain.data_cache import get as cache_get, _refresh_one
        data = cache_get(index)
        if not data:
            _refresh_one(index)
            data = cache_get(index)
        if not data:
            return
        if BOT_TOKEN:
            broadcast(fmt_setup_summary(index, data))
            logger.info("Telegram morning setup sent for %s", index)
        # SMS
        from accounts.sms_service import notify_sms_morning
        notify_sms_morning(index, data)
    except Exception as e:
        logger.warning("notify_morning_setup failed: %s", e)


def notify_iv_spike(index: str, iv: float, spot: float):
    """Broadcast when ATM IV spikes into danger zone (NIFTY & SENSEX only)."""
    if index not in NOTIFY_INDICES:
        return
    tg_msg = (
        f"<b>🚨 IV SPIKE — {index}</b>\n"
        "─" * 24 + "\n"
        f"ATM IV just hit <b>{iv:.1f}%</b> — options are expensive!\n"
        f"Spot: {_r(spot, 0)}\n\n"
        f"⚠️ <b>Avoid buying options now.</b> Wait for IV to cool below 18%."
    )
    try:
        if BOT_TOKEN:
            broadcast(tg_msg)
        # SMS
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
                params={"offset": _last_update_id + 1, "timeout": POLL_TIMEOUT,
                        "allowed_updates": ["message"]},
                timeout=POLL_TIMEOUT + 5,
            )
            if r.status_code != 200:
                time.sleep(5)
                continue

            updates = r.json().get("result", [])
            for upd in updates:
                _last_update_id = upd["update_id"]
                msg = upd.get("message", {})
                if not msg:
                    continue
                chat_id  = str(msg["chat"]["id"])
                username = msg.get("from", {}).get("username", "")
                text     = msg.get("text", "")
                if text.startswith("/"):
                    try:
                        handle_command(chat_id, text, username)
                    except Exception as e:
                        logger.warning("Command handle error: %s", e)

        except Exception as e:
            logger.debug("Telegram poll error: %s", e)
            time.sleep(10)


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
