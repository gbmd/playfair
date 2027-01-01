"""DTS Play-Fi local protocol (reverse-engineered).

Play-Fi devices speak a simple protocol on the LAN: XML documents
(``<api>...</api>``) encrypted with Blowfish in ECB mode under a key that is
fixed across every Play-Fi app and device. Two flows matter here:

* **Now playing** — the speaker *broadcasts* its state to UDP ``255.255.255.255:
  10102`` every few seconds, unprompted. Decrypting it yields the metadata and
  transport state of whatever the speaker is playing itself (AirPlay, Spotify
  Connect, ...), which no other local interface exposes. Reading it is passive:
  it needs no pairing and never interrupts playback.
* **Control** — a transport or volume command is a single encrypted document
  sent over a short-lived TCP connection to the speaker on port 10113, answered
  with ``granted``. This also needs no pairing.

This module is pure (crypto, framing, message building and parsing); the socket
I/O lives in :mod:`.playfi_client`. See ``docs/PLAYFI_CONTROL.md``.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import html
import re
import struct
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

# Transport control codes, from the app's ``n1`` enum.
TRANSPORT_SHUFFLE_ON = 0
TRANSPORT_SHUFFLE_OFF = 1
TRANSPORT_REPEAT_ON = 2
TRANSPORT_REPEAT_OFF = 3
TRANSPORT_PREVIOUS = 4
TRANSPORT_NEXT = 5
TRANSPORT_PLAY = 6
TRANSPORT_PAUSE = 7

# ``<query>`` ids that tag each request type. See docs/PLAYFI_QUERIES.md.
QUERY_STATUS = 1
QUERY_CHANGE_NAME = 23
QUERY_TRANSPORT = 31
QUERY_HEADFI_INPUT = 37
QUERY_REMOTE_VOLUMES = 56
QUERY_PRESETS = 60
QUERY_PRESETS_SAVE = 61
QUERY_PRESET_PLAY = 66
QUERY_CROSSOVER = 71
QUERY_CAST_INFO = 80
QUERY_GROUP_ADD = 8
QUERY_GROUP_REMOVE = 9
QUERY_GROUP_EDIT = 10
QUERY_GROUP_RENAME = 11
QUERY_GROUP_DELETE = 12
QUERY_MULTICHANNEL_ADD = 13
QUERY_MULTICHANNEL_REMOVE = 14
QUERY_MULTICHANNEL_RENAME = 15
QUERY_MULTICHANNEL_SWAP = 40
QUERY_SERVICE_GROUP_ADD = 18
QUERY_SERVICE_GROUP_REMOVE = 19
QUERY_SERVICE_GROUP_RENAME = 21
# One speaker's own volume, and its extra audio delay (the app's Sync Helper).
QUERY_VOLUME = 17
QUERY_SYNC_DELAY = 36
QUERY_REMOTE_LINK = 32
QUERY_REMOTE_UNLINK = 33
# "Playback handover" in the Play-Fi app: a now-playing record with a primary
# speaker and the ones linked to it. What a speaker does with it is unknown.
QUERY_SLING_PLAYBACK = 50
# The Play-Fi app's "Close zone": the speaker ends its session (stop_redist).
QUERY_CLOSE_ZONE = 22
# Line-in sharing: 39 opens the source's input, 34 adds a speaker, and 3 ends
# the share (only ever sent as a "remoteclose").
QUERY_CANCEL = 3
QUERY_HEADFI_NEGOTIATE = 34
QUERY_HEADFI_OPEN = 39
# The service type of a Spotify group (service group queries 18 and 19).
SERVICE_TYPE_SPOTIFY = "servicetype-spotify-connect"
# Bits of the announce's capability mask (<redist>): the speaker has the
# Power Sleep Timer (switch off after a period of non-use), and it is on.
CAPABILITY_SLEEP_MODE = 37
CAPABILITY_SLEEP_MODE_ON = 38
# What the debug action may send: the status read and the volume, group and
# link queries under investigation, and the playback handover if it names a
# primary speaker. Nothing known to disrupt a speaker (24, 76).
DEBUG_QUERIES = frozenset(
    {
        QUERY_STATUS,
        QUERY_GROUP_ADD,
        QUERY_GROUP_REMOVE,
        QUERY_GROUP_EDIT,
        QUERY_VOLUME,
        QUERY_REMOTE_LINK,
        QUERY_REMOTE_UNLINK,
        QUERY_SLING_PLAYBACK,
    }
)
# Only these queries are ever sent. Every one of them is verified on hardware as
# a pure read or as a command the integration means to send. The disruptive
# ones (24, 28, 41-44, 57, 69, 83) must never be added here, nor 76: a bare
# 76 was seen to flip the home theater flag between reads. 22 does disrupt
# playback, but on purpose: it is only sent by the close_zone action.
SAFE_QUERIES = frozenset(
    {
        QUERY_STATUS,
        QUERY_CHANGE_NAME,
        QUERY_TRANSPORT,
        QUERY_HEADFI_INPUT,
        QUERY_REMOTE_VOLUMES,
        QUERY_PRESETS,
        QUERY_PRESETS_SAVE,
        QUERY_PRESET_PLAY,
        QUERY_CROSSOVER,
        QUERY_CAST_INFO,
        # Saved groups: these edit the stored group definitions the Play-Fi
        # app shows; they do not link speakers on their own.
        QUERY_GROUP_ADD,
        QUERY_GROUP_RENAME,
        QUERY_GROUP_DELETE,
        QUERY_SERVICE_GROUP_ADD,
        QUERY_SERVICE_GROUP_REMOVE,
        QUERY_SERVICE_GROUP_RENAME,
        # One speaker's own volume and audio delay.
        QUERY_VOLUME,
        QUERY_SYNC_DELAY,
        # Live multiroom link: sent to the leader while it plays, naming the
        # member to link or unlink (verified on Loewe and Philips units).
        QUERY_REMOTE_LINK,
        QUERY_REMOTE_UNLINK,
        # Stereo pairs: sent to both speakers of the pair (verified on two
        # Loewe mr3 units, captured from the Play-Fi app).
        QUERY_MULTICHANNEL_ADD,
        QUERY_MULTICHANNEL_REMOVE,
        QUERY_MULTICHANNEL_RENAME,
        QUERY_MULTICHANNEL_SWAP,
        # Line-in sharing.
        QUERY_CANCEL,
        QUERY_HEADFI_NEGOTIATE,
        QUERY_HEADFI_OPEN,
        # Close zone: ends the speaker's session and dissolves its live group.
        QUERY_CLOSE_ZONE,
    }
)

# Values of the ``status`` reply (query 1).
SESSION_STATES = ("available", "updating", "paired", "linked")

# ``<msource>`` values for sessions the speaker runs itself.
PLAYFI_AIRPLAY = "airplay_media"
PLAYFI_SPOTIFY = "spotify_media"
PLAYFI_SOURCE_NAMES = {PLAYFI_AIRPLAY: "AirPlay", PLAYFI_SPOTIFY: "Spotify Connect"}
# ``<msource>`` values that mean the speaker is not playing anything.
_IDLE_SOURCES = {"", "none", "idle"}
# What the speaker plays from its line-in (AUX) input.
LINE_IN = "Line in"
# Spellings the generic ``foo_bar_media`` -> "Foo Bar" rule would get wrong.
# The values are what the speakers report, so services not listed here still
# get a readable name.
_SERVICE_NAMES = {
    "amazon": "Amazon Music",
    "amazonmusic": "Amazon Music",
    "aux": LINE_IN,
    "linein": LINE_IN,
    "line_in": LINE_IN,
    "bluetooth": "Bluetooth",
    "deezer": "Deezer",
    "iheart": "iHeartRadio",
    "iheartradio": "iHeartRadio",
    "napster": "Napster",
    "pandora": "Pandora",
    "qobuz": "Qobuz",
    "siriusxm": "SiriusXM",
    "soundcloud": "SoundCloud",
    "tidal": "Tidal",
    "tunein": "TuneIn",
    "usb": "USB",
}


def source_name(msource: str | None) -> str | None:
    """A display name for an ``<msource>`` value, e.g. ``tidal_media`` -> Tidal."""
    if msource is None or msource.strip().lower() in _IDLE_SOURCES:
        return None
    if msource in PLAYFI_SOURCE_NAMES:
        return PLAYFI_SOURCE_NAMES[msource]
    key = msource.strip().lower().removesuffix("_media")
    if key in _SERVICE_NAMES:
        return _SERVICE_NAMES[key]
    return " ".join(part.capitalize() for part in key.split("_") if part) or None

# Sentinel volume that mutes the speaker in a remote-volumes request.
VOLUME_MUTE = 255

# ``<pstate>`` values. Confirmed against a capture of driven pause/resume:
# 1 is playing, 2 is paused. (0 and others are treated as not playing.)
PSTATE_PLAYING = 1
PSTATE_PAUSED = 2

_MASK = 0xFFFFFFFF

_P_INIT = (
    0x243f6a88, 0x85a308d3, 0x13198a2e, 0x03707344, 0xa4093822, 0x299f31d0,
    0x082efa98, 0xec4e6c89, 0x452821e6, 0x38d01377, 0xbe5466cf, 0x34e90c6c,
    0xc0ac29b7, 0xc97c50dd, 0x3f84d5b5, 0xb5470917, 0x9216d5d9, 0x8979fb1b,
)

_S_INIT = (
    0xd1310ba6, 0x98dfb5ac, 0x2ffd72db, 0xd01adfb7, 0xb8e1afed, 0x6a267e96, 0xba7c9045, 0xf12c7f99,
    0x24a19947, 0xb3916cf7, 0x0801f2e2, 0x858efc16, 0x636920d8, 0x71574e69, 0xa458fea3, 0xf4933d7e,
    0x0d95748f, 0x728eb658, 0x718bcd58, 0x82154aee, 0x7b54a41d, 0xc25a59b5, 0x9c30d539, 0x2af26013,
    0xc5d1b023, 0x286085f0, 0xca417918, 0xb8db38ef, 0x8e79dcb0, 0x603a180e, 0x6c9e0e8b, 0xb01e8a3e,
    0xd71577c1, 0xbd314b27, 0x78af2fda, 0x55605c60, 0xe65525f3, 0xaa55ab94, 0x57489862, 0x63e81440,
    0x55ca396a, 0x2aab10b6, 0xb4cc5c34, 0x1141e8ce, 0xa15486af, 0x7c72e993, 0xb3ee1411, 0x636fbc2a,
    0x2ba9c55d, 0x741831f6, 0xce5c3e16, 0x9b87931e, 0xafd6ba33, 0x6c24cf5c, 0x7a325381, 0x28958677,
    0x3b8f4898, 0x6b4bb9af, 0xc4bfe81b, 0x66282193, 0x61d809cc, 0xfb21a991, 0x487cac60, 0x5dec8032,
    0xef845d5d, 0xe98575b1, 0xdc262302, 0xeb651b88, 0x23893e81, 0xd396acc5, 0x0f6d6ff3, 0x83f44239,
    0x2e0b4482, 0xa4842004, 0x69c8f04a, 0x9e1f9b5e, 0x21c66842, 0xf6e96c9a, 0x670c9c61, 0xabd388f0,
    0x6a51a0d2, 0xd8542f68, 0x960fa728, 0xab5133a3, 0x6eef0b6c, 0x137a3be4, 0xba3bf050, 0x7efb2a98,
    0xa1f1651d, 0x39af0176, 0x66ca593e, 0x82430e88, 0x8cee8619, 0x456f9fb4, 0x7d84a5c3, 0x3b8b5ebe,
    0xe06f75d8, 0x85c12073, 0x401a449f, 0x56c16aa6, 0x4ed3aa62, 0x363f7706, 0x1bfedf72, 0x429b023d,
    0x37d0d724, 0xd00a1248, 0xdb0fead3, 0x49f1c09b, 0x075372c9, 0x80991b7b, 0x25d479d8, 0xf6e8def7,
    0xe3fe501a, 0xb6794c3b, 0x976ce0bd, 0x04c006ba, 0xc1a94fb6, 0x409f60c4, 0x5e5c9ec2, 0x196a2463,
    0x68fb6faf, 0x3e6c53b5, 0x1339b2eb, 0x3b52ec6f, 0x6dfc511f, 0x9b30952c, 0xcc814544, 0xaf5ebd09,
    0xbee3d004, 0xde334afd, 0x660f2807, 0x192e4bb3, 0xc0cba857, 0x45c8740f, 0xd20b5f39, 0xb9d3fbdb,
    0x5579c0bd, 0x1a60320a, 0xd6a100c6, 0x402c7279, 0x679f25fe, 0xfb1fa3cc, 0x8ea5e9f8, 0xdb3222f8,
    0x3c7516df, 0xfd616b15, 0x2f501ec8, 0xad0552ab, 0x323db5fa, 0xfd238760, 0x53317b48, 0x3e00df82,
    0x9e5c57bb, 0xca6f8ca0, 0x1a87562e, 0xdf1769db, 0xd542a8f6, 0x287effc3, 0xac6732c6, 0x8c4f5573,
    0x695b27b0, 0xbbca58c8, 0xe1ffa35d, 0xb8f011a0, 0x10fa3d98, 0xfd2183b8, 0x4afcb56c, 0x2dd1d35b,
    0x9a53e479, 0xb6f84565, 0xd28e49bc, 0x4bfb9790, 0xe1ddf2da, 0xa4cb7e33, 0x62fb1341, 0xcee4c6e8,
    0xef20cada, 0x36774c01, 0xd07e9efe, 0x2bf11fb4, 0x95dbda4d, 0xae909198, 0xeaad8e71, 0x6b93d5a0,
    0xd08ed1d0, 0xafc725e0, 0x8e3c5b2f, 0x8e7594b7, 0x8ff6e2fb, 0xf2122b64, 0x8888b812, 0x900df01c,
    0x4fad5ea0, 0x688fc31c, 0xd1cff191, 0xb3a8c1ad, 0x2f2f2218, 0xbe0e1777, 0xea752dfe, 0x8b021fa1,
    0xe5a0cc0f, 0xb56f74e8, 0x18acf3d6, 0xce89e299, 0xb4a84fe0, 0xfd13e0b7, 0x7cc43b81, 0xd2ada8d9,
    0x165fa266, 0x80957705, 0x93cc7314, 0x211a1477, 0xe6ad2065, 0x77b5fa86, 0xc75442f5, 0xfb9d35cf,
    0xebcdaf0c, 0x7b3e89a0, 0xd6411bd3, 0xae1e7e49, 0x00250e2d, 0x2071b35e, 0x226800bb, 0x57b8e0af,
    0x2464369b, 0xf009b91e, 0x5563911d, 0x59dfa6aa, 0x78c14389, 0xd95a537f, 0x207d5ba2, 0x02e5b9c5,
    0x83260376, 0x6295cfa9, 0x11c81968, 0x4e734a41, 0xb3472dca, 0x7b14a94a, 0x1b510052, 0x9a532915,
    0xd60f573f, 0xbc9bc6e4, 0x2b60a476, 0x81e67400, 0x08ba6fb5, 0x571be91f, 0xf296ec6b, 0x2a0dd915,
    0xb6636521, 0xe7b9f9b6, 0xff34052e, 0xc5855664, 0x53b02d5d, 0xa99f8fa1, 0x08ba4799, 0x6e85076a,
    0x4b7a70e9, 0xb5b32944, 0xdb75092e, 0xc4192623, 0xad6ea6b0, 0x49a7df7d, 0x9cee60b8, 0x8fedb266,
    0xecaa8c71, 0x699a17ff, 0x5664526c, 0xc2b19ee1, 0x193602a5, 0x75094c29, 0xa0591340, 0xe4183a3e,
    0x3f54989a, 0x5b429d65, 0x6b8fe4d6, 0x99f73fd6, 0xa1d29c07, 0xefe830f5, 0x4d2d38e6, 0xf0255dc1,
    0x4cdd2086, 0x8470eb26, 0x6382e9c6, 0x021ecc5e, 0x09686b3f, 0x3ebaefc9, 0x3c971814, 0x6b6a70a1,
    0x687f3584, 0x52a0e286, 0xb79c5305, 0xaa500737, 0x3e07841c, 0x7fdeae5c, 0x8e7d44ec, 0x5716f2b8,
    0xb03ada37, 0xf0500c0d, 0xf01c1f04, 0x0200b3ff, 0xae0cf51a, 0x3cb574b2, 0x25837a58, 0xdc0921bd,
    0xd19113f9, 0x7ca92ff6, 0x94324773, 0x22f54701, 0x3ae5e581, 0x37c2dadc, 0xc8b57634, 0x9af3dda7,
    0xa9446146, 0x0fd0030e, 0xecc8c73e, 0xa4751e41, 0xe238cd99, 0x3bea0e2f, 0x3280bba1, 0x183eb331,
    0x4e548b38, 0x4f6db908, 0x6f420d03, 0xf60a04bf, 0x2cb81290, 0x24977c79, 0x5679b072, 0xbcaf89af,
    0xde9a771f, 0xd9930810, 0xb38bae12, 0xdccf3f2e, 0x5512721f, 0x2e6b7124, 0x501adde6, 0x9f84cd87,
    0x7a584718, 0x7408da17, 0xbc9f9abc, 0xe94b7d8c, 0xec7aec3a, 0xdb851dfa, 0x63094366, 0xc464c3d2,
    0xef1c1847, 0x3215d908, 0xdd433b37, 0x24c2ba16, 0x12a14d43, 0x2a65c451, 0x50940002, 0x133ae4dd,
    0x71dff89e, 0x10314e55, 0x81ac77d6, 0x5f11199b, 0x043556f1, 0xd7a3c76b, 0x3c11183b, 0x5924a509,
    0xf28fe6ed, 0x97f1fbfa, 0x9ebabf2c, 0x1e153c6e, 0x86e34570, 0xeae96fb1, 0x860e5e0a, 0x5a3e2ab3,
    0x771fe71c, 0x4e3d06fa, 0x2965dcb9, 0x99e71d0f, 0x803e89d6, 0x5266c825, 0x2e4cc978, 0x9c10b36a,
    0xc6150eba, 0x94e2ea78, 0xa5fc3c53, 0x1e0a2df4, 0xf2f74ea7, 0x361d2b3d, 0x1939260f, 0x19c27960,
    0x5223a708, 0xf71312b6, 0xebadfe6e, 0xeac31f66, 0xe3bc4595, 0xa67bc883, 0xb17f37d1, 0x018cff28,
    0xc332ddef, 0xbe6c5aa5, 0x65582185, 0x68ab9802, 0xeecea50f, 0xdb2f953b, 0x2aef7dad, 0x5b6e2f84,
    0x1521b628, 0x29076170, 0xecdd4775, 0x619f1510, 0x13cca830, 0xeb61bd96, 0x0334fe1e, 0xaa0363cf,
    0xb5735c90, 0x4c70a239, 0xd59e9e0b, 0xcbaade14, 0xeecc86bc, 0x60622ca7, 0x9cab5cab, 0xb2f3846e,
    0x648b1eaf, 0x19bdf0ca, 0xa02369b9, 0x655abb50, 0x40685a32, 0x3c2ab4b3, 0x319ee9d5, 0xc021b8f7,
    0x9b540b19, 0x875fa099, 0x95f7997e, 0x623d7da8, 0xf837889a, 0x97e32d77, 0x11ed935f, 0x16681281,
    0x0e358829, 0xc7e61fd6, 0x96dedfa1, 0x7858ba99, 0x57f584a5, 0x1b227263, 0x9b83c3ff, 0x1ac24696,
    0xcdb30aeb, 0x532e3054, 0x8fd948e4, 0x6dbc3128, 0x58ebf2ef, 0x34c6ffea, 0xfe28ed61, 0xee7c3c73,
    0x5d4a14d9, 0xe864b7e3, 0x42105d14, 0x203e13e0, 0x45eee2b6, 0xa3aaabea, 0xdb6c4f15, 0xfacb4fd0,
    0xc742f442, 0xef6abbb5, 0x654f3b1d, 0x41cd2105, 0xd81e799e, 0x86854dc7, 0xe44b476a, 0x3d816250,
    0xcf62a1f2, 0x5b8d2646, 0xfc8883a0, 0xc1c7b6a3, 0x7f1524c3, 0x69cb7492, 0x47848a0b, 0x5692b285,
    0x095bbf00, 0xad19489d, 0x1462b174, 0x23820e00, 0x58428d2a, 0x0c55f5ea, 0x1dadf43e, 0x233f7061,
    0x3372f092, 0x8d937e41, 0xd65fecf1, 0x6c223bdb, 0x7cde3759, 0xcbee7460, 0x4085f2a7, 0xce77326e,
    0xa6078084, 0x19f8509e, 0xe8efd855, 0x61d99735, 0xa969a7aa, 0xc50c06c2, 0x5a04abfc, 0x800bcadc,
    0x9e447a2e, 0xc3453484, 0xfdd56705, 0x0e1e9ec9, 0xdb73dbd3, 0x105588cd, 0x675fda79, 0xe3674340,
    0xc5c43465, 0x713e38d8, 0x3d28f89e, 0xf16dff20, 0x153e21e7, 0x8fb03d4a, 0xe6e39f2b, 0xdb83adf7,
    0xe93d5a68, 0x948140f7, 0xf64c261c, 0x94692934, 0x411520f7, 0x7602d4f7, 0xbcf46b2e, 0xd4a20068,
    0xd4082471, 0x3320f46a, 0x43b7d4b7, 0x500061af, 0x1e39f62e, 0x97244546, 0x14214f74, 0xbf8b8840,
    0x4d95fc1d, 0x96b591af, 0x70f4ddd3, 0x66a02f45, 0xbfbc09ec, 0x03bd9785, 0x7fac6dd0, 0x31cb8504,
    0x96eb27b3, 0x55fd3941, 0xda2547e6, 0xabca0a9a, 0x28507825, 0x530429f4, 0x0a2c86da, 0xe9b66dfb,
    0x68dc1462, 0xd7486900, 0x680ec0a4, 0x27a18dee, 0x4f3ffea2, 0xe887ad8c, 0xb58ce006, 0x7af4d6b6,
    0xaace1e7c, 0xd3375fec, 0xce78a399, 0x406b2a42, 0x20fe9e35, 0xd9f385b9, 0xee39d7ab, 0x3b124e8b,
    0x1dc9faf7, 0x4b6d1856, 0x26a36631, 0xeae397b2, 0x3a6efa74, 0xdd5b4332, 0x6841e7f7, 0xca7820fb,
    0xfb0af54e, 0xd8feb397, 0x454056ac, 0xba489527, 0x55533a3a, 0x20838d87, 0xfe6ba9b7, 0xd096954b,
    0x55a867bc, 0xa1159a58, 0xcca92963, 0x99e1db33, 0xa62a4a56, 0x3f3125f9, 0x5ef47e1c, 0x9029317c,
    0xfdf8e802, 0x04272f70, 0x80bb155c, 0x05282ce3, 0x95c11548, 0xe4c66d22, 0x48c1133f, 0xc70f86dc,
    0x07f9c9ee, 0x41041f0f, 0x404779a4, 0x5d886e17, 0x325f51eb, 0xd59bc0d1, 0xf2bcc18f, 0x41113564,
    0x257b7834, 0x602a9c60, 0xdff8e8a3, 0x1f636c1b, 0x0e12b4c2, 0x02e1329e, 0xaf664fd1, 0xcad18115,
    0x6b2395e0, 0x333e92e1, 0x3b240b62, 0xeebeb922, 0x85b2a20e, 0xe6ba0d99, 0xde720c8c, 0x2da2f728,
    0xd0127845, 0x95b794fd, 0x647d0862, 0xe7ccf5f0, 0x5449a36f, 0x877d48fa, 0xc39dfd27, 0xf33e8d1e,
    0x0a476341, 0x992eff74, 0x3a6f6eab, 0xf4f8fd37, 0xa812dc60, 0xa1ebddf8, 0x991be14c, 0xdb6e6b0d,
    0xc67b5510, 0x6d672c37, 0x2765d43b, 0xdcd0e804, 0xf1290dc7, 0xcc00ffa3, 0xb5390f92, 0x690fed0b,
    0x667b9ffb, 0xcedb7d9c, 0xa091cf0b, 0xd9155ea3, 0xbb132f88, 0x515bad24, 0x7b9479bf, 0x763bd6eb,
    0x37392eb3, 0xcc115979, 0x8026e297, 0xf42e312d, 0x6842ada7, 0xc66a2b3b, 0x12754ccc, 0x782ef11c,
    0x6a124237, 0xb79251e7, 0x06a1bbe6, 0x4bfb6350, 0x1a6b1018, 0x11caedfa, 0x3d25bdd8, 0xe2e1c3c9,
    0x44421659, 0x0a121386, 0xd90cec6e, 0xd5abea2a, 0x64af674e, 0xda86a85f, 0xbebfe988, 0x64e4c3fe,
    0x9dbc8057, 0xf0f7c086, 0x60787bf8, 0x6003604d, 0xd1fd8346, 0xf6381fb0, 0x7745ae04, 0xd736fccc,
    0x83426b33, 0xf01eab71, 0xb0804187, 0x3c005e5f, 0x77a057be, 0xbde8ae24, 0x55464299, 0xbf582e61,
    0x4e58f48f, 0xf2ddfda2, 0xf474ef38, 0x8789bdc2, 0x5366f9c3, 0xc8b38e74, 0xb475f255, 0x46fcd9b9,
    0x7aeb2661, 0x8b1ddf84, 0x846a0e79, 0x915f95e2, 0x466e598e, 0x20b45770, 0x8cd55591, 0xc902de4c,
    0xb90bace1, 0xbb8205d0, 0x11a86248, 0x7574a99e, 0xb77f19b6, 0xe0a9dc09, 0x662d09a1, 0xc4324633,
    0xe85a1f02, 0x09f0be8c, 0x4a99a025, 0x1d6efe10, 0x1ab93d1d, 0x0ba5a4df, 0xa186f20f, 0x2868f169,
    0xdcb7da83, 0x573906fe, 0xa1e2ce9b, 0x4fcd7f52, 0x50115e01, 0xa70683fa, 0xa002b5c4, 0x0de6d027,
    0x9af88c27, 0x773f8641, 0xc3604c06, 0x61a806b5, 0xf0177a28, 0xc0f586e0, 0x006058aa, 0x30dc7d62,
    0x11e69ed7, 0x2338ea63, 0x53c2dd94, 0xc2c21634, 0xbbcbee56, 0x90bcb6de, 0xebfc7da1, 0xce591d76,
    0x6f05e409, 0x4b7c0188, 0x39720a3d, 0x7c927c24, 0x86e3725f, 0x724d9db9, 0x1ac15bb4, 0xd39eb8fc,
    0xed545578, 0x08fca5b5, 0xd83d7cd3, 0x4dad0fc4, 0x1e50ef5e, 0xb161e6f8, 0xa28514d9, 0x6c51133c,
    0x6fd5c7e7, 0x56e14ec4, 0x362abfce, 0xddc6c837, 0xd79a3234, 0x92638212, 0x670efa8e, 0x406000e0,
    0x3a39ce37, 0xd3faf5cf, 0xabc27737, 0x5ac52d1b, 0x5cb0679e, 0x4fa33742, 0xd3822740, 0x99bc9bbe,
    0xd5118e9d, 0xbf0f7315, 0xd62d1c7e, 0xc700c47b, 0xb78c1b6b, 0x21a19045, 0xb26eb1be, 0x6a366eb4,
    0x5748ab2f, 0xbc946e79, 0xc6a376d2, 0x6549c2c8, 0x530ff8ee, 0x468dde7d, 0xd5730a1d, 0x4cd04dc6,
    0x2939bbdb, 0xa9ba4650, 0xac9526e8, 0xbe5ee304, 0xa1fad5f0, 0x6a2d519a, 0x63ef8ce2, 0x9a86ee22,
    0xc089c2b8, 0x43242ef6, 0xa51e03aa, 0x9cf2d0a4, 0x83c061ba, 0x9be96a4d, 0x8fe51550, 0xba645bd6,
    0x2826a2f9, 0xa73a3ae1, 0x4ba99586, 0xef5562e9, 0xc72fefd3, 0xf752f7da, 0x3f046f69, 0x77fa0a59,
    0x80e4a915, 0x87b08601, 0x9b09e6ad, 0x3b3ee593, 0xe990fd5a, 0x9e34d797, 0x2cf0b7d9, 0x022b8b51,
    0x96d5ac3a, 0x017da67d, 0xd1cf3ed6, 0x7c7d2d28, 0x1f9f25cf, 0xadf2b89b, 0x5ad6b472, 0x5a88f54c,
    0xe029ac71, 0xe019a5e6, 0x47b0acfd, 0xed93fa9b, 0xe8d3c48d, 0x283b57cc, 0xf8d56629, 0x79132e28,
    0x785f0191, 0xed756055, 0xf7960e44, 0xe3d35e8c, 0x15056dd4, 0x88f46dba, 0x03a16125, 0x0564f0bd,
    0xc3eb9e15, 0x3c9057a2, 0x97271aec, 0xa93a072a, 0x1b3f6d9b, 0x1e6321f5, 0xf59c66fb, 0x26dcf319,
    0x7533d928, 0xb155fdf5, 0x03563482, 0x8aba3cbb, 0x28517711, 0xc20ad9f8, 0xabcc5167, 0xccad925f,
    0x4de81751, 0x3830dc8e, 0x379d5862, 0x9320f991, 0xea7a90c2, 0xfb3e7bce, 0x5121ce64, 0x774fbe32,
    0xa8b6e37e, 0xc3293d46, 0x48de5369, 0x6413e680, 0xa2ae0810, 0xdd6db224, 0x69852dfd, 0x09072166,
    0xb39a460a, 0x6445c0dd, 0x586cdecf, 0x1c20c8ae, 0x5bbef7dd, 0x1b588d40, 0xccd2017f, 0x6bb4e3bb,
    0xdda26a7e, 0x3a59ff45, 0x3e350a44, 0xbcb4cdd5, 0x72eacea8, 0xfa6484bb, 0x8d6612ae, 0xbf3c6f47,
    0xd29be463, 0x542f5d9e, 0xaec2771b, 0xf64e6370, 0x740e0d8d, 0xe75b1357, 0xf8721671, 0xaf537d5d,
    0x4040cb08, 0x4eb4e2cc, 0x34d2466a, 0x0115af84, 0xe1b00428, 0x95983a1d, 0x06b89fb4, 0xce6ea048,
    0x6f3f3b82, 0x3520ab82, 0x011a1d4b, 0x277227f8, 0x611560b1, 0xe7933fdc, 0xbb3a792b, 0x344525bd,
    0xa08839e1, 0x51ce794b, 0x2f32c9b7, 0xa01fbac9, 0xe01cc87e, 0xbcc7d1f6, 0xcf0111c3, 0xa1e8aac7,
    0x1a908749, 0xd44fbd9a, 0xd0dadecb, 0xd50ada38, 0x0339c32a, 0xc6913667, 0x8df9317c, 0xe0b12b4f,
    0xf79e59b7, 0x43f5bb3a, 0xf2d519ff, 0x27d9459c, 0xbf97222c, 0x15e6fc2a, 0x0f91fc71, 0x9b941525,
    0xfae59361, 0xceb69ceb, 0xc2a86459, 0x12baa8d1, 0xb6c1075e, 0xe3056a0c, 0x10d25065, 0xcb03a442,
    0xe0ec6e0e, 0x1698db3b, 0x4c98a0be, 0x3278e964, 0x9f1f9532, 0xe0d392df, 0xd3a0342b, 0x8971f21e,
    0x1b0a7441, 0x4ba3348c, 0xc5be7120, 0xc37632d8, 0xdf359f8d, 0x9b992f2e, 0xe60b6f47, 0x0fe3f11d,
    0xe54cda54, 0x1edad891, 0xce6279cf, 0xcd3e7e6f, 0x1618b166, 0xfd2c1d05, 0x848fd2c5, 0xf6fb2299,
    0xf523f357, 0xa6327623, 0x93a83531, 0x56cccd02, 0xacf08162, 0x5a75ebb5, 0x6e163697, 0x88d273cc,
    0xde966292, 0x81b949d0, 0x4c50901b, 0x71c65614, 0xe6c6c7bd, 0x327a140a, 0x45e1d006, 0xc3f27b9a,
    0xc9aa53fd, 0x62a80f00, 0xbb25bfe2, 0x35bdd2f6, 0x71126905, 0xb2040222, 0xb6cbcf7c, 0xcd769c2b,
    0x53113ec0, 0x1640e3d3, 0x38abbd60, 0x2547adf0, 0xba38209c, 0xf746ce76, 0x77afa1c5, 0x20756060,
    0x85cbfe4e, 0x8ae88dd8, 0x7aaaf9b0, 0x4cf9aa7e, 0x1948c25c, 0x02fb8a8c, 0x01c36ae4, 0xd6ebe1f9,
    0x90d4f869, 0xa65cdea0, 0x3f09252d, 0xc208e69f, 0xb74e6132, 0xce77e25b, 0x578fdfe3, 0x3ac372e6,
)


class _Blowfish:
    """Minimal Blowfish ECB cipher (no external dependency)."""

    def __init__(self, key: bytes) -> None:
        self._p = list(_P_INIT)
        self._s = [list(_S_INIT[i * 256:(i + 1) * 256]) for i in range(4)]
        klen = len(key)
        j = 0
        for i in range(18):
            k = 0
            for _ in range(4):
                k = ((k << 8) | key[j % klen]) & _MASK
                j += 1
            self._p[i] ^= k
        left = right = 0
        for i in range(0, 18, 2):
            left, right = self._encrypt_block(left, right)
            self._p[i], self._p[i + 1] = left, right
        for n in range(4):
            for i in range(0, 256, 2):
                left, right = self._encrypt_block(left, right)
                self._s[n][i], self._s[n][i + 1] = left, right

    def _f(self, x: int) -> int:
        s = self._s
        return (
            (((s[0][(x >> 24) & 0xFF] + s[1][(x >> 16) & 0xFF]) & _MASK)
             ^ s[2][(x >> 8) & 0xFF]) + s[3][x & 0xFF]
        ) & _MASK

    def _encrypt_block(self, left: int, right: int) -> tuple[int, int]:
        p = self._p
        for i in range(16):
            left = (left ^ p[i]) & _MASK
            right = (right ^ self._f(left)) & _MASK
            left, right = right, left
        left, right = right, left
        return (left ^ p[17]) & _MASK, (right ^ p[16]) & _MASK

    def _decrypt_block(self, left: int, right: int) -> tuple[int, int]:
        p = self._p
        for i in range(17, 1, -1):
            left = (left ^ p[i]) & _MASK
            right = (right ^ self._f(left)) & _MASK
            left, right = right, left
        left, right = right, left
        return (left ^ p[0]) & _MASK, (right ^ p[1]) & _MASK

    def encrypt(self, data: bytes) -> bytes:
        out = bytearray()
        for i in range(0, len(data), 8):
            left, right = struct.unpack(">II", data[i:i + 8])
            left, right = self._encrypt_block(left, right)
            out += struct.pack(">II", left, right)
        return bytes(out)

    def decrypt(self, data: bytes) -> bytes:
        out = bytearray()
        for i in range(0, len(data), 8):
            left, right = struct.unpack(">II", data[i:i + 8])
            left, right = self._decrypt_block(left, right)
            out += struct.pack(">II", left, right)
        return bytes(out)


@functools.lru_cache(maxsize=1)
def _cipher(key: bytes) -> _Blowfish:
    # The key schedule costs milliseconds in pure Python and the key never changes.
    return _Blowfish(key)


def encode(xml: str, key: bytes) -> bytes:
    """Frame and encrypt one document for sending to a speaker.

    The plaintext is the XML followed by a newline, null-padded to the Blowfish
    block size; the wire frame is that ciphertext plus a trailing newline
    delimiter. Byte-for-byte identical to the official app's framing.
    """
    plain = xml.encode() + b"\n"
    if len(plain) % 8:
        plain += b"\x00" * (8 - len(plain) % 8)
    return _cipher(key).encrypt(plain) + b"\n"


def decode(raw: bytes, key: bytes) -> str | None:
    """Decrypt a received frame and return the ``<api>...</api>`` document.

    Returns None if the frame does not decrypt to a Play-Fi document. Tolerates
    the optional trailing-newline delimiter and any post-document padding.
    """
    data = raw[:-1] if len(raw) % 8 == 1 and raw.endswith(b"\n") else raw
    data = data[: len(data) - (len(data) % 8)]
    if not data:
        return None
    try:
        plain = _cipher(key).decrypt(data)
    except (struct.error, ValueError):
        return None
    end = plain.find(b"</api>")
    start = plain.find(b"<api>")
    if start == -1 or end == -1:
        return None
    return plain[start:end + len(b"</api>")].decode("utf-8", "replace")


def _field(tag: str, value: str | int) -> str:
    return f"<{tag}>{escape(str(value))}</{tag}>"


def query_command(query: int, body: str = "") -> str:
    """Build a ``<api>`` request for one of the :data:`SAFE_QUERIES`."""
    if query not in SAFE_QUERIES:
        raise ValueError(f"Play-Fi query {query} is not allowed")
    return f"<api>{_field('query', query)}{body}</api>"


# Names longer than this are refused before sending; the speaker's own limit
# is unknown, and Spotify Connect and AirPlay show the same name.
MAX_NAME_LENGTH = 63

# The preset buttons on a klang speaker: slots 1 to 5. The MR3 also keeps a
# record with id 0 in its store, which no button plays; it is left out.
PRESET_SLOTS = range(1, 6)


def rename_command(name: str) -> str:
    """Build a rename document (query 23): the name AirPlay, Spotify Connect
    and UPnP show. The speaker acknowledges it without checking the result."""
    name = name.strip()
    if not name or len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"a speaker name needs 1 to {MAX_NAME_LENGTH} characters")
    body = f"<application>{_field('name', name)}{_field('sessionid', 0)}</application>"
    return query_command(QUERY_CHANGE_NAME, body)


def preset_play_command(position: int) -> str:
    """Build a play-preset document.

    ``position`` is the 0-based position among the button presets in store
    order (query 60), not the preset's slot id. The speaker does not validate
    it.
    """
    if position < 0:
        raise ValueError("preset position cannot be negative")
    # The index goes inside <presetindexplay> (see docs/PLAYFI_QUERIES.md).
    # Sent bare, the speaker acknowledges it but plays the first preset.
    body = f"<presetindexplay>{_field('presetindex', int(position))}</presetindexplay>"
    return query_command(QUERY_PRESET_PLAY, body)


def transport_command(code: int) -> str:
    """Build a transport-control document (one of the ``TRANSPORT_*`` codes)."""
    return f"<api>{_field('query', QUERY_TRANSPORT)}{_field('transport', code)}</api>"


def volume_command(device_id: str, volume: int, internal: int) -> str:
    """Build a remote-volumes document.

    ``volume`` is the target level (or ``VOLUME_MUTE`` to mute); ``internal`` is
    the speaker's current internal volume, echoed back as the app does.
    """
    body = (
        f"<deviceids>{escape(device_id)}:</deviceids>"
        f"<volumes>{int(volume)}:</volumes>"
        f"<internalvolumes>{int(internal)}:</internalvolumes>"
    )
    return (
        f"<api>{_field('query', QUERY_REMOTE_VOLUMES)}"
        f"<remotevolumes>{body}</remotevolumes></api>"
    )


def own_volume_command(volume: int) -> str:
    """Set the volume (0 to 100) of the one speaker this is sent to (query 17)."""
    if not 0 <= volume <= 100:
        raise ValueError("a volume is 0 to 100")
    body = _field("volume", volume) + _field("volumeinternal", volume)
    return query_command(QUERY_VOLUME, f"<remotevolume>{body}</remotevolume>")


# The range of the Play-Fi app's Sync Helper, in milliseconds.
MAX_SYNC_DELAY = 1000


def sync_delay_command(delay_ms: int) -> str:
    """Set the extra audio delay of the speaker this is sent to (query 36)."""
    if not 0 <= delay_ms <= MAX_SYNC_DELAY:
        raise ValueError(f"a sync delay is 0 to {MAX_SYNC_DELAY} ms")
    return query_command(
        QUERY_SYNC_DELAY, f"<dspdelay>{_field('delayms', delay_ms)}</dspdelay>"
    )


def decode_frames(raw: bytes, key: bytes) -> list[str]:
    """Decrypt every ``<api>`` document in a reply that may hold several frames.

    Each frame is a ciphertext of whole Blowfish blocks followed by an optional
    ``\\n`` delimiter. The ciphertext can itself contain that byte, so frames
    are found by decrypting block by block (ECB has no chaining) until a
    document ends, and the next frame is taken to start where a block decrypts
    to ``<api>``.
    """
    cipher = _cipher(key)
    docs: list[str] = []
    pos = 0
    while len(raw) - pos >= 8:
        plain = bytearray()
        end = -1
        i = pos
        while i + 8 <= len(raw):
            plain += cipher.decrypt(raw[i:i + 8])
            i += 8
            # "</api>" can straddle a block boundary, so search the tail.
            end = plain.find(b"</api>", max(0, len(plain) - 14))
            if end != -1:
                break
        if end == -1:
            break
        start = plain.find(b"<api>")
        if start != -1:
            docs.append(plain[start:end + 6].decode("utf-8", "replace"))
        # The frame is the document plus newline, padded to the block size;
        # tolerate a sender that leaves the newline or the delimiter out.
        frame_end = pos + len(plain)
        candidates = (frame_end, frame_end + 1, frame_end + 8, frame_end + 9)
        for nxt in candidates:
            if nxt + 8 <= len(raw) and cipher.decrypt(raw[nxt:nxt + 8]).startswith(
                b"<api>"
            ):
                pos = nxt
                break
        else:
            break
    return docs


def _parse(doc: str) -> ET.Element | None:
    try:
        return ET.fromstring(doc)
    except ET.ParseError:
        return None


def _fully_unescaped(value: str) -> str:
    """Undo however many levels of escaping the speaker added.

    Titles arrive escaped up to three times (``I&amp;amp;apos;m`` on the
    wire); unescape until nothing changes.
    """
    for _ in range(4):
        unescaped = html.unescape(value)
        if unescaped == value:
            break
        value = unescaped
    return value


def _unescape(value: str | None) -> str | None:
    """Undo the extra levels of escaping the speaker uses in places."""
    if value is None:
        return None
    value = _fully_unescaped(value).strip()
    return value or None


def reply_result(docs: list[str], element: str) -> str | None:
    """The result value (``granted``, ``denied``, ...) of a command's reply.

    Replies are named after the command; the result is either the element's
    text or a ``<response>``/``<result>`` child.
    """
    for doc in docs:
        root = _parse(doc)
        node = root.find(f".//{element}") if root is not None else None
        if node is None:
            continue
        for tag in ("response", "result"):
            if (value := _text(node, tag)) is not None:
                return value
        if node.text and node.text.strip():
            return node.text.strip()
    return None


def is_denied(result: str | None) -> bool:
    """Whether a reply result is ``denied`` or one of the ``denied-*`` reasons."""
    return result is not None and result.startswith("denied")


def _reply_node(docs: list[str], element: str) -> ET.Element | None:
    for doc in docs:
        root = _parse(doc)
        if root is not None and (node := root.find(f".//{element}")) is not None:
            return node
    return None


def _node_int(node: ET.Element | None, tag: str | None = None) -> int | None:
    if node is None:
        return None
    value = node.text if tag is None else node.findtext(tag)
    try:
        return int(value.strip()) if value else None
    except ValueError:
        return None


@dataclass
class PlayFiInfo:
    """Read-only settings polled from the control port."""

    # Query 1: available, updating, paired (holds a session) or linked
    # (member of a multiroom group).
    session_state: str | None = None
    # Query 37: the current headphone/line input, e.g. "AUX".
    headfi_input: str | None = None
    # Query 80.
    cast_enabled: bool | None = None
    cast_reporting_enabled: bool | None = None
    cast_version: int | None = None
    # Query 71.
    crossover: int | None = None


def _bool(value: int | None) -> bool | None:
    # The speaker reports -1 for a setting it does not have or has not set.
    return None if value is None or value < 0 else value != 0


def parse_status(docs: list[str]) -> str | None:
    """Session state from a query-1 reply."""
    node = _reply_node(docs, "status")
    if node is None or not node.text or not node.text.strip():
        return None
    return node.text.strip().lower()


def parse_headfi(docs: list[str]) -> str | None:
    """Headphone/line input from a query-37 reply."""
    node = _reply_node(docs, "headfi")
    if node is None or not node.text or not node.text.strip():
        return None
    value = node.text.strip()
    return None if is_denied(value) else value


def parse_crossover(docs: list[str]) -> int | None:
    """Crossover from a query-71 reply."""
    return _node_int(_reply_node(docs, "get_crossover"))


def parse_cast_info(docs: list[str]) -> tuple[bool | None, bool | None, int | None]:
    """(Cast enabled, Cast device reporting enabled, Cast version) from query 80."""
    node = _reply_node(docs, "cast")
    if node is None or is_denied(_text(node, "response")):
        return None, None, None
    return (
        _bool(_node_int(node, "castenable")),
        _bool(_node_int(node, "castdevicereportingenable")),
        _node_int(node, "castversion"),
    )


@dataclass(frozen=True)
class Preset:
    """One stored preset, from a query-60 reply."""

    # The preset's slot (the physical button number), not its position.
    slot: int
    # 1-based position in the store order: what query 66 expects.
    position: int
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    # The name of what the preset plays: the playlist, album, show or track.
    station: str | None = None
    service: str | None = None
    playlist_token: str | None = None
    primary_volume: int | None = None
    shuffle: bool | None = None
    repeat: bool | None = None
    linked_device_ids: tuple[str, ...] = ()
    device_volumes: tuple[int, ...] = ()
    # The stored record as (tag, text) pairs, in the speaker's order: what a
    # query-61 write sends back, with only the changed fields replaced.
    fields: tuple[tuple[str, str], ...] = ()

    @property
    def name(self) -> str | None:
        """What the preset plays, e.g. the playlist name.

        ``trackname`` is only the track that was playing when the preset was
        saved, so a playlist preset would otherwise show its first song.
        """
        return self.station or self.title or self.album or self.artist

    @property
    def label(self) -> str:
        """A display name: what the preset plays, or the slot number."""
        return f"Preset {self.slot}: {self.name}" if self.name else f"Preset {self.slot}"


def _split_list(value: str | None) -> list[str]:
    return [part for part in (value or "").split(":") if part]


def parse_presets(docs: list[str]) -> list[Preset] | None:
    """Presets from a query-60 reply, in store order.

    Only the button slots (``PRESET_SLOTS``) are returned, and ``position``
    is the 0-based place among those, which is what query 66 takes: the MR3's
    extra record with id 0 is not counted. Returns an empty
    list when the speaker has none (it replies with a bare
    ``presetmanagement`` result), and None if the reply holds no
    ``presetmanagement`` element at all.
    """
    records: list[tuple[int, int, ET.Element]] = []
    denied = False
    expected = 0
    for doc in docs:
        root = _parse(doc)
        if root is None:
            continue
        for seq, node in enumerate(root.iter("presetmanagement")):
            preset = next(
                (child for child in node if child.tag.startswith("preset-")), None
            )
            if preset is None:
                # An empty store answers with a bare result (resultcode 1,
                # denied) in one of several shapes; any preset-less
                # presetmanagement reply means there is nothing stored.
                denied = True
                continue
            index = _node_int(node, "index")
            expected = max(expected, _node_int(node, "count") or 0)
            records.append((index if index is not None else 10_000 + seq, seq, preset))
    if not records:
        return [] if denied else None
    if len(records) < expected:
        # A frame went missing. Positions (what query 66 takes) would shift.
        return None
    records.sort(key=lambda r: (r[0], r[1]))
    presets: list[Preset] = []
    for position, (_index, _seq, rec) in enumerate(records):
        slot = _node_int(rec, "id")
        if slot is None:
            slot = position + 1
        if slot not in PRESET_SLOTS:
            # Not a button, and query 66 does not count it.
            continue
        volumes: list[int] = []
        for part in _split_list(rec.findtext("devicevolumes")):
            with contextlib.suppress(ValueError):
                volumes.append(int(part))
        presets.append(
            Preset(
                slot=slot,
                position=len(presets),
                title=_unescape(rec.findtext("trackname")),
                artist=_unescape(rec.findtext("artist")),
                album=_unescape(rec.findtext("album")),
                station=_unescape(rec.findtext("stationid")),
                service=_unescape(rec.findtext("service")),
                playlist_token=_unescape(rec.findtext("playlisttoken")),
                primary_volume=_node_int(rec, "primaryvolume"),
                shuffle=_bool(_node_int(rec, "shufflemode")),
                repeat=_bool(_node_int(rec, "repeatmode")),
                linked_device_ids=tuple(
                    p.lower() for p in _split_list(rec.findtext("linkeddeviceids"))
                ),
                device_volumes=tuple(volumes),
                fields=tuple(
                    (child.tag, (child.text or "").strip()) for child in rec
                ),
            )
        )
    return presets


def preset_fields(preset: Preset, **changes: str | int) -> list[tuple[str, str]]:
    """The preset's stored record with some fields replaced (or added).

    Writing the record exactly as query 60 returned it is what the speaker
    accepts; only fields named in ``changes`` differ.
    """
    record = [(tag, value) for tag, value in preset.fields]
    if not any(tag == "id" for tag, _ in record):
        record.insert(0, ("id", str(preset.slot)))
    for tag, value in changes.items():
        text = str(value)
        for i, (existing, _) in enumerate(record):
            if existing == tag:
                record[i] = (tag, text)
                break
        else:
            record.append((tag, text))
    return record


def preset_save_command(fields: list[tuple[str, str]]) -> str:
    """Build a query-61 save document from a preset record.

    The record goes flat inside ``<presetmanagement>``. It updates the slot in
    its ``id``, or creates it; the speaker only accepts this once its store
    holds at least one preset saved from a button, and only for
    ``spotify_media``.
    """
    if not any(tag == "id" for tag, _ in fields):
        raise ValueError("a preset record needs an id")
    body = "".join(_field(tag, value) for tag, value in fields)
    return query_command(QUERY_PRESETS_SAVE, f"<presetmanagement>{body}</presetmanagement>")


def join_list(values: list[str] | tuple[str, ...]) -> str:
    """A colon-separated list as the preset store keeps it."""
    return ":".join(str(v) for v in values)


@dataclass(frozen=True)
class PlayFiGroup:
    """A saved speaker or Spotify group, as a speaker announces it."""

    name: str
    # The leader's Play-Fi id; None (or "0") on members that are not told.
    leader: str | None = None
    # Spotify groups list every member's Play-Fi id.
    members: tuple[str, ...] = ()


_PLAYFI_ID = re.compile(r"[0-9a-f]{12}")


def playfi_id(udn: str | None) -> str | None:
    """A speaker's 12-character Play-Fi id: the tail of its UPnP UDN."""
    tail = (udn or "").lower().removeprefix("uuid:").rsplit("-", 1)[-1]
    return tail if _PLAYFI_ID.fullmatch(tail) else None


