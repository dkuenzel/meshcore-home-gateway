"""Enrolling as a service on the bus (ADR 0038), with the emulated radio: a request on
`advert/send` with the key `enrolling` opens, extends or closes the window, which is written to
the state file at once; the gateway's own adverts go at the opening and at the status tick,
within the 10 minutes and the daily cap, or the document says why they wait; the retained
`enrolling` document follows each change. The pure rules are tests/test_enrolling.py's."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from pathlib import Path
from typing import Any

import pytest

from meshcore_home_gateway.bridge import Bridge
from meshcore_home_gateway.core.companion import DAY_S
from meshcore_home_gateway.core.enrolling import (
    DAILY_CAP,
    KEY_CHANGED_S,
    LONGEST_S,
    WINDOW_S,
    Stored,
)
from meshcore_home_gateway.ports import RadioEvent, Transport
from meshcore_home_gateway.protocol.codes import Command
from meshcore_home_gateway.radio.session import CompanionSession
from meshcore_home_gateway.state import EnrollingRecord, JsonStateFile
from meshcore_home_gateway.views import iso
from tests.bridge_harness import (
    ALICE,
    BOB,
    NOW,
    FakeBus,
    fast_timers,  # noqa: F401 - autouse
    make_config,
    run_state,
    running,
    scenario,
    until,
)
from tests.radio_emulator import SELF_KEY, EmulatedContact, EmulatedRadio
from tests.test_advertiser import Disk, ask, events, in_memory, on_disk, outcome, written
from tests.test_contact_manager import heard, label, options
from tests.test_contact_manager import request as contact_request
from tests.test_contact_manager import result as contact_result

ENROLLING = "meshcore/radio1/enrolling"
MANAGE = "/manage_contacts/config"  # Home Assistant's controls that add contacts


class Clocks:
    """The host's clocks, moved on together by a test: the monotonic one and the wall clock."""

    def __init__(self) -> None:
        self.offset = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.offset

    def wall(self) -> float:
        return NOW + self.offset

    def advance(self, seconds: float) -> None:
        self.offset += seconds

    def sessions(
        self, transport: Transport, events: asyncio.Queue[RadioEvent], set_clock: bool
    ) -> CompanionSession:
        """Radio sessions that stamp the radio's events with this wall clock."""
        return CompanionSession(
            transport,
            events,
            wall_clock=self.wall,
            command_timeout_s=0.5,
            flush_settle_s=0.01,
            set_clock=set_clock,
        )


def documents(bus: FakeBus) -> list[dict[str, Any]]:
    return [json.loads(p) for t, p, _ in bus.published if t == ENROLLING]


def document(bus: FakeBus) -> dict[str, Any]:
    """The last `enrolling` document."""
    return documents(bus)[-1]


def enrol(bus: FakeBus, action: str, request_id: str | None = None) -> None:
    request: dict[str, str] = {"enrolling": action}
    if request_id is not None:
        request["id"] = request_id
    ask(bus, request)


async def taken(bus: FakeBus, request_id: str, since: int = 0) -> dict[str, Any]:
    """The document published for the request `request_id`, from the `since`-th document on."""
    await until(lambda: any(d["id"] == request_id for d in documents(bus)[since:]))
    return next(d for d in documents(bus)[since:] if d["id"] == request_id)


async def adverts_sent(bus: FakeBus, count: int) -> list[dict[str, Any]]:
    """Until `count` adverts were sent, of any source: their events."""
    await until(lambda: len([e for e in events(bus) if e["event_type"] == "sent"]) >= count)
    return [e for e in events(bus) if e["event_type"] == "sent"]


async def tick(bridge: Bridge) -> None:
    """One status tick as the bridge's: Enrolling's, then the write of the state file
    (ARC-004); and a moment for an advert it hands over."""
    bridge.enrolling.tick()
    bridge._ledger.store.flush()
    await asyncio.sleep(0.05)


def stored_before(tmp_path: Path, stored: Stored) -> None:
    """The section as the last run left it."""
    assert EnrollingRecord(JsonStateFile(tmp_path / "state.json")).save(stored)


# --- the request --------------------------------------------------------------------------------


