"""Cost statistics for the Energy panel."""
import time
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.components.energy.data import async_get_manager
from homeassistant.components.energy.validate import async_validate
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import list_statistic_ids, statistics_during_period
from homeassistant.components.recorder.tasks import ImportStatisticsTask
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from custom_components.usys_water.portal import Period

from .test_coordinator import advance
from .test_history import ID, START, Portal, setup

COST = f"{ID}_cost"


@pytest.fixture
def source(portal, freezer):
    result = Portal(portal)
    freezer.move_to(START + timedelta(hours=result.now + 2))
    return result


async def changes(hass):
    """Cost of each hour."""
    recorder = get_instance(hass)
    await async_wait_recording_done(hass)
    result = await recorder.async_add_executor_job(
        statistics_during_period, hass, START - timedelta(days=5), None, {COST}, "hour", None, {"change"})
    return [round(row["change"], 6) for row in result.get(COST, [])]


async def set_price(hass, entry, price=None, valid_from=None, **more):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    data = {"interval_hours": 6} | more | ({"price_per_m3": price} if price else {})
    if valid_from:
        data["price_valid_from"] = valid_from
    result = await hass.config_entries.options.async_configure(result["flow_id"], data)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_first_price_covers_stored_history(hass, entry, source):
    await setup(hass, entry)
    assert await changes(hass) == []
    await set_price(hass, entry, 100)
    assert await changes(hass) == [0] + [1] * 400
    # Calculated from the stored statistic, without loading the history again.
    assert source.periods.count(Period.YEAR) == 1


async def test_new_price_applies_from_today(hass, entry, source, freezer):
    await hass.config.async_set_time_zone("UTC")
    await setup(hass, entry)
    await set_price(hass, entry, 100)
    await set_price(hass, entry, 200)  # Changed at 2:00, the latest reading is from midnight.
    assert await changes(hass) == [0] + [1] * 400
    source.now += 6
    await advance(hass, freezer, hours=6, minutes=15)
    # Use since midnight arrives after the change and has the new price.
    assert await changes(hass) == [0] + [1] * 400 + [2] * 6


async def test_new_price_can_apply_from_an_earlier_day(hass, entry, source):
    await hass.config.async_set_time_zone("Europe/Prague")
    await setup(hass, entry)
    await set_price(hass, entry, 100)
    await set_price(hass, entry, 200)  # Entered late, so only today is charged at the new price.
    assert await changes(hass) == [0] + [1] * 398 + [2] * 2
    await set_price(hass, entry, 200, "2025-10-01")
    assert "price_valid_from" not in entry.options
    # History starts on 25 September at 7:00 UTC, October in Prague on 30 September at 22:00 UTC.
    old = 5 * 24 + 22 - 7
    assert await changes(hass) == [0] + [1] * (old - 1) + [2] * (401 - old)


async def test_updating_the_first_price_corrects_the_history(hass, entry, source):
    await setup(hass, entry)
    await set_price(hass, entry, 1000)
    await set_price(hass, entry, 100, price_from_beginning=True)
    assert await changes(hass) == [0] + [1] * 400


async def test_deleting_a_price_corrects_the_history(hass, entry, source):
    await setup(hass, entry)
    await set_price(hass, entry, 100)
    await set_price(hass, entry, 200, "2025-10-01")
    assert set(await changes(hass)) == {0, 1, 2}
    await set_price(hass, entry, prices_to_delete=[entry.options["prices"][1]["from"]])
    assert await changes(hass) == [0] + [1] * 400


async def test_deleting_all_prices_turns_costs_off(hass, entry, source, freezer):
    await setup(hass, entry)
    await set_price(hass, entry, 100)
    await set_price(hass, entry, prices_to_delete=["first"])
    assert "prices" not in entry.options
    source.now += 6
    await advance(hass, freezer, hours=6, minutes=15)
    assert await changes(hass) == [0] + [1] * 400


async def test_restart_and_corrections(hass, entry, source, freezer):
    source.missing = {350}
    await setup(hass, entry)
    await set_price(hass, entry, 100)
    before = await changes(hass)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert await changes(hass) == before
    source.missing = set()
    await advance(hass, freezer, hours=6, minutes=15)
    assert await changes(hass) == [0] + [1] * 400


async def test_costs_do_not_wait_for_slow_storage(hass, entry, source, freezer):
    await setup(hass, entry)
    await set_price(hass, entry, 100)
    await changes(hass)
    source.now += 6
    run = ImportStatisticsTask.run

    def slow_run(self, instance):
        time.sleep(0.5)
        run(self, instance)

    # The recorder reports that nothing is waiting while it still stores the last item.
    async def nothing_waiting(self):
        return

    with (
        patch.object(ImportStatisticsTask, "run", slow_run),
        patch.object(type(get_instance(hass)), "async_block_till_done", nothing_waiting),
    ):
        await advance(hass, freezer, hours=6, minutes=15)
        stored = await changes(hass)
    assert stored == [0] + [1] * 406


async def test_accepted_by_the_energy_panel(hass, entry, source):
    hass.config.currency = "CZK"
    await setup(hass, entry)
    await set_price(hass, entry, 100)
    await changes(hass)
    found = await get_instance(hass).async_add_executor_job(list_statistic_ids, hass)
    cost = next(item for item in found if item["statistic_id"] == COST)
    assert (cost["name"], cost["has_sum"], cost["statistics_unit_of_measurement"]) == (
        "Water meter A 1 cost", True, "CZK")
    manager = await async_get_manager(hass)
    await manager.async_update({"energy_sources": [{
        "type": "water", "stat_energy_from": ID, "stat_cost": COST,
        "entity_energy_price": None, "number_energy_price": None}]})
    result = (await async_validate(hass)).as_dict()
    assert not any(result["energy_sources"])
