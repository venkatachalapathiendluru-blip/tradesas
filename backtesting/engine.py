"""
backtesting/engine.py — Historical replay engine.

Three data sources (Tier A/B/C), all READ-ONLY:
  Tier A — TradeSignal records in DB (real live outcomes, best quality)
  Tier B — BacktestTrade records in DB (historical yfinance+BS replay)
  Tier C — Fresh yfinance replay (self-contained, no DB dependency)

SAFETY: No writes to DB except analytics/ SQLite file.
        No live signal or trade code is called.
"""

from __future__ import annotations
import os
import math
import logging
import datetime
from typing import List, Dict, Optional

logger = logging.getLogger(__name__)

# ── Index constants (mirrors existing code — DO NOT IMPORT from live engine) ──
_STEP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
def _lot_fn(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        return get_index_config(index.upper())["lot_size"]
    except Exception:
        return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index.upper(), 65)


_LOT = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}  # kept for any direct dict access
_YFTK = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
_VIXTK = "^INDIAVIX"
_RISK_FREE = 0.065


def _bs_call_put(S: float, K: float, T: float, sigma: float) -> tuple[float, float]:
    """Delegates to canonical Black-Scholes in marketdata.backtest_engine."""
    try:
        from marketdata.backtest_engine import _bs
        return _bs(S, K, T, sigma)
    except Exception:
        return (max(0.0, S - K), max(0.0, K - S))


def _atm_premium_estimate(spot: float, vix: float, dte: int) -> float:
    """Estimate ATM straddle half (either CE or PE ATM price via BS)."""
    sigma = vix / 100
    T = max(dte, 0.5) / 365
    K = round(spot / 50) * 50  # NIFTY step approximation
    ce, pe = _bs_call_put(spot, K, T, sigma)
    return round((ce + pe) / 2, 2)


class TierALoader:
    """Load real TradeSignal outcomes from live DB (Django ORM)."""

    @staticmethod
    def load(index: str, days: int = 90) -> List[Dict]:
        """Returns list of trade dicts. Read-only."""
        try:
            import django

            # Ensure Django is set up (for standalone scripts)
            if not os.environ.get("DJANGO_SETTINGS_MODULE"):
                os.environ.setdefault(
                    "DJANGO_SETTINGS_MODULE", "trading_assistant.settings"
                )
                django.setup()
            from accounts.models import TradeSignal
            import datetime as _dt
            from django.utils import timezone as _tz

            cutoff = _tz.now() - _dt.timedelta(days=days)
            qs = (
                TradeSignal.objects.filter(
                    index__iexact=index, generated_at__gte=cutoff
                )
                .exclude(outcome="PENDING")
                .order_by("generated_at")
            )

            trades = []
            for s in qs:
                trades.append(
                    {
                        "source": "live_db",
                        "index": s.index,
                        "entry_date": s.generated_at.date().isoformat(),
                        "direction": s.direction,
                        "confidence": s.confidence,
                        "confidence_score": s.confidence_score,
                        "strike": s.strike,
                        "entry_lo": float(s.entry_lo or 0),
                        "entry_hi": float(s.entry_hi or 0),
                        "stop_loss": float(s.stop_loss or 0),
                        "target1": float(s.target1 or 0),
                        "target2": float(s.target2 or 0),
                        "vix": float(s.vix or 0),
                        "pcr": float(s.pcr or 0),
                        "spot": float(s.spot or 0),
                        "outcome": s.outcome,
                        "pnl_pct": float(s.pnl_pct or 0),
                        "exit_price": float(s.exit_price or 0),
                        "resolved_at": (
                            s.resolved_at.isoformat() if s.resolved_at else None
                        ),
                        "failure_reason": s.failure_reason or "",
                        "signals_used": None,  # Not stored in TradeSignal yet
                    }
                )
            return trades
        except Exception as e:
            logger.warning("TierA load failed: %s", e)
            return []


