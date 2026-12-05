"""Advert requests through the bridge, with the emulated radio (ADR 0033): one zero-hop advert per
accepted request, each check with its reason, the claim at the radio's lock, the 10 minutes, the
airtime budget and one `advert` event per request."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import math
import re
import time
from pathlib import Path
from typing import Any

import pytest

from meshcore_home_gateway import advertiser as advertiser_module
from meshcore_home_gateway.bridge import Bridge
from meshcore_home_gateway.config import Config
from meshcore_home_gateway.core.airtime import (
    direct_attempt_airtime_s,
    meshcore_lora,
    self_advert_bytes,
    time_on_air_s,
)
from meshcore_home_gateway.core.enrolling import OWN_SOURCES, WINDOW_S, OwnSource, Stored
from meshcore_home_gateway.enrolling import Enrolling
from meshcore_home_gateway.ports import AdvertRequest, NotSentError, RadioPort
from meshcore_home_gateway.protocol.codec import MAX_TEXT_BYTES
from meshcore_home_gateway.protocol.codes import Command
from meshcore_home_gateway.radio.profile import RadioProfile
from meshcore_home_gateway.radio.session import CompanionSession
from meshcore_home_gateway.state import AirtimeLevel, EnrollingRecord, JsonStateFile
from meshcore_home_gateway.views import iso
from tests.bridge_harness import (
    ALICE,
    NOW,
    FakeBus,
    Unreachable,
    fast_timers,  # noqa: F401 - autouse
    make_config,
    run_state,
    running,
    scenario,
    until,
)
from tests.radio_emulator import EmulatedRadio

ROOT = "meshcore/radio1"
EVENT = f"{ROOT}/advert"
EU = meshcore_lora(62_500, 8, 8)  # the emulated radio's modulation
BRIDGE_S = time_on_air_s(self_advert_bytes(len(b"Bridge")), EU)  # the emulated radio's name
LONGEST_S = direct_attempt_airtime_s(MAX_TEXT_BYTES, 0, True, EU)
ANSWER = (Command.GET_DEVICE_TIME, Command.SEND_SELF_ADVERT)  # what a request writes


class Clock:
    """The monotonic clock, moved on by a test."""

    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.offset


def ask(bus: FakeBus, payload: bytes | str | dict[str, Any] = b"send", **options: bool) -> None:
    if isinstance(payload, dict):
        payload = json.dumps(payload)
    body = payload.encode() if isinstance(payload, str) else payload
    bus.advert(body, **options)


def events(bus: FakeBus) -> list[dict[str, Any]]:
    return [json.loads(p) for t, p, _ in bus.published if t == EVENT]


async def outcome(bus: FakeBus, count: int = 1, within_s: float = 3.0) -> dict[str, Any]:
    """The `count`-th event."""
    await until(lambda: len(events(bus)) >= count, within_s)
    return events(bus)[count - 1]


def written(radio: EmulatedRadio, since: int = 0) -> list[int]:
    return [c for c in radio.commands()[since:] if c in ANSWER]


def on_disk(tmp_path: Path) -> Stored:
    """Enrolling's section as the state file on disk holds it (ADR 0038)."""
    return EnrollingRecord(JsonStateFile(tmp_path / "state.json")).load()


def in_memory(tmp_path: Path) -> Stored:
    """Enrolling's section as the running service holds it, written or not."""
    return EnrollingRecord(run_state(tmp_path)).load()


def owed(tmp_path: Path, source: OwnSource = "enrolling") -> None:
    """The gateway's own advert of `source` due as the last run left it (ADR 0038): a window
    open, or a new name to carry. The claim asks again whether it is due."""
    stored = Stored(started_at=NOW, until=NOW + WINDOW_S)
    if source == "new_name":
        stored = Stored(name_advert="Bridge")
    assert EnrollingRecord(JsonStateFile(tmp_path / "state.json")).save(stored)