def test_on_opens_the_window_writes_it_at_once_and_sends_the_first_advert(tmp_path: Path) -> None:
    """The window's start and end are on disk before anything else; its first advert goes at
    once, through the advertiser, with the source `enrolling` and one of the daily cap."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (_, bus, _n):
            enrol(bus, "on", "a")
            opened = await taken(bus, "a")
            assert (opened["state"], opened["started_at"], opened["until"]) == (
                "on",
                iso(NOW),
                iso(NOW + WINDOW_S),
            )
            assert opened["until_max"] == iso(NOW + LONGEST_S)
            stored = on_disk(tmp_path)
            assert (stored.started_at, stored.until, stored.id) == (NOW, NOW + WINDOW_S, "a")
            (sent,) = await adverts_sent(bus, 1)
            assert sent["source"] == "enrolling"
            assert re.fullmatch(r"[0-9a-f]{8}", sent["id"])
            assert radio.adverts == [b"\x07"]
            await until(lambda: document(bus)["advert_at"] is not None)
            after = document(bus)
            assert (after["advert_at"], after["adverts_24h"], after["adverts_max_24h"]) == (
                iso(NOW),
                1,
                DAILY_CAP,
            )
            assert (after["next_advert_at"], after["advert_waiting"]) == (iso(NOW + 600), None)
            assert on_disk(tmp_path).adverts == (NOW,)
            assert {r for t, _, r in bus.published if t == ENROLLING} == {True}

    scenario(main)


def test_a_copy_of_extend_within_10_minutes_changes_nothing_and_publishes_again(
    tmp_path: Path,
) -> None:
    """A QoS 1 resend carries the id of the last request taken: it would add another 30
    minutes. The document goes out again, as for every request taken; after 10 minutes the
    same id is a request of its own."""
    radio = EmulatedRadio()
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (_, bus, _n):
            enrol(bus, "on", "a")
            await taken(bus, "a")
            enrol(bus, "extend", "b")
            extended = await taken(bus, "b")
            assert extended["until"] == iso(NOW + 2 * WINDOW_S)
            published = len(documents(bus))
            enrol(bus, "extend", "b")
            await until(lambda: len(documents(bus)) > published)
            assert document(bus)["until"] == iso(NOW + 2 * WINDOW_S)
            assert on_disk(tmp_path).until == NOW + 2 * WINDOW_S
            clocks.advance(600)
            published = len(documents(bus))
            enrol(bus, "extend", "b")
            again = await taken(bus, "b", published)
            assert again["until"] == iso(NOW + 3 * WINDOW_S)
            assert events(bus)[1:] == []  # only the first advert's: requests end in the document

    scenario(main)


def test_off_closes_the_window_at_once_and_on_while_open_changes_nothing(tmp_path: Path) -> None:
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (_, bus, _n):
            enrol(bus, "on", "a")
            await adverts_sent(bus, 1)
            enrol(bus, "on", "b")
            again = await taken(bus, "b")
            assert (again["state"], again["until"]) == ("on", iso(NOW + WINDOW_S))
            enrol(bus, "off", "c")
            closed = await taken(bus, "c")
            assert (closed["state"], closed["until"], closed["next_advert_at"]) == (
                "off",
                iso(NOW),
                None,
            )
            assert on_disk(tmp_path).until == NOW
            await asyncio.sleep(0.05)
            assert radio.adverts == [b"\x07"]

    scenario(main)


@pytest.mark.parametrize("closed_by", ["off", "the_end"])
def test_an_advert_handed_over_goes_only_while_it_is_still_due(
    tmp_path: Path, closed_by: str
) -> None:
    """The worker reads the radio's clock before the claim. A window that closes meanwhile, by
    `off` or at its end, sends nothing more: the claim at the radio's lock checks again that
    the advert is due, and withdraws it without counting it and without an event."""
    radio = EmulatedRadio()
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            enrol(bus, "on", "a")
            await adverts_sent(bus, 1)
            clocks.advance(WINDOW_S - 1)  # the last tick before the end
            radio.held.add(Command.GET_DEVICE_TIME)
            since = len(radio.received)
            await tick(bridge)
            await until(lambda: Command.GET_DEVICE_TIME in radio.commands()[since:])
            if closed_by == "off":
                enrol(bus, "off", "b")
                await taken(bus, "b")
            else:
                clocks.advance(1)
            radio.release(Command.GET_DEVICE_TIME)
            await asyncio.sleep(0.1)
            assert radio.adverts == [b"\x07"]
            assert [e["event_type"] for e in events(bus)] == ["sent"]
            assert in_memory(tmp_path).adverts == (NOW,)
            await tick(bridge)
            after = document(bus)
            assert (after["state"], after["advert_waiting"], after["adverts_24h"]) == (
                "off",
                None,
                1,
            )

    scenario(main)


def test_a_request_whose_write_fails_still_opens_the_window_in_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is not refused: the state file's next write takes it. Its adverts wait meanwhile, as
    only an advert whose time is on disk may go (`state_file`), without asking the radio."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            disk = Disk(run_state(tmp_path), monkeypatch)
            disk.fails = math.inf
            since = len(radio.received)
            enrol(bus, "on", "a")
            opened = await taken(bus, "a")
            assert opened["state"] == "on"
            assert (in_memory(tmp_path).until, on_disk(tmp_path).until) == (NOW + WINDOW_S, None)
            await until(lambda: document(bus)["advert_waiting"] == "state_file")
            assert (radio.adverts, events(bus), written(radio, since)) == ([], [], [])
            disk.fails = 0
            await tick(bridge)  # its write goes through
            await tick(bridge)
            await adverts_sent(bus, 1)
            assert on_disk(tmp_path).until == NOW + WINDOW_S
            assert document(bus)["advert_waiting"] is None

    scenario(main)


# --- the tick -----------------------------------------------------------------------------------


def test_the_window_advertises_at_the_tick_10_minutes_after_any_advert_and_ends_itself(
    tmp_path: Path,
) -> None:
    """No new timer: the status tick sends the next advert once 10 minutes passed since the
    last advert of any source, a press too, which publishes the document with its time. None
    goes after the end; the tick after it turns the document off."""
    radio = EmulatedRadio()
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            enrol(bus, "on", "a")
            await adverts_sent(bus, 1)
            clocks.advance(600)
            published = len(documents(bus))
            ask(bus, {"id": "press"})  # a press: it counts
            (_, press) = await adverts_sent(bus, 2)
            assert (press["id"], press["source"]) == ("press", "request")
            await until(lambda: len(documents(bus)) > published)
            assert document(bus)["advert_at"] == iso(NOW + 600)
            assert document(bus)["next_advert_at"] == iso(NOW + 1200)
            await tick(bridge)
            clocks.advance(599)
            await tick(bridge)
            assert len(radio.adverts) == 2
            clocks.advance(1)
            await tick(bridge)
            (*_, own) = await adverts_sent(bus, 3)
            assert own["source"] == "enrolling"
            assert len(radio.adverts) == 3
            await until(lambda: document(bus)["adverts_24h"] == 2)
            assert document(bus)["state"] == "on"
            clocks.advance(600)  # the end: NOW + 1800
            await tick(bridge)
            assert document(bus)["state"] == "off"
            assert document(bus)["next_advert_at"] is None
            assert len(radio.adverts) == 3

    scenario(main)


def test_the_13th_advert_in_24_hours_waits_for_the_cap(tmp_path: Path) -> None:
    """A window opened with the cap spent still opens; the document says why its adverts wait
    and when the cap frees one: when the oldest turns 24 hours old."""
    oldest = NOW - DAY_S + 600
    adverts = tuple(oldest + 60.0 * number for number in range(DAILY_CAP))
    stored_before(tmp_path, Stored(adverts=adverts, advert_at=adverts[-1]))
    radio = EmulatedRadio()
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            enrol(bus, "on", "a")
            opened = await taken(bus, "a")
            assert opened["state"] == "on"
            assert (opened["advert_waiting"], opened["next_advert_at"]) == (
                "daily_cap",
                iso(oldest + DAY_S),
            )
            assert opened["adverts_24h"] == DAILY_CAP
            await tick(bridge)
            assert (radio.adverts, events(bus)) == ([], [])
            clocks.advance(600)  # the oldest leaves the 24 hours
            await tick(bridge)
            (sent,) = await adverts_sent(bus, 1)
            assert sent["source"] == "enrolling"
            await until(lambda: document(bus)["advert_at"] == iso(NOW + 600))
            after = document(bus)  # the cap frees the next one before the 10 minutes end
            assert (after["adverts_24h"], after["advert_waiting"], after["next_advert_at"]) == (
                DAILY_CAP,
                None,
                iso(NOW + 1200),
            )

    scenario(main)


def test_messages_waiting_is_published_once_while_it_holds_and_never_as_an_event(
    tmp_path: Path,
) -> None:
    """The checks before the radio cost nothing and are tried at each tick; the reason goes
    into the document when it changes, so a minute of messages fills no event history."""
    radio = EmulatedRadio(contacts=[ALICE], held={Command.SEND_TXT_MSG})

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            bus.send("alice", "Dinner is ready")
            await until(lambda: Command.SEND_TXT_MSG in radio.commands())
            enrol(bus, "on", "a")
            await until(lambda: document(bus)["advert_waiting"] == "messages_waiting")
            published = len(documents(bus))
            for _ in range(3):
                await tick(bridge)
            assert len(documents(bus)) == published
            assert (radio.adverts, events(bus)) == ([], [])
            radio.release(Command.SEND_TXT_MSG)
            await bus.wait_for("/delivery", lambda d: d["event_type"] == "confirmed")
            await tick(bridge)
            await adverts_sent(bus, 1)
            await until(lambda: document(bus)["advert_waiting"] is None)

    scenario(main)


@pytest.mark.parametrize("reason", ["clock_ahead", "clock_unknown"])
def test_a_refusal_after_the_clock_read_waits_10_minutes(tmp_path: Path, reason: str) -> None:
    """One read of the radio's clock every 10 minutes, as after an advert written; the document
    says why and when the next attempt goes, and keeps the reason while the clock is read
    again."""
    radio = EmulatedRadio()
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            if reason == "clock_ahead":
                radio.clock = int(NOW) + 120
            else:
                radio.errors[Command.GET_DEVICE_TIME] = 6  # once: illegal_arg
            since = len(radio.received)
            enrol(bus, "on", "a")
            await until(lambda: document(bus)["advert_waiting"] == reason)
            assert document(bus)["next_advert_at"] == iso(NOW + 600)
            clocks.advance(599)
            await tick(bridge)
            assert written(radio, since) == [Command.GET_DEVICE_TIME]
            if reason == "clock_ahead":  # still ahead 10 minutes later
                published = len(documents(bus))
                clocks.advance(1)
                await tick(bridge)
                await until(lambda: document(bus)["next_advert_at"] == iso(NOW + 1200))
                assert {d["advert_waiting"] for d in documents(bus)[published:]} == {reason}
                clocks.advance(599)
            radio.clock = int(NOW)  # the session's clock stands still
            clocks.advance(1)
            await tick(bridge)
            await adverts_sent(bus, 1)
            reads = 3 if reason == "clock_ahead" else 2
            assert written(radio, since) == [
                *[Command.GET_DEVICE_TIME] * reads,
                Command.SEND_SELF_ADVERT,
            ]
            await until(lambda: document(bus)["advert_waiting"] is None)
            assert events(bus)[0]["source"] == "enrolling"

    scenario(main)


def test_an_advert_that_failed_on_the_radio_waits_10_minutes(tmp_path: Path) -> None:
    """Its `failed` event says why; the next attempt waits 10 minutes, as after an advert
    written, so that a radio that keeps failing does not fill the event's history with one
    event a minute."""
    radio = EmulatedRadio()
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            radio.errors[Command.SEND_SELF_ADVERT] = 3  # once: table_full
            enrol(bus, "on", "a")
            failed = await outcome(bus)
            assert (failed["event_type"], failed["source"], failed["reason"]) == (
                "failed",
                "enrolling",
                "table_full",
            )
            await until(lambda: document(bus)["next_advert_at"] == iso(NOW + 600))
            assert document(bus)["advert_waiting"] is None
            clocks.advance(599)
            await tick(bridge)
            assert len(events(bus)) == 1
            clocks.advance(1)
            await tick(bridge)
            sent = await outcome(bus, 2)
            assert (sent["event_type"], sent["source"]) == ("sent", "enrolling")

    scenario(main)


def test_a_claim_whose_time_cannot_be_written_waits_for_the_state_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a write that succeeded claims an advert of the gateway's own: the document says
    `state_file`, once, and nothing goes on the air. While the file cannot be written, the
    attempt waits without asking the radio, so a full disk costs one read of its clock; the
    tick after a write went through again sends it."""
    radio = EmulatedRadio()
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            enrol(bus, "on", "a")  # written at once
            await taken(bus, "a")
            await adverts_sent(bus, 1)
            disk = Disk(run_state(tmp_path), monkeypatch)
            clocks.advance(600)
            disk.fails = math.inf
            since = len(radio.received)
            await tick(bridge)
            await until(lambda: document(bus)["advert_waiting"] == "state_file")
            published = len(documents(bus))
            for _ in range(5):
                await tick(bridge)
            assert written(radio, since) == [Command.GET_DEVICE_TIME]
            assert len(documents(bus)) == published
            assert len(radio.adverts) == 1
            disk.fails = 0
            await tick(bridge)  # its write goes through
            await tick(bridge)
            await adverts_sent(bus, 2)
            await until(lambda: document(bus)["advert_waiting"] is None)
            assert on_disk(tmp_path).adverts == (NOW, NOW + 600)

    scenario(main)


