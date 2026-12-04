"""Live multiroom link: media_player.join and unjoin over queries 32 and 33.

Verified on hardware (Loewe mr3 leader with Loewe and Philips members): the
leader must be playing, and the member id must sit inside <remotelink>.
"""

from __future__ import annotations

import time
from dataclasses import replace
from unittest.mock import patch

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.playfair import playfi
from custom_components.playfair.coordinator import ALIVE_WINDOW
from custom_components.playfair.playfi_client import PlayFiError

from .conftest import ENTITY_ID, HOST
from .test_groups import (
    LEADER_ID,
    OTHER_ENTITY,
    OTHER_HOST,
    OTHER_ID,
    _other_entry,
    replace_playfi,
    setup,  # noqa: F401  (fixture)
)

MP = "custom_components.playfair.media_player"


def test_link_document_wraps_the_member_id() -> None:
    assert playfi.remote_link_command(OTHER_ID) == (
        "<api><query>32</query><remotelink>"
        f"<deviceid>{OTHER_ID}</deviceid></remotelink></api>"
    )
    assert playfi.remote_unlink_command(OTHER_ID) == (
        "<api><query>33</query><remoteunlink>"
        f"<deviceid>{OTHER_ID}</deviceid></remoteunlink></api>"
    )


async def _join(hass: HomeAssistant, members: list[str]) -> None:
    await hass.services.async_call(
        "media_player", "join",
        {"entity_id": ENTITY_ID, "group_members": members}, blocking=True,
    )


async def _unjoin(hass: HomeAssistant, entity_id: str = ENTITY_ID) -> None:
    await hass.services.async_call(
        "media_player", "unjoin", {"entity_id": entity_id}, blocking=True
    )


async def _set_announce(hass: HomeAssistant, entry, **kw) -> None:
    """Deliver an announce to the main speaker, as if it arrived just now."""
    coordinator = entry.runtime_data.coordinator
    coordinator.playfi_seen = time.monotonic()
    coordinator.async_set_updated_data(replace_playfi(entry, **kw))
    await hass.async_block_till_done()


async def test_speaker_supports_grouping(hass: HomeAssistant, setup) -> None:  # noqa: F811
    features = hass.states.get(ENTITY_ID).attributes["supported_features"]
    assert features & MediaPlayerEntityFeature.GROUPING


