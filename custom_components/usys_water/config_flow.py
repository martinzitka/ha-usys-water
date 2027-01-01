"""Setup, options and re-authentication in the user interface."""
from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    DateSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    ObjectSelector,
    ObjectSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util import dt as dt_util

from .const import (
    CONF_BASE_URL,
    CONF_DAILY_LIMIT,
    CONF_EXCLUDED_METERS,
    CONF_INTERVAL,
    CONF_LEAK_TOLERANCE,
    CONF_LEAK_WINDOW,
    CONF_METERS,
    CONF_PRICES,
    CONF_UTILITY,
    DEFAULT_INTERVAL,
    DEFAULT_LEAK_TOLERANCE,
    DEFAULT_LEAK_WINDOW,
    DOMAIN,
    MAX_INTERVAL,
    MAX_LEAK_WINDOW,
    MIN_INTERVAL,
    MIN_LEAK_WINDOW,
    OTHER_UTILITY,
    PRICE,
    PRICE_FROM,
    UTILITIES,
)
from .coordinator import UsysConfigEntry, create_session, forget_rejected_login
from .portal import (
    PortalAuthError,
    PortalConnectionError,
    PortalFormatError,
    PortalNoDataError,
    UsysPortal,
    normalize_base_url,
)

_LOGGER = logging.getLogger(__name__)

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password"))
LOGIN = vol.Schema(
    {
        vol.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): PASSWORD,
    }
)


class _PriceSelector(NumberSelector):
    """A price. NaN would pass the limits, as no comparison with it is true."""

    def __call__(self, data: Any) -> float:
        value = super().__call__(data)
        if not math.isfinite(value):
            raise vol.Invalid("Price is not a finite number")
        return value


class _DaySelector(DateSelector):
    """A day as text like 2027-01-01, whose midnight can be stored."""

    def __call__(self, data: Any) -> str:
        super().__call__(data)
        try:
            _start_of_day(data)
        except (TypeError, ValueError, OverflowError) as err:
            raise vol.Invalid("Not a usable day") from err
        return data


def _start_of_day(day: str) -> datetime:
    """UTC time of the local midnight."""
    return dt_util.start_of_local_day(date.fromisoformat(day)).astimezone(UTC)


def _number(low: float, high: float, step: float | Literal["any"], unit: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=low, max=high, step=step, unit_of_measurement=unit, mode=NumberSelectorMode.BOX
        )
    )


INTERVAL = vol.All(_number(MIN_INTERVAL, MAX_INTERVAL, 1, "h"), vol.Coerce(int))
LEAK_WINDOW = vol.All(_number(MIN_LEAK_WINDOW, MAX_LEAK_WINDOW, 1, "h"), vol.Coerce(int))
LEAK_TOLERANCE = _number(0, 1000, 0.1, "L")
DAILY_LIMIT = _number(1, 1_000_000, 1, "L")

def _meter_selector(meters: Iterable[str]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(options=sorted(meters), multiple=True, mode=SelectSelectorMode.LIST)
    )


def _prices_selector(currency: str) -> ObjectSelector:
    """A list of prices, each with its own dialog. The first price has no day."""
    number = _number(0.01, 1_000_000, "any", f"{currency}/m³")
    return ObjectSelector(
        ObjectSelectorConfig(
            fields={
                PRICE: {"selector": _PriceSelector(number.config), "required": True},
                PRICE_FROM: {"selector": _DaySelector()},
            },
            multiple=True,
            label_field=PRICE,
            description_field=PRICE_FROM,
            translation_key=CONF_PRICES,
        )
    )


