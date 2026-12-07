"""Solar of Things BLE integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv

from .ble import SolarOfThingsBLEClient
from .const import CONF_ADDRESS, CONF_AES_KEY, CONF_DTU_ID, DOMAIN
from .coordinator import SolarOfThingsBLECoordinator
from .protocol import derive_key, normalise_key
from .services import async_setup_services

PLATFORMS = [Platform.SENSOR]

# Everything is configured through the config entry; hassfest wants this declared.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register the write services (charge current, raw diagnostics)."""
    await async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one Solar of Things BLE data logger."""
    hass.data.setdefault(DOMAIN, {})
    raw_key = entry.data.get(CONF_AES_KEY)
    dtu_id = entry.data.get(CONF_DTU_ID)
    if raw_key:
        aes_key: str | None = normalise_key(raw_key)
    elif dtu_id:
        aes_key = derive_key(dtu_id)
    else:
        aes_key = None
    client = SolarOfThingsBLEClient(
        hass,
        entry.data[CONF_ADDRESS],
        aes_key,
    )
    coordinator = SolarOfThingsBLECoordinator(hass, client)
    await coordinator.async_config_entry_first_refresh()
    hass.data[DOMAIN][entry.entry_id] = {
        "client": client,
        "coordinator": coordinator,
    }
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload and release the BLE connection."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        data = hass.data[DOMAIN].pop(entry.entry_id, None)
        if data:
            await data["client"].async_disconnect()
    return unload_ok
