"""Companion session against the emulated radio: handshake, commands, pushes, failures."""

from __future__ import annotations

import asyncio
import calendar
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from meshcore_home_gateway import __version__
from meshcore_home_gateway.core.model import MessageKind, Position
from meshcore_home_gateway.ports import (
    AckReceived,
    AdvertHeard,
    CommandFailedError,
    ContactsRead,
    MessageReceived,
    NotSentError,
    PacketLogged,
    PathChanged,
    PathReset,
    PositionCleared,
    RadioError,
    RadioEvent,
    RadioRestartedError,
    StatsRead,
    TelemetryReceived,
    TelemetrySent,
)
from meshcore_home_gateway.protocol import codec
from meshcore_home_gateway.protocol.codes import Command, Push, Response
from meshcore_home_gateway.protocol.framing import encode_frame
from meshcore_home_gateway.protocol.packet import parse_advert, parse_packet
from meshcore_home_gateway.radio import session as session_module
from meshcore_home_gateway.radio.session import RELEASED_AFTER, CompanionSession
from meshcore_home_gateway.radio.transport import TcpTransport
from tests.radio_emulator import (
    LPP_FULL,
    SELF_KEY,
    START_TIME,
    EmulatedContact,
    EmulatedRadio,
    RemoteCompanion,
    TcpRadioServer,
    WifiFrameParser,
    frame,
    telemetry_push,
)
from tests.test_framing import ESP32_BOOT, ESP32_DOWNLOAD

ALICE = EmulatedContact(bytes.fromhex("a1" * 32), "Alice")
BOB = EmulatedContact(bytes.fromhex("b2" * 32), "Bob", out_path_len=0x02)


WATCHED = (MessageReceived, AckReceived, PacketLogged)


async def next_event(events: asyncio.Queue[RadioEvent]) -> RadioEvent:
    """The next message, acknowledgement or packet log; most tests skip table reads, adverts and
    statistics."""
    while True:
        event = await asyncio.wait_for(events.get(), 2)
        if isinstance(event, WATCHED):
            return event


def queued(
    events: asyncio.Queue[RadioEvent], kinds: tuple[type, ...] = WATCHED
) -> list[RadioEvent]:
    """The events of these kinds already in the queue, which is emptied."""
    everything = [events.get_nowait() for _ in range(events.qsize())]
    return [event for event in everything if isinstance(event, kinds)]