def ledger(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """What the advertiser tells Enrolling, its ledger (ADR 0038), in order: each call with its
    arguments; Enrolling still does what each asks."""
    calls: list[tuple[Any, ...]] = []

    def recorded(name: str) -> Any:
        real = getattr(Enrolling, name)

        def call(self: Enrolling, *args: Any) -> Any:
            calls.append((name, *args))
            return real(self, *args)

        return call

    for name in ("claim", "unclaim", "written", "refused", "failed"):
        monkeypatch.setattr(Enrolling, name, recorded(name))
    return calls


def refusals(calls: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    return [call for call in calls if call[0] == "refused"]


async def refused_times(calls: list[tuple[Any, ...]], count: int) -> None:
    """Until the ledger heard `count` refusals."""
    await until(lambda: len(refusals(calls)) >= count)


class Disk:
    """The writes of a run's state file: the next `fails` of them fail (math.inf: every one)."""

    def __init__(self, store: JsonStateFile, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fails: float = 0
        self.failed = 0
        real = store._write

        def write(data: dict[str, Any]) -> None:
            if self.fails:
                self.fails -= 1
                self.failed += 1
                store.failed = True  # as a real write that fails: until one goes through
                raise OSError(28, "No space left on device")
            real(data)

        monkeypatch.setattr(store, "_write", write)


async def refused_own(bridge: Bridge, bus: FakeBus, reason: str) -> None:
    """The gateway's own adverts (ADR 0038) are refused for `reason` before the radio, as a
    request is: the reason comes back, and no event goes out (the document says it)."""
    published = len(events(bus))
    for source in OWN_SOURCES:
        assert bridge.advertiser.own(source) == reason
    await asyncio.sleep(0.05)
    assert len(events(bus)) == published


def config(extra: str = "", airtime: str = "") -> Config:
    return make_config(extra, airtime=airtime)


# --- sent ---------------------------------------------------------------------------------------


def test_a_request_sends_one_zero_hop_advert_and_one_sent_event(tmp_path: Path) -> None:
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            since = len(radio.received)
            ask(bus)
            event = await outcome(bus)
            assert event == {
                "event_type": "sent",
                "id": event["id"],
                "source": "request",
                "reason": None,
                "name": "Bridge",
                "airtime_ms": round(BRIDGE_S * 1000),
                "next_at": iso(NOW + 600),
            }
            assert re.fullmatch(r"[0-9a-f]{8}", event["id"])
            assert radio.adverts == [b"\x07"]  # the code alone: zero hop, never the flood byte
            assert radio.commands()[since:] == [Command.GET_DEVICE_TIME, Command.SEND_SELF_ADVERT]
            assert [r for t, _, r in bus.published if t == EVENT] == [False]
            assert bus.qos[EVENT] == {1}
            await asyncio.sleep(0.1)
            assert len(events(bus)) == 1

    scenario(main)


def test_the_id_of_a_json_request_comes_back(tmp_path: Path) -> None:
    """Other keys are ignored; the second, 10 minutes too soon, carries its id as well."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus, {"id": "x1"})
            assert (await outcome(bus))["id"] == "x1"
            ask(bus, {"id": "Kitchen:2.b_c-9", "other": 1})
            refused = await outcome(bus, 2)
            assert (refused["event_type"], refused["id"]) == ("refused", "Kitchen:2.b_c-9")
            ask(bus, b"  [1]")  # no object: a request without an id
            plain = await outcome(bus, 3)
            assert (plain["reason"], len(plain["id"])) == ("too_soon", 8)

    scenario(main)


def test_sixty_seconds_ahead_still_sends(tmp_path: Path) -> None:
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            radio.clock = int(NOW) + 60
            ask(bus)
            assert (await outcome(bus))["event_type"] == "sent"

    scenario(main)


def test_the_profile_clears_the_position_policy_before_the_advert(tmp_path: Path) -> None:
    """On tested firmware the managed profile writes policy 0 at the connect (ADR 0020): the
    advert goes out, and the radio sends it without a position."""
    radio = EmulatedRadio(advert_location=1, manual_add=False)
    profile = RadioProfile(make_config().radio.profile)

    async def main() -> None:
        async with running(config(), radio, tmp_path, profile=profile) as (_, bus, _n):
            assert radio.advert_location == 0
            ask(bus)
            assert (await outcome(bus))["event_type"] == "sent"
            assert radio.advert_location == 0

    scenario(main)


# --- the gateway's own adverts (ADR 0038) -------------------------------------------------------


@pytest.mark.parametrize("source", OWN_SOURCES)
def test_the_gateways_own_advert_goes_the_way_of_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: OwnSource
) -> None:
    """The same checks, claim and worker, zero hop. Its time, one more of the daily cap and the
    budget's level are on disk before the advert is written; `sent` names its source and an id
    the gateway made, and its 10 minutes hold for a request too."""
    owed(tmp_path, source)
    radio = EmulatedRadio(held={Command.SEND_SELF_ADVERT})
    calls = ledger(monkeypatch)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            before = bridge.outbox.budget.available_s(time.monotonic())
            since = len(radio.received)
            assert bridge.advertiser.own(source) is None
            await until(lambda: Command.SEND_SELF_ADVERT in radio.commands()[since:])
            stored = on_disk(tmp_path)
            assert (stored.advert_at, stored.adverts) == (NOW, (NOW,))
            level = AirtimeLevel(JsonStateFile(tmp_path / "state.json")).load(NOW)
            assert level is not None
            assert level[0] == pytest.approx(before - BRIDGE_S, abs=0.01)
            radio.release(Command.SEND_SELF_ADVERT)
            event = await outcome(bus)
            assert event == {
                "event_type": "sent",
                "id": event["id"],
                "source": source,
                "reason": None,
                "name": "Bridge",
                "airtime_ms": round(BRIDGE_S * 1000),
                "next_at": iso(NOW + 600),
            }
            assert re.fullmatch(r"[0-9a-f]{8}", event["id"])
            assert radio.adverts == [b"\x07"]
            assert written(radio, since) == [Command.GET_DEVICE_TIME, Command.SEND_SELF_ADVERT]
            assert calls == [("claim", NOW, "Bridge", source), ("written", source)]
            ask(bus, {"id": event["id"]})  # no copy of it: a request of its own, too soon
            soon = await outcome(bus, 2)
            assert (soon["event_type"], soon["reason"]) == ("refused", "too_soon")

    scenario(main)


def test_the_gateways_own_adverts_take_no_token_of_the_requests_radio_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 10 minutes bound them; the tokens stay the requests'. A clock ahead lets each attempt
    read the clock and be refused by the worker, so that nothing ends their run."""
    radio = EmulatedRadio()
    calls = ledger(monkeypatch)
    burst = int(advertiser_module.WORK_BURST)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            radio.clock = int(NOW) + 120
            since = len(radio.received)
            for count in range(1, 4):  # own attempts first: the requests keep their burst
                assert bridge.advertiser.own("enrolling") is None
                await refused_times(calls, count)
            for count in range(1, burst + 1):
                ask(bus)
                assert (await outcome(bus, count))["reason"] == "clock_ahead"
            ask(bus)
            limited = await outcome(bus, burst + 1)
            assert (limited["event_type"], limited["reason"]) == ("refused", "rate_limited")
            assert bridge.advertiser.own("enrolling") is None  # not limited by the requests
            await refused_times(calls, 4)
            assert written(radio, since) == [Command.GET_DEVICE_TIME] * (burst + 4)
            assert set(refusals(calls)) == {("refused", "clock_ahead")}
            assert len(events(bus)) == burst + 1  # the requests' only

    scenario(main)


def test_one_advert_at_a_time_whatever_its_source(tmp_path: Path) -> None:
    """A request while the gateway's own advert is handled is `busy`, and so is an own advert
    while a request is: the worker's queue never holds two."""
    owed(tmp_path)
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            radio.held.add(Command.GET_DEVICE_TIME)  # the clock read: the advert in progress
            since = len(radio.received)
            assert bridge.advertiser.own("enrolling") is None
            await until(lambda: Command.GET_DEVICE_TIME in radio.commands()[since:])
            ask(bus, {"id": "press"})
            busy = await outcome(bus)
            assert (busy["id"], busy["event_type"], busy["reason"]) == ("press", "refused", "busy")
            assert bridge.advertiser.own("new_name") == "busy"
            radio.release(Command.GET_DEVICE_TIME)
            own = await outcome(bus, 2)
            assert (own["event_type"], own["source"]) == ("sent", "enrolling")

    async def request_first() -> None:
        radio = EmulatedRadio()
        async with running(config(), radio, tmp_path / "2") as (bridge, bus, _n):
            radio.held.add(Command.GET_DEVICE_TIME)
            since = len(radio.received)
            ask(bus, {"id": "press"})
            await until(lambda: Command.GET_DEVICE_TIME in radio.commands()[since:])
            assert bridge.advertiser.own("enrolling") == "busy"
            radio.release(Command.GET_DEVICE_TIME)
            sent = await outcome(bus)
            assert (sent["id"], sent["event_type"], sent["source"]) == ("press", "sent", "request")

    scenario(main)
    (tmp_path / "2").mkdir()
    scenario(request_first)


@pytest.mark.parametrize("reason", ["clock_ahead", "clock_unknown"])
def test_a_refusal_after_the_clock_read_goes_to_the_ledger_not_into_an_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """The document says why the gateway's own advert waits (`advert_waiting`); an event for
    each attempt would fill the event's history. Nothing is written, charged or claimed."""
    radio = EmulatedRadio()
    calls = ledger(monkeypatch)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            if reason == "clock_ahead":
                radio.clock = int(NOW) + 61
            else:
                radio.errors[Command.GET_DEVICE_TIME] = 6  # once: illegal_arg
            since = len(radio.received)
            assert bridge.advertiser.own("enrolling") is None
            await until(lambda: bool(refusals(calls)))
            await asyncio.sleep(0.05)
            assert calls == [("refused", reason)]
            assert written(radio, since) == [Command.GET_DEVICE_TIME]
            assert events(bus) == []
            assert bridge.outbox.budget.used_s(time.monotonic()) == 0
            assert in_memory(tmp_path).advert_at is None

    scenario(main)


def test_an_own_advert_whose_time_cannot_be_stored_is_withdrawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a write that succeeded claims one: a crash loop never grants one more, also with a
    full disk. The section goes back before the airtime, so the refund's write, once the disk
    takes it, stores no advert that did not go; the 10 minutes do not start."""
    owed(tmp_path)
    radio = EmulatedRadio()
    calls = ledger(monkeypatch)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            disk = Disk(run_state(tmp_path), monkeypatch)
            budget = bridge.outbox.budget
            before = budget.available_s(time.monotonic())
            disk.fails = 1  # the claim's write; the refund's goes
            since = len(radio.received)
            assert bridge.advertiser.own("enrolling") is None
            await until(lambda: bool(refusals(calls)))
            assert calls == [
                ("claim", NOW, "Bridge", "enrolling"),
                ("unclaim",),
                ("refused", "state_file"),
            ]
            assert disk.failed == 1
            assert written(radio, since) == [Command.GET_DEVICE_TIME]
            assert (radio.adverts, events(bus)) == ([], [])
            assert budget.available_s(time.monotonic()) == pytest.approx(before, abs=0.01)
            stored = on_disk(tmp_path)
            assert (stored.advert_at, stored.adverts) == (None, ())
            level = AirtimeLevel(JsonStateFile(tmp_path / "state.json")).load(NOW)
            assert level is not None
            assert level[0] == pytest.approx(before, abs=0.01)
            assert bridge.advertiser.own("enrolling") is None
            assert (await outcome(bus))["event_type"] == "sent"

    scenario(main)


def test_a_press_whose_time_cannot_be_stored_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0033's behaviour for a person's act: not withdrawn. Its time is kept in memory, and
    the next write that succeeds stores it."""
    radio = EmulatedRadio()
    calls = ledger(monkeypatch)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            disk = Disk(run_state(tmp_path), monkeypatch)
            disk.fails = math.inf
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["source"]) == ("sent", "request")
            assert calls == [("claim", NOW, "Bridge", "request"), ("written", "request")]
            assert disk.failed >= 1
            assert (on_disk(tmp_path).advert_at, in_memory(tmp_path).advert_at) == (None, NOW)
            assert in_memory(tmp_path).adverts == ()  # a press is not in the daily cap
            disk.fails = 0
            assert run_state(tmp_path).flush()
            assert on_disk(tmp_path).advert_at == NOW

    scenario(main)


@pytest.mark.parametrize("stored_again", [True, False], ids=["written", "unwritable"])
def test_a_radio_error_takes_the_time_of_an_own_advert_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored_again: bool
) -> None:
    """The radio built no advert (MyMesh.cpp:1304-1316): the time leaves the section, and the
    refund's write stores it with the level. If that write fails, the file keeps the time,
    which errs to fewer adverts after a crash."""
    owed(tmp_path)
    radio = EmulatedRadio(held={Command.SEND_SELF_ADVERT})
    calls = ledger(monkeypatch)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            disk = Disk(run_state(tmp_path), monkeypatch)
            radio.errors[Command.SEND_SELF_ADVERT] = 3
            since = len(radio.received)
            assert bridge.advertiser.own("enrolling") is None
            await until(lambda: Command.SEND_SELF_ADVERT in radio.commands()[since:])
            assert on_disk(tmp_path).advert_at == NOW  # claimed, and on disk
            if not stored_again:
                disk.fails = math.inf
            radio.release(Command.SEND_SELF_ADVERT)
            event = await outcome(bus)
            assert event == {
                "event_type": "failed",
                "id": event["id"],
                "source": "enrolling",
                "reason": "table_full",
                "name": "Bridge",
                "airtime_ms": None,
                "next_at": None,
            }
            assert calls == [
                ("claim", NOW, "Bridge", "enrolling"),
                ("unclaim",),
                ("failed", "table_full"),
            ]
            assert bridge.outbox.budget.used_s(time.monotonic()) == pytest.approx(0)
            assert (in_memory(tmp_path).advert_at, in_memory(tmp_path).adverts) == (None, ())
            kept = on_disk(tmp_path)
            assert (kept.advert_at, kept.adverts) == ((None, ()) if stored_again else (NOW, (NOW,)))

    scenario(main)


# --- refused --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (b"x" * 1025, "too_large"),
        (b"\xff", "invalid_utf8"),
        (b"{", "invalid_request"),
        (b"{1}", "invalid_request"),
        (b' {"id": 5}', "invalid_request"),
        (b'{"id": "bad id"}', "invalid_request"),
        (b'{"id": ""}', "invalid_request"),
        (b'{"id": "' + b"x" * 65 + b'"}', "invalid_request"),
        (b'{"id": "\\ud800"}', "invalid_request"),  # the id's check comes first
        (b"", "empty"),
    ],
)
def test_a_request_in_a_wrong_form_is_refused_and_writes_nothing(
    tmp_path: Path, payload: bytes, reason: str
) -> None:
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            since = len(radio.received)
            ask(bus, payload)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", reason)
            assert (event["name"], event["airtime_ms"], event["next_at"]) == (None, None, None)
            assert event["source"] == "request"
            await asyncio.sleep(0.05)
            assert written(radio, since) == []
            assert len(events(bus)) == 1

    scenario(main)


