"""Pure timestamp helpers shared by cache readers; no provider or cache calls."""
from datetime import datetime, timedelta, timezone
import math

IST = timezone(timedelta(hours=5, minutes=30))


def payload_age(payload, refresh_age=None, *, now=None):
    """Never make an old payload fresh by refreshing its enclosing cache key.

    ISO observed_at is authoritative. Legacy HH:MM:SS stamps are interpreted
    in IST on the observation date; future/invalid timestamps fail closed.
    A legacy payload without a timestamp retains only its known refresh age.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=IST)
    ages = []
    if refresh_age is not None:
        try:
            age = float(refresh_age)
            if not math.isfinite(age) or age < 0:
                return float('inf')
            ages.append(age)
        except (ValueError, TypeError):
            return float('inf')
    stamp = (payload or {}).get('observed_at') or (payload or {}).get('ts')
    if stamp:
        try:
            if isinstance(stamp, datetime):
                observed = stamp
            elif len(str(stamp)) == 8:
                observed = datetime.combine(now.astimezone(IST).date(),
                                            datetime.strptime(stamp, '%H:%M:%S').time(), IST)
            else:
                observed = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=IST)
            age = (now - observed).total_seconds()
            if age < 0:
                return float('inf')
            ages.append(age)
        except (TypeError, ValueError, OverflowError):
            return float('inf')
    return max(ages) if ages else None
