"""
Price-action SHADOW test — forward evidence without risking a rupee.

The price-action engine failed hold-out validation (see
marketdata/price_action_engine.py). Rather than guess, this module lets it earn
trust the only honest way: run it LIVE, record what it would have signalled,
score every record later against what the market actually did, and compare with
random timing over the same days.

It is deliberately inert:
  * it never creates a TradeSignal, an AutoTrade row or any order;
  * it needs no database change — records are append-only JSONL files in
    ``logs/`` (git-ignored runtime data);
  * every failure is swallowed and logged; a broken shadow test cannot affect
    trading.

Flow
  scan    every 5 min, 09:20–14:55 IST on trading days: evaluate the last two
          COMPLETED 5-minute candles of each index, append new setups.
  resolve after the close (and next morning): replay each unresolved record on
          the real 1-minute candles with the same rules as the backtest.
  report  ``manage.py price_action_shadow_report`` — forward results vs control,
          plus how the platform's own signals did with / against the
          price-action trend.

All three setups' results are logged for BOTH directions with a ``strict_ok``
flag, so slices (strict vs lenient, PE vs CE, per setup) can be judged later
without changing the recorder.
"""
from __future__ import annotations

import bisect
import datetime as dt
import json
import logging
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

import pytz

from marketdata import price_action_backtest as pab
from marketdata.price_action_engine import (
    Bar, DayContext, PAConfig, aggregate_bars, daily_trend, ema, find_setups, structure,
)

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")
SIGNALS_FILE = "price_action_shadow.jsonl"
RESOLVED_FILE = "price_action_shadow_resolved.jsonl"
COOLDOWN = dt.timedelta(minutes=30)
STRICT_LAST_ENTRY = dt.time(13, 30)

# Record everything the engine can say; judge subsets later.
SHADOW_CFG = PAConfig(strict_alignment=False, first_entry=dt.time(9, 30), last_entry=dt.time(14, 30),
                      directions=("CE", "PE"))
STRICT_CFG = PAConfig(strict_alignment=True, first_entry=dt.time(9, 30), last_entry=STRICT_LAST_ENTRY,
                      directions=("CE", "PE"))

SHADOW_DIR: Optional[Path] = None      # tests point this at a tmp dir


# ── storage ──────────────────────────────────────────────────────────────────

def _dir() -> Path:
    if SHADOW_DIR is not None:
        return Path(SHADOW_DIR)
    from django.conf import settings

    return Path(settings.BASE_DIR) / "logs"


def read_jsonl(name: str) -> List[Dict]:
    path = _dir() / name
    if not path.exists():
        return []
    out = []
    with path.open() as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue               # a torn last line must not break the test
    return out


def append_jsonl(name: str, rows: Iterable[Dict]) -> int:
    rows = list(rows)
    if not rows:
        return 0
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    with (d / name).open("a") as fh:
        for r in rows:
            fh.write(json.dumps(r, default=str) + "\n")
    return len(rows)


def record_key(r: Dict) -> str:
    return f"{r['index']}|{r['setup']}|{r['direction']}|{r['bar_time']}"


# ── scanning ─────────────────────────────────────────────────────────────────

def _strict_ok(daily: str, struct15: str, bar_time: dt.datetime) -> bool:
    return daily in ("UP", "DOWN") and struct15 == daily and bar_time.time() <= STRICT_LAST_ENTRY


def _context(daily_rows: Sequence[Sequence], day: dt.date, today_bars: Sequence[Bar]) -> Optional[DayContext]:
    prior = [r for r in sorted(daily_rows, key=lambda x: x[0]) if dt.date.fromisoformat(r[0][:10]) < day]
    if len(prior) < 21:                    # the daily EMA20 must be settled
        return None
    closes = [float(r[4]) for r in prior]
    last = prior[-1]
    orb = [b for b in today_bars if b.t.time() < dt.time(9, 30)]
    return DayContext(
        daily_trend(closes[-1], ema(closes, 20)[-1], SHADOW_CFG.daily_band),
        float(last[2]), float(last[3]), float(last[4]),
        today_bars[0].o if today_bars else None,
        max(b.h for b in orb) if len(orb) == 3 else None,
        min(b.l for b in orb) if len(orb) == 3 else None,
    )


