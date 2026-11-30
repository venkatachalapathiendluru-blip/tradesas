"""CE–PE Meeting Point — option-buyer breakout of the ATM "meeting" candle.

Research / display only: nothing here feeds TradeSignal, alerts, AutoTrade or
risk controls. A new engine reaches users only through stage promotion, and
this one has not been proven (see ``manage.py meet_point_backtest``).

Idea: at the open the ATM call and put trade at about the same premium. The
3-minute candle where their price ranges overlap ("meet") is a balance point.
Whichever leg later trades above the meeting candle's HIGH (the higher of the
two legs' highs) shows the side the market chose — buy that leg.

Rules (fixed before the first backtest, NOT tuned on its results):
  1. Strike  — ATM of the 09:15 index open (rounded to the strike step),
               nearest expiry; the same strike for CE and PE all day.
  2. Candles — 3-minute, clock-aligned to 09:15, built from 1-minute bars.
  3. Meet    — the first 3-minute candle starting 09:15–MEET_LAST where the CE
               and PE ranges overlap: max(lows) <= min(highs).
               MEET_H = max(CE high, PE high); MEET_L = min(CE low, PE low).
  4. Entry   — after the meet candle, the first 1-minute bar (up to
               LAST_ENTRY) where a leg trades above MEET_H → buy that leg at
               max(MEET_H, that bar's open) (a stop-buy, gap-aware). Both legs
               through MEET_H in the same minute → no trade (order unknown).
               One trade per index per day.
  5. Stop    — the bought leg's own meet-candle low, never more than
               MAX_SL_PCT below entry. Hit intrabar (hard stop).
  6. Targets — T1 = +T1_PCT (per index), T2 = +25 %, T3 = +50 % → exit all at T3.
  7. Trail   — T1 touched → stop = entry +5 % (cost lock, same as AutoTrade);
               T2 touched → stop = T1. A trailed stop exits on a 3-minute CLOSE
               below it (an intrabar wick does not shake it out).
  8. Time    — anything still open is closed at EXIT_TIME.

All premiums are the OPTION's, so theta/IV are inside the numbers — unlike the
index-point opening-range backtests.
"""

from __future__ import annotations

import datetime as dt
from typing import Dict, List, Optional, Sequence

from marketdata.opening_candles import IST, SESSION_OPEN, Bar

TF_MIN = 3
MEET_LAST = dt.time(11, 0)
LAST_ENTRY = dt.time(13, 30)
EXIT_TIME = dt.time(15, 15)
MAX_SL_PCT = 20.0
LOCK_PCT = 5.0
T1_PCT = {"NIFTY": 16.66, "SENSEX": 12.5, "BANKNIFTY": 12.5}
T2_PCT = 25.0
T3_PCT = 50.0


# Live rules v2 (20 Oct 2026). Published rules stay the function defaults;
# the page runs these. Backtest on captured quotes (12 trades, NIFTY+SENSEX):
# 83 % win, +663 pts, ₹21k, both halves ≥ break-even — vs published 59 %,
# first half −₹6.3k. Chosen as sensible rules (BANKNIFTY 1/4 wins, late
# breakouts fight decay), but picked after seeing the data: keep tracking.
LIVE_RULES = {"trail": "hit", "confirm": "close", "last_entry": dt.time(10, 0)}
LIVE_INDICES = ("NIFTY", "SENSEX")


def config(index: str, last_entry: Optional[dt.time] = None) -> Dict:
    return {"tf_min": TF_MIN, "meet_last": MEET_LAST.strftime("%H:%M"),
            "last_entry": (last_entry or LAST_ENTRY).strftime("%H:%M"), "exit_time": EXIT_TIME.strftime("%H:%M"),
            "max_sl_pct": MAX_SL_PCT, "lock_pct": LOCK_PCT,
            "t1_pct": T1_PCT.get(index.upper(), 12.5), "t2_pct": T2_PCT, "t3_pct": T3_PCT}