async def test_join_links_each_member_on_the_leader(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    _other_entry(hass)
    sent: list[tuple[str, str]] = []

    async def link(host, device_id):
        sent.append((host, device_id))

    with patch(f"{MP}.async_remote_link", link):
        await _join(hass, [OTHER_ENTITY, ENTITY_ID])

    # Sent to the leader, naming the member; the leader itself is skipped.
    assert sent == [(HOST, OTHER_ID)]


async def test_join_explains_a_denied_link(hass: HomeAssistant, setup) -> None:  # noqa: F811
    _other_entry(hass)

    async def denied(host, device_id):
        raise PlayFiError("speaker replied denied")

    with (
        patch(f"{MP}.async_remote_link", denied),
        pytest.raises(HomeAssistantError, match="has to be playing"),
    ):
        await _join(hass, [OTHER_ENTITY])


# What Desk, a Loewe mr3 sharing its AUX input to a Philips TAW6505 from the
# Play-Fi app, announced: playing, paired 0.0.0.0, only status frames.
LINE_IN_SHARE = {"paired": "0.0.0.0", "pstate": playfi.PSTATE_PLAYING}
AIRPLAY = {
    **LINE_IN_SHARE,
    "source": playfi.PLAYFI_AIRPLAY,
    "track": "Song",
    "artist": "Band",
    "metadata_reported": True,
}


def test_line_in_share_is_told_from_airplay() -> None:
    share = playfi.PlayFiState(device_id=LEADER_ID, **LINE_IN_SHARE)
    assert playfi.is_line_in_share(share)
    assert playfi.is_line_in_share(replace(share, pstate=playfi.PSTATE_PAUSED))
    assert playfi.ungroupable_source(share) is None
    # AirPlay: by its msource and track, or by the speaker's AirPlay endpoint
    # when only a status frame is at hand.
    airplay = playfi.PlayFiState(device_id=LEADER_ID, **AIRPLAY)
    assert not playfi.is_line_in_share(airplay)
    assert not playfi.is_line_in_share(share, airplay_active=True)
    assert playfi.ungroupable_source(airplay) == "AirPlay"
    assert playfi.ungroupable_source(share, airplay_active=True) == "AirPlay"
    # Stopped, it shares nothing.
    assert not playfi.is_line_in_share(replace(share, pstate=0))


def test_ungroupable_sources() -> None:
    state = playfi.PlayFiState(device_id=LEADER_ID, pstate=playfi.PSTATE_PLAYING)
    assert playfi.ungroupable_source(None) is None
    assert playfi.ungroupable_source(state) is None
    assert playfi.ungroupable_source(replace(state, paired="666.666.666.666")) is None
    assert playfi.ungroupable_source(replace(state, paired="11.22.33.44")) == "Chromecast"


@pytest.mark.parametrize(
    ("announce", "source"),
    [({"paired": "11.22.33.44"}, "Chromecast"), (AIRPLAY, "AirPlay")],
)
async def test_join_refuses_a_source_members_cannot_follow(
    hass: HomeAssistant, setup, announce: dict, source: str  # noqa: F811
) -> None:
    _other_entry(hass)
    await _set_announce(hass, setup, linked=None, **announce)
    sent: list[str] = []

    async def link(host, device_id):
        sent.append(device_id)

    with (
        patch(f"{MP}.async_remote_link", link),
        pytest.raises(ServiceValidationError, match=f"plays {source}"),
    ):
        await _join(hass, [OTHER_ENTITY])
    assert sent == []


async def test_join_allows_a_spotify_or_app_session(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    _other_entry(hass)
    sent: list[str] = []

    async def link(host, device_id):
        sent.append(device_id)

    for paired in ("666.666.666.666", "192.0.2.64"):
        await _set_announce(hass, setup, linked=None, paired=paired)
        with patch(f"{MP}.async_remote_link", link):
            await _join(hass, [OTHER_ENTITY])
    assert sent == [OTHER_ID, OTHER_ID]


async def test_join_follows_a_line_in_share(hass: HomeAssistant, setup) -> None:  # noqa: F811
    """Verified on hardware: members play a leader's shared line-in."""
    _other_entry(hass)
    await _set_announce(hass, setup, linked=None, **LINE_IN_SHARE)
    sent: list[str] = []

    async def link(host, device_id):
        sent.append(device_id)

    with patch(f"{MP}.async_remote_link", link):
        await _join(hass, [OTHER_ENTITY])
    assert sent == [OTHER_ID]


async def test_join_refuses_airplay_without_its_metadata(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    """A status frame of an AirPlay session looks like a line-in share; the
    speaker's AirPlay endpoint tells them apart."""
    _other_entry(hass)
    coordinator = setup.runtime_data.coordinator
    coordinator.playfi_seen = time.monotonic()
    data = replace_playfi(setup, linked=None, **LINE_IN_SHARE)
    coordinator.async_set_updated_data(replace(data, airplay_active=True))
    await hass.async_block_till_done()
    with (
        patch(f"{MP}.async_remote_link") as link,
        pytest.raises(ServiceValidationError, match="plays AirPlay"),
    ):
        await _join(hass, [OTHER_ENTITY])
    link.assert_not_called()


async def test_join_on_a_member_is_rejected(hass: HomeAssistant, setup) -> None:  # noqa: F811
    _other_entry(hass)
    await _set_announce(hass, setup, linked=OTHER_ID)
    with pytest.raises(ServiceValidationError, match="linked to another speaker"):
        await _join(hass, [OTHER_ENTITY])


async def test_unjoin_on_a_member_asks_its_leader(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    _other_entry(hass)
    await _set_announce(hass, setup, linked=OTHER_ID)
    sent: list[tuple[str, str]] = []

    async def unlink(host, device_id):
        sent.append((host, device_id))

    with patch(f"{MP}.async_remote_unlink", unlink):
        await _unjoin(hass)

    assert sent == [(OTHER_HOST, LEADER_ID)]


async def test_unjoin_on_the_leader_unlinks_every_member(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    _other_entry(hass, linked=LEADER_ID)
    _other_entry(
        hass, udn="uuid:3d62cbc4-32f8-4fbc-8618-62b600000013",
        host="192.0.2.21", object_id="third", linked=LEADER_ID,
    )
    _other_entry(  # linked elsewhere: left alone
        hass, udn="uuid:3d62cbc4-32f8-4fbc-8618-62b600000014",
        host="192.0.2.22", object_id="fourth", linked="62b6000000ff",
    )
    sent: list[tuple[str, str]] = []

    async def unlink(host, device_id):
        sent.append((host, device_id))

    with patch(f"{MP}.async_remote_unlink", unlink):
        await _unjoin(hass)

    assert sorted(sent) == [(HOST, OTHER_ID), (HOST, "62b600000013")]


async def test_group_members_lists_leader_first(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    _other_entry(hass, linked=LEADER_ID)
    await _set_announce(hass, setup, linked=None)
    assert hass.states.get(ENTITY_ID).attributes["group_members"] == [
        ENTITY_ID, OTHER_ENTITY,
    ]


async def test_group_members_empty_when_alone(hass: HomeAssistant, setup) -> None:  # noqa: F811
    _other_entry(hass)
    await _set_announce(hass, setup, linked=None)
    assert hass.states.get(ENTITY_ID).attributes["group_members"] == []


THIRD_UDN = "uuid:3d62cbc4-32f8-4fbc-8618-62b600000013"
FOURTH_UDN = "uuid:3d62cbc4-32f8-4fbc-8618-62b600000014"
FIFTH_UDN = "uuid:3d62cbc4-32f8-4fbc-8618-62b600000015"


def _attrs(hass: HomeAssistant, entity_id: str = ENTITY_ID) -> dict:
    return hass.states.get(entity_id).attributes


async def test_two_groups_at_once_stay_apart(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    # Group A: the main speaker leads "other". Group B: "third" (say on
    # TuneIn) leads "fourth" and "fifth".
    _other_entry(hass, linked=LEADER_ID)
    _other_entry(hass, udn=THIRD_UDN, host="192.0.2.21", object_id="third")
    _other_entry(
        hass, udn=FOURTH_UDN, host="192.0.2.22", object_id="fourth",
        linked="62b600000013",
    )
    _other_entry(
        hass, udn=FIFTH_UDN, host="192.0.2.23", object_id="fifth",
        linked="62b600000013",
    )
    await _set_announce(hass, setup, linked=None)
    assert _attrs(hass)["group_members"] == [ENTITY_ID, OTHER_ENTITY]

    # Now the main speaker joins group B instead: it sees B's leader first
    # and B's members, and none of A.
    other = hass.config_entries.async_entry_for_domain_unique_id(
        "playfair", "uuid:3d62cbc4-32f8-4fbc-8618-62b600000012"
    )
    other.runtime_data.coordinator.data.playfi = playfi.PlayFiState(
        device_id=OTHER_ID
    )
    await _set_announce(hass, setup, linked="62b600000013")
    assert _attrs(hass)["group_members"] == [
        "media_player.third", ENTITY_ID, "media_player.fourth",
        "media_player.fifth",
    ]
    assert _attrs(hass)["group_leader"] == "media_player.third"


async def test_unjoin_on_one_leader_leaves_the_other_group_alone(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    _other_entry(hass, linked=LEADER_ID)
    _other_entry(hass, udn=THIRD_UDN, host="192.0.2.21", object_id="third")
    _other_entry(
        hass, udn=FOURTH_UDN, host="192.0.2.22", object_id="fourth",
        linked="62b600000013",
    )
    await _set_announce(hass, setup, linked=None)
    sent: list[tuple[str, str]] = []

    async def unlink(host, device_id):
        sent.append((host, device_id))

    with patch(f"{MP}.async_remote_unlink", unlink):
        await _unjoin(hass)

    assert sent == [(HOST, OTHER_ID)]


async def test_member_gone_quiet_leaves_the_group(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    _other_entry(hass, linked=LEADER_ID)
    # Powered off: its last announce still names the leader, but is too old.
    _other_entry(
        hass, udn=THIRD_UDN, host="192.0.2.21", object_id="third",
        linked=LEADER_ID, playfi_seen=time.monotonic() - ALIVE_WINDOW - 1,
    )
    await _set_announce(hass, setup, linked=None)
    assert _attrs(hass)["group_members"] == [ENTITY_ID, OTHER_ENTITY]
    sent: list[str] = []

    async def unlink(host, device_id):
        sent.append(device_id)

    with patch(f"{MP}.async_remote_unlink", unlink):
        await _unjoin(hass)
    assert sent == [OTHER_ID]


async def test_group_ends_when_the_only_member_goes_quiet(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    other = _other_entry(hass, linked=LEADER_ID)
    await _set_announce(hass, setup, linked=None)
    assert _attrs(hass)["group_members"] == [ENTITY_ID, OTHER_ENTITY]

    # Its last announce is now ALIVE_WINDOW old; the leader's next update
    # shows it alone.
    other.runtime_data.coordinator.playfi_seen -= ALIVE_WINDOW
    await _set_announce(hass, setup, linked=None)
    assert _attrs(hass)["group_members"] == []
    assert _attrs(hass)["group_leader"] is None


async def test_own_stale_link_is_not_a_member(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    # The main speaker's last announce named a leader, long ago: join no
    # longer treats it as a member.
    _other_entry(hass)
    await _set_announce(hass, setup, linked=OTHER_ID)
    setup.runtime_data.coordinator.playfi_seen = time.monotonic() - ALIVE_WINDOW
    sent: list[str] = []

    async def link(host, device_id):
        sent.append(device_id)

    with patch(f"{MP}.async_remote_link", link):
        await _join(hass, [OTHER_ENTITY])
    assert sent == [OTHER_ID]


async def test_leader_not_loaded_is_no_group(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    # Both speakers follow a leader Home Assistant does not know. Listing
    # them alone would present a member as the leader.
    _other_entry(hass, linked="62b6000000ff")
    await _set_announce(hass, setup, linked="62b6000000ff")
    attrs = _attrs(hass)
    assert attrs["group_members"] == []
    assert attrs["group_leader"] is None
    assert attrs["playfi_linked_to"] == "62b6000000ff"


async def test_group_leader_on_leader_and_member(
    hass: HomeAssistant, setup  # noqa: F811
) -> None:
    _other_entry(hass, linked=LEADER_ID)
    await _set_announce(hass, setup, linked=None)
    assert _attrs(hass)["group_leader"] == ENTITY_ID

    # The main speaker as a member of "other".
    other = hass.config_entries.async_entry_for_domain_unique_id(
        "playfair", "uuid:3d62cbc4-32f8-4fbc-8618-62b600000012"
    )
    other.runtime_data.coordinator.data.playfi = playfi.PlayFiState(
        device_id=OTHER_ID
    )
    await _set_announce(hass, setup, linked=OTHER_ID)
    assert _attrs(hass)["group_leader"] == OTHER_ENTITY
    assert _attrs(hass)["group_members"] == [OTHER_ENTITY, ENTITY_ID]


async def test_group_leader_none_when_alone(hass: HomeAssistant, setup) -> None:  # noqa: F811
    _other_entry(hass)
    await _set_announce(hass, setup, linked=None)
    assert _attrs(hass)["group_leader"] is None
