"""Async socket I/O for the DTS Play-Fi local protocol.

A :class:`PlayFiListener` binds the shared UDP broadcast port and reports the
decoded now-playing state of one speaker. The other functions each open one
short control connection: :func:`async_send_transport` and
:func:`async_send_volume` push a command, :func:`async_get_info` and
:func:`async_get_presets` read settings, :func:`async_play_preset` starts a
preset. The wire format lives in :mod:`.playfi`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import socket
import time
from collections.abc import Callable, Collection

from . import playfi
from .const import (
    PLAYFI_BLOWFISH_KEY,
    PLAYFI_BROADCAST_PORT,
    PLAYFI_CONTROL_PORT,
)

_LOGGER = logging.getLogger(__name__)

# The speaker answers a command quickly; don't hang a service call on it.
_COMMAND_TIMEOUT = 4.0
# After the first reply bytes, how long to wait for more frames (the preset
# store arrives as one frame per preset).
_IDLE_TIMEOUT = 0.75
# A preset store is a few KB; stop reading well before anything unreasonable.
_MAX_REPLY_SIZE = 65536
# Real announces reach about 3.5 KB; anything larger is not from a speaker.
_MAX_DATAGRAM_SIZE = 4096
# Decryption is pure Python and runs on the event loop, and the source address
# can be spoofed, so cap the frames decoded per listener. A speaker broadcasts
# every ~2.5 s, sometimes a few variants at once, well inside this budget.
_MAX_FRAMES_PER_SECOND = 5.0
_FRAME_BURST = 10.0


class PlayFiListener(asyncio.DatagramProtocol):
    """Receives a speaker's announce broadcasts and decodes now-playing.

    The speaker broadcasts to the LAN, so every listener on the host sees every
    speaker, and anything on the LAN can send to this port. Each instance keeps
    only the announces sent from its own speaker's address, and checks that
    before decrypting so that junk traffic can't tie up the event loop.
    """

    def __init__(
        self,
        source_ips: Collection[str],
        on_state: Callable[[playfi.PlayFiState], None],
        *,
        device_id: str | None = None,
    ) -> None:
        self._source_ips = source_ips
        self._on_state = on_state
        self._device_id = device_id.lower() if device_id else None
        self._transport: asyncio.DatagramTransport | None = None
        self._tokens = _FRAME_BURST
        self._tokens_updated = time.monotonic()
        # Debug logging only: the last document logged, to log changes only.
        self._last_logged: str | None = None

    def _take_token(self) -> bool:
        """Spend one token from the decode budget, False if it is exhausted."""
        now = time.monotonic()
        elapsed = now - self._tokens_updated
        self._tokens = min(_FRAME_BURST, self._tokens + elapsed * _MAX_FRAMES_PER_SECOND)
        self._tokens_updated = now
        if self._tokens < 1:
            return False
        self._tokens -= 1
        return True

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if addr[0] not in self._source_ips or len(data) > _MAX_DATAGRAM_SIZE:
            return
        if not self._take_token():
            return
        xml = playfi.decode(data, PLAYFI_BLOWFISH_KEY)
        if xml is None:
            return
        if _LOGGER.isEnabledFor(logging.DEBUG) and xml != self._last_logged:
            # Every field the speaker sends, including ones not parsed yet
            # (such as multiroom group details); logged when it changes.
            self._last_logged = xml
            _LOGGER.debug("Play-Fi broadcast from %s: %s", addr[0], xml)
        state = playfi.parse_announce(xml)
        if state is None or not self._matches(state):
            return
        try:
            self._on_state(state)
        except Exception:
            _LOGGER.exception("Play-Fi state callback failed")

    def _matches(self, state: playfi.PlayFiState) -> bool:
        if self._device_id and state.device_id:
            return state.device_id.lower() == self._device_id
        return True

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None


async def async_create_listener(
    host: str,
    on_state: Callable[[playfi.PlayFiState], None],
    *,
    device_id: str | None = None,
) -> PlayFiListener:
    """Bind the broadcast port and start listening for one speaker."""
    loop = asyncio.get_running_loop()
    # The host may be a hostname, but datagrams are matched by source address.
    infos = await loop.getaddrinfo(
        host, PLAYFI_BROADCAST_PORT, family=socket.AF_INET, type=socket.SOCK_DGRAM
    )
    source_ips = {info[4][0] for info in infos}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # Allow one listener per speaker (and co-existence with the app) on the host.
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:  # not all platforms honour it
            _LOGGER.debug("SO_REUSEPORT unavailable", exc_info=True)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", PLAYFI_BROADCAST_PORT))
    listener = PlayFiListener(source_ips, on_state, device_id=device_id)
    await loop.create_datagram_endpoint(lambda: listener, sock=sock)
    return listener


# One control connection per speaker at a time: speakers drop or refuse a
# second concurrent connection to the control port (seen on hardware as
# intermittent failed preset reads while the settings were being read).
_HOST_LOCKS: dict[str, asyncio.Lock] = {}


def _host_lock(host: str) -> asyncio.Lock:
    if (lock := _HOST_LOCKS.get(host)) is None:
        lock = _HOST_LOCKS[host] = asyncio.Lock()
    return lock


async def _async_send(host: str, document: str, *, read_all: bool = False) -> list[str]:
    """Open a control connection, send one document, return the reply documents.

    Without ``read_all`` this returns as soon as one complete document has
    arrived; with it, reading continues until the speaker closes the
    connection or goes quiet, for replies split over several frames.
    Connections to the same speaker are made one after the other.
    """
    async with _host_lock(host):
        return await _async_send_locked(host, document, read_all=read_all)


async def _async_send_locked(host: str, document: str, *, read_all: bool) -> list[str]:
    frame = playfi.encode(document, PLAYFI_BLOWFISH_KEY)
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, PLAYFI_CONTROL_PORT), _COMMAND_TIMEOUT
        )
    except (TimeoutError, OSError) as err:
        raise PlayFiError(f"connect {host}:{PLAYFI_CONTROL_PORT}: {err}") from err
    reply = b""
    try:
        writer.write(frame)
        await writer.drain()
        deadline = time.monotonic() + _COMMAND_TIMEOUT
        while len(reply) < _MAX_REPLY_SIZE:
            wait = _IDLE_TIMEOUT if reply else deadline - time.monotonic()
            if wait <= 0:
                break
            try:
                chunk = await asyncio.wait_for(reader.read(4096), wait)
            except TimeoutError:
                break
            if not chunk:
                break
            reply += chunk
            if not read_all and playfi.decode_frames(reply, PLAYFI_BLOWFISH_KEY):
                break
    except OSError as err:
        raise PlayFiError(f"{host}:{PLAYFI_CONTROL_PORT}: {err}") from err
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
    docs = playfi.decode_frames(reply, PLAYFI_BLOWFISH_KEY) if reply else []
    if _LOGGER.isEnabledFor(logging.DEBUG):
        _LOGGER.debug(
            "Play-Fi %s sent %s, replied %s", host, document, " ".join(docs)[:4000]
        )
    return docs


async def async_debug_command(host: str, document: str) -> list[str]:
    """Send one of the :data:`playfi.DEBUG_QUERIES` documents, return the reply.

    For investigating the protocol (multiroom groups) from Home Assistant.
    """
    if not playfi.debug_document_ok(document):
        raise PlayFiError(
            "only one <api> document with a status, volume, group or link query "
            "(1, 8, 9, 10, 17, 32, 33), or a playback handover (50) that names "
            "its <primarydeviceid>"
        )
    return await _async_send(host, document, read_all=True)


async def _async_command(host: str, document: str, element: str) -> None:
    """Send a command; raise if the speaker denies it or does not reply."""
    docs = await _async_send(host, document)
    if not docs:
        raise PlayFiError("no reply from the speaker")
    result = playfi.reply_result(docs, element)
    if playfi.is_denied(result):
        raise PlayFiDenied(result)


async def async_send_group(host: str, document: str, element: str) -> None:
    """Send a saved-group document; raise if the speaker denies it.

    Some group commands (query 12) are acknowledged without a reply, so no
    reply is not an error here.
    """
    docs = await _async_send(host, document)
    result = playfi.reply_result(docs, element) if docs else None
    if playfi.is_denied(result):
        raise PlayFiDenied(result)


async def _async_granted(host: str, document: str, element: str) -> None:
    """Send a command; raise unless the speaker replies ``granted``."""
    docs = await _async_send(host, document)
    if not docs:
        raise PlayFiError("no reply from the speaker")
    result = playfi.reply_result(docs, element)
    if playfi.is_denied(result):
        raise PlayFiDenied(result)
    if result != "granted":
        raise PlayFiError(f"speaker replied {result or 'without ' + element}")


async def async_add_stereo_pair(
    host: str, name: str, left_id: str, right_id: str, channel: str
) -> None:
    """Make the speaker at ``host`` the ``channel`` (l or r) of a stereo pair.

    The same document, apart from the channel, goes to both speakers.
    """
    await _async_granted(
        host,
        playfi.multichannel_command(
            playfi.QUERY_MULTICHANNEL_ADD, name, left_id, right_id, channel
        ),
        "add_multichannel",
    )


async def async_remove_stereo_pair(
    host: str, name: str, left_id: str, right_id: str, channel: str
) -> None:
    """Take the speaker at ``host`` out of a stereo pair (query 14)."""
    await _async_granted(
        host,
        playfi.multichannel_command(
            playfi.QUERY_MULTICHANNEL_REMOVE, name, left_id, right_id, channel
        ),
        "remove_multichannel",
    )


async def async_rename_stereo_pair(
    host: str, pair: playfi.PlayFiStereoPair, name: str
) -> None:
    """Rename a stereo pair; ``host`` is its left speaker (query 15)."""
    await _async_granted(
        host, playfi.rename_pair_command(pair, name), "rename_multichannel"
    )


async def async_swap_stereo_pair(host: str, device_id: str) -> None:
    """Swap the channel of one speaker of a stereo pair (query 40)."""
    await _async_granted(host, playfi.swap_pair_command(device_id), "swap_multichannel")


async def async_open_input(host: str, device_id: str, source: str) -> None:
    """Open the line-in of the speaker at ``host`` for sharing (query 39)."""
    await _async_granted(
        host, playfi.headfi_command(playfi.QUERY_HEADFI_OPEN, device_id, source), "headfi"
    )


async def async_add_to_share(host: str, device_id: str) -> None:
    """Add a speaker to the share of the speaker at ``host`` (query 34)."""
    await _async_granted(
        host, playfi.headfi_command(playfi.QUERY_HEADFI_NEGOTIATE, device_id), "headfi"
    )


async def async_stop_sharing(host: str) -> None:
    """End the line-in share of the speaker at ``host`` (query 3)."""
    await _async_command(host, playfi.stop_sharing_command(), "cancel")


async def async_close_zone(host: str) -> None:
    """Close the speaker's zone (query 22): end its session and live group."""
    await _async_granted(host, playfi.close_zone_command(), "stop_redist")