# --- a restart ----------------------------------------------------------------------------------


def test_a_window_open_at_a_restart_resumes_and_its_adverts_go_on(tmp_path: Path) -> None:
    stored_before(tmp_path, Stored(started_at=NOW - 900, until=NOW + 900, id="a"))
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            await until(lambda: bool(documents(bus)))
            assert (document(bus)["state"], document(bus)["id"]) == ("on", "a")
            await tick(bridge)
            (sent,) = await adverts_sent(bus, 1)
            assert sent["source"] == "enrolling"

    scenario(main)


ENDED = Stored(started_at=NOW - 2400, until=NOW - 600, id="a")


@pytest.mark.parametrize(
    "section",
    [None, {"started_at": "now", "until": NOW + 900}, [1, 2]],
    ids=["ended", "unreadable", "a-list"],
)
def test_a_window_whose_end_passed_or_that_cannot_be_read_starts_off(
    tmp_path: Path, section: object
) -> None:
    """The time the gateway was stopped counts; a section that cannot be read counts as none,
    so it cannot cause an advert."""
    if section is None:
        stored_before(tmp_path, ENDED)
    else:
        (tmp_path / "state.json").write_text(json.dumps({"enrolling": section}), encoding="utf-8")
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            await until(lambda: bool(documents(bus)))
            assert document(bus)["state"] == "off"
            await tick(bridge)
            assert (radio.adverts, events(bus)) == ([], [])

    scenario(main)