def test_a_payload_of_one_kibibyte_and_a_surrogate_beside_the_id_are_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    radio = EmulatedRadio()
    monkeypatch.setattr(advertiser_module, "INTERVAL_S", 0.0)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus, b"x" * 1024)
            assert (await outcome(bus))["event_type"] == "sent"
            ask(bus, b'{"x": "\\ud800", "id": "y"}')
            assert (await outcome(bus, 2))["event_type"] == "sent"

    scenario(main)


def test_a_retained_request_is_refused(tmp_path: Path) -> None:
    """A left-over: refused at each delivery, with the id of its envelope."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            since = len(radio.received)
            ask(bus, {"id": "old"}, retained=True)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"], event["id"]) == (
                "refused",
                "retained",
                "old",
            )
            assert written(radio, since) == []

    scenario(main)


def test_without_a_radio_it_is_refused(tmp_path: Path) -> None:
    async def main() -> None:
        bus = FakeBus()
        radio = EmulatedRadio()
        async with running(config(), radio, tmp_path, Unreachable, bus=bus) as (bridge, _b, _n):
            await until(lambda: bool(bus.payloads("/state")))
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "no_radio")
            await refused_own(bridge, bus, "no_radio")

    scenario(main)


@pytest.mark.parametrize("manage", ["auto", "always"])
def test_untested_firmware_is_refused_also_with_manage_always(tmp_path: Path, manage: str) -> None:
    """An advert's route and position are facts of the tested firmware, which the gateway cannot
    read back: `always` lets the profile write, not this."""
    radio = EmulatedRadio(firmware_code=15)

    async def main() -> None:
        settings = config(f'[radio.profile]\nmanage = "{manage}"')
        async with running(settings, radio, tmp_path) as (bridge, bus, _n):
            since = len(radio.received)
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "untested_firmware")
            await refused_own(bridge, bus, "untested_firmware")
            assert written(radio, since) == []

    scenario(main)


def test_a_radio_that_would_send_its_position_is_refused_also_when_observed(
    tmp_path: Path,
) -> None:
    """The policy as the radio reports it decides: with `observe` the profile leaves it."""
    radio = EmulatedRadio(advert_location=1)
    settings = config('[radio.profile]\nmanage = "observe"')
    profile = RadioProfile(settings.radio.profile)

    async def main() -> None:
        async with running(settings, radio, tmp_path, profile=profile) as (bridge, bus, _n):
            since = len(radio.received)
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "advert_location")
            await refused_own(bridge, bus, "advert_location")
            assert written(radio, since) == []
            assert radio.advert_location == 1

    scenario(main)


def test_a_radio_without_a_name_is_refused(tmp_path: Path) -> None:
    """Every node drops an advert without a name (BaseChatMesh.cpp:122-127)."""
    radio = EmulatedRadio(name="")

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "no_name")
            await refused_own(bridge, bus, "no_name")
            assert radio.adverts == []

    scenario(main)


def test_a_second_request_while_the_first_is_handled_is_busy(tmp_path: Path) -> None:
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus, {"id": "first"})
            ask(bus, {"id": "second"})  # the same turn of the loop: the first is not done
            await outcome(bus, 2)
            got = {e["id"]: (e["event_type"], e["reason"]) for e in events(bus)}
            assert got == {"first": ("sent", None), "second": ("refused", "busy")}
            assert radio.adverts == [b"\x07"]

    scenario(main)


def test_at_most_one_advert_in_ten_minutes(tmp_path: Path) -> None:
    radio = EmulatedRadio()
    clock = Clock()

    async def main() -> None:
        async with running(config(), radio, tmp_path, monotonic=clock) as (bridge, bus, _n):
            ask(bus)
            assert (await outcome(bus))["event_type"] == "sent"
            clock.offset += 599
            ask(bus)
            soon = await outcome(bus, 2)
            assert (soon["event_type"], soon["reason"]) == ("refused", "too_soon")
            assert soon["next_at"] == iso(NOW + 600)
            await refused_own(bridge, bus, "too_soon")
            clock.offset += 1
            ask(bus)
            again = await outcome(bus, 3)
            assert again["event_type"] == "sent"
            assert radio.adverts == [b"\x07", b"\x07"]

    scenario(main)


def test_the_ten_minutes_survive_a_restart(tmp_path: Path) -> None:
    """ADR 0038: the advert's time is stored with it, and the next start takes its 10 minutes
    from it, as the budget's level, which is lower by the first advert's airtime (ARC-005)."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus)
            assert (await outcome(bus))["event_type"] == "sent"
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            assert bridge.outbox.budget.available_s(time.monotonic()) == pytest.approx(
                10.0 - BRIDGE_S, abs=0.05
            )
            ask(bus)
            soon = await outcome(bus)
            assert (soon["event_type"], soon["reason"]) == ("refused", "too_soon")
            assert soon["next_at"] == iso(NOW + 600)
        assert radio.adverts == [b"\x07"]

    scenario(main)


