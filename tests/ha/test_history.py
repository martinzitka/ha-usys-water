"""Hourly statistics: correct hours, no duplicates, no jumps."""
import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    list_statistic_ids,
    statistics_during_period,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from custom_components.usys_water.const import DOMAIN
from custom_components.usys_water.portal import Meter, Period, PortalConnectionError, PortalPartialError

from .test_coordinator import advance

ID = "usys_water:zakaznik_vakberoun_cz_a_1"
START = datetime(2025, 9, 25, 8, tzinfo=UTC)
STEP = Decimal("0.010")
MONTH = 100  # Hours in a normal load. Short, to keep the tests fast.


class Portal:
    """History of a meter that uses 10 litres an hour, starting at 10 m3."""

    def __init__(self, mock, now=400):
        self.now, self.mock, self.missing, self.fixes, self.periods = now, mock, set(), {}, []
        self.fail_history = False
        mock.get.side_effect = self.get

    def state(self, hour):
        return self.fixes.get(hour, 10 + hour * STEP)

    async def get(self, period=Period.MONTH):
        self.periods.append(period)
        if period is Period.YEAR and self.fail_history:
            raise PortalConnectionError("offline")
        first = 0 if period is Period.YEAR else max(0, self.now - MONTH)
        hours = [h for h in range(first, self.now + 1) if h not in self.missing]
        return {"A 1": Meter("A 1", {START + timedelta(hours=h): self.state(h) for h in hours})}


@pytest.fixture
def source(portal):
    return Portal(portal)


async def rows(hass, period="hour", types=("state", "sum", "change")):
    recorder = get_instance(hass)
    await async_wait_recording_done(hass)
    result = await recorder.async_add_executor_job(
        statistics_during_period, hass, START - timedelta(days=5), None, {ID}, period, None, set(types))
    return result.get(ID, [])


def compact(stored):
    return [(r["start"], round(r["state"], 6), round(r["sum"], 6)) for r in stored]


