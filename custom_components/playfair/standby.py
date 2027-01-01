"""Speakers that are off while they stay linked to a live group.

Play-Fi cannot hand over a live group: its leader holds the music session, and
unlinking the leader ends the music for everyone. A speaker at volume 0 is
silent, though, while the others play on without a gap. So in a live group,
volume 0 means *off* (``Standby.off``): the speaker shows as idle and is not
listed in the group, whether it leads or follows. Turned up, it is back at once.

This module keeps track of that per speaker, and of what has to follow from it:

- the volume from before comes back when the speaker is switched on again, or
  once it is out of the group;
- a speaker that joins plays as loud as the others, not at the leader's 0;
- the music pauses when nobody in the group is heard, and goes on when someone
  is turned up again soon after.

A line-in share (queries 39 and 34) is left alone: its source cannot pause.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any, Literal

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN
from .coordinator import loaded_speakers
from .live_group import group_of, level_of, level_to_join
from .playfi import PAIRED_LINE_IN, PlayFiState, playfi_id, ungroupable_source

if TYPE_CHECKING:
    from .coordinator import PlayfairConfigEntry, PlayfairRuntimeData

_LOGGER = logging.getLogger(__name__)

# After a command, broadcasts may still carry the old volume for this long.
COMMAND_GRACE = 6.0
# An unlink takes effect within about 10 seconds.
LEAVE_TIMEOUT = 20.0
# A volume held this long is one the user chose, and not one passed on the way
# down to 0 with the speaker's own buttons.
STEADY = 8.0
# Everyone at 0 for this long pauses the music. Not at once: a speaker can
# report 0 for a moment when a stream starts.
SILENT_DELAY = 5.0
# A leader may only look alone while another speaker's entry reloads.
ALONE_DELAY = 15.0
# Once it is certain that the speaker is out of the group.
OUT_DELAY = 2.0
# How long after such a pause turning a speaker up starts the music again.
RESUME_WINDOW = 600.0
# A member joins 10 to 40 seconds after the link command. Linking sets it to the
# leader's volume for a moment (seen on hardware: a Loewe recovered after about
# 3.4 seconds, a Philips stayed at 0).
JOIN_TIMEOUT = 45.0
JOIN_POLL = 0.5
JOIN_SETTLE = 1.0
JOIN_CHECK = 4.0
# For a speaker whose volume from before is not known.
DEFAULT_LEVEL = 10


class Standby:
    """Whether one speaker is off within its live group, and what follows."""

    def __init__(self, hass: HomeAssistant, entry: PlayfairConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self.off = False
        # Set to 0 by the group volume, which then also brings it back.
        self.by_group_volume = False
        # The volume now, since when, and the last one held for a while.
        self._level: int | None = None
        self._level_since = -math.inf
        self._steady: int | None = None
        # The volume from before is still to be set.
        self._restore = False
        self._ignore_until = -math.inf
        self._leaving_until = -math.inf
        self._join_task: asyncio.Task[None] | None = None
        # The leader this speaker is being linked to, until it follows.
        self.joining: PlayfairRuntimeData | None = None
        # The volume set from Home Assistant on the way in.
        self._join_level: int | None = None
        # The group and ``off`` at the last update, to tell others of a change.
        self._seen: tuple[list[PlayfairRuntimeData], bool] = ([], False)
        # Its last part in a group, if seen since Home Assistant started.
        self._was: Literal["leader", "member"] | None = None
        # Certain to be out of the group, so nothing to wait for.
        self._out = False
        # When this leader was paused because nobody was heard.
        self._paused_at: float | None = None
        self._pause_failed = False
        self._timer: Callable[[], None] | None = None
        self._recheck: Callable[[], None] | None = None

    # ---- what others read ----------------------------------------------------

    @property
    def _rt(self) -> PlayfairRuntimeData:
        return self._entry.runtime_data

    @property
    def leaving(self) -> bool:
        """An unlink was sent, and the speaker still announces the link."""
        return time.monotonic() < self._leaving_until

    @property
    def audible(self) -> bool:
        return not self.off and not self.leaving

    @property
    def old_level(self) -> int | None:
        """The volume to come back to."""
        if self._level and time.monotonic() - self._level_since >= STEADY:
            return self._level
        return self._steady or self._level

    def as_dict(self) -> dict[str, Any]:
        """What has to survive a restart of Home Assistant."""
        return {"level": self.old_level, "restore": self._restore}

    def async_load(self, stored: dict[str, Any]) -> None:
        level = stored.get("level")
        if isinstance(level, int) and 0 < level <= 100:
            self._steady = level
            self._restore = stored.get("restore") is True

    def _group(self) -> list[PlayfairRuntimeData]:
        """The live group, leader first; empty for a line-in share.

        For its leader, speakers on their way in count already. Otherwise the
        music would pause when it moves from one room to another.
        """
        group = group_of(self._hass, self._rt)
        if group:
            state = group[0].coordinator.live_playfi
            if state is not None and state.paired == PAIRED_LINE_IN:
                return []
        if not group or group[0] is self._rt:
            coming = [
                rt
                for rt in loaded_speakers(self._hass)
                if rt.standby.joining is self._rt and not any(rt is m for m in group)
            ]
            if coming:
                return [*(group or [self._rt]), *coming]
        return group

    @property
    def grouped(self) -> bool:
        return bool(self._group())

    # ---- following the broadcasts --------------------------------------------

    @callback
    def async_update(self) -> None:
        """Take in this speaker's latest broadcast, or a command just sent."""
        rt = self._rt
        if (state := rt.coordinator.live_playfi) is None:
            return
        now = time.monotonic()
        group = self._group()
        if not state.linked:
            self._leaving_until = -math.inf
        level = level_of(rt)
        if level is not None and self._join_task is None:
            trusted = now >= self._ignore_until
            if level > 0 and (trusted or not self.off):
                self.off = self.by_group_volume = self._restore = False
                self._note_level(level, now)
            elif level == 0 and group and trusted:
                self._switch_off()
        if group:
            self._out = False
            self._was = "leader" if group[0] is rt else "member"
        else:
            self.off = False
            self._out = self._out or (self._was == "member" and not state.linked)
        self._tell_others(group)
        self.async_check()

    def _note_level(self, level: int, now: float) -> None:
        if level == self._level:
            return
        if self._level and now - self._level_since >= STEADY:
            self._steady = self._level
        self._level, self._level_since = level, now

    def _switch_off(self) -> None:
        if not self.off:
            self._steady, self._level = self.old_level, None
        self.off = self._restore = True

    @callback
    def _tell_others(self, group: list[PlayfairRuntimeData]) -> None:
        """Refresh the rest of the group when this speaker came, left or was
        switched: what they show depends on it."""
        before, was_off = self._seen
        if was_off == self.off and [id(rt) for rt in before] == [id(rt) for rt in group]:
            return
        self._seen = (group, self.off)
        for leader in {id(g[0]): g[0] for g in (before, group) if g}.values():
            if leader is not self._rt:
                # A speaker at 0 is only off once others follow it.
                leader.standby.async_update()
        others = {id(rt): rt for rt in (*before, *group) if rt is not self._rt}
        for rt in others.values():
            if rt.player is not None:
                rt.player.async_write_ha_state()

    # ---- what follows from it ------------------------------------------------

    @callback
    def async_check(self, *, at_once: bool = False) -> None:
        """Pause, go on or bring the volume back, if it is time for that.

        ``at_once`` skips the wait, after an explicit command.
        """
        state = self._rt.coordinator.live_playfi
        group = self._group()
        if state is None or (group and group[0] is not self._rt):
            self._stop_timer()
            self._paused_at = None
            return
        if group:
            if any(rt.standby.audible for rt in group):
                self._stop_timer()
                self._pause_failed = False
                self._resume(state)
            elif state.playing and self._paused_at is None and not self._pause_failed:
                if at_once:
                    self._stop_timer()
                    self._pause()
                else:
                    self._start_timer(SILENT_DELAY, self._pause_if_silent)
            return
        self._paused_at = None
        if self._restore and not state.linked:
            if at_once:
                self._stop_timer()
                self._settle_alone()
            else:
                delay = OUT_DELAY if self._out else ALONE_DELAY
                self._start_timer(delay, self._settle_alone)
        else:
            self._stop_timer()

    @callback
    def _pause_if_silent(self) -> None:
        self.async_check(at_once=True)

    def _pause(self) -> None:
        self._paused_at = time.monotonic()
        self._run(self._async_pause(), "pause")

    async def _async_pause(self) -> None:
        if (player := self._rt.player) is None:
            return
        try:
            await player.async_media_pause()
        except HomeAssistantError as err:
            _LOGGER.debug("Could not pause a group nobody hears: %s", err)
            self._paused_at = None
            self._pause_failed = True

    def _resume(self, state: PlayFiState) -> None:
        """Someone is heard again: undo a pause made because nobody was."""
        if self._paused_at is None:
            return
        age = time.monotonic() - self._paused_at
        if state.playing:
            # Until the pause shows up in the broadcasts, this is no news.
            if age >= COMMAND_GRACE:
                self._paused_at = None
            return
        self._paused_at = None
        if age <= RESUME_WINDOW:
            self._run(self._async_play(), "resume")

    async def _async_play(self) -> None:
        if (player := self._rt.player) is None:
            return
        try:
            await player.async_media_play()
        except HomeAssistantError as err:
            _LOGGER.debug("Could not start the group's music again: %s", err)

    @callback
    def _settle_alone(self) -> None:
        """Out of the group at volume 0: bring the old volume back.

        Not while the group's music still plays here, or a speaker that was
        off would start to sound. That music is paused first.
        """
        state = self._rt.coordinator.live_playfi
        if state is None or not self._restore or state.linked:
            return
        if self.grouped:
            self.async_check()
            return
        if not self._hass.is_running:
            # Other speakers may still be loading.
            self._start_timer(ALONE_DELAY, self._settle_alone)
            return
        airplay = self._rt.coordinator.data.airplay_active
        if state.playing and not ungroupable_source(state, airplay_active=airplay):
            if self._was == "leader" and not self._out and not self._pause_failed:
                self._out = True
                self._run(self._async_pause(), "pause")
            # A former member plays something of its own, which is to be heard.
            if self._was != "member":
                return
        self._run(self._async_restore(), "restore_volume")

    async def _async_restore(self) -> None:
        level = self.old_level
        if level is not None and self._rt.player is not None:
            try:
                self._rt.player.async_mark_automatic()
                await self._rt.player.async_apply_volume(level / 100)
            except HomeAssistantError as err:
                _LOGGER.debug("Could not bring the volume back: %s", err)
                return
        self._restore = False

    # ---- commands ------------------------------------------------------------

    def _expect(self, *, off: bool) -> None:
        """Trust a command over broadcasts that are older than it."""
        self._ignore_until = time.monotonic() + COMMAND_GRACE
        if off:
            self._switch_off()
        else:
            self.off = self.by_group_volume = False
        if self._recheck is not None:
            self._recheck()
        # Nothing else looks again if the command had no effect.
        self._recheck = async_call_later(
            self._hass, COMMAND_GRACE + 0.1, self._async_recheck
        )

    @callback
    def _async_recheck(self, _now: object) -> None:
        self._recheck = None
        self._publish()

    @callback
    def _publish(self) -> None:
        self.async_update()
        if self._rt.player is not None:
            self._rt.player.async_write_ha_state()

    @callback
    def async_user_volume(self, volume: float) -> None:
        """The volume is being set from Home Assistant."""
        self.by_group_volume = False
        if self.joining is not None:
            # Linking still changes the volume, so it is set again after that.
            self._join_level = round(volume * 100)
        elif self.grouped:
            self._expect(off=round(volume * 100) == 0)
            self._publish()

    async def async_switch_off(self) -> None:
        """Go silent and leave the music to the others."""
        self._cancel_join()
        self.by_group_volume = False
        self._expect(off=True)
        self._publish()
        try:
            await self._rt.player.async_apply_volume(0)
        except HomeAssistantError:
            self._ignore_until = -math.inf
            self._publish()
            raise
        if group := self._group():
            group[0].standby.async_check(at_once=True)

    async def async_switch_on(self) -> None:
        """Be heard again, as loud as before."""
        group = self._group()
        level = self.old_level or (
            level_to_join(self._hass, group[0], self._rt) if group else None
        )
        self._expect(off=False)
        self._publish()
        await self._rt.player.async_apply_volume((level or DEFAULT_LEVEL) / 100)

    @callback
    def async_left(self, leader: PlayfairRuntimeData) -> None:
        """This member is being unlinked from ``leader``."""
        self._cancel_join()
        self._leaving_until = time.monotonic() + LEAVE_TIMEOUT
        self._publish()
        leader.standby.async_check(at_once=True)

    @callback
    def async_joined(self, leader: PlayfairRuntimeData) -> None:
        """This speaker is being linked to ``leader``."""
        self._cancel_join()
        self._leaving_until = self._ignore_until = -math.inf
        self.off = False
        self.joining, self._join_level = leader, None
        self._join_task = self._run(self._async_match_volume(leader), "join")
        leader.standby.async_update()

    async def _async_match_volume(self, leader: PlayfairRuntimeData) -> None:
        """Once linked, play as loud as the others."""
        leader_id = playfi_id(leader.device.udn)
        own = self.old_level
        deadline = time.monotonic() + JOIN_TIMEOUT
        try:
            while (
                state := self._rt.coordinator.live_playfi
            ) is None or state.linked != leader_id:
                if time.monotonic() >= deadline:
                    return
                await asyncio.sleep(JOIN_POLL)
            await asyncio.sleep(JOIN_SETTLE)
            others = level_to_join(self._hass, leader, self._rt)
            for _ in range(2):
                level = self._join_level
                if level is None:
                    level = others or own
                if level is None or self._rt.player is None:
                    return
                self._rt.player.async_mark_automatic()
                await self._rt.player.async_apply_volume(level / 100)
                await asyncio.sleep(JOIN_CHECK)
                if level_of(self._rt) != 0:
                    return
        except HomeAssistantError as err:
            _LOGGER.debug("Could not set the volume after joining: %s", err)
        finally:
            if self._join_task is asyncio.current_task():
                self._join_task = self.joining = None
                if not asyncio.current_task().cancelling():
                    self._publish()
                    leader.standby.async_update()

    # ---- plumbing ------------------------------------------------------------

    def _cancel_join(self) -> None:
        task, self._join_task = self._join_task, None
        self.joining = None
        if task is not None:
            task.cancel()

    def _run(self, target: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        return self._entry.async_create_background_task(
            self._hass, target, f"{DOMAIN}_standby_{name}"
        )

    def _start_timer(self, delay: float, action: Callable[[], None]) -> None:
        """Run ``action`` after ``delay``; a timer already running goes on."""
        if self._timer is not None:
            return

        @callback
        def _fire(_now: object) -> None:
            self._timer = None
            action()

        self._timer = async_call_later(self._hass, delay, _fire)

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer()
            self._timer = None

    @callback
    def async_stop(self) -> None:
        self._stop_timer()
        self._cancel_join()
        if self._recheck is not None:
            self._recheck()
            self._recheck = None
