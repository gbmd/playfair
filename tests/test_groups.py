"""Saved speaker groups and Spotify groups, and the Power Sleep Timer bit.

The live protocol was verified on hardware (two Loewe speakers, and a Loewe
with a Philips TAW6505); these cover the document builders, the broadcast
parser and the create/delete services.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair import playfi
from custom_components.playfair.const import DOMAIN
from custom_components.playfair.coordinator import PlayfairCoordinator

from .conftest import CAST_UUID, ENTITY_ID, HOST, UDN

# The real speaker set up by the `setup` fixture; its Play-Fi id is its UDN tail.
LEADER_ID = "0a1b2c3d4e5f"
OTHER_UDN = "uuid:3d62cbc4-32f8-4fbc-8618-62b600000012"
OTHER_ID = "62b600000012"
OTHER_HOST = "192.0.2.20"
OTHER_ENTITY = "media_player.other"


# ---- pure helpers ------------------------------------------------------------

@pytest.fixture
async def setup(hass: HomeAssistant, speaker, cast, playfi_control):
    """The main speaker, as ENTITY_ID on HOST/UDN."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry




def test_playfi_id_from_udn() -> None:
    assert playfi.playfi_id("uuid:3d62cbc4-32f8-4fbc-8618-62B60624A617") == "62b60624a617"
    assert playfi.playfi_id("3d62cbc4-32f8-4fbc-8618-62b6062bbb7f") == "62b6062bbb7f"
    assert playfi.playfi_id("not-a-udn") is None
    assert playfi.playfi_id(None) is None


def test_group_command_builds_one_member_document() -> None:
    doc = playfi.group_command(playfi.QUERY_GROUP_ADD, "62b600000011", "Up", leader="62b600000011")
    assert doc == (
        "<api><query>8</query><deviceid>62b600000011</deviceid>"
        "<group><name>Up</name><oldname>Up</oldname><channel></channel>"
        "<leader>62b600000011</leader></group></api>"
    )
    # Delete carries only the name; query 12.
    assert "<query>12</query>" in playfi.group_command(
        playfi.QUERY_GROUP_DELETE, "62b600000011", "Up"
    )


def test_service_group_command_lists_members() -> None:
    doc = playfi.service_group_command(
        playfi.QUERY_SERVICE_GROUP_ADD, "62b600000011", "Sp", "62b600000011",
        ["62b600000011", "62b600000012"],
    )
    assert "<query>18</query>" in doc
    assert "<servicetype>servicetype-spotify-connect</servicetype>" in doc
    assert "<deviceid-000>62b600000011</deviceid-000>" in doc
    assert "<deviceid-001>62b600000012</deviceid-001>" in doc


def test_names_are_escaped() -> None:
    doc = playfi.group_command(playfi.QUERY_GROUP_ADD, "62b600000011", "Küche & Bad")
    assert "<name>Küche &amp; Bad</name>" in doc


@pytest.mark.parametrize(
    ("redist", "expected"),
    [
        (0, None),  # no sleep-timer capability
        (1 << 37, False),  # has the timer, off
        (1 << 37 | 1 << 38, True),  # has the timer, on
        (None, None),
    ],
)
def test_power_sleep_mode_reads_capability_bits(redist, expected) -> None:
    assert playfi.PlayFiState(capabilities=redist).power_sleep_mode is expected


def _announce(body: str) -> str:
    return (
        "<api><phoruslink><event><type>msg-phorus-broadcast-device-status</type>"
        f"<payload><deviceid>62b600000011</deviceid>{body}</payload>"
        "</event></phoruslink></api>"
    )


def test_parse_reads_speaker_and_spotify_groups() -> None:
    state = playfi.parse_announce(
        _announce(
            "<group><name>Pair</name><leader>62B600000011</leader></group>"
            "<servicegroup><name>Sp</name>"
            "<servicetype>servicetype-spotify-connect</servicetype>"
            "<leaderid>62b600000011</leaderid></servicegroup>"
        )
    )
    assert [g.name for g in state.groups] == ["Pair"]
    assert state.groups[0].leader == "62b600000011"
    assert [g.name for g in state.spotify_groups] == ["Sp"]


def test_parse_member_group_has_no_leader() -> None:
    # A member is told "0" for the leader, not a real id (seen on hardware).
    state = playfi.parse_announce(
        _announce("<group><name>Pair</name><leader>0</leader></group>")
    )
    assert state.groups[0].leader is None


def test_parse_ignores_non_spotify_service_groups() -> None:
    state = playfi.parse_announce(
        _announce(
            "<servicegroup><name>X</name>"
            "<servicetype>servicetype-other</servicetype></servicegroup>"
        )
    )
    assert state.spotify_groups == ()


# ---- services ----------------------------------------------------------------


class _FakeCoordinator(SimpleNamespace):
    """Just the data and the live-announce check of a speaker's coordinator."""

    live_playfi = PlayfairCoordinator.live_playfi


