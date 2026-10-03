"""
Causal backtest harness for index price-action rules.

Why it exists: the first price-action backtest (142 sessions) looked excellent
(+0.67R/trade) and then LOST (-0.58R/trade net) on 192 untouched sessions. A
rule is only believable if it survives data it was never tuned on, so this
harness always reports

  * the strategy AND a CONTROL — the same trend filter and the same stop /
    target geometry entered at random timing — so market drift is not
    mistaken for skill;
  * results per calendar third, so a one-regime result shows up as an
    inconsistent column instead of a flattering total;
  * costs (default 0.13R per trade ≈ brokerage + STT + bid/ask on an ATM
    option risking ~11% of premium).

Rules of the test (no look-ahead):
  * a signal uses only 5-minute bars that have CLOSED;
  * entry = open of the first 1-minute bar after the signal bar closes;
  * stop / T1 / T2 are checked on 1-minute bars; if a stop and a target fall in
    the same minute the STOP wins;
  * scaled model: half off at T1 (stop to entry), rest to T2 or breakeven;
  * everything is flat by 15:15.

Prices are index points; R = multiples of the trade's initial risk.
"""
from __future__ import annotations

import datetime as dt
import math
import statistics as st
from collections import defaultdict
from typing import Dict, List, Optional, Sequence

from marketdata.price_action_engine import (
    Bar, DayContext, PAConfig, aggregate_bars, atr, daily_trend, ema, find_setups,
    htf_bias, structure,
)

EOD = dt.time(15, 15)
DEFAULT_COST_R = 0.13
UPSTOX_KEYS = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX",
}


# ── data ─────────────────────────────────────────────────────────────────────

def bars_from_candles(rows: Sequence[Sequence]) -> List[Bar]:
    """Upstox candle rows [iso_time, o, h, l, c, ...] → 1-minute Bars, oldest first."""
    seen, out = set(), []
    for r in sorted(rows, key=lambda x: x[0]):
        if r[0] in seen:
            continue
        seen.add(r[0])
        out.append(Bar(dt.datetime.fromisoformat(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])))
    return out


def fetch_index_history(index: str, start: dt.date, end: dt.date, token: Optional[str] = None,
                        chunk_days: int = 20, pause: float = 0.4) -> List[Sequence]:
    """1-minute candles for ``index`` between ``start`` and ``end`` (inclusive)
    from Upstox's historical endpoint, in ≤20-day chunks (the API caps the
    range). Uses the platform token from the cache when none is given."""
    import time
    from urllib.parse import quote

    import requests
    from django.core.cache import cache

    token = token or cache.get("upstox_access_token")
    if not token:
        raise RuntimeError("No Upstox token — log in to Upstox first.")
    key = quote(UPSTOX_KEYS[index.upper()], safe="")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    rows: List[Sequence] = []
    to = end
    while to >= start:
        frm = max(start, to - dt.timedelta(days=chunk_days - 1))
        r = requests.get(
            f"https://api.upstox.com/v2/historical-candle/{key}/1minute/{to}/{frm}",
            headers=headers, timeout=20,
        )
        if r.status_code == 200:
            rows += (r.json().get("data") or {}).get("candles") or []
        time.sleep(pause)
        to = frm - dt.timedelta(days=1)
    return rows


def _upstox_get(path: str, token: Optional[str] = None) -> Sequence[Sequence]:
    """GET a candles endpoint; returns the candle rows ([] on any failure)."""
    import requests
    from django.core.cache import cache

    token = token or cache.get("upstox_access_token")
    if not token:
        return []
    try:
        r = requests.get(f"https://api.upstox.com/v2/historical-candle/{path}",
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                         timeout=15)
        if r.status_code != 200:
            return []
        return (r.json().get("data") or {}).get("candles") or []
    except Exception:
        return []


