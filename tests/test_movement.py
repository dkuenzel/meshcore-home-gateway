"""The movement rule through the real scheduler and observer (ADR 0035, #177): the published
telemetry fix is the rule's only reference (R1), an answer changes it only when the rule publishes
it (R2), and silence settles a held excursion as the last known position (R4). A small driver
joins the two as the poller does, on one clock, and restarts them as the service does."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from meshcore_home_gateway.core import lpp
from meshcore_home_gateway.core.airtime import Costs, meshcore_lora
from meshcore_home_gateway.core.budget import AirtimeBudget
from meshcore_home_gateway.core.companion import REST_RADIUS_M, Move
from meshcore_home_gateway.core.model import Position, distance_m
from meshcore_home_gateway.core.telemetry import LOCATED_S, Answer, Candidate, Poll, Scheduler
from meshcore_home_gateway.history import History
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.observer import Observer
from meshcore_home_gateway.ports import ContactsRead
from meshcore_home_gateway.protocol import codec
from meshcore_home_gateway.state import JsonStateFile, RetainedKeys
from meshcore_home_gateway.telemetry_poller import restore_observer
from meshcore_home_gateway.views import iso
from tests.bridge_harness import ALICE, NOW, FakeBus
from tests.radio_emulator import EmulatedContact

EU = meshcore_lora(62_500.0, 8, 8)
KEY = ALICE.public_key.hex()
TOPIC = f"meshcore/radio1/contacts/{KEY}"
HOME = 501_234  # cells of 1e-4 degrees north (LPP_FULL's place): one cell is 11.1 m
PROPERTY = settings(
    database=None,
    deadline=None,
    max_examples=500,
    print_blob=True,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)


def wide(_capacity: Costs, now: float) -> tuple[AirtimeBudget, AirtimeBudget]:
    """Lanes that never hold a request back."""
    return AirtimeBudget(3600.0, 100.0, now), AirtimeBudget(3600.0, 1000.0, now)


def gps(lat_cells: int) -> bytes:
    """An answer with a position `lat_cells` north, at LPP_FULL's longitude and altitude."""
    return bytes([1, 136]) + lat_cells.to_bytes(3, "big") + bytes.fromhex("014ead002f12")


NO_FIX = bytes.fromhex("0174018b")  # the battery alone


def record(contact: EmulatedContact) -> codec.ContactRecord:
    decoded = codec.decode(contact.record())
    assert isinstance(decoded, codec.ContactRecord)
    return decoded