def group_command(
    query: int,
    device_id: str,
    name: str,
    *,
    leader: str = "",
    old_name: str | None = None,
) -> str:
    """A saved speaker group document (8 add, 11 rename, 12 delete) for one member.

    It goes to each member with that member's own Play-Fi id. Only a rename
    passes ``old_name``; the other queries repeat the name.
    """
    body = (
        _field("name", name)
        + _field("oldname", name if old_name is None else old_name)
        + _field("channel", "")
        + _field("leader", leader)
    )
    return query_command(query, f"{_field('deviceid', device_id)}<group>{body}</group>")


def service_group_command(
    query: int,
    device_id: str,
    name: str,
    leader: str,
    members: list[str],
    *,
    old_name: str = "",
) -> str:
    """A Spotify group document (18 add, 19 remove, 21 rename) for one member.

    Like :func:`group_command` it goes to each member, and lists all of them.
    """
    body = (
        _field("name", name)
        + _field("oldname", old_name)
        + _field("servicetype", SERVICE_TYPE_SPOTIFY)
        + _field("leaderid", leader)
        + "".join(_field(f"deviceid-{i:03d}", m) for i, m in enumerate(members))
    )
    return query_command(
        query, f"{_field('deviceid', device_id)}<servicegroup>{body}</servicegroup>"
    )


