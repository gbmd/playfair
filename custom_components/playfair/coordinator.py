"""Data coordinator combining UPnP polling with pushed Cast updates."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .cast import CastBridge, CastSnapshot
from .const import DOMAIN, SCAN_INTERVAL
from .playfi import (
    PAIRED_LINE_IN,
    SESSION_PRESET,
    PlayFiInfo,
    PlayFiState,
    Preset,
    SessionSnapshot,
    match_preset,
    playfi_id,
    session_start,
)
from .playfi_client import PlayFiError, async_get_info, async_get_presets
from .preset_sync import SIGNAL_PRESETS_CHANGED, preset_key, presets_to_copy
from .upnp import DeviceInfo, FirmwareInfo, PlayfairError, PlayfairSpeaker, UpnpStatus

if TYPE_CHECKING:
    from .media_player import PlayfairMediaPlayer
    from .standby import Standby

_LOGGER = logging.getLogger(__name__)

# Firmware rarely changes; don't hammer the Cast/AirPlay endpoints every poll.
FIRMWARE_INTERVAL = 900.0
# The speaker now and then broadcasts a status frame without its <metadata>
# block, mostly around source changes. Keep the last full state through such a
# frame unless they persist this long (it broadcasts every ~2.5 s).
PLAYFI_METADATA_GRACE = 8.0
# Play-Fi settings and presets change only when someone changes them; each read
# is a short TCP connection, so poll them slowly.
PLAYFI_INFO_INTERVAL = 60.0
PRESETS_INTERVAL = 300.0
# A failed preset read is retried sooner than the regular interval.
PRESETS_RETRY_INTERVAL = 30.0
# A session that starts this soon after Home Assistant asked for a preset was
# started by Home Assistant, not by a button on the speaker.
STARTED_BY_HA_WINDOW = 15.0
# A requested podcast is reported with its episode title, but the speaker may
# still announce the previous track: how long to wait for the right one. Other
# presets need no title, and are reported at once.
PRESET_TITLE_WAIT = 6.0
# After a rename, how long to wait between reads of the new name.
NAME_RETRY_DELAY = 1.0
# After an outage this long the speaker may have restarted, which can bring
# back earlier presets; those must not be shared as if just saved.
REBOOT_OUTAGE = 20.0
# How long a speaker may fail to answer before a repair issue is raised.
NOT_RESPONDING_AFTER = 300.0
# Broadcasts this recent mean the speaker is on the network, just hung.
ALIVE_WINDOW = 30.0
# Start value for monotonic timestamps of events that have not happened yet.
# Not 0.0: the monotonic clock counts from boot, so on a host that started
# moments ago 0.0 would look like "a few seconds ago".
NEVER = -math.inf
# How often a failing speaker is checked for a renderer on another port.
RELOCATE_INTERVAL = 60.0


@dataclass
class PlayfairState:
    """Merged view of the speaker."""

    upnp: UpnpStatus
    upnp_updated: float
    # False while the renderer is down and only Play-Fi/Cast data is live.
    upnp_reachable: bool = True
    cast: CastSnapshot = field(default_factory=CastSnapshot)
    firmware: FirmwareInfo = field(default_factory=FirmwareInfo)
    airplay_active: bool = False
    playfi: PlayFiState | None = None
    playfi_info: PlayFiInfo | None = None
    # None until read (or if the speaker never answered); empty if it has none.
    presets: list[Preset] | None = None
    # The speaker's current name (UPnP friendlyName), refreshed slowly.
    speaker_name: str | None = None


@dataclass
class PlayfairRuntimeData:
    """Objects stored on the config entry."""

    speaker: PlayfairSpeaker
    device: DeviceInfo
    coordinator: PlayfairCoordinator
    cast: CastBridge | None
    # Whether the speaker is off within its live group.
    standby: Standby
    playfi_listener: object | None = None
    # The follow-up of the last preset play (retry, group and play mode
    # restore), and a counter that moves whenever it is called off.
    preset_task: asyncio.Task[None] | None = None
    preset_generation: int = 0
    # The speaker's media player entity, while it is in Home Assistant.
    player: PlayfairMediaPlayer | None = None
    # How loud this speaker plays in a live group, in % of the group volume.
    volume_share: int = 100

    def cancel_preset_followup(self) -> int:
        """Call off a pending preset follow-up; return the new generation."""
        self.preset_generation += 1
        if self.preset_task is not None:
            self.preset_task.cancel()
            self.preset_task = None
        return self.preset_generation


type PlayfairConfigEntry = ConfigEntry[PlayfairRuntimeData]


def loaded_speakers(hass: HomeAssistant) -> list[PlayfairRuntimeData]:
    """Every speaker that is set up and running."""
    return [
        entry.runtime_data
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if getattr(entry, "runtime_data", None) is not None
    ]


class PlayfairCoordinator(DataUpdateCoordinator[PlayfairState]):
    """Polls the UPnP renderer and folds in Cast pushes."""

    config_entry: PlayfairConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: PlayfairConfigEntry, speaker: PlayfairSpeaker
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
            always_update=False,
        )
        self.speaker = speaker
        self._cast = CastSnapshot()
        self._firmware = FirmwareInfo()
        self._firmware_updated = 0.0
        self._speaker_name: str | None = None
        self._playfi: PlayFiState | None = None
        self._playfi_metadata_seen = NEVER
        self.playfi_track_changed = NEVER
        self._playfi_info: PlayFiInfo | None = None
        self._playfi_info_updated = 0.0
        self._presets: list[Preset] | None = None
        # The last non-empty store, which changes are detected against.
        self._preset_baseline: list[Preset] | None = None
        # Slot -> key of presets this integration just wrote to the speaker.
        self.expected_presets: dict[int, tuple[str, ...]] = {}
        self._presets_updated = 0.0
        # Why the last preset read failed, for diagnostics.
        self.presets_error: str | None = None
        # Session-start detection, from full announces only.
        self._session: SessionSnapshot | None = None
        # The last announce that was playing, for session-start detection.
        self._last_playing: SessionSnapshot | None = None
        self._session_listeners: list[Callable[[str, dict], None]] = []
        self.preset_requested = NEVER
        # The preset asked for then, until its start has been reported.
        self.requested_preset: Preset | None = None
        # A requested preset that started, waiting for its own track.
        self._pending_start: tuple[Preset, PlayFiState] | None = None
        self._cancel_pending: Callable[[], None] | None = None
        # Speaker health: when polling started failing, and the last announce.
        self._failing_since: float | None = None
        self.playfi_seen = NEVER
        self._relocate_checked = NEVER

    async def _async_refresh_playfi_info(self) -> None:
        now = time.monotonic()
        if self._playfi_info_updated and now - self._playfi_info_updated < PLAYFI_INFO_INTERVAL:
            return
        self._playfi_info_updated = now
        try:
            self._playfi_info = await async_get_info(self.speaker.host)
        except PlayFiError:  # optional; keep the last value
            _LOGGER.debug("Play-Fi settings read failed", exc_info=True)

    async def _async_refresh_presets(self, *, force: bool = False) -> None:
        now = time.monotonic()
        interval = PRESETS_RETRY_INTERVAL if self.presets_error else PRESETS_INTERVAL
        if not force and self._presets_updated and now - self._presets_updated < interval:
            return
        self._presets_updated = now
        try:
            presets = await async_get_presets(self.speaker.host)
        except PlayFiError as err:
            self.presets_error = str(err)
            _LOGGER.debug("Play-Fi preset read failed: %s", err)
        else:
            self.presets_error = None
            self._presets = presets
            # An empty or "denied" reply is no baseline: after it, every
            # stored preset would look new.
            if not presets:
                return
            previous, self._preset_baseline = self._preset_baseline, presets
            if previous is not None and not self._long_outage:
                self._announce_changed_presets(previous, presets)

    @property
    def _long_outage(self) -> bool:
        return (
            self._failing_since is not None
            and time.monotonic() - self._failing_since >= REBOOT_OUTAGE
        )

    def _announce_changed_presets(
        self, previous: list[Preset], presets: list[Preset]
    ) -> None:
        """Tell speakers that share favourites about ones changed on this one."""
        changed = []
        for preset in presets_to_copy(presets, previous):
            if self.expected_presets.pop(preset.slot, None) != preset_key(preset):
                changed.append(preset)
        if changed:
            async_dispatcher_send(
                self.hass,
                SIGNAL_PRESETS_CHANGED,
                self.config_entry.unique_id,
                changed,
            )

    async def async_refresh_name(self, expected: str | None = None) -> None:
        """Read the speaker's name now; after a rename, give it a moment."""
        for _ in range(5):
            name = await self.speaker.async_get_name()
            if name and (expected is None or name == expected):
                break
            await asyncio.sleep(NAME_RETRY_DELAY)
        self._speaker_name = name or expected or self._speaker_name
        if self.data is not None:
            self.async_set_updated_data(
                replace(self.data, speaker_name=self._speaker_name)
            )

    async def async_reload_presets(self) -> list[Preset] | None:
        """Read the preset store now and publish it."""
        await self._async_refresh_presets(force=True)
        if self.data is not None:
            self.async_set_updated_data(replace(self.data, presets=self._presets))
        return self._presets

    async def _async_update_data(self) -> PlayfairState:
        status, airplay_active, _, _ = await asyncio.gather(
            self._async_get_upnp_status(),
            self.speaker.async_get_airplay_active(),
            self._async_refresh_playfi_info(),
            self._async_refresh_presets(),
        )
        now = time.time()
        upnp_ok = status is not None
        if upnp_ok:
            self._async_track_recovery()
            upnp_updated = now
        else:
            # The renderer is down but the speaker still broadcasts: keep the
            # device available so Play-Fi sessions (AirPlay, Spotify Connect)
            # still show. Seen on hardware during an AirPlay session.
            status = UpnpStatus()
            upnp_updated = self.data.upnp_updated if self.data else now
        if upnp_ok and now - self._firmware_updated >= FIRMWARE_INTERVAL:
            try:
                self._firmware = await self.speaker.async_get_firmware()
            except PlayfairError:  # firmware is optional, keep the last value
                _LOGGER.debug("Firmware refresh failed", exc_info=True)
            self._speaker_name = await self.speaker.async_get_name() or self._speaker_name
            self._firmware_updated = now
        return PlayfairState(
            upnp=status,
            upnp_updated=upnp_updated,
            upnp_reachable=upnp_ok,
            cast=self._cast,
            firmware=self._firmware,
            airplay_active=airplay_active,
            playfi=self._playfi,
            playfi_info=self._playfi_info,
            presets=self._presets,
            speaker_name=self._speaker_name,
        )

    async def _async_get_upnp_status(self) -> UpnpStatus | None:
        """Poll the renderer; None if it is down but the speaker is alive.

        Raises UpdateFailed when the speaker is gone altogether.
        """
        try:
            return await self.speaker.async_get_status()
        except PlayfairError as first_err:
            err = first_err
            if await self._async_relocate():
                try:
                    return await self.speaker.async_get_status()
                except PlayfairError as retry_err:
                    err = retry_err
            self._async_track_failure()
            if time.monotonic() - self.playfi_seen < ALIVE_WINDOW:
                _LOGGER.debug("UPnP down, speaker still broadcasting: %s", err)
                return None
            raise UpdateFailed(str(err)) from err

    @callback
    def async_cast_update(self, snapshot: CastSnapshot) -> None:
        """Handle a Cast status push from the pychromecast thread."""
        self._cast = snapshot
        if self.data is not None:
            self.async_set_updated_data(replace(self.data, cast=snapshot))
        # Volume and transport may have changed as well; refresh soon.
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), f"{DOMAIN}_cast_refresh"
        )

    @property
    def _issue_id(self) -> str:
        return f"not_responding_{self.config_entry.unique_id}"

    async def _async_relocate(self) -> bool:
        """After a failed poll, check whether the renderer moved to another port.

        Seen on hardware: after a restart the speaker served UPnP on another
        port, so every poll on the old one was refused. Checked at most once
        a minute. The port is switched in place; it is saved at the next
        setup or SSDP announcement, as saving here would reload the entry.
        """
        now = time.monotonic()
        if now - self._relocate_checked < RELOCATE_INTERVAL:
            return False
        self._relocate_checked = now
        old = self.speaker.port
        udn = self.config_entry.unique_id
        if not udn or await self.speaker.async_find_port(udn) in (None, old):
            return False
        _LOGGER.info(
            "%s: UPnP renderer moved from port %s to %s",
            self.config_entry.title,
            old,
            self.speaker.port,
        )
        return True

    @callback
    def _async_track_failure(self) -> None:
        """Raise a repair issue once the speaker has been silent for a while.

        Seen on hardware: a speaker whose UPnP renderer stopped answering
        while it stayed on Wi-Fi and kept broadcasting, until power-cycled.
        """
        now = time.monotonic()
        if self._failing_since is None:
            self._failing_since = now
            return
        if now - self._failing_since < NOT_RESPONDING_AFTER:
            return
        hung = now - self.playfi_seen < ALIVE_WINDOW
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="speaker_hung" if hung else "speaker_unreachable",
            translation_placeholders={
                "name": self.config_entry.title,
                "host": self.speaker.host,
            },
        )

    @callback
    def _async_track_recovery(self) -> None:
        if self._failing_since is not None:
            if self._long_outage:
                # Take what the speaker holds now as the new baseline.
                self._preset_baseline = None
                self._presets_updated = 0.0
            self._failing_since = None
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)

    @callback
    def async_add_session_listener(
        self, listener: Callable[[str, dict], None]
    ) -> Callable[[], None]:
        """Call ``listener(kind, data)`` when a session starts on the speaker."""
        self._session_listeners.append(listener)
        return lambda: self._session_listeners.remove(listener)

    @callback
    def async_expect_preset(self, preset: Preset) -> None:
        """Note that Home Assistant is asking the speaker to play ``preset``."""
        self.async_drop_pending_start()
        self.preset_requested = time.monotonic()
        self.requested_preset = preset

    @callback
    def async_drop_pending_start(self) -> None:
        if self._cancel_pending is not None:
            self._cancel_pending()
        self._cancel_pending = self._pending_start = None

    @callback
    def _report_pending_start(self, _now: object = None) -> None:
        if (pending := self._pending_start) is None:
            return
        self.async_drop_pending_start()
        preset, state = pending
        self._report_session(SESSION_PRESET, preset, state, by_ha=True)

    @callback
    def _check_session_start(self, state: PlayFiState) -> None:
        snap = SessionSnapshot.of(state)
        prev, self._session = self._session, snap
        # Compare with what last played, not just the previous announce: a
        # favourite button can show its track paused for a moment before it
        # plays (seen on hardware), which next to the paused announce alone
        # would look like a resume rather than a preset starting.
        base = prev
        if prev is not None and self._last_playing is not None:
            base = replace(self._last_playing, playing=prev.playing)
        if snap.playing:
            self._last_playing = snap
        if self._pending_start is not None:
            preset = self._pending_start[0]
            if snap.source in (preset.service, None):
                if snap.playing:
                    self._pending_start = (preset, state)
                    if match_preset(snap, [preset]) is not None:
                        self._report_pending_start()
                return
            self.async_drop_pending_start()  # something else took over
        recent = time.monotonic() - self.preset_requested < STARTED_BY_HA_WINDOW
        found = session_start(
            base,
            snap,
            self._presets or [],
            self.requested_preset if recent else None,
        )
        if found is None:
            return
        kind, preset = found
        if preset is not None and preset is self.requested_preset:
            self.requested_preset = None
            podcast = "show" in (preset.playlist_token or "").split(":")
            if podcast and match_preset(snap, [preset]) is None:
                self._pending_start = (preset, state)
                self._cancel_pending = async_call_later(
                    self.hass, PRESET_TITLE_WAIT, self._report_pending_start
                )
                return
        elif kind == SESSION_PRESET:
            self.requested_preset = None
        self._report_session(kind, preset, state, by_ha=recent and preset is not None)

    @callback
    def _report_session(
        self, kind: str, preset: Preset | None, state: PlayFiState, *, by_ha: bool
    ) -> None:
        data = {
            "source": state.source,
            "title": state.track,
            "artist": state.artist,
            "started_by": "home_assistant" if by_ha else "speaker",
        }
        if preset is not None:
            data["slot"] = preset.slot
            data["preset"] = preset.name
            # What the preset plays (e.g. spotify:album:…), so it can be
            # played elsewhere, e.g. on a whole group, without a handover.
            data["media_content_id"] = preset.playlist_token
        for listener in list(self._session_listeners):
            try:
                listener(kind, data)
            except Exception:
                _LOGGER.exception("Session listener failed")

    @callback
    def async_playfi_update(self, state: PlayFiState) -> None:
        """Handle a decoded Play-Fi announce broadcast from the listener."""
        now = time.monotonic()
        self.playfi_seen = now
        state = self._with_share_leader(state)
        if state.metadata_reported:
            self._playfi_metadata_seen = now
            self._check_session_start(state)
        elif self._session is None and not state.playing:
            # A speaker idle since startup sends only status frames. That is
            # a baseline too, or its first session would go unreported.
            self._session = SessionSnapshot(None, False, None, None, None)
        if not state.metadata_reported and state.paired != PAIRED_LINE_IN and (
            self._playfi is not None
            and self._playfi.metadata_reported
            and now - self._playfi_metadata_seen < PLAYFI_METADATA_GRACE
        ):
            return
        if self._playfi is None or state.track != self._playfi.track:
            self.playfi_track_changed = now
        self._playfi = state
        # The speaker repeats itself every few seconds; only a change needs a
        # state write, so a flood of identical frames can't grow the recorder.
        if self.data is not None and state != self.data.playfi:
            # Not async_set_updated_data: it restarts the poll timer, so announces
            # arriving faster than SCAN_INTERVAL would stop polling altogether. It
            # would also mark the speaker reachable on a frame anyone can forge.
            self.data = replace(self.data, playfi=state)
            self.async_update_listeners()

    def _with_share_leader(self, state: PlayFiState) -> PlayFiState:
        """Name the speaker whose line-in this one plays as its leader.

        In a share started with queries 39 and 34, a follower leaves
        ``<linked>`` empty and announces the source's IP in ``<paired>``. A
        phone's IP there matches no speaker.
        """
        if state.linked or not state.paired:
            return state
        for rt in loaded_speakers(self.hass):
            if rt.coordinator is not self and rt.speaker.host == state.paired:
                return replace(state, linked=playfi_id(rt.device.udn))
        return state

    @property
    def live_playfi(self) -> PlayFiState | None:
        """The last Play-Fi announce, or None once the speaker has gone quiet."""
        if self.data is None or time.monotonic() - self.playfi_seen >= ALIVE_WINDOW:
            return None
        return self.data.playfi
