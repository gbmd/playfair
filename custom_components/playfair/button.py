"""Power-cycle button for a Play-Fi speaker on a smart plug."""

from __future__ import annotations

import asyncio
import logging

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import ATTR_ENTITY_ID, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_POWER_SWITCH, DOMAIN
from .coordinator import PlayfairConfigEntry

_LOGGER = logging.getLogger(__name__)

# How long the plug stays off. The speaker needs its power fully gone to come
# back from a hang.
POWER_OFF_SECONDS = 10.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PlayfairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the power-cycle button, if a power switch is configured."""
    if entry.options.get(CONF_POWER_SWITCH):
        async_add_entities([PlayfairPowerCycle(entry)])


class PlayfairPowerCycle(ButtonEntity):
    """Switches the speaker's smart plug off and on again.

    The speakers have no safe way to restart over the network (the update
    and sleep queries that reboot them can also leave them off), and a hung
    speaker only recovers from a power cycle.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "power_cycle"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: PlayfairConfigEntry) -> None:
        self._entry = entry
        self._switch: str = entry.options[CONF_POWER_SWITCH]
        dev = entry.runtime_data.device
        self._attr_unique_id = f"{dev.udn}_power_cycle"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.udn)}, name=dev.name
        )
        self._running = False

    async def async_press(self) -> None:
        if self.hass.states.get(self._switch) is None:
            raise HomeAssistantError(f"Power switch {self._switch} not found")
        if self._running:
            return
        self._running = True
        self._entry.async_create_background_task(
            self.hass, self._cycle(), f"{DOMAIN}_power_cycle"
        )

    async def _cycle(self) -> None:
        try:
            await self.hass.services.async_call(
                "switch", "turn_off", {ATTR_ENTITY_ID: self._switch}, blocking=True
            )
            await asyncio.sleep(POWER_OFF_SECONDS)
            await self.hass.services.async_call(
                "switch", "turn_on", {ATTR_ENTITY_ID: self._switch}, blocking=True
            )
        except HomeAssistantError:
            _LOGGER.warning("Power-cycling %s failed", self._switch, exc_info=True)
        finally:
            self._running = False
