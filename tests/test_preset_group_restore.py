"""Preset group restore (queries 32/56/31) and member now-playing mirroring.

Query 66 starts a preset on the addressed speaker only; the stored
``linkeddeviceids`` are metadata. After the play command the integration links
those speakers itself and mirrors the leader's now-playing on the members.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.media_player import (
    ATTR_MEDIA_ARTIST,
    ATTR_MEDIA_TITLE,
    MediaPlayerEntityFeature,
)
from homeassistant.const import CONF_HOST, STATE_PAUSED, STATE_PLAYING
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair import playfi
from custom_components.playfair.const import DOMAIN
from custom_components.playfair.playfi import PlayFiState, Preset
from custom_components.playfair.playfi_client import PlayFiError

from .conftest import (
    CAST_UUID,
    ENTITY_ID,
    HOST,
    UDN,
    FakePlayFiListener,
    FakeSpeaker,
)
from .test_groups import _other_entry

MP = "custom_components.playfair.media_player"
LEADER_ID = "0a1b2c3d4e5f"
OTHER_ENTITY = "media_player.kitchen"
OTHER_HOST = "192.0.2.20"
OTHER_UDN = "uuid:3d62cbc4-32f8-4fbc-8618-62b600000012"
OTHER_ID = "62b600000012"

LINKED = Preset(
    slot=1,
    position=1,
    title="Morning",
    service="spotify_media",
    shuffle=True,
    repeat=False,
    linked_device_ids=(OTHER_ID, LEADER_ID),
)


@pytest.fixture
async def setup(hass: HomeAssistant, speaker, cast, playfi_control):
    playfi_control.presets = [LINKED]
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def two_speakers(
    hass: HomeAssistant, speaker, cast, playfi_control, aioclient_mock
):
    """The main speaker and a second, real Playfair entry on OTHER_HOST."""
    playfi_control.presets = [LINKED]
    FakeSpeaker(
        aioclient_mock,
        host=OTHER_HOST,
        udn=OTHER_UDN,
        name="Kitchen",
        mac="60:B6:06:00:00:02",
    )
    entries = {}
    for host, udn, uuid in (
        (HOST, UDN, CAST_UUID),
        (OTHER_HOST, OTHER_UDN, "00000000-0000-4000-8000-000000000002"),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=udn,
            data={CONF_HOST: host, "udn": udn, "cast_uuid": uuid},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entries[host] = entry
    return entries


async def _play(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": ENTITY_ID,
            "media_content_type": "preset",
            "media_content_id": "1",
        },
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def _run_restore(
    hass: HomeAssistant,
    preset: Preset,
    *,
    link: object | None = None,
    volume: object | None = None,
    transport: object | None = None,
) -> None:
    """Run the restore with no settle wait and a session already reported.

    The three Play-Fi commands are stubbed unless a test passes its own.
    """
    entity = hass.data["media_player"].get_entity(ENTITY_ID)
    with (
        patch(f"{MP}.PRESET_GROUP_SETTLE", 0),
        patch.object(entity, "_wait_for_preset_session", return_value=True),
        patch(f"{MP}.async_remote_link", link or AsyncMock()),
        patch(f"{MP}.async_send_volume", volume or AsyncMock()),
        patch(f"{MP}.async_send_transport", transport or AsyncMock()),
    ):
        await entity._restore_preset_group(HOST, preset)


async def test_play_preset_links_stored_members(
    hass: HomeAssistant, setup, playfi_control
) -> None:
    _other_entry(hass)
    calls: list[tuple] = []

    async def link(host, device_id):
        calls.append(("link", host, device_id))

    async def volume(host, device_id, level, internal):
        calls.append(("volume", host, device_id))

    async def transport(host, code):
        calls.append(("transport", host, code))

    with (
        patch(f"{MP}.async_remote_link", link),
        patch(f"{MP}.async_send_volume", volume),
        patch(f"{MP}.async_send_transport", transport),
        patch(f"{MP}.PRESET_GROUP_SETTLE", 0),
    ):
        await _play(hass)

    # The speaker itself is not linked; shuffle on and repeat off follow.
    assert ("link", HOST, OTHER_ID) in calls
    assert all(c[2] != LEADER_ID for c in calls if c[0] == "link")
    assert ("transport", HOST, playfi.TRANSPORT_SHUFFLE_ON) in calls
    assert ("transport", HOST, playfi.TRANSPORT_REPEAT_OFF) in calls


async def test_preset_volume_goes_to_the_member_itself(
    hass: HomeAssistant, setup,
) -> None:
    _other_entry(hass)
    sent: list[tuple] = []

    async def volume(host, device_id, level, internal):
        sent.append((host, device_id, level))

    FakePlayFiListener.instance.push(PlayFiState(volume=31, pstate=0))
    await hass.async_block_till_done()

    await _run_restore(hass, LINKED, volume=volume)

    # Query 56 is verified self-targeted: the member's host and its own id.
    assert sent == [(OTHER_HOST, OTHER_ID, 31)]


async def test_preset_restore_skips_a_busy_member(
    hass: HomeAssistant, setup,
) -> None:
    other = _other_entry(hass)
    other.runtime_data.coordinator.data.playfi = PlayFiState(
        device_id=OTHER_ID, paired="192.0.2.64"
    )
    linked: list[str] = []

    async def link(host, device_id):
        linked.append(device_id)

    await _run_restore(hass, LINKED, link=link)

    # A member that holds its own session is not taken over.
    assert linked == []


async def test_preset_restore_skips_a_member_of_another_leader(
    hass: HomeAssistant, setup,
) -> None:
    other = _other_entry(hass)
    other.runtime_data.coordinator.data.playfi = PlayFiState(
        device_id=OTHER_ID, linked="62b6000000ff"
    )
    linked: list[str] = []

    async def link(host, device_id):
        linked.append(device_id)

    await _run_restore(hass, LINKED, link=link)

    assert linked == []


async def test_preset_restore_survives_a_denied_link(
    hass: HomeAssistant, setup,
) -> None:
    _other_entry(hass)
    sent: list[int] = []

    async def denied(host, device_id):
        raise PlayFiError("speaker replied denied")

    async def transport(host, code):
        sent.append(code)

    await _run_restore(hass, LINKED, link=denied, transport=transport)

    # A failed link does not stop the shuffle/repeat restore.
    assert sent == [playfi.TRANSPORT_SHUFFLE_ON, playfi.TRANSPORT_REPEAT_OFF]


async def test_preset_without_links_or_play_mode_does_nothing(
    hass: HomeAssistant, setup,
) -> None:
    plain = Preset(slot=1, position=1, title="Morning")
    link, transport = AsyncMock(), AsyncMock()
    await _run_restore(hass, plain, link=link, transport=transport)
    link.assert_not_called()
    transport.assert_not_called()


def _leader(
    track: str = "Song",
    pstate: int = playfi.PSTATE_PLAYING,
    image_url: str = "https://i.scdn.co/image/abc",
    controls: dict[str, bool] | None = None,
    selected: dict[str, bool] | None = None,
) -> PlayFiState:
    return PlayFiState(
        ip_address=HOST,
        source=playfi.PLAYFI_SPOTIFY,
        pstate=pstate,
        artist="Band",
        album="Album",
        track=track,
        image_url=image_url,
        controls=controls
        or {
            "PLAY_PAUSE": True,
            "NEXT": True,
            "PREVIOUS": True,
            "SHUFFLE": True,
            "REPEAT": True,
        },
        selected=selected or {},
        metadata_reported=True,
    )


def _member(linked: str | None = LEADER_ID) -> PlayFiState:
    """A member's announce: the leader's id, no track data."""
    return PlayFiState(device_id=OTHER_ID, linked=linked, pstate=0)


async def _push_member(hass: HomeAssistant, **changes) -> None:
    FakePlayFiListener.by_host[OTHER_HOST].push(_member(**changes))
    await hass.async_block_till_done()


async def test_member_shows_the_leaders_now_playing(
    hass: HomeAssistant, two_speakers
) -> None:
    FakePlayFiListener.by_host[HOST].push(_leader())
    await hass.async_block_till_done()
    await _push_member(hass)

    state = hass.states.get(OTHER_ENTITY)
    assert state.state == STATE_PLAYING
    assert state.attributes[ATTR_MEDIA_TITLE] == "Song"
    assert state.attributes[ATTR_MEDIA_ARTIST] == "Band"


async def test_member_follows_the_leaders_pause(
    hass: HomeAssistant, two_speakers
) -> None:
    FakePlayFiListener.by_host[HOST].push(_leader(pstate=playfi.PSTATE_PAUSED))
    await hass.async_block_till_done()
    await _push_member(hass)

    assert hass.states.get(OTHER_ENTITY).state == STATE_PAUSED


async def test_member_ignores_a_silent_leader(
    hass: HomeAssistant, two_speakers
) -> None:
    """A leader that went quiet keeps its last announce; the member drops it."""
    FakePlayFiListener.by_host[HOST].push(_leader())
    await hass.async_block_till_done()
    two_speakers[HOST].runtime_data.coordinator.playfi_seen = time.monotonic() - 3600
    await _push_member(hass)

    assert ATTR_MEDIA_TITLE not in hass.states.get(OTHER_ENTITY).attributes


async def test_alone_speaker_keeps_its_own_now_playing(
    hass: HomeAssistant, two_speakers
) -> None:
    FakePlayFiListener.by_host[HOST].push(_leader())
    await hass.async_block_till_done()
    await _push_member(hass, linked=None)

    assert ATTR_MEDIA_TITLE not in hass.states.get(OTHER_ENTITY).attributes


async def test_member_volume_goes_through_query_56(
    hass: HomeAssistant, two_speakers
) -> None:
    """A member's UPnP volume is per-session; query 56 is the verified route."""
    FakePlayFiListener.by_host[OTHER_HOST].push(_member())
    await hass.async_block_till_done()
    sent: list[tuple] = []

    async def volume(host, device_id, level, internal):
        sent.append((host, device_id, level, internal))

    entity = hass.data["media_player"].get_entity(OTHER_ENTITY)
    # Cast is the master volume and is tried first; here it does not take it.
    entity._rt.cast.async_set_volume.return_value = False
    with patch(f"{MP}.async_send_volume", volume):
        await entity.async_set_volume_level(0.4)

    assert sent == [(OTHER_HOST, OTHER_ID, 40, 40)]


