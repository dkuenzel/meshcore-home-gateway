"""The `findings` document the service publishes (ADR 0040)."""

from __future__ import annotations

import asyncio
import dataclasses
import errno
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from meshcore_home_gateway import findings_board
from meshcore_home_gateway.config import parse_config
from meshcore_home_gateway.findings import Finding
from meshcore_home_gateway.findings_board import MAX_BYTES, MAX_FINDINGS, FindingsBoard
from meshcore_home_gateway.ports import RadioReplugged
from meshcore_home_gateway.texts import Text
from meshcore_home_gateway.views import iso
from tests.bridge_harness import (
    Unreachable,
    fast_timers,  # noqa: F401 - autouse: reconnects at once
    make_config,
    running,
    scenario,
)
from tests.radio_emulator import EmulatedRadio

PLAIN = parse_config(  # a USB radio, a local broker with a login: nothing to find
    '[radio]\ntransport = "serial"\ndevice = "/dev/ttyUSB0"\n'
    '[mqtt]\nhost = "127.0.0.1"\nnode_id = "radio1"\nusername = "gw"\npassword = "pw"\n'
)
ANONYMOUS = parse_config(
    '[radio]\ntransport = "serial"\ndevice = "/dev/ttyUSB0"\n'
    '[mqtt]\nhost = "broker.example.org"\nnode_id = "radio1"\n'
)


class Clock:
    def __init__(self) -> None:
        self.now = 1_764_000_000.0

    def __call__(self) -> float:
        return self.now


