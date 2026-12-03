"""Each contact's presence and position state (ADR 0035, #168, #184): the module's rules, without
the observer."""

from __future__ import annotations

import math
from collections.abc import Sequence

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from meshcore_home_gateway.core.companion import (
    DAY_S,
    HOUR_S,
    MOTIONS,
    MOVES,
    POSITION_STATES,
    PRESENCES,
    REST_RADIUS_M,
    Companions,
    Move,
    Movement,
    Presence,
    heard_window_s,
    motion,
    moved,
    pace_s,
    position_state,
)
from meshcore_home_gateway.core.model import Position

KEY = "a1" * 32
NOW = 1_800_000_000.0
PROPERTY = settings(
    database=None,
    deadline=1000,
    print_blob=True,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
RANK: dict[Presence, int] = {"heard": 0, "quiet": 1, "long_quiet": 2, "never": 3}
# what can happen to a contact without a report: time listened, or a request unanswered
STEPS = st.lists(
    st.one_of(st.floats(0, 3 * DAY_S, allow_nan=False), st.just("unanswered")), max_size=20
)
INTERVALS = st.one_of(st.none(), st.floats(90.0, 6 * HOUR_S))


def companions(*keys: str) -> Companions:
    made = Companions()
    made.keep(keys or (KEY,))
    return made


def test_a_new_contact_is_never_heard_until_its_first_report() -> None:
    contacts = companions()
    assert (contacts.presence(KEY, None), contacts.recent(KEY)) == ("never", False)
    contacts.listened(10 * DAY_S)  # silence counts only after a report
    assert contacts.presence(KEY, None) == "never"
    assert contacts.reported(KEY, NOW - 60, NOW, "advert")
    assert (contacts.presence(KEY, None), contacts.recent(KEY)) == ("heard", True)
    assert (contacts.records[KEY].reported_at, contacts.records[KEY].via) == (NOW - 60, "advert")


@pytest.mark.parametrize(
    ("silence_s", "interval_s", "presence", "recent"),
    [
        (DAY_S - 1, None, "heard", True),  # another contact: W = 24 h
        (DAY_S, None, "quiet", False),
        (7 * DAY_S - 1, None, "quiet", False),
        (7 * DAY_S, None, "long_quiet", False),
        (HOUR_S - 1, 600.0, "heard", True),  # asked every 10 min: W = max(1 h, 30 min)
        (HOUR_S, 600.0, "quiet", True),  # quiet, and still recent: the day is not over
        (3 * 2400.0 - 1, 2400.0, "heard", True),  # every 40 min: W = 2 h
        (DAY_S - 1, 600.0, "quiet", True),
        (DAY_S, 600.0, "long_quiet", False),  # L = 24 h, the telemetry day
    ],
)
def test_the_thresholds_are_adr_0024s_bound_and_the_telemetry_day(
    silence_s: float, interval_s: float | None, presence: str, recent: bool
) -> None:
    contacts = companions()
    contacts.reported(KEY, NOW, NOW, "message")
    contacts.listened(silence_s)
    assert contacts.presence(KEY, interval_s) == presence
    assert contacts.recent(KEY) is recent


def test_two_unanswered_requests_in_a_row_end_heard_until_the_next_report() -> None:
    contacts = companions()
    contacts.reported(KEY, NOW, NOW, "telemetry")
    contacts.unanswered(KEY)
    assert contacts.presence(KEY, 600.0) == "heard"
    contacts.unanswered(KEY)
    assert contacts.presence(KEY, 600.0) == "quiet"
    assert contacts.presence(KEY, None) == "heard"  # not asked: requests do not count
    contacts.reported(KEY, NOW + 5, NOW + 5, "path")
    assert contacts.presence(KEY, 600.0) == "heard"


def test_an_older_report_changes_nothing_and_a_future_one_is_now() -> None:
    contacts = companions()
    contacts.reported(KEY, NOW, NOW, "message")
    contacts.listened(120)
    assert not contacts.reported(KEY, NOW - 600, NOW + 120, "advert")
    assert contacts.records[KEY].silence_s == 120
    assert contacts.reported(KEY, NOW + 9999, NOW + 120, "advert")  # the clock went back
    assert contacts.records[KEY].silence_s == 0


def test_silence_takes_no_negative_or_endless_time() -> None:
    contacts = companions()
    contacts.reported(KEY, NOW, NOW, "message")
    for elapsed in (-50.0, math.inf, math.nan):
        contacts.listened(elapsed)
    assert contacts.records[KEY].silence_s == 0


def test_a_table_read_keeps_the_records_of_its_contacts_only() -> None:
    bob = "b2" * 32
    contacts = companions(KEY, bob)
    contacts.reported(KEY, NOW, NOW, "message")
    assert contacts.keep([KEY, "c3" * 32]) == ["c3" * 32]
    assert set(contacts.records) == {KEY, "c3" * 32}
    assert contacts.records[KEY].silence_s == 0  # kept
    assert contacts.presence(bob, None) is None


def test_a_seed_sets_the_silence_of_a_contact_never_heard_only() -> None:
    contacts = companions()
    contacts.seed(KEY, 3 * HOUR_S)
    assert contacts.presence(KEY, None) == "heard"
    contacts.seed(KEY, 30 * DAY_S)  # it has one now
    assert contacts.records[KEY].silence_s == 3 * HOUR_S


def test_w_is_at_least_an_hour_and_a_day_for_another_contact() -> None:
    assert heard_window_s(None) == DAY_S
    assert heard_window_s(60.0) == HOUR_S
    assert heard_window_s(7200.0) == 6 * HOUR_S
    assert PRESENCES == ("heard", "quiet", "long_quiet", "never")


@PROPERTY
@given(st.floats(0, 3 * DAY_S, allow_nan=False), STEPS, INTERVALS)
def test_without_a_report_a_contact_never_moves_towards_heard(
    silence_s: float, steps: list[float | str], interval_s: float | None
) -> None:
    """ADR 0035's property: time and unanswered requests only ever take a contact away from
    `heard`, and `recent` never comes back, whatever the ticks are and however they fall."""
    contacts = companions()
    contacts.reported(KEY, NOW - silence_s, NOW, "advert")
    before, was_recent = contacts.presence(KEY, interval_s), contacts.recent(KEY)
    assert before is not None
    for step in steps:
        if isinstance(step, str):
            contacts.unanswered(KEY)
        else:
            contacts.listened(step)
        now, recent = contacts.presence(KEY, interval_s), contacts.recent(KEY)
        assert now is not None
        assert RANK[now] >= RANK[before]
        assert not (recent and not was_recent)
        before, was_recent = now, recent


@PROPERTY
@given(st.lists(st.floats(0, 120.0, allow_nan=False), min_size=1, max_size=50), INTERVALS)
def test_the_states_do_not_depend_on_how_the_time_is_cut_into_ticks(
    ticks: list[float], interval_s: float | None
) -> None:
    """Ticks 30 s or 60 s apart, or any others, give the state of the time they add up to."""
    stepped, whole = companions(), companions()
    for contacts in (stepped, whole):
        contacts.reported(KEY, NOW, NOW, "message")
    for tick in ticks:
        stepped.listened(tick)
    whole.listened(sum(ticks))
    assert stepped.records[KEY].silence_s == pytest.approx(whole.records[KEY].silence_s)
    boundaries = (heard_window_s(interval_s), DAY_S)
    if not any(math.isclose(sum(ticks), edge) for edge in boundaries):  # the last bit may differ
        assert stepped.presence(KEY, interval_s) == whole.presence(KEY, interval_s)


WEEK = 7 * DAY_S


def where(
    source: str | None,
    age_s: float | None,
    *,
    companion: bool = True,
    state: str | None = "answering",
    interval_s: float | None = 600.0,
    horizon_s: float = WEEK,
) -> str | None:
    reported = None if age_s is None else NOW - age_s
    return position_state(
        source,
        reported,
        NOW,
        companion=companion,
        telemetry_state=state,
        interval_s=interval_s,
        horizon_s=horizon_s,
    )


@pytest.mark.parametrize(
    ("source", "age_s", "options", "expected"),
    [
        (None, None, {}, None),  # no position
        ("advert", 30 * DAY_S, {"companion": False}, "fixed"),  # a site: no expiry
        ("advert", HOUR_S - 1, {}, "current"),  # a companion's advert: an hour
        ("advert", HOUR_S, {}, "last_known"),
        ("advert", WEEK, {}, None),  # past the horizon
        ("advert", -60.0, {}, "current"),  # the clock went back: an age of zero
        ("telemetry", 1199.0, {}, "current"),  # answering, a fix within two intervals
        ("telemetry", 1200.0, {}, "ageing"),  # no fix for two of its 10 min intervals
        ("telemetry", 5000.0, {"interval_s": None}, "current"),  # paused: nobody is asked
        ("telemetry", 2 * HOUR_S, {"state": "away"}, "last_known"),  # silence
        ("telemetry", 2 * DAY_S, {"state": "no_answer"}, "last_known"),
        ("telemetry", 3 * DAY_S, {"state": "waiting"}, "last_known"),
        ("telemetry", WEEK, {"state": "away"}, None),  # the horizon
        ("telemetry", 60.0, {"state": "away", "horizon_s": 0.0}, None),  # 0: none, as 2.2
        ("telemetry", 60.0, {"state": "no_position"}, None),  # withdrawn at once
        ("telemetry", 60.0, {"state": "excluded"}, None),
        ("telemetry", 60.0, {"state": "off"}, None),  # telemetry off in the configuration
        ("telemetry", 60.0, {"state": None}, None),  # a type no longer asked
    ],
)
def test_the_position_state_follows_reports_silence_and_withdrawal(
    source: str | None, age_s: float | None, options: dict[str, object], expected: str | None
) -> None:
    """ADR 0035, *Positions*: silence ages a position, withdrawal ends it at once, the horizon
    bounds how long a last known one shows."""
    assert where(source, age_s, **options) == expected  # type: ignore[arg-type]
    assert expected is None or expected in POSITION_STATES


@PROPERTY
@given(
    st.sampled_from(["advert", "telemetry"]),
    st.floats(0, 30 * DAY_S, allow_nan=False),
    st.sampled_from(["answering", "away", "no_answer", "waiting", "no_path", "look_alike"]),
    st.floats(0, 30 * DAY_S, allow_nan=False),
)
def test_without_a_report_a_position_never_moves_back_towards_current(
    source: str, age_s: float, state: str, later_s: float
) -> None:
    """ADR 0035's property: time alone never brings a position back; the telemetry state only
    turns from answering to a silence, as the scheduler's does without an answer."""
    rank = {"current": 0, "ageing": 1, "last_known": 2, None: 3}
    before = where(source, age_s, state="answering")
    after = where(source, age_s + later_s, state=state)
    assert rank[after] >= rank[before]


# --- movement (#177) -----------------------------------------------------------------------------

REST = Position(52.0, 10.0)
R = REST_RADIUS_M


def north(m: float) -> Position:
    """A fix `m` metres north of REST (111 195 m to a degree of latitude)."""
    return Position(REST.latitude + m / 111_195.0, REST.longitude)


def walk(fixes: Sequence[Position | None], start: Movement | None = None) -> list[Move]:
    movement, said = start or Movement(), []
    for fix in fixes:
        movement, move = moved(movement, fix, R)
        said.append(move)
    return said


def test_the_first_fix_is_published_then_noise_at_rest_keeps_it() -> None:
    """ADR 0035, *Movement*: at rest the published position stays; each answer within R only
    refreshes its time, and slow drift is measured from the rest fix."""
    assert walk([REST, north(30), north(45), north(-40), None, north(50)]) == [
        "publish",
        "keep",
        "keep",
        "keep",
        "keep",
        "keep",  # exactly R is within it
    ]


def test_an_excursion_waits_for_its_probe_which_drops_or_confirms_it() -> None:
    assert walk([REST, north(80), north(10)]) == ["publish", "hold", "drop"]
    assert walk([REST, north(80), north(90)]) == ["publish", "hold", "confirm"]
    assert walk([REST, north(80), None, north(90)]) == ["publish", "hold", "keep", "confirm"]
    movement, _ = moved(Movement(REST), north(80), R)
    after, move = moved(movement, north(20), R)
    assert (move, after) == ("drop", Movement(REST))  # the rest fix stays the reference


def test_a_trip_publishes_every_fix_and_two_answers_within_r_end_it() -> None:
    """Two answers in a row within R of the fix before end a trip (today's two polls); the last
    fix of the trip is the rest fix."""
    fixes = [REST, north(80), north(200), north(300), north(400), north(430), north(450)]
    assert walk(fixes) == ["publish", "hold", "confirm", "publish", "publish", "publish", "publish"]
    movement = Movement()
    for fix in fixes:
        movement, _ = moved(movement, fix, R)
    assert movement == Movement(north(450), still=2, settle=1)
    assert not movement.moving
    assert walk([north(480), north(520)], movement) == ["keep", "hold"]  # from the rest fix


def test_after_a_trip_the_interval_doubles_up_to_the_resting_one() -> None:
    """90 s, 3, 6, 12, 15 min next to the gateway (ADR 0035)."""
    movement = Movement(REST, still=0)
    paces = []
    for fix in [REST, REST, REST, REST, REST, REST, REST]:
        movement, _ = moved(movement, fix, R)
        paces.append(pace_s(movement, 90.0, 900.0))
    assert paces == [90.0, 180.0, 360.0, 720.0, 900.0, 900.0, 900.0]
    held, _ = moved(Movement(REST, settle=2), north(80), R)
    assert pace_s(held, 90.0, 900.0) == 90.0  # a probe after the moving interval
    assert pace_s(Movement(), 90.0, 900.0) == 900.0  # a new contact counts as resting


def test_the_radius_is_the_setting() -> None:
    assert moved(Movement(REST), north(30), 25.0)[1] == "hold"
    assert moved(Movement(REST), north(400), 500.0)[1] == "keep"
    assert MOVES == ("keep", "hold", "drop", "confirm", "publish")


FIXES = st.lists(
    st.one_of(st.none(), st.floats(-2000.0, 2000.0, allow_nan=False).map(north)), max_size=30
)


@PROPERTY
@given(st.lists(st.floats(-R, R, allow_nan=False).map(north), max_size=30))
def test_noise_within_r_never_changes_the_published_fix(noise: list[Position]) -> None:
    assert set(walk([REST, *noise])[1:]) <= {"keep"}


@PROPERTY
@given(FIXES)
def test_an_excursion_is_published_only_when_its_probe_confirms_it(
    fixes: list[Position | None],
) -> None:
    """Replaying the moves on a published fix and a held one: a held fix is published only by
    `confirm`, right before the probe's own fix; a dropped one never."""
    published: list[Position] = []
    held: Position | None = None
    movement = Movement()
    for fix in fixes:
        movement, move = moved(movement, fix, R)
        assert (move == "keep") or fix is not None
        if move == "hold":
            assert held is None
            held = fix
        elif move in ("drop", "confirm"):
            assert held is not None
            if move == "confirm":
                assert fix is not None
                published += [held, fix]
            held = None
        elif move == "publish":
            assert held is None
            assert fix is not None
            published.append(fix)
        assert movement.held == (held is not None)
        assert movement.rest == (published[-1] if published else None)  # the reference


def test_the_motion_published_keeps_the_inner_states_private() -> None:
    """A probe counts as resting, the settling as moving (ADR 0035, *Movement*)."""
    assert motion(Movement(), 90.0, 900.0) == "resting"
    assert motion(Movement(REST, still=0), 90.0, 900.0) == "moving"
    assert motion(Movement(REST, held=True), 90.0, 900.0) == "resting"  # a probe
    assert motion(Movement(REST, settle=3), 90.0, 900.0) == "moving"  # 720 s
    assert motion(Movement(REST, settle=4), 90.0, 900.0) == "resting"  # 1440 s: at rest
    assert MOTIONS == ("resting", "moving")
