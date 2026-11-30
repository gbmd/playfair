"""What to save as a favourite: a Spotify link, or what Spotify plays now.

A speaker only saves a favourite from its button while it is the Spotify
Connect target itself. In a Music Assistant group it plays the group's stream
instead, but Spotify still knows what is playing (on the group's Spotify
Connect device), so Home Assistant's Spotify integration can tell which
playlist or album to write into the preset store.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

_KINDS = ("playlist", "album", "artist", "track", "show", "episode")
_URI = re.compile(rf"^spotify:(?:user:[^:]+:)?({'|'.join(_KINDS)}):([A-Za-z0-9]+)$")
_LINK = re.compile(
    rf"^https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(?:embed/)?"
    rf"({'|'.join(_KINDS)})/([A-Za-z0-9]+)(?:[/?#].*)?$"
)
_PLAYING = ("playing", "paused")


@dataclass(frozen=True)
class SpotifyItem:
    """Something a favourite can play, with the names the store keeps."""

    uri: str
    # The playlist, album, artist or show name: what the card shows.
    name: str | None = None
    track: str | None = None
    artist: str | None = None
    album: str | None = None
    image_url: str | None = None


def spotify_uri(value: str) -> str | None:
    """A ``spotify:<kind>:<id>`` URI from a URI or an open.spotify.com link."""
    value = value.strip()
    if match := _URI.match(value) or _LINK.match(value):
        return f"spotify:{match.group(1)}:{match.group(2)}"
    return None


def _first(items: Any) -> Any:
    return items[0] if items else None


def _from_playback(playback: Any, playlist: Any) -> SpotifyItem | None:
    """The playing context (or track) from the Spotify integration's data."""
    item = getattr(playback, "item", None)
    if item is None:
        return None
    track = getattr(item, "name", None)
    album = getattr(item, "album", None)
    album_name = getattr(album, "name", None)
    artist = getattr(_first(getattr(item, "artists", None)), "name", None)
    image = getattr(_first(getattr(album, "images", None)), "url", None)
    context = getattr(playback, "context", None)
    uri = spotify_uri(getattr(context, "uri", None) or "")
    kind = uri.split(":")[1] if uri else None
    if kind == "playlist" and playlist is not None and getattr(playlist, "uri", None) == uri:
        name = getattr(playlist, "name", None)
    elif kind == "album":
        name = album_name
    elif kind == "artist":
        name = artist
    else:
        # No context Home Assistant can name (or none at all): the track.
        uri = spotify_uri(getattr(item, "uri", None) or "")
        name = track
    if uri is None:
        return None
    return SpotifyItem(uri, name, track, artist, album_name, image)


def spotify_entities(hass: HomeAssistant, configured: str | None) -> list[str]:
    """Spotify media players, the configured one alone if there is one."""
    if configured:
        return [configured]
    return [
        entry.entity_id
        for entry in er.async_get(hass).entities.values()
        if entry.platform == "spotify" and entry.domain == "media_player"
    ]


def now_playing(hass: HomeAssistant, entity_ids: list[str]) -> SpotifyItem | None:
    """What Spotify plays now, on any device, preferring a playing account."""
    states = [s for e in entity_ids if (s := hass.states.get(e)) and s.state in _PLAYING]
    states.sort(key=lambda s: s.state != "playing")
    registry = er.async_get(hass)
    for state in states:
        reg = registry.async_get(state.entity_id)
        entry = (
            hass.config_entries.async_get_entry(reg.config_entry_id)
            if reg is not None and reg.config_entry_id
            else None
        )
        data = getattr(getattr(getattr(entry, "runtime_data", None), "coordinator", None), "data", None)
        if data is not None and (
            found := _from_playback(
                getattr(data, "current_playback", None), getattr(data, "playlist", None)
            )
        ):
            return found
        # Without the integration's data: the track, as the entity shows it.
        attrs = state.attributes
        if uri := spotify_uri(attrs.get("media_content_id") or ""):
            return SpotifyItem(
                uri,
                attrs.get("media_title"),
                attrs.get("media_title"),
                attrs.get("media_artist"),
                attrs.get("media_album_name"),
            )
    return None
