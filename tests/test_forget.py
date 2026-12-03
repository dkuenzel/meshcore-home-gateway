"""Forgetting a contact (ADR 0037): a remove with `forget` deletes what the gateway keeps of the
contact, in one fan-out with a journal in the state file; only what the record lists stays."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from meshcore_home_gateway import outbox as outbox_module
from meshcore_home_gateway.core.commands import Refusal
from meshcore_home_gateway.core.contacts import Contact
from meshcore_home_gateway.core.model import (
    DeliveryEvent,
    DeliveryState,
    InboundMessage,
    MessageKind,
    Target,
)
from meshcore_home_gateway.history import History
from meshcore_home_gateway.observer import Observer
from meshcore_home_gateway.ports import ContactsRead
from meshcore_home_gateway.state import (
    EXCLUSIONS_FILE,
    AdvertChecks,
    CommandLedger,
    CompanionAges,
    CurrentDocuments,
    ForgetJournal,
    JsonStateFile,
    RetainedKeys,
    TelemetryExclusions,
)
from tests.bridge_harness import (
    ALICE,
    BOB,
    NOW,
    FakeBus,
    fast_timers,  # noqa: F401 - autouse
    make_config,
    new_run,
    run_state,
    running,
    scenario,
)
from tests.radio_emulator import LPP_FULL, EmulatedRadio
from tests.test_contact_manager import contact_writes, request, result
from tests.test_observer import DAVE, ROOT, TOPICS, Clock, answer, last, table

KEY, OTHER = DAVE.public_key.hex(), BOB.public_key.hex()
COUNTS = {  # the history's rows of a key, by table
    "message": "SELECT COUNT(*) FROM message WHERE contact_key = ?",
    "position": "SELECT COUNT(*) FROM position WHERE contact_key = ?",
    "reading": "SELECT COUNT(*) FROM reading WHERE contact_key = ?",
    "node": "SELECT COUNT(*) FROM node WHERE key = ?",
}
NONE_LEFT = dict.fromkeys(COUNTS, 0)
_OPENED: list[History] = []  # closed after each test


@pytest.fixture(autouse=True)
def closed_histories() -> Iterator[None]:
    yield
    while _OPENED:
        _OPENED.pop().close()


def gateway_on(
    tmp_path: Path, clock: Clock, *, history: bool = True, crash: bool = False
) -> tuple[Observer, FakeBus]:
    """An observer with every store the service gives it, on the state directory `tmp_path`
    (a run after the last one there stopped, or `crash`ed), after the radio connected."""
    store = new_run(tmp_path, crash=crash)
    bus = FakeBus()
    opened = History.open(tmp_path / "history.sqlite3") if history else None
    if opened is not None:
        _OPENED.append(opened)
    observer = Observer(
        bus,
        TOPICS,
        history=opened,
        retained=RetainedKeys(store, "contacts"),
        exclusions=TelemetryExclusions(tmp_path / EXCLUSIONS_FILE, household=True),
        current=CurrentDocuments(store),
        advert_checks=AdvertChecks(store),
        companions=CompanionAges(store),
        journal=ForgetJournal(store),
        wall_clock=clock,
    )
    observer.radio_connected(100, None)
    return observer, bus


def talk(observer: Observer, clock: Clock, key: str, name: str) -> None:
    """A message from the contact, one to it, and an answer with a position and readings."""
    clock.now += 10
    message = InboundMessage(
        MessageKind.CONTACT, f"hi from {name}", int(clock.now), clock.now, sender_prefix=key[:12]
    )
    observer.message(message, Contact(key, name))
    target = Target(key, MessageKind.CONTACT, public_key=key)
    delivered = DeliveryEvent(
        f"to-{name}", key, DeliveryState.CONFIRMED, text=f"hello {name}", attempt=1
    )
    observer.delivery(delivered, target)
    observer.telemetry(key, answer(clock.now, LPP_FULL))


def rows(path: Path, key: str) -> dict[str, int]:
    """The history's rows of the key, by table."""
    db = sqlite3.connect(path)
    try:
        counts = {table: db.execute(sql, (key,)).fetchone()[0] for table, sql in COUNTS.items()}
    finally:
        db.close()
    return counts


def everywhere(tmp_path: Path, key: str) -> list[str]:
    """The files of the state directory that name the key."""
    return sorted(
        path.name
        for path in tmp_path.iterdir()
        if path.suffix == ".json" and key in path.read_text(encoding="utf-8")
    )