# <paired> values of sessions whose audio a linked member does not play: the
# leader grants the link, but members never start (verified on hardware).
UNGROUPABLE_SESSIONS = {
    "11.22.33.44": "Chromecast",
    "0.0.0.0": "AirPlay",
}
# <paired> of an AirPlay session, and also of a line-in share.
PAIRED_AIRPLAY_OR_LINE_IN = "0.0.0.0"
# <paired> of a line-in share started with queries 39 and 34.
PAIRED_LINE_IN = "888.888.888.888"


def is_line_in_share(state: PlayFiState, *, airplay_active: bool = False) -> bool:
    """Whether the speaker shares its line-in, started from the Play-Fi app.

    Seen on hardware (a Loewe mr3 sharing its AUX input to a Philips TAW6505,
    which played along): the leader announces ``<paired>`` 0.0.0.0 like an
    AirPlay session, but sends only status frames, with no ``<metadata>``,
    while it plays. An AirPlay session announces ``airplay_media`` with its
    track, and the speaker reports it on its AirPlay endpoint
    (``airplay_active``), which rules out the occasional status frame that an
    AirPlay session sends without its metadata too.

    Pass the state the coordinator keeps, not every frame: it holds on to the
    last full AirPlay announce through such a frame.
    """
    if state.paired == PAIRED_LINE_IN:
        return state.pstate in (PSTATE_PLAYING, PSTATE_PAUSED)
    return (
        state.paired == PAIRED_AIRPLAY_OR_LINE_IN
        and state.pstate in (PSTATE_PLAYING, PSTATE_PAUSED)
        and state.source != PLAYFI_AIRPLAY
        and not state.has_metadata
        and not airplay_active
    )


