"""The volume-button blueprint, run as an automation on simulated speakers."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.setup import async_setup_component
from homeassistant.util import yaml as yaml_util

from .test_standby import DESK, GROUP_VOLUME, HALL, KITCHEN, MP, Home, home  # noqa: F401

BLUEPRINT = (
    Path(__file__).parents[1]
    / "blueprints/automation/playfair/volume_buttons_join_playfi_group.yaml"
)


@pytest.fixture
async def buttons(home: Home) -> Home:  # noqa: F811
    """Desk and Hall are a stereo pair; Kitchen is on its own."""
    configs = []
    for speaker, partners in ((DESK, [HALL]), (HALL, [DESK]), (KITCHEN, [])):
        data = yaml_util.load_yaml_dict(BLUEPRINT)
        meta = data.pop("blueprint")
        inputs = {
            name: field.get("default")
            for section in meta["input"].values()
            for name, field in section["input"].items()
        }
        inputs |= {"speaker": speaker, "partners": partners}
        configs.append(
            {"alias": speaker, **yaml_util.substitute(data, inputs)}
        )
    assert await async_setup_component(home.hass, "automation", {"automation": configs})
    await home.hass.async_block_till_done()
    return home


async def press(home: Home, entity: str, volume: int) -> None:  # noqa: F811
    await home.say(entity, volume=volume)
    await home.hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("pressed", [DESK, HALL])
async def test_pair_leaves_and_returns_together(buttons: Home, pressed: str) -> None:
    """Whichever half is pressed, and although Desk leads."""
    home = buttons  # noqa: F811
    await home.group(KITCHEN, HALL)
    await press(home, pressed, 0)
    await home.wait(30)
    assert home.heard() == [KITCHEN]
    assert home.state(DESK) == home.state(HALL) == "idle"

    await press(home, pressed, 33)
    await home.wait(10)
    assert sorted(home.heard()) == sorted([DESK, KITCHEN, HALL])
    assert not {"pause", "play"} & {entry[0] for entry in home.log}


async def test_single_speaker_joins_and_leaves(buttons: Home) -> None:
    home = buttons  # noqa: F811
    await home.group()
    await press(home, KITCHEN, 27)
    await home.wait(15)
    assert home.heard() == [DESK, KITCHEN]
    assert home.air[KITCHEN].volume == 20
    await press(home, KITCHEN, 0)
    assert ("unlink", DESK, KITCHEN) in home.log
    await home.wait(10)
    assert home.heard() == [DESK]
    assert home.air[KITCHEN].volume == 20


async def test_linking_to_a_silent_leader_is_not_a_press(buttons: Home) -> None:
    """The link takes the volume to 0 for a moment; that used to kick it out."""
    home = buttons  # noqa: F811
    await home.group(KITCHEN)
    await home.call("unjoin", DESK)
    await home.call("join", KITCHEN, group_members=[HALL])
    await home.wait(20)
    assert sorted(home.heard()) == sorted([HALL, KITCHEN])
    assert "unlink" not in {entry[0] for entry in home.log}


async def test_a_restored_volume_is_not_a_press(buttons: Home) -> None:
    """The unlink shows late, so the volume returns long after the command."""
    home = buttons  # noqa: F811
    await home.group(KITCHEN, HALL)
    with patch(f"{MP}.async_remote_unlink") as unlink:
        await press(home, KITCHEN, 0)
        unlink.assert_awaited_once()
    await home.wait(9)
    await home.say(KITCHEN, linked=None)
    await home.wait(30)
    assert home.air[KITCHEN].volume == 24
    assert home.heard() == [DESK, HALL]
    assert "link" not in {entry[0] for entry in home.log}


async def test_group_volume_is_not_a_press(buttons: Home) -> None:
    home = buttons  # noqa: F811
    await home.group(KITCHEN, HALL)
    await home.call("set_value", GROUP_VOLUME, value=0)
    await home.call("set_value", GROUP_VOLUME, value=20)
    await home.wait(30)
    assert home.heard() == [DESK, KITCHEN, HALL]
    assert {entry[0] for entry in home.log} == {"volume"}


async def test_switching_one_half_on_leaves_the_other_off(buttons: Home) -> None:
    home = buttons  # noqa: F811
    await home.group(KITCHEN, HALL)
    await home.call("unjoin", [DESK, HALL])
    await home.wait(30)
    await home.call("join", KITCHEN, group_members=[DESK])
    await home.wait(30)
    assert home.heard() == [DESK, KITCHEN]


async def test_nothing_plays_nothing_starts(buttons: Home) -> None:
    home = buttons  # noqa: F811
    await press(home, KITCHEN, 30)
    await home.wait(15)
    assert home.log == []
