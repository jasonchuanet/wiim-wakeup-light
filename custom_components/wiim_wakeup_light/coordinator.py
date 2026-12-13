"""State coordinator for the WiiM Wake-up Light integration."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    WiimWakeUpLightApi,
    WiimWakeUpLightCommandError,
    WiimWakeUpLightError,
    build_turn_on_commands,
    matches_commands,
)
from .const import FALLBACK_POLL_INTERVAL, HTTP_POLL_INTERVAL, READBACK_RETRY_SECONDS
from .models import WiimWakeUpLightState

if TYPE_CHECKING:
    from .upnp import WiimWakeUpLightSubscription

_LOGGER = logging.getLogger(__name__)


class WiimWakeUpLightCoordinator(DataUpdateCoordinator[WiimWakeUpLightState]):
    """Use HTTPS for state and control, with optional push updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: WiimWakeUpLightApi,
    ) -> None:
        """Initialize one lock per lamp for reads and compound writes."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{entry.title} light",
            update_interval=HTTP_POLL_INTERVAL,
            always_update=False,
        )
        self.api = api
        self.subscription: WiimWakeUpLightSubscription | None = None
        self._io_lock = asyncio.Lock()

    async def _async_update_data(self) -> WiimWakeUpLightState:
        """Poll the lamp and retry optional push setup after recovery."""
        async with self._io_lock:
            try:
                state = await self.api.async_get_light_info()
            except WiimWakeUpLightError as err:
                raise UpdateFailed(str(err)) from err

        if self.subscription is not None and self.subscription.active:
            self.update_interval = FALLBACK_POLL_INTERVAL
        else:
            self.update_interval = HTTP_POLL_INTERVAL
            if self.subscription is not None:
                self.subscription.async_schedule_start()
        return state

    @callback
    def async_handle_push(self, state: WiimWakeUpLightState) -> None:
        """Ignore intermediate events until the final HTTPS read completes."""
        if not self._io_lock.locked():
            self.async_set_updated_data(state)

    async def _async_read_state(self) -> WiimWakeUpLightState:
        """Mark the entity unavailable if a command state check fails."""
        try:
            return await self.api.async_get_light_info()
        except WiimWakeUpLightError as err:
            self.async_set_update_error(err)
            raise

    async def async_control(
        self,
        *,
        effect: str | None = None,
        rgb_color: tuple[int, int, int] | None = None,
        brightness: int | None = None,
    ) -> None:
        """Apply one HA request and publish only state from the lamp."""
        async with self._io_lock:
            current = self.data
            if rgb_color is not None and brightness is None:
                # A physical button can change the level between polls.
                current = await self._async_read_state()
            commands = build_turn_on_commands(
                current=current,
                effect=effect,
                rgb_color=rgb_color,
                brightness=brightness,
            )
            try:
                await self.api.async_execute(commands)
            except WiimWakeUpLightError:
                # A failed second command does not undo the first command.
                try:
                    self.async_set_updated_data(await self._async_read_state())
                except WiimWakeUpLightError:
                    _LOGGER.debug("The lamp did not report its state after an error")
                raise

            state = await self._async_read_state()
            if not matches_commands(state, commands):
                # Some responses precede the final hardware update. Retry only the read.
                await asyncio.sleep(READBACK_RETRY_SECONDS)
                state = await self._async_read_state()
            self.async_set_updated_data(state)
            if not matches_commands(state, commands):
                raise WiimWakeUpLightCommandError(
                    "The lamp reported a different state after the command"
                )