def board(config: Any = PLAIN, **options: Any) -> tuple[FindingsBoard, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []
    return FindingsBoard(config, sent.append, state_dir=None, **options), sent


def test_the_configuration_is_found_at_the_start_and_shows_with_the_first_state() -> None:
    clock = Clock()
    findings, sent = board(ANONYMOUS, wall_clock=clock)
    findings.radio({"radio": "connected"}, None)
    (document,) = sent
    assert [(f["code"], f["where"], f["level"]) for f in document["findings"]] == [
        ("mqtt_without_user", "gateway", "warning"),
        ("mqtt_without_tls", "gateway", "warning"),
    ]
    assert (document["total"], document["truncated"]) == (2, False)
    assert document["findings"][0]["since"] == document["checked_at"]


def test_a_finding_keeps_since_when_it_was_first_found() -> None:
    clock = Clock()
    findings, sent = board(wall_clock=clock)
    findings.radio({"radio_clock_offset_s": 120.0}, None)
    first = sent[-1]["findings"][0]["since"]
    clock.now += 600
    findings.radio({"radio_clock_offset_s": 121.0}, None)
    assert sent[-1]["findings"][0]["since"] == first  # the same finding, 121 s now
    findings.radio({"radio_clock_offset_s": 0.0}, None)
    assert sent[-1]["findings"] == []
    clock.now += 600
    findings.radio({"radio_clock_offset_s": 120.0}, None)
    assert sent[-1]["findings"][0]["since"] != first  # found again: since now


def test_problems_come_first() -> None:
    def host(_: Path) -> list[Finding]:
        return [
            Finding("reboot_required", Text("r")),
            Finding("disk_low", Text("d"), {"free_mb": 1}),
        ]

    findings, sent = board(ANONYMOUS, host=host)
    findings._state_dir = Path()

    async def once() -> None:
        task = asyncio.create_task(findings.run())
        await asyncio.sleep(0.05)
        task.cancel()

    asyncio.run(once())
    assert [f["code"] for f in sent[-1]["findings"]] == [
        "disk_low",
        "mqtt_without_user",
        "mqtt_without_tls",
        "reboot_required",
    ]


def test_the_document_is_bounded() -> None:
    findings, sent = board()
    many = [
        Finding("alias_pair", Text("a"), {"aliases": f"{n:03}-" + "x" * 400}) for n in range(40)
    ]
    findings._parts["configuration"] = many
    findings.publish()
    document = sent[-1]
    assert document["total"] == 40
    assert document["truncated"] is True
    assert len(document["findings"]) <= MAX_FINDINGS
    assert len(json.dumps(document).encode()) <= MAX_BYTES


def test_an_update_that_waits_for_the_restart_is_found() -> None:
    findings, sent = board()
    findings.restart_waiting(["python3"])
    assert [(f["code"], f["where"]) for f in sent[-1]["findings"]] == [
        ("update_waits_for_restart", "host")
    ]


def test_without_a_state_directory_the_host_is_not_checked() -> None:
    calls: list[Path] = []

    def host(path: Path) -> list[Finding]:
        calls.append(path)
        return []

    findings, _ = board(host=host)
    asyncio.run(findings.run())
    assert calls == []
    assert findings_board.HOST_INTERVAL_S == 3600.0


def test_an_update_check_without_success_is_found_each_hour_while_the_check_is_on(
    tmp_path: Path,
) -> None:
    """The service reads what the daily check wrote with the host's findings, and counts the
    72 h from its own start (ADR 0039, amended); with the check off it finds nothing of it."""
    clock = Clock()
    (tmp_path / "update").mkdir()
    checked = {"checked_at": iso(clock.now), "succeeded_at": None, "error": "http_403"}
    (tmp_path / "update" / "checked.json").write_text(json.dumps(checked), encoding="utf-8")
    off = dataclasses.replace(PLAIN, updates=dataclasses.replace(PLAIN.updates, check=False))

    def board(config: Any) -> Callable[[float], list[tuple[str, dict[str, Any]]]]:
        sent: list[dict[str, Any]] = []
        board = FindingsBoard(
            config, sent.append, state_dir=tmp_path, wall_clock=clock, host=lambda _: []
        )

        def after(hours: float) -> list[tuple[str, dict[str, Any]]]:
            clock.now += hours * 3600
            asyncio.run(board.hourly())
            return [(f["code"], f["values"]) for f in sent[-1]["findings"]]

        return after

    service = board(PLAIN)
    assert service(71) == []
    assert service(1) == [("update_check_failing", {"error": "http_403"})]
    checked["succeeded_at"] = iso(clock.now)  # the check succeeded
    (tmp_path / "update" / "checked.json").write_text(json.dumps(checked), encoding="utf-8")
    assert service(1) == []
    assert board(off)(72) == []


def test_what_keeps_the_radio_away_lasts_until_it_answers() -> None:
    """A replugged radio while its connects fail; the download mode from the session that saw
    it until a connect succeeds, also over the failures after it."""
    findings, sent = board()

    def codes() -> list[tuple[str, str]]:
        return [(f["code"], f["level"]) for f in sent[-1]["findings"]]

    findings.radio_failed(replugged=True)
    assert codes() == [("radio_replugged", "problem")]
    findings.radio_in_download_mode()
    findings.radio_failed(replugged=False)
    assert codes() == [("radio_download_mode", "problem")]
    findings.radio_connected()
    assert codes() == []


class Replugged(Unreachable):
    """A radio plugged in again under another device number (radio.transport.device_gone)."""

    async def open(self) -> None:
        raise RadioReplugged(errno.ENODEV, "plugged in again", "/dev/ttyACM0")


def test_the_bridge_finds_a_replugged_radio_and_clears_it_once_it_answers(
    tmp_path: Path,
) -> None:
    radio, attempts = EmulatedRadio(), [0]

    def transport() -> Any:
        attempts[0] += 1
        return Replugged() if attempts[0] == 1 else radio

    async def main() -> None:
        async with running(make_config(), radio, tmp_path, transport) as (_, bus, _):
            found = await bus.wait_for("/findings", lambda d: "radio_replugged" in _codes(d))
            after = bus.payloads("/findings").index(found)
            await bus.wait_for(
                "/findings", lambda d: "radio_replugged" not in _codes(d), since=after
            )

    scenario(main)


def _codes(document: dict[str, Any]) -> list[str]:
    return [f["code"] for f in document["findings"]]


def test_a_new_radio_key_shows_from_when_this_run_found_it() -> None:
    """ADR 0038: Enrolling tells the board the new key's first 12 digits while the finding
    lasts (from the connect that found it until a window opens, at most 7 days), and None once
    it ends; its `since` is, as for every finding, when this run first found it."""
    clock = Clock()
    findings, sent = board(wall_clock=clock)
    findings.radio_key("a1b2c3d4e5f6")
    (entry,) = sent[-1]["findings"]
    assert (entry["code"], entry["level"], entry["where"], entry["values"]) == (
        "radio_key_changed",
        "warning",
        "meshcore_app",
        {"key": "a1b2c3d4e5f6"},
    )
    assert entry["since"] == iso(clock.now)
    clock.now += 600
    findings.radio_key("a1b2c3d4e5f6")
    assert sent[-1]["findings"] == [entry]
    findings.radio_key(None)
    assert sent[-1]["findings"] == []
