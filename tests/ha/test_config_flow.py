"""Setup, options and re-authentication."""
from datetime import date, datetime

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.usys_water.const import DOMAIN
from custom_components.usys_water.portal import (
    PortalAuthError,
    PortalConnectionError,
    PortalFormatError,
    PortalNoDataError,
)

from .conftest import EMAIL, PASSWORD, URL, meter, open_page, save_page

LOGIN = {"email": f" {EMAIL} ", "password": PASSWORD}


async def start(hass, utility="vak_beroun"):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "user"
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"utility": utility})


async def test_known_utility_with_one_meter(hass, portal):
    result = await start(hass)
    assert result["step_id"] == "login"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "VAK Beroun"
    assert result["data"] == {"base_url": URL, "email": EMAIL, "password": PASSWORD}
    assert result["options"] == {"interval_hours": 6, "excluded_meters": []}


async def test_other_utility_is_checked_before_login(hass, portal):
    result = await start(hass, "other")
    assert result["step_id"] == "portal"

    async def enter(address):
        return await hass.config_entries.flow.async_configure(result["flow_id"], {"base_url": address})

    assert (await enter("http://voda.example.cz"))["errors"] == {"base_url": "invalid_url"}
    portal.check.assert_not_called()
    portal.check.side_effect = PortalFormatError("x")
    assert (await enter("https://voda.example.cz"))["errors"] == {"base": "unsupported_portal"}
    portal.check.side_effect = None
    assert (await enter("voda.example.cz/Default.aspx"))["step_id"] == "login"
    done = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert done["title"] == "voda.example.cz"
    assert done["data"]["base_url"] == "https://voda.example.cz/"


async def test_choosing_meters(hass, portal):
    portal.get.return_value = {name: meter(name) for name in ("A 1", "B 2", "C 3")}
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["step_id"] == "meters"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"meters": []})
    assert result["errors"] == {"meters": "select_meter"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"meters": ["B 2"]})
    assert result["options"]["excluded_meters"] == ["A 1", "C 3"]


@pytest.mark.parametrize(("error", "key"), [
    (PortalAuthError("x"), "invalid_auth"),
    (PortalConnectionError("x"), "cannot_connect"),
    (PortalNoDataError("x"), "no_meters"),
    (PortalFormatError("x"), "unsupported_portal"),
    (RuntimeError("secret page"), "unknown"),
])
async def test_login_errors_can_be_corrected(hass, portal, caplog, error, key):
    portal.get.side_effect = error
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["errors"] == {"base": key}
    assert "secret page" not in caplog.text
    portal.get.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_same_account_only_once(hass, entry, portal):
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL.upper(), "password": "x"})
    assert result["reason"] == "already_configured"
    portal.get.assert_not_called()


async def test_reauth(hass, entry, portal):
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    portal.login.side_effect = PortalAuthError("x")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "bad"})
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data["password"] == PASSWORD
    portal.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "new"})
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new"
    await hass.async_block_till_done()


async def test_reconfigure(hass, entry, portal):
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    new = {"email": " B@example.com ", "password": "new"}
    # Another account must have a smart meter too.
    for error, key in ((PortalAuthError("x"), "invalid_auth"), (PortalNoDataError("x"), "no_meters")):
        portal.get.side_effect = error
        result = await hass.config_entries.flow.async_configure(result["flow_id"], new)
        assert result["errors"] == {"base": key}
        assert (entry.data["email"], entry.data["password"]) == (EMAIL, PASSWORD)
    portal.get.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], new)
    assert result["reason"] == "reconfigure_successful"
    assert (entry.data["email"], entry.data["password"]) == ("B@example.com", "new")
    assert entry.unique_id == f"{URL}|b@example.com"
    assert entry.options == {"interval_hours": 6, "excluded_meters": []}
    await hass.async_block_till_done()


async def test_reconfigure_password_only(hass, entry, portal):
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL, "password": "new"})
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["password"] == "new"
    await hass.async_block_till_done()


