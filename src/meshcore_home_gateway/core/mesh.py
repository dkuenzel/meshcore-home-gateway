"""The observer's view of the mesh (ADR 0014): the radio's contacts with what the gateway learned
about them, and the nodes it heard but did not add.

Fed with what the radio reports and the wall-clock time; documents are built from it in
`views`. Positions and telemetry readings are kept for contacts only: a node the radio merely
heard keeps none (privacy, ADR 0016).

Each companion keeps the last check of its adverts (ADR 0018, `core.adverts`): whether the newest
advert the gateway checked carried its position. A position from adverts is shown only while the
radio's record holds one and that check, if any, carried one: the record keeps a position after
the companion stops sharing it (ADR 0025). A heard node keeps the time and flag of its
checked advert, never a position; and how many of its adverts were heard on each of the last 7
days, and whether its newest carries a position (#173, ADR 0032).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field, replace

from meshcore_home_gateway.core.lpp import Named
from meshcore_home_gateway.core.model import Position

NODE_TYPES = {1: "chat", 2: "repeater", 3: "room", 4: "sensor"}  # advert types
COMPANION = 1  # the advert type of a chat contact (NODE_TYPES): the only one checked
MAX_NODES = 50  # heard nodes kept; when full, the least recently heard of those heard once goes
NODE_TTL_S = 7 * 86_400.0  # a heard node is forgotten this long after it was last heard
ADVERT_DAYS = 7  # a heard node's adverts are counted on this many days, today's included (UTC)
HEARD_REFRESH_S = 3600.0  # telemetry answers alone move "last heard" at most this often
ANSWERED_SLACK_S = 60.0  # a saved answer's time, after the round trip between the clocks


def type_name(node_type: int) -> str:
    return NODE_TYPES.get(node_type, f"type_{node_type}")


def advert_day(at: float) -> int:
    """The day of a time on the gateway's wall clock, counted in UTC from 1970."""
    return int(at // 86_400)


@dataclass(frozen=True, slots=True)
class Node:
    """A node as the radio describes it: a contact record, or the record of an advert from a node
    it did not add."""

    public_key: str  # 64 lower-case hex digits
    name: str
    node_type: int
    flags: int = 0
    path_hops: int | None = None  # repeaters on the stored path; None: no path, the radio floods
    last_advert: int = 0  # the node's clock at its newest advert
    position: Position | None = None  # from its newest advert that carried one


@dataclass(frozen=True, slots=True)
class Signal:
    """How a packet arrived."""

    hops: int | None = None  # repeaters it passed; None: by direct route or not known
    snr_db: float | None = None
    rssi_dbm: int | None = None


@dataclass(frozen=True, slots=True)
class Heard:
    at: float  # the gateway's clock
    how: str  # "advert", "message", "telemetry", "path" (a path it sent, ADR 0035)
    signal: Signal = field(default_factory=Signal)


@dataclass(frozen=True, slots=True)
class Fix:
    """A position and when the gateway learned it."""

    position: Position
    at: float
    source: str  # "advert" or "telemetry"
    altitude_m: float | None = None


@dataclass(frozen=True, slots=True)
class AdvertCheck:
    """A companion's newest advert whose content the gateway checked (ADR 0018)."""

    at: int  # its timestamp, the contact's clock: the record's `last_advert` then
    carries: bool  # flag 0x10: a position everyone in range can read (also 0, 0: never had one)


def newer_check(one: AdvertCheck | None, other: AdvertCheck | None) -> AdvertCheck | None:
    """The check of the newer advert; `one` on a tie."""
    if one is None or (other is not None and other.at > one.at):
        return other
    return one


@dataclass(frozen=True, slots=True)
class Readings:
    """The readings of a contact's newest telemetry answer (ADR 0018)."""

    at: float  # the gateway's wall clock of the answer
    named: Named


@dataclass(slots=True)
class Tracked:
    node: Node
    first_heard: float | None = None
    heard: Heard | None = None
    fix: Fix | None = None
    position_received_at: float | None = None  # the newest telemetry answer with a position
    restored_heard: Heard | None = None  # last heard as the history knew it at the start
    readings: Readings | None = None  # of the newest telemetry answer
    # the last check of its adverts; on a heard node only its time and flag, never a position
    advert: AdvertCheck | None = None
    # a heard node heard again (a newer advert) or that was a contact: invented keys, each heard
    # once, cannot push it out of the heard nodes (SEC-011)
    heard_again: bool = False
    # the gateway's clock at the newest advert it heard, kept across a restart (ADR 0035, #184)
    advert_heard_at: float | None = None
    # a heard node: its adverts heard per day (`advert_day`) on the last ADVERT_DAYS, each once;
    # None while none was counted (one kept by a version before 2.3, or restored with `keys`)
    adverts: dict[int, int] | None = None
    shares_position: bool | None = None  # whether its newest advert carries one, never where


@dataclass(frozen=True, slots=True)
class _Kept:
    """What an earlier run knew about a contact, for its first table read in this one."""

    heard: Heard | None = None
    fix: Fix | None = None
    readings: Readings | None = None
    position_received_at: float | None = None
    advert: AdvertCheck | None = None
    advert_heard_at: float | None = None


@dataclass(frozen=True, slots=True)
class TableChange:
    """The difference between two reads of the contact table (full keys)."""

    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()  # the record differs: name, type, flags, path, position

    def __bool__(self) -> bool:
        return bool(self.added or self.removed or self.changed)


class Mesh:
    def __init__(self, *, max_nodes: int = MAX_NODES, node_ttl_s: float = NODE_TTL_S) -> None:
        self.contacts: dict[str, Tracked] = {}
        self.nodes: dict[str, Tracked] = {}  # heard, not contacts; least recently heard first
        self.max_contacts: int | None = None
        self._max_nodes = max_nodes
        self._node_ttl_s = node_ttl_s
        self._restored: dict[str, _Kept] = {}

    # --- contacts ------------------------------------------------------------------------------

    def restore(
        self, key: str, heard: Heard | None, fix: Fix | None, readings: Readings | None = None
    ) -> None:
        """What the history knows about a contact from before this run; it applies when the
        contact shows up in a table read."""
        kept = self._restored.get(key, _Kept())
        self._restored[key] = replace(kept, heard=heard, fix=fix, readings=readings)

    def restore_received(self, key: str, at: float) -> None:
        """When the contact's newest telemetry answer with a position came, from the saved
        schedule: kept for its first table read, or set at once if it is a contact without one."""
        tracked = self.contacts.get(key)
        if tracked is None:
            kept = self._restored.get(key, _Kept())
            self._restored[key] = replace(kept, position_received_at=at)
        elif tracked.position_received_at is None:
            tracked.position_received_at = at

    def restore_answered(self, key: str, at: float) -> None:
        """When the contact's newest telemetry answer came, from the saved schedule, before its
        first table read: readings the history kept of an older answer are not restored (it
        missed the later ones), so they cannot read as current."""
        kept = self._restored.get(key)
        if kept is None or kept.readings is None or kept.readings.at >= at - ANSWERED_SLACK_S:
            return
        self._restored[key] = replace(kept, readings=None)

    def restore_forgotten(self, key: str, at: float) -> None:
        """When the saved schedule last forgot the contact's answers (an exclusion, an inclusion,
        an add), before its first table read: readings and a position from telemetry the history
        kept from before are not restored, also beside a later answer (#278)."""
        kept = self._restored.get(key)
        if kept is None:
            return
        readings, fix = kept.readings, kept.fix
        if readings is not None and readings.at < at:
            readings = None
        # a fix 2.3.0a4 or earlier brought back after an exclusion: their schedule saved no
        # forget, and state.py dates one before its newest answer with a position for an entry
        # saved right after a move, or by 2.3.0a4 with a fix held. After a forget saved by this
        # version the next fix is published: a guard for a history that missed it
        if fix is not None and fix.source == "telemetry" and fix.at < at:
            fix = None
        self._restored[key] = replace(kept, readings=readings, fix=fix)

    def restore_advert(self, key: str, check: AdvertCheck) -> None:
        """The check an earlier run stored; it applies at the contact's first table read."""
        kept = self._restored.get(key, _Kept())
        self._restored[key] = replace(kept, advert=check)

    def restore_advert_heard(self, key: str, at: float) -> None:
        """When the gateway heard the contact's newest advert, from the ages saved (ADR 0035):
        kept for its first table read, or taken at once by a contact that has no newer one."""
        tracked = self.contacts.get(key)
        if tracked is None:
            kept = self._restored.get(key, _Kept())
            self._restored[key] = replace(kept, advert_heard_at=at)
        else:
            tracked.advert_heard_at = _latest(tracked.advert_heard_at, at)

    def advert_times(self) -> dict[str, float]:
        """When the gateway heard each contact's newest advert (`advert_heard_at`), also of those
        still waiting for their first table read, to save with the companions' ages."""
        kept = {k: v.advert_heard_at for k, v in self._restored.items() if v.advert_heard_at}
        heard = {k: t.advert_heard_at for k, t in self.contacts.items() if t.advert_heard_at}
        return {**kept, **heard}

    def contacts_read(self, nodes: Iterable[Node], at: float) -> TableChange:
        """A complete read of the radio's contact table."""
        current = {node.public_key: node for node in nodes}
        removed = tuple(key for key in self.contacts if key not in current)
        added, changed = [], []
        gone = [self.contacts.pop(key) for key in removed]
        for key, node in current.items():
            tracked = self.contacts.get(key)
            if tracked is None:
                added.append(key)
                tracked = self.nodes.pop(key, None) or Tracked(node)  # a heard node now added
                kept = self._restored.pop(key, _Kept())
                heard = kept.heard
                tracked.heard = _newer(tracked.heard, heard)
                tracked.restored_heard = heard
                tracked.fix = kept.fix
                tracked.readings = kept.readings
                tracked.position_received_at = kept.position_received_at
                tracked.first_heard = tracked.first_heard or (heard.at if heard else None)
                tracked.advert = newer_check(tracked.advert, kept.advert)  # heard, stored
                tracked.advert_heard_at = _latest(tracked.advert_heard_at, kept.advert_heard_at)
                previous = None
            else:
                previous = tracked.node
                if previous != node:
                    changed.append(key)
            tracked.node = node
            if node.node_type != COMPANION:
                tracked.advert = None
            self._advert_fix(tracked, previous, at)
            self.contacts[key] = tracked
        for tracked in gone:  # after the heard nodes just added left them: none of them evicted
            self._heard_again(tracked, at)
        return TableChange(tuple(added), removed, tuple(changed))

    def _heard_again(self, tracked: Tracked, at: float) -> None:
        """A contact that left the table is a heard node again while it counts as recently heard
        (so it can be added back), without what only a contact has: flags, path, position. It
        keeps the time and flag of its checked advert, so that it is checked when added back
        (ADR 0025). In its place by the time it was heard; then the limits apply."""
        if tracked.heard is None or at - tracked.heard.at > self._node_ttl_s:
            return
        node = replace(tracked.node, flags=0, path_hops=None, position=None)
        self.nodes[node.public_key] = Tracked(
            node,
            tracked.first_heard,
            tracked.heard,
            advert=tracked.advert,
            heard_again=True,
            advert_heard_at=tracked.advert_heard_at,
        )
        ordered = sorted(self.nodes.items(), key=lambda item: _heard_at(item[1]))  # stable
        self.nodes = dict(ordered)
        self.forget_nodes(at)

    def _advert_fix(self, tracked: Tracked, previous: Node | None, at: float) -> None:
        """A position from the contact's record: new when it differs from the record read before;
        on the first read of this run, kept unless the history already has a fix. None from
        adverts while the record holds none or the contact no longer shares it (`_shared`): an
        advert fix goes then, a telemetry fix stays."""
        position = tracked.node.position
        if position is None or not _shared(tracked):  # ADR 0025: no position from adverts
            if _from_advert(tracked.fix):
                tracked.fix = None
            return
        if previous is not None:
            if previous.position != position:
                tracked.fix = Fix(position, at, "advert")
            return
        if tracked.fix is None or (
            tracked.fix.source == "advert" and tracked.fix.position != position
        ):
            # the newest advert is at most this old; the one with the position may be older
            advert = tracked.node.last_advert
            tracked.fix = Fix(position, advert if 0 < advert <= at else at, "advert")

    def advert_checked(
        self, key: str, check: AdvertCheck, at: float, previous: Node | None = None
    ) -> bool:
        """A companion's advert was checked (`core.adverts`): the check replaces the one held,
        unless it is older, and the advert fix follows `_shared` (ADR 0025): dropped when the
        check carries none, the record's position when it carries one and the contact has no fix
        or an advert fix elsewhere, at its advert's time. A position that changed since
        `previous`, the record of the read before, replaces a telemetry fix too, at the read's
        time, as in `_advert_fix`, which ran under the check before; else a telemetry fix is never
        touched. True when the fix changed; nothing for a key that is no companion."""
        tracked = self.contacts.get(key)
        if tracked is None or tracked.node.node_type != COMPANION:
            return False
        if tracked.advert is not None and check.at < tracked.advert.at:
            return False
        tracked.advert = check
        before, position = tracked.fix, tracked.node.position
        if position is None or not _shared(tracked):
            if _from_advert(before):
                tracked.fix = None
        elif _from_telemetry(before) and previous is not None and previous.position != position:
            tracked.fix = Fix(position, at, "advert")
        elif before is None or (_from_advert(before) and before.position != position):
            advert = tracked.node.last_advert  # the newest advert carried it: its own time
            tracked.fix = Fix(position, advert if 0 < advert <= at else at, "advert")
        return tracked.fix != before

    def contact_heard(self, key: str, heard: Heard) -> bool:
        """A contact was heard (advert, message, telemetry, path); False if it is no contact."""
        tracked = self.contacts.get(key)
        if tracked is None:
            return False
        tracked.heard = _newer(tracked.heard, heard)
        if tracked.first_heard is None:
            tracked.first_heard = heard.at
        if heard.how == "advert":
            tracked.advert_heard_at = max(tracked.advert_heard_at or heard.at, heard.at)
        return True

    def contact_answered(
        self,
        key: str,
        at: float,
        position: Position | None,
        altitude_m: float | None,
        readings: Readings | None = None,
        *,
        moved: bool = True,
    ) -> bool:
        """A telemetry answer of the contact (ADR 0018); True when `heard` moved. Its readings,
        when given, replace those of the answer before.

        While only its answers are heard, `heard` moves at most every HEARD_REFRESH_S and keeps
        the signal of the last advert or message (an answer reports none). The fix changes only
        when the movement rule publishes the position (`moved`, ADR 0035, R2: else only its
        report time changes, whatever the fix's source), or when there is none: its time is when
        it changed, not when it was last confirmed. The rule's reference is the published
        telemetry fix (R1), so after an advert took its place the rule publishes the next one.
        Answers come in the order the poller took them (by frame, not by the wall clock, which
        may be set back)."""
        tracked = self.contacts.get(key)
        if tracked is None:
            return False
        if readings is not None:
            tracked.readings = readings
        heard = tracked.heard
        moved_heard = (
            heard is None or heard.how != "telemetry" or not 0 <= at - heard.at < HEARD_REFRESH_S
        )
        if moved_heard:
            answer = Heard(at, "telemetry", heard.signal if heard else Signal())
            if heard is not None and heard.how == "telemetry":  # also after the clock went back
                tracked.heard = answer
            else:  # an advert or message newer than the answer stays
                self.contact_heard(key, answer)
                moved_heard = tracked.heard is answer
        if position is not None:
            tracked.position_received_at = at
            if moved or tracked.fix is None:
                tracked.fix = Fix(position, at, "telemetry", altitude_m)
        return moved_heard

    def telemetry_fix(self, key: str, fix: Fix) -> None:
        """An earlier telemetry fix of the contact published now: the excursion a probe
        confirmed (ADR 0035). Its time stays its own; the answer was taken when it came."""
        tracked = self.contacts.get(key)
        if tracked is not None:
            tracked.fix = fix

    def forget_telemetry(self, key: str, at: float) -> bool:
        """The contact was excluded from telemetry, or the radio's table added it: its readings,
        `position_received_at` and a position from telemetry are forgotten
        (`forget_telemetry_fix`), on the contact or in what is kept for its first table read.
        `heard` stays. True if anything changed."""
        changed = self.forget_telemetry_fix(key, at)
        if (kept := self._restored.get(key)) is not None:
            forgotten = replace(kept, readings=None, position_received_at=None)
            changed |= forgotten != kept
            self._restored[key] = forgotten
        tracked = self.contacts.get(key)
        if tracked is not None:
            changed |= tracked.readings is not None or tracked.position_received_at is not None
            tracked.readings = tracked.position_received_at = None
        return changed

    def forget_telemetry_fix(self, key: str, at: float) -> bool:
        """A position from telemetry of the contact is forgotten, on the contact or in what is
        kept for its first table read. The position its record carries takes the place, as at a
        first table read, while the contact still shares it (ADR 0025). True if it changed."""
        changed = False
        if (kept := self._restored.get(key)) is not None and _from_telemetry(kept.fix):
            self._restored[key] = replace(kept, fix=None)
            changed = True
        tracked = self.contacts.get(key)
        if tracked is not None and _from_telemetry(tracked.fix):
            tracked.fix = None
            self._advert_fix(tracked, None, at)
            changed = True
        return changed

    def keep_known(
        self, answered: Collection[str], located: Collection[str], at: float
    ) -> list[str]:
        """What the saved schedule knows, before the first table read: the contacts whose newest
        answer it knows (`answered`), and whose newest answer with a position (`located`).
        Readings are kept only of the first, a position from telemetry only of the second; of
        every other contact they are forgotten (`forget_telemetry`, `forget_telemetry_fix`).
        Returns the contacts that changed."""
        changed = []
        for key in sorted({*self._restored, *self.contacts}):
            if key not in answered:
                forgot = self.forget_telemetry(key, at)
            elif key not in located:
                forgot = self.forget_telemetry_fix(key, at)
            else:
                continue
            if forgot:
                changed.append(key)
        return changed

    def forget(self, key: str) -> bool:
        """A contact no longer on the radio is forgotten (ADR 0037): its heard node, and what was
        kept for its first table read. True if it was a heard node."""
        self._restored.pop(key, None)
        return self.nodes.pop(key, None) is not None

    def path_reset(self, key: str) -> bool:
        """The radio forgot its path to the contact; True if the record had one."""
        tracked = self.contacts.get(key)
        if tracked is None or tracked.node.path_hops is None:
            return False
        tracked.node = replace(tracked.node, path_hops=None)
        return True

    # --- heard nodes ---------------------------------------------------------------------------

    def node_heard(self, node: Node, heard: Heard, *, advert: bool = False) -> bool:
        """An advert from a node the radio did not add; True the first time it is heard (within
        the memory of the heard nodes). Its position is dropped. `advert`: heard now, not taken
        from the history: a newer advert is counted on its day, and whether it carries a
        position is kept (#173); a copy or a replayed older one is not counted."""
        key = node.public_key
        if key in self.contacts:  # firmware 1.11 also reports a contact it has just added this way
            self.contact_heard(key, heard)
            return False
        tracked = self.nodes.pop(key, None)
        new = tracked is None
        if tracked is None:
            tracked = Tracked(replace(node, position=None), first_heard=heard.at)
        elif node.last_advert > tracked.node.last_advert:  # a newer advert, not a replay
            tracked.heard_again = True
        if advert and (new or node.last_advert > tracked.node.last_advert):
            day, counts = advert_day(heard.at), tracked.adverts or {}
            tracked.adverts = {**counts, day: counts.get(day, 0) + 1}
            tracked.shares_position = node.position is not None  # only with the flag, not 0, 0
        if new or node.last_advert >= tracked.node.last_advert:  # a replayed older advert: kept
            tracked.node = replace(node, position=None)
        tracked.heard = heard
        tracked.advert_heard_at = max(tracked.advert_heard_at or heard.at, heard.at)
        self.nodes[key] = tracked  # to the end: most recently heard
        self.forget_nodes(heard.at)
        return new

    def advert_heard(self, key: str, check: AdvertCheck) -> None:
        """A heard chat node's advert was checked from its NEW_ADVERT (`core.adverts.heard`):
        kept with the heard node, unless older, for the table read that adds it
        (ADR 0025)."""
        tracked = self.nodes.get(key)
        if tracked is not None and tracked.node.node_type == COMPANION:
            tracked.advert = newer_check(tracked.advert, check)

    def forget_nodes(self, now: float) -> list[str]:
        """Drop heard nodes beyond the limits; returns their keys. Beyond the count, the least
        recently heard of the nodes heard once goes first; nodes heard again only when no other
        is left."""
        dropped = [k for k, t in self.nodes.items() if now - _heard_at(t) > self._node_ttl_s]
        for key in dropped:
            del self.nodes[key]
        while len(self.nodes) > self._max_nodes:
            once = (k for k, t in self.nodes.items() if not t.heard_again)
            key = next(once, None) or next(iter(self.nodes))  # least recently heard first
            del self.nodes[key]
            dropped.append(key)
        return dropped

    def age_adverts(self, now: float) -> bool:
        """Drop the heard nodes' advert counts of the days before the last ADVERT_DAYS; True
        if one went."""
        first = advert_day(now) - ADVERT_DAYS + 1
        aged = False
        for tracked in self.nodes.values():
            if tracked.adverts and min(tracked.adverts) < first:
                tracked.adverts = {d: n for d, n in tracked.adverts.items() if d >= first}
                aged = True
        return aged


def _heard_at(tracked: Tracked) -> float:
    return tracked.heard.at if tracked.heard else 0.0


def reported_at(tracked: Tracked) -> float | None:
    """When the contact last reported its position, on the gateway's clock (ADR 0035): from
    telemetry its newest answer with a position, from adverts the newest advert heard; where
    that is unknown (none heard in this run, ages restored after the clock went back), the fix's
    own time. With telemetry on, a schedule restored then brings back no position from telemetry
    (#278)."""
    fix = tracked.fix
    if fix is None:
        return None
    known = tracked.position_received_at if fix.source == "telemetry" else tracked.advert_heard_at
    return known if known is not None else fix.at


def _latest(a: float | None, b: float | None) -> float | None:
    """The later of two times, either of them unknown."""
    return b if a is None else a if b is None else max(a, b)


def _from_telemetry(fix: Fix | None) -> bool:
    return fix is not None and fix.source == "telemetry"


def _from_advert(fix: Fix | None) -> bool:
    return fix is not None and fix.source == "advert"


def _shared(tracked: Tracked) -> bool:
    """The record's position is one the contact still shares in its adverts: the record holds
    one, and the last advert the gateway checked, if any, carried one. A newer advert that could
    not be checked changes nothing (ADR 0025)."""
    check = tracked.advert
    return tracked.node.position is not None and (check is None or check.carries)


def _newer(current: Heard | None, other: Heard | None) -> Heard | None:
    """The newer report; of two with the same time the later one, `other`."""
    if current is None:
        return other
    if other is None or current.at > other.at:
        return current
    return other


class AirtimeMeter:
    """The radio's own time on air over a sliding window, from its cumulative counter
    (`GET_STATS`, whole seconds). A counter that goes back means the radio restarted: the time
    before counts on.
    """

    def __init__(self, window_s: float = 3600.0) -> None:
        self._window_s = window_s
        self._samples: deque[tuple[float, int]] = deque()  # (time, total including restarts)
        self._last_counter: int | None = None
        self._offset = 0

    def add(self, at: float, counter_s: int) -> None:
        if self._last_counter is not None and counter_s < self._last_counter:
            self._offset += self._last_counter
        self._last_counter = counter_s
        self._samples.append((at, self._offset + counter_s))
        while len(self._samples) > 2 and at - self._samples[1][0] >= self._window_s:
            self._samples.popleft()  # keep one sample at or before the window's start

    def used_s(self) -> int | None:
        """Seconds on air within the window (or since the first sample, if that is younger);
        None before two samples."""
        if len(self._samples) < 2:
            return None
        return self._samples[-1][1] - self._samples[0][1]

    def span_s(self) -> float:
        return self._samples[-1][0] - self._samples[0][0] if self._samples else 0.0