def fetch_index_intraday(index: str, token: Optional[str] = None) -> Sequence[Sequence]:
    """Today's 1-minute candles so far (the endpoint only serves the running session)."""
    from urllib.parse import quote

    return _upstox_get(f"intraday/{quote(UPSTOX_KEYS[index.upper()], safe='')}/1minute", token)


def fetch_index_daily(index: str, start: dt.date, end: dt.date, token: Optional[str] = None) -> Sequence[Sequence]:
    """Daily candles [iso_date, o, h, l, c, …] between ``start`` and ``end``."""
    from urllib.parse import quote

    return _upstox_get(f"{quote(UPSTOX_KEYS[index.upper()], safe='')}/day/{end}/{start}", token)


# ── trade simulation ─────────────────────────────────────────────────────────

def simulate(m1: Sequence[Bar], k0: int, long: bool, entry: float, stop: float, risk: float,
             t1_r: float = 1.0, t2_r: float = 2.0) -> Dict:
    """Walk 1-minute bars from index ``k0`` (the entry bar). Returns
    {"R1": all-in-at-T1 result, "Rs": scaled result, "out": outcome}."""
    sgn = 1 if long else -1
    t1 = entry + sgn * t1_r * risk
    t2 = entry + sgn * t2_r * risk
    day = m1[k0].t.date()
    hit1 = False
    for k in range(k0, len(m1)):
        b = m1[k]
        if b.t.date() != day or b.t.time() > EOD:
            r_open = sgn * (m1[k - 1].c - entry) / risk
            return {"R1": t1_r if hit1 else r_open,
                    "Rs": (0.5 * t1_r + 0.5 * r_open) if hit1 else r_open,
                    "out": "EOD+" if hit1 else "EOD"}
        if not hit1:
            if (b.l <= stop) if long else (b.h >= stop):
                return {"R1": -1.0, "Rs": -1.0, "out": "STOP"}
            if (b.h >= t1) if long else (b.l <= t1):
                hit1 = True
                if (b.h >= t2) if long else (b.l <= t2):
                    return {"R1": t1_r, "Rs": 0.5 * t1_r + 0.5 * t2_r, "out": "T2"}
        else:
            if (b.l <= entry) if long else (b.h >= entry):
                return {"R1": t1_r, "Rs": 0.5 * t1_r, "out": "T1>BE"}
            if (b.h >= t2) if long else (b.l <= t2):
                return {"R1": t1_r, "Rs": 0.5 * t1_r + 0.5 * t2_r, "out": "T2"}
    r_open = sgn * (m1[-1].c - entry) / risk
    return {"R1": t1_r if hit1 else r_open,
            "Rs": (0.5 * t1_r + 0.5 * r_open) if hit1 else r_open, "out": "EOD"}


# ── the walk ─────────────────────────────────────────────────────────────────

def _daily(m1: Sequence[Bar], band: float):
    days = defaultdict(list)
    for b in m1:
        days[b.t.date()].append(b)
    keys = sorted(days)
    ohlc = {d: (days[d][0].o, max(x.h for x in days[d]), min(x.l for x in days[d]), days[d][-1].c) for d in keys}
    closes = [ohlc[d][3] for d in keys]
    e20 = ema(closes, 20)
    prev = {}
    for n in range(21, len(keys)):                 # need a settled EMA20
        prev[keys[n]] = (ohlc[keys[n - 1]], daily_trend(closes[n - 1], e20[n - 1], band))
    return prev