def _prices_to_form(prices: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Stored prices as form rows, with the local day instead of the UTC time."""
    rows = []
    for item in prices:
        row = {PRICE: item["price"]}
        if item["from"]:
            # Versions up to 0.2.1 stored the hour of the change. Only its day is kept.
            row[PRICE_FROM] = dt_util.as_local(datetime.fromisoformat(item["from"])).date().isoformat()
        rows.append(row)
    return rows


def _prices_from_form(rows: Iterable[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
    """Form rows in any order as prices to store, oldest first. Return also an error key."""
    # The selector accepts a number sent as text and does not convert it.
    first = [float(row[PRICE]) for row in rows if not row.get(PRICE_FROM)]
    dated = sorted((_start_of_day(row[PRICE_FROM]), float(row[PRICE])) for row in rows if row.get(PRICE_FROM))
    if len(first) > 1:
        return [], "several_first_prices"
    if dated and not first:
        return [], "first_price_needed"
    if len({start for start, _ in dated}) < len(dated):
        return [], "duplicate_day"
    return [
        *({"from": None, "price": price} for price in first),
        *({"from": start.isoformat(), "price": price} for start, price in dated),
    ], None


async def _call_portal(
    hass: HomeAssistant, action: str, base_url: str, email: str = "", password: str = ""
) -> tuple[Any, str | None]:
    """Run one client method. Return its result and an error key."""
    session = create_session(hass)
    try:
        return await getattr(UsysPortal(session, base_url, email, password), action)(), None
    except PortalAuthError:
        return None, "invalid_auth"
    except PortalConnectionError:
        return None, "cannot_connect"
    except PortalNoDataError:
        return None, "no_meters"
    except PortalFormatError:
        return None, "unsupported_portal"
    except Exception as err:  # noqa: BLE001
        # No traceback: it could contain portal content.
        _LOGGER.error("Unexpected error during setup: %s", type(err).__name__)
        return None, "unknown"
    finally:
        session.detach()


class UsysConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add an account."""

    VERSION = 1

    def __init__(self) -> None:
        self._title = ""
        self._data: dict[str, Any] = {}
        self._meters: list[str] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: UsysConfigEntry) -> UsysOptionsFlow:
        return UsysOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose a utility."""
        if user_input is not None:
            if user_input[CONF_UTILITY] == OTHER_UTILITY:
                return await self.async_step_portal()
            self._title, self._data[CONF_BASE_URL] = UTILITIES[user_input[CONF_UTILITY]]
            return await self.async_step_login()
        options = [SelectOptionDict(value=key, label=name) for key, (name, _) in UTILITIES.items()]
        options.append(SelectOptionDict(value=OTHER_UTILITY, label=OTHER_UTILITY))
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_UTILITY, default=next(iter(UTILITIES))): SelectSelector(
                        SelectSelectorConfig(
                            options=options, translation_key=CONF_UTILITY, mode=SelectSelectorMode.LIST
                        )
                    )
                }
            ),
        )

    async def async_step_portal(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Enter a portal address. It is checked before asking for a password."""
        errors = {}
        if user_input is not None:
            try:
                base_url = normalize_base_url(user_input[CONF_BASE_URL])
            except ValueError:
                errors[CONF_BASE_URL] = "invalid_url"
            else:
                _, error = await _call_portal(self.hass, "async_check_portal", base_url)
                if error is None:
                    known = (name for name, url in UTILITIES.values() if url == base_url)
                    self._title = next(known, urlsplit(base_url).netloc)
                    self._data[CONF_BASE_URL] = base_url
                    return await self.async_step_login()
                errors["base"] = error
        schema = vol.Schema(
            {vol.Required(CONF_BASE_URL): TextSelector(TextSelectorConfig(type=TextSelectorType.URL))}
        )
        return self.async_show_form(
            step_id="portal",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_login(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Log in and find meters."""
        errors = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            await self.async_set_unique_id(f"{self._data[CONF_BASE_URL]}|{email.lower()}")
            self._abort_if_unique_id_configured()
            meters, error = await _call_portal(
                self.hass, "async_get_meters", self._data[CONF_BASE_URL], email, user_input[CONF_PASSWORD]
            )
            if error is None:
                self._data |= {CONF_EMAIL: email, CONF_PASSWORD: user_input[CONF_PASSWORD]}
                self._meters = sorted(meters)
                if len(self._meters) > 1:
                    return await self.async_step_meters()
                return self._create([])
            errors["base"] = error
        suggested = {CONF_EMAIL: user_input[CONF_EMAIL]} if user_input else None
        return self.async_show_form(
            step_id="login",
            data_schema=self.add_suggested_values_to_schema(LOGIN, suggested),
            errors=errors,
            description_placeholders={"portal": self._title},
        )

    async def async_step_meters(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose meters when there are several."""
        errors = {}
        if user_input is not None:
            if user_input[CONF_METERS]:
                return self._create([m for m in self._meters if m not in user_input[CONF_METERS]])
            errors[CONF_METERS] = "select_meter"
        return self.async_show_form(
            step_id="meters",
            data_schema=vol.Schema(
                {vol.Required(CONF_METERS, default=self._meters): _meter_selector(self._meters)}
            ),
            errors=errors,
        )

    def _create(self, excluded: list[str]) -> ConfigFlowResult:
        return self.async_create_entry(
            title=self._title,
            data=self._data,
            options={CONF_INTERVAL: DEFAULT_INTERVAL, CONF_EXCLUDED_METERS: excluded},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The portal rejected the stored password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Enter a new password."""
        entry = self._get_reauth_entry()
        errors = {}
        if user_input is not None:
            _, error = await _call_portal(
                self.hass,
                "async_login",
                entry.data[CONF_BASE_URL],
                entry.data[CONF_EMAIL],
                user_input[CONF_PASSWORD],
            )
            if error is None:
                forget_rejected_login(self.hass, entry.entry_id)
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD}),
            errors=errors,
            description_placeholders={"email": entry.data[CONF_EMAIL], "portal": entry.title},
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the e-mail or password without waiting for the portal to reject them."""
        entry = self._get_reconfigure_entry()
        errors = {}
        email = entry.data[CONF_EMAIL]
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            unique_id = f"{entry.data[CONF_BASE_URL]}|{email.lower()}"
            await self.async_set_unique_id(unique_id)
            if unique_id != entry.unique_id:
                self._abort_if_unique_id_configured()
            # Another e-mail can mean another account, so check that it has a smart meter.
            action = "async_login" if unique_id == entry.unique_id else "async_get_meters"
            _, error = await _call_portal(
                self.hass, action, entry.data[CONF_BASE_URL], email, user_input[CONF_PASSWORD]
            )
            if error is None:
                forget_rejected_login(self.hass, entry.entry_id)
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=unique_id,
                    data_updates={CONF_EMAIL: email, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(LOGIN, {CONF_EMAIL: email}),
            errors=errors,
            description_placeholders={"portal": entry.title},
        )


class UsysOptionsFlow(OptionsFlowWithReload):
    """Change the settings. Each page saves only its own ones."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose what to change."""
        return self.async_show_menu(step_id="init", menu_options=["general", "leaks", "prices"])

    def _save(self, changes: Mapping[str, Any], replaced: Iterable[str] = ()) -> ConfigFlowResult:
        """Store the changes. Replaced options that are not among them are removed."""
        kept = {k: v for k, v in self.config_entry.options.items() if k not in replaced}
        return self.async_create_entry(data=kept | changes)

    async def async_step_general(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the interval and the tracked meters."""
        options = self.config_entry.options
        excluded = set(options.get(CONF_EXCLUDED_METERS, []))
        found: set[str] = set()
        if self.config_entry.state is ConfigEntryState.LOADED:
            found = self.config_entry.runtime_data.found_meters
        meters = found | excluded
        # Without a connection the meters are unknown; do not offer them.
        choose_meters = bool(found) and len(meters) > 1
        errors: dict[str, str] = {}
        if user_input is not None:
            if choose_meters:
                excluded = meters - set(user_input[CONF_METERS])
            if not choose_meters or user_input[CONF_METERS]:
                return self._save(
                    {CONF_INTERVAL: user_input[CONF_INTERVAL], CONF_EXCLUDED_METERS: sorted(excluded)}
                )
            errors[CONF_METERS] = "select_meter"
        schema: dict[Any, Any] = {vol.Required(CONF_INTERVAL, default=DEFAULT_INTERVAL): INTERVAL}
        if choose_meters:
            schema[vol.Required(CONF_METERS, default=sorted(meters - excluded))] = _meter_selector(meters)
        return self.async_show_form(
            step_id="general",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(schema), options if user_input is None else user_input
            ),
            errors=errors,
        )

    async def async_step_leaks(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the rules of the leak warnings."""
        if user_input is not None:
            # An emptied daily limit is not in the input, which turns its warning off.
            return self._save(user_input, replaced=[CONF_DAILY_LIMIT])
        schema = vol.Schema(
            {
                vol.Required(CONF_LEAK_WINDOW, default=DEFAULT_LEAK_WINDOW): LEAK_WINDOW,
                vol.Required(CONF_LEAK_TOLERANCE, default=DEFAULT_LEAK_TOLERANCE): LEAK_TOLERANCE,
                vol.Optional(CONF_DAILY_LIMIT): DAILY_LIMIT,
            }
        )
        return self.async_show_form(
            step_id="leaks",
            data_schema=self.add_suggested_values_to_schema(schema, self.config_entry.options),
        )

    async def async_step_prices(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Edit the list of water prices."""
        errors: dict[str, str] = {}
        if user_input is None:
            rows = _prices_to_form(self.config_entry.options.get(CONF_PRICES, []))
        else:
            # An emptied list can be missing in the input. Without prices, costs are not calculated.
            rows = user_input.get(CONF_PRICES, [])
            if isinstance(rows, Mapping):
                # The selector also accepts one row without a list.
                rows = [rows]
            prices, error = _prices_from_form(rows)
            if error is None:
                return self._save({CONF_PRICES: prices} if prices else {}, replaced=[CONF_PRICES])
            errors[CONF_PRICES] = error
        schema = vol.Schema({vol.Optional(CONF_PRICES): _prices_selector(self.hass.config.currency)})
        return self.async_show_form(
            step_id="prices",
            data_schema=self.add_suggested_values_to_schema(schema, {CONF_PRICES: rows}),
            errors=errors,
        )
