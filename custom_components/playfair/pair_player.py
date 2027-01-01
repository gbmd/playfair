"""One media player for the two speakers of a stereo pair.

Each speaker keeps its own player. This one shows what the left speaker plays,
sends it the commands, and sets volume and mute on both.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from .const import DOMAIN
from .coordinator import loaded_speakers
from .playfi import PlayFiStereoPair, playfi_id

if TYPE_CHECKING:
    from .coordinator import PlayfairConfigEntry, PlayfairRuntimeData
    from .media_player import PlayfairMediaPlayer

_ID_PREFIX = "pair_"
# A pair missing from the broadcasts for this long has been split.
PAIR_GONE_AFTER = 30.0


def is_pair_id(unique_id: str) -> bool:
    """Whether a unique id is a stereo pair's, not a speaker's."""
    return unique_id.startswith(_ID_PREFIX)


@callback
def async_track_pairs(
    hass: HomeAssistant,
    entry: PlayfairConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add and remove the player of the pair this entry's speaker is in.

    Of the two speakers, the one with the lower id owns it: unlike left and
    right, that never changes.
    """
    rt = entry.runtime_data
    own_id = playfi_id(rt.device.udn)
    current: PlayfairPairPlayer | None = None
    cancel_removal: Any = None

    @callback
    def _stop_removal() -> None:
        nonlocal cancel_removal
        if cancel_removal is not None:
            cancel_removal()
            cancel_removal = None

    @callback
    def _remove(_now: object) -> None:
        nonlocal current, cancel_removal
        cancel_removal = None
        if current is None or rt.coordinator.live_playfi is None:
            # A speaker that went quiet says nothing about its pair.
            return
        device = current.device_entry
        registry = er.async_get(hass)
        if current.entity_id and registry.async_get(current.entity_id):
            registry.async_remove(current.entity_id)
        if device is not None:
            dr.async_get(hass).async_remove_device(device.id)
        current = None
        _update()

    @callback
    def _update() -> None:
        nonlocal current, cancel_removal
        state = rt.coordinator.live_playfi
        if state is None:
            return
        pair = state.stereo_pair
        if pair is not None and min(pair.left, pair.right) != own_id:
            pair = None
        if pair is not None and (current is None or current.pair.key == pair.key):
            _stop_removal()
            if current is None:
                current = PlayfairPairPlayer(hass, pair)
                async_add_entities([current])
            else:
                current.async_set_pair(pair)
        elif current is not None and cancel_removal is None:
            cancel_removal = async_call_later(hass, PAIR_GONE_AFTER, _remove)

    entry.async_on_unload(rt.coordinator.async_add_listener(_update))
    entry.async_on_unload(_stop_removal)
    _update()