def run_backtest(m1: Sequence[Bar], cfg: Optional[PAConfig] = None, index: str = "",
                 control: bool = False, control_risk_atr: float = 1.5, control_every: int = 6) -> List[Dict]:
    """Signals (or CONTROL trades) for one index. See module docstring."""
    cfg = cfg or PAConfig()
    m1 = list(m1)
    b5 = aggregate_bars(m1, 5, base_minutes=1)
    pos1 = {b.t: k for k, b in enumerate(m1)}
    prev = _daily(m1, cfg.daily_band)
    out: List[Dict] = []
    last_sig: Dict = {}
    for i in range(60, len(b5)):
        b = b5[i]
        d = b.t.date()
        if d not in prev or not (cfg.first_entry <= b.t.time() <= cfg.last_entry):
            continue
        (_, ph, pl, pc), dtr = prev[d]
        today = [x for x in b5[max(0, i - 80): i + 1] if x.t.date() == d]
        orb = [x for x in today if x.t.time() < dt.time(9, 30)]
        ctx = DayContext(dtr, ph, pl, pc, today[0].o if today else None,
                         max(x.h for x in orb) if len(orb) == 3 else None,
                         min(x.l for x in orb) if len(orb) == 3 else None)
        window = b5[max(0, i - 150): i + 1]
        k0 = pos1.get(b.t + dt.timedelta(minutes=5))
        if k0 is None:
            continue
        if control:
            if i % control_every:
                continue
            a = atr(window, cfg.atr_len)
            bias = htf_bias(dtr, structure(aggregate_bars(window, 15), cfg.swing_lookback_15m),
                            cfg.require_daily_trend, cfg.strict_alignment)
            if not bias or a <= 0 or ("CE" if bias == "UP" else "PE") not in cfg.directions:
                continue
            long, risk, entry = bias == "UP", control_risk_atr * a, m1[k0].o
            stop = entry - risk if long else entry + risk
            out.append({"idx": index, "date": d, "time": b.t.time(), "setup": "CONTROL",
                        "dir": "CE" if long else "PE",
                        **simulate(m1, k0, long, entry, stop, risk, cfg.t1_r, cfg.t2_r)})
            continue
        for s in find_setups(window, ctx, cfg):
            key = (s.setup, s.direction)
            if key in last_sig and i - last_sig[key] < 6:   # 30-minute cool-down
                continue
            long, entry = s.direction == "CE", m1[k0].o
            risk = (entry - s.stop) if long else (s.stop - entry)
            if risk <= 0 or not (0.6 * s.risk <= risk <= 1.5 * s.risk):
                continue                                    # gapped away from the plan
            last_sig[key] = i
            out.append({"idx": index, "date": d, "time": b.t.time(), "setup": s.setup,
                        "dir": s.direction, **simulate(m1, k0, long, entry, s.stop, risk, cfg.t1_r, cfg.t2_r)})
    return out


# ── reporting ────────────────────────────────────────────────────────────────

def stats(rows: Sequence[Dict], cost_r: float = DEFAULT_COST_R) -> Dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    xs = [r["Rs"] for r in rows]
    m = st.mean(xs)
    sd = st.pstdev(xs) or 1.0
    return {
        "n": n, "gross_r": round(m, 3), "net_r": round(m - cost_r, 3),
        "t1_first": round(sum(1 for r in rows if r["R1"] > 0) / n, 3),
        "stop": round(sum(1 for r in rows if r["out"] == "STOP") / n, 3),
        "se": round(sd / math.sqrt(n), 3),
    }


def by_thirds(signals: Sequence[Dict], control: Sequence[Dict], cost_r: float = DEFAULT_COST_R) -> List[Dict]:
    """Strategy vs control in three equal calendar slices. A rule worth trading
    beats its control in EVERY slice, not just in total."""
    days = sorted({r["date"] for r in list(signals) + list(control)})
    if len(days) < 3:
        return []
    cuts = [days[len(days) // 3], days[2 * len(days) // 3]]
    spans = [(days[0], cuts[0]), (cuts[0], cuts[1]), (cuts[1], dt.date.max)]
    out = []
    for a, b in spans:
        sel = lambda rows: [r for r in rows if a <= r["date"] < b]
        s, c = stats(sel(signals), cost_r), stats(sel(control), cost_r)
        out.append({"from": a, "to": min(b, days[-1]), "signal": s, "control": c,
                    "excess_r": round(s.get("gross_r", 0) - c.get("gross_r", 0), 3) if s.get("n") and c.get("n") else None})
    return out