class TierBLoader:
    """Load BacktestTrade records from DB (yfinance+BS historical replay)."""

    @staticmethod
    def load(index: str, days: int = 365) -> List[Dict]:
        """Returns list of trade dicts. Read-only."""
        try:
            import django

            if not os.environ.get("DJANGO_SETTINGS_MODULE"):
                os.environ.setdefault(
                    "DJANGO_SETTINGS_MODULE", "trading_assistant.settings"
                )
                django.setup()
            from marketdata.models import BacktestTrade, BacktestRun
            import datetime as _dt
            from django.utils import timezone as _tz

            cutoff = _tz.now() - _dt.timedelta(days=days)
            runs = BacktestRun.objects.filter(
                index__iexact=index,
                status="DONE",
                run_date__gte=cutoff,
            ).order_by("-run_date")

            if not runs.exists():
                runs = BacktestRun.objects.filter(
                    index__iexact=index, status="DONE"
                ).order_by("-run_date")[:5]

            trades = []
            for run in runs:
                for bt in BacktestTrade.objects.filter(run=run).order_by("trade_date"):
                    trades.append(
                        {
                            "source": "backtest_db",
                            "run_id": run.id,
                            "index": run.index,
                            "entry_date": (
                                bt.trade_date.isoformat() if bt.trade_date else ""
                            ),
                            "direction": bt.signal_dir,
                            "confidence": bt.confidence or "",
                            "confidence_score": 0,
                            "strike": 0,
                            "entry_lo": float(bt.option_entry or 0),
                            "entry_hi": float(bt.option_entry or 0),
                            "stop_loss": round(float(bt.option_entry or 0) * 0.75, 2),
                            "target1": round(float(bt.option_entry or 0) * 1.35, 2),
                            "target2": round(float(bt.option_entry or 0) * 1.65, 2),
                            "vix": float(bt.vix or 0),
                            "pcr": float(bt.pcr or 0),
                            "spot": float(bt.spot_entry or 0),
                            "outcome": bt.outcome,
                            "pnl_pct": float(bt.pnl_pct or 0),
                            "exit_price": float(bt.option_exit or 0),
                            "signals_used": bt.signals_used or {},
                            "data_source": bt.data_source or "yfinance",
                        }
                    )
            return trades
        except Exception as e:
            logger.warning("TierB load failed: %s", e)
            return []


