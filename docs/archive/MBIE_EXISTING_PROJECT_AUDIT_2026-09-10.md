# MBIE Existing Project Audit — TradeAssist Pro

**Audit Date:** 2026-09-10
**Auditor:** opencode (big-pickle)
**Scope:** Complete read-only audit of TradeAssist Pro against the MBIE (Market Behavior & Intelligence Engine) specification
**Files Modified:** 1 (this audit report only)
**Production Code Modified:** 0

---

## SECTION 1: Executive Summary

TradeAssist Pro is a **substantial Indian F&O option-buying signal platform** with far more reusable capability than a surface reading would suggest. The audit reveals that approximately **55-60% of the MBIE conceptual pipeline already exists** in some form — often in multiple overlapping implementations.

### Key Findings

1. **Strongest reusable components:** Market structure (swing detection, BOS, CHOCH), trap detection (5 types), CVD/GEX/orderflow, volume profile (3 engines), safety scoring (10-FIX guard), and the master signal engine (23 weighted sub-signals).

2. **Biggest structural gap:** Historical data is critically thin for MBIE's similarity and pattern-memory goals. Only 44 days of option chain BHAV data exist (May-Sep 2026, with gaps). TradeSignal records cover only 3 days. The 15-year daily OHLCV is the single strongest data asset.

3. **Biggest architectural gap:** No machine-readable "market state" object exists. MBIE needs a serializable state snapshot; today's data lives in scattered caches, dicts, and DB rows with no unified schema.

4. **Biggest quality gap:** Signal grades (A+/A/B/C/D) are pure threshold math on `(confidence, VIX, DTE)` — no sample size, no pattern decay, no regime compatibility, no expectancy. This is the single most important thing MBIE must improve.

5. **Biggest risk:** Data leakage is minimal in existing backtests (point-in-time safe), but backtest cost assumptions underestimate real costs by 30-50%, and there is no walk-forward validation of signal parameters.

6. **Duplicate detection:** The codebase has 3 volume profile engines, 3 max pain calculators, 2 pattern detectors, 2 backtest engines, and 2 PCR implementations. MBIE must consume existing implementations, not create new ones.

---

## SECTION 2: Existing Architecture

### Tech Stack
| Layer | Technology |
|---|---|
| Web server | Daphne 4.0 (ASGI) on port 8002 |
| Framework | Django 4.2.11 |
| Database | SQLite (dev) / PostgreSQL (prod) |
| Cache | Redis (port 6379, 3 DBs: Celery broker, result backend, Django cache) |
| Task queue | Celery 5.3.4 + django-celery-beat |
| WebSockets | Django Channels 4.0 |
| High-perf API | FastAPI 0.115 on port 8003 |
| Frontend | React 19 + Vite + TypeScript |
| Primary data | Upstox v2 API |
| Fallback data | Angel One SmartAPI / yfinance |
| AI | Claude Opus, Gemini 2.5, OpenAI, DeepSeek, RuleBased fallback |
| Dependencies | numpy, pandas, yfinance, holidays, python-telegram-bot, scikit-learn (installed but unused) |

### Module Inventory (372 Python files)
| Module | Files | Lines (approx) | Purpose |
|---|---|---|---|
| `marketdata/` | ~72 | ~40,000+ | Core engines, views (16,905 lines), models, indicators |
| `accounts/` | 28 | ~8,000+ | Auth, signal generation, subscriptions, tasks |
| `autotrade/` | ~40 | ~12,000+ | Order execution, risk, trailing SL, futures |
| `traps/` | 16 | ~4,500+ | CVD, GEX, order blocks, footprint, smart money |
| `optionchain/` | 14 | ~3,000+ | Option chain display, Upstox API, data cache |
| `option_reversal/` | 16 | ~4,000+ | PRI reversal signals, reliability engine |
| `backtesting/` | ~10 | ~3,000+ | Strategy backtester, walk-forward, metrics |
| `strategy/` | ~15 | ~5,000+ | 46+ strategy plugins, deployment engine |
| `sniper/` | 8 | ~600+ | Sniper entry levels |
| `fastapi_app/` | 10 | ~1,200+ | High-performance API endpoints |
| `frontend/` | ~30 | React/TS | UI components |

### Celery Task Schedule (30+ periodic tasks)
- Signal generation: every 5 min (9:20-15:25)
- Secondary signals: every 5 min (9:30-15:15)
- Trap detection: every 2 min
- Orderflow capture: every 1 min
- VWAP/VP refresh: every 2 min
- Trade readiness: every 2 min
- Position monitoring: every 1 min
- Big move watchdog: every 1 min
- Pipeline watchdog: every 10 min
- BHAV download: 4:30 PM weekdays
- FII/DII refresh: 4:15 PM weekdays
- Weekly backtests: Sunday 6 AM

### Redis Cache Architecture (40+ keys)
| Category | Keys | Typical TTL |
|---|---|---|
| Option chain | `optchain:{INDEX}` | 15s |
| Signal engine results | `ds_mse:{index}` | 90s |
| Scalp signals | `ds_scalp:{index}:{h}:{m}` | 60s |
| Trap signals | `ds_trap_signal_only:{index}` | 30s |
| PDVP | `pdvp:{index}` | 300s |
| Harmonics | `ds_harmonics_sig:{index}:{date}` | 3600s |
| Orchestrator state | `orchestrator:*` | 180-3600s |
| Historical context | `hist_ctx:{index}` | 14400s |
| Upstox auth | `upstox_access_token` | until midnight |

### Database Models (50+ models)
Key models for MBIE: `MarketRecord`, `TradeSignal`, `BacktestRun`, `BacktestTrade`, `HistoricalOptionSnapshot`, `RegimeRecord`, `PredictionSnapshot`, `FiiDiiRecord`, `OISnapshot`, `OrderFlowBar`, `TrapSignal`, `SmartMoneyLevel`, `SniperLevel`, `SniperTrade`, `OptionBuyerSafetyScore`, `ATRIndicator`, `VIXIndicator`, `DailyMarketPattern`, `AutoTrade`, `AutoTradeProfile`.

---

## SECTION 3: Complete MBIE Capability Matrix

