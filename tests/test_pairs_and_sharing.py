"""Stereo pair player, line-in sharing and the group volume numbers."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.playfair import playfi, playfi_client
from custom_components.playfair.const import DOMAIN
from custom_components.playfair.playfi import PlayFiState, PlayFiStereoPair
from custom_components.playfair.playfi_client import PlayFiDenied

from .conftest import ENTITY_ID, HOST, FakePlayFiListener, find_device
from .test_preset_group_restore import (
    LEADER_ID,
    OTHER_ENTITY,
    OTHER_HOST,
    OTHER_ID,
    two_speakers,  # noqa: F401  (fixture)
)

MP = "custom_components.playfair.media_player"
PAIR_ID = "media_player.living"
LEFT = PlayFiStereoPair("Living", LEADER_ID, OTHER_ID, "l")
RIGHT = PlayFiStereoPair("Living", LEADER_ID, OTHER_ID, "r")
SHARE = "number.loewe_klang_mr3_group_volume_share"
OTHER_SHARE = "number.kitchen_group_volume_share"
GROUP_VOLUME = "number.loewe_klang_mr3_group_volume"


async def _push(hass: HomeAssistant, host: str, **state) -> None:
    device_id = LEADER_ID if host == HOST else OTHER_ID
    FakePlayFiListener.by_host[host].push(PlayFiState(device_id=device_id, **state))
    await hass.async_block_till_done()


async def _paired(hass: HomeAssistant, left=LEFT, right=RIGHT, **state) -> None:
    await _push(hass, HOST, stereo_pair=left, volume=20, **state)
    await _push(hass, OTHER_HOST, stereo_pair=right, volume=20)


async def _call(hass: HomeAssistant, service: str, entity=ENTITY_ID, **data) -> None:
    domain = "media_player" if service.startswith("volume") else DOMAIN
    await hass.services.async_call(
        domain, service, {"entity_id": entity, **data}, blocking=True
    )


# ---- documents and parsing ---------------------------------------------------


def _announce(multichannel: str) -> PlayFiState:
    return playfi.parse_announce(
        "<api><phoruslink><event><payload><deviceid>x</deviceid>"
        f"{multichannel}</payload></event></phoruslink></api>"
    )


def test_parse_stereo_pair() -> None:
    def block(name: str, channel: str) -> str:
        return (
            f"<multichannel><name>{name}</name><channel>{channel}</channel></multichannel>"
        )

    full = f"Living${LEADER_ID.upper()}${OTHER_ID}"
    assert _announce(block(full, "l")).stereo_pair == LEFT
    for other in (
        "",
        "<multichannel><name></name><channel></channel></multichannel>",
        block("Living", "l"),
        block(full, "rl"),
        block(f"{full}$62b600000013", "l"),
    ):
        assert _announce(other).stereo_pair is None


def test_documents() -> None:
    assert playfi.rename_pair_command(LEFT, " New ") == (
        f"<api><query>15</query><deviceid>{LEADER_ID}</deviceid><multichannel>"
        f"<name>New${LEADER_ID}${OTHER_ID}</name>"
        f"<oldname>Living${LEADER_ID}${OTHER_ID}</oldname>"
        "<channel>l</channel></multichannel></api>"
    )
    with pytest.raises(ValueError):
        playfi.rename_pair_command(LEFT, "A$B")
    assert playfi.swap_pair_command(OTHER_ID) == (
        f"<api><query>40</query><deviceid>{OTHER_ID}</deviceid><multichannel>"
        "<name></name><oldname></oldname><channel></channel></multichannel></api>"
    )
    assert playfi.headfi_command(39, LEADER_ID, "AUX") == (
        f"<api><query>39</query><headfi><deviceid>{LEADER_ID}</deviceid>"
        "<input>AUX</input><headphoneonly>0</headphoneonly></headfi></api>"
    )
    assert playfi.stop_sharing_command().startswith(
        "<api><query>3</query><source>remoteclose</source>"
    )
    with pytest.raises(ValueError):
        playfi.headfi_command(37, LEADER_ID)


async def test_refused_group_is_reported() -> None:
    """The reply is named after the command, not after the request."""
    document = playfi.group_command(playfi.QUERY_GROUP_ADD, LEADER_ID, "G")
    element = playfi.group_reply_element(document)
    reply = AsyncMock(return_value=[f"<api><{element}>denied-full</{element}></api>"])
    with (
        patch.object(playfi_client, "_async_send", reply),
        pytest.raises(PlayFiDenied, match="denied-full"),
    ):
        await playfi_client.async_send_group(HOST, document, element)


# ---- pair player -------------------------------------------------------------


async def test_pair_player_follows_the_left_speaker(
    hass: HomeAssistant, two_speakers  # noqa: F811
) -> None:
    assert hass.states.get(PAIR_ID) is None
    await _paired(
        hass, pstate=1, source="spotify_media", artist="A", track="T",
        metadata_reported=True,
    )
    state = hass.states.get(PAIR_ID)
    assert state.state == "playing"
    assert state.attributes["media_title"] == "T"
    assert state.attributes["volume_level"] == 0.2
    assert state.attributes["left_speaker"] == ENTITY_ID
    assert state.attributes["right_speaker"] == OTHER_ENTITY

    with patch(f"{MP}.async_send_transport", AsyncMock()) as send:
        await hass.services.async_call(
            "media_player", "media_pause", {"entity_id": PAIR_ID}, blocking=True
        )
    send.assert_awaited_once_with(HOST, playfi.TRANSPORT_PAUSE)


async def test_pair_survives_swap_and_rename(
    hass: HomeAssistant, two_speakers  # noqa: F811
) -> None:
    await _paired(hass)
    await _paired(
        hass,
        PlayFiStereoPair("Lounge", OTHER_ID, LEADER_ID, "r"),
        PlayFiStereoPair("Lounge", OTHER_ID, LEADER_ID, "l"),
    )
    state = hass.states.get(PAIR_ID)
    assert state.attributes["left_speaker"] == OTHER_ENTITY
    device = find_device(hass, f"pair_{LEADER_ID}_{OTHER_ID}")
    assert device.name == "Lounge"


async def test_pair_player_is_removed_after_a_split(
    hass: HomeAssistant, two_speakers  # noqa: F811
) -> None:
    await _paired(hass)
    await _push(hass, HOST, volume=20)
    assert hass.states.get(PAIR_ID) is not None
    # Back within the grace period: one frame without the pair is no split.
    await _paired(hass)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert hass.states.get(PAIR_ID) is not None

    await _push(hass, HOST, volume=20)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=62))
    await hass.async_block_till_done()
    assert hass.states.get(PAIR_ID) is None


async def test_pair_volume_sets_both(
    hass: HomeAssistant, two_speakers, playfi_control  # noqa: F811
) -> None:
    await _paired(hass)
    for entry in two_speakers.values():
        entry.runtime_data.cast.async_set_volume.return_value = False
    await _call(hass, "volume_set", PAIR_ID, volume_level=0.3)
    assert playfi_control.volumes == [(HOST, 30), (OTHER_HOST, 30)]

    # The right speaker fails: the left goes back to where it was.
    playfi_control.volumes.clear()
    right = two_speakers[OTHER_HOST].runtime_data.player
    with (
        patch.object(
            right, "async_set_volume_level", AsyncMock(side_effect=HomeAssistantError("no"))
        ),
        pytest.raises(HomeAssistantError),
    ):
        await _call(hass, "volume_set", PAIR_ID, volume_level=0.4)
    assert playfi_control.volumes == [(HOST, 40), (HOST, 20)]


async def test_pair_actions(hass: HomeAssistant, two_speakers) -> None:  # noqa: F811
    with pytest.raises(ServiceValidationError, match="does not report"):
        await _call(hass, "swap_stereo_pair")
    await _paired(hass)
    with patch(f"{MP}.async_rename_stereo_pair", AsyncMock()) as rename:
        # From the right speaker too: the document goes to the left one.
        await _call(hass, "rename_stereo_pair", OTHER_ENTITY, name="New")
    assert rename.await_args.args[0] == HOST
    with patch(f"{MP}.async_swap_stereo_pair", AsyncMock()) as swap:
        await _call(hass, "swap_stereo_pair", PAIR_ID)
    assert [c.args for c in swap.await_args_list] == [
        (HOST, LEADER_ID), (OTHER_HOST, OTHER_ID),
    ]
    with patch(f"{MP}.async_remove_stereo_pair", AsyncMock()) as remove:
        await _call(hass, "remove_stereo_pair", PAIR_ID)
    assert [c.args for c in remove.await_args_list] == [
        (HOST, "Living", LEADER_ID, OTHER_ID, "l"),
        (OTHER_HOST, "Living", LEADER_ID, OTHER_ID, "r"),
    ]
    with pytest.raises(ServiceValidationError, match="one of its speakers"):
        await _call(hass, "share_input", PAIR_ID, members=[OTHER_ENTITY])


async def test_failed_swap_is_undone(
    hass: HomeAssistant, two_speakers  # noqa: F811
) -> None:
    await _paired(hass)
    sent: list[str] = []

    async def swap(host, device_id):
        sent.append(host)
        if host == OTHER_HOST:
            raise PlayFiDenied("denied")

    with (
        patch(f"{MP}.async_swap_stereo_pair", swap),
        pytest.raises(HomeAssistantError, match="refused to swap"),
    ):
        await _call(hass, "swap_stereo_pair")
    assert sent == [HOST, OTHER_HOST, HOST]


# ---- line-in sharing ---------------------------------------------------------


@pytest.fixture
def share():
    """Record what a share sends; ``errors`` holds what to raise, in order."""
    log: list[tuple] = []
    errors: dict[str, list] = {"open": [], "add": []}

    async def opened(host, device_id, source):
        log.append(("open", host, device_id, source))
        if errors["open"]:
            raise errors["open"].pop(0)

    async def added(host, device_id):
        log.append(("add", host, device_id))
        if errors["add"]:
            raise errors["add"].pop(0)

    async def stopped(host):
        log.append(("stop", host))

    with (
        patch(f"{MP}.async_open_input", opened),
        patch(f"{MP}.async_add_to_share", added),
        patch(f"{MP}.async_stop_sharing", stopped),
        patch(f"{MP}.SHARE_CLEANUP_RETRY", 0),
    ):
        yield log, errors


STARTED = [
    ("open", HOST, LEADER_ID, "AUX"),
    ("add", HOST, OTHER_ID),
    ("add", HOST, LEADER_ID),
]


async def test_share_and_stop(
    hass: HomeAssistant, two_speakers, share  # noqa: F811
) -> None:
    log, _ = share
    await _call(hass, "share_input", members=[OTHER_ENTITY])
    assert log == STARTED
    await _call(hass, "stop_sharing")
    assert log[-1] == ("stop", HOST)


async def test_sharing_again_ends_the_running_share(
    hass: HomeAssistant, two_speakers, share  # noqa: F811
) -> None:
    log, errors = share
    await _push(hass, HOST, pstate=1, paired="0.0.0.0")
    # As seen live: 39 is granted during the cleanup, and 34 is refused.
    errors["open"] = [PlayFiDenied("denied-cleanup")]
    errors["add"] = [PlayFiDenied("denied-cleanup")]
    await _call(hass, "share_input", members=[OTHER_ENTITY])
    assert log == [("stop", HOST), STARTED[0], *STARTED[:2], *STARTED]


async def test_unjoin_and_join_change_the_share(
    hass: HomeAssistant, two_speakers, share  # noqa: F811
) -> None:
    log, _ = share
    await _push(hass, HOST, pstate=1, paired="888.888.888.888")
    await hass.services.async_call(
        "media_player", "join",
        {"entity_id": ENTITY_ID, "group_members": [OTHER_ENTITY]}, blocking=True,
    )
    assert log == [("stop", HOST), *STARTED]
    log.clear()
    await _push(hass, OTHER_HOST, pstate=0, paired=HOST)
    await hass.services.async_call(
        "media_player", "unjoin", {"entity_id": OTHER_ENTITY}, blocking=True
    )
    assert log == [("stop", HOST)]


async def test_failed_share_is_ended(
    hass: HomeAssistant, two_speakers, share  # noqa: F811
) -> None:
    log, errors = share
    errors["add"] = [PlayFiDenied("denied")]
    with pytest.raises(HomeAssistantError, match="did not share AUX"):
        await _call(hass, "share_input", members=[OTHER_ENTITY])
    assert log[-1] == ("stop", HOST)


async def test_share_validation(
    hass: HomeAssistant, two_speakers, share  # noqa: F811
) -> None:
    with pytest.raises(ServiceValidationError, match="at least one other"):
        await _call(hass, "share_input", members=[ENTITY_ID])
    await _push(hass, HOST, linked=OTHER_ID)
    with pytest.raises(ServiceValidationError, match="follows another"):
        await _call(hass, "share_input", members=[OTHER_ENTITY])
    assert share[0] == []


async def test_share_is_a_live_group(
    hass: HomeAssistant, two_speakers  # noqa: F811
) -> None:
    """As a Loewe mr3 and mr1 broadcast it: stale track, and the source's IP."""
    source = playfi.parse_announce(
        f"<api><phoruslink><event><payload><deviceid>{LEADER_ID}</deviceid>"
        "<extin>AUX</extin><metadata><trackname>Old</trackname>"
        "<msource>spotify_media</msource></metadata><paired>888.888.888.888</paired>"
        "<linked></linked><pstate>1</pstate><volume>17</volume></payload></event>"
        "</phoruslink></api>"
    )
    FakePlayFiListener.by_host[HOST].push(source)
    await _push(hass, OTHER_HOST, pstate=0, paired=HOST, volume=25)
    state = hass.states.get(ENTITY_ID)
    assert state.state == "playing"
    assert state.attributes["source"] == "Line in"
    assert state.attributes.get("media_title") != "Old"
    member = hass.states.get(OTHER_ENTITY)
    assert member.attributes["group_members"] == [ENTITY_ID, OTHER_ENTITY]
    assert member.state == "playing"
    assert member.attributes["source"] == "Line in"
    await _tick(hass)
    assert hass.states.get(GROUP_VOLUME).state == "17"