class TierCEngine:
    """
    Self-contained historical replay using yfinance OHLCV + Black-Scholes.
    Completely independent of live trading code.
    """

    def __init__(self, index: str = "NIFTY", years: int = 2):
        self.index = index.upper()
        self.years = min(years, 15)
        self.step = _STEP.get(self.index, 50)
        self.lot = _lot_fn(self.index)
        self.yftk = _YFTK.get(self.index, "^NSEI")

    def run(self) -> List[Dict]:
        """Run fresh historical backtest. Returns list of trade dicts."""
        try:
            import yfinance as yf
            import warnings

            warnings.filterwarnings("ignore")
        except ImportError:
            logger.error("yfinance not installed")
            return []

        end = datetime.date.today()
        start = end - datetime.timedelta(days=365 * self.years + 90)

        logger.info(
            "TierC backtest: %s %d years (%s → %s)", self.index, self.years, start, end
        )

        spot_df = yf.download(
            self.yftk,
            start=str(start),
            end=str(end),
            progress=False,
            auto_adjust=True,
            timeout=20,
        )
        vix_df = yf.download(
            _VIXTK,
            start=str(start),
            end=str(end),
            progress=False,
            auto_adjust=True,
            timeout=20,
        )

        if spot_df is None or len(spot_df) < 20:
            logger.error("yfinance spot download failed for %s", self.index)
            return []

        # Flatten MultiIndex columns if present
        for df in (spot_df, vix_df):
            if hasattr(df.columns, "droplevel"):
                try:
                    df.columns = df.columns.droplevel(1)
                except Exception:
                    pass

        vix_dict = {}
        if vix_df is not None and len(vix_df) > 0:
            for idx, row in vix_df.iterrows():
                key = idx.date() if hasattr(idx, "date") else idx
                vix_dict[key] = float(row.get("Close") or 15.0)

        spot_df = spot_df.dropna(subset=["Close"])

        # Compute EMA20 on close
        close_series = spot_df["Close"]
        ema20 = close_series.ewm(span=20, adjust=False).mean()
        ema50 = close_series.ewm(span=50, adjust=False).mean()

        trades = []
        rows = list(spot_df.iterrows())
        skip_until = None

        for i in range(20, len(rows)):
            date_idx, row = rows[i]
            trade_date = date_idx.date() if hasattr(date_idx, "date") else date_idx

            if skip_until and trade_date <= skip_until:
                continue

            spot = float(row["Close"])
            high = float(row["High"])
            low = float(row["Low"])
            prev_r = rows[i - 1]
            prev_close = float(prev_r[1]["Close"])
            live_pct = (spot - prev_close) / prev_close * 100

            vix = vix_dict.get(trade_date, 15.0)
            e20 = float(ema20.iloc[i])
            e50 = float(ema50.iloc[i])

            # ── Compute signals (simplified, no live API) ──
            signal = self._compute_backtest_signal(
                spot, live_pct, vix, e20, e50, trade_date
            )
            if signal["direction"] == "NEUTRAL":
                continue
            if signal["confidence"] < 62:
                continue

            # ── Estimate ATM premium ──
            dte = 5  # approximation (weekly options)
            sigma = vix / 100
            T = max(dte, 0.5) / 365
            atm = round(spot / self.step) * self.step
            ce_price, pe_price = _bs_call_put(spot, atm, T, sigma)
            prem = ce_price if signal["direction"] == "BULLISH" else pe_price
            prem = max(prem, 20.0)

            sl_mult = 0.75 if dte <= 2 else 0.65
            t1_mult = 1.35
            t2_mult = 1.65
            sl = round(prem * sl_mult, 2)
            t1 = round(prem * t1_mult, 2)
            t2 = round(prem * t2_mult, 2)

            # ── Simulate intraday outcome ──
            outcome, exit_prem, pnl_pct = self._simulate_trade(
                spot, high, low, prem, sl, t1, t2, signal["direction"]
            )

            trades.append(
                {
                    "source": "yfinance_replay",
                    "index": self.index,
                    "entry_date": str(trade_date),
                    "direction": "CE" if signal["direction"] == "BULLISH" else "PE",
                    "confidence": signal["confidence_label"],
                    "confidence_score": signal["confidence"],
                    "strike": atm,
                    "entry_lo": round(prem * 0.97, 2),
                    "entry_hi": round(prem * 1.03, 2),
                    "stop_loss": sl,
                    "target1": t1,
                    "target2": t2,
                    "vix": vix,
                    "pcr": 0,  # Not available in yfinance
                    "spot": spot,
                    "outcome": outcome,
                    "pnl_pct": pnl_pct,
                    "exit_price": exit_prem,
                    "signals_fired": signal["signals_fired"],
                    "net_score": signal["net_score"],
                }
            )
            skip_until = trade_date  # 1 trade per day max

        logger.info("TierC done: %d trades for %s", len(trades), self.index)
        return trades

    def _compute_backtest_signal(
        self,
        spot: float,
        live_pct: float,
        vix: float,
        ema20: float,
        ema50: float,
        date: datetime.date,
    ) -> Dict:
        """Compute a simplified signal using only yfinance-available data."""
        signals_fired = []
        net_score = 0

        # Momentum
        if live_pct > 1.5:
            net_score += 9
            signals_fired.append(("Day Momentum", "BULLISH"))
        elif live_pct > 0.4:
            net_score += 5
            signals_fired.append(("Day Momentum", "BULLISH"))
        elif live_pct < -1.5:
            net_score -= 9
            signals_fired.append(("Day Momentum", "BEARISH"))
        elif live_pct < -0.4:
            net_score -= 5
            signals_fired.append(("Day Momentum", "BEARISH"))

        # VIX
        if vix < 13:
            net_score += 15
            signals_fired.append(("VIX", "BULLISH"))
        elif vix < 16:
            net_score += 7
            signals_fired.append(("VIX", "BULLISH"))
        elif vix > 22:
            net_score -= 15
            signals_fired.append(("VIX", "BEARISH"))
        elif vix > 18:
            net_score -= 7
            signals_fired.append(("VIX", "NEUTRAL"))

        # EMA trend
        if spot > ema20 * 1.002:
            net_score += 8
            signals_fired.append(("EMA20", "BULLISH"))
        elif spot < ema20 * 0.998:
            net_score -= 8
            signals_fired.append(("EMA20", "BEARISH"))

        if ema20 > ema50 * 1.001:
            net_score += 5
            signals_fired.append(("EMA50", "BULLISH"))
        elif ema20 < ema50 * 0.999:
            net_score -= 5
            signals_fired.append(("EMA50", "BEARISH"))

        # Weekday bias (Mondays and expiry day patterns)
        weekday = date.weekday()  # 0=Mon, 1=Tue, 4=Fri
        if weekday == 0:  # Monday
            net_score = int(net_score * 0.8)  # slight caution Monday open gap risk

        # Direction
        if net_score > 5:
            direction = "BULLISH"
        elif net_score < -5:
            direction = "BEARISH"
        else:
            direction = "NEUTRAL"

        # Confidence
        dir_abs = [
            abs(s) for (n, s_str) in signals_fired for s in [net_score] if s != 0
        ]
        max_possible = 37  # sum of weights used above
        raw_conf = abs(net_score) / max_possible * 100 if max_possible else 0
        conf = min(100, round(raw_conf))

        return {
            "direction": direction,
            "confidence": conf,
            "confidence_label": (
                "HIGH" if conf >= 65 else ("MEDIUM" if conf >= 40 else "LOW")
            ),
            "net_score": net_score,
            "signals_fired": signals_fired,
        }

    def _simulate_trade(
        self,
        spot: float,
        high: float,
        low: float,
        prem: float,
        sl: float,
        t1: float,
        t2: float,
        direction: str,
    ) -> tuple[str, float, float]:
        """
        Simulate intraday option trade using day's High/Low.
        For options: spot move → premium move approximation using delta=0.5 (ATM).
        """
        delta = 0.5
        spot_move_up = (high - spot) / spot * 100
        spot_move_dn = (spot - low) / spot * 100
        premium_up_pct = spot_move_up * delta * 2
        premium_dn_pct = spot_move_dn * delta * 2

        if direction == "BULLISH":
            best_prem = prem * (1 + premium_up_pct / 100)
            worst_prem = prem * (1 - premium_dn_pct / 100)
        else:
            best_prem = prem * (1 + premium_dn_pct / 100)
            worst_prem = prem * (1 - premium_up_pct / 100)

        if worst_prem <= sl:
            pnl_pct = round((sl - prem) / prem * 100, 2)
            return ("LOSS", sl, pnl_pct)
        if best_prem >= t2:
            pnl_pct = round((t2 - prem) / prem * 100, 2)
            return ("WIN_T2", t2, pnl_pct)
        if best_prem >= t1:
            pnl_pct = round((t1 - prem) / prem * 100, 2)
            return ("WIN_T1", t1, pnl_pct)

        close_prem = prem * (1 + (premium_up_pct - premium_dn_pct) / 2 / 100)
        pnl_pct = round((close_prem - prem) / prem * 100, 2)
        outcome = "WIN_T1" if close_prem >= prem else "EXPIRED"
        return (outcome, round(close_prem, 2), pnl_pct)


