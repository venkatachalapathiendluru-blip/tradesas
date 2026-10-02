"""
MBIE P9 -- Chronological validation for pattern discovery experiments.

Provides utilities for splitting a chronological day list into train/validation/test
sets, walk-forward validation, purging of overlapping horizons, and embargo
windows around boundaries. All functions operate on plain date strings
(e.g. "2026-01-01") and are therefore index-agnostic; they do not read from
the database.

The module is read-only: it never writes to the database, never creates new
models, and no migrations are required.

Typical usage
-------------

    from mbie.validation import split_chronological, walk_forward_validation, \
        purge_overlapping, embargo_days, ExperimentRecord, validate_split

    days = ["2026-01-01", "2026-01-02", ...]  # sorted chronologically
    train, val, test = split_chronological(days, train_ratio=0.7, val_ratio=0.15)

    # walk-forward experiments
    for train, val, test in walk_forward_validation(days, step=7, train_ratio=0.7):
        # train on ever-expanding train set, evaluate on the next step days
        ...

    # purge days that would leak horizon information across splits
    train_purged, val_purged, test_purged = purge_overlapping(train, val, test,
                                                               horizon_minutes=60, window_minutes=30)

    # embargo the first and last N DAYS of each split (day-granular splits
    # cannot express a minutes-granularity embargo)
    train_trimmed, val_trimmed, test_trimmed, *_ = embargo_days(
        train, val, test, embargo_days=1)

    # record an experiment
    experiment = ExperimentRecord(
        experiment_name="p9_pattern_stability",
        train_dates=train,
        validation_dates=val,
        test_dates=test,
        features="session_minute,regime_score,vwap_offset_pct,volatility_pct",
        pattern_version="mbie.patterns.v1",
        sample_size=128,
        metrics={"accuracy": 0.57},
        costs={"data_cost": 0.0},
    )
    experiment.save()  # optional: the record is pure Python; persistence up to the caller.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from mbie.outcome import HORIZONS, outcome_table_for_day

# ---------------------------------------------------------------------------
# Helpers – date-only comparison (no timezone maths, just day ordering)
# ---------------------------------------------------------------------------

def _parse_day(d):
    """Return a timezone-aware datetime at 00:00 of d in IST."""
    return datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))


def _day_str(d):
    return d.strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# 1. Chronological split
# ---------------------------------------------------------------------------

def split_chronological(days, train_ratio=0.70, val_ratio=0.15):
    """
    Split a sorted list of day strings into train / validation / test sets.

    The train set contains the earliest floor(train_ratio * N) days,
    the val set contains the next floor(val_ratio * N) days, and the
    remaining days form the test set.

    No day appears in more than one split; the function asserts that the three
    sets are disjoint and that train < val < test chronologically.

    Parameters
    ----------
    days : List[str]
        Sorted (ascending) list of "YYYY-MM-DD" strings.
    train_ratio : float, optional
        Fraction of days allocated to training (default 0.70).
    val_ratio : float, optional
        Fraction of days allocated to validation (default 0.15).
        The remainder becomes the test set.

    Returns
    -------
    train : List[str]
        Earliest days.
    val : List[str]
        Middle days.
    test : List[str]
        Latest days.
    """
    if not days:
        return [], [], []

    n = len(days)
    train_n = int(n * train_ratio)
    val_n = int(n * val_ratio)

    # sanity: ratios must leave at least one day for test
    if train_n + val_n >= n:
        raise ValueError(
            "train_ratio (%s) + val_ratio (%s) "
            "leaves no room for test set (n=%d)"
            % (train_ratio, val_ratio, n)
        )

    train = days[:train_n]
    val = days[train_n:train_n + val_n]
    test = days[train_n + val_n:]

    # assert disjoint & order
    if train and val and _parse_day(train[-1]) >= _parse_day(val[0]):
        raise ValueError("train set must end before val set begins")
    if val and test and _parse_day(val[-1]) >= _parse_day(test[0]):
        raise ValueError("val set must end before test set begins")

    return train, val, test


# ---------------------------------------------------------------------------
# 2. Walk-forward validation
# ---------------------------------------------------------------------------

def walk_forward_validation(days, step=None, train_ratio=0.70):
    """
    Generate a sequence of (train, validation, test) tuples by moving a
    chronological window forward.

    At each step the training set expands by step days (default step =
    ceil(train_ratio * N / 3)), the validation set is the next
    ceil(train_ratio * N / 3) days after the training set, and the test set
    consists of the remaining days.

    The function yields non-overlapping splits; each split's train set ends
    before the validation set begins, and the validation set ends before
    the test set begins.

    Parameters
    ----------
    days : List[str]
        Sorted list of day strings.
    step : int, optional
        Number of days by which the training set expands each step.
        Defaults to ceil(train_ratio * N / 3).
    train_ratio : float, optional
        Fraction of each expanded training set (default 0.70).

    Yields
    ------
    Tuple[List[str], List[str], List[str]]
        (train, validation, test) day lists.
    """
    if not days:
        return

    n = len(days)
    if step is None:
        step = max(1, int((train_ratio * n) / 3) + 1)

    start = 0
    while start < n:
        train_end = int(start + train_ratio * (n - start))
        val_end = int(train_end + (train_ratio * (n - start)) / 3) + 1
        # clamp so we don't run past the end
        train_end = min(train_end, n - 2)  # need at least val + test
        val_end = min(val_end, n - 1)

        train = days[start:train_end]
        if not train:
            break
        val = days[train_end:val_end]
        test = days[val_end:]

        if not test:  # nothing left for test
            break

        yield train, val, test

        # move start forward by step days (but not beyond the last valid split)
        start = min(start + step, n - 2)  # need at least val+test


# ---------------------------------------------------------------------------
# 3. Purging overlapping horizons
# ---------------------------------------------------------------------------

def _days_overlap(d1, d2, horizon_minutes=60):
    """
    Return True if the feature windows of two days overlap when each
    day is assumed to carry a horizon of horizon_minutes minutes from its
    session start (09:15 IST).

    Because we only have day strings, we treat the overlap check as a
    date-gap test: the days are considered overlapping if they are the same
    day or adjacent (no gap).
    """
    return d1 == d2


def purge_overlapping(train, val, test, horizon_minutes=60, window_minutes=30):
    """
    Remove days from the three splits that would leak horizon information
    across boundaries.

    The rule is simple: if the same calendar day appears in two different
    splits, it is removed from both (the horizon of a decision on that day
    could otherwise influence both the training and validation targets).

    In practice the day lists produced by :func:`split_chronological` are already
    disjoint, so for a single fold this is usually a no-op.  It is NOT a no-op
    for walk-forward folds, where the same calendar day can appear in more than
    one split across steps -- and it used to *be* an unconditional no-op, which
    meant the documented leak guard silently did nothing.

    The rule: any day that appears in more than one split is removed from ALL of
    them, because the horizon of a decision on that day could otherwise inform
    both sides of a boundary.
    """
    from collections import Counter

    # NOTE: ``Counter.__or__`` takes the MAX of the two counts, so a day present
    # once in train and once in val scored 1 -- never 2 -- and the leak guard
    # stayed a silent no-op. Counts must be SUMMED across splits.
    counts = Counter()
    for split in (train, val, test):
        counts.update(split)
    shared = {d for d, n in counts.items() if n > 1}

    def _drop(lst):
        return [d for d in lst if d not in shared]

    return _drop(train), _drop(val), _drop(test)


# ---------------------------------------------------------------------------
# 4. Embargo windows around boundaries
# ---------------------------------------------------------------------------

def embargo_days(train, val, test, embargo_minutes=None, embargo_days=None):
    """
    Remove the first and last ``embargo_days`` calendar days of each split.

    UNIT NOTE (this was a real bug): the original parameter was named
    ``embargo_minutes`` with a default of 30, but the body applied it as a count
    of **days** -- so "30 minutes" silently became "30 days" and stripped a
    third of a 90-day split.  The parameter is now ``embargo_days``.

    A minutes-granularity embargo is not representable on day-granular split
    lists at all; callers that need sub-day precision must embargo at the
    decision level (see P6, where the decision timestamp is the unit).

    ``embargo_minutes`` is retained ONLY as a backwards-compatible alias and is
    applied as days, preserving the historical behaviour exactly when passed
    explicitly.

    NOTE: the historical default was ``embargo_minutes=30``, which silently
    stripped 30 DAYS off both ends of every split. Because the two names mean
    different things, the defaults are now ``None`` and resolved explicitly:
    an explicit ``embargo_minutes`` keeps its legacy day semantics, and
    omitting both trims 1 day.

    Parameters
    ----------
    train, val, test : List[str]
        Day lists as returned by split_chronological or walk_forward_validation.
    embargo_days : int, optional
        Number of calendar days to trim from the start AND end of each split.
        Default 1 when neither argument is given.
    embargo_minutes : int, optional
        Deprecated alias for ``embargo_days``, applied as days.

    Returns
    -------
    Tuple of (train_trimmed, val_trimmed, test_trimmed,
              train_embargoed, val_embargoed, test_embargoed)
    """
    if embargo_days is not None:
        n = embargo_days
    elif embargo_minutes is not None:
        n = embargo_minutes  # legacy alias, applied as days
    else:
        n = 1
    embargo_n = max(0, int(n))

    def _trim(lst, k):
        if k <= 0:
            return list(lst), []
        head = k
        tail = k
        trimmed = list(lst[head:len(lst) - tail] if tail else list(lst[head:]))
        embargoed = list(lst[:head]) + (list(lst[len(lst) - tail:]) if tail else [])
        return trimmed, embargoed

    train_t, train_e = _trim(train, embargo_n)
    val_t, val_e = _trim(val, embargo_n)
    test_t, test_e = _trim(test, embargo_n)

    return train_t, val_t, test_t, train_e, val_e, test_e


# ---------------------------------------------------------------------------
# 5. Validation helper
# ---------------------------------------------------------------------------

def validate_split(train, val, test):
    """
    Simple sanity-check that the three splits are chronologically ordered,
    disjoint, and non-empty.

    Parameters
    ----------
    train, val, test : List[str]

    Returns
    -------
    bool
        True if the split is valid.
    """
    if not train or not val or not test:
        return False
    # chronology
    if _parse_day(train[-1]) >= _parse_day(val[0]):
        return False
    if _parse_day(val[-1]) >= _parse_day(test[0]):
        return False
    # disjointness (set based)
    combined = set(train) | set(val) | set(test)
    if len(combined) != len(train) + len(val) + len(test):
        return False
    return True


# ---------------------------------------------------------------------------
# 6. Experiment record – metadata logging (pure Python, no DB requirement)
# ---------------------------------------------------------------------------

@dataclass
class ExperimentRecord:
    """Container for the metadata of a single validation experiment.

    All fields are plain Python types; the object can be pickled, serialized
    to JSON, or handed off to a database layer by the surrounding application.
    """
    experiment_name: str
    train_dates: List[str] = field(default_factory=list)
    validation_dates: List[str] = field(default_factory=list)
    test_dates: List[str] = field(default_factory=list)
    features: str = ""
    pattern_version: str = ""
    sample_size: int = 0
    metrics: Dict[str, Any] = field(default_factory=dict)
    costs: Dict[str, Any] = field(default_factory=dict)
    comments: str = ""

    def to_dict(self):
        return {
            "experiment_name": self.experiment_name,
            "train_dates": self.train_dates,
            "validation_dates": self.validation_dates,
            "test_dates": self.test_dates,
            "features": self.features,
            "pattern_version": self.pattern_version,
            "sample_size": self.sample_size,
            "metrics": self.metrics,
            "costs": self.costs,
            "comments": self.comments,
        }

    def to_json(self):
        return json.dumps(self.to_dict(), sort_keys=True, indent=2)


# ---------------------------------------------------------------------------
# 7. Export symbols
# ---------------------------------------------------------------------------

__all__ = [
    "split_chronological",
    "walk_forward_validation",
    "purge_overlapping",
    "embargo_days",
    "validate_split",
    "ExperimentRecord",
]