"""Setup, options and re-authentication in the user interface."""
from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import date, datetime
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
    BooleanSelector,
    DateSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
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
    CONF_PRICE,
    CONF_PRICE_DELETE,
    CONF_PRICE_FIRST,
    CONF_PRICE_FROM,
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
    UTILITIES,
)
from .coordinator import UsysConfigEntry, create_session
from .portal import (
    PortalAuthError,
    PortalConnectionError,
    PortalFormatError,
    PortalNoDataError,
    UsysPortal,
    normalize_base_url,
)
from .usage import start_on_day, with_price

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
# Stands for the first price in the list of prices to delete. The others have their start.
FIRST_PRICE = "first"


def _meter_selector(meters: Iterable[str]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(options=sorted(meters), multiple=True, mode=SelectSelectorMode.LIST)
    )


def _describe_price(item: Mapping[str, Any], unit: str = "") -> str:
    """One price with its start, for example "120 CZK/m³ (2027-01-01)"."""
    text = f"{item['price']:g}{unit}"
    if item["from"]:
        start = dt_util.as_local(datetime.fromisoformat(item["from"]))
        # Only a price entered without a day starts within a day.
        text += f" ({start:%Y-%m-%d %H:%M})" if start.hour else f" ({start:%Y-%m-%d})"
    return text


def _describe_prices(prices: Iterable[Mapping[str, Any]], currency: str) -> str:
    """All prices, for example "100, 120 (2027-01-01) CZK/m³"."""
    text = ", ".join(_describe_price(item) for item in prices)
    return f"{text} {currency}/m³" if text else "–"


def _price_selector(prices: Iterable[Mapping[str, Any]], currency: str) -> SelectSelector:
    options = [
        SelectOptionDict(value=item["from"] or FIRST_PRICE, label=_describe_price(item, f" {currency}/m³"))
        for item in prices
    ]
    return SelectSelector(
        SelectSelectorConfig(options=options, multiple=True, mode=SelectSelectorMode.LIST)
    )


def _edit_prices(
    prices: list[dict[str, Any]], user_input: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Delete the selected prices, then add or update one. Return the prices and form errors."""
    price = user_input.get(CONF_PRICE)
    day = user_input.get(CONF_PRICE_FROM)
    first = user_input.get(CONF_PRICE_FIRST, False)
    deleted = user_input.get(CONF_PRICE_DELETE, [])
    errors = {}
    if price is None and (day or first):
        errors[CONF_PRICE] = "price_missing"
    if day and first:
        errors[CONF_PRICE_FROM] = "day_not_allowed"
    kept = [item for item in prices if (item["from"] or FIRST_PRICE) not in deleted]
    if kept and kept[0]["from"]:
        errors[CONF_PRICE_DELETE] = "first_price_needed"
    if errors or price is None:
        return kept, errors
    if first:
        start = None
    elif day:
        start = start_on_day(kept, dt_util.start_of_local_day(date.fromisoformat(day)))
    else:
        start = dt_util.utcnow()
    return with_price(kept, price, start), errors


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
    """Change the interval, the leak rules, the prices and the tracked meters."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        excluded = set(options.get(CONF_EXCLUDED_METERS, []))
        found: set[str] = set()
        if self.config_entry.state is ConfigEntryState.LOADED:
            found = self.config_entry.runtime_data.found_meters
        meters = found | excluded
        # Without a connection the meters are unknown; do not offer them.
        choose_meters = bool(found) and len(meters) > 1
        prices = options.get(CONF_PRICES, [])
        currency = self.hass.config.currency
        errors: dict[str, str] = {}
        if user_input is not None:
            new_prices, errors = _edit_prices(prices, user_input)
            if choose_meters:
                excluded = meters - set(user_input[CONF_METERS])
            if choose_meters and not user_input[CONF_METERS]:
                errors[CONF_METERS] = "select_meter"
            if not errors:
                # An emptied daily limit is not in the input, which turns its warning off.
                separate = (CONF_METERS, CONF_PRICE, CONF_PRICE_DELETE, CONF_PRICE_FIRST, CONF_PRICE_FROM)
                data = {k: v for k, v in user_input.items() if k not in separate}
                data[CONF_EXCLUDED_METERS] = sorted(excluded)
                if new_prices:
                    data[CONF_PRICES] = new_prices
                return self.async_create_entry(data=data)
        schema: dict[Any, Any] = {
            vol.Required(CONF_INTERVAL, default=DEFAULT_INTERVAL): INTERVAL,
            vol.Required(CONF_LEAK_WINDOW, default=DEFAULT_LEAK_WINDOW): LEAK_WINDOW,
            vol.Required(CONF_LEAK_TOLERANCE, default=DEFAULT_LEAK_TOLERANCE): LEAK_TOLERANCE,
            vol.Optional(CONF_DAILY_LIMIT): DAILY_LIMIT,
            vol.Optional(CONF_PRICE): _number(0.01, 1_000_000, "any", f"{currency}/m³"),
            vol.Optional(CONF_PRICE_FROM): DateSelector(),
        }
        if prices:
            schema[vol.Optional(CONF_PRICE_FIRST, default=False)] = BooleanSelector()
            schema[vol.Optional(CONF_PRICE_DELETE)] = _price_selector(prices, currency)
        if choose_meters:
            schema[vol.Required(CONF_METERS, default=sorted(meters - excluded))] = _meter_selector(meters)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(schema), options if user_input is None else user_input
            ),
            errors=errors,
            description_placeholders={"prices": _describe_prices(prices, currency)},
        )
