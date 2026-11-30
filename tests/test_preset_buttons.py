"""Speakers without preset buttons (Philips TAW6505) cannot hold presets."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair.const import CONF_SHARE_PRESETS, DOMAIN
from custom_components.playfair.playfi import Preset
from custom_components.playfair.playfi_client import PlayFiError
from custom_components.playfair.preset_sync import async_copy_presets, shares_presets
from custom_components.playfair.upnp import DeviceInfo

from .conftest import CAST_UUID, ENTITY_ID, HOST, UDN

PRESET = Preset(
    slot=1, position=0, title="One", service="spotify_media",
    fields=(("id", "1"), ("playlisttoken", "spotify:album:one"),
            ("service", "spotify_media")),
)
PHILIPS = DeviceInfo(
    host="192.0.2.20", name="Philips TAW6505", udn="philips",
    vendor="Philips", model="W6505_GC",
)


async def _setup(hass: HomeAssistant, presets=None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _call(hass: HomeAssistant, service: str, **data) -> None:
    await hass.services.async_call(
        DOMAIN, service, {"entity_id": ENTITY_ID, **data}, blocking=True
    )


async def test_attribute_tells_the_cards(hass: HomeAssistant, speaker, cast) -> None:
    await _setup(hass)
    assert hass.states.get(ENTITY_ID).attributes["preset_buttons"] is True


async def test_no_buttons_refuses_preset_writes(
    hass: HomeAssistant, speaker, cast, playfi_control
) -> None:
    speaker.airplay_manufacturer, speaker.airplay_model = "Philips", "W6505_GC"
    playfi_control.presets = []
    await _setup(hass)
    assert hass.states.get(ENTITY_ID).attributes["preset_buttons"] is False
    for service, data in (
        ("save_preset", {"slot": 1, "media": "spotify:album:a1"}),
        ("set_preset", {"slot": 1, "shuffle": True}),
    ):
        with pytest.raises(ServiceValidationError, match="has no preset buttons"):
            await _call(hass, service, **data)
    assert playfi_control.saved == []


async def test_messages_name_the_speaker(
    hass: HomeAssistant, speaker, cast, playfi_control
) -> None:
    playfi_control.presets = [PRESET]
    await _setup(hass)
    with pytest.raises(HomeAssistantError, match="^Loewe klang mr3: no preset in slot 4"):
        await _call(hass, "set_preset", slot=4, shuffle=True)


async def test_sync_skips_speakers_without_buttons(
    hass: HomeAssistant, speaker, cast, playfi_control
) -> None:
    playfi_control.presets = [PRESET]
    await _setup(hass)
    registry = er.async_get(hass)
    other = registry.async_get_or_create("media_player", DOMAIN, "philips")
    target = type("E", (), {"entry_id": "other", "runtime_data": SimpleNamespace(device=PHILIPS)})()
    with (
        patch.object(hass.config_entries, "async_get_entry", return_value=target),
        patch.object(type(registry.async_get(other.entity_id)), "config_entry_id", "other", create=True),
        pytest.raises(ServiceValidationError, match="Philips TAW6505 has no preset buttons"),
    ):
        await _call(hass, "sync_presets", targets=[other.entity_id])
    assert playfi_control.saved == []


def test_sharing_is_off_without_buttons() -> None:
    entry = SimpleNamespace(
        options={CONF_SHARE_PRESETS: True}, runtime_data=SimpleNamespace(device=PHILIPS)
    )
    assert shares_presets(entry) is False
    entry.runtime_data.device = DeviceInfo(
        host="h", name="n", udn="u", vendor="LOEWE", model="MR3_GC"
    )
    assert shares_presets(entry) is True


async def test_copy_failures_are_one_line_per_speaker() -> None:
    async def refuse(_host, _fields):
        raise PlayFiError("speaker replied denied")

    async def reload():
        return None

    target = SimpleNamespace(
        device=SimpleNamespace(name="Küche"),
        speaker=SimpleNamespace(host="h"),
        coordinator=SimpleNamespace(
            data=None, expected_presets={}, async_reload_presets=reload
        ),
    )
    two = [PRESET, Preset(slot=2, position=1, title="Two", service="spotify_media",
                          fields=(("id", "2"),))]
    with patch("custom_components.playfair.preset_sync.async_save_preset", refuse):
        failures = await async_copy_presets(two, target, only_changed=False)
    assert failures == ["Küche refused every slot (speaker replied denied)"]