def events(bus: FakeBus) -> list[dict[str, Any]]:
    return bus.payloads(f"{ROOT}/contact")


def filled(tmp_path: Path, clock: Clock) -> tuple[Observer, FakeBus]:
    """Dave and Bob on the radio, included for telemetry, both with messages, positions and
    readings, heard, their presence and current documents stored."""
    observer, bus = gateway_on(tmp_path, clock)
    for key in (KEY, OTHER):
        assert observer.exclusions.include(key)
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    talk(observer, clock, KEY, "Dave")
    talk(observer, clock, OTHER, "Bob")
    observer.telemetry_state = lambda _key: "answering"
    observer.tick()
    assert run_state(tmp_path).flush()
    assert everywhere(tmp_path, KEY) == ["state.json", EXCLUSIONS_FILE]
    return observer, bus


def test_a_forget_leaves_the_key_only_where_adr_0037_lists_it(tmp_path: Path) -> None:
    """The record's confirmation: after the radio confirmed the removal, the history, the
    recent messages, the heard node, the state file and the marks no longer name Dave; Bob's
    stay as they were. The listeners hear of it (the outbox, the poller, the contact manager,
    the devices, the refused commands), and the event says it ran."""
    clock = Clock(NOW)
    observer, bus = filled(tmp_path, clock)
    heard: list[str] = []
    observer.on_forget.append(heard.append)
    history = tmp_path / "history.sqlite3"
    kept = rows(history, OTHER)
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert events(bus)[-1] == {
        "event_type": "removed",
        "key": KEY,
        "prefix": KEY[:12],
        "name": "Dave",
        "type": "chat",
        "request": "remove",
        "id": "rm",
        "reason": None,
        "forgotten": True,
    }
    assert heard == [KEY]
    assert rows(history, KEY) == NONE_LEFT
    assert rows(history, OTHER) == kept
    shown = last(bus, f"{ROOT}/history")["messages"]
    assert {m["contact_key"] for m in shown} == {OTHER}
    assert all(n["key"] != KEY for n in last(bus, f"{ROOT}/nodes")["nodes"])
    assert KEY not in observer.mesh.nodes
    assert everywhere(tmp_path, KEY) == []
    assert everywhere(tmp_path, OTHER) == ["state.json", EXCLUSIONS_FILE]
    assert observer.exclusions.included == {OTHER}
    # a late result of a message that was on the air writes nothing back
    late = DeliveryEvent("late", KEY, DeliveryState.FAILED, text="on the air", attempt=3)
    observer.delivery(late, Target(KEY, MessageKind.CONTACT, public_key=KEY))
    assert rows(history, KEY)["message"] == 0
    assert all(m["contact_key"] != KEY for m in last(bus, f"{ROOT}/history")["messages"])


def test_a_plain_remove_forgets_nothing(tmp_path: Path) -> None:
    """As before ADR 0037: the history keeps the contact, which becomes a heard node; the
    event says nothing was forgotten."""
    clock = Clock(NOW)
    observer, bus = filled(tmp_path, clock)
    before = rows(tmp_path / "history.sqlite3", KEY)
    observer.expect("removed", KEY, "remove", "rm")
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    event = events(bus)[-1]
    assert (event["event_type"], event["forgotten"], event["reason"]) == ("removed", False, None)
    assert rows(tmp_path / "history.sqlite3", KEY) == before
    assert KEY in observer.mesh.nodes
    assert observer.exclusions.included == {KEY, OTHER}


def test_other_events_carry_no_forgotten(tmp_path: Path) -> None:
    clock = Clock(NOW)
    _observer, bus = filled(tmp_path, clock)
    assert all(e["forgotten"] is None for e in events(bus) if e["event_type"] != "removed")


def test_a_former_contact_is_only_forgotten(tmp_path: Path) -> None:
    """A key no longer on the radio, heard lately: the steps run without the radio, and the
    event `forgotten` names it as the gateway heard it."""
    clock = Clock(NOW)
    observer, bus = filled(tmp_path, clock)
    observer.radio_event(ContactsRead(table(BOB), clock.now))  # removed without forgetting
    assert KEY in observer.mesh.nodes
    observer.forget_former(KEY, "f1")
    assert events(bus)[-1] == {
        "event_type": "forgotten",
        "key": KEY,
        "prefix": KEY[:12],
        "name": "Dave",
        "type": "chat",
        "request": "remove",
        "id": "f1",
        "reason": None,
        "forgotten": True,
    }
    assert rows(tmp_path / "history.sqlite3", KEY) == NONE_LEFT
    assert KEY not in observer.mesh.nodes
    assert everywhere(tmp_path, KEY) == []