async def async_remote_link(host: str, device_id: str) -> None:
    """Link a member to the leader at ``host``; raise if the leader denies it.

    The leader denies a link while it has no session (nothing playing).
    """
    await _async_command(host, playfi.remote_link_command(device_id), "remotelink")


async def async_remote_unlink(host: str, device_id: str) -> None:
    """Unlink a member from the leader at ``host``."""
    await _async_command(
        host, playfi.remote_unlink_command(device_id), "remoteunlink"
    )


async def async_send_transport(host: str, code: int) -> None:
    """Send a transport-control command to the speaker."""
    await _async_command(host, playfi.transport_command(code), "transport")


async def async_send_volume(host: str, device_id: str, volume: int, internal: int) -> None:
    """Send a remote-volumes command to the speaker."""
    await _async_command(
        host,
        playfi.volume_command(device_id, volume, internal),
        "remote_volumes_request",
    )


async def async_set_own_volume(host: str, volume: int) -> None:
    """Set the volume (0 to 100) of the speaker at ``host`` (query 17)."""
    await _async_command(host, playfi.own_volume_command(volume), "remote_volume")


async def async_set_sync_delay(host: str, delay_ms: int) -> None:
    """Set the extra audio delay of the speaker at ``host`` (query 36)."""
    await _async_command(host, playfi.sync_delay_command(delay_ms), "dspdelay")


