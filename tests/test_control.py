"""Exercise the light entity, coordinator and HTTP client with a simulated lamp."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components import wiim_wakeup_light as integration
from custom_components.wiim_wakeup_light.api import (
    WiimWakeUpLightApi,
    WiimWakeUpLightCommandError,
    WiimWakeUpLightConnectionError,
    parse_device_description,
    parse_light_state,
)
from custom_components.wiim_wakeup_light.config_flow import WiimWakeUpLightConfigFlow
from custom_components.wiim_wakeup_light.const import (
    FALLBACK_POLL_INTERVAL,
    HTTP_POLL_INTERVAL,
)
from custom_components.wiim_wakeup_light.coordinator import WiimWakeUpLightCoordinator
from custom_components.wiim_wakeup_light.light import WiimWakeUpLightEntity
from custom_components.wiim_wakeup_light.models import WiimWakeUpLightRuntimeData

HOST = "192.0.2.1"
STATUS = {"project": "WiiM_Light", "upnp_uuid": "uuid:lamp", "DeviceName": "Lamp"}


class Lamp:
    """Simulate per-mode brightness memory, asynchronous updates and failures."""

    def __init__(self) -> None:
        self.params = {
            "light_on": 1,
            "light_brig": 53,
            "light_mode": "Restore",
            "light_color_RGB": {"R": 255, "G": 255, "B": 255},
        }
        self.calls: list[str] = []
        self.reject: str | None = None
        self.offline = False
        self.stale_reads = 0
        self.push = None

    def request(self, method: str, url: str, **kwargs: Any) -> MagicMock:
        if method == "POST":
            assert url == f"https://{HOST}/httpapi.asp?path=wakeuplight"
            command = kwargs["data"].removeprefix("command=")
        else:
            assert method == "GET"
            assert url == f"https://{HOST}/httpapi.asp"
            command = kwargs["params"]["command"]
        self.calls.append(command)
        if self.offline:
            raise TimeoutError
        response = MagicMock(status=200)
        response.__aenter__.return_value = response
        response.text = AsyncMock(
            side_effect=lambda **_: json.dumps(self.reply(command))
        )
        return response

    def reply(self, command: str) -> dict[str, Any]:
        if command == self.reject:
            return {"state": 9}
        if command == "getStatusEx":
            return STATUS
        if command == "getLightInfo":
            if self.stale_reads:
                self.stale_reads -= 1
                return {"state": 0, "params": {**self.params, "light_brig": 99}}
            return {"state": 0, "params": self.params}
        name, value = command.split(":")
        if name == "setLightOn":
            self.params["light_on"] = int(value)
        elif name == "setLightBrightness":
            assert 1 <= int(value) <= 100
            self.params["light_brig"] = int(value)
        elif name == "setLightDisplayColor":
            self.params.update(
                light_on=1,
                light_brig=74,
                light_mode="My favorite",
                light_color_RGB=dict(zip("RGB", bytes.fromhex(value), strict=True)),
            )
            if self.push:
                self.push(parse_light_state(self.params))
        else:
            pytest.fail(f"Unexpected command {command}")
        return {"state": 0}


@pytest.fixture
def lamp() -> Lamp:
    return Lamp()


@pytest.fixture
def coordinator(lamp: Lamp) -> WiimWakeUpLightCoordinator:
    coordinator = WiimWakeUpLightCoordinator(
        MagicMock(), MagicMock(title="Lamp"), WiimWakeUpLightApi(lamp, HOST)
    )
    coordinator.data = parse_light_state(lamp.params)
    return coordinator


@pytest.fixture
def light(coordinator: WiimWakeUpLightCoordinator) -> WiimWakeUpLightEntity:
    return WiimWakeUpLightEntity(
        WiimWakeUpLightRuntimeData(
            coordinator, parse_device_description(None, STATUS, HOST), None
        )
    )


async def test_power_and_brightness_from_off(lamp, light) -> None:
    await light.async_turn_off()
    assert light.is_on is False
    await light.async_turn_on(brightness=1)
    assert light.is_on is True
    assert light.brightness == 3
    await light.async_turn_on(brightness=255)
    assert light.brightness == 255
    await light.async_turn_on(brightness=0, rgb_color=(12, 0, 19))
    assert light.is_on is False
    await light.async_turn_on()
    assert light.is_on is True
    assert lamp.calls == [
        "setLightOn:0",
        "getLightInfo",
        "setLightOn:1",
        "setLightBrightness:1",
        "getLightInfo",
        "setLightBrightness:100",
        "getLightInfo",
        "setLightOn:0",
        "getLightInfo",
        "setLightOn:1",
        "getLightInfo",
    ]


async def test_color_only_preserves_real_level_across_modes(lamp, light) -> None:
    lamp.params["light_brig"] = 48  # A button changed the level since the last poll.
    await light.async_turn_on(rgb_color=[0, 1, 255])
    assert lamp.calls == [
        "getLightInfo",
        "setLightDisplayColor:0001ff",
        "setLightBrightness:48",
        "getLightInfo",
    ]
    assert light.rgb_color == (0, 1, 255)
    assert light.brightness == 122
    assert light.effect == "My favorite"


async def test_intermediate_push_cannot_suppress_readback(lamp, light) -> None:
    coordinator = light.coordinator
    updates = []

    def push(state):
        coordinator.async_handle_push(state)
        updates.append(coordinator.data.brightness_percent)

    lamp.push = push
    await light.async_turn_on(rgb_color=(255, 220, 186), brightness=222)
    assert updates == [53]
    assert lamp.calls == [
        "setLightDisplayColor:ffdcba",
        "setLightBrightness:87",
        "getLightInfo",
    ]
    assert light.brightness == 222
    assert light.rgb_color == (255, 220, 186)
    coordinator.async_handle_push(replace(coordinator.data, is_on=False))
    assert light.is_on is False


async def test_concurrent_requests_and_poll_do_not_interleave(
    lamp, coordinator
) -> None:
    gate = asyncio.Event()
    started = asyncio.Event()
    set_rgb = coordinator.api.async_set_rgb

    async def hold_rgb(color):
        await set_rgb(color)
        started.set()
        await gate.wait()

    coordinator.api.async_set_rgb = hold_rgb
    first = asyncio.create_task(
        coordinator.async_control(rgb_color=(255, 159, 122), brightness=128)
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    second = asyncio.create_task(coordinator.async_control(brightness=0))
    poll = asyncio.create_task(coordinator._async_update_data())
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(first, second, poll)
    assert lamp.calls == [
        "setLightDisplayColor:ff9f7a",
        "setLightBrightness:50",
        "getLightInfo",
        "setLightOn:0",
        "getLightInfo",
        "getLightInfo",
    ]
    assert not coordinator.data.is_on


async def test_partial_failure_reports_real_state(lamp, light) -> None:
    lamp.reject = "setLightBrightness:50"
    with pytest.raises(HomeAssistantError) as err:
        await light.async_turn_on(rgb_color=(5, 10, 15), brightness=128)
    assert isinstance(err.value.__cause__, WiimWakeUpLightCommandError)
    assert lamp.calls == [
        "setLightDisplayColor:050a0f",
        "setLightBrightness:50",
        "getLightInfo",
    ]
    assert light.rgb_color == (5, 10, 15)
    assert light.coordinator.data.brightness_percent == 74
    assert light.available


@pytest.mark.parametrize("stale_reads", [1, 2])
async def test_retry_only_the_read(lamp, coordinator, stale_reads, monkeypatch) -> None:
    monkeypatch.setattr(integration.coordinator, "READBACK_RETRY_SECONDS", 0)
    lamp.stale_reads = stale_reads
    if stale_reads == 2:
        with pytest.raises(WiimWakeUpLightCommandError):
            await coordinator.async_control(brightness=128)
        assert coordinator.data.brightness_percent == 99
    else:
        await coordinator.async_control(brightness=128)
        assert coordinator.data.brightness_percent == 50
    assert lamp.calls == ["setLightBrightness:50", "getLightInfo", "getLightInfo"]


async def test_offline_then_poll_recovery(lamp, coordinator) -> None:
    lamp.offline = True
    with pytest.raises(WiimWakeUpLightConnectionError):
        await coordinator.async_control(brightness=0)
    assert not coordinator.last_update_success
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    lamp.offline = False
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data.is_on
    assert coordinator.update_interval == HTTP_POLL_INTERVAL
    coordinator.subscription = MagicMock(active=True)
    await coordinator._async_update_data()
    assert coordinator.update_interval == FALLBACK_POLL_INTERVAL


async def test_entry_works_without_upnp(monkeypatch, lamp) -> None:
    hass = MagicMock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    entry = MagicMock(title="Lamp", data={"host": HOST}, unique_id="uuid:lamp")
    entry.state = ConfigEntryState.SETUP_IN_PROGRESS
    monkeypatch.setattr(integration, "async_get_clientsession", lambda _: lamp)
    monkeypatch.setattr(integration, "upnp", None)
    assert await integration.async_setup_entry(hass, entry)
    assert lamp.calls == ["getStatusEx", "getLightInfo"]
    assert entry.runtime_data.subscription is None
    hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
        entry, ["light"]
    )
    assert await integration.async_unload_entry(hass, entry)
    entry.unique_id = "uuid:other"
    with pytest.raises(ConfigEntryNotReady):
        await integration.async_setup_entry(hass, entry)
    assert lamp.calls[-1] == "getStatusEx"


@pytest.mark.parametrize(
    "host", ["https://lamp.local", "lamp.local:443", "lamp?command=x", "user@lamp"]
)
async def test_invalid_host_never_reaches_http_client(host, monkeypatch) -> None:
    flow = WiimWakeUpLightConfigFlow()
    probe = AsyncMock()
    monkeypatch.setattr(flow, "_async_probe", probe)
    result = await flow.async_step_user({"host": host})
    assert result["errors"] == {"host": "invalid_host"}
    probe.assert_not_called()
