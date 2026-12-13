from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest

from custom_components.wiim_wakeup_light.api import (
    CommandKind,
    WiimWakeUpLightApi,
    WiimWakeUpLightCommandError,
    WiimWakeUpLightConnectionError,
    WiimWakeUpLightInvalidResponse,
    WiimWakeUpLightUnsupportedDevice,
    brightness_ha_to_percent,
    brightness_percent_to_ha,
    build_turn_on_commands,
    format_rgb_hex,
    parse_light_state,
)


class FakeResponse:
    status = 200

    def __init__(self, body: str) -> None:
        self._body = body

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    async def text(self, *, encoding: str) -> str:
        assert encoding == "utf-8"
        return self._body


class FakeSession:
    def __init__(self, *responses: str) -> None:
        self._responses: Iterator[str] = iter(responses)
        self.requests: list[tuple[str, str, dict[str, Any]]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.requests.append((method, url, kwargs))
        return FakeResponse(next(self._responses))


def test_parse_get_light_info_distinguishes_result_from_power() -> None:
    state = parse_light_state(
        {
            "state": 0,
            "params": {
                "light_on": 1,
                "light_brig": 33,
                "light_color_RGB": {"R": 255, "G": 159, "B": 122},
                "light_mode": "Restore",
            },
        }
    )

    assert state.is_on is True
    assert state.brightness_percent == 33
    assert state.rgb_color == (255, 159, 122)
    assert state.effect == "Restore"


def test_parse_tolerates_string_numbers_unknown_and_missing_optional_keys() -> None:
    state = parse_light_state(
        {
            "light_on": "0",
            "light_brig": "52",
            "light_color_RGB": {"R": "1", "G": "02", "B": "255"},
            "new_firmware_field": {"anything": True},
        }
    )

    assert state.is_on is False
    assert state.brightness_percent == 52
    assert state.rgb_color == (1, 2, 255)
    assert state.effect is None
    assert state.sleep_mode is None


@pytest.mark.parametrize(
    ("percent", "expected"),
    [(0, 0), (1, 3), (50, 128), (100, 255), (120, 255)],
)
def test_brightness_percent_to_ha(percent: int, expected: int) -> None:
    assert brightness_percent_to_ha(percent) == expected


@pytest.mark.parametrize(
    ("brightness", "expected"),
    [(0, 1), (1, 1), (128, 50), (254, 100), (255, 100), (300, 100)],
)
def test_brightness_ha_to_percent(brightness: int, expected: int) -> None:
    assert brightness_ha_to_percent(brightness) == expected


def test_rgb_is_zero_padded_lowercase_hex() -> None:
    assert format_rgb_hex((0, 1, 255)) == "0001ff"


def test_rgb_validation() -> None:
    with pytest.raises(ValueError):
        format_rgb_hex((0, -1, 256))


def test_rgb_overrides_effect_and_brightness_is_last() -> None:
    commands = build_turn_on_commands(
        effect="Sunrise", rgb_color=(255, 159, 122), brightness=128
    )

    assert [command.kind for command in commands] == [
        CommandKind.RGB,
        CommandKind.BRIGHTNESS,
    ]
    assert commands[-1].value == 50


def test_effect_without_rgb_still_precedes_brightness() -> None:
    commands = build_turn_on_commands(effect="Restore", brightness=128)
    assert [c.kind for c in commands] == [CommandKind.EFFECT, CommandKind.BRIGHTNESS]


def test_plain_turn_on_uses_power_command() -> None:
    assert build_turn_on_commands()[0].kind is CommandKind.POWER


@pytest.mark.asyncio
async def test_effect_and_rgb_wire_commands_keep_literal_colons() -> None:
    session = FakeSession('{"state": 0}', '{"state": "0"}')
    api = WiimWakeUpLightApi(session, "192.0.2.1")  # type: ignore[arg-type]

    await api.async_set_effect("Sunrise")
    await api.async_set_rgb((0, 1, 255))

    assert session.requests[0][0] == "POST"
    assert session.requests[0][2]["data"] == (
        "command=enterLightMode:14:speed:10:duration:1:style:1"
    )
    assert session.requests[0][2]["headers"] == {
        "Content-Type": "application/x-www-form-urlencoded"
    }
    assert session.requests[1][2]["data"] == ("command=setLightDisplayColor:0001ff")


@pytest.mark.asyncio
async def test_invalid_json_is_reported_without_content_type_dependency() -> None:
    api = WiimWakeUpLightApi(FakeSession("not json"), "192.0.2.1")  # type: ignore[arg-type]

    with pytest.raises(WiimWakeUpLightInvalidResponse):
        await api.async_get_light_info()


@pytest.mark.asyncio
async def test_nonzero_command_result_is_an_error() -> None:
    api = WiimWakeUpLightApi(FakeSession('{"state": 5}'), "192.0.2.1")  # type: ignore[arg-type]

    with pytest.raises(WiimWakeUpLightCommandError):
        await api.async_set_power(is_on=False)


async def test_https_probe_and_wire_format_without_upnp() -> None:
    """Inspect the actual URLs and POST payloads that aiohttp prepares."""
    replies = iter(
        [
            {"project": "WiiM_Light", "uuid": "11223344556677889900AABB"},
            {"state": "0", "params": {"light_on": 0}},
            {"state": 0},
            {"state": 0},
            {"state": 0},
            {"state": 0},
        ]
    )
    sent = []

    async def capture(request: aiohttp.ClientRequest, _handler: Any) -> Any:
        assert request.ssl is False
        assert request.url.scheme == "https"
        assert request.url.host == "192.0.2.1"
        assert request.url.port == 443
        body = None
        if request.method == "POST":
            assert (
                request.headers["Content-Type"] == "application/x-www-form-urlencoded"
            )
            body = request.body.decode()
        sent.append((request.method, request.url.raw_path_qs, body))
        response = MagicMock(spec=aiohttp.ClientResponse, status=200, connection=None)
        response._raw_cookie_headers = ()
        response.__aenter__.return_value = response
        response.text.return_value = json.dumps(next(replies))
        return response

    async with aiohttp.ClientSession(middlewares=(capture,)) as session:
        api = WiimWakeUpLightApi(session, "192.0.2.1")
        description = await api.async_probe()
        assert description.udn == "uuid:11223344-5566-7788-9900-AABB11223344"
        await api.async_set_power(is_on=True)
        await api.async_set_rgb((0, 1, 255))
        await api.async_set_brightness(42)
        await api.async_set_power(is_on=False)

    post = "/httpapi.asp?path=wakeuplight"
    assert sent == [
        ("GET", "/httpapi.asp?command=getStatusEx", None),
        ("GET", "/httpapi.asp?command=getLightInfo", None),
        ("POST", post, "command=setLightOn:1"),
        ("POST", post, "command=setLightDisplayColor:0001ff"),
        ("GET", "/httpapi.asp?command=setLightBrightness:42", None),
        ("POST", post, "command=setLightOn:0"),
    ]


async def test_probe_rejects_audio_device_before_light_requests() -> None:
    session = FakeSession('{"project":"WiiM_Pro"}')
    api = WiimWakeUpLightApi(session, "192.0.2.1")
    with pytest.raises(WiimWakeUpLightUnsupportedDevice):
        await api.async_probe()
    assert len(session.requests) == 1


@pytest.mark.parametrize(
    "body",
    [
        '{"state":1,"params":{"light_on":1}}',
        '{"params":{"light_on":1}}',
        '{"state":0,"light_on":1}',
        '{"state":0,"params":{"light_on":2}}',
        '{"state":0,"params":null}',
        "[]",
    ],
)
async def test_reject_invalid_http_state(body: str) -> None:
    api = WiimWakeUpLightApi(FakeSession(body), "192.0.2.1")
    with pytest.raises(WiimWakeUpLightInvalidResponse):
        await api.async_get_light_info()


async def test_unknown_command_is_a_device_rejection() -> None:
    api = WiimWakeUpLightApi(FakeSession("unknown command"), "192.0.2.1")
    with pytest.raises(WiimWakeUpLightCommandError):
        await api.async_set_rgb((1, 2, 3))


async def test_direct_zero_percent_sends_power_off() -> None:
    session = FakeSession('{"state":0}')
    api = WiimWakeUpLightApi(session, "192.0.2.1")
    await api.async_set_brightness(0)
    assert len(session.requests) == 1
    assert session.requests[0][0] == "POST"
    assert session.requests[0][2]["data"] == "command=setLightOn:0"


async def test_redirect_is_not_a_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeResponse, "status", 302)
    session = FakeSession('{"state":0}')
    api = WiimWakeUpLightApi(session, "192.0.2.1")
    with pytest.raises(WiimWakeUpLightInvalidResponse):
        await api.async_set_power(is_on=True)
    assert session.requests[0][2]["allow_redirects"] is False


async def test_connection_timeout() -> None:
    session = MagicMock()
    session.request.side_effect = TimeoutError
    api = WiimWakeUpLightApi(session, "192.0.2.1")
    with pytest.raises(WiimWakeUpLightConnectionError):
        await api.async_get_light_info()
