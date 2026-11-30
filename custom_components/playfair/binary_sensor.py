"""Binary sensors for a Play-Fi speaker."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PlayfairConfigEntry, PlayfairCoordinator, PlayfairState


@dataclass(frozen=True, kw_only=True)
class PlayfairBinarySensorDescription(BinarySensorEntityDescription):
    """A Play-Fi setting read from the control port."""

    value_fn: Callable[[PlayfairState], bool | None]


PLAYFI_SENSORS: tuple[PlayfairBinarySensorDescription, ...] = (
    PlayfairBinarySensorDescription(
        key="cast_enabled",
        translation_key="cast_enabled",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.playfi_info.cast_enabled if s.playfi_info else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PlayfairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    async_add_entities(
        [
            PlayfairUpdateAvailable(entry),
            *(PlayfairPlayFiBinarySensor(entry, desc) for desc in PLAYFI_SENSORS),
        ]
    )


class PlayfairPlayFiBinarySensor(CoordinatorEntity[PlayfairCoordinator], BinarySensorEntity):
    """A Play-Fi on/off setting."""

    _attr_has_entity_name = True
    entity_description: PlayfairBinarySensorDescription

    def __init__(
        self, entry: PlayfairConfigEntry, description: PlayfairBinarySensorDescription
    ) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self.entity_description = description
        dev = entry.runtime_data.device
        self._attr_unique_id = f"{dev.udn}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.udn)}, name=dev.name
        )

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def available(self) -> bool:
        return super().available and self.is_on is not None


class PlayfairUpdateAvailable(CoordinatorEntity[PlayfairCoordinator], BinarySensorEntity):
    """Reports the Cast platform's firmware update-available flag.

    This reflects the Chromecast built-in firmware (``has_update`` from the
    device's eureka_info), which updates itself over the air. The Play-Fi
    firmware is still updated through the Play-Fi app or a USB stick.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "update_available"
    _attr_device_class = BinarySensorDeviceClass.UPDATE
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: PlayfairConfigEntry) -> None:
        super().__init__(entry.runtime_data.coordinator)
        dev = entry.runtime_data.device
        self._attr_unique_id = f"{dev.udn}_update_available"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.udn)}, name=dev.name
        )

    @property
    def is_on(self) -> bool | None:
        """Return whether a Cast firmware update is available."""
        return self.coordinator.data.firmware.update_available

    @property
    def available(self) -> bool:
        """Only available once the update flag has been read."""
        return (
            super().available
            and self.coordinator.data.firmware.update_available is not None
        )
