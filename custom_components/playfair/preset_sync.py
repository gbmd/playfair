"""Copying presets between speakers: the sync action and shared favourites."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import playfi
from .devices import has_preset_buttons
from .const import CONF_SHARE_PRESETS, DOMAIN
from .playfi import Preset
from .playfi_client import PlayFiError, async_save_preset

if TYPE_CHECKING:
    from .coordinator import PlayfairConfigEntry, PlayfairRuntimeData

_LOGGER = logging.getLogger(__name__)

# The fields that make two presets the same for a follower. Links are left
# out: copies never carry them.
_COMPARED = (
    "playlisttoken",
    "service",
    "trackname",
    "artist",
    "album",
    "stationid",
    "primaryvolume",
    "shufflemode",
    "repeatmode",
)


# Sent as (udn, presets) when a speaker's presets changed since its last read.
SIGNAL_PRESETS_CHANGED = f"{DOMAIN}_presets_changed"


def preset_key(preset: Preset) -> tuple[str, ...]:
    fields = dict(preset.fields)
    return tuple(fields.get(tag, "") for tag in _COMPARED)


def presets_to_copy(source: list[Preset], target: list[Preset] | None) -> list[Preset]:
    """The source presets whose slot on the target is missing or different."""
    have = {p.slot: preset_key(p) for p in target or []}
    return [p for p in source if have.get(p.slot) != preset_key(p)]


async def async_copy_presets(
    presets: list[Preset], target: PlayfairRuntimeData, *, only_changed: bool
) -> list[str]:
    """Write presets to a target speaker, slot for slot, without links.

    Returns one message per slot the speaker refused (it refuses all writes
    until one preset has been saved from its button). Reads the target's
    presets again afterwards.
    """
    current = target.coordinator.data.presets if target.coordinator.data else None
    todo = presets_to_copy(presets, current) if only_changed else list(presets)
    refused: list[int] = []
    error: PlayFiError | None = None
    for preset in todo:
        fields = playfi.preset_fields(preset, linkeddeviceids="", devicevolumes="")
        try:
            await async_save_preset(target.speaker.host, fields)
        except PlayFiError as err:
            refused.append(preset.slot)
            error = err
    failures = []
    if refused:
        which = "every slot" if len(refused) == len(todo) else (
            "slot" + ("s " if len(refused) > 1 else " ")
            + ", ".join(str(s) for s in refused)
        )
        failures.append(f"{target.device.name} refused {which} ({error})")
    if todo:
        # Reading the writes back is no change made on the speaker itself.
        for preset in todo:
            target.coordinator.expected_presets[preset.slot] = preset_key(preset)
        await target.coordinator.async_reload_presets()
    return failures


def shares_presets(entry: PlayfairConfigEntry) -> bool:
    """Whether the speaker takes part in shared favourites.

    A speaker without preset buttons cannot hold presets, so it never does.
    """
    if not entry.options.get(CONF_SHARE_PRESETS):
        return False
    rt = getattr(entry, "runtime_data", None)
    return rt is None or has_preset_buttons(rt.device.vendor, rt.device.model)


@callback
def async_share_presets(
    hass: HomeAssistant, entry: PlayfairConfigEntry
) -> Callable[[], None] | None:
    """Copy favourites set on any sharing speaker to this one.

    A favourite saved or changed on one speaker is written, without links, to
    every other speaker that shares. Writes read back as unchanged, so the
    copies do not bounce around. Nothing happens at startup: the first read
    of a speaker only becomes the baseline to compare against.
    """
    if not shares_presets(entry):
        return None
    lock = asyncio.Lock()

    async def _copy(presets: list[Preset]) -> None:
        async with lock:
            failures = await async_copy_presets(
                presets, entry.runtime_data, only_changed=True
            )
        for failure in failures:
            _LOGGER.warning("Sharing favourites: %s", failure)

    @callback
    def _on_changed(udn: str, presets: list[Preset]) -> None:
        if udn == entry.unique_id or not presets:
            return
        source = next(
            (e for e in hass.config_entries.async_loaded_entries(DOMAIN) if e.unique_id == udn),
            None,
        )
        if source is None or not shares_presets(source):
            return
        entry.async_create_background_task(hass, _copy(presets), f"{DOMAIN}_share_presets")

    return async_dispatcher_connect(hass, SIGNAL_PRESETS_CHANGED, _on_changed)
