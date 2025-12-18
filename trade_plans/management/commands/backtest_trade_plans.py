# trade_plans/management/commands/backtest_trade_plans.py
"""
Management command to run backtests on historical trade plans.
"""

import logging
from datetime import date, timedelta

from django.core.management.base import BaseCommand

from trade_plans.backtester import TradePlanBacktester

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Run backtests across historical data and print aggregate metrics"
    
    def add_arguments(self, parser):
        parser.add_argument(
            "--lookback",
            type=int,
            default=730,
            help="Number of days to look back (default: 730 = 2 years)"
        )
        parser.add_argument(
            "--sample",
            type=int,
            default=500,
            help="Number of samples to test (default: 500)"
        )
        parser.add_argument(
            "--instrument",
            type=str,
            default="NIFTY",
            choices=["NIFTY", "BANKNIFTY", "SENSEX"],
            help="Instrument to backtest"
        )
    
    def handle(self, *args, **options):
        lookback = options["lookback"]
        sample = options["sample"]
        instrument = options["instrument"]
        
        self.stdout.write(f"\n{'='*60}")
        self.stdout.write(f"Trade Plans Backtest Report")
        self.stdout.write(f"{'='*60}")
        self.stdout.write(f"Instrument: {instrument}")
        self.stdout.write(f"Lookback: {lookback} days")
        self.stdout.write(f"Sample Size: {sample}")
        self.stdout.write(f"{'='*60}\n")
        
        backtester = TradePlanBacktester()
        
        self.stdout.write("Running backtest...")
        results = backtester.run_bulk_backtest(
            instrument=instrument,
            lookback_days=lookback,
            sample_size=sample
        )
        
        self.stdout.write(f"\n{'='*60}")
        self.stdout.write("RESULTS SUMMARY")
        self.stdout.write(f"{'='*60}")
        
        self.stdout.write(f"\nTotal Trades: {results['total_trades']}")
        self.stdout.write(f"Wins: {results['wins']}")
        self.stdout.write(f"Losses: {results['losses']}")
        self.stdout.write(f"Expired: {results['expired']}")
        
        win_rate = results['win_rate']
        if win_rate >= 55:
            style = self.style.SUCCESS
        elif win_rate >= 45:
            style = self.style.WARNING
        else:
            style = self.style.ERROR
        
        self.stdout.write(style(f"\nWin Rate: {win_rate}%"))
        self.stdout.write(f"Average P&L: {results['avg_pnl_pct']}%")
        
        self.stdout.write(f"\n{'='*60}")
        
        # Performance breakdown
        if results['total_trades'] > 0:
            self.stdout.write("\nPerformance Metrics:")
            self.stdout.write(f"  - Target Hit Rate: {results['wins']/results['total_trades']*100:.1f}%")
            self.stdout.write(f"  - Stop Loss Rate: {results['losses']/results['total_trades']*100:.1f}%")
            self.stdout.write(f"  - Expiry Rate: {results['expired']/results['total_trades']*100:.1f}%")
            
            # Expected value calculation
            avg_win = float(options.get("target_pct", 40))  # Default 40%
            avg_loss = float(options.get("sl_pct", 25))  # Default 25%
            
            ev = (win_rate/100 * avg_win) - ((100-win_rate)/100 * avg_loss)
            
            ev_style = self.style.SUCCESS if ev > 0 else self.style.ERROR
            self.stdout.write(ev_style(f"\nExpected Value per Trade: {ev:.2f}%"))
        
        self.stdout.write(f"\n{'='*60}\n")