def atm_strike(spot: float, step: int) -> int:
    return int(round(spot / step) * step)


def candles(bars: Sequence[Bar], minutes: int = TF_MIN, now: Optional[dt.datetime] = None) -> List[Bar]:
    """Clock-aligned ``minutes`` candles from 1-minute bars (oldest first).

    Buckets start at 09:15 + k·minutes. A bucket is built from whichever of its
    minutes are present (captured snapshot data has gaps); with ``now`` given,
    a bucket still forming (end > now) is left out."""
    groups: Dict[dt.datetime, List[Bar]] = {}
    for b in bars:
        t = b.t.astimezone(IST)
        open_ = IST.localize(dt.datetime.combine(t.date(), SESSION_OPEN))
        k = int((t - open_).total_seconds() // 60) // minutes
        if k < 0:
            continue
        groups.setdefault(open_ + dt.timedelta(minutes=k * minutes), []).append(b)
    out = []
    for start in sorted(groups):
        if now is not None and start + dt.timedelta(minutes=minutes) > now:
            continue
        g = groups[start]
        out.append(Bar(start, g[0].o, max(x.h for x in g), min(x.l for x in g), g[-1].c))
    return out


def find_meet(ce3: Sequence[Bar], pe3: Sequence[Bar]) -> Optional[Dict]:
    """First 3-minute candle (start ≤ MEET_LAST) where CE and PE ranges overlap."""
    pe_at = {b.t: b for b in pe3}
    for c in ce3:
        if c.t.astimezone(IST).time() > MEET_LAST:
            break
        p = pe_at.get(c.t)
        if p is None:
            continue
        if max(c.l, p.l) <= min(c.h, p.h):
            return {"t": c.t, "ce_h": c.h, "ce_l": c.l, "pe_h": p.h, "pe_l": p.l,
                    "high": max(c.h, p.h), "low": min(c.l, p.l)}
    return None


def find_meet_chain(chain: Dict[int, Dict[str, Sequence[Bar]]],
                    now: Optional[dt.datetime] = None) -> Optional[int]:
    """Strike whose CE and PE meet first (earliest overlapping 3-minute candle,
    start ≤ MEET_LAST) across ``chain`` = {strike: {"CE": bars, "PE": bars}}.
    A strike's CE and PE trade close together when spot passes through it, so
    this finds a meeting point on trending days where the 09:15 ATM never meets.
    Ties (same candle) go to the smallest |CE close − PE close|."""
    best = None
    for k, legs in chain.items():
        if not legs.get("CE") or not legs.get("PE"):
            continue
        c3, p3 = candles(legs["CE"], now=now), candles(legs["PE"], now=now)
        m = find_meet(c3, p3)
        if not m:
            continue
        pe_at = {b.t: b for b in p3}
        ce_at = {b.t: b for b in c3}
        gap = abs(ce_at[m["t"]].c - pe_at[m["t"]].c)
        key = (m["t"], gap)
        if best is None or key < best[0]:
            best = (key, k)
    return best[1] if best else None


def run_chain(index: str, chain: Dict[int, Dict[str, Sequence[Bar]]],
              now: Optional[dt.datetime] = None, trail: str = "prev") -> Dict:
    """Like ``run`` but the strike is the first one whose CE and PE meet
    (research variant "dynamic strike"). Adds ``strike`` to the result."""
    k = find_meet_chain(chain, now=now)
    if k is None:
        out = {"status": "NO_DATA" if not chain else "NO_MEET", "meet": None, "trade": None,
               "events": [], "config": config(index), "strike": None}
        if now is not None and now.astimezone(IST).time() <= MEET_LAST:
            out["status"] = "WAIT_MEET"
        return out
    out = run(index, chain[k]["CE"], chain[k]["PE"], now=now, trail=trail)
    out["strike"] = k
    return out


def _ev(events, t, kind, side, price, text):
    events.append({"t": t.astimezone(IST).strftime("%H:%M"), "kind": kind, "side": side,
                   "price": round(price, 2) if price is not None else None, "text": text})


def run(index: str, ce_bars: Sequence[Bar], pe_bars: Sequence[Bar],
        now: Optional[dt.datetime] = None, trail: str = "prev", confirm: str = "touch",
        last_entry: Optional[dt.time] = None) -> Dict:
    """Walk one session. ``ce_bars``/``pe_bars`` are the ATM legs' 1-minute
    bars (IST-aware, oldest first). ``now`` (live) hides bars still forming.

    Returns {status, meet, trade, events, config}. status is one of
    NO_DATA, WAIT_MEET, NO_MEET, WAIT_BREAK, NO_TRADE, AMBIGUOUS, OPEN, CLOSED."""
    cfg = config(index)
    if now is not None:
        ce_bars = [b for b in ce_bars if b.t + dt.timedelta(minutes=1) <= now]
        pe_bars = [b for b in pe_bars if b.t + dt.timedelta(minutes=1) <= now]
    out = {"status": "NO_DATA", "meet": None, "trade": None, "events": [], "config": cfg}
    if not ce_bars or not pe_bars:
        return out
    events = out["events"]
    ce3, pe3 = candles(ce_bars, now=now), candles(pe_bars, now=now)
    meet = find_meet(ce3, pe3)
    last_t = min(ce_bars[-1].t, pe_bars[-1].t).astimezone(IST)
    if meet is None:
        out["status"] = "WAIT_MEET" if last_t.time() <= MEET_LAST else "NO_MEET"
        return out
    out["meet"] = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in meet.items()}
    out["meet"]["t"] = meet["t"].astimezone(IST).strftime("%H:%M")
    _ev(events, meet["t"], "MEET", "", meet["high"],
        f"CE {meet['ce_l']:.2f}–{meet['ce_h']:.2f} · PE {meet['pe_l']:.2f}–{meet['pe_h']:.2f}"
        f" → buy the leg that trades above {meet['high']:.2f}")

    after = meet["t"] + dt.timedelta(minutes=TF_MIN)
    cutoff = last_entry or LAST_ENTRY
    if confirm == "close":
        # Research variant: enter only when a 3-minute candle CLOSES above the
        # meet high (a wick through it is not enough); fill at that close.
        c_at = {"CE": {c.t: c for c in ce3 if c.t >= after}, "PE": {c.t: c for c in pe3 if c.t >= after}}
        legs = {s_: {c.t + dt.timedelta(minutes=TF_MIN - 1): Bar(c.t + dt.timedelta(minutes=TF_MIN - 1), c.c, c.c, c.c, c.c)
                     for c in c_at[s_].values() if c.c > meet["high"]} for s_ in ("CE", "PE")}
        legs = {s_: {t_: b_ for t_, b_ in legs[s_].items()} for s_ in legs}
    else:
        legs = {"CE": {b.t: b for b in ce_bars if b.t >= after},
                "PE": {b.t: b for b in pe_bars if b.t >= after}}
    side = entry = entry_t = None
    for t in sorted(set(legs["CE"]) | set(legs["PE"])):
        if t.astimezone(IST).time() > cutoff:
            break
        hit = [s for s in ("CE", "PE") if t in legs[s] and legs[s][t].h > meet["high"]]
        if len(hit) == 2:
            out["status"] = "AMBIGUOUS"
            _ev(events, t, "INFO", "", meet["high"], "Both legs crossed the meet high in one minute — no trade")
            return out
        if hit:
            side, entry_t = hit[0], t
            entry = max(meet["high"], legs[side][t].o)
            break
    if side is None:
        out["status"] = "WAIT_BREAK" if last_t.time() <= cutoff else "NO_TRADE"
        return out

    leg_low = meet["ce_l"] if side == "CE" else meet["pe_l"]
    sl = max(leg_low, entry * (1 - MAX_SL_PCT / 100))
    bars, c3 = (ce_bars, ce3) if side == "CE" else (pe_bars, pe3)
    out["trade"] = walk(index, side, bars, c3, entry_t, entry, sl, events,
                        note=f"{side} above meet high {meet['high']:.2f}", trail=trail)
    out["status"] = out["trade"]["status"]
    return out


