"""Playfair (DTS Play-Fi) speakers."""

from __future__ import annotations

import logging
import time
from dataclasses import replace

from homeassistant.const import CONF_HOST, CONF_PORT, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .cards import async_register_cards
from .cast import CastBridge
from .const import CONF_CAST_UUID, CONF_IDENTITY, DOMAIN
from .coordinator import (
    NOT_RESPONDING_AFTER,
    PlayfairConfigEntry,
    PlayfairCoordinator,
    PlayfairRuntimeData,
)
from .playfi_client import PlayFiListener, async_create_listener
from .preset_sync import async_share_presets
from .standby import Standby
from .devices import Support, identify
from .upnp import UPNP_PORT, DeviceInfo, PlayfairError, PlayfairSpeaker

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.TEXT,
]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
# Entry id -> when setup first failed, kept across Home Assistant's retries.
SETUP_FAILING = f"{DOMAIN}_setup_failing"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the Lovelace cards, which every speaker shares."""
    await async_register_cards(hass)
    return True


async def _async_connect(
    hass: HomeAssistant, entry: PlayfairConfigEntry, speaker: PlayfairSpeaker
) -> DeviceInfo:
    """Identify the speaker, following its renderer to another port."""
    try:
        device = await speaker.async_get_device_info()
    except PlayfairError as err:
        # The renderer may have moved to another port on the same host.
        if not entry.unique_id or await speaker.async_find_port(entry.unique_id) is None:
            raise ConfigEntryNotReady(str(err)) from err
        try:
            device = await speaker.async_get_device_info()
        except PlayfairError as err2:
            raise ConfigEntryNotReady(str(err2)) from err2
        _LOGGER.info(
            "%s: UPnP renderer moved to port %s", entry.title, speaker.port
        )
        # Saved before the update listener is registered, so no reload.
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PORT: speaker.port}
        )
    if entry.unique_id and device.udn != entry.unique_id:
        raise ConfigEntryNotReady(
            f"{speaker.host} answered as {device.udn}, expected {entry.unique_id}"
        )
    return _with_stored_identity(hass, entry, device)


IDENTITY_FIELDS = ("vendor", "model", "manufacturer", "mac", "firmware")


def _with_stored_identity(
    hass: HomeAssistant, entry: PlayfairConfigEntry, device: DeviceInfo
) -> DeviceInfo:
    """Fill in what the speaker did not report this time, and remember it.

    Brand and model come from the AirPlay and Cast endpoints, which a speaker
    that has just started, or whose services are restarting, may not answer
    yet. Without them it would count as an unknown device until the next
    restart, so the last values read are kept in the entry and used instead.
    """
    stored = entry.data.get(CONF_IDENTITY) or {}
    merged = {
        field: getattr(device, field) or stored.get(field) for field in IDENTITY_FIELDS
    }
    known = {field: value for field, value in merged.items() if value}
    if known != stored:
        # Saved before the update listener is registered, so no reload.
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_IDENTITY: known}
        )
    missing = [f for f in IDENTITY_FIELDS if not getattr(device, f) and merged[f]]
    if missing:
        _LOGGER.debug(
            "%s: using the stored %s; the speaker did not report it",
            entry.title, ", ".join(missing),
        )
    return replace(device, **merged)


@callback
def _async_track_setup_failure(hass: HomeAssistant, entry: PlayfairConfigEntry) -> None:
    """Raise the not-responding notice for a speaker that never set up."""
    now = time.monotonic()
    since = hass.data.setdefault(SETUP_FAILING, {}).setdefault(entry.entry_id, now)
    if now - since < NOT_RESPONDING_AFTER:
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"not_responding_{entry.unique_id}",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="speaker_unreachable",
        translation_placeholders={"name": entry.title, "host": entry.data[CONF_HOST]},
    )


@callback
def _async_clear_setup_failure(hass: HomeAssistant, entry: PlayfairConfigEntry) -> None:
    hass.data.get(SETUP_FAILING, {}).pop(entry.entry_id, None)
    ir.async_delete_issue(hass, DOMAIN, f"not_responding_{entry.unique_id}")


async def async_remove_entry(hass: HomeAssistant, entry: PlayfairConfigEntry) -> None:
    """Drop the notices of a speaker that is removed."""
    _async_clear_setup_failure(hass, entry)
    ir.async_delete_issue(hass, DOMAIN, f"firmware_behind_{entry.unique_id}")
    ir.async_delete_issue(hass, DOMAIN, f"unknown_device_{entry.unique_id}")


async def async_setup_entry(hass: HomeAssistant, entry: PlayfairConfigEntry) -> bool:
    """Set up a speaker from a config entry."""
    speaker = PlayfairSpeaker(
        entry.data[CONF_HOST],
        async_get_clientsession(hass),
        entry.data.get(CONF_PORT, UPNP_PORT),
    )
    try:
        device = await _async_connect(hass, entry, speaker)
        coordinator = PlayfairCoordinator(hass, entry, speaker)
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        _async_track_setup_failure(hass, entry)
        raise
    _async_clear_setup_failure(hass, entry)

    cast: CastBridge | None = None
    # The live value comes from an unauthenticated endpoint, so it must not
    # override what was stored when the speaker was set up.
    cast_uuid = entry.data.get(CONF_CAST_UUID) or device.cast_uuid
    if cast_uuid:
        cast = CastBridge(hass, speaker.host, cast_uuid, coordinator.async_cast_update)
        try:
            await cast.async_start()
        except Exception:
            _LOGGER.warning(
                "Could not connect to Cast on %s", speaker.host, exc_info=True
            )
            cast = None

    if cast is not None:
        bridge = cast

        async def _async_stop_cast(_event: Event) -> None:
            await bridge.async_stop()

        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_cast)
        )

    # Passive Play-Fi now-playing: the speaker broadcasts its state on the LAN,
    # so this only listens and never interrupts playback. Optional.
    listener: PlayFiListener | None = None
    try:
        listener = await async_create_listener(
            speaker.host, coordinator.async_playfi_update
        )
    except Exception:
        _LOGGER.warning(
            "Could not start Play-Fi listener for %s", speaker.host, exc_info=True
        )
    if listener is not None:
        entry.async_on_unload(listener.close)

    standby = Standby(hass, entry)
    entry.runtime_data = PlayfairRuntimeData(
        speaker, device, coordinator, cast, standby, listener
    )
    entry.async_on_unload(standby.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    entry.async_on_unload(coordinator.async_drop_pending_start)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_check_firmware(hass)
    _async_check_support(hass, device)
    if (stop_sharing := async_share_presets(hass, entry)) is not None:
        entry.async_on_unload(stop_sharing)
    return True


ISSUES_URL = "https://github.com/gbmd/playfair/issues"

_STATUS_TEXT = {
    None: "It is not on the supported devices list.",
    Support.IN_PROGRESS: "Support for it is still being brought up.",
}


@callback
def _async_check_support(hass: HomeAssistant, device: DeviceInfo) -> None:
    """Flag a device that is unknown or still being brought up in Repairs."""
    issue_id = f"unknown_device_{device.udn}"
    model = identify(device.vendor, device.model)
    status = model.support if model else None
    if status in _STATUS_TEXT:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            learn_more_url=ISSUES_URL,
            severity=ir.IssueSeverity.WARNING,
            translation_key="unknown_device",
            translation_placeholders={
                "name": device.name,
                "vendor": device.vendor or "unknown",
                "model": device.model or "unknown",
                "status": _STATUS_TEXT[status],
            },
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


def _firmware_number(version: str | None) -> int | None:
    return int(version) if version and version.isdigit() else None


def _async_check_firmware(hass: HomeAssistant) -> None:
    """Raise a repair issue for each speaker on older Play-Fi firmware.

    Builds differ between models, so a speaker is only compared with others
    of the same model: the newest firmware among those is the reference. The
    update itself is done from the Play-Fi app.

    Deleting an issue also forgets that the user ignored it, so one is only
    deleted once every enabled speaker has been read. While some are still
    starting (or offline), a speaker may only look up to date.
    """
    entries = hass.config_entries.async_entries(
        DOMAIN, include_ignore=False, include_disabled=False
    )
    speakers = [
        entry.runtime_data
        for entry in entries
        if getattr(entry, "runtime_data", None) is not None
    ]
    complete = len(speakers) == len(entries)
    newest: dict[str, int] = {}
    for rt in speakers:
        version = _firmware_number(rt.device.firmware)
        if rt.device.model and version is not None:
            newest[rt.device.model] = max(version, newest.get(rt.device.model, 0))
    for rt in speakers:
        issue_id = f"firmware_behind_{rt.device.udn}"
        version = _firmware_number(rt.device.firmware)
        reference = newest.get(rt.device.model)
        if version is not None and reference is not None and version < reference:
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="firmware_behind",
                translation_placeholders={
                    "name": rt.device.name,
                    "model": rt.device.model,
                    "version": str(version),
                    "newest": str(reference),
                },
            )
        elif complete:
            ir.async_delete_issue(hass, DOMAIN, issue_id)


async def _async_options_updated(hass: HomeAssistant, entry: PlayfairConfigEntry) -> None:
    """Reload so option changes (such as the Spotify entity) take effect."""
    hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: PlayfairConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and entry.runtime_data.cast is not None:
        await entry.runtime_data.cast.async_stop()
    if unloaded:
        # A reload or restart must keep the issue, and with it "Ignore".
        if entry.disabled_by:
            udn = entry.runtime_data.device.udn
            ir.async_delete_issue(hass, DOMAIN, f"firmware_behind_{udn}")
        ir.async_delete_issue(hass, DOMAIN, f"not_responding_{entry.unique_id}")
    return unloaded
