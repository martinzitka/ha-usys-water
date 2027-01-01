"""Warnings in Home Assistant."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from homeassistant.helpers import entity_registry as er

from custom_components.usys_water.const import DOMAIN
from custom_components.usys_water.portal import Meter, PortalConnectionError

from .conftest import save_page
from .test_coordinator import advance

LAST = datetime(2026, 12, 3, 8, tzinfo=UTC)
NORMAL = [10] * 40 + [0] + [10] * 19


def meter(use):
    """Meter with the given litres used in each hour up to LAST."""
    state, readings = Decimal(5), {LAST - timedelta(hours=len(use)): Decimal(5)}
    for hours_left, litres in zip(reversed(range(len(use))), use, strict=True):
        state += Decimal(litres) / 1000
        readings[LAST - timedelta(hours=hours_left)] = state
    return Meter("A 1", readings)


def state(hass, key):
    entity_id = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"zakaznik.vakberoun.cz|A 1|{key}")
    return hass.states.get(entity_id) if entity_id else None


async def start(hass, entry, portal, freezer, use, **options):
    await hass.config.async_set_time_zone("Europe/Prague")
    freezer.move_to(LAST + timedelta(hours=3))
    portal.get.return_value = {"A 1": meter(use)}
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(("use", "options", "expected"), [
    ([10] * 60, {}, "on"),
    (NORMAL, {}, "off"),
    ([0] * 60, {}, "off"),
    ([10] * 20, {}, "unknown"),
    ([10] * 20, {"leak_window_hours": 12}, "on"),
    (NORMAL, {"leak_window_hours": 19}, "on"),
    ([10] * 60, {"leak_tolerance_l": 10}, "off"),
    ([10] * 60, {"leak_tolerance_l": 9.9}, "on"),
])
async def test_suspected_leak(hass, entry, portal, freezer, use, options, expected):
    await start(hass, entry, portal, freezer, use, **options)
    result = state(hass, "suspected_leak")
    assert result.state == expected
    assert result.attributes["device_class"] == "problem"


async def test_missing_hour_is_unknown(hass, entry, portal, freezer):
    broken = meter([10] * 60)
    del broken.readings[LAST - timedelta(hours=5)]
    await start(hass, entry, portal, freezer, [10] * 60)
    portal.get.return_value = {"A 1": broken}
    await advance(hass, freezer, hours=6, minutes=15)
    assert state(hass, "suspected_leak").state == "unknown"


@pytest.mark.parametrize("use", [[10] * 60, NORMAL])
async def test_old_readings_are_unknown_during_an_outage(hass, entry, portal, freezer, use):
    await start(hass, entry, portal, freezer, use, daily_limit_l=100)
    portal.get.side_effect = PortalConnectionError("offline")
    await advance(hass, freezer, hours=20, minutes=59)
    assert state(hass, "suspected_leak").state != "unknown"
    await advance(hass, freezer, minutes=1, seconds=2)
    assert state(hass, "suspected_leak").state == "unknown"
    assert state(hass, "excessive_daily_use").state == "unknown"


@pytest.mark.parametrize(("limit", "expected"), [(239, "on"), (240, "off")])
async def test_daily_limit(hass, entry, portal, freezer, limit, expected):
    await start(hass, entry, portal, freezer, [10] * 60, daily_limit_l=limit)
    result = state(hass, "excessive_daily_use")
    assert result.state == expected
    assert (result.attributes["date"], result.attributes["use_l"]) == ("2026-12-02", 240)


async def test_daily_limit_is_turned_on_and_off_in_options(hass, entry, portal, freezer):
    await start(hass, entry, portal, freezer, [10] * 60)
    assert state(hass, "excessive_daily_use") is None
    for limit, expected in (({"daily_limit_l": 100}, "on"), ({}, None)):
        await save_page(hass, entry, "leaks", {"leak_window_hours": 24, "leak_tolerance_l": 0, **limit})
        found = state(hass, "excessive_daily_use")
        assert (found.state if found else None) == expected
