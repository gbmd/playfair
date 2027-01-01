#!/usr/bin/env python3
"""Try Play-Fi queries that are not verified on Loewe speakers yet.

Needs only Python 3.12 or newer, on a computer in the speakers' network.
Without --send nothing touches the network: the documents are only printed.

    probe_playfi.py status HOST --send
    probe_playfi.py volume HOST 10 --send
    probe_playfi.py delay HOST 100 --send
    probe_playfi.py share HOST --member ID --input AUX --seconds 30 --send
    probe_playfi.py stop HOST --send

"status" prints the speaker's Play-Fi id, which --member takes. "share" plays
the speaker's line-in on the members, and always sends the stop at the end.
See docs/PLAYFI_QUERIES.md.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import socket
import sys
import time
from pathlib import Path
from types import ModuleType
from xml.sax.saxutils import escape

PACKAGE = Path(__file__).resolve().parent.parent / "custom_components" / "playfair"
TIMEOUT = 5.0
# A speaker broadcasts every few seconds.
ANNOUNCE_TIMEOUT = 10.0
# Volumes above this need --loud.
SAFE_VOLUME = 25


def _load(name: str) -> ModuleType:
    """Load one module of the integration without importing Home Assistant."""
    spec = importlib.util.spec_from_file_location(f"probe_{name}", PACKAGE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


playfi = _load("playfi")
const = _load("const")

STOP = (
    "<api><query>3</query><source>remoteclose</source><deviceid></deviceid>"
    "<devicemake>homeassistant</devicemake><devicemodel>playfair</devicemodel>"
    "<devicename></devicename><deviceappalias></deviceappalias></api>"
)


class ProbeError(Exception):
    """A step failed, or the speaker refused it."""


def headfi(query: int, device_id: str, source: str = "") -> str:
    """A line-in sharing document: 39 opens the input, 34 adds a speaker."""
    return (
        f"<api><query>{query}</query><headfi><deviceid>{escape(device_id)}</deviceid>"
        f"<input>{escape(source)}</input><headphoneonly>0</headphoneonly></headfi></api>"
    )


def share_documents(source_id: str, members: list[str], source: str) -> list[str]:
    """The documents that start a share; all of them go to the source speaker."""
    ids = dict.fromkeys([*members, source_id])
    return [headfi(39, source_id, source), *(headfi(34, i) for i in ids)]


def exchange(host: str, document: str) -> list[str]:
    """Send one document and return the reply documents."""
    print(f"  > {document}")
    reply = b""
    docs: list[str] = []
    try:
        with socket.create_connection((host, const.PLAYFI_CONTROL_PORT), TIMEOUT) as sock:
            sock.sendall(playfi.encode(document, const.PLAYFI_BLOWFISH_KEY))
            while not docs and (chunk := sock.recv(4096)):
                reply += chunk
                docs = playfi.decode_frames(reply, const.PLAYFI_BLOWFISH_KEY)
    except TimeoutError:
        pass
    except OSError as err:
        raise ProbeError(f"{host}: {err}") from err
    print(f"  < {' '.join(docs) or 'no reply'}")
    return docs


def command(host: str, document: str) -> None:
    """Send a document that has to be granted."""
    docs = exchange(host, document)
    if not docs or ">granted<" not in docs[0]:
        raise ProbeError("the speaker did not grant this")


def session_state(host: str) -> str | None:
    return playfi.parse_status(exchange(host, playfi.query_command(playfi.QUERY_STATUS)))


def announce(host: str):
    """Wait for the speaker's next broadcast; None if none arrives."""
    address = socket.gethostbyname(host)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", const.PLAYFI_BROADCAST_PORT))
        deadline = time.monotonic() + ANNOUNCE_TIMEOUT
        while (left := deadline - time.monotonic()) > 0:
            sock.settimeout(left)
            try:
                data, sender = sock.recvfrom(4096)
            except TimeoutError:
                break
            if sender[0] != address:
                continue
            xml = playfi.decode(data, const.PLAYFI_BLOWFISH_KEY)
            if xml and (state := playfi.parse_announce(xml)):
                return state
    return None


def show(host: str):
    """Print what the speaker broadcasts."""
    state = announce(host)
    if state is None:
        print("  no broadcast received (UDP 10102)")
    else:
        print(
            f"  {state.name}: id={state.device_id} pstate={state.pstate} "
            f"source={state.source} volume={state.volume} internal={state.volume_internal} "
            f"delay={state.sync_delay} linked={state.linked} paired={state.paired}"
        )
    return state


def share(args: argparse.Namespace) -> None:
    """Share the line-in for a while, then stop."""
    if (state := session_state(args.host)) != "available":
        raise ProbeError(f"the speaker is in use ({state}); stop playback first")
    source_id = args.id or getattr(show(args.host), "device_id", None)
    if not source_id:
        raise ProbeError("the speaker's id is unknown; pass it with --id")
    try:
        for document in share_documents(source_id.lower(), args.member, args.input):
            command(args.host, document)
        print(f"Sharing for {args.seconds} s. Do the members play the line-in?")
        time.sleep(args.seconds)
        session_state(args.host)
        show(args.host)
    finally:
        print("Stopping the share")
        command(args.host, STOP)
    time.sleep(3)
    session_state(args.host)
    show(args.host)


def planned(args: argparse.Namespace) -> list[str]:
    """The documents a run sends, apart from status reads around them."""
    if args.action == "status":
        return [
            playfi.query_command(playfi.QUERY_STATUS),
            playfi.query_command(playfi.QUERY_HEADFI_INPUT),
        ]
    if args.action == "volume":
        return [playfi.own_volume_command(args.level)]
    if args.action == "delay":
        return [playfi.sync_delay_command(args.ms)]
    if args.action == "share":
        source_id = args.id or "SOURCE_ID"
        return [*share_documents(source_id, args.member, args.input), STOP]
    return [STOP]


def run(args: argparse.Namespace) -> None:
    documents = planned(args)
    if not args.send:
        print("Dry run, nothing is sent. With --send this goes to", args.host)
        for document in documents:
            print(f"  {document}")
    elif args.action == "share":
        share(args)
    elif args.action == "status":
        for document in documents:
            exchange(args.host, document)
        show(args.host)
    else:
        show(args.host)
        command(args.host, documents[0])
        time.sleep(4)
        show(args.host)


def play_fi_id(value: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{12}", value):
        raise argparse.ArgumentTypeError("a Play-Fi id has 12 hexadecimal digits")
    return value.lower()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    actions = parser.add_subparsers(dest="action", required=True)
    subs = {}
    for name in ("status", "volume", "delay", "share", "stop"):
        subs[name] = sub = actions.add_parser(name)
        sub.add_argument("host")
        sub.add_argument("--send", action="store_true", help="really send it")
    subs["volume"].add_argument("level", type=int)
    subs["volume"].add_argument("--loud", action="store_true")
    subs["delay"].add_argument("ms", type=int)
    subs["share"].add_argument("--member", type=play_fi_id, action="append", required=True)
    subs["share"].add_argument("--input", default="AUX")
    subs["share"].add_argument("--id", type=play_fi_id, help="the source speaker's id")
    subs["share"].add_argument("--seconds", type=int, default=30)
    args = parser.parse_args(argv)
    if args.action == "volume" and args.level > SAFE_VOLUME and not args.loud:
        parser.error(f"volumes above {SAFE_VOLUME} need --loud")
    return args


def main() -> int:
    try:
        run(parse_args())
    except (ProbeError, ValueError, OSError) as err:
        print(f"Stopped: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
