"""The protocol probe script: nothing is sent unless asked, and a share ends."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from .conftest import HOST

SCRIPT = Path(__file__).parent.parent / "scripts" / "probe_playfi.py"
SOURCE = "0a1b2c3d4e5f"
MEMBER = "62b600000012"


@pytest.fixture
def probe():
    spec = importlib.util.spec_from_file_location("probe_playfi", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with patch.object(module.time, "sleep"):
        yield module


@pytest.fixture
def wire(probe):
    """Record what is sent; ``deny`` holds a query number to refuse."""
    log = SimpleNamespace(sent=[], deny=None, state="available")

    def exchange(host, document):
        log.sent.append(document)
        if "<query>1</query>" in document:
            return [f"<api><status>{log.state}</status></api>"]
        denied = log.deny and f"<query>{log.deny}</query>" in document
        return [f"<api><headfi>{'denied' if denied else 'granted'}</headfi></api>"]

    with (
        patch.object(probe, "exchange", exchange),
        patch.object(
            probe, "announce", lambda host: probe.playfi.PlayFiState(device_id=SOURCE)
        ),
    ):
        yield log


def _share_args(probe, *extra):
    return probe.parse_args(["share", HOST, "--member", MEMBER, *extra])


@pytest.mark.parametrize(
    "argv",
    [
        ["status", HOST],
        ["volume", HOST, "10"],
        ["delay", HOST, "100"],
        ["share", HOST, "--member", MEMBER],
        ["stop", HOST],
    ],
)
def test_dry_run_sends_nothing(probe, argv, capsys) -> None:
    with patch.object(probe, "socket") as sock:
        probe.run(probe.parse_args(argv))
    assert sock.mock_calls == []
    assert "Dry run" in capsys.readouterr().out


def test_share_opens_and_stops(probe, wire) -> None:
    probe.run(_share_args(probe, "--send"))
    writes = [d for d in wire.sent if "<query>1</query>" not in d]
    assert writes == [
        probe.headfi(39, SOURCE, "AUX"),
        probe.headfi(34, MEMBER),
        probe.headfi(34, SOURCE),
        probe.STOP,
    ]


def test_share_stops_when_a_step_is_refused(probe, wire) -> None:
    wire.deny = 34
    with pytest.raises(probe.ProbeError):
        probe.run(_share_args(probe, "--send"))
    assert wire.sent[-1] == probe.STOP


def test_share_refuses_a_speaker_in_use(probe, wire) -> None:
    wire.state = "paired"
    with pytest.raises(probe.ProbeError, match="in use"):
        probe.run(_share_args(probe, "--send"))
    assert wire.sent == ["<api><query>1</query></api>"]


def test_loud_volume_needs_a_flag(probe) -> None:
    with pytest.raises(SystemExit):
        probe.parse_args(["volume", HOST, "60"])
    assert probe.parse_args(["volume", HOST, "60", "--loud"]).level == 60
