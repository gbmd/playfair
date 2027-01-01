"""Media player entity for Play-Fi speakers."""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from typing import Any, Concatenate

import voluptuous as vol
from homeassistant.components import media_source
from homeassistant.components.media_player import (
    ATTR_MEDIA_ANNOUNCE,
    BrowseMedia,
    MediaClass,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
    async_process_play_media_url,
)
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import (
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util
from pychromecast.error import PyChromecastError

from . import playfi
from .const import CONF_SPOTIFY_ENTITY, DOMAIN, PLAYFI_IMAGE_PORT
from .coordinator import (
    ALIVE_WINDOW,
    PlayfairConfigEntry,
    PlayfairCoordinator,
    PlayfairRuntimeData,
    loaded_speakers,
)
from .live_group import group_of
from .playfi import (
    PLAYFI_AIRPLAY,
    PLAYFI_SOURCE_NAMES,
    PLAYFI_SPOTIFY,
    PlayFiState,
    Preset,
    announced_volume,
)
from .playfi_client import (
    PlayFiDenied,
    PlayFiError,
    async_add_stereo_pair,
    async_add_to_share,
    async_close_zone,
    async_debug_command,
    async_get_session_state,
    async_open_input,
    async_play_preset,
    async_remote_link,
    async_remote_unlink,
    async_remove_stereo_pair,
    async_rename_group,
    async_rename_stereo_pair,
    async_save_preset,
    async_send_group,
    async_send_transport,
    async_send_volume,
    async_set_own_volume,
    async_stop_sharing,
    async_swap_stereo_pair,
)
from .preset_sync import async_copy_presets
from .pair_player import async_track_pairs, is_pair_id
from .spotify_context import SpotifyItem, now_playing, spotify_entities, spotify_uri
from .devices import has_preset_buttons, identify
from .upnp import PLAY_MEDIUM_NAMES, PlayfairError, TrackInfo

_LOGGER = logging.getLogger(__name__)

UPNP_STATES = {
    "PLAYING": MediaPlayerState.PLAYING,
    "PAUSED_PLAYBACK": MediaPlayerState.PAUSED,
    "PAUSED": MediaPlayerState.PAUSED,
    "TRANSITIONING": MediaPlayerState.BUFFERING,
}
# Spotify Connect plays on the speaker itself, so neither UPnP nor Cast sees it.
# The Home Assistant Spotify entity reports it with this speaker as `source`.
SPOTIFY_STATES = {
    "playing": MediaPlayerState.PLAYING,
    "paused": MediaPlayerState.PAUSED,
}
CAST_STATES = {
    "PLAYING": MediaPlayerState.PLAYING,
    "PAUSED": MediaPlayerState.PAUSED,
    "BUFFERING": MediaPlayerState.BUFFERING,
}
# UPnP PlayMode <-> (shuffle, repeat)
PLAY_MODES: dict[str, tuple[bool, RepeatMode]] = {
    "NORMAL": (False, RepeatMode.OFF),
    "REPEAT_ALL": (False, RepeatMode.ALL),
    "REPEAT_ONE": (False, RepeatMode.ONE),
    "SHUFFLE_NOREPEAT": (True, RepeatMode.OFF),
    "SHUFFLE": (True, RepeatMode.ALL),
}
# One level of the speaker's 30-level Cast scale. A smaller step can land halfway
# between levels and snap back: 0.17 - 0.02 = 0.15 returns to 0.17.
VOLUME_STEP = 1 / 30
# Seconds the speaker may take to swap its AirPlay picture after a new track.
AIRPLAY_ART_SETTLE = 2.0
# Sessions the speaker runs itself (AirPlay, Spotify Connect) take no UPnP
# transport commands; volume always works, and play/pause/skip are added when
# the speaker's Play-Fi broadcast advertises them.
SESSION_FEATURES = (
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.BROWSE_MEDIA
)

# The play-preset command is acknowledged even when it starts nothing (seen
# when the speaker was still in another session). If the speaker has not
# started a session this long after it, a play command is sent.
PRESET_START_CHECK = 3.0
# Query 66 starts a preset on this speaker only; the preset's linked speakers
# are stored metadata. After the play command, wait this long for the speaker
# to report a session before trying to link them (query 32).
PRESET_GROUP_TIMEOUT = 15.0
# A little extra time after the play command before the first link attempt, so
# the leader has a session to link to.
PRESET_GROUP_SETTLE = 2.0
# Two transport commands sent back to back are denied: the speaker drops the
# second of a pair (seen on hardware, repeat denied 3/3 at 0 s and granted 3/3
# at 0.5 s, once the speaker had cooled down from a burst of probes). The gap
# between the shuffle and repeat commands has to clear that.
PRESET_TRANSPORT_GAP = 0.5
# Presets stored on the speaker (Play-Fi query 60), played with query 66.
MEDIA_TYPE_PRESET = "preset"
PRESET_URI_PREFIX = f"{DOMAIN}://preset/"
PRESETS_DIRECTORY = f"{DOMAIN}://presets"

SERVICE_SET_PRESET = "set_preset"
SERVICE_SYNC_PRESETS = "sync_presets"
SERVICE_PLAYFI_DEBUG = "playfi_debug"
SERVICE_SAVE_PRESET = "save_preset"
SERVICE_CREATE_GROUP = "create_group"
SERVICE_DELETE_GROUP = "delete_group"
SERVICE_RENAME_GROUP = "rename_group"
SERVICE_CREATE_STEREO_PAIR = "create_stereo_pair"
SERVICE_REMOVE_STEREO_PAIR = "remove_stereo_pair"
SERVICE_RENAME_STEREO_PAIR = "rename_stereo_pair"
SERVICE_SWAP_STEREO_PAIR = "swap_stereo_pair"
SERVICE_SHARE_INPUT = "share_input"
SERVICE_STOP_SHARING = "stop_sharing"
SERVICE_CLOSE_ZONE = "close_zone"
ATTR_MEDIA = "media"
ATTR_NAME = "name"
ATTR_NEW_NAME = "new_name"
ATTR_SLOT = "slot"
ATTR_VOLUME = "volume"
ATTR_SHUFFLE = "shuffle"
ATTR_REPEAT = "repeat"
ATTR_LINKED_SPEAKERS = "linked_speakers"
ATTR_TARGETS = "targets"
ATTR_DOCUMENT = "document"
ATTR_MEMBERS = "members"
ATTR_SPOTIFY = "spotify"
ATTR_RIGHT = "right"
ATTR_INPUT = "input"

# The line-in's name on the Loewe speakers, if the speaker does not report one.
DEFAULT_INPUT = "AUX"
# A share that has just ended is cleaned up for about 6 seconds, during which
# the speaker refuses a new one ("denied-cleanup").
SHARE_CLEANUP_RETRY = 1.0
SHARE_CLEANUP_TIMEOUT = 15.0

BASE_FEATURES = (
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
)


def _command[**P](
    func: Callable[Concatenate[PlayfairMediaPlayer, P], Awaitable[None]],
) -> Callable[Concatenate[PlayfairMediaPlayer, P], Awaitable[None]]:
    """Turn speaker errors into HomeAssistantError and refresh afterwards."""

    @functools.wraps(func)
    async def wrapper(
        self: PlayfairMediaPlayer, *args: P.args, **kwargs: P.kwargs
    ) -> None:
        try:
            await func(self, *args, **kwargs)
        except (PlayfairError, PlayFiError, PyChromecastError) as err:
            raise HomeAssistantError(f"{self._label}: {err}") from err
        await self.coordinator.async_request_refresh()

    return wrapper


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PlayfairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the media player."""
    async_add_entities([PlayfairMediaPlayer(entry)])
    async_track_pairs(hass, entry, async_add_entities)
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SET_PRESET,
        {
            vol.Required(ATTR_SLOT): vol.All(vol.Coerce(int), vol.Range(min=1, max=5)),
            vol.Optional(ATTR_VOLUME): vol.Coerce(int),
            vol.Optional(ATTR_SHUFFLE): cv.boolean,
            vol.Optional(ATTR_REPEAT): cv.boolean,
            vol.Optional(ATTR_LINKED_SPEAKERS): cv.entity_ids,
        },
        "async_set_preset",
    )
    platform.async_register_entity_service(
        SERVICE_SAVE_PRESET,
        {
            vol.Required(ATTR_SLOT): vol.All(vol.Coerce(int), vol.Range(min=1, max=5)),
            vol.Optional(ATTR_MEDIA): cv.string,
            vol.Optional(ATTR_NAME): cv.string,
        },
        "async_save_preset",
    )
    platform.async_register_entity_service(
        SERVICE_SYNC_PRESETS,
        {vol.Required(ATTR_TARGETS): cv.entity_ids},
        "async_sync_presets",
    )
    platform.async_register_entity_service(
        SERVICE_CREATE_GROUP,
        {
            vol.Required(ATTR_NAME): vol.All(cv.string, vol.Strip, vol.Length(min=1)),
            vol.Required(ATTR_MEMBERS): cv.entity_ids,
            vol.Optional(ATTR_SPOTIFY, default=False): cv.boolean,
        },
        "async_create_group",
    )
    platform.async_register_entity_service(
        SERVICE_DELETE_GROUP,
        {
            vol.Required(ATTR_NAME): vol.All(cv.string, vol.Strip, vol.Length(min=1)),
            vol.Optional(ATTR_SPOTIFY, default=False): cv.boolean,
        },
        "async_delete_group",
    )
    platform.async_register_entity_service(
        SERVICE_RENAME_GROUP,
        {
            vol.Required(ATTR_NAME): vol.All(cv.string, vol.Strip, vol.Length(min=1)),
            vol.Required(ATTR_NEW_NAME): vol.All(
                cv.string, vol.Strip, vol.Length(min=1)
            ),
            vol.Optional(ATTR_SPOTIFY, default=False): cv.boolean,
        },
        "async_rename_group",
    )
    stereo_pair_schema = {
        vol.Required(ATTR_NAME): vol.All(cv.string, vol.Strip, vol.Length(min=1)),
        vol.Required(ATTR_RIGHT): cv.entity_id,
    }
    platform.async_register_entity_service(
        SERVICE_CREATE_STEREO_PAIR, stereo_pair_schema, "async_create_stereo_pair"
    )
    platform.async_register_entity_service(
        SERVICE_REMOVE_STEREO_PAIR,
        {
            vol.Inclusive(ATTR_NAME, "pair"): vol.All(
                cv.string, vol.Strip, vol.Length(min=1)
            ),
            vol.Inclusive(ATTR_RIGHT, "pair"): cv.entity_id,
        },
        "async_remove_stereo_pair",
    )
    platform.async_register_entity_service(
        SERVICE_RENAME_STEREO_PAIR,
        {vol.Required(ATTR_NAME): vol.All(cv.string, vol.Strip, vol.Length(min=1))},
        "async_rename_stereo_pair",
    )
    platform.async_register_entity_service(
        SERVICE_SWAP_STEREO_PAIR, None, "async_swap_stereo_pair"
    )
    platform.async_register_entity_service(
        SERVICE_SHARE_INPUT,
        {
            vol.Required(ATTR_MEMBERS): cv.entity_ids,
            vol.Optional(ATTR_INPUT): vol.All(cv.string, vol.Strip, vol.Length(min=1)),
        },
        "async_share_input",
    )
    platform.async_register_entity_service(
        SERVICE_STOP_SHARING, None, "async_stop_sharing"
    )
    platform.async_register_entity_service(
        SERVICE_CLOSE_ZONE, None, "async_close_zone"
    )
    platform.async_register_entity_service(
        SERVICE_PLAYFI_DEBUG,
        {vol.Required(ATTR_DOCUMENT): cv.string},
        "async_playfi_debug",
        supports_response=SupportsResponse.ONLY,
    )


def _playfi_id(udn: str) -> str:
    """A speaker's Play-Fi device id: the lower-case last group of its UDN."""
    return udn.rsplit("-", 1)[-1].lower()


class PlayfairMediaPlayer(
    CoordinatorEntity[PlayfairCoordinator], MediaPlayerEntity, RestoreEntity
):
    """A Play-Fi speaker."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_volume_step = VOLUME_STEP

    def __init__(self, entry: PlayfairConfigEntry) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self._entry = entry
        self._rt = entry.runtime_data
        dev = self._rt.device
        known = identify(dev.vendor, dev.model)
        self._attr_unique_id = dev.udn
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.udn)},
            connections={(CONNECTION_NETWORK_MAC, dev.mac)} if dev.mac else set(),
            manufacturer=known.brand if known else dev.manufacturer,
            # A brand-wide entry names a family, so keep the reported model.
            model=(known.name if known and known.models else None)
            or dev.model
            or "Play-Fi speaker",
            model_id=dev.model,
            name=dev.name,
            sw_version=dev.firmware,
        )

    async def async_will_remove_from_hass(self) -> None:
        self._rt.player = None
        await super().async_will_remove_from_hass()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (stored := await self.async_get_last_extra_data()) is not None:
            self._rt.standby.async_load(stored.as_dict())
        self._rt.player = self
        self._rt.standby.async_update()

        @callback
        def _is_spotify_event(event_data: EventStateChangedData) -> bool:
            return self._is_spotify_entity(event_data["entity_id"])

        @callback
        def _spotify_changed(_event: Event[EventStateChangedData]) -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            self.hass.bus.async_listen(
                EVENT_STATE_CHANGED, _spotify_changed, event_filter=_is_spotify_event
            )
        )

    @callback
    def async_mark_automatic(self, cause: Context | None = None) -> None:
        """Mark the next volume change as made by Home Assistant.

        Without a context it looks like a press on the speaker's own buttons,
        which the volume-button blueprint acts on.
        """
        self.async_set_context(
            Context(
                user_id=cause.user_id if cause else None,
                parent_id=(cause or Context()).id,
            )
        )

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        return RestoredExtraData(self._rt.standby.as_dict())

    @callback
    def _handle_coordinator_update(self) -> None:
        self._rt.standby.async_update()
        super()._handle_coordinator_update()

    # ---- helpers -------------------------------------------------------------

    @callback
    def _is_spotify_entity(self, entity_id: str) -> bool:
        """Whether an entity may report Spotify Connect playback on this speaker.

        Uses the configured entity if one is set, otherwise every media player
        from Home Assistant's Spotify integration (one per Spotify account).
        """
        if configured := self._entry.options.get(CONF_SPOTIFY_ENTITY):
            return entity_id == configured
        if not entity_id.startswith("media_player."):
            return False
        entry = er.async_get(self.hass).async_get(entity_id)
        return entry is not None and entry.platform == "spotify"

    @property
    def _spotify(self) -> State | None:
        """Spotify state while this speaker is the active Spotify Connect device.

        Cast and UPnP sessions take priority; Spotify Connect leaves both idle.
        """
        if (
            self._cast_active
            or self.coordinator.data.upnp.transport_state in UPNP_STATES
        ):
            return None
        name = (self.coordinator.data.speaker_name or self._rt.device.name).casefold()
        for state in self.hass.states.async_all("media_player"):
            if (
                state.state in SPOTIFY_STATES
                and (state.attributes.get("source") or "").casefold() == name
                and self._is_spotify_entity(state.entity_id)
            ):
                return state
        return None

    async def _spotify_call(self, service: str, **data: Any) -> None:
        if (spotify := self._spotify) is None:
            return
        await self.hass.services.async_call(
            "media_player",
            service,
            {"entity_id": spotify.entity_id, **data},
            blocking=True,
        )

    @property
    def _airplay_active(self) -> bool:
        """An AirPlay sender holds a session and nothing else is playing.

        The speaker only reports that a session exists, not whether it is
        paused, and exposes no track data.
        """
        data = self.coordinator.data
        return (
            data.airplay_active
            and not self._cast_active
            and data.upnp.transport_state not in UPNP_STATES
            and self._spotify is None
        )

    @property
    def _playfi(self) -> PlayFiState | None:
        """Play-Fi now-playing for a session the speaker runs itself.

        The speaker broadcasts the metadata and transport state of AirPlay and
        Spotify Connect sessions, and of other services it streams, over
        Play-Fi. This returns that state while such a session is the active
        one: AirPlay while a sender holds a session, others (a line-in share
        too) when no Cast, UPnP, AirPlay or Home Assistant Spotify session is
        active. None otherwise.
        """
        state = self.coordinator.data.playfi
        if state is None:
            return None
        if state.source == PLAYFI_AIRPLAY:
            return state if self._airplay_active else None
        if (
            self._spotify is not None
            or self._airplay_active
            or self._cast_active
            or self.coordinator.data.upnp.transport_state in UPNP_STATES
        ):
            return None
        # Spotify Connect is a backup for when Home Assistant's Spotify
        # integration is not set up: that one also has progress and seek, so
        # it takes priority (checked above).
        if state.source == PLAYFI_SPOTIFY:
            return state
        # Any other service the speaker plays (Tidal, Qobuz, radio, ...). Its
        # name may linger after playback ends, so require it to report a track
        # or to be playing.
        if playfi.source_name(state.source) and (state.has_metadata or state.playing):
            return state
        # A line-in share started from the Play-Fi app: no source, no track.
        # The AirPlay check above keeps an AirPlay session out of it.
        if playfi.is_line_in_share(state):
            return state
        return None

    @property
    def _playfi_source(self) -> str | None:
        """The display name of the Play-Fi session's source, if any."""
        if (pf := self._playfi) is None:
            return None
        if playfi.is_line_in_share(pf):
            return playfi.LINE_IN
        return playfi.source_name(pf.source)

    @property
    def _presets(self) -> list[Preset]:
        return self.coordinator.data.presets or []

    @staticmethod
    def _playfi_control(pf: PlayFiState, keyword: str) -> str | None:
        """The enabled transport control whose name mentions ``keyword``."""
        return next(
            (name for name, on in pf.controls.items() if on and keyword in name.upper()),
            None,
        )

    @property
    def _cast_active(self) -> bool:
        return self.coordinator.data.cast.active and self._rt.cast is not None

    @property
    def _track(self) -> TrackInfo:
        """UPnP track metadata, blanked when the renderer is stopped."""
        upnp = self.coordinator.data.upnp
        if upnp.transport_state not in UPNP_STATES:
            return TrackInfo()
        return upnp.track

    # ---- state ---------------------------------------------------------------

    @property
    def state(self) -> MediaPlayerState:
        data = self.coordinator.data
        if self._rt.standby.off:
            # Silent in a group that plays on. Not OFF, which would hide the
            # volume that brings the speaker back.
            return MediaPlayerState.IDLE
        if (spotify := self._spotify) is not None:
            return SPOTIFY_STATES[spotify.state]
        if self._cast_active:
            return CAST_STATES.get(data.cast.player_state or "", MediaPlayerState.IDLE)
        if (pf := self._playfi) is not None:
            return MediaPlayerState.PLAYING if pf.playing else MediaPlayerState.PAUSED
        if (leader := self._leader_state) is not None:
            # A live-group member inherits the leader's playback state: its own
            # announce names the leader but carries no metadata.
            if leader.playing:
                return MediaPlayerState.PLAYING
            if leader.pstate == playfi.PSTATE_PAUSED:
                return MediaPlayerState.PAUSED
        if self._airplay_active:
            return MediaPlayerState.ON
        return UPNP_STATES.get(data.upnp.transport_state, MediaPlayerState.IDLE)

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        # Any speaker can lead or join a live multiroom link.
        features = self._session_features | MediaPlayerEntityFeature.GROUPING
        if self._presets:
            features |= MediaPlayerEntityFeature.SELECT_SOURCE
        return features

    @property
    def _session_features(self) -> MediaPlayerEntityFeature:
        # A live-group member's own announce carries no controls; the leader's
        # does, and the commands are routed to the leader, so use its announce.
        if (pf := self._transport_state) is not None:
            # The speaker accepts play/pause/skip for its own sessions over
            # Play-Fi; expose what its transport controls advertise.
            # Verified sources keep the controls unless the speaker disables
            # them; other services get only what the speaker marks enabled.
            verified = pf.source in PLAYFI_SOURCE_NAMES
            features = SESSION_FEATURES
            if pf.controls.get("PLAY_PAUSE", verified):
                features |= (
                    MediaPlayerEntityFeature.PLAY | MediaPlayerEntityFeature.PAUSE
                )
            if pf.controls.get("NEXT", verified):
                features |= MediaPlayerEntityFeature.NEXT_TRACK
            if pf.controls.get("PREVIOUS", verified):
                features |= MediaPlayerEntityFeature.PREVIOUS_TRACK
            # Shuffle and repeat only when the speaker offers them for the
            # session; their <selected> flag is the current state.
            if self._playfi_control(pf, "SHUFFLE"):
                features |= MediaPlayerEntityFeature.SHUFFLE_SET
            if self._playfi_control(pf, "REPEAT"):
                features |= MediaPlayerEntityFeature.REPEAT_SET
            return features
        if self._airplay_active:
            return SESSION_FEATURES
        features = BASE_FEATURES
        data = self.coordinator.data
        if self._cast_active:
            cast = data.cast
            if cast.supports_seek:
                features |= MediaPlayerEntityFeature.SEEK
            if cast.supports_next:
                features |= MediaPlayerEntityFeature.NEXT_TRACK
            if cast.supports_previous:
                features |= MediaPlayerEntityFeature.PREVIOUS_TRACK
            return features
        if (spotify := self._spotify) is not None:
            features |= (
                MediaPlayerEntityFeature.NEXT_TRACK
                | MediaPlayerEntityFeature.PREVIOUS_TRACK
            )
            if spotify.attributes.get("media_duration"):
                features |= MediaPlayerEntityFeature.SEEK
            return features
        upnp = data.upnp
        features |= (
            MediaPlayerEntityFeature.NEXT_TRACK
            | MediaPlayerEntityFeature.PREVIOUS_TRACK
        )
        if "Seek" in upnp.actions and upnp.duration:
            features |= MediaPlayerEntityFeature.SEEK
        if upnp.play_mode in PLAY_MODES:
            features |= (
                MediaPlayerEntityFeature.SHUFFLE_SET
                | MediaPlayerEntityFeature.REPEAT_SET
            )
        return features

    # The speaker's own Play-Fi broadcast comes first: it announces every
    # change from its buttons within about a second. Seen on hardware: one
    # MR5's Cast receiver kept reporting volume 0 while its buttons moved the
    # level from 7 to 27, so the volume never changed in Home Assistant. Cast
    # comes next; the UPnP RenderingControl volume is only a per-session DLNA
    # value that the firmware may ignore, so it is the last resort.
    def _announced_volume(self) -> tuple[int | None, bool | None]:
        data = self.coordinator.data
        if data.playfi is None or (
            time.monotonic() - self.coordinator.playfi_seen >= ALIVE_WINDOW
        ):
            return None, None
        return announced_volume(data.playfi)

    @property
    def volume_level(self) -> float | None:
        level, _ = self._announced_volume()
        if level is not None:
            return level / 100
        data = self.coordinator.data
        if data.cast.connected and data.cast.volume is not None:
            return round(data.cast.volume, 2)
        vol = data.upnp.volume
        return None if vol is None else vol / 100

    @property
    def is_volume_muted(self) -> bool | None:
        _, muted = self._announced_volume()
        if muted is not None:
            return muted
        data = self.coordinator.data
        if data.cast.connected and data.cast.muted is not None:
            return data.cast.muted
        return data.upnp.muted

    @property
    def source(self) -> str | None:
        if self._rt.standby.off:
            return None
        data = self.coordinator.data
        if self._cast_active:
            return (
                f"Chromecast: {data.cast.app_name}"
                if data.cast.app_name
                else "Chromecast"
            )
        if self._spotify is not None:
            return "Spotify Connect"
        if self._playfi is not None:
            return self._playfi_source
        if (leader := self._leader_state) is not None:
            if playfi.is_line_in_share(leader):
                return playfi.LINE_IN
            if name := playfi.source_name(leader.source):
                return name
        if self._airplay_active:
            return "AirPlay"
        if self.state == MediaPlayerState.IDLE:
            return None
        medium = data.upnp.play_medium
        return PLAY_MEDIUM_NAMES.get(medium or "", medium)

    @property
    def source_list(self) -> list[str] | None:
        """The speaker's stored presets; selecting one plays it."""
        return [p.label for p in self._presets] or None

    @property
    def app_name(self) -> str | None:
        if self._rt.standby.off:
            return None
        if (pf := self._playfi) is not None and pf.source != PLAYFI_AIRPLAY:
            return "Spotify" if pf.source == PLAYFI_SPOTIFY else self.source
        if (
            (leader := self._leader_state) is not None
            and leader.source != PLAYFI_AIRPLAY
            and playfi.source_name(leader.source)
        ):
            return "Spotify" if leader.source == PLAYFI_SPOTIFY else self.source
        if self._airplay_active:
            return "AirPlay"
        return self.coordinator.data.cast.app_name if self._cast_active else None

    @property
    def media_content_type(self) -> MediaType | None:
        return MediaType.MUSIC if self.media_title else None

    @property
    def media_content_id(self) -> str | None:
        if self._cast_active or not (uri := self._track.uri):
            return None
        # Home Assistant media URLs carry a signature (authSig) in the query, and
        # entity state is visible to every user and kept in history.
        return re.split(r"[?#]", uri, maxsplit=1)[0]

    @property
    def media_title(self) -> str | None:
        if self._rt.standby.off:
            return None
        data = self.coordinator.data
        if (spotify := self._spotify) is not None:
            return spotify.attributes.get("media_title")
        if self._cast_active:
            return data.cast.title
        if (pf := self._playfi) is not None:
            # Radio streams may report only the station; a line-in share
            # reports nothing but where it plays from.
            if playfi.is_line_in_share(pf):
                return playfi.LINE_IN
            return pf.track or pf.station
        if (leader := self._leader_state) is not None:
            return leader.track or leader.station
        return self._track.title

    @property
    def media_artist(self) -> str | None:
        if self._rt.standby.off:
            return None
        data = self.coordinator.data
        if (spotify := self._spotify) is not None:
            return spotify.attributes.get("media_artist")
        if self._cast_active:
            return data.cast.artist
        if (pf := self._playfi) is not None:
            return pf.artist
        if (leader := self._leader_state) is not None:
            return leader.artist
        return self._track.artist

    @property
    def media_album_name(self) -> str | None:
        if self._rt.standby.off:
            return None
        data = self.coordinator.data
        if (spotify := self._spotify) is not None:
            return spotify.attributes.get("media_album_name")
        if self._cast_active:
            return data.cast.album
        if (pf := self._playfi) is not None:
            return pf.album
        if (leader := self._leader_state) is not None:
            return leader.album
        return self._track.album

    @property
    def media_album_artist(self) -> str | None:
        data = self.coordinator.data
        return data.cast.album_artist if self._cast_active else self._track.album_artist

    @property
    def media_image_url(self) -> str | None:
        if self._rt.standby.off:
            return None
        data = self.coordinator.data
        if (spotify := self._spotify) is not None:
            # The Spotify entity only exposes a proxied picture path in its
            # state, so read the real cover URL from the entity itself.
            component = self.hass.data.get("media_player")
            entity = component.get_entity(spotify.entity_id) if component else None
            return getattr(entity, "media_image_url", None)
        if self._cast_active:
            return data.cast.image_url
        if (pf := self._playfi) is not None:
            host = self._rt.speaker.host
            if pf.source == PLAYFI_AIRPLAY and not pf.image_url:
                return playfi.airplay_image_url(pf, host, PLAYFI_IMAGE_PORT)
            return playfi.resolve_image_url(pf.image_url, host, PLAYFI_IMAGE_PORT)
        if (leader_rt := self._member_leader) is not None:
            leader = self._announce(leader_rt)
            host = leader_rt.speaker.host
            if leader is not None:
                if leader.source == PLAYFI_AIRPLAY and not leader.image_url:
                    return playfi.airplay_image_url(leader, host, PLAYFI_IMAGE_PORT)
                return playfi.resolve_image_url(
                    leader.image_url, host, PLAYFI_IMAGE_PORT
                )
        return self._track.image_url

    @property
    def media_image_remotely_accessible(self) -> bool:
        # Cover art often lives on the speaker's LAN address; let HA proxy it.
        return False

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        # Only the Spotify entity's URL is trusted; every other source's URL
        # can be set by anything on the LAN, so it goes through the guarded fetch.
        if self._spotify is not None:
            return await super().async_get_media_image()
        if (url := self.media_image_url) is None:
            return None, None
        # A member's cover belongs to the leader, and the guarded fetch only
        # trusts the speaker's own host or a public address. Fetch through the
        # leader's client so its host is the one being checked.
        owner = self._member_leader or self._rt
        state = self._announce(owner)
        if state is not None and state.source == PLAYFI_AIRPLAY:
            # Home Assistant caches by URL, so fetching before the speaker has
            # swapped its picture would keep the last track's for this one.
            elapsed = time.monotonic() - owner.coordinator.playfi_track_changed
            if elapsed < AIRPLAY_ART_SETTLE:
                await asyncio.sleep(AIRPLAY_ART_SETTLE - elapsed)
        return await owner.speaker.async_get_image(url) or (None, None)

    @property
    def media_duration(self) -> int | None:
        data = self.coordinator.data
        if (spotify := self._spotify) is not None:
            return spotify.attributes.get("media_duration")
        if self._cast_active:
            return int(data.cast.duration) if data.cast.duration else None
        if self._playfi is not None:
            return None
        return data.upnp.duration

    @property
    def media_position(self) -> int | None:
        data = self.coordinator.data
        if (spotify := self._spotify) is not None:
            return spotify.attributes.get("media_position")
        if self._cast_active:
            return int(data.cast.position) if data.cast.position is not None else None
        if self._playfi is not None:
            return None
        return data.upnp.position

    @property
    def media_position_updated_at(self) -> datetime | None:
        data = self.coordinator.data
        if (spotify := self._spotify) is not None:
            updated = spotify.attributes.get("media_position_updated_at")
            return (
                dt_util.parse_datetime(updated) if isinstance(updated, str) else updated
            )
        ts = data.cast.position_updated if self._cast_active else data.upnp_updated
        if ts is None or self.media_position is None:
            return None
        return dt_util.utc_from_timestamp(ts)

    @property
    def shuffle(self) -> bool | None:
        if (pf := self._transport_state) is not None:
            name = self._playfi_control(pf, "SHUFFLE")
            return pf.selected.get(name, False) if name else None
        mode = PLAY_MODES.get(self.coordinator.data.upnp.play_mode or "")
        if mode is None or self._cast_active or self._spotify or self._playfi:
            return None
        return mode[0]

    @property
    def repeat(self) -> RepeatMode | None:
        if (pf := self._transport_state) is not None:
            name = self._playfi_control(pf, "REPEAT")
            if name is None:
                return None
            return RepeatMode.ALL if pf.selected.get(name) else RepeatMode.OFF
        mode = PLAY_MODES.get(self.coordinator.data.upnp.play_mode or "")
        if mode is None or self._cast_active or self._spotify or self._playfi:
            return None
        return mode[1]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        return {
            "play_fi_medium": data.upnp.play_medium,
            "upnp_transport_state": data.upnp.transport_state,
            "upnp_reachable": data.upnp_reachable,
            "cast_app_id": data.cast.app_id,
            "cast_connected": data.cast.connected,
            "airplay_session": data.airplay_active,
            "spotify_entity": spotify.entity_id if (spotify := self._spotify) else None,
            "playfi_source": data.playfi.source if data.playfi else None,
            # Play-Fi multiroom group, from the speaker's broadcast: the
            # leader's Play-Fi id on a member, the session holder on a leader.
            "playfi_linked_to": data.playfi.linked if data.playfi else None,
            # The live group's leader as an entity, on the leader and its
            # members; None when not grouped or the leader is not loaded.
            "group_leader": next(iter(self._live_group()), None),
            # In a live group, but turned off there (volume 0).
            "group_standby": self._rt.standby.off,
            "playfi_paired": data.playfi.paired if data.playfi else None,
            # Saved groups (as the Play-Fi app shows them), from the broadcast.
            "playfi_groups": [g.name for g in pf.groups] if (pf := data.playfi) else [],
            "spotify_groups": [g.name for g in pf.spotify_groups] if pf else [],
            # The Power Sleep Timer; None on a speaker that has none.
            "power_sleep_mode": pf.power_sleep_mode if pf else None,
            # False on a model without preset buttons, which cannot hold
            # presets; the presets card and sync leave such speakers out.
            "preset_buttons": self._preset_buttons,
        }

    @property
    def _label(self) -> str:
        """The speaker's name for messages; the entity itself has no name."""
        device = self.device_entry
        if device is not None and (name := device.name_by_user or device.name):
            return name
        return self._rt.device.name

    @property
    def _preset_buttons(self) -> bool:
        return has_preset_buttons(self._rt.device.vendor, self._rt.device.model)

    def _require_preset_buttons(self) -> None:
        if not self._preset_buttons:
            raise ServiceValidationError(
                f"{self._label} has no preset buttons. Play-Fi keeps favourites only "
                "on speakers that have them, so presets cannot be saved or changed "
                "on this speaker."
            )

    # ---- commands ------------------------------------------------------------

    @_command
    async def async_media_play(self) -> None:
        if self._playfi is not None or self._member_leader is not None:
            await async_send_transport(
                self._transport_rt.speaker.host, playfi.TRANSPORT_PLAY
            )
            return
        if self._spotify is not None:
            await self._spotify_call("media_play")
            return
        if self._cast_active:
            await self._rt.cast.async_play()  # type: ignore[union-attr]
        else:
            await self._rt.speaker.async_play()

    @_command
    async def async_media_pause(self) -> None:
        self._cancel_preset_followups()
        if self._playfi is not None or self._member_leader is not None:
            await async_send_transport(
                self._transport_rt.speaker.host, playfi.TRANSPORT_PAUSE
            )
            return
        if self._spotify is not None:
            await self._spotify_call("media_pause")
            return
        if self._cast_active:
            await self._rt.cast.async_pause()  # type: ignore[union-attr]
        else:
            await self._rt.speaker.async_pause()

    @_command
    async def async_media_stop(self) -> None:
        self._cancel_preset_followups()
        if self._spotify is not None:
            await self._spotify_call("media_pause")
            return
        if self._cast_active:
            await self._rt.cast.async_stop_media()  # type: ignore[union-attr]
        else:
            await self._rt.speaker.async_stop()

    @_command
    async def async_media_next_track(self) -> None:
        if self._playfi is not None or self._member_leader is not None:
            await async_send_transport(
                self._transport_rt.speaker.host, playfi.TRANSPORT_NEXT
            )
            return
        if self._spotify is not None:
            await self._spotify_call("media_next_track")
            return
        if self._cast_active:
            await self._rt.cast.async_next()  # type: ignore[union-attr]
        else:
            await self._rt.speaker.async_next()

    @_command
    async def async_media_previous_track(self) -> None:
        if self._playfi is not None or self._member_leader is not None:
            await async_send_transport(
                self._transport_rt.speaker.host, playfi.TRANSPORT_PREVIOUS
            )
            return
        if self._spotify is not None:
            await self._spotify_call("media_previous_track")
            return
        if self._cast_active:
            await self._rt.cast.async_previous()  # type: ignore[union-attr]
        else:
            await self._rt.speaker.async_previous()

    @_command
    async def async_media_seek(self, position: float) -> None:
        if self._spotify is not None:
            await self._spotify_call("media_seek", seek_position=position)
            return
        if self._cast_active:
            await self._rt.cast.async_seek(position)  # type: ignore[union-attr]
        else:
            await self._rt.speaker.async_seek(position)

    async def async_set_volume_level(self, volume: float) -> None:
        # In a live group, 0 switches the speaker off and more switches it on.
        self._rt.standby.async_user_volume(volume)
        await self.async_apply_volume(volume)

    @_command
    async def async_apply_volume(self, volume: float) -> None:
        """Set the volume, whoever asks for it."""
        if self._rt.cast is not None and await self._rt.cast.async_set_volume(volume):
            return
        if self._member_leader is not None:
            # A live-group member's UPnP volume is per-session and can be
            # ignored; query 56 to the member itself is the verified route.
            level = round(volume * 100)
            own_id = self._group_id(self._rt)
            internal = level
            if (
                (pf := self.coordinator.data.playfi) is not None
                and pf.volume_internal is not None
            ):
                internal = pf.volume_internal
            try:
                await async_send_volume(
                    self._rt.speaker.host, own_id, level, internal
                )
                return
            except PlayFiError:
                _LOGGER.debug(
                    "%s: query 56 failed, falling back to UPnP",
                    self._label,
                    exc_info=True,
                )
        else:
            # The UPnP volume is per session too and ignored while idle; query
            # 17 sets the speaker's own volume.
            try:
                await async_set_own_volume(self._rt.speaker.host, round(volume * 100))
                return
            except PlayFiError:
                _LOGGER.debug(
                    "%s: query 17 failed, falling back to UPnP",
                    self._label,
                    exc_info=True,
                )
        await self._rt.speaker.async_set_volume(round(volume * 100))

    @_command
    async def async_mute_volume(self, mute: bool) -> None:
        if self._rt.cast is not None and await self._rt.cast.async_set_mute(mute):
            return
        await self._rt.speaker.async_set_mute(mute)

    @_command
    async def async_set_shuffle(self, shuffle: bool) -> None:
        if self._playfi is not None or self._member_leader is not None:
            code = playfi.TRANSPORT_SHUFFLE_ON if shuffle else playfi.TRANSPORT_SHUFFLE_OFF
            await async_send_transport(self._transport_rt.speaker.host, code)
            return
        await self._set_play_mode(shuffle, self.repeat or RepeatMode.OFF)

    @_command
    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        if self._playfi is not None or self._member_leader is not None:
            # Play-Fi has only repeat on and off; repeat one turns it on.
            code = (
                playfi.TRANSPORT_REPEAT_OFF
                if repeat == RepeatMode.OFF
                else playfi.TRANSPORT_REPEAT_ON
            )
            await async_send_transport(self._transport_rt.speaker.host, code)
            return
        await self._set_play_mode(bool(self.shuffle), repeat)

    @_command
    async def async_select_source(self, source: str) -> None:
        preset = next((p for p in self._presets if p.label == source), None)
        if preset is None:
            raise HomeAssistantError(f"{self._label}: unknown preset {source!r}")
        if self._rt.standby.off:
            await self._rt.standby.async_switch_on()
        await self._play_preset(preset.slot)

    async def _play_preset(self, slot: int) -> None:
        """Play the preset stored in ``slot`` (its button number).

        The play command takes the position in the store, which shifts when a
        preset is added or deleted, and the speaker accepts any position. So
        read the store fresh and map the slot to its current position.
        """
        # A newer preset replaces whatever the previous one still had to do.
        generation = self._rt.cancel_preset_followup()
        presets = await self.coordinator.async_reload_presets()
        preset = next((p for p in presets or [] if p.slot == slot), None)
        if preset is None:
            raise HomeAssistantError(f"{self._label}: no preset in slot {slot}")
        host = self._rt.speaker.host
        self.coordinator.async_expect_preset(preset)
        await async_play_preset(host, preset.position)
        if generation != self._rt.preset_generation:
            # Stopped, closed or replaced while the command was on its way.
            return
        self._rt.preset_task = self._entry.async_create_background_task(
            self.hass,
            self._ensure_preset_started(host, preset),
            f"{DOMAIN}_preset_start",
        )

    def _cancel_preset_followups(self) -> None:
        """Stop a pending preset follow-up from undoing what the user does next.

        It would send play after a pause or close zone, or link speakers again
        after an unjoin. On a group member the follow-up is the leader's.
        """
        self._rt.cancel_preset_followup()
        if (leader := self._member_leader) is not None:
            leader.cancel_preset_followup()

    async def _ensure_preset_started(self, host: str, preset: Preset) -> None:
        await asyncio.sleep(PRESET_START_CHECK)
        try:
            if await async_get_session_state(host) == "available":
                await async_send_transport(host, playfi.TRANSPORT_PLAY)
        except PlayFiError:
            _LOGGER.debug("Preset start check failed", exc_info=True)
        await self._restore_preset_group(host, preset)

    async def _restore_preset_group(self, host: str, preset: Preset) -> None:
        """Link the speakers stored with a preset and restore its play mode.

        Query 66 starts the preset on this speaker only; the preset's
        ``linkeddeviceids`` and ``devicevolumes`` are stored metadata and are
        not acted on. A physical preset button links them itself, so do the
        same here: wait for the session, link each stored speaker, set it to
        the leader's level, then apply the stored shuffle and repeat.

        Everything is best-effort. A speaker that already leads a session or
        follows another leader is left alone, and a failed link or volume does
        not fail the preset itself.
        """
        own_id = self._group_id(self._rt)
        links = [
            device_id
            for device_id in dict.fromkeys(preset.linked_device_ids)
            if device_id != own_id
        ]
        if not links and preset.shuffle is None and preset.repeat is None:
            return
        if not await self._wait_for_preset_session(host):
            _LOGGER.debug(
                "%s: preset %s did not start a session; not restoring its group",
                self._label,
                preset.slot,
            )
            return
        leader = self._announce(self._rt)
        # announced_volume() unwraps the mute sentinel to the level the speaker
        # keeps; sending 255 would mute the member instead of aligning it.
        level = announced_volume(leader)[0] if leader is not None else None
        if level == 0:
            # Just switched on again, and not announced yet.
            level = self._rt.standby.old_level
        for device_id in links:
            member = self._speaker_by_id(device_id)
            if member is None:
                _LOGGER.debug(
                    "%s: preset %s names %s, which is not a loaded Play-Fi speaker",
                    self._label,
                    preset.slot,
                    device_id,
                )
                continue
            announce = self._announce(member)
            if announce is not None and announce.linked not in (None, own_id):
                # Already in another live group; do not take it over.
                continue
            if announce is not None and announce.paired and not announce.linked:
                # Holds a session of its own; the group would interrupt it.
                continue
            if announce is None or announce.linked != own_id:
                try:
                    await async_remote_link(host, device_id)
                except PlayFiError as err:
                    _LOGGER.debug(
                        "%s: could not link %s for preset %s: %s",
                        self._label,
                        device_id,
                        preset.slot,
                        err,
                    )
                    continue
            if level is not None:
                # Query 56 is verified for a speaker setting its own level
                # (PROBES 2026-11-18), so send it to the member itself rather
                # than to the leader for a peer it may not have linked yet.
                internal = (
                    announce.volume_internal
                    if announce is not None and announce.volume_internal is not None
                    else level
                )
                try:
                    await async_send_volume(
                        member.speaker.host, device_id, level, internal
                    )
                except PlayFiError:
                    _LOGGER.debug(
                        "%s: could not set the volume of %s",
                        self._label,
                        device_id,
                        exc_info=True,
                    )
        if preset.shuffle is not None:
            await self._preset_transport(
                host,
                playfi.TRANSPORT_SHUFFLE_ON
                if preset.shuffle
                else playfi.TRANSPORT_SHUFFLE_OFF,
            )
        if preset.repeat is not None:
            if preset.shuffle is not None:
                # The speaker denies the second of two back-to-back transport
                # commands, so the repeat would otherwise be lost.
                await asyncio.sleep(PRESET_TRANSPORT_GAP)
            await self._preset_transport(
                host,
                playfi.TRANSPORT_REPEAT_ON
                if preset.repeat
                else playfi.TRANSPORT_REPEAT_OFF,
            )

    async def _wait_for_preset_session(self, host: str) -> bool:
        """Wait until the speaker holds a session that a link can attach to."""
        deadline = time.monotonic() + PRESET_GROUP_TIMEOUT
        while time.monotonic() < deadline:
            try:
                if await async_get_session_state(host) == "paired":
                    await asyncio.sleep(PRESET_GROUP_SETTLE)
                    return True
            except PlayFiError:
                return False
            await asyncio.sleep(1.0)
        return False

    async def _preset_transport(self, host: str, code: int) -> None:
        """Send one transport toggle, retrying once if the speaker denies it.

        The speaker occasionally denies a toggle while it is still settling
        into the new session (seen on hardware as repeat denied in all three
        tries of one run, then granted every time once the group had formed).
        """
        for attempt in range(2):
            try:
                await async_send_transport(host, code)
                return
            except PlayFiError:
                if attempt:
                    _LOGGER.debug(
                        "%s: preset transport %s failed twice", self._label, code,
                        exc_info=True,
                    )
                    return
                await asyncio.sleep(PRESET_TRANSPORT_GAP)

    # ---- preset writes (Play-Fi query 61) -----------------------------------

    def _speaker_ids(self, entity_ids: list[str]) -> list[str]:
        """Play-Fi device ids (lower-case UDN suffix) of this integration's
        media players."""
        registry = er.async_get(self.hass)
        ids = []
        for entity_id in entity_ids:
            entry = registry.async_get(entity_id)
            if entry is None or entry.platform != DOMAIN:
                raise HomeAssistantError(f"{entity_id} is not a Play-Fi speaker of this integration")
            ids.append(_playfi_id(entry.unique_id))
        return ids

    async def _preset_in_slot(self, slot: int) -> Preset:
        presets = await self.coordinator.async_reload_presets()
        if presets is None:
            raise HomeAssistantError(f"{self._label}: could not read the presets")
        preset = next((p for p in presets if p.slot == slot), None)
        if preset is None:
            raise HomeAssistantError(f"{self._label}: no preset in slot {slot}")
        return preset

    @_command
    async def async_set_preset(
        self,
        slot: int,
        volume: int | None = None,
        shuffle: bool | None = None,
        repeat: bool | None = None,
        linked_speakers: list[str] | None = None,
    ) -> None:
        """Change a stored preset's volume, shuffle, repeat or linked speakers.

        ``linked_speakers`` replaces the speakers saved with the preset; an
        empty list unlinks them all. The preset's own speaker is never listed,
        as with a preset saved from the button.
        """
        self._require_preset_buttons()
        preset = await self._preset_in_slot(slot)
        changes: dict[str, str | int] = {}
        if volume is not None:
            changes["primaryvolume"] = volume
        if shuffle is not None:
            changes["shufflemode"] = int(shuffle)
        if repeat is not None:
            changes["repeatmode"] = int(repeat)
        if linked_speakers is not None:
            own = _playfi_id(self._rt.device.udn)
            ids = [i for i in self._speaker_ids(linked_speakers) if i != own]
            level = volume if volume is not None else preset.primary_volume
            changes["linkeddeviceids"] = playfi.join_list(ids)
            changes["devicevolumes"] = playfi.join_list(
                [level if level is not None else 0] * len(ids)
            )
        if not changes:
            return
        await async_save_preset(
            self._rt.speaker.host, playfi.preset_fields(preset, **changes)
        )
        await self.coordinator.async_reload_presets()

    @_command
    async def async_save_preset(
        self, slot: int, media: str | None = None, name: str | None = None
    ) -> None:
        """Save a Spotify playlist, album, artist or track to a preset button.

        ``media`` is a Spotify URI or open.spotify.com link; without it, what
        Spotify plays now is saved (the playlist or album it plays from, on
        any device, including a Music Assistant group). The new record starts
        from one the speaker saved itself, so the store must hold a preset
        saved from a button. The button keeps its volume, shuffle and repeat;
        linked speakers are cleared.
        """
        self._require_preset_buttons()
        if media:
            if (uri := spotify_uri(media)) is None:
                raise HomeAssistantError(f"Not a Spotify link or URI: {media}")
            item = SpotifyItem(uri, name)
        else:
            configured = self._entry.options.get(CONF_SPOTIFY_ENTITY)
            item = now_playing(self.hass, spotify_entities(self.hass, configured))
            if item is None:
                raise HomeAssistantError(
                    "Nothing is playing on Spotify; play something or give a Spotify link"
                )
            if name:
                item = replace(item, name=name)
        presets = await self.coordinator.async_reload_presets()
        if presets is None:
            raise HomeAssistantError(f"{self._label}: could not read the presets")
        template = next((p for p in presets if p.slot == slot), None) or next(
            (p for p in presets if p.service == PLAYFI_SPOTIFY), None
        )
        if template is None:
            raise ServiceValidationError(
                f"{self._label} has no favourite saved from its buttons yet, and the "
                "speaker accepts new ones only after that. Play something on the "
                "speaker with Spotify Connect, hold one of its preset buttons until "
                "it confirms, then try again."
            )
        label = item.name or item.track or ""
        fields = playfi.preset_fields(
            template,
            id=slot,
            playlisttoken=item.uri,
            stationid=label,
            trackname=item.track or label,
            artist=item.artist or "",
            album=item.album or "",
            imageurl=item.image_url or "",
            trackindex=0,
            trackoffset=0,
            linkeddeviceids="",
            devicevolumes="",
        )
        await async_save_preset(self._rt.speaker.host, fields)
        await self.coordinator.async_reload_presets()

    # ---- live multiroom link -------------------------------------------------

    @staticmethod
    def _announce(rt: PlayfairRuntimeData) -> PlayFiState | None:
        """A speaker's live announce, for grouping.

        A speaker that went offline keeps its last announce, which would hold
        it in its old group forever; past ALIVE_WINDOW it no longer counts.
        """
        return rt.coordinator.live_playfi

    @property
    def _member_leader(self) -> PlayfairRuntimeData | None:
        """The loaded leader of the live group this speaker is a member of.

        A member's own announce carries the leader's Play-Fi id in
        ``<linked>`` but no track data. When the leader is loaded, its announce
        is used to show what the group plays on the member entity.
        """
        pf = self._announce(self._rt)
        if pf is None or not pf.linked:
            return None
        leader = self._speaker_by_id(pf.linked)
        return leader if leader is not None and leader is not self._rt else None

    @property
    def _leader_state(self) -> PlayFiState | None:
        """The leader's live announce, when this speaker follows it."""
        leader = self._member_leader
        return self._announce(leader) if leader is not None else None

    @property
    def _transport_rt(self) -> PlayfairRuntimeData:
        """The speaker a transport command has to go to.

        A live-group member refuses play, next and previous (``denied``) and
        accepts pause without acting on it, because the session belongs to the
        leader. Sending the command to the leader controls the whole group, so
        a member's transport is routed there. Volume and mute stay local.
        """
        return self._member_leader or self._rt

    @property
    def _transport_state(self) -> PlayFiState | None:
        """The announce that carries the transport controls for this speaker."""
        return self._leader_state or self._playfi

    def _speaker_by_id(self, device_id: str) -> PlayfairRuntimeData | None:
        return next(
            (
                rt
                for rt in self._loaded_speakers()
                if playfi.playfi_id(rt.device.udn) == device_id
            ),
            None,
        )

    def _entity_id(self, rt: PlayfairRuntimeData) -> str | None:
        return er.async_get(self.hass).async_get_entity_id(
            "media_player", DOMAIN, rt.device.udn
        )

    def _live_group(self, *, heard: bool = False) -> list[str]:
        """The entity ids of the live group this speaker is in, leader first.

        Empty when alone, or when the leader is not a loaded speaker: HA and
        Music Assistant take the first entry for the leader, so a member must
        not come first then. ``heard`` leaves out the speakers that are off in
        the group; a leader that is off is not first either, which is fine for
        :meth:`async_join_players`, as it takes any speaker of the group.
        """
        return [
            entity_id
            for rt in group_of(self.hass, self._rt)
            if not (heard and rt.standby.off)
            and (entity_id := self._entity_id(rt)) is not None
        ]

    @property
    def group_members(self) -> list[str] | None:
        """The speakers heard in this speaker's live group, leader first."""
        if self.hass is None or playfi.playfi_id(self._rt.device.udn) is None:
            return None
        heard = self._live_group(heard=True)
        # Off in its group, or the only one heard, it looks like on its own.
        return heard if len(heard) > 1 and self.entity_id in heard else []

    async def async_join_players(self, group_members: list[str]) -> None:
        """Link speakers to this one's live group, or switch them on in it.

        This speaker leads, and must be playing. If it follows another one,
        that one links them. A leader that is off in its group comes back when
        it is listed itself.
        """
        pf = self._announce(self._rt)
        if pf is not None and pf.linked:
            if (leader := self._member_leader) is None or leader.player is None:
                raise ServiceValidationError(
                    f"{self._rt.device.name} follows a speaker that is not "
                    "available in Home Assistant, so nothing can join it"
                )
            if self._context is not None:
                leader.player.async_set_context(self._context)
            await leader.player.async_join_players(group_members)
            return
        source = playfi.ungroupable_source(
            pf, airplay_active=self.coordinator.data.airplay_active
        )
        if source is not None:
            raise ServiceValidationError(
                f"{self._rt.device.name} plays {source}, which grouped speakers "
                "cannot follow. Start Spotify, a favourite or a Play-Fi app "
                "service on it first, or use a Music Assistant group"
            )
        if (followers := self._share_followers(self._rt)) is not None:
            if new := [e for e in group_members if e not in (*followers, self.entity_id)]:
                await self.async_share_input([*followers, *new])
            return
        own_id = playfi.playfi_id(self._rt.device.udn)
        for entity_id in dict.fromkeys(group_members):
            rt = self._speaker_runtime(entity_id)
            announce = self._announce(rt)
            if rt is self._rt or (
                # Linking again would set it to this speaker's volume.
                announce is not None
                and announce.linked == own_id
                and not rt.standby.leaving
            ):
                if rt.standby.off:
                    if rt is not self._rt and rt.player is not None:
                        rt.player.async_mark_automatic(self._context)
                    await rt.standby.async_switch_on()
                continue
            try:
                await async_remote_link(self._rt.speaker.host, self._group_id(rt))
            except PlayFiError as err:
                raise HomeAssistantError(
                    f"{self._rt.device.name} refused to link {rt.device.name} "
                    f"({err}). The leader has to be playing first."
                ) from err
            rt.standby.async_joined(self._rt)

    async def async_unjoin_player(self) -> None:
        """Leave the live group; the music goes on for the others.

        A member is unlinked. A leader holds the music for everyone and cannot
        hand it over, so it only goes silent (see :mod:`.standby`).
        """
        self._cancel_preset_followups()
        pf = self._announce(self._rt)
        if pf is not None and pf.linked:
            leader = self._speaker_by_id(pf.linked)
            if leader is None:
                raise HomeAssistantError(
                    f"The leader {pf.linked} is not a loaded Play-Fi speaker"
                )
            if (followers := self._share_followers(leader)) is not None:
                rest = [e for e in followers if e != self.entity_id]
                if leader.player is None:
                    raise HomeAssistantError(f"{leader.device.name} is not available")
                if rest:
                    await leader.player.async_share_input(rest)
                else:
                    await leader.player.async_stop_sharing()
                return
            member_id = self._group_id(self._rt)
            try:
                await async_remote_unlink(leader.speaker.host, member_id)
            except PlayFiError as err:
                raise HomeAssistantError(
                    f"{leader.device.name} refused to unlink {member_id}: {err}"
                ) from err
            self._rt.standby.async_left(leader)
        elif self._share_followers(self._rt) is not None:
            await self.async_stop_sharing()
        elif self._rt.standby.grouped and not self._rt.standby.off:
            await self._rt.standby.async_switch_off()

    async def async_playfi_debug(self, document: str) -> dict[str, Any]:
        """Send a status or group query to the speaker and return its reply."""
        try:
            replies = await async_debug_command(self._rt.speaker.host, document)
        except PlayFiError as err:
            raise HomeAssistantError(str(err)) from err
        return {"replies": replies, "device_id": _playfi_id(self._rt.device.udn)}

    def _speaker_runtime(self, entity_id: str) -> PlayfairRuntimeData:
        """The runtime data of another loaded speaker, by media player entity."""
        reg = er.async_get(self.hass).async_get(entity_id)
        if reg is not None and reg.platform == DOMAIN and is_pair_id(reg.unique_id):
            raise ServiceValidationError(
                f"{entity_id} is a stereo pair; pick its two speakers instead"
            )
        entry = (
            self.hass.config_entries.async_get_entry(reg.config_entry_id)
            if reg is not None and reg.platform == DOMAIN and reg.config_entry_id
            else None
        )
        if entry is None or getattr(entry, "runtime_data", None) is None:
            raise ServiceValidationError(
                f"{entity_id} is not a loaded Play-Fi speaker of this integration"
            )
        return entry.runtime_data

    def _loaded_speakers(self) -> list[PlayfairRuntimeData]:
        return loaded_speakers(self.hass)

    @staticmethod
    def _group_id(rt: PlayfairRuntimeData) -> str:
        if (device_id := playfi.playfi_id(rt.device.udn)) is None:
            raise HomeAssistantError(f"{rt.device.name}: no Play-Fi id in {rt.device.udn}")
        return device_id

    async def async_create_group(
        self, name: str, members: list[str], spotify: bool = False
    ) -> None:
        """Save a group on its speakers, led by this one, as the Play-Fi app does.

        A speaker group is a saved selection for the Play-Fi app; a Spotify
        group appears in Spotify as one speaker that plays on every member.
        """
        if len(name) > playfi.MAX_NAME_LENGTH:
            raise ServiceValidationError(
                f"Group names can have at most {playfi.MAX_NAME_LENGTH} characters"
            )
        others = [self._speaker_runtime(e) for e in dict.fromkeys(members)]
        others = [rt for rt in others if rt is not self._rt]
        if not others:
            raise ServiceValidationError("A group needs at least one other speaker")
        speakers = [self._rt, *others]
        ids = [self._group_id(rt) for rt in speakers]
        leader = ids[0]
        for rt, device_id in zip(speakers, ids, strict=True):
            if spotify:
                document = playfi.service_group_command(
                    playfi.QUERY_SERVICE_GROUP_ADD, device_id, name, leader, ids
                )
            else:
                # The leader is named only to the leader; members get "0".
                document = playfi.group_command(
                    playfi.QUERY_GROUP_ADD, device_id, name,
                    leader=leader if device_id == leader else "0",
                )
            await self._send_group(rt, document)
        # Saving a group again with fewer members drops the others: a speaker
        # that still holds the group but is no longer listed gets it deleted.
        for rt in self._loaded_speakers():
            if rt in speakers:
                continue
            pf = rt.coordinator.data.playfi if rt.coordinator.data else None
            stale = next(
                (
                    g
                    for g in ((pf.spotify_groups if spotify else pf.groups) if pf else ())
                    if g.name == name
                ),
                None,
            )
            if stale is None:
                continue
            device_id = self._group_id(rt)
            if spotify:
                document = playfi.service_group_command(
                    playfi.QUERY_SERVICE_GROUP_REMOVE, device_id, name,
                    stale.leader or leader, list(stale.members) or ids,
                )
            else:
                document = playfi.group_command(
                    playfi.QUERY_GROUP_DELETE, device_id, name
                )
            await self._send_group(rt, document)

    async def async_delete_group(self, name: str, spotify: bool = False) -> None:
        """Delete a saved group from every speaker that holds it.

        Each speaker keeps its own copy; the Play-Fi app deletes a speaker
        group only on its leader, so copies can linger on the members.
        """
        speakers = self._loaded_speakers()
        holders = [
            rt
            for rt in speakers
            if (pf := rt.coordinator.data.playfi if rt.coordinator.data else None)
            and any(
                g.name == name for g in (pf.spotify_groups if spotify else pf.groups)
            )
        ]
        if not holders:
            kind = "Spotify group" if spotify else "speaker group"
            raise ServiceValidationError(
                f"No speaker reports a {kind} named {name!r}"
            )
        ids = [self._group_id(rt) for rt in holders]
        if spotify:
            group = next(
                g
                for rt in holders
                for g in rt.coordinator.data.playfi.spotify_groups
                if g.name == name
            )
            leader = group.leader or ids[0]
            member_ids = list(dict.fromkeys([*group.members, *ids]))
        errors: list[str] = []
        for rt, device_id in zip(holders, ids, strict=True):
            if spotify:
                document = playfi.service_group_command(
                    playfi.QUERY_SERVICE_GROUP_REMOVE, device_id, name, leader,
                    member_ids,
                )
            else:
                document = playfi.group_command(
                    playfi.QUERY_GROUP_DELETE, device_id, name
                )
            # One refusal must not leave the group on the speakers after it.
            try:
                await self._send_group(rt, document)
            except HomeAssistantError as err:
                errors.append(str(err))
        if errors:
            raise HomeAssistantError("; ".join(errors))

    async def async_rename_group(
        self, name: str, new_name: str, spotify: bool = False
    ) -> None:
        """Rename a saved group, as the Play-Fi app does.

        A speaker group takes one document to one member (query 11), and the
        speakers pass it on. A Spotify group takes one to every member (21).
        """
        if len(new_name) > playfi.MAX_NAME_LENGTH:
            raise ServiceValidationError(
                f"Group names can have at most {playfi.MAX_NAME_LENGTH} characters"
            )
        if new_name == name:
            return
        kind = "Spotify group" if spotify else "speaker group"
        found: list[tuple[PlayfairRuntimeData, playfi.PlayFiGroup]] = []
        for rt in self._loaded_speakers():
            if (pf := self._announce(rt)) is None:
                continue
            for group in pf.spotify_groups if spotify else pf.groups:
                if group.name == new_name:
                    raise ServiceValidationError(
                        f"There is already a {kind} named {new_name!r}"
                    )
                if group.name == name:
                    found.append((rt, group))
        if not found:
            raise ServiceValidationError(f"No speaker reports a {kind} named {name!r}")
        leader = next((g.leader for _, g in found if g.leader), None)
        if not spotify:
            target = next(
                (rt for rt, _ in found if self._group_id(rt) == leader), found[0][0]
            )
            await self._send_group_rename(
                target,
                playfi.group_command(
                    playfi.QUERY_GROUP_RENAME, self._group_id(target), new_name,
                    old_name=name,
                ),
                spotify=False,
            )
            return

        holders = {self._group_id(rt): rt for rt, _ in found}
        leader = leader or next(iter(holders))
        ids = list(
            dict.fromkeys([leader, *(m for _, g in found for m in g.members), *holders])
        )
        # A member left out would keep the old name and split the group. Not
        # every speaker broadcasts who the members are, so this can miss one.
        if missing := [device_id for device_id in ids if device_id not in holders]:
            raise ServiceValidationError(
                f"Not every member of {name!r} is set up here and online "
                f"(missing: {', '.join(missing)}), so it cannot be renamed"
            )

        def document(device_id: str, to: str, old: str) -> str:
            return playfi.service_group_command(
                playfi.QUERY_SERVICE_GROUP_RENAME, device_id, to, leader, ids,
                old_name=old,
            )

        done: list[str] = []
        for device_id in ids:
            try:
                await self._send_group_rename(
                    holders[device_id], document(device_id, new_name, name), spotify=True
                )
            except HomeAssistantError as err:
                message = str(err)
                for renamed in done:
                    try:
                        await self._send_group_rename(
                            holders[renamed], document(renamed, name, new_name),
                            spotify=True,
                        )
                    except HomeAssistantError as undo_err:
                        message += f"; undoing it failed too ({undo_err})"
                raise HomeAssistantError(message) from err
            done.append(device_id)

    @staticmethod
    async def _send_group_rename(
        rt: PlayfairRuntimeData, document: str, *, spotify: bool
    ) -> None:
        try:
            await async_rename_group(rt.speaker.host, document, spotify=spotify)
        except PlayFiError as err:
            raise HomeAssistantError(f"{rt.device.name}: {err}") from err

    def _stereo_pair(
        self, name: str, right: str
    ) -> tuple[list[tuple[PlayfairRuntimeData, str]], str, str]:
        """Check a stereo pair's speakers and name.

        Returns each speaker with its channel (left first) and both Play-Fi ids.
        """
        if "$" in name:
            raise ServiceValidationError("A room name cannot contain '$'")
        if len(name) > playfi.MAX_NAME_LENGTH:
            raise ServiceValidationError(
                f"Room names can have at most {playfi.MAX_NAME_LENGTH} characters"
            )
        right_rt = self._speaker_runtime(right)
        if right_rt is self._rt:
            raise ServiceValidationError(
                "A stereo pair needs two speakers: pick another speaker as right"
            )
        left_id, right_id = self._group_id(self._rt), self._group_id(right_rt)
        return [(self._rt, "l"), (right_rt, "r")], left_id, right_id

    async def async_create_stereo_pair(self, name: str, right: str) -> None:
        """Pair this speaker (left) with another (right), as the Play-Fi app does.

        Query 13 goes to both speakers. If the right speaker refuses, the
        left one is taken out of the pair again.
        """
        speakers, left_id, right_id = self._stereo_pair(name, right)
        done: list[tuple[PlayfairRuntimeData, str]] = []
        for rt, channel in speakers:
            try:
                await async_add_stereo_pair(
                    rt.speaker.host, name, left_id, right_id, channel
                )
            except PlayFiError as err:
                message = f"{rt.device.name} refused the stereo pair: {err}"
                for paired, paired_channel in done:
                    try:
                        await async_remove_stereo_pair(
                            paired.speaker.host, name, left_id, right_id, paired_channel
                        )
                    except PlayFiError as undo_err:
                        message += (
                            f"; undoing it on {paired.device.name} failed too "
                            f"({undo_err}), remove the pair in the Play-Fi app"
                        )
                raise HomeAssistantError(message) from err
            done.append((rt, channel))

    async def async_remove_stereo_pair(
        self, name: str | None = None, right: str | None = None
    ) -> None:
        """Split a stereo pair: query 14 to both speakers.

        Without a name and right speaker, the pair this speaker announces is
        split. Both are tried even if one fails, so a half-removed pair is
        cleaned up.
        """
        if name is None or right is None:
            pair = self._announced_pair()
            name, left_id, right_id = pair.name, pair.left, pair.right
            speakers = [
                (rt, channel)
                for device_id, channel in ((left_id, "l"), (right_id, "r"))
                if (rt := self._speaker_by_id(device_id)) is not None
            ]
            if len(speakers) < 2:
                raise ServiceValidationError(
                    f"Both speakers of {name!r} have to be set up here"
                )
        else:
            speakers, left_id, right_id = self._stereo_pair(name, right)
        errors: list[str] = []
        for rt, channel in speakers:
            try:
                await async_remove_stereo_pair(
                    rt.speaker.host, name, left_id, right_id, channel
                )
            except PlayFiError as err:
                errors.append(f"{rt.device.name}: {err}")
        if errors:
            raise HomeAssistantError(
                "Removing the stereo pair failed on " + "; ".join(errors)
            )

    @_command
    async def async_close_zone(self) -> None:
        """Close the speaker's zone, as the Play-Fi app does (query 22).

        The speaker ends its session, its live group is dissolved and the
        speakers go idle.
        """
        self._cancel_preset_followups()
        await async_close_zone(self._rt.speaker.host)

    @staticmethod
    async def _send_group(rt: PlayfairRuntimeData, document: str) -> None:
        try:
            await async_send_group(
                rt.speaker.host, document, playfi.group_reply_element(document)
            )
        except PlayFiError as err:
            raise HomeAssistantError(f"{rt.device.name}: {err}") from err

    def _announced_pair(self) -> playfi.PlayFiStereoPair:
        pf = self._announce(self._rt)
        if pf is None or pf.stereo_pair is None:
            raise ServiceValidationError(
                f"{self._rt.device.name} does not report a stereo pair"
            )
        return pf.stereo_pair

    async def async_rename_stereo_pair(self, name: str) -> None:
        """Rename the stereo pair this speaker is in."""
        pair = self._announced_pair()
        if (left := self._speaker_by_id(pair.left)) is None:
            raise ServiceValidationError(
                f"The left speaker of {pair.name!r} is not set up here"
            )
        if name == pair.name:
            return
        try:
            await async_rename_stereo_pair(left.speaker.host, pair, name)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        except PlayFiError as err:
            raise HomeAssistantError(f"{left.device.name}: {err}") from err

    async def async_swap_stereo_pair(self) -> None:
        """Swap left and right of the stereo pair this speaker is in."""
        pair = self._announced_pair()
        speakers = [
            (rt, device_id)
            for device_id in (pair.left, pair.right)
            if (rt := self._speaker_by_id(device_id)) is not None
        ]
        if len(speakers) < 2:
            raise ServiceValidationError(
                f"Both speakers of {pair.name!r} have to be set up here"
            )
        done: list[tuple[PlayfairRuntimeData, str]] = []
        for rt, device_id in speakers:
            try:
                await async_swap_stereo_pair(rt.speaker.host, device_id)
            except PlayFiError as err:
                message = f"{rt.device.name} refused to swap: {err}"
                for swapped, swapped_id in done:
                    try:
                        await async_swap_stereo_pair(swapped.speaker.host, swapped_id)
                    except PlayFiError as undo_err:
                        message += f"; undoing it failed too ({undo_err})"
                raise HomeAssistantError(message) from err
            done.append((rt, device_id))

    async def async_share_input(
        self, members: list[str], input: str | None = None
    ) -> None:
        """Play this speaker's line-in on other speakers too.

        Sharing again with another list, or the same one to get the speakers
        back in sync, ends the running share first.
        """
        own_id = self._group_id(self._rt)
        ids: list[str] = []
        for entity_id in members:
            rt = self._speaker_runtime(entity_id)
            ids.append(self._group_id(rt))
            # A stereo pair follows with both speakers.
            pf = self._announce(rt)
            if pf is not None and (pair := pf.stereo_pair) is not None:
                ids += [pair.left, pair.right]
        ids = [i for i in dict.fromkeys(ids) if i != own_id]
        if not ids:
            raise ServiceValidationError("Pick at least one other speaker")
        pf = self._announce(self._rt)
        if pf is not None and pf.linked:
            raise ServiceValidationError(
                f"{self._rt.device.name} follows another speaker; unjoin it first"
            )
        info = self.coordinator.data.playfi_info
        source = input or (info.headfi_input if info else None) or DEFAULT_INPUT
        host = self._rt.speaker.host
        self._cancel_preset_followups()
        try:
            if pf is not None and playfi.is_line_in_share(
                pf, airplay_active=self.coordinator.data.airplay_active
            ):
                await async_stop_sharing(host)
            await self._start_share(host, own_id, source, ids)
        except PlayFiError as err:
            raise HomeAssistantError(
                f"{self._rt.device.name} did not share {source}: {err}"
            ) from err

    async def _start_share(
        self, host: str, own_id: str, source: str, ids: list[str]
    ) -> None:
        """Open the line-in and add the speakers.

        While the speaker still cleans up an old share, it refuses either step
        with "denied-cleanup"; the whole sequence is then sent again.
        """
        waited = 0.0
        while True:
            try:
                await async_open_input(host, own_id, source)
                for device_id in (*ids, own_id):
                    await async_add_to_share(host, device_id)
                return
            except PlayFiError as err:
                if (
                    not isinstance(err, PlayFiDenied)
                    or err.result != "denied-cleanup"
                    or waited >= SHARE_CLEANUP_TIMEOUT
                ):
                    try:
                        await async_stop_sharing(host)
                    except PlayFiError:
                        _LOGGER.warning("%s: could not end a failed share", self._label)
                    raise
            await asyncio.sleep(SHARE_CLEANUP_RETRY)
            waited += SHARE_CLEANUP_RETRY

    def _share_followers(self, leader: PlayfairRuntimeData) -> list[str] | None:
        """Who plays ``leader``'s line-in, or None if it shares none.

        Only for a share started with queries 39 and 34: its followers cannot
        be linked or unlinked (33 is granted without effect), so a change
        needs a new share.
        """
        pf = self._announce(leader)
        if pf is None or pf.paired != playfi.PAIRED_LINE_IN:
            return None
        leader_id = playfi.playfi_id(leader.device.udn)
        return [
            entity_id
            for rt in self._loaded_speakers()
            if (p := self._announce(rt)) is not None
            and p.linked == leader_id
            and (entity_id := self._entity_id(rt)) is not None
        ]

    async def async_stop_sharing(self) -> None:
        """Stop sharing this speaker's line-in."""
        try:
            await async_stop_sharing(self._rt.speaker.host)
        except PlayFiError as err:
            raise HomeAssistantError(f"{self._rt.device.name}: {err}") from err

    @_command
    async def async_sync_presets(self, targets: list[str]) -> None:
        """Copy this speaker's presets to other speakers, slot for slot.

        Linked speakers are not copied: a copied preset plays on its own
        speaker. The targets' other slots are left alone. Each target must
        already hold a preset saved from a button, and a slot that is new on a
        target lights its button only after it is pressed there once.
        """
        presets = await self.coordinator.async_reload_presets()
        if not presets:
            raise HomeAssistantError(f"{self._label}: no presets to copy")
        registry = er.async_get(self.hass)
        failures: list[str] = []
        skipped: list[str] = []
        copied = 0
        for entity_id in targets:
            reg = registry.async_get(entity_id)
            entry = (
                self.hass.config_entries.async_get_entry(reg.config_entry_id)
                if reg is not None and reg.platform == DOMAIN and reg.config_entry_id
                else None
            )
            if entry is None or getattr(entry, "runtime_data", None) is None:
                raise HomeAssistantError(f"{entity_id} is not a loaded Play-Fi speaker of this integration")
            if entry.entry_id == self._entry.entry_id:
                continue
            target = entry.runtime_data
            if not has_preset_buttons(target.device.vendor, target.device.model):
                skipped.append(target.device.name)
                continue
            copied += 1
            failures += await async_copy_presets(
                presets, target, only_changed=False
            )
        if skipped:
            _LOGGER.info(
                "Not copying presets to %s: no preset buttons", ", ".join(skipped)
            )
        if failures:
            raise HomeAssistantError(
                "Some presets were not copied. A speaker accepts presets only after "
                "one has been saved with its own preset button: " + "; ".join(failures)
            )
        if skipped and not copied:
            raise ServiceValidationError(
                f"Nothing copied: {', '.join(skipped)} "
                f"{'has' if len(skipped) == 1 else 'have'} no preset buttons and "
                "cannot hold presets."
            )

    @staticmethod
    def _preset_slot(media_type: MediaType | str, media_id: str) -> int | None:
        """The slot a play_media request names, or None if it is not a preset."""
        if media_id.startswith(PRESET_URI_PREFIX):
            value = media_id.removeprefix(PRESET_URI_PREFIX)
        elif media_type == MEDIA_TYPE_PRESET:
            value = media_id
        else:
            return None
        try:
            return int(value)
        except ValueError:
            raise HomeAssistantError(f"Invalid preset {media_id!r}") from None

    async def _set_play_mode(self, shuffle: bool, repeat: RepeatMode) -> None:
        if shuffle:
            # UPnP has no "shuffle + repeat one"; fall back to shuffle + repeat all.
            mode = "SHUFFLE_NOREPEAT" if repeat == RepeatMode.OFF else "SHUFFLE"
        else:
            mode = {
                RepeatMode.OFF: "NORMAL",
                RepeatMode.ALL: "REPEAT_ALL",
                RepeatMode.ONE: "REPEAT_ONE",
            }[repeat]
        await self._rt.speaker.async_set_play_mode(mode)

    @_command
    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        extra = kwargs.get("extra") or {}
        if self._rt.standby.off and not extra.get("keep_standby"):
            if kwargs.get(ATTR_MEDIA_ANNOUNCE):
                # Nobody would hear it, and on a leader it would end the music
                # of all the others.
                _LOGGER.info("%s is off in its group: announcement skipped", self._label)
                return
            # Something new starts here, and is to be heard.
            await self._rt.standby.async_switch_on()
        if (slot := self._preset_slot(media_type, media_id)) is not None:
            await self._play_preset(slot)
            return
        self._cancel_preset_followups()
        title: str | None = extra.get("title")
        mime = "audio/mpeg"
        if media_source.is_media_source_id(media_id):
            item = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            media_id, mime = item.url, item.mime_type
        media_id = async_process_play_media_url(self.hass, media_id)
        if self._rt.cast is not None and await self._rt.cast.async_play_url(
            media_id, mime, title
        ):
            return
        await self._rt.speaker.async_play_url(media_id, title or "Home Assistant", mime)

    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        if media_content_id == PRESETS_DIRECTORY:
            return self._browse_presets(
                await self.coordinator.async_reload_presets() or []
            )
        root = await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=lambda item: item.media_content_type.startswith("audio/"),
        )
        if media_content_id is None and self._presets and root.children is not None:
            folder = self._browse_presets(self._presets)
            folder.children = None
            root.children.insert(0, folder)
        return root

    def _browse_presets(self, presets: list[Preset]) -> BrowseMedia:
        return BrowseMedia(
            title="Presets",
            media_class=MediaClass.DIRECTORY,
            media_content_id=PRESETS_DIRECTORY,
            media_content_type=MEDIA_TYPE_PRESET,
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.PLAYLIST,
            children=[
                BrowseMedia(
                    title=p.label,
                    media_class=MediaClass.PLAYLIST,
                    media_content_id=f"{PRESET_URI_PREFIX}{p.slot}",
                    media_content_type=MEDIA_TYPE_PRESET,
                    can_play=True,
                    can_expand=False,
                )
                for p in presets
            ],
        )
