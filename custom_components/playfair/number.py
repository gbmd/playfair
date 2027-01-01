"""Sync delay and group volume number entities for a Play-Fi speaker."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import (
    PlayfairConfigEntry,
    PlayfairCoordinator,
    PlayfairRuntimeData,
    loaded_speakers,
)
from .playfi import MAX_SYNC_DELAY, announced_volume, playfi_id
from .playfi_client import PlayFiError, async_set_sync_delay


# The group volume also depends on the other speakers, which this speaker's
# coordinator does not watch.
SCAN_INTERVAL = timedelta(seconds=10)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PlayfairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the numbers."""
    async_add_entities(
        [PlayfairSyncDelay(entry), PlayfairVolumeShare(entry), PlayfairGroupVolume(entry)]
    )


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


def _members(hass: HomeAssistant, leader: PlayfairRuntimeData) -> list[PlayfairRuntimeData]:
    """The speakers that follow ``leader`` in a live group right now."""
    leader_id = playfi_id(leader.device.udn)
    return [
        rt
        for rt in loaded_speakers(hass)
        if (state := rt.coordinator.live_playfi) is not None
        and state.linked is not None
        and state.linked == leader_id
    ]


def _leader(hass: HomeAssistant, rt: PlayfairRuntimeData) -> PlayfairRuntimeData | None:
    """The leader of the live group ``rt`` is in, itself included."""
    state = rt.coordinator.live_playfi
    if state is not None and state.linked:
        return next(
            (
                speaker
                for speaker in loaded_speakers(hass)
                if playfi_id(speaker.device.udn) == state.linked
            ),
            None,
        )
    return rt if _members(hass, rt) else None


def _group_level(hass: HomeAssistant, leader: PlayfairRuntimeData) -> int | None:
    """The group volume: what a speaker with a share of 100 % plays at."""
    for rt in (leader, *_members(hass, leader)):
        state = rt.coordinator.live_playfi
        level = announced_volume(state)[0] if state is not None else None
        if level is not None and rt.volume_share > 0:
            return min(100, round(level * 100 / rt.volume_share))
    return None


async def _async_apply(rt: PlayfairRuntimeData, level: float) -> None:
    """Set one speaker to its share of the group volume."""
    if rt.player is None:
        raise HomeAssistantError(f"{rt.device.name} is not available")
    await rt.player.async_set_volume_level(round(level * rt.volume_share / 100) / 100)


class _GroupNumber(CoordinatorEntity[PlayfairCoordinator], NumberEntity):
    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, entry: PlayfairConfigEntry, key: str) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self._rt = entry.runtime_data
        dev = self._rt.device
        self._attr_translation_key = key
        self._attr_unique_id = f"{dev.udn}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.udn)}, name=dev.name
        )


class PlayfairVolumeShare(_GroupNumber, RestoreNumber):
    """How loud this speaker plays in a live group, relative to the others.

    Only Home Assistant knows it. It takes effect when the group volume or
    this share is changed here, not when a speaker's own buttons are used.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: PlayfairConfigEntry) -> None:
        super().__init__(entry, "volume_share")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self._rt.volume_share = max(0, min(100, round(last.native_value)))

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> int:
        return self._rt.volume_share

    async def async_set_native_value(self, value: float) -> None:
        # Read the level with the old share, so only this speaker moves.
        leader = _leader(self.hass, self._rt)
        level = _group_level(self.hass, leader) if leader is not None else None
        self._rt.volume_share = round(value)
        self.async_write_ha_state()
        if level is not None:
            await _async_apply(self._rt, level)


class PlayfairGroupVolume(_GroupNumber):
    """One volume for the live group this speaker leads."""

    _attr_translation_key = "group_volume"

    def __init__(self, entry: PlayfairConfigEntry) -> None:
        super().__init__(entry, "group_volume")

    @property
    def should_poll(self) -> bool:
        return True

    async def async_update(self) -> None:
        """Only re-read the broadcasts; nothing is asked of the speaker."""

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    @property
    def native_value(self) -> int | None:
        if not _members(self.hass, self._rt):
            return None
        return _group_level(self.hass, self._rt)

    async def async_set_native_value(self, value: float) -> None:
        members = _members(self.hass, self._rt)
        if not members:
            raise HomeAssistantError(f"{self._rt.device.name} leads no group right now")
        results = await asyncio.gather(
            *(_async_apply(rt, value) for rt in (self._rt, *members)),
            return_exceptions=True,
        )
        if errors := [str(r) for r in results if isinstance(r, Exception)]:
            raise HomeAssistantError("; ".join(errors))
