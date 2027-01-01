"""Saved speaker groups and Spotify groups, and the Power Sleep Timer bit.

The live protocol was verified on hardware (two Loewe speakers, and a Loewe
with a Philips TAW6505); these cover the document builders, the broadcast
parser and the create/delete services.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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
        cancel_preset_followup=lambda: 0,
        player=None,
        volume_share=100,
        standby=MagicMock(off=False, audible=True, leaving=False, joining=None),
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
    assert all(el == "group_add_device" for _, _, el in sent)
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
        assert element == "service_group_add"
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


# ---- renaming ----------------------------------------------------------------


@pytest.fixture
def renames():
    """Record group renames as (host, document); ``fail`` holds hosts to refuse."""
    from custom_components.playfair.playfi_client import PlayFiError

    sent: list[tuple[str, str]] = []
    fail: set[str] = set()

    async def send(host, document, *, spotify):
        assert ("<servicegroup>" in document) is spotify
        sent.append((host, document))
        if host in fail:
            raise PlayFiError("speaker replied denied")

    with patch("custom_components.playfair.media_player.async_rename_group", send):
        yield SimpleNamespace(sent=sent, fail=fail)


def _hold(entry, **groups) -> None:
    """Make the real speaker announce these groups just now."""
    coordinator = entry.runtime_data.coordinator
    coordinator.data = replace_playfi(entry, **groups)
    coordinator.playfi_seen = time.monotonic()


async def test_rename_speaker_group_sends_one_11_to_the_leader(
    hass: HomeAssistant, setup, renames
) -> None:
    _hold(setup, groups=(playfi.PlayFiGroup("Pair"),))
    _other_entry(hass, groups=(playfi.PlayFiGroup("Pair", OTHER_ID),))
    await _call(hass, "rename_group", name="Pair", new_name=" Up & down ")
    assert renames.sent == [
        (
            OTHER_HOST,
            f"<api><query>11</query><deviceid>{OTHER_ID}</deviceid><group>"
            "<name>Up &amp; down</name><oldname>Pair</oldname><channel></channel>"
            "<leader></leader></group></api>",
        )
    ]


async def test_rename_spotify_group_reaches_every_member(
    hass: HomeAssistant, setup, renames
) -> None:
    group = playfi.PlayFiGroup("Sp", LEADER_ID, (LEADER_ID, OTHER_ID))
    _hold(setup, spotify_groups=(group,))
    _other_entry(hass, spotify_groups=(group,))
    await _call(hass, "rename_group", name="Sp", new_name="New", spotify=True)
    assert [host for host, _ in renames.sent] == [HOST, OTHER_HOST]
    for _, doc in renames.sent:
        assert "<query>21</query>" in doc
        assert "<name>New</name><oldname>Sp</oldname>" in doc
        assert f"<deviceid-001>{OTHER_ID}</deviceid-001>" in doc


async def test_failed_spotify_rename_is_undone(
    hass: HomeAssistant, setup, renames
) -> None:
    from homeassistant.exceptions import HomeAssistantError

    group = playfi.PlayFiGroup("Sp", LEADER_ID, (LEADER_ID, OTHER_ID))
    _hold(setup, spotify_groups=(group,))
    _other_entry(hass, spotify_groups=(group,))
    renames.fail.add(OTHER_HOST)
    with pytest.raises(HomeAssistantError, match="denied"):
        await _call(hass, "rename_group", name="Sp", new_name="New", spotify=True)
    assert [host for host, _ in renames.sent] == [HOST, OTHER_HOST, HOST]
    assert "<name>Sp</name><oldname>New</oldname>" in renames.sent[-1][1]


async def test_rename_group_validation(hass: HomeAssistant, setup, renames) -> None:
    group = playfi.PlayFiGroup("Sp", LEADER_ID, (LEADER_ID, OTHER_ID))
    _hold(
        setup,
        groups=(playfi.PlayFiGroup("A"), playfi.PlayFiGroup("B")),
        spotify_groups=(group,),
    )
    for data, message in (
        ({"name": "Nope", "new_name": "X"}, "No speaker reports"),
        ({"name": "A", "new_name": "B"}, "already"),
        ({"name": "A", "new_name": "x" * 64}, "at most"),
        # A member that is not set up here would keep the old name.
        ({"name": "Sp", "new_name": "X", "spotify": True}, OTHER_ID),
    ):
        with pytest.raises(ServiceValidationError, match=message):
            await _call(hass, "rename_group", **data)
    await _call(hass, "rename_group", name="A", new_name="A")
    assert renames.sent == []


# ---- stereo pairs and close zone ---------------------------------------------

# Captured from the Play-Fi app pairing two Loewe mr3 units.
CAPTURED_PAIR_LEFT = (
    "<api><query>13</query><deviceid></deviceid><multichannel>"
    "<name>Familienzimmer$62b60626ca33$62b60626cdae</name><oldname></oldname>"
    "<channel>l</channel></multichannel></api>"
)


def test_multichannel_command_matches_the_capture() -> None:
    args = ("Familienzimmer", "62b60626ca33", "62b60626cdae")
    assert playfi.multichannel_command(
        playfi.QUERY_MULTICHANNEL_ADD, *args, "l"
    ) == CAPTURED_PAIR_LEFT
    assert playfi.multichannel_command(
        playfi.QUERY_MULTICHANNEL_ADD, *args, "r"
    ) == CAPTURED_PAIR_LEFT.replace("<channel>l<", "<channel>r<")
    # Removing sends exactly the same documents with query 14.
    assert playfi.multichannel_command(
        playfi.QUERY_MULTICHANNEL_REMOVE, *args, "l"
    ) == CAPTURED_PAIR_LEFT.replace("<query>13<", "<query>14<")


def test_multichannel_command_escapes_and_validates() -> None:
    doc = playfi.multichannel_command(
        playfi.QUERY_MULTICHANNEL_ADD, "Küche & Bad", "62b600000011", "62b600000012", "l"
    )
    assert "<name>Küche &amp; Bad$62b600000011$62b600000012</name>" in doc
    bad = [
        (playfi.QUERY_MULTICHANNEL_ADD, "A$B", "62b600000011", "62b600000012", "l"),
        (playfi.QUERY_MULTICHANNEL_ADD, " ", "62b600000011", "62b600000012", "l"),
        (playfi.QUERY_MULTICHANNEL_ADD, "Room", "62b600000011", "62b600000012", "c"),
        (playfi.QUERY_MULTICHANNEL_ADD, "Room", "62b600000011", "62b600000011", "l"),
        (playfi.QUERY_MULTICHANNEL_ADD, "Room", "not-an-id", "62b600000012", "l"),
        (playfi.QUERY_GROUP_ADD, "Room", "62b600000011", "62b600000012", "l"),
    ]
    for args in bad:
        with pytest.raises(ValueError):
            playfi.multichannel_command(*args)


def test_close_zone_command_is_bare() -> None:
    assert playfi.close_zone_command() == "<api><query>22</query></api>"
    assert playfi.QUERY_CLOSE_ZONE in playfi.SAFE_QUERIES


@pytest.mark.parametrize(
    ("func", "args", "element"),
    [
        ("async_add_stereo_pair", ("R", LEADER_ID, OTHER_ID, "l"), "add_multichannel"),
        ("async_remove_stereo_pair", ("R", LEADER_ID, OTHER_ID, "l"), "remove_multichannel"),
        ("async_close_zone", (), "stop_redist"),
    ],
)
async def test_client_requires_granted(func, args, element) -> None:
    from custom_components.playfair import playfi_client

    async def reply(result):
        async def send(host, document, **kw):
            return [f"<api><{element}>{result}</{element}></api>"] if result else []
        return send

    with patch.object(playfi_client, "_async_send", await reply("granted")):
        await getattr(playfi_client, func)(HOST, *args)
    for result in ("denied", None):
        with (
            patch.object(playfi_client, "_async_send", await reply(result)),
            pytest.raises(playfi_client.PlayFiError),
        ):
            await getattr(playfi_client, func)(HOST, *args)


def _pair_calls(sent: list) -> list[tuple[str, str, str, str]]:
    """(kind, host, channel, name) of each stereo pair call."""
    return [(kind, host, channel, name) for kind, host, name, _l, _r, channel in sent]


@pytest.fixture
def pair_client():
    """Patch the stereo pair sends; ``fail`` holds (kind, host) pairs to refuse."""
    from custom_components.playfair.playfi_client import PlayFiError

    sent: list = []
    fail: set[tuple[str, str]] = set()

    def make(kind):
        async def send(host, name, left_id, right_id, channel):
            sent.append((kind, host, name, left_id, right_id, channel))
            if (kind, host) in fail:
                raise PlayFiError("speaker replied denied")
        return send

    with (
        patch("custom_components.playfair.media_player.async_add_stereo_pair", make("add")),
        patch(
            "custom_components.playfair.media_player.async_remove_stereo_pair",
            make("remove"),
        ),
    ):
        yield SimpleNamespace(sent=sent, fail=fail)


async def test_create_stereo_pair_routes_channels(
    hass: HomeAssistant, setup, pair_client
) -> None:
    _other_entry(hass)
    await _call(hass, "create_stereo_pair", right=OTHER_ENTITY, name="Familienzimmer")

    assert _pair_calls(pair_client.sent) == [
        ("add", HOST, "l", "Familienzimmer"),
        ("add", OTHER_HOST, "r", "Familienzimmer"),
    ]
    # Both get the same ids, the target (left) first.
    assert {(s[3], s[4]) for s in pair_client.sent} == {(LEADER_ID, OTHER_ID)}


async def test_create_stereo_pair_rolls_back_the_left_speaker(
    hass: HomeAssistant, setup, pair_client
) -> None:
    from homeassistant.exceptions import HomeAssistantError

    _other_entry(hass)
    pair_client.fail.add(("add", OTHER_HOST))
    with pytest.raises(HomeAssistantError, match="refused the stereo pair"):
        await _call(hass, "create_stereo_pair", right=OTHER_ENTITY, name="Room")

    assert _pair_calls(pair_client.sent) == [
        ("add", HOST, "l", "Room"),
        ("add", OTHER_HOST, "r", "Room"),
        ("remove", HOST, "l", "Room"),
    ]


async def test_create_stereo_pair_stops_when_the_left_refuses(
    hass: HomeAssistant, setup, pair_client
) -> None:
    from homeassistant.exceptions import HomeAssistantError

    _other_entry(hass)
    pair_client.fail.add(("add", HOST))
    with pytest.raises(HomeAssistantError):
        await _call(hass, "create_stereo_pair", right=OTHER_ENTITY, name="Room")

    assert _pair_calls(pair_client.sent) == [("add", HOST, "l", "Room")]


async def test_remove_stereo_pair_tries_both_speakers(
    hass: HomeAssistant, setup, pair_client
) -> None:
    from homeassistant.exceptions import HomeAssistantError

    _other_entry(hass)
    await _call(hass, "remove_stereo_pair", right=OTHER_ENTITY, name="Room")
    assert _pair_calls(pair_client.sent) == [
        ("remove", HOST, "l", "Room"),
        ("remove", OTHER_HOST, "r", "Room"),
    ]

    # A refusal on the left still sends to the right, then reports it.
    pair_client.sent.clear()
    pair_client.fail.add(("remove", HOST))
    with pytest.raises(HomeAssistantError, match="failed on"):
        await _call(hass, "remove_stereo_pair", right=OTHER_ENTITY, name="Room")
    assert [host for _k, host, *_ in pair_client.sent] == [HOST, OTHER_HOST]


@pytest.mark.parametrize("service", ["create_stereo_pair", "remove_stereo_pair"])
async def test_stereo_pair_validation(
    hass: HomeAssistant, setup, pair_client, service
) -> None:
    _other_entry(hass)
    with pytest.raises(ServiceValidationError, match="two speakers"):
        await _call(hass, service, right=ENTITY_ID, name="Room")
    with pytest.raises(ServiceValidationError, match=r"\$"):
        await _call(hass, service, right=OTHER_ENTITY, name="A$B")
    with pytest.raises(ServiceValidationError, match="not a loaded Play-Fi speaker"):
        await _call(hass, service, right="media_player.someone_else", name="Room")
    assert pair_client.sent == []


async def test_close_zone_sends_22_to_each_target(hass: HomeAssistant, setup) -> None:
    from custom_components.playfair import playfi_client

    # Home Assistant calls the entity method once per target; the fakes for
    # other speakers have no entity, so this checks the one real speaker.
    hosts: list[str] = []
    documents: list[str] = []

    async def send(host, document, **kw):
        hosts.append(host)
        documents.append(document)
        return ["<api><stop_redist>granted</stop_redist></api>"]

    with patch.object(playfi_client, "_async_send", send):
        await hass.services.async_call(
            DOMAIN, "close_zone", {"entity_id": [ENTITY_ID]}, blocking=True
        )
    assert hosts == [HOST]
    assert documents == ["<api><query>22</query></api>"]
