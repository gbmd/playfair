"""Tests for the Play-Fi control queries (docs/PLAYFI_QUERIES.md)."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from custom_components.playfair import playfi, playfi_client
from custom_components.playfair.const import PLAYFI_BLOWFISH_KEY as KEY
from custom_components.playfair.playfi_client import PlayFiError

# One frame per preset, as the speaker sends the store. Slots 1, 2 and 5 sit at
# positions 1 to 3, and one title carries the speaker's double escaping.
PRESET_DOCS = [
    f"<api><presetmanagement><index>{index}</index><count>3</count>"
    f"<preset-00{index}><id>{slot}</id><playlisttoken>spotify:playlist:{slot}"
    f"</playlisttoken><artist>Artist {slot}</artist><album>Album {slot}</album>"
    f"<trackname>{title}</trackname><stationid>List {slot}</stationid>"
    "<service>spotify_media</service>"
    "<linkeddeviceids>AABBCCDDEEFF:112233445566:</linkeddeviceids>"
    "<devicevolumes>-3:0:</devicevolumes><primaryvolume>20</primaryvolume>"
    "<shufflemode>1</shufflemode><repeatmode>0</repeatmode>"
    f"</preset-00{index}></presetmanagement></api>"
    for index, slot, title in (
        (0, 1, "Morning"),
        (1, 2, "Don&amp;apos;t Stop"),
        (2, 5, "Evening"),
    )
]


def _frames(*docs: str) -> bytes:
    return b"".join(playfi.encode(doc, KEY) for doc in docs)


def test_decode_frames_splits_concatenated_frames() -> None:
    raw = _frames(*PRESET_DOCS)
    assert playfi.decode_frames(raw, KEY) == PRESET_DOCS


def test_decode_frames_tolerates_missing_delimiters() -> None:
    raw = b"".join(playfi.encode(doc, KEY)[:-1] for doc in PRESET_DOCS)
    assert playfi.decode_frames(raw, KEY) == PRESET_DOCS


def test_decode_frames_ignores_garbage() -> None:
    assert playfi.decode_frames(b"\x00" * 40, KEY) == []
    assert playfi.decode_frames(b"", KEY) == []


def test_parse_presets_in_store_order() -> None:
    # Frames out of order still come back in store order.
    presets = playfi.parse_presets(list(reversed(PRESET_DOCS)))
    assert [(p.slot, p.position) for p in presets] == [(1, 0), (2, 1), (5, 2)]
    second = presets[1]
    assert second.title == "Don't Stop"
    assert second.station == "List 2"
    assert second.name == "List 2"
    assert second.label == "Preset 2: List 2"
    assert second.service == "spotify_media"
    assert second.playlist_token == "spotify:playlist:2"
    assert second.primary_volume == 20
    assert second.shuffle is True and second.repeat is False
    assert second.linked_device_ids == ("aabbccddeeff", "112233445566")
    assert second.device_volumes == (-3, 0)


def test_parse_presets_skips_records_that_are_not_buttons() -> None:
    # The MR3 keeps a record with id 0 at the front of its store. It is not a
    # button and query 66 does not count it, so slot 1 plays at position 0.
    extra = PRESET_DOCS[0].replace("<id>1</id>", "<id>0</id>")
    shifted = [
        doc.replace(f"<index>{i}</index>", f"<index>{i + 1}</index>")
        for i, doc in enumerate(PRESET_DOCS)
    ]
    presets = playfi.parse_presets([extra, *shifted])
    assert [(p.slot, p.position) for p in presets] == [(1, 0), (2, 1), (5, 2)]
    # A store holding only records that are not buttons has no presets.
    assert playfi.parse_presets([extra.replace("<count>3</count>", "<count>1</count>")]) == []


def test_preset_save_command_writes_the_stored_record_back() -> None:
    [preset] = playfi.parse_presets(
        [PRESET_DOCS[1].replace("<count>3</count>", "<count>1</count>")]
    )
    fields = playfi.preset_fields(
        preset, linkeddeviceids="", devicevolumes="", shufflemode=0
    )
    doc = playfi.preset_save_command(fields)
    # Flat inside <presetmanagement>, in the speaker's order, with only the
    # changed fields different. The doubly escaped title goes back as it came.
    assert doc == (
        "<api><query>61</query><presetmanagement><id>2</id>"
        "<playlisttoken>spotify:playlist:2</playlisttoken><artist>Artist 2</artist>"
        "<album>Album 2</album><trackname>Don&amp;apos;t Stop</trackname>"
        "<stationid>List 2</stationid><service>spotify_media</service><linkeddeviceids></linkeddeviceids>"
        "<devicevolumes></devicevolumes><primaryvolume>20</primaryvolume>"
        "<shufflemode>0</shufflemode><repeatmode>0</repeatmode>"
        "</presetmanagement></api>"
    )
    with pytest.raises(ValueError):
        playfi.preset_save_command([("artist", "x")])


def test_announce_autopower() -> None:
    xml = (
        "<api><phoruslink><event><payload><deviceid>abc</deviceid>"
        "<autopower>on</autopower></payload></event></phoruslink></api>"
    )
    assert playfi.parse_announce(xml).autopower == "on"


def test_titles_escaped_several_times() -> None:
    doc = PRESET_DOCS[0].replace("Morning", "I&amp;amp;apos;m Yours")
    doc = doc.replace("<count>3</count>", "<count>1</count>")
    [preset] = playfi.parse_presets([doc])
    assert preset.title == "I'm Yours"
    snap = playfi.SessionSnapshot("spotify_media", True, "I'm Yours", "Artist 1", None)
    assert playfi.match_preset(snap, [preset]) is preset
    # The record written back keeps the speaker's own escaping.
    assert dict(preset.fields)["trackname"] == "I&amp;apos;m Yours"


def test_parse_presets_empty_store() -> None:
    docs = [
        "<api><presetmanagement><resultcode>1</resultcode>"
        "<response>denied</response></presetmanagement></api>"
    ]
    assert playfi.parse_presets(docs) == []
    for shape in (
        "<api><presetmanagement>denied</presetmanagement></api>",
        "<api><presetmanagement><resultcode>1</resultcode>"
        "<result>denied</result></presetmanagement></api>",
        "<api><presetmanagement><resultcode>1</resultcode></presetmanagement></api>",
    ):
        assert playfi.parse_presets([shape]) == [], shape
    assert playfi.parse_presets(["<api><transport>granted</transport></api>"]) is None


def test_info_parsers() -> None:
    assert playfi.parse_status(["<api><status>Linked</status></api>"]) == "linked"
    assert playfi.parse_headfi(["<api><headfi>AUX</headfi></api>"]) == "AUX"
    assert playfi.parse_headfi(["<api><headfi>denied</headfi></api>"]) is None
    assert playfi.parse_crossover(["<api><get_crossover>0</get_crossover></api>"]) == 0
    assert playfi.parse_cast_info(
        [
            "<api><cast><response>granted</response><castenable>1</castenable>"
            "<castdevicereportingenable>0</castdevicereportingenable>"
            "<castversion>156</castversion></cast></api>"
        ]
    ) == (True, False, 156)
    # -1 is what every speaker reports for Cast device reporting: not set.
    assert playfi.parse_cast_info(
        [
            "<api><cast><response>granted</response><castenable>1</castenable>"
            "<castdevicereportingenable>-1</castdevicereportingenable>"
            "<castversion>156</castversion></cast></api>"
        ]
    ) == (True, None, 156)
    assert playfi.parse_status([]) is None


def test_reply_result() -> None:
    assert (
        playfi.reply_result(["<api><transport>granted</transport></api>"], "transport")
        == "granted"
    )
    docs = ["<api><cast><response>denied-full</response></cast></api>"]
    assert playfi.is_denied(playfi.reply_result(docs, "cast"))
    assert playfi.reply_result(docs, "transport") is None


def test_only_safe_queries_can_be_built() -> None:
    assert playfi.query_command(playfi.QUERY_STATUS) == "<api><query>1</query></api>"
    # 22 (close zone) is allowed on purpose: only the close_zone action sends it.
    for dangerous in (24, 28, 41, 57, 69, 76, 83):
        with pytest.raises(ValueError):
            playfi.query_command(dangerous)


def test_preset_play_command() -> None:
    assert (
        playfi.preset_play_command(3)
        == "<api><query>66</query><presetindexplay><presetindex>3</presetindex></presetindexplay></api>"
    )
    assert "<presetindex>0</presetindex>" in playfi.preset_play_command(0)
    with pytest.raises(ValueError):
        playfi.preset_play_command(-1)


def test_transport_control_selected_flags() -> None:
    xml = (
        "<api><phoruslink><event><payload><deviceid>abc</deviceid>"
        "<metadata><msource>spotify_media</msource><transportcontrols>"
        "<type>BUTTON</type><name>PLAY_PAUSE</name><enabled>1</enabled><selected>0</selected>"
        "<type>TOGGLE</type><name>SHUFFLE</name><enabled>1</enabled><selected>1</selected>"
        "<type>TOGGLE</type><name>REPEAT</name><enabled>0</enabled><selected>0</selected>"
        "</transportcontrols></metadata></payload></event></phoruslink></api>"
    )
    state = playfi.parse_announce(xml)
    assert state.controls == {"PLAY_PAUSE": True, "SHUFFLE": True, "REPEAT": False}
    assert state.selected == {"PLAY_PAUSE": False, "SHUFFLE": True, "REPEAT": False}


class _Speaker:
    """A local TCP server that answers each request like the control port."""

    def __init__(self, replies: dict[int, list[str]], *, split: bool = False) -> None:
        self.replies = replies
        self.split = split
        self.requests: list[str] = []

    async def handle(self, reader, writer) -> None:
        data = await reader.read(4096)
        [request] = playfi.decode_frames(data, KEY)
        self.requests.append(request)
        query = int(request.split("<query>")[1].split("<")[0])
        for doc in self.replies.get(query, []):
            writer.write(playfi.encode(doc, KEY))
            await writer.drain()
            if self.split:
                await asyncio.sleep(0.05)
        writer.close()


@pytest.fixture
async def control_port(socket_enabled):
    servers = []

    async def _start(speaker: _Speaker) -> None:
        server = await asyncio.start_server(speaker.handle, "127.0.0.1", 0)
        servers.append(server)
        port = server.sockets[0].getsockname()[1]
        patcher = patch.object(playfi_client, "PLAYFI_CONTROL_PORT", port)
        patcher.start()
        servers.append(patcher)

    yield _start
    for item in servers:
        if hasattr(item, "stop"):
            item.stop()
        else:
            item.close()
            await item.wait_closed()


async def test_client_reads_split_preset_store(control_port) -> None:
    speaker = _Speaker({playfi.QUERY_PRESETS: PRESET_DOCS}, split=True)
    await control_port(speaker)
    presets = await playfi_client.async_get_presets("127.0.0.1")
    assert [p.slot for p in presets] == [1, 2, 5]
    assert speaker.requests == ["<api><query>60</query></api>"]


async def test_client_reads_info(control_port) -> None:
    speaker = _Speaker(
        {
            playfi.QUERY_STATUS: ["<api><status>paired</status></api>"],
            playfi.QUERY_HEADFI_INPUT: ["<api><headfi>AUX</headfi></api>"],
            playfi.QUERY_CAST_INFO: [
                "<api><cast><response>granted</response><castenable>1</castenable>"
                "<castversion>156</castversion></cast></api>"
            ],
            playfi.QUERY_CROSSOVER: ["<api><get_crossover>0</get_crossover></api>"],
        }
    )
    await control_port(speaker)
    info = await playfi_client.async_get_info("127.0.0.1")
    assert info == playfi.PlayFiInfo(
        session_state="paired",
        headfi_input="AUX",
        cast_enabled=True,
        cast_reporting_enabled=None,
        cast_version=156,
        crossover=0,
    )
    # Only documented reads are sent, one per connection.
    assert [r.split("</query>")[0] for r in speaker.requests] == [
        f"<api><query>{q}" for q in (1, 37, 80, 71)
    ]


async def test_client_raises_on_denied(control_port) -> None:
    speaker = _Speaker(
        {playfi.QUERY_PRESET_PLAY: ["<api><presetindexplay>denied</presetindexplay></api>"]}
    )
    await control_port(speaker)
    with pytest.raises(PlayFiError):
        await playfi_client.async_play_preset("127.0.0.1", 1)


async def test_client_unreachable(socket_enabled) -> None:
    with (
        patch.object(playfi_client, "PLAYFI_CONTROL_PORT", 9),
        pytest.raises(PlayFiError),
    ):
        await playfi_client.async_get_info("127.0.0.1")


async def test_client_serialises_connections_per_speaker(control_port) -> None:
    """Two reads to one speaker never hold the control port at the same time."""
    speaker = _Speaker(
        {
            playfi.QUERY_PRESETS: PRESET_DOCS,
            playfi.QUERY_STATUS: ["<api><status>available</status></api>"],
        },
        split=True,
    )
    await control_port(speaker)
    open_now = 0
    most = 0
    real = playfi_client._async_send_locked

    async def counting(*args, **kwargs):
        nonlocal open_now, most
        open_now += 1
        most = max(most, open_now)
        try:
            return await real(*args, **kwargs)
        finally:
            open_now -= 1

    with patch.object(playfi_client, "_async_send_locked", counting):
        presets, info = await asyncio.gather(
            playfi_client.async_get_presets("127.0.0.1"),
            playfi_client.async_get_info("127.0.0.1"),
        )
    assert most == 1
    assert len(presets) == 3 and info.session_state == "available"


def test_debug_query_allows_only_status_and_group_queries() -> None:
    from custom_components.playfair.playfi import debug_query_id

    assert debug_query_id("<api><query>1</query></api>") == 1
    assert debug_query_id(
        "<api><query>8</query><deviceid>x</deviceid><group><name>G</name></group></api>"
    ) == 8
    assert debug_query_id("<api><query>24</query></api>") is None
    assert debug_query_id("<api><query>76</query></api>") is None
    assert debug_query_id("<api><query>8</query><query>24</query></api>") is None
    assert debug_query_id("<x><query>1</query></x>") is None
    assert debug_query_id("not xml") is None


def test_debug_allows_only_the_listed_queries() -> None:
    from custom_components.playfair import playfi

    assert playfi.debug_document_ok("<api><query>1</query></api>")
    assert not playfi.debug_document_ok("<api><query>24</query></api>")
    sling = "<api><query>50</query><slingplayback>{}</slingplayback></api>"
    primary = "<primarydeviceid>0a1b2c3d4e5f</primarydeviceid>"
    assert playfi.debug_document_ok(sling.format(primary))
    for body in ("", "<primarydeviceid></primarydeviceid>", "<primarydeviceid>all</primarydeviceid>"):
        assert not playfi.debug_document_ok(sling.format(body))
    assert not playfi.debug_document_ok("<api><query>50</query></api>")
    assert not playfi.debug_document_ok(
        "<api><phoruslink><event><type>x</type><payload/></event></phoruslink></api>"
    )