@pytest.mark.parametrize(
    ("stored_at", "sent", "next_at"),
    [
        (NOW - 180, False, NOW - 180 + 600),  # 3 minutes ago: 7 to wait
        (NOW - 660, True, NOW + 600),  # 11 minutes ago: over
        (NOW + 3600, False, NOW + 600),  # ahead: the clock went back, the 10 minutes start now
    ],
    ids=["3-minutes-ago", "11-minutes-ago", "ahead"],
)
def test_the_ten_minutes_start_from_the_stored_advert(
    tmp_path: Path, stored_at: float, sent: bool, next_at: float
) -> None:
    """Wall times in the state file; a time ahead of the host's clock is set to now and written
    back at the start."""
    EnrollingRecord(JsonStateFile(tmp_path / "state.json")).save(Stored(advert_at=stored_at))
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus)
            event = await outcome(bus)
            assert event["event_type"] == ("sent" if sent else "refused")
            assert event["reason"] == (None if sent else "too_soon")
            assert event["next_at"] == iso(next_at)
            assert on_disk(tmp_path).advert_at == (NOW if sent else min(stored_at, NOW))

    scenario(main)


def test_a_message_on_its_way_refuses_the_advert(tmp_path: Path) -> None:
    """Messages go first: one being delivered, waiting for the radio's answer here."""
    radio = EmulatedRadio(contacts=[ALICE], held={Command.SEND_TXT_MSG})

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            bus.send("alice", "Dinner is ready")
            await until(lambda: Command.SEND_TXT_MSG in radio.commands())
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "messages_waiting")
            await refused_own(bridge, bus, "messages_waiting")
            radio.release(Command.SEND_TXT_MSG)
            await bus.wait_for("/delivery", lambda d: d["event_type"] == "confirmed")
            assert radio.adverts == []

    scenario(main)


def test_a_message_that_comes_while_the_clock_is_read_goes_first(tmp_path: Path) -> None:
    """The claim at the radio's lock checks the messages again: nothing is counted, and the next
    request, once the message is delivered, sends."""
    radio = EmulatedRadio(contacts=[ALICE], auto_ack=False)  # the message waits for its ack

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            budget = bridge.outbox.budget
            radio.held.add(Command.GET_DEVICE_TIME)
            since = len(radio.received)
            ask(bus, {"id": "early"})
            await until(lambda: Command.GET_DEVICE_TIME in radio.commands()[since:])
            bus.send("alice", "Dinner is ready")
            await until(lambda: bridge.outbox.activity.busy)
            radio.release(Command.GET_DEVICE_TIME)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "messages_waiting")
            await bus.wait_for("/delivery", lambda d: d["event_type"] == "failed", within_s=5)
            assert radio.adverts == []
            message_s = budget.used_s(time.monotonic())
            ask(bus, {"id": "later"})
            assert (await outcome(bus, 2))["event_type"] == "sent"  # the 10 minutes not started
            assert budget.used_s(time.monotonic()) == pytest.approx(message_s + BRIDGE_S)

    scenario(main)


def test_the_advert_is_charged_to_the_airtime_budget_at_the_claim(tmp_path: Path) -> None:
    """Taken before the radio answers, and its level stored at once (ARC-005)."""
    radio = EmulatedRadio(held={Command.SEND_SELF_ADVERT})

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            budget = bridge.outbox.budget
            before = budget.available_s(time.monotonic())
            ask(bus)
            await until(lambda: Command.SEND_SELF_ADVERT in radio.commands())
            assert budget.used_s(time.monotonic()) == pytest.approx(BRIDGE_S)
            level = AirtimeLevel(run_state(tmp_path)).load(NOW)
            assert level is not None
            assert level[0] == pytest.approx(before - BRIDGE_S, abs=0.01)
            radio.release(Command.SEND_SELF_ADVERT)
            assert (await outcome(bus))["event_type"] == "sent"
            bridge.status.publish()
            state = bus.payloads(f"{ROOT}/state")[-1]
            assert state["airtime_1h_s"] == pytest.approx(BRIDGE_S, abs=0.001)

    scenario(main)


ALERT = "Alarm: smoke in the kitchen. " * 5  # 145 bytes: a long text to a contact


