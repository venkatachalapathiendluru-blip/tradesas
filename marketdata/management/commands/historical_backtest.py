"""
15-Year Historical Signal Backtest
====================================
Uses ONLY yfinance daily data (NIFTY/SENSEX + India VIX).
Zero impact on live system — no live engine calls, no DB writes by default.

Signals computed from daily data:
  1. VIX level          (cheap/expensive options)
  2. IV Rank            (rolling 1-yr VIX percentile)
  3. EMA trend          (9-day vs 21-day EMA)
  4. Momentum           (prev-day spot % change)
  5. Global cue         (S&P 500 prev-day % change)
  6. DTE                (days to next expiry — closer = riskier)

P&L simulation:
  - Entry: ATM option at open using Black-Scholes
  - SL at -25% of premium  (option price drops to 75%)
  - Target at +35% of premium
  - Win/Loss: intraday H/L used to judge if target/SL was hit
  - Fallback (daily bar only): open vs close to estimate direction

Run:
  python manage.py historical_backtest --index NIFTY --years 15
  python manage.py historical_backtest --index NIFTY --years 5 --min-conf 70 --save
"""

import math
import warnings
from datetime import date, timedelta
from typing import Optional

warnings.filterwarnings("ignore")

from django.core.management.base import BaseCommand

# ── Constants ────────────────────────────────────────────────────────────────
STEP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
TICKER = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}


def _lot(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        return get_index_config(index.upper())["lot_size"]
    except Exception:
        return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index.upper(), 65)
SP500 = "^GSPC"

SL_PCT = 0.25  # stop loss: -25% of premium
TGT_PCT = 0.35  # target:    +35% of premium


# ── Black-Scholes ATM price ──────────────────────────────────────────────────
def _bs_price(spot: float, vix: float, dte: int) -> float:
    """ATM call/put price (equal for ATM) via Black-Scholes."""
    if dte <= 0 or vix <= 0 or spot <= 0:
        return 0.0
    T = max(dte, 0.5) / 365
    iv = vix / 100
    # N(d) for ATM: d1 = d2 ≈ iv*sqrt(T)/2, N(d1)≈0.5+iv*sqrt(T)/(2*sqrt(2π))
    d = iv * math.sqrt(T) / 2
    nd = 0.5 + d / math.sqrt(2 * math.pi)  # ≈ N(d1)
    price = spot * iv * math.sqrt(T) * (2 * nd - 1)
    return max(price, 1.0)


# ── EMA ──────────────────────────────────────────────────────────────────────
def _ema(series: list, period: int) -> float:
    if len(series) < period:
        return series[-1]
    k = 2 / (period + 1)
    val = sum(series[:period]) / period
    for x in series[period:]:
        val = x * k + val * (1 - k)
    return val


