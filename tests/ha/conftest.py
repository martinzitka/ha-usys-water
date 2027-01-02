"""Fixtures for tests inside Home Assistant. All data is invented."""
import logging
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.recorder import Recorder, migration
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import recorder as recorder_helper
from pytest_homeassistant.common import MockConfigEntry
from sqlalchemy.orm import Session

from custom_components.usys_water.const import CONF_BASE_URL, DOMAIN
from custom_components.usys_water.portal import Meter, UsysPortal

# The recorder fixture inspects annotations, which fails on early Python 3.14 releases for
# names imported only for type checking.
migration.Recorder = Recorder
recorder_helper.Session = Session

URL = "https://zakaznik.vakberoun.cz/"
EMAIL = "a@example.com"
PASSWORD = "Pri5erne-tajne"


def meter(name="A 1", state="1.5"):
    return Meter(name, {datetime(2026, 12, 1, 10, tzinfo=UTC): Decimal(state)})


async def open_page(hass, entry, page):
    """Open one page of the options: general, leaks or prices."""
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert menu["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(menu["flow_id"], {"next_step_id": page})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, page)
    return result


async def save_page(hass, entry, page, user_input):
    """Open one page of the options and save it."""
    result = await open_page(hass, entry, page)
    result = await hass.config_entries.options.async_configure(result["flow_id"], user_input)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir):
    """Without this, Home Assistant writes its files to tests/testing_config."""
    return hass_tmp_config_dir


@pytest.fixture(autouse=True)
def _recorder(recorder_mock):
    return


@pytest.fixture(autouse=True)
def _quiet_database():
    # Logging every SQL statement slows the tests and floods the output of a failed one.
    for name in ("sqlalchemy", "sqlalchemy.engine", "homeassistant.components.recorder"):
        logging.getLogger(name).setLevel(logging.WARNING)


@pytest.fixture(autouse=True)
def portal():
    """Replace all network calls of the client."""
    with (
        patch.object(UsysPortal, "async_check_portal", AsyncMock()) as check,
        patch.object(UsysPortal, "async_login", AsyncMock()) as login,
        patch.object(UsysPortal, "async_get_meters", AsyncMock(return_value={"A 1": meter()})) as get,
    ):
        yield type("Portal", (), {"check": check, "login": login, "get": get})


@pytest.fixture
def entry(hass):
    result = MockConfigEntry(
        domain=DOMAIN,
        title="VAK Beroun",
        unique_id=f"{URL}|{EMAIL}",
        data={CONF_BASE_URL: URL, CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD},
        options={"interval_hours": 6, "excluded_meters": []},
    )
    result.add_to_hass(hass)
    return result
