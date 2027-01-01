"""Sync delay number entity for a Play-Fi speaker."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PlayfairConfigEntry, PlayfairCoordinator
from .playfi import MAX_SYNC_DELAY
from .playfi_client import PlayFiError, async_set_sync_delay


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PlayfairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sync delay."""
    async_add_entities([PlayfairSyncDelay(entry)])


class PlayfairSyncDelay(CoordinatorEntity[PlayfairCoordinator], NumberEntity):
    """The extra audio delay the Play-Fi app's Sync Helper sets (query 36).

    The value shown is the one the speaker broadcasts, so it follows a change
    within a few seconds, and is unavailable while there is no broadcast.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "sync_delay"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS
    _attr_native_min_value = 0
    _attr_native_max_value = MAX_SYNC_DELAY
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, entry: PlayfairConfigEntry) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self._rt = entry.runtime_data
        dev = self._rt.device
        self._attr_unique_id = f"{dev.udn}_sync_delay"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.udn)}, name=dev.name
        )

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    @property
    def native_value(self) -> int | None:
        state = self.coordinator.live_playfi
        return state.sync_delay if state is not None else None

    async def async_set_native_value(self, value: float) -> None:
        try:
            await async_set_sync_delay(self._rt.speaker.host, round(value))
        except PlayFiError as err:
            raise HomeAssistantError(f"Could not set the sync delay: {err}") from err