def ungroupable_source(
    state: PlayFiState | None, *, airplay_active: bool = False
) -> str | None:
    """What a leader plays that linked members cannot follow, or None.

    A line-in share is followed (verified on hardware), although its
    ``<paired>`` reads like AirPlay.
    """
    if state is None or is_line_in_share(state, airplay_active=airplay_active):
        return None
    return UNGROUPABLE_SESSIONS.get(state.paired or "")


def remote_link_command(device_id: str) -> str:
    """Link a member to the speaker this goes to, which must be playing.

    The member's id has to sit inside ``<remotelink>``: a bare ``<deviceid>``
    is also answered ``granted`` but links nothing. The member joins within
    about 10 to 40 seconds.
    """
    return query_command(
        QUERY_REMOTE_LINK, f"<remotelink>{_field('deviceid', device_id)}</remotelink>"
    )


# Stereo pair channels: the left and the right speaker.
STEREO_CHANNELS = ("l", "r")
# Separates the room name from the two Play-Fi ids in a stereo pair's name.
_STEREO_SEPARATOR = "$"


def multichannel_command(
    query: int, name: str, left_id: str, right_id: str, channel: str
) -> str:
    """A stereo pair document (13 add, 14 remove) for one of its two speakers.

    Both speakers get the same document except ``channel``: ``l`` for the left
    speaker, ``r`` for the right. ``<deviceid>`` stays empty, and the name
    carries both Play-Fi ids, left first: ``ROOM$LEFTID$RIGHTID``.
    """
    if query not in (QUERY_MULTICHANNEL_ADD, QUERY_MULTICHANNEL_REMOVE):
        raise ValueError(f"Play-Fi query {query} is not a stereo pair query")
    if channel not in STEREO_CHANNELS:
        raise ValueError(f"a stereo pair channel is l or r, not {channel!r}")
    name = name.strip()
    if not name or len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"a room name needs 1 to {MAX_NAME_LENGTH} characters")
    if _STEREO_SEPARATOR in name:
        raise ValueError(f"a room name cannot contain {_STEREO_SEPARATOR!r}")
    for device_id in (left_id, right_id):
        if not _PLAYFI_ID.fullmatch(device_id):
            raise ValueError(f"not a Play-Fi id: {device_id!r}")
    if left_id == right_id:
        raise ValueError("a stereo pair needs two different speakers")
    full_name = _STEREO_SEPARATOR.join((name, left_id, right_id))
    body = _field("name", full_name) + _field("oldname", "") + _field("channel", channel)
    return query_command(
        query, f"{_field('deviceid', '')}<multichannel>{body}</multichannel>"
    )


