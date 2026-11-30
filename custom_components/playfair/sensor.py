"""Firmware, Play-Fi settings and preset sensors for a Play-Fi speaker."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PlayfairConfigEntry, PlayfairCoordinator, PlayfairState
from .playfi import SESSION_STATES, PlayFiInfo


@dataclass(frozen=True, kw_only=True)
class PlayfairSensorDescription(SensorEntityDescription):
    """Describes a sensor and how to read it from the state."""

    value_fn: Callable[[PlayfairState], str | int | None]
    # Whether the value can be read at all; the entity is unavailable if not.
    exists_fn: Callable[[PlayfairState], bool] = lambda _state: True
    attrs_fn: Callable[[PlayfairState], dict[str, Any]] | None = None


def _info(fn: Callable[[PlayFiInfo], str | int | None]):
    return lambda state: fn(state.playfi_info) if state.playfi_info else None


def _preset_attrs(state: PlayfairState) -> dict[str, Any]:
    return {
        "presets": [
            {
                "slot": p.slot,
                "name": p.name,
                "track": p.title,
                "artist": p.artist,
                "album": p.album,
                "service": p.service,
                "media_content_id": p.playlist_token,
                "volume": p.primary_volume,
                "shuffle": p.shuffle,
                "repeat": p.repeat,
            }
            for p in state.presets or []
        ]
    }


SENSORS: tuple[PlayfairSensorDescription, ...] = (
    PlayfairSensorDescription(
        key="playfi_firmware",
        translation_key="playfi_firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.firmware.playfi,
    ),
    PlayfairSensorDescription(
        key="cast_firmware",
        translation_key="cast_firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.firmware.cast,
    ),
    PlayfairSensorDescription(
        key="presets",
        translation_key="presets",
        value_fn=lambda state: len(state.presets) if state.presets is not None else None,
        exists_fn=lambda state: state.presets is not None,
        attrs_fn=_preset_attrs,
    ),
    PlayfairSensorDescription(
        key="playfi_session",
        translation_key="playfi_session",
        device_class=SensorDeviceClass.ENUM,
        options=list(SESSION_STATES),
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_info(lambda i: i.session_state if i.session_state in SESSION_STATES else None),
        exists_fn=lambda state: state.playfi_info is not None,
    ),
    PlayfairSensorDescription(
        key="autopower",
        translation_key="autopower",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.playfi.autopower if state.playfi else None,
    ),
    PlayfairSensorDescription(
        key="headfi_input",
        translation_key="headfi_input",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_info(lambda i: i.headfi_input),
        exists_fn=lambda state: state.playfi_info is not None,
    ),
    PlayfairSensorDescription(
        key="crossover",
        translation_key="crossover",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_info(lambda i: i.crossover),
        exists_fn=lambda state: state.playfi_info is not None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PlayfairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    async_add_entities(PlayfairSensor(entry, desc) for desc in SENSORS)


class PlayfairSensor(CoordinatorEntity[PlayfairCoordinator], SensorEntity):
    """A sensor reading one value from the coordinator state."""

    _attr_has_entity_name = True
    entity_description: PlayfairSensorDescription

    def __init__(
        self, entry: PlayfairConfigEntry, description: PlayfairSensorDescription
    ) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self.entity_description = description
        dev = entry.runtime_data.device
        self._attr_unique_id = f"{dev.udn}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.udn)}, name=dev.name
        )

    @property
    def available(self) -> bool:
        return super().available and self.entity_description.exists_fn(
            self.coordinator.data
        )

    @property
    def native_value(self) -> str | int | None:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
