"""The movement rule through the real scheduler and observer (ADR 0035, #177): the published
telemetry fix is the rule's only reference (R1), an answer changes it only when the rule publishes
it (R2), and silence settles a held excursion as the last known position (R4). A small driver
joins the two as the poller does, on one clock."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from meshcore_home_gateway.core import lpp
from meshcore_home_gateway.core.airtime import Costs, meshcore_lora
from meshcore_home_gateway.core.budget import AirtimeBudget
from meshcore_home_gateway.core.companion import REST_RADIUS_M, Move
from meshcore_home_gateway.core.model import Position, distance_m
from meshcore_home_gateway.core.telemetry import Answer, Candidate, Poll, Scheduler
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.observer import Observer
from meshcore_home_gateway.ports import ContactsRead
from meshcore_home_gateway.protocol import codec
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
    the scheduler gave; each outcome refreshes the contact's document; one clock for both."""

    def __init__(self) -> None:
        self.now = float(NOW)
        self.bus = FakeBus()
        self.scheduler = Scheduler(self.now, lanes=wide)
        self.observer = Observer(self.bus, Topics("meshcore", "radio1"), wall_clock=self.clock)
        self.observer.telemetry_state = lambda key: self.scheduler.state(key, self.now)
        self.observer.telemetry_interval = lambda key: self.scheduler.interval_s(key, self.now)
        self.observer.last_known_s = 7 * 86_400.0
        self.contact = ALICE
        self.observer.radio_event(ContactsRead({KEY: record(self.contact)}, self.now))
        self.moves: list[Move] = []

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
    ),
    min_size=2,
    max_size=30,
)


class Watch:
    """What the property test follows across steps: the fixes held and neither confirmed nor
    settled, the one that waits for its probe, and the newest fix an answer reported while it may
    still show."""

    def __init__(self) -> None:
        self.held: set[tuple[float, str | None]] = set()
        self.holding: tuple[float, str | None] | None = None
        self.newest: Position | None = None

    def answered(self, fix: int, move: Move, at: float) -> None:
        self.newest = lpp.centre(fix, 85_677)
        if move == "hold":
            self.holding = (self.newest.latitude, iso(at))
            self.held.add(self.holding)
        elif move == "confirm" and self.holding is not None:
            self.held.discard(self.holding)

    def shown(self, documents: list[dict[str, Any]], steps: object) -> None:
        for document in documents:
            state, source = document["position_state"], document["position_source"]
            shown = (document["latitude"], document["position_at"])
            if state is None:
                self.newest = None
            if source != "telemetry":
                continue
            if state == "last_known":
                self.held.discard(shown)  # settled by silence
                if self.newest is not None:
                    place = Position(document["latitude"], document["longitude"])
                    assert distance_m(place, self.newest) <= REST_RADIUS_M, steps
            elif state in ("current", "ageing"):
                assert shown not in self.held, steps


@PROPERTY
@given(STEPS)
def test_the_published_fix_stays_the_reference_and_a_held_fix_is_never_current(
    steps: list[tuple[str, int | None]],
) -> None:
    """Answers near and far and without a fix, requests lost in a row, adverts with a changed
    position and exclusions, in any order. After each answer the scheduler's reference is the
    telemetry fix the observer publishes (R1). A held fix shows in a document whose position is
    current or ageing only once its probe confirmed it, or after silence settled it as the last
    known position (R4). A last known position from telemetry lies within R of the newest fix
    an answer reported since the last advert, exclusion or withdrawal: no older place."""
    gateway = Gateway()
    watch = Watch()
    for kind, value in steps:
        sent = len(gateway.bus.published)
        if kind == "answer":
            fix = None if value is None else HOME + value
            move = gateway.answer(NO_FIX if fix is None else gps(fix))
            if fix is not None:
                watch.answered(fix, move, gateway.now)
            rest = gateway.scheduler._contacts[KEY].movement.rest  # R1, in the scheduler
            assert rest == gateway.observer.telemetry_fix(KEY), steps
        elif kind == "lost":
            gateway.lost(value or 1)
        elif kind == "advert":
            gateway.advert(HOME + (value or 0))
            watch.newest = None
        else:
            gateway.excluded_and_included()
            watch.newest = None
        watch.shown(gateway.documents(sent), steps)
