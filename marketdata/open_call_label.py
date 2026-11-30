"""Honest wording for the War Room "Expected open" (display only).

The next-open number is the US-futures move since India's close × 0.5
(overnight_monitor.GAP_BETA). It does not include the news. On 2026-10-12 it
read "GAP-UP EXPECTED +0.25%" — exactly on the 0.25 % threshold — beside a
20-0 bearish news count, and the gap call's record so far was 1 right of 7
with an average miss of 0.37 %. A customer read it as a firm gap-up.

This adds display_label / display_note for the closed-market horizon only:
  |move| < 0.25 %          → FLAT OPEN
  0.25 % ≤ |move| < 0.40 % → MILD GAP-UP / MILD GAP-DOWN (inside the usual miss)
  ≥ 0.40 %                 → GAP-UP / GAP-DOWN EXPECTED
plus a note that the number is futures-only, and a conflict line when the
news since the close points the other way. The engine's direction, score and
every trading path are unchanged (NEWS signals are only saved in session).
"""
from __future__ import annotations

FLAT_BELOW = 0.25
MILD_BELOW = 0.40     # ≈ the average gap miss so far (open_outlook_log)


def apply(p, news_lean=None):
    """Return a copy of predict_signal's payload with display_label/display_note."""
    if not p or not p.get("ok") or p.get("horizon") != "NEXT OPEN":
        return p
    out = dict(p)
    mv = float(p.get("predicted_move") or 0)
    a = abs(mv)
    up = mv > 0
    if a < FLAT_BELOW:
        label = "FLAT OPEN"
    elif a < MILD_BELOW:
        label = "MILD GAP-UP" if up else "MILD GAP-DOWN"
    else:
        label = "GAP-UP EXPECTED" if up else "GAP-DOWN EXPECTED"
    src = ((p.get("gift_nifty") or {}).get("source") or "")
    if src.startswith("GIFT Nifty ("):
        notes = ["From real GIFT Nifty since India's close — it already prices the US session, news and Asia."]
    else:
        notes = ["From US futures since the close only — not the GIFT Nifty quote, and the news is not in "
                 "this number. Check real GIFT Nifty before 9:15."]
    if FLAT_BELOW <= a < MILD_BELOW:
        notes.append(f"{mv:+.2f}% is small — gap estimates have missed by about {MILD_BELOW:.1f}% on average.")
    lean = str(news_lean or "").upper()
    if a >= FLAT_BELOW and lean in ("BULLISH", "BEARISH") and (lean == "BULLISH") != up:
        notes.append(f"News since the close is {lean.lower()}, so they disagree — expect a choppy open "
                     "and skip the first 15 minutes.")
        out["display_conflict"] = True
    out["display_label"] = label
    out["display_note"] = " ".join(notes)
    return out