# ---- group volume ------------------------------------------------------------


async def _tick(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()


async def _number(hass: HomeAssistant, entity: str, value: int) -> None:
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity, "value": value}, blocking=True
    )


async def test_group_volume_keeps_the_shares(
    hass: HomeAssistant, two_speakers  # noqa: F811
) -> None:
    sent: dict[str, float] = {}
    for host, entry in two_speakers.items():
        async def set_volume(volume, host=host):
            sent[host] = volume

        entry.runtime_data.player.async_set_volume_level = set_volume

    await _push(hass, HOST, volume=20, pstate=1)
    # No group: a share is only stored.
    await _number(hass, OTHER_SHARE, 50)
    assert sent == {}
    assert hass.states.get(GROUP_VOLUME).state == STATE_UNAVAILABLE

    await _push(hass, OTHER_HOST, volume=10, linked=LEADER_ID)
    await _tick(hass)
    assert hass.states.get(GROUP_VOLUME).state == "20"
    await _number(hass, GROUP_VOLUME, 30)
    assert sent == {HOST: 0.3, OTHER_HOST: 0.15}

    # In a group, a new share moves only its own speaker.
    sent.clear()
    await _number(hass, OTHER_SHARE, 80)
    assert sent == {OTHER_HOST: 0.16}
    sent.clear()
    await _number(hass, SHARE, 50)
    assert sent == {HOST: 0.1}