class BacktestRunner:
    """
    High-level runner: tries Tier A first, falls back to Tier B, then Tier C.
    Returns standardised result dict.
    """

    def __init__(self, index: str = "NIFTY", years: int = 2, tier: str = "auto"):
        self.index = index.upper()
        self.years = years
        self.tier = tier  # "A", "B", "C", or "auto"

    def run(self) -> Dict:
        from backtesting.metrics import full_metrics

        tiers_used = []
        all_trades = []

        if self.tier in ("auto", "A"):
            trades_a = TierALoader.load(self.index, days=self.years * 365)
            if trades_a:
                all_trades.extend(trades_a)
                tiers_used.append("A:live_db")

        if self.tier in ("auto", "B") and not all_trades:
            trades_b = TierBLoader.load(self.index, days=self.years * 365)
            if trades_b:
                all_trades.extend(trades_b)
                tiers_used.append("B:backtest_db")

        if self.tier in ("auto", "C") and not all_trades:
            engine_c = TierCEngine(self.index, years=self.years)
            trades_c = engine_c.run()
            all_trades.extend(trades_c)
            tiers_used.append("C:yfinance_replay")

        if self.tier == "C":
            engine_c = TierCEngine(self.index, years=self.years)
            all_trades = engine_c.run()
            tiers_used = ["C:yfinance_replay"]

        metrics = full_metrics(all_trades, label=f"{self.index} {self.years}yr")
        metrics["data_tiers"] = tiers_used
        metrics["index"] = self.index
        metrics["years"] = self.years
        metrics["trades"] = all_trades

        return metrics
