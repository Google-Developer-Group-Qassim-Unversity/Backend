"""The days a booking is on, as plain lists of dates.

A booking is a set of days (``event_requests.dates``). Most are in a row and some are not ("Sunday and
Tuesday"), so a first and a last day never say the whole of it: ask here.
"""

from collections.abc import Iterable, Sequence
from datetime import date, timedelta


def ordered(days: Iterable[date]) -> list[date]:
    return sorted(set(days))


def between(first: date, last: date) -> list[date]:
    """Every date from ``first`` to ``last``."""
    return [first + timedelta(days=offset) for offset in range((last - first).days + 1)]


def runs(days: Sequence[date]) -> list[tuple[date, date]]:
    """The days as stretches in a row, each its first and last day."""
    found: list[tuple[date, date]] = []
    for day in ordered(days):
        if found and (day - found[-1][1]).days == 1:
            found[-1] = (found[-1][0], day)
        else:
            found.append((day, day))
    return found


def apart(days: Sequence[date] | None) -> bool:
    """Whether there is a free day somewhere between these."""
    return len(runs(days or [])) > 1


def moved(current: Sequence[date] | None, first: date, last: date) -> list[date]:
    """The days meant by a client that only knows a first and a last day.

    The same two are the same days, and a move of both by the same amount moves every day with them.
    Anything else is every date from one to the other.
    """
    if current:
        by = first - current[0]
        if last - current[-1] == by:
            return [day + by for day in current]
    return between(first, last)


def iso(days: Sequence[date] | None) -> list[str] | None:
    return [day.isoformat() for day in days] if days else None


def ends(days: Sequence[date] | None) -> list[str | None]:
    return [days[0].isoformat(), days[-1].isoformat()] if days else [None, None]


def details(days: Sequence[date] | None) -> dict:
    """Days as history and notifications keep them: the first and last, and each one when they are apart."""
    first, last = ends(days)
    return {"start_date": first, "end_date": last} | ({"dates": iso(days)} if apart(days) else {})


def move_details(old: Sequence[date] | None, new: Sequence[date] | None) -> dict:
    """A move as history keeps it: ``from`` and ``to`` as first and last, and each day when either side is apart."""
    details = {"from": ends(old), "to": ends(new)}
    return details | ({"from_dates": iso(old), "to_dates": iso(new)} if apart(old) or apart(new) else {})


def changes(old: Sequence[date] | None, new: Sequence[date] | None) -> list[dict]:
    """A move as ``{"field", "from", "to"}`` entries: either end that moved, then ``dates`` when a side is apart."""
    if list(old or []) == list(new or []):
        return []
    fields = zip(("start_date", "end_date"), ends(old), ends(new), strict=True)
    found: list[dict] = [{"field": field, "from": was, "to": now} for field, was, now in fields if was != now]
    if apart(old) or apart(new):
        found.append({"field": "dates", "from": iso(old), "to": iso(new)})
    return found
