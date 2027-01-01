"""Diagnostics for Play-Fi speakers."""

from __future__ import annotations

import re
from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONF_SPOTIFY_ENTITY
from .devices import identify
from .coordinator import PlayfairConfigEntry

# Diagnostics get attached to public issues. Keep what helps map Play-Fi sources
# (source, state, firmware) and drop addresses, identifiers and listening history.
# Track URIs may also carry a signed Home Assistant URL.
TO_REDACT = {
    "host",
    "mac",
    "udn",
    "cast_uuid",
    "device_id",
    "ip_address",
    # Multiroom: the leader's id, or the controller's IP address.
    "linked",
    "paired",
    # Saved groups: Play-Fi ids of the leader and members.
    "leader",
    "members",
    # Stereo pair: the Play-Fi ids of its speakers.
    "left",
    "right",
    "name",
    "uri",
    "image_url",
    "title",
    "artist",
    "album",
    "album_artist",
    "track",
    "station",
    "playlist_token",
    "linked_device_ids",
    # The raw preset record repeats every field above.
    "fields",
    CONF_SPOTIFY_ENTITY,
}


def _without_addresses(text: str | None, host: str | None) -> str | None:
    """Drop the speaker's host and any IPv4 address from an error message."""
    if text is None:
        return None
    if host:
        text = text.replace(host, "**REDACTED**")
    return re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "**REDACTED**", text)


def _support(vendor: str | None, model: str | None) -> dict[str, str | None]:
    """Which supported devices entry the speaker matched, if any."""
    known = identify(vendor, model)
    return {
        "matched": known.title if known else None,
        "level": known.support.value if known else "unknown",
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: PlayfairConfigEntry
) -> dict[str, Any]:
    """Return the redacted device state; useful for mapping new Play-Fi sources."""
    rt = getattr(entry, "runtime_data", None)
    if rt is None:
        # Not set up (e.g. retrying because the speaker is unreachable).
        return {"state": entry.state.value, "options": dict(entry.options)}
    data = rt.coordinator.data
    return async_redact_data(
        {
            "device": asdict(rt.device),
            "support": _support(rt.device.vendor, rt.device.model),
            "upnp": asdict(data.upnp) if data else None,
            "cast": asdict(data.cast) if data else None,
            "firmware": asdict(data.firmware) if data else None,
            "airplay_active": data.airplay_active if data else None,
            "playfi": asdict(data.playfi) if data and data.playfi else None,
            "playfi_info": (
                asdict(data.playfi_info) if data and data.playfi_info else None
            ),
            "presets": (
                [asdict(p) for p in data.presets]
                if data and data.presets is not None
                else None
            ),
            "presets_error": _without_addresses(
                rt.coordinator.presets_error, entry.data.get(CONF_HOST)
            ),
            "options": dict(entry.options),
        },
        TO_REDACT,
    )
