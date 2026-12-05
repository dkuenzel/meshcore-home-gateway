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
from meshcore_home_gateway import wiring
from meshcore_home_gateway.core.commands import Refusal
from meshcore_home_gateway.core.contacts import Contact
from meshcore_home_gateway.core.model import (
    DeliveryEvent,
    DeliveryState,
    InboundMessage,
    MessageKind,
    Target,
)
from meshcore_home_gateway.drafts import Drafts
from meshcore_home_gateway.enrolling import Enrolling
from meshcore_home_gateway.history import History
from meshcore_home_gateway.mqtt.contact_devices import ContactDevices
from meshcore_home_gateway.mqtt.homie import HomieDevice
from meshcore_home_gateway.observer import Observer
from meshcore_home_gateway.ports import ContactsRead
from meshcore_home_gateway.protocol.codes import Command
from meshcore_home_gateway.state import (
    EXCLUSIONS_FILE,
    AdvertChecks,
    CommandLedger,
    CompanionAges,
    ContactDeviceRecords,
    CurrentDocuments,
    EnrollingRecord,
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
from tests.test_homie import Timers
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
    tmp_path: Path, clock: Clock, *, history: bool = True, off: bool = False, crash: bool = False
) -> tuple[Observer, FakeBus]:
    """An observer with every store the service gives it, on the state directory `tmp_path`
    (a run after the last one there stopped, or `crash`ed), after the radio connected. Without
    `history` it has none that works (enabled, but its file could not be opened); with `off`,
    `[history] enabled = false`: no history, and the file's path for a forget, as the wiring
    gives it."""
    store = new_run(tmp_path, crash=crash)
    bus = FakeBus()
    opened = History.open(tmp_path / "history.sqlite3") if history and not off else None
    if opened is not None:
        _OPENED.append(opened)
    observer = Observer(
        bus,
        TOPICS,
        history=opened,
        history_file=tmp_path / "history.sqlite3" if off else None,
        retained=RetainedKeys(store, "contacts"),
        exclusions=TelemetryExclusions(tmp_path / EXCLUSIONS_FILE, household=True),
        current=CurrentDocuments(store),
        advert_checks=AdvertChecks(store),
        companions=CompanionAges(store),
        journal=ForgetJournal(store),
        wall_clock=clock,
    )
    observer.show_channels(lambda _index: True)  # as the wiring does at every start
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


def everywhere(tmp_path: Path, key: str, bus: FakeBus | None = None) -> list[str]:
    """The files of the state directory that name the key; with `bus`, also the topics whose
    retained message, as the broker holds it, names it in the topic or the payload."""
    files = sorted(
        path.name
        for path in tmp_path.iterdir()
        if path.suffix == ".json" and key in path.read_text(encoding="utf-8")
    )
    if bus is None:
        return files
    held = {topic: payload for topic, payload, retained in bus.published if retained}
    return files + sorted(t for t, p in held.items() if p and (key in t or key.encode() in p))


# The sections of state.json that may name a forgotten key, by the rules of ADR 0037: the
# newest accepted command time of a former command sender protects someone (a replay), and the
# removal of its device carries the removal out, until Home Assistant's next start takes it.
# Any other section that keeps the key fails the fixture test.
STAYS = ["command_timestamps", "ha_contact_devices"]


def events(bus: FakeBus) -> list[dict[str, Any]]:
    return bus.payloads(f"{ROOT}/contact")


def filled(tmp_path: Path, clock: Clock) -> tuple[Observer, FakeBus]:
    """Dave and Bob on the radio, included for telemetry, both with messages, positions and
    readings, heard, their presence and current documents stored."""
    observer, bus = gateway_on(tmp_path, clock)
    fill(tmp_path, observer, clock)
    return observer, bus


def fill(tmp_path: Path, observer: Observer, clock: Clock) -> None:
    """filled() on an observer the test has wired."""
    for key in (KEY, OTHER):
        assert observer.exclusions.include(key)
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    talk(observer, clock, KEY, "Dave")
    talk(observer, clock, OTHER, "Bob")
    observer.telemetry_state = lambda _key: "answering"
    observer.tick()
    assert run_state(tmp_path).flush()
    assert everywhere(tmp_path, KEY) == ["state.json", EXCLUSIONS_FILE]


