"""The movement rule through the real scheduler and observer (ADR 0035, #177): the published
telemetry fix is the rule's only reference (R1), an answer changes it only when the rule publishes
it (R2), and silence settles a held excursion as the last known position (R4). A small driver
joins the two as the poller does, on one clock, and restarts them as the service does."""

from __future__ import annotations

import json
import math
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
from meshcore_home_gateway.core.telemetry import (
    LOCATED_S,
    Answer,
    Candidate,
    Poll,
    Saved,
    Scheduler,
)
from meshcore_home_gateway.history import History
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.observer import Observer
from meshcore_home_gateway.ports import ContactsRead
from meshcore_home_gateway.protocol import codec
from meshcore_home_gateway.state import JsonStateFile, RetainedKeys
from meshcore_home_gateway.telemetry_poller import SAVE_INTERVAL_S, restore_observer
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
    schedule forgets the answers of a contact excluded, included or added by the radio's table,
    and is written as the poller writes it (`save`). With a history, a restart keeps the
    schedule, the contacts the last run published (the state file) and the stored positions, and
    the saved schedule reaches the observer before its first table read; a crash keeps the
    schedule as last written."""

    def __init__(self, history: Path | None = None) -> None:
        self.now = float(NOW)
        self.bus = FakeBus()
        self.path = history
        self.history = History.open(history) if history is not None else None
        # the state file, as the disk holds it across restarts
        self.state = JsonStateFile(history.with_name("state.json")) if history else None
        self.scheduler = Scheduler(self.now, lanes=wide)
        self.disk: tuple[Saved, float] | None = None  # the schedule as last written, and when
        self._written = (-1, -math.inf)  # the version written, and when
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
        observer.on_contact_added.append(self._forget)
        observer.on_telemetry_exclusion.append(lambda key, _excluded: self._forget(key))
        restore_observer(observer, self.scheduler, self.now, self.now)
        observer.radio_event(ContactsRead(self._table(), self.now))
        return observer

    def _table(self) -> dict[str, codec.ContactRecord]:
        return {KEY: record(self.contact)} if self.on_radio else {}

    def _forget(self, key: str) -> None:
        """The poller's listener of an exclusion, an inclusion and an add."""
        self.scheduler.forget(key, self.now)
        self.save()

    def save(self, *, at_once: bool = False) -> None:
        """The schedule written as the poller writes it (`TelemetryPoller._save`): at once when
        the scheduler asks for it (`urgent`), at the stop, else at most every 5 minutes after a
        change."""
        version, written = self._written
        scheduler = self.scheduler
        if not at_once and (
            scheduler.version == version
            or (not scheduler.urgent and self.now - written < SAVE_INTERVAL_S)
        ):
            return
        self.disk = (scheduler.export(self.now), self.now)
        self._written = (scheduler.version, self.now)

    def restart(
        self, stopped_s: float = 60.0, *, schedule: bool = True, dated: bool = True
    ) -> None:
        """The gateway stops and starts again: the schedule from the state file (none it can
        use without `schedule`; not knowing how long it was stopped without `dated`, as after
        the clock went back), the published telemetry fix from the history; what the observer
        held in memory is gone."""
        self.save(at_once=True)  # at the stop
        if not schedule:
            self.disk = None
        self._start(stopped_s if dated else None, stopped_s)

    def crash(self, stopped_s: float = 60.0) -> None:
        """The gateway dies and starts again: the schedule as last written, the history as it
        is (each fix is stored at once)."""
        written = self.now if self.disk is None else self.disk[1]
        self._start(self.now - written + stopped_s, stopped_s)

    def _start(self, elapsed_s: float | None, stopped_s: float) -> None:
        self.close()
        self.now += stopped_s
        self.history = History.open(self.path) if self.path is not None else None
        saved = self.disk[0] if self.disk is not None else None
        self.scheduler = Scheduler(self.now, saved=saved, elapsed_s=elapsed_s, lanes=wide)
        self._written = (-1, -math.inf)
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
                self.save()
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
            self.save()  # before the observer, which may settle a held fix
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

    def excluded_and_included(self, excluded_s: float = 0.0) -> None:
        """Excluded and included again `excluded_s` later; meanwhile it is no candidate."""
        self.now += 1.0
        self.observer.exclusions.exclude(KEY)
        self.observer.telemetry_excluded(KEY, True)
        if excluded_s:
            self.aside(excluded_s)
        self.observer.exclusions.include(KEY)
        self.observer.telemetry_excluded(KEY, False)

    def aside(self, seconds: float) -> None:
        """No candidate for `seconds` (excluded, or a contact with its key prefix came and went):
        its schedule is parked, and dropped after a day; the contact stays in the table."""
        self.scheduler.decide(EU, [], self.now)
        self.save()
        self.now += seconds
        self.scheduler.decide(EU, [], self.now)
        self.save()
        self.observer.tick()

    def removed_and_added(self, when: int = 0) -> None:
        """The contact leaves the radio's table and comes back: within the run (0), while the
        gateway is stopped (1), or after a start that found it gone (2)."""
        self.now += 1.0
        self.on_radio = False
        self.observer.radio_event(ContactsRead({}, self.now))
        self.scheduler.decide(EU, [], self.now)  # no candidate: its schedule is parked
        self.save()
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
        self.save()  # after each step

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
    "withdrawal",
    [
        "excluded",
        "excluded for over a day",
        "excluded, then a crash",
        "added in the run",
        "added while stopped",
        "added after a start",
    ],
)
def test_a_restart_brings_back_no_position_an_exclusion_or_a_removal_withdrew(
    stored: Gateway, withdrawal: str
) -> None:
    """#278, ADR 0035: an exclusion and a removal withdraw a position from telemetry at once,
    without a last known one, and the schedule forgets the contact's answers. The history keeps
    the fix, here one that silence settled far from home, and a start must not bring it back:
    neither as the last known position, nor as the reference the forgotten schedule rests at,
    which would hold the answer at home and show the far place as current. Excluded and included
    again, then a restart; excluded for over a day, so that its schedule is dropped, then a
    restart; excluded and included, then a crash before the next save of the schedule within
    5 minutes; removed and added again within the run, then a restart; while the gateway is
    stopped; after a start that found it gone."""
    gateway = stored
    assert gateway.answer(gps(HOME)) == "publish"
    assert gateway.answer(gps(HOME + 100)) == "hold"
    gateway.lost()
    assert gateway.documents()[-1]["latitude"] == 50.13345  # settled: the last known position
    sent = len(gateway.bus.published)
    if withdrawal == "excluded":
        gateway.excluded_and_included()
        gateway.restart()
    elif withdrawal == "excluded for over a day":
        gateway.excluded_and_included(1.1 * 86_400.0)
        gateway.restart()
    elif withdrawal == "excluded, then a crash":
        gateway.excluded_and_included()
        gateway.crash()
    elif withdrawal == "added in the run":
        gateway.removed_and_added(0)
        gateway.restart()
    else:
        gateway.removed_and_added(1 if withdrawal == "added while stopped" else 2)
    moved = gateway.answer(gps(HOME))
    shown = [(d["latitude"], d["position_state"]) for d in gateway.documents(sent)]
    assert not [s for s in shown if s[0] == 50.13345 and s[1] is not None], shown
    assert (moved, shown[-1]) == ("publish", (50.12345, "current"))


