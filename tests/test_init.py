"""Tests for config entry setup."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair.const import DOMAIN
from custom_components.playfair.upnp import DeviceInfo, PlayfairSpeaker

from .conftest import CAST_UUID, HOST, UDN, FakeCast, FakeSpeaker

STORED_UUID = "00000000-0000-4000-8000-000000000002"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"cast_uuid": STORED_UUID}, STORED_UUID),
        ({"cast_uuid": None}, CAST_UUID),
        ({}, CAST_UUID),
    ],
    ids=["stored_wins_over_live", "stored_none_uses_live", "missing_uses_live"],
)
async def test_cast_uuid_source(
    hass: HomeAssistant, speaker, data: dict[str, str | None], expected: str
) -> None:
    """The stored Cast UUID wins; the live one is an unpersisted fallback."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, **data},
    )
    entry.add_to_hass(hass)
    stored = dict(entry.data)

    with patch("custom_components.playfair.CastBridge", wraps=FakeCast) as bridge:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert bridge.call_args.args[2] == expected
    # The live Cast UUID is not persisted (the identity record is separate).
    assert {k: v for k, v in entry.data.items() if k != "identity"} == stored


async def test_setup_finds_a_renderer_on_another_port(
    hass: HomeAssistant, aioclient_mock, cast
) -> None:
    """The stored port is refused but the speaker answers on the next one."""
    FakeSpeaker(aioclient_mock, port=49153)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN, data={CONF_HOST: HOST, "udn": UDN}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_PORT] == 49153


async def test_identity_survives_a_startup_without_airplay(
    hass: HomeAssistant, speaker, cast
) -> None:
    """A speaker that answers UPnP but not AirPlay/Cast keeps its brand and model."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=UDN, data={CONF_HOST: HOST, "udn": UDN}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.data["identity"]["vendor"] == "LOEWE"
    assert entry.data["identity"]["model"] == "MR3_GC"

    bare = DeviceInfo(host=HOST, name="Loewe klang mr3", udn=UDN, port=49152)
    with patch.object(
        PlayfairSpeaker, "async_get_device_info", AsyncMock(return_value=bare)
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UDN)})
    assert (device.manufacturer, device.model, device.sw_version) == (
        "Loewe", "klang mr3", "50871009",
    )
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_device_{UDN}") is None
    assert entry.runtime_data.device.vendor == "LOEWE"
