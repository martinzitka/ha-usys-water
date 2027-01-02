"""Polling, waiting after errors, and expired passwords."""
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.usys_water.coordinator import UsysCoordinator
from custom_components.usys_water.portal import Period, PortalAuthError, PortalConnectionError

from .conftest import EMAIL, PASSWORD, meter, save_page


def loads(portal):
    """Regular loads, without the one-time load of older history."""
    return sum(call.args != (Period.YEAR,) for call in portal.get.call_args_list)


async def advance(hass, freezer, **delta):
    freezer.tick(timedelta(**delta))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_default_interval(hass, entry, portal, freezer):
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert loads(portal) == 1
    await advance(hass, freezer, hours=5, minutes=55)
    assert loads(portal) == 1
    await advance(hass, freezer, minutes=20)
    assert loads(portal) == 2
    assert await hass.config_entries.async_unload(entry.entry_id)
    await advance(hass, freezer, hours=24)
    assert loads(portal) == 2


async def test_waits_longer_after_each_error_and_recovers(hass, entry, portal, freezer):
    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data
    portal.get.side_effect = PortalConnectionError("offline")
    await advance(hass, freezer, hours=6, minutes=15)
    assert loads(portal) == 2
    assert coordinator.data  # The last known values stay available.
    calls = 2
    for wait in (30, 60, 120, 240, 360, 360):
        await advance(hass, freezer, minutes=wait - 1)
        assert loads(portal) == calls
        await advance(hass, freezer, minutes=12)
        calls += 1
        assert loads(portal) == calls
    portal.get.side_effect = None
    await advance(hass, freezer, hours=6, minutes=15)
    assert coordinator.last_update_success


async def test_offline_at_start_is_not_hammered(hass, entry, portal, freezer):
    portal.get.side_effect = PortalConnectionError("offline")
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await advance(hass, freezer, minutes=29)
    assert loads(portal) == 1
    portal.get.side_effect = None
    await advance(hass, freezer, minutes=12)
    assert entry.state is ConfigEntryState.LOADED


async def test_rejected_password_asks_the_user_and_stops(hass, entry, portal, freezer, caplog):
    assert await hass.config_entries.async_setup(entry.entry_id)
    portal.get.side_effect = PortalAuthError("x")
    await advance(hass, freezer, hours=6, minutes=15)
    assert loads(portal) == 2
    assert not hass.config_entries.flow.async_progress()
    await advance(hass, freezer, hours=1, minutes=59)
    assert loads(portal) == 2
    await advance(hass, freezer, minutes=12)
    assert loads(portal) == 3
    flows = hass.config_entries.flow.async_progress()
    assert [flow["step_id"] for flow in flows] == ["reauth_confirm"]
    await advance(hass, freezer, hours=48)
    assert loads(portal) == 3
    assert PASSWORD not in caplog.text
    assert EMAIL not in caplog.text


async def test_one_rejected_login_does_not_stop_loading(hass, entry, portal, freezer):
    assert await hass.config_entries.async_setup(entry.entry_id)
    for _ in range(2):  # A success in between starts the count again.
        portal.get.side_effect = PortalAuthError("x")
        await advance(hass, freezer, hours=6, minutes=15)
        assert not entry.runtime_data.last_update_success
        portal.get.side_effect = None
        await advance(hass, freezer, hours=2, minutes=11)
        assert entry.runtime_data.last_update_success
    assert not hass.config_entries.flow.async_progress()


async def test_rejected_password_at_start_is_tried_twice_only(hass, entry, portal, freezer):
    portal.get.side_effect = PortalAuthError("x")
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await advance(hass, freezer, hours=2, minutes=11)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(hass.config_entries.flow.async_progress()) == 1
    await advance(hass, freezer, hours=48)
    assert loads(portal) == 2


@pytest.mark.parametrize("recovers", [True, False])
async def test_login_rejected_while_starting_waits(hass, entry, portal, freezer, recovers):
    hass.set_state(CoreState.starting)
    portal.get.side_effect = PortalAuthError("x")
    await hass.config_entries.async_setup(entry.entry_id)
    assert loads(portal) == 1
    # Home Assistant sets the entry up again as soon as it has started.
    freezer.tick(timedelta(seconds=10))
    hass.set_state(CoreState.running)
    with patch.object(UsysCoordinator, "_async_update_data", autospec=True,
                      side_effect=UsysCoordinator._async_update_data) as update:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert update.call_count == 1
    assert loads(portal) == 1
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await advance(hass, freezer, hours=1, minutes=59)
    assert loads(portal) == 1
    assert not hass.config_entries.flow.async_progress()
    if recovers:
        portal.get.side_effect = None
    await advance(hass, freezer, minutes=12)
    assert loads(portal) == 2
    assert entry.state is (ConfigEntryState.LOADED if recovers else ConfigEntryState.SETUP_ERROR)
    assert len(hass.config_entries.flow.async_progress()) == (0 if recovers else 1)


