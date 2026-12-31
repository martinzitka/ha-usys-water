"""Czech water portals (USYS) for Home Assistant."""
from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import CONF_EXCLUDED_METERS, DOMAIN
from .coordinator import (
    UsysConfigEntry,
    UsysCoordinator,
    forget_history_failures,
    forget_rejected_login,
    meter_id,
)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: UsysConfigEntry) -> bool:
    """Set up one portal account."""
    coordinator = UsysCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    # A coordinator polls only while it has listeners. Keep polling with all entities disabled.
    entry.async_on_unload(coordinator.async_add_listener(lambda: None))

    registry = dr.async_get(hass)
    for name in entry.options.get(CONF_EXCLUDED_METERS, []):
        if device := registry.async_get_device(identifiers={(DOMAIN, meter_id(entry, name))}):
            registry.async_update_device(device.id, remove_config_entry_id=entry.entry_id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: UsysConfigEntry) -> bool:
    """Unload one portal account."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: UsysConfigEntry) -> None:
    """Forget what is kept outside the entry. Imported history stays."""
    forget_rejected_login(hass, entry.entry_id)
    forget_history_failures(hass, entry.entry_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: UsysConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Let the user delete a meter that the portal no longer reports."""
    current = {(DOMAIN, meter_id(entry, name)) for name in entry.runtime_data.data}
    return not device.identifiers & current
