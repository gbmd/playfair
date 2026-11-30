"""Config flow for Play-Fi speakers."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
)
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo

from .const import (
    CONF_CAST_UUID,
    CONF_DISCOVER_UNKNOWN,
    CONF_POWER_SWITCH,
    CONF_SHARE_PRESETS,
    CONF_SPOTIFY_ENTITY,
    CONF_UDN,
    DOMAIN,
)
from .devices import identify
from .upnp import UPNP_PORT, DeviceInfo, PlayfairError, PlayfairSpeaker


class PlayfairConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._device: DeviceInfo | None = None
        self._move_entry_id: str | None = None
        self._move_from: str | None = None
        self._move_to: str | None = None
        self._move_port = UPNP_PORT

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return PlayfairOptionsFlow()

    async def _async_probe(
        self, host: str, port: int = UPNP_PORT, *, search: bool = False
    ) -> DeviceInfo:
        speaker = PlayfairSpeaker(host, async_get_clientsession(self.hass), port)
        try:
            return await speaker.async_get_device_info()
        except PlayfairError:
            # A manually entered speaker may serve UPnP on a later port.
            if not search or await speaker.async_find_port(None) is None:
                raise
            return await speaker.async_get_device_info()

    async def _async_answers_as(
        self, host: str, udn: str, port: int = UPNP_PORT
    ) -> bool:
        try:
            return (await self._async_probe(host, port)).udn == udn
        except PlayfairError:
            return False

    async def _async_moved_entry(
        self, udn: str, host: str, port: int = UPNP_PORT
    ) -> ConfigEntry | None:
        """Return the entry for a known speaker that moved to host, else abort.

        Returns None if the speaker is not configured. SSDP is unauthenticated
        and a speaker's UDN is public, so even a speaker that passes these checks
        moves only once the user confirms: the configured host must have stopped
        answering as this speaker, and the new one must answer as it.
        """
        entry = await self.async_set_unique_id(udn)
        if entry is None:
            return None
        current = entry.data.get(CONF_HOST)
        current_port = entry.data.get(CONF_PORT, UPNP_PORT)
        if current and current == host:
            # Same host, new port: the speaker moved its renderer. Nothing
            # but the speaker can serve on its own address, so follow it once
            # the new port answers as this speaker; this reloads the entry.
            if port != current_port and await self._async_answers_as(
                host, udn, port
            ):
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: host, CONF_PORT: port}
                )
            raise AbortFlow("already_configured")
        if (
            not current
            or await self._async_answers_as(current, udn, current_port)
            or not await self._async_answers_as(host, udn, port)
        ):
            raise AbortFlow("already_configured")
        return entry

    def _entry_data(self, device: DeviceInfo) -> dict[str, Any]:
        return {
            CONF_HOST: device.host,
            CONF_PORT: device.port,
            CONF_UDN: device.udn,
            CONF_CAST_UUID: device.cast_uuid,
        }

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            try:
                device = await self._async_probe(host, search=True)
            except PlayfairError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(device.udn)
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: host, CONF_PORT: device.port}
                )
                return self.async_create_entry(
                    title=device.name, data=self._entry_data(device)
                )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_HOST): str}),
            errors=errors,
        )

    async def async_step_ssdp(
        self, discovery_info: SsdpServiceInfo
    ) -> ConfigFlowResult:
        location = urlparse(discovery_info.ssdp_location or "")
        host = location.hostname
        if not host:
            return self.async_abort(reason="cannot_connect")
        try:
            port = location.port or UPNP_PORT
        except ValueError:
            return self.async_abort(reason="cannot_connect")
        udn = (
            discovery_info.upnp.get("UDN") or discovery_info.ssdp_udn or ""
        ).removeprefix("uuid:")
        if udn and (entry := await self._async_moved_entry(udn, host, port)):
            return await self._async_confirm_move(entry, host, port)
        try:
            self._device = await self._async_probe(host, port)
        except PlayfairError:
            return self.async_abort(reason="cannot_connect")
        # Every Play-Fi device announces itself as Phorus, whatever its brand,
        # so only devices in the catalog are offered, unless the experimental
        # option is on. Any device can still be added by hand.
        known = identify(self._device.vendor, self._device.model) is not None
        if not known and not self._discover_unknown():
            return self.async_abort(reason="unsupported_device")
        if entry := await self._async_moved_entry(self._device.udn, host, port):
            return await self._async_confirm_move(entry, host, port)
        self.context["title_placeholders"] = {"name": self._device.name}
        if not known:
            return await self.async_step_confirm_unknown()
        return await self.async_step_confirm()

    def _discover_unknown(self) -> bool:
        """Whether any configured speaker has experimental discovery on."""
        return any(
            entry.options.get(CONF_DISCOVER_UNKNOWN)
            for entry in self._async_current_entries(include_ignore=False)
        )

    async def async_step_confirm_unknown(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered device that is not in the catalog."""
        assert self._device is not None
        if user_input is not None:
            return self.async_create_entry(
                title=self._device.name, data=self._entry_data(self._device)
            )
        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm_unknown",
            description_placeholders={
                "name": self._device.name,
                "host": self._device.host,
                "vendor": self._device.vendor or "unknown",
                "model": self._device.model or "unknown",
            },
        )

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._device is not None
        if user_input is not None:
            return self.async_create_entry(
                title=self._device.name, data=self._entry_data(self._device)
            )
        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "name": self._device.name,
                "host": self._device.host,
            },
        )

    async def _async_confirm_move(
        self, entry: ConfigEntry, host: str, port: int = UPNP_PORT
    ) -> ConfigFlowResult:
        self._move_entry_id = entry.entry_id
        self._move_from = entry.data[CONF_HOST]
        self._move_to = host
        self._move_port = port
        self.context["title_placeholders"] = {"name": entry.title}
        return await self.async_step_confirm_move()

    async def async_step_confirm_move(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before pointing an entry at the host a discovery announced."""
        assert self._move_entry_id and self._move_from and self._move_to
        entry = self.hass.config_entries.async_get_entry(self._move_entry_id)
        if entry is None or entry.data.get(CONF_HOST) != self._move_from:
            return self.async_abort(reason="already_configured")
        if user_input is None:
            self._set_confirm_only()
            return self.async_show_form(
                step_id="confirm_move",
                description_placeholders={
                    "name": entry.title,
                    "old_host": self._move_from,
                    "new_host": self._move_to,
                },
            )
        # The form may have been open for a while, so check both hosts again.
        udn = entry.unique_id or ""
        if await self._async_answers_as(
            self._move_from, udn, entry.data.get(CONF_PORT, UPNP_PORT)
        ):
            return self.async_abort(reason="already_configured")
        if not await self._async_answers_as(self._move_to, udn, self._move_port):
            return self.async_abort(reason="cannot_connect")
        # A loaded entry's update listener reloads it. One whose setup failed,
        # the usual state for a speaker that moved, has no listener registered.
        reload_needed = not entry.update_listeners
        self.hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_HOST: self._move_to, CONF_PORT: self._move_port},
        )
        if reload_needed:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason="speaker_moved")


class PlayfairOptionsFlow(OptionsFlow):
    """Options: pick the Spotify entity that supplies now-playing for Spotify Connect."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = vol.Schema(
            {
                vol.Optional(CONF_SPOTIFY_ENTITY): EntitySelector(
                    EntitySelectorConfig(domain="media_player", integration="spotify")
                ),
                vol.Optional(CONF_POWER_SWITCH): EntitySelector(
                    EntitySelectorConfig(domain="switch")
                ),
                vol.Optional(CONF_SHARE_PRESETS, default=False): BooleanSelector(),
                vol.Optional(CONF_DISCOVER_UNKNOWN, default=False): BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, self.config_entry.options
            ),
        )
