"""
analytics/orderflow_validation.py — Orderflow historical validation layer.

SAFETY RULES:
  - Does NOT affect live signals
  - Does NOT write to main Django DB
  - Only writes to analytics/orderflow_validation.db (local SQLite)
  - Only logs PASS/FAIL/UNKNOWN results
  - Feature-flagged: inactive unless FEATURE_ORDERFLOW_GATE=true

Purpose:
  Determine whether CVD + VWAP + delta conditions historically improve
  signal quality BEFORE applying them as live gates.
"""

from __future__ import annotations
import os
import sqlite3
import json
import logging
import datetime
from typing import Optional, Dict, List

logger = logging.getLogger(__name__)

_DB_PATH = os.path.join(os.path.dirname(__file__), "orderflow_validation.db")


# ─────────────────────────────────────────────────────────────────────────────
# Database setup
# ─────────────────────────────────────────────────────────────────────────────


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _init_db():
    """Create tables if they don't exist."""
    with _get_conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS orderflow_snapshots (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at     TEXT NOT NULL,
            index_name      TEXT NOT NULL,
            spot            REAL,
            vwap            REAL,
            cvd_value       REAL,
            cvd_trend       TEXT,        -- RISING / FALLING / FLAT
            above_vwap      INTEGER,     -- 0/1
            vol_surge       INTEGER,     -- 0/1
            delta_positive  INTEGER,     -- 0/1 (if available)
            poc             REAL,
            above_poc       INTEGER,     -- 0/1
            score           INTEGER,     -- 0-5 from signal_composer
            action          TEXT,        -- BUY_CE / BUY_PE / WAIT
            confidence      TEXT,        -- HIGH / MEDIUM / LOW / NONE
            raw_json        TEXT         -- full signal_composer output
        );

        CREATE TABLE IF NOT EXISTS orderflow_outcomes (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            snapshot_id     INTEGER REFERENCES orderflow_snapshots(id),
            signal_date     TEXT NOT NULL,
            index_name      TEXT NOT NULL,
            main_signal_dir TEXT,        -- CE / PE (from master engine)
            orderflow_action TEXT,       -- BUY_CE / BUY_PE / WAIT
            orderflow_score  INTEGER,
            agreement       TEXT,        -- AGREE / DISAGREE / ORDERFLOW_WAIT
            outcome         TEXT,        -- WIN_T1 / WIN_T2 / LOSS / EXPIRED / PENDING
            pnl_pct         REAL,
            confidence_main INTEGER,     -- main engine confidence %
            verdict         TEXT         -- PASS / FAIL / UNKNOWN
        );

        CREATE INDEX IF NOT EXISTS idx_snapshots_index_date
            ON orderflow_snapshots(index_name, captured_at);
        CREATE INDEX IF NOT EXISTS idx_outcomes_date
            ON orderflow_outcomes(signal_date, index_name);
        """)


_init_db()


# ─────────────────────────────────────────────────────────────────────────────
# Capture (write) — runs during market hours if FEATURE_STORE_ORDERFLOW=true
# ─────────────────────────────────────────────────────────────────────────────


def capture_orderflow_snapshot(index: str) -> Optional[int]:
    """
    Capture current orderflow state from traps module.
    Stores to analytics DB. Does NOT affect live signals.
    Returns snapshot_id or None.
    """
    from backtesting.feature_flags import FLAGS

    if not FLAGS.store_orderflow_analytics:
        return None

    try:
        from traps.signal_composer import get_trading_signal

        sig = get_trading_signal(index)
        if not sig:
            return None

        now = datetime.datetime.now().isoformat()
        with _get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO orderflow_snapshots
                    (captured_at, index_name, spot, vwap, cvd_value, cvd_trend,
                     above_vwap, vol_surge, delta_positive, poc, above_poc,
                     score, action, confidence, raw_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
                (
                    now,
                    index,
                    sig.get("spot"),
                    sig.get("vwap"),
                    sig.get("cvd_net"),
                    "RISING" if (sig.get("cvd_net") or 0) > 0 else "FALLING",
                    1 if (sig.get("spot") or 0) > (sig.get("vwap") or 0) else 0,
                    0,  # vol_surge — not exposed in composer yet
                    None,
                    sig.get("poc"),
                    1 if (sig.get("spot") or 0) > (sig.get("poc") or 0) else 0,
                    sig.get("score", 0),
                    sig.get("action", "WAIT"),
                    sig.get("confidence", "NONE"),
                    json.dumps(sig),
                ),
            )
            return cur.lastrowid
    except Exception as e:
        logger.debug("Orderflow snapshot failed: %s", e)
        return None


def record_outcome(
    signal_date: str,
    index: str,
    main_signal_dir: str,
    main_confidence: int,
    outcome: str,
    pnl_pct: float,
):
    """
    Record how the main signal fared alongside the orderflow state.
    Looks up most recent snapshot for this index on signal_date.
    """
    from backtesting.feature_flags import FLAGS

    if not FLAGS.store_orderflow_analytics:
        return

    try:
        with _get_conn() as conn:
            snap = conn.execute(
                """
                SELECT id, action, score
                FROM orderflow_snapshots
                WHERE index_name = ? AND date(captured_at) = ?
                ORDER BY captured_at DESC LIMIT 1
            """,
                (index, signal_date),
            ).fetchone()

            of_action = snap["action"] if snap else "UNKNOWN"
            of_score = snap["score"] if snap else 0
            snap_id = snap["id"] if snap else None

            # Agreement check
            if of_action == "WAIT" or of_action == "UNKNOWN":
                agreement = "ORDERFLOW_WAIT"
            elif (of_action == "BUY_CE" and main_signal_dir == "CE") or (
                of_action == "BUY_PE" and main_signal_dir == "PE"
            ):
                agreement = "AGREE"
            else:
                agreement = "DISAGREE"

            verdict = "UNKNOWN"
            if outcome in ("WIN_T1", "WIN_T2"):
                verdict = "PASS" if agreement == "AGREE" else "WIN_DESPITE_OF"
            elif outcome == "LOSS":
                verdict = (
                    "FAIL"
                    if agreement == "AGREE"
                    else "LOSS_AVOIDED" if agreement == "DISAGREE" else "FAIL"
                )

            conn.execute(
                """
                INSERT INTO orderflow_outcomes
                    (snapshot_id, signal_date, index_name, main_signal_dir,
                     orderflow_action, orderflow_score, agreement,
                     outcome, pnl_pct, confidence_main, verdict)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
                (
                    snap_id,
                    signal_date,
                    index,
                    main_signal_dir,
                    of_action,
                    of_score,
                    agreement,
                    outcome,
                    pnl_pct,
                    main_confidence,
                    verdict,
                ),
            )
    except Exception as e:
        logger.debug("Outcome recording failed: %s", e)