@dataclass(frozen=True)
class PlayFiStereoPair:
    """The stereo pair a speaker announces to be in."""

    name: str
    left: str
    right: str
    # This speaker's own channel, "l" or "r".
    channel: str

    @property
    def key(self) -> str:
        """Stays the same when the channels are swapped or the pair is renamed."""
        return "_".join(sorted((self.left, self.right)))

    @property
    def full_name(self) -> str:
        return _STEREO_SEPARATOR.join((self.name, self.left, self.right))


def _stereo_pair(node: ET.Element | None) -> PlayFiStereoPair | None:
    """Read ``<multichannel>``; None for anything but a pair of two speakers."""
    name, *ids = (_text(node, "name") or "").split(_STEREO_SEPARATOR)
    ids = [i.strip().lower() for i in ids if i.strip()]
    channel = (_text(node, "channel") or "").lower()
    if (
        not name
        or channel not in STEREO_CHANNELS
        or len(set(ids)) != 2
        or len(ids) != 2
        or not all(_PLAYFI_ID.fullmatch(i) for i in ids)
    ):
        return None
    return PlayFiStereoPair(name, ids[0], ids[1], channel)


def rename_pair_command(pair: PlayFiStereoPair, name: str) -> str:
    """Rename a stereo pair (query 15); goes to the left speaker only."""
    name = name.strip()
    if not name or len(name) > MAX_NAME_LENGTH or _STEREO_SEPARATOR in name:
        raise ValueError(
            f"a room name needs 1 to {MAX_NAME_LENGTH} characters and no "
            f"{_STEREO_SEPARATOR!r}"
        )
    body = (
        _field("name", _STEREO_SEPARATOR.join((name, pair.left, pair.right)))
        + _field("oldname", pair.full_name)
        + _field("channel", STEREO_CHANNELS[0])
    )
    return query_command(
        QUERY_MULTICHANNEL_RENAME,
        f"{_field('deviceid', pair.left)}<multichannel>{body}</multichannel>",
    )