async def test_member_volume_falls_back_to_upnp(
    hass: HomeAssistant, two_speakers, speaker
) -> None:
    FakePlayFiListener.by_host[OTHER_HOST].push(_member())
    await hass.async_block_till_done()

    async def denied(host, device_id, level, internal):
        raise PlayFiError("speaker replied denied")

    other = two_speakers[OTHER_HOST].runtime_data.speaker
    entity = hass.data["media_player"].get_entity(OTHER_ENTITY)
    entity._rt.cast.async_set_volume.return_value = False
    with (
        patch(f"{MP}.async_send_volume", denied),
        patch.object(other, "async_set_volume") as upnp,
    ):
        await entity.async_set_volume_level(0.4)
    upnp.assert_awaited_once_with(40)


async def test_member_cover_comes_from_the_leader(
    hass: HomeAssistant, two_speakers, aioclient_mock
) -> None:
    """The guarded fetch trusts only the speaker's own host; a member's cover
    lives on the leader, so the leader's client fetches it."""
    aioclient_mock.get(
        f"http://{HOST}:8081/images/a.jpg",
        content=b"jpeg",
        headers={"Content-Type": "image/jpeg"},
    )
    FakePlayFiListener.by_host[HOST].push(_leader(image_url="/images/a.jpg"))
    await hass.async_block_till_done()
    await _push_member(hass)

    entity = hass.data["media_player"].get_entity(OTHER_ENTITY)
    assert entity.media_image_url == f"http://{HOST}:8081/images/a.jpg"
    assert await entity.async_get_media_image() == (b"jpeg", "image/jpeg")


