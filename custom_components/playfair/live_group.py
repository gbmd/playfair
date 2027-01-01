"""Who plays together right now, from the speakers' broadcasts.

A member of a live group announces its leader's Play-Fi id in ``<linked>``; a
leader announces nothing about its members.
"""

from __future__ import annotations

from statistics import median

from homeassistant.core import HomeAssistant

from .coordinator import PlayfairRuntimeData, loaded_speakers
from .playfi import announced_volume, playfi_id


def members_of(
    hass: HomeAssistant, leader: PlayfairRuntimeData
) -> list[PlayfairRuntimeData]:
    """The speakers that follow ``leader`` in a live group right now."""
    leader_id = playfi_id(leader.device.udn)
    return [
        rt
        for rt in loaded_speakers(hass)
        if (state := rt.coordinator.live_playfi) is not None
        and state.linked is not None
        and state.linked == leader_id
    ]


def leader_of(
    hass: HomeAssistant, rt: PlayfairRuntimeData
) -> PlayfairRuntimeData | None:
    """The leader of the live group ``rt`` is in, itself included.

    None when it is alone, or when its leader is not a loaded speaker.
    """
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
    return rt if members_of(hass, rt) else None


def group_of(hass: HomeAssistant, rt: PlayfairRuntimeData) -> list[PlayfairRuntimeData]:
    """The live group ``rt`` is in, leader first; empty when it is alone."""
    if (leader := leader_of(hass, rt)) is None:
        return []
    return [leader, *members_of(hass, leader)]


def level_of(rt: PlayfairRuntimeData) -> int | None:
    """The volume (0-100) a speaker announces; muted, the level it keeps."""
    state = rt.coordinator.live_playfi
    return announced_volume(state)[0] if state is not None else None


def level_to_join(
    hass: HomeAssistant, leader: PlayfairRuntimeData, joining: PlayfairRuntimeData
) -> int | None:
    """How loud ``joining`` should play to match the speakers that are heard.

    The median of the others, each at a group volume share of 100 %, times the
    joining speaker's own share. None when nobody else is heard.
    """
    levels = [
        level * 100 / rt.volume_share
        for rt in (leader, *members_of(hass, leader))
        if rt is not joining
        and rt.standby.audible
        and rt.volume_share > 0
        and (level := level_of(rt))
    ]
    if not levels:
        return None
    return max(1, min(100, round(median(levels) * joining.volume_share / 100)))
