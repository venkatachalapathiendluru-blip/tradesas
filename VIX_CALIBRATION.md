# VIX Term-Scale Calibration Decision

> Status: **OPEN — requires external calibration confirmation.**
> This document records why `_vix_term_scale` has two different values at
> DTE ≤ 1 and why they were **not** arbitrarily normalized.

## Summary

Two independent implementations of `_vix_term_scale(dte)` exist in the
codebase and return **different values at DTE ≤ 1**:

| Location | DTE ≤ 1 | Callers |
|---|---|---|
| `marketdata/views.py:_vix_term_scale` (module level) | **1.05** | trade-planning + decision paths |
| `optionchain/services.py:_vix_term_scale` (module level) | **1.10** | option-chain display IV |

There is ALSO a third, unrelated VIX-multiplier scheme inside
`marketdata/views.py:trade_decision` that returns a **reverse-direction**
step function (`0.79 / 0.87 / 0.94 / 1.0`) and multiplies by `INDEX_IV_MULT`
(`{"NIFTY": 1.0, "SENSEX": 1.09}`). It is a separate calculation and is not
compared here.

## Evidence reviewed

- `marketdata/views.py:75-90`:
  `Calibrated from NSE market data May 2026 (VIX=17.1, actual IV≈17.8 at DTE=1)`
  → returns **1.05**.
- `optionchain/services.py:219-234`:
  `Calibrated from real NSE market data May 2026: DTE=1 real ATM IV ≈ 18.8% vs VIX=17.0 → scale 1.10`
  → returns **1.10**.
- `optionchain/services.py:495-508`: on expiry day (`dte==0`) a separate
  branch uses a raw **1.30x** VIX multiplier (comment: "Real IV on expiry day
  ≈ VIX * 1.25–1.35") — this is distinct from the `dte≤1` term scale.
- Git history (`git log -S "return 1.05"` and `git log -S "return 1.10"`)
  provides no authoritative origin: both values were present from the
  initial cleanup commit.
- No unit test references `_vix_term_scale`.
- The `marketdata.backtest_engine` does **not** use `_vix_term_scale`; it
  applies its own VIX cap/threshold logic, so backtest results cannot resolve
  the discrepancy.
- The same session's work flagged that some May-2026 outcome calibration in
  `marketdata/master_signal_engine.py` was "calibrated on outcome data later
  found corrupted (phantom...)". This raises doubt about the reliability of
  the shared May-2026 calibration source both docstrings cite.

## Why the values were left unchanged

Per the stabilization brief:

> If there is insufficient evidence, leave the trading value unchanged and
> create clear documentation identifying this as a calibration decision.

There is **no objective evidence in the repository** that establishes 1.05
over 1.10 (or a midpoint). The two implementations serve different consumers:

- The `marketdata/views.py` value feeds trade-planning / trade-decision
  premium pricing on the server-rendered pages.
- The `optionchain/services.py` value feeds the option-chain IV display.

Normalizing them to one value would change displayed IV and/or priced
premiums with no evidence that either direction is correct. Both were
therefore left as-is.

## What a future calibration must verify

To resolve this, someone with access to real NSE IV data must answer:

1. **What is the actual ATM IV / VIX ratio at DTE = 1?**
   - 17.8/17.1 ≈ **1.04** (supports views.py's 1.05)
   - 18.8/17.0 ≈ **1.11** (supports services.py's 1.10)
2. Should DTE=1 (expiry day) be priced through `_vix_term_scale` at all, or
   through the separate expiry-day branch (`services.py` uses `1.30x` at
   `dte==0`; several `views.py` callers use `2.11x` with `T=6.25/8760` when
   `dte==0`)? Today `dte==0` and `dte==1` can be priced via two different
   multipliers depending on the exact branch taken.
3. Which consumers are display-only vs decision-driving, so a value can be
   centralized without accidentally changing trading behavior.

## Recommended resolution when data arrives

- Centralize `_vix_term_scale` into a single canonical module (e.g.
  `optionchain/services.py` or a new `marketdata/vix.py`).
- Point every caller at it (remove the local import shadowing in
  `marketdata/views.py:_build_trade_from_cache`).
- Add regression tests asserting the canonical table.
- Verify before/after output on the daily-setup, option-chain, and
  trade-decision pages.