def test_the_broker_connect_publishes_the_document_again(tmp_path: Path) -> None:
    """At every connect, as every retained document: a broker that lost it, or one where
    another client wrote it while the gateway was offline, gets the gateway's again."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (_, bus, _n):
            enrol(bus, "off", "a")
            await taken(bus, "a")
            published = len(documents(bus))
            for connected in bus.on_connected:
                connected()
            assert len(documents(bus)) == published + 1
            assert document(bus)["id"] == "a"

    scenario(main)


# --- after a new name, after a new key ----------------------------------------------------------

OBSERVE = '[radio.profile]\nmanage = "observe"'
CHANGED = "radio_key_changed"


def key_findings(bus: FakeBus) -> list[tuple[str, str, dict[str, Any]]]:
    """The finding of a new radio key in the last `findings` document: where and its values."""
    found = bus.payloads("/findings")[-1]["findings"]
    return [(f["code"], f["where"], f["values"]) for f in found if f["code"] == CHANGED]


def test_another_name_makes_one_advert_due_which_the_next_tick_sends(tmp_path: Path) -> None:
    """The same key, another name: companions in range take a new name only from a newer
    advert. It is due from the connect, written at once, and goes at the next tick with the
    source `new_name`, counted in the daily cap; once it went, nothing more is due."""
    stored_before(tmp_path, Stored(radio_key=SELF_KEY.hex(), radio_name="Old name"))
    radio = EmulatedRadio(name="Bridge")
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            stored = in_memory(tmp_path)
            assert (stored.radio_name, stored.name_advert) == ("Bridge", "Bridge")
            assert radio.adverts == []
            await tick(bridge)
            (sent,) = await adverts_sent(bus, 1)
            assert (sent["source"], sent["name"]) == ("new_name", "Bridge")
            assert re.fullmatch(r"[0-9a-f]{8}", sent["id"])
            assert radio.adverts == [b"\x07"]
            await until(lambda: document(bus)["adverts_24h"] == 1)
            assert document(bus)["state"] == "off"
            stored = on_disk(tmp_path)
            assert (stored.name_advert, stored.adverts) == (None, (NOW,))
            clocks.advance(600)
            await tick(bridge)
            assert len(radio.adverts) == 1

    scenario(main)


def test_a_windows_advert_with_the_new_name_settles_it(tmp_path: Path) -> None:
    """Any advert written after the change brings the new name: the window's first one settles
    it, and none goes for the name after the window."""
    stored_before(tmp_path, Stored(radio_key=SELF_KEY.hex(), radio_name="Old name"))
    radio = EmulatedRadio(name="Bridge")
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            assert in_memory(tmp_path).name_advert == "Bridge"
            enrol(bus, "on", "a")
            (sent,) = await adverts_sent(bus, 1)
            assert (sent["source"], sent["name"]) == ("enrolling", "Bridge")
            await until(lambda: on_disk(tmp_path).name_advert is None)
            enrol(bus, "off", "b")
            await taken(bus, "b")
            clocks.advance(600)
            await tick(bridge)
            assert len(radio.adverts) == 1

    scenario(main)


@pytest.mark.parametrize(
    ("extra", "firmware"),
    [(OBSERVE, 14), ("", 99)],
    ids=["observe", "untested-firmware"],
)
def test_where_the_profile_does_not_write_a_new_name_sends_nothing(
    tmp_path: Path, extra: str, firmware: int
) -> None:
    """The advert after a new name follows the managed profile, as ADR 0035's clear does: under
    `manage = "observe"`, or on firmware it does not write to, the gateway leaves the radio to
    others. The name is stored and nothing is due."""
    stored_before(tmp_path, Stored(radio_key=SELF_KEY.hex(), radio_name="Old name"))
    radio = EmulatedRadio(name="Bridge", firmware_code=firmware)

    async def main() -> None:
        async with running(make_config(extra), radio, tmp_path) as (bridge, bus, _n):
            stored = in_memory(tmp_path)
            assert (stored.radio_name, stored.name_advert) == ("Bridge", None)
            await tick(bridge)
            assert (radio.adverts, events(bus)) == ([], [])

    scenario(main)


def test_at_the_first_connect_the_key_and_the_name_are_stored_and_nothing_else(
    tmp_path: Path,
) -> None:
    """No stored key: a new installation, or the update into the version that stores it."""
    radio = EmulatedRadio(name="Bridge")

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            stored = in_memory(tmp_path)
            assert (stored.radio_key, stored.radio_name) == (SELF_KEY.hex(), "Bridge")
            assert (stored.name_advert, stored.key_changed_at) == (None, None)
            await tick(bridge)
            assert (radio.adverts, events(bus)) == ([], [])
            assert key_findings(bus) == []

    scenario(main)


def test_a_new_key_sends_no_advert_and_is_found_until_a_window_opens(tmp_path: Path) -> None:
    """Another key (a factory reset, a replaced radio): no advert, as a new identity is
    announced only when a person decides that it should be. The finding names the new key's
    first 12 digits, where the household fixes it; opening a window ends it."""
    stored_before(tmp_path, Stored(radio_key="ab" * 32, radio_name="Bridge", name_advert="Bridge"))
    radio = EmulatedRadio(name="Bridge")

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            stored = in_memory(tmp_path)
            assert (stored.radio_key, stored.key_changed_at) == (SELF_KEY.hex(), NOW)
            assert stored.name_advert is None
            await tick(bridge)
            assert (radio.adverts, events(bus)) == ([], [])
            assert key_findings(bus) == [(CHANGED, "meshcore_app", {"key": SELF_KEY.hex()[:12]})]
            enrol(bus, "on", "a")
            await taken(bus, "a")
            await until(lambda: key_findings(bus) == [])
            assert on_disk(tmp_path).key_changed_at is None  # the request is written at once

    scenario(main)


def test_the_finding_of_a_new_key_ends_7_days_after_the_change(tmp_path: Path) -> None:
    """Kept across a restart in the state file; the tick ends it once 7 days passed."""
    changed = NOW - KEY_CHANGED_S + 60
    stored_before(
        tmp_path, Stored(radio_key=SELF_KEY.hex(), radio_name="Bridge", key_changed_at=changed)
    )
    radio = EmulatedRadio(name="Bridge")
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            await tick(bridge)
            assert key_findings(bus) == [(CHANGED, "meshcore_app", {"key": SELF_KEY.hex()[:12]})]
            clocks.advance(59)
            await tick(bridge)
            assert key_findings(bus) != []
            clocks.advance(1)
            await tick(bridge)
            assert key_findings(bus) == []

    scenario(main)


# --- the devices added during a window ----------------------------------------------------------

ALICE_KEY, BOB_KEY = ALICE.public_key.hex(), BOB.public_key.hex()
# neither a target nor a command sender: they may be removed
CAROL = EmulatedContact(bytes.fromhex("c5" * 32), "Carol")
ERIN = EmulatedContact(bytes.fromhex("e7" * 32), "Erin")


class Asking:
    """The poller as Enrolling asks it (enrolling.Asking): what it was told, in order, and when
    it last asked each key (`asked`, wall clock)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.asked: dict[str, float] = {}

    def ask_again(self, key: str) -> None:
        self.calls.append(("ask_again", key))

    def end_asking_again(self) -> None:
        self.calls.append(("end_asking_again",))

    def asked_at(self, key: str) -> float | None:
        return self.asked.get(key)


