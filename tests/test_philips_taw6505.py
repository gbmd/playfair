"""Recorded responses from a Philips TAW6505, replayed through the real parsers.

The fixtures under ``fixtures/philips_taw6505/`` were captured from hardware and
sanitised: addresses are in the documentation range, and serial numbers, MAC
addresses, device IDs, keys and track data are replaced. They pin the model
differences the catalog entry relies on: the AirPlay info names
``Philips``/``W6505_GC``, and the renderer is not on 49152.
"""

from __future__ import annotations

import ipaddress
import json
import plistlib
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
    AiohttpClientMocker,
)

from custom_components.playfair import playfi
from custom_components.playfair.const import PLAYFI_BLOWFISH_KEY as KEY
from custom_components.playfair.devices import identify
from custom_components.playfair.upnp import PlayfairSpeaker

from .conftest import HOST, at_port

PHILIPS = Path(__file__).parent / "fixtures" / "philips_taw6505"
# The renderer answered on 49152 when recorded; the port search is exercised by
# serving the same description from a port further up the range.
MOVED_PORT = 49157
AVT_ACTIONS = (
    "GetTransportInfo",
    "GetPositionInfo",
    "GetMediaInfo",
    "GetCurrentTransportActions",
    "GetTransportSettings",
)
RC_ACTIONS = ("GetVolume", "GetMute")


def read(name: str) -> str:
    return (PHILIPS / name).read_text()


def serve(mock: AiohttpClientMocker, port: int = 49152) -> None:
    """Serve the recorded description, AirPlay info and eureka_info."""
    mock.get(at_port(port, "/description.xml"), text=read("description.xml"))
    mock.get(f"http://{HOST}:7000/info", content=(PHILIPS / "info.plist").read_bytes())
    mock.get(f"http://{HOST}:8008/setup/eureka_info", text=read("eureka_info.json"))


def test_fixtures_are_sanitised() -> None:
    """No real address, MAC, serial or key survives in the recorded files."""
    for path in PHILIPS.iterdir():
        text = path.read_bytes().decode("utf-8", "replace")
        assert "192.168." not in text, path.name
        assert "60:B6:06:24" not in text, path.name
        assert "62b60624" not in text, path.name
        assert "MIIBCgKCAQEA" not in text, path.name


def test_description_is_a_phorus_renderer() -> None:
    """The description identifies a Phorus renderer, as the client requires."""
    root = ET.fromstring(read("description.xml"))
    ns = {"d": "urn:schemas-upnp-org:device-1-0"}
    assert root.findtext(".//d:manufacturer", namespaces=ns) == "Phorus"
    assert root.findtext(".//d:modelName", namespaces=ns) == "Phorus-Renderer"
    assert root.findtext(".//d:friendlyName", namespaces=ns) == "Philips TAW6505"
    assert root.findtext(".//d:UDN", "", namespaces=ns).startswith("uuid:")
    host = root.findtext(".//d:hostIpAddress", namespaces=ns)
    assert ipaddress.ip_address(host) in ipaddress.ip_network("192.0.2.0/24")


def test_airplay_info_names_the_model() -> None:
    """The AirPlay plist carries the values the catalog matches on."""
    info = plistlib.loads((PHILIPS / "info.plist").read_bytes())
    assert (info["manufacturer"], info["model"]) == ("Philips", "W6505_GC")
    device = identify(info["manufacturer"], info["model"])
    assert device is not None
    assert device.title == "Philips TAW6505"
    # The TAW6505 has no preset buttons, so it can never hold a preset.
    assert device.preset_buttons is False


def test_eureka_info_has_no_key_material() -> None:
    """The recorded eureka_info keeps the fields the client reads, not the key."""
    data = json.loads(read("eureka_info.json"))
    assert "public_key" not in data
    assert data["ssdp_udn"]
    assert ipaddress.ip_address(data["ip_address"]) in ipaddress.ip_network(
        "192.0.2.0/24"
    )


async def test_port_search_finds_the_renderer(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The renderer is found on a port other than 49152, as on the hardware."""
    for port in range(49152, MOVED_PORT):
        aioclient_mock.get(at_port(port, "/description.xml"), status=404)
    serve(aioclient_mock, MOVED_PORT)
    udn = read("description.xml").split("<UDN>uuid:")[1].split("</UDN>")[0]
    client = PlayfairSpeaker(HOST, async_get_clientsession(hass))
    assert await client.async_find_port(udn) == MOVED_PORT
    assert client.port == MOVED_PORT


async def test_device_info_from_recorded_responses(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Identity comes from the description, the AirPlay info and eureka_info."""
    serve(aioclient_mock)
    info = await PlayfairSpeaker(
        HOST, async_get_clientsession(hass)
    ).async_get_device_info()
    assert info.name == "Philips TAW6505"
    assert (info.vendor, info.model) == ("Philips", "W6505_GC")
    assert info.manufacturer == "Philips"
    assert info.firmware == "50871009"
    assert info.cast_uuid
    assert info.mac
    assert identify(info.vendor, info.model).title == "Philips TAW6505"


async def test_firmware_from_recorded_responses(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The Play-Fi and Cast builds are read from the recorded responses."""
    serve(aioclient_mock)
    fw = await PlayfairSpeaker(HOST, async_get_clientsession(hass)).async_get_firmware()
    assert fw.playfi == "50871009"
    assert fw.cast == "1.56.310669"
    assert fw.cast_build == "310669"
    assert fw.update_available is False


async def test_status_from_recorded_responses(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """The recorded Get* replies parse into the renderer state."""
    responses = {action: read(f"{action}.xml") for action in AVT_ACTIONS + RC_ACTIONS}

    async def _handle(method, url, data):
        body = data.decode() if isinstance(data, bytes) else str(data)
        action = re.search(r"<u:(\w+) ", body).group(1)
        return AiohttpClientMockResponse(method, url, text=responses[action])

    for path in ("AVTransport1", "RenderingControl1"):
        aioclient_mock.post(at_port(49152, f"/upnp/control/{path}"), side_effect=_handle)
    status = await PlayfairSpeaker(
        HOST, async_get_clientsession(hass)
    ).async_get_status()
    assert status.transport_state == "STOPPED"
    assert status.play_medium == "THIRD-DLNA"
    assert status.volume == 10
    assert status.muted is False
    assert status.play_mode == "NORMAL"
    assert "Seek" in status.actions


def test_announce_decodes_and_parses() -> None:
    """The recorded announce parses into the state the integration reads."""
    xml = read("announce.xml").strip()
    state = playfi.parse_announce(xml)
    assert state is not None
    assert state.name == "Philips TAW6505"
    assert state.ip_address == HOST
    assert state.source == "spotify_media"
    assert state.playing is True
    assert state.has_metadata
    # The announce spells the Play-Fi build differently from the AirPlay info.
    assert state.firmware == "508.7.1.009"
    # The frame is the speaker's own, so it survives the wire framing too.
    assert playfi.decode(playfi.encode(xml, KEY)[:-1], KEY) == xml