def _other_entry(
    hass: HomeAssistant,
    groups=(),
    spotify_groups=(),
    *,
    udn: str = OTHER_UDN,
    host: str = OTHER_HOST,
    object_id: str = "other",
    linked: str | None = None,
    playfi_seen: float | None = None,
) -> MockConfigEntry:
    """A further loaded speaker, carrying just what the group services read.

    Its announce arrived just now unless ``playfi_seen`` says otherwise.
    """
    playfi_state = playfi.PlayFiState(
        device_id=playfi.playfi_id(udn),
        linked=linked,
        groups=tuple(groups),
        spotify_groups=tuple(spotify_groups),
    )
    runtime = SimpleNamespace(
        speaker=SimpleNamespace(host=host),
        device=SimpleNamespace(udn=udn, name="Other", vendor="LOEWE", model="MR3_GC"),
        coordinator=_FakeCoordinator(
            data=SimpleNamespace(playfi=playfi_state),
            playfi_seen=time.monotonic() if playfi_seen is None else playfi_seen,
        ),
    )
    entry = MockConfigEntry(domain=DOMAIN, unique_id=udn, data={CONF_HOST: host})
    entry.add_to_hass(hass)
    entry.runtime_data = runtime
    entry.mock_state(hass, ConfigEntryState.LOADED)
    from homeassistant.helpers import entity_registry as er

    er.async_get(hass).async_get_or_create(
        "media_player", DOMAIN, udn, suggested_object_id=object_id,
        config_entry=entry,
    )
    return entry


async def _call(hass: HomeAssistant, service: str, **data) -> None:
    await hass.services.async_call(
        DOMAIN, service, {"entity_id": ENTITY_ID, **data}, blocking=True
    )


async def test_create_speaker_group_sends_to_every_member(
    hass: HomeAssistant, setup
) -> None:
    _other_entry(hass)
    sent: list[tuple[str, str, str]] = []

    async def capture(host, document, element):
        sent.append((host, document, element))

    with patch("custom_components.playfair.media_player.async_send_group", capture):
        await _call(hass, "create_group", name="Pair", members=[OTHER_ENTITY])

    hosts = {host for host, _, _ in sent}
    assert hosts == {HOST, OTHER_HOST}
    assert all(el == "group" for _, _, el in sent)
    # The leader names itself; the member is told "0".
    leader_doc = next(d for h, d, _ in sent if h == HOST)
    member_doc = next(d for h, d, _ in sent if h == OTHER_HOST)
    assert f"<leader>{LEADER_ID}</leader>" in leader_doc
    assert "<leader>0</leader>" in member_doc
    assert "<query>8</query>" in leader_doc


async def test_create_spotify_group_lists_all_members(
    hass: HomeAssistant, setup
) -> None:
    _other_entry(hass)
    sent: list[str] = []

    async def capture(host, document, element):
        assert element == "servicegroup"
        sent.append(document)

    with patch("custom_components.playfair.media_player.async_send_group", capture):
        await _call(hass, "create_group", name="Sp", members=[OTHER_ENTITY], spotify=True)

    assert len(sent) == 2
    for doc in sent:
        assert "<query>18</query>" in doc
        assert f"<deviceid-000>{LEADER_ID}</deviceid-000>" in doc
        assert f"<deviceid-001>{OTHER_ID}</deviceid-001>" in doc


async def test_delete_speaker_group_hits_every_holder(
    hass: HomeAssistant, setup
) -> None:
    # Both speakers report the group; delete must reach both.
    group = playfi.PlayFiGroup("Pair", LEADER_ID)
    setup.runtime_data.coordinator.data = replace_playfi(setup, groups=(group,))
    _other_entry(hass, groups=(group,))
    hosts: list[str] = []

    async def capture(host, document, element):
        hosts.append(host)
        assert "<query>12</query>" in document

    with patch("custom_components.playfair.media_player.async_send_group", capture):
        await _call(hass, "delete_group", name="Pair")

    assert set(hosts) == {HOST, OTHER_HOST}


async def test_delete_unknown_group_is_rejected(hass: HomeAssistant, setup) -> None:
    with pytest.raises(ServiceValidationError, match="No speaker reports"):
        await _call(hass, "delete_group", name="Nope")


async def test_group_needs_another_speaker(hass: HomeAssistant, setup) -> None:
    with pytest.raises(ServiceValidationError, match="at least one other speaker"):
        await _call(hass, "create_group", name="Solo", members=[ENTITY_ID])


def replace_playfi(entry, **kw):
    from dataclasses import replace

    data = entry.runtime_data.coordinator.data
    playfi_state = (data.playfi if data else None) or playfi.PlayFiState(device_id=LEADER_ID)
    return replace(data, playfi=replace(playfi_state, **kw))


async def test_saving_a_group_again_drops_speakers_no_longer_listed(
    hass: HomeAssistant, setup
) -> None:
    third_udn = "uuid:3d62cbc4-32f8-4fbc-8618-62b600000013"
    stale = playfi.PlayFiGroup("Pair", LEADER_ID, (LEADER_ID, "62b600000013"))
    _other_entry(hass)
    _other_entry(
        hass, spotify_groups=(stale,), udn=third_udn, host="192.0.2.21", object_id="third"
    )
    sent: list[tuple[str, str]] = []

    async def capture(host, document, element):
        sent.append((host, document))

    with patch("custom_components.playfair.media_player.async_send_group", capture):
        await _call(
            hass, "create_group", name="Pair", members=[OTHER_ENTITY], spotify=True
        )

    # The two listed speakers save the group (18); the dropped one deletes it (19).
    saved = {h for h, d in sent if "<query>18</query>" in d}
    removed = {h for h, d in sent if "<query>19</query>" in d}
    assert saved == {HOST, OTHER_HOST}
    assert removed == {"192.0.2.21"}


async def test_saving_a_group_again_leaves_unrelated_speakers_alone(
    hass: HomeAssistant, setup
) -> None:
    _other_entry(hass)
    sent: list[str] = []

    async def capture(host, document, element):
        sent.append(host)

    with patch("custom_components.playfair.media_player.async_send_group", capture):
        await _call(hass, "create_group", name="Pair", members=[OTHER_ENTITY])

    assert set(sent) == {HOST, OTHER_HOST}
