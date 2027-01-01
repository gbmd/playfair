"""Speakers that go off and on within a live group, the leader included.

Three simulated speakers (Desk, Kitchen, Hall) answer commands the way the real
ones do: a link ends with the leader's volume, 0 if the leader is silent, and a
group ends with its leader's session. Desk leads, playing Spotify.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from custom_components.playfair import playfi, standby
from custom_components.playfair.const import DOMAIN
from custom_components.playfair.playfi import PlayFiState, Preset
from custom_components.playfair.playfi_client import PlayFiError

from .conftest import ENTITY_ID as DESK
from .conftest import HOST, UDN, FakePlayFiListener, FakeSpeaker

MP = "custom_components.playfair.media_player"
KITCHEN = "media_player.kitchen"
HALL = "media_player.hall"
GROUP_VOLUME = "number.loewe_klang_mr3_group_volume"
SPOTIFY = {
    "source": playfi.PLAYFI_SPOTIFY,
    "paired": "666.666.666.666",
    "track": "Song",
    "artist": "Band",
    "metadata_reported": True,
}
SPEAKERS = {
    DESK: (HOST, UDN, "Loewe klang mr3"),
    KITCHEN: ("192.0.2.20", "3d62cbc4-32f8-4fbc-8618-62b600000012", "Kitchen"),
    HALL: ("192.0.2.21", "3d62cbc4-32f8-4fbc-8618-62b600000013", "Hall"),
}


class Home:
    """The simulated speakers; each command is logged and broadcast."""

    def __init__(self, hass: HomeAssistant, freezer, user_id: str) -> None:
        self.user_id = user_id
        self.hass = hass
        self.freezer = freezer
        self.entries: dict[str, MockConfigEntry] = {}
        self.air: dict[str, PlayFiState] = {}
        self.log: list[tuple] = []
        self.refuse: set[str] = set()
        # Commands still work, but the broadcasts do not show them yet.
        self.delayed = False

    def entity(self, key: str) -> str:
        """The entity of a host or a Play-Fi id."""
        return next(
            e for e, (host, udn, _) in SPEAKERS.items()
            if key in (host, playfi.playfi_id(udn))
        )

    def rt(self, entity: str):
        return self.entries[entity].runtime_data

    def answer(self, entity: str, **changes) -> None:
        """What a command changes on the speaker."""
        self.air[entity] = replace(self.air[entity], **changes)
        if not self.delayed:
            FakePlayFiListener.by_host[SPEAKERS[entity][0]].push(self.air[entity])

    async def say(self, entity: str, **changes) -> None:
        """A change on the speaker itself, such as its buttons."""
        self.answer(entity, **changes)
        await self.hass.async_block_till_done()

    async def catch_up(self) -> None:
        self.delayed = False
        for entity in SPEAKERS:
            await self.say(entity)

    async def wait(self, seconds: float) -> None:
        """Let time pass, with every speaker broadcasting meanwhile."""
        while seconds > 0:
            self.freezer.tick(step := min(seconds, 5))
            seconds -= step
            if not self.delayed:
                for entity, state in self.air.items():
                    FakePlayFiListener.by_host[SPEAKERS[entity][0]].push(state)
            async_fire_time_changed(self.hass, dt_util.utcnow())
            await self.hass.async_block_till_done()
            await self.hass.async_block_till_done(wait_background_tasks=True)

    async def call(self, service: str, entity: str | list[str], **data) -> None:
        domain = "number" if service == "set_value" else "media_player"
        await self.hass.services.async_call(
            domain, service, {"entity_id": entity, **data}, blocking=True,
            context=Context(user_id=self.user_id),
        )
        await self.hass.async_block_till_done(wait_background_tasks=True)

    async def group(self, *members: str) -> None:
        """Desk plays, the others follow, and everyone has settled."""
        await self.say(DESK, pstate=playfi.PSTATE_PLAYING, **SPOTIFY)
        for member in members:
            await self.say(member, linked=playfi.playfi_id(UDN))
        await self.wait(20)
        self.log.clear()

    # What the speakers do with a command.
    async def set_volume(self, entity: str, level: int) -> None:
        if "volume" in self.refuse:
            raise PlayFiError("no reply")
        self.log.append(("volume", entity, level))
        self.answer(entity, volume=level)

    async def link(self, host: str, device_id: str) -> None:
        leader, member = self.entity(host), self.entity(device_id)
        self.log.append(("link", leader, member))
        self.answer(
            member, linked=playfi.playfi_id(SPEAKERS[leader][1]),
            volume=self.air[leader].volume,
        )

    async def unlink(self, host: str, device_id: str) -> None:
        member = self.entity(device_id)
        self.log.append(("unlink", self.entity(host), member))
        self.answer(member, linked=None)

    async def transport(self, host: str, code: int) -> None:
        if "transport" in self.refuse:
            raise PlayFiError("denied")
        entity = self.entity(host)
        name = {playfi.TRANSPORT_PAUSE: "pause", playfi.TRANSPORT_PLAY: "play"}[code]
        self.log.append((name, entity))
        self.answer(
            entity,
            pstate=playfi.PSTATE_PAUSED if name == "pause" else playfi.PSTATE_PLAYING,
        )

    # What Home Assistant shows.
    def state(self, entity: str) -> str:
        return self.hass.states.get(entity).state

    def attr(self, entity: str, name: str):
        return self.hass.states.get(entity).attributes.get(name)

    def heard(self) -> list[str]:
        """The speakers a person in the house hears."""
        playing = self.air[DESK].pstate == playfi.PSTATE_PLAYING
        return [
            e for e, air in self.air.items()
            if playing and air.volume and (e == DESK or air.linked)
        ]


@pytest.fixture
async def home(
    hass: HomeAssistant, speaker, cast, playfi_control, aioclient_mock, freezer,
    hass_admin_user,
):
    home = Home(hass, freezer, hass_admin_user.id)
    for entity, (host, udn, name) in SPEAKERS.items():
        if entity != DESK:
            FakeSpeaker(aioclient_mock, host=host, udn=udn, name=name, mac=f"60:B6:06:00:01:{host[-2:]}")
        entry = MockConfigEntry(
            domain=DOMAIN, unique_id=udn,
            data={CONF_HOST: host, "udn": udn, "cast_uuid": f"uuid-{name}"},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        home.entries[entity] = entry

        async def set_volume(volume, entity=entity):
            await home.set_volume(entity, round(volume * 100))
            return True

        entry.runtime_data.cast.async_set_volume.side_effect = set_volume
    with (
        patch(f"{MP}.async_remote_link", home.link),
        patch(f"{MP}.async_remote_unlink", home.unlink),
        patch(f"{MP}.async_send_transport", home.transport),
        patch.multiple(standby, JOIN_POLL=0, JOIN_SETTLE=0, JOIN_CHECK=0),
    ):
        for entity, volume in ((DESK, 20), (KITCHEN, 24), (HALL, 30)):
            home.air[entity] = PlayFiState(
                device_id=playfi.playfi_id(SPEAKERS[entity][1]), volume=volume, pstate=0
            )
            await home.say(entity)
        yield home


# ---- the leader leaves and comes back -----------------------------------------


async def test_leader_leaves_and_the_others_play_on(home: Home) -> None:
    await home.group(KITCHEN, HALL)
    assert home.attr(KITCHEN, "group_members") == [DESK, KITCHEN, HALL]

    await home.call("unjoin", DESK)
    assert home.log == [("volume", DESK, 0)]
    assert home.heard() == [KITCHEN, HALL]
    # It looks like any speaker that is not in the group...
    assert home.state(DESK) == "idle"
    assert home.attr(DESK, "group_members") == []
    assert home.attr(DESK, "media_title") is None
    assert home.attr(DESK, "source") is None
    assert home.attr(DESK, "volume_level") == 0
    assert home.attr(DESK, "group_standby") is True
    # ...and the others do not list it.
    for entity in (KITCHEN, HALL):
        assert home.state(entity) == "playing"
        assert home.attr(entity, "media_title") == "Song"
        assert home.attr(entity, "group_members") == [KITCHEN, HALL]
        assert home.attr(entity, "group_leader") == DESK
    await home.wait(60)
    overview = home.hass.states.get("sensor.playfair_groups")
    assert overview.attributes["live_groups"][0]["standby"] == [DESK]
    assert home.log == [("volume", DESK, 0)]

    # Switched on from another speaker: at once, at its old volume.
    await home.call("join", KITCHEN, group_members=[DESK, HALL])
    assert home.log[1:] == [("volume", DESK, 20)]
    assert home.state(DESK) == "playing"
    assert home.attr(KITCHEN, "group_members") == [DESK, KITCHEN, HALL]


@pytest.mark.parametrize("entity", [DESK, KITCHEN])
async def test_swipe_to_zero_and_up(home: Home, entity: str) -> None:
    """The same for a leader and a member: 0 is off, more is on."""
    await home.group(KITCHEN, HALL)
    await home.call("volume_set", entity, volume_level=0)
    assert home.state(entity) == "idle"
    assert home.attr(HALL, "group_members") == [
        e for e in (DESK, KITCHEN, HALL) if e != entity
    ]
    await home.wait(60)
    await home.call("volume_set", entity, volume_level=0.15)
    assert home.state(entity) == "playing"
    assert home.attr(HALL, "group_members") == [DESK, KITCHEN, HALL]
    assert home.log == [("volume", entity, 0), ("volume", entity, 15)]


async def test_the_buttons_do_the_same(home: Home) -> None:
    await home.group(KITCHEN)
    for volume in (15, 9, 3, 0):
        home.freezer.tick(1)
        await home.say(DESK, volume=volume)
    assert home.state(DESK) == "idle"
    await home.wait(60)
    # Back to what it was, not to the last step on the way down.
    await home.call("join", KITCHEN, group_members=[DESK])
    assert home.log == [("volume", DESK, 20)]

    await home.say(DESK, volume=0)
    await home.say(DESK, volume=3)
    assert home.state(DESK) == "playing"


async def test_late_broadcasts_do_not_flip_it_back(home: Home) -> None:
    await home.group(KITCHEN)
    home.delayed = True
    await home.call("unjoin", DESK)
    FakePlayFiListener.by_host[HOST].push(replace(home.air[DESK], volume=20))
    await home.hass.async_block_till_done()
    assert home.state(DESK) == "idle"
    await home.catch_up()
    assert home.state(DESK) == "idle"

    home.delayed = True
    await home.call("join", KITCHEN, group_members=[DESK])
    FakePlayFiListener.by_host[HOST].push(replace(home.air[DESK], volume=0))
    await home.hass.async_block_till_done()
    assert home.state(DESK) == "playing"


async def test_a_volume_the_speaker_ignores_shows_again(home: Home) -> None:
    await home.group(KITCHEN)
    home.rt(DESK).cast.async_set_volume.side_effect = None  # says yes, does nothing
    await home.call("unjoin", DESK)
    assert home.state(DESK) == "idle"
    await home.wait(10)
    assert home.state(DESK) == "playing"


async def test_a_failed_switch_off_is_reported(home: Home) -> None:
    await home.group(KITCHEN)
    home.refuse.add("volume")
    with pytest.raises(HomeAssistantError, match="no reply"):
        await home.call("unjoin", DESK)
    assert home.state(DESK) == "playing"


# ---- stereo pair: leader and member leave together ----------------------------


async def test_leader_and_member_leave_together(home: Home) -> None:
    """Used to end the music for the rest of the house."""
    await home.group(KITCHEN, HALL)
    await home.call("unjoin", [DESK, HALL])
    assert sorted(home.log) == [("unlink", DESK, HALL), ("volume", DESK, 0)]
    await home.wait(60)
    assert home.heard() == [KITCHEN]
    assert home.state(KITCHEN) == "playing"


# ---- joining ------------------------------------------------------------------


async def test_joiner_plays_as_loud_as_those_heard(home: Home) -> None:
    await home.group(KITCHEN)
    await home.call("unjoin", DESK)
    home.log.clear()
    # Asked on a member; its silent leader links, which takes the volume to 0.
    await home.call("join", KITCHEN, group_members=[KITCHEN, HALL])
    assert home.log == [("link", DESK, HALL), ("volume", HALL, 24)]
    assert home.heard() == [KITCHEN, HALL]
    assert home.state(HALL) == "playing"
    assert home.state(DESK) == "idle"


async def test_joiner_keeps_its_own_volume_if_nobody_is_heard(home: Home) -> None:
    await home.group()
    await home.say(DESK, volume=0)
    await home.call("join", DESK, group_members=[HALL])
    assert home.log == [("link", DESK, HALL), ("volume", HALL, 30)]


@pytest.mark.parametrize("leader_off", [False, True])
async def test_volume_set_while_joining_wins(home: Home, leader_off: bool) -> None:
    await home.group(KITCHEN)
    if leader_off:
        await home.call("unjoin", DESK)
        home.log.clear()
    home.delayed = True
    for service, entity, data in (
        ("join", DESK, {"group_members": [HALL]}),
        ("volume_set", HALL, {"volume_level": 0.1}),
    ):
        await home.hass.services.async_call(
            "media_player", service, {"entity_id": entity, **data}, blocking=True
        )
    await home.say(HALL, volume=0)  # what the link does to it
    await home.catch_up()
    await home.wait(10)
    assert home.log[0] == ("link", DESK, HALL)
    assert set(home.log[1:]) == {("volume", HALL, 10)}
    assert home.air[HALL].volume == 10
    assert home.state(HALL) == "playing"


async def test_a_speaker_at_zero_is_off_once_others_follow(home: Home) -> None:
    """Also after a restart, when the leader is set up before its members."""
    await home.group()
    await home.say(DESK, volume=0)
    assert home.state(DESK) == "playing"  # on its own, 0 is just a volume
    await home.say(KITCHEN, linked=playfi.playfi_id(UDN))
    assert home.state(DESK) == "idle"
    assert home.attr(KITCHEN, "group_members") == []


async def test_member_that_just_left_is_linked_again(home: Home) -> None:
    await home.group(KITCHEN, HALL)
    home.delayed = True  # still announces the link for up to 10 seconds
    await home.call("unjoin", HALL)
    home.delayed = False
    await home.hass.services.async_call(
        "media_player", "join",
        {"entity_id": DESK, "group_members": [HALL]}, blocking=True,
    )
    await home.wait(10)
    assert home.log[:2] == [("unlink", DESK, HALL), ("link", DESK, HALL)]
    assert home.heard() == [DESK, KITCHEN, HALL]


# ---- nobody is heard ----------------------------------------------------------


async def test_last_one_off_pauses_and_gives_the_volume_back(home: Home) -> None:
    await home.group(KITCHEN)
    await home.call("unjoin", DESK)
    await home.call("unjoin", KITCHEN)
    assert home.log[1:] == [("unlink", DESK, KITCHEN), ("pause", DESK)]
    # Desk is on its own again. Its volume returns only once nothing plays.
    await home.wait(20)
    assert home.log[3:] == [("volume", DESK, 20)]
    assert home.heard() == []


async def test_all_swiped_to_zero_pauses_and_one_up_goes_on(home: Home) -> None:
    await home.group(KITCHEN)
    await home.call("volume_set", DESK, volume_level=0)
    await home.call("volume_set", KITCHEN, volume_level=0)
    assert ("pause", DESK) not in home.log  # the slider may still be moving
    await home.wait(10)
    assert home.log[2:] == [("pause", DESK)]
    await home.wait(60)
    await home.call("volume_set", KITCHEN, volume_level=0.2)
    await home.wait(5)
    assert sorted(home.log[3:]) == [("play", DESK), ("volume", KITCHEN, 20)]
    assert home.heard() == [KITCHEN]


async def test_no_surprise_music_much_later(home: Home) -> None:
    await home.group(KITCHEN)
    for entity in (DESK, KITCHEN):
        await home.call("volume_set", entity, volume_level=0)
    await home.wait(10)
    assert home.log[-1] == ("pause", DESK)
    await home.wait(standby.RESUME_WINDOW + 60)
    await home.say(KITCHEN, volume=10)
    await home.wait(10)
    assert home.log[-1] == ("pause", DESK)


async def test_a_short_zero_does_not_pause(home: Home) -> None:
    await home.group(KITCHEN)
    await home.say(DESK, volume=0)
    await home.say(KITCHEN, volume=0)
    home.freezer.tick(2)
    await home.say(KITCHEN, volume=24)
    await home.wait(30)
    assert home.log == []


async def test_moving_to_another_room_does_not_pause(home: Home) -> None:
    """Hall is on its way in, which takes up to 40 seconds, as Kitchen leaves."""
    await home.group(KITCHEN)
    await home.call("unjoin", DESK)
    home.log.clear()
    with patch(f"{MP}.async_remote_link") as link:
        for service, entity, data in (
            ("join", DESK, {"group_members": [HALL]}),
            ("unjoin", KITCHEN, {}),
        ):
            await home.hass.services.async_call(
                "media_player", service, {"entity_id": entity, **data}, blocking=True
            )
        link.assert_awaited_once()
        for _ in range(5):
            home.freezer.tick(5)
            for entity in SPEAKERS:
                await home.say(entity)
            async_fire_time_changed(home.hass, dt_util.utcnow())
            await home.hass.async_block_till_done()
        assert home.log == [("unlink", DESK, KITCHEN)]
        assert home.state(DESK) == "idle"
        await home.link(HOST, playfi.playfi_id(SPEAKERS[HALL][1]))
        await home.hass.async_block_till_done(wait_background_tasks=True)
    await home.wait(30)
    assert home.heard() == [HALL]
    assert not {"pause", "play"} & {entry[0] for entry in home.log}


async def test_a_refused_pause_is_not_repeated(home: Home) -> None:
    await home.group(KITCHEN)
    home.refuse.add("transport")
    with patch.object(
        home.rt(DESK).player, "async_media_pause",
        side_effect=HomeAssistantError("denied"),
    ) as pause:
        for entity in (DESK, KITCHEN):
            await home.call("volume_set", entity, volume_level=0)
        await home.wait(120)
    assert pause.await_count == 1


# ---- the music ends -----------------------------------------------------------


async def test_volumes_return_when_the_music_ends(home: Home) -> None:
    await home.group(KITCHEN, HALL)
    await home.call("unjoin", DESK)
    await home.call("volume_set", HALL, volume_level=0)
    home.log.clear()
    await home.say(DESK, pstate=0, paired=None)
    for entity in (KITCHEN, HALL):
        await home.say(entity, linked=None)
    await home.wait(40)
    assert sorted(home.log) == [("volume", HALL, 30), ("volume", DESK, 20)]


async def test_pausing_keeps_who_is_off(home: Home) -> None:
    await home.group(KITCHEN)
    await home.call("unjoin", DESK)
    await home.call("media_pause", KITCHEN)
    await home.wait(300)
    await home.call("media_play", KITCHEN)
    assert home.log == [("volume", DESK, 0), ("pause", DESK), ("play", DESK)]
    assert home.heard() == [KITCHEN]
    assert home.state(DESK) == "idle"


async def test_old_volume_survives_a_restart(
    hass: HomeAssistant, speaker, cast, freezer
) -> None:
    mock_restore_cache_with_extra_data(
        hass, [(State(DESK, "idle"), {"level": 22, "restore": True})]
    )
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": "uuid-desk"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    volume = entry.runtime_data.cast.async_set_volume
    playing = PlayFiState(
        device_id=playfi.playfi_id(UDN), volume=0, pstate=playfi.PSTATE_PLAYING,
        **SPOTIFY,
    )
    for state, calls in ((playing, 0), (replace(playing, pstate=0, paired=None), 1)):
        # Still playing, it may lead speakers that are not loaded yet.
        for _ in range(8):
            FakePlayFiListener.by_host[HOST].push(state)
            freezer.tick(timedelta(seconds=5))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done(wait_background_tasks=True)
        assert volume.await_count == calls
    volume.assert_awaited_once_with(0.22)


# ---- group volume, announcements and new music ---------------------------------


async def test_group_volume_leaves_a_speaker_off(home: Home) -> None:
    await home.group(KITCHEN, HALL)
    await home.call("unjoin", DESK)
    await home.wait(15)
    assert home.hass.states.get(GROUP_VOLUME).state == "24"
    home.log.clear()
    await home.call("set_value", GROUP_VOLUME, value=35)
    assert sorted(home.log) == [("volume", HALL, 35), ("volume", KITCHEN, 35)]


async def test_group_volume_brings_back_what_it_took_to_zero(home: Home) -> None:
    await home.group(KITCHEN, HALL)
    await home.call("unjoin", DESK)
    await home.call("set_value", GROUP_VOLUME, value=0)
    home.log.clear()
    await home.call("set_value", GROUP_VOLUME, value=20)
    assert sorted(home.log) == [("volume", HALL, 20), ("volume", KITCHEN, 20)]
    assert home.state(DESK) == "idle"


async def test_announcements_skip_a_speaker_that_is_off(home: Home) -> None:
    await home.group(KITCHEN)
    await home.call("unjoin", DESK)
    play_url = home.rt(DESK).cast.async_play_url
    media = {"media_content_type": "music", "media_content_id": "http://ha/a.mp3"}
    await home.call("play_media", DESK, announce=True, **media)
    play_url.assert_not_awaited()
    assert home.log == [("volume", DESK, 0)]
    # New music is meant to be heard.
    await home.call("play_media", DESK, **media)
    play_url.assert_awaited_once()
    assert home.log[1:] == [("volume", DESK, 20)]


async def test_a_favourite_for_the_group_leaves_its_leader_off(
    home: Home, playfi_control
) -> None:
    playfi_control.presets = [
        Preset(slot=1, position=0, title="Morning", service="spotify_media")
    ]
    await home.group(KITCHEN)
    await home.call("unjoin", DESK)
    media = {"media_content_type": "preset", "media_content_id": "1"}
    await home.call("play_media", DESK, extra={"keep_standby": True}, **media)
    assert playfi_control.played == [0]
    assert home.log == [("volume", DESK, 0)]
    assert home.state(DESK) == "idle"
    # Without it, the favourite is meant for this speaker too.
    await home.call("play_media", DESK, **media)
    assert home.log[1:] == [("volume", DESK, 20)]


async def test_a_line_in_share_is_left_alone(home: Home) -> None:
    await home.say(DESK, pstate=1, paired=playfi.PAIRED_LINE_IN)
    await home.say(KITCHEN, paired=HOST)
    await home.say(DESK, volume=0)
    await home.say(KITCHEN, volume=0)
    await home.wait(60)
    assert home.log == []
    assert home.attr(DESK, "group_standby") is False


async def test_unloading_stops_what_was_planned(home: Home) -> None:
    await home.group(KITCHEN)
    await home.call("volume_set", DESK, volume_level=0)
    await home.call("volume_set", KITCHEN, volume_level=0)
    for entry in home.entries.values():
        assert await home.hass.config_entries.async_unload(entry.entry_id)
    home.freezer.tick(60)
    async_fire_time_changed(home.hass, dt_util.utcnow())
    await home.hass.async_block_till_done()
    assert ("pause", DESK) not in home.log