async def setup(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_first_import_has_all_history_at_the_right_hours(hass, entry, source):
    await setup(hass, entry)
    stored = await rows(hass)
    assert source.periods == [Period.MONTH, Period.YEAR]
    assert len(stored) == 401
    # The reading of 8:00 belongs to the hour that starts at 7:00.
    assert stored[0]["start"] == (START - timedelta(hours=1)).timestamp()
    assert (stored[0]["state"], stored[0]["sum"], stored[0]["change"]) == (10, 0, 0)
    assert all(abs(row["change"] - 0.01) < 1e-9 for row in stored[1:])
    assert stored[-1]["sum"] == pytest.approx(4)


async def test_offered_to_the_energy_panel_once(hass, entry, source):
    await setup(hass, entry)
    await rows(hass)
    found = await get_instance(hass).async_add_executor_job(list_statistic_ids, hass)
    assert [(s["statistic_id"], s["name"], s["has_sum"], s["unit_class"]) for s in found] == [
        (ID, "Water meter A 1", True, "volume")]


async def test_repeated_import_and_restart_change_nothing(hass, entry, source, freezer):
    await setup(hass, entry)
    before = compact(await rows(hass))
    await advance(hass, freezer, hours=6, minutes=15)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert compact(await rows(hass)) == before
    assert source.periods.count(Period.YEAR) == 1


async def test_new_hours_continue_without_a_jump(hass, entry, source, freezer):
    await setup(hass, entry)
    source.now += 6
    await advance(hass, freezer, hours=6, minutes=15)
    stored = await rows(hass)
    assert len(stored) == 407
    assert all(abs(row["change"] - 0.01) < 1e-9 for row in stored[1:])


async def test_long_outage_is_filled_in(hass, entry, source, freezer):
    await setup(hass, entry)
    source.now += 300  # More than a normal load covers.
    await advance(hass, freezer, hours=6, minutes=15)
    stored = await rows(hass)
    assert source.periods.count(Period.YEAR) == 2
    assert len(stored) == 701
    assert all(abs(row["change"] - 0.01) < 1e-9 for row in stored[1:])


async def test_corrected_and_late_readings(hass, entry, source, freezer):
    source.missing = set(range(350, 354))
    await setup(hass, entry)
    stored = await rows(hass)
    assert len(stored) == 397
    # Missing hours are not invented. The next known hour carries their use.
    assert max(row["change"] for row in stored) == pytest.approx(0.05)
    source.missing = set()
    source.fixes = {390: Decimal("13.899")}
    await advance(hass, freezer, hours=6, minutes=15)
    stored = await rows(hass)
    assert len(stored) == 401
    assert stored[390]["state"] == 13.899
    assert stored[390]["change"] == pytest.approx(0.009)
    assert stored[391]["change"] == pytest.approx(0.011)
    assert stored[-1]["sum"] == pytest.approx(4)


async def test_partial_history_is_never_stored_first(hass, entry, source, freezer):
    source.fail_history = True
    await setup(hass, entry)
    assert await rows(hass) == []
    assert entry.runtime_data.data  # Sensors work meanwhile.
    source.fail_history = False
    await advance(hass, freezer, hours=6, minutes=15)
    assert len(await rows(hass)) == 401


async def test_missing_history_is_reported(hass, entry, source, freezer):
    source.fail_history = True
    await setup(hass, entry)
    issues = ir.async_get(hass)
    issue = (DOMAIN, f"history_failed_{entry.entry_id}")
    await hass.config_entries.async_reload(entry.entry_id)  # Does not start the count again.
    await hass.async_block_till_done()
    assert issues.async_get_issue(*issue) is None
    await advance(hass, freezer, hours=6, minutes=15)
    assert issues.async_get_issue(*issue).translation_placeholders == {
        "title": "VAK Beroun", "error": "offline"}
    source.fail_history = False
    await advance(hass, freezer, hours=6, minutes=15)
    assert issues.async_get_issue(*issue) is None


async def test_missing_history_of_one_meter_does_not_stop_others(hass, entry, source, portal, freezer):
    await setup(hass, entry)
    source.now += 6
    source.fail_history = True

    async def two_meters(period=Period.MONTH):
        meters = await source.get(period)
        return meters | {"NEW 2": Meter("NEW 2", dict(meters["A 1"].readings))}

    portal.get.side_effect = two_meters
    await advance(hass, freezer, hours=6, minutes=15)
    assert len(await rows(hass)) == 407
    found = await get_instance(hass).async_add_executor_job(list_statistic_ids, hass)
    assert [item["statistic_id"] for item in found] == [ID]


async def test_meter_missing_from_yearly_data_is_not_stored_yet(hass, entry, source, portal, freezer):
    new = "usys_water:zakaznik_vakberoun_cz_new_2"
    complete = False

    async def load(period=Period.MONTH):
        meters = await source.get(period)
        if period is Period.YEAR and not complete:
            return meters
        return meters | {"NEW 2": Meter("NEW 2", dict(meters["A 1"].readings))}

    async def stored():
        await rows(hass)
        found = await get_instance(hass).async_add_executor_job(
            statistics_during_period, hass, START - timedelta(days=5), None, {ID, new}, "hour", None, {"sum"})
        return {key: len(value) for key, value in found.items()}

    portal.get.side_effect = load
    await setup(hass, entry)
    assert await stored() == {ID: 401}
    complete = True
    await advance(hass, freezer, hours=6, minutes=15)
    assert await stored() == {ID: 401, new: 401}


async def test_failed_place_does_not_stop_others(hass, entry, source, portal, freezer):
    new = "usys_water:zakaznik_vakberoun_cz_new_2"
    issue = (DOMAIN, f"history_failed_{entry.entry_id}")
    fails = True

    async def load(period=Period.MONTH):
        meters = await source.get(period)
        if period is Period.YEAR and fails:
            raise PortalPartialError("offline", meters)
        return meters | {"NEW 2": Meter("NEW 2", dict(meters["A 1"].readings))}

    async def stored():
        await rows(hass)
        found = await get_instance(hass).async_add_executor_job(
            statistics_during_period, hass, START - timedelta(days=5), None, {ID, new}, "hour", None,
            {"state", "sum"})
        return {key: compact(value) for key, value in found.items()}

    portal.get.side_effect = load
    await setup(hass, entry)
    first = await stored()
    assert list(first) == [ID]
    assert len(first[ID]) == 401
    assert first[ID][0][1:] == (10, 0)
    # Counted once per load, also when the other meter was imported or needs nothing.
    for reported in (False, True):
        assert ir.async_get(hass).async_get_issue(*issue) is None
        source.now += 6
        await advance(hass, freezer, hours=6, minutes=15)
        assert (ir.async_get(hass).async_get_issue(*issue) is not None) is reported
    assert {key: len(value) for key, value in (await stored()).items()} == {ID: 413}
    fails = False
    await advance(hass, freezer, hours=6, minutes=15)
    last = await stored()
    assert len(last[ID]) == 413
    assert last[new] == last[ID]  # The same readings, so also the same starting point.
    assert ir.async_get(hass).async_get_issue(*issue) is None


async def test_monthly_totals(hass, entry, source):
    await hass.config.async_set_time_zone("Europe/Prague")
    source.now = 1000
    await setup(hass, entry)
    months = [round(row["change"], 3) for row in await rows(hass, "month")]
    # September since installation, then October with 745 hours.
    assert months[1] == 7.45
    assert sum(months) == pytest.approx(10)


async def test_start_of_home_assistant_is_not_blocked(hass, entry, source):
    started = asyncio.Event()

    # Like the real recorder, which stores nothing until Home Assistant has started.
    async def wait_for_start(self):
        await started.wait()

    with patch.object(type(get_instance(hass)), "async_block_till_done", wait_for_start):
        hass.set_state(CoreState.starting)
        async with asyncio.timeout(10):
            assert await hass.config_entries.async_setup(entry.entry_id)
        assert entry.runtime_data.data
        hass.set_state(CoreState.running)
        started.set()
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert len(await rows(hass)) == 401