class Gateway:
    """The scheduler and the observer as the poller joins them: each answer goes to the
    scheduler with the telemetry fix the observer publishes, then to the observer with the move
    the scheduler gave; each outcome refreshes the contact's document; one clock for both; the
    schedule forgets the answers of a contact the radio's table adds. With a history, a restart
    keeps the schedule, the contacts the last run published (the state file) and the stored
    positions, and the saved schedule reaches the observer before its first table read."""

    def __init__(self, history: Path | None = None) -> None:
        self.now = float(NOW)
        self.bus = FakeBus()
        self.path = history
        self.history = History.open(history) if history is not None else None
        # the state file, as the disk holds it across restarts
        self.state = JsonStateFile(history.with_name("state.json")) if history else None
        self.scheduler = Scheduler(self.now, lanes=wide)
        self.contact = ALICE
        self.on_radio = True  # the radio's table holds the contact
        self.observer = self._observer()
        self.moves: list[Move] = []

    def _observer(self) -> Observer:
        """An observer after its first table read, told of the saved schedule before it."""
        observer = Observer(
            self.bus,
            Topics("meshcore", "radio1"),
            history=self.history,
            wall_clock=self.clock,
            retained=RetainedKeys(self.state, "contacts") if self.state else None,
        )
        observer.telemetry_state = lambda key: self.scheduler.state(key, self.now)
        observer.telemetry_interval = lambda key: self.scheduler.interval_s(key, self.now)
        observer.last_known_s = 7 * 86_400.0
        observer.on_contact_added.append(lambda key: self.scheduler.forget(key, self.now))
        restore_observer(observer, self.scheduler, self.now, self.now)
        observer.radio_event(ContactsRead(self._table(), self.now))
        return observer

    def _table(self) -> dict[str, codec.ContactRecord]:
        return {KEY: record(self.contact)} if self.on_radio else {}

    def restart(self, stopped_s: float = 60.0) -> None:
        """The gateway stops and starts again: the schedule from the state file, the published
        telemetry fix from the history; what the observer held in memory is gone."""
        saved = self.scheduler.export(self.now)
        self.close()
        self.now += stopped_s
        self.history = History.open(self.path) if self.path is not None else None
        self.scheduler = Scheduler(self.now, saved=saved, elapsed_s=stopped_s, lanes=wide)
        self.observer = self._observer()
        self.observer.tick()

    def close(self) -> None:
        if self.history is not None:
            self.history.close()

    def clock(self) -> float:
        return self.now

    def _poll(self) -> Poll:
        """The next request, at the time the scheduler wants it."""
        until = self.now + 86_400.0  # a back-off reaches 6 h at most
        while self.now < until:
            decision = self.scheduler.decide(EU, [Candidate(KEY, 0, 0, None)], self.now)
            if isinstance(decision, Poll):
                self.scheduler.sent(decision, flood=False, now=self.now)
                return decision
            self.now += max(decision, 1.0)
        raise AssertionError("no request")

    def answer(self, data: bytes) -> Move:
        self._poll()
        self.now += 2.0
        payload = lpp.decode(data)
        found = lpp.position(payload)
        taken = self.scheduler.answered(
            KEY,
            self.now,
            found.cells if found else None,
            payload.lpp_bytes,
            rest=self.observer.telemetry_fix(KEY),
        )
        self.observer.telemetry(KEY, Answer(payload, self.now, False, 0, False, taken.move))
        self._outcome()
        self.moves.append(taken.move)
        return taken.move

    def lost(self, requests: int = 2) -> None:
        """Requests in a row that nobody answers."""
        for _ in range(requests):
            self._poll()
            self.now += 5.0
            self.scheduler.unanswered(KEY, self.now)
            self.observer.companion_unanswered(KEY)
            self._outcome()

    def advert(self, lat_cells: int) -> None:
        """A table read whose record carries a position from a newer advert."""
        latitude = lat_cells * 100 + 50
        if self.contact.latitude_e6 == latitude:
            latitude += 100
        self.contact = replace(self.contact, latitude_e6=latitude, longitude_e6=8_567_750)
        self.now += 1.0
        self.observer.radio_event(ContactsRead({KEY: record(self.contact)}, self.now))
        self.observer.tick()

    def excluded_and_included(self) -> None:
        self.now += 1.0
        self.observer.exclusions.exclude(KEY)
        self.scheduler.forget(KEY, self.now)
        self.observer.telemetry_excluded(KEY, True)
        self.observer.exclusions.include(KEY)
        self.observer.telemetry_excluded(KEY, False)

    def removed_and_added(self, when: int = 0) -> None:
        """The contact leaves the radio's table and comes back: within the run (0), while the
        gateway is stopped (1), or after a start that found it gone (2)."""
        self.now += 1.0
        self.on_radio = False
        self.observer.radio_event(ContactsRead({}, self.now))
        self.scheduler.decide(EU, [], self.now)  # no candidate: its schedule is parked
        if when:
            self.on_radio = when == 1
            self.restart()
        self.on_radio = True
        self.now += 1.0
        self.observer.radio_event(ContactsRead(self._table(), self.now))
        self.observer.tick()

    def _outcome(self) -> None:
        self.observer.telemetry_state_changed(KEY)
        self.observer.tick()

    def documents(self, since: int = 0) -> list[dict[str, Any]]:
        """The contact's documents published since that many messages on the bus."""
        return [
            json.loads(payload)
            for topic, payload, _ in self.bus.published[since:]
            if topic == TOPIC and payload
        ]


def test_an_arrival_home_after_a_settled_excursion_never_shows_the_place_it_left() -> None:
    """ADR 0035, R4 and R1: a companion leaves range right after one far fix, and silence
    settles that fix as its last known position (the tracker unavailable). Its next answer, at
    home, is published at once: the person goes from unknown to home, never through the far
    place as a current position (not_home)."""
    gateway = Gateway()
    assert gateway.answer(gps(HOME)) == "publish"
    assert gateway.answer(gps(HOME + 100)) == "hold"  # 1.1 km north
    gateway.lost()
    settled = gateway.documents()[-1]
    assert (settled["latitude"], settled["position_state"]) == (50.13345, "last_known")
    sent = len(gateway.bus.published)
    assert gateway.answer(gps(HOME)) == "publish"  # on a trip from the settled fix
    shown = [(d["latitude"], d["position_state"]) for d in gateway.documents(sent)]
    assert shown[-1] == (50.12345, "current")
    assert not [s for s in shown if s[1] in ("current", "ageing") and s[0] != 50.12345]