def contact_document(bus: FakeBus, key: str) -> dict[str, Any] | None:
    """The last `contacts/<key>` document, None if there is none or it was cleared."""
    topic = f"meshcore/radio1/contacts/{key}"
    published = [p for t, p, _ in bus.published if t == topic]
    return json.loads(published[-1]) if published and published[-1] else None


async def contacts_published(bus: FakeBus, *keys: str) -> None:
    await until(lambda: all(contact_document(bus, key) is not None for key in keys))


def listed(bus: FakeBus) -> list[str]:
    return [entry["key"] for entry in document(bus)["added"]]


def test_a_device_added_during_the_window_is_listed_at_once_with_its_contacts_document(
    tmp_path: Path,
) -> None:
    """The newest first, written at once; each entry shows its contact's `contacts/<key>`
    document, which the observer published before the add's result. Outside a window an add is
    only an add."""
    radio = EmulatedRadio(contacts=[ALICE, BOB])

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            await contacts_published(bus, ALICE_KEY, BOB_KEY)
            assert bridge.enrolling.added(ALICE_KEY) is False
            enrol(bus, "on", "a")
            await taken(bus, "a")
            assert listed(bus) == []
            assert bridge.enrolling.added(ALICE_KEY) is True
            assert bridge.enrolling.added(BOB_KEY) is True
            assert on_disk(tmp_path).added == ((BOB_KEY, NOW), (ALICE_KEY, NOW))
            entries = []
            for key in (BOB_KEY, ALICE_KEY):
                contact = contact_document(bus, key)
                assert contact is not None
                entries.append(
                    {
                        "key": key,
                        "prefix": key[:12],
                        "name": contact["name"],
                        "type": "chat",
                        "added_at": iso(NOW),
                        "asked_at": None,  # telemetry is off: never asked
                        "heard_at": contact["heard_at"],
                        "presence": contact["presence"],
                        "telemetry_state": contact["telemetry_state"],
                    }
                )
            assert [e["name"] for e in entries] == ["Bob", "Alice"]
            assert document(bus)["added"] == entries
            assert (document(bus)["added_total"], document(bus)["truncated"]) == (2, False)

    scenario(main)