def test_a_forget_leaves_the_key_only_where_adr_0037_lists_it(tmp_path: Path) -> None:
    """The record's confirmation: after the radio confirmed the removal, the history, the
    recent messages, the heard node, the state file, the marks and the retained topics no
    longer name Dave; Bob's stay as they were. The listeners hear of it (the outbox, the poller,
    the contact manager, the devices, the refused commands), and the event says it ran. In the
    state file only the sections of STAYS name him: of his device only its removal, until Home
    Assistant's next start takes it, and of the ledger of commands only his newest command
    time; Enrolling's list of the devices added during a window (ADR 0038) no longer does. His
    device, his Homie node and his draft are cleared on the broker."""
    clock = Clock(NOW)
    observer, bus = gateway_on(tmp_path, clock)
    store = run_state(tmp_path)
    ledger = CommandLedger(store)  # both sent commands, one of them with a wrong code
    for key, name in ((KEY, "Dave"), (OTHER, "Bob")):
        ledger.record(key, int(NOW) - 60, code_step=int(NOW) // 30 - 2)
        ledger.code_failure(key, NOW - 30)
        ledger.refusal(Refusal(NOW - 20, "wrong_code", key[:12], key, name))
    # Home Assistant's devices and drafts and the Homie device, as the wiring connects them
    config, timers = make_config(), Timers()
    records = ContactDeviceRecords(store)
    devices = ContactDevices(config, TOPICS, bus, records, wall_clock=clock)
    drafts = Drafts(
        config,
        TOPICS,
        bus,
        lambda _request: DeliveryState.QUEUED,
        monotonic=lambda: clock.now,
        call_later=timers.call_later,
    )
    homie = HomieDevice(
        "radio1",
        "MeshCore radio",
        50,
        TOPICS,
        publish=bus.publish,
        send=lambda _request: None,
        call_later=timers.call_later,
    )
    enrolling = Enrolling(
        EnrollingRecord(store), bus, TOPICS, monotonic=lambda: clock.now, wall_clock=clock
    )
    devices.on_writable.append(drafts.contacts)
    observer.on_contacts.append(devices.update)
    observer.on_contacts.append(enrolling.contacts_read)
    observer.on_contacts.append(lambda _mesh: homie.contacts_read())
    observer.on_document.append(enrolling.contact_document)
    observer.on_document.append(homie.document)
    homie.connected()
    fill(tmp_path, observer, clock)
    enrolling.request("on", "w1")  # both added during the window: written at once
    assert enrolling.added(KEY)
    assert enrolling.added(OTHER)
    listed = JsonStateFile(tmp_path / "state.json").load()["enrolling"]["added"]
    assert [entry[0] for entry in listed] == [
        OTHER,
        KEY,
    ]
    timers.fire()
    drafts.request("contact", KEY, b'{"text": "see you, Dave"}', False)
    assert records.slugs.keys() == {KEY, OTHER}
    named = everywhere(tmp_path, KEY, bus)
    assert TOPICS.contact(KEY) in named
    assert f"{TOPICS.draft_subscription.removesuffix('+/+')}contact/{KEY}" in named
    assert f"homie/meshcore-radio1/{KEY}/$name" in named
    heard: list[str] = []
    observer.on_forget.append(heard.append)
    observer.on_forget.append(devices.forgotten)

    def commands_forgotten(key: str) -> None:  # as the inbox does
        ledger.forget(key)

    observer.on_forget.append(commands_forgotten)
    history = tmp_path / "history.sqlite3"
    kept = rows(history, OTHER)
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    timers.fire()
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
    assert everywhere(tmp_path, KEY, bus) == ["state.json"]
    data = JsonStateFile(tmp_path / "state.json").load()
    assert [section for section, value in data.items() if KEY in repr(value)] == STAYS
    devices_kept = data["ha_contact_devices"]
    assert [part for part, value in devices_kept.items() if KEY in repr(value)] == ["removed"]
    assert set(devices_kept["removed"]) == {KEY}
    assert set(data["command_timestamps"]) == {KEY, OTHER}
    assert everywhere(tmp_path, OTHER) == ["state.json", EXCLUSIONS_FILE]
    assert observer.exclusions.included == {OTHER}
    assert [entry["key"] for entry in last(bus, f"{ROOT}/enrolling")["added"]] == [OTHER]
    devices.announce_all(birth=True)  # Home Assistant starts and takes the removal
    assert store.flush()
    data = JsonStateFile(tmp_path / "state.json").load()
    assert [section for section, value in data.items() if KEY in repr(value)] == STAYS[:1]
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
    """The history cannot be opened for a run: every other step runs, the event says
    `not_forgotten`, and the journal keeps the key. The next start with the history deletes its
    rows at the first table read, and the journal entry goes."""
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


@pytest.mark.parametrize("setting", ["on", "on, of a newer version", "off"])
def test_the_service_gives_a_forget_the_history_file_only_while_the_history_is_off(
    tmp_path: Path, setting: str
) -> None:
    """The wiring: with `[history] enabled = false` the observer gets no history and the file's
    path, and no file is made; with the history on, the history and no path, also when it cannot
    be used, so that a forget never writes into a file the history refused."""
    path = tmp_path / "history.sqlite3"
    if setting == "on, of a newer version":
        db = sqlite3.connect(path)
        db.execute("PRAGMA user_version = 99")
        db.close()
    config = make_config("[history]\nenabled = false\n" if setting == "off" else "")
    history, history_file = wiring.history_of(config, tmp_path)
    if history is not None:
        _OPENED.append(history)
    assert (history is not None, history_file) == {
        "on": (True, None),
        "on, of a newer version": (False, None),
        "off": (False, path),
    }[setting]
    assert path.exists() is (setting != "off")


def test_with_the_history_off_and_no_file_a_forget_is_done(tmp_path: Path) -> None:
    """`[history] enabled = false` and no file: there is nothing to delete, so the forget is
    done: `removed` without a reason, no journal entry left, and no file made."""
    clock = Clock(NOW)
    observer, bus = gateway_on(tmp_path, clock, off=True)
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    event = events(bus)[-1]
    assert (event["event_type"], event["forgotten"], event["reason"]) == ("removed", True, None)
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()
    assert not list(tmp_path.glob("history.sqlite3*"))


def test_with_the_history_off_a_forget_deletes_the_rows_of_a_file_left(tmp_path: Path) -> None:
    """A run with the history on left its file: with the history off now, the forget deletes
    Dave's rows from it, Bob's stay, and the journal entry goes."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    history = tmp_path / "history.sqlite3"
    kept = rows(history, OTHER)
    assert observer.history is not None
    observer.history.close()
    observer, bus = gateway_on(tmp_path, clock, off=True)
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert (events(bus)[-1]["forgotten"], events(bus)[-1]["reason"]) == (True, None)
    assert rows(history, KEY) == NONE_LEFT
    assert rows(history, OTHER) == kept
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()


def test_with_the_history_off_a_file_of_a_newer_version_keeps_the_forget(tmp_path: Path) -> None:
    """The file left is of a newer version: it cannot be used, so the forget ends
    `not_forgotten`, and the journal keeps the key until a start that can delete the rows."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    history = tmp_path / "history.sqlite3"
    assert observer.history is not None
    observer.history.close()
    db = sqlite3.connect(history)
    db.execute("PRAGMA user_version = 99")
    db.close()
    observer, bus = gateway_on(tmp_path, clock, off=True)
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert (events(bus)[-1]["forgotten"], events(bus)[-1]["reason"]) == (True, "not_forgotten")
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ((KEY, clock.now),)
    assert rows(history, KEY)["message"] == 2


def test_with_the_history_off_excluding_with_forget_deletes_from_a_file_left(
    tmp_path: Path,
) -> None:
    """`contacts telemetry --forget KEY off` with the history off: Dave's readings and
    positions from telemetry go from the file an earlier run left, his messages stay; without
    a file there is nothing to delete, and the forget is done as well."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    history = tmp_path / "history.sqlite3"
    assert observer.history is not None
    observer.history.close()
    before = rows(history, KEY)
    assert before["reading"] > 0
    assert before["position"] > 0
    observer, _bus = gateway_on(tmp_path, clock, off=True)
    assert observer.telemetry_excluded(KEY, True, forget=True) is True
    assert rows(history, KEY) == {**before, "reading": 0, "position": 0}
    history.unlink()
    assert observer.telemetry_excluded(OTHER, True, forget=True) is True
    assert not history.exists()


def test_a_start_shows_nothing_of_a_contact_whose_forget_is_unfinished(tmp_path: Path) -> None:
    """The last run's forget could not delete the history: the next start, with the history,
    publishes neither the contact's messages in `history` nor its heard node, before the radio's
    first table read (a radio slow to connect, or away) or at it, which finishes the forget."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    assert observer.history is not None
    observer.history.close()
    observer, bus = gateway_on(tmp_path, clock, history=False)
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert events(bus)[-1]["reason"] == "not_forgotten"
    clock.now += 60
    observer, bus = gateway_on(tmp_path, clock)
    observer.publish_all()  # the broker connects before the radio's first table read
    assert {m["contact_key"] for m in last(bus, f"{ROOT}/history")["messages"]} == {OTHER}
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert all(n["key"] != KEY for d in bus.payloads(f"{ROOT}/nodes") for n in d["nodes"])
    assert rows(tmp_path / "history.sqlite3", KEY) == NONE_LEFT


def test_a_start_that_drops_an_unfinished_forget_shows_the_chat_again(tmp_path: Path) -> None:
    """The contact is on the radio again at the first table read: the forget is dropped, and
    its messages, held back until then, are in `history` again."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    ForgetJournal(run_state(tmp_path)).begin(KEY, clock.now)
    assert observer.history is not None
    observer.history.close()
    observer, bus = gateway_on(tmp_path, clock)
    observer.publish_all()
    assert {m["contact_key"] for m in last(bus, f"{ROOT}/history")["messages"]} == {OTHER}
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    shown = last(bus, f"{ROOT}/history")["messages"]
    assert {m["contact_key"] for m in shown} == {KEY, OTHER}
    assert len(shown) == 4


def test_a_start_with_two_unfinished_forgets_shows_neither_chat_before_its_own_is_decided(
    tmp_path: Path,
) -> None:
    """Two entries at a start: Dave is on the radio again, Bob is gone. The first table read
    drops Dave's forget and shows his chat again, and no `history` document of that read
    carries Bob's, held back until his forget ran at the same read."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    journal = ForgetJournal(run_state(tmp_path))
    journal.begin(KEY, clock.now)
    journal.begin(OTHER, clock.now)
    assert observer.history is not None
    observer.history.close()
    observer, bus = gateway_on(tmp_path, clock)
    observer.publish_all()
    assert last(bus, f"{ROOT}/history")["messages"] == []
    before = len(bus.payloads(f"{ROOT}/history"))
    observer.radio_event(ContactsRead(table(DAVE), clock.now))
    published = bus.payloads(f"{ROOT}/history")[before:]
    assert [{m["contact_key"] for m in d["messages"]} for d in published] == [{KEY}]
    assert rows(tmp_path / "history.sqlite3", OTHER) == NONE_LEFT


def test_a_dropped_forget_keeps_the_recent_messages_while_the_history_cannot_be_read(
    tmp_path: Path,
) -> None:
    """The history broke before the first table read, which finds the contact on the radio
    again: its forget is dropped, and the recent messages stay as they were, not emptied by a
    read of the history that returns nothing."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    ForgetJournal(run_state(tmp_path)).begin(KEY, clock.now)
    assert observer.history is not None
    observer.history.close()
    observer, bus = gateway_on(tmp_path, clock)
    observer.publish_all()
    assert observer.history is not None
    observer.history.close()  # every read from now on fails
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    assert observer.history.broken
    shown = last(bus, f"{ROOT}/history")["messages"]
    assert [m["contact_key"] for m in shown] == [OTHER, OTHER]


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
    assert f"contact {KEY[:12]} is on the radio:" in caplog.text


def test_a_contact_added_again_in_the_same_run_is_recorded_again(tmp_path: Path) -> None:
    """The key is held in memory after a forget only until the contact is added again."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    talk(observer, clock, KEY, "Dave")
    assert rows(tmp_path / "history.sqlite3", KEY)["message"] == 2


def test_a_contact_added_again_ends_its_unfinished_forget(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A forget without a working history keeps its journal entry; the contact added again in
    the same run drops it, with the warning of a start, so that a later plain remove and a
    restart do not forget it: that remove keeps `included`, as it promises."""
    clock = Clock(NOW)
    observer, bus = gateway_on(tmp_path, clock, history=False)
    observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert events(bus)[-1]["reason"] == "not_forgotten"
    clock.now += 60
    with caplog.at_level(logging.WARNING):
        observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))  # added again
    assert f"contact {KEY[:12]} is on the radio" in caplog.text
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()
    assert observer.exclusions.include(KEY)
    observer.expect("removed", KEY, "remove", "rm2")
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert events(bus)[-1]["forgotten"] is False
    clock.now += 60
    observer, bus = gateway_on(tmp_path, clock, history=False)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert KEY in observer.exclusions.included


# --- a removal whose outcome the gateway does not learn: a lost link, a stop ---------------------


class TornRemove(EmulatedRadio):
    """A radio that takes the remove, after which the connection breaks before its answer."""

    torn = False

    async def write(self, data: bytes) -> None:
        await super().write(data)
        if len(data) > 3 and data[3] == Command.REMOVE_CONTACT and not self.torn:
            self.torn = True
            raise ConnectionResetError("connection reset")


def test_a_removal_with_forget_whose_link_broke_is_forgotten_at_the_next_read(
    tmp_path: Path,
) -> None:
    """The radio took the remove, and the link broke before its answer: the request ends
    `failed` with `outcome_unknown`, and the next session's table read, which shows the contact
    gone, forgets it and says so."""
    radio = TornRemove(contacts=[ALICE, BOB, DAVE])

    async def main() -> None:
        observer = forgetting_observer(tmp_path)
        async with running(make_config(), radio, tmp_path, observer=observer) as (_, bus, _n):
            radio.queue_direct_message(DAVE.public_key[:6], "hi there", int(NOW))
            await bus.wait_for(f"{ROOT}/received", lambda m: m["text"] == "hi there")
            request(bus, "remove", {"id": "rm", "forget": True}, key=KEY)
            event = await result(bus, "rm")
            assert (event["event_type"], event["reason"]) == ("failed", "outcome_unknown")
            removed = await bus.wait_for(
                f"{ROOT}/contact", lambda e: e["event_type"] == "removed" and e["key"] == KEY
            )
            assert (removed["forgotten"], removed["reason"], removed["id"]) == (True, None, None)

    scenario(main)
    assert [c.name for c in radio.contacts] == ["Alice", "Bob"]
    assert rows(tmp_path / "history.sqlite3", KEY) == NONE_LEFT
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()


def test_a_removal_with_forget_cut_short_by_a_stop_is_forgotten_at_the_next_start(
    tmp_path: Path,
) -> None:
    """The intent is journaled before the radio's write: a run that stops (here crashes) before
    the read-back leaves it, and the next start's first table read, which shows the contact
    gone, forgets it and says so."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    observer.expect("removed", KEY, "remove", "rm", forget=True)  # the write goes out
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ((KEY, clock.now),)
    assert observer.history is not None
    observer.history.close()
    clock.now += 60
    observer, bus = gateway_on(tmp_path, clock, crash=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    event = events(bus)[-1]
    assert (event["event_type"], event["key"], event["forgotten"], event["reason"]) == (
        "removed",
        KEY,
        True,
        None,
    )
    assert rows(tmp_path / "history.sqlite3", KEY) == NONE_LEFT
    assert everywhere(tmp_path, KEY) == []
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()


def test_a_removal_with_forget_that_did_not_happen_forgets_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The outcome was unknown, and the next table read shows the contact still on the radio:
    the forget is dropped with a warning, and nothing is deleted. A later removal without the
    gateway (the MeshCore app) is a plain one."""
    clock = Clock(NOW)
    observer, bus = filled(tmp_path, clock)
    before = rows(tmp_path / "history.sqlite3", KEY)
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    unknown = {"event_type": "failed", "key": KEY, "id": "rm", "reason": "outcome_unknown"}
    observer.request_done("removed", KEY, unknown)
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ((KEY, clock.now),)
    with caplog.at_level(logging.WARNING):
        observer.radio_event(ContactsRead(table(DAVE, BOB), clock.now))
    assert f"contact {KEY[:12]} is on the radio" in caplog.text
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert (events(bus)[-1]["event_type"], events(bus)[-1]["forgotten"]) == ("removed", False)
    assert rows(tmp_path / "history.sqlite3", KEY) == before


@pytest.mark.parametrize(
    ("kind", "reason"),
    [("failed", "not_confirmed"), ("failed", "not_found"), ("refused", "no_radio")],
)
def test_a_removal_with_forget_known_not_to_have_happened_drops_the_forget_at_once(
    tmp_path: Path, kind: str, reason: str
) -> None:
    """The table read back still shows the contact, the radio refused the write, or it was not
    sent: the journal entry goes with the result, and a later plain removal forgets nothing."""
    clock = Clock(NOW)
    observer, bus = filled(tmp_path, clock)
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.request_done("removed", KEY, {"event_type": kind, "id": "rm", "reason": reason})
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert (events(bus)[-1]["event_type"], events(bus)[-1]["forgotten"]) == ("removed", False)


def test_a_plain_remove_after_one_with_forget_forgets_nothing(tmp_path: Path) -> None:
    """The household's latest request counts: a plain remove after a remove with forget whose
    outcome was unknown drops the forget."""
    clock = Clock(NOW)
    observer, bus = filled(tmp_path, clock)
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    unknown = {"event_type": "failed", "key": KEY, "id": "rm", "reason": "outcome_unknown"}
    observer.request_done("removed", KEY, unknown)
    observer.expect("removed", KEY, "remove", "rm2")
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert (events(bus)[-1]["id"], events(bus)[-1]["forgotten"]) == ("rm2", False)


def test_an_add_after_a_remove_with_forget_forgets_nothing(tmp_path: Path) -> None:
    """The latest request counts for an add too: an add after a remove with forget whose outcome
    was unknown drops the forget, and a read that then shows the contact gone deletes nothing."""
    clock = Clock(NOW)
    observer, bus = filled(tmp_path, clock)
    before = rows(tmp_path / "history.sqlite3", KEY)
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    unknown = {"event_type": "failed", "key": KEY, "id": "rm", "reason": "outcome_unknown"}
    observer.request_done("removed", KEY, unknown)
    observer.expect("added", KEY, "add", "a1")
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    assert (events(bus)[-1]["event_type"], events(bus)[-1]["forgotten"]) == ("removed", False)
    assert rows(tmp_path / "history.sqlite3", KEY) == before


class Stop(BaseException):
    """The process ends here: nothing after it runs, and what was not written is lost."""


def _stop_after(owner: Any, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    original = getattr(owner, name)

    def stopping(*args: Any, **kwargs: Any) -> Any:
        original(*args, **kwargs)
        raise Stop

    monkeypatch.setattr(owner, name, stopping)


def _stopped(_key: str) -> None:
    raise Stop


def _remove_with_forget(observer: Observer, clock: Clock) -> None:
    """The request's write goes out (its journal entry first), and the radio removed Dave."""
    observer.expect("removed", KEY, "remove", "rm", forget=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))


@pytest.mark.parametrize(
    "step", ["journal", "listeners", "history", "recent", "heard node", "state", "end"]
)
def test_a_stop_after_each_step_ends_as_a_whole_forget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The record's confirmation: the process ends after each step of the forget, before the
    state file's next write, and the next start ends in the state of a forget that ran
    through. Bob's stays as it was."""
    clock = Clock(NOW)
    observer, _bus = filled(tmp_path, clock)
    history = tmp_path / "history.sqlite3"
    kept = rows(history, OTHER)
    assert observer.history is not None
    if step == "listeners":
        observer.on_forget.append(_stopped)
    else:
        owner, name = {
            "journal": (ForgetJournal, "begin"),
            "history": (observer.history, "forget_contact"),
            "recent": (Observer, "_forget_recent"),
            "heard node": (observer.mesh, "forget"),
            "state": (Observer, "_forget_state"),
            "end": (ForgetJournal, "done"),
        }[step]
        _stop_after(owner, name, monkeypatch)
    with pytest.raises(Stop):
        _remove_with_forget(observer, clock)
    monkeypatch.undo()
    observer.history.close()
    clock.now += 60
    observer, bus = gateway_on(tmp_path, clock, crash=True)
    observer.radio_event(ContactsRead(table(BOB), clock.now))
    observer.publish_all()  # what the broker gets
    assert rows(history, KEY) == NONE_LEFT
    assert rows(history, OTHER) == kept
    assert everywhere(tmp_path, KEY) == []
    assert everywhere(tmp_path, OTHER) == ["state.json", EXCLUSIONS_FILE]
    assert observer.exclusions.included == {OTHER}
    assert KEY not in observer.mesh.nodes
    assert all(m["contact_key"] != KEY for m in last(bus, f"{ROOT}/history")["messages"])
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()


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


def test_the_ledger_of_commands_keeps_only_the_newest_command_time_of_a_forgotten_key(
    tmp_path: Path,
) -> None:
    """A former command sender: the time step of its newest accepted code and the times of its
    wrong codes go with the forget, as its refused commands' key does; its newest accepted
    command time stays, the guard against a replay that ADR 0037 keeps. Bob's stay whole."""
    store = JsonStateFile(tmp_path / "state.json")
    ledger = CommandLedger(store)
    for key in (KEY, OTHER):
        ledger.record(key, int(NOW) - 60, code_step=int(NOW) // 30 - 2)
        ledger.code_failure(key, NOW - 30)
    ledger.refusal(Refusal(NOW - 20, "wrong_code", KEY[:12], KEY, "Dave"))
    assert ledger.forget(KEY)
    assert store.flush()
    data = JsonStateFile(tmp_path / "state.json").load()
    assert [section for section, value in data.items() if KEY in repr(value)] == [
        "command_timestamps"
    ]
    again = CommandLedger(JsonStateFile(tmp_path / "state.json"))
    assert (again.last(KEY), again.last(OTHER)) == (int(NOW) - 60, int(NOW) - 60)
    assert (set(again.code_steps), set(again.code_failures)) == ({OTHER}, {OTHER})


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


def test_a_former_contact_is_forgotten_after_the_read_that_found_it_gone(tmp_path: Path) -> None:
    """The radio drops Dave itself (a full table that overwrites the oldest), and the remove
    with forget comes before the observer handled the table read that shows it: the forget waits
    for that read, which would otherwise make Dave a heard node again after it."""
    radio = EmulatedRadio(contacts=[ALICE, BOB, DAVE])
    built: list[Observer] = []

    def observer(bus: FakeBus) -> Observer:
        built.append(forgetting_observer(tmp_path)(bus))
        return built[-1]

    async def main() -> None:
        async with running(make_config(), radio, tmp_path, observer=observer) as (_, bus, _n):
            radio.queue_direct_message(DAVE.public_key[:6], "hi there", int(NOW))
            await bus.wait_for(f"{ROOT}/received", lambda m: m["text"] == "hi there")
            radio.overwrite(DAVE)  # the push comes, the session's read waits a moment
            await asyncio.sleep(0.01)
            request(bus, "remove", {"id": "f1", "forget": True}, key=KEY)
            await bus.wait_for(f"{ROOT}/contact", lambda e: e["id"] == "f1")
            await asyncio.sleep(0.3)  # the session's own read, and any event after it
            told = [
                (e["event_type"], e["id"], e["forgotten"])
                for e in events(bus)
                if e["key"] == KEY and e["event_type"] != "added"
            ]
            assert told == [("removed", None, False), ("forgotten", "f1", True)]
            assert KEY not in built[-1].mesh.nodes
            assert all(n["key"] != KEY for n in last(bus, f"{ROOT}/nodes")["nodes"])

    scenario(main)
    assert rows(tmp_path / "history.sqlite3", KEY) == NONE_LEFT


def test_a_former_contact_is_forgotten_on_untested_firmware(tmp_path: Path) -> None:
    """The firmware gate keeps writes from firmware the gateway is not tested with; forgetting
    a former contact writes nothing to the radio. A contact still on the radio is refused."""
    radio = EmulatedRadio(contacts=[ALICE, BOB, DAVE], firmware_code=15)
    former = "c3" * 32

    async def main() -> None:
        observer = forgetting_observer(tmp_path)
        async with running(make_config(), radio, tmp_path, observer=observer) as (_, bus, _n):
            request(bus, "remove", {"id": "f1", "forget": True}, key=former)
            event = await bus.wait_for(f"{ROOT}/contact", lambda e: e["id"] == "f1")
            assert (event["event_type"], event["reason"]) == ("forgotten", None)
            request(bus, "remove", {"id": "rm", "forget": True}, key=KEY)
            event = await bus.wait_for(f"{ROOT}/contact", lambda e: e["id"] == "rm")
            assert (event["event_type"], event["reason"]) == ("refused", "untested_firmware")
            assert contact_writes(radio) == []

    scenario(main)
    assert ForgetJournal(JsonStateFile(tmp_path / "state.json")).entries == ()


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
