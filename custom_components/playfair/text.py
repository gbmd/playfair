"""Speaker name text entity for a Play-Fi speaker."""

from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PlayfairConfigEntry, PlayfairCoordinator
from .playfi import MAX_NAME_LENGTH
from .playfi_client import PlayFiError, async_rename


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PlayfairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the speaker name."""
    async_add_entities([PlayfairSpeakerName(entry)])


class PlayfairSpeakerName(CoordinatorEntity[PlayfairCoordinator], TextEntity):
    """The name the speaker shows in AirPlay, Spotify Connect and UPnP.

    Setting it renames the speaker itself (Play-Fi query 23), as the Play-Fi
    app does. The Home Assistant device keeps its own name.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "speaker_name"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min = 1
    _attr_native_max = MAX_NAME_LENGTH

    def __init__(self, entry: PlayfairConfigEntry) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self._rt = entry.runtime_data
        dev = self._rt.device
        self._attr_unique_id = f"{dev.udn}_speaker_name"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.udn)}, name=dev.name
        )

    @property
    def native_value(self) -> str | None:
        return self.coordinator.data.speaker_name or self._rt.device.name

    async def async_set_value(self, value: str) -> None:
        name = value.strip()
        try:
            await async_rename(self._rt.speaker.host, name)
        except (PlayFiError, ValueError) as err:
            raise HomeAssistantError(f"Could not rename the speaker: {err}") from err
        await self.coordinator.async_refresh_name(expected=name)
