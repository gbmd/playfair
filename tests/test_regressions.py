"""Regression tests for edge cases across the integration."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from pychromecast.error import NotConnected
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair import coordinator as coord
from custom_components.playfair import playfi, playfi_client
from custom_components.playfair.const import DOMAIN
from custom_components.playfair.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.playfair.playfi import PlayFiState
from custom_components.playfair.upnp import DeviceInfo, PlayfairSpeaker

from .conftest import CAST_UUID, HOST, UDN, FakePlayFiListener
from .test_config_flow import SSDP
from .test_playfi_queries import PRESET_DOCS
from .test_share_presets import _preset, _setup


async def test_command_without_reply_fails() -> None:
    with patch.object(playfi_client, "_async_send", AsyncMock(return_value=[])):
        for call in (
            playfi_client.async_save_preset(HOST, [("id", "1")]),
            playfi_client.async_rename(HOST, "x"),
            playfi_client.async_send_transport(HOST, 6),
        ):
            with pytest.raises(playfi_client.PlayFiError, match="no reply"):
                await call


def test_incomplete_preset_store_is_rejected() -> None:
    assert playfi.parse_presets([PRESET_DOCS[0], PRESET_DOCS[2]]) is None


@pytest.mark.parametrize(
    "document",
    [
        "<api><query>1</query><x><query>24</query></x></api>",
        "<api><x><query>76</query></x><query>1</query></api>",
        "<api><!--<query>24</query>--><query>1</query></api>",
        "<api><query>1</query><![CDATA[<query>24</query>]]></api>",
        "<api><phoruslink><event><type>x</type>"
        "<payload><query>24</query></payload></event></phoruslink></api>",
        "<api><phoruslink><event><type>x</type>"
        "<type>other</type><payload/></event></phoruslink></api>",
    ],
)
def test_debug_filter_rejects_smuggled_content(document: str) -> None:
    assert not playfi.debug_document_ok(document)


def _seen():
    seen: list[list[int]] = []
    return seen, patch(
        "custom_components.playfair.coordinator.async_dispatcher_send",
        side_effect=lambda _h, _s, _u, changed: seen.append([p.slot for p in changed]),
    )


async def test_empty_read_does_not_make_presets_new(
    hass: HomeAssistant, speaker, cast, playfi_control
) -> None:
    entry = await _setup(hass, playfi_control, share=True)
    coordinator = entry.runtime_data.coordinator
    seen, spy = _seen()
    with spy:
        playfi_control.presets = []
        await coordinator.async_reload_presets()
        playfi_control.presets = [_preset(1, "One")]
        await coordinator.async_reload_presets()
    assert seen == []


async def test_presets_restored_by_a_restart_are_not_shared(
    hass: HomeAssistant, speaker, cast, playfi_control
) -> None:
    entry = await _setup(hass, playfi_control, share=True)
    coordinator = entry.runtime_data.coordinator
    seen, spy = _seen()
    with spy, patch.object(coord, "REBOOT_OUTAGE", 0):
        speaker.down = True
        await coordinator.async_refresh()
        speaker.down = False
        playfi_control.presets = [_preset(1, "Old")]
        await coordinator.async_refresh()
        await coordinator.async_reload_presets()
        assert seen == []
        # Changes made after it is back are shared again.
        playfi_control.presets = [_preset(1, "Newer")]
        await coordinator.async_reload_presets()
    assert seen == [[1]]


async def test_diagnostics_hide_group_and_addresses(
    hass: HomeAssistant, speaker, cast
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    FakePlayFiListener.instance.push(
        PlayFiState(device_id="abc", linked="62b600000000", paired="198.51.100.7")
    )
    entry.runtime_data.coordinator.presets_error = (
        f"connect {HOST}:10113: Connect call failed ('198.51.100.8', 10113)"
    )
    text = str(await async_get_config_entry_diagnostics(hass, entry))
    for secret in ("62b600000000", "198.51.100.7", "198.51.100.8", HOST):
        assert secret not in text


async def test_other_brands_are_not_discovered(hass: HomeAssistant) -> None:
    other = DeviceInfo(host=HOST, name="Other", udn=UDN, vendor="Klipsch")
    with patch.object(
        PlayfairSpeaker, "async_get_device_info", AsyncMock(return_value=other)
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_SSDP}, data=SSDP
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_device"


async def test_speaker_unreachable_at_startup_raises_notice(
    hass: HomeAssistant, aioclient_mock
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN, data={CONF_HOST: HOST}, title="Kitchen"
    )
    entry.add_to_hass(hass)
    for port in range(49152, 49162):
        aioclient_mock.get(f"http://{HOST}:{port}/description.xml", status=404)
    issue = f"not_responding_{UDN}"
    with patch("custom_components.playfair.NOT_RESPONDING_AFTER", 0):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue) is not None
    assert await hass.config_entries.async_remove(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue) is None


async def test_cast_errors_become_home_assistant_errors(
    hass: HomeAssistant, speaker, cast
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cast.instance.async_set_volume.side_effect = NotConnected("gone")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "media_player", "volume_set",
            {"entity_id": "media_player.loewe_klang_mr3", "volume_level": 0.2},
            blocking=True,
        )


async def test_svg_cover_art_is_refused(hass: HomeAssistant, aioclient_mock) -> None:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    url = f"http://{HOST}:8081/x.svg"
    aioclient_mock.get(
        url, content=b"<svg/>", headers={"Content-Type": "image/svg+xml"}
    )
    client = PlayfairSpeaker(HOST, async_get_clientsession(hass))
    assert await client.async_get_image(url) is None
