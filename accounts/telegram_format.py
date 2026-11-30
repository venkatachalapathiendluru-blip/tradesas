"""
One look for every Telegram alert.

Telegram has no CSS; it renders a small HTML subset (<b> <i> <code> <pre>
<blockquote> <a>). Everything dynamic goes through ``esc`` so a reason such as
"PCR < 0.7 & RSI_14 > 60" can never make Telegram reject the whole message
(the old Markdown senders did exactly that for any _ * ` in the text).

Layout:  HEADER (emoji + bold title)  /  rule  /  label: <code>value</code> rows
         /  optional quoted note  /  italic footer
"""
from __future__ import annotations

import html
import re

RULE = "━━━━━━━━━━━━━━━━"


def esc(v) -> str:
    return html.escape("" if v is None else str(v), quote=False)


def inr(v, dec: int = 0) -> str:
    try:
        return f"₹{float(v):,.{dec}f}"
    except (TypeError, ValueError):
        return "₹-"


def signed_inr(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "₹-"
    return f"{'+' if f >= 0 else '-'}₹{abs(f):,.0f}"


def code(v) -> str:
    return f"<code>{esc(v)}</code>"


def row(label: str, value, bold_value: bool = False) -> str:
    v = f"<b>{esc(value)}</b>" if bold_value else code(value)
    return f"{esc(label)}  {v}"


def card(title: str, rows: list[str], note: str = "", footer: str = "", emoji: str = "") -> str:
    out = [f"{emoji} <b>{esc(title)}</b>".strip(), RULE, *rows]
    if note:
        out += ["", f"<blockquote>{esc(note)[:400]}</blockquote>"]
    if footer:
        out += ["", f"<i>{esc(footer)}</i>"]
    return "\n".join(out)


_TAG = re.compile(r"<[^>]+>")


def strip_tags(text: str) -> str:
    """Plain-text fallback for a message Telegram refused to parse."""
    return html.unescape(_TAG.sub("", text or ""))


_BOLD = re.compile(r"\*([^*\n]+)\*")
_CODE = re.compile(r"`([^`\n]+)`")


def markdown_to_html(text: str) -> str:
    """Legacy ``*bold*`` / `code` senders -> safe HTML (everything else escaped)."""
    s = esc(text)
    s = _CODE.sub(r"<code>\1</code>", s)
    return _BOLD.sub(r"<b>\1</b>", s)


# ── concrete alerts ──────────────────────────────────────────────────────────
def fmt_signal_row(signal, source_label: str = "") -> str:
    """A saved TradeSignal as a Telegram card."""
    is_ce = signal.direction == "CE"
    mid = (float(signal.entry_lo or 0) + float(signal.entry_hi or 0)) / 2

    def pct(v):
        try:
            return f"{(float(v) - mid) / mid * 100:+.0f}%" if mid else ""
        except (TypeError, ValueError):
            return ""

    rows = [
        f"{'🟢' if is_ce else '🔴'} Buy  <b>{esc(signal.index)} {esc(signal.strike)} {'CALL' if is_ce else 'PUT'}</b>",
        row("Entry   ", f"{float(signal.entry_lo or 0):.1f} – {float(signal.entry_hi or 0):.1f}"),
        row("Stop    ", f"{float(signal.stop_loss or 0):.1f}  ({pct(signal.stop_loss)})"),
        row("Target 1", f"{float(signal.target1 or 0):.1f}  ({pct(signal.target1)})"),
        row("Target 2", f"{float(signal.target2 or 0):.1f}  ({pct(signal.target2)})"),
        "",
        row("Confidence", f"{signal.confidence} ({int(signal.confidence_score or 0)}/100)"),
        row("VIX / PCR", f"{float(signal.vix or 0):.1f} / {float(signal.pcr or 0):.2f}"),
    ]
    src = f"{source_label or signal.strategy_source} · #{signal.pk}"
    return card(f"{signal.index} signal", rows, note=signal.reason or "", footer=f"Source: {src} · Book half at T1, trail the rest", emoji="📡")


def fmt_trade_event(trade, event: str) -> str:
    """Own-trade opened / closed notification."""
    mode = "PAPER" if trade.paper_trade else "LIVE"
    leg = f"{trade.index} {trade.strike} {trade.option_type}"
    if event == "OPEN":
        rows = [
            row("Contract", leg, bold_value=True),
            row("Quantity", f"{trade.quantity} ({trade.lots} lot{'s' if trade.lots != 1 else ''})"),
            row("Entry   ", inr(trade.entry_price, 2)),
            row("Stop    ", inr(trade.sl_price, 2)),
            row("Target  ", inr(trade.target_price, 2)),
        ]
        return card(f"{mode} trade opened", rows, footer="Managed automatically: stop, target, trail, time stop", emoji="🟢")
    pnl = float(trade.pnl or 0)
    rows = [
        row("Contract", leg, bold_value=True),
        row("Exit    ", f"{inr(trade.exit_price, 2)}  ({trade.exit_reason or '-'})"),
        row("P&L     ", signed_inr(pnl), bold_value=True),
    ]
    return card(f"{mode} trade closed", rows, emoji="✅" if pnl >= 0 else "🔴")


# ── per-account watermark (leak tracing) ─────────────────────────────────────
# A visible "ID ABC123" footer deters casual forwarding; an invisible fingerprint
# (zero-width characters after the title) survives copy-paste in most apps and lets
# us identify the source account of a leaked message.
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"        # 32 symbols = 5 bits each
_ZW0, _ZW1, _ZWSTART = "\u200b", "\u200c", "\u200d"


def embed_fingerprint(text: str, tag: str) -> str:
    """Hide ``tag`` after the first line of ``text`` (invisible in Telegram)."""
    try:
        bits = "".join(f"{_ALPHABET.index(c):05b}" for c in tag.upper())
    except ValueError:
        return text
    hidden = _ZWSTART + "".join(_ZW1 if b == "1" else _ZW0 for b in bits)
    head, sep, tail = text.partition("\n")
    return head + hidden + sep + tail


def extract_fingerprint(text: str) -> str:
    """The tag hidden in a message, or '' if none."""
    i = (text or "").find(_ZWSTART)
    if i < 0:
        return ""
    bits = []
    for ch in text[i + 1:]:
        if ch == _ZW0:
            bits.append("0")
        elif ch == _ZW1:
            bits.append("1")
        else:
            break
    if len(bits) % 5 or not bits:
        return ""
    return "".join(_ALPHABET[int("".join(bits[k:k + 5]), 2)] for k in range(0, len(bits), 5))


def apply_watermark(text: str, tag: str) -> str:
    """Visible footer + invisible fingerprint for one account's copy of a message."""
    if not tag:
        return text
    return embed_fingerprint(text, tag) + f"\n<i>ID {esc(tag)} · for your account only</i>"