async def start_only(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
    await session.start()


def run(
    radio: EmulatedRadio,
    scenario: Callable[[CompanionSession, asyncio.Queue[RadioEvent]], Awaitable[None]],
    now: float = START_TIME + 100,
    timeout_s: float = 0.3,
) -> None:
    async def main() -> None:
        events: asyncio.Queue[RadioEvent] = asyncio.Queue()
        session = CompanionSession(
            radio, events, wall_clock=lambda: now, command_timeout_s=timeout_s, flush_settle_s=0.01
        )
        try:
            await asyncio.wait_for(scenario(session, events), 5)
        finally:
            await session.close()

    asyncio.run(main())


def test_start_flushes_then_identifies_and_loads_tables() -> None:
    radio = EmulatedRadio(contacts=[ALICE, BOB], channels={0: "Public", 2: "Alerts"})

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        info = await session.start()
        assert radio.raw_written.startswith(bytes(256))  # resynchronisation before anything
        assert info.name == "Bridge"
        assert info.device.version == "v1.18.0"
        assert info.self_info.spreading_factor == 8
        assert set(session.contact_records) == {ALICE.public_key.hex(), BOB.public_key.hex()}
        assert session.channels == {0: "Public", 2: "Alerts"}  # empty slots are left out
        assert session.battery == codec.Battery(4012, 12, 976)
        assert session.tuning == codec.TuningParams(0, 1000)
        assert radio.commands()[:5] == [
            Command.APP_START,
            Command.DEVICE_QUERY,
            Command.GET_AUTOADD_CONFIG,
            Command.GET_TUNING_PARAMS,
            Command.GET_DEVICE_TIME,
        ]

    run(radio, scenario)


class StaleRadio(EmulatedRadio):
    """Answers the flush with what a radio may still have queued for an earlier client: a push
    and the start of a frame whose rest never comes."""

    async def write(self, data: bytes) -> None:
        if data == bytes(len(data)):  # the flush
            self.acknowledge(b"\x01\x02\x03\x04")
            self.emit_raw(frame(bytes([Response.SELF_INFO]) + bytes(9))[:6])
        await super().write(data)


def test_whatever_arrives_during_the_flush_is_dropped() -> None:
    radio = StaleRadio()

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        info = await session.start()  # the partial frame does not swallow the first answer
        assert info.name == "Bridge"
        assert not queued(events)  # the stale acknowledgement is not passed on

    run(radio, scenario)


def test_clock_is_moved_forward_only() -> None:
    behind = EmulatedRadio(clock=START_TIME)
    run(behind, start_only, now=START_TIME + 100)
    assert behind.clock == START_TIME + 100

    ahead = EmulatedRadio(clock=START_TIME + 1000)
    run(ahead, start_only, now=START_TIME)
    assert Command.SET_DEVICE_TIME not in ahead.commands()


def test_clock_is_read_but_not_written_without_set_clock() -> None:
    """The offset is shown also when the gateway may not set the clock (SEC-002)."""
    radio = EmulatedRadio(clock=START_TIME)
    offsets: list[int | None] = []

    async def main() -> None:
        events: asyncio.Queue[RadioEvent] = asyncio.Queue()
        session = CompanionSession(
            radio,
            events,
            wall_clock=lambda: START_TIME + 100,
            command_timeout_s=0.3,
            flush_settle_s=0.01,
            set_clock=False,
        )
        try:
            await session.start()
            offsets.append(session.clock_offset_s)
        finally:
            await session.close()

    asyncio.run(main())
    assert Command.GET_DEVICE_TIME in radio.commands()
    assert Command.SET_DEVICE_TIME not in radio.commands()
    assert radio.clock == START_TIME
    assert offsets == [-100]


UNSET = 1_715_770_351  # where a radio without a clock chip and contacts starts (ArduinoHelpers.h)


def test_the_radios_own_name_is_logged_escaped(caplog: pytest.LogCaptureFixture) -> None:
    """ADR 0034: the log prints names with %r. Any app on the radio, or a client of its
    unauthenticated TCP link, can give it a name with a terminal escape: the log line names it
    escaped, never as an escape."""
    caplog.set_level(logging.INFO)
    radio = EmulatedRadio(name="Gate\x1b[2Jway\u202e")

    async def main() -> None:
        session = CompanionSession(radio, asyncio.Queue(), command_timeout_s=0.3)
        try:
            await session.start()
        finally:
            await session.close()

    asyncio.run(main())
    (line,) = [r.getMessage() for r in caplog.records if ", firmware " in r.getMessage()]
    assert "'Gate\\x1b[2Jway\\u202e'" in line
    assert "'v1.18.0'" in line
    assert "'Example Radio'" in line
    assert "\x1b" not in line
    assert "\u202e" not in line


@pytest.mark.parametrize(
    ("radio_time", "host_time", "max_days", "warning"),
    [
        (UNSET, START_TIME, 30, None),  # never set: any step
        (START_TIME, START_TIME + 29 * 86_400, 30, None),  # off for a while
        (START_TIME, START_TIME + 31 * 86_400, 30, "more than set_clock_max_days = 30"),
        (START_TIME, START_TIME + 31 * 86_400, 0, None),
        (START_TIME, START_TIME + 31 * 86_400, 60, None),
        # a typo: 2062 instead of 2026
        (UNSET, RELEASED_AFTER + 36 * 365 * 86_400, 30, "more than ten years after"),
        (UNSET, RELEASED_AFTER + 36 * 365 * 86_400, 0, None),
        (UNSET, RELEASED_AFTER - 86_400, 0, "before this release"),  # a host never set
    ],
    ids=[
        "unset-radio",
        "29-days",
        "31-days",
        "31-days-no-limit",
        "31-days-60-allowed",
        "host-in-2062",
        "host-in-2062-no-limit",
        "host-before-the-release",
    ],
)
def test_the_radio_clock_is_written_only_from_a_plausible_host_clock(
    caplog: pytest.LogCaptureFixture,
    radio_time: int,
    host_time: int,
    max_days: int,
    warning: str | None,
) -> None:
    """The radio cannot be set back: a wrong host clock written to it stays (SEC-002). Without
    a warning the host's time is written."""
    caplog.set_level(logging.INFO)
    radio = EmulatedRadio(clock=radio_time)
    written = warning is None

    async def main() -> None:
        events: asyncio.Queue[RadioEvent] = asyncio.Queue()
        session = CompanionSession(
            radio,
            events,
            wall_clock=lambda: host_time,
            command_timeout_s=0.3,
            flush_settle_s=0.01,
            set_clock_max_days=max_days,
        )
        try:
            await session.start()
            assert session.clock_offset_s == (0 if written else radio_time - host_time)
        finally:
            await session.close()

    asyncio.run(main())
    assert (Command.SET_DEVICE_TIME in radio.commands()) is written
    assert radio.clock == (host_time if written else radio_time)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    clock_warnings = [w for w in warnings if w.startswith("radio clock")]
    if warning is None:
        assert clock_warnings == []
    else:
        assert len(clock_warnings) == 1
        assert warning in clock_warnings[0]


def test_a_radio_clock_ahead_is_warned_about_with_what_it_does(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """DOC-002: the radio's own clock matters for its adverts, not for the age of commands
    (the sender's and the host's clocks decide that). The warning says why it stays."""
    caplog.set_level(logging.WARNING)
    run(EmulatedRadio(clock=START_TIME + 1000), start_only, now=START_TIME)
    messages = [r.getMessage() for r in caplog.records]
    (warning,) = [m for m in messages if m.startswith("radio clock")]
    assert "1000 s ahead of the host's and not set back (without contacts" in warning
    assert "its adverts and contact times carry that time" in warning
    assert "age" not in warning


AHEAD_S = 300  # a radio clock five minutes ahead of the host's


async def connect(
    radio: EmulatedRadio,
    now: int,
    may_restart: Callable[[], bool] | None = lambda: True,
    *,
    max_days: int = 30,
) -> tuple[RadioError | None, int | None]:
    """One connect as the service's: what ended it, if anything, and the clock offset."""
    events: asyncio.Queue[RadioEvent] = asyncio.Queue()
    session = CompanionSession(
        radio,
        events,
        wall_clock=lambda: now,
        command_timeout_s=0.3,
        flush_settle_s=0.01,
        set_clock_max_days=max_days,
    )
    session.may_restart = may_restart
    try:
        await session.start()
    except RadioError as exc:
        return exc, session.clock_offset_s
    finally:
        await session.close()
    return None, session.clock_offset_s


def test_a_radio_clock_ahead_is_set_back_by_a_restart() -> None:
    """The radio refuses an earlier time, but at start it takes its newest contact time plus a
    second (BaseChatMesh.cpp:60-70). The session takes the radio's messages, restarts it and
    ends at once; the next connect moves the clock forward to the host's."""
    now = START_TIME + 100
    radio = EmulatedRadio(clock=now + AHEAD_S, contacts=[ALICE])  # changed at START_TIME - 60
    radio.queue_channel_message(0, "Carol: hi", START_TIME, push=False)

    async def main() -> None:
        events: asyncio.Queue[RadioEvent] = asyncio.Queue()
        session = CompanionSession(
            radio, events, wall_clock=lambda: now, command_timeout_s=0.3, flush_settle_s=0.01
        )
        session.may_restart = lambda: True
        with pytest.raises(RadioRestartedError, match=f"set its clock back by {AHEAD_S} s"):
            await session.start()
        assert not radio.opened  # closed before its owner does: a USB radio keeps its name
        await session.close()
        assert radio.received[-1] == bytes([Command.REBOOT]) + b"reboot"
        assert radio.queue == []  # taken before the restart
        assert radio.clock == START_TIME - 59
        assert await connect(radio, now) == (None, 0)

    asyncio.run(main())
    assert radio.clock == now
    assert radio.reboots == 1


@pytest.mark.parametrize(
    ("ahead", "changed", "allowed", "reason"),
    [
        (AHEAD_S, START_TIME - 60, False, "once no message is being delivered, at most once a day"),
        (3601, START_TIME - 60, True, "more than an hour"),
        # beside the jumps of MeshCore's nRF52 clock, or more of them than seen in the field
        (round(session_module.CLOCK_JUMP_S) + 700, START_TIME - 60, True, "more than an hour"),
        (round(9 * session_module.CLOCK_JUMP_S), START_TIME - 60, True, "more than an hour"),
        (AHEAD_S, None, True, "without contacts a restart does not set it back"),
        (60, START_TIME - 60, True, None),  # a minute: not worth a word
    ],
    ids=[
        "not-now",
        "more-than-an-hour",
        "beside-a-jump",
        "nine-jumps",
        "no-contacts",
        "a-minute",
    ],
)
def test_a_radio_clock_ahead_stays_when_a_restart_would_not_set_it_back(
    caplog: pytest.LogCaptureFixture,
    ahead: int,
    changed: int | None,
    allowed: bool,
    reason: str | None,
) -> None:
    caplog.set_level(logging.WARNING)
    now = START_TIME + 100
    contacts = [] if changed is None else [replace(ALICE, last_modified=changed)]
    radio = EmulatedRadio(clock=now + ahead, contacts=contacts)
    assert asyncio.run(connect(radio, now, lambda: allowed)) == (None, ahead)
    assert radio.reboots == 0
    warnings = [r.getMessage() for r in caplog.records if r.getMessage().startswith("radio clock")]
    if reason is None:
        assert warnings == []
    else:
        (warning,) = warnings
        assert f"{ahead} s ahead of the host's and not set back ({reason}" in warning


def test_contact_times_the_clock_stamped_ahead_are_set_back_before_the_restart() -> None:
    """The radio stamps a contact with its own clock at every advert and message it takes
    (BaseChatMesh.cpp:198, 240, 294), so a clock ahead stamps contact times ahead, and a restart
    starts the clock at the newest (MeshCore #3050). Those times go back by as much as the clock
    is ahead first; the rest of each record is written as read."""
    now = START_TIME + 100
    stamped = now - 10 + AHEAD_S  # ten seconds ago, by the radio's clock
    radio = EmulatedRadio(
        clock=now + AHEAD_S, contacts=[replace(ALICE, last_modified=stamped), BOB]
    )
    before = radio.contacts[0].record()

    async def main() -> None:
        ended, offset = await connect(radio, now)
        assert isinstance(ended, RadioRestartedError)
        assert offset == AHEAD_S
        assert radio.clock == now - 9  # the newest contact time plus a second: behind
        assert await connect(radio, now + 5) == (None, 0)

    asyncio.run(main())
    (written,) = [p for p in radio.received if p[0] == Command.ADD_UPDATE_CONTACT]
    assert written == bytes([Command.ADD_UPDATE_CONTACT]) + before[1:144] + (now - 10).to_bytes(
        4, "little"
    )
    assert radio.received.index(written) < radio.received.index(bytes([Command.REBOOT]) + b"reboot")
    assert [c.last_modified for c in radio.contacts] == [now - 10, BOB.last_modified]
    assert radio.reboots == 1


def test_the_clock_a_restart_starts_at_a_time_written_back_is_set_forward_at_once() -> None:
    """A contact stamped this very second: the time written back leaves the clock the restart
    starts at it, plus a second, more than CLOCK_SET_THRESHOLD_S behind, so the next connect,
    however soon, sets it forward (a firmware test once found it 2 s behind and left there)."""
    now = START_TIME + 100
    stamped = replace(ALICE, last_modified=now + AHEAD_S)
    radio = EmulatedRadio(clock=now + AHEAD_S, contacts=[stamped])

    async def main() -> None:
        ended, _ = await connect(radio, now)
        assert isinstance(ended, RadioRestartedError)
        assert await connect(radio, now) == (None, 0)

    asyncio.run(main())
    assert radio.clock == now


def test_a_contact_time_that_is_not_set_back_keeps_the_radio_from_its_restart(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    now = START_TIME + 100
    radio = EmulatedRadio(
        clock=now + AHEAD_S,
        contacts=[replace(ALICE, last_modified=now + AHEAD_S - 10)],
        errors={Command.ADD_UPDATE_CONTACT: 2},
    )
    assert asyncio.run(connect(radio, now)) == (None, AHEAD_S)
    assert radio.reboots == 0
    warnings = [r.getMessage() for r in caplog.records if r.getMessage().startswith("radio clock")]
    (warning,) = warnings
    assert "not set back (a contact time ahead was not set back: set a contact time" in warning


@pytest.mark.parametrize("jumps", [1, 3, 8])
def test_a_radio_clock_ahead_by_jumps_of_meshcores_nrf52_clock_is_set_back(
    caplog: pytest.LogCaptureFixture, jumps: int
) -> None:
    """On nRF52 without a clock chip MeshCore's clock jumps 100,663.296 s ahead every 48.5 days
    of uptime (MeshCore #3565). Whole jumps are no wrong host clock, so the restart's hour does
    not hold: the sooner the clock is back, the fewer nodes keep its times ahead. The contact
    times it stamped since go back first."""
    caplog.set_level(logging.WARNING)
    now = START_TIME + 100
    ahead = round(jumps * session_module.CLOCK_JUMP_S) + 45  # it was 45 s ahead before
    contacts = [replace(ALICE, last_modified=now + ahead - 30), BOB]  # BOB: before the jump
    radio = EmulatedRadio(clock=now + ahead, contacts=contacts)

    async def main() -> None:
        ended, offset = await connect(radio, now)
        assert isinstance(ended, RadioRestartedError)
        assert offset == ahead
        assert radio.clock == now - 29
        assert await connect(radio, now + 5) == (None, 0)

    asyncio.run(main())
    assert radio.clock == now + 5
    assert radio.reboots == 1
    warnings = [r.getMessage() for r in caplog.records if r.getMessage().startswith("radio clock")]
    assert f"{ahead} s ahead of the host's, {jumps} times the jump MeshCore's clock" in warnings[0]
    assert warnings[1].endswith("restarting the radio to set it back")


DAY_S = 86_400


@pytest.mark.parametrize(
    ("now", "unchanged_s", "max_days", "refused"),
    [
        (START_TIME + 100, 40 * DAY_S, 30, "more than set_clock_max_days = 30"),
        # the next connect may come later than a few seconds after the restart
        (START_TIME + 100, 30 * DAY_S - 600, 30, "more than set_clock_max_days = 30"),
        (START_TIME + 100, 29 * DAY_S, 30, None),
        (START_TIME + 100, 40 * DAY_S, 60, None),
        (START_TIME + 100, 40 * DAY_S, 0, None),  # no limit
        (RELEASED_AFTER - DAY_S, 1000, 30, "before this release: it is wrong"),
        # wrong now, though a connect an hour later would find it after the release
        (RELEASED_AFTER - 600, 1000, 30, "before this release: it is wrong"),
        # the newest contact time is in the hour after the release: the time a restart sets is
        # after it, the limit holds
        (RELEASED_AFTER + 1800 + 40 * DAY_S, 40 * DAY_S, 30, "more than set_clock_max_days = 30"),
    ],
    ids=[
        "unchanged-40-days",
        "within-the-hour-of-the-limit",
        "unchanged-29-days",
        "unchanged-40-days-60-allowed",
        "unchanged-40-days-no-limit",
        "host-before-the-release",
        "host-in-the-hour-before-the-release",
        "unchanged-40-days-since-the-hour-after-the-release",
    ],
)
def test_the_radio_is_restarted_only_when_the_next_connect_can_move_its_clock_forward(
    caplog: pytest.LogCaptureFixture,
    now: int,
    unchanged_s: int,
    max_days: int,
    refused: str | None,
) -> None:
    """A restart starts the clock at the newest contact time plus a second (BaseChatMesh.cpp:
    60-70), and the next connect moves it forward only by a plausible step. A restart from which
    no step would be taken leaves a radio minutes ahead days behind (#86)."""
    caplog.set_level(logging.WARNING)
    radio = EmulatedRadio(
        clock=now + AHEAD_S, contacts=[replace(ALICE, last_modified=now - unchanged_s)]
    )

    async def main() -> None:
        ended, offset = await connect(radio, now, max_days=max_days)
        assert (isinstance(ended, RadioRestartedError), offset) == (refused is None, AHEAD_S)
        later = await connect(radio, now + 10, max_days=max_days)
        assert later == (None, 0 if refused is None else AHEAD_S - 10)

    asyncio.run(main())
    assert radio.reboots == (1 if refused is None else 0)
    warnings = [r.getMessage() for r in caplog.records if r.getMessage().startswith("radio clock")]
    if refused is None:
        assert radio.clock == now + 10
        assert not [w for w in warnings if "behind the host's" in w]
    else:
        assert radio.clock == now + AHEAD_S
        assert len(warnings) == 2  # one at each connect
        for warning in warnings:
            assert "not set back (a restart would leave it at its newest contact time" in warning
            assert refused in warning


def test_the_heartbeat_restarts_the_radio_once_the_bridge_allows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A message being delivered at connect: the restart waits for a heartbeat after it."""
    monkeypatch.setattr(session_module, "HEARTBEAT_INTERVAL_S", 0.05)
    now = START_TIME + 100
    radio = EmulatedRadio(clock=now + AHEAD_S, contacts=[ALICE])
    allowed = False

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        nonlocal allowed
        session.may_restart = lambda: allowed
        await session.start()
        assert radio.reboots == 0
        allowed = True
        with pytest.raises(RadioRestartedError):
            await asyncio.wait_for(session.wait_closed(), 2)
        assert radio.reboots == 1

    run(radio, scenario, now=now)


def test_a_radio_clock_behind_is_moved_forward_at_the_heartbeat() -> None:
    """Not only at connect: a radio clock that runs slow falls behind while connected."""
    radio = EmulatedRadio(clock=START_TIME + 100)

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.clock -= 2  # within the reading's resolution
        await session.read_status()
        assert radio.clock == START_TIME + 98
        radio.clock -= 30
        await session.read_status()
        assert (radio.clock, session.clock_offset_s) == (START_TIME + 100, 0)

    run(radio, scenario, now=START_TIME + 100)


def test_the_release_date_floor_is_a_past_date() -> None:
    """A floor after today would refuse every host clock (docs/development.md, Release)."""
    assert time.time() >= RELEASED_AFTER
    assert RELEASED_AFTER % 86_400 == 0  # midnight UTC of a release's date


def test_the_release_date_floor_is_not_older_than_the_last_release() -> None:
    """docs/development.md, Release: the first version written after a release, a pre-release
    too, and so every candidate, raises the floor to the date of that release. So it is never
    older than the newest release in the changelog that is not this version's, final releases
    counted: a candidate and its release ship the same floor, whose date may then be the
    candidate's predecessor's."""
    changelog = (Path(__file__).resolve().parents[1] / "CHANGELOG.md").read_text(encoding="utf-8")
    dated = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - (\d{4}-\d{2}-\d{2})$", changelog, re.MULTILINE)
    last = next(day for version, day in dated if version != __version__)
    assert calendar.timegm(time.strptime(last, "%Y-%m-%d")) <= RELEASED_AFTER, last


def test_the_clock_offset_follows_the_heartbeat() -> None:
    """Read at every heartbeat; a change within the reading's resolution is not one."""
    radio = EmulatedRadio(clock=START_TIME + 100)

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        assert session.clock_offset_s == 0  # written at connect
        radio.clock += 2
        await session.read_status()
        assert session.clock_offset_s == 0
        radio.clock += 40  # drifted, or another client wrote it
        await session.read_status()
        assert session.clock_offset_s == 42

    run(radio, scenario, now=START_TIME + 200)


def test_queued_messages_are_drained_at_start_in_both_layouts() -> None:
    radio = EmulatedRadio(contacts=[ALICE])
    radio.queue_direct_message(ALICE.public_key[:6], "early", START_TIME, v3=False, push=False)
    radio.queue_channel_message(0, "Carol: hi", START_TIME + 1, push=False)

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        first, second = queued(events)
        assert isinstance(first, MessageReceived)
        assert isinstance(second, MessageReceived)
        assert (first.message.kind, first.message.text) == (MessageKind.CONTACT, "early")
        assert (second.message.kind, second.message.channel_index) == (MessageKind.CHANNEL, 0)

    run(radio, scenario)


def test_channel_data_and_undecodable_messages_are_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    radio = EmulatedRadio(contacts=[ALICE])
    radio.queue_direct_message(ALICE.public_key[:6], "first", START_TIME, push=False)
    radio.queue_direct_message(ALICE.public_key[:6], "?", START_TIME, text_type=9, push=False)
    radio.queue.append(bytes([Response.CHANNEL_DATA_RECV]) + bytes(12))  # binary, not a text
    radio.queue_direct_message(ALICE.public_key[:6], "last", START_TIME + 1, push=False)

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        fetched = queued(events)
        texts = [event.message.text for event in fetched if isinstance(event, MessageReceived)]
        assert texts == ["first", "last"]  # the batch goes on after both
        assert not session.closed

    caplog.set_level(logging.WARNING)
    run(radio, scenario)
    warnings = [record.getMessage() for record in caplog.records]
    assert len(warnings) == 1  # channel data is skipped quietly: it is no text message
    assert "undecodable message skipped: message frame 0x10" in warnings[0]


def test_messages_fetched_before_a_sync_error_are_still_delivered() -> None:
    """The radio has handed them over; they must not be lost with the batch."""
    radio = EmulatedRadio(contacts=[ALICE])
    radio.queue_direct_message(ALICE.public_key[:6], "kept", START_TIME, push=False)
    radio.queue.append(bytes([Response.ERR, 4]))  # the next sync is answered with an error

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        with pytest.raises(CommandFailedError, match="sync: bad_state"):
            await session.start()
        (event,) = queued(events)
        assert isinstance(event, MessageReceived)
        assert event.message.text == "kept"

    run(radio, scenario)


def test_message_waiting_push_triggers_a_sync() -> None:
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.queue_direct_message(ALICE.public_key[:6], "status", START_TIME + 50)
        event = await next_event(events)
        assert isinstance(event, MessageReceived)
        assert event.message.text == "status"
        assert event.message.sender_prefix == ALICE.public_key[:6].hex()

    run(radio, scenario)


def test_periodic_sync_fetches_a_message_whose_push_was_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session_module, "SYNC_INTERVAL_S", 0.05)
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.queue_direct_message(ALICE.public_key[:6], "unannounced", START_TIME + 50, push=False)
        event = await next_event(events)
        assert isinstance(event, MessageReceived)
        assert event.message.text == "unannounced"

    run(radio, scenario)


def test_send_text_returns_the_expected_ack_and_the_confirmation_arrives_as_event() -> None:
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        sent = await session.send_text(ALICE.public_key[:6], "Gate open", START_TIME + 100, 0)
        assert sent.flood
        assert sent.expected_ack == codec.expected_ack(START_TIME + 100, 0, "Gate open", SELF_KEY)
        event = await next_event(events)
        assert event == AckReceived(sent.expected_ack, 1500)

    run(radio, scenario)


def test_radio_errors_become_command_failures() -> None:
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.errors[Command.SEND_TXT_MSG] = 3
        with pytest.raises(CommandFailedError, match="table_full"):
            await session.send_text(ALICE.public_key[:6], "x", START_TIME, 0)
        with pytest.raises(CommandFailedError, match="not_found"):
            await session.send_text(bytes.fromhex("c3" * 6), "x", START_TIME, 0)
        radio.errors[Command.RESET_PATH] = 2  # a command otherwise answered with OK
        with pytest.raises(CommandFailedError, match="reset path: not_found"):
            await session.reset_path(ALICE.public_key)
        assert not session.closed  # an error answer is not a broken connection

    run(radio, scenario)


def test_pushes_inside_the_contacts_stream_are_still_handled() -> None:
    radio = EmulatedRadio(contacts=[ALICE, BOB])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.emit(bytes([Response.CONTACTS_START, 2, 0, 0, 0]))  # a stale frame from before
        radio.emit(bytes([Push.LOG_RX_DATA, 0x1F, 0x9F]) + b"\x0d\x00")
        await session.refresh_contacts()
        event = await next_event(events)
        assert isinstance(event, PacketLogged)
        assert (event.rx.snr_db, event.rx.rssi_dbm) == (7.75, -97)
        assert len(session.contact_records) == 2

    run(radio, scenario)


def test_noise_and_unexpected_frames_do_not_confuse_commands() -> None:
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.emit_raw(b"debug text\r\n")
        radio.emit(bytes([0x09]) + bytes(4))  # a CURR_TIME nobody asked for
        radio.emit(bytes([Push.SEND_CONFIRMED, 1]))  # a push too short to decode
        battery = await session.get_battery()
        assert battery.millivolts == 4012
        assert not session.closed

    run(radio, scenario)


def test_the_boot_line_of_an_esp32_radio_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    """#180: a radio behind a USB-UART bridge passes its ROM's boot line to the port after a
    reset; a radio in its download mode runs no firmware until it is restarted."""
    caplog.set_level(logging.WARNING, logger=session_module.log.name)
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.emit_raw(ESP32_BOOT)
        await session.get_battery()  # the bytes before its answer are read
        assert not session.download_mode
        radio.emit_raw(ESP32_DOWNLOAD)
        await session.get_battery()
        assert session.download_mode  # the bridge's finding (ADR 0040)

    run(radio, scenario)
    logged = [
        (r.levelno, r.getMessage()) for r in caplog.records if r.name == session_module.log.name
    ]
    download = (
        "radio: it restarted into its download mode (DOWNLOAD_BOOT, reset reason POWERON_RESET) "
        "and waits for a firmware upload: press its reset button, or switch it off and on, "
        "without holding its BOOT button"
    )
    assert logged == [
        (logging.WARNING, "radio: it restarted (reset reason POWERON_RESET)"),
        (logging.ERROR, download),
    ]


def test_silence_times_out_and_closes_the_session() -> None:
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.silent.add(Command.GET_BATT_AND_STORAGE)
        with pytest.raises(RadioError, match="no answer"):
            await session.get_battery()
        assert session.closed
        with pytest.raises(RadioError, match="no answer"):
            await session.wait_closed()
        with pytest.raises(RadioError, match="closed"):
            await session.get_battery()

    run(radio, scenario)


def test_unplugging_ends_the_session_with_an_error() -> None:
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.disconnect()
        with pytest.raises(RadioError, match="unplugged"):
            await asyncio.wait_for(session.wait_closed(), 2)

    run(radio, scenario)


def test_battery_heartbeat_notices_a_radio_that_went_silent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A radio that hangs, or a TCP link that died quietly, raises no error: only an unanswered
    command shows it."""
    monkeypatch.setattr(session_module, "HEARTBEAT_INTERVAL_S", 0.05)
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.silent.add(Command.GET_BATT_AND_STORAGE)
        with pytest.raises(RadioError, match="no answer"):
            await asyncio.wait_for(session.wait_closed(), 2)

    run(radio, scenario)


def test_a_failed_write_ends_the_session() -> None:
    radio = EmulatedRadio()

    async def unplugged(data: bytes) -> None:
        raise ConnectionError("emulated radio: unplugged")

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.write = unplugged  # type: ignore[method-assign]
        with pytest.raises(RadioError, match="write failed: emulated radio: unplugged"):
            await session.get_battery()
        assert session.closed
        with pytest.raises(RadioError, match="write failed"):
            await session.wait_closed()

    run(radio, scenario)


def test_advert_marks_contacts_for_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_module, "CONTACTS_REFRESH_DELAY_S", 0.0)
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.contacts.append(BOB)
        radio.emit(bytes([Push.ADVERT]) + BOB.public_key)
        for _attempt in range(100):
            if BOB.public_key.hex() in session.contact_records:
                break
            await asyncio.sleep(0.01)
        assert BOB.public_key.hex() in session.contact_records
        assert session.contacts.resolve(BOB.public_key[:6].hex())[0].name == "Bob"

    run(radio, scenario)


def test_full_contact_table_push_rereads_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_module, "CONTACTS_REFRESH_DELAY_S", 0.0)
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        reads = radio.commands().count(Command.GET_CONTACTS)
        radio.emit(bytes([Push.CONTACTS_FULL]))
        for _attempt in range(100):
            if radio.commands().count(Command.GET_CONTACTS) > reads:
                break
            await asyncio.sleep(0.01)
        assert radio.commands().count(Command.GET_CONTACTS) == reads + 1

    run(radio, scenario)


UNKNOWN_AUTOADD: set[int] = {Command.GET_AUTOADD_CONFIG}  # older firmware: unknown command


@pytest.mark.parametrize(
    ("radio", "warning"),
    [
        (EmulatedRadio(manual_add=False), "adds every new contact automatically"),
        (EmulatedRadio(manual_add=False, unknown=UNKNOWN_AUTOADD), "adds every new contact"),
        (EmulatedRadio(autoadd_config=0x02), "adds new contacts of type chat automatically"),
        (EmulatedRadio(autoadd_config=0x1C), "of type repeater, room, sensor automatically"),
        (EmulatedRadio(autoadd_config=0x41), "of type 0x40 automatically"),
    ],
    ids=["all", "all-older-firmware", "chat-in-manual-mode", "other-types", "unknown-type"],
)
def test_automatic_contact_adding_is_warned_about(
    caplog: pytest.LogCaptureFixture, radio: EmulatedRadio, warning: str
) -> None:
    """The radio passes on direct messages from contacts of every type (BaseChatMesh.cpp)."""
    caplog.set_level(logging.WARNING)
    run(radio, start_only)
    assert warning in caplog.text


@pytest.mark.parametrize(
    "radio",
    [EmulatedRadio(), EmulatedRadio(autoadd_config=0x01), EmulatedRadio(unknown=UNKNOWN_AUTOADD)],
    ids=["no-types", "overwrite-without-types", "older-firmware"],
)
def test_manual_adding_without_automatic_types_is_quiet(
    caplog: pytest.LogCaptureFixture, radio: EmulatedRadio
) -> None:
    caplog.set_level(logging.WARNING)
    run(radio, start_only)
    assert "ADR 0009" not in caplog.text


def test_firmware_without_auto_add_settings_still_starts() -> None:
    radio = EmulatedRadio(unknown=UNKNOWN_AUTOADD)

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        assert session.autoadd is None

    run(radio, scenario)


def test_firmware_without_the_hop_limit_still_starts() -> None:
    """Firmware 1.12 and 1.13 answer the auto-add query without the hop limit."""
    radio = EmulatedRadio(autoadd_config=0x02, autoadd_hops=None)

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        assert session.autoadd == codec.AutoAddConfig(flags=0x02, max_hops=None)

    run(radio, scenario)


@pytest.mark.parametrize(
    ("radio", "reads_the_table"),
    [
        (EmulatedRadio(contacts=[ALICE]), False),
        (EmulatedRadio(contacts=[ALICE], unknown=UNKNOWN_AUTOADD), True),
    ],
    ids=["firmware-1.12-and-newer", "firmware-1.11-and-older"],
)
def test_a_strangers_advert_reads_the_table_only_on_firmware_that_also_announces_contacts_so(
    monkeypatch: pytest.MonkeyPatch, radio: EmulatedRadio, reads_the_table: bool
) -> None:
    """NEW_ADVERT is a node the radio did not add; only firmware without the auto-add settings
    (1.11 and older) also announces a contact it has just added that way (SEC-011): a flood of
    invented keys must not keep the radio listing its table."""
    monkeypatch.setattr(session_module, "CONTACTS_REFRESH_DELAY_S", 0.0)
    stranger = bytes.fromhex("d4" * 32)

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        before = radio.commands().count(Command.GET_CONTACTS)
        for _ in range(5):
            radio.emit(bytes([Push.NEW_ADVERT]) + stranger + bytes(115))
        radio.queue_direct_message(ALICE.public_key[:6], "after the adverts", START_TIME + 50)
        while not isinstance(await next_event(events), MessageReceived):
            pass
        assert (radio.commands().count(Command.GET_CONTACTS) > before) is reads_the_table

    run(radio, scenario)


def test_every_key_the_radio_reports_is_passed_on() -> None:
    """Keys from table reads and from the pushes that carry one (advert, new advert, path,
    overwrite) reach the callback before any later frame, marked whether the radio holds or held
    the contact: a new advert is from a node it did not add (ADR 0009)."""
    radio = EmulatedRadio(contacts=[ALICE, BOB])
    carol, dave, erin = (bytes.fromhex(b * 32) for b in ("c3", "d4", "e5"))

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        keys: list[tuple[str, bool]] = []
        session.on_contact_key = lambda key, held: keys.append((key[:4], held))
        await session.start()
        assert keys == [("a1a1", True), ("b2b2", True)]  # the table read at connect
        radio.emit(bytes([Push.ADVERT]) + carol)
        radio.emit(bytes([Push.NEW_ADVERT]) + dave + bytes(115))
        radio.emit(bytes([Push.PATH_UPDATED]) + erin)
        radio.overwrite(BOB)
        radio.queue_direct_message(ALICE.public_key[:6], "after the pushes", START_TIME + 50)
        event = await next_event(events)
        assert isinstance(event, MessageReceived)
        assert keys[2:6] == [("c3c3", True), ("d4d4", False), ("e5e5", True), ("b2b2", True)]

    run(radio, scenario)


def test_a_read_in_progress_serves_a_request_for_a_newer_one() -> None:
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        reads = radio.commands().count(Command.GET_CONTACTS)
        mark = session.contacts_read_at
        running = asyncio.create_task(session.refresh_contacts())
        await asyncio.sleep(0)  # it holds the command lock and has sent its request
        await session.refresh_contacts(newer_than=mark)  # waits for it instead of reading
        await running
        assert radio.commands().count(Command.GET_CONTACTS) == reads + 1
        await session.refresh_contacts(newer_than=session.contacts_read_at)  # none newer yet
        assert radio.commands().count(Command.GET_CONTACTS) == reads + 2

    run(radio, scenario)


def test_messages_fetched_at_connect_are_marked() -> None:
    """They may have arrived while no session watched the contact table (ADR 0009)."""
    radio = EmulatedRadio(contacts=[ALICE])
    radio.queue_direct_message(ALICE.public_key[:6], "waited", START_TIME + 10, push=False)

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.queue_direct_message(ALICE.public_key[:6], "live", START_TIME + 50)
        fetched = [await next_event(events) for _ in range(2)]
        assert [
            (event.message.text, event.at_connect)
            for event in fetched
            if isinstance(event, MessageReceived)
        ] == [("waited", True), ("live", False)]

    run(radio, scenario)


def test_messages_name_their_session_and_when_they_were_fetched() -> None:
    """The bridge judges a command on the table of the session that fetched it, and reads that
    table again only if no read started after the fetch."""
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.queue_direct_message(ALICE.public_key[:6], "status", START_TIME + 50)
        event = await next_event(events)
        assert isinstance(event, MessageReceived)
        assert event.session is session
        assert session.contacts_read_at < event.fetched_at
        await session.refresh_contacts()
        assert session.contacts_read_at > event.fetched_at

    run(radio, scenario)


def test_cancelled_command_leaves_no_task_behind() -> None:
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        await asyncio.sleep(0)
        before = asyncio.all_tasks()
        radio.silent.add(Command.GET_BATT_AND_STORAGE)
        waiting = asyncio.create_task(session.get_battery())
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        await asyncio.sleep(0)
        assert asyncio.all_tasks() - before == set()  # its waits for the answer were cancelled

    run(radio, scenario, timeout_s=5)


def test_channel_send_and_path_reset() -> None:
    radio = EmulatedRadio(contacts=[replace(BOB, out_path=b"\x07\x08")])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        before = session.contact_records
        await session.send_channel_text(0, "hello all", START_TIME + 1)
        await session.reset_path(BOB.public_key)
        assert radio.channel_texts == [(0, "hello all", START_TIME + 1)]
        assert radio.path_resets == [BOB.public_key]
        # the radio pushes nothing: the cached record is patched as the radio patched its own
        record = session.contact_records[BOB.public_key.hex()]
        assert (record.path_known, record.out_path, record.raw[34]) == (False, b"", 0xFF)
        assert record.raw[35:37] == b"\x07\x08"  # the path bytes stay, as in the radio
        assert before[BOB.public_key.hex()].path_known  # a table reported keeps its record
        assert queued(events, (PathReset,)) == [PathReset(BOB.public_key)]
        assert not session.contacts_outdated  # no re-read for it

    run(radio, scenario)


# --- the clear of an old advert position (ADR 0035) ----------------------------------------------

SHARED = replace(
    BOB, latitude_e6=53_550_000, longitude_e6=9_990_000, out_path=b"\x07\x08", flags=0x01
)


def test_a_clear_reads_the_record_and_writes_it_back_without_its_position() -> None:
    radio = EmulatedRadio(contacts=[SHARED])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        radio.received.clear()
        result = await session.clear_position(SHARED.public_key, SHARED.last_advert)
        assert result == PositionCleared("cleared")
        assert radio.commands() == [Command.GET_CONTACT_BY_KEY, Command.ADD_UPDATE_CONTACT]
        record = radio.contacts[0]
        assert (record.latitude_e6, record.longitude_e6) == (0, 0)
        assert record.last_modified == radio.clock  # the radio stamped the change
        assert (record.name, record.flags, record.out_path, record.last_advert) == (
            "Bob",
            0x01,
            b"\x07\x08",
            SHARED.last_advert,
        )
        assert session.contacts_outdated  # the table read that shows it follows

    run(radio, scenario)


@pytest.mark.parametrize(
    ("held", "result"),
    [
        (None, "gone"),  # removed meanwhile: ERR not_found
        (replace(SHARED, latitude_e6=0, longitude_e6=0), "changed"),
        (replace(SHARED, last_advert=SHARED.last_advert + 60), "changed"),  # a newer advert
    ],
    ids=["gone", "no-position", "newer-advert"],
)
def test_a_clear_writes_nothing_once_the_record_changed(
    held: EmulatedContact | None, result: str
) -> None:
    radio = EmulatedRadio(contacts=[SHARED])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        radio.contacts = [held] if held is not None else []
        radio.received.clear()
        assert await session.clear_position(SHARED.public_key, SHARED.last_advert) == (
            PositionCleared(result)
        )
        assert radio.commands() == [Command.GET_CONTACT_BY_KEY]

    run(radio, scenario)


def test_a_clear_is_withdrawn_after_a_push_for_the_contact() -> None:
    """A push for the contact after the read's answer, or less than PUSH_QUIET_S before:
    nothing is written."""
    pushed = bytes([Push.PATH_UPDATED]) + SHARED.public_key
    radio = EmulatedRadio(contacts=[SHARED], after={Command.GET_CONTACT_BY_KEY: [pushed]})

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        radio.received.clear()
        result = await session.clear_position(SHARED.public_key, SHARED.last_advert)
        assert result == PositionCleared("withdrawn")
        assert radio.commands() == [Command.GET_CONTACT_BY_KEY]
        radio.emit(bytes([Push.ADVERT]) + ALICE.public_key)  # another contact: no matter
        await asyncio.sleep(0.05)
        radio.received.clear()
        result = await session.clear_position(SHARED.public_key, SHARED.last_advert)
        assert result == PositionCleared("withdrawn")  # the path push was a moment ago
        assert radio.commands() == [Command.GET_CONTACT_BY_KEY]

    run(radio, scenario)


def test_a_push_long_ago_does_not_withdraw_a_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    radio = EmulatedRadio(contacts=[SHARED])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        radio.emit(bytes([Push.PATH_UPDATED]) + SHARED.public_key)
        await asyncio.sleep(0.05)
        monkeypatch.setattr(session_module, "PUSH_QUIET_S", 0.01)
        result = await session.clear_position(SHARED.public_key, SHARED.last_advert)
        assert result == PositionCleared("cleared")

    run(radio, scenario)


@pytest.mark.parametrize(
    ("push", "undo"),
    [
        (Push.CONTACT_DELETED, [Command.REMOVE_CONTACT]),  # the write added it again
        (Push.PATH_UPDATED, [Command.RESET_PATH]),  # the write put the older path back
        (Push.ADVERT, []),  # the caller treats that advert as not checked
    ],
    ids=["deleted", "path", "advert"],
)
def test_a_push_between_the_read_and_the_writes_answer_is_undone(
    push: int, undo: list[int]
) -> None:
    """The radio writes pushes and answers in the order it handles them: a push for the contact
    before the write's OK is a change it made between the read and the write."""
    pushed = bytes([push]) + SHARED.public_key
    radio = EmulatedRadio(contacts=[SHARED], before={Command.ADD_UPDATE_CONTACT: [pushed]})

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        radio.received.clear()
        result = await session.clear_position(SHARED.public_key, SHARED.last_advert)
        kind = {Push.CONTACT_DELETED: "deleted", Push.PATH_UPDATED: "path", Push.ADVERT: "advert"}
        assert result == PositionCleared("cleared", frozenset({kind[Push(push)]}))
        assert radio.commands() == [Command.GET_CONTACT_BY_KEY, Command.ADD_UPDATE_CONTACT, *undo]

    run(radio, scenario)


def test_no_other_command_comes_between_the_read_and_the_write() -> None:
    radio = EmulatedRadio(contacts=[SHARED, ALICE], held={Command.GET_CONTACT_BY_KEY})

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        radio.received.clear()
        clear = asyncio.create_task(session.clear_position(SHARED.public_key, SHARED.last_advert))
        await asyncio.sleep(0.02)
        reset = asyncio.create_task(session.reset_path(ALICE.public_key))
        await asyncio.sleep(0.02)
        radio.release(Command.GET_CONTACT_BY_KEY)
        await asyncio.gather(clear, reset)
        assert radio.commands() == [
            Command.GET_CONTACT_BY_KEY,
            Command.ADD_UPDATE_CONTACT,
            Command.RESET_PATH,
        ]

    run(radio, scenario)


def test_a_refused_clear_is_a_command_failure() -> None:
    radio = EmulatedRadio(contacts=[SHARED], errors={Command.ADD_UPDATE_CONTACT: 3})

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        with pytest.raises(CommandFailedError, match="table_full"):
            await session.clear_position(SHARED.public_key, SHARED.last_advert)
        assert session.contacts_outdated
        radio.errors[Command.GET_CONTACT_BY_KEY] = 1
        with pytest.raises(CommandFailedError, match="unsupported_cmd"):
            await session.clear_position(SHARED.public_key, SHARED.last_advert)

    run(radio, scenario)


@pytest.mark.parametrize("same_write", [False, True], ids=["later", "with-sent"])
def test_a_telemetry_request_and_its_answer_in_frame_order(same_write: bool) -> None:
    """SENT carries the route and the estimate; the answer is a push, numbered after it, also
    when the radio writes both together, before the caller resumes."""
    remote = RemoteCompanion(same_write=same_write)
    radio = EmulatedRadio(contacts=[BOB], remotes={BOB.public_key: remote})

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        sent = await session.request_telemetry(BOB.public_key)
        assert isinstance(sent, TelemetrySent)
        assert (sent.flood, sent.timeout_ms) == (False, 500 + (6 * 410 + 250) * 3)
        answer = await asyncio.wait_for(events.get(), 1)
        while not isinstance(answer, TelemetryReceived):
            answer = await asyncio.wait_for(events.get(), 1)
        assert answer.prefix == BOB.public_key[:6]
        assert answer.data == LPP_FULL + bytes(9)
        assert answer.received_at == START_TIME + 100
        assert answer.seq > sent.seq > 0
        assert radio.received[-1] == bytes([39, 0, 0, 0]) + BOB.public_key

    run(radio, scenario)


def test_a_telemetry_request_is_withdrawn_unwritten_when_its_condition_holds() -> None:
    radio = EmulatedRadio(contacts=[BOB])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        written = len(radio.received)
        assert await session.request_telemetry(BOB.public_key, unless=lambda: True) is None
        assert len(radio.received) == written
        assert await session.request_telemetry(BOB.public_key, unless=lambda: False) is not None

    run(radio, scenario)


def test_the_condition_is_checked_once_the_request_holds_the_lock() -> None:
    """A message queued while the request waits behind another command withdraws it; one that
    went before the request had the lock does not."""
    radio = EmulatedRadio(contacts=[BOB])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        for before, after, sent in ((False, True, False), (True, False, True)):
            busy = [before]
            written = radio.commands().count(Command.SEND_TELEMETRY_REQ)

            def outbox_busy(flag: list[bool] = busy) -> bool:
                return flag[0]

            async with session._lock:  # another command holds the radio
                task = asyncio.create_task(
                    session.request_telemetry(BOB.public_key, unless=outbox_busy)
                )
                await asyncio.sleep(0.01)
                busy[0] = after
            result = await task
            assert (result is not None) is sent
            assert radio.commands().count(Command.SEND_TELEMETRY_REQ) == written + sent

    run(radio, scenario)


def test_a_table_read_counts_as_started_before_it_ends() -> None:
    """Over TCP an answer lost during a listing must be told from silence also while the
    listing still runs when the wait ends."""
    radio = EmulatedRadio(contacts=[ALICE, BOB])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        before = session.commands_sent
        seen: list[tuple[int, int]] = []
        original = session._next

        async def watched(pending: object) -> bytes:
            seen.append((session.contacts_read_started_at, session.contacts_read_at))
            return await original(pending)  # type: ignore[arg-type]

        session._next = watched  # type: ignore[method-assign]
        await session.refresh_contacts()
        started, finished = seen[0]
        assert started > before >= finished  # started, not yet finished
        assert session.contacts_read_at == session.contacts_read_started_at == started

    run(radio, scenario)


@pytest.mark.parametrize(
    ("error", "reason"), [(1, "unsupported_cmd"), (2, "not_found"), (3, "table_full")]
)
def test_a_refused_telemetry_request_names_its_reason(error: int, reason: str) -> None:
    radio = EmulatedRadio(contacts=[BOB], errors={Command.SEND_TELEMETRY_REQ: error})

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        with pytest.raises(CommandFailedError) as failure:
            await session.request_telemetry(BOB.public_key)
        assert failure.value.reason == reason
        assert not session.closed

    run(radio, scenario)


def test_the_self_advert_is_the_code_alone_and_ok_is_true() -> None:
    """SEND_SELF_ADVERT without its flood byte (ADR 0033): the radio gets 7 and nothing else."""
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        written = len(radio.received)
        assert await session.send_self_advert() is True
        assert radio.received[written:] == [bytes([Command.SEND_SELF_ADVERT])]
        assert radio.adverts == [b"\x07"]

    run(radio, scenario)


@pytest.mark.parametrize(
    ("refusal", "reason"),
    [({"errors": {Command.SEND_SELF_ADVERT: 3}}, "table_full"), ({"disabled": {7}}, "disabled")],
)
def test_the_radios_refusal_of_the_advert_raises_its_name(
    refusal: dict[str, Any], reason: str
) -> None:
    """ERR 3: no packet buffer free (Mesh.cpp:407-410); the session stays up."""
    radio = EmulatedRadio(**refusal)

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        with pytest.raises(CommandFailedError) as failure:
            await session.send_self_advert()
        assert failure.value.reason == reason
        assert not session.closed

    run(radio, scenario)


def test_unless_withdraws_the_advert_before_the_write() -> None:
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        written = len(radio.received)
        assert await session.send_self_advert(unless=lambda: True) is False
        assert radio.received[written:] == []
        assert await session.send_self_advert(unless=lambda: False) is True
        assert radio.commands()[written:] == [Command.SEND_SELF_ADVERT]

    run(radio, scenario)


def test_an_advert_after_the_session_closed_is_not_sent() -> None:
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        await session.close()
        with pytest.raises(NotSentError):
            await session.send_self_advert()
        assert Command.SEND_SELF_ADVERT not in radio.commands()

    run(radio, scenario)


def test_the_clock_offset_is_read_afresh() -> None:
    """One GET_DEVICE_TIME now, not the offset of the last heartbeat (ADR 0033); the offset kept
    for the state follows it as at the heartbeat."""
    radio = EmulatedRadio()
    now = START_TIME + 100

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        assert session.clock_offset_s == 0  # written forward at connect
        radio.clock = now + 120  # it jumped, or another client wrote it
        written = len(radio.received)
        assert await session.read_clock_offset() == 120
        assert radio.commands()[written:] == [Command.GET_DEVICE_TIME]
        assert session.clock_offset_s == 120
        radio.clock = now - 5  # behind: read, never set here
        assert await session.read_clock_offset() == -5
        assert radio.commands()[written:] == [Command.GET_DEVICE_TIME] * 2

    run(radio, scenario, now=now)


def test_the_emulated_radio_answers_the_advert_and_keeps_each_frame() -> None:
    """Every command 7 is kept, the flood byte too, so that a test sees what the gateway wrote;
    a held answer comes when the test releases it."""
    radio = EmulatedRadio(held={Command.SEND_SELF_ADVERT})

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        sending = asyncio.create_task(session.send_self_advert())
        await asyncio.sleep(0.05)
        assert not sending.done()
        radio.release(Command.SEND_SELF_ADVERT)
        assert await sending is True
        await radio.write(encode_frame(bytes([Command.SEND_SELF_ADVERT, 1])))  # as an app floods
        assert radio.adverts == [b"\x07", b"\x07\x01"]

    run(radio, scenario)


def test_an_answer_pushed_before_sent_is_numbered_before_it() -> None:
    """The previous request's answer, read before the new request's SENT (its tag was still the
    radio's), comes out with a lower number."""
    radio = EmulatedRadio(contacts=[BOB])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.emit(telemetry_push(BOB.public_key, LPP_FULL))
        sent = await session.request_telemetry(BOB.public_key)
        assert sent is not None
        (answer,) = queued(events, (TelemetryReceived,))
        assert isinstance(answer, TelemetryReceived)
        assert answer.seq < sent.seq

    run(radio, scenario)


def test_path_updates_are_reported_and_mark_the_table() -> None:
    radio = EmulatedRadio(contacts=[BOB])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.emit(bytes([Push.PATH_UPDATED]) + BOB.public_key)
        event = await asyncio.wait_for(events.get(), 1)
        while not isinstance(event, PathChanged):
            event = await asyncio.wait_for(events.get(), 1)
        assert event == PathChanged(BOB.public_key)
        assert session.contacts_outdated

    run(radio, scenario)


def test_the_radio_settings_as_modulation() -> None:
    radio = EmulatedRadio(spreading_factor=11, coding_rate=5)

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        info = await session.start()
        lora = info.lora
        assert (lora.bandwidth_hz, lora.spreading_factor, lora.coding_rate) == (62_500.0, 11, 5)
        assert lora.preamble_symbols == 16

    run(radio, scenario)


def test_firmware_before_version_9_sends_a_shorter_device_info() -> None:
    radio = EmulatedRadio()
    full = radio._device_info
    radio._device_info = lambda: full()[:80]  # type: ignore[method-assign] # no v9+/v10+ fields

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        info = await session.start()
        assert (info.device.version, info.device.path_hash_mode) == ("v1.18.0", 0)

    run(radio, scenario)


def test_malformed_answer_ends_the_start_with_a_radio_error() -> None:
    radio = EmulatedRadio()
    radio._device_info = lambda: bytes([Response.DEVICE_INFO, 14, 50])  # type: ignore[method-assign]

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        with pytest.raises(RadioError, match="device query"):
            await session.start()

    run(radio, scenario)


def test_malformed_frame_during_maintenance_ends_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session_module, "CONTACTS_REFRESH_DELAY_S", 0.01)
    carol = EmulatedContact(bytes.fromhex("c3" * 32), "Carol")
    radio = EmulatedRadio(contacts=[carol])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.contacts[0].record = lambda code=Response.CONTACT: bytes([code]) + bytes(10)  # type: ignore[method-assign]
        radio.emit(bytes([Push.ADVERT]) + carol.public_key)
        with pytest.raises(RadioError, match="malformed"):
            await asyncio.wait_for(session.wait_closed(), 2)

    run(radio, scenario)


MALFORMED_PUSH = bytes([Push.SEND_CONFIRMED])  # too short to decode


def malformed_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "malformed pushes" in r.getMessage()]


