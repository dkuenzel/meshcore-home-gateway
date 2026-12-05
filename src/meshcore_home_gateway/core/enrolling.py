"""Enrolling (ADR 0038): a household mode that ends by itself.

Pure: the rules of the window, of the gateway's own adverts and their daily cap, of the radio's
key and name at each connect, and of the devices added during a window. `Stored` is the state
file's section `enrolling` (state.EnrollingRecord); the service (enrolling.py) settles it at the
start and at each tick, changes it with these functions and writes it. Its times are wall times,
so that a restart resumes a window and the time the gateway was stopped counts; within a run the
10 minutes between two adverts stay the advertiser's, on the monotonic clock, and the functions
that need them take the advertiser's next time as an argument.

The numbers are constants of the code, each with its reason: changing one is a decision.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Final, Literal, get_args

from meshcore_home_gateway.core.companion import DAY_S
from meshcore_home_gateway.core.contacts import PREFIX_HEX_DIGITS

# `on` opens a window this long, and `extend` adds this to its end: time for one person to take
# a new device through its steps (add this home, allow it telemetry, press Advert), with three of
# the radio's adverts, 10 minutes apart
WINDOW_S: Final = 1800.0
# a window ends at most this long after its start (`until_max`), and an end further ahead of the
# host's clock closes it: the daily cap's 12 adverts fit in one window of this length
LONGEST_S: Final = 7200.0
# the gateway's own adverts (a window's and the one after a new name) in any 24 hours: one window
# of 2 hours, or four of 30 minutes, about 16 s of airtime a day at EU/UK Narrow; presses and
# requests are a person's acts, which ADR 0033's 10 minutes bound, and do not count
DAILY_CAP: Final = 12
# a request with the id of the last request taken, within this, is a copy (a QoS 1 resend) and
# changes nothing: a copy of `extend` would add another 30 minutes. As long as ADR 0033 keeps
# the id of an advert request
COPY_S: Final = 600.0
# the finding after a new radio key lasts until a window opens, and at most this long: a week
# in which the household meets its companions that lost the gateway
KEY_CHANGED_S: Final = 7 * DAY_S
# the devices added during a window that the document lists, the newest first: more than a
# household enrols at once, and 16 entries with the longest names stay below 16 KiB
ADDED_MAX: Final = 16
# Enrolling requests on `advert/send`, each written to the state file at once: one a second
# beyond a burst of 30, as the telemetry requests that write the exclusions file
REQUESTS_PER_S: Final = 1.0
REQUESTS_BURST: Final = 30.0

Action = Literal["on", "extend", "off"]  # the value of a request's key `enrolling`
ACTIONS: Final[tuple[Action, ...]] = get_args(Action)
OwnSource = Literal["enrolling", "new_name"]  # the gateway's own adverts: a window's, a name's
OWN_SOURCES: Final[tuple[OwnSource, ...]] = get_args(OwnSource)


@dataclass(frozen=True, slots=True)
class Stored:
    """The section `enrolling` of the state file; wall times. The empty one is what a section
    that cannot be read counts as: no window and nothing due, so it cannot cause an advert."""

    started_at: float | None = None  # the open or the last window: its start
    until: float | None = None  # and its end; open while now < until
    id: str | None = None  # the last request taken
    adverts: tuple[float, ...] = ()  # the gateway's own adverts of the last 24 hours, oldest first
    advert_at: float | None = None  # the last advert written to the radio, of any source
    # the devices added during the open or the last window: key and when, the newest first
    added: tuple[tuple[str, float], ...] = ()
    radio_key: str | None = None  # the radio's full key at the last connect
    radio_name: str | None = None  # and its name
    name_advert: str | None = None  # a new name that one of the gateway's own adverts must carry
    key_changed_at: float | None = None  # when the radio's key changed: the finding's start


# --- the window ---------------------------------------------------------------------------------


def is_open(stored: Stored, now: float) -> bool:
    return stored.until is not None and now < stored.until


def until_max(stored: Stored, now: float) -> float | None:
    """The latest end `extend` can reach: 2 hours after the start, and at most 2 hours from now,
    so that it never sets an end that the next settle closes."""
    return None if stored.started_at is None else _latest(stored.started_at, now)


def _latest(started_at: float, now: float) -> float:
    return min(started_at, now) + LONGEST_S


def request(stored: Stored, action: Action, request_id: str, now: float) -> Stored:
    """A request taken: `on` opens a window, `extend` adds WINDOW_S to an open one up to
    until_max and opens one as `on` while closed, `off` closes an open one at once. `on` while
    open and `off` while closed change nothing but the id. A window that opens lists no device
    yet and ends the finding of a new key."""
    taken, until = replace(stored, id=request_id), stored.until
    if until is not None and now < until:  # open
        if action == "off":
            return replace(taken, until=now)
        if action == "extend":
            start = now if stored.started_at is None else stored.started_at  # kept with `until`
            return replace(taken, until=min(until + WINDOW_S, _latest(start, now)))
        return taken
    if action == "off":
        return taken
    return replace(taken, started_at=now, until=now + WINDOW_S, added=(), key_changed_at=None)


def is_copy(request_id: str | None, last: tuple[str, float] | None, now: float) -> bool:
    """Whether a request is a copy of the last one taken (`last`: its id and when, on the
    monotonic clock, as `now`). A request without an id is never one."""
    if request_id is None or last is None:
        return False
    return request_id == last[0] and 0 <= now - last[1] < COPY_S


# --- the clock ----------------------------------------------------------------------------------


def settle(stored: Stored, now: float) -> Stored:
    """The section as the host's clock says now, at the start and at each tick; a result that
    differs is written back. A time ahead of now (the clock went back) is set to now, so that
    it ages out from the step; an end more than LONGEST_S ahead closes the window. The adverts
    older than 24 hours leave, and so does the finding's start after KEY_CHANGED_S. A clock
    that steps forward lets the stored times age out early."""
    until = stored.until
    if until is not None and until - now > LONGEST_S:
        until = now
    adverts = sorted(min(at, now) for at in stored.adverts if now - at < DAY_S)
    changed = stored.key_changed_at
    if changed is not None and now - changed >= KEY_CHANGED_S:
        changed = None
    return replace(
        stored,
        started_at=_not_ahead(stored.started_at, now),
        until=until,
        adverts=tuple(adverts[-DAILY_CAP:]),
        advert_at=_not_ahead(stored.advert_at, now),
        key_changed_at=_not_ahead(changed, now),
    )


def _not_ahead(at: float | None, now: float) -> float | None:
    return None if at is None else min(at, now)


# --- the gateway's own adverts ------------------------------------------------------------------


def due(stored: Stored, now: float) -> OwnSource | None:
    """Which of the gateway's own adverts is due: a window's while one is open, else one after
    a new name, which also goes after the window."""
    if is_open(stored, now):
        return "enrolling"
    return "new_name" if stored.name_advert is not None else None


def adverts_24h(stored: Stored, now: float) -> int:
    return sum(1 for at in stored.adverts if now - at < DAY_S)


def cap_free_at(stored: Stored, now: float) -> float | None:
    """When the daily cap allows the next advert of the gateway's own (`daily_cap` until then):
    when its oldest of the last 24 hours turns 24 hours old; None while it allows one now."""
    counted = sorted(at for at in stored.adverts if now - at < DAY_S)
    if len(counted) < DAILY_CAP:
        return None
    return counted[-DAILY_CAP] + DAY_S


def next_advert_at(stored: Stored, now: float, after: float | None) -> float | None:
    """When the gateway's next advert of its own may go: the later of the advertiser's next time
    (`after`: the end of its 10 minutes, None once they are over) and the time the cap frees
    one. None when none is due, when nothing holds it back, and when the window ends first
    (unless a name advert is due, which goes after it)."""
    if due(stored, now) is None:
        return None
    times = [at for at in (after, cap_free_at(stored, now)) if at is not None]
    if not times:
        return None
    at = max(times)
    if stored.name_advert is None and stored.until is not None and at >= stored.until:
        return None
    return at


def claim(stored: Stored, at: float, name: str, *, own: bool) -> Stored:
    """An advert claimed at the radio's lock at `at`, carrying `name`: the last advert of any
    source, and for one of the gateway's own (`own`) one more in the cap. Any advert that
    carries the name due settles it."""
    adverts = tuple(sorted((*stored.adverts, at)))[-DAILY_CAP:] if own else stored.adverts
    name_advert = None if name == stored.name_advert else stored.name_advert
    return replace(stored, adverts=adverts, advert_at=at, name_advert=name_advert)


def unclaim(stored: Stored, before: Stored) -> Stored:
    """The claim taken back (the radio built no advert, or its time could not be stored): what
    it changed as `before` it, what changed meanwhile as it is."""
    return replace(
        stored,
        adverts=before.adverts,
        advert_at=before.advert_at,
        name_advert=before.name_advert,
    )


# --- after a new name, after a new key ----------------------------------------------------------


def connected(stored: Stored, key: str, name: str, *, profile_writes: bool, now: float) -> Stored:
    """At each connect, after the managed profile's writes: the radio's key and name against
    those stored at the last one.

    * No stored key: both are stored; nothing else.
    * The same key, another name: one advert is due where the profile writes (`profile_writes`:
      tested firmware with `manage` `auto` or `always`), replacing a name due before; under
      `observe` the name is stored and none is due, and a due one is dropped.
    * Another key: no advert. The finding starts, a due name is dropped, and an open window
      closes: a new identity is announced only when a person opens a window for it.
    """
    if stored.radio_key is None:
        return replace(stored, radio_key=key, radio_name=name)
    if key != stored.radio_key:
        until = now if is_open(stored, now) else stored.until
        return replace(
            stored,
            radio_key=key,
            radio_name=name,
            name_advert=None,
            key_changed_at=now,
            until=until,
        )
    name_advert = name if name != stored.radio_name else stored.name_advert
    if not (profile_writes and name_advert):  # every node drops an advert without a name
        name_advert = None
    return replace(stored, radio_name=name, name_advert=name_advert)


def changed_key(stored: Stored, now: float) -> str | None:
    """The new key's first 12 digits while the finding `radio_key_changed` lasts: from the
    change until a window opens, at most KEY_CHANGED_S."""
    changed = stored.key_changed_at
    if changed is None or stored.radio_key is None or now - changed >= KEY_CHANGED_S:
        return None
    return stored.radio_key[:PREFIX_HEX_DIGITS]


# --- the devices added during a window ----------------------------------------------------------


def add(stored: Stored, key: str, now: float) -> Stored | None:
    """A contact the household added: the newest first, at most ADDED_MAX; one added again moves
    to the front. None if no window is open: it is not one added during a window."""
    if not is_open(stored, now):
        return None
    others = tuple(entry for entry in stored.added if entry[0] != key)
    return replace(stored, added=((key, now), *others)[:ADDED_MAX])


def drop(stored: Stored, keys: Collection[str]) -> Stored:
    """The devices whose contact was forgotten or left the table."""
    if not any(key in keys for key, _ in stored.added):
        return stored
    return replace(stored, added=tuple(entry for entry in stored.added if entry[0] not in keys))