async def test_reconfigure_to_an_account_already_set_up(hass, entry, portal):
    MockConfigEntry(domain=DOMAIN, unique_id=f"{URL}|b@example.com").add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": "b@example.com", "password": "new"})
    assert result["reason"] == "already_configured"
    portal.login.assert_not_called()
    assert entry.data["email"] == EMAIL


def suggested(result):
    """Prefilled values of a form."""
    return {str(key): key.description["suggested_value"] for key in result["data_schema"].schema
            if key.description}


async def test_options_menu(hass, entry, portal):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert (result["type"], result["step_id"]) == (FlowResultType.MENU, "init")
    assert result["menu_options"] == ["general", "leaks", "prices"]


async def test_general_options(hass, entry, portal):
    portal.get.return_value = {name: meter(name) for name in ("A 1", "B 2")}
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await open_page(hass, entry, "general")
    for bad in (0, 25):
        with pytest.raises(InvalidData):
            await hass.config_entries.options.async_configure(
                result["flow_id"], {"interval_hours": bad, "meters": ["A 1"]})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"interval_hours": 12, "meters": []})
    assert result["errors"] == {"meters": "select_meter"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"interval_hours": 12, "meters": ["A 1"]})
    await hass.async_block_till_done()
    assert entry.options == {"interval_hours": 12, "excluded_meters": ["B 2"]}
    # Applied at once, without restarting Home Assistant.
    assert list(entry.runtime_data.data) == ["A 1"]
    assert 12 <= entry.runtime_data.update_interval.total_seconds() / 3600 < 12.2


async def test_general_options_with_one_meter_or_offline(hass, entry, portal):
    for error in (None, PortalConnectionError("x")):
        portal.get.side_effect = error
        await hass.config_entries.async_reload(entry.entry_id) if error else (
            await hass.config_entries.async_setup(entry.entry_id))
        result = await open_page(hass, entry, "general")
        assert [str(key) for key in result["data_schema"].schema] == ["interval_hours"]
        hass.config_entries.options.async_abort(result["flow_id"])
    # Meters that cannot be offered offline stay excluded.
    hass.config_entries.async_update_entry(entry, options={"interval_hours": 6, "excluded_meters": ["B 2"]})
    await save_page(hass, entry, "general", {"interval_hours": 12})
    assert entry.options == {"interval_hours": 12, "excluded_meters": ["B 2"]}


async def test_leak_options(hass, entry, portal):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await save_page(hass, entry, "leaks", {})
    assert entry.options == {
        "interval_hours": 6, "excluded_meters": [], "leak_window_hours": 24, "leak_tolerance_l": 0}
    values = {"leak_window_hours": 12, "leak_tolerance_l": 0.5, "daily_limit_l": 300}
    await save_page(hass, entry, "leaks", values)
    assert entry.options == {"interval_hours": 6, "excluded_meters": [], **values}
    assert suggested(await open_page(hass, entry, "leaks")) == values


