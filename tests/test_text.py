"""Speaker name text entity."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair import playfi
from custom_components.playfair.const import DOMAIN

from .conftest import CAST_UUID, HOST, UDN, fixture

TEXT_ID = "text.loewe_klang_mr3_speaker_name"


@pytest.fixture
async def setup(hass: HomeAssistant, speaker, cast):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.playfair.coordinator.NAME_RETRY_DELAY", 0):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry


def test_rename_command() -> None:
    assert playfi.rename_command(" Küche & Bad ") == (
        "<api><query>23</query><application><name>Küche &amp; Bad</name>"
        "<sessionid>0</sessionid></application></api>"
    )
    for bad in ("", "   ", "x" * 64):
        with pytest.raises(ValueError):
            playfi.rename_command(bad)


async def test_speaker_name_shown(hass: HomeAssistant, setup) -> None:
    assert hass.states.get(TEXT_ID).state == "Loewe klang mr3"


async def test_rename(hass: HomeAssistant, setup, aioclient_mock) -> None:
    renamed = fixture("description.xml").replace("Loewe klang mr3", "Kitchen")
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"http://{HOST}:49152/description.xml", text=renamed)
    with patch(
        "custom_components.playfair.text.async_rename", new=AsyncMock()
    ) as rename:
        await hass.services.async_call(
            "text", "set_value", {"entity_id": TEXT_ID, "value": " Kitchen "},
            blocking=True,
        )
    rename.assert_awaited_once_with(HOST, "Kitchen")
    assert hass.states.get(TEXT_ID).state == "Kitchen"


async def test_rename_refused(hass: HomeAssistant, setup) -> None:
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "text", "set_value", {"entity_id": TEXT_ID, "value": "   "},
            blocking=True,
        )
