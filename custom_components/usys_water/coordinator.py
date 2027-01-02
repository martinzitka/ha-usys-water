"""Polling of a customer portal."""
from __future__ import annotations

import logging
import math
import random
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import CALLBACK_TYPE, CoreState, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_BASE_URL,
    CONF_EXCLUDED_METERS,
    CONF_INTERVAL,
    CONF_PRICES,
    DEFAULT_INTERVAL,
    DOMAIN,
    FIRST_RETRY,
    HISTORY_FAILURES,
    LOGIN_RETRY,
    MAX_JITTER,
)
from .history import MeterStatistics
from .portal import Meter, Period, PortalAuthError, PortalError, PortalPartialError, UsysPortal

_LOGGER = logging.getLogger(__name__)

type UsysConfigEntry = ConfigEntry[UsysCoordinator]


@dataclass
class RejectedLogin:
    """A rejected login, which is repeated once, and then only when the user reloads."""

    # Monotonic time, because the clock is often corrected while the system starts.
    # Infinite after the second rejection.
    retry_at: float
    options: Mapping[str, Any]
    stop_watching: CALLBACK_TYPE


# Kept by entry and outside the coordinator, because every attempt to set up an entry
# creates a new one, which would not know about the rejection.
REJECTED: HassKey[dict[str, RejectedLogin]] = HassKey(f"{DOMAIN}_rejected")
# Failed loads of older history in a row, by entry. Also survives a reload.
HISTORY_FAILED: HassKey[dict[str, int]] = HassKey(f"{DOMAIN}_history_failed")


def forget_rejected_login(hass: HomeAssistant, entry_id: str) -> None:
    """Permit a login at once, and one repeat if it is rejected."""
    if rejected := hass.data.get(REJECTED, {}).pop(entry_id, None):
        rejected.stop_watching()


def remember_rejected_login(hass: HomeAssistant, entry: UsysConfigEntry) -> None:
    """Wait before the repeat, unless the user reloads the entry."""

    @callback
    def state_changed() -> None:
        # Only a reload gets here. When Home Assistant repeats a failed setup by itself,
        # the entry does not become "not loaded" in between.
        if entry.state is not ConfigEntryState.NOT_LOADED:
            return
        if entry.options == rejected.options:
            rejected.retry_at = 0
        else:  # Reloaded only because of new options.
            rejected.options = entry.options

    rejected = RejectedLogin(
        time.monotonic() + LOGIN_RETRY.total_seconds(),
        entry.options,
        entry.async_on_state_change(state_changed),
    )
    hass.data.setdefault(REJECTED, {})[entry.entry_id] = rejected


def history_issue_id(entry_id: str) -> str:
    """ID of the repair issue about missing older history."""
    return f"history_failed_{entry_id}"


def forget_history_failures(hass: HomeAssistant, entry_id: str) -> None:
    """Start counting again and withdraw the message."""
    hass.data.get(HISTORY_FAILED, {}).pop(entry_id, None)
    ir.async_delete_issue(hass, DOMAIN, history_issue_id(entry_id))


def meter_id(entry: UsysConfigEntry, meter_name: str) -> str:
    """Meter numbers may repeat between utilities, so the portal is part of the ID."""
    return f"{urlsplit(entry.data[CONF_BASE_URL]).netloc}|{meter_name}"


def create_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """Session with its own cookies, so that accounts do not mix."""
    return async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar())