@pytest.mark.parametrize("field", ["leak_tolerance_l", "daily_limit_l"])
@pytest.mark.parametrize("value", [float("nan"), "NaN"])
async def test_leak_limit_that_is_not_a_number_is_rejected(hass, entry, portal, field, value):
    """No comparison with NaN is true, so the warning would never report a problem."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    before = dict(entry.options)
    with pytest.raises(InvalidData):
        await save_page(hass, entry, "leaks", {"leak_window_hours": 24, field: value})
    assert entry.options == before


FIRST = {"from": None, "price": 100}
JANUARY = {"from": "2026-12-31T23:00:00+00:00", "price": 120.5}
JULY = {"from": "2027-06-30T22:00:00+00:00", "price": 130}
PRICES = [FIRST, JANUARY, JULY]
# The same prices in the form
ROW_FIRST = {"price": 100}
ROW_JANUARY = {"price": 120.5, "from": "2027-01-01"}
ROW_JULY = {"price": 130, "from": "2027-07-01"}
ROWS = [ROW_FIRST, ROW_JANUARY, ROW_JULY]


@pytest.mark.parametrize(("page", "user_input", "changes"), [
    ("general", {"interval_hours": 12, "meters": ["A 1", "B 2"]},
     {"interval_hours": 12, "excluded_meters": []}),
    ("leaks", {"leak_window_hours": 48, "leak_tolerance_l": 2, "daily_limit_l": 500},
     {"leak_window_hours": 48, "leak_tolerance_l": 2, "daily_limit_l": 500}),
    # An emptied field is not sent.
    ("leaks", {"leak_window_hours": 12, "leak_tolerance_l": 1}, {"daily_limit_l": None}),
    ("prices", {"prices": [ROW_FIRST]}, {"prices": [FIRST]}),
    ("prices", {}, {"prices": None}),
])
async def test_each_page_keeps_the_other_options(hass, entry, portal, page, user_input, changes):
    await hass.config.async_set_time_zone("Europe/Prague")
    before = {"interval_hours": 6, "excluded_meters": ["B 2"], "leak_window_hours": 12,
              "leak_tolerance_l": 1, "daily_limit_l": 300, "prices": PRICES}
    hass.config_entries.async_update_entry(entry, options=before)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await save_page(hass, entry, page, user_input)
    assert entry.options == {k: v for k, v in (before | changes).items() if v is not None}


@pytest.fixture
async def open_prices(hass, entry, portal):
    """Open the page of prices with the given ones stored."""
    await hass.config.async_set_time_zone("Europe/Prague")
    hass.config.currency = "CZK"
    assert await hass.config_entries.async_setup(entry.entry_id)

    async def open_with(prices=PRICES):
        hass.config_entries.async_update_entry(
            entry, options=dict(entry.options) | ({"prices": prices} if prices else {}))
        return await open_page(hass, entry, "prices")

    return open_with


@pytest.fixture
def send(hass):
    async def send(form, rows):
        result = await hass.config_entries.options.async_configure(form["flow_id"], {"prices": rows})
        await hass.async_block_till_done()
        return result

    return send


async def test_prefilled_prices_can_be_saved_unchanged(entry, open_prices, send):
    form = await open_prices()
    (selector,) = form["data_schema"].schema.values()
    assert selector.config["fields"]["price"]["selector"].config["unit_of_measurement"] == "CZK/m³"
    assert suggested(form) == {"prices": ROWS}
    result = await send(form, suggested(form)["prices"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["prices"] == PRICES


@pytest.mark.parametrize(("rows", "expected"), [
    # Add
    ([*ROWS, {"price": 125, "from": "2027-02-01"}],
     [FIRST, JANUARY, {"from": "2027-01-31T23:00:00+00:00", "price": 125}, JULY]),
    # Correct
    ([ROW_FIRST, {**ROW_JANUARY, "price": 125}, ROW_JULY], [FIRST, {**JANUARY, "price": 125}, JULY]),
    ([{"price": 90}, ROW_JANUARY, ROW_JULY], [{**FIRST, "price": 90}, JANUARY, JULY]),
    # Delete
    ([ROW_FIRST, ROW_JANUARY], [FIRST, JANUARY]),
    ([ROW_FIRST], [FIRST]),
    ([], None),
    # Move
    ([ROW_FIRST, ROW_JANUARY, {**ROW_JULY, "from": "2027-08-01"}],
     [FIRST, JANUARY, {"from": "2027-07-31T22:00:00+00:00", "price": 130}]),
    # Start again
    ([{"price": 80}], [{**FIRST, "price": 80}]),
    # Any order
    ([ROW_JULY, ROW_FIRST, ROW_JANUARY], PRICES),
    # One row without a list, and numbers as text, sent by another client
    ({"price": 80}, [{**FIRST, "price": 80}]),
    ([{"price": "100"}, {**ROW_JULY, "price": "130"}], [FIRST, JULY]),
    # The example from issue 4: the wrong day adds a price, but January stays.
    ([*ROWS, {"price": 120.5, "from": "2027-06-30"}],
     [FIRST, JANUARY, {"from": "2027-06-29T22:00:00+00:00", "price": 120.5}, JULY]),
])
async def test_editing_prices(entry, open_prices, send, rows, expected):
    result = await send(await open_prices(), rows)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options.get("prices") == expected
    assert set(entry.options) - {"prices"} == {"interval_hours", "excluded_meters"}


async def test_entering_the_first_price(entry, open_prices, send):
    form = await open_prices(None)
    assert suggested(form) == {"prices": []}
    await send(form, [ROW_FIRST])
    assert entry.options["prices"] == [FIRST]


@pytest.mark.parametrize(("rows", "error"), [
    ([*ROWS, {"price": 90}], "several_first_prices"),
    ([ROW_JANUARY, ROW_JULY], "first_price_needed"),
    ([ROW_JANUARY], "first_price_needed"),
    ([*ROWS, {"price": 90, "from": "2027-01-01"}], "duplicate_day"),
])
async def test_price_errors_can_be_corrected(entry, open_prices, send, rows, error):
    result = await send(await open_prices(), rows)
    assert result["errors"] == {"prices": error}
    # The entered rows stay in the form.
    assert suggested(result) == {"prices": rows}
    assert entry.options["prices"] == PRICES
    result = await send(result, [ROW_FIRST, ROW_JULY])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["prices"] == [FIRST, JULY]


@pytest.mark.parametrize("row", [
    {"price": 0}, {"price": -5}, {"price": 1_000_001}, {"price": "x"}, {"from": "2027-02-01"},
    {"price": 90, "from": "2027-02-30"}, {"price": float("nan")}, {"price": "NaN"},
    {"price": 90, "from": date(2027, 2, 1)}, {"price": 90, "from": datetime(2027, 2, 1)},
    # Other ISO forms, which Python can read but the frontend does not send
    {"price": 90, "from": "20270101"}, {"price": 90, "from": "2027-W01-1"},
    {"price": 90, "from": "2027-02-01T00:00:00"}, {"price": 90, "from": "2027-2-1"},
    # Its midnight in Prague is before the first year in UTC.
    {"price": 90, "from": "0001-01-01"},
])
async def test_invalid_price_is_rejected(entry, open_prices, send, row):
    form = await open_prices()
    with pytest.raises(InvalidData):
        await send(form, [*ROWS, row])
    assert entry.options["prices"] == PRICES


@pytest.mark.parametrize(("start", "day", "midnight"), [
    ("2027-03-10T09:00:00+00:00", "2027-03-10", "2027-03-09T23:00:00+00:00"),
    # Already the next day in Prague
    ("2027-03-10T23:30:00+00:00", "2027-03-11", "2027-03-10T23:00:00+00:00"),
])
async def test_price_stored_with_an_hour(entry, open_prices, send, start, day, midnight):
    """Version 0.2.1 stored the hour of the change."""
    form = await open_prices([FIRST, {"from": start, "price": 125}, JULY])
    rows = suggested(form)["prices"]
    assert rows == [ROW_FIRST, {"price": 125, "from": day}, ROW_JULY]
    rows[1]["price"] = 126
    await send(form, rows)
    assert entry.options["prices"] == [FIRST, {"from": midnight, "price": 126}, JULY]


async def test_two_prices_stored_on_one_day(entry, open_prices, send):
    stored = [FIRST, *({"from": f"2027-03-10T{hour}:00:00+00:00", "price": price}
                       for hour, price in (("09", 125), ("15", 126)))]
    form = await open_prices(stored)
    rows = suggested(form)["prices"]
    result = await send(form, rows)
    assert result["errors"] == {"prices": "duplicate_day"}
    assert entry.options["prices"] == stored
    await send(result, [rows[0], rows[2]])
    assert entry.options["prices"] == [FIRST, {"from": "2027-03-09T23:00:00+00:00", "price": 126}]