def test_without_a_working_history_the_next_start_finishes_the_forget(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The history is off for a run: every other step runs, the event says `not_forgotten`,
    and the journal keeps the key. The next start with the history deletes its rows at the
    first table read, and the journal entry goes."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    assert observer.history is not None
    observer.history.close()
    observer, bus = gateway_on(tmp_path, clock, history=False)
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    event = events(bus)[-1]
    assert (event["forgotten"], event["reason"]) == (True, "not_forgotten")
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ((KEY, clock.now),)
    assert rows(tmp_path / "history.sqlite3", KEY)["message"] == 2
    clock.now += 60
    observer, bus = gateway_on(tmp_path, clock)
    with caplog.at_level(logging.INFO):
        observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert rows(tmp_path / "history.sqlite3", KEY) == NONE_LEFT
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()
    assert f"contact {KEY[:12]}: the forget begun at" in caplog.text
    assert all(m["contact_key"] != KEY for m in last(bus, f"{ROOT}/history")["messages"])


def test_a_crash_in_the_middle_is_finished_at_the_next_start(tmp_path: Path) -> None:
    """The journal entry is written first, at once: a run that stops before the history's
    rows went finishes it, and each step again changes nothing (idempotent)."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    ForgetJournal(run_state(tmp_path)).begin(KEY, clock.now)  # as the forget's first step
    assert observer.history is not None
    observer.history.close()
    observer, _bus = gateway_on(tmp_path, clock, crash=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert rows(tmp_path / "history.sqlite3", KEY)["message"] == 0
    assert everywhere(tmp_path, KEY) == []
    assert rows(tmp_path / "history.sqlite3", OTHER)["message"] == 2


def test_a_contact_on_the_radio_again_is_not_forgotten_at_the_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Added again while the gateway was stopped: the journal entry goes with a warning, and
    nothing is deleted; a new remove with forget forgets it."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    ForgetJournal(run_state(tmp_path)).begin(KEY, clock.now)
    assert observer.history is not None
    observer.history.close()
    observer, _bus = gateway_on(tmp_path, clock)
    with caplog.at_level(logging.WARNING):
        observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    assert rows(tmp_path / "history.sqlite3", KEY)["message"] == 2
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()
    assert f"contact {KEY[:12]} is on the radio again" in caplog.text


def test_a_contact_added_again_in_the_same_run_is_recorded_again(tmp_path: Path) -> None:
    """The key is held in memory after a forget only until the contact is added again."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    talk(observer, clock, KEY, "Dave")
    assert rows(tmp_path / "history.sqlite3", KEY)["message"] == 2


# --- the request, through the bridge -------------------------------------------------------------


def forgetting_observer(tmp_path: Path) -> Callable[[FakeBus], Observer]:
    """The observer of a run on `tmp_path`, with a history and the journal in its state file."""

    def build(bus: FakeBus) -> Observer:
        opened = History.open(tmp_path / "history.sqlite3")
        assert opened is not None
        _OPENED.append(opened)
        return Observer(
            bus,
            TOPICS,
            history=opened,
            journal=ForgetJournal(run_state(tmp_path)),
            wall_clock=lambda: NOW,
        )

    return build


def test_a_remove_with_forget_withdraws_the_queued_messages_and_strips_the_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The radio removes Dave, then the gateway forgets him: the message waiting behind the one
    on the air ends `failed` with `contact_forgotten`, `pending` no longer lists it, and his
    refused command keeps only the prefix. Bob's stays whole. The stop, which waits for the
    acknowledgement of the one on the air, keeps neither: not even its first, at-once save."""
    monkeypatch.setattr(outbox_module, "ACK_TIMEOUT_MIN_S", 5.0)  # the first stays on the air
    monkeypatch.setattr(outbox_module, "ACK_TIMEOUT_MAX_S", 5.0)
    monkeypatch.setattr(outbox_module, "STOP_OUTBOX_S", 1.0)
    state = tmp_path / "state.json"
    in_the_stop: list[str] = []
    radio = EmulatedRadio(contacts=[ALICE, BOB, DAVE], auto_ack=False)
    ledger = CommandLedger(new_run(tmp_path))  # a run before: a command each of them sent
    ledger.refusal(Refusal(NOW - 60, "sender_not_allowed", KEY[:12], KEY, "Dave"))
    ledger.refusal(Refusal(NOW - 30, "sender_not_allowed", OTHER[:12], OTHER, "Bob"))

    async def main() -> None:
        observer = forgetting_observer(tmp_path)
        async with running(make_config(), radio, tmp_path, observer=observer) as (_, bus, _n):
            bus.send(KEY, "on the air", contact=True)
            await bus.wait_for(f"{ROOT}/delivery", lambda d: d["event_type"] == "sent")
            bus.send(KEY, "waiting", contact=True)
            await bus.wait_for(f"{ROOT}/pending", lambda d: d["total"] == 2)
            request(bus, "remove", {"id": "rm", "forget": True}, key=KEY)
            event = await result(bus, "rm")
            assert (event["event_type"], event["forgotten"], event["reason"]) == (
                "removed",
                True,
                None,
            )
            withdrawn = await bus.wait_for(
                f"{ROOT}/delivery", lambda d: d["text"] == "waiting" and d["event_type"] != "queued"
            )
            assert (withdrawn["event_type"], withdrawn["reason"]) == ("failed", "contact_forgotten")
            pending = await bus.wait_for(f"{ROOT}/pending", lambda d: d["total"] == 1)
            assert [m["text"] for m in pending["messages"]] == ["on the air"]
            commands = last(bus, f"{ROOT}/refused_commands")["commands"]
            assert [(c["sender_key"], c["sender_name"]) for c in commands] == [
                (OTHER, "Bob"),
                (None, None),
            ]
            assert commands[1]["sender_prefix"] == KEY[:12]
            # while the stop waits for the acknowledgement, after the queue's at-once save
            loop = asyncio.get_running_loop()
            loop.call_later(0.5, lambda: in_the_stop.append(state.read_text(encoding="utf-8")))

    scenario(main)
    assert len(in_the_stop) == 1
    assert KEY not in in_the_stop[0]
    assert KEY not in state.read_text(encoding="utf-8")


def test_a_former_contact_is_forgotten_and_the_radio_is_not_written(tmp_path: Path) -> None:
    radio = EmulatedRadio(contacts=[ALICE, BOB])

    async def main() -> None:
        observer = forgetting_observer(tmp_path)
        async with running(make_config(), radio, tmp_path, observer=observer) as (_, bus, _n):
            radio.advertise(DAVE)
            await bus.wait_for(f"{ROOT}/nodes", lambda d: any(n["key"] == KEY for n in d["nodes"]))
            request(bus, "remove", {"id": "f1", "forget": True}, key=KEY)
            event = await bus.wait_for(f"{ROOT}/contact", lambda e: e["id"] == "f1")
            assert (event["event_type"], event["name"], event["forgotten"]) == (
                "forgotten",
                "Dave",
                True,
            )
            assert all(n["key"] != KEY for n in last(bus, f"{ROOT}/nodes")["nodes"])
            assert contact_writes(radio) == []

    scenario(main)
    assert rows(tmp_path / "history.sqlite3", KEY) == NONE_LEFT


@pytest.mark.parametrize(
    ("key", "body", "reason"),
    [
        (KEY, {"forget": "yes"}, "invalid_request"),  # the envelope before the key
        (KEY, {"forget": 1}, "invalid_request"),
        (ALICE.public_key.hex(), {"forget": True}, "protected"),
    ],
)
def test_a_remove_with_forget_is_refused_with_its_reason(
    tmp_path: Path, key: str, body: dict[str, Any], reason: str
) -> None:
    radio = EmulatedRadio(contacts=[ALICE, BOB, DAVE])

    async def main() -> None:
        async with running(make_config(), radio, tmp_path) as (_, bus, _n):
            request(bus, "remove", body, key=key)
            event = await bus.wait_for(f"{ROOT}/contact", lambda e: e["event_type"] == "refused")
            named = None if reason == "invalid_request" else key
            assert (event["reason"], event["key"], event["request"]) == (reason, named, "remove")
            assert contact_writes(radio) == []

    scenario(main)