def walk(index: str, side: str, bars: Sequence[Bar], c3: Sequence[Bar], entry_t: dt.datetime,
         entry: float, sl: float, events: Optional[list] = None, note: str = "", trail: str = "prev") -> Dict:
    """Manage one long option position from ``entry_t`` by rules 5–8.
    ``bars``: the leg's 1-minute bars; ``c3``: its 3-minute candles.

    ``trail``: "prev" (default) — T1 hit → stop cost +5 %, T2 hit → stop T1;
    "hit" — stop moves to the level just hit (T1 → T1, T2 → T2), as a friend's
    NIFTY trade log showed (20 Oct 2026). Research variant, see backtest."""
    events = [] if events is None else events
    cfg = config(index)
    t1 = entry * (1 + cfg["t1_pct"] / 100)
    t2 = entry * (1 + T2_PCT / 100)
    t3 = entry * (1 + T3_PCT / 100)
    trade = {"side": side, "entry": round(entry, 2), "entry_at": entry_t.astimezone(IST).strftime("%H:%M"),
             "sl": round(sl, 2), "t1": round(t1, 2), "t2": round(t2, 2), "t3": round(t3, 2),
             "stop": round(sl, 2), "stage": 0, "status": "OPEN", "exit": None, "exit_at": None,
             "reason": "", "high": round(entry, 2)}
    _ev(events, entry_t, "ENTRY", side, entry,
        f"{note + ' · ' if note else ''}SL {sl:.2f} · T1 {t1:.2f} / T2 {t2:.2f} / T3 {t3:.2f}")

    def close(t, px, reason):
        trade.update(status="CLOSED", exit=round(px, 2), exit_at=t.astimezone(IST).strftime("%H:%M"),
                     reason=reason)
        _ev(events, t, "EXIT", side, px, reason)

    stop, stage = sl, 0
    closes3 = {c.t + dt.timedelta(minutes=TF_MIN - 1): c for c in c3}
    for b in bars:
        if b.t < entry_t:
            continue
        if b.t.astimezone(IST).time() >= EXIT_TIME:
            close(b.t, b.o, f"TIME {EXIT_TIME:%H:%M}")
            break
        trade["high"] = round(max(trade["high"], b.h), 2)
        # Initial stop is hard (intrabar); the entry minute itself only counts
        # after the fill, so a stop there is checked from the next bar.
        if stage == 0 and b.t > entry_t and b.l <= stop:
            close(b.t, min(stop, b.o), "SL")
            break
        if b.h >= t3:
            close(b.t, t3, f"TARGET T3 +{T3_PCT:g}%")  # resting limit: fills at T3, not the gap
            break
        if stage < 2 and b.h >= t2:
            stage, stop = 2, max(stop, t2 if trail == "hit" else t1)
            _ev(events, b.t, "TRAIL", side, t2, f"T2 +{T2_PCT:g}% hit → SL {stop:.2f} (close below), next T3 {t3:.2f}")
        elif stage < 1 and b.h >= t1:
            stage, stop = 1, max(stop, t1 if trail == "hit" else entry * (1 + LOCK_PCT / 100))
            _ev(events, b.t, "TRAIL", side, t1,
                f"T1 +{cfg['t1_pct']:g}% hit → SL {stop:.2f} (close below), next T2 {t2:.2f}")
        c = closes3.get(b.t)
        if stage > 0 and c is not None and c.c < stop:
            close(b.t, c.c, f"TRAIL SL (3-min close below {stop:.2f})")
            break
    trade["stop"], trade["stage"] = round(stop, 2), stage
    if trade["exit"] is not None:
        trade["points"] = round(trade["exit"] - trade["entry"], 2)
        trade["pnl_pct"] = round((trade["exit"] / trade["entry"] - 1) * 100, 2)
    return trade


