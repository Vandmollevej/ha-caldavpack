"""iCloud Calendar: your iCloud calendars as Home Assistant calendars, with full editing."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .client import ICloudClient
from .const import (
    CALDAV_URL,
    CONF_APP_PASSWORD,
    CONF_APPLE_ID,
    CONF_SERVER,
    DOMAIN,
    SERVICE_REFRESH,
)
from .coordinator import ICloudCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CALENDAR]

type ICloudConfigEntry = ConfigEntry[ICloudCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the refresh service once for the whole integration."""

    async def _refresh(_call: ServiceCall) -> None:
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            await entry.runtime_data.async_refresh()

    hass.services.async_register(DOMAIN, SERVICE_REFRESH, _refresh)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ICloudConfigEntry) -> bool:
    client = ICloudClient(
        async_get_clientsession(hass),
        entry.data[CONF_APPLE_ID],
        entry.data[CONF_APP_PASSWORD],
        entry.data.get(CONF_SERVER, CALDAV_URL),
    )
    coordinator = ICloudCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_options_changed))
    return True


async def _options_changed(hass: HomeAssistant, entry: ICloudConfigEntry) -> None:
    hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ICloudConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
