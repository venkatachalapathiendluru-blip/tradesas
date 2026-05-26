"""
Master daily auto-update command.
Runs all data refresh steps in the correct order.

Modes:
  --mode premarket   08:45 IST  — sync yesterday's close, compute sniper, morning plan
  --mode intraday    every 5min during market — refresh OHLC + live sniper + trade plan
  --mode eod         16:00 IST  — final sync, reversals, outcomes, patterns
  --mode full        run all steps (manual / first-run)

Usage:
  python manage.py daily_auto_update --mode eod
  python manage.py daily_auto_update --mode intraday
  python manage.py daily_auto_update --mode full
"""
import time
import traceback
from datetime import datetime, date
import pytz
from django.core.management.base import BaseCommand
from django.core.management import call_command

IST = pytz.timezone("Asia/Kolkata")
LOG_DIR = "/home/venkat/trade/logs"


def _now_ist():
    return datetime.now(IST)


def _step(label, fn, *args, **kwargs):
    t0 = time.perf_counter()
    try:
        fn(*args, **kwargs)
        elapsed = round(time.perf_counter() - t0, 1)
        print(f"  ✅ {label} ({elapsed}s)")
        return True
    except Exception as e:
        elapsed = round(time.perf_counter() - t0, 1)
        print(f"  ❌ {label} FAILED ({elapsed}s): {e}")
        return False


def sync_market_data():
    """Sync OHLC for all 3 indices via yfinance."""
    import warnings
    warnings.filterwarnings("ignore")
    from marketdata.views import run_update
    for index in ["NIFTY", "BANKNIFTY", "SENSEX"]:
        try:
            result = run_update(auto=True, index=index)
            print(f"    {index}: {result}")
        except Exception as e:
            print(f"    {index} sync error: {e}")


def compute_sniper_levels():
    from marketdata.views import compute_and_store_sniper
    compute_and_store_sniper()


def detect_reversals():
    from option_reversal.views import detect_option_reversals
    for index in ["NIFTY", "BANKNIFTY", "SENSEX"]:
        try:
            result = detect_option_reversals(index, interval="1d", min_confirmation_bars=2)
            print(f"    {index}: {len(result)} new signals")
        except Exception as e:
            print(f"    {index} reversal error: {e}")


def track_outcomes():
    call_command("track_signal_outcomes", verbosity=0)


def generate_trade_plan():
    import warnings
    warnings.filterwarnings("ignore")
    from trade_plans.plan_generator import TradePlanGenerator
    for index in ["NIFTY", "BANKNIFTY", "SENSEX"]:
        try:
            gen = TradePlanGenerator(index)
            plan = gen.generate_plan()
            if plan:
                print(f"    {index}: plan generated — {plan.strike} {plan.side} (conf {plan.confidence_score:.0f})")
            else:
                print(f"    {index}: no plan (conditions not met)")
        except Exception as e:
            print(f"    {index} plan error: {e}")


def scan_patterns():
    from marketdata.models import MarketRecord, CandlestickPattern
    from marketdata.pattern_detector import PatternDetector
    from datetime import date
    today = date.today()
    for index in ["NIFTY", "BANKNIFTY", "SENSEX"]:
        try:
            recs = list(
                MarketRecord.objects.filter(index=index, interval="1d").order_by("-date")[:30]
            )
            if recs:
                detector = PatternDetector(records=list(reversed(recs)))
                patterns = detector.detect_all_patterns()
                print(f"    {index}: {len(patterns)} patterns detected")
        except Exception as e:
            print(f"    {index} pattern error: {e}")


class Command(BaseCommand):
    help = "Master daily auto-update — syncs all data in correct order"

    def add_arguments(self, parser):
        parser.add_argument(
            "--mode",
            choices=["premarket", "intraday", "eod", "full"],
            default="intraday",
            help="Which update sequence to run",
        )

    def handle(self, *args, **options):
        mode = options["mode"]
        now = _now_ist()
        print(f"\n{'='*55}")
        print(f"  TradeAssist Auto-Update [{mode.upper()}]")
        print(f"  {now.strftime('%Y-%m-%d %H:%M:%S IST')}")
        print(f"{'='*55}")

        if mode == "premarket":
            # 08:45 IST — sync yesterday's data, build morning setup
            print("\n[1] Sync market data (yesterday's close)...")
            _step("Market data sync", sync_market_data)
            print("\n[2] Compute sniper levels...")
            _step("Sniper levels", compute_sniper_levels)
            print("\n[3] Generate morning trade plan...")
            _step("Trade plan", generate_trade_plan)

        elif mode == "intraday":
            # Every 5 min during 9:15–15:30 IST
            print("\n[1] Sync live market data...")
            _step("Market data sync", sync_market_data)
            print("\n[2] Update sniper levels...")
            _step("Sniper levels", compute_sniper_levels)
            print("\n[3] Update trade plans...")
            _step("Trade plan", generate_trade_plan)

        elif mode == "eod":
            # 16:00 IST — full end-of-day refresh
            print("\n[1] Final market data sync...")
            _step("Market data sync", sync_market_data)
            print("\n[2] Compute sniper levels...")
            _step("Sniper levels", compute_sniper_levels)
            print("\n[3] Detect reversal signals...")
            _step("Reversal detection", detect_reversals)
            print("\n[4] Evaluate signal outcomes...")
            _step("Outcome tracking", track_outcomes)
            print("\n[5] Scan candlestick patterns...")
            _step("Pattern scan", scan_patterns)
            print("\n[6] Generate next-day trade plans...")
            _step("Trade plan", generate_trade_plan)

        elif mode == "full":
            # Manual full run
            print("\n[1] Sync market data (full year)...")
            _step("Market data sync", sync_market_data)
            print("\n[2] Compute sniper levels...")
            _step("Sniper levels", compute_sniper_levels)
            print("\n[3] Detect reversal signals...")
            _step("Reversal detection", detect_reversals)
            print("\n[4] Evaluate signal outcomes...")
            _step("Outcome tracking", track_outcomes)
            print("\n[5] Scan candlestick patterns...")
            _step("Pattern scan", scan_patterns)
            print("\n[6] Generate trade plans...")
            _step("Trade plan", generate_trade_plan)

        print(f"\n{'='*55}")
        print(f"  Done — {_now_ist().strftime('%H:%M:%S IST')}")
        print(f"{'='*55}\n")