def scan_index(index: str, now: dt.datetime, minute_rows: Sequence[Sequence],
               daily_rows: Sequence[Sequence], cfg: PAConfig = SHADOW_CFG) -> List[Dict]:
    """Setups on the last two COMPLETED 5-minute candles of ``index`` (pure:
    candles in, records out)."""
    now = now.astimezone(IST)
    m1 = [b for b in pab.bars_from_candles(minute_rows) if b.t + dt.timedelta(minutes=1) <= now]
    b5 = aggregate_bars(m1, 5, base_minutes=1)
    if len(b5) < 60:
        return []
    today = now.date()
    out: List[Dict] = []
    for k in (len(b5) - 2, len(b5) - 1):
        bar = b5[k]
        if bar.t.date() != today or bar.t + dt.timedelta(minutes=5) > now:
            continue
        today_bars = [x for x in b5[: k + 1] if x.t.date() == today]
        ctx = _context(daily_rows, today, today_bars)
        if ctx is None:
            continue
        for s in find_setups(b5[max(0, k - 150): k + 1], ctx, cfg):
            out.append({
                "detected_at": now.isoformat(timespec="seconds"), "date": str(today), "index": index,
                "setup": s.setup, "direction": s.direction, "bar_time": s.bar_time.isoformat(),
                "entry": round(s.entry, 2), "stop": round(s.stop, 2), "t1": round(s.t1, 2),
                "t2": round(s.t2, 2), "risk": round(s.risk, 2), "atr": round(s.atr, 2),
                "level": round(s.level, 2) if s.level else None, "reason": s.reason,
                "bias": s.meta.get("bias"), "struct15": s.meta.get("struct15"), "daily": s.meta.get("daily"),
                "strict_ok": _strict_ok(s.meta.get("daily", ""), s.meta.get("struct15", ""), s.bar_time),
            })
    return out


def _new_records(candidates: List[Dict], existing: List[Dict]) -> List[Dict]:
    """Drop duplicates and apply the backtest's 30-minute cool-down per
    (index, setup, direction)."""
    seen = {record_key(r) for r in existing}
    last: Dict[tuple, dt.datetime] = {}
    for r in existing:
        k = (r["index"], r["setup"], r["direction"])
        t = dt.datetime.fromisoformat(r["bar_time"])
        if k not in last or t > last[k]:
            last[k] = t
    out = []
    for r in sorted(candidates, key=lambda x: x["bar_time"]):
        if record_key(r) in seen:
            continue
        k = (r["index"], r["setup"], r["direction"])
        t = dt.datetime.fromisoformat(r["bar_time"])
        if k in last and t - last[k] < COOLDOWN:
            continue
        last[k] = t
        seen.add(record_key(r))
        out.append(r)
    return out


def _fetch_inputs(index: str, today: dt.date):
    """(minute_rows, daily_rows) — previous sessions (cached 6 h) + today so far."""
    from django.core.cache import cache

    key = f"pa_shadow:prev:{index}:{today}"
    prev = cache.get(key)
    if prev is None:
        prev = {
            "m1": list(pab.fetch_index_history(index, today - dt.timedelta(days=7), today - dt.timedelta(days=1))),
            "daily": list(pab.fetch_index_daily(index, today - dt.timedelta(days=60), today - dt.timedelta(days=1))),
        }
        if prev["m1"] and prev["daily"]:
            cache.set(key, prev, 6 * 3600)
    return list(prev["m1"]) + list(pab.fetch_index_intraday(index)), prev["daily"]


def run_scan(now: Optional[dt.datetime] = None, indices: Sequence[str] = ("NIFTY", "BANKNIFTY", "SENSEX")) -> int:
    """Record new setups. Returns how many were appended; never raises."""
    try:
        from marketdata.holidays import closed_day_reason

        now = (now or dt.datetime.now(IST)).astimezone(IST)
        if closed_day_reason(now.date()):
            return 0
        added = 0
        existing = read_jsonl(SIGNALS_FILE)
        for idx in indices:
            try:
                minute_rows, daily_rows = _fetch_inputs(idx, now.date())
                fresh = _new_records(scan_index(idx, now, minute_rows, daily_rows), existing)
                added += append_jsonl(SIGNALS_FILE, fresh)
                existing += fresh
            except Exception as exc:                           # one index failing must not stop the rest
                logger.warning("price-action shadow scan failed for %s: %s", idx, exc)
        return added
    except Exception as exc:
        logger.warning("price-action shadow scan failed: %s", exc)
        return 0


# ── resolution ───────────────────────────────────────────────────────────────

def resolve_record(rec: Dict, m1: Sequence[Bar]) -> Dict:
    """Replay one record on the day's real 1-minute candles — same rules as
    price_action_backtest.run_backtest."""
    bar_end = dt.datetime.fromisoformat(rec["bar_time"]) + dt.timedelta(minutes=5)
    pos = {b.t: k for k, b in enumerate(m1)}
    k0 = pos.get(bar_end)
    if k0 is None:
        return {"out": "NO_DATA"}
    long = rec["direction"] == "CE"
    entry = m1[k0].o
    risk = (entry - rec["stop"]) if long else (rec["stop"] - entry)
    if risk <= 0 or not (0.6 * rec["risk"] <= risk <= 1.5 * rec["risk"]):
        return {"out": "SKIPPED_GAP"}                          # price left the plan before entry
    res = pab.simulate(m1, k0, long, entry, rec["stop"], risk)
    res["entry_fill"] = round(entry, 2)
    return res


def _day_bars(index: str, day: dt.date, today: dt.date) -> List[Bar]:
    rows = pab.fetch_index_intraday(index) if day >= today else pab.fetch_index_history(index, day, day)
    return pab.bars_from_candles(rows)