def swap_pair_command(device_id: str) -> str:
    """Swap the channels of a stereo pair (query 40); goes to both speakers."""
    body = _field("name", "") + _field("oldname", "") + _field("channel", "")
    return query_command(
        QUERY_MULTICHANNEL_SWAP,
        f"{_field('deviceid', device_id)}<multichannel>{body}</multichannel>",
    )


def headfi_command(query: int, device_id: str, source: str = "") -> str:
    """A line-in sharing document; all of them go to the source speaker.

    39 opens the input ``source``. 34 then adds one speaker, named by its id,
    and has to be sent for the source speaker itself too.
    """
    if query not in (QUERY_HEADFI_OPEN, QUERY_HEADFI_NEGOTIATE):
        raise ValueError(f"Play-Fi query {query} is not a sharing query")
    body = (
        _field("deviceid", device_id)
        + _field("input", source)
        + _field("headphoneonly", 0)
    )
    return query_command(query, f"<headfi>{body}</headfi>")


def stop_sharing_command() -> str:
    """End a line-in share (query 3); goes to the source speaker."""
    return query_command(
        QUERY_CANCEL,
        _field("source", "remoteclose")
        + _field("deviceid", "")
        + _field("devicemake", "homeassistant")
        + _field("devicemodel", "playfair")
        + _field("devicename", "")
        + _field("deviceappalias", ""),
    )


