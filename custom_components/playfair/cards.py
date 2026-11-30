"""Serve the integration's Lovelace cards and load them in the frontend."""

from __future__ import annotations

import hashlib
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

FRONTEND_DIR = Path(__file__).parent / "frontend"
CARDS_FILE = FRONTEND_DIR / "playfair-cards.js"
LOADER_FILE = FRONTEND_DIR / "playfair-loader.js"
FRONTEND_URL = f"/{DOMAIN}"


async def async_register_cards(hass: HomeAssistant) -> None:
    """Make the cards available on every dashboard, with no manual resource."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(FRONTEND_URL, str(FRONTEND_DIR), cache_headers=True)]
    )
    # The files are cached long-term, so a fingerprint of their content in the
    # URL refreshes them whenever they change, release or not. The loader
    # passes it on to the cards.
    version = await hass.async_add_executor_job(cards_version)
    add_extra_js_url(hass, f"{FRONTEND_URL}/{LOADER_FILE.name}?v={version}")


def cards_version() -> str:
    """A short fingerprint of the loader and card files."""
    digest = hashlib.sha256()
    for path in (LOADER_FILE, CARDS_FILE):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]