| # | Capability | Status | Existing Location | Reusable? | Gap | Recommendation |
|---|---|---|---|---|---|---|
| **RAW DATA** |
| 1 | Daily OHLCV (15 years) | EXISTS | `marketdata.MarketRecord` (3,683 daily rows, 2011-2026) | YES | None for underlying | Use directly |
| 2 | Intraday OHLCV (5m/15m/1h) | EXISTS | `marketdata.MarketRecord` (12,825 5m + 15,130 1h + 17,480 2m + 2,052 30m rows) | YES | Coverage may have gaps | Validate completeness |
| 3 | Option chain snapshots (BHAV) | WEAK | `marketdata.HistoricalOptionSnapshot` (44 unique dates, NIFTY/BANKNIFTY only, SENSEX empty) | PARTIAL | Only 44 days, no SENSEX, gaps Jul-Aug | Must backfill or accept Tier 2 |
| 4 | Live option chain | EXISTS | `optionchain.data_cache` (15s refresh, Upstox→Angel→synthetic BS fallback) | YES | Single expiry only | Extend for multi-expiry |
| 5 | VIX history | WEAK | `marketdata.models_indicators.VIXIndicator` (only 3 rows) | NO | Nearly empty | Use yfinance fallback |
| 6 | ATR history | WEAK | `marketdata.models_indicators.ATRIndicator` (only 5 rows) | NO | Nearly empty | Compute from OHLCV |
| 7 | FII/DII flow | EXISTS | `marketdata.models.FiiDiiRecord` (79 rows, May-Sep 2026) | YES | 4 months only | Acceptable start |
| 8 | NSE participant OI | EXISTS | `marketdata.models.InstitutionalOISnapshot` via `institutional_data_engine.py` | YES | Daily download | Use directly |
| 9 | Regime records | WEAK | `marketdata.models.RegimeRecord` (640K rows but ALL dated 2026-05-27) | NO | Date field bug | Fix before use |
| 10 | Trade signals with outcomes | WEAK | `accounts.models.TradeSignal` (59 rows, 3 days, 8 WIN, 6 LOSS, 40 EXPIRED) | PARTIAL | Tiny sample | Must accumulate |
| 11 | Backtest results | WEAK | `marketdata.models.BacktestRun` + `BacktestTrade` (6 runs, 420 trades, yfinance+BS only) | PARTIAL | BHAV unpopulated | Accept Tier 2 results |
| 12 | Orderflow bars (CVD) | EXISTS | `traps.models.OrderFlowBar` (101K rows, 2-3 days) | YES | 3-day retention | Extend retention for MBIE |
| 13 | OI flow snapshots | EXISTS | `traps.models.OISnapshot` (71K rows, 2-3 days) | YES | 3-day retention | Extend retention for MBIE |
| 14 | Option reversal signals | MISSING | `option_reversal.models.OptionReversal` (0 rows) | NO | Empty | Feature never produced data |
| 15 | Daily market patterns | MISSING | `marketdata.models_daily_patterns.DailyMarketPattern` (0 rows) | NO | Empty | Feature never produced data |
| 16 | Market news | EXISTS | `marketdata.models.MarketNews` | YES | Unknown coverage | Use directly |
| **FEATURES** |
| 17 | Returns (1d, intraday) | EXISTS | `marketdata.indicators.py` (100+ indicators) | YES | None | Use directly |
| 18 | Candle body/wick/range | EXISTS | `traps.detector._candle_metrics()` + `marketdata.indicators.py` | YES | None | Use directly |
| 19 | ATR | EXISTS | `marketdata.indicators.atr()` + `marketdata.models_indicators.ATRIndicator` | YES | DB history empty | Compute from OHLCV |
| 20 | Volatility (realized) | EXISTS | `marketdata.indicators.py` (various) | YES | None | Use directly |
| 21 | Relative volume | PARTIAL | `traps.cvd_engine` (orderflow bars), `marketdata.indicators.py` (OBV) | PARTIAL | No dedicated relative volume metric | Add simple ratio |
| 22 | VWAP | EXISTS | `traps.intraday_data.compute_vwap()` + `traps.signal_composer` | YES | Intraday only, Redis-cached | Use directly |
| 23 | Volume profile (POC/VAH/VAL/HVN/LVN) | EXISTS | 3 engines: `services/volume_profile_engine.py` (real-time VPIE), `pdvp_signal_engine.py` (prev-day), `frvp_engine.py` (fixed-range) | YES | Overlapping implementations | Consume VPIE as canonical |
| 24 | Market structure (HH/HL/LH/LL) | EXISTS | `services/swing_detector.py` + `services/market_structure_engine.py` | YES | None | Use directly |
| 25 | BOS/CHOCH | EXISTS | `services/swing_detector.detect_bos()`, `detect_choch()` | YES | None | Use directly |
| 26 | Support/Resistance | EXISTS | `traps.smart_money.find_sr_levels()` + `marketdata.historical_context` + `marketdata.services.swing_detector` | YES | Multiple implementations | Use swing_detector |
| 27 | EMA/SMA/RSI/MACD/BB | EXISTS | `marketdata.indicators.py` (100+ indicators) | YES | None | Use directly |
| 28 | Supertrend/PSAR/Ichimoku | EXISTS | `marketdata.indicators.py` | YES | None | Use directly |
| **EVENTS** |
| 29 | Gap up/down | EXISTS | `traps.big_move_scanner.gap_continuation` (lines 291-362) | YES | Only detection, not historical | Extend |
| 30 | Bull/bear trap | EXISTS | `traps.detector.py` (BUYER_TRAP, SELLER_TRAP) + `services/swing_detector.py` | YES | Two implementations | Use detector.py |
| 31 | Liquidity sweep | EXISTS | `traps.detector.py` (LIQUIDITY_SWEEP_HIGH/LOW) + `services/swing_detector.detect_liquidity_sweep()` | YES | Two implementations | Use detector.py |
| 32 | False breakout/breakdown | EXISTS | `traps.detector.py` (FAKE_BREAKOUT, FAKE_BREAKDOWN) | YES | None | Use directly |
| 33 | Breakout/breakdown | EXISTS | `services/swing_detector.detect_bos()` + `services/price_action_engine.py` | YES | None | Use directly |
| 34 | Pullback/reversal | PARTIAL | `services/swing_detector` (CHOCH = change of character) | PARTIAL | No dedicated pullback detector | Add simple pullback |
| 35 | VWAP reclaim/rejection | EXISTS | `services/price_action_engine.py` (POC rejection/acceptance) + `services/swing_detector` | PARTIAL | No dedicated VWAP reclaim | Minor addition |
| 36 | Momentum failure/exhaustion | PARTIAL | `traps.big_move_scanner.COMPRESSION` (tangentially related) | PARTIAL | No dedicated momentum exhaustion | Add detector |
| 37 | Opening trap | MISSING | Not detected anywhere | NO | Gap | Add if needed |
| 38 | Compression/breakout setup | EXISTS | `traps.big_move_scanner.scan()` (6 setup types) | YES | Not persisted to DB | Persist for history |
| **MARKET STORY** |
| 39 | Session context | EXISTS | `marketdata.execution_engine.session_phase()` (5 phases) | YES | None | Use directly |
| 40 | Market regime | PARTIAL | `marketdata.regime_learning.py` + `RegimeRecord` model | PARTIAL | RegimeRecord has date bug (640K rows, single date) | Fix, then use |
| 41 | Market structure (narrative) | EXISTS | `services/market_structure_engine._build_narrative()` | YES | None | Use directly |
| 42 | Liquidity map | EXISTS | `traps.smart_money.find_liquidity_levels()` + SmartMoneyLevel model | YES | Daily refresh only | Use directly |
| 43 | Volume context | EXISTS | `traps.cvd_engine.get_cvd()`, `get_block_trades()`, `detect_absorption()` | YES | None | Use directly |
| 44 | Trap signals | EXISTS | `traps.detector.save_signals()` → TrapSignal model | YES | Only 14 types defined, 6 produced | Extend |
| 45 | Behavioral inferences | PARTIAL | `traps.signal_composer` (5-condition scoring), `services/institutional_scoring.py` | PARTIAL | Limited to FII/Client positioning | Accept as-is |
| 46 | Failed moves | MISSING | Not explicitly reconstructed | NO | Gap | Add |
| 47 | Expectation vs reality | PARTIAL | `option_reversal.track_signal_outcomes` + `accounts.resolve_signal_outcomes` | PARTIAL | Only EOD resolution | Add intraday tracking |
| 48 | Historical statistics | PARTIAL | `marketdata.regime_learning.get_regime_accuracy()` + `views._compute_signal_learning()` | PARTIAL | Display-only, not integrated into grades | Wire into grades |
| 49 | Response playbook | WEAK | `views._build_professional_playbook()` (display-only, 4 static scenarios) | PARTIAL | Not per-signal, not conditional | Build as MBIE module |
| **REGIME** |
| 50 | Trending/range detection | EXISTS | `services/market_structure_engine` (BOS/CHOCH/range) + `master_signal_engine.compute_range_zones()` | YES | None | Use directly |
| 51 | High/low volatility | EXISTS | `marketdata.regime_learning._classify_regime()` (uses VIX + PCR + change%) | YES | RegimeRecord data bug | Fix, then use |
| 52 | Regime persistence | PARTIAL | `RegimeRecord` model exists, `log_regime()` function exists | PARTIAL | Date field broken | Fix data first |
| 53 | Regime-conditioned outcomes | PARTIAL | `regime_learning.confidence_adjustment()` + `RegimeAccuracy` model | PARTIAL | RegimeAccuracy may be empty | Verify population |
| **LIQUIDITY** |
| 54 | Previous day H/L/close | EXISTS | `services/swing_detector`, `services/market_structure_engine`, `services/institutional_data_engine` | YES | None | Use directly |
| 55 | Opening range | EXISTS | `services/swing_detector.compute_opening_range()` + `services/market_structure_engine` | YES | None | Use directly |
| 56 | Swing H/L | EXISTS | `services/swing_detector.detect_swings()` | YES | None | Use directly |
| 57 | Round-number levels | MISSING | Not implemented | NO | Minor gap | Add if needed |
| 58 | VWAP | EXISTS | `traps.intraday_data.compute_vwap()` | YES | None | Use directly |
| 59 | POC/VAH/VAL | EXISTS | 3 volume profile engines (see #23) | YES | Duplicated | Consume VPIE |
| 60 | HVN/LVN | EXISTS | `services/price_action_engine.detect_hvn_bounce()`, `detect_lvn_acceleration()` | YES | None | Use directly |
| 61 | HTF levels | PARTIAL | `marketdata.historical_context` (52wk H/L, EMA200) | PARTIAL | Limited to daily | Accept |
| 62 | Price interaction with levels | PARTIAL | `traps.smart_money.SmartMoneyLevel` tracks levels but not price interaction | PARTIAL | No interaction history | Add logging |
| **VWAP/PROFILE** |
| 63 | VWAP above/below | EXISTS | `traps.signal_composer` conditions 1 & 5 | YES | None | Use directly |
| 64 | VWAP distance | PARTIAL | Computed in signal_composer but not as standalone metric | PARTIAL | Implicit only | Expose explicitly |
| 65 | Volume profile histogram | EXISTS | `traps.intraday_data.compute_volume_profile()` + `services/volume_profile_engine` + `frvp_engine` | YES | Triplicated | Use VPIE |
| **TRAP ENGINE** |
| 66 | Bull trap | EXISTS | `traps.detector.py` BUYER_TRAP (lines 173-246) | YES | None | Use directly |
| 67 | Bear trap | EXISTS | `traps.detector.py` SELLER_TRAP (lines 248-318) | YES | None | Use directly |
| 68 | Stop sweep | EXISTS | `traps.detector.py` LIQUIDITY_SWEEP_LOW (lines 391-460) | YES | None | Use directly |
| 69 | Liquidity sweep | EXISTS | Both HIGH and LOW variants | YES | None | Use directly |
| 70 | False breakout | EXISTS | `traps.detector.py` FAKE_BREAKOUT (lines 320-355) | YES | None | Use directly |
| 71 | False breakdown | EXISTS | `traps.detector.py` FAKE_BREAKDOWN (lines 357-389) | YES | None | Use directly |
| 72 | Opening trap | MISSING | Not detected | NO | Gap | Add if needed |
| 73 | Late chase risk | PARTIAL | `signal_orchestrator._revalidate_entry()` (premium velocity >18%) | PARTIAL | Runtime only, not persisted | Persist |
| 74 | Momentum exhaustion | MISSING | No dedicated detector | NO | Gap | Add |
| 75 | CVD (Cumulative Volume Delta) | EXISTS | `traps.cvd_engine.get_cvd()` (651 lines) | YES | None | Use directly |
| 76 | GEX (Gamma Exposure) | EXISTS | `traps.cvd_engine.get_gex()` | YES | Uses fixed 5 DTE approximation | Improve DTE accuracy |
| 77 | Order blocks | EXISTS | `traps.smart_money.find_order_blocks()` + `services/advanced_smc.py` | YES | Two implementations | Use smart_money.py for daily, advanced_smc for intraday |
| 78 | Fair Value Gaps | EXISTS | `traps.smart_money.find_fvg()` + `services/advanced_smc._detect_fvg()` | YES | Two implementations | Use smart_money.py for daily |
| 79 | Footprint analysis | EXISTS | `traps.footprint.get_footprint()` (175 lines) | YES | Approximated from orderflow | Use directly |
| 80 | Block trades | EXISTS | `traps.cvd_engine.get_block_trades()` | YES | None | Use directly |
| 81 | Absorption detection | EXISTS | `traps.cvd_engine.detect_absorption()` | YES | None | Use directly |
| 82 | Premium flow | EXISTS | `traps.cvd_engine.get_premium_flow()` | YES | None | Use directly |
| **BEHAVIORAL PROXIES** |
| 83 | FOMO environment | PARTIAL | `signal_orchestrator` (premium velocity >18% = chase risk) | PARTIAL | Not labeled as FOMO | Accept as proxy |
| 84 | Panic environment | PARTIAL | `regime_learning._classify_regime()` (VIX-based PANIC regime) | PARTIAL | Label only | Accept |
| 85 | Late chase | PARTIAL | `signal_orchestrator._revalidate_entry()` | PARTIAL | Runtime only | Persist |
| 86 | Overtrading risk | MISSING | Not measured | NO | Gap | Not critical for MBIE |
| 87 | Revenge trading risk | MISSING | Not measured | NO | Gap | Not critical for MBIE |
| **PATTERNS** |
| 88 | Candlestick patterns (10) | EXISTS | `marketdata.pattern_detector.py` (Doji, Hammer, Shooting Star, Engulfing, Morning/Evening Star, 3WS/3BC, Harami) | YES | None | Use directly |
| 89 | Multi-TF candlestick patterns | EXISTS | `marketdata.candle_patterns.py` (14 patterns, 5m/15m/daily) | YES | Separate from #88 | Use for intraday |
| 90 | Harmonic patterns | EXISTS | `marketdata.harmonics_engine.py` (Gartley, Bat, Butterfly, Crab with Fibonacci ratios) | YES | None | Use directly |
| 91 | Wyckoff phases | EXISTS | `services/wyckoff_engine.py` (Phase A-E, PS/SC/AR/ST/Spring/SOS/LPS events) | YES | None | Use directly |
| 92 | Price action signals | EXISTS | `services/price_action_engine.py` (POC rejection/acceptance, VAH breakout, VAL breakdown, HVN/LVN) | YES | None | Use directly |
| 93 | OI-based patterns | EXISTS | `optionchain.views.classify_oi_patterns()` (4-quadrant: Long Build-up, Short Build-up, Short Covering, Long Unwinding) | YES | None | Use directly |
| 94 | SMC patterns | EXISTS | `services/advanced_smc.py` (Breaker Blocks, Mitigation Blocks, FVG/IFVG, Supply/Demand, Premium/Discount) | YES | None | Use directly |
| **HISTORICAL SIMILARITY** |
| 95 | Event sequence similarity | MISSING | No sequence matching (DTW, nearest-neighbor) | NO | Major gap | Core MBIE module |
| 96 | Price structure similarity | MISSING | No feature-vector similarity search | NO | Major gap | Core MBIE module |
| 97 | Volume/volatility similarity | MISSING | Not implemented | NO | Gap | Core MBIE module |
| 98 | PRI (Prediction Reliability Index) | EXISTS | `option_reversal.reliability_engine` + `live_reliability_engine` | PARTIAL | Only 3 dimensions: index+direction+confidence range; OptionReversal has 0 rows | Needs real data |
| 99 | Regime-conditioned similarity | MISSING | Not implemented | NO | Gap | Depends on regime fix |
| **HISTORICAL OUTCOMES** |
| 100 | Win/loss rate | EXISTS | `accounts.resolve_signal_outcomes` + `BacktestRun.accuracy_pct` | YES | Only 3 days of signals | Accumulate |
| 101 | Average return | EXISTS | `BacktestRun.avg_rr` + `BacktestTrade.pnl_pct` | YES | From 420 backtest trades | Accept Tier 2 |
| 102 | Expectancy | EXISTS | `backtesting.metrics.expectancy()` | YES | In strategy backtester, not signal backtest | Wire into signal backtest |
| 103 | Profit factor | EXISTS | `backtesting.metrics.profit_factor()` | YES | Same gap as #102 | Wire in |
| 104 | Max drawdown | EXISTS | `backtesting.metrics.max_drawdown()` | YES | Same gap | Wire in |
| 105 | Sharpe ratio | EXISTS | `backtesting.metrics.sharpe()` | YES | Same gap | Wire in |
| 106 | MFE/MAE | PARTIAL | `marketdata.execution_engine.update_live_trade_metrics()` (runtime only) | PARTIAL | Not in backtest | Add to backtest |
| 107 | Target/stop probability | MISSING | Not computed | NO | Gap | Add |
| 108 | Time to target/stop | MISSING | Not computed | NO | Gap | Add |
| **MULTI-HORIZON** |
| 109 | Next 5m/15m/30m/60m outcomes | MISSING | Not tracked | NO | Major gap | Core MBIE need |
| 110 | EOD outcomes | EXISTS | `accounts.resolve_signal_outcomes` (WIN_T1/WIN_T2/LOSS/EXPIRED) | YES | Only EOD resolution | Use as base |
| 111 | Path-aware labeling | MISSING | No triple-barrier or path-based labeling | NO | Major gap | Core MBIE need |
| **EXPECTANCY** |
| 112 | R-multiple | MISSING | Only pnl_pct, no risk-normalized returns | NO | Gap | Add |
| 113 | Risk-adjusted return | EXISTS | `backtesting.metrics.sharpe()` in strategy backtester | YES | Not in signal path | Wire in |
| **COST/SLIPPAGE** |
| 114 | Transaction costs in backtest | PARTIAL | `backtest_engine.py` (2.55%: 2% spread + 0.5% slippage + 0.05% STT) | PARTIAL | Underestimates real costs by 30-50% | Calibrate |
| 115 | Cost model completeness | WEAK | No brokerage flat fee, no STT on sell, no stamp duty, no SEBI fee | WEAK | Significant underestimation | Add |
| 116 | Slippage model | PARTIAL | Fixed 0.5% assumption | PARTIAL | Not volume/time-adjusted | Improve |
| **CONFIDENCE** |
| 117 | Sample-size awareness | MISSING | Not integrated into signal grades | NO | Critical gap | Add to grades |
| 118 | Historical stability | MISSING | Not measured per pattern | NO | Gap | Add |
| 119 | Recent performance weighting | PARTIAL | `views._compute_signal_learning()` (60-day win rate) | PARTIAL | Display-only, not in grade | Wire into grade |
| **PATTERN DECAY** |
| 120 | Performance by period | MISSING | Not computed | NO | Gap | Add |
| 121 | Stable/improving/weakening/decayed | MISSING | Not classified | NO | Gap | Add |
| **REGIME COMPATIBILITY** |
| 122 | Pattern performance by regime | PARTIAL | `RegimeAccuracy` model + `regime_learning.confidence_adjustment()` | PARTIAL | Depends on RegimeRecord fix | Fix then use |
| **LIVE STATE** |
| 123 | Point-in-time reconstruction | PARTIAL | `signal_guard.py` checks data freshness (FRESH<90s/STALE<300s/MISSING) | PARTIAL | Only freshness, not completeness | Extend |
| 124 | Future-data contamination | LOW RISK | Backtest uses point-in-time data; indicators use proper lookback | LOW | VIX-derived PCR proxy in Tier 2 | Document |
| **FUTURE PROBABILITY** |
| 125 | Direction probability | MISSING | No probabilistic forecast | NO | Gap | Core MBIE |
| **EVIDENCE SCORE** |
| 126 | Multi-factor evidence | PARTIAL | `master_signal_engine.compute_master_signal()` (23 signals, weighted) | PARTIAL | Weights are static, not evidence-weighted | Extend |
| 127 | Similarity contribution | MISSING | Not part of evidence | NO | Gap | Add |
| 128 | Sample size contribution | MISSING | Not part of evidence | NO | Gap | Add |
| **TRADE QUALITY** |
| 129 | Quality classification | PARTIAL | `_quality_grade()` (A+/A/B/C/D from conf+VIX+DTE) | PARTIAL | No sample/decay/regime/expectancy | Extend |
| 130 | Grade persistence | MISSING | `quality_grade` not a TradeSignal field | NO | Gap | Add field |
| **RESPONSE PLAYBOOK** |
| 131 | First action / entry condition | PARTIAL | `trigger` and `avoid` strings in signal output | PARTIAL | Human-readable, not machine gates | Extend |
| 132 | Invalidation level | PARTIAL | `trade_readiness_scoring.compute_invalidation_level()` | PARTIAL | Not on TradeSignal model | Add field |
| 133 | Avoid/wait conditions | PARTIAL | `no_trade_reason` in master_signal_engine | PARTIAL | Never persisted | Persist |
| **NO-TRADE** |
| 134 | No-trade as first-class | EXISTS | `master_signal_engine.py:2925-2945` + `signal_guard.py` (10 FIXes) | YES | Guard not wired to Celery/autotrade path | Wire in |
| 135 | No-trade reasons persisted | MISSING | `no_trade_reason` is runtime-only, no DB field | NO | Gap | Add field |
| 136 | Insufficient sample size block | MISSING | Not a no-trade reason | NO | Gap | Add |
| 137 | Negative expectancy block | MISSING | Not a no-trade reason | NO | Gap | Add |
| **META-LABELING** |
| 138 | Signal + context → take/wait/reject | PARTIAL | `signal_guard.py` applies 10 FIXes to filter signals | PARTIAL | Not ML-based meta-labeling; rule-based only | Accept as base |
| **AI/LLM** |
| 139 | AI provider abstraction | EXISTS | `services/ai_provider.py` (Claude/Gemini/OpenAI/DeepSeek/RuleBased) | YES | None | Use directly |
| 140 | AI for market narrative | EXISTS | `services/market_analyst_prompts.py` + `_build_market_context()` | YES | Display-only, not decision-making | Accept |
| 141 | AI influences decisions | MISSING | AI output is display-only (`ai_coach`, `_ai_coach`) | NO | By design | Keep display-only |
| 142 | Structured AI output | EXISTS | `market_analyst_prompts.parse_llm_response()` (JSON parsing with fallbacks) | YES | None | Use directly |
| 143 | ML signal enhancer | EXISTS | `services/ml_signal_enhancer.py` (lookup-table scoring, 7 features) | YES | No overfitting protection | Add safeguards |
| **DATA LEAKAGE** |
| 144 | Future candle leakage | NOT FOUND | Indicators use proper lookback (`rolling`, `shift`) | SAFE | None | None |
| 145 | Future-derived features | NOT FOUND | All features use past/current data | SAFE | None | None |
| 146 | Rolling-window leakage | NOT FOUND | Proper lookback windows | SAFE | None | None |
| 147 | VIX-PCR proxy leakage | POSSIBLE | `backtest_engine.py:620` derives PCR from VIX (approximation, not leakage but quality reduction) | MINOR | Reduces signal quality | Use real OI when available |
| 148 | Train/test contamination | POSSIBLE | `ml_signal_enhancer.learn_from_signals()` uses last 90 days with no embargo | MINOR | Temporal proximity risk | Add embargo |
| 149 | Signal timestamp vs outcome | NOT FOUND | `resolve_signal_outcomes` uses 3:35 PM cutoff correctly | SAFE | None | None |
| **WALK-FORWARD** |
| 150 | Walk-forward validation | EXISTS | `backtesting/walk_forward.py` (90-day train, 30-day test, 30-day step) | YES | Tests outcome persistence, not parameter optimization | Accept |
| 151 | Untouched final test | MISSING | No held-out test set | NO | Gap | Add |
| **PURGING/EMBARGO** |
| 152 | Purging | MISSING | No purging between IS/OOS windows | NO | Gap | Add if needed |
| 153 | Embargo | MISSING | No embargo period | NO | Gap | Add if needed |
| **OVERFITTING** |
| 154 | Probability of overfitting | MISSING | No PBO, no deflated Sharpe | NO | Gap | Not critical initially |
| 155 | Multiple testing correction | MISSING | Not implemented | NO | Gap | Add if needed |
| **ROBUSTNESS** |
| 156 | Monte Carlo | MISSING | Not implemented | NO | Gap | Add in P3 |
| 157 | Bootstrap confidence | MISSING | Not implemented | NO | Gap | Add in P3 |
| 158 | Parameter perturbation | MISSING | Not implemented | NO | Gap | Add in P3 |
| 159 | Regime-subset evaluation | PARTIAL | `walk_forward.py` reports per-period results | PARTIAL | Not by regime | Extend |
| **PAPER/SHADOW** |
| 160 | Paper trading | EXISTS | `autotrade.AutoTradeProfile.paper_mode` + `autotrade.tasks.paper_trade_signal` | YES | Full paper trade recording | Use directly |
| 161 | Shadow inference | MISSING | No predicted-vs-actual tracking during paper trades | NO | Gap | Add |
| 162 | Live vs historical comparison | PARTIAL | `views._compute_signal_learning()` (60-day stats) | PARTIAL | Display-only | Extend |
| **MONITORING** |
| 163 | Model performance tracking | PARTIAL | `RegimeAccuracy` + `SignalFailureDiagnosis` | PARTIAL | RegimeAccuracy data broken | Fix |
| 164 | Pattern frequency | MISSING | Not tracked | NO | Gap | Add |
| 165 | Prediction calibration | MISSING | Not measured | NO | Gap | Add |
| **AUDITABILITY** |
| 166 | Raw→feature→event→scenario trace | PARTIAL | `signal_guard.py` FIX 8 (TSV audit log) + `TradeSignal` fields | PARTIAL | Guard not on autotrade path; no full chain | Extend |
| 167 | Explain recommendation | PARTIAL | `master_signal_engine._ai_coach()` + `why_bullets` | PARTIAL | Not structured for machine consumption | Extend |

---

## SECTION 4: Existing Components That Should Be Reused

### Tier 1: Directly Reusable (no modification needed)

| Component | Location | What MBIE Gets |
|---|---|---|
| 100+ technical indicators | `marketdata/indicators.py` | SMA, EMA, RSI, MACD, BB, Supertrend, PSAR, Ichimoku, ATR, etc. |
| Swing detector (HH/HL/LH/LL, BOS, CHOCH) | `services/swing_detector.py` (659 lines) | Full market structure detection |
| Market structure engine | `services/market_structure_engine.py` (572 lines) | MSS, IBS, TRS scores + narrative |
| Trap detector (5 types) | `traps/detector.py` (520 lines) | Bull/bear trap, fake breakout/breakdown, liquidity sweep |
| CVD + GEX + absorption + blocks | `traps/cvd_engine.py` (651 lines) | Complete orderflow analytics |
| Footprint analysis | `traps/footprint.py` (175 lines) | Volume imbalance detection |
| Smart money levels (OB, FVG, liquidity) | `traps/smart_money.py` (364 lines) | Daily SMC levels |
| OI flow analyzer | `traps/oi_flow.py` (322 lines) | Institutional OI tracking |
| VWAP + Volume Profile | `traps/intraday_data.py` (199 lines) | Intraday levels |
| Option Buyer Cockpit (5-condition) | `traps/signal_composer.py` (376 lines) | Composite intraday signal |
| Big move scanner (6 setups) | `traps/big_move_scanner.py` (427 lines) | Compression, PCR extreme, gap, VIX |
| Safety score (10-FIX guard) | `marketdata/signal_guard.py` (641 lines) | Signal reliability gating |
| Trade readiness (7 pillars) | `services/trade_readiness_scoring.py` (602 lines) | VIX/PCR/OI/MSE/VPIE/IDE/Momentum |
| Institutional scoring | `services/institutional_scoring.py` (477 lines) | FII futures, OI buildup, client positioning |
| Advanced SMC (breaker, mitigation, FVG, supply/demand) | `services/advanced_smc.py` (575 lines) | Intraday SMC zones |
| Wyckoff engine | `services/wyckoff_engine.py` (490 lines) | Phase A-E detection |
| Harmonic patterns | `marketdata/harmonics_engine.py` (257 lines) | Gartley, Bat, Butterfly, Crab |
| Candlestick patterns (10) | `marketdata/pattern_detector.py` (328 lines) | Doji through Harami |
| Multi-TF candlestick patterns | `marketdata/candle_patterns.py` (334 lines) | 5m/15m/daily patterns |
| Price action engine | `services/price_action_engine.py` (171 lines) | POC rejection, VAH breakout, HVN/LVN |
| Master signal engine | `marketdata/master_signal_engine.py` (3,689 lines) | 23-signal composite, grades, trade decision |
| Scalp engine | `marketdata/scalp_engine.py` (808 lines) | 15-min hold scalps |
| PDVP signal engine | `marketdata/pdvp_signal_engine.py` (500 lines) | Previous day volume profile signals |
| Night engine | `marketdata/night_engine.py` (1,257 lines) | Overnight holding plan |
| Backtest engine | `marketdata/backtest_engine.py` (822 lines) | BHAV Tier 1 + yfinance Tier 2 |
| Strategy backtester + metrics | `backtesting/engine.py` + `metrics.py` | Walk-forward, profit factor, expectancy, Sharpe |
| Walk-forward validation | `backtesting/walk_forward.py` | IS/OOS rolling windows |
| Signal orchestrator | `marketdata/signal_orchestrator.py` (955 lines) | Live spike/drift/invalidation detection |
| Execution engine | `marketdata/execution_engine.py` (477 lines) | Session phases, entry states, MFE/MAE |
| Alert engine | `marketdata/alert_engine.py` (828 lines) | Pattern matching, failure diagnosis |
| AI provider abstraction | `services/ai_provider.py` (350 lines) | Claude/Gemini/OpenAI/DeepSeek |
| Market analyst prompts | `services/market_analyst_prompts.py` (505 lines) | Structured LLM output |
| ML signal enhancer | `services/ml_signal_enhancer.py` (384 lines) | Lookup-table scoring |
| Historical context | `marketdata/historical_context.py` (~300 lines) | 1yr EMA/52wk/VIX%ile/FII/swings |
| Regime learning | `marketdata/regime_learning.py` (~200 lines) | Regime classification + accuracy |
| PRI reliability engine | `option_reversal/reliability_engine.py` | Historical similarity (basic) |
| Live PRI | `option_reversal/live_reliability_engine.py` | Adaptive confidence |
| Paper trading | `autotrade/tasks.py` (paper_trade_signal) | Full paper trade recording |
| Auto-trade risk controls | `autotrade/services/risk_engine.py` (269 lines) | VaR, stress scenarios, Greeks aggregation |
| Portfolio optimizer | `autotrade/services/portfolio_optimizer.py` (263 lines) | Kelly Criterion sizing |
| Secondary signal gates | `marketdata/secondary_signal_tasks.py` (462 lines) | Tape alignment, circuit breaker, dedup |
| FastAPI high-perf endpoints | `fastapi_app/` (10 files) | Sub-15ms cached reads |

### Tier 2: Reusable with Modification

| Component | Location | What Needs Changing |
|---|---|---|
| Signal grades | `master_signal_engine._quality_grade()` | Add sample size, regime, decay inputs |
| Backtest cost model | `backtest_engine.py:689-694` | Add brokerage, STT sell, stamp duty, SEBI fee |
| Regime learning | `marketdata/regime_learning.py` | Fix RegimeRecord date bug (640K rows, single date) |
| ML signal enhancer | `services/ml_signal_enhancer.py` | Add embargo period, minimum sample threshold |
| TradeSignal model | `accounts/models.py` | Add `quality_grade`, `invalidation_level`, `no_trade_reason` fields |

---

## SECTION 5: Duplicate / Overlapping Components

| # | Component | Implementation A | Implementation B | Gap | Reuse Strategy |
|---|---|---|---|---|---|
| 1 | **Volume Profile** | `traps/intraday_data.py` (real-time, 2-min cache) | `services/volume_profile_engine.py` (VPIE, tick-based) + `frvp_engine.py` (fixed-range, yfinance) | Three engines, different data sources | **Consume VPIE as canonical.** Use intraday_data for OBIE integration. Retire frvp_engine for MBIE. |
| 2 | **Max Pain** | `marketdata/max_pain.py` (canonical `compute_max_pain()`) | `optionchain/upstox.py::_compute_max_pain()` (dead copy) + `optionchain/services.py` (inline sweep) | Three copies, same algorithm | **Use canonical `marketdata/max_pain.py`.** Remove dead copies. |
| 3 | **PCR Calculation** | `optionchain/upstox.py` (real: PE_OI/CE_OI) | `optionchain/services.py` (synthetic) + `option_reversal/calculators.py` | Three implementations, slightly different rounding | **Create canonical `compute_pcr()` helper.** All callers delegate. |
| 4 | **Pattern Detection** | `marketdata/pattern_detector.py` (10 patterns, daily) | `marketdata/candle_patterns.py` (14 patterns, multi-TF) | Different timeframes, different patterns | **Use pattern_detector for daily, candle_patterns for intraday.** Not truly duplicated. |
| 5 | **Order Block Detection** | `traps/smart_money.find_order_blocks()` (daily) | `services/advanced_smc._detect_order_blocks()` (intraday) | Different timeframes | **Use smart_money for daily, advanced_smc for intraday.** Not truly duplicated. |
| 6 | **FVG Detection** | `traps/smart_money.find_fvg()` (daily) | `services/advanced_smc._detect_fvg()` (intraday) | Different timeframes | Same as #5. |
| 7 | **Backtest Engines** | `marketdata/backtest_engine.py` (index signal backtest) | `backtesting/engine.py` (strategy algorithm backtest) | Different scope: one tests index signals, the other tests strategy plugins | **Use backtest_engine for MBIE signal validation.** Use backtesting/engine for strategy comparison. |
| 8 | **Bull/Bear Trap Detection** | `traps/detector.py` (candle-based) | `services/swing_detector.py` (swing-based) | Different algorithms, different timeframes | **Use detector.py for daily, swing_detector for intraday.** |
| 9 | **Signal Guard** | `marketdata/signal_guard.py` (10-FIX, view path only) | `accounts/signal_engine.py` autotrade gate (simpler) | Guard not wired to autotrade | **Extend signal_guard to autotrade path.** Single source of truth. |
| 10 | **Expiry Helpers** | `option_reversal/expiry_helper.py` + `option_utils.py` + `calculators.recommend_expiry()` | `optionchain/services.py::_expiry_list()` | Three overlapping expiry modules, some with wrong weekday assumptions | **Create canonical expiry helper.** All modules delegate. |

---

## SECTION 6: Missing Components

| # | Component | MBIE Requirement | Impact if Missing | Est. Effort |
|---|---|---|---|---|
| 1 | **Unified market state object** | Serializable state snapshot at time T | Cannot reconstruct "what did the market look like?" | LARGE |
| 2 | **Historical similarity engine** | Find past states resembling current state | Core MBIE value proposition | LARGE |
| 3 | **Multi-horizon outcome tracking** | Track 5m/15m/30m/60m/EOD outcomes per signal | Cannot compute short-horizon probabilities | LARGE |
| 4 | **Path-aware labeling** | Triple-barrier or equivalent | Cannot determine if target hit before stop | MEDIUM |
| 5 | **Event sequence reconstruction** | Rebuild intraday event chain | Cannot answer "what happened today?" | MEDIUM |
| 6 | **Momentum exhaustion detector** | Detect fading momentum | Missing trap type | SMALL |
| 7 | **Opening trap detector** | First-15-minute trap patterns | Missing trap type | SMALL |
| 8 | **Pattern decay measurement** | Performance by time period | Cannot classify pattern health | MEDIUM |
| 9 | **Sample-size confidence** | Statistical confidence in signals | Tiny samples appear confident | MEDIUM |
| 10 | **Prediction calibration** | Predicted vs actual probability | Cannot validate probability estimates | MEDIUM |
| 11 | **Failed-move reconstruction** | Detect moves that didn't follow through | Missing event type | MEDIUM |
| 12 | **No-trade reason persistence** | Record why trades were skipped | Cannot audit no-trade quality | SMALL |
| 13 | **Grade persistence** | Store quality_grade on TradeSignal | Cannot query historical grade performance | SMALL |
| 14 | **Invalidation level persistence** | Store invalidation price on TradeSignal | Cannot audit invalidation quality | SMALL |
| 15 | **Multi-horizon backtest** | Test signals across multiple time horizons | Cannot compute horizon-specific expectancy | LARGE |
| 16 | **Intraday option price history** | Store option premiums over time | Cannot reconstruct option price paths | LARGE |

---

## SECTION 7: Weak / Incomplete Components

| # | Component | Current State | What's Weak | Fix Required |
|---|---|---|---|---|
| 1 | **RegimeRecord** | 640K rows, ALL dated 2026-05-27 | Date field bug — single-day backfill | Rebuild from historical VIX/PCR/change% |
| 2 | **VIXIndicator** | 3 rows total | Nearly empty | Backfill from yfinance |
| 3 | **ATRIndicator** | 5 rows total | Nearly empty | Backfill from MarketRecord |
| 4 | **HistoricalOptionSnapshot** | 44 trading days, no SENSEX | Critically sparse for MBIE | Backfill task exists but only catches up 1-2 days per run |
| 5 | **TradeSignal** | 59 rows (3 days) | Insufficient for outcome-based claims | Accumulate over time |
| 6 | **OptionReversal** | 0 rows | Feature exists but never produced data | Verify detection task is running |
| 7 | **DailyMarketPattern** | 0 rows | Feature exists but never produced data | Verify population task |
| 8 | **Signal grades** | Pure (conf, VIX, DTE) thresholds | No sample size, decay, regime, expectancy | Extend algorithm |
| 9 | **Backtest costs** | 2.55% total | Real Indian F&O costs ~3.5-4% | Add brokerage, STT sell, stamp duty, SEBI |
| 10 | **accounts/backtest.py** | Legacy, no costs, wrong expiry day | Corrupts DTE calculations | Deprecate or fix |
| 11 | **GEX gamma approximation** | Fixed 5 DTE (`T=5/365`) | Inaccurate early in week | Use actual DTE from option chain |
| 12 | **ML enhancer overfitting** | No cross-validation, no embargo | Temporal leakage risk | Add embargo period |
| 13 | **Signal guard scope** | Only on daily-setup view path | Not applied to Celery/autotrade generation | Wire in |
| 14 | **no_trade_reason persistence** | Runtime dict key only | Never persisted to DB | Add TradeSignal field |
| 15 | **TrapSignal model** | 14 trap types defined, 6 actually produced | 8 type choices are dead | Clean up or extend detectors |
| 16 | **views.py** | 16,905 lines | Single largest file, hard to maintain | Decompose (not MBIE scope) |

---

## SECTION 8: Data Quality Risks

| # | Risk | Severity | Details | Mitigation |
|---|---|---|---|---|
| 1 | **RegimeRecord date bug** | HIGH | 640K rows ALL dated 2026-05-27 | Investigate and rebuild |
| 2 | **BHAV coverage gaps** | HIGH | Only 44 days, Jul 17-Aug 31 missing, SENSEX empty | Run historical backfill |
| 3 | **Outdated lot sizes in views.py** | MEDIUM | `lot_size()` returns NIFTY=75 (should be 65), SENSEX=10 (should be 20) | Use `get_index_config()` everywhere |
| 4 | **Expiry weekday mismatch** | HIGH | `accounts/backtest.py` uses Thursday for all indices; NIFTY is now Tuesday | Fix expiry calendar |
| 5 | **VIX/ATR indicator tables empty** | MEDIUM | 3 VIX rows, 5 ATR rows | Backfill or compute on-the-fly |
| 6 | **OptionReversal empty** | MEDIUM | Feature never produced data | Debug detection task |
| 7 | **Raw Lot sizes in views.py** | MEDIUM | `lot_size()` hardcoded dict vs DB model | Deprecate `lot_size()` function |
| 8 | **No gamma in live chain** | MEDIUM | Upstox API doesn't return gamma; cache hardcodes 0 | Fetch gamma from Upstox or compute |
| 9 | **pe_theta dropped in cache** | LOW | Only ce_theta persisted, pe_theta lost | Fix cache serialization |
| 10 | **NIFTY weekly expiry** | MEDIUM | SEBI Oct 2024 moved NIFTY to Tuesday; some code still assumes Thursday | Audit all expiry helpers |

---

## SECTION 9: Data Leakage Risks

| # | Risk | Severity | Evidence | Status |
|---|---|---|---|---|
| 1 | Future candle leakage | NOT FOUND | All indicators use `rolling().shift()` properly | SAFE |
| 2 | Future-derived features | NOT FOUND | Features use past/current data only | SAFE |
| 3 | Rolling-window leakage | NOT FOUND | Proper lookback windows in all indicators | SAFE |
| 4 | Normalization leakage | NOT FOUND | No cross-sectional normalization | SAFE |
| 5 | Future labels in features | NOT FOUND | Labels (outcome) are separate from features | SAFE |
| 6 | VIX-PCR proxy | LOW | `backtest_engine.py:620`: PCR approximated from VIX when BHAV unavailable | POSSIBLE — reduces signal quality, not true leakage |
| 7 | ML enhancer temporal | LOW | `ml_signal_enhancer.learn_from_signals()` uses last 90 days with no embargo | POSSIBLE — mild temporal proximity risk |
| 8 | Train/test contamination | LOW | Walk-forward IS/OOS windows share no gap | POSSIBLE — overlapping holding periods could inflate OOS |
| 9 | Future expiry information | NOT FOUND | Expiry is known at signal time | SAFE |
| 10 | Future option prices | NOT FOUND | Entry uses current premium, exit uses next-day premium | SAFE |
| 11 | Look-ahead in backtests | NOT FOUND | `backtest_engine.py` uses `df.iloc[i+1]` for next-day exit (legitimate) | SAFE |
| 12 | Signal timestamp vs outcome | NOT FOUND | `resolve_signal_outcomes` at 3:35 PM uses closing prices | SAFE |

**Overall leakage assessment: LOW RISK.** The codebase is point-in-time safe for its current use cases. The two minor risks (VIX-PCR proxy, ML enhancer temporal) do not materially affect existing results but should be addressed for MBIE's statistical rigor.

---

## SECTION 10: Architecture Risks

| # | Risk | Severity | Details |
|---|---|---|---|
| 1 | **views.py is 16,905 lines** | HIGH | Single largest file; contains view logic, API endpoints, helpers, trade planning, news fetching, pattern detection. High maintenance burden. |
| 2 | **master_signal_engine.py is 3,689 lines** | HIGH | 23 sub-signal builders + AI + trade decision in one file. Hard to modify safely. |
| 3 | **Signal guard not on autotrade path** | HIGH | 10-FIX reliability layer only applies to daily-setup view, not Celery signal generation. Autotrade can execute unguarded signals. |
| 4 | **Multiple overlapping implementations** | MEDIUM | 3 volume profiles, 3 max pain calcs, 2 PCR calcs, 2 backtest engines. Maintenance risk. |
| 5 | **No unified market state** | HIGH | Data scattered across 40+ Redis keys, 50+ DB models, module-level dicts. MBIE needs a single serializable state. |
| 6 | **RegimeRecord data integrity** | HIGH | 640K rows with wrong date. Any regime-dependent logic is broken. |
| 7 | **scikit-learn in requirements but unused** | LOW | Dead dependency. Could cause confusion. |
| 8 | **Redis IGNORE_EXCEPTIONS=True** | MEDIUM | Cache failures are silently swallowed. Could mask data issues. |
| 9 | **Dual caching layers** | MEDIUM | Module-level dicts (process-local) + Redis (shared). Inconsistent TTL management. |
| 10 | **No API versioning on Django side** | LOW | FastAPI has /api/v2/, Django has no versioning. Migration path unclear. |

---

## SECTION 11: Performance Risks

| # | Risk | Severity | Details |
|---|---|---|---|
| 1 | **16K-line views.py render time** | MEDIUM | `unified_daily_setup` calls 15+ engines on each page load. Redis caching mitigates but cold starts are slow. |
| 2 | **yfinance downloads in request path** | MEDIUM | `scalp_engine._trend_from_mtf()` and `pdvp_signal_engine._fetch_prev_day_bars()` download from yfinance synchronously. |
| 3 | **BHAV backfill growth** | LOW | `HistoricalOptionSnapshot` will grow ~5K rows/day. Retention policy needed. |
| 4 | **OrderFlowBar retention** | LOW | 100K rows in 2-3 days. 3-day retention is fine for current use but MBIE may need longer. |
| 5 | **RegimeRecord bloat** | MEDIUM | 640K rows of broken data. Needs cleanup before it grows further. |

---

## SECTION 12: Testing Gaps

| Module | Test Files | Tests | Coverage Assessment |
|---|---|---|---|
| `traps/` | `tests.py` (179 lines) | 7 tests (orderflow capture + OI flow) | WEAK — detector, CVD, GEX, footprint, smart_money, signal_composer, big_move_scanner untested |
| `marketdata/` | Multiple test files | ~50+ tests | PARTIAL — indicator tests exist; backtest engine untested; views untested |
| `accounts/` | `tests.py` | Unknown | PARTIAL |
| `autotrade/` | `tests.py` (1312 lines) + `tests/test_*.py` | ~100+ tests | GOOD — most comprehensive module |
| `optionchain/` | `tests.py` (stub) | 0 tests | EMPTY |
| `option_reversal/` | `tests.py` (stub) | 0 tests | EMPTY |
| `sniper/` | `tests.py` (empty) | 0 tests | EMPTY |
| `strategy/` | `tests.py` (empty) | 0 tests | EMPTY |
| `backtesting/` | Unknown | Unknown | Needs verification |
| **Total** | ~39 test files | ~1,154 tests | Overall ~30% coverage estimate |

**MBIE-specific gaps:**
- No tests for any trap detector algorithm
- No tests for backtest engine signal generation
- No tests for ML enhancer
- No tests for regime learning
- No tests for signal guard logic
- No tests for trade readiness scoring
- No tests for harmonic patterns
- No tests for Wyckoff engine

---

## SECTION 13: Recommended MBIE Integration Architecture

```
EXISTING DATA LAYER (unchanged)
  marketdata.MarketRecord (15yr OHLCV)
  optionchain.data_cache (live chain)
  traps.OrderFlowBar (1min bars)
  traps.OISnapshot (5min OI)
  marketdata.HistoricalOptionSnapshot (BHAV)
  accounts.TradeSignal (outcomes)
      │
      ▼
EXISTING FEATURE LAYER (unchanged)
  marketdata.indicators.py (100+ indicators)
  services/swing_detector.py (HH/HL/LH/LL, BOS, CHOCH)
  traps/cvd_engine.py (CVD, GEX, absorption)
  traps/smart_money.py (OB, FVG, liquidity)
  services/volume_profile_engine.py (VPIE)
  services/institutional_scoring.py (FII/Client)
      │
      ▼
EXISTING SIGNAL LAYER (unchanged)
  marketdata/master_signal_engine.py (23 signals)
  traps/detector.py (trap signals)
  traps/signal_composer.py (cockpit)
  marketdata/scalp_engine.py (scalps)
  marketdata/signal_guard.py (10-FIX guard)
      │
      ▼
┌─────────────────────────────────────────────────────────┐
│                  MBIE LAYER (new)                        │
│                                                          │
│  1. Market State Serializer (reads existing caches/DB)   │
│     └─> Unified JSON/dict at time T                      │
│                                                          │
│  2. Event Reconstruction (from existing features)        │
│     └─> Sequence of events at time T                     │
│                                                          │
│  3. Historical Memory (queries existing DB)              │
│     └─> Similar past states + outcomes                   │
│                                                          │
│  4. Pattern Health (extends existing grades)             │
│     └─> Decay, stability, regime compatibility           │
│                                                          │
│  5. Evidence Scorer (combines similarity + health)       │
│     └─> Multi-factor confidence adjustment               │
│                                                          │
│  6. Trade Quality Engine (extends existing guard)        │
│     └─> HIGH/MEDIUM/LOW/NO_TRADE                         │
│                                                          │
│  7. Response Planner (extends existing playbook)         │
│     └─> Per-signal conditional exit plan                 │
│                                                          │
│  8. Invalidation Engine (extends existing orchestrator)  │
│     └─> "When is this scenario wrong?"                   │
│                                                          │
│  9. Shadow Tracker (extends existing paper mode)         │
│     └─> Predicted vs actual at multiple horizons         │
│                                                          │
│  10. LLM Explainer (extends existing AI provider)        │
│      └─> Structured explanation of evidence              │
└─────────────────────────────────────────────────────────┘
      │
      ▼
EXISTING EVIDENCE / CONTEXT LAYER (unchanged)
  services/trade_readiness_scoring.py
  services/market_structure_engine.py
  marketdata/historical_context.py
      │
      ▼
EXISTING RISK LAYER (unchanged)
  marketdata/signal_guard.py
  autotrade/services/risk_engine.py
  autotrade/services/portfolio_optimizer.py
      │
      ▼
EXISTING EXECUTION LAYER (unchanged)
  accounts/signal_engine.py (Celery path)
  autotrade/tasks.py (order execution)
  marketdata/signal_orchestrator.py (live management)
```

**Key principle:** MBIE reads from existing data/features/signals and writes to NEW models/tables. It never modifies existing signal generation, execution, or risk logic.

---

## SECTION 14: Implementation Priority

| Priority | Category | Components |
|---|---|---|
| **P0 — Safety / Correctness** | Fix existing bugs | RegimeRecord date fix, backtest cost calibration, expiry weekday fix, signal guard wiring to autotrade, grade persistence, no-trade reason persistence |
| **P1 — Core Functionality** | Market state + events | Unified market state serializer, event sequence reconstruction, multi-horizon outcome tracking, failed-move detection |
| **P2 — Intelligence Enhancement** | Pattern health + similarity | Historical similarity engine, pattern decay measurement, sample-size confidence, regime-conditioned outcomes |
| **P3 — Optimization / Future** | Advanced validation | Monte Carlo, bootstrap confidence, prediction calibration, walk-forward purging/embargo, overfitting detection |

---

## SECTION 15: Recommended Development Sequence

### PHASE A: P0 Correctness/Safety
1. Fix RegimeRecord date bug (640K rows, single date)
2. Fix backtest cost model (add brokerage, STT sell, stamp duty, SEBI fee)
3. Fix `accounts/backtest.py` expiry weekday (NIFTY=Tuesday, SENSEX=Thursday)
4. Wire `signal_guard.py` to Celery `generate_trade_signals` path
5. Add `quality_grade` field to TradeSignal model
6. Add `no_trade_reason` field to TradeSignal model
7. Add `invalidation_level` field to TradeSignal model
8. Backfill VIXIndicator and ATRIndicator from yfinance

### PHASE B: Reuse/Expose Existing Capabilities
1. Create canonical `compute_pcr()` helper (eliminate 3 implementations)
2. Create canonical expiry helper (eliminate 3 overlapping modules)
3. Expose `backtesting/metrics.py` (expectancy, PF, Sharpe, MaxDD) to signal backtest
4. Extend OrderFlowBar and OISnapshot retention from 3 days to 30 days
5. Create `MarketStateSerializer` that reads existing caches/DB into unified dict
6. Expose `trade_readiness_scoring.compute_invalidation_level()` on TradeSignal

### PHASE C: Market Memory / Event Representation
1. Build `EventReconstruction` module (reads existing features, produces event sequence)
2. Build `DayReconstruction` from MarketRecord daily bars (gap, opening range, first move, HOD/LOD timestamps, close location)
3. Build multi-horizon outcome tracker (5m/15m/30m/60m/EOD) from existing MarketRecord intervals
4. Build `FailedMoveDetector` (UP_MOVE→NO_FOLLOW→REVERSAL pattern)

### PHASE D: Pattern/Trap Intelligence
1. Build `PatternHealthTracker` (compute win rate by time period: 1yr/3yr/5yr)
2. Build `PatternDecayClassifier` (STABLE/IMPROVING/WEAKENING/DECAYED)
3. Build `MomentumExhaustionDetector` (extends existing big_move_scanner)
4. Build `OpeningTrapDetector` (first-15-minute patterns)
5. Extend `RegimeAccuracy` to condition pattern performance on regime

### PHASE E: Historical Outcomes
1. Extend `BacktestRun` model to persist expectancy, PF, Sharpe, MaxDD, MFE, MAE
2. Build per-index, per-direction, per-grade outcome statistics
3. Build time-to-target and time-to-stop distributions
4. Build target probability and stop probability estimators

### PHASE F: Similarity
1. Define feature vector schema (regime, structure, volume, volatility, time-of-day, distance-to-levels)
2. Build `HistoricalSimilarityEngine` (nearest-neighbor or cosine similarity on feature vectors)
3. Build similarity query interface ("find K most similar historical states")
4. Validate similarity quality with human review

### PHASE G: Probability/Expectancy
1. Build probability estimator from similar-state outcomes
2. Build expectancy calculator (probability × reward - (1-probability) × risk)
3. Build R-multiple calculator
4. Wire probability/expectancy into evidence scorer

### PHASE H: Trade Quality / No Trade / Invalidation
1. Extend `_quality_grade()` to incorporate sample size, decay, regime, expectancy
2. Build `TradeQualityEngine` (HIGH/MEDIUM/LOW/NO_TRADE from economic attractiveness)
3. Build `ResponsePlanner` (per-signal conditional exit plan with invalidation)
4. Build `InvalidationEngine` (scenario wrong when: failed reclaim, sweep breaks level, confirmation disappears)

### PHASE I: Validation / Robustness
1. Add purging/embargo to walk-forward
2. Add Monte Carlo simulation to backtest results
3. Add bootstrap confidence intervals
4. Add held-out test set
5. Add parameter perturbation analysis

### PHASE J: Live Shadow Integration
1. Build `ShadowTracker` (predicted vs actual at each horizon during paper trades)
2. Build prediction calibration dashboard
3. Build live-vs-historical comparison metrics
4. Wire shadow data into pattern health and similarity quality

### PHASE K: LLM Explanation
1. Extend `market_analyst_prompts.py` to include MBIE evidence
2. Build structured evidence JSON for LLM consumption
3. Build explanation templates ("BULL_TRAP because: 69% bullish, similar states won 72%, pattern stable, VIX compatible")
4. Keep LLM as display-only (never decision-making)

### PHASE L: Optional Integration with Existing Signal Decision Layer
1. Wire MBIE evidence score into master_signal_engine's `_quality_grade()`
2. Wire MBIE trade quality into autotrade eligibility
3. Wire MBIE no-trade reasons into signal guard
4. Wire MBIE invalidation levels into signal orchestrator
5. **Only after all P0 safety fixes are validated in production**

---

## SECTION 16: Final Questions Answered

### Q1: How much of MBIE already exists?
Approximately **55-60%** of the MBIE conceptual pipeline has meaningful existing implementations. The raw data, features, events (traps), market structure, volume/VWAP/profile, and signal generation layers are substantially built. The gaps are in: unified state representation, historical similarity, multi-horizon outcomes, pattern health/decay, sample-size confidence, and response planning.

### Q2: What are the strongest reusable components?
1. **Market structure engine** (`services/swing_detector.py` + `market_structure_engine.py`) — 1,200+ lines of HH/HL/LH/LL, BOS, CHOCH, displacement, institutional bias scoring
2. **CVD/GEX/orderflow** (`traps/cvd_engine.py`) — 651 lines of cumulative delta, gamma exposure, absorption, block trades
3. **Trap detector** (`traps/detector.py`) — 520 lines, 5 trap types with scoring
4. **Safety guard** (`marketdata/signal_guard.py`) — 10-FIX reliability layer
5. **Trade readiness** (`services/trade_readiness_scoring.py`) — 7-pillar, 100-point scoring
6. **100+ technical indicators** (`marketdata/indicators.py`) — complete indicator library
7. **Master signal engine** (`marketdata/master_signal_engine.py`) — 23-signal composite

### Q3: What is genuinely missing?
1. **Unified market state object** — no serializable state snapshot
2. **Historical similarity engine** — no sequence matching or feature-vector search
3. **Multi-horizon outcome tracking** — only EOD resolution exists
4. **Path-aware labeling** — no triple-barrier or equivalent
5. **Pattern decay measurement** — no performance-by-period analysis
6. **Sample-size confidence** — grades ignore statistical significance
7. **Prediction calibration** — no predicted-vs-actual probability validation
8. **Failed-move reconstruction** — no "move that didn't follow through" detection
9. **Event sequence reconstruction** — no intraday event chain builder
10. **Response playbook** — only display-only static scenarios

### Q4: What is currently weak?
1. **RegimeRecord** — 640K rows with wrong dates (broken)
2. **HistoricalOptionSnapshot** — only 44 days (critically sparse)
3. **Signal grades** — pure threshold math (no intelligence)
4. **Backtest costs** — underestimate by 30-50%
5. **ML enhancer** — no overfitting protection
6. **Signal guard** — not on autotrade path
7. **VIX/ATR indicator tables** — nearly empty
8. **OptionReversal** — 0 rows (feature never produced data)
9. **GEX gamma** — fixed 5 DTE approximation
10. **TradeSignal** — missing quality_grade, invalidation_level, no_trade_reason fields

### Q5: What is duplicated?
1. Volume profile (3 engines: VPIE, PDVP, FRVP)
2. Max pain (3 implementations: canonical + 2 dead copies)
3. PCR calculation (3 implementations: real + synthetic + option_reversal)
4. Pattern detection (2 engines: daily 10-pattern + multi-TF 14-pattern)
5. Order block detection (2 implementations: daily + intraday)
6. FVG detection (2 implementations: daily + intraday)
7. Bull/bear trap (2 implementations: candle-based + swing-based)
8. Backtest engines (2: index signal backtest + strategy algorithm backtest)
9. Signal guard (2 paths: view-only guard + simpler autotrade gate)
10. Expiry helpers (3 overlapping modules with inconsistent weekday assumptions)

### Q6: What are the highest-risk data-quality problems?
1. **RegimeRecord date bug** — 640K rows with wrong date. Any regime-dependent logic is completely broken.
2. **BHAV coverage gaps** — Only 44 days of option chain data. MBIE similarity needs much more.
3. **Outdated expiry assumptions** — NIFTY weekly is Tuesday (SEBI Oct 2024) but some code assumes Thursday.
4. **Outdated lot sizes** — `views.py:lot_size()` returns NIFTY=75 (should be 65).
5. **Empty indicator tables** — VIX/ATR history nearly empty, forcing on-the-fly computation.

### Q7: What are the highest-risk leakage problems?
**Low overall risk.** The two minor concerns:
1. **VIX-PCR proxy in backtest** — When BHAV is unavailable, PCR is derived from VIX alone. This is an approximation, not true leakage, but reduces signal quality.
2. **ML enhancer temporal proximity** — No embargo between training signals and today's signal. Could cause mild temporal leakage.
Neither is a critical issue for current use, but MBIE's statistical rigor requires addressing them.

### Q8: What can be implemented without touching live trading?
Everything in MBIE Phases B through K can be implemented as a **read-only intelligence layer**. Only Phase L (integration with signal decision) touches live trading. Specifically:
- Market state serialization (reads existing caches)
- Event reconstruction (reads existing features)
- Historical similarity (queries existing DB)
- Pattern health (computes from existing outcomes)
- Evidence scoring (combines existing metrics)
- Trade quality (extends existing grades)
- Response planning (extends existing playbook)
- Shadow tracking (extends existing paper mode)
- LLM explanation (extends existing AI provider)

### Q9: What should be P0?
1. Fix RegimeRecord date bug
2. Fix backtest cost model
3. Fix expiry weekday assumptions
4. Wire signal guard to autotrade path
5. Add quality_grade/no_trade_reason/invalidation_level to TradeSignal
6. Backfill VIX/ATR indicator history

### Q10: What should be P1?
1. Unified market state serializer
2. Event sequence reconstruction
3. Multi-horizon outcome tracking
4. Failed-move detection
5. Canonical PCR and expiry helpers (eliminate duplicates)

### Q11: What should wait until P2/P3?
- P2: Historical similarity, pattern decay, sample-size confidence, regime-conditioned outcomes
- P3: Monte Carlo, bootstrap confidence, prediction calibration, overfitting detection, parameter perturbation

### Q12: What is the smallest safe architecture for MBIE?
```
MBIEIntelligence (new Django app or module)
├── state.py          — MarketStateSerializer (reads existing)
├── events.py         — EventReconstructor (reads existing features)
├── memory.py         — HistoricalMemory (queries existing DB)
├── health.py         — PatternHealthTracker (computes from outcomes)
├── evidence.py       — EvidenceScorer (combines above)
├── quality.py        — TradeQualityEngine (extends existing grades)
├── response.py       — ResponsePlanner (extends existing playbook)
├── invalidation.py   — InvalidationEngine (extends existing orchestrator)
├── shadow.py         — ShadowTracker (extends paper mode)
└── explain.py        — LLMExplainer (extends existing AI provider)
```
**New models:** `MarketStateSnapshot`, `EventRecord`, `SimilarityResult`, `PatternHealth`, `EvidenceScore`, `ShadowPrediction`
**No new Celery tasks initially** — compute on-demand from existing task outputs.
**No new API endpoints initially** — expose via existing FastAPI `/api/v2/` patterns.

### Q13: What existing modules should MBIE consume?
ALL of the Tier 1 components listed in Section 4. Specifically the top 10:
1. `marketdata/indicators.py`
2. `services/swing_detector.py`
3. `services/market_structure_engine.py`
4. `traps/cvd_engine.py`
5. `traps/detector.py`
6. `traps/smart_money.py`
7. `marketdata/signal_guard.py`
8. `services/trade_readiness_scoring.py`
9. `marketdata/master_signal_engine.py`
10. `backtesting/metrics.py`

### Q14: What new modules, if any, are genuinely necessary?
1. **MarketStateSerializer** — genuinely new; no existing unified state object
2. **HistoricalSimilarityEngine** — genuinely new; no existing sequence matching
3. **MultiHorizonOutcomeTracker** — genuinely new; only EOD resolution exists
4. **PatternHealthTracker** — genuinely new; no existing decay measurement
5. **EvidenceScorer** — genuinely new; no existing multi-factor evidence combination

Everything else (events, invalidation, response planning, shadow tracking, LLM explanation) can be built by extending existing modules.

### Q15: What should NEVER be duplicated?
1. **Volume profile** — VPIE is the canonical real-time engine
2. **Max pain** — `marketdata/max_pain.py` is canonical
3. **Swing detection** — `services/swing_detector.py` is canonical
4. **Technical indicators** — `marketdata/indicators.py` is the library
5. **Signal generation** — `master_signal_engine.py` is the composite
6. **Safety guard** — `signal_guard.py` is the gate
7. **CVD/GEX** — `traps/cvd_engine.py` is the engine
8. **Paper trading** — `autotrade.tasks.paper_trade_signal` is the path
9. **Walk-forward** — `backtesting/walk_forward.py` is the implementation
10. **AI provider** — `services/ai_provider.py` is the abstraction

### Q16: Can MBIE initially operate completely read-only/shadow?
**Yes.** MBIE can be implemented as a pure read-only intelligence layer that:
- Reads from existing Redis caches and DB tables
- Computes market state, events, similarity, evidence, quality
- Writes ONLY to new MBIE-specific models
- Never modifies existing signal generation, execution, or risk
- Operates in shadow mode (predicted vs actual tracking without influencing trades)
- Integrates with live trading only in Phase L, after extensive validation

### Q17: What is the recommended development sequence?
See Section 15 (PHASE A through PHASE L). The key constraint is: **PHASE A (safety/correctness fixes) must be completed and validated in production before any MBIE intelligence work begins.** The RegimeRecord fix, cost model calibration, and signal guard wiring are non-negotiable prerequisites.

---

## SECTION 17: Verification

```
$ git status --short
 M accounts/tasks.py
 M accounts/templates/accounts/login.html
 M frontend/src/components/trading/ExpiryBadge.tsx
 M marketdata/master_signal_engine.py
 M marketdata/signal_guard.py
 M marketdata/static/marketdata/css/design-system.css
 M marketdata/templates/marketdata/base_trading.html
 M marketdata/templates/marketdata/record_list.html
 M marketdata/templates/marketdata/unified_setup.html
 M marketdata/views.py
 M start_trading.sh
?? WAR_ROOM_AI_BOUNDARY_FINAL_2026-09-10.md
?? WAR_ROOM_AI_SHADOW_ANALYSIS_2026-09-10.md
?? WAR_ROOM_COMPLETE_AUDIT_2026-09-10.md
?? WAR_ROOM_SIGNAL_AI_AUDIT_2026-09-10.md
?? tests/ai_shadow_helpers.py
?? tests/test_ai_boundary_broker_mock.py
?? tests/test_ai_shadow_sensitivity.py
?? tests/test_warroom_defect_fixes.py
?? tests/test_warroom_signal_ai_fixes.py
?? MBIE_EXISTING_PROJECT_AUDIT_2026-09-10.md   ← THIS FILE (new)
```

**Verification:**
- Production files modified: **0** (all `M` files are pre-existing WIP from parallel agent)
- Tests modified: **0**
- Migrations created: **0**
- Dependencies changed: **0**
- New files created: **1** (this audit report only)

**Git status matches pre-audit state + this report. Audit is clean.**

---

*End of MBIE Existing Project Audit — TradeAssist Pro*
*Audit completed: 2026-09-10*
*Total files inspected: 372 Python files across 12 modules*
*Database models inspected: 50+*
*Redis cache keys cataloged: 40+*
*Celery tasks inventoried: 30+*