# ── presentation helpers (pure; used by the page) ──────────────────────────

def _levels(index: str, entry: float, leg_low: float) -> Dict:
    cfg = config(index)
    sl = max(leg_low, entry * (1 - MAX_SL_PCT / 100))
    return {"entry": round(entry, 2), "sl": round(sl, 2), "sl_pct": round((1 - sl / entry) * 100, 1),
            "t1": round(entry * (1 + cfg["t1_pct"] / 100), 2), "t2": round(entry * (1 + T2_PCT / 100), 2),
            "t3": round(entry * (1 + T3_PCT / 100), 2)}


def plans(index: str, meet: Optional[Dict]) -> Dict:
    """If-then plans for both legs while waiting for the break (entry ≈ meet
    high; a gap above it fills higher and the levels move with the fill)."""
    if not meet:
        return {}
    return {"CE": _levels(index, meet["high"], meet["ce_l"]), "PE": _levels(index, meet["high"], meet["pe_l"])}


def steps(res: Dict) -> List[Dict]:
    """Progress: Meet → Break → T1 → T2 → Exit, each done / active / todo."""
    st, t = res.get("status"), res.get("trade") or {}
    stage = t.get("stage", 0)
    done = [bool(res.get("meet")), bool(t), stage >= 1, stage >= 2, st == "CLOSED"]
    labels = ["Meet", "Break", "T1", "T2", "Exit"]
    first_open = next((i for i, d in enumerate(done) if not d), None)
    if str(t.get("reason", "")).startswith("TARGET T3"):
        done[2] = done[3] = True  # a jump straight to T3 passed T1/T2 too
    # Closed: steps not reached are skipped, never "active".
    dead = st in ("NO_MEET", "NO_TRADE", "AMBIGUOUS", "NO_DATA", "CLOSED")
    return [{"label": lab, "state": "done" if d else ("skip" if dead else ("active" if i == first_open else "todo"))}
            for i, (lab, d) in enumerate(zip(labels, done))]


