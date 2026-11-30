# TRADEASSIST PRO — CAI DATA SUFFICIENCY MATRIX (2026-09-16)

> Phase: READ-ONLY ACQUISITION AUDIT ONLY. No implementation, no backfill, no
> migrations, no broker calls (`REAL_BROKER_CALLS = 0`). All numbers are
> **measured from the repository database** on 2026-09-16 (IST, pre-market).

## Matrix

| Dataset | NIFTY | SENSEX | Resolution | Sessions | Genuine? | CAI Ready? |
|---|---|---|---|---|---|---|
| Index spot daily OHLCV | ✅ YES (3,467 rows) | ✅ YES (3,470 rows) | 1d | 2011-09-02 → 2026-09-15 (NIFTY) / → 2026-09-11 (SENSEX) | ✅ REAL (yfinance historical) | ✅ |
| Index spot 1h OHLC | ✅ YES (5,037) | ✅ YES (5,037) | 1h | 722 / 721 sessions, 2023-09-29 → | ✅ REAL | ✅ |
| Index spot 30m OHLC | ✅ YES (636) | ✅ YES (636) | 30m | 53 / 53, 2026-06-23 → | ✅ REAL | ✅ |
| Index spot 5m OHLC | ✅ YES (3,828) | ✅ YES (3,825) | 5m | 52 / 51, 2026-06-23 → | ✅ REAL | ✅ |
| Index spot 2m OHLC | ✅ YES (5,269) | ✅ YES (5,264) | 2m | 29 / 28, 2026-07-27 → | ✅ REAL | ✅ |
| Index spot 1m OHLC | ❌ NOT PERSISTED (live-only, TTL 120 s) | ❌ NOT PERSISTED (live-only, TTL 120 s) | 1m | 0 stored | ✅ if live | ❌ |
| Index intraday **volume** | ❌ volume=NULL on 1h/30m/5m/2m rows (only 1d rows carry volume) | ❌ same | — | — | — | ❌ |
| Option daily close + OI + ∆OI (BHAV) | ✅ YES (81,690 rows) | ❌ MISSING (0 rows) | 1d | 47 trading dates, 2026-05-19 → 2026-09-11 | ✅ REAL (NSE BHAV) | ⚠ PARTIAL |
| Intraday option tape (OFB: ltp/bid/ask/spread/vol/OI/IV/vol-delta) | ✅ YES (15,844) | ✅ YES (10,540) | ~1-min | NIFTY 2 dates (09-14 **partial**, 09-15 **full**); SENSEX 09-15 full + 09-14 partial | ✅ REAL (Upstox WS) | ⚠ PARTIAL (1 full session each) |
| Intraday per-strike OI + bid/ask + IV + vol (OISnapshot) | ✅ YES (6,593) | ✅ YES (9,769) | ~1-min | 2 dates each (09-14 partial / 09-15 full) | ✅ REAL (live chain) | ⚠ PARTIAL |
| Futures price/vol/OI intraday history | ❌ MISSING (only 2 position + 4 audit records) | ❌ MISSING (0) | — | 0 | — | ❌ |
| IV history (intraday option) | ⚠ 2 sessions via OFB.iv/OISnapshot.iv; plus `ImpliedVolatilityData`=**1 row** | same | ~1-min | 1–2 | ✅ live-chain IV; ❌ no history | ⚠/❌ |
| Greeks delta (option) | ❌ NOT RECORDED (OFB.delta = order-flow signed vol, NOT Greek) | ❌ NOT RECORDED | — | 0 | — | ❌ |
| Greeks gamma | ❌ NOT RECORDED anywhere | ❌ NOT RECORDED | — | 0 | — | ❌ |
| Bid/ask/spread history | ⚠ OFB bid/ask/spread: NIFTY 66% of rows non-zero | ✅ 99% of rows non-zero | ~1-min | 1–2 | ✅ REAL | ⚠ PARTIAL |
| Depth / order-book liquidity | ❌ MISSING (no depth columns) | ❌ MISSING | — | 0 | — | ❌ |
| PCR daily / intraday | ✅ YES derivable (BHAV + live chain; OISnapshot pcr_overall 2 dates) | ⚠ derivable live only | 1d / 1-min | 47 / 2 | ✅ REAL | ⚠ |
| VWAP | ❌ NOT PERSISTED (computed live in traps/intraday_data.py) | ❌ NOT PERSISTED | — | 0 | ✅ when live | ❌ |
| News timestamps | ✅ 14,682 rows, 2025-09-25 → 2026-09-15 | same (market-wide) | — | — | ✅ REAL (UTC-aware) | ✅ |
| Session phase / expiry / DTE | ✅ YES (canonical expiry_calendar + IndexConfig) | ✅ YES | 1d | — | ✅ REAL | ✅ |

## Verdict

```
CURRENTLY_READY          Index spot OHLC (daily→2m), daily NIFTY BHAV option close+OI,
                         news timestamps, expiry/DTE, provenance vocabulary.
PARTIALLY_READY          Intraday option tape (LTP, bid/ask/spread, volume, OI, IV)
                         = 1 FULL NIFTY session + 1 FULL SENSEX session (2026-09-15)
                         + 1 partial NIFTY session (2026-09-14). Daily option history:
                         NIFTY-only (SENSEX=0). Index intraday volume absent.
MISSING                  Historical intraday option volume/OI/IV/greeks/bid-ask corpus
                         (need ≥ 10–20 sessions), SENSEX daily option history,
                         futures price/vol/OI (NIFTY AND SENSEX), Greek delta/gamma,
                         order-book depth, intraday index volume, 1m index bars.
```

**Hard limitation (not hidden):** the only FULL intraday option-microstructure
sessions that exist are **one NIFTY (expiry) and one SENSEX (non-expiry),
both 2026-09-15**, plus a **partial late-session NIFTY/SENSEX capture on
2026-09-14**. That is **2 sessions**, not the 10–20 the research requires, and
SENSEX has **zero** expiry sessions.