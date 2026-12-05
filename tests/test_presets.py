"""Presets, Play-Fi settings sensors and Play-Fi shuffle/repeat."""

from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.media_player import (
    ATTR_INPUT_SOURCE_LIST,
    MediaPlayerEntityFeature,
)
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
)
from homeassistant.const import CONF_HOST, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair import playfi
from custom_components.playfair.const import DOMAIN
from custom_components.playfair.playfi import PlayFiState, Preset
from custom_components.playfair.playfi_client import PlayFiError

from .conftest import CAST_UUID, ENTITY_ID, HOST, UDN, FakePlayFiListener

PRESETS = [
    Preset(slot=1, position=1, title="Morning", service="spotify_media",
           primary_volume=-25,
           fields=(("id", "1"), ("trackname", "Morning"),
                   ("service", "spotify_media"),
                   ("linkeddeviceids", "62b600000011:62b600000013"),
                   ("devicevolumes", "-25:-25"), ("primaryvolume", "-25"),
                   ("shufflemode", "0"), ("repeatmode", "0"))),
    Preset(slot=5, position=2, title="Evening", artist="Various",
           service="spotify_media", playlist_token="spotify:playlist:evening",
           shuffle=True),
]


@pytest.fixture
async def setup(hass: HomeAssistant, speaker, cast, playfi_control):
    playfi_control.presets = list(PRESETS)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _call(hass: HomeAssistant, service: str, **data) -> None:
    await hass.services.async_call(
        MP_DOMAIN, service, {"entity_id": ENTITY_ID, **data}, blocking=True
    )


async def test_presets_are_sources(hass: HomeAssistant, setup) -> None:
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_INPUT_SOURCE_LIST] == [
        "Preset 1: Morning",
        "Preset 5: Evening",
    ]
    assert state.attributes["supported_features"] & MediaPlayerEntityFeature.SELECT_SOURCE


