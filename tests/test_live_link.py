"""Live multiroom link: media_player.join and unjoin over queries 32 and 33.

Verified on hardware (Loewe mr3 leader with Loewe and Philips members): the
leader must be playing, and the member id must sit inside <remotelink>.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.playfair import playfi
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
    entry.runtime_data.coordinator.async_set_updated_data(replace_playfi(entry, **kw))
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


@pytest.mark.parametrize(
    ("paired", "source"), [("11.22.33.44", "Chromecast"), ("0.0.0.0", "AirPlay")]
)
async def test_join_refuses_a_source_members_cannot_follow(
    hass: HomeAssistant, setup, paired: str, source: str  # noqa: F811
) -> None:
    _other_entry(hass)
    await _set_announce(hass, setup, linked=None, paired=paired)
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