class PlayfairPairPlayer(MediaPlayerEntity):
    """A stereo pair of two Play-Fi speakers."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER

    def __init__(self, hass: HomeAssistant, pair: PlayFiStereoPair) -> None:
        self.hass = hass
        self.pair = pair
        self._attr_unique_id = _ID_PREFIX + pair.key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            manufacturer="DTS Play-Fi",
            model="Stereo pair",
            name=pair.name,
        )

    def _speaker(self, device_id: str) -> PlayfairRuntimeData | None:
        return next(
            (
                rt
                for rt in loaded_speakers(self.hass)
                if playfi_id(rt.device.udn) == device_id
            ),
            None,
        )

    def _player(self, device_id: str) -> PlayfairMediaPlayer | None:
        rt = self._speaker(device_id)
        return rt.player if rt is not None else None

    @property
    def _left(self) -> PlayfairMediaPlayer | None:
        return self._player(self.pair.left)

    @property
    def _lead(self) -> PlayfairMediaPlayer:
        if (left := self._left) is None:
            raise HomeAssistantError(
                f"The left speaker of {self.pair.name} is not available"
            )
        return left

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        registry = er.async_get(self.hass)
        ids = {self.pair.left, self.pair.right}
        # Every change of a speaker shows in its own player first.
        speakers = [
            entity_id
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            if playfi_id(entry.unique_id) in ids
            and (
                entity_id := registry.async_get_entity_id(
                    "media_player", DOMAIN, entry.unique_id
                )
            )
        ]

        @callback
        def _changed(_event: Event[EventStateChangedData]) -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            async_track_state_change_event(self.hass, speakers, _changed)
        )

    @callback
    def async_set_pair(self, pair: PlayFiStereoPair) -> None:
        """Follow a rename or a channel swap."""
        if pair == self.pair:
            return
        renamed = pair.name != self.pair.name
        self.pair = pair
        if renamed and self.device_entry is not None:
            dr.async_get(self.hass).async_update_device(
                self.device_entry.id, name=pair.name
            )
        if self.entity_id and self.platform is not None:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        left = self._left
        return left is not None and left.available

    @property
    def state(self) -> MediaPlayerState | None:
        left = self._left
        return left.state if left is not None else None

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        left = self._left
        if left is None:
            return MediaPlayerEntityFeature(0)
        # Speakers are joined one by one, not as a pair.
        return left.supported_features & ~MediaPlayerEntityFeature.GROUPING

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        players = {
            "left_speaker": self._left,
            "right_speaker": self._player(self.pair.right),
        }
        return {
            **{
                key: player.entity_id if player is not None else None
                for key, player in players.items()
            },
            # Presets belong to the speakers; this keeps the cards from
            # offering the pair as a speaker to copy them to.
            "preset_buttons": False,
        }

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        return await self._lead.async_get_media_image()

    async def async_browse_media(
        self, media_content_type: str | None = None, media_content_id: str | None = None
    ) -> BrowseMedia:
        return await self._lead.async_browse_media(media_content_type, media_content_id)

    async def _on_both(self, command: str, value: Any, before: Any) -> None:
        """Run a command on both speakers; undo the left if the right fails."""
        left, right = self._lead, self._player(self.pair.right)
        if right is None:
            raise HomeAssistantError(
                f"The right speaker of {self.pair.name} is not available"
            )
        await getattr(left, command)(value)
        try:
            await getattr(right, command)(value)
        except HomeAssistantError:
            if before is not None:
                await getattr(left, command)(before)
            raise

    async def async_set_volume_level(self, volume: float) -> None:
        await self._on_both("async_set_volume_level", volume, self.volume_level)

    async def async_mute_volume(self, mute: bool) -> None:
        await self._on_both("async_mute_volume", mute, self.is_volume_muted)


def _shown(name: str) -> property:
    def get(self: PlayfairPairPlayer) -> Any:
        left = self._left
        return getattr(left, name) if left is not None else None

    return property(get)


def _sent(name: str) -> Any:
    async def send(self: PlayfairPairPlayer, *args: Any, **kwargs: Any) -> None:
        await getattr(self._lead, name)(*args, **kwargs)

    return send


def _speaker_only(name: str) -> Any:
    async def refuse(self: PlayfairPairPlayer, **_kwargs: Any) -> None:
        raise ServiceValidationError(
            f"{self.pair.name} is a stereo pair; use this action on one of its speakers"
        )

    return refuse


for _name in (
    "app_name", "is_volume_muted", "media_album_artist", "media_album_name",
    "media_artist", "media_content_id", "media_content_type", "media_duration",
    "media_image_url", "media_position", "media_position_updated_at", "media_title",
    "repeat", "shuffle", "source", "source_list", "volume_level", "volume_step",
):
    setattr(PlayfairPairPlayer, _name, _shown(_name))
PlayfairPairPlayer.media_image_remotely_accessible = property(  # type: ignore[assignment]
    lambda self: bool(self._left and self._left.media_image_remotely_accessible)
)
for _name in (
    "async_media_play", "async_media_pause", "async_media_stop",
    "async_media_next_track", "async_media_previous_track", "async_media_seek",
    "async_set_shuffle", "async_set_repeat", "async_select_source",
    "async_play_media", "async_rename_stereo_pair", "async_swap_stereo_pair",
    "async_remove_stereo_pair", "async_close_zone",
):
    setattr(PlayfairPairPlayer, _name, _sent(_name))
for _name in (
    "async_set_preset", "async_save_preset", "async_sync_presets",
    "async_create_group", "async_delete_group", "async_rename_group",
    "async_create_stereo_pair", "async_share_input", "async_stop_sharing",
    "async_playfi_debug",
):
    setattr(PlayfairPairPlayer, _name, _speaker_only(_name))
