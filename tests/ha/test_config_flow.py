"""Setup, options and re-authentication."""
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

from .conftest import EMAIL, PASSWORD, URL, meter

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


async def test_options(hass, entry, portal):
    portal.get.return_value = {name: meter(name) for name in ("A 1", "B 2")}
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.options.async_init(entry.entry_id)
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
    assert entry.options == {
        "interval_hours": 12, "leak_window_hours": 24, "leak_tolerance_l": 0, "excluded_meters": ["B 2"]}
    # Applied at once, without restarting Home Assistant.
    assert list(entry.runtime_data.data) == ["A 1"]
    assert 12 <= entry.runtime_data.update_interval.total_seconds() / 3600 < 12.2


FIRST = {"from": None, "price": 100}
JANUARY = {"from": "2026-12-31T23:00:00+00:00", "price": 120.5}
JULY = {"from": "2027-06-30T22:00:00+00:00", "price": 130}
PRICES = [FIRST, JANUARY, JULY]


@pytest.fixture
async def edit_prices(hass, entry, portal, freezer):
    """Save the options form with the given prices stored. Return the flow result."""
    freezer.move_to("2027-03-10T12:20:00+00:00")
    await hass.config.async_set_time_zone("Europe/Prague")
    hass.config.currency = "CZK"

    async def edit(user_input, prices=PRICES):
        options = {k: v for k, v in entry.options.items() if k != "prices"}
        hass.config_entries.async_update_entry(
            entry, options=options | ({"prices": prices} if prices else {}))
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"interval_hours": 6} | user_input)
        await hass.async_block_till_done()
        return result

    assert await hass.config_entries.async_setup(entry.entry_id)
    return edit


async def test_price_form(hass, entry, edit_prices):
    # Version 0.2.1 stored the hour of the change.
    old = {"from": "2027-03-10T12:00:00+00:00", "price": 125}
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "prices": [FIRST, JANUARY, old]})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["description_placeholders"] == {
        "prices": "100, 120.5 (2027-01-01), 125 (2027-03-10) CZK/m³"}
    schema = result["data_schema"].schema
    keys = {str(key): key for key in schema}
    # Prefilled, it could add a price by accident.
    assert not keys["price_per_m3"].description
    assert schema[keys["prices_to_delete"]].config["options"] == [
        {"value": "first", "label": "100 CZK/m³"},
        {"value": JANUARY["from"], "label": "120.5 CZK/m³ (2027-01-01)"},
        {"value": old["from"], "label": "125 CZK/m³ (2027-03-10)"},
    ]


@pytest.mark.parametrize(("user_input", "expected"), [
    # Other settings only
    ({"interval_hours": 12}, PRICES),
    # Add
    ({"price_per_m3": 125, "price_valid_from": "2027-02-01"},
     [FIRST, JANUARY, {"from": "2027-01-31T23:00:00+00:00", "price": 125}, JULY]),
    ({"price_per_m3": 125}, [FIRST, JANUARY, {"from": "2027-03-09T23:00:00+00:00", "price": 125}, JULY]),
    # Update
    ({"price_per_m3": 125, "price_valid_from": "2027-01-01"}, [FIRST, {**JANUARY, "price": 125}, JULY]),
    ({"price_per_m3": 90, "price_from_beginning": True}, [{**FIRST, "price": 90}, JANUARY, JULY]),
    # Delete
    ({"prices_to_delete": [JULY["from"]]}, [FIRST, JANUARY]),
    ({"prices_to_delete": [JANUARY["from"], JULY["from"]]}, [FIRST]),
    ({"prices_to_delete": ["first", JANUARY["from"], JULY["from"]]}, None),
    # Move
    ({"prices_to_delete": [JULY["from"]], "price_per_m3": 130, "price_valid_from": "2027-08-01"},
     [FIRST, JANUARY, {"from": "2027-07-31T22:00:00+00:00", "price": 130}]),
    # Start again
    ({"prices_to_delete": ["first", JANUARY["from"], JULY["from"]], "price_per_m3": 80,
      "price_valid_from": "2027-08-01"}, [{**FIRST, "price": 80}]),
    # The example from issue 4: the wrong day adds a price, but January stays.
    ({"price_per_m3": 120.5, "price_valid_from": "2027-06-30"},
     [FIRST, JANUARY, {"from": "2027-06-29T22:00:00+00:00", "price": 120.5}, JULY]),
])
async def test_editing_prices(entry, edit_prices, user_input, expected):
    result = await edit_prices(user_input)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options.get("prices") == expected
    assert set(entry.options) - {"prices"} == {
        "interval_hours", "leak_window_hours", "leak_tolerance_l", "excluded_meters"}


@pytest.mark.parametrize(("user_input", "errors"), [
    ({"price_valid_from": "2027-02-01"}, {"price_per_m3": "price_missing"}),
    ({"price_from_beginning": True}, {"price_per_m3": "price_missing"}),
    ({"price_per_m3": 90, "price_from_beginning": True, "price_valid_from": "2027-02-01"},
     {"price_valid_from": "day_not_allowed"}),
    ({"prices_to_delete": ["first"]}, {"prices_to_delete": "first_price_needed"}),
    ({"prices_to_delete": ["first", JULY["from"]], "price_per_m3": 90},
     {"prices_to_delete": "first_price_needed"}),
])
async def test_price_errors_can_be_corrected(hass, entry, edit_prices, user_input, errors):
    result = await edit_prices(user_input)
    assert result["errors"] == errors
    assert entry.options["prices"] == PRICES
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"interval_hours": 6})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["prices"] == PRICES


async def test_entering_the_first_price(entry, edit_prices):
    await edit_prices({"price_per_m3": 100, "price_valid_from": "2027-02-01"}, prices=None)
    assert entry.options["prices"] == [FIRST]


@pytest.mark.parametrize("day", [{}, {"price_valid_from": "2027-03-10"}])
@pytest.mark.parametrize("start", ["2027-03-09T23:00:00+00:00", "2027-03-10T09:00:00+00:00"])
async def test_updating_the_price_of_today(entry, edit_prices, day, start):
    await edit_prices({"price_per_m3": 126} | day, prices=[FIRST, {"from": start, "price": 125}, JULY])
    assert entry.options["prices"] == [FIRST, {"from": "2027-03-09T23:00:00+00:00", "price": 126}, JULY]


async def test_options_with_one_meter_or_offline(hass, entry, portal):
    for error in (None, PortalConnectionError("x")):
        portal.get.side_effect = error
        await hass.config_entries.async_reload(entry.entry_id) if error else (
            await hass.config_entries.async_setup(entry.entry_id))
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert [str(key) for key in result["data_schema"].schema] == [
            "interval_hours", "leak_window_hours", "leak_tolerance_l", "daily_limit_l", "price_per_m3",
            "price_valid_from"]
        hass.config_entries.options.async_abort(result["flow_id"])