# What the replies to the saved-group queries are named.
_GROUP_REPLIES = {
    QUERY_GROUP_ADD: "group_add_device",
    QUERY_GROUP_DELETE: "group_delete",
    QUERY_SERVICE_GROUP_ADD: "service_group_add",
    QUERY_SERVICE_GROUP_REMOVE: "service_group_remove",
}


def group_reply_element(document: str) -> str:
    """The reply element of a saved-group document."""
    root = _parse(document)
    return _GROUP_REPLIES[_node_int(root, "query") or 0]


def close_zone_command() -> str:
    """The Play-Fi app's "Close zone" (query 22): a bare document.

    The speaker ends its session, its live group is dissolved and the
    speakers go idle. It replies ``<stop_redist>granted</stop_redist>``.
    """
    return query_command(QUERY_CLOSE_ZONE)


def remote_unlink_command(device_id: str) -> str:
    """Unlink a member from the speaker this goes to (its leader).

    As with linking, the id goes inside ``<remoteunlink>``: with a bare
    ``<deviceid>`` the leader ignores the id and drops its latest member.
    """
    return query_command(
        QUERY_REMOTE_UNLINK,
        f"<remoteunlink>{_field('deviceid', device_id)}</remoteunlink>",
    )


@dataclass
class PlayFiState:
    """Now-playing state decoded from a speaker's announce broadcast."""

    device_id: str | None = None
    name: str | None = None
    ip_address: str | None = None
    source: str | None = None
    pstate: int | None = None
    artist: str | None = None
    album: str | None = None
    track: str | None = None
    image_url: str | None = None
    station: str | None = None
    volume: int | None = None
    # <vi>: the level the speaker keeps while <volume> reads VOLUME_MUTE.
    volume_internal: int | None = None
    firmware: str | None = None
    # The speaker's auto power (standby) setting as announced, e.g. "on".
    autopower: str | None = None
    controls: dict[str, bool] = field(default_factory=dict)
    # The ``<selected>`` flag of each transport control (toggles such as
    # shuffle and repeat report their state here).
    selected: dict[str, bool] = field(default_factory=dict)
    # False for the occasional status frame that omits the <metadata> block.
    metadata_reported: bool = False
    # Multiroom: on a member, the leader's Play-Fi id (<linked>); on a leader,
    # who holds its session (<paired>, "666.666.666.666" when started from a
    # button). Both empty on a speaker that is on its own.
    linked: str | None = None
    paired: str | None = None
    # The capability mask (<redist>).
    capabilities: int | None = None
    # The extra audio delay in ms that the app's Sync Helper sets.
    sync_delay: int | None = None
    # Saved groups this speaker is in, each kind possibly several.
    groups: tuple[PlayFiGroup, ...] = ()
    spotify_groups: tuple[PlayFiGroup, ...] = ()
    stereo_pair: PlayFiStereoPair | None = None

    @property
    def playing(self) -> bool:
        return self.pstate == PSTATE_PLAYING

    @property
    def power_sleep_mode(self) -> bool | None:
        """The Power Sleep Timer setting; None if the speaker has no such timer."""
        caps = self.capabilities
        if caps is None or not caps >> CAPABILITY_SLEEP_MODE & 1:
            return None
        return bool(caps >> CAPABILITY_SLEEP_MODE_ON & 1)

    @property
    def has_metadata(self) -> bool:
        return bool(self.artist or self.track)


def _text(node: ET.Element | None, tag: str) -> str | None:
    if node is None:
        return None
    value = node.findtext(tag)
    value = value.strip() if value else ""
    return value or None


def _int(node: ET.Element | None, tag: str) -> int | None:
    value = _text(node, tag)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def resolve_image_url(url: str | None, host: str, port: int) -> str | None:
    """Turn an announce ``<imageurl>`` into an absolute URL.

    Absolute URLs are returned unchanged. A relative path (the speaker serves
    AirPlay artwork itself, e.g. ``/images/airplay_media/<hash>.jpg``) is
    resolved against the speaker's HTTP server.
    """
    if not url:
        return None
    if "://" in url:
        return url
    return f"http://{host}:{port}/{url.lstrip('/')}"


def airplay_image_url(state: PlayFiState, host: str, port: int) -> str | None:
    """URL of the AirPlay artwork, which the announce often leaves out.

    The speaker keeps one picture, the current one, and serves it under any
    file name. Naming it after the track gives each track its own URL, so Home
    Assistant fetches the picture again when the track changes.
    """
    if not state.has_metadata:
        return None
    track = "\0".join(v or "" for v in (state.artist, state.album, state.track))
    name = hashlib.sha256(track.encode()).hexdigest()[:32]
    return f"http://{host}:{port}/images/airplay_media/{name}.jpg"


