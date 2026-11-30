"""Saving a Spotify link or what Spotify plays now to a preset button."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair.const import DOMAIN
from custom_components.playfair.playfi import Preset
from custom_components.playfair.spotify_context import spotify_uri

from .conftest import CAST_UUID, ENTITY_ID, HOST, UDN

TEMPLATE = Preset(
    slot=2,
    position=1,
    title="Old track",
    service="spotify_media",
    fields=(
        ("id", "2"), ("playlisttoken", "spotify:playlist:old"),
        ("artist", "Old artist"), ("album", "Old album"),
        ("trackname", "Old track"), ("imageurl", "http://old"),
        ("service", "spotify_media"), ("stationid", "Old list"),
        ("contenttype", "playlist"), ("trackindex", "7"), ("trackoffset", "9000"),
        ("username", "someone"), ("primaryvolume", "-20"),
        ("linkeddeviceids", "62b600000011"), ("devicevolumes", "-20"),
        ("shufflemode", "1"), ("repeatmode", "0"),
    ),
)


@pytest.fixture
async def setup(hass: HomeAssistant, speaker, cast, playfi_control):
    playfi_control.presets = [TEMPLATE]
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _spotify(hass: HomeAssistant, playback=None, playlist=None, **attrs) -> None:
    """A Spotify account entity, optionally with the integration's data."""
    spotify = MockConfigEntry(domain="spotify", unique_id="me")
    spotify.add_to_hass(hass)
    if playback is not None:
        spotify.runtime_data = SimpleNamespace(
            coordinator=SimpleNamespace(
                data=SimpleNamespace(current_playback=playback, playlist=playlist)
            )
        )
    er.async_get(hass).async_get_or_create(
        "media_player", "spotify", "me", config_entry=spotify,
        suggested_object_id="spotify_me",
    )
    hass.states.async_set("media_player.spotify_me", "playing", attrs)


def _playback(context_uri: str | None, kind: str | None = None):
    return SimpleNamespace(
        context=SimpleNamespace(uri=context_uri, context_type=kind) if context_uri else None,
        item=SimpleNamespace(
            name="22",
            uri="spotify:track:t22",
            artists=[SimpleNamespace(name="Taylor Swift")],
            album=SimpleNamespace(
                name="Red", images=[SimpleNamespace(url="http://cover")]
            ),
        ),
    )


async def _save(hass: HomeAssistant, **data) -> None:
    await hass.services.async_call(
        DOMAIN, "save_preset", {"entity_id": ENTITY_ID, **data}, blocking=True
    )


def test_spotify_uri() -> None:
    assert spotify_uri("spotify:playlist:37i9dQZF1DX") == "spotify:playlist:37i9dQZF1DX"
    assert (
        spotify_uri("https://open.spotify.com/intl-de/album/4hD?si=abc")
        == "spotify:album:4hD"
    )
    assert spotify_uri(" https://open.spotify.com/track/7x ") == "spotify:track:7x"
    assert spotify_uri("spotify:user:me:playlist:abc") == "spotify:playlist:abc"
    assert spotify_uri("library://playlist/1") is None
    assert spotify_uri("https://example.com/playlist/1") is None


async def test_save_link_over_existing_slot(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    await _save(
        hass, slot=2, media="https://open.spotify.com/playlist/abc?si=x", name="Chill"
    )
    [(host, fields)] = playfi_control.saved
    assert host == HOST
    record = dict(fields)
    assert record["id"] == "2"
    assert record["playlisttoken"] == "spotify:playlist:abc"
    assert record["stationid"] == "Chill" and record["trackname"] == "Chill"
    assert record["artist"] == "" and record["album"] == "" and record["imageurl"] == ""
    assert record["trackindex"] == "0" and record["trackoffset"] == "0"
    assert record["linkeddeviceids"] == "" and record["devicevolumes"] == ""
    # The button keeps its settings and the speaker's own fields.
    assert record["primaryvolume"] == "-20" and record["shufflemode"] == "1"
    assert record["username"] == "someone" and record["service"] == "spotify_media"
    # The speaker's field order is kept.
    assert [t for t, _ in fields] == [t for t, _ in TEMPLATE.fields]


async def test_save_now_playing_playlist_to_new_slot(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    _spotify(
        hass,
        _playback("spotify:playlist:p1", "playlist"),
        SimpleNamespace(uri="spotify:playlist:p1", name="Road trip"),
    )
    await _save(hass, slot=4)
    record = dict(playfi_control.saved[0][1])
    # A slot that holds nothing yet starts from another stored preset.
    assert record["id"] == "4"
    assert record["playlisttoken"] == "spotify:playlist:p1"
    assert record["stationid"] == "Road trip"
    assert record["trackname"] == "22" and record["artist"] == "Taylor Swift"
    assert record["album"] == "Red" and record["imageurl"] == "http://cover"


async def test_save_now_playing_album_and_track(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    _spotify(hass, _playback("spotify:album:a1", "album"))
    await _save(hass, slot=1)
    record = dict(playfi_control.saved[0][1])
    assert record["playlisttoken"] == "spotify:album:a1"
    assert record["stationid"] == "Red"


async def test_save_now_playing_without_context(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    _spotify(hass, _playback(None))
    await _save(hass, slot=1, name="Just this song")
    record = dict(playfi_control.saved[0][1])
    assert record["playlisttoken"] == "spotify:track:t22"
    assert record["stationid"] == "Just this song"


async def test_save_now_playing_from_entity_attributes(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    # Without the Spotify integration's data: the track the entity shows.
    _spotify(
        hass, media_content_id="spotify:track:x9", media_title="Song",
        media_artist="Band",
    )
    await _save(hass, slot=3)
    record = dict(playfi_control.saved[0][1])
    assert record["playlisttoken"] == "spotify:track:x9"
    assert record["stationid"] == "Song" and record["artist"] == "Band"


async def test_save_errors(hass: HomeAssistant, setup, playfi_control) -> None:
    with pytest.raises(HomeAssistantError, match="Nothing is playing"):
        await _save(hass, slot=1)
    with pytest.raises(HomeAssistantError, match="Not a Spotify link"):
        await _save(hass, slot=1, media="library://playlist/1")
    playfi_control.presets = []
    with pytest.raises(
        HomeAssistantError,
        match="^Loewe klang mr3 has no favourite saved from its buttons yet",
    ):
        await _save(hass, slot=1, media="spotify:album:a1")
    assert playfi_control.saved == []
