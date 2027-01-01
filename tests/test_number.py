"""Sync delay number entity, and the query 17 and 36 documents."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import CONF_HOST, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair import playfi, playfi_client
from custom_components.playfair.const import DOMAIN

from .conftest import CAST_UUID, HOST, UDN, FakePlayFiListener, fixture

NUMBER_ID = "number.loewe_klang_mr3_sync_delay"


@pytest.fixture
async def setup(hass: HomeAssistant, speaker, cast):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UDN,
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def test_documents() -> None:
    assert playfi.own_volume_command(20) == (
        "<api><query>17</query><remotevolume><volume>20</volume>"
        "<volumeinternal>20</volumeinternal></remotevolume></api>"
    )
    assert playfi.sync_delay_command(140) == (
        "<api><query>36</query><dspdelay><delayms>140</delayms></dspdelay></api>"
    )
    for bad in (-1, 101, 255):
        with pytest.raises(ValueError):
            playfi.own_volume_command(bad)
    for bad in (-1, 1001):
        with pytest.raises(ValueError):
            playfi.sync_delay_command(bad)


def test_announce_carries_the_delay() -> None:
    xml = fixture("philips_taw6505/announce.xml")
    assert playfi.parse_announce(xml).sync_delay == 0
    changed = xml.replace("<additionaldspdelay>0<", "<additionaldspdelay>140<")
    assert playfi.parse_announce(changed).sync_delay == 140


@pytest.mark.parametrize(
    ("func", "element"),
    [("async_set_own_volume", "remote_volume"), ("async_set_sync_delay", "dspdelay")],
)
async def test_client_raises_when_denied(func, element) -> None:
    for result, ok in (("granted", True), ("denied", False)):
        reply = AsyncMock(return_value=[f"<api><{element}>{result}</{element}></api>"])
        with patch.object(playfi_client, "_async_send", reply):
            if ok:
                await getattr(playfi_client, func)(HOST, 10)
            else:
                with pytest.raises(playfi_client.PlayFiError):
                    await getattr(playfi_client, func)(HOST, 10)


async def test_follows_the_broadcast(hass: HomeAssistant, setup) -> None:
    assert hass.states.get(NUMBER_ID).state == STATE_UNAVAILABLE
    for delay in (0, 140):
        FakePlayFiListener.instance.push(playfi.PlayFiState(sync_delay=delay))
        await hass.async_block_till_done()
        assert hass.states.get(NUMBER_ID).state == str(delay)


async def test_set_value(hass: HomeAssistant, setup) -> None:
    FakePlayFiListener.instance.push(playfi.PlayFiState(sync_delay=0))
    await hass.async_block_till_done()
    data = {"entity_id": NUMBER_ID, "value": 120}
    target = "custom_components.playfair.number.async_set_sync_delay"
    with patch(target, AsyncMock()) as send:
        await hass.services.async_call("number", "set_value", data, blocking=True)
    send.assert_awaited_once_with(HOST, 120)
    with (
        patch(target, AsyncMock(side_effect=playfi_client.PlayFiError("no reply"))),
        pytest.raises(HomeAssistantError, match="sync delay"),
    ):
        await hass.services.async_call("number", "set_value", data, blocking=True)