@pytest.mark.parametrize("withdrawal", ["excluded", "added in the run", "added while stopped"])
def test_a_restart_brings_back_no_readings_an_exclusion_or_a_removal_withdrew(
    stored: Gateway, withdrawal: str
) -> None:
    """#278: an exclusion and a removal withdraw the readings too, and the schedule forgets the
    contact's answers. The history keeps them, and a restart before the contact's next answer
    must not bring them back, with their old time."""
    gateway = stored
    assert gateway.answer(NO_FIX + gps(HOME)) == "publish"  # the battery and a position
    assert gateway.documents()[-1]["battery_v"] is not None
    if withdrawal == "excluded":
        gateway.excluded_and_included()
    else:
        gateway.removed_and_added(0 if withdrawal == "added in the run" else 1)
    gateway.restart()
    document = gateway.documents()[-1]
    shown = (document["battery_v"], document["readings"], document["readings_at"])
    assert shown == (None, {}, None)
    assert (document["latitude"], document["position_state"]) == (None, None)


@pytest.mark.parametrize(
    "forgotten", ["the saved schedule lost", "no candidate for a day", "the same, then a restart"]
)
def test_a_schedule_without_an_answer_with_a_position_rests_at_no_published_fix(
    stored: Gateway, forgotten: str
) -> None:
    """ADR 0035, R4, #278: silence settled a far fix, and the contact's schedule is then new: the
    start could not use the saved schedule, or the contact was no candidate for over a day (a
    contact with its key prefix came and went), so its schedule was dropped. A schedule that knows
    no answer of it with a position never saw it rest anywhere: it is on a trip from a fix the
    gateway still publishes, and its next fix, at home, is published at once, also after a
    restart. The far place never shows as current."""
    gateway = stored
    assert gateway.answer(gps(HOME)) == "publish"
    assert gateway.answer(gps(HOME + 100)) == "hold"
    gateway.lost()
    assert gateway.documents()[-1]["latitude"] == 50.13345  # settled: the last known position
    sent = len(gateway.bus.published)
    if forgotten == "the saved schedule lost":
        gateway.restart(schedule=False)
    else:
        gateway.aside(1.1 * 86_400.0)
        assert gateway.scheduler.state(KEY, gateway.now) is None  # its schedule was dropped
        if forgotten == "the same, then a restart":
            gateway.restart()
    moved = gateway.answer(gps(HOME))
    shown = [(d["latitude"], d["position_state"]) for d in gateway.documents(sent)]
    assert not [s for s in shown if s[0] == 50.13345 and s[1] in ("current", "ageing")], shown
    assert (moved, shown[-1]) == ("publish", (50.12345, "current"))


