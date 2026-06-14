"""
TradeAssist Research Backtesting Module
========================================
Standalone backtesting and analytics framework.

SAFETY GUARANTEE
----------------
This module is 100% read-only with respect to live trading:
  - Does NOT modify TradeSignal records
  - Does NOT modify BacktestTrade records
  - Does NOT trigger any live orders
  - Does NOT change signal weights
  - Does NOT affect Celery tasks
  - Feature-flagged: all new behaviour is disabled by default

Usage
-----
  from backtesting.engine import BacktestRunner
  runner = BacktestRunner("NIFTY", years=2)
  result = runner.run()

  from backtesting.reports import ReportGenerator
  rg = ReportGenerator()
  rg.generate_all()
"""

VERSION = "1.0.0"