async def test_setup_is_not_repeated_before_the_wait_ends(hass, entry, portal, freezer):
    """The portal would be spared anyway, but Home Assistant should not keep trying either."""
    hass.set_state(CoreState.starting)
    portal.get.side_effect = PortalAuthError("x")
    await hass.config_entries.async_setup(entry.entry_id)
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done(wait_background_tasks=True)
    portal.get.side_effect = None
    with patch.object(UsysCoordinator, "_async_update_data", autospec=True,
                      side_effect=UsysCoordinator._async_update_data) as update:
        await advance(hass, freezer, hours=1, minutes=59)
        assert update.call_count == 0
        assert entry.state is ConfigEntryState.SETUP_RETRY
        await advance(hass, freezer, minutes=12)
        assert update.call_count == 1
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("while_loaded", [True, False])
async def test_manual_reload_logs_in_but_saved_options_do_not(hass, entry, portal, freezer, while_loaded):
    if while_loaded:
        assert await hass.config_entries.async_setup(entry.entry_id)
        portal.get.side_effect = PortalAuthError("x")
        await advance(hass, freezer, hours=6, minutes=15)
    else:
        portal.get.side_effect = PortalAuthError("x")
        await hass.config_entries.async_setup(entry.entry_id)
    calls = loads(portal)

    async def save_options(interval):  # This reloads the entry too.
        await save_page(hass, entry, "general", {"interval_hours": interval})
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.options["interval_hours"] == interval

    for interval in (7, 8):
        await save_options(interval)
        assert loads(portal) == calls
        assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()
    await hass.config_entries.async_reload(entry.entry_id)
    assert loads(portal) == calls + 1
    # That was the one repeat, so the user is asked now.
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(hass.config_entries.flow.async_progress()) == 1
    await advance(hass, freezer, hours=48)
    assert loads(portal) == calls + 1
    # Saved options only ask again, another reload also logs in.
    await save_options(9)
    assert loads(portal) == calls + 1
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(hass.config_entries.flow.async_progress()) == 1
    await hass.config_entries.async_reload(entry.entry_id)
    assert loads(portal) == calls + 2
    assert len(hass.config_entries.flow.async_progress()) == 1
    portal.get.side_effect = None
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("save_options", [False, True])
@pytest.mark.parametrize("accepted", [False, True])
async def test_portal_offline_when_reloaded_after_two_rejections(
    hass, entry, portal, freezer, accepted, save_options
):
    portal.get.side_effect = PortalAuthError("x")
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    # An unreachable portal did not judge the password, so the attempt is not over.
    portal.get.side_effect = PortalConnectionError("offline")
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    calls = loads(portal)
    await advance(hass, freezer, hours=1)
    assert loads(portal) > calls
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()

    portal.get.side_effect = None if accepted else PortalAuthError("x")
    calls = loads(portal)
    if save_options:  # Does not wait for the next retry.
        await save_page(hass, entry, "general", {"interval_hours": 7})
        await hass.async_block_till_done(wait_background_tasks=True)
    else:
        await advance(hass, freezer, hours=1)
    assert loads(portal) == calls + 1
    if accepted:
        assert entry.state is ConfigEntryState.LOADED
        assert not hass.config_entries.flow.async_progress()
        return
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(hass.config_entries.flow.async_progress()) == 1
    await advance(hass, freezer, hours=48)
    assert loads(portal) == calls + 1


@pytest.mark.parametrize("form", ["reauth", "reconfigure"])
async def test_accepted_password_ends_the_wait(hass, entry, portal, freezer, form):
    portal.get.side_effect = PortalAuthError("x")
    await hass.config_entries.async_setup(entry.entry_id)
    assert loads(portal) == 1
    if form == "reauth":
        flow = await entry.start_reauth_flow(hass)
        user_input = {"password": "new"}
    else:
        flow = await entry.start_reconfigure_flow(hass)
        user_input = {"email": EMAIL, "password": "new"}
    # The form itself does not wait, and a password it rejects changes nothing.
    portal.login.side_effect = PortalAuthError("x")
    await hass.config_entries.flow.async_configure(flow["flow_id"], user_input)
    assert portal.login.call_count == 1
    await advance(hass, freezer, hours=1)
    assert loads(portal) == 1
    portal.login.side_effect = None
    portal.get.side_effect = None
    await hass.config_entries.flow.async_configure(flow["flow_id"], user_input)
    await hass.async_block_till_done()
    assert loads(portal) == 2
    assert entry.state is ConfigEntryState.LOADED


async def test_new_meter_is_tracked_automatically(hass, entry, portal, freezer):
    hass.config_entries.async_update_entry(entry, options={"interval_hours": 6, "excluded_meters": ["B 2"]})
    portal.get.return_value = {name: meter(name) for name in ("A 1", "B 2")}
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert list(entry.runtime_data.data) == ["A 1"]
    portal.get.return_value = {name: meter(name) for name in ("A 1", "B 2", "NEW 3")}
    await advance(hass, freezer, hours=6, minutes=15)
    assert list(entry.runtime_data.data) == ["A 1", "NEW 3"]