def test_an_entry_follows_its_contacts_document(tmp_path: Path) -> None:
    """A device's telemetry state as its contact's document shows it: excluded by the
    household's switch, the entry says so at once."""
    radio = EmulatedRadio(contacts=[ALICE, BOB])

    async def main() -> None:
        async with running(make_config(telemetry=True), radio, tmp_path) as (bridge, bus, _n):
            bridge.enrolling.telemetry = Asking()  # no request goes to the radio
            await contacts_published(bus, BOB_KEY)
            enrol(bus, "on", "a")
            await taken(bus, "a")
            bridge.enrolling.added(BOB_KEY)
            assert document(bus)["added"][0]["telemetry_state"] != "excluded"
            contact_request(bus, "telemetry", {"telemetry": "off", "id": "x"}, key=BOB_KEY)
            await contact_result(bus, "x")
            assert document(bus)["added"][0]["telemetry_state"] == "excluded"

    scenario(main)


def test_an_entry_says_when_its_device_was_last_heard(tmp_path: Path) -> None:
    """Its contact's `heard_at` beside `added_at`, so that a front end tells a device heard since
    its add from one heard only before it: the advert that led to the add already makes its
    presence `heard`."""
    radio = EmulatedRadio(contacts=[ALICE, BOB])
    clocks = Clocks()

    async def main() -> None:
        async with running(
            make_config(),
            radio,
            tmp_path,
            monotonic=clocks.monotonic,
            wall_clock=clocks.wall,
            sessions=clocks.sessions,
        ) as (bridge, bus, _n):
            await contacts_published(bus, BOB_KEY)
            enrol(bus, "on", "a")
            await taken(bus, "a")
            clocks.advance(60)
            bridge.enrolling.added(BOB_KEY)
            (entry,) = document(bus)["added"]
            before = contact_document(bus, BOB_KEY)
            assert before is not None
            assert (entry["added_at"], entry["heard_at"]) == (iso(NOW + 60), before["heard_at"])
            clocks.advance(60)
            radio.send_advert(BOB.public_key)
            await until(lambda: document(bus)["added"][0]["heard_at"] == iso(NOW + 120))
            after = contact_document(bus, BOB_KEY)
            assert after is not None
            assert after["heard_at"] == iso(NOW + 120)

    scenario(main)


