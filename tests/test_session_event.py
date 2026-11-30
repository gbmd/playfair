"""Session-start detection and the Session started event entity."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.playfair import playfi
from custom_components.playfair.const import DOMAIN
from custom_components.playfair.playfi import (
    PlayFiState,
    Preset,
    SessionSnapshot,
    session_start,
)

from .conftest import CAST_UUID, ENTITY_ID, HOST, UDN, FakePlayFiListener

EVENT_ID = "event.loewe_klang_mr3_session_started"

ZINA = Preset(
    slot=0, position=1, title="Zina", artist="Babylone", album="Brya",
    station="Zina", service="spotify_media", playlist_token="spotify:album:brya",
)
PLAYLIST = Preset(
    slot=5, position=2, title="QUARTER LIFE CRISIS", artist="Taylor Bickett",
    station="Taylor Bickett Popular", service="spotify_media",
)
PRESETS = [ZINA, PLAYLIST]


def snap(source="spotify_media", playing=True, track="Zina", artist="Babylone",
         station=None) -> SessionSnapshot:
    return SessionSnapshot(source, playing, track, artist, station)


IDLE = snap(source=None, playing=False, track=None, artist=None)


def test_preset_button_from_idle() -> None:
    assert session_start(IDLE, snap(), PRESETS) == ("preset", ZINA)


def test_preset_matches_by_playlist_name() -> None:
    new = snap(track="Quarter Life Crisis", artist="Someone", station="Taylor Bickett Popular")
    assert session_start(IDLE, new, PRESETS) == ("preset", PLAYLIST)


def test_same_title_other_artist_is_not_a_preset() -> None:
    assert session_start(IDLE, snap(artist="A cover band"), PRESETS) == (
        "spotify_connect",
        None,
    )


def test_preset_pressed_while_spotify_plays() -> None:
    playing_other = snap(track="Something else", artist="Other")
    assert session_start(playing_other, snap(), PRESETS) == ("preset", ZINA)


def test_next_track_and_still_playing_are_not_starts() -> None:
    playing_other = snap(track="Something else", artist="Other")
    assert session_start(playing_other, snap(track="Next", artist="Other"), PRESETS) is None
    assert session_start(snap(), snap(), PRESETS) is None


def test_resume_after_pause() -> None:
    # Same source and track again: resumed, even when the track is a preset's.
    paused = snap(playing=False)
    assert session_start(paused, snap(), PRESETS) == ("resumed", None)
    paused_other = snap(track="Something else", artist="Other", playing=False)
    assert session_start(
        paused_other, snap(track="Something else", artist="Other"), PRESETS
    ) == ("resumed", None)
    # A different track after a pause is a jump, not a resume.
    assert session_start(paused_other, snap(), PRESETS) == ("preset", ZINA)


def test_other_sources() -> None:
    airplay = snap(source="airplay_media", track="Song", artist="X")
    assert session_start(IDLE, airplay, PRESETS) == ("airplay", None)
    tidal = snap(source="tidal_media", track="Song", artist="X")
    assert session_start(IDLE, tidal, PRESETS) == ("other", None)
    # Switching from AirPlay to Spotify Connect is a new session.
    assert session_start(airplay, snap(track="New", artist="Y"), PRESETS) == (
        "spotify_connect",
        None,
    )


def test_no_start_without_history_or_when_not_playing() -> None:
    assert session_start(None, snap(), PRESETS) is None
    assert session_start(IDLE, snap(playing=False), PRESETS) is None
    assert session_start(IDLE, IDLE, PRESETS) is None


def _announce(**kw) -> PlayFiState:
    base = dict(
        ip_address=HOST, source="spotify_media", pstate=playfi.PSTATE_PLAYING,
        track="Zina", artist="Babylone", metadata_reported=True,
    )
    base.update(kw)
    return PlayFiState(**base)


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


async def test_event_fires_for_preset_button(hass: HomeAssistant, setup) -> None:
    listener = FakePlayFiListener.instance
    listener.push(_announce(source=None, pstate=0, track=None, artist=None))
    await hass.async_block_till_done()
    assert hass.states.get(EVENT_ID).attributes.get("event_type") is None

    listener.push(_announce())
    await hass.async_block_till_done()
    state = hass.states.get(EVENT_ID)
    assert state.attributes["event_type"] == "preset"
    assert state.attributes["slot"] == 0
    assert state.attributes["preset"] == "Zina"
    assert state.attributes["started_by"] == "speaker"
    assert state.attributes["media_content_id"] == "spotify:album:brya"
    fired = state.state

    # The same session repeating in later announces does not fire again.
    listener.push(_announce())
    await hass.async_block_till_done()
    assert hass.states.get(EVENT_ID).state == fired


async def test_event_marks_presets_started_from_home_assistant(
    hass: HomeAssistant, setup
) -> None:
    listener = FakePlayFiListener.instance
    listener.push(_announce(source=None, pstate=0, track=None, artist=None))
    await hass.async_block_till_done()
    await hass.services.async_call(
        "media_player", "play_media",
        {"entity_id": ENTITY_ID, "media_content_type": "preset", "media_content_id": "0"},
        blocking=True,
    )
    listener.push(_announce())
    await hass.async_block_till_done()
    assert hass.states.get(EVENT_ID).attributes["started_by"] == "home_assistant"


async def test_frame_without_metadata_does_not_fake_a_start(
    hass: HomeAssistant, setup
) -> None:
    listener = FakePlayFiListener.instance
    listener.push(_announce(track="Other", artist="Other"))
    await hass.async_block_till_done()
    before = hass.states.get(EVENT_ID).state
    # A status frame without <metadata>, then the session continues.
    listener.push(PlayFiState(ip_address=HOST, pstate=1, device_id="x"))
    listener.push(_announce(track="Other", artist="Other"))
    await hass.async_block_till_done()
    assert hass.states.get(EVENT_ID).state == before


async def test_event_fires_for_resume(hass: HomeAssistant, setup) -> None:
    listener = FakePlayFiListener.instance
    listener.push(_announce(track="Other", artist="X"))
    await hass.async_block_till_done()
    listener.push(_announce(track="Other", artist="X", pstate=0))
    await hass.async_block_till_done()
    listener.push(_announce(track="Other", artist="X"))
    await hass.async_block_till_done()
    state = hass.states.get(EVENT_ID)
    assert state.attributes["event_type"] == "resumed"
    assert state.attributes["source"] == "spotify_media"
    assert "slot" not in state.attributes


async def test_preset_shown_paused_before_it_plays(hass: HomeAssistant, setup) -> None:
    """Seen on hardware: AirPlay played, then a favourite button was pressed.

    The speaker first announced the favourite's track paused, then playing.
    That is the preset starting, not a resume.
    """
    listener = FakePlayFiListener.instance
    listener.push(_announce(source="airplay_media", track="Podcast", artist="Someone"))
    await hass.async_block_till_done()
    listener.push(_announce(source="airplay_media", track="Podcast", artist="Someone", pstate=0))
    listener.push(_announce(pstate=0))
    await hass.async_block_till_done()
    listener.push(_announce())
    await hass.async_block_till_done()
    state = hass.states.get(EVENT_ID)
    assert state.attributes["event_type"] == "preset"
    assert state.attributes["preset"] == "Zina"


async def test_first_session_after_restart_on_an_idle_speaker(
    hass: HomeAssistant, setup
) -> None:
    """Seen on hardware: a speaker idle since HA started sent only status
    frames without metadata, so its first session had nothing to compare
    with and was not reported. An idle frame is a baseline too."""
    listener = FakePlayFiListener.instance
    listener.push(PlayFiState(ip_address=HOST, pstate=0, device_id="x"))
    await hass.async_block_till_done()
    listener.push(_announce(track="Other", artist="X"))
    await hass.async_block_till_done()
    assert hass.states.get(EVENT_ID).attributes["event_type"] == "spotify_connect"


async def test_music_already_playing_at_startup_is_not_a_start(
    hass: HomeAssistant, setup
) -> None:
    listener = FakePlayFiListener.instance
    listener.push(PlayFiState(ip_address=HOST, pstate=playfi.PSTATE_PLAYING, device_id="x"))
    listener.push(_announce(track="Other", artist="X"))
    await hass.async_block_till_done()
    assert hass.states.get(EVENT_ID).attributes.get("event_type") is None


# Saved from a link: the name stands in for the track, and there is no artist.
ALBUM = Preset(
    slot=1,
    position=1,
    title="In Between Dreams",
    station="In Between Dreams",
    service="spotify_media",
    playlist_token="spotify:album:abc",
)
SONG = Preset(
    slot=2,
    position=2,
    title="I'm Yours",
    station="I'm Yours",
    service="spotify_media",
    playlist_token="spotify:track:def",
)


def _album_track(track="Better Together", source="spotify_media", playing=True):
    return SessionSnapshot(
        source, playing, track, "Jack Johnson", None, "In Between Dreams"
    )


def test_album_and_linked_song_favourites_are_recognised() -> None:
    assert session_start(IDLE, _album_track(), [ALBUM]) == ("preset", ALBUM)
    new = snap(track="I'm Yours", artist="Jason Mraz")
    assert session_start(IDLE, new, [SONG]) == ("preset", SONG)
    # Pressed after other Spotify music had stopped.
    stopped = snap(track="Old", artist="Y", playing=False)
    assert session_start(stopped, _album_track(), [ALBUM]) == ("preset", ALBUM)


def test_loose_match_does_not_fire_within_a_session() -> None:
    playing_other = snap(track="Old", artist="Y")
    assert session_start(playing_other, _album_track(), [ALBUM]) is None
    assert session_start(playing_other, snap(track="I'm Yours"), [SONG]) is None
    first = _album_track()
    assert session_start(first, _album_track("Never Know"), [ALBUM]) is None


def test_requested_preset_needs_no_recognition() -> None:
    new = snap(track="Anything", artist="Anyone")
    for prev in (None, IDLE, snap(track="Old", artist="Y")):
        assert session_start(prev, new, [], ALBUM) == ("preset", ALBUM)
    # Still the old music: the requested preset has not started yet.
    assert session_start(new, new, [], ALBUM) is None
    airplay = snap(source="airplay_media")
    assert session_start(IDLE, airplay, [], ALBUM) == ("airplay", None)


PODCAST = Preset(
    slot=0, position=1, title="Zina", artist="Babylone", station="A show",
    service="spotify_media", playlist_token="spotify:show:abc",
)


async def _request_preset(
    hass: HomeAssistant, playfi_control, preset: Preset = PODCAST
) -> FakePlayFiListener:
    playfi_control.presets = [preset]
    listener = FakePlayFiListener.instance
    listener.push(_announce(source=None, pstate=0, track=None, artist=None))
    await hass.async_block_till_done()
    await hass.services.async_call(
        "media_player", "play_media",
        {"entity_id": ENTITY_ID, "media_content_type": "preset", "media_content_id": "0"},
        blocking=True,
    )
    listener.push(_announce(track="Previous song", artist="Someone"))
    await hass.async_block_till_done()
    return listener


async def test_requested_preset_waits_for_its_track(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    listener = await _request_preset(hass, playfi_control)
    assert hass.states.get(EVENT_ID).attributes.get("event_type") is None
    listener.push(_announce())
    await hass.async_block_till_done()
    state = hass.states.get(EVENT_ID)
    assert state.attributes["title"] == "Zina"
    assert state.attributes["started_by"] == "home_assistant"


async def test_requested_preset_reported_after_a_wait(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    listener = await _request_preset(hass, playfi_control)
    assert hass.states.get(EVENT_ID).attributes.get("event_type") is None
    listener.push(_announce(track="Episode", artist="Host"))
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=7))
    await hass.async_block_till_done()
    state = hass.states.get(EVENT_ID)
    assert state.attributes["event_type"] == "preset"
    assert state.attributes["slot"] == 0
    assert state.attributes["title"] == "Episode"


async def test_requested_music_is_reported_at_once(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    await _request_preset(hass, playfi_control, ZINA)
    assert hass.states.get(EVENT_ID).attributes["event_type"] == "preset"


def test_title_cut_off_by_the_announce_still_matches() -> None:
    full = "All Too Well (10 Minute Version) (Taylor's Version) (From The Vault)"
    preset = Preset(
        slot=5, position=1, title=full, artist="Taylor Swift",
        service="spotify_media",
    )
    cut = snap(track=full[:63], artist="Taylor Swift")
    assert session_start(IDLE, cut, [preset]) == ("preset", preset)
    short = snap(track="All Too Well", artist="Taylor Swift")
    assert session_start(IDLE, short, [preset]) == ("spotify_connect", None)