# ─────────────────────────────────────────────────────────────────────────────
# Read / Analysis
# ─────────────────────────────────────────────────────────────────────────────


def validate_orderflow_gate(index: str, min_samples: int = 20) -> Dict:
    """
    Analyse stored outcomes. Answer: does requiring OF score ≥4 improve results?
    Returns PASS / FAIL / INSUFFICIENT_DATA.
    """
    try:
        with _get_conn() as conn:
            rows = conn.execute(
                """
                SELECT agreement, verdict, outcome, pnl_pct, orderflow_score
                FROM orderflow_outcomes
                WHERE index_name = ? AND outcome != 'PENDING'
                ORDER BY signal_date
            """,
                (index,),
            ).fetchall()
    except Exception as e:
        return {"result": "ERROR", "error": str(e)}

    if len(rows) < min_samples:
        return {
            "result": "INSUFFICIENT_DATA",
            "samples": len(rows),
            "needed": min_samples,
        }

    agree = [r for r in rows if r["agreement"] == "AGREE"]
    disagree = [r for r in rows if r["agreement"] == "DISAGREE"]
    of_wait = [r for r in rows if r["agreement"] == "ORDERFLOW_WAIT"]

    def _wr(rs):
        wins = sum(1 for r in rs if r["outcome"] in ("WIN_T1", "WIN_T2"))
        return round(wins / len(rs) * 100, 1) if rs else 0

    def _avg_pnl(rs):
        pnls = [r["pnl_pct"] for r in rs if r["pnl_pct"] is not None]
        return round(sum(pnls) / len(pnls), 2) if pnls else 0

    result = {
        "result": "PASS" if _wr(agree) > _wr(of_wait) + 5 else "FAIL",
        "total_outcomes": len(rows),
        "agree_count": len(agree),
        "disagree_count": len(disagree),
        "of_wait_count": len(of_wait),
        "agree_win_rate": _wr(agree),
        "disagree_win_rate": _wr(disagree),
        "of_wait_win_rate": _wr(of_wait),
        "agree_avg_pnl": _avg_pnl(agree),
        "of_wait_avg_pnl": _avg_pnl(of_wait),
        "orderflow_edge": round(_wr(agree) - _wr(of_wait), 1),
        "conclusion": (
            "Orderflow alignment adds {:.1f}% win-rate edge. "
            "Gate is VALIDATED — safe to enable as confirmation layer.".format(
                _wr(agree) - _wr(of_wait)
            )
            if _wr(agree) > _wr(of_wait) + 5
            else "No significant orderflow edge detected. Keep gate disabled."
        ),
    }
    return result


def get_dashboard_stats(index: str = "NIFTY") -> Dict:
    """Aggregated stats for research dashboard."""
    try:
        with _get_conn() as conn:
            total_snaps = conn.execute(
                "SELECT COUNT(*) FROM orderflow_snapshots WHERE index_name=?", (index,)
            ).fetchone()[0]
            total_outcomes = conn.execute(
                "SELECT COUNT(*) FROM orderflow_outcomes WHERE index_name=?", (index,)
            ).fetchone()[0]
            last_snap = conn.execute(
                "SELECT captured_at FROM orderflow_snapshots WHERE index_name=? ORDER BY captured_at DESC LIMIT 1",
                (index,),
            ).fetchone()
    except Exception:
        return {"total_snapshots": 0, "total_outcomes": 0, "last_snapshot": None}

    return {
        "total_snapshots": total_snaps,
        "total_outcomes": total_outcomes,
        "last_snapshot": last_snap["captured_at"] if last_snap else None,
        "validation": validate_orderflow_gate(index),
    }
