"""Shared favourites: a change on one speaker is copied to the others."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair.const import CONF_SHARE_PRESETS, DOMAIN
from custom_components.playfair.playfi import Preset
from custom_components.playfair.preset_sync import (
    SIGNAL_PRESETS_CHANGED,
    presets_to_copy,
)

from .conftest import CAST_UUID, HOST, UDN

OTHER_UDN = "uuid:other-speaker"


def _preset(slot: int, title: str, link: str = "") -> Preset:
    return Preset(
        slot=slot, position=slot, title=title, service="spotify_media",
        fields=(("id", str(slot)), ("trackname", title), ("service", "spotify_media"),
                ("linkeddeviceids", link), ("devicevolumes", ""),
                ("primaryvolume", "-25")),
    )


async def _setup(hass: HomeAssistant, playfi_control, *, share: bool, presets=None):
    playfi_control.presets = presets if presets is not None else [_preset(1, "One")]
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
        options={CONF_SHARE_PRESETS: share},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _other(hass: HomeAssistant, *, share: bool = True) -> MockConfigEntry:
    other = MockConfigEntry(
        domain=DOMAIN, unique_id=OTHER_UDN, data={}, options={CONF_SHARE_PRESETS: share}
    )
    other.add_to_hass(hass)
    other.mock_state(hass, ConfigEntryState.LOADED)
    return other


def test_presets_to_copy_ignores_links() -> None:
    assert presets_to_copy([_preset(1, "One", "a:b")], [_preset(1, "One")]) == []
    assert presets_to_copy([_preset(1, "Two")], [_preset(1, "One")])[0].slot == 1
    assert presets_to_copy([_preset(2, "New")], None)[0].slot == 2


async def test_change_on_another_speaker_is_copied_without_links(
    hass: HomeAssistant, speaker, cast, playfi_control
) -> None:
    await _setup(hass, playfi_control, share=True)
    _other(hass)
    async_dispatcher_send(
        hass, SIGNAL_PRESETS_CHANGED, OTHER_UDN, [_preset(1, "One"), _preset(2, "New", "x:y")]
    )
    await hass.async_block_till_done()
    # Slot 1 already matches here; only slot 2 is written, unlinked.
    assert [dict(f)["id"] for _h, f in playfi_control.saved] == ["2"]
    assert dict(playfi_control.saved[0][1])["linkeddeviceids"] == ""


async def test_not_shared_when_off_or_source_off(
    hass: HomeAssistant, speaker, cast, playfi_control
) -> None:
    await _setup(hass, playfi_control, share=False)
    _other(hass)
    async_dispatcher_send(hass, SIGNAL_PRESETS_CHANGED, OTHER_UDN, [_preset(2, "New")])
    await hass.async_block_till_done()
    assert playfi_control.saved == []


async def test_source_not_sharing_is_ignored(hass: HomeAssistant, speaker, cast, playfi_control) -> None:
    await _setup(hass, playfi_control, share=True)
    _other(hass, share=False)
    async_dispatcher_send(hass, SIGNAL_PRESETS_CHANGED, OTHER_UDN, [_preset(2, "New")])
    await hass.async_block_till_done()
    assert playfi_control.saved == []


async def test_coordinator_announces_only_real_changes(
    hass: HomeAssistant, speaker, cast, playfi_control
) -> None:
    entry = await _setup(hass, playfi_control, share=True)
    coordinator = entry.runtime_data.coordinator
    seen = []
    with patch(
        "custom_components.playfair.coordinator.async_dispatcher_send",
        side_effect=lambda _h, signal, *a: seen.append((signal, a)),
    ):
        # Same presets: no change.
        await coordinator.async_reload_presets()
        assert seen == []
        # A new favourite on the speaker is announced.
        playfi_control.presets = [_preset(1, "One"), _preset(3, "Three")]
        await coordinator.async_reload_presets()
        assert [p.slot for p in seen[0][1][1]] == [3]
        seen.clear()
        # Something we wrote ourselves is not.
        coordinator.expected_presets[4] = ("x",)
        playfi_control.presets.append(_preset(4, "Four"))
        coordinator.expected_presets[4] = presets_key(playfi_control.presets[-1])
        await coordinator.async_reload_presets()
        assert seen == []


def presets_key(preset: Preset):
    from custom_components.playfair.preset_sync import preset_key

    return preset_key(preset)


async def test_first_read_is_only_a_baseline(hass: HomeAssistant, speaker, cast, playfi_control) -> None:
    with patch(
        "custom_components.playfair.coordinator.async_dispatcher_send"
    ) as send:
        await _setup(hass, playfi_control, share=True)
    assert not any(c.args[1] == SIGNAL_PRESETS_CHANGED for c in send.call_args_list)