@pytest.mark.parametrize(
    ("fixes", "moves"),
    [
        ([HOME, HOME + 100], ["publish", "hold"]),  # silence settles the far fix
        ([HOME, HOME + 100, HOME + 110], ["publish", "hold", "confirm"]),  # a trip's last fix
    ],
)
def test_a_settled_fix_ages_as_the_last_fix_of_a_trip(fixes: list[int], moves: list[Move]) -> None:
    """ADR 0035, R4, with ADR 0024's hour: once silent, the newest fix is the last known position;
    an answer without a fix (the GPS off) within the hour of it makes it current again, whether
    silence settled it or a trip published it, and the next fix replaces it at once."""
    gateway = Gateway()
    assert [gateway.answer(gps(fix)) for fix in fixes] == moves
    latitude = lpp.centre(fixes[-1], 85_677).latitude
    gateway.lost()
    newest = gateway.documents()[-1]
    assert (newest["latitude"], newest["position_state"]) == (latitude, "last_known")
    sent = len(gateway.bus.published)
    assert gateway.answer(NO_FIX) == "keep"
    again = gateway.documents(sent)[-1]
    assert (again["latitude"], again["position_state"]) == (latitude, "current")
    assert gateway.answer(gps(HOME)) == "publish"
    assert gateway.documents()[-1]["latitude"] == 50.12345


@pytest.fixture
def stored(tmp_path: Path) -> Iterator[Gateway]:
    """A gateway with a history, which a restart keeps."""
    gateway = Gateway(tmp_path / "history.sqlite3")
    yield gateway
    gateway.close()


def test_an_arrival_home_after_a_settled_excursion_and_a_restart_is_published_at_once(
    stored: Gateway,
) -> None:
    """The scheduler does not see a settle, and the held fix is in memory only: a schedule saved
    while a fix is held counts as on a trip. After a restart the reference is the settled fix,
    restored from the history, and the arrival home is published at once: the settled far fix
    never shows as current."""
    gateway = stored
    assert gateway.answer(gps(HOME)) == "publish"
    assert gateway.answer(gps(HOME + 100)) == "hold"
    gateway.lost()
    gateway.restart()
    restored = gateway.documents()[-1]
    assert (restored["latitude"], restored["position_state"]) == (50.13345, "last_known")
    sent = len(gateway.bus.published)
    assert gateway.answer(gps(HOME)) == "publish"
    shown = [(d["latitude"], d["position_state"]) for d in gateway.documents(sent)]
    assert shown[-1] == (50.12345, "current")
    assert not [s for s in shown if s[1] in ("current", "ageing") and s[0] != 50.12345]


@pytest.mark.parametrize(
    "withdrawal", ["excluded", "added in the run", "added while stopped", "added after a start"]
)
def test_a_restart_brings_back_no_position_an_exclusion_or_a_removal_withdrew(
    stored: Gateway, withdrawal: str
) -> None:
    """#278, ADR 0035: an exclusion and a removal withdraw a position from telemetry at once,
    without a last known one, and the schedule forgets the contact's answers. The history keeps
    the fix, here one that silence settled far from home, and a start must not bring it back:
    neither as the last known position, nor as the reference the forgotten schedule rests at,
    which would hold the answer at home and show the far place as current. Excluded and included
    again, then a restart; removed and added again within the run, then a restart; while the
    gateway is stopped; after a start that found it gone."""
    gateway = stored
    assert gateway.answer(gps(HOME)) == "publish"
    assert gateway.answer(gps(HOME + 100)) == "hold"
    gateway.lost()
    assert gateway.documents()[-1]["latitude"] == 50.13345  # settled: the last known position
    sent = len(gateway.bus.published)
    if withdrawal == "excluded":
        gateway.excluded_and_included()
        gateway.restart()
    elif withdrawal == "added in the run":
        gateway.removed_and_added(0)
        gateway.restart()
    else:
        gateway.removed_and_added(1 if withdrawal == "added while stopped" else 2)
    moved = gateway.answer(gps(HOME))
    shown = [(d["latitude"], d["position_state"]) for d in gateway.documents(sent)]
    assert not [s for s in shown if s[0] == 50.13345 and s[1] is not None], shown
    assert (moved, shown[-1]) == ("publish", (50.12345, "current"))


# cells north of home: home, noise within R, beyond R nearby, a street away, 1.1 km
PLACES = st.sampled_from([0, 2, -3, 6, 9, 20, -40, 100])
ANSWER = st.tuples(st.just("answer"), st.one_of(st.none(), PLACES))
LOST = st.tuples(st.just("lost"), st.sampled_from([1, 2, 2, 3]))  # requests unanswered in a row
STEPS = st.lists(
    st.one_of(
        ANSWER,
        ANSWER,
        ANSWER,
        LOST,
        LOST,
        st.tuples(st.just("advert"), PLACES),
        st.tuples(st.just("exclude"), st.just(0)),
        st.tuples(st.just("restart"), st.sampled_from([60, 7200])),  # seconds stopped
        # removed and added again: within the run, while stopped, after a start without it
        st.tuples(st.just("added"), st.sampled_from([0, 1, 2])),
    ),
    min_size=2,
    max_size=30,
)


