"""Validate persisted automatic entry requests without selecting a new trade."""
from datetime import timedelta

from django.utils import timezone


class InvalidSignalEntry(ValueError):
    pass


def validate_signal_entry(signal, *, source, index, strike, side, now=None, ltp=None):
    now = now or timezone.now()
    if (signal.strategy_source, signal.index, signal.strike, signal.direction) != (
        source, index, strike, side
    ):
        raise InvalidSignalEntry("Signal identity does not match the requested entry.")
    if signal.outcome != 'PENDING':
        raise InvalidSignalEntry("Signal is already resolved.")
    if timezone.localdate(signal.generated_at) != timezone.localdate(now):
        raise InvalidSignalEntry("Signal is not from today's session.")
    if signal.generated_at > now:
        raise InvalidSignalEntry("Signal timestamp is in the future.")
    if signal.valid_until and now >= signal.valid_until:
        raise InvalidSignalEntry("Signal entry window has expired.")
    if signal.signal_type == 'SCALP' and now - signal.generated_at >= timedelta(minutes=15):
        raise InvalidSignalEntry("Scalp entry window has expired.")
    if ltp is not None and not signal.entry_lo <= ltp <= signal.entry_hi:
        raise InvalidSignalEntry("Current premium is outside the signal entry zone.")
