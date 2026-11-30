"""The supported devices list and how unknown Play-Fi devices are handled."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.playfair.const import CONF_DISCOVER_UNKNOWN, DOMAIN
from custom_components.playfair.devices import DEVICES, DeviceModel, Support, identify

from .conftest import CAST_UUID, HOST, UDN
from .test_config_flow import SSDP

README = Path(__file__).parent.parent / "README.md"
OTHER_UDN = "11111111-2222-4333-8444-555555555555"


@pytest.mark.parametrize(
    ("manufacturer", "model", "expected"),
    [
        ("LOEWE", "MR3_GC", "Loewe klang mr3"),
        ("loewe", "mr3_gc", "Loewe klang mr3"),
        ("LOEWE", "MR5_GC", "Loewe klang (other models)"),
        ("Philips", "W6505_GC", "Philips TAW6505"),
        ("Philips", "W9999_GC", None),
        ("Klipsch", "THE_ONE", None),
        (None, "MR3_GC", None),
        ("", None, None),
    ],
)
def test_identify(manufacturer, model, expected) -> None:
    found = identify(manufacturer, model)
    assert (found.title if found else None) == expected


def test_entries_without_identifiers_never_match() -> None:
    for device in DEVICES:
        if device.manufacturer is None:
            assert device.support is not Support.TESTED
            assert identify(None, None) is None


def test_readme_lists_every_device() -> None:
    text = README.read_text()
    for device in DEVICES:
        assert f"| {device.brand} | {device.name} |" in text, device.title


def _with_vendor(speaker, manufacturer: str, model: str) -> None:
    speaker.airplay_manufacturer = manufacturer
    speaker.airplay_model = model


async def test_unknown_device_is_not_discovered_by_default(
    hass: HomeAssistant, speaker
) -> None:
    _with_vendor(speaker, "Klipsch", "THE_ONE")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_SSDP}, data=SSDP
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_device"


async def test_unknown_device_discovered_when_experimental_is_on(
    hass: HomeAssistant, speaker, cast
) -> None:
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=OTHER_UDN,
        data={CONF_HOST: "192.0.2.50", "udn": OTHER_UDN},
        options={CONF_DISCOVER_UNKNOWN: True},
    ).add_to_hass(hass)
    _with_vendor(speaker, "Klipsch", "THE_ONE")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_SSDP}, data=SSDP
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_unknown"
    assert result["description_placeholders"]["vendor"] == "Klipsch"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_unknown_device_can_be_added_by_hand(
    hass: HomeAssistant, speaker, cast
) -> None:
    _with_vendor(speaker, "Klipsch", "THE_ONE")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UDN,
        title="Kitchen",
        data={CONF_HOST: HOST, "udn": UDN, "cast_uuid": CAST_UUID},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_unknown_device_raises_notice(
    hass: HomeAssistant, speaker, cast
) -> None:
    _with_vendor(speaker, "Klipsch", "THE_ONE")
    entry = await _setup(hass)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_device_{UDN}")
    assert issue is not None
    assert issue.translation_placeholders["model"] == "THE_ONE"
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UDN)})
    assert (device.manufacturer, device.model) == ("Klipsch", "THE_ONE")

    await hass.config_entries.async_remove(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_device_{UDN}") is None


async def test_supported_device_has_no_notice(
    hass: HomeAssistant, speaker, cast
) -> None:
    await _setup(hass)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_device_{UDN}") is None
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UDN)})
    assert (device.manufacturer, device.model, device.model_id) == (
        "Loewe",
        "klang mr3",
        "MR3_GC",
    )


async def test_philips_is_discovered_without_notice(
    hass: HomeAssistant, speaker, cast
) -> None:
    _with_vendor(speaker, "Philips", "W6505_GC")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_SSDP}, data=SSDP
    )
    assert result["step_id"] == "confirm"
    await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_device_{UDN}") is None
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UDN)})
    assert (device.manufacturer, device.model) == ("Philips", "TAW6505")


async def test_in_progress_device_raises_notice(
    hass: HomeAssistant, speaker, cast
) -> None:
    pending = DeviceModel(
        brand="Example", name="Speaker", support=Support.IN_PROGRESS,
        manufacturer="EXAMPLE", models=("EX1",),
    )
    _with_vendor(speaker, "EXAMPLE", "EX1")
    with patch("custom_components.playfair.devices.DEVICES", (pending,)):
        await _setup(hass)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_device_{UDN}")
    assert issue is not None
    assert "brought up" in issue.translation_placeholders["status"]


async def test_brand_wide_entry_keeps_reported_model(
    hass: HomeAssistant, speaker, cast
) -> None:
    _with_vendor(speaker, "LOEWE", "MR5_GC")
    await _setup(hass)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"unknown_device_{UDN}") is None
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, UDN)})
    assert (device.manufacturer, device.model) == ("Loewe", "MR5_GC")