async def test_select_source_plays_current_position(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    # Slot 1 was deleted since the last read: slot 5 is now at position 1.
    playfi_control.presets = [Preset(slot=5, position=1, title="Evening")]
    await _call(hass, "select_source", source="Preset 5: Evening")
    assert playfi_control.played == [1]


async def test_select_unknown_source(hass: HomeAssistant, setup) -> None:
    with pytest.raises(HomeAssistantError):
        await _call(hass, "select_source", source="Nope")


async def test_play_media_preset(hass: HomeAssistant, setup, playfi_control) -> None:
    await _call(hass, "play_media", media_content_type="preset", media_content_id="5")
    await _call(
        hass,
        "play_media",
        media_content_type="music",
        media_content_id="playfair://preset/1",
    )
    assert playfi_control.played == [2, 1]
    with pytest.raises(HomeAssistantError):
        await _call(hass, "play_media", media_content_type="preset", media_content_id="3")


async def test_browse_presets(hass: HomeAssistant, setup) -> None:
    entity = hass.data["media_player"].get_entity(ENTITY_ID)
    with patch(
        "custom_components.playfair.media_player.media_source.async_browse_media",
        new=AsyncMock(
            return_value=type("Root", (), {"children": []})(),
        ),
    ):
        root = await entity.async_browse_media()
    assert root.children[0].media_content_id == "playfair://presets"
    folder = await entity.async_browse_media("preset", "playfair://presets")
    assert [c.media_content_id for c in folder.children] == [
        "playfair://preset/1",
        "playfair://preset/5",
    ]
    assert all(c.can_play for c in folder.children)


async def test_presets_sensor(hass: HomeAssistant, setup) -> None:
    state = hass.states.get("sensor.loewe_klang_mr3_presets")
    assert state.state == "2"
    assert state.attributes["presets"][1] == {
        "slot": 5,
        "name": "Evening",
        "track": "Evening",
        "artist": "Various",
        "album": None,
        "service": "spotify_media",
        "media_content_id": "spotify:playlist:evening",
        "volume": None,
        "shuffle": True,
        "repeat": None,
    }


async def test_no_presets(hass: HomeAssistant, speaker, cast, playfi_control) -> None:
    playfi_control.presets_error = PlayFiError("unreachable")
    playfi_control.info_error = PlayFiError("unreachable")
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert ATTR_INPUT_SOURCE_LIST not in state.attributes
    assert not state.attributes["supported_features"] & MediaPlayerEntityFeature.SELECT_SOURCE
    assert hass.states.get("sensor.loewe_klang_mr3_presets").state == STATE_UNAVAILABLE
    assert (
        hass.states.get("sensor.loewe_klang_mr3_play_fi_session").state
        == STATE_UNAVAILABLE
    )


async def test_playfi_settings_entities(hass: HomeAssistant, setup) -> None:
    assert hass.states.get("sensor.loewe_klang_mr3_play_fi_session").state == "available"
    assert (
        hass.states.get("binary_sensor.loewe_klang_mr3_chromecast_built_in_enabled").state
        == STATE_ON
    )
    registry = er.async_get(hass)
    for entity_id in (
        "sensor.loewe_klang_mr3_headphone_line_input",
        "sensor.loewe_klang_mr3_crossover",
        "sensor.loewe_klang_mr3_auto_power",
    ):
        entry = registry.async_get(entity_id)
        assert entry is not None, entity_id
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


def _spotify(selected: dict[str, bool]) -> PlayFiState:
    return PlayFiState(
        ip_address=HOST,
        source=playfi.PLAYFI_SPOTIFY,
        pstate=playfi.PSTATE_PLAYING,
        track="Song",
        controls={"PLAY_PAUSE": True, "SHUFFLE": True, "REPEAT": True},
        selected=selected,
        metadata_reported=True,
    )


async def test_playfi_shuffle_and_repeat(hass: HomeAssistant, setup) -> None:
    FakePlayFiListener.instance.push(_spotify({"SHUFFLE": True, "REPEAT": False}))
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    features = state.attributes["supported_features"]
    assert features & MediaPlayerEntityFeature.SHUFFLE_SET
    assert features & MediaPlayerEntityFeature.REPEAT_SET
    assert state.attributes["shuffle"] is True
    assert state.attributes["repeat"] == "off"

    with patch(
        "custom_components.playfair.media_player.async_send_transport",
        new=AsyncMock(),
    ) as send:
        await _call(hass, "shuffle_set", shuffle=False)
        await _call(hass, "repeat_set", repeat="one")
        await _call(hass, "repeat_set", repeat="off")
    assert [c.args for c in send.await_args_list] == [
        (HOST, playfi.TRANSPORT_SHUFFLE_OFF),
        (HOST, playfi.TRANSPORT_REPEAT_ON),
        (HOST, playfi.TRANSPORT_REPEAT_OFF),
    ]


async def test_playfi_without_toggle_controls(hass: HomeAssistant, setup) -> None:
    state = _spotify({})
    state.controls = {"PLAY_PAUSE": True}
    FakePlayFiListener.instance.push(state)
    await hass.async_block_till_done()
    attrs = hass.states.get(ENTITY_ID).attributes
    assert not attrs["supported_features"] & MediaPlayerEntityFeature.SHUFFLE_SET
    assert "shuffle" not in attrs
    assert hass.states.get("binary_sensor.loewe_klang_mr3_firmware_update_available").state == STATE_OFF


async def test_preset_play_falls_back_to_play(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    """If no session starts after the preset, a play command follows."""
    playfi_control.session_state = "available"
    with patch(
        "custom_components.playfair.media_player.async_send_transport",
        new=AsyncMock(),
    ) as send:
        await _call(hass, "play_media", media_content_type="preset", media_content_id="1")
        await hass.async_block_till_done(wait_background_tasks=True)
    assert [c.args for c in send.await_args_list] == [(HOST, playfi.TRANSPORT_PLAY)]

    playfi_control.session_state = "paired"
    with patch(
        "custom_components.playfair.media_player.async_send_transport",
        new=AsyncMock(),
    ) as send:
        await _call(hass, "play_media", media_content_type="preset", media_content_id="1")
        await hass.async_block_till_done(wait_background_tasks=True)
    send.assert_not_awaited()


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("media_pause", {}),
        ("media_stop", {}),
        ("unjoin", {}),
        ("play_media", {"media_content_type": "preset", "media_content_id": "5"}),
    ],
)
async def test_preset_followup_is_called_off(
    hass: HomeAssistant, setup, playfi_control, service: str, data: dict
) -> None:
    """The delayed retry and restore must not undo what the user does next."""
    playfi_control.session_state = "available"
    with (
        patch("custom_components.playfair.media_player.PRESET_START_CHECK", 60),
        patch(
            "custom_components.playfair.media_player.async_send_transport",
            new=AsyncMock(),
        ),
    ):
        await _call(hass, "play_media", media_content_type="preset", media_content_id="1")
        [entry] = hass.config_entries.async_loaded_entries(DOMAIN)
        pending = entry.runtime_data.preset_task
        assert pending is not None and not pending.done()
        # What the command itself does is covered elsewhere and may fail here.
        with contextlib.suppress(HomeAssistantError):
            await _call(hass, service, **data)
        await asyncio.wait([pending])
        assert pending.cancelled()
        entry.runtime_data.cancel_preset_followup()