def test_asked_at_shows_a_request_from_the_add_on_and_follows_at_the_tick(tmp_path: Path) -> None:
    """When the radio last sent the device a telemetry request: one before its add was not this
    enrolment's (a contact removed and added again within a day); a later one shows at the next
    tick, which does not change the document at every request."""
    radio = EmulatedRadio(contacts=[ALICE])
    asking = Asking()

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            # the contact's document first: its arrival rewrites the entry with the asked_at of
            # that moment, which would otherwise land after the request below (#291)
            await contacts_published(bus, ALICE_KEY)
            bridge.enrolling.telemetry = asking
            asking.asked[ALICE_KEY] = NOW - 60
            enrol(bus, "on", "a")
            await taken(bus, "a")
            bridge.enrolling.added(ALICE_KEY)
            assert document(bus)["added"][0]["asked_at"] is None
            asking.asked[ALICE_KEY] = NOW + 5
            published = len(documents(bus))
            await asyncio.sleep(0.05)
            assert len(documents(bus)) == published
            await tick(bridge)
            assert document(bus)["added"][0]["asked_at"] == iso(NOW + 5)

    scenario(main)


def test_an_entry_goes_when_its_contact_leaves_the_table(tmp_path: Path) -> None:
    """A removal takes the device from the list and `added_total`, and the next write of the
    state file from the section; a forget writes it at once (tests/test_forget.py)."""
    radio = EmulatedRadio(contacts=[ALICE, CAROL, ERIN])
    carol, erin = CAROL.public_key.hex(), ERIN.public_key.hex()

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            await contacts_published(bus, carol, erin)
            enrol(bus, "on", "a")
            await taken(bus, "a")
            bridge.enrolling.added(carol)
            bridge.enrolling.added(erin)
            contact_request(bus, "remove", {"id": "rm"}, key=erin)
            removed = await contact_result(bus, "rm")
            assert removed["event_type"] == "removed"
            assert listed(bus) == [carol]
            assert document(bus)["added_total"] == 1
            assert in_memory(tmp_path).added == ((carol, NOW),)
            assert run_state(tmp_path).flush()  # the status tick's write
            assert on_disk(tmp_path).added == ((carol, NOW),)

    scenario(main)


def test_at_a_restart_the_stored_entries_are_listed_and_one_no_longer_a_contact_goes(
    tmp_path: Path,
) -> None:
    """The section keeps them; the first table read drops a device removed while the gateway
    was stopped, and `added_total` counts from what is stored."""
    added = ((BOB_KEY, NOW - 120), (ALICE_KEY, NOW - 300))
    stored_before(tmp_path, Stored(started_at=NOW - 900, until=NOW + 900, id="a", added=added))
    radio = EmulatedRadio(contacts=[ALICE])

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (_bridge, bus, _n):
            await contacts_published(bus, ALICE_KEY)
            await until(lambda: listed(bus) == [ALICE_KEY])
            (entry,) = document(bus)["added"]
            assert (entry["name"], entry["added_at"]) == ("Alice", iso(NOW - 300))
            assert document(bus)["added_total"] == 1
            assert in_memory(tmp_path).added == ((ALICE_KEY, NOW - 300),)

    scenario(main)


