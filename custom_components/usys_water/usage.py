"""Water use calculated from meter readings. Independent of Home Assistant.

Readings are cumulative, so use between two moments is the difference of two
states. Missing hours in between do not matter.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from itertools import pairwise
from typing import Any

ZERO = Decimal(0)


def _midnight(day: date, tz: tzinfo) -> datetime:
    return datetime.combine(day, time(), tz).astimezone(UTC)


def last_complete_day(readings: Mapping[datetime, Decimal], tz: tzinfo) -> tuple[date, Decimal] | None:
    """Latest local day with a reading at both midnights, and its use in m3."""
    if not readings:
        return None
    first = min(readings)
    day = max(readings).astimezone(tz).date() - timedelta(days=1)
    while (start := _midnight(day, tz)) >= first:
        end = _midnight(day + timedelta(days=1), tz)
        if start in readings and end in readings:
            # The portal sometimes corrects a state down by a litre.
            return day, max(readings[end] - readings[start], ZERO)
        day -= timedelta(days=1)
    return None


def month_to_date(readings: Mapping[datetime, Decimal], tz: tzinfo) -> tuple[datetime, Decimal] | None:
    """Use in m3 in the month of the latest reading, and the moment it is counted from.

    Normally that is the start of the month. It is later for a meter installed during
    the month, and slightly earlier if the reading at midnight is missing.
    """
    if not readings:
        return None
    last = max(readings)
    # A reading at exactly midnight closes the previous month.
    month = (last - timedelta(microseconds=1)).astimezone(tz).date().replace(day=1)
    start = _midnight(month, tz)
    since = max((when for when in readings if when <= start), default=min(readings))
    return since, max(readings[last] - readings[since], ZERO)


def lowest_hour(readings: Mapping[datetime, Decimal], hours: int) -> Decimal | None:
    """Lowest hourly use in m3 in the given number of hours before the latest full hour.

    None if any reading in that time is missing: the missing hour might have been without use.
    """
    full = [when for when in readings if not (when.minute or when.second or when.microsecond)]
    if not full:
        return None
    last = max(full)
    states = [readings.get(last - timedelta(hours=h)) for h in range(hours + 1)]
    if None in states:
        return None
    # A small correction down counts as an hour without use.
    return max(min(newer - older for newer, older in pairwise(states)), ZERO)


def highest_recent_day(readings: Mapping[datetime, Decimal], tz: tzinfo) -> tuple[date, Decimal] | None:
    """The higher use in m3 of the last complete local day and the unfinished day after it.

    None if a midnight reading needed for that is missing.
    """
    if not readings:
        return None
    last = max(readings)
    # A reading at exactly midnight completes the previous day.
    day = (last - timedelta(microseconds=1)).astimezone(tz).date()
    if (start := readings.get(_midnight(day, tz))) is None:
        return None
    current = day, max(readings[last] - start, ZERO)
    if last == _midnight(day + timedelta(days=1), tz):
        return current
    previous = day - timedelta(days=1)
    if (before := readings.get(_midnight(previous, tz))) is None:
        return None
    return max((previous, max(start - before, ZERO)), current, key=lambda item: item[1])


def _valid_since(change: Mapping[str, Any]) -> datetime:
    return datetime.fromisoformat(change["from"]) if change["from"] else datetime.min.replace(tzinfo=UTC)


def current_price(prices: Sequence[Mapping[str, Any]], now: datetime) -> float | None:
    """The price valid now. Changes planned for later do not count."""
    return next((item["price"] for item in reversed(prices) if _valid_since(item) <= now), None)


def updated_prices(
    prices: Sequence[Mapping[str, Any]], price: float | None, now: datetime,
    valid_from: datetime | None = None,
) -> list[dict[str, Any]]:
    """Price history after the user enters a price. Without a price it is forgotten.

    With valid_from, the price replaces all changes from then on. Without it, the price
    applies from now until the next planned change. The first price always covers all
    older use, so its date does not matter.
    """
    if price is None:
        return []
    if not prices:
        return [{"from": None, "price": price}]
    if valid_from is None and current_price(prices, now) == price:
        return [dict(item) for item in prices]
    start = (valid_from or now).astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    result = [dict(item) for item in prices if _valid_since(item) < start]
    replaced = any(_valid_since(item) == start for item in prices)
    if valid_from and not replaced and len(result) > 1 and result[-1]["price"] == price:
        result.pop()  # The same change, moved to a later day.
    if result[-1]["price"] != price:
        result.append({"from": start.isoformat(), "price": price})
    if valid_from is None:
        later = [dict(item) for item in prices if _valid_since(item) > start]
        if later and later[0]["price"] == price:
            later.pop(0)  # Already valid by then.
        result += later
    return result


def running_costs(
    totals: Iterable[tuple[datetime, float]], prices: Sequence[Mapping[str, Any]]
) -> dict[datetime, float]:
    """Total cost at the end of each hour, from the start of the hour and total use in m3.

    Totals must be in order of time.
    """
    changes = [(datetime.fromisoformat(item["from"]), item["price"]) for item in prices[1:]]
    price, cost, previous = prices[0]["price"], 0.0, None
    result = {}
    for start, total in totals:
        while changes and changes[0][0] <= start:
            price = changes.pop(0)[1]
        if previous is not None:
            cost += (total - previous) * price
        previous = total
        result[start] = round(cost, 6)
    return result