def test_the_budget_must_hold_the_advert_and_one_long_message_beside_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An alert after the advert goes out at once: refused with the reserve short by a little,
    sent with it, and a long alert after it waits for no airtime."""
    radio = EmulatedRadio(contacts=[ALICE])
    slow = "budget_s_per_hour = 0.001"  # no refill to speak of within the test
    alerts = make_config(messages='alert_targets = ["alice"]', airtime=slow)

    async def main() -> None:
        async with running(alerts, radio, tmp_path) as (bridge, bus, _n):
            budget = bridge.outbox.budget
            budget.consume(10.0 - (BRIDGE_S + LONGEST_S) + 0.01, time.monotonic())
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "airtime_budget")
            await refused_own(bridge, bus, "airtime_budget")
            budget.charge(-0.02, time.monotonic())  # given back: the reserve is there
            ask(bus)
            assert (await outcome(bus, 2))["event_type"] == "sent"
            assert radio.adverts == [b"\x07"]
            bus.send("alice", ALERT)
            await bus.wait_for("/delivery", lambda d: d["event_type"] == "sent")

    with caplog.at_level(logging.INFO):
        scenario(main)
    assert "for airtime" not in caplog.text


def test_at_a_slow_preset_where_both_do_not_fit_the_advert_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """At SF 10 the advert (4.1 s) and a long message (8 s) do not fit into a burst of 10 s, set
    in the file, together: also a full budget does not pay the advert, so a long alert after the
    request waits for no airtime."""
    radio = EmulatedRadio(contacts=[ALICE], spreading_factor=10)
    alerts = make_config(messages='alert_targets = ["alice"]', airtime="burst_s = 10")

    async def main() -> None:
        async with running(alerts, radio, tmp_path) as (bridge, bus, _n):
            assert bridge.outbox.budget.available_s(time.monotonic()) == 10.0
            ask(bus)
            event = await outcome(bus)
            bus.send("alice", ALERT)
            await bus.wait_for("/delivery", lambda d: d["event_type"] == "sent")
            assert (event["event_type"], event["reason"]) == ("refused", "airtime_budget")
            assert radio.adverts == []

    with caplog.at_level(logging.INFO):
        scenario(main)
    assert "for airtime" not in caplog.text


SF10 = meshcore_lora(62_500, 10, 8)
SF10_BOTH_S = time_on_air_s(self_advert_bytes(len(b"Bridge")), SF10) + direct_attempt_airtime_s(
    MAX_TEXT_BYTES, 0, True, SF10
)  # 4.13 s and 8.00 s


def burst_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if "an advert nearby and a long" in r.getMessage()
    ]


def test_the_connect_names_the_burst_an_advert_beside_a_long_message_needs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#181: at SF 10 the advert of the radio's name and a long message take 12.1 s together,
    more than a burst of 10 s set in the file, so no advert can ever go: the connect says so and
    names the burst that holds both, rounded up. With that burst, or none set and the derived
    13 s a run before stored with its level (ADR 0036), the warning stays away, the advert goes,
    and a long alert after it waits for no airtime."""
    needed = math.ceil(SF10_BOTH_S)
    assert needed == 13

    async def main(burst: str) -> None:
        radio = EmulatedRadio(contacts=[ALICE], spreading_factor=10)
        alerts = make_config(messages='alert_targets = ["alice"]', airtime=burst)
        async with running(alerts, radio, tmp_path / (burst or "derived")) as (bridge, bus, _n):
            ask(bus)
            event = await outcome(bus)
            bus.send("alice", ALERT)
            await bus.wait_for("/delivery", lambda d: d["event_type"] == "sent")
            small = burst == "burst_s = 10"
            want = ("refused", "airtime_budget") if small else ("sent", None)
            assert (event["event_type"], event["reason"]) == want
            assert bridge.outbox.budget.capacity_s == (10.0 if small else needed)

    with caplog.at_level(logging.INFO):
        scenario(lambda: main("burst_s = 10"))
    assert burst_warnings(caplog) == [
        (
            f"an advert nearby and a long direct message take {SF10_BOTH_S:.2f} s of airtime at "
            "the radio's settings, more than airtime.burst_s (10 s): no advert nearby can go "
            f"(refused: airtime_budget); set burst_s to {needed}"
        )
    ]
    for burst in (f"burst_s = {needed}", ""):
        if not burst:  # a fresh start has 10 s, and the derived burst adds no tokens
            stored = {"level_s": 13.0, "saved_at": NOW, "burst_s": 13.0}
            (tmp_path / "derived").mkdir()
            JsonStateFile(tmp_path / "derived" / "state.json").save({"airtime": stored})
        caplog.clear()
        with caplog.at_level(logging.INFO):
            scenario(functools.partial(main, burst))
        assert burst_warnings(caplog) == []
        assert "for airtime" not in caplog.text


@pytest.mark.parametrize(
    ("spreading_factor", "burst", "warned"),
    [
        (8, "", False),
        (10, "", False),
        (10, "burst_s = 12", True),
        (10, "burst_s = 12.2", False),
        (12, "", True),
    ],
)
def test_the_burst_warning_follows_the_preset_and_the_burst(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    spreading_factor: int,
    burst: str,
    warned: bool,
) -> None:
    """None at EU/UK Narrow (3.2 s with the radio's name), nor at SF 10 with the burst the
    gateway derives (13 s); with a burst set, at SF 10 the line lies between 12 and 12.2 s; at
    SF 12 the derived burst stops at the hour's budget, 36 s, below the 40.2 s of both."""
    radio = EmulatedRadio(spreading_factor=spreading_factor)

    async def main() -> None:
        async with running(config(airtime=burst), radio, tmp_path):
            pass

    with caplog.at_level(logging.INFO):
        scenario(main)
    assert len(burst_warnings(caplog)) == (1 if warned else 0)


LONG_NAME = "Radio1 with a name of 31 bytes."  # the longest the advert carries
JUST_ABOVE = (  # to a tenth: 10.0 s, more than 10.0 s
    "an advert nearby and a long direct message take 10.04 s of airtime at the radio's settings, "
    "more than airtime.burst_s (10 s): no advert nearby can go (refused: airtime_budget); set "
    "burst_s to 11"
)
LONG_FAILS = (  # to a tenth: 8.0 s, more than 8.0 s (7.95)
    "a long direct message takes 8.00 s of airtime at the radio's settings, more than "
    "airtime.burst_s (7.95 s): such messages fail (exceeds_airtime_burst)"
)
NO_ADVERT = (
    "an advert nearby and a long direct message take 12.92 s of airtime at the radio's settings, "
    "more than airtime.burst_s (7.95 s): no advert nearby can go (refused: airtime_budget); set "
    "burst_s to 13"
)


@pytest.mark.parametrize(
    ("coding_rate", "burst", "warnings"),
    [(6, "burst_s = 10", [JUST_ABOVE]), (8, "burst_s = 7.95", [LONG_FAILS, NO_ADVERT])],
)
def test_the_burst_warnings_print_the_airtime_to_the_hundredth(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    coding_rate: int,
    burst: str,
    warnings: list[str],
) -> None:
    """Just above the burst, an airtime to a tenth would contradict the warning: at 62.5 kHz,
    SF 10, CR 4/6 the advert of a name of 31 bytes and a long message take 10.04 s, which reads
    10.0 s, more than 10 s. The airtimes go to the hundredth, as the table of presets in
    configuration.md, and the burst as configured, as probe prints it."""
    radio = EmulatedRadio(spreading_factor=10, coding_rate=coding_rate, name=LONG_NAME)

    async def main() -> None:
        async with running(config(airtime=burst), radio, tmp_path):
            pass

    with caplog.at_level(logging.INFO):
        scenario(main)
    said = [r.getMessage() for r in caplog.records if "more than airtime.burst_s" in r.getMessage()]
    assert said == warnings


def test_an_advert_longer_than_the_burst_is_refused(tmp_path: Path) -> None:
    """At SF 12 the advert takes longer than the burst holds: it could never be paid."""
    radio = EmulatedRadio(spreading_factor=12)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "airtime_budget")
            assert radio.adverts == []

    scenario(main)