def test_a_new_window_lists_no_device_yet_and_the_closed_one_keeps_its_list(
    tmp_path: Path,
) -> None:
    radio = EmulatedRadio(contacts=[ALICE])

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            enrol(bus, "on", "a")
            await taken(bus, "a")
            bridge.enrolling.added(ALICE_KEY)
            enrol(bus, "off", "b")
            closed = await taken(bus, "b")
            assert (closed["state"], listed(bus)) == ("off", [ALICE_KEY])
            assert bridge.enrolling.added(ALICE_KEY) is False  # after the window: only an add
            enrol(bus, "on", "c")
            opened = await taken(bus, "c")
            assert (opened["added"], opened["added_total"]) == ([], 0)
            assert on_disk(tmp_path).added == ()

    scenario(main)


def test_added_total_counts_the_devices_beyond_the_16_listed(tmp_path: Path) -> None:
    many = [EmulatedContact(bytes([0x10 + i]) * 32, f"Device {i}") for i in range(17)]
    radio = EmulatedRadio(contacts=many)

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (bridge, bus, _n):
            enrol(bus, "on", "a")
            await taken(bus, "a")
            for contact in many:
                bridge.enrolling.added(contact.public_key.hex())
            bridge.enrolling.added(many[16].public_key.hex())  # again: counted once
            assert len(listed(bus)) == 16
            assert listed(bus)[0] == many[16].public_key.hex()
            assert (document(bus)["added_total"], document(bus)["truncated"]) == (17, True)

    scenario(main)


@pytest.mark.parametrize("end", ["off", "its_end", "new_key", "advert_after_its_end"])
def test_an_advert_of_a_listed_device_asks_it_again_only_while_the_window_is_open(
    tmp_path: Path, end: str
) -> None:
    """Each advert of a device added during the window, while it is open, asks it again; an
    advert of another contact does not. Once the window ended, however that is noticed (a
    request, the tick after its end, a new key at a connect, the next advert), the waivers not
    used go, once, and an advert asks nothing."""
    radio = EmulatedRadio(contacts=[ALICE, BOB])
    clocks, asking = Clocks(), Asking()

    async def main() -> None:
        async with running(
            make_config(), radio, tmp_path, monotonic=clocks.monotonic, wall_clock=clocks.wall
        ) as (bridge, bus, _n):
            service = bridge.enrolling
            service.telemetry = asking
            service.advert_heard(ALICE_KEY)  # no window
            enrol(bus, "on", "a")
            await taken(bus, "a")
            service.added(ALICE_KEY)
            service.advert_heard(BOB_KEY)  # not added during the window
            service.advert_heard(ALICE_KEY)
            service.advert_heard(ALICE_KEY)
            assert asking.calls == [("ask_again", ALICE_KEY)] * 2
            if end == "off":
                enrol(bus, "off", "b")
                await taken(bus, "b")
            elif end == "its_end":
                clocks.advance(WINDOW_S)
                await tick(bridge)
            elif end == "new_key":
                service.connected("ee" * 32, "Bridge", True)
            else:
                clocks.advance(WINDOW_S)
            service.advert_heard(ALICE_KEY)
            await tick(bridge)
            assert asking.calls == [("ask_again", ALICE_KEY)] * 2 + [("end_asking_again",)]

    scenario(main)


# --- Home Assistant's select of the heard nodes --------------------------------------------------


@pytest.mark.parametrize("end", ["off", "its_end"])
def test_the_nodes_heard_during_the_window_come_first_in_add_heard_node(
    tmp_path: Path, end: str
) -> None:
    """While the window is open, a node heard since it opened comes first in *Add heard node*;
    once it closed, by a request or at the tick after its end, the options are ordered by name
    again, sent at once (ADR 0038)."""
    radio, clocks = EmulatedRadio(), Clocks()
    amy = EmulatedContact(bytes.fromhex("a7" * 32), "Amy", last_advert=int(NOW) - 30)
    zed = EmulatedContact(bytes.fromhex("e5" * 32), "Zed", last_advert=int(NOW) + 90)
    config = make_config('[contacts]\nheard_nodes = "full"')

    async def main() -> None:
        async with running(
            config,
            radio,
            tmp_path,
            monotonic=clocks.monotonic,
            wall_clock=clocks.wall,
            sessions=clocks.sessions,  # the radio's events at the host's time
        ) as (bridge, bus, _n):
            clocks.advance(60)  # each step 30 s or more after the last send of the options
            await heard(bus, radio, amy)
            await bus.wait_for(MANAGE, lambda d: options(d) == [label(amy)])
            clocks.advance(60)
            enrol(bus, "on", "a")
            await taken(bus, "a")
            assert bridge.enrolling.window_since() == NOW + 120
            clocks.advance(60)
            await heard(bus, radio, zed)
            await bus.wait_for(MANAGE, lambda d: options(d) == [label(zed), label(amy)])
            sent = len(bus.payloads(MANAGE))
            clocks.advance(60)
            if end == "off":
                enrol(bus, "off", "b")
                await taken(bus, "b")
            else:
                clocks.advance(WINDOW_S)
                assert bridge.enrolling.window_since() is None  # by the time, before the tick
                await tick(bridge)
            assert [options(d) for d in bus.payloads(MANAGE)[sent:]] == [[label(amy), label(zed)]]

    scenario(main)