def advice(index: str, res: Dict, ltp: Optional[float] = None, expiry_day: bool = False,
           live: bool = True, rules: Optional[Dict] = None) -> Dict:
    """One plain-language instruction for an option buyer: {tone, title, detail}.
    tone: wait | ready | go | hold | done | skip. ``rules`` = the run's options
    (e.g. LIVE_RULES) so the text matches what the engine actually does."""
    rules = rules or {}
    st, m, t = res.get("status"), res.get("meet"), res.get("trade")
    cfg = config(index, rules.get("last_entry"))
    brk = "closes a 3-min candle above" if rules.get("confirm") == "close" else "trades above"
    warn = " Expiry day — premiums swing hard; 1 lot only." if expiry_day else ""
    if st == "NO_DATA":
        return {"tone": "skip", "title": "No data yet", "detail": "Waiting for the ATM call and put candles."}
    if st == "WAIT_MEET":
        return {"tone": "wait", "title": "Wait — CE and PE have not met yet",
                "detail": f"Checking each 3-min candle until {cfg['meet_last']}. No trade before they meet." + warn}
    if st == "NO_MEET":
        return {"tone": "skip", "title": "No setup today",
                "detail": f"CE and PE never overlapped by {cfg['meet_last']} — the market picked a side at the "
                          "open. Don't chase it with this setup."}
    if st == "WAIT_BREAK":
        p = plans(index, m)
        return {"tone": "ready", "title": f"Ready — buy the leg that {brk} {m['high']:.2f}",
                "detail": f"CE above {m['high']:.2f} → stop {p['CE']['sl']:.2f}, T1 {p['CE']['t1']:.2f}. "
                          f"PE above {m['high']:.2f} → stop {p['PE']['sl']:.2f}, T1 {p['PE']['t1']:.2f}. "
                          f"Valid until {cfg['last_entry']}; first leg to break wins, only one trade." + warn}
    if st == "AMBIGUOUS":
        return {"tone": "skip", "title": "No trade — both legs broke together",
                "detail": "CE and PE crossed the meet high in the same minute; the direction is unclear."}
    if st == "NO_TRADE":
        return {"tone": "skip", "title": "No trade today",
                "detail": f"Neither leg broke the meet high before {cfg['last_entry']}. Fresh entries this late "
                          "lose to time decay."}
    side = t["side"]
    if st == "OPEN":
        nxt = {0: ("T1", t["t1"]), 1: ("T2", t["t2"]), 2: ("T3", t["t3"])}[t["stage"]]
        how = "hard stop" if t["stage"] == 0 else "exit on a 3-min close below"
        now = f" LTP {ltp:.2f}." if ltp is not None else ""
        title = f"Bought {side} at {t['entry']:.2f} — hold"
        return {"tone": "hold" if t["stage"] else "go", "title": title,
                "detail": f"Stop {t['stop']:.2f} ({how}). Next {nxt[0]} {nxt[1]:.2f}.{now} "
                          f"Exit everything by {cfg['exit_time']}." + warn}
    pts = t.get("points", 0)
    return {"tone": "done", "title": f"Done for today — {side} {'+' if pts >= 0 else ''}{pts:.2f} pts",
            "detail": f"Bought {t['entry']:.2f} at {t['entry_at']}, sold {t['exit']:.2f} at {t['exit_at']} "
                      f"({t['reason']}). One trade a day — no re-entry."}