class Watch:
    """What the property test follows across steps: the fixes held (never current or ageing),
    those silence settled (by when they were reported), whether only answers without a fix came
    since the newest settle, the newest fix an answer reported while it may still show, and when
    an exclusion or a removal last withdrew the position (no fix from before shows again)."""

    def __init__(self) -> None:
        self.held: dict[tuple[float, str | None], float] = {}
        self.holding: tuple[float, str | None] | None = None
        self.settled: dict[tuple[float, str | None], float] = {}
        self.unlocated = False
        self.newest: Position | None = None
        self.withdrawn = ""

    def withdraw(self, at: float) -> None:
        self.newest = None
        self.withdrawn = iso(at) or ""

    def answered(self, fix: int | None, move: Move, at: float) -> None:
        if fix is None:
            self.unlocated = True
            return
        self.newest = lpp.centre(fix, 85_677)
        self.held.update(self.settled)  # a fix after a settle is published: it ends there
        self.settled.clear()
        if move == "hold":
            self.holding = (self.newest.latitude, iso(at))
            self.held[self.holding] = at
        elif move == "confirm" and self.holding is not None:
            self.held.pop(self.holding, None)

    def shown(self, documents: list[dict[str, Any]], now: float, steps: object) -> None:
        for document in documents:
            state, source = document["position_state"], document["position_source"]
            shown = (document["latitude"], document["position_at"])
            if state is None:
                self.newest = None
            if source != "telemetry":
                continue
            if state is not None:  # withdrawn at once, without a last known one, for good
                assert document["position_at"] > self.withdrawn, steps
            if state == "last_known":
                if shown in self.held:  # settled by silence
                    self.settled[shown] = self.held.pop(shown)
                    self.unlocated = False
                if self.newest is not None:
                    place = Position(document["latitude"], document["longitude"])
                    assert distance_m(place, self.newest) <= REST_RADIUS_M, steps
            elif state in ("current", "ageing"):
                assert shown not in self.held, steps
                if shown in self.settled:  # as the last fix of a trip (ADR 0024)
                    assert self.unlocated, steps
                    assert now - self.settled[shown] <= LOCATED_S, steps


@PROPERTY
@given(STEPS)
# #278: silence settled a held fix, an exclusion withdrew it, a restart brought it back from the
# history as the reference at rest, and an answer at home showed it as current
@example(
    [("answer", 0), ("answer", 6), ("lost", 2), ("exclude", 0), ("restart", 60), ("answer", 0)]
)
def test_the_published_fix_stays_the_reference_and_a_held_fix_is_never_current(
    steps: list[tuple[str, int | None]],
) -> None:
    """Answers near and far and without a fix, requests lost in a row, adverts with a changed
    position, exclusions and restarts of the gateway, in any order. After each answer the
    scheduler's reference is the telemetry fix the observer publishes (R1). A held fix shows in a
    document whose position is current or ageing only once its probe confirmed it. One silence
    settled as the last known position (R4) shows so only as the last fix of a trip does: while
    only answers without a fix came since, within the hour of it (ADR 0024); the next fix replaces
    it. A last known position from telemetry lies within R of the newest fix an answer reported
    since the last advert, exclusion, removal, withdrawal or a restart that lost a held fix: no
    older place. A fix from before an exclusion or a removal never shows again, also after a
    restart (#278)."""
    with tempfile.TemporaryDirectory() as folder:
        gateway = Gateway(Path(folder) / "history.sqlite3")
        try:
            follow(gateway, steps)
        finally:
            gateway.close()


def follow(gateway: Gateway, steps: list[tuple[str, int | None]]) -> None:
    """The steps on the gateway, each checked as the property says."""
    watch = Watch()
    for kind, value in steps:
        sent = len(gateway.bus.published)
        if kind == "answer":
            fix = None if value is None else HOME + value
            move = gateway.answer(NO_FIX if fix is None else gps(fix))
            watch.answered(fix, move, gateway.now)
            rest = gateway.scheduler._contacts[KEY].movement.rest  # R1, in the scheduler
            assert rest == gateway.observer.telemetry_fix(KEY), steps
        elif kind == "lost":
            gateway.lost(value or 1)
        elif kind == "advert":
            gateway.advert(HOME + (value or 0))
            watch.newest = None
        elif kind == "restart":
            if KEY in gateway.observer._held_fixes:  # in memory only: lost, never stored
                watch.newest = None
            gateway.restart(float(value or 0))
        elif kind == "added":
            watch.withdraw(gateway.now + 1.0)  # the removal's time
            gateway.removed_and_added(value or 0)
        else:
            gateway.excluded_and_included()
            watch.withdraw(gateway.now)
        watch.shown(gateway.documents(sent), gateway.now, steps)
