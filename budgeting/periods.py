"""Pay periods.

A period has a start date and an optional explicit end date. Without an end date it runs until
the day before the next period starts (or stays open if it is the latest). Periods never
overlap; gaps between them are allowed when an end date is set.
"""

from bisect import bisect_right
from datetime import date, timedelta


def ranges(items):
    """[(start, effective_end_or_None), ...] sorted by start, for items of (start, end_or_None)."""
    s = sorted(items)
    out = []
    for i, (start, end) in enumerate(s):
        if end is None and i + 1 < len(s):
            end = s[i + 1][0] - timedelta(days=1)
        out.append((start, end))
    return out


def index_for_date(rng, day):
    """Index into ranges() of the period containing `day`, or None (before the first period or in a gap)."""
    i = bisect_right([r[0] for r in rng], day) - 1
    if i < 0:
        return None
    end = rng[i][1]
    return i if end is None or day <= end else None


def validate(others, start, end=None):
    """Check a new or changed period against the other periods (items of (start, end_or_None)).

    Returns an error message, or None if the period fits without overlapping.
    """
    if end is not None and end < start:
        return "The end date can't be before the start date."
    if any(s == start for s, _ in others):
        return f"A period already starts on {start:%d %b %Y}."
    before = [(s, e) for s, e in others if s < start]
    after = sorted(s for s, _ in others if s > start)
    if before:
        prev_start, prev_end = max(before)
        if prev_end is not None and prev_end >= start:
            return (f"This overlaps the period {prev_start:%d %b %Y} – {prev_end:%d %b %Y}. "
                    f"Start after {prev_end:%d %b %Y}, or change that period's end date first.")
    if after and end is not None and end >= after[0]:
        return (f"The end date must be before the next period starts ({after[0]:%d %b %Y}). "
                f"Change that period's start date first if you need a longer period.")
    return None


def current_index(rng, today=None):
    """Period containing today; otherwise the latest one that started before today; otherwise the first."""
    if not rng:
        return None
    today = today or date.today()
    i = index_for_date(rng, today)
    if i is not None:
        return i
    started = [k for k, (s, _) in enumerate(rng) if s <= today]
    return started[-1] if started else 0


def day_info(start, end, today=None):
    """Day counts for a period (both ends counted).

    Returns {"days": total or None for an open period, "elapsed": days from start up to today
    (within the period), "day": today's day number if today is inside the period, "left": days
    remaining after today (None for an open period)}.
    """
    today = today or date.today()
    days = (end - start).days + 1 if end else None
    inside = start <= today and (end is None or today <= end)
    if today < start:
        elapsed = 0
    elif end and today > end:
        elapsed = days
    else:
        elapsed = (today - start).days + 1
    return {"days": days, "elapsed": elapsed, "day": elapsed if inside else None,
            "left": (end - today).days if inside and end else None}


# ---------------------------------------------------------------- months (feature 010)

import calendar


def add_months(ym, k):
    """'2026-11' + 3 -> '2027-02'."""
    y, m = int(ym[:4]), int(ym[5:7])
    t = y * 12 + (m - 1) + k
    return f"{t // 12:04d}-{t % 12 + 1:02d}"


def month_of(day):
    return f"{day.year:04d}-{day.month:02d}"


def _month_diff(a, b):
    return (int(a[:4]) * 12 + int(a[5:7])) - (int(b[:4]) * 12 + int(b[5:7]))


def nominal_end(start):
    """start + 1 month - 1 day (the day is clamped, so 31 Jan -> 28/29 Feb - 1 day)."""
    y, m = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    return date(y, m, min(start.day, calendar.monthrange(y, m)[1])) - timedelta(days=1)


def period_months(rng, today):
    """For each period in ranges(), the months it belongs to (feature 010 FR-001).

    A closed period belongs to the calendar month of its end date. The open latest period belongs
    to every month from month(nominal_end(start)) through today's month. When periods share a
    month, the later period wins.
    """
    owner = {}
    for i, (start, end) in enumerate(rng):
        if end is None:
            first = month_of(nominal_end(start))
            span = max(0, _month_diff(month_of(today), first))
            months = [add_months(first, k) for k in range(span + 1)]
        else:
            months = [month_of(end)]
        for m in months:
            owner[m] = i
    out = [[] for _ in rng]
    for m, i in sorted(owner.items()):
        out[i].append(m)
    return out


def month_index(rng, today):
    """{'YYYY-MM': period index} for every month that belongs to a period."""
    return {m: i for i, months in enumerate(period_months(rng, today)) for m in months}


def date_month(rng, day, today, months=None):
    """The budget month a date belongs to (feature 010 FR-002)."""
    i = index_for_date(rng, day)
    cal = month_of(day)
    if i is None:
        return cal
    covered = (months if months is not None else period_months(rng, today))[i]
    if not covered or cal in covered:
        return cal
    return min(covered, key=lambda m: (abs(_month_diff(m, cal)), -_month_diff(m, cal)))