@pytest.mark.parametrize("spreading_factor", [8, 11])
def test_after_a_restart_with_an_empty_budget_the_reserve_is_not_spent(
    tmp_path: Path, spreading_factor: int
) -> None:
    """A start grants the level of one long message, at most the burst (ARC-005): never enough
    for an advert beside it, so a restart funds no advert, also at a slow preset (SF 11), where
    that level is the full burst."""
    radio = EmulatedRadio(spreading_factor=spreading_factor)
    slow = "budget_s_per_hour = 0.001"
    longest = direct_attempt_airtime_s(
        MAX_TEXT_BYTES, 0, True, meshcore_lora(62_500, spreading_factor, 8)
    )

    async def main() -> None:
        async with running(config(airtime=slow), radio, tmp_path) as (bridge, _b, _n):
            budget = bridge.outbox.budget
            budget.consume(budget.available_s(time.monotonic()), time.monotonic())
        async with running(config(airtime=slow), radio, tmp_path) as (bridge, bus, _n):
            assert bridge.outbox.budget.available_s(time.monotonic()) == pytest.approx(
                min(longest, 10.0), abs=0.01
            )
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "airtime_budget")

    scenario(main)


@pytest.mark.parametrize(("ahead", "sent"), [(61, False), (60, True), (-30, True), (-3600, True)])
def test_a_radio_clock_ahead_by_more_than_a_minute_is_refused(
    tmp_path: Path, ahead: int, sent: bool
) -> None:
    """Read afresh before the advert: nodes keep the newest advert time of a contact, and would
    ignore the radio's later adverts (BaseChatMesh.cpp:133-136). Only a clock ahead counts: one
    behind, as with `set_clock = false`, still sends."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            radio.clock = int(NOW) + ahead
            ask(bus)
            event = await outcome(bus)
            if sent:
                assert event["event_type"] == "sent"
            else:
                assert (event["event_type"], event["reason"]) == ("refused", "clock_ahead")
                assert radio.adverts == []

    scenario(main)


def test_a_radio_lost_while_its_clock_is_read_is_no_radio(tmp_path: Path) -> None:
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            radio.drop_on.add(Command.GET_DEVICE_TIME)
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("refused", "no_radio")
            assert radio.adverts == []

    scenario(main)


def test_a_clock_the_radio_does_not_tell_is_clock_unknown(tmp_path: Path) -> None:
    """The radio answers the clock read with an error and stays connected: the gateway never
    sends with a clock it did not check, and says why."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            session = bridge.radio.live()
            radio.errors[Command.GET_DEVICE_TIME] = 6  # once: illegal_arg
            since = len(radio.received)
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"], event["next_at"]) == (
                "refused",
                "clock_unknown",
                None,
            )
            assert written(radio, since) == [Command.GET_DEVICE_TIME]
            assert bridge.radio.live() is session  # still connected
            assert bridge.outbox.budget.used_s(time.monotonic()) == 0
            ask(bus)
            assert (await outcome(bus, 2))["event_type"] == "sent"

    scenario(main)


def test_a_radio_lost_before_the_worker_takes_the_request_is_no_radio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The radio can go between the checks and the worker: refused, nothing written, nothing
    counted."""
    radio = EmulatedRadio()
    real = advertiser_module.Advertiser._checked

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):

            def checked(self: advertiser_module.Advertiser, request: AdvertRequest) -> RadioPort:
                session = real(self, request)
                monkeypatch.setattr(bridge.radio, "live", lambda: None)  # gone right after
                return session

            monkeypatch.setattr(advertiser_module.Advertiser, "_checked", checked)
            since = len(radio.received)
            ask(bus)
            event = await outcome(bus)
            monkeypatch.undo()
            assert (event["event_type"], event["reason"], event["next_at"]) == (
                "refused",
                "no_radio",
                None,
            )
            assert written(radio, since) == []
            assert bridge.outbox.budget.used_s(time.monotonic()) == 0

    scenario(main)


class StandIn:
    """Another radio's session, live in place of the one a request was checked on."""

    def __init__(self, info: Any) -> None:
        self.info = info
        self.calls: list[str] = []

    async def read_clock_offset(self) -> int:
        self.calls.append("clock")
        return 0

    async def send_self_advert(self, *, unless: Any = None) -> bool:
        self.calls.append("claim")
        if unless is not None and unless():
            return False
        self.calls.append("advert")
        return True


def test_a_radio_connected_again_before_the_worker_is_no_radio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The link reconnected, perhaps to another radio, between the checks and the worker: the
    request was checked on the session that is gone, so nothing is read or written on the new
    one, also when its firmware is tested."""
    radio = EmulatedRadio()
    real = advertiser_module.Advertiser._checked

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            live = bridge.radio.live()
            assert live is not None
            other = StandIn(live.info)

            def checked(self: advertiser_module.Advertiser, request: AdvertRequest) -> RadioPort:
                session = real(self, request)
                monkeypatch.setattr(bridge.radio, "live", lambda: other)
                return session

            monkeypatch.setattr(advertiser_module.Advertiser, "_checked", checked)
            ask(bus)
            event = await outcome(bus)
            monkeypatch.undo()
            assert (event["event_type"], event["reason"]) == ("refused", "no_radio")
            assert other.calls == []
            assert bridge.outbox.budget.used_s(time.monotonic()) == 0

    scenario(main)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"self_info": {"advert_location": 1}}, "advert_location"),
        ({"self_info": {"name": ""}}, "no_name"),
        ({"device": {"firmware_code": 15}}, "untested_firmware"),
    ],
)
def test_the_claim_checks_the_radio_again_before_the_advert(
    tmp_path: Path, change: dict[str, dict[str, Any]], reason: str
) -> None:
    """What the radio reported can change while its clock is read (a settings read after a
    write): once the advert holds the radio, its position policy, its name and its firmware are
    checked again. Nothing is written, charged or started."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            session = bridge.radio.live()
            assert session is not None
            radio.held.add(Command.GET_DEVICE_TIME)
            since = len(radio.received)
            ask(bus)
            await until(lambda: Command.GET_DEVICE_TIME in radio.commands()[since:])
            info = session.info
            assert info is not None
            parts = {
                part: dataclasses.replace(getattr(info, part), **fields)
                for part, fields in change.items()
            }
            session.info = dataclasses.replace(info, **parts)
            radio.release(Command.GET_DEVICE_TIME)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"], event["next_at"]) == (
                "refused",
                reason,
                None,
            )
            await asyncio.sleep(0.05)
            assert written(radio, since) == [Command.GET_DEVICE_TIME]
            assert bridge.outbox.budget.used_s(time.monotonic()) == 0

    scenario(main)


