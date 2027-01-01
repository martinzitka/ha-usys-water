"""Sensors in Home Assistant."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.usys_water import async_remove_config_entry_device
from custom_components.usys_water.const import DOMAIN
from custom_components.usys_water.portal import Meter, PortalConnectionError

from .conftest import save_page
from .test_coordinator import advance

HOST = "zakaznik.vakberoun.cz"


def long_meter(name):
    start = datetime(2026, 11, 28, 23, tzinfo=UTC)
    return Meter(name, {start + timedelta(hours=h): 5 + h * Decimal("0.010") for h in range(80)})


def state(hass, meter, key):
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{HOST}|{meter}|{key}")
    return hass.states.get(entity_id) if entity_id else None


async def test_values(hass, entry, portal):
    await hass.config.async_set_time_zone("Europe/Prague")
    portal.get.return_value = {"A 1": long_meter("A 1")}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reading, day, month, last = (
        state(hass, "A 1", key) for key in ("meter_reading", "last_day", "this_month", "last_reading"))
    assert (float(reading.state), reading.attributes["unit_of_measurement"]) == (5.79, "m³")
    assert (float(day.state), day.attributes["unit_of_measurement"]) == (240, "L")
    assert day.attributes["date"] == "2026-12-01"
    assert float(month.state) == 0.31
    assert month.attributes["since"] == "2026-12-01T00:00:00+01:00"
    assert last.state == "2026-12-02T06:00:00+00:00"
    # Must not appear in the Energy panel, see sensor.py.
    assert all("state_class" not in s.attributes for s in (reading, day, month))


async def test_values_survive_an_outage(hass, entry, portal, freezer):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    portal.get.side_effect = PortalConnectionError("offline")
    await advance(hass, freezer, hours=6, minutes=15)
    assert not entry.runtime_data.last_update_success
    assert state(hass, "A 1", "meter_reading").state == "1.5"


async def test_replaced_meter(hass, entry, portal, freezer):
    portal.get.return_value = {"A 1": long_meter("A 1")}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    portal.get.return_value = {"B 2": long_meter("B 2")}
    await advance(hass, freezer, hours=6, minutes=15)
    assert state(hass, "A 1", "meter_reading").state == "unavailable"
    assert float(state(hass, "B 2", "meter_reading").state) == 5.79
    found = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    devices = {d.serial_number: d for d in found}
    assert devices["A 1"].name == "Water meter A 1"
    assert await async_remove_config_entry_device(hass, entry, devices["A 1"])
    assert not await async_remove_config_entry_device(hass, entry, devices["B 2"])


async def test_deselected_meter_disappears(hass, entry, portal):
    portal.get.return_value = {name: long_meter(name) for name in ("A 1", "B 2")}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await save_page(hass, entry, "general", {"interval_hours": 6, "meters": ["A 1"]})
    assert state(hass, "B 2", "meter_reading") is None
    assert state(hass, "A 1", "meter_reading") is not None
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [d.serial_number for d in devices] == ["A 1"]
