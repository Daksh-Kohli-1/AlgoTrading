"""NSE equity trading holidays. 2027: circular NSE/CMTR/78111 dated 22 Dec 2026.
Add each new year's list. NSE can add holidays at short notice, so check its website."""
from datetime import date, timedelta

HOLIDAYS = {date.fromisoformat(d) for d in """
2026-12-25
2027-01-26 2027-03-10 2027-03-22 2027-03-26 2027-04-14
2027-04-15 2027-04-19 2027-05-17 2027-06-16 2027-10-29
""".split()}
LAST_YEAR = max(d.year for d in HOLIDAYS)


def trading_day(day):
    """False for weekends, holidays and years with no holiday list."""
    return day.weekday() < 5 and day not in HOLIDAYS and day.year <= LAST_YEAR


def next_trading_day(day):
    """First trading day after `day`, or None if it is beyond the holiday list."""
    for i in range(1, 15):
        nxt = day + timedelta(days=i)
        if trading_day(nxt):
            return nxt


def upcoming(day, count=None):
    """Weekday holidays from `day` on."""
    return sorted(d for d in HOLIDAYS if d >= day)[:count]
