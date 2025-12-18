# trade_plans/management/commands/market_to_tradeplan_worker.py
"""
Management command to generate trade plans based on market conditions.

Runs every 2 minutes during market hours.
"""

import time
import logging
from datetime import datetime, time as dt_time

from django.core.management.base import BaseCommand
from django.utils import timezone

from trade_plans.plan_generator import TradePlanGenerator
from trade_plans.models import TradePlan, TradePlanSettings

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Generate trade plans based on market intelligence (runs periodically)"
    
    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run once and exit (instead of continuous loop)"
        )
        parser.add_argument(
            "--interval",
            type=int,
            default=120,
            help="Interval between runs in seconds (default: 120)"
        )
        parser.add_argument(
            "--instrument",
            type=str,
            default="NIFTY",
            choices=["NIFTY", "BANKNIFTY", "SENSEX"],
            help="Instrument to generate plans for"
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Force plan generation (skip market hour checks)"
        )
    
    def handle(self, *args, **options):
        once = options["once"]
        interval = options["interval"]
        instrument = options["instrument"]
        force = options["force"]
        
        self.stdout.write(f"Trade Plan Worker started for {instrument}")
        self.stdout.write(f"Interval: {interval}s, Once: {once}, Force: {force}")
        
        settings = TradePlanSettings.get_settings()
        if not settings.enabled:
            self.stdout.write(
                self.style.WARNING("Trade plan generation is disabled in settings")
            )
            if not force:
                return
        
        generator = TradePlanGenerator(instrument=instrument)
        
        while True:
            try:
                self._run_cycle(generator, force)
            except Exception as e:
                logger.exception(f"Error in trade plan worker cycle: {e}")
                self.stdout.write(self.style.ERROR(f"Error: {e}"))
            
            if once:
                break
            
            self.stdout.write(f"Sleeping {interval}s until next cycle...")
            time.sleep(interval)
    
    def _run_cycle(self, generator: TradePlanGenerator, force: bool):
        """Run one cycle of plan generation"""
        now = datetime.now()
        self.stdout.write(f"\n--- Cycle at {now.strftime('%H:%M:%S')} ---")
        
        # Check if market is open
        if not force:
            market_open = dt_time(9, 15)
            market_close = dt_time(15, 30)
            
            if not (market_open <= now.time() <= market_close):
                self.stdout.write("Market closed, skipping")
                return
            
            # Skip weekends
            if now.weekday() >= 5:
                self.stdout.write("Weekend, skipping")
                return
        
        # Check for existing pending plans
        pending_count = TradePlan.objects.filter(
            instrument=generator.instrument,
            status__in=["PENDING", "READY"]
        ).count()
        
        if pending_count >= 3:
            self.stdout.write(
                self.style.WARNING(f"Already {pending_count} pending plans, skipping")
            )
            return
        
        # Generate plan
        plan = generator.generate_plan(force=force)
        
        if plan:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Created plan: {plan.side}@{plan.strike} "
                    f"(Confidence: {plan.confidence_bucket} {plan.confidence_score}%)"
                )
            )
            self.stdout.write(f"  Reason: {plan.reason_text}")
            self.stdout.write(f"  Entry: {plan.entry_price_est}, SL: {plan.stop_loss_price}, Target: {plan.target_price}")
            self.stdout.write(f"  Lots: {plan.suggested_lots}, Wait: {plan.wait_time_est_text}")
        else:
            self.stdout.write("No plan generated (conditions not met)")