async def test_close_zone_calls_off_the_preset_followup(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    with (
        patch("custom_components.playfair.media_player.PRESET_START_CHECK", 60),
        patch("custom_components.playfair.media_player.async_close_zone", new=AsyncMock()),
    ):
        await _call(hass, "play_media", media_content_type="preset", media_content_id="1")
        [entry] = hass.config_entries.async_loaded_entries(DOMAIN)
        pending = entry.runtime_data.preset_task
        await hass.services.async_call(
            DOMAIN, "close_zone", {"entity_id": ENTITY_ID}, blocking=True
        )
        await asyncio.wait([pending])
    assert pending.cancelled()


async def test_close_zone_while_the_preset_command_is_in_flight(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    [entry] = hass.config_entries.async_loaded_entries(DOMAIN)

    async def play(host: str, position: int) -> None:
        entry.runtime_data.cancel_preset_followup()

    with patch("custom_components.playfair.media_player.async_play_preset", play):
        await _call(hass, "play_media", media_content_type="preset", media_content_id="1")
    assert entry.runtime_data.preset_task is None


async def test_set_preset_unlinks(hass: HomeAssistant, setup, playfi_control) -> None:
    await hass.services.async_call(
        DOMAIN,
        "set_preset",
        {"entity_id": ENTITY_ID, "slot": 1, "linked_speakers": [], "shuffle": True},
        blocking=True,
    )
    [(host, fields)] = playfi_control.saved
    assert host == HOST
    record = dict(fields)
    assert record["id"] == "1"
    assert record["linkeddeviceids"] == "" and record["devicevolumes"] == ""
    assert record["shufflemode"] == "1"
    assert record["trackname"] == "Morning"
    # Order is kept, nothing else changes.
    assert [t for t, _ in fields] == [t for t, _ in PRESETS[0].fields]


async def test_set_preset_links_speakers(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    registry = er.async_get(hass)
    other = registry.async_get_or_create(
        "media_player", DOMAIN, "3d62cbc4-32f8-4fbc-8618-62B600000014"
    )
    await hass.services.async_call(
        DOMAIN,
        "set_preset",
        # The speaker itself is dropped, as the button does.
        {"entity_id": ENTITY_ID, "slot": 1, "linked_speakers": [other.entity_id, ENTITY_ID]},
        blocking=True,
    )
    record = dict(playfi_control.saved[0][1])
    assert record["linkeddeviceids"] == "62b600000014"
    assert record["devicevolumes"] == "-25"


async def test_set_preset_errors(hass: HomeAssistant, setup, playfi_control) -> None:
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "set_preset", {"entity_id": ENTITY_ID, "slot": 3, "repeat": True},
            blocking=True,
        )
    playfi_control.save_error = PlayFiError("speaker replied denied")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "set_preset", {"entity_id": ENTITY_ID, "slot": 1, "repeat": True},
            blocking=True,
        )


async def test_sync_presets_requires_loaded_speakers(hass: HomeAssistant, setup) -> None:
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "sync_presets",
            {"entity_id": ENTITY_ID, "targets": ["media_player.nope"]},
            blocking=True,
        )


async def test_sync_presets_copies_without_links(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    # Syncing to itself is skipped; syncing to another loaded speaker writes
    # every preset with the links cleared.
    entry = setup
    other_rt = entry.runtime_data
    with patch.object(hass.config_entries, "async_get_entry") as get_entry:
        fake_entry = type("E", (), {"entry_id": "other", "runtime_data": other_rt})()
        get_entry.return_value = fake_entry
        registry = er.async_get(hass)
        other = registry.async_get_or_create(
            "media_player", DOMAIN, "other-udn", config_entry=None
        )
        registry.async_update_entity(other.entity_id)
        with patch.object(
            type(registry.async_get(other.entity_id)), "config_entry_id", "other",
            create=True,
        ):
            await hass.services.async_call(
                DOMAIN, "sync_presets",
                {"entity_id": ENTITY_ID, "targets": [other.entity_id]},
                blocking=True,
            )
    assert len(playfi_control.saved) == 2
    for _host, fields in playfi_control.saved:
        record = dict(fields)
        assert record["linkeddeviceids"] == "" and record["devicevolumes"] == ""
