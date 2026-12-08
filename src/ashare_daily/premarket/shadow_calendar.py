"""Trading sessions and local market times shared by the frozen shadow studies."""
from datetime import date, datetime, time, timedelta

from .contracts import SHANGHAI


def sessions(calendar):
    """The caller supplies the exchange calendar already verified for this job."""
    if not isinstance(calendar, dict) or not calendar or len(calendar) > 3660:
        raise ValueError('calendar_incomplete')
    try:
        days = sorted(calendar)
        parsed = [date.fromisoformat(day) for day in days]
        valid = all(d.isoformat() == day and type(calendar[day]) is bool for day, d in zip(days, parsed))
    except (ValueError, TypeError):
        raise ValueError('calendar_incomplete') from None
    if not valid or any(b - a != timedelta(days=1) for a, b in zip(parsed, parsed[1:])):
        raise ValueError('calendar_incomplete')
    return [day for day in days if calendar[day]]


def session_time(day, hour, minute=0):
    return datetime.combine(date.fromisoformat(day), time(hour, minute), SHANGHAI)