def _group(node: ET.Element, leader_tag: str) -> PlayFiGroup | None:
    name = _text(node, "name")
    if not name:
        return None
    leader = (_text(node, leader_tag) or "").lower()
    members = tuple(
        value.lower()
        for child in node
        if child.tag.startswith("deviceid-")
        and _PLAYFI_ID.fullmatch(value := (child.text or "").strip().lower())
    )
    return PlayFiGroup(name, leader if _PLAYFI_ID.fullmatch(leader) else None, members)


def parse_announce(xml: str | bytes) -> PlayFiState | None:
    """Parse a speaker announce/status document into a :class:`PlayFiState`.

    Returns None for any document that is not an announce (e.g. a command ack).
    """
    text = xml.decode("utf-8", "replace") if isinstance(xml, bytes) else xml
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    payload = root.find(".//payload")
    if payload is None:
        return None
    meta = payload.find("metadata")
    controls: dict[str, bool] = {}
    selected: dict[str, bool] = {}
    tc = meta.find("transportcontrols") if meta is not None else None
    if tc is not None:
        # The controls are flat runs of type/name/enabled/selected siblings.
        name: str | None = None
        for child in tc:
            value = (child.text or "").strip()
            if child.tag == "name":
                name = value or None
            elif name and child.tag == "enabled":
                controls[name] = value == "1"
            elif name and child.tag == "selected":
                selected[name] = value == "1"
    state = PlayFiState(
        device_id=_text(payload, "deviceid"),
        name=_text(payload, "name"),
        ip_address=_text(payload, "ipaddress"),
        pstate=_int(payload, "pstate"),
        volume=_int(payload, "volume"),
        volume_internal=_int(payload, "vi"),
        firmware=_text(payload, "capricaversion"),
        autopower=_text(payload, "autopower"),
        linked=(_text(payload, "linked") or "").lower() or None,
        paired=_text(payload, "paired") or None,
        capabilities=_int(payload, "redist"),
        sync_delay=_int(payload, "additionaldspdelay"),
        groups=tuple(
            g for node in payload.findall("group") if (g := _group(node, "leader"))
        ),
        spotify_groups=tuple(
            g
            for node in payload.findall("servicegroup")
            if _text(node, "servicetype") == SERVICE_TYPE_SPOTIFY
            and (g := _group(node, "leaderid"))
        ),
        stereo_pair=_stereo_pair(payload.find("multichannel")),
        controls=controls,
        selected=selected,
    )
    # A line-in share repeats the metadata of whatever played before it.
    if meta is not None and state.paired != PAIRED_LINE_IN:
        state.metadata_reported = True
        state.source = _text(meta, "msource")
        state.artist = _text(meta, "artist")
        state.album = _text(meta, "album")
        state.track = _text(meta, "trackname")
        state.image_url = _text(meta, "imageurl")
        state.station = _text(meta, "station")
    # A document with neither a recognised type nor any payload identity is junk.
    if state.device_id is None and state.source is None:
        return None
    return state


# ---- session starts ----------------------------------------------------------

SESSION_PRESET = "preset"
SESSION_SPOTIFY = "spotify_connect"
SESSION_AIRPLAY = "airplay"
SESSION_OTHER = "other"
SESSION_RESUMED = "resumed"
SESSION_TYPES = (
    SESSION_PRESET,
    SESSION_SPOTIFY,
    SESSION_AIRPLAY,
    SESSION_OTHER,
    SESSION_RESUMED,
)


@dataclass(frozen=True)
class SessionSnapshot:
    """What a session-start check needs from one announce."""

    source: str | None
    playing: bool
    track: str | None
    artist: str | None
    station: str | None
    album: str | None = None

    @classmethod
    def of(cls, state: PlayFiState) -> SessionSnapshot:
        return cls(
            state.source,
            state.playing,
            state.track,
            state.artist,
            state.station,
            state.album,
        )


def _norm(value: str | None) -> str:
    return _fully_unescaped(value or "").strip().casefold()


# The announce cuts long titles off (seen on hardware at 63 characters).
ANNOUNCED_TITLE_LIMIT = 63


def _same_title(stored: str | None, announced: str | None) -> bool:
    stored, announced = _norm(stored), _norm(announced)
    return stored == announced or (
        len(announced) >= ANNOUNCED_TITLE_LIMIT - 1 and stored.startswith(announced)
    )


def match_preset(
    snap: SessionSnapshot, presets: list[Preset], *, fresh: bool = True
) -> Preset | None:
    """The stored preset that is what just started, if any.

    A favourite saved from the button starts with the track it was saved on,
    so the track must match, and the artist or the playlist/album name too,
    so that the same song title by someone else does not count.

    One saved from a link holds no artist, and an album or playlist starts
    with whatever its first track is. Those are matched more loosely (by
    title alone, or by the album or playlist name), which only counts for a
    ``fresh`` start: within a running session the next track of some other
    playlist could match by accident.
    """
    if snap.source != PLAYFI_SPOTIFY or not snap.track:
        return None
    spotify = [p for p in presets if p.service == PLAYFI_SPOTIFY]
    for preset in spotify:
        if not _same_title(preset.title, snap.track):
            continue
        if _norm(preset.artist) == _norm(snap.artist) or (
            snap.station and _norm(preset.station) == _norm(snap.station)
        ):
            return preset
    if not fresh:
        return None
    for preset in spotify:
        kind = (preset.playlist_token or "").split(":")
        if "track" in kind:
            if not preset.artist and _same_title(preset.title, snap.track):
                return preset
            continue
        if "album" in kind:
            names = {_norm(snap.album), _norm(snap.station)}
            # A same-named album by someone else does not count.
            if preset.artist and _norm(preset.artist) != _norm(snap.artist):
                continue
        elif "playlist" in kind:
            names = {_norm(snap.station)}
        else:
            continue
        if _norm(preset.name) and _norm(preset.name) in names:
            return preset
    return None


def session_start(
    prev: SessionSnapshot | None,
    new: SessionSnapshot,
    presets: list[Preset],
    requested: Preset | None = None,
) -> tuple[str, Preset | None] | None:
    """Whether ``new`` starts a session on the speaker, and of what kind.

    * ``requested``, the preset Home Assistant just asked the speaker to
      play, once anything of its service starts: no need to recognise it;
    * a new source that is playing (``spotify_connect``, ``airplay`` or
      ``other``), or ``preset`` when it matches a stored preset;
    * within a Spotify Connect session, a jump to a different track that
      matches a stored preset (a preset button pressed while Spotify plays);
    * ``resumed``: the same source and track playing again after a pause,
      e.g. play pressed in the Spotify app. It is not a new session, but
      whoever moves sessions to a group needs to know where it went.

    The next track of the same session is not a start. With no earlier
    announce (just started) only a requested preset is reported, so a
    restart does not fire for music that was already playing.
    """
    if not new.playing or not source_name(new.source):
        return None
    if requested is not None and requested.service == new.source:
        started = prev is None or not prev.playing
        if started or (prev.source, prev.track) != (new.source, new.track):
            return SESSION_PRESET, requested
    if prev is None:
        return None
    new_source = prev.source != new.source
    track_jump = not new_source and _norm(prev.track) != _norm(new.track)
    if not (new_source or track_jump):
        return None if prev.playing else (SESSION_RESUMED, None)
    # Starting from silence on another album is as fresh as a new source.
    fresh = new_source or (
        not prev.playing and _norm(prev.album) != _norm(new.album)
    )
    if (preset := match_preset(new, presets, fresh=fresh)) is not None:
        return SESSION_PRESET, preset
    if not new_source:
        return None
    if new.source == PLAYFI_SPOTIFY:
        return SESSION_SPOTIFY, None
    if new.source == PLAYFI_AIRPLAY:
        return SESSION_AIRPLAY, None
    return SESSION_OTHER, None


def debug_document_ok(document: str) -> bool:
    """Whether the debug action may send ``document``: one allowed query."""
    return debug_query_id(document) is not None


def _plain_xml(document: str) -> bool:
    """No comments, CDATA, DTDs, entities, namespaces or extra instructions.

    The document is sent as written, and the speaker's parser may not read
    these the way this check does.
    """
    body = _strip_declaration(document)
    return not any(mark in body for mark in ("<!", "<?", "&", "xmlns"))


def _strip_declaration(document: str) -> str:
    text = document.strip()
    if text.startswith("<?xml"):
        end = text.find("?>")
        text = text[end + 2:] if end != -1 else text
    return text


def debug_query_id(document: str) -> int | None:
    """The query a debug document sends, if it is a single allowed one.

    The document must be one ``<api>`` element with exactly one ``<query>``,
    a direct child; none may be nested anywhere else.
    """
    if not _plain_xml(document):
        return None
    try:
        root = ET.fromstring(document)
    except ET.ParseError:
        return None
    queries = root.findall("query") if root.tag == "api" else []
    if len(queries) != 1 or len(list(root.iter("query"))) != 1:
        return None
    try:
        query = int((queries[0].text or "").strip())
    except ValueError:
        return None
    if query == QUERY_SLING_PLAYBACK:
        primary = root.findtext("slingplayback/primarydeviceid") or ""
        if not re.fullmatch(r"[0-9a-f]{12}", primary):
            return None
    return query if query in DEBUG_QUERIES else None


def announced_volume(state: PlayFiState) -> tuple[int | None, bool | None]:
    """The (level 0-100, muted) a speaker announces, or None where unknown."""
    if state.volume is None:
        return None, None
    if state.volume == VOLUME_MUTE:
        return state.volume_internal, True
    return state.volume, False
