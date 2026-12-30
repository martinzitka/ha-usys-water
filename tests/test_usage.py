"""Daily and monthly use, including time changes and gaps."""
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from usage import (
    current_price,
    highest_recent_day,
    last_complete_day,
    lowest_hour,
    month_to_date,
    running_costs,
    updated_prices,
)

try:
    PRAGUE = ZoneInfo("Europe/Prague")
except Exception:
    pytest.skip("no time zone data", allow_module_level=True)


def readings(start, hours, step="0.010", skip=()):
    return {start + timedelta(hours=h): 5 + h * Decimal(step) for h in range(hours + 1) if h not in skip}


def test_winter_day():
    # Midnight in Prague is 23:00 UTC in winter.
    data = readings(datetime(2026, 12, 1, 20, tzinfo=UTC), 30)
    assert last_complete_day(data, PRAGUE) == (date(2026, 12, 2), Decimal("0.240"))


@pytest.mark.parametrize(("day", "hours"), [((2026, 3, 29), 23), ((2026, 10, 25), 25)])
def test_days_with_a_time_change(day, hours):
    data = readings(datetime(*day, tzinfo=UTC) - timedelta(days=1), 60)
    result = {date(*day): Decimal(hours) / 100}
    cut = {t: v for t, v in data.items() if t <= datetime(*day, 23, tzinfo=UTC)}
    assert dict([last_complete_day(cut, PRAGUE)]) == result


def test_day_ends_with_the_midnight_reading():
    start = datetime(2026, 11, 30, 23, tzinfo=UTC)
    assert last_complete_day(readings(start, 23), PRAGUE) is None
    assert last_complete_day(readings(start, 24), PRAGUE)[0] == date(2026, 12, 1)


def test_gaps():
    start = datetime(2026, 11, 30, 23, tzinfo=UTC)
    # Hours missing within the day do not matter, a missing midnight does.
    assert last_complete_day(readings(start, 50, skip=(30, 31)), PRAGUE)[0] == date(2026, 12, 2)
    assert last_complete_day(readings(start, 50, skip=(48,)), PRAGUE)[0] == date(2026, 12, 1)
    assert last_complete_day({}, PRAGUE) is None is month_to_date({}, PRAGUE)


def test_small_correction_is_not_negative():
    start = datetime(2026, 11, 30, 23, tzinfo=UTC)
    assert last_complete_day(readings(start, 24, step="-0.00004"), PRAGUE)[1] == 0


def test_month():
    start = datetime(2026, 11, 28, 23, tzinfo=UTC)
    midnight = datetime(2026, 11, 30, 23, tzinfo=UTC)
    assert month_to_date(readings(start, 58), PRAGUE) == (midnight, Decimal("0.100"))
    # The midnight reading still belongs to November.
    since, use = month_to_date(readings(start, 48), PRAGUE)
    assert (since, use) == (start, Decimal("0.480"))
    # Midnight missing: count from the reading before it.
    assert month_to_date(readings(start, 58, skip=(48,)), PRAGUE)[0] == midnight - timedelta(hours=1)


def test_meter_installed_during_the_month():
    start = datetime(2026, 12, 10, 8, tzinfo=UTC)
    assert month_to_date(readings(start, 10), PRAGUE) == (start, Decimal("0.100"))


def from_hourly(use, start=datetime(2026, 12, 1, 8, tzinfo=UTC)):
    """Readings from litres used in each hour."""
    states = [Decimal(5)]
    for litres in use:
        states.append(states[-1] + Decimal(str(litres)) / 1000)
    return {start + timedelta(hours=h): state for h, state in enumerate(states)}


@pytest.mark.parametrize(("use", "lowest"), [
    ([3] * 24, "0.003"),
    ([3] * 23 + [0], "0"),
    ([0] + [3] * 23, "0"),
    ([0] + [3] * 24, "0.003"),  # The hour without use is before the window.
    ([0] * 24, "0"),
    ([3] * 23 + [-1], "0"),
    ([3] * 23 + [0.4], "0.0004"),
])
def test_lowest_hour(use, lowest):
    assert lowest_hour(from_hourly(use), 24) == Decimal(lowest)


def test_lowest_hour_needs_every_reading():
    data = from_hourly([3] * 24)
    assert lowest_hour({}, 24) is None
    assert lowest_hour(data, 25) is None
    for missing in (min(data), min(data) + timedelta(hours=7)):
        assert lowest_hour({t: v for t, v in data.items() if t != missing}, 24) is None


def test_lowest_hour_ignores_a_reading_within_an_hour():
    data = from_hourly([3] * 24)
    data[max(data) + timedelta(minutes=20)] = max(data.values())
    assert lowest_hour(data, 24) == Decimal("0.003")


