"""
manage.py mbie_research — run the MBIE research stack over real history.

Why this exists
---------------
The final acceptance audit's blocker 5 was that the research engines had **zero
production importers**: ``reconstruction``, ``p4_event_path``, ``similarity``,
``patterns``, ``outcome``, ``meta_labeling``, ``monitoring``, ``robustness``
and ``validation`` were a library exercised only by tests.  Nothing a user could
reach ran P6 -> P8.  This command is that missing entry point.

What it does, in order:

* **P3/P4** reconstruct one day (events + market path);
* **P6** build the multi-horizon outcome table and the decision corpus;
* **P8** discover patterns with train-only clustering and chronological OOS;
* **P10** (optional) run the robustness experiments on the same days;
* **P12** (optional) meta-label the most recent signal;
* write one JSON artifact per run so the output is inspectable after the fact.

Safety and honesty
------------------
* The research engines are read-only.  This command writes exactly one file, the
  artifact, and never touches a broker, an order, or market data.
* Results are written to ``--out-dir`` (default ``logs/mbie_research``) as JSON,
  **not** to a new database table, so no migration is required and the artifact
  can be diffed between runs.
* Every stage reports its own status.  ``INSUFFICIENT_TRAIN``,
  ``NO_VIX``, ``INSUFFICIENT_RECENT`` and friends are printed as-is; this
  command never turns a short sample into a favourable-looking number.
* Exit code is 0 when the pipeline ran (whatever it concluded) and non-zero only
  when a stage raised — so it is usable as a cron/ops canary.

Examples
--------
    # What the pipeline actually says about the last 5 recorded NIFTY days
    manage.py mbie_research --index NIFTY --days 5

    # Include the robustness sweeps and the P12 meta-label
    manage.py mbie_research --index NIFTY --days 5 --robustness --meta-label

    # Print the artifact instead of writing it
    manage.py mbie_research --index NIFTY --days 3 --stdout-only
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from django.core.management.base import BaseCommand, CommandError

DEFAULT_OUT_DIR = "logs/mbie_research"


class Command(BaseCommand):
    help = "Run the MBIE research stack (P3->P4->P6->P8, optional P10/P12) over real history."

    def add_arguments(self, parser):
        parser.add_argument("--index", default="NIFTY",
                            help="Index symbol (default NIFTY)")
        parser.add_argument("--days", type=int, default=5,
                            help="How many most recent recorded days to use")
        parser.add_argument("--end", default=None,
                            help="Last day (ISO). Default: most recent recorded day.")
        parser.add_argument("--option-type", default="CE", choices=["CE", "PE", "PUT"])
        parser.add_argument("--interval", default="5m")
        parser.add_argument("--robustness", action="store_true",
                            help="Also run the P10 robustness experiments")
        parser.add_argument("--meta-label", action="store_true",
                            help="Also run P12 meta-labeling on the latest signal")
        parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
        parser.add_argument("--stdout-only", action="store_true",
                            help="Print the artifact; do not write a file")
        parser.add_argument("--indent", type=int, default=2)

    # ── helpers ─────────────────────────────────────────────────────────
    def _days(self, index: str, interval: str, days: int, end: Optional[str]):
        from mbie.robustness import available_days

        recorded = available_days(index, interval)
        if end:
            recorded = [d for d in recorded if d <= end]
        if not recorded:
            raise CommandError(
                f"No {interval} bars recorded for {index}. Nothing to research."
            )
        return recorded[-days:] if days > 0 else recorded

    def handle(self, *args, **options):
        from mbie.outcome import outcome_table_for_day
        from mbie.patterns import discover_patterns
        from mbie.reconstruction import load_day_bars, load_reference_context, \
            load_tape_minute_deltas, reconstruct_day_from_data
        from mbie.p4_event_path import reconstruct_day_p4_from_data

        index = options["index"].upper()
        interval = options["interval"]
        started = time.time()
        days = self._days(index, interval, options["days"], options["end"])

        self.stdout.write(self.style.MIGRATE_HEADING(
            f"MBIE research — {index} — {len(days)} day(s): {days[0]}..{days[-1]}"
        ))

        artifact: Dict[str, Any] = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "index": index,
            "interval": interval,
            "option_type": options["option_type"],
            "days": days,
            "research_only": True,
            "note": "Read-only research run. No order, no broker, no signal.",
            "stages": {},
        }

        # ── P3 / P4: reconstruction per day ─────────────────────────────
        reconstruction: List[Dict[str, Any]] = []
        for day in days:
            bars = load_day_bars(index, day, interval=interval)
            if not bars:
                reconstruction.append({"day": day, "status": "EMPTY_DAY", "bars": 0})
                continue
            refs = load_reference_context(index, day)
            tape = load_tape_minute_deltas(index, day)
            base = reconstruct_day_from_data(index, day, bars, refs, tape, interval)
            p4 = reconstruct_day_p4_from_data(
                index, day, bars, refs, base["events"], tape,
                smart_levels=[], oi_rows=[], interval=interval,
            )
            reconstruction.append({
                "day": day,
                "status": "OK",
                "bars": len(bars),
                "events_p3": len(base.get("events") or []),
                "events_p4": len(p4.get("events") or []),
                "paths": len(p4.get("paths") or []),
                "data_gaps": base.get("data_gaps") or [],
            })
        artifact["stages"]["reconstruction"] = {
            "days_reconstructed": sum(1 for r in reconstruction if r["status"] == "OK"),
            "days_total": len(days),
            "detail": reconstruction,
        }
        self.stdout.write(
            f"  P3/P4  reconstructed {artifact['stages']['reconstruction']['days_reconstructed']}"
            f"/{len(days)} day(s)"
        )

        # ── P6: outcome table (with real bars this time) ────────────────
        first = days[0]
        bars_first = load_day_bars(index, first, interval=interval)
        if not bars_first:
            raise CommandError(f"No bars for {index} on {first}; cannot build outcomes.")
        # ``outcome_table_for_day`` takes real bars and has no ``interval``
        # parameter; passing one is exactly the defect this command exists to
        # route around correctly.
        table = outcome_table_for_day(
            index=index, day=first, bars=bars_first,
            option_type=options["option_type"],
        )
        decisions = table.get("decisions") or []
        horizons = {
            h: len(v) for h, v in (table.get("horizons") or {}).items()
        } if isinstance(table.get("horizons"), dict) else {}
        artifact["stages"]["outcome"] = {
            "day": first,
            "decisions": len(decisions),
            "horizons_present": horizons,
            "data_gaps": table.get("data_gaps") or [],
        }
        self.stdout.write(f"  P6     {len(decisions)} decision(s) on {first}")

        # ── P8: pattern discovery ───────────────────────────────────────
        discovery = discover_patterns(index, days, option_type=options["option_type"])
        patterns = discovery.get("patterns") or []
        artifact["stages"]["patterns"] = {
            "corpus_size": discovery.get("corpus_size"),
            "train_days": discovery.get("train_days"),
            "oos_days": discovery.get("oos_days"),
            "clustered_train": discovery.get("clustered_train"),
            "oos_members_scored": discovery.get("oos_members_scored"),
            "feature_space": discovery.get("feature_space"),
            "pattern_count": len(patterns),
            "patterns": patterns,
            "discovery": discovery.get("discovery"),
        }
        self.stdout.write(
            f"  P8     corpus={discovery.get('corpus_size')} "
            f"patterns={len(patterns)} "
            f"train={discovery.get('clustered_train')} "
            f"oos={discovery.get('oos_members_scored')}"
        )

        # ── P6 → monitoring: expectancy over the real outcome table ─────
        #
        # ``mbie.monitoring`` was one of the nine unwired engines.  Expectancy is
        # measured over the same multi-day corpus the P8/P10 stages use, so the
        # number here is comparable with the rest of the artifact.
        #
        # P6 rows are *not* flat: each decision carries a ``horizons`` list of
        # first-touch results, and ``compute_expectancy_from_outcomes`` takes flat
        # ``{label, return_pct}`` rows.  The corpus loader does that projection
        # (primary = last configured horizon, EOD by default), so the rows are
        # taken from there rather than hand-flattened here.
        from mbie.monitoring import (check_pattern_decay,
                                     compute_expectancy_from_outcomes)
        from mbie.patterns import _load_corpus_decisions
        from mbie.outcome import HORIZONS

        corpus_loaded = _load_corpus_decisions(
            index, days, options["option_type"], HORIZONS, interval,
        )
        corpus = corpus_loaded.get("corpus") or []
        outcome_rows = [
            dict(m.get("outcome") or {}, horizon=m.get("horizon"),
                 day=m.get("day"), sample_id=m.get("sample_id"))
            for m in corpus
        ]
        expectancy = compute_expectancy_from_outcomes(
            outcome_rows, return_detail=True,
        )
        decay = check_pattern_decay({}, len(corpus))
        artifact["stages"]["monitoring"] = {
            "corpus_members": len(corpus),
            "outcome_rows": len(outcome_rows),
            "expectancy": expectancy.get("expectancy"),
            "usable": expectancy.get("usable"),
            "wins": expectancy.get("wins"),
            "losses": expectancy.get("losses"),
            "timeouts": expectancy.get("timeouts"),
            "excluded_counts": expectancy.get("excluded_counts"),
            "excluded": (expectancy.get("excluded") or [])[:20],
            "expectancy_note": expectancy.get("note"),
            "data_gaps": corpus_loaded.get("gaps") or [],
            "pattern_decay_detail": decay.get("detail"),
        }
        self.stdout.write(
            f"  P6+MON corpus={len(corpus)} expectancy={expectancy.get('expectancy')} "
            f"usable={expectancy.get('usable')} "
            f"excluded={sum((expectancy.get('excluded_counts') or {}).values())}"
        )

        # ── split validation over the requested days ────────────────────
        #
        # ``mbie.validation`` was the ninth unwired engine.  A chronological
        # split is reported with its purge/embargo verdict so the artifact says
        # whether the train/val/test boundary is actually clean.
        from mbie.validation import split_chronological, validate_split

        try:
            train, val, test = split_chronological(days)
            split_error = None
        except ValueError as exc:
            train, val, test = [], [], []
            split_error = str(exc)
        if split_error or not (train and val and test):
            verdict = {
                "status": "INSUFFICIENT_DAYS",
                "detail": (
                    split_error
                    or (
                        f"Chronological split needs at least 3 days for a "
                        f"non-empty train/val/test split; {len(days)} supplied "
                        f"(train={len(train)}, val={len(val)}, test={len(test)})."
                    )
                ),
            }
        else:
            verdict = validate_split(train, val, test)
        artifact["stages"]["validation"] = {
            "train_days": train,
            "val_days": val,
            "test_days": test,
            "verdict": verdict,
        }
        self.stdout.write(
            f"  SPLIT  train={len(train)} val={len(val)} test={len(test)} "
            f"{verdict.get('status')}"
        )

        # ── P10 (optional): robustness on the same days ─────────────────
        if options["robustness"]:
            from mbie.robustness import (
                regime_variation, slippage_sensitivity, time_period_variation,
                transaction_cost_sensitivity,
            )

            artifact["stages"]["robustness"] = {
                "transaction_cost": [
                    e.to_dict() for e in transaction_cost_sensitivity(index, days, bps_range=(0, 5))
                ],
                "slippage": [e.to_dict() for e in slippage_sensitivity(index, days)],
                "regime": [e.to_dict() for e in regime_variation(index, days)],
                "time_period": [e.to_dict() for e in time_period_variation(index)],
            }
            self.stdout.write("  P10    robustness experiments recorded")

        # ── P12 (optional): meta-label the latest signal ────────────────
        if options["meta_label"]:
            from mbie.meta_labeling import evaluate_signal
            from mbie.shadow import _resolve_latest_signal, _signal_context

            signal = _resolve_latest_signal(index)
            if signal is None:
                artifact["stages"]["meta_labeling"] = {
                    "status": "NO_SIGNAL",
                    "note": f"No {index} signal recorded; nothing to meta-label.",
                }
            else:
                existing, market_state = _signal_context(signal)
                decision = evaluate_signal(index, existing, market_state=market_state)
                artifact["stages"]["meta_labeling"] = {
                    "status": "OK",
                    "signal_id": signal.pk,
                    "signal_time": signal.generated_at.isoformat(),
                    "market_state": market_state,
                    "MBIE_decision": decision.get("MBIE_decision"),
                    "confidence": decision.get("confidence"),
                    "sample_size": decision.get("sample_size"),
                    # Corrected expectancy (F-8): gross mean return per trade,
                    # plus the after-cost figure.  The unit and the bucket
                    # breakdown travel with them so the artifact cannot be read
                    # as a bare, unit-less number.
                    "expectancy": decision.get("expectancy"),
                    "expectancy_unit": (decision.get("expectancy_detail")
                                        or {}).get("unit"),
                    "expectancy_net": decision.get("expectancy_net"),
                    "expectancy_net_unit": (decision.get("expectancy_net_detail")
                                            or {}).get("unit"),
                    "expectancy_buckets": {
                        k: {"n": v.get("n"),
                            "probability": v.get("probability"),
                            "avg_pct": v.get("avg_pct"),
                            "contribution_pct": v.get("contribution_pct")}
                        for k, v in ((decision.get("expectancy_detail")
                                      or {}).get("buckets") or {}).items()},
                    "invalidation": decision.get("invalidation"),
                    "corpus_days": decision.get("corpus_days"),
                    "usable_members": decision.get("usable_members"),
                }
                self.stdout.write(
                    f"  P12    {decision.get('MBIE_decision')} "
                    f"sample={decision.get('sample_size')} "
                    f"expectancy={decision.get('expectancy')}% gross "
                    f"net={decision.get('expectancy_net')}% "
                    f"(n={(decision.get('expectancy_detail') or {}).get('n_usable')})"
                )

        artifact["elapsed_seconds"] = round(time.time() - started, 2)
        self.stdout.write(f"  done in {artifact['elapsed_seconds']}s")

        rendered = json.dumps(artifact, indent=options["indent"], default=str)
        if options["stdout_only"]:
            self.stdout.write(rendered)
            return

        out_dir = options["out_dir"]
        os.makedirs(out_dir, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = os.path.join(out_dir, f"mbie_research_{index}_{stamp}.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(rendered)
        self.stdout.write(self.style.SUCCESS(f"artifact written: {path}"))
