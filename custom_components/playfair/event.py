"""Session-start event entity for a Play-Fi speaker.

Fires when the speaker starts playing on its own: a preset (favourite) button
pressed, Spotify Connect or AirPlay connecting, or another Play-Fi service.
It is read from the speaker's Play-Fi broadcast, so it fires within a few
seconds and without polling Spotify.
"""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import PlayfairConfigEntry
from .playfi import SESSION_TYPES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PlayfairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the session event."""
    async_add_entities([PlayfairSessionEvent(entry)])


class PlayfairSessionEvent(EventEntity):
    """Something started playing on the speaker.

    Event types: ``preset`` (a stored preset started; ``slot`` and ``preset``
    name it, ``started_by`` says whether a button or Home Assistant started
    it), ``spotify_connect``, ``airplay`` and ``other``.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "session_started"
    _attr_event_types = list(SESSION_TYPES)
    _attr_should_poll = False

    def __init__(self, entry: PlayfairConfigEntry) -> None:
        self._coordinator = entry.runtime_data.coordinator
        dev = entry.runtime_data.device
        self._attr_unique_id = f"{dev.udn}_session_started"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.udn)}, name=dev.name
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._coordinator.async_add_session_listener(self._on_session)
        )

    @callback
    def _on_session(self, kind: str, data: dict) -> None:
        self._trigger_event(kind, data)
        self.async_write_ha_state()
