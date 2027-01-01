"""The whole Play-Fi system at a glance: every live and saved group.

Each speaker is its own config entry and only knows its own side of a group:
a member announces its leader's Play-Fi id in ``<linked>``, a leader announces
nothing about its members, and every speaker keeps its own copy of the saved
groups it is in. This module puts those pieces together. It is pure, so the
sensor only has to describe the loaded speakers (see :class:`SpeakerView`).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .playfi import PlayFiGroup, PlayFiState, source_name, ungroupable_source


@dataclass(frozen=True)
class SpeakerView:
    """What the overview needs to know about one loaded speaker."""

    # The 12-character Play-Fi id; None if the UDN holds none.
    playfi_id: str | None
    # Its media_player entity; None if that is not registered.
    entity_id: str | None
    # Its latest announce, or None once it has gone quiet (offline).
    announce: PlayFiState | None
    # Its media_player's source, for a session the announce does not name
    # (Chromecast, for example).
    source: str | None = None
    # The coordinator's AirPlay flag, which tells AirPlay from a line-in share
    # (both announce <paired> 0.0.0.0).
    airplay_active: bool = False
    # Linked to a live group, but turned off in it (volume 0).
    standby: bool = False


def _sort_key(speaker: SpeakerView) -> tuple[str, str]:
    return speaker.entity_id or "", speaker.playfi_id or ""


def _entity_ids(speakers: Iterable[SpeakerView | None]) -> list[str]:
    return sorted({s.entity_id for s in speakers if s is not None and s.entity_id})


def _live_source(speaker: SpeakerView, announce: PlayFiState) -> str | None:
    return (
        source_name(announce.source)
        or speaker.source
        or ungroupable_source(announce, airplay_active=speaker.airplay_active)
    )


def _live_group(
    leader_id: str, leader: SpeakerView | None, members: list[SpeakerView]
) -> dict[str, Any]:
    """One live group. What the leader plays is unknown (None) if it is not
    loaded or has gone quiet."""
    announce = leader.announce if leader is not None else None
    return {
        "leader": leader.entity_id if leader is not None else None,
        "leader_playfi_id": leader_id,
        "members": _entity_ids(members),
        # Those of them, or the leader, that are turned off in the group.
        "standby": _entity_ids(s for s in (leader, *members) if s and s.standby),
        "source": _live_source(leader, announce) if announce and leader else None,
        "playing": announce.playing if announce else None,
        "followable": (
            ungroupable_source(announce, airplay_active=leader.airplay_active) is None
            if announce and leader
            else None
        ),
    }


def _saved_groups(
    by_id: dict[str, SpeakerView],
    copies: Iterable[tuple[SpeakerView, PlayFiGroup]],
    *,
    spotify: bool,
) -> list[dict[str, Any]]:
    """Merge the copies of saved groups the speakers hold, by name.

    A speaker group lists the speakers holding a copy as its members; only the
    leader's copy names the leader. A Spotify group lists every member in each
    copy, so those lists are merged.
    """
    merged: dict[str, dict[str, Any]] = {}
    for speaker, group in copies:
        item = merged.setdefault(
            group.name, {"leader_id": None, "holders": [], "member_ids": []}
        )
        if group.leader and item["leader_id"] is None:
            item["leader_id"] = group.leader
        item["holders"].append(speaker)
        for member in group.members:
            if member not in item["member_ids"]:
                item["member_ids"].append(member)
    result = []
    for name in sorted(merged, key=str.casefold):
        item = merged[name]
        leader_id = item["leader_id"]
        leader = by_id.get(leader_id) if leader_id else None
        entry: dict[str, Any] = {
            "name": name,
            "leader": leader.entity_id if leader is not None else None,
            "leader_playfi_id": leader_id,
        }
        if spotify:
            ids = item["member_ids"]
            entry["members"] = _entity_ids(by_id.get(i) for i in ids)
            # Every member, also those that are not loaded here.
            entry["member_playfi_ids"] = sorted(ids)
        else:
            entry["members"] = _entity_ids(item["holders"])
        result.append(entry)
    return result


def build_overview(speakers: Iterable[SpeakerView]) -> dict[str, Any]:
    """Every live group, saved group, ungrouped and offline speaker.

    Speakers that have gone quiet are listed as ``offline`` only: their last
    announce may describe a group that no longer exists.
    """
    speakers = sorted(speakers, key=_sort_key)
    by_id = {s.playfi_id: s for s in speakers if s.playfi_id}
    live = [s for s in speakers if s.announce is not None]

    linked: dict[str, list[SpeakerView]] = {}
    for speaker in live:
        if leader_id := speaker.announce.linked:
            linked.setdefault(leader_id, []).append(speaker)

    groups = [
        _live_group(leader_id, by_id.get(leader_id), members)
        for leader_id, members in linked.items()
    ]
    groups.sort(
        key=lambda g: (g["leader"] is None, g["leader"] or "", g["leader_playfi_id"])
    )

    return {
        "live_groups": groups,
        "ungrouped": _entity_ids(
            s for s in live if not s.announce.linked and s.playfi_id not in linked
        ),
        "saved_speaker_groups": _saved_groups(
            by_id, ((s, g) for s in live for g in s.announce.groups), spotify=False
        ),
        "spotify_groups": _saved_groups(
            by_id,
            ((s, g) for s in live for g in s.announce.spotify_groups),
            spotify=True,
        ),
        "offline": _entity_ids(s for s in speakers if s.announce is None),
    }
