"""Firmware, Play-Fi settings and preset sensors for a Play-Fi speaker.

Also the one system-wide groups sensor, which no single speaker owns.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .coordinator import (
    ALIVE_WINDOW,
    PlayfairConfigEntry,
    PlayfairCoordinator,
    PlayfairRuntimeData,
    PlayfairState,
)
from .playfi import SESSION_STATES, PlayFiInfo, playfi_id
from .system import SpeakerView, build_overview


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
    if (system := hass.data.get(SYSTEM)) is None:
        system = hass.data[SYSTEM] = SystemGroups(hass)
    system.async_add_speaker(entry, async_add_entities)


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


# ---- the system-wide groups sensor -------------------------------------------

SYSTEM: HassKey[SystemGroups] = HassKey(f"{DOMAIN}_system")
SYSTEM_DEVICE = "system"
# A speaker that goes quiet changes no coordinator data, so the overview is
# also refreshed on a timer to move it to ``offline``.
SYSTEM_REFRESH = timedelta(seconds=ALIVE_WINDOW / 3)


class SystemGroups:
    """Keeps one groups sensor alive while any speaker is loaded.

    Every speaker is its own config entry, and an entity has to belong to one
    of them. The sensor is added by the first speaker to set up; when that
    speaker unloads (a reload, or it is removed), the sensor is added again
    from another loaded speaker under the same unique ID, so the registry
    entry, entity ID and history carry over. It goes away with the last one.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        # Entry id -> the sensor platform's add callback, and the unsubscribe
        # from its coordinator.
        self._adders: dict[str, AddConfigEntryEntitiesCallback] = {}
        self._unsubs: dict[str, Callable[[], None]] = {}
        self.owner: str | None = None
        self.sensor: PlayfairGroupsSensor | None = None

    @callback
    def async_add_speaker(
        self, entry: PlayfairConfigEntry, add_entities: AddConfigEntryEntitiesCallback
    ) -> None:
        entry_id = entry.entry_id
        self._adders[entry_id] = add_entities
        self._unsubs[entry_id] = entry.runtime_data.coordinator.async_add_listener(
            self.async_update
        )
        entry.async_on_unload(lambda: self._async_remove_speaker(entry_id))
        if self.owner is None:
            self._async_create(entry_id)
        else:
            self.async_update()

    @callback
    def _async_create(self, entry_id: str) -> None:
        self.owner = entry_id
        self.sensor = PlayfairGroupsSensor()
        self._adders[entry_id]([self.sensor])

    @callback
    def _async_remove_speaker(self, entry_id: str) -> None:
        """Runs after the entry's platforms unloaded, its sensor with them."""
        self._adders.pop(entry_id, None)
        if (unsub := self._unsubs.pop(entry_id, None)) is not None:
            unsub()
        if self.owner != entry_id:
            self.async_update()
            return
        self.owner = self.sensor = None
        if self._adders and not self.hass.is_stopping:
            self._async_create(next(iter(self._adders)))

    @callback
    def async_update(self) -> None:
        if self.sensor is not None and self.sensor.added:
            self.sensor.async_refresh()


def _speaker_view(hass: HomeAssistant, rt: PlayfairRuntimeData) -> SpeakerView:
    entity_id = er.async_get(hass).async_get_entity_id(
        "media_player", DOMAIN, rt.device.udn
    )
    state = hass.states.get(entity_id) if entity_id else None
    return SpeakerView(
        playfi_id=playfi_id(rt.device.udn),
        entity_id=entity_id,
        announce=rt.coordinator.live_playfi,
        source=state.attributes.get("source") if state else None,
        airplay_active=bool(getattr(rt.coordinator.data, "airplay_active", False)),
        standby=rt.standby.off,
    )


def _speakers(hass: HomeAssistant) -> list[PlayfairRuntimeData]:
    """Every speaker that is loaded, or setting up with its data in place."""
    return [
        entry.runtime_data
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS)
        and getattr(entry, "runtime_data", None) is not None
    ]


class PlayfairGroupsSensor(SensorEntity):
    """The number of live groups, with every group of the system as attributes."""

    _attr_has_entity_name = True
    _attr_translation_key = "groups"
    _attr_unique_id = f"{DOMAIN}_groups"
    _attr_should_poll = False
    _attr_device_info = DeviceInfo(
        identifiers={(DOMAIN, SYSTEM_DEVICE)},
        name="Playfair",
        entry_type=DeviceEntryType.SERVICE,
    )

    _added = False

    async def async_added_to_hass(self) -> None:
        self._update_overview()
        self._added = True
        self.async_on_remove(
            async_track_time_interval(self.hass, self._async_tick, SYSTEM_REFRESH)
        )

    async def async_will_remove_from_hass(self) -> None:
        self._added = False

    @property
    def added(self) -> bool:
        return self._added

    @callback
    def _async_tick(self, _now: datetime) -> None:
        self.async_refresh()

    def _update_overview(self) -> None:
        overview = build_overview(
            _speaker_view(self.hass, rt) for rt in _speakers(self.hass)
        )
        self._attr_native_value = len(overview["live_groups"])
        self._attr_extra_state_attributes = overview

    @callback
    def async_refresh(self) -> None:
        """Rebuild the overview; Home Assistant skips the write if unchanged."""
        self._update_overview()
        self.async_write_ha_state()