def follow(index: str, res: Dict, side: str, bars: Sequence[Bar], now: Optional[dt.datetime] = None,
           atm: Optional[int] = None, strike: Optional[int] = None, step: int = 50, trail: str = "prev") -> Dict:
    """Map today's ATM meet-point trigger onto another contract (the user's
    strike/side). The trigger is still the ATM break — a far strike's CE and
    PE are never near each other, so they cannot "meet" on their own. Entry is
    that contract's price in the trigger minute; stop % and targets copy the
    ATM trade's geometry."""
    if now is not None:
        bars = [b for b in bars if b.t + dt.timedelta(minutes=1) <= now]
    out = {"side": side, "strike": strike, "status": "NO_DATA", "trade": None, "ltp": None, "notes": []}
    if atm and strike is not None:
        away = abs(strike - atm) // max(step, 1)
        itm = (side == "CE" and strike < atm) or (side == "PE" and strike > atm)
        if away >= 4 and not itm:
            out["notes"].append(f"{away} strikes OTM — moves fewer ₹ per index point and decays faster than ATM.")
        elif away >= 4:
            out["notes"].append(f"{away} strikes ITM — costs more per lot; behaves closer to the index.")
    if not bars:
        out["notes"].append("No candles for this contract yet.")
        return out
    out["ltp"] = round(bars[-1].c, 2)
    t = res.get("trade")
    if not t:
        out["status"] = "WAIT"
        out["notes"].insert(0, "Waiting for the ATM trigger — your levels appear the minute it breaks.")
        return out
    if t["side"] != side:
        out["status"] = "AGAINST"
        out["notes"].insert(0, f"The meeting point chose {t['side']} at {t['entry_at']}; a {side} is the other "
                               f"side. Skip it, or follow {t['side']} {strike}.")
        return out
    day = bars[0].t.astimezone(IST).date()
    entry_t = IST.localize(dt.datetime.combine(day, dt.datetime.strptime(t["entry_at"], "%H:%M").time()))
    after = [b for b in bars if b.t >= entry_t]
    if not after:
        out["notes"].insert(0, "No candle for this contract at the trigger minute.")
        return out
    sl_frac = t["sl"] / t["entry"]
    tr = walk(index, side, bars, candles(bars, now=now), after[0].t, after[0].o, after[0].o * sl_frac, trail=trail)
    out.update(status=tr["status"], trade=tr)
    if after[0].t != entry_t:
        out["notes"].insert(0, f"No quote at {t['entry_at']}; priced at {after[0].t.astimezone(IST):%H:%M}.")
    return out
