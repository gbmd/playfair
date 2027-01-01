"""Fixtures for Loewe klang tests."""

from __future__ import annotations

import plistlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

# Import our package before the HA test harness puts its own testing_config
# custom_components directory first on sys.path.
import custom_components  # noqa: F401
from custom_components.playfair.cast import CastSnapshot
from custom_components.playfair.const import DOMAIN
from custom_components.playfair.playfi import PlayFiInfo, PlayFiState, Preset
from custom_components.playfair.upnp import UPNP_PORT_RANGE

pytest_plugins = ["pytest_homeassistant_custom_component"]

FIXTURES = Path(__file__).parent / "fixtures"
HOST = "192.0.2.10"
UDN = "3d62cbc4-32f8-4fbc-8618-0a1b2c3d4e5f"
CAST_UUID = "00000000-0000-4000-8000-000000000001"
ENTITY_ID = "media_player.loewe_klang_mr3"


def at_port(port: int, path: str, host: str = HOST) -> re.Pattern[str]:
    """A URL the aiohttp mocker matches including its port."""
    return re.compile(rf"^http://{re.escape(host)}:{port}{re.escape(path)}$")


def find_device(hass, identifier: str) -> dr.DeviceEntry | None:
    """A device of this integration; works on every Home Assistant version."""
    return next(
        (
            device
            for entry in hass.config_entries.async_entries(DOMAIN)
            for device in dr.async_entries_for_config_entry(
                dr.async_get(hass), entry.entry_id
            )
            if (DOMAIN, identifier) in device.identifiers
        ),
        None,
    )


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable loading custom_components in every test."""
    yield


@pytest.fixture(autouse=True)
def skip_frontend_dependencies(hass):
    """Skip frontend setup and card registration, which need hass_frontend."""
    hass.config.components.add("frontend")
    with patch("custom_components.playfair.async_register_cards"):
        yield


class FakeSpeaker:
    """Serves recorded responses from a real klang mr3 and records SOAP calls."""

    def __init__(
        self,
        mock: AiohttpClientMocker,
        port: int = 49152,
        *,
        host: str = HOST,
        udn: str = UDN,
        name: str = "Loewe klang mr3",
        mac: str = "60:B6:06:00:00:01",
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self.responses: dict[str, str] = {
            name: fixture(f"{name}.xml")
            for name in (
                "GetTransportInfo",
                "GetPositionInfo",
                "GetMediaInfo",
                "GetCurrentTransportActions",
                "GetTransportSettings",
                "GetVolume",
                "GetMute",
            )
        }
        self.down = False
        # The mocker ignores ports unless the URL is a pattern.
        description = (
            fixture("description.xml")
            .replace(UDN, udn)
            .replace("<friendlyName>Loewe klang mr3<", f"<friendlyName>{name}<")
        )
        mock.get(at_port(port, "/description.xml", host), text=description)
        # Nothing on the other ports a moved renderer is looked for on.
        for other in UPNP_PORT_RANGE:
            if other != port:
                mock.get(at_port(other, "/description.xml", host), status=404)
        mock.get(
            f"http://{host}:8008/setup/eureka_info",
            json={
                "ssdp_udn": CAST_UUID,
                "mac_address": mac,
                "name": name,
                "cast_build_revision": "1.56.310669",
                "build_version": "310669",
                "has_update": False,
            },
        )
        self.airplay_flags = 0x404
        # What the AirPlay /info plist reports as brand and model.
        self.airplay_manufacturer = "LOEWE"
        self.airplay_model = "MR3_GC"
        mock.get(f"http://{host}:7000/info", side_effect=self._airplay_info)
        for path in ("AVTransport1", "RenderingControl1"):
            mock.post(
                at_port(port, f"/upnp/control/{path}", host), side_effect=self._handle
            )

    async def _handle(
        self, method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        if self.down:
            raise aiohttp.ClientConnectionError("Connection refused")
        body = data.decode() if isinstance(data, bytes) else str(data)
        action = re.search(r"<u:(\w+) ", body).group(1)
        self.calls.append((action, body))
        text = self.responses.get(action)
        if text is None:
            text = (
                f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                f'<u:{action}Response xmlns:u="urn:upnp-org:serviceId:X"></u:{action}Response>'
                f"</s:Body></s:Envelope>"
            )
        return AiohttpClientMockResponse(method, url, text=text)

    async def _airplay_info(
        self, method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        body = plistlib.dumps(
            {
                "model": self.airplay_model,
                "firmwareRevision": "50871009",
                "manufacturer": self.airplay_manufacturer,
                "statusFlags": self.airplay_flags,
            },
            fmt=plistlib.FMT_BINARY,
        )
        return AiohttpClientMockResponse(method, url, response=body)

    def actions(self) -> list[str]:
        return [a for a, _ in self.calls if not a.startswith("Get")]

    def set_playing(self) -> None:
        self.responses["GetTransportInfo"] = self.responses["GetTransportInfo"].replace(
            "STOPPED", "PLAYING"
        )
        self.responses["GetPositionInfo"] = fixture("GetPositionInfo_playing.xml")


@pytest.fixture
def speaker(aioclient_mock: AiohttpClientMocker) -> FakeSpeaker:
    return FakeSpeaker(aioclient_mock)


class FakeCast:
    """Stand-in for CastBridge."""

    instance: FakeCast | None = None

    def __init__(
        self, hass, host: str, uuid: str, on_update: Callable[[CastSnapshot], None]
    ) -> None:
        self.on_update = on_update
        self.snapshot = CastSnapshot(connected=True, volume=0.3, muted=False)
        for name in (
            "async_play",
            "async_pause",
            "async_stop_media",
            "async_next",
            "async_previous",
            "async_seek",
            "async_stop",
        ):
            setattr(self, name, AsyncMock())
        self.async_set_volume = AsyncMock(return_value=True)
        self.async_set_mute = AsyncMock(return_value=True)
        self.async_play_url = AsyncMock(return_value=True)
        FakeCast.instance = self

    async def async_start(self) -> None:
        self.on_update(self.snapshot)

    def push(self, **changes: Any) -> None:
        self.snapshot = CastSnapshot(**{**self.snapshot.__dict__, **changes})
        self.on_update(self.snapshot)


@pytest.fixture
def cast():
    with patch("custom_components.playfair.CastBridge", FakeCast):
        yield FakeCast


class FakePlayFiListener:
    """Stand-in for the UDP listener; lets tests push announce states."""

    instance: FakePlayFiListener | None = None
    # The latest listener of each host, for tests with several speakers.
    by_host: dict[str, FakePlayFiListener] = {}

    def __init__(self, host: str, on_state: Callable[[PlayFiState], None]) -> None:
        self.on_state = on_state
        self.closed = False
        FakePlayFiListener.instance = self
        FakePlayFiListener.by_host[host] = self

    def close(self) -> None:
        self.closed = True

    def push(self, state: PlayFiState) -> None:
        self.on_state(state)


@pytest.fixture(autouse=True)
def playfi_listener():
    """Patch the Play-Fi listener so setup never touches a real socket."""
    FakePlayFiListener.instance = None
    FakePlayFiListener.by_host = {}

    async def _create(host, on_state, *, device_id=None):
        return FakePlayFiListener(host, on_state)

    with patch(
        "custom_components.playfair.async_create_listener", side_effect=_create
    ):
        yield FakePlayFiListener


class FakePlayFiControl:
    """Stand-in for the Play-Fi control-port reads and preset playback."""

    def __init__(self) -> None:
        self.info = PlayFiInfo(
            session_state="available",
            headfi_input="AUX",
            cast_enabled=True,
            cast_reporting_enabled=True,
            cast_version=156,
            crossover=0,
        )
        self.presets: list[Preset] = []
        self.info_error: Exception | None = None
        self.presets_error: Exception | None = None
        self.played: list[int] = []
        self.saved: list[tuple[str, list[tuple[str, str]]]] = []
        self.save_error: Exception | None = None
        self.session_state = "paired"
        self.volumes: list[tuple[str, int]] = []
        self.volume_error: Exception | None = None
        self.info_reads = 0
        self.preset_reads = 0

    async def get_info(self, host: str) -> PlayFiInfo:
        self.info_reads += 1
        if self.info_error:
            raise self.info_error
        return self.info

    async def get_presets(self, host: str) -> list[Preset]:
        self.preset_reads += 1
        if self.presets_error:
            raise self.presets_error
        return list(self.presets)

    async def play_preset(self, host: str, position: int) -> None:
        self.played.append(position)

    async def save_preset(self, host: str, fields: list[tuple[str, str]]) -> None:
        if self.save_error:
            raise self.save_error
        self.saved.append((host, fields))

    async def set_own_volume(self, host: str, volume: int) -> None:
        if self.volume_error:
            raise self.volume_error
        self.volumes.append((host, volume))

    async def get_session_state(self, host: str) -> str:
        return self.session_state


@pytest.fixture(autouse=True)
def playfi_control():
    """Patch the Play-Fi control reads so setup never opens a TCP connection."""
    fake = FakePlayFiControl()
    with (
        patch(
            "custom_components.playfair.coordinator.async_get_info",
            side_effect=fake.get_info,
        ),
        patch(
            "custom_components.playfair.coordinator.async_get_presets",
            side_effect=fake.get_presets,
        ),
        patch(
            "custom_components.playfair.media_player.async_play_preset",
            side_effect=fake.play_preset,
        ),
        patch(
            "custom_components.playfair.media_player.async_save_preset",
            side_effect=fake.save_preset,
        ),
        patch(
            "custom_components.playfair.preset_sync.async_save_preset",
            side_effect=fake.save_preset,
        ),
        patch(
            "custom_components.playfair.media_player.async_get_session_state",
            side_effect=fake.get_session_state,
        ),
        patch(
            "custom_components.playfair.media_player.async_set_own_volume",
            side_effect=fake.set_own_volume,
        ),
        patch("custom_components.playfair.media_player.PRESET_START_CHECK", 0),
    ):
        yield fake
