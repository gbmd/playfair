"""Repair issues."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.playfair import _async_check_firmware
from custom_components.playfair import coordinator as coord
from custom_components.playfair.const import DOMAIN
from custom_components.playfair.playfi import PlayFiState

from .conftest import CAST_UUID, HOST, UDN, FakePlayFiListener, fixture


def _speaker(udn: str, name: str, firmware: str | None, model: str = "MR5_GC"):
    device = SimpleNamespace(udn=udn, name=name, firmware=firmware, model=model)
    return SimpleNamespace(
        runtime_data=SimpleNamespace(device=device), disabled_by=None
    )


def _check(hass: HomeAssistant, entries: list) -> None:
    with patch.object(hass.config_entries, "async_entries", return_value=entries):
        _async_check_firmware(hass)


async def test_firmware_behind_issue(hass: HomeAssistant) -> None:
    speakers = [
        _speaker("a", "Küche", "50871005"),
        _speaker("b", "Bad", "50871009"),
        _speaker("c", "Odd", None),
        _speaker("d", "Flur", "50871001", "MR1_GC"),
    ]
    registry = ir.async_get(hass)
    _check(hass, speakers)
    issue = registry.async_get_issue(DOMAIN, "firmware_behind_a")
    assert issue is not None
    assert issue.translation_placeholders == {
        "name": "Küche",
        "model": "MR5_GC",
        "version": "50871005",
        "newest": "50871009",
    }
    for udn in "bcd":  # newest, unknown, only one of its model
        assert registry.async_get_issue(DOMAIN, f"firmware_behind_{udn}") is None

    # Updated: the notice goes away.
    speakers[0].runtime_data.device.firmware = "50871009"
    _check(hass, speakers)
    assert registry.async_get_issue(DOMAIN, "firmware_behind_a") is None


async def test_firmware_ignore_survives_partial_startup(hass: HomeAssistant) -> None:
    older = _speaker("a", "Küche", "50871005")
    newer = _speaker("b", "Bad", "50871009")
    registry = ir.async_get(hass)
    _check(hass, [older, newer])
    ir.async_ignore_issue(hass, DOMAIN, "firmware_behind_a", True)

    # The newer speaker is not set up yet: nothing may be deleted.
    _check(hass, [older, SimpleNamespace(disabled_by=None)])
    _check(hass, [older, newer])
    assert registry.async_get_issue(DOMAIN, "firmware_behind_a").dismissed_version


# ---- speaker health -----------------------------------------------------------


async def _setup(hass, options=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UDN,
        title="Kitchen",
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
        options=options or {},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _poll(hass):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(("broadcasting", "key"), [(True, "speaker_hung"), (False, "speaker_unreachable")])
async def test_not_responding_issue(
    hass: HomeAssistant, speaker, cast, broadcasting, key
) -> None:
    await _setup(hass)
    registry = ir.async_get(hass)
    issue_id = f"not_responding_{UDN}"
    with patch.object(coord, "NOT_RESPONDING_AFTER", 0):
        speaker.responses["GetTransportInfo"] = "not xml"
        await _poll(hass)
        assert registry.async_get_issue(DOMAIN, issue_id) is None  # first failure
        if broadcasting:
            FakePlayFiListener.instance.push(PlayFiState(ip_address=HOST, device_id="x"))
        await _poll(hass)
        issue = registry.async_get_issue(DOMAIN, issue_id)
        assert issue is not None and issue.translation_key == key
        assert issue.translation_placeholders == {"name": "Kitchen", "host": HOST}

        speaker.responses["GetTransportInfo"] = fixture("GetTransportInfo.xml")
        await _poll(hass)
        assert registry.async_get_issue(DOMAIN, issue_id) is None


async def test_power_cycle_button(hass: HomeAssistant, speaker, cast) -> None:
    hass.states.async_set("switch.kitchen_plug", "on")
    off = async_mock_service(hass, "switch", "turn_off")
    on = async_mock_service(hass, "switch", "turn_on")
    await _setup(hass, {"power_switch": "switch.kitchen_plug"})
    button = "button.loewe_klang_mr3_power_cycle"
    assert hass.states.get(button) is not None
    with patch("custom_components.playfair.button.POWER_OFF_SECONDS", 0):
        await hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True
        )
        await hass.async_block_till_done(wait_background_tasks=True)
    assert [c.data["entity_id"] for c in off] == ["switch.kitchen_plug"]
    assert [c.data["entity_id"] for c in on] == ["switch.kitchen_plug"]


async def test_no_power_cycle_button_without_switch(
    hass: HomeAssistant, speaker, cast
) -> None:
    await _setup(hass)
    assert hass.states.get("button.loewe_klang_mr3_power_cycle") is None