async def test_preset_volume_unwraps_a_muted_leader(
    hass: HomeAssistant, setup
) -> None:
    """255 is the mute sentinel; the member gets the level, not the mute."""
    _other_entry(hass)
    sent: list[int] = []

    async def volume(host, device_id, level, internal):
        sent.append(level)

    FakePlayFiListener.instance.push(
        PlayFiState(volume=playfi.VOLUME_MUTE, volume_internal=17, pstate=0)
    )
    await hass.async_block_till_done()

    await _run_restore(hass, LINKED, volume=volume)
    assert sent == [17]


async def test_transport_toggles_are_paced(hass: HomeAssistant, setup) -> None:
    """The speaker denies the second of two back-to-back q31 commands, so the
    shuffle and repeat restore must not be sent in the same instant."""
    _other_entry(hass)
    sent: list[float] = []

    async def transport(host, code):
        sent.append(time.monotonic())

    with patch(f"{MP}.PRESET_TRANSPORT_GAP", 0.2):
        await _run_restore(hass, LINKED, transport=transport)

    assert len(sent) == 2
    assert sent[1] - sent[0] >= 0.2


# ---- member transport --------------------------------------------------------
#
# A live-group member refuses play, next and previous (denied) and accepts
# pause without acting on it, because the session belongs to the leader. The
# commands are routed to the leader, which controls the whole group.