def test_a_session_closed_before_the_advert_is_written_is_no_radio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session ended while the advert waited for the radio: nothing was written, so the
    request is refused, nothing is charged and the 10 minutes do not start."""
    radio = EmulatedRadio()
    real = CompanionSession.send_self_advert
    closed = {"times": 1}

    async def send(session: CompanionSession, *, unless: Any = None) -> bool:
        if closed["times"]:
            closed["times"] -= 1
            raise NotSentError("session closed")
        return await real(session, unless=unless)

    monkeypatch.setattr(CompanionSession, "send_self_advert", send)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            ask(bus)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"], event["next_at"]) == (
                "refused",
                "no_radio",
                None,
            )
            assert bridge.outbox.budget.used_s(time.monotonic()) == 0
            ask(bus)
            assert (await outcome(bus, 2))["event_type"] == "sent"
            assert radio.adverts == [b"\x07"]

    scenario(main)


# --- failed ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("refusal", "reason"), [("errors", "table_full"), ("disabled", "disabled")]
)
def test_a_radio_refusal_fails_with_its_name_and_counts_for_nothing(
    tmp_path: Path, refusal: str, reason: str
) -> None:
    """The radio built no advert (ERR only when it had no packet buffer, MyMesh.cpp:1304-1316):
    its airtime is given back, its level stored, and the 10 minutes do not start; the same
    request, id and all, goes at once."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            budget = bridge.outbox.budget
            before = budget.available_s(time.monotonic())
            if refusal == "errors":
                radio.errors[Command.SEND_SELF_ADVERT] = 3
            else:
                radio.disabled.add(Command.SEND_SELF_ADVERT)
            ask(bus, {"id": "welcome"})
            event = await outcome(bus)
            assert event == {
                "event_type": "failed",
                "id": "welcome",
                "source": "request",
                "reason": reason,
                "name": "Bridge",
                "airtime_ms": None,
                "next_at": None,
            }
            assert budget.used_s(time.monotonic()) == pytest.approx(0)
            assert budget.available_s(time.monotonic()) == pytest.approx(before, abs=0.01)
            level = AirtimeLevel(run_state(tmp_path)).load(NOW)
            assert level is not None
            assert level[0] == pytest.approx(before, abs=0.01)
            radio.disabled.clear()
            ask(bus, {"id": "welcome"})
            again = await outcome(bus, 2)
            assert (again["event_type"], again["id"]) == ("sent", "welcome")
            assert budget.used_s(time.monotonic()) == pytest.approx(BRIDGE_S)

    scenario(main)


def test_a_connection_lost_after_the_write_fails_outcome_unknown(tmp_path: Path) -> None:
    """The advert may have gone out: the 10 minutes and the airtime count, and a copy of the
    request is still ignored."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            lost = bridge.radio.session
            radio.drop_on.add(Command.SEND_SELF_ADVERT)
            ask(bus, {"id": "x1"})
            event = await outcome(bus)
            assert (event["event_type"], event["reason"]) == ("failed", "outcome_unknown")
            assert (event["name"], event["next_at"]) == ("Bridge", iso(NOW + 600))
            assert event["airtime_ms"] == round(BRIDGE_S * 1000)
            await until(lambda: bridge.radio.live() not in (None, lost))
            ask(bus, {"id": "x1"})  # a copy: no event
            ask(bus)
            soon = await outcome(bus, 2)
            assert (soon["event_type"], soon["reason"]) == ("refused", "too_soon")
            await asyncio.sleep(0.05)
            assert len(events(bus)) == 2
            assert bridge.outbox.budget.used_s(time.monotonic()) == pytest.approx(BRIDGE_S)

    scenario(main)


def test_a_bug_fails_internal_error_and_the_requests_go_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A bug in the checks or in the worker ends its request with `failed`, logged with its
    traceback; the next request is handled."""
    radio = EmulatedRadio()
    monkeypatch.setattr(advertiser_module, "INTERVAL_S", 0.0)
    real_bytes = self_advert_bytes
    real_read = CompanionSession.read_clock_offset
    bugs = {"checks": 1, "worker": 1}

    def estimate(name_bytes: int) -> int:
        if bugs["checks"]:
            bugs["checks"] -= 1
            raise RuntimeError("a bug in the checks")
        return real_bytes(name_bytes)

    async def read(session: CompanionSession) -> int:
        if bugs["worker"]:
            bugs["worker"] -= 1
            raise RuntimeError("a bug in the worker")
        return await real_read(session)

    monkeypatch.setattr(advertiser_module, "self_advert_bytes", estimate)
    monkeypatch.setattr(CompanionSession, "read_clock_offset", read)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            for count, expected in ((1, "failed"), (2, "failed"), (3, "sent")):
                ask(bus, {"id": f"r{count}"})
                event = await outcome(bus, count)
                assert (event["event_type"], event["id"]) == (expected, f"r{count}")
                assert event["source"] == "request"
                if expected == "failed":
                    assert event["reason"] == "internal_error"
                    assert (event["name"], event["airtime_ms"]) == (None, None)
            assert radio.adverts == [b"\x07"]

    with caplog.at_level(logging.ERROR):
        scenario(main)
    traced = [r for r in caplog.records if r.exc_info and "advert request" in r.getMessage()]
    assert len(traced) == 2


def test_a_bug_in_the_checks_still_says_when_the_next_advert_may_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`next_at` is null only when no advert was written in the last 10 minutes: also the event
    of a bug in a check before `too_soon` says when the next one may go."""
    radio = EmulatedRadio()
    real = advertiser_module.Advertiser._radio_refusal
    bugs = {"left": 0}

    def refusal(advertiser: advertiser_module.Advertiser, info: Any) -> str | None:
        if bugs["left"]:
            bugs["left"] -= 1
            raise RuntimeError("a bug in the checks")
        return real(advertiser, info)

    monkeypatch.setattr(advertiser_module.Advertiser, "_radio_refusal", refusal)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus, {"id": "r1"})
            assert (await outcome(bus))["event_type"] == "sent"
            bugs["left"] = 1
            ask(bus, {"id": "r2"})
            event = await outcome(bus, 2)
            assert (event["event_type"], event["reason"]) == ("failed", "internal_error")
            assert event["next_at"] == iso(NOW + 600)

    scenario(main)


# --- every request one event ----------------------------------------------------------------------


def test_a_copy_of_a_request_in_progress_or_sent_gets_no_second_event(tmp_path: Path) -> None:
    """A QoS 1 resend of the command line's request: the same id, ignored for 10 minutes."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            radio.held.add(Command.GET_DEVICE_TIME)
            since = len(radio.received)
            ask(bus, {"id": "cli-1a2b3c4d"})
            await until(lambda: Command.GET_DEVICE_TIME in radio.commands()[since:])
            ask(bus, {"id": "cli-1a2b3c4d"})  # while the first is in progress
            await asyncio.sleep(0.05)
            radio.release(Command.GET_DEVICE_TIME)
            assert (await outcome(bus))["event_type"] == "sent"
            ask(bus, {"id": "cli-1a2b3c4d"})  # after it was sent
            ask(bus, {"id": "cli-5e6f7a8b"})  # another request: too soon
            second = await outcome(bus, 2)
            assert (second["id"], second["reason"]) == ("cli-5e6f7a8b", "too_soon")
            assert len(events(bus)) == 2
            assert radio.adverts == [b"\x07"]

    scenario(main)


def test_a_copy_is_a_request_of_its_own_after_ten_minutes(tmp_path: Path) -> None:
    """The ids are kept for 10 minutes: the same id after them is a new request."""
    radio = EmulatedRadio()
    clock = Clock()

    async def main() -> None:
        async with running(config(), radio, tmp_path, monotonic=clock) as (_, bus, _n):
            ask(bus, {"id": "x1"})
            assert (await outcome(bus))["event_type"] == "sent"
            clock.offset += 600
            ask(bus, {"id": "x1"})
            again = await outcome(bus, 2)
            assert (again["id"], again["event_type"]) == ("x1", "sent")
            assert radio.adverts == [b"\x07", b"\x07"]

    scenario(main)