def test_highest_recent_day():
    midnight = datetime(2026, 11, 30, 23, tzinfo=UTC)
    day = [10] * 24
    assert highest_recent_day(from_hourly(day, midnight), PRAGUE) == (date(2026, 12, 1), Decimal("0.240"))
    # An unfinished day counts as soon as it is higher.
    assert highest_recent_day(from_hourly(day + [100], midnight), PRAGUE)[0] == date(2026, 12, 1)
    assert highest_recent_day(from_hourly(day + [300], midnight), PRAGUE) == (
        date(2026, 12, 2), Decimal("0.300"))
    # Only the latest complete day counts, not older ones.
    assert highest_recent_day(from_hourly([50] * 24 + day, midnight), PRAGUE) == (
        date(2026, 12, 2), Decimal("0.240"))


def test_highest_recent_day_needs_midnights():
    midnight = datetime(2026, 11, 30, 23, tzinfo=UTC)
    data = from_hourly([10] * 30, midnight)
    assert highest_recent_day({}, PRAGUE) is None
    for missing in (0, 24):
        cut = {t: v for t, v in data.items() if t != midnight + timedelta(hours=missing)}
        assert highest_recent_day(cut, PRAGUE) is None
    cut = {t: v for t, v in data.items() if t != midnight + timedelta(hours=5)}
    assert highest_recent_day(cut, PRAGUE) is not None


def test_price_history():
    now = datetime(2027, 1, 1, 10, 20, tzinfo=UTC)
    first = updated_prices([], 100, now)
    assert first == [{"from": None, "price": 100}]
    assert updated_prices(first, 100, now) == first
    second = updated_prices(first, 120, now)
    assert second == [*first, {"from": "2027-01-01T10:00:00+00:00", "price": 120}]
    # A mistake corrected within the hour leaves no trace.
    assert updated_prices(second, 130, now)[1:] == [{"from": "2027-01-01T10:00:00+00:00", "price": 130}]
    assert updated_prices(second, None, now) == []


def test_price_valid_from_a_day():
    now = datetime(2027, 1, 10, 10, 20, tzinfo=UTC)
    new_year = datetime(2027, 1, 1, tzinfo=PRAGUE)
    first = [{"from": None, "price": 100}]
    expected = [*first, {"from": "2026-12-31T23:00:00+00:00", "price": 120}]
    assert updated_prices(first, 120, now, new_year) == expected
    # Entered late without a date, then corrected.
    late = updated_prices(first, 120, now)
    assert late[-1]["from"] == "2027-01-10T10:00:00+00:00"
    assert updated_prices(late, 120, now, new_year) == expected
    # Taken back: the old price continues.
    assert updated_prices(expected, 100, now, new_year) == first
    assert updated_prices([], 100, now, new_year) == first


def price_list(*items):
    """(None or month and day in 2027, price)"""
    return [{"from": day and datetime(2027, *day, tzinfo=UTC).isoformat(), "price": price}
            for day, price in items]


@pytest.mark.parametrize(("price", "day", "expected"), [
    # Without a day: from now (1 March) until the next planned change.
    (100, None, [(None, 90), ((2, 1), 100), ((7, 1), 120)]),
    (105, None, [(None, 90), ((2, 1), 100), ((3, 1), 105), ((7, 1), 120)]),
    (120, None, [(None, 90), ((2, 1), 100), ((3, 1), 120)]),
    # The same price with another day moves the change, later or earlier.
    (120, (8, 1), [(None, 90), ((2, 1), 100), ((8, 1), 120)]),
    (120, (6, 1), [(None, 90), ((2, 1), 100), ((6, 1), 120)]),
    (100, (4, 1), [(None, 90), ((4, 1), 100)]),
    # The current price with the day of the planned change cancels it.
    (100, (7, 1), [(None, 90), ((2, 1), 100)]),
    (130, (7, 1), [(None, 90), ((2, 1), 100), ((7, 1), 130)]),
    (90, (1, 1), [(None, 90)]),
])
def test_changing_a_planned_price(price, day, expected):
    now = datetime(2027, 3, 1, 0, 30, tzinfo=UTC)
    prices = price_list((None, 90), ((2, 1), 100), ((7, 1), 120))
    valid_from = day and datetime(2027, *day, tzinfo=UTC)
    assert updated_prices(prices, price, now, valid_from) == price_list(*expected)
    assert prices == price_list((None, 90), ((2, 1), 100), ((7, 1), 120))


def test_current_price():
    prices = price_list((None, 90), ((2, 1), 100), ((7, 1), 120))
    assert current_price([], datetime(2027, 1, 1, tzinfo=UTC)) is None
    for month, price in ((1, 90), (2, 100), (6, 100), (7, 120)):
        assert current_price(prices, datetime(2027, month, 1, tzinfo=UTC)) == price


def test_running_costs():
    start = datetime(2027, 1, 1, 8, tzinfo=UTC)
    totals = [(start + timedelta(hours=h), float(h)) for h in range(5)]
    prices = [{"from": None, "price": 100}, {"from": "2027-01-01T10:00:00+00:00", "price": 120}]
    assert list(running_costs(totals, prices).values()) == [0, 100, 220, 340, 460]
    assert list(running_costs(totals, prices[:1]).values()) == [0, 100, 200, 300, 400]