def resolve_pending(now: Optional[dt.datetime] = None) -> int:
    """Score every unresolved record whose session is over. Never raises."""
    try:
        now = (now or dt.datetime.now(IST)).astimezone(IST)
        today = now.date()
        done = {r["key"] for r in read_jsonl(RESOLVED_FILE)}
        pending = [r for r in read_jsonl(SIGNALS_FILE) if record_key(r) not in done
                   and (dt.date.fromisoformat(r["date"]) < today or now.time() >= dt.time(15, 20))]
        groups: Dict[tuple, List[Dict]] = defaultdict(list)
        for r in pending:
            groups[(r["index"], r["date"])].append(r)
        out = []
        for (idx, day), recs in groups.items():
            m1 = _day_bars(idx, dt.date.fromisoformat(day), today)
            if not m1:
                continue                                       # try again next run
            for r in recs:
                out.append({"key": record_key(r), "resolved_at": now.isoformat(timespec="seconds"),
                            "result": resolve_record(r, m1)})
        return append_jsonl(RESOLVED_FILE, out)
    except Exception as exc:
        logger.warning("price-action shadow resolve failed: %s", exc)
        return 0


def load_forward() -> List[Dict]:
    """Resolved records merged with their results (rows ready for stats())."""
    res = {r["key"]: r["result"] for r in read_jsonl(RESOLVED_FILE)}
    rows = []
    for r in read_jsonl(SIGNALS_FILE):
        x = res.get(record_key(r))
        if not x or x.get("out") in ("NO_DATA", "SKIPPED_GAP"):
            continue
        rows.append({**r, **x, "date": dt.date.fromisoformat(r["date"]),
                     "idx": r["index"], "dir": r["direction"]})
    return rows


# ── how the platform's own signals did, by price-action context ──────────────

def classify_alignment(direction: str, daily: str, struct15: str) -> str:
    want = "UP" if direction == "CE" else "DOWN"
    opp = "DOWN" if want == "UP" else "UP"
    if daily == want and struct15 == want:
        return "WITH_STRICT"           # decisive daily trend + agreeing 15m structure
    if daily == want and struct15 != opp:
        return "WITH"                  # daily trend agrees, 15m structure mixed
    if daily == opp or struct15 == opp:
        return "AGAINST"
    return "NO_TREND"                  # flat daily trend


def alignment_rows(signals: Iterable, m1_by_index: Dict[str, Sequence[Bar]]) -> List[Dict]:
    """For each TradeSignal, the price-action context at the moment it fired
    (computed from candles only — no live hook, nothing stored)."""
    prepared = {}
    for idx, m1 in m1_by_index.items():
        b5 = aggregate_bars(list(m1), 5, base_minutes=1)
        prepared[idx] = (b5, [b.t for b in b5], pab._daily(list(m1), SHADOW_CFG.daily_band))
    out = []
    for s in signals:
        if s.index not in prepared or s.direction not in ("CE", "PE"):
            continue
        b5, starts, prev = prepared[s.index]
        t = s.generated_at.astimezone(IST)
        k = bisect.bisect_right(starts, t - dt.timedelta(minutes=5)) - 1     # last COMPLETED 5m bar
        if k < 40 or t.date() not in prev:
            continue
        daily = prev[t.date()][1]
        s15 = structure(aggregate_bars(b5[max(0, k - 150): k + 1], 15), SHADOW_CFG.swing_lookback_15m)
        out.append({"engine": s.strategy_source or "TREND", "outcome": s.outcome, "pnl_pct": s.pnl_pct,
                    "direction": s.direction, "context": classify_alignment(s.direction, daily, s15)})
    return out


# ── read-only summary for the war-room card ──────────────────────────────────

def summary(index: str, limit: int = 5) -> Dict:
    """Latest recorded setups for ``index`` plus the forward tally. Pure read:
    nothing here can create a signal or an order."""
    index = (index or "").upper()
    res = {r["key"]: r["result"] for r in read_jsonl(RESOLVED_FILE) if "key" in r}
    recs = [r for r in read_jsonl(SIGNALS_FILE) if r.get("index") == index]
    recent = []
    for r in sorted(recs, key=lambda x: x.get("bar_time", ""), reverse=True)[:limit]:
        x = res.get(record_key(r)) or {}
        recent.append({
            "time": str(r.get("bar_time", ""))[:16].replace("T", " "),
            "setup": r.get("setup"), "direction": r.get("direction"),
            "entry": r.get("entry"), "stop": r.get("stop"),
            "t1": r.get("t1"), "t2": r.get("t2"),
            "strict_ok": bool(r.get("strict_ok")),
            "outcome": x.get("out") or "OPEN",
            "r": x.get("Rs"),
        })
    done = [x for x in load_forward() if x.get("idx") == index]
    st = pab.stats(done) if done else {"n": 0}
    return {"index": index, "recorded": len(recs), "resolved": st.get("n", 0),
            "net_r": st.get("net_r"), "recent": recent}
