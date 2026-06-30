"""
Management command: track_signal_outcomes

Runs daily (best after 4 PM IST) to evaluate every past reversal signal
against actual market data and records:
  - direction_correct  : was BUY_CE/BUY_PE in the right direction?
  - actual_next_close  : market close on outcome_date
  - actual_change_pct  : % move on that day
  - result             : PASS / FAIL / HOLD
  - profit_pct         : estimated option premium gain/loss %
  - backtest_date      : today

Usage:
    python manage.py track_signal_outcomes
    python manage.py track_signal_outcomes --index NIFTY
    python manage.py track_signal_outcomes --days 30   # only last 30 days
    python manage.py track_signal_outcomes --rerun     # reprocess already-evaluated
"""

from datetime import date, timedelta
from django.core.management.base import BaseCommand
from option_reversal.models import OptionReversal
from marketdata.models import MarketRecord


def _next_trading_day(d: date) -> date:
    """Return the next weekday after d (skip weekends; holidays treated as trading days for simplicity)."""
    nxt = d + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def _estimate_option_gain(spot_change_pct: float, signal: str) -> float:
    """
    Rough option premium move estimate based on spot % change.
    Options typically move 3-5x the spot % move for ATM/OTM options.
    Returns premium change % (positive = profit for the buyer).
    """
    leverage = 4.0  # conservative 4x leverage for OTM options
    if signal == "BUY_CE":
        return round(spot_change_pct * leverage, 1)
    else:  # BUY_PE
        return round(-spot_change_pct * leverage, 1)


class Command(BaseCommand):
    help = "Evaluate past reversal signals against actual market outcomes"

    def add_arguments(self, parser):
        parser.add_argument(
            "--index",
            type=str,
            default=None,
            choices=["NIFTY", "SENSEX"],
            help="Only process this index",
        )
        parser.add_argument(
            "--days",
            type=int,
            default=365,
            help="Only process signals from the last N days (default: 365)",
        )
        parser.add_argument(
            "--rerun",
            action="store_true",
            help="Reprocess signals that already have an outcome",
        )

    def handle(self, *args, **options):
        today = date.today()
        cutoff = today - timedelta(days=options["days"])

        qs = OptionReversal.objects.filter(reversal_date__gte=cutoff)

        if options["index"]:
            qs = qs.filter(index=options["index"])

        # By default skip already-evaluated signals
        if not options["rerun"]:
            qs = qs.filter(direction_correct__isnull=True)

        # Only evaluate past signals (not today — market may still be open)
        qs = qs.filter(reversal_date__lt=today)

        total = qs.count()
        self.stdout.write(f"Evaluating {total} signals...")

        updated = skipped = 0

        for signal in qs.iterator():
            outcome_date = _next_trading_day(signal.reversal_date)

            # Need the spot on the signal date and the outcome date
            curr_rec = MarketRecord.objects.filter(
                index=signal.index, interval="1d", date=signal.reversal_date
            ).first()
            next_rec = MarketRecord.objects.filter(
                index=signal.index, interval="1d", date=outcome_date
            ).first()

            if not curr_rec or not next_rec:
                skipped += 1
                continue

            curr_close = float(curr_rec.close)
            next_close = float(next_rec.close)
            change_pct = round((next_close - curr_close) / curr_close * 100, 2)

            market_went_up = next_close > curr_close
            direction_ok = (signal.momentum_bias == "BUY_CE" and market_went_up) or (
                signal.momentum_bias == "BUY_PE" and not market_went_up
            )

            result = "PASS" if direction_ok else "FAIL"

            # Estimated option premium gain %
            prem_gain = _estimate_option_gain(change_pct, signal.momentum_bias)

            signal.actual_next_close = round(next_close, 2)
            signal.actual_change_pct = change_pct
            signal.direction_correct = direction_ok
            signal.outcome_date = outcome_date
            signal.result = result
            signal.profit_pct = prem_gain
            signal.backtest_date = today

            signal.save(
                update_fields=[
                    "actual_next_close",
                    "actual_change_pct",
                    "direction_correct",
                    "outcome_date",
                    "result",
                    "profit_pct",
                    "backtest_date",
                ]
            )
            updated += 1

        # Print summary
        self.stdout.write(
            self.style.SUCCESS(
                f"\nDone — updated: {updated} | skipped (no data): {skipped}"
            )
        )

        # Print per-index accuracy
        self.stdout.write("\n=== Accuracy Summary ===")
        for idx in ["NIFTY", "SENSEX"]:
            signals = OptionReversal.objects.filter(
                index=idx,
                direction_correct__isnull=False,
                reversal_date__gte=today - timedelta(days=90),
            )
            total_idx = signals.count()
            correct = signals.filter(direction_correct=True).count()
            if total_idx:
                acc = correct / total_idx * 100
                self.stdout.write(
                    f"  {idx:12} last 90d: {correct}/{total_idx} = {acc:.1f}%"
                )
