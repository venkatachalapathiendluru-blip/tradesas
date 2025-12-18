# trade_plans/management/commands/tradeplan_monitor.py
"""
Management command to monitor active trade plans.

Watches PENDING and EXECUTED plans, updates status based on price movements.
"""

import time
import logging
from datetime import datetime, time as dt_time
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.utils import timezone

from trade_plans.models import TradePlan, TradeExecution, TradePlanSettings

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Monitor active trade plans and update status (runs every 30-60s)"
    
    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run once and exit"
        )
        parser.add_argument(
            "--interval",
            type=int,
            default=30,
            help="Interval between runs in seconds (default: 30)"
        )
        parser.add_argument(
            "--instrument",
            type=str,
            default="NIFTY",
            help="Instrument to monitor"
        )
    
    def handle(self, *args, **options):
        once = options["once"]
        interval = options["interval"]
        instrument = options["instrument"]
        
        self.stdout.write(f"Trade Plan Monitor started for {instrument}")
        
        while True:
            try:
                self._run_cycle(instrument)
            except Exception as e:
                logger.exception(f"Error in monitor cycle: {e}")
                self.stdout.write(self.style.ERROR(f"Error: {e}"))
            
            if once:
                break
            
            time.sleep(interval)
    
    def _run_cycle(self, instrument: str):
        """Run one monitoring cycle"""
        now = timezone.now()
        
        # Monitor PENDING plans
        self._check_pending_plans(instrument, now)
        
        # Monitor EXECUTED trades
        self._check_executed_trades(instrument, now)
    
    def _check_pending_plans(self, instrument: str, now):
        """Check pending plans for entry window expiry or ready status"""
        pending_plans = TradePlan.objects.filter(
            instrument=instrument,
            status="PENDING"
        )
        
        for plan in pending_plans:
            # Check if entry window expired
            if now > plan.entry_window_to:
                plan.status = "EXPIRED"
                plan.result_reason = "Entry window expired without execution"
                plan.save(update_fields=["status", "result_reason", "updated_at"])
                
                self.stdout.write(
                    self.style.WARNING(f"Plan {plan.id} expired: {plan.side}@{plan.strike}")
                )
                continue
            
            # Check if ready for execution (price conditions met)
            if self._check_entry_conditions(plan):
                plan.status = "READY"
                plan.save(update_fields=["status", "updated_at"])
                
                self.stdout.write(
                    self.style.SUCCESS(f"Plan {plan.id} ready for execution")
                )
                
                # Auto-execute if enabled
                if plan.auto_execute and (plan.confidence_bucket != "LOW" or plan.force_auto_low):
                    self._auto_execute_plan(plan)
    
    def _check_executed_trades(self, instrument: str, now):
        """Monitor executed trades for SL/target hits"""
        executed_plans = TradePlan.objects.filter(
            instrument=instrument,
            status="EXECUTED"
        ).select_related()
        
        for plan in executed_plans:
            execution = plan.executions.order_by("-created_at").first()
            if not execution:
                continue
            
            # Fetch current option price
            current_price = self._get_current_option_price(
                instrument, plan.strike, plan.side
            )
            
            if current_price is None:
                continue
            
            entry_price = float(execution.actual_entry_price)
            
            # Update max profit/drawdown tracking
            if execution.max_profit_reached is None or current_price > float(execution.max_profit_reached or 0):
                execution.max_profit_reached = Decimal(str(current_price))
            
            if execution.max_drawdown is None or current_price < float(execution.max_drawdown or entry_price):
                execution.max_drawdown = Decimal(str(current_price))
            
            execution.save(update_fields=["max_profit_reached", "max_drawdown", "updated_at"])
            
            # Check stop loss
            if plan.stop_loss_price and current_price <= float(plan.stop_loss_price):
                self._close_trade(plan, execution, current_price, "SL_HIT")
                continue
            
            # Check targets (multi-tier)
            target_3_price = entry_price * (1 + float(plan.target_3_pct) / 100)
            target_2_price = entry_price * (1 + float(plan.target_2_pct) / 100)
            target_1_price = entry_price * (1 + float(plan.target_1_pct) / 100)
            
            if current_price >= target_3_price:
                self._close_trade(plan, execution, current_price, "TARGET_3")
            elif current_price >= target_2_price:
                # Partial booking at target 2
                self.stdout.write(f"Plan {plan.id}: Target 2 reached ({current_price:.2f})")
            elif current_price >= target_1_price:
                # Partial booking at target 1
                self.stdout.write(f"Plan {plan.id}: Target 1 reached ({current_price:.2f})")
    
    def _check_entry_conditions(self, plan: TradePlan) -> bool:
        """
        Check if entry conditions are met for a plan
        
        For now, simple check - can be enhanced with breakout confirmation
        """
        # Get current spot price and optional sniper/option-chain context
        from marketdata.models import MarketRecord, SniperLevel, OptionChain
        from datetime import date
        
        try:
            latest = MarketRecord.objects.filter(
                index=plan.instrument
            ).order_by("-date", "-hour").first()
            
            if not latest:
                return False
            
            current_spot = float(latest.close)
            plan_spot = float(plan.spot_price) if plan.spot_price else 0
            
            # --- 1) Check for significant move in expected direction ---
            move_pct = (current_spot - plan_spot) / plan_spot * 100 if plan_spot > 0 else 0

            direction_ok = False
            if plan.side == "CE" and move_pct > 0.2:  # 0.2% up move
                direction_ok = True
            elif plan.side == "PE" and move_pct < -0.2:  # 0.2% down move
                direction_ok = True

            if not direction_ok:
                return False

            # --- 2) Confirm with SniperLevel breakout bands if available ---
            try:
                today = date.today()
                sniper = SniperLevel.objects.filter(
                    index=plan.instrument,
                    date__lte=today
                ).order_by("-date").first()
            except Exception:
                sniper = None

            if sniper:
                if plan.side == "CE" and current_spot < float(sniper.upper):
                    return False
                if plan.side == "PE" and current_spot > float(sniper.lower):
                    return False

            # --- 3) OptionChain sanity check for LTP around strike/expiry ---
            try:
                chain_qs = OptionChain.objects.filter(
                    index=plan.instrument,
                    expiry_date=plan.expiry_date,
                    strike_price=plan.strike,
                )
            except Exception:
                chain_qs = OptionChain.objects.none()

            if chain_qs.exists():
                row = chain_qs.first()
                if plan.side == "CE":
                    ltp = float(row.call_ltp or 0)
                else:
                    ltp = float(row.put_ltp or 0)

                if ltp <= 0:
                    return False

            return True
            
        except Exception as e:
            logger.warning(f"Error checking entry conditions: {e}")
        
        return False
    
    def _get_current_option_price(self, instrument: str, strike: int, side: str) -> float:
        """Fetch current option price from market data"""
        try:
            from marketdata.views import fetch_nifty_option_chain
            
            _, option_data = fetch_nifty_option_chain()
            
            for row in option_data:
                if row.get("strikePrice") == strike:
                    opt = row.get(side, {})
                    return float(opt.get("lastPrice", 0))
        except Exception as e:
            logger.warning(f"Error fetching option price: {e}")
        
        return None
    
    def _auto_execute_plan(self, plan: TradePlan):
        """Simulate auto-execution of a plan"""
        current_price = self._get_current_option_price(
            plan.instrument, plan.strike, plan.side
        )
        
        if current_price is None:
            logger.warning(f"Cannot auto-execute plan {plan.id}: no price available")
            return
        
        # Create execution record
        execution = TradeExecution.objects.create(
            tradeplan=plan,
            actual_entry_time=timezone.now(),
            actual_entry_price=Decimal(str(current_price)),
            quantity=plan.suggested_lots
        )
        
        # Update plan status
        plan.status = "EXECUTED"
        plan.executed_at = timezone.now()
        plan.executed_price = Decimal(str(current_price))
        plan.save(update_fields=["status", "executed_at", "executed_price", "updated_at"])
        
        self.stdout.write(
            self.style.SUCCESS(
                f"Auto-executed plan {plan.id}: {plan.side}@{plan.strike} "
                f"at {current_price}"
            )
        )
    
    def _close_trade(self, plan: TradePlan, execution: TradeExecution, 
                     exit_price: float, exit_reason: str):
        """Close a trade with given exit price and reason"""
        
        execution.exit_time = timezone.now()
        execution.exit_price = Decimal(str(exit_price))
        
        entry_price = float(execution.actual_entry_price)
        pnl = (exit_price - entry_price) * execution.quantity * plan.lot_size
        pnl_pct = ((exit_price - entry_price) / entry_price) * 100
        
        execution.pnl = Decimal(str(round(pnl, 2)))
        execution.pnl_pct = Decimal(str(round(pnl_pct, 2)))
        
        if exit_reason == "SL_HIT":
            execution.sl_hit = True
            plan.result = "LOSS"
            plan.result_reason = "Stop loss triggered"
        elif "TARGET" in exit_reason:
            execution.target_hit = True
            execution.target_level = int(exit_reason.split("_")[1])
            plan.result = "WIN"
            plan.result_reason = f"Target {execution.target_level} hit"
        
        execution.save()
        
        plan.status = "CLOSED"
        plan.final_pnl = execution.pnl
        plan.final_pnl_pct = execution.pnl_pct
        plan.save(update_fields=[
            "status", "result", "result_reason", 
            "final_pnl", "final_pnl_pct", "updated_at"
        ])
        
        result_style = self.style.SUCCESS if plan.result == "WIN" else self.style.ERROR
        self.stdout.write(
            result_style(
                f"Trade closed: {plan.side}@{plan.strike} - "
                f"{plan.result} ({exit_reason}) P&L: {pnl_pct:.2f}%"
            )
        )
