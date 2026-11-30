"""The Play-Fi devices this integration knows about.

Every Play-Fi device announces itself over SSDP as a Phorus renderer, whatever
its brand, so discovery cannot tell a Loewe from a Philips or a Klipsch. The
brand and model come from the AirPlay ``/info`` plist instead
(``manufacturer`` and ``model``; on the klang mr3 these are ``LOEWE`` and
``MR3_GC``, the same values the Play-Fi broadcast carries as ``partnerid`` and
``productid``).

A device that matches no entry here is *unknown*: it can still be added by
hand, or discovered with the experimental option, and is flagged in Repairs.

To add a device, see docs/ADDING_A_DEVICE.md. The README's supported devices
table is checked against this list by the tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Support(StrEnum):
    """How well a device is known to work."""

    # Verified end to end on real hardware, with recorded test fixtures.
    TESTED = "tested"
    # Same platform as a tested model; expected to work, not yet verified.
    EXPECTED = "expected"
    # Being brought up: identified, but behaviour not yet verified.
    IN_PROGRESS = "in_progress"


@dataclass(frozen=True, kw_only=True)
class DeviceModel:
    """One entry of the supported devices list."""

    brand: str
    # Display name of the model, or of the model family for a brand-wide entry.
    name: str
    support: Support
    # Matched case-insensitively against the AirPlay ``manufacturer``.
    # None while the value is not known yet: the entry is listed but never
    # matches, so the device is handled as unknown.
    manufacturer: str | None
    # AirPlay ``model`` values. Empty: any model of this manufacturer.
    models: tuple[str, ...] = ()
    # Play-Fi stores favourites only on speakers with preset buttons, and the
    # first one has to be saved with a button before it accepts any write.
    # A speaker without buttons answers the preset read with "denied" and can
    # never get a first preset, so the preset actions leave it out.
    preset_buttons: bool = True
    notes: str = ""

    @property
    def title(self) -> str:
        return f"{self.brand} {self.name}"


# Specific models first: identify() returns the first match.
DEVICES: tuple[DeviceModel, ...] = (
    DeviceModel(
        brand="Loewe",
        name="klang mr3",
        support=Support.TESTED,
        manufacturer="LOEWE",
        models=("MR3_GC",),
    ),
    DeviceModel(
        brand="Loewe",
        name="klang (other models)",
        support=Support.EXPECTED,
        manufacturer="LOEWE",
        notes="mr1, mr5 and the other klang Play-Fi models share the mr3's platform.",
    ),
    DeviceModel(
        brand="Philips",
        name="TAW6505",
        support=Support.EXPECTED,
        manufacturer="Philips",
        models=("W6505_GC",),
        preset_buttons=False,
        notes=(
            "Same Play-Fi build as the klang (50871009); read queries verified, "
            "UPnP renderer not on 49152 (found by the port search)."
        ),
    ),
)


def has_preset_buttons(manufacturer: str | None, model: str | None) -> bool:
    """Whether the speaker can hold presets. Unknown devices are assumed to."""
    known = identify(manufacturer, model)
    return known.preset_buttons if known else True


def identify(manufacturer: str | None, model: str | None) -> DeviceModel | None:
    """The catalog entry for a device, or None if it is unknown."""
    if not manufacturer:
        return None
    vendor = manufacturer.strip().casefold()
    model_id = (model or "").strip().casefold()
    for device in DEVICES:
        if device.manufacturer is None or device.manufacturer.casefold() != vendor:
            continue
        if not device.models or model_id in (m.casefold() for m in device.models):
            return device
    return None
