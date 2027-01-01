"""The system-wide groups sensor: every live and saved group in one entity."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.playfair.const import DOMAIN
from custom_components.playfair.coordinator import NEVER
from custom_components.playfair.playfi import PlayFiGroup, PlayFiState
from custom_components.playfair.system import SpeakerView, build_overview

from .conftest import CAST_UUID, ENTITY_ID, HOST, UDN, FakeSpeaker

SPOTIFY_SESSION = "666.666.666.666"
PHONE = "192.168.1.50"


def _speaker(name: str, pid: str, **announce) -> SpeakerView:
    """A live speaker; ``announce`` is what it broadcasts."""
    return SpeakerView(pid, f"media_player.{name}", PlayFiState(device_id=pid, **announce))


def _offline(name: str, pid: str) -> SpeakerView:
    return SpeakerView(pid, f"media_player.{name}", None)


A, B, C, D, E, F = (f"62b6000000{n:02d}" for n in range(1, 7))


# ---- pure aggregation --------------------------------------------------------


def test_two_live_groups_at_once() -> None:
    overview = build_overview(
        [
            # A leads a Spotify group with B and C.
            _speaker("a", A, source="spotify_media", pstate=1, paired=SPOTIFY_SESSION),
            _speaker("b", B, linked=A),
            _speaker("c", C, linked=A),
            # D plays TuneIn from the Play-Fi app on a phone, with E.
            _speaker("d", D, source="tunein_media", pstate=1, paired=PHONE),
            _speaker("e", E, linked=D),
            # F is on its own.
            _speaker("f", F),
        ]
    )
    assert overview["live_groups"] == [
        {
            "leader": "media_player.a",
            "leader_playfi_id": A,
            "members": ["media_player.b", "media_player.c"],
            "standby": [],
            "source": "Spotify Connect",
            "playing": True,
            "followable": True,
        },
        {
            "leader": "media_player.d",
            "leader_playfi_id": D,
            "members": ["media_player.e"],
            "standby": [],
            "source": "TuneIn",
            "playing": True,
            "followable": True,
        },
    ]
    assert overview["ungrouped"] == ["media_player.f"]
    assert overview["offline"] == []


def test_leader_on_chromecast_cannot_be_followed() -> None:
    overview = build_overview(
        [
            SpeakerView(
                A,
                "media_player.a",
                PlayFiState(device_id=A, pstate=1, paired="11.22.33.44"),
                "Chromecast: Spotify",
            ),
            _speaker("b", B, linked=A),
        ]
    )
    (group,) = overview["live_groups"]
    assert group["followable"] is False
    # The announce names no source, so the media player's is used.
    assert group["source"] == "Chromecast: Spotify"


def test_line_in_share_can_be_followed_airplay_cannot() -> None:
    """Both announce <paired> 0.0.0.0; AirPlay is told by its source or flag."""
    share = build_overview(
        [_speaker("a", A, pstate=1, paired="0.0.0.0"), _speaker("b", B, linked=A)]
    )
    (group,) = share["live_groups"]
    assert group["followable"] is True
    airplay = build_overview(
        [
            _speaker("a", A, pstate=1, paired="0.0.0.0", source="airplay_media",
                     track="Song"),
            _speaker("b", B, linked=A),
        ]
    )
    (group,) = airplay["live_groups"]
    assert group["followable"] is False
    flagged = build_overview(
        [
            SpeakerView(A, "media_player.a",
                        PlayFiState(device_id=A, pstate=1, paired="0.0.0.0"),
                        airplay_active=True),
            _speaker("b", B, linked=A),
        ]
    )
    (group,) = flagged["live_groups"]
    assert group["followable"] is False


def test_member_of_a_leader_that_is_not_loaded() -> None:
    overview = build_overview([_speaker("b", B, linked="aaaaaaaaaaaa")])
    assert overview["live_groups"] == [
        {
            "leader": None,
            "leader_playfi_id": "aaaaaaaaaaaa",
            "members": ["media_player.b"],
            "standby": [],
            "source": None,
            "playing": None,
            "followable": None,
        }
    ]
    assert overview["ungrouped"] == []


def test_quiet_speakers_are_offline_and_their_last_announce_ignored() -> None:
    overview = build_overview(
        [
            _offline("a", A),  # led a group before it went quiet
            _speaker("b", B, linked=A),
            _speaker("c", C),
        ]
    )
    assert overview["offline"] == ["media_player.a"]
    (group,) = overview["live_groups"]
    # The leader is known, but not what it plays.
    assert group["leader"] == "media_player.a"
    assert group["members"] == ["media_player.b"]
    assert group["playing"] is None
    assert group["followable"] is None
    assert overview["ungrouped"] == ["media_player.c"]


def test_a_leader_counts_as_grouped() -> None:
    overview = build_overview(
        [_speaker("a", A, pstate=1, paired=SPOTIFY_SESSION), _speaker("b", B, linked=A)]
    )
    assert overview["ungrouped"] == []


def test_saved_groups_are_merged_across_speakers() -> None:
    downstairs_leader = PlayFiGroup("Downstairs", A)
    downstairs_member = PlayFiGroup("Downstairs")  # members are not told the leader
    sp = PlayFiGroup("Sp", A, (A, B, "bbbbbbbbbbbb"))
    overview = build_overview(
        [
            _speaker("a", A, groups=(downstairs_leader,), spotify_groups=(sp,)),
            _speaker("b", B, groups=(downstairs_member,), spotify_groups=(sp,)),
            _speaker("c", C, groups=(PlayFiGroup("Upstairs", C),)),
            # A quiet speaker's copies are not counted.
            _offline("d", D),
        ]
    )
    assert overview["saved_speaker_groups"] == [
        {
            "name": "Downstairs",
            "leader": "media_player.a",
            "leader_playfi_id": A,
            "members": ["media_player.a", "media_player.b"],
        },
        {
            "name": "Upstairs",
            "leader": "media_player.c",
            "leader_playfi_id": C,
            "members": ["media_player.c"],
        },
    ]
    assert overview["spotify_groups"] == [
        {
            "name": "Sp",
            "leader": "media_player.a",
            "leader_playfi_id": A,
            # The member that is not loaded here has only its Play-Fi id.
            "members": ["media_player.a", "media_player.b"],
            "member_playfi_ids": sorted([A, B, "bbbbbbbbbbbb"]),
        }
    ]


# ---- the sensor --------------------------------------------------------------

SENSOR = "sensor.playfair_groups"
OTHER_HOST = "192.0.2.20"
OTHER_UDN = "3d62cbc4-32f8-4fbc-8618-62b600000012"
OTHER_ID = "62b600000012"
OTHER_ENTITY = "media_player.kitchen"
LEADER_ID = "0a1b2c3d4e5f"


@pytest.fixture
async def two_speakers(hass: HomeAssistant, speaker, cast, aioclient_mock, playfi_listener):
    FakeSpeaker(
        aioclient_mock, host=OTHER_HOST, udn=OTHER_UDN, name="Kitchen",
        mac="60:B6:06:00:00:02",
    )
    entries = []
    for host, udn in ((HOST, UDN), (OTHER_HOST, OTHER_UDN)):
        entry = MockConfigEntry(
            domain=DOMAIN, unique_id=udn,
            data={CONF_HOST: host, "udn": udn, "cast_uuid": CAST_UUID},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entries.append(entry)
    return entries


def _groups_sensors(hass: HomeAssistant) -> list[er.RegistryEntry]:
    return [
        e for e in er.async_get(hass).entities.values()
        if e.platform == DOMAIN and e.unique_id == f"{DOMAIN}_groups"
    ]


async def _announce(hass: HomeAssistant, playfi_listener, host: str, **kw) -> None:
    playfi_listener.by_host[host].push(PlayFiState(**kw))
    await hass.async_block_till_done()


async def test_one_sensor_for_all_speakers(
    hass: HomeAssistant, two_speakers, playfi_listener
) -> None:
    assert len(_groups_sensors(hass)) == 1
    assert len(hass.states.async_entity_ids("sensor")) == len(
        set(hass.states.async_entity_ids("sensor"))
    )
    assert [e for e in hass.states.async_entity_ids("sensor") if "groups" in e] == [
        SENSOR
    ]
    # Neither has announced yet.
    state = hass.states.get(SENSOR)
    assert state.state == "0"
    assert state.attributes["offline"] == [OTHER_ENTITY, ENTITY_ID]


async def test_sensor_follows_announces(
    hass: HomeAssistant, two_speakers, playfi_listener
) -> None:
    await _announce(
        hass, playfi_listener, HOST,
        device_id=LEADER_ID, source="spotify_media", pstate=1, paired=SPOTIFY_SESSION,
        metadata_reported=True,
    )
    await _announce(hass, playfi_listener, OTHER_HOST, device_id=OTHER_ID)
    state = hass.states.get(SENSOR)
    assert state.state == "0"
    assert state.attributes["ungrouped"] == [OTHER_ENTITY, ENTITY_ID]

    await _announce(hass, playfi_listener, OTHER_HOST, device_id=OTHER_ID, linked=LEADER_ID)
    state = hass.states.get(SENSOR)
    assert state.state == "1"
    assert state.attributes["live_groups"] == [
        {
            "leader": ENTITY_ID,
            "leader_playfi_id": LEADER_ID,
            "members": [OTHER_ENTITY],
            "standby": [],
            "source": "Spotify Connect",
            "playing": True,
            "followable": True,
        }
    ]
    assert state.attributes["ungrouped"] == []
    assert state.attributes["offline"] == []


async def test_quiet_speaker_turns_offline_on_the_timer(
    hass: HomeAssistant, two_speakers, playfi_listener
) -> None:
    await _announce(hass, playfi_listener, HOST, device_id=LEADER_ID)
    await _announce(hass, playfi_listener, OTHER_HOST, device_id=OTHER_ID)
    assert hass.states.get(SENSOR).attributes["offline"] == []

    # The second speaker's last announce is now too old; nothing else changes.
    two_speakers[1].runtime_data.coordinator.playfi_seen = NEVER
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    assert hass.states.get(SENSOR).attributes["offline"] == [OTHER_ENTITY]


async def test_sensor_survives_unloading_its_owner(
    hass: HomeAssistant, two_speakers, playfi_listener
) -> None:
    first, second = two_speakers
    owner = _groups_sensors(hass)[0].config_entry_id
    await _announce(hass, playfi_listener, OTHER_HOST, device_id=OTHER_ID, linked=LEADER_ID)

    owning, other = (first, second) if owner == first.entry_id else (second, first)
    assert await hass.config_entries.async_unload(owning.entry_id)
    await hass.async_block_till_done()

    (registered,) = _groups_sensors(hass)
    assert registered.entity_id == SENSOR
    assert registered.config_entry_id == other.entry_id
    state = hass.states.get(SENSOR)
    assert state.state != STATE_UNAVAILABLE
    assert [e for e in hass.states.async_entity_ids("sensor") if "groups" in e] == [
        SENSOR
    ]

    # Setting the speaker up again does not add a second one.
    assert await hass.config_entries.async_setup(owning.entry_id)
    await hass.async_block_till_done()
    assert len(_groups_sensors(hass)) == 1
    assert hass.states.get(SENSOR).state != STATE_UNAVAILABLE

    # A reload of either speaker keeps it, under the same entity ID.
    for entry in (first, second):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert [e.entity_id for e in _groups_sensors(hass)] == [SENSOR]
        assert hass.states.get(SENSOR).state != STATE_UNAVAILABLE


async def test_sensor_goes_with_the_last_speaker(
    hass: HomeAssistant, two_speakers
) -> None:
    for entry in two_speakers:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert all(e.state is ConfigEntryState.NOT_LOADED for e in two_speakers)
    assert hass.states.get(SENSOR).state == STATE_UNAVAILABLE
    assert len(_groups_sensors(hass)) == 1


async def test_sensor_survives_removing_its_owner(
    hass: HomeAssistant, two_speakers
) -> None:
    owner = _groups_sensors(hass)[0].config_entry_id
    (other,) = [e for e in two_speakers if e.entry_id != owner]
    assert await hass.config_entries.async_remove(owner)
    await hass.async_block_till_done()

    (registered,) = _groups_sensors(hass)
    assert registered.entity_id == SENSOR
    assert registered.config_entry_id == other.entry_id
    assert hass.states.get(SENSOR).state != STATE_UNAVAILABLE
