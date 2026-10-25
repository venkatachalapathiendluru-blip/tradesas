"""Local 7-day paper-trading validation: preflight, daily evidence, summary.

Read-only. Nothing here places, modifies or closes an order, and nothing
writes to the database. `manage.py paper_validation` is the entry point.

  preflight()     NO-GO checks before a session: no live profile / deployment,
                  no live engine stage, data-feed state. FAIL = do not start.
  day_report(d)   evidence for one IST calendar day: signals by engine (contract
                  identity, quote provenance), paper trades (gross P&L, estimated
                  charges, net after estimated charges, attribution), grading
                  conflicts, exit-task drops/delays, health alerts, NO-GO list.
  summary(dir)    days observed so far; "COMPLETE" only once 7 consecutive
                  calendar days have saved evidence — never inferred.

Missing observations stay missing (None + a count); nothing is estimated
except the charges, which are labelled as an estimate everywhere.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path

import pytz

IST = pytz.timezone("Asia/Kolkata")
QUOTE_FRESH_SECS = 30          # TREND signal quotes were 1–23 s old in the 2026-10-13 audit
REQUIRED_DAYS = 7
CHARGES_NOTE = ("estimated with backtesting.signal_replay.round_trip_charges (brokerage ₹20/order, "
                "STT, exchange, SEBI, stamp, GST) — paper P&L itself carries no charges")
_BROKER_TOKEN_FIELDS = ("upstox_access_token", "kite_access_token", "dhan_access_token",
                        "fyers_access_token", "angel_one_access_token", "icici_access_token")


def _row(name, level, detail):
    return {"name": name, "level": level, "detail": detail}


# ── preflight ────────────────────────────────────────────────────────────────

def preflight():
    from django.conf import settings

    from autotrade.models import AutoTradeProfile, StrategyDeployment
    from autotrade.services.engine_stage import ENGINES, LIVE, stage_info

    rows = []
    live = AutoTradeProfile.objects.filter(paper_mode=False)
    live_enabled = live.filter(enabled=True).count()
    rows.append(_row("live_profiles", "FAIL" if live_enabled else ("WARN" if live.exists() else "PASS"),
                     f"{live_enabled} enabled + {live.count() - live_enabled} disabled profiles with paper_mode=False"))
    fut = AutoTradeProfile.objects.filter(futures_enabled=True, futures_paper_mode=False).count()
    rows.append(_row("live_futures", "FAIL" if fut else "PASS", f"{fut} profiles with live futures enabled"))
    dep = StrategyDeployment.objects.filter(paper_mode=False).exclude(state="STOPPED").count()
    rows.append(_row("live_deployments", "FAIL" if dep else "PASS", f"{dep} non-stopped deployments with paper_mode=False"))

    tokens = 0
    for p in AutoTradeProfile.objects.all():
        if any(str(getattr(p, f, "") or "").strip() for f in _BROKER_TOKEN_FIELDS):
            tokens += 1
    rows.append(_row("broker_tokens", "WARN" if tokens else "PASS",
                     f"{tokens} profiles hold a broker access token (only needed for live orders; values not shown)"))

    env_live = [e.strip() for e in os.getenv("ENGINE_LIVE", "").split(",") if e.strip()]
    overrides = {k: v for k, v in (getattr(settings, "ENGINE_STAGE_OVERRIDES", {}) or {}).items() if v == LIVE}
    rows.append(_row("engine_live_switch", "FAIL" if env_live or overrides else "PASS",
                     f"ENGINE_LIVE={env_live or 'unset'}; LIVE overrides={sorted(overrides) or 'none'}"))
    earned = []
    for e in ENGINES:
        try:
            if stage_info(e)["stage"] == LIVE:
                earned.append(e)
        except Exception:
            pass
    rows.append(_row("engine_stages", ("FAIL" if live.exists() else "WARN") if earned else "PASS",
                     f"engines at LIVE stage: {earned or 'none'}"))

    try:
        from optionchain.upstox import is_authenticated

        tok = is_authenticated(validate=False)
    except Exception:
        tok = False
    rows.append(_row("data_feed_token", "PASS" if tok else "WARN",
                     "platform Upstox token present (not validated here)" if tok else
                     "no platform Upstox token — prices will be estimated/unavailable"))
    for idx, label, age in data_freshness():
        rows.append(_row(f"data_{idx}", "PASS" if label == "FRESH" else "WARN",
                         f"{label}" + (f" ({int(age)} s old)" if age is not None else "")))

    from trading_assistant.celery_routing import dedicated_exit_queue_enabled

    rows.append(_row("exit_queue", "PASS" if dedicated_exit_queue_enabled() else "WARN",
                     "dedicated exits queue " + ("on" if dedicated_exit_queue_enabled() else
                                                 "OFF in this process (start_trading.sh turns it on)")))
    return {"ok": not any(r["level"] == "FAIL" for r in rows), "checks": rows,
            "at": _dt.datetime.now(IST).isoformat(timespec="seconds")}


def data_freshness(indices=("NIFTY", "SENSEX")):
    """[(index, FRESH|STALE|UNAVAILABLE, age_s)] from the option-chain cache."""
    out = []
    try:
        from optionchain import data_cache
    except Exception:
        return [(i, "UNAVAILABLE", None) for i in indices]
    for idx in indices:
        try:
            age = data_cache.get_age(idx)
        except Exception:
            age = None
        if not age or age == float("inf"):
            out.append((idx, "UNAVAILABLE", None))
        else:
            out.append((idx, "FRESH" if age <= 600 else "STALE", age))
    return out


# ── daily evidence ───────────────────────────────────────────────────────────

def _day_bounds(day):
    start = IST.localize(_dt.datetime.combine(day, _dt.time.min))
    return start, start + _dt.timedelta(days=1)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def trade_costs(trade):
    """(gross, est_charges, net_after_est_charges) — None when the trade is not
    closed or a field is missing; never estimated from other fields."""
    from backtesting.signal_replay import round_trip_charges

    entry, qty, pnl = _f(trade.entry_price), _f(trade.quantity), _f(trade.pnl)
    if trade.status != "CLOSED" or not entry or not qty or pnl is None:
        return pnl, None, None
    buy = entry * qty
    charges = round_trip_charges(buy, buy + pnl, orders=3 if trade.half_exited else 2)
    return round(pnl, 2), charges, round(pnl - charges, 2)


def _signals(start, end):
    from accounts.models import TradeSignal
    from marketdata.secondary_signal_tasks import DUP_CONTRACT_TAG

    by = {}
    for s in TradeSignal.objects.filter(generated_at__gte=start, generated_at__lt=end):
        e = (s.strategy_source or "").upper() or "UNKNOWN"
        b = by.setdefault(e, {"n": 0, "CE": 0, "PE": 0, "other_direction": 0, "dup_contract": 0,
                              "missing_contract_identity": 0, "quote_fresh": 0, "quote_stale": 0,
                              "quote_missing": 0, "outcomes": {}})
        b["n"] += 1
        b[s.direction if s.direction in ("CE", "PE") else "other_direction"] += 1
        if str(s.reason or "").startswith(DUP_CONTRACT_TAG):
            b["dup_contract"] += 1
        if not s.expiry or not str(s.instrument_key or "").strip():
            b["missing_contract_identity"] += 1
        if s.quote_age_s is None or not s.quote_source:
            b["quote_missing"] += 1
        elif s.quote_age_s <= QUOTE_FRESH_SECS:
            b["quote_fresh"] += 1
        else:
            b["quote_stale"] += 1
        b["outcomes"][s.outcome] = b["outcomes"].get(s.outcome, 0) + 1
    return by


def _trades(start, end):
    from accounts.models import TradeSignal
    from accounts.signal_grading import signal_id_from_ref
    from autotrade.models import AutoTrade
    from autotrade.services.engine_stage import UNKNOWN, trade_engine

    trades = list(AutoTrade.objects.filter(paper_trade=True, created_at__gte=start, created_at__lt=end)
                  .order_by("created_at", "id"))
    sids = {signal_id_from_ref(t.signal_ref) for t in trades} - {None}
    src = dict(TradeSignal.objects.filter(id__in=sids).values_list("id", "strategy_source"))
    rows, first_per_signal = [], {}
    for t in trades:
        sid = signal_id_from_ref(t.signal_ref)
        canonical = sid is not None
        engine = trade_engine(t.signal_ref, src.get(sid)) if canonical else None
        gross, charges, net = trade_costs(t)
        dur = (t.closed_at - t.created_at).total_seconds() if t.closed_at and t.created_at else None
        rows.append({
            "id": t.id, "user_id": t.user_id, "signal_id": sid, "engine": engine or "NON_SIGNAL",
            "contract": f"{t.index} {t.strike} {t.option_type}", "status": t.status,
            "entry_price": _f(t.entry_price), "exit_price": _f(t.exit_price), "quantity": t.quantity,
            "exit_reason": t.exit_reason or None, "gross_pnl": gross, "est_charges": charges,
            "net_after_est_charges": net, "duration_s": round(dur) if dur is not None else None,
            "entry_quote_provenance": t.entry_quote_provenance or None,
            "entry_quote_age_s": _f(t.entry_quote_age_s),
        })
        if canonical and sid not in first_per_signal:
            first_per_signal[sid] = rows[-1]
    closed = [r for r in rows if r["status"] == "CLOSED"]
    uniq = [r for r in first_per_signal.values() if r["status"] == "CLOSED"]

    def _sum(rs, k):
        vals = [r[k] for r in rs if r[k] is not None]
        return round(sum(vals), 2) if vals else 0.0

    return {
        "rows": rows,
        "count": len(rows), "closed": len(closed), "distinct_signals_traded": len(first_per_signal),
        "open": sum(1 for r in rows if r["status"] == "OPEN"),
        "unattributed": sum(1 for r in rows if r["engine"] == UNKNOWN),
        "closed_missing_fields": sum(1 for r in closed if r["gross_pnl"] is None or r["exit_price"] is None),
        "under_60s": sum(1 for r in closed if r["duration_s"] is not None and r["duration_s"] < 60),
        "all_accounts": {"gross": _sum(closed, "gross_pnl"), "est_charges": _sum(closed, "est_charges"),
                         "net_after_est_charges": _sum(closed, "net_after_est_charges")},
        "one_per_signal": {"gross": _sum(uniq, "gross_pnl"), "est_charges": _sum(uniq, "est_charges"),
                           "net_after_est_charges": _sum(uniq, "net_after_est_charges")},
        "charges_note": CHARGES_NOTE,
    }


def _grade_conflicts(start, end):
    """Signals whose stored grade disagrees in sign with their first linked trade."""
    from accounts.models import TradeSignal
    from accounts.signal_grading import linked_trade

    out = []
    for s in TradeSignal.objects.filter(generated_at__gte=start, generated_at__lt=end).exclude(outcome="PENDING"):
        try:
            t = linked_trade(s)
        except Exception:
            t = None
        pnl = _f(getattr(t, "pnl", None))
        if t is None or pnl is None:
            continue
        if (s.outcome in ("WIN_T1", "WIN_T2") and pnl < 0) or (s.outcome == "LOSS" and pnl > 0):
            out.append({"signal_id": s.id, "outcome": s.outcome, "signal_pnl_pct": s.pnl_pct,
                        "trade_id": t.id, "trade_pnl": pnl})
    return out


def _exit_task_counters(day):
    try:
        from autotrade.service_health import exit_task_counters

        return exit_task_counters(day.strftime("%Y%m%d"))
    except Exception as exc:
        return {"error": type(exc).__name__}


def _health_alerts(day, log_path=None):
    from django.conf import settings

    path = log_path or os.path.join(settings.BASE_DIR, "logs", "healthcheck.log")
    stamp = day.strftime("%d %b")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return [ln.strip() for ln in fh if ln.startswith(stamp) and ("ALERT" in ln or "AUTORESTART" in ln)]
    except OSError:
        return None   # no log = not observed, not "no alerts"


def day_report(day, log_path=None):
    start, end = _day_bounds(day)
    signals = _signals(start, end)
    trades = _trades(start, end)
    conflicts = _grade_conflicts(start, end)
    counters = _exit_task_counters(day)
    alerts = _health_alerts(day, log_path)
    now = _dt.datetime.now(IST)
    after_close = now > IST.localize(_dt.datetime.combine(day, _dt.time(15, 30)))

    no_go = []
    stale = sum(b["quote_stale"] for b in signals.values())
    no_quote_traded = sum(1 for r in trades["rows"] if r["entry_quote_provenance"] is None)
    if stale:
        no_go.append(f"stale data: {stale} signals priced on a quote older than {QUOTE_FRESH_SECS} s")
    if no_quote_traded:
        no_go.append(f"unverified fills: {no_quote_traded} paper trades without entry-quote provenance")
    if trades["unattributed"]:
        no_go.append(f"attribution gap: {trades['unattributed']} trades of unknown engine")
    if conflicts:
        no_go.append(f"inconsistent grading: {len(conflicts)} signals graded against their trade's result")
    bad = {k: v for k, v in counters.items() if k.rsplit(":", 1)[-1] in ("expired", "failed", "late")}
    if bad:
        no_go.append(f"exit-task drops/delays/failures: {bad}")
    if alerts:
        no_go.append(f"service alerts: {len(alerts)} (crash/stall/backlog — see health_alerts)")
    if trades["closed_missing_fields"]:
        no_go.append(f"unexplained P&L: {trades['closed_missing_fields']} closed trades missing exit price or P&L")
    if after_close and trades["open"]:
        no_go.append(f"open after close: {trades['open']} paper trades still OPEN after 15:30")
    missing_identity = sum(b["missing_contract_identity"] for b in signals.values())
    if missing_identity:
        no_go.append(f"contract identity missing on {missing_identity} signals")

    return {
        "date": day.isoformat(), "generated_at": now.isoformat(timespec="seconds"),
        "complete_day": after_close,
        "signals_by_engine": signals, "trades": trades, "grade_conflicts": conflicts,
        "exit_task_counters": counters, "health_alerts": alerts,
        "health_alerts_observed": alerts is not None,
        "no_go": no_go, "go": not no_go and after_close,
    }


def save_report(report, out_dir):
    """Write a new file per run (never overwrite): <date>_<HHMMSS>.json."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = _dt.datetime.now(IST).strftime("%H%M%S")
    path = out / f"{report['date']}_{stamp}.json"
    n = 1
    while path.exists():
        path = out / f"{report['date']}_{stamp}_{n}.json"
        n += 1
    path.write_text(json.dumps(report, indent=2, default=str))
    return path


def summary(out_dir, required=REQUIRED_DAYS):
    """Latest complete-day report per date; COMPLETE needs `required`
    consecutive calendar days, each a complete day with no NO-GO item."""
    latest = {}
    for p in sorted(Path(out_dir).glob("????-??-??_*.json")):
        try:
            r = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if r.get("complete_day"):
            latest[r["date"]] = r
    days = sorted(_dt.date.fromisoformat(d) for d in latest)
    run, best = [], []
    for d in days:
        run = run + [d] if run and d - run[-1] == _dt.timedelta(days=1) else [d]
        if len(run) > len(best):
            best = list(run)
    blocked = {d: latest[d]["no_go"] for d in latest if latest[d]["no_go"]}
    clean_run = best and not any(d.isoformat() in blocked for d in best)
    status = ("COMPLETE" if len(best) >= required and clean_run else
              f"INCOMPLETE — {len(best)}/{required} consecutive days observed")
    if blocked:
        status += f"; NO-GO on {len(blocked)} day(s)"
    return {"status": status, "days_observed": [d.isoformat() for d in days],
            "longest_consecutive": [d.isoformat() for d in best], "no_go_days": blocked}