# ── Next weekly expiry (NIFTY = Tuesday, SENSEX = Thursday) ─────────────────
def _next_expiry(d: date, index: str) -> date:
    exp_day = 1 if index in ("NIFTY", "BANKNIFTY") else 3  # Tue=1, Thu=3
    days_ahead = (exp_day - d.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return d + timedelta(days=days_ahead)


# ── Signal computation from daily OHLCV ─────────────────────────────────────
def _compute_signal(
    closes: list,  # last 30 daily closes (idx-1 is yesterday)
    vix: float,
    iv_rank: float,  # 0-100
    sp500_chg: float,
    dte: int,
) -> dict:
    """
    Compute 6-signal daily verdict from historical data.
    Returns: direction (CE/PE/WAIT), confidence (0-100), signals list.
    """
    sigs = []
    score = 0  # positive = bullish, negative = bearish

    prev_close = closes[-2] if len(closes) >= 2 else closes[-1]
    today_chg = (closes[-1] - prev_close) / prev_close * 100

    # --- Signal 1: VIX level (cheap/expensive options) ---
    if vix < 13:
        sigs.append(("VIX", "BULLISH", +8))
    elif vix < 16:
        sigs.append(("VIX", "BULLISH", +5))
    elif vix < 18:
        sigs.append(("VIX", "BULLISH", +3))
    elif vix < 22:
        sigs.append(("VIX", "NEUTRAL", 0))
    elif vix < 28:
        sigs.append(("VIX", "BEARISH", -6))
    else:
        sigs.append(("VIX", "BEARISH", -10))

    # --- Signal 2: IV Rank (1-yr rolling VIX percentile) ---
    if iv_rank < 20:
        sigs.append(("IV_Rank", "BULLISH", +5))  # options cheap
    elif iv_rank < 40:
        sigs.append(("IV_Rank", "BULLISH", +3))
    elif iv_rank > 75:
        sigs.append(("IV_Rank", "BEARISH", -5))  # options expensive
    else:
        sigs.append(("IV_Rank", "NEUTRAL", 0))

    # --- Signal 3: EMA 9 vs 21 trend ---
    if len(closes) >= 21:
        ema9 = _ema(closes[-30:], 9)
        ema21 = _ema(closes[-30:], 21)
        if ema9 > ema21 * 1.002:
            sigs.append(("EMA", "BULLISH", +6))
        elif ema9 < ema21 * 0.998:
            sigs.append(("EMA", "BEARISH", -6))
        else:
            sigs.append(("EMA", "NEUTRAL", 0))

    # --- Signal 4: Momentum (today's spot change) ---
    if today_chg > 0.8:
        sigs.append(("Momentum", "BULLISH", +6))
    elif today_chg > 0.3:
        sigs.append(("Momentum", "BULLISH", +3))
    elif today_chg < -0.8:
        sigs.append(("Momentum", "BEARISH", -6))
    elif today_chg < -0.3:
        sigs.append(("Momentum", "BEARISH", -3))
    else:
        sigs.append(("Momentum", "NEUTRAL", 0))

    # --- Signal 5: Global cue (S&P 500 prev night) ---
    if sp500_chg > 1.0:
        sigs.append(("Global", "BULLISH", +5))
    elif sp500_chg > 0.3:
        sigs.append(("Global", "BULLISH", +2))
    elif sp500_chg < -1.0:
        sigs.append(("Global", "BEARISH", -5))
    elif sp500_chg < -0.3:
        sigs.append(("Global", "BEARISH", -2))
    else:
        sigs.append(("Global", "NEUTRAL", 0))

    # --- Signal 6: DTE quality ---
    if dte <= 1:
        sigs.append(("DTE", "BEARISH", -4))  # expiry day risk
    elif dte <= 3:
        sigs.append(("DTE", "NEUTRAL", -2))  # 2-3D caution
    elif dte <= 7:
        sigs.append(("DTE", "BULLISH", +3))
    else:
        sigs.append(("DTE", "BULLISH", +2))

    score = sum(s[2] for s in sigs)
    max_score = sum(abs(s[2]) for s in sigs)
    conf = round(abs(score) / max(max_score, 1) * 100)

    if score > 6:
        direction = "CE"
    elif score < -6:
        direction = "PE"
    else:
        direction = "WAIT"

    return {"direction": direction, "confidence": conf, "score": score, "signals": sigs}


# ── Single trade P&L ─────────────────────────────────────────────────────────
def _trade_pnl(
    direction: str,
    spot_open: float,
    spot_high: float,
    spot_low: float,
    spot_close: float,
    vix: float,
    dte: int,
) -> dict:
    """
    Simulate one trade: enter at open, check if T1 or SL hit intraday.
    Returns outcome (WIN/LOSS/EXPIRED), pnl_pct, option_entry, option_exit.
    """
    entry_price = _bs_price(spot_open, vix, dte)
    if entry_price < 5:
        return {"outcome": "SKIP", "pnl_pct": 0, "reason": "premium<5"}

    sl_price = entry_price * (1 - SL_PCT)
    tgt_price = entry_price * (1 + TGT_PCT)

    # Estimate option price at close
    exit_price_close = _bs_price(spot_close, vix, max(dte - 1, 0.5))

    # Intraday: for CE, the option price rises when spot goes up.
    # For a rough simulation: delta ≈ 0.5 for ATM option.
    # Option price move ≈ delta × spot move.
    if direction == "CE":
        opt_high = entry_price + 0.5 * (spot_high - spot_open)
        opt_low = entry_price + 0.5 * (spot_low - spot_open)
    else:  # PE: option rises when spot falls
        opt_high = entry_price + 0.5 * (spot_open - spot_low)
        opt_low = entry_price + 0.5 * (spot_open - spot_high)

    # Did target or SL get hit intraday?
    tgt_hit = opt_high >= tgt_price
    sl_hit = opt_low <= sl_price

    if tgt_hit and sl_hit:
        # Both could have been hit — assume favourable order (target first if direction
        # aligns with day close, otherwise SL first)
        if direction == "CE":
            tgt_first = spot_close > spot_open
        else:
            tgt_first = spot_close < spot_open
        outcome = "WIN" if tgt_first else "LOSS"
        exit_price = tgt_price if tgt_first else sl_price
    elif tgt_hit:
        outcome, exit_price = "WIN", tgt_price
    elif sl_hit:
        outcome, exit_price = "LOSS", sl_price
    else:
        # Neither hit — P&L based on close
        exit_price = exit_price_close
        outcome = "EXPIRED"

    pnl_pct = (exit_price - entry_price) / entry_price * 100
    return {
        "outcome": outcome,
        "pnl_pct": round(pnl_pct, 2),
        "option_entry": round(entry_price, 2),
        "option_exit": round(exit_price, 2),
    }


# ── Management command ───────────────────────────────────────────────────────
class Command(BaseCommand):
    help = "Run 15-year historical backtest using yfinance daily data only"

    def add_arguments(self, parser):
        parser.add_argument(
            "--index", default="NIFTY", help="NIFTY / SENSEX / BANKNIFTY"
        )
        parser.add_argument(
            "--years", type=int, default=15, help="Years of history (max 18)"
        )
        parser.add_argument(
            "--min-conf",
            type=int,
            default=62,
            help="Min confidence to trade (default 62)",
        )
        parser.add_argument(
            "--save", action="store_true", help="Save to BacktestRun DB table"
        )
        parser.add_argument("--verbose", action="store_true", help="Print every trade")

    def handle(self, *args, **options):
        index = options["index"].upper()
        years = min(options["years"], 18)
        min_conf = options["min_conf"]
        save_db = options["save"]
        verbose = options["verbose"]

        self.stdout.write(f"\n{'='*60}")
        self.stdout.write(f"  Historical Backtest — {index}  ({years} years)")
        self.stdout.write(
            f"  Min confidence: {min_conf}%  |  SL: {SL_PCT*100:.0f}%  Target: {TGT_PCT*100:.0f}%"
        )
        self.stdout.write(f"{'='*60}\n")

        # --- Fetch data ---
        try:
            import yfinance as yf
        except ImportError:
            self.stderr.write("yfinance not installed")
            return

        days = years * 365 + 30
        ticker = TICKER.get(index, "^NSEI")

        self.stdout.write(f"Downloading {index} ({ticker}) data...")
        df = yf.download(
            ticker, period=f"{days}d", interval="1d", progress=False, auto_adjust=True
        )
        vix_df = yf.download(
            "^INDIAVIX",
            period=f"{days}d",
            interval="1d",
            progress=False,
            auto_adjust=True,
        )
        sp_df = yf.download(
            SP500, period=f"{days}d", interval="1d", progress=False, auto_adjust=True
        )

        # Flatten MultiIndex columns
        for d in (df, vix_df, sp_df):
            if hasattr(d.columns, "levels"):
                d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]

        if len(df) < 100:
            self.stderr.write("Not enough data from yfinance")
            return

        self.stdout.write(
            f"Data: {df.index[0].date()} → {df.index[-1].date()} ({len(df)} days)\n"
        )

        # --- Build VIX lookup ---
        vix_by_date = {}
        for dt, row in vix_df.iterrows():
            try:
                vix_by_date[dt.date()] = float(row["Close"])
            except Exception:
                pass

        sp_by_date = {}
        sp_close_prev = None
        for dt, row in sp_df.iterrows():
            try:
                c = float(row["Close"])
                if sp_close_prev:
                    sp_by_date[dt.date()] = (c - sp_close_prev) / sp_close_prev * 100
                sp_close_prev = c
            except Exception:
                pass

        # --- Build VIX rolling 1-yr percentile ---
        vix_hist = list(vix_by_date.values())

        def _iv_rank(current_vix: float, window: list) -> float:
            if not window:
                return 50.0
            lo, hi = min(window), max(window)
            return round((current_vix - lo) / max(hi - lo, 0.01) * 100)

        # --- Prepare closes list for EMA ---
        closes_all = list(df["Close"].values)
        dates_all = list(df.index.date)

        # --- Main loop ---
        trades = []
        step = STEP.get(index, 50)
        trade_dates_set = set()  # one trade per day max

        for i in range(30, len(df)):
            dt = dates_all[i]
            spot_open = float(df["Open"].iloc[i])
            spot_high = float(df["High"].iloc[i])
            spot_low = float(df["Low"].iloc[i])
            spot_close = float(df["Close"].iloc[i])

            # Skip if already traded today or missing data
            if dt in trade_dates_set:
                continue
            if not (spot_open > 0 and spot_high > 0 and spot_low > 0):
                continue

            vix = vix_by_date.get(dt, 0)
            if vix <= 0:
                continue

            # IV Rank: rolling 252-day VIX window
            vix_window_raw = [
                vix_by_date.get(dates_all[j], 0)
                for j in range(max(0, i - 252), i)
                if vix_by_date.get(dates_all[j], 0)
            ]
            iv_rank = _iv_rank(vix, vix_window_raw) if vix_window_raw else 50.0

            sp500_chg = sp_by_date.get(dt, 0.0)
            closes_win = closes_all[max(0, i - 30) : i + 1]
            dte = max(1, (_next_expiry(dt, index) - dt).days)

            sig = _compute_signal(closes_win, vix, iv_rank, sp500_chg, dte)

            if sig["direction"] == "WAIT":
                continue
            if sig["confidence"] < min_conf:
                continue

            # Skip DTE 2-3 unless confidence >= 70 (backtest finding)
            if 2 <= dte <= 3 and sig["confidence"] < 70:
                continue

            trade = _trade_pnl(
                sig["direction"],
                spot_open,
                spot_high,
                spot_low,
                spot_close,
                vix,
                dte,
            )
            if trade["outcome"] == "SKIP":
                continue

            trade_dates_set.add(dt)
            record = {
                "date": dt,
                "direction": sig["direction"],
                "confidence": sig["confidence"],
                "score": sig["score"],
                "spot": round(spot_open),
                "vix": round(vix, 1),
                "iv_rank": round(iv_rank),
                "sp500_chg": round(sp500_chg, 2),
                "dte": dte,
                "option_entry": trade["option_entry"],
                "option_exit": trade["option_exit"],
                "pnl_pct": trade["pnl_pct"],
                "outcome": trade["outcome"],
                "signals": sig["signals"],
            }
            trades.append(record)

            if verbose:
                icon = (
                    "✓"
                    if trade["outcome"] == "WIN"
                    else ("✗" if trade["outcome"] == "LOSS" else "—")
                )
                self.stdout.write(
                    f"  {icon} {dt} {sig['direction']} conf={sig['confidence']}% "
                    f"vix={vix:.1f} DTE={dte}d | "
                    f"opt ₹{trade['option_entry']}→₹{trade['option_exit']} "
                    f"P&L={trade['pnl_pct']:+.1f}% [{trade['outcome']}]"
                )

        # --- Statistics ---
        if not trades:
            self.stdout.write("No trades generated. Try lowering --min-conf.")
            return

        wins = [t for t in trades if t["outcome"] == "WIN"]
        losses = [t for t in trades if t["outcome"] == "LOSS"]
        expired = [t for t in trades if t["outcome"] == "EXPIRED"]
        ce_trades = [t for t in trades if t["direction"] == "CE"]
        pe_trades = [t for t in trades if t["direction"] == "PE"]
        ce_wins = [t for t in ce_trades if t["outcome"] == "WIN"]
        pe_wins = [t for t in pe_trades if t["outcome"] == "WIN"]

        win_rate = len(wins) / len(trades) * 100
        avg_pnl = sum(t["pnl_pct"] for t in trades) / len(trades)
        avg_win = sum(t["pnl_pct"] for t in wins) / max(len(wins), 1)
        avg_loss = sum(t["pnl_pct"] for t in losses) / max(len(losses), 1)

        # Year-wise breakdown
        from collections import defaultdict

        by_year = defaultdict(lambda: {"w": 0, "l": 0, "e": 0, "pnl": []})
        for t in trades:
            y = t["date"].year
            if t["outcome"] == "WIN":
                by_year[y]["w"] += 1
            elif t["outcome"] == "LOSS":
                by_year[y]["l"] += 1
            else:
                by_year[y]["e"] += 1
            by_year[y]["pnl"].append(t["pnl_pct"])

        # Confidence band breakdown
        by_conf = defaultdict(lambda: {"w": 0, "total": 0, "pnl": []})
        for t in trades:
            c = t["confidence"]
            band = (
                "90-100%"
                if c >= 90
                else ("80-89%" if c >= 80 else ("70-79%" if c >= 70 else "62-69%"))
            )
            by_conf[band]["total"] += 1
            if t["outcome"] == "WIN":
                by_conf[band]["w"] += 1
            by_conf[band]["pnl"].append(t["pnl_pct"])

        # DTE breakdown
        by_dte = defaultdict(lambda: {"w": 0, "total": 0})
        for t in trades:
            d = t["dte"]
            k = (
                "1D(expiry)"
                if d <= 1
                else ("2-3D" if d <= 3 else ("4-7D" if d <= 7 else "8D+"))
            )
            by_dte[k]["total"] += 1
            if t["outcome"] == "WIN":
                by_dte[k]["w"] += 1

        # Max drawdown (consecutive losses)
        cur_dd = 0
        max_dd = 0
        for t in sorted(trades, key=lambda x: x["date"]):
            if t["outcome"] == "LOSS":
                cur_dd += 1
                max_dd = max(max_dd, cur_dd)
            else:
                cur_dd = 0

        # Print report
        sep = "-" * 60
        self.stdout.write(f"\n{sep}")
        self.stdout.write(
            f"  OVERALL RESULTS  ({len(trades)} trades  |  {years} years)"
        )
        self.stdout.write(sep)
        self.stdout.write(
            f"  Win Rate     : {win_rate:.1f}%   ({len(wins)}W / {len(losses)}L / {len(expired)} expired)"
        )
        self.stdout.write(f"  Avg P&L      : {avg_pnl:+.1f}%  per trade")
        self.stdout.write(
            f"  Avg WIN      : +{avg_win:.1f}%   Avg LOSS : {avg_loss:.1f}%"
        )
        self.stdout.write(f"  Max consec.loss: {max_dd} in a row")
        self.stdout.write(
            f"  CE trades    : {len(ce_trades)}  → {len(ce_wins)/max(len(ce_trades),1)*100:.0f}% win"
        )
        self.stdout.write(
            f"  PE trades    : {len(pe_trades)}  → {len(pe_wins)/max(len(pe_trades),1)*100:.0f}% win"
        )

        self.stdout.write(f"\n{sep}")
        self.stdout.write("  WIN RATE BY CONFIDENCE BAND")
        self.stdout.write(sep)
        for band in ["90-100%", "80-89%", "70-79%", "62-69%"]:
            s = by_conf[band]
            if s["total"]:
                wr = s["w"] / s["total"] * 100
                apnl = sum(s["pnl"]) / s["total"]
                flag = (
                    ">>> BEST"
                    if wr >= 65
                    else ("GOOD" if wr >= 58 else ("OK" if wr >= 52 else "WEAK"))
                )
                self.stdout.write(
                    f"  {band}  {s['w']}/{s['total']} = {wr:.0f}%  avgP&L={apnl:+.1f}%  {flag}"
                )

        self.stdout.write(f"\n{sep}")
        self.stdout.write("  WIN RATE BY DAYS TO EXPIRY")
        self.stdout.write(sep)
        for k in ["1D(expiry)", "2-3D", "4-7D", "8D+"]:
            s = by_dte[k]
            if s["total"]:
                wr = s["w"] / s["total"] * 100
                flag = "TRADE" if wr >= 58 else ("CAUTION" if wr >= 52 else "AVOID")
                self.stdout.write(
                    f"  {k:<12}  {s['w']}/{s['total']} = {wr:.0f}%  {flag}"
                )

        self.stdout.write(f"\n{sep}")
        self.stdout.write("  YEAR-BY-YEAR BREAKDOWN")
        self.stdout.write(sep)
        for yr in sorted(by_year.keys()):
            s = by_year[yr]
            total = s["w"] + s["l"] + s["e"]
            wr = s["w"] / max(total, 1) * 100
            apnl = sum(s["pnl"]) / max(total, 1)
            bar = "█" * int(wr / 10)
            self.stdout.write(
                f"  {yr}  {s['w']:2d}W/{s['l']:2d}L/{s['e']:2d}E  "
                f"WR={wr:.0f}%  avgP={apnl:+.1f}%  {bar}"
            )

        self.stdout.write(f"\n{sep}")
        self.stdout.write("  BEST & WORST TRADES")
        self.stdout.write(sep)
        sorted_trades = sorted(trades, key=lambda x: x["pnl_pct"])
        for t in sorted_trades[:3]:
            self.stdout.write(
                f"  WORST  {t['date']}  {t['direction']}  conf={t['confidence']}%  "
                f"vix={t['vix']}  DTE={t['dte']}  P&L={t['pnl_pct']:+.1f}%"
            )
        self.stdout.write("  ...")
        for t in sorted_trades[-3:]:
            self.stdout.write(
                f"  BEST   {t['date']}  {t['direction']}  conf={t['confidence']}%  "
                f"vix={t['vix']}  DTE={t['dte']}  P&L={t['pnl_pct']:+.1f}%"
            )

        # Optional: find what signal combos have highest win rate
        self.stdout.write(f"\n{sep}")
        self.stdout.write("  SIGNAL THAT MOST OFTEN LED TO WIN")
        self.stdout.write(sep)
        from collections import Counter

        win_signals = Counter()
        loss_signals = Counter()
        for t in trades:
            for name, bias, _ in t["signals"]:
                key = f"{name}:{bias}"
                if t["outcome"] == "WIN":
                    win_signals[key] += 1
                else:
                    loss_signals[key] += 1
        for key, cnt in win_signals.most_common(6):
            total_sig = win_signals[key] + loss_signals.get(key, 0)
            if total_sig >= 10:
                wr = cnt / total_sig * 100
                self.stdout.write(f"  {key:<25}  {cnt}/{total_sig} = {wr:.0f}% win")

        self.stdout.write(f"\n{'='*60}\n")

        # Save to DB if requested
        if save_db:
            self._save_to_db(index, years, min_conf, trades, win_rate, avg_pnl)

    def _save_to_db(self, index, years, min_conf, trades, win_rate, avg_pnl):
        try:
            from marketdata.models import BacktestRun, BacktestTrade
            import json

            run = BacktestRun.objects.create(
                index=index,
                period_days=years * 365,
                status="DONE",
                total_trades=len(trades),
                wins=sum(1 for t in trades if t["outcome"] == "WIN"),
                losses=sum(1 for t in trades if t["outcome"] == "LOSS"),
                accuracy_pct=round(win_rate, 1),
                avg_rr=round(0.35 / 0.25, 2),
                total_pnl_pct=round(avg_pnl * len(trades), 1),
                data_quality="yfinance+BS+15yr",
            )
            for t in trades:
                BacktestTrade.objects.create(
                    run=run,
                    trade_date=t["date"],
                    signal_dir=t["direction"],
                    confidence=t["confidence"],
                    spot_entry=t["spot"],
                    spot_exit=t["spot"],
                    spot_chg_pct=t["pnl_pct"] / 100,
                    option_entry=t["option_entry"],
                    option_exit=t["option_exit"],
                    pnl_pct=t["pnl_pct"],
                    outcome="WIN" if t["outcome"] == "WIN" else "LOSS",
                    vix=t["vix"],
                    data_source="yfinance",
                )
            self.stdout.write(f"Saved to DB: BacktestRun id={run.id}")
        except Exception as e:
            self.stdout.write(f"DB save skipped: {e}")