async def async_rename_group(host: str, document: str, *, spotify: bool) -> None:
    """Send a group rename (query 11, or 21 for a Spotify group)."""
    await _async_command(
        host, document, "service_group_rename" if spotify else "group_rename"
    )


async def async_play_preset(host: str, position: int) -> None:
    """Play the button preset at a 0-based position in store order (query 66).

    The speaker acknowledges any position, so callers check it against the
    store first.
    """
    await _async_command(host, playfi.preset_play_command(position), "presetindexplay")


async def async_get_presets(host: str) -> list[playfi.Preset]:
    """Read the preset store (query 60). Empty when the speaker has none."""
    docs = await _async_send(
        host, playfi.query_command(playfi.QUERY_PRESETS), read_all=True
    )
    presets = playfi.parse_presets(docs)
    if presets is None:
        # Keep the reply's shape (element names only) for diagnostics; the
        # values may include titles.
        shape = re.sub(r">[^<]+<", "><", " ".join(docs))[:300] or "no reply"
        raise PlayFiError(f"no preset data in the reply: {shape}")
    return presets


async def async_get_info(host: str) -> playfi.PlayFiInfo:
    """Read the settings verified as safe to poll on every model.

    Each is a separate short connection, sent one after the other. A query
    that fails leaves its field None; only an unreachable port raises.
    """
    info = playfi.PlayFiInfo()
    reached = False
    errors: list[PlayFiError] = []

    async def _ask(query: int) -> list[str]:
        nonlocal reached
        try:
            docs = await _async_send(host, playfi.query_command(query))
        except PlayFiError as err:
            errors.append(err)
            return []
        reached = True
        return docs

    info.session_state = playfi.parse_status(await _ask(playfi.QUERY_STATUS))
    if not reached:
        raise errors[0]
    info.headfi_input = playfi.parse_headfi(await _ask(playfi.QUERY_HEADFI_INPUT))
    (
        info.cast_enabled,
        info.cast_reporting_enabled,
        info.cast_version,
    ) = playfi.parse_cast_info(await _ask(playfi.QUERY_CAST_INFO))
    info.crossover = playfi.parse_crossover(await _ask(playfi.QUERY_CROSSOVER))
    return info


async def async_rename(host: str, name: str) -> None:
    """Rename the speaker (query 23)."""
    await _async_command(host, playfi.rename_command(name), "change_name")


async def async_get_session_state(host: str) -> str | None:
    """The session state (query 1): available, paired, linked or updating."""
    return playfi.parse_status(
        await _async_send(host, playfi.query_command(playfi.QUERY_STATUS))
    )


async def async_save_preset(host: str, fields: list[tuple[str, str]]) -> None:
    """Write a preset record (query 61); raises if the speaker denies it.

    The speaker denies a write while its store is empty (the first preset has
    to be saved from a button) and for any service other than Spotify.
    """
    await _async_command(host, playfi.preset_save_command(fields), "presetmanagement")


class PlayFiError(Exception):
    """A Play-Fi command could not be delivered."""


class PlayFiDenied(PlayFiError):
    """The speaker refused a command; ``result`` is its reason."""

    def __init__(self, result: str) -> None:
        super().__init__(f"speaker replied {result}")
        self.result = result