def test_a_lost_probe_reaches_the_disk_before_silence_settles_the_held_fix(
    stored: Gateway,
) -> None:
    """ADR 0035, R4: the probe of a held fix and its retry go unanswered, and silence settles the
    held fix into the history at once. The schedule that counts them is written before the
    observer settles it, not with the next save within 5 minutes: a crash then brings back the
    settled fix as the last known position, never as a current one."""
    gateway = stored
    assert gateway.answer(gps(HOME)) == "publish"
    assert gateway.answer(gps(HOME + 6)) == "hold"  # 67 m north
    gateway.lost()
    assert gateway.documents()[-1]["position_state"] == "last_known"
    sent = len(gateway.bus.published)
    gateway.crash()
    shown = [(d["latitude"], d["position_state"]) for d in gateway.documents(sent)]
    assert shown[-1] == (50.12405, "last_known"), shown


@pytest.mark.parametrize("since", ["new", "included again"])
def test_a_crash_soon_after_a_first_answer_brings_back_its_values(
    stored: Gateway, since: str
) -> None:
    """#278: a start restores readings and a position from telemetry only of answers the saved
    schedule knows. A contact's first answer, and its first with a position, since it is new or
    its answers were forgotten, are written at once: a crash within the 5 minutes of the next
    save brings back its values from the history, as before."""
    gateway = stored
    if since == "included again":
        assert gateway.answer(NO_FIX + gps(HOME + 100)) == "publish"
        gateway.excluded_and_included()
    assert gateway.answer(NO_FIX + gps(HOME)) == "publish"
    sent = len(gateway.bus.published)
    gateway.crash()
    document = gateway.documents(sent)[-1]
    shown = (document["latitude"], document["position_source"], document["battery_v"])
    assert shown == (50.12345, "telemetry", 3.95)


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
        # excluded and included again: at once, or after a day (its schedule dropped)
        st.tuples(st.just("exclude"), st.sampled_from([0, 0, 90_000])),
        st.tuples(st.just("restart"), st.sampled_from([60, 7200])),  # seconds stopped
        # a crash: the start finds the schedule as last written
        st.tuples(st.just("crash"), st.sampled_from([60, 7200])),
        st.tuples(st.just("reset"), st.just(60)),  # a start that cannot use the saved schedule
        # a start that cannot tell how long it was stopped (the clock went back)
        st.tuples(st.just("clockback"), st.just(60)),
        # no candidate for a while (a contact with its key prefix): its schedule parked, dropped
        st.tuples(st.just("aside"), st.sampled_from([600, 90_000])),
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
    an exclusion or a removal last withdrew the position and the readings (no fix and no reading
    from before shows again)."""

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
            if document["readings_at"] is not None:  # withdrawn at once, for good
                assert document["readings_at"] > self.withdrawn, steps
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
# #278, found with the steps added since: the readings an exclusion or a removal withdrew came
# back at a restart, also beside a later answer within a minute of them
@example([("answer", None), ("exclude", 0), ("restart", 60)])
@example([("answer", None), ("added", 0), ("restart", 60)])
@example([("answer", None), ("exclude", 0), ("answer", 0), ("restart", 60)])
# a position withdrawn came back: after an exclusion of over a day, which dropped the schedule;
# after a crash before the forgotten schedule was written; after a start without the schedule
@example([("answer", 0), ("exclude", 90_000), ("restart", 60)])
@example([("answer", 0), ("exclude", 0), ("crash", 60)])
@example([("answer", 0), ("exclude", 0), ("reset", 60)])
# a schedule without an answer with a position rested at the published fix: the answer at home
# was held, the far fix showed as current (after a day as no candidate, a start without the
# schedule); a crash before the lost probe was written restored her as answering beside the fix
# that silence settled
@example([("answer", 0), ("answer", 6), ("aside", 90_000), ("answer", 0)])
@example([("answer", 0), ("answer", 6), ("lost", 1), ("lost", 1), ("reset", 60), ("answer", 0)])
@example([("answer", 0), ("answer", 6), ("lost", 2), ("crash", 60)])
# readings from before an exclusion or a removal came back at a start that could not date the
# forget (the clock went back)
@example([("answer", None), ("added", 0), ("reset", 60), ("answer", 0), ("clockback", 60)])
@example([("answer", None), ("reset", 60), ("exclude", 0), ("answer", 0), ("clockback", 60)])
def test_the_published_fix_stays_the_reference_and_a_held_fix_is_never_current(
    steps: list[tuple[str, int | None]],
) -> None:
    """Answers near and far and without a fix, requests lost in a row, adverts with a changed
    position, exclusions (short, or over a day), removals, time as no candidate, and restarts of
    the gateway (also a crash, a start without the saved schedule, or one that cannot tell how
    long it was stopped), in any order. After each answer the scheduler's reference is the
    telemetry fix the observer publishes (R1). A held fix shows in a document whose position is
    current or ageing only once its probe confirmed it. One silence settled as the last known
    position (R4) shows so only as the last fix of a trip does: while only answers without a fix
    came since, within the hour of it (ADR 0024); the next fix replaces it. A last known position
    from telemetry lies within R of the newest fix an answer reported since the last advert,
    exclusion, removal, withdrawal or a restart that lost a held fix: no older place. A fix or a
    reading from before an exclusion or a removal never shows again, also after a restart, and
    neither leaves a fix held (#278)."""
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
        elif kind in ("restart", "crash", "reset", "clockback"):
            if KEY in gateway.observer._held_fixes:  # in memory only: lost, never stored
                watch.newest = None
            if kind == "crash":
                gateway.crash(float(value or 0))
            else:
                schedule, dated = kind != "reset", kind != "clockback"
                gateway.restart(float(value or 0), schedule=schedule, dated=dated)
        elif kind == "aside":
            gateway.aside(float(value or 0))
        else:
            watch.withdraw(gateway.now + 1.0)  # the exclusion's or the removal's time
            if kind == "added":
                gateway.removed_and_added(value or 0)
            else:
                gateway.excluded_and_included(float(value or 0))
            assert KEY not in gateway.observer._held_fixes, steps
        watch.shown(gateway.documents(sent), gateway.now, steps)
