"""Each contact's presence (ADR 0035, #168): one record per contact of the radio, fed with every
report of it and the time the gateway listened, read by every front end.

Pure and total: the observer feeds it with the gateway's precise times, and its tick adds the time
that passed while the radio was live, never a fixed minute: time with the gateway stopped or its
radio away is no silence. A record keeps ages, not times, so that a restart neither expires nor
revives anything (the state file keeps them, as the schedule of ADR 0024). The thresholds are
fixed:

* `heard`: silent for less than W, and, if the poller asks it, fewer than two unanswered requests
  in a row since its last report; W is ADR 0024's bound, max(1 h, 3 of its intervals), for a
  contact the poller asks, else 24 h;
* `quiet`: not `heard`, silent for less than L: 24 h, the telemetry day, if asked, else 7 days;
* `long_quiet`: silent for L or longer; `never`: no report since it became a contact.

`recent` is the telemetry day alone: silent for less than 24 h, asked or not.

The position state (#184) says whether the gateway still stands behind a contact's position:
`current` and `ageing` while it is confirmed, `last_known` once reports stopped and until the
horizon (`[telemetry] last_known_days`), `fixed` for the site of a repeater, room server or
sensor, `None` for none, one withdrawn or one past the horizon.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final, Literal, get_args

HOUR_S: Final = 3600.0
DAY_S: Final = 86_400.0
ASKED_INTERVALS: Final = 3  # ADR 0024: an answer is current for max(1 h, 3 of its intervals)
OTHER_HEARD_S: Final = DAY_S
ASKED_QUIET_S: Final = DAY_S  # the telemetry day
OTHER_QUIET_S: Final = 7 * DAY_S
RECENT_S: Final = DAY_S
UNANSWERED_MAX: Final = 2  # requests unanswered in a row that end `heard` for an asked contact

Presence = Literal["heard", "quiet", "long_quiet", "never"]
PRESENCES: Final[tuple[Presence, ...]] = get_args(Presence)
Source = Literal["advert", "message", "telemetry", "path"]
PositionState = Literal["current", "ageing", "last_known", "fixed"]
POSITION_STATES: Final[tuple[PositionState, ...]] = get_args(PositionState)
ADVERT_CURRENT_S: Final = HOUR_S  # a companion's advert position (ADR 0024's least bound)
AGEING_INTERVALS: Final = 2  # a telemetry position not reported for 2 intervals is ageing
# the telemetry states that end a position from telemetry at once, without a last known one:
# answers without a fix for over an hour, an exclusion, telemetry off; None: not asked at all
WITHDRAWN: Final = frozenset({"no_position", "excluded", "off"})


@dataclass(slots=True)
class Record:
    silence_s: float | None = None  # listened since its last report; None: never reported
    unanswered: int = 0  # requests unanswered in a row since its last report
    reported_at: float | None = None  # the wall clock of its last report in this run
    via: Source | None = None  # and how it came


def heard_window_s(interval_s: float | None) -> float:
    """W: ADR 0024's bound for a contact the poller asks every `interval_s`, else a day."""
    if interval_s is None:
        return OTHER_HEARD_S
    return max(HOUR_S, ASKED_INTERVALS * interval_s)


def _age(value: float) -> float:
    """An age as kept: below zero (the clock went back) or not finite counts as zero."""
    return value if math.isfinite(value) and value > 0 else 0.0


def position_state(
    source: str | None,
    reported_at: float | None,
    now: float,
    *,
    companion: bool,
    telemetry_state: str | None,
    interval_s: float | None,
    horizon_s: float,
) -> PositionState | None:
    """The state of a position from `source` ("advert", "telemetry", None: no position),
    reported at `reported_at` (the gateway's clock). From adverts: a companion's is current for
    an hour after its report, a repeater's, room server's or sensor's is `fixed`. From telemetry:
    current while its answers are (`telemetry_state` answering, ADR 0024), `ageing` once no fix
    came for two of its intervals (`interval_s`, None while the poller asks nobody: current);
    withdrawn at once (WITHDRAWN). Any other ends in `last_known` for the horizon (a retention:
    the wall clock), then None."""
    if source is None:
        return None
    if source == "advert" and not companion:
        return "fixed"
    age = _age(now - reported_at) if reported_at is not None else math.inf
    if source == "advert":
        if age < ADVERT_CURRENT_S:
            return "current"
    elif telemetry_state is None or telemetry_state in WITHDRAWN:
        return None
    elif telemetry_state == "answering":
        ageing = interval_s is not None and age >= AGEING_INTERVALS * interval_s
        return "ageing" if ageing else "current"
    return "last_known" if age < horizon_s else None


class Companions:
    """The records, by contact key; a contact that left the radio's table has none."""

    def __init__(self, records: Mapping[str, Record] | None = None) -> None:
        self.records: dict[str, Record] = dict(records or {})

    def keep(self, keys: Iterable[str]) -> list[str]:
        """The contacts of a table read: those that left lose their record, a new one starts
        `never`; the keys without a record before, in the order given."""
        current = list(keys)
        for key in set(self.records) - set(current):
            del self.records[key]
        added = [key for key in current if key not in self.records]
        for key in added:
            self.records[key] = Record()
        return added

    def seed(self, key: str, silence_s: float) -> None:
        """The silence of a contact without a saved record, from what the gateway kept before it
        (the first start after 2.2, a state file lost): only for one still `never`."""
        record = self.records.get(key)
        if record is not None and record.silence_s is None:
            record.silence_s = _age(silence_s)

    def reported(self, key: str, at: float, now: float, via: Source) -> bool:
        """A report of the contact at `at`: its silence becomes the time since then, its
        unanswered requests none. A report older than the newest one changes nothing. True when
        it was taken."""
        record = self.records.get(key)
        if record is None:
            return False
        since = _age(now - at)
        if record.silence_s is not None and record.silence_s < since:
            return False
        record.silence_s, record.unanswered = since, 0
        record.reported_at, record.via = at, via
        return True

    def unanswered(self, key: str) -> None:
        """A request the poller counted as unanswered."""
        record = self.records.get(key)
        if record is not None:
            record.unanswered += 1

    def listened(self, elapsed_s: float) -> None:
        """The radio was live for `elapsed_s`: silence for each contact reported before."""
        elapsed = _age(elapsed_s)
        for record in self.records.values():
            if record.silence_s is not None:
                record.silence_s += elapsed

    def presence(self, key: str, interval_s: float | None) -> Presence | None:
        """Heard, quiet, long_quiet or never; `interval_s`: the poller's interval while it asks
        the contact, None while it does not. None for a key without a record."""
        record = self.records.get(key)
        if record is None:
            return None
        silence = record.silence_s
        if silence is None:
            return "never"
        asked = interval_s is not None
        stopped = asked and record.unanswered >= UNANSWERED_MAX
        if silence < heard_window_s(interval_s) and not stopped:
            return "heard"
        return "quiet" if silence < (ASKED_QUIET_S if asked else OTHER_QUIET_S) else "long_quiet"

    def recent(self, key: str) -> bool | None:
        """Silent for less than the telemetry day; None for a key without a record."""
        record = self.records.get(key)
        if record is None:
            return None
        return record.silence_s is not None and record.silence_s < RECENT_S
