"""The WiiM Wake-up Light integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    WiimWakeUpLightApi,
    WiimWakeUpLightError,
    WiimWakeUpLightUnsupportedDevice,
)
from .const import DOMAIN
from .coordinator import WiimWakeUpLightCoordinator
from .models import WiimWakeUpLightRuntimeData

try:
    from . import upnp
except ModuleNotFoundError as err:
    if err.name != "async_upnp_client":
        raise
    upnp = None

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.LIGHT]


@dataclass(slots=True)
class _DomainData:
    """Domain-level resources shared by all configured lamps."""

    event_manager: upnp.EventServerManager
    entries: set[str] = field(default_factory=set)


type WiimWakeUpLightConfigEntry = ConfigEntry[WiimWakeUpLightRuntimeData]


async def async_setup_entry(
    hass: HomeAssistant, entry: WiimWakeUpLightConfigEntry
) -> bool:
    """Set up a WiiM Wake-up Light from a config entry."""
    session = async_get_clientsession(hass)
    host = entry.data[CONF_HOST]
    api = WiimWakeUpLightApi(session, host)
    try:
        description = await api.async_get_identity()
    except WiimWakeUpLightUnsupportedDevice as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="not_supported",
        ) from err
    except WiimWakeUpLightError as err:
        raise ConfigEntryNotReady(str(err)) from err

    if entry.unique_id and entry.unique_id != description.udn:
        raise ConfigEntryNotReady("The host now identifies a different lamp")

    coordinator = WiimWakeUpLightCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()

    subscription = None
    if upnp is not None:
        domain_data: _DomainData | None = hass.data.get(DOMAIN)
        if domain_data is None:
            domain_data = _DomainData(upnp.EventServerManager(hass, session))
            hass.data[DOMAIN] = domain_data
        subscription = upnp.WiimWakeUpLightSubscription(
            hass,
            entry,
            domain_data.event_manager,
            host,
            api.description_url,
            coordinator.async_handle_push,
        )
        coordinator.subscription = subscription
    else:
        _LOGGER.debug("No UPnP client. The lamp will use HTTPS only")

    entry.runtime_data = WiimWakeUpLightRuntimeData(
        coordinator=coordinator,
        description=description,
        subscription=subscription,
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if subscription is not None:
        domain_data.entries.add(entry.entry_id)
        subscription.async_schedule_start()
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: WiimWakeUpLightConfigEntry
) -> bool:
    """Unload a WiiM Wake-up Light config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False

    if entry.runtime_data.subscription is None:
        return True
    await entry.runtime_data.subscription.async_stop()
    domain_data: _DomainData = hass.data[DOMAIN]
    domain_data.entries.discard(entry.entry_id)
    if not domain_data.entries:
        await domain_data.event_manager.async_close()
        hass.data.pop(DOMAIN, None)
    return True