async def _member_playing(hass: HomeAssistant) -> None:
    """A leader playing Spotify with the other speaker linked to it."""
    FakePlayFiListener.by_host[HOST].push(_leader())
    await hass.async_block_till_done()
    await _push_member(hass)


@pytest.mark.parametrize(
    ("service", "code"),
    [
        ("media_play", playfi.TRANSPORT_PLAY),
        ("media_pause", playfi.TRANSPORT_PAUSE),
        ("media_next_track", playfi.TRANSPORT_NEXT),
        ("media_previous_track", playfi.TRANSPORT_PREVIOUS),
    ],
)
async def test_member_transport_goes_to_the_leader(
    hass: HomeAssistant, two_speakers, service: str, code: int
) -> None:
    await _member_playing(hass)
    sent: list[tuple[str, int]] = []

    async def transport(host, transport_code):
        sent.append((host, transport_code))

    with patch(f"{MP}.async_send_transport", transport):
        await hass.services.async_call(
            "media_player", service, {"entity_id": OTHER_ENTITY}, blocking=True
        )

    # The leader's host, not the member's: the member denies these.
    assert sent == [(HOST, code)]


async def test_member_shuffle_and_repeat_go_to_the_leader(
    hass: HomeAssistant, two_speakers
) -> None:
    await _member_playing(hass)
    sent: list[tuple[str, int]] = []

    async def transport(host, code):
        sent.append((host, code))

    with patch(f"{MP}.async_send_transport", transport):
        await hass.services.async_call(
            "media_player", "shuffle_set",
            {"entity_id": OTHER_ENTITY, "shuffle": True}, blocking=True,
        )
        await hass.services.async_call(
            "media_player", "repeat_set",
            {"entity_id": OTHER_ENTITY, "repeat": "off"}, blocking=True,
        )

    assert sent == [
        (HOST, playfi.TRANSPORT_SHUFFLE_ON),
        (HOST, playfi.TRANSPORT_REPEAT_OFF),
    ]


async def test_member_exposes_the_leaders_transport_features(
    hass: HomeAssistant, two_speakers
) -> None:
    """The member's own announce has no controls; the leader's do."""
    await _member_playing(hass)
    features = hass.states.get(OTHER_ENTITY).attributes["supported_features"]
    assert features & MediaPlayerEntityFeature.PLAY
    assert features & MediaPlayerEntityFeature.PAUSE
    assert features & MediaPlayerEntityFeature.NEXT_TRACK
    assert features & MediaPlayerEntityFeature.PREVIOUS_TRACK


async def test_member_shuffle_state_follows_the_leader(
    hass: HomeAssistant, two_speakers
) -> None:
    FakePlayFiListener.by_host[HOST].push(
        _leader(controls={"SHUFFLE": True, "REPEAT": True},
                selected={"SHUFFLE": True, "REPEAT": False})
    )
    await hass.async_block_till_done()
    await _push_member(hass)

    attrs = hass.states.get(OTHER_ENTITY).attributes
    assert attrs["shuffle"] is True
    assert attrs["repeat"] == "off"


async def test_leader_transport_stays_on_the_leader(
    hass: HomeAssistant, two_speakers
) -> None:
    """A leader is not a member, so its own host is used."""
    FakePlayFiListener.by_host[HOST].push(_leader())
    await hass.async_block_till_done()
    sent: list[tuple[str, int]] = []

    async def transport(host, code):
        sent.append((host, code))

    with patch(f"{MP}.async_send_transport", transport):
        await hass.services.async_call(
            "media_player", "media_pause", {"entity_id": ENTITY_ID}, blocking=True
        )
    assert sent == [(HOST, playfi.TRANSPORT_PAUSE)]


async def test_member_pause_calls_off_the_leaders_preset_followup(
    hass: HomeAssistant, two_speakers
) -> None:
    await _member_playing(hass)
    leader = two_speakers[HOST].runtime_data
    before = leader.preset_generation

    with patch(f"{MP}.async_send_transport", new=AsyncMock()):
        await hass.services.async_call(
            "media_player", "media_pause", {"entity_id": OTHER_ENTITY}, blocking=True
        )

    assert leader.preset_generation > before