class UsysCoordinator(DataUpdateCoordinator[dict[str, Meter]]):
    """Data: tracked meters by name."""

    config_entry: UsysConfigEntry

    def __init__(self, hass: HomeAssistant, entry: UsysConfigEntry) -> None:
        self._interval = timedelta(hours=entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL))
        self._failures = 0
        self.found_meters: set[str] = set()
        self.portal = UsysPortal(
            create_session(hass),
            entry.data[CONF_BASE_URL],
            entry.data[CONF_EMAIL],
            entry.data[CONF_PASSWORD],
        )
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=self._next_interval()
        )

    def _next_interval(self) -> timedelta:
        return self._interval + random.random() * MAX_JITTER

    async def _async_update_data(self) -> dict[str, Meter]:
        self.update_interval = self._next_interval()
        entry_id = self.config_entry.entry_id
        rejected = self.hass.data.get(REJECTED, {}).get(entry_id)
        if rejected and rejected.retry_at == math.inf:
            raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="invalid_auth")
        # Home Assistant ignores the requested wait when setup fails during its start.
        if rejected and (remaining := rejected.retry_at - time.monotonic()) > 0:
            raise self._update_failed(
                PortalAuthError("the login was rejected, waiting before one more attempt"),
                timedelta(seconds=remaining),
            )
        try:
            meters = await self.portal.async_get_meters()
        except PortalAuthError as err:
            if rejected:
                rejected.retry_at = math.inf
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                ) from err
            remember_rejected_login(self.hass, self.config_entry)
            self.portal.allow_login()
            raise self._update_failed(err, LOGIN_RETRY) from err
        except PortalError as err:
            wait = min(FIRST_RETRY * 2**min(self._failures, 10), self._interval)
            self._failures += 1
            raise self._update_failed(err, wait) from err
        self._failures = 0
        forget_rejected_login(self.hass, entry_id)
        self.found_meters = set(meters)
        excluded = self.config_entry.options.get(CONF_EXCLUDED_METERS, [])
        tracked = {name: meter for name, meter in meters.items() if name not in excluded}
        if self.hass.state is CoreState.running:
            await self._store_statistics(tracked)
        else:
            self._store_statistics_after_start(tracked)
        return tracked

    def _update_failed(self, err: PortalError, wait: timedelta) -> UpdateFailed:
        return UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="update_failed",
            translation_placeholders={"error": str(err)},
            retry_after=(wait + random.random() * MAX_JITTER).total_seconds(),
        )

    def _store_statistics_after_start(self, meters: dict[str, Meter]) -> None:
        """The recorder stores nothing until Home Assistant has started.

        Waiting for it here would block the start, which waits for this integration.
        """

        @callback
        def store(hass: HomeAssistant) -> None:
            self.config_entry.async_create_background_task(
                hass, self._store_statistics(meters), f"{DOMAIN} statistics after start"
            )

        self.config_entry.async_on_unload(async_at_started(self.hass, store))

    async def _store_statistics(self, meters: dict[str, Meter]) -> None:
        try:
            await self._import_statistics(meters)
        except Exception:
            _LOGGER.exception("Storing statistics failed, will try again later")

    async def _import_statistics(self, meters: dict[str, Meter]) -> None:
        statistics = {
            name: MeterStatistics(self.hass, meter_id(self.config_entry, name), name) for name in meters
        }
        incomplete = [
            name for name, meter in meters.items()
            if await statistics[name].async_needs_history(meter.readings)
        ]
        history: dict[str, Meter] = {}
        if incomplete:
            # First run, or a long outage: load everything the portal offers, once.
            # Importing the recent part first would fix a wrong starting point.
            try:
                history = await self.portal.async_get_meters(Period.YEAR)
            except PortalError as err:
                # The sensors are fine. The next load tries again, nothing is lost.
                _LOGGER.warning("Loading older readings failed, will try again later: %s", err)
                self._history_failed(str(err))
                if isinstance(err, PortalPartialError):
                    history = err.meters
            else:
                if missing := [name for name in incomplete if name not in history]:
                    _LOGGER.warning("Older readings of %d meter(s) are missing", len(missing))
                    self._history_failed(f"no older readings of {len(missing)} meter(s)")
                else:
                    self._history_loaded()
            # Importing a meter without its history would look complete next time.
            # Meters that already have it do not have to wait for the others.
            meters = {
                name: meter for name, meter in meters.items()
                if name not in incomplete or name in history
            }
        else:
            self._history_loaded()
        for name, meter in meters.items():
            readings = meter.readings
            if name in incomplete:
                readings = history[name].readings | readings
            imported = await statistics[name].async_import(readings)
            if prices := self.config_entry.options.get(CONF_PRICES):
                await statistics[name].async_import_costs(prices, imported)

    def _history_failed(self, error: str) -> None:
        """Without older history the Energy panel gets nothing, so do not leave it to the log."""
        failures = self.hass.data.setdefault(HISTORY_FAILED, {})
        entry_id = self.config_entry.entry_id
        failures[entry_id] = failures.get(entry_id, 0) + 1
        if failures[entry_id] < HISTORY_FAILURES:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            history_issue_id(entry_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="history_failed",
            translation_placeholders={"title": self.config_entry.title, "error": error},
        )

    def _history_loaded(self) -> None:
        forget_history_failures(self.hass, self.config_entry.entry_id)