def test_malformed_pushes_are_counted_not_each_logged(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SEC-014: a radio out of step, or a client posing as one over TCP, can send them at the
    link's rate. A good push between them keeps the session."""
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(session_module, "MALFORMED_REPORT_S", 0.2)
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        for _n in range(50):
            radio.emit(MALFORMED_PUSH)
            radio.emit(bytes([Push.MSG_WAITING]))
        await asyncio.sleep(0.05)
        assert malformed_warnings(caplog) == [
            "radio: malformed pushes ignored: 1 (the last: frame 0x82 too short (1 bytes))"
        ]
        await asyncio.sleep(0.2)
        radio.emit(MALFORMED_PUSH)
        await asyncio.sleep(0.05)
        assert malformed_warnings(caplog)[1:] == [
            "radio: malformed pushes ignored: 50 (the last: frame 0x82 too short (1 bytes))"
        ]
        assert not session.closed

    run(radio, scenario)


def test_the_heartbeat_reports_the_malformed_pushes_left(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(session_module, "MALFORMED_REPORT_S", 0.1)
    monkeypatch.setattr(session_module, "HEARTBEAT_INTERVAL_S", 0.2)
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        for _n in range(3):
            radio.emit(MALFORMED_PUSH)
        await asyncio.sleep(0.5)
        assert malformed_warnings(caplog)[-1] == "radio: malformed pushes ignored: 2"

    run(radio, scenario)


def test_a_run_of_malformed_pushes_ends_the_session() -> None:
    """Out of step with the radio, or no radio: the reconnect resynchronises."""
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        for _n in range(session_module.MALFORMED_RUN - 1):
            radio.emit(MALFORMED_PUSH)
        await asyncio.sleep(0.05)
        assert not session.closed
        radio.emit(MALFORMED_PUSH)
        with pytest.raises(RadioError, match=r"20 malformed pushes in a row"):
            await asyncio.wait_for(session.wait_closed(), 2)

    run(radio, scenario)


def test_a_bug_in_the_maintenance_ends_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Else the session would look alive but never fetch a message again."""
    monkeypatch.setattr(session_module, "CONTACTS_REFRESH_DELAY_S", 0.0)
    radio = EmulatedRadio(contacts=[ALICE])

    def broken(_key: str, _held: bool) -> None:
        raise KeyError("bug")

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        session.on_contact_key = broken  # fails in the table read after the next push
        radio.emit(bytes([Push.CONTACTS_FULL]))
        with pytest.raises(RadioError, match="maintenance failed: KeyError"):
            await asyncio.wait_for(session.wait_closed(), 2)

    run(radio, scenario)


class LateBattery(EmulatedRadio):
    """Answers GET_BATT_AND_STORAGE 0.1 s late once `late` is set: during a stall of the loop."""

    late = False

    def _handle(self, p: bytes) -> None:
        if p[0] == Command.GET_BATT_AND_STORAGE and self.late:
            self.late = False
            asyncio.get_running_loop().call_later(0.1, super()._handle, p)
            return
        super()._handle(p)


def test_an_answer_that_came_while_the_loop_stalled_is_taken() -> None:
    """CODE-001, RES-009: the host holds the event loop up longer than the command timeout,
    and the answer comes meanwhile. When the loop resumes, the answer and the timeout are due
    together, and the timeout's waiter ran before the reader had handed the frame on: the
    session ended although the answer was there. Now it is taken."""
    radio = LateBattery()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.late = True
        asyncio.get_running_loop().call_later(0.05, time.sleep, 0.6)  # the timeout is 0.3 s
        assert await session.get_battery() == codec.Battery(4012, 12, 976)
        assert not session.closed
        radio.silent.add(Command.GET_BATT_AND_STORAGE)  # a radio that does not answer at all
        with pytest.raises(RadioError, match="no answer from the radio"):
            await session.get_battery()

    run(radio, scenario)


def test_close_passes_on_the_callers_cancellation() -> None:
    """A shutdown that arrives while the session closes must not be swallowed."""
    radio = EmulatedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        closer = asyncio.create_task(session.close())
        await asyncio.sleep(0)  # the closer now waits for the session's tasks
        closer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closer
        assert not radio.opened  # the transport is closed all the same

    run(radio, scenario)


def test_disabled_feature_is_a_command_failure_with_its_own_reason() -> None:
    radio = EmulatedRadio(disabled={Command.SEND_CHANNEL_TXT_MSG})

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        with pytest.raises(CommandFailedError) as caught:
            await session.send_channel_text(0, "x", START_TIME)
        assert caught.value.reason == "disabled"

    run(radio, scenario)


def test_a_serial_flush_would_misalign_the_wifi_firmware_parser() -> None:
    """Why the session sends no flush over TCP: 256 zeros are 85 empty headers plus one byte,
    so the WiFi parser reads every later header one byte off and never sees APP_START."""
    start = encode_frame(codec.app_start("x"))
    assert WifiFrameParser().feed(bytes(256) + start) == []
    assert WifiFrameParser().feed(start) == [codec.app_start("x")]


def test_tcp_session_starts_against_the_wifi_firmware_parser() -> None:
    radio = EmulatedRadio(contacts=[ALICE])

    async def main() -> None:
        events: asyncio.Queue[RadioEvent] = asyncio.Queue()
        with TcpRadioServer(radio) as server:
            transport = TcpTransport("127.0.0.1", server.port)
            session = CompanionSession(transport, events, command_timeout_s=1, set_clock=False)
            try:
                info = await asyncio.wait_for(session.start(fetch_messages=False), 5)
            finally:
                await session.close()
        assert info.name == "Bridge"
        assert not radio.raw_written.startswith(b"\x00")  # no flush over TCP

    asyncio.run(main())


@pytest.mark.parametrize("at_connect", [True, False], ids=["at-connect", "at-the-heartbeat"])
def test_a_tcp_link_the_gateway_closed_for_a_restart_was_not_closed_by_the_radio(
    monkeypatch: pytest.MonkeyPatch, at_connect: bool
) -> None:
    """The session closes its transport after REBOOT, while its reader still waits: the end of
    the stream it then reads is its own close, not the radio's, which would read as another client
    that took the link and restarted the radio (core.link, #88)."""
    monkeypatch.setattr(session_module, "HEARTBEAT_INTERVAL_S", 0.05)
    now = START_TIME + 100
    radio = EmulatedRadio(clock=now + AHEAD_S, contacts=[ALICE])
    allowed = at_connect

    async def main() -> None:
        nonlocal allowed
        events: asyncio.Queue[RadioEvent] = asyncio.Queue()
        with TcpRadioServer(radio) as server:
            transport = TcpTransport("127.0.0.1", server.port)
            session = CompanionSession(transport, events, wall_clock=lambda: now)
            session.may_restart = lambda: allowed
            try:
                restart: Awaitable[object] = session.start()
                if not at_connect:
                    await asyncio.wait_for(restart, 5)
                    allowed = True  # the next heartbeat restarts it
                    restart = session.wait_closed()
                with pytest.raises(RadioRestartedError):
                    await asyncio.wait_for(restart, 5)
                await asyncio.sleep(0.1)  # the reader has seen the end of the stream
                assert session.closed_by_radio is False
            finally:
                await session.close()

    asyncio.run(main())
    assert radio.reboots == 1


def test_a_command_waiting_behind_a_dead_session_is_never_sent() -> None:
    """A command queued on the lock must not reach the radio after the session ended: the
    bridge repeats the attempt on the next session, so the radio would send the text twice."""
    radio = EmulatedRadio(contacts=[ALICE], silent={Command.RESET_PATH})

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        reset = asyncio.create_task(session.reset_path(ALICE.public_key))
        await asyncio.sleep(0)  # the reset holds the lock and waits for an answer that never comes
        send = asyncio.create_task(session.send_text(ALICE.public_key[:6], "hi", START_TIME, 0))
        results = await asyncio.gather(reset, send, return_exceptions=True)
        assert all(isinstance(r, RadioError) for r in results)
        assert "no answer from the radio" in str(results[1])  # the cause, not a bare "closed"
        assert Command.SEND_TXT_MSG not in [payload[0] for payload in radio.received]

    run(radio, scenario)


def test_table_reads_statistics_and_tuning_at_connect() -> None:
    radio = EmulatedRadio(contacts=[ALICE, BOB])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        reads = queued(events, (ContactsRead,))
        assert len(reads) == 1
        assert isinstance(reads[0], ContactsRead)
        assert reads[0].records is session.contact_records
        assert reads[0].read_at == START_TIME + 100
        assert session.tuning == codec.TuningParams(0, 1000)
        stats = session.stats
        assert stats is not None
        assert stats.battery == codec.Battery(4012, 12, 976)
        assert stats.core == codec.CoreStats(4012, 3600, 0, 0)
        assert stats.radio is not None
        assert stats.radio.noise_floor_dbm == -118
        assert stats.packets is not None
        assert stats.packets.receive_errors == 2

    run(radio, scenario)


def test_every_table_read_and_heartbeat_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_module, "HEARTBEAT_INTERVAL_S", 0.05)
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        assert len(queued(events, (StatsRead,))) == 1  # at connect
        radio.packets_received = 121
        await asyncio.sleep(0.15)
        beats = queued(events, (StatsRead,))
        assert beats
        last = beats[-1]
        assert isinstance(last, StatsRead)
        assert last.packets is not None
        assert last.packets.received == 121
        await session.refresh_contacts()
        assert len(queued(events, (ContactsRead,))) == 1

    run(radio, scenario)


def test_firmware_without_statistics_and_tuning(caplog: pytest.LogCaptureFixture) -> None:
    """Both answer ERR 1 there (MyMesh.cpp:2059-2061): the session goes on without them and
    does not ask for the statistics again."""
    radio = EmulatedRadio(stats=False, tuning=None)

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        assert session.tuning is None
        stats = await session.read_status()
        assert (stats.core, stats.radio, stats.packets) == (None, None, None)
        assert stats.battery.millivolts == 4012
        assert radio.commands().count(Command.GET_STATS) == 1
        assert len(queued(events, (StatsRead,))) == 2

    caplog.set_level(logging.INFO)
    run(radio, scenario)
    assert "radio: no statistics (firmware without GET_STATS)" in caplog.text


def test_adverts_are_reported_with_the_record_of_a_node_not_added() -> None:
    carol = EmulatedContact(
        bytes.fromhex("c3" * 32), "Carol", latitude_e6=53_550_000, longitude_e6=9_990_000
    )
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        queued(events)
        radio.advertise(ALICE)
        radio.advertise(carol)
        heard: list[AdvertHeard] = []
        while len(heard) < 2:
            event = await asyncio.wait_for(events.get(), 2)
            if isinstance(event, AdvertHeard):
                heard.append(event)
        contact, node = heard
        assert (contact.advert.public_key, contact.advert.new) == (ALICE.public_key, False)
        assert contact.advert.record is None
        assert (node.advert.new, node.received_at) == (True, START_TIME + 100)
        assert node.advert.record is not None
        assert node.advert.record.name == "Carol"
        assert node.advert.record.position == Position(53.55, 9.99)

    run(radio, scenario)


AdvertFrame = PacketLogged | AdvertHeard | PathChanged


async def adverts_so_far(
    radio: EmulatedRadio, events: asyncio.Queue[RadioEvent]
) -> list[AdvertFrame]:
    """The logs, advert pushes and path updates the radio wrote so far, in frame order: an
    acknowledgement pushed now marks the end."""
    radio.acknowledge(b"\xee" * 4)
    found: list[AdvertFrame] = []
    while not isinstance(event := await asyncio.wait_for(events.get(), 2), AckReceived):
        if isinstance(event, PacketLogged | AdvertHeard | PathChanged):
            found.append(event)
    return found


def shown(event: AdvertFrame) -> tuple[object, ...]:
    """A log as the advert in it (key, timestamp, lat/lon: None without the flag), a push as its
    kind and key."""
    if isinstance(event, PacketLogged):
        packet = parse_packet(event.rx.raw)
        advert = parse_advert(packet) if packet else None
        assert advert is not None
        key, lat, lon = advert.public_key[:2].hex(), advert.latitude_e6, advert.longitude_e6
        return "log", key, advert.timestamp, lat, lon
    if isinstance(event, AdvertHeard):
        return "new" if event.advert.new else "push", event.advert.public_key[:2].hex()
    return "path", event.public_key[:2].hex()


def records(frames: list[AdvertFrame]) -> list[codec.ContactRecord]:
    """The records that NEW_ADVERT pushes carry."""
    return [e.advert.record for e in frames if isinstance(e, AdvertHeard) and e.advert.record]


def test_logs_and_pushes_carry_their_frame_numbers() -> None:
    """An advert's log and the radio's push for it come as consecutive frames of one session: a
    contact's ADVERT, a node's NEW_ADVERT, the button's zero-hop form. A frame the radio writes
    between them (a receive delay above 0, Dispatcher.cpp:138-145) breaks the sequence."""
    carol = EmulatedContact(bytes.fromhex("c3" * 32), "Carol")
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.send_advert(ALICE)
        radio.send_advert(carol)
        radio.send_advert(ALICE, zero_hop=True)
        radio.send_advert(ALICE, between=bytes([Push.PATH_UPDATED]) + BOB.public_key)
        frames = await adverts_so_far(radio, events)
        logs = [event for event in frames if isinstance(event, PacketLogged)]
        pushes = [event for event in frames if isinstance(event, AdvertHeard)]
        assert [push.advert.new for push in pushes] == [False, True, False, False]
        assert [push.seq - log.seq for log, push in zip(logs, pushes, strict=True)] == [1, 1, 1, 2]
        assert logs[0].seq > 0
        assert {log.session_serial for log in logs} | {p.session_serial for p in pushes} == {
            session.serial
        }

    run(radio, scenario)


def test_an_emulated_advert_of_a_contact_updates_its_record_as_the_firmware_does() -> None:
    """The log, then the record: the advert's name and type, lat/lon only with the flag (also 0,
    0), its time; then ADVERT with the key. An advert that is not newer is a replay: logged, not
    taken (BaseChatMesh.cpp:133-136, 190-200)."""
    radio = EmulatedRadio(contacts=[ALICE])
    record, alice = radio.contacts[0], "a1a1"

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        shared = radio.send_advert(ALICE, position=(50_123_456, 8_654_321))
        assert shared == ALICE.last_advert + 60  # by default a minute after the record's
        assert (record.latitude_e6, record.longitude_e6, record.last_advert) == (
            50_123_456,
            8_654_321,
            shared,
        )
        stopped = radio.send_advert(ALICE)  # sharing off: the record keeps the old position
        assert (record.latitude_e6, record.longitude_e6, record.last_advert) == (
            50_123_456,
            8_654_321,
            stopped,
        )
        never = radio.send_advert(ALICE, position=(0, 0))  # sharing on, never had a position
        assert (record.latitude_e6, record.longitude_e6, record.last_advert) == (0, 0, never)
        radio.send_advert(ALICE, timestamp=never, position=(1, 2))  # not newer: a replay
        assert (record.latitude_e6, record.longitude_e6, record.last_advert) == (0, 0, never)
        renamed = radio.send_advert(replace(ALICE, name="Alice B", node_type=3))
        assert (record.name, record.node_type, record.last_advert) == ("Alice B", 3, renamed)
        assert [shown(event) for event in await adverts_so_far(radio, events)] == [
            ("log", alice, shared, 50_123_456, 8_654_321),
            ("push", alice),
            ("log", alice, stopped, None, None),
            ("push", alice),
            ("log", alice, never, 0, 0),
            ("push", alice),
            ("log", alice, never, 1, 2),
            ("log", alice, renamed, None, None),
            ("push", alice),
        ]
        await session.refresh_contacts()
        taken = session.contact_records[ALICE.public_key.hex()]
        assert (taken.last_advert, taken.position, taken.name) == (renamed, None, "Alice B")

    run(radio, scenario)


def test_an_emulated_contact_keeps_the_name_bytes_its_last_write_brought() -> None:
    """The firmware stores the name's bytes a write brings and checks no UTF-8
    (MyMesh.cpp:194-217): a contact whose name came as bytes that are not UTF-8 keeps them when
    they are written back, and a write of another name reads back that name, not the old bytes."""
    raw = EmulatedContact(bytes.fromhex("d1" * 32), "", raw_name=b"Old\xffname")
    radio = EmulatedRadio(contacts=[raw])
    held = radio.contacts[0]

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        record = session.contact_records[raw.public_key.hex()]
        await session.write_contact(codec.add_update_contact(record, record.flags))
        assert held.record()[100:132].rstrip(b"\x00") == b"Old\xffname"
        await session.write_contact(codec.new_contact(raw.public_key, "New", 0))
        assert held.record()[100:132].rstrip(b"\x00") == b"New"
        await session.refresh_contacts()
        assert session.contact_records[raw.public_key.hex()].name == "New"

    run(radio, scenario)


def test_an_emulated_advert_of_a_node_not_added_comes_with_the_record_it_made() -> None:
    """NEW_ADVERT carries a record made from this advert alone: lat/lon only with the flag, its
    time, no path, no flags; also for an older advert. The radio does not add the node
    (BaseChatMesh.cpp:108-120, 156-179)."""
    carol = EmulatedContact(
        bytes.fromhex("c3" * 32),
        "Carol",
        out_path_len=2,
        flags=1,
        latitude_e6=53_550_000,
        longitude_e6=9_990_000,
    )
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        plain = radio.send_advert(carol)  # without the flag: her record holds no position
        located = radio.send_advert(carol, timestamp=plain + 60, position=(53_550_000, 9_990_000))
        older = radio.send_advert(carol, timestamp=plain - 600)
        frames = await adverts_so_far(radio, events)
        assert [shown(event) for event in frames] == [
            ("log", "c3c3", plain, None, None),
            ("new", "c3c3"),
            ("log", "c3c3", located, 53_550_000, 9_990_000),
            ("new", "c3c3"),
            ("log", "c3c3", older, None, None),
            ("new", "c3c3"),
        ]
        made = records(frames)
        assert [(r.last_advert, r.position, r.name, r.out_path_len, r.flags) for r in made] == [
            (plain, None, "Carol", 0xFF, 0),
            (located, Position(53.55, 9.99), "Carol", 0xFF, 0),
            (older, None, "Carol", 0xFF, 0),
        ]
        assert plain == carol.last_advert + 60
        assert [contact.public_key for contact in radio.contacts] == [ALICE.public_key]
        with pytest.raises(ValueError, match="EmulatedContact"):
            radio.send_advert(carol.public_key)  # a key alone names no node it does not hold

    run(radio, scenario)


def test_an_emulated_advert_can_lose_its_log_or_its_push_or_have_a_frame_between() -> None:
    carol = EmulatedContact(bytes.fromhex("c3" * 32), "Carol")
    radio = EmulatedRadio(contacts=[ALICE])
    record, alice = radio.contacts[0], "a1a1"

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        unlogged = radio.send_advert(ALICE, logged=False)  # too long for a log frame
        assert record.last_advert == unlogged
        unpushed = radio.send_advert(ALICE, pushed=False)  # over TCP: a full queue drops it
        assert record.last_advert == unpushed  # the radio took it all the same
        heard = radio.send_advert(carol, pushed=False)
        late = radio.send_advert(ALICE, between=bytes([Push.PATH_UPDATED]) + BOB.public_key)
        assert [shown(event) for event in await adverts_so_far(radio, events)] == [
            ("push", alice),
            ("log", alice, unpushed, None, None),
            ("log", "c3c3", heard, None, None),
            ("log", alice, late, None, None),
            ("path", "b2b2"),
            ("push", alice),
        ]

    run(radio, scenario)


@pytest.mark.parametrize(
    ("hops", "hash_bytes", "transport", "logged"),
    [
        (57, 1, False, True),
        (58, 1, False, False),
        (28, 2, False, True),
        (29, 2, False, False),
        (53, 1, True, True),
        (54, 1, True, False),
    ],
)
def test_an_emulated_advert_too_long_for_a_log_frame_is_not_logged(
    hops: int, hash_bytes: int, transport: bool, logged: bool
) -> None:
    """A log frame holds at most 176 bytes (MyMesh.cpp:292): 3 + 2 + path + 100 + app data, 4
    more with transport codes. "Alice" with a position has 14 bytes of app data: no log beyond a
    path of 57 bytes, 53 with transport codes. The radio takes the advert all the same."""
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.send_advert(
            ALICE,
            position=(50_123_456, 8_654_321),
            hops=hops,
            hash_bytes=hash_bytes,
            transport=transport,
        )
        frames = await adverts_so_far(radio, events)
        assert [type(event) for event in frames] == [PacketLogged] * logged + [AdvertHeard]
        if isinstance(log := frames[0], PacketLogged):
            packet = parse_packet(log.rx.raw)
            assert packet is not None
            assert packet.path_hashes == (bytes(hash_bytes),) * hops

    run(radio, scenario)
    with pytest.raises(ValueError, match="177 bytes"):  # nor does the emulator write one
        radio.emit(bytes([Push.LOG_RX_DATA]) + bytes(176))


def test_an_emulated_advert_in_its_flood_transport_and_zero_hop_forms() -> None:
    """The advert as Mesh.cpp:404-438 and Packet.cpp:52-63 write it: flood with a hash per
    repeater passed, transport flood with two zero codes, the button's zero-hop form (route
    direct, no path, MyMesh.cpp:2436-2448). App data as AdvertDataHelpers.cpp:4-29: the type, the
    flags, the name as far as it fits into 32 bytes, cut to valid UTF-8."""
    sensor = EmulatedContact(bytes.fromhex("e5" * 32), "Greenhouse sensor at 2°C", node_type=4)
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.send_advert(ALICE, hops=2)
        radio.send_advert(ALICE, hops=1, hash_bytes=3, transport=True)
        radio.send_advert(ALICE, zero_hop=True)
        radio.send_advert(ALICE, zero_hop=True, transport=True)
        radio.send_advert(sensor)
        radio.send_advert(sensor, position=(1, 2))  # 23 bytes left for the name
        frames = await adverts_so_far(radio, events)
        logs = [event for event in frames if isinstance(event, PacketLogged)]
        packets = [parse_packet(log.rx.raw) for log in logs]
        assert [(p.route, p.flood, p.path_hashes) for p in packets if p] == [
            (1, True, (b"\x00", b"\x00")),
            (0, True, (bytes(3),)),
            (2, False, ()),
            (3, False, ()),
            (1, True, ()),
            (1, True, ()),
        ]
        assert (logs[1].rx.raw[1:5], logs[3].rx.raw[1:5]) == (bytes(4), bytes(4))  # the codes
        adverts = [parse_advert(packet) for packet in packets if packet]
        assert [(a.node_type, a.name, a.position) for a in adverts if a] == [
            (1, "Alice", None),
            (1, "Alice", None),
            (1, "Alice", None),
            (1, "Alice", None),
            (4, "Greenhouse sensor at 2°C", None),
            (4, "Greenhouse sensor at 2", Position(0.000001, 0.000002)),
        ]
        assert len(logs[-1].rx.raw) == 2 + 100 + 1 + 8 + 22  # not the first byte of the °
        made = records(frames)
        assert [(r.node_type, r.name) for r in made] == [
            (4, "Greenhouse sensor at 2°C"),
            (4, "Greenhouse sensor at 2"),
        ]
        with pytest.raises(ValueError, match="zero hop"):
            radio.send_advert(ALICE, zero_hop=True, hops=1)

    run(radio, scenario)


def test_an_emulated_copy_is_only_logged() -> None:
    """`log_advert`: a copy the radio does not take (forged, a replay, a later flood copy), also
    of a node it does not hold. The log alone; the record stays."""
    dave = EmulatedContact(bytes.fromhex("d4" * 32), "Dave")
    radio = EmulatedRadio(contacts=[ALICE])
    record = radio.contacts[0]

    async def scenario(session: CompanionSession, events: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        radio.log_advert(ALICE, timestamp=START_TIME, position=(50_123_456, 8_654_321), hops=3)
        radio.log_advert(dave, timestamp=START_TIME)
        frames = await adverts_so_far(radio, events)
        assert [shown(event) for event in frames] == [
            ("log", "a1a1", START_TIME, 50_123_456, 8_654_321),
            ("log", "d4d4", START_TIME, None, None),
        ]
        assert isinstance(frames[0], PacketLogged)
        packet = parse_packet(frames[0].rx.raw)
        assert packet is not None
        assert len(packet.path_hashes) == 3
        assert (record.last_advert, record.latitude_e6) == (ALICE.last_advert, 0)

    run(radio, scenario)


def test_emulated_adverts_over_tcp_keep_their_frame_order() -> None:
    radio = EmulatedRadio(contacts=[ALICE])

    async def main() -> list[AdvertFrame]:
        events: asyncio.Queue[RadioEvent] = asyncio.Queue()
        found: list[AdvertFrame] = []
        with TcpRadioServer(radio) as server:
            transport = TcpTransport("127.0.0.1", server.port)
            session = CompanionSession(transport, events, command_timeout_s=1, set_clock=False)
            try:
                await asyncio.wait_for(session.start(fetch_messages=False), 5)
                server.call(lambda: radio.log_advert(ALICE, timestamp=START_TIME))
                server.call(lambda: radio.send_advert(ALICE, position=(50_123_456, 8_654_321)))
                while len(found) < 3:
                    event = await asyncio.wait_for(events.get(), 2)
                    if isinstance(event, PacketLogged | AdvertHeard):
                        found.append(event)
            finally:
                await session.close()
        return found

    found = asyncio.run(main())
    assert [shown(event) for event in found] == [
        ("log", "a1a1", START_TIME, None, None),
        ("log", "a1a1", ALICE.last_advert + 60, 50_123_456, 8_654_321),
        ("push", "a1a1"),
    ]
    copy, log, push = found
    assert isinstance(copy, PacketLogged)
    assert isinstance(log, PacketLogged)
    assert isinstance(push, AdvertHeard)
    assert push.seq - log.seq == log.seq - copy.seq == 1


class ConfusedRadio(EmulatedRadio):
    """Answers every statistics request with the radio statistics."""

    def _stats(self, kind: int) -> None:
        super()._stats(1)


def test_statistics_of_another_type_end_the_session() -> None:
    """Out of step with the radio: the bridge reconnects and resynchronises."""
    radio = ConfusedRadio()

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        with pytest.raises(RadioError, match="get statistics: unexpected answer RadioStats"):
            await session.start()
        assert session.closed

    run(radio, scenario)


def test_a_contact_write_names_its_key_first_and_marks_the_table_changed() -> None:
    """The key counts as held before the radio has it (ADR 0009); the table counts as outdated
    after the write, also when the radio refused it."""
    radio = EmulatedRadio(contacts=[ALICE], errors={Command.ADD_UPDATE_CONTACT: 3})
    dave = bytes.fromhex("d4" * 32)

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        keys: list[str] = []
        session.on_contact_key = lambda key, held: keys.append(key[:4])
        sent_before = len(radio.received)

        def outdated() -> bool:
            return session.contacts_outdated

        with pytest.raises(CommandFailedError, match="table_full"):
            await session.write_contact(codec.new_contact(dave, "Dave", 0))
        assert keys == ["d4d4"]
        assert outdated()
        await session.refresh_contacts()
        assert not outdated()
        await session.write_contact(codec.new_contact(dave, "Dave", 0))
        assert outdated()
        await session.remove_contact(dave)
        assert radio.received[-1] == bytes([Command.REMOVE_CONTACT]) + dave
        assert len(radio.received) == sent_before + 4
        with pytest.raises(CommandFailedError, match="not_found"):
            await session.remove_contact(dave)

    run(radio, scenario)


def test_a_command_after_the_session_ended_was_not_sent() -> None:
    """The contact manager tells a write the radio never got (nothing changed) from one whose
    answer was lost (the outcome is unknown)."""
    radio = EmulatedRadio(contacts=[ALICE])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start(fetch_messages=False)
        radio.disconnect()
        await session.wait_closed()
        with pytest.raises(NotSentError):
            await session.write_contact(codec.new_contact(bytes(32), "x", 0))

    with pytest.raises(RadioError):
        run(radio, scenario)


class SlowTable(EmulatedRadio):
    """The end of a table read arrives late, as from a radio with many contacts."""

    async def read(self) -> bytes:
        data = await super().read()
        if len(data) > 3 and data[3] == Response.END_OF_CONTACTS:
            await asyncio.sleep(0.3)
        return data


@pytest.mark.parametrize("message_waiting", [False, True], ids=["after its delay", "at once"])
def test_the_table_is_not_read_again_after_a_contact_request_read_it(
    monkeypatch: pytest.MonkeyPatch, message_waiting: bool
) -> None:
    """The maintenance task wakes on the write; a read begun after it is enough, also while it
    is still running (a large table) and when a message waits (no delay then)."""
    monkeypatch.setattr(session_module, "CONTACTS_REFRESH_DELAY_S", 0.05)
    radio = SlowTable(contacts=[ALICE])

    async def scenario(session: CompanionSession, _: asyncio.Queue[RadioEvent]) -> None:
        await session.start()
        reads = radio.commands().count(Command.GET_CONTACTS)
        if message_waiting:
            radio.queue_direct_message(ALICE.public_key[:6], "hi", START_TIME + 50)
        await session.write_contact(codec.new_contact(bytes.fromhex("d4" * 32), "Dave", 0))
        await session.refresh_contacts(newer_than=session.commands_sent)  # the request's read
        await asyncio.sleep(0.6)
        assert radio.commands().count(Command.GET_CONTACTS) == reads + 1

    run(radio, scenario, timeout_s=1.0)