def test_a_request_refused_after_its_checks_is_no_copy(tmp_path: Path) -> None:
    """Refused by the worker, nothing written: the same id after the cause is gone is a request
    of its own, with its own event (an automation with a fixed id, a client trying again)."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            radio.clock = int(NOW) + 120
            ask(bus, {"id": "welcome"})
            first = await outcome(bus)
            assert (first["event_type"], first["reason"]) == ("refused", "clock_ahead")
            radio.clock = int(NOW)
            ask(bus, {"id": "welcome"})
            again = await outcome(bus, 2)
            assert (again["event_type"], again["id"]) == ("sent", "welcome")
            assert radio.adverts == [b"\x07"]

    scenario(main)


def test_the_radio_work_of_requests_is_limited(tmp_path: Path) -> None:
    """Each request that passes its checks reads the radio's clock: while the worker refuses
    them, at most WORK_BURST in a row, then one a minute; the rest are refused before the
    radio is asked."""
    radio = EmulatedRadio()
    burst = int(advertiser_module.WORK_BURST)

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            radio.clock = int(NOW) + 120  # each request is taken, then refused by the worker
            since = len(radio.received)
            for count in range(1, burst + 1):
                ask(bus)
                assert (await outcome(bus, count))["reason"] == "clock_ahead"
            reads = written(radio, since)
            ask(bus)
            limited = await outcome(bus, burst + 1)
            assert (limited["event_type"], limited["reason"]) == ("refused", "rate_limited")
            await asyncio.sleep(0.05)
            assert written(radio, since) == reads == [Command.GET_DEVICE_TIME] * burst

    scenario(main)


def test_every_request_ends_in_one_event_in_order(tmp_path: Path) -> None:
    radio = EmulatedRadio()
    payloads: list[tuple[bytes, bool]] = [
        (b"\xff", False),
        (b'{"id": "a"}', False),
        (b'{"id": "b"}', True),
        (b'{"id": "c"}', False),
        (b"", False),
        (b'{"id": "d"}', False),
    ]

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            for count, (payload, retained) in enumerate(payloads, 1):
                ask(bus, payload, retained=retained)
                await outcome(bus, count)
            await asyncio.sleep(0.1)
            got = [(e["id"] if len(e["id"]) < 8 else "*", e["event_type"]) for e in events(bus)]
            assert got == [
                ("*", "refused"),
                ("a", "sent"),
                ("b", "refused"),
                ("c", "refused"),
                ("*", "refused"),
                ("d", "refused"),
            ]
            assert {e["source"] for e in events(bus)} == {"request"}

    scenario(main)


def test_refused_events_are_limited_and_counted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (bridge, bus, _n):
            for _ in range(150):
                ask(bus, b"\xff")
            await asyncio.sleep(0.3)
            assert 100 <= len(events(bus)) <= 110
            bridge.advertiser.report_unpublished()

    with caplog.at_level(logging.WARNING):
        scenario(main)
    assert "advert events of refused requests not published" in caplog.text


# --- Enrolling requests (ADR 0038) --------------------------------------------------------------

ENROLLING = f"{ROOT}/enrolling"


def enrolling_documents(bus: FakeBus) -> list[dict[str, Any]]:
    return [json.loads(p) for t, p, _ in bus.published if t == ENROLLING]


@pytest.mark.parametrize(
    "payload",
    [
        {"enrolling": 1},
        {"enrolling": None},
        {"enrolling": "maybe"},
        {"enrolling": "ON"},
        {"enrolling": {"state": "on"}},
        {"enrolling": ["on"]},
        {"enrolling": "on", "id": "bad id"},
        {"enrolling": "on", "id": 5},
    ],
    ids=["number", "null", "word", "upper", "object", "list", "bad-id", "id-number"],
)
def test_an_enrolling_request_in_a_wrong_form_is_refused_as_a_request(
    tmp_path: Path, payload: dict[str, Any]
) -> None:
    """A JSON request with the key `enrolling` is Enrolling's, whatever its value: anything but
    `on`, `extend` or `off`, or a bad id, ends in an `advert` event `refused` `invalid_request`
    with the source `request`. Nothing is written to the radio or the state file, and no window
    opens."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            since, documents = len(radio.received), len(enrolling_documents(bus))
            ask(bus, payload)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"], event["source"]) == (
                "refused",
                "invalid_request",
                "request",
            )
            await asyncio.sleep(0.05)
            assert written(radio, since) == []
            assert len(enrolling_documents(bus)) == documents
            assert on_disk(tmp_path) == Stored()

    scenario(main)


def test_a_retained_enrolling_request_is_refused_with_its_id(tmp_path: Path) -> None:
    """A left-over on the broker opens no window at each connect."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus, {"enrolling": "on", "id": "old"}, retained=True)
            event = await outcome(bus)
            assert (event["event_type"], event["reason"], event["id"], event["source"]) == (
                "refused",
                "retained",
                "old",
                "request",
            )
            await asyncio.sleep(0.05)
            assert radio.adverts == []
            assert in_memory(tmp_path).until is None

    scenario(main)


def test_enrolling_requests_beyond_a_burst_of_30_are_rate_limited(tmp_path: Path) -> None:
    """Each one taken is written to the state file at once: one a second beyond a burst of 30,
    as the telemetry requests. The refusal is an `advert` event of the request; the advert
    requests' own limit is not touched."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            for number in range(31):
                ask(bus, {"enrolling": "off", "id": f"r{number}"})
            event = await outcome(bus)
            assert (event["event_type"], event["reason"], event["id"], event["source"]) == (
                "refused",
                "rate_limited",
                "r30",
                "request",
            )
            await asyncio.sleep(0.05)
            assert len(events(bus)) == 1  # the 30 taken end in the document, not in an event
            assert enrolling_documents(bus)[-1]["id"] == "r29"
            ask(bus)  # an advert request still has its own radio work
            assert (await outcome(bus, 2))["event_type"] == "sent"

    scenario(main)


def test_an_enrolling_request_without_an_id_gets_one_in_the_document(tmp_path: Path) -> None:
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus, {"enrolling": "off"})
            document = await bus.wait_for("/enrolling", lambda d: d["id"] is not None)
            assert re.fullmatch(r"[0-9a-f]{8}", document["id"])
            assert document["state"] == "off"
            await asyncio.sleep(0.05)
            assert events(bus) == []

    scenario(main)


@pytest.mark.parametrize(
    "payload",
    [b"send", b'{"id": "x"}', b"[1]", b'{"enrolment": "on"}', b'"enrolling"'],
    ids=["text", "id", "list", "other-key", "string"],
)
def test_a_request_without_the_key_enrolling_is_an_advert_request_as_before(
    tmp_path: Path, payload: bytes
) -> None:
    """Only a JSON object with the key `enrolling` asks for Enrolling (ADR 0038)."""
    radio = EmulatedRadio()

    async def main() -> None:
        async with running(config(), radio, tmp_path) as (_, bus, _n):
            ask(bus, payload)
            event = await outcome(bus)
            assert (event["event_type"], event["source"]) == ("sent", "request")
            assert all(d["state"] == "off" for d in enrolling_documents(bus))
            assert in_memory(tmp_path).until is None

    scenario(main)
