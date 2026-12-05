"""The observer (ADR 0014-0016): keeps the view of the mesh and the history, and publishes the
providers' documents.

The bridge hands it what the radio reports (contact tables, adverts, statistics, packet logs),
every received message and every final delivery, and the telemetry poller its answers and the
companions' states. Documents are published retained, and only when they changed; the topic of a
contact that left the table is cleared, also when that happened while the gateway was stopped (the
published keys are remembered in the state file). It holds the contacts the household excluded
from telemetry, for the contact manager and the poller (ADR 0018).

It checks whether a companion's newest advert carries its position (ADR 0018, `core.adverts`):
from the advert in the radio's packet log, once the radio's push and the next table read show
that the radio took it. A logged position is held only to compare it, for at most about three
minutes; the last check of each companion is kept in the state file.

It feeds each contact's presence (ADR 0035, `core.companion`) with every report of it and the
time the radio was live, and keeps the ages in the state file. After each table read it names
the companions whose record keeps a position their newest checked advert lacks, which the
contact manager clears (ADR 0035).
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from meshcore_home_gateway.core import adverts, lpp
from meshcore_home_gateway.core.budget import RateLimit
from meshcore_home_gateway.core.commands import Refusal
from meshcore_home_gateway.core.companion import (
    Companions,
    Motion,
    PositionState,
    Presence,
    Source,
    position_state,
)
from meshcore_home_gateway.core.contacts import Contact, HeardNodes
from meshcore_home_gateway.core.counts import Counter, Counts
from meshcore_home_gateway.core.mesh import (
    COMPANION,
    AdvertCheck,
    AirtimeMeter,
    Fix,
    Heard,
    Mesh,
    Node,
    Readings,
    Signal,
    TableChange,
    Tracked,
    reported_at,
    type_name,
)
from meshcore_home_gateway.core.model import (
    DeliveryEvent,
    DeliveryState,
    InboundMessage,
    MessageKind,
    Position,
    Target,
    distance_m,
    split_sender_name,
)
from meshcore_home_gateway.core.profile import ProfileReport
from meshcore_home_gateway.core.telemetry import Answer, TelemetryEvent, TelemetryState
from meshcore_home_gateway.core.untrusted import canonical_name, canonical_text
from meshcore_home_gateway.health import FAILURES
from meshcore_home_gateway.history import (
    History,
    NodeRow,
    forget_contact_in,
    forget_telemetry_in,
)
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.ports import (
    AdvertHeard,
    ContactsRead,
    PacketLogged,
    PathReset,
    RadioEvent,
    StatsRead,
)
from meshcore_home_gateway.protocol import codec
from meshcore_home_gateway.protocol.codes import NodeType
from meshcore_home_gateway.protocol.packet import parse_advert, parse_packet
from meshcore_home_gateway.state import (
    AdvertChecks,
    CompanionAges,
    CountsRecord,
    CurrentDocuments,
    ForgetJournal,
    RetainedKeys,
    TelemetryExclusions,
)
from meshcore_home_gateway.views import (
    SETTING_NAMES,
    HistoryEntry,
    PendingEntry,
    RadioReadings,
    TargetSetting,
    advert_carries_position,
    config_document,
    contact_document,
    contact_event,
    contacts_document,
    counts_document,
    encode,
    history_document,
    iso,
    keeps_old_position,
    look_alike_nodes,
    name_taken_nodes,
    nodes_document,
    pending_document,
    refused_document,
    restated,
    setting_value,
    settings_document,
    stats_document,
    telemetry_event,
)

log = logging.getLogger(__name__)
log.addFilter(FAILURES)  # caught bugs counted, their tracebacks thinned out
# what the movement rule did with a held fix: a debug line with the distance, never a place
_HOLDS = {
    "hold": "telemetry %s: fix held for its probe, %.0f m from the published fix",
    "drop": "telemetry %s: held fix dropped, its probe %.0f m from the published fix",
    "confirm": "telemetry %s: held fix confirmed, its probe %.0f m from the published fix",
}

RECENT_MESSAGES = 50  # kept in memory for the history document
LOGGED_ADVERT_S = 10.0  # a logged advert is matched to the radio's push this long
PURGE_INTERVAL_S = 3600.0
NODE_EVENTS_PER_S, NODE_EVENTS_BURST = 0.2, 10.0  # spoofed keys must not flood the bus
# while only heard nodes change, the `nodes` document goes out at most this often: an advert
# flood would otherwise republish it (up to 15 KiB) for every advert (SEC-011)
NODES_DOCUMENT_INTERVAL_S = 30.0
AGES_SAVE_S = 300.0  # the companions' ages go to the state file this often, and at the stop
_KEPT = frozenset({DeliveryState.CONFIRMED, DeliveryState.FAILED, DeliveryState.EXPIRED})
# the reasons of a failed contact request after which the radio may have done what it asked: a
# removal with forget stays to forget, and the next table read decides (ADR 0037)
_OUTCOME_UNKNOWN = frozenset({"outcome_unknown", "internal_error"})
# what the documents show of a contact's presence and position state (ADR 0035)
Shown = tuple[Presence | None, bool | None, PositionState | None]


def observe(call: Callable[..., None], *args: Any) -> None:
    """Hand something to the observer or another listener of the service's parts: a bug in the
    views must not stop messages. It is logged and counted (health.FAILURES)."""
    try:
        call(*args)
    except Exception:
        log.exception("observer failed")


class Publisher(Protocol):
    def publish(self, topic: str, payload: bytes, retain: bool = False, qos: int = 1) -> None: ...


def _not_asked(_key: str) -> float | None:
    return None


def _not_moving(_key: str) -> tuple[Motion, float] | None:
    return None


class Observer:
    # how long a position nobody confirms stays last known (`[telemetry] last_known_days`, at most
    # the history's `positions_days`, ADR 0035); 0: never. The wiring sets it.
    last_known_s = 0.0
    # the report `settings` shows and when it was checked; the records that keep an old advert
    # position as it lists them; called with them and their advert times after each table read:
    # the contact manager, which clears them (ADR 0035)
    _settings: tuple[ProfileReport, float] | None = None
    _old_positions: tuple[str, ...] = ()
    on_old_positions: list[Callable[[Mapping[str, int]], None]]
    _profiles: dict[str, ProfileReport]  # radio key -> the profile's last report
    telemetry_interval: Callable[[str], float | None]
    telemetry_motion: Callable[[str], tuple[Motion, float] | None]
    # an excursion's fix until its probe drops or confirms it (ADR 0035); memory only
    _held_fixes: dict[str, Fix]
    # forgetting a contact (ADR 0037): the journal in the state file; the keys forgotten in this
    # run, whose messages are not recorded until the contact is added again; the keys of remove
    # requests that forget, until a table read shows them gone (forgotten) or on the radio with
    # no removal on its way (dropped); called with each key forgotten, before its history goes:
    # the outbox, the poller, the contact manager, the devices, the inbox; the keys of the
    # journal's entries at the start, whose recent messages and heard node are not restored
    # before the first table read decides their forget
    _journal: ForgetJournal | None
    _forgotten: set[str]
    _to_forget: set[str]
    on_forget: list[Callable[[str], None]]
    _withheld: set[str]
    # which recent messages the `history` document shows (show_channels); None: all
    _channel_shown: Callable[[HistoryEntry], bool] | None = None
    # the `update` document as it is now (update_notice, ADR 0039), None while the check is off,
    # which clears the topic; no notice: not published
    update_notice: Callable[[], dict[str, Any] | None] | None = None

    def __init__(
        self,
        bus: Publisher,
        topics: Topics,
        *,
        history: History | None = None,
        history_file: Path | None = None,
        retained: RetainedKeys | None = None,
        protected: frozenset[str] = frozenset(),
        manage: bool = False,
        wall_clock: Callable[[], float] = time.time,
        exclusions: TelemetryExclusions | None = None,
        current: CurrentDocuments | None = None,
        advert_checks: AdvertChecks | None = None,
        names: frozenset[str] = frozenset(),
        companions: CompanionAges | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        journal: ForgetJournal | None = None,
        counts: CountsRecord | None = None,
    ) -> None:
        """`history_file`: the history's file while `[history]` is off, whose rows of a contact a
        forget deletes should an earlier run have left it (ADR 0037); None while it is on.
        `manage`: contact add and remove requests are taken (ADR 0017). `names`: those the
        gateway goes by, which a heard node's name is compared with (SEC-007). `exclusions`: the
        contacts excluded from telemetry; the contact manager and the poller read these.
        `current`: the documents of the companions whose answers are current, kept across a
        restart. `advert_checks`: the last checked advert of each companion, kept across a
        restart (ADR 0018). `companions`: each contact's presence record, kept across a restart
        (ADR 0035). `journal`: the forgets begun and not ended (ADR 0037). `counts`: the
        activity counters, kept across a restart (#170)."""
        self.mesh = Mesh()
        # the one holder: an empty set is falsy, so `or` would replace one that was given
        self.exclusions = exclusions if exclusions is not None else TelemetryExclusions(None)
        # the telemetry state of a companion as the poller sees it; None: telemetry is off
        self.telemetry_state: Callable[[str], TelemetryState | None] | None = None
        # the interval at which the poller asks a contact now; None: it does not (ADR 0035); and
        # its movement as published, with since when (the wall clock)
        self.telemetry_interval, self.telemetry_motion = _not_asked, _not_moving
        # called after an exclusion (True) or an inclusion (False) of a key: the poller
        self.on_telemetry_exclusion: list[Callable[[str, bool], None]] = []
        # called with each key a table read added (at the first, only one the last run did not
        # have), before its document is published: the poller
        self.on_contact_added: list[Callable[[str], None]] = []
        self.manage = manage
        self.manage_reason: str | None = None  # why requests are refused now (set_manage)
        self._names = names
        # what is published and kept of the nodes heard but not added (SEC-015)
        self.heard_nodes: HeardNodes = "full"
        # `[messages] clean_received`: the names of contacts and heard nodes are cleaned as they
        # come from the radio and the history (#137), for every document, event and front end
        self.clean_names = False
        # the node types asked for telemetry, `[telemetry] ask_types`: the poller, the contact
        # manager and the documents read it here
        self.telemetry_types: frozenset[int] = frozenset({NodeType.CHAT})
        self._bus, self._topics = bus, topics
        self._history, self._history_file, self._retained = history, history_file, retained
        # the activity counters (#170), as the last run left them
        self._counts_store, self.counts = (
            counts,
            (counts.load(wall_clock()) if counts is not None else Counts(wall_clock())),
        )
        self._current_store = current
        # key -> its last document while its answers count as current: before the first table
        # read the documents of the last run, in their latest state also once expired (ADR 0024)
        self._current = current.documents if current is not None else {}
        self._protected = protected
        self._wall = wall_clock
        self._started_at = wall_clock()  # since when the settings of `config` are in effect
        self._meter = AirtimeMeter()
        self._readings: RadioReadings | None = None
        self._tuning: codec.TuningParams | None = None
        self._recent: deque[HistoryEntry] = deque(maxlen=RECENT_MESSAGES)
        self._on_their_way: list[PendingEntry] = []  # the outbox's messages not final yet
        self._logged: dict[str, tuple[float, Signal]] = {}  # key -> logged advert's signal
        self._published: dict[str, bytes] = {}  # topic -> payload last published
        self._first_read = True
        self._node_events = RateLimit(NODE_EVENTS_PER_S, NODE_EVENTS_BURST, now=wall_clock())
        self._nodes_sent_at: float | None = None  # when the `nodes` document last went out
        self._nodes_waiting = False  # a change of only heard nodes waits for the interval
        self._next_purge = 0.0
        self._heard_rows: list[NodeRow] = []  # from the history, until the first table read
        self._stored_fixes: dict[str, Fix] = {}  # the newest position in the history per contact
        # called after each table read, before the topics of removed contacts are cleared, and
        # when a contact has its first position
        self.on_contacts: list[Callable[[Mesh], None]] = []
        # called whenever the heard nodes may have changed; True: a contact joined or left
        self.on_nodes: list[Callable[[bool], None]] = []
        # called with each document published as it changed, and None for one cleared: the
        # adapters of other front ends, fed by the same documents (the Homie adapter)
        self.on_document: list[Callable[[str, dict[str, Any] | None], None]] = []
        self._profiles, self.on_old_positions, self._held_fixes = {}, [], {}
        self._journal, self._forgotten, self._to_forget, self.on_forget = journal, set(), set(), []
        # contact requests whose write went out: (event type, key) -> (request, id); the table
        # read that shows the change reports it as the request's result
        self._expected: dict[tuple[str, str], tuple[str, str]] = {}
        self._advert_checks = advert_checks
        # the adverts the radio logged, and per companion the advert its push reported, until a
        # table read shows it: their positions are held only to compare them (ADR 0025)
        self._logged_adverts: deque[adverts.Logged] = deque(maxlen=adverts.MAX_LOGGED)
        self._pending: dict[str, adverts.Pushed] = {}  # companion key -> its accepted advert
        # each contact's presence (ADR 0035): fed with its reports and the time listened
        self._mono, self._ages, self.companions = (
            monotonic,
            companions,
            Companions(companions.records if companions is not None else None),
        )
        self._listening_since: float | None = None  # monotonic, while the radio is live
        self._listened_s, self._ages_saved = 0.0, monotonic()  # listened in this run
        self._answered: dict[str, float] = {}  # key -> its last answer in the saved schedule
        self._shown: dict[str, Shown] = {}  # as last published
        self._restore()

    def _restore(self) -> None:
        """What earlier runs left: the last checked advert of each companion and when each
        contact's newest advert was heard (the state file), and what the history knows: recent
        messages, positions, last heard, the readings of each contact's newest answer. An
        excluded contact gets back neither its readings nor a position from telemetry, and while
        the exclusions cannot be read no contact does (they may exclude anyone). A contact whose
        forget an earlier run did not end has neither its messages among the recent ones nor its
        heard node: its forget goes on at the first table read, or is dropped there (ADR 0037)."""
        journal = self._journal.entries if self._journal is not None else ()
        self._withheld = {key for key, _ in journal}
        if self._advert_checks is not None:  # also without a history: the first read needs them
            for key, check in self._advert_checks.checks.items():
                self.mesh.restore_advert(key, check)
        if self._ages is not None:  # when each contact's newest advert was heard (ADR 0035)
            for key, at in self._ages.adverts(self._wall()).items():
                self.mesh.restore_advert_heard(key, at)
        if self._history is None:
            return
        self._recent.extend(
            reversed(self._history.recent_messages(RECENT_MESSAGES, self._shown_entry))
        )
        self._stored_fixes = self._history.last_fixes()
        fixes = dict(self._stored_fixes)
        readings = self._history.last_readings()
        nodes = self._history.nodes()
        self._heard_rows = [row for row in nodes if row.key not in self._withheld]
        for row in nodes:
            self._restore_contact(
                row.key, row.heard, fixes.pop(row.key, None), readings.pop(row.key, None)
            )
        for key, fix in fixes.items():
            self._restore_contact(key, None, fix, readings.pop(key, None))
        for key, kept in readings.items():
            self._restore_contact(key, None, None, kept)

    def forget_unpublished_channels(self, kept: Iterable[int]) -> None:
        """Delete from the history, for good, the received messages of every channel but those
        `kept` (#136): at the start, while only the targets' channels are published, the rows an
        earlier version kept of the others. The gateway's own messages stay. The log says how
        many went."""
        if self._history is None:
            return
        rows = self._history.forget_received_channels(kept)
        if rows:
            log.info("history: received messages of channels not published deleted: %d", rows)

    def show_channels(self, published: Callable[[int | None], bool]) -> None:
        """The channels whose received messages are published (`[messages] publish_channels`,
        `ignore_channels`). Those of the others that the history holds, which an earlier version
        kept of every channel, leave the `history` document, and the newest of the rest take
        their place (#103); with `publish_channels = "targets"` the start deleted them before
        (`forget_unpublished_channels`, #136), with "all" they stay until they are `messages_days`
        old. The gateway's own messages to a channel stay, as while it runs."""

        def shown(entry: HistoryEntry) -> bool:
            channel, own = entry.kind == "channel", entry.direction == "out"
            return not channel or own or published(entry.channel_index)

        self._channel_shown = shown
        recent: Iterable[HistoryEntry] = filter(self._shown_entry, self._recent)
        if self._history is not None and not self._history.broken:  # also from further back
            recent = reversed(self._history.recent_messages(RECENT_MESSAGES, self._shown_entry))
        self._recent = deque(recent, maxlen=RECENT_MESSAGES)

    def _shown_entry(self, entry: HistoryEntry) -> bool:
        """Whether `history` shows a message the history holds: of a channel only if it is
        published (show_channels), and none of a contact whose forget waits for the first table
        read of the run (ADR 0037)."""
        if entry.contact_key in self._withheld:
            return False
        return self._channel_shown is None or self._channel_shown(entry)

    def _restore_contact(
        self, key: str, heard: Heard | None, fix: Fix | None, readings: Readings | None
    ) -> None:
        if key in self.exclusions or self.exclusions.unreadable:
            readings = None
            fix = None if fix is not None and fix.source == "telemetry" else fix
        self.mesh.restore(key, heard, fix, readings)

    # --- inputs ---------------------------------------------------------------------------------

    def radio_connected(self, max_contacts: int, tuning: codec.TuningParams | None) -> None:
        """The radio's table size and tuning, known once the session has started (its first
        table read may already have been reported). The gateway listens from now on."""
        self.mesh.max_contacts = max_contacts
        self._tuning = tuning
        if self._listening_since is None:
            self._listening_since = self._mono()
        self._publish_index()
        self._publish(self._topics.stats, stats_document(self._readings, self._meter, tuning))

    def radio_lost(self) -> None:
        """The session ended: the time until the radio is back is no silence (ADR 0035)."""
        self._listen()
        self._listening_since = None

    def set_manage(self, manage: bool, reason: str | None = None) -> None:
        """Whether add and remove requests are taken now (`[contacts] manage`, and the radio's
        firmware), and why one sent now is refused (`reason`, OPS-007; also while the radio is
        away): the documents say so, and Home Assistant's controls follow them. Before the first
        table read the documents of the last run stay as they are."""
        if (manage, reason) == (self.manage, self.manage_reason):
            return
        changed = manage != self.manage
        self.manage, self.manage_reason = manage, reason
        if not self._first_read:
            for key in self.mesh.contacts if changed else ():
                self._publish_contact(key)
            self._publish_index()

    def profile_applied(self, report: ProfileReport) -> None:
        """The managed profile was reconciled at a connect: the `settings` document, and an
        event for each setting written or refused at this connect, and for each that is newly
        given up or newly found changed on the radio (once per run of the gateway)."""
        self._settings = (report, self._wall())
        self._publish(
            self._topics.settings,
            settings_document(*self._settings, self._old_positions),
            force=True,
        )
        before = self._profiles.get(report.radio)
        self._profiles[report.radio] = report
        events = [
            *(("written", k, report.reasons.get(k)) for k in report.written),
            *(("failed", k, report.reasons.get(k)) for k in report.failed),
            *(("not_taken", k, report.reasons.get(k)) for k in report.not_taken),
            *(
                ("not_converging", k, None)
                for k in report.not_converging
                if before is None or k not in before.not_converging
            ),
            *(
                ("drift", k, None)
                for k, v in report.drift.items()
                if before is None or before.drift.get(k) != v
            ),
        ]
        for kind, key, reason in events:
            self._event(
                self._topics.setting_event,
                {
                    "event_type": kind,
                    "setting": SETTING_NAMES[key],
                    "reason": reason,
                    "live": setting_value(key, report.live.get(key)),
                    "desired": setting_value(key, report.desired.get(key)),
                },
            )

    def radio_event(self, event: RadioEvent) -> None:
        if isinstance(event, ContactsRead):
            self._contacts_read(event.records, event.read_at)
        elif isinstance(event, AdvertHeard):
            self._advert(event.advert, event.received_at, (event.session_serial, event.seq))
        elif isinstance(event, StatsRead):
            self._stats(event)
        elif isinstance(event, PacketLogged):
            self._packet(event.rx, event.received_at, (event.session_serial, event.seq))
        elif isinstance(event, PathReset):  # the documents say so before the next table read
            key = event.public_key.hex()
            if self.mesh.path_reset(key):
                self._publish_contact(key)

    def telemetry(self, key: str, answer: Answer) -> None:
        """An answer the poller matched to the contact it asked (ADR 0018): its position, its
        readings and that the contact was heard. Its fix does what the movement rule says
        (`answer.move`, ADR 0035): an excursion is held, neither published nor stored, until
        its probe drops it or confirms it, and then it is published and stored before the
        probe's own. The answer of a contact excluded meanwhile is dropped."""
        self.counts.add("telemetry_answers")
        if key in self.exclusions:
            log.debug("telemetry %s: excluded, its answer dropped", key[:12])
            return
        tracked = self.mesh.contacts.get(key)
        if tracked is None:  # it left the table meanwhile
            return
        at, payload = answer.received_at, answer.payload
        found = lpp.position(payload)
        named = lpp.named(payload)
        had_fix, had = tracked.fix is not None, _values(tracked.readings)
        position, altitude = (found.position, found.altitude_m) if found else (None, None)
        move = answer.move if position is not None else "keep"
        published = self.telemetry_fix(key)  # the rule's reference (R1)
        if move in _HOLDS and position is not None and published is not None:
            log.debug(_HOLDS[move], key[:12], distance_m(published, position))
        if move == "hold" and position is not None:
            self._held_fixes[key] = Fix(position, at, "telemetry", altitude)
        # the probe's answer ends a hold; after an advert took the place the rule starts again
        held = self._held_fixes.pop(key, None) if move in ("drop", "confirm", "publish") else None
        if held is not None and move == "confirm":  # where the move was seen, first
            self.mesh.telemetry_fix(key, held)
            self._store_fix(key, held)
            self._publish_contact(key)
        moved = self.mesh.contact_answered(
            key,
            at,
            position,
            altitude,
            Readings(at, named),
            moved=move in ("confirm", "publish"),
        )
        self._report(key, at, "telemetry")
        values = _values(tracked.readings)
        if values and self._history is not None:
            self._history.add_readings(key, at, values)
        if moved and tracked.heard is not None:  # at most hourly from answers alone
            self._store_heard(key, tracked.node, tracked.heard)
        self._store_fix(key, tracked.fix)
        self._publish_contact(key)
        skipped = sum(not _published(reading) for reading in payload.readings)
        if skipped:
            log.debug("telemetry %s: %d readings not published", key[:12], skipped)
        if (not had_fix and tracked.fix is not None) or not values.keys() <= had.keys():
            # its device gets a tracker or a sensor now, not at the next table read
            self._contacts_changed()

    def telemetry_state_changed(self, key: str) -> None:
        """The poller found the contact's state changed: its document again (the state is
        pulled, `telemetry_state`)."""
        self._publish_contact(key)

    def telemetry_event(self, kind: TelemetryEvent, key: str, state: TelemetryState) -> None:
        """A companion stopped answering or answers again (after its document); nothing for an
        excluded one."""
        if key in self.exclusions:
            return
        tracked = self.mesh.contacts.get(key)
        node = tracked.node if tracked is not None else None
        self._event(self._topics.telemetry_event, telemetry_event(kind, key, node, state))

    def telemetry_excluded(self, key: str, excluded: bool, *, forget: bool = False) -> bool | None:
        """An exclusion or inclusion was stored (or is in effect unsaved): values forgotten (on
        exclusion), the poller told, the document and the index published. With `forget`, the
        history rows deleted: True; False without a working history; None when not asked."""
        forgotten = None
        if excluded:
            self._held_fixes.pop(key, None)
            self.mesh.forget_telemetry(key, self._wall())
            if forget:
                forgotten = self._forget_history(key)
            tracked = self.mesh.contacts.get(key)
            if tracked is not None:  # the position its record carries takes the place
                self._store_fix(key, tracked.fix)
        for listener in self.on_telemetry_exclusion:
            try:
                listener(key, excluded)
            except Exception:  # the documents and the result still go out
                log.exception("telemetry exclusion listener failed")
        self._publish_contact(key)
        self._publish_index()
        tracked = self.mesh.contacts.get(key)
        if not excluded and tracked is not None and _carries(tracked):
            self._advert_events([key])  # a household companion again, whose adverts carry it
        return forgotten

    def _forget_history(self, key: str) -> bool:
        """Delete the contact's readings and telemetry positions, also from the file a history
        off left; False without a history that can be written. The stored fix it remembers may
        name a deleted row: harmless, a fix from an answer never comes back equal (it carries
        the answer's time)."""
        rows = (
            self._history.forget_telemetry(key)
            if self._history is not None
            else self._forget_in_file(forget_telemetry_in, key)
        )
        if rows is None:
            return False
        log.info("telemetry %s: %d rows deleted from the history", key[:12], rows)
        return True

    def telemetry_fix(self, key: str) -> Position | None:
        """The position the contact's document carries when it is from telemetry: the movement
        rule's only reference, passed with every answer (ADR 0035, R1); after a restart restored
        from the history."""
        tracked = self.mesh.contacts.get(key)
        fix = tracked.fix if tracked is not None else None
        return fix.position if fix is not None and fix.source == "telemetry" else None

    def restore_position_received(self, key: str, at: float) -> None:
        """When the contact's newest answer with a position came, from the saved schedule (for
        `position_received_at` after a restart); not for an excluded contact, nor for any while
        the exclusions cannot be read."""
        if key in self.exclusions or self.exclusions.unreadable:
            return
        self.mesh.restore_received(key, at)
        self._publish_contact(key)

    def restore_known(self, answered: Collection[str], located: Collection[str]) -> None:
        """The contacts whose newest answer the saved schedule knows (`answered`), and whose
        newest answer with a position (`located`), before the first table read. The history
        keeps readings and positions from telemetry beyond them: of answers the schedule forgot
        (an exclusion and an inclusion, a removal and an add, also while telemetry was off) or
        never had (its schedule was dropped after a day as no candidate, or the start could not
        use it). Those are not restored: a start brings back neither values an exclusion or a
        removal withdrew nor a place for the movement rule to rest at that no answer it knows
        reported (ADR 0035, #278). The position its record carries takes the place. Fewer
        values, never more: after the clock went back while the gateway was stopped no answer
        can be dated, and no readings or position from telemetry are restored."""
        for key in self.mesh.keep_known(answered, located, self._wall()):
            self._publish_contact(key)

    def restore_forgotten(self, key: str, at: float) -> None:
        """When the saved schedule last forgot the contact's answers (an exclusion, an inclusion,
        an add), before the first table read: readings and a position from telemetry the history
        kept from before are not restored, also after the contact answered again (#278)."""
        self.mesh.restore_forgotten(key, at)

    def restore_answered(self, key: str, at: float) -> None:
        """When the contact's newest answer came, from the saved schedule (before the first table
        read): readings the history kept of an older answer are not restored. It missed the later
        ones (off or broken for a while, or an older version ran). A contact without a presence
        record takes its last report from it, too (ADR 0035)."""
        self.mesh.restore_answered(key, at)
        self._answered[key] = at

    def companion_unanswered(self, key: str) -> None:
        """The poller counted a request to the contact as unanswered (ADR 0035)."""
        self.companions.unanswered(key)
        self._publish_contact(key)

    def path_heard(self, key: str) -> None:
        """The contact sent the radio a path (PATH_UPDATED), not the path of the gateway's own
        flood: heard from it, at once also in `heard_at` (ADR 0035). The signal stays the last
        advert's or message's: a path reports none."""
        tracked = self.mesh.contacts.get(key)
        if tracked is None:
            return
        before = tracked.heard
        heard = Heard(self._wall(), "path", before.signal if before is not None else Signal())
        self._report(key, heard.at, "path")
        self.mesh.contact_heard(key, heard)
        if tracked.heard is heard:
            self._store_heard(key, tracked.node, heard)
        self._publish_contact(key)

    def _report(self, key: str, at: float, via: Source) -> None:
        """A report of the contact at `at` (the gateway's clock), for its presence."""
        self.companions.reported(key, at, self._wall(), via)

    def radio_tx_1h_s(self) -> int | None:
        """The radio's own time on air in the last hour, as it counts it; None before two
        readings of its statistics."""
        return self._meter.used_s()

    def message(
        self, message: InboundMessage, sender: Contact | None, target: str | None = None
    ) -> None:
        """A received message, after the bridge published it; `target`: the alias it came
        through, as the `received` event names it."""
        channel = message.kind is MessageKind.CHANNEL
        self.counts.add("received_channel" if channel else "received_direct")
        signal = Signal(message.hops, message.snr_db)
        text, name = message.text, sender.name if sender else None
        if message.kind is MessageKind.CHANNEL:
            name, text = split_sender_name(text)
            if self.clean_names and name is not None:  # canonical after its cut (ADR 0034)
                name = canonical_name(name)
        elif sender is not None:
            heard = Heard(message.received_at, "message", signal)
            self._report(sender.public_key, heard.at, "message")
            if self.mesh.contact_heard(sender.public_key, heard):
                self._store_heard(
                    sender.public_key, self.mesh.contacts[sender.public_key].node, heard
                )
                self._publish_contact(sender.public_key)
        self._record(
            HistoryEntry(
                message.received_at,
                "in",
                message.kind.value,
                text,
                contact_key=sender.public_key if sender else None,
                channel_index=message.channel_index,
                name=name,
                hops=message.hops,
                snr_db=message.snr_db,
                target=target,
            )
        )

    def delivery(self, event: DeliveryEvent, target: Target | None) -> None:
        """A delivery event; final ones of messages that may have left go into the history. A
        message to `contacts/<key>/send` has no target there: its alias is the key, which
        `contact_key` holds (aliases have at most 32 characters)."""
        channel = target is not None and target.kind is MessageKind.CHANNEL
        if event.state is DeliveryState.SENT and event.attempt == 1:  # a message, not a repeat
            self.counts.add("sent_channel" if channel else "sent_direct")
        final = event.state in _KEPT or (channel and event.state is DeliveryState.SENT)
        if not final or event.text is None or target is None:
            return
        key = target.public_key
        contact = self.mesh.contacts.get(key) if key else None
        self._record(
            HistoryEntry(
                self._wall(),
                "out",
                target.kind.value,
                event.text,
                contact_key=key,
                channel_index=target.channel_index,
                name=contact.node.name if contact else target.alias,
                state=event.state.value,
                target=None if target.alias == key else target.alias,
                id=event.id,
                queued_at=event.queued_at,
                suspect=event.suspect,
                reason=event.reason,
                nonce=event.nonce,
            )
        )

    def pending(self, entries: list[PendingEntry]) -> None:
        """The messages the outbox accepted that are not final yet, the oldest first: after
        their steps, and so after the history entry of one that became final."""
        self._on_their_way = entries
        self._publish(self._topics.pending, pending_document(entries))

    def findings(self, document: dict[str, Any]) -> None:
        """The `findings` document (ADR 0040), when it changed; the broker's connects publish
        it with every document."""
        self._publish(self._topics.findings, document)

    def refused(self, refusals: Sequence[Refusal]) -> None:
        """The `refused_commands` document, the latest refused commands, the newest first
        (#141): at the start and after each refusal; the broker's connects publish it with every
        document."""
        self._publish(self._topics.refused_commands, refused_document(refusals))

    def configuration(
        self, targets: Sequence[TargetSetting], settings: Mapping[str, Mapping[str, Any]]
    ) -> None:
        """The `config` document: the settings in effect since the start (config_view). At the
        start and at each radio connect, as the radio's name changes a channel text's room; the
        broker's connects publish it with every document."""
        document = config_document(self._started_at, targets, settings)
        self._publish(self._topics.config, document, force=True)

    def publish_all(self) -> None:
        """Publish every document again, and clear the topics of contacts removed: the broker
        connected, and it may have lost them, or the adapter dropped them while it was away. A
        document of the last run follows its contact's state; one that is not current goes out
        also unchanged, as a run that stopped before the broker connected reached nobody."""
        for topic, payload in list(self._published.items()):
            self._bus.publish(topic, payload, retain=True)
        self._restate_all(connect=True)
        self._publish(self._topics.history, history_document(self._published_recent()), force=True)
        self._publish(self._topics.pending, pending_document(self._on_their_way), force=True)

    def tick(self) -> None:
        """Called about once a minute: forget stale heard nodes and logged adverts, purge the
        history hourly, expire the documents of the last run and store the current ones; the
        time listened since the last tick goes to each contact's silence, and the documents of
        those whose presence changed go out (ADR 0035); the counters go out when they changed
        (#170), and the `update` document (ADR 0039)."""
        now = self._wall()
        self._prune_adverts(now)  # also on a quiet mesh
        aged = self.mesh.age_adverts(now)  # a day left the heard nodes' advert counts (#173)
        if self.mesh.forget_nodes(now) or aged:
            self._publish_nodes()
        elif self._nodes_waiting and self._nodes_due(now):
            self._send_nodes(now)
        if self._history is not None and now >= self._next_purge:
            # the history keeps the nodes the gateway keeps; before the first table read of the
            # run its heard nodes are not taken from the history yet; with `heard_nodes = off`
            # it keeps none of them
            strangers = [] if self.heard_nodes == "off" else self.mesh.nodes
            kept = None if self._first_read else [*self.mesh.contacts, *strangers]
            self._history.purge_in_thread(now, nodes=kept)  # the loop goes on (CODE-002)
            self._next_purge = now + PURGE_INTERVAL_S
        self._listen()
        changed = [k for k in self.mesh.contacts if self._status(k) != self._shown.get(k)]
        for key in changed:
            self._publish_contact(key)
        if changed:  # the count of those heard within the day may change with them
            self._publish_index()
        if self._mono() - self._ages_saved >= AGES_SAVE_S:
            self._save_ages()
        self._restate_all()
        self.flush()
        self._publish_counts()
        if self.update_notice is not None:  # when it changed: a check, or the radio's firmware
            update = self.update_notice()
            if update is not None:
                self._publish(self._topics.update, update)
            elif self._published.get(self._topics.update) != b"":  # an earlier run's, once
                self._clear(self._topics.update)

    def _publish_counts(self) -> None:
        """The counters (#170): published when they changed, and handed to the state file."""
        self._publish(self._topics.counts, counts_document(self.counts))
        if self._counts_store is not None:
            self._counts_store.save(self.counts)

    def stopped(self) -> None:
        """The gateway stops: the companions' ages as they are now, the counters and the current
        documents go to the state file with its last flush."""
        self._listen()
        self._save_ages()
        self.flush()
        if self._counts_store is not None:
            self._counts_store.save(self.counts)

    @property
    def history(self) -> History | None:
        """The history; None without one (switched off, or it could not be opened)."""
        return self._history

    def flush(self) -> None:
        """Store the current documents (also at the stop): a change of their content waits for
        this, to keep the writes of the state file low."""
        if self._current_store is not None:
            self._current_store.replace(self._current)

    # --- contacts and nodes ---------------------------------------------------------------------

    def _contacts_read(self, records: Mapping[str, codec.ContactRecord], at: float) -> None:
        before = {key: tracked.node for key, tracked in self.mesh.contacts.items()}
        # the heard nodes the radio holds now, with the time of the newest advert it reported
        heard = {k: t.node.last_advert for k, t in self.mesh.nodes.items() if k in records}
        change = self.mesh.contacts_read((_node(r, self.clean_names) for r in records.values()), at)
        joined_or_left = bool(change.added or change.removed)  # the heard nodes change with it
        left = [key for key in self._current if key not in self.mesh.contacts]
        for key in left:  # also one of the last run, at the first table read
            del self._current[key]
        if left:
            self.flush()
        first = self._first_read
        if self._first_read:
            # compared with the contacts published in the last run, not with nothing: a start
            # announces only what changed while the gateway was stopped
            self._first_read = False
            self._take_heard_nodes()
            known = self._retained.keys if self._retained else frozenset(records)
            gone = tuple(sorted(known - set(records)))
            change = TableChange(tuple(k for k in change.added if k not in known), gone)
        for key in change.added:  # the poller forgets its answers: none of its values from before
            self._held_fixes.pop(key, None)
            self.mesh.forget_telemetry(key, at)  # (a run's first read restored them, #278)
        self._keep_companions(first)
        self._forgotten -= set(change.added)  # added again: its messages are recorded again
        self._void_forgets(first)
        # before the listeners, the devices and the documents of this read, which show the check
        started = self._check_adverts(before, heard, at)
        # added with a check that carries: heard before the add (ADR 0025)
        started += [k for k in change.added if k not in started and _carries(self.mesh.contacts[k])]
        for key in change.added:  # its document carries what the listeners change
            for added in self.on_contact_added:
                try:
                    added(key)
                except Exception:  # the documents still go out
                    log.exception("contact added listener failed")
        self._contacts_changed()
        for key in change.removed:  # after the devices are gone (Home Assistant reads them)
            self._clear(self._topics.contact(key))
        for key, tracked in self.mesh.contacts.items():
            self._store_fix(key, tracked.fix)
            self._publish_contact(key)
        self._publish_index()
        self._publish_nodes(read=joined_or_left)  # an added node left them, a removed one is back
        # last: whoever acts on the event finds the device, the documents and the recipient
        forgetting = self._contact_events(change, before)
        self._advert_events(started)
        self._store_advert_checks()
        self._mark_old_positions()
        if self._retained is not None:
            self._retained.replace(set(self.mesh.contacts))
        for key, node, request, request_id in forgetting:  # after the state of this read
            self._to_forget.discard(key)
            done = self.forget(key)
            event = contact_event(
                "removed",
                key,
                node,
                request=request,
                request_id=request_id,
                reason=None if done else "not_forgotten",
                forgotten=True,
            )
            self._event(self._topics.contact_event, event)
        if first:
            self._finish_forgets({key for key, *_ in forgetting})
            # each entry of the start is decided, or left to the read of a removal on its way:
            # no message is held back any more
            self._withheld.clear()

    def _contacts_changed(self) -> None:
        for listener in self.on_contacts:
            try:
                listener(self.mesh)
            except Exception:  # a front end's bug must not stop the documents
                log.exception("contact listener failed")

    # --- presence (ADR 0035) --------------------------------------------------------------------

    def _keep_companions(self, first: bool) -> None:
        """The presence records follow the table: a contact without one takes its last report
        from what the gateway kept (`_seed`). At the first read of a run, the advert of a contact
        with one that came while the gateway was stopped is a report, at the advert's own time;
        the stop is no silence."""
        now = self._wall()
        added = set(self.companions.keep(self.mesh.contacts))
        self._shown = {k: v for k, v in self._shown.items() if k in self.mesh.contacts}
        stop = self._ages.stopped_at if self._ages is not None else None
        for key, tracked in self.mesh.contacts.items():
            advert = tracked.node.last_advert
            if key in added:
                self._seed(key, tracked, now, stop)
            elif (
                first
                and stop is not None
                and stop <= advert <= now
                and self.companions.records[key].reported_at is None  # none in this run yet
            ):
                self.companions.reported(key, advert, advert, "advert")

    def _seed(self, key: str, tracked: Tracked, now: float, stop: float | None) -> None:
        """A contact without a presence record (the first start after 2.2, a state file lost, a
        contact added): its last report is the newest the gateway kept of when it was last heard
        (also as a node, or from the history), its last answer in the saved schedule, and its
        record's advert time unless that lies in the future. Its silence counts to the last run's
        `stop` (without one, to this start), and on from there while the radio was live; a
        report in this run counts from itself. Without a report it stays `never`."""
        heard, advert = tracked.heard, tracked.node.last_advert
        answered = self._answered.pop(key, None)
        times = [
            *((heard.at,) if heard is not None else ()),
            *((answered,) if answered is not None else ()),
            *((float(advert),) if 0 < advert <= now else ()),
        ]
        if not times:
            return
        report = max(times)
        end = stop if stop is not None else self._started_at
        self.companions.seed(
            key, end - report + self._listened_s if report <= end else now - report
        )

    def _status(self, key: str) -> Shown:
        """The contact's presence, `recent` and position state now. Its telemetry state counts
        only for a position from telemetry."""
        interval = self.telemetry_interval(key)
        tracked = self.mesh.contacts[key]
        fix = tracked.fix
        source = fix.source if fix is not None else None
        state = position_state(
            source,
            reported_at(tracked),
            self._wall(),
            companion=tracked.node.node_type == COMPANION,
            telemetry_state=self._state_of(tracked) if source == "telemetry" else None,
            interval_s=interval,
            horizon_s=self.last_known_s,
        )
        return self.companions.presence(key, interval), self.companions.recent(key), state

    def _catch_up(self, key: str, tracked: Tracked) -> None:
        """A contact that is quiet: `heard_at` catches up to its last report, which its answers
        alone move at most hourly, so the time shown beside a silence is exact."""
        record = self.companions.records.get(key)
        if record is None or record.reported_at is None or record.via is None:
            return
        before = tracked.heard
        if before is not None and before.at >= record.reported_at:
            return
        heard = Heard(record.reported_at, record.via, before.signal if before else Signal())
        self.mesh.contact_heard(key, heard)
        self._store_heard(key, tracked.node, heard)

    def _listen(self) -> None:
        """The time the radio was live since the last call: silence for each contact."""
        if self._listening_since is None:
            return
        now = self._mono()
        elapsed = max(0.0, now - self._listening_since)
        self._listening_since = now
        self._listened_s += elapsed
        self.companions.listened(elapsed)

    def _save_ages(self) -> None:
        """Hand the ages to the state file, which writes them with its next flush."""
        self._ages_saved = self._mono()
        if self._ages is not None:
            self._ages.save(self.companions.records, self._wall(), self.mesh.advert_times())

    def _take_heard_nodes(self) -> None:
        """Nodes from the history that are not contacts become heard nodes again. One already
        heard in this run (before the first table read) keeps when it was heard; of the two
        records, the one of the newer advert stays, also in the history, and its advert counts
        add to the history's (#173). With `heard_nodes = off` the rows of an earlier run go with
        the next purge; with `keys` their names, signal and advert counts go at once."""
        full = self.heard_nodes == "full"
        for row in self._heard_rows:
            if row.key in self.mesh.contacts:
                continue
            name = canonical_name(row.name) if self.clean_names else row.name  # as it was kept
            node = Node(row.key, name, row.node_type, last_advert=row.last_advert)
            tracked = self.mesh.nodes.get(row.key)
            if tracked is None:
                self.mesh.node_heard(node, row.heard)
                tracked = self.mesh.nodes.get(row.key)
                if tracked is not None and full:
                    tracked.adverts, tracked.shares_position = row.adverts, row.shares_position
                kept = row.name or row.heard.signal != Signal() or row.adverts is not None
                if self.heard_nodes == "keys" and (kept or row.shares_position is not None):
                    self._store_heard(row.key, node, row.heard)
            elif row.last_advert > tracked.node.last_advert:  # this run heard a replay first
                tracked.node = node
                if full:
                    tracked.adverts, tracked.shares_position = row.adverts, row.shares_position
                if tracked.heard is not None:
                    self._store_heard(row.key, node, tracked.heard)
            elif row.adverts and full and tracked.heard is not None:  # this run heard newer ones
                counts = dict(tracked.adverts or {})
                for day, n in row.adverts.items():
                    counts[day] = counts.get(day, 0) + n
                tracked.adverts = counts
                self._store_heard(row.key, tracked.node, tracked.heard)
            if tracked is not None:
                tracked.first_heard = row.first_heard
                # heard at two times: more than once (not one of a flood of invented keys)
                tracked.heard_again |= row.heard.at > row.first_heard
        self._heard_rows = []
        self.mesh.forget_nodes(self._wall())
        self.mesh.age_adverts(self._wall())
        self._publish_nodes(read=True)

    def _contact_events(
        self, change: TableChange, before: Mapping[str, Node]
    ) -> list[tuple[str, Node | None, str | None, str | None]]:
        """The events of the read; a removal a request asked to forget is returned instead, with
        its node and request: its event follows the forget (ADR 0037)."""
        forgetting = []
        for kind, keys in (("added", change.added), ("removed", change.removed)):
            for key in keys:
                tracked = self.mesh.contacts.get(key)
                node = tracked.node if tracked else before.get(key)
                request, request_id = self._expected.pop((kind, key), (None, None))
                on_request = f" on request {request_id}" if request_id else ""
                log.info(
                    "contact %s %r %s%s", key[:12], node.name if node else None, kind, on_request
                )
                removed = kind == "removed"
                if removed and key in self._to_forget:
                    forgetting.append((key, node, request, request_id))
                    continue
                event = contact_event(
                    kind,
                    key,
                    node,
                    request=request,
                    request_id=request_id,
                    forgotten=False if removed else None,
                )
                self._event(self._topics.contact_event, event)
        return forgetting

    # --- positions in adverts (ADR 0018, ADR 0025) --------------------------------------------

    def _check_adverts(
        self, before: Mapping[str, Node], heard: Mapping[str, int], at: float
    ) -> list[str]:
        """The newest advert of each companion as this table read shows it (ADR 0025);
        `heard`: the advert time of each heard node it adds. Returns the keys whose check turned
        to carrying from not carrying or none."""
        self._prune_adverts(at)
        for key in [k for k in self._pending if k not in self.mesh.contacts]:
            del self._pending[key]
        started = []
        for key, tracked in self.mesh.contacts.items():
            if tracked.node.node_type != COMPANION:
                self._pending.pop(key, None)
                continue
            pending, previous = self._pending.get(key), before.get(key)
            result = adverts.outcome(pending, tracked.node, previous, at)
            if not result.wait:
                self._pending.pop(key, None)
            if result.problem in ("copies_differ", "record_differs"):
                log.warning(
                    "contact %s: a logged copy of its advert differs from the one the radio took",
                    key[:12],
                )
            # for hardware row 44: every advert the radio took that the gateway could not check.
            # The radio reported a heard node's newest advert in its NEW_ADVERT (its line then).
            held = tracked.advert
            since = previous.last_advert if previous else heard.get(key, held.at if held else None)
            if (
                result.check is None
                and not result.wait
                and (
                    result.problem == "not_logged"
                    or (pending is None and since is not None and tracked.node.last_advert > since)
                )
            ):
                reason = "not logged" if pending is not None else "no report from the radio"
                # the record's position turns the warning on (ADR 0025): the journal says why
                turned = advert_carries_position(tracked) and not (
                    advert_carries_position(Tracked(previous, advert=held))
                    if previous is not None
                    else held is not None and held.carries
                )
                log.log(
                    logging.INFO if turned else logging.DEBUG,
                    "contact %s: its advert at %s was not checked (%s)%s",
                    key[:12],
                    iso(tracked.node.last_advert),
                    reason,
                    (
                        "; the radio's record holds a position, so Position in adverts is on "
                        "until an advert without one is checked"
                    )
                    if turned
                    else "",
                )
            check = result.check
            if check is None or check == held or (held is not None and check.at < held.at):
                continue
            self.mesh.advert_checked(key, check, at, previous)  # the documents and devices follow
            kept = (
                ""
                if check.carries or tracked.node.position is None
                else (" (the radio's record keeps an older one)")
            )
            log.info(
                "contact %s: its advert carries %s%s",
                key[:12],
                "its position" if check.carries else "no position",
                kept,
            )
            if check.carries and not (held is not None and held.carries):
                started.append(key)
        return started

    def _advert_events(self, started: list[str]) -> None:
        """`position_in_advert` for each companion that started to send its position in its
        adverts, after its document and the index; none for one excluded from telemetry (not the
        household's, docs/companions.md)."""
        for key in started:
            tracked = self.mesh.contacts.get(key)
            if tracked is None or key in self.exclusions:
                continue
            event = contact_event("position_in_advert", key, tracked.node)
            self._event(self._topics.contact_event, event)

    def _store_advert_checks(self) -> None:
        if self._advert_checks is not None:
            self._advert_checks.replace(
                {k: t.advert for k, t in self.mesh.contacts.items() if t.advert is not None}
            )

    def _mark_old_positions(self) -> None:
        """The companions whose record keeps a position their newest checked advert lacks, with
        the record's advert time: to the listeners, and to `settings` once the set changed (ADR
        0035)."""
        marks = {
            k: t.node.last_advert for k, t in self.mesh.contacts.items() if keeps_old_position(t)
        }
        for listener in self.on_old_positions:
            try:
                listener(marks)
            except Exception:  # the documents still go out
                log.exception("old advert position listener failed")
        old = tuple(sorted(marks))
        if old != self._old_positions:
            self._old_positions = old
            if self._settings is not None:
                self._publish(self._topics.settings, settings_document(*self._settings, old))

    def position_cleared(self, key: str) -> None:
        """The gateway cleared the position the contact's record kept from an older advert, and
        the table read after it shows none (ADR 0035): one event, one line."""
        tracked = self.mesh.contacts.get(key)
        log.info(
            "contact %s: the radio's record no longer keeps an older advert's position", key[:12]
        )
        event = contact_event("position_cleared", key, tracked.node if tracked else None)
        self._event(self._topics.contact_event, event)

    def advert_unchecked(self, key: str) -> None:
        """The radio took an advert of the contact while the gateway cleared its record, which
        then holds the older advert again: until the next advert is checked, its adverts count
        as carrying its position, which errs to warn (ADR 0025, ADR 0035)."""
        tracked = self.mesh.contacts.get(key)
        if tracked is not None:
            self.mesh.advert_checked(key, AdvertCheck(tracked.node.last_advert, True), self._wall())

    def _no_rx_delay(self) -> bool:
        """The radio handles each received packet in the pass that logs it: its receive delay,
        read at connect, is 0 (src/Dispatcher.cpp:138-145, 238-256; ADR 0025)."""
        return self._tuning is not None and self._tuning.rx_delay_base_milli == 0

    def _prune_adverts(self, now: float) -> None:
        """A logged position is held only while it can still decide (ADR 0025)."""
        kept = [e for e in self._logged_adverts if adverts.fresh(e.at, now, adverts.LOGGED_S)]
        if len(kept) < len(self._logged_adverts):
            self._logged_adverts = deque(kept, maxlen=adverts.MAX_LOGGED)
        limit = adverts.LOGGED_S + adverts.WAIT_S
        for key in [k for k, p in self._pending.items() if not adverts.fresh(p.at, now, limit)]:
            del self._pending[key]

    # --- contact requests (ADR 0017) -----------------------------------------------------------

    def expect(
        self, kind: str, key: str, request: str, request_id: str, *, forget: bool = False
    ) -> None:
        """A request's write goes out now: the table read that shows the change (`added`,
        `removed`) is its result. `forget`: a removal that forgets the contact (ADR 0037),
        journaled now, before the write, so that a lost link or a stop does not lose it; a
        request without forget after one with it, a plain remove or an add, drops that forget:
        the latest request counts."""
        self._expected[(kind, key)] = (request, request_id)
        if forget:
            self._to_forget.add(key)
            if self._journal is not None:
                self._journal.begin(key, self._wall())
        else:
            self._drop_forget(key)

    def request_done(self, kind: str, key: str, result: dict[str, Any]) -> None:
        """The request's own result, unless a table read already reported it. A removal with
        forget that did not happen drops the forget; one whose outcome is unknown keeps it, and
        the next table read decides: gone, it is forgotten; on the radio, dropped."""
        if self._expected.pop((kind, key), None) is None:
            return
        if kind == "removed" and result.get("reason") not in _OUTCOME_UNKNOWN:
            self._drop_forget(key)
        self.contact_result(result)

    def _drop_forget(self, key: str) -> None:
        """The forget a remove request asked for goes, with its journal entry; nothing is
        deleted."""
        if key not in self._to_forget:
            return
        self._to_forget.discard(key)
        if self._journal is not None:
            self._journal.done(key)

    def _void_forgets(self, first: bool) -> None:
        """Before the events of a table read: a forget whose contact is on the radio, with no
        removal on its way, is dropped with a warning, and nothing is deleted: the contact was
        added again, or its removal did not happen. At the first read of a run the journal's
        entries are such forgets too (ADR 0037): the messages the start held back of their
        contacts come back, once all are dropped, and those of the other entries stay held back
        until this read decided them."""
        began = dict(self._journal.entries) if self._journal is not None else {}
        if first:
            self._to_forget |= began.keys()
        shown_again = False
        for key in sorted(self._to_forget | began.keys()):
            if key not in self.mesh.contacts or ("removed", key) in self._expected:
                continue
            log.warning(
                "contact %s is on the radio: the forget begun at %s is dropped (added again, or "
                "its removal did not happen); remove it with forget to forget it",
                key[:12],
                iso(began.get(key, self._wall())),
            )
            self._to_forget.discard(key)
            if self._journal is not None:
                self._journal.done(key)
            shown_again |= key in self._withheld
            self._withheld.discard(key)
        if shown_again:
            self._refill_recent()
            self._publish(self._topics.history, history_document(self._published_recent()))

    def count(self, name: Counter) -> None:
        """One more of an activity counter (#170), for the inbox's commands; it goes out with
        the next tick."""
        self.counts.add(name)

    def contact_result(self, result: dict[str, Any]) -> None:
        """A request's result that no table read reports (refused, failed)."""
        self._event(self._topics.contact_event, result)

    # --- forgetting a contact (ADR 0037) --------------------------------------------------------

    def forget(self, key: str) -> bool:
        """Forget a contact no longer on the radio, in this order: the journal entry, written at
        once; the listeners (the outbox withdraws its messages, the poller, the contact manager,
        the devices, the refused commands); the history's rows; the recent messages, refilled,
        and `history`; the heard node; its presence, kept document and advert check; `included`
        (`excluded` stays); its retained topic. The key stays in memory until it is added
        again: a late result of a message records nothing. True once the history's rows are
        gone (with the history off, those of a file an earlier run left), and the journal entry
        goes; False when they could not be deleted: the entry stays, and the next start runs
        every step again (each is idempotent), unless the contact is on the radio again
        before, which drops the entry (`_void_forgets`)."""
        if self._journal is not None:
            self._journal.begin(key, self._wall())
        self._forgotten.add(key)
        for listener in self.on_forget:
            try:
                listener(key)
            except Exception:  # the other steps still run
                log.exception("forget listener failed")
        rows = (
            self._history.forget_contact(key)
            if self._history is not None
            else self._forget_in_file(forget_contact_in, key)
        )
        self._forget_recent(key, refill=rows is not None)
        if self.mesh.forget(key):
            self._publish_nodes(read=True)
        self._forget_state(key)
        if rows is None:
            log.warning(
                "contact %s forgotten, but not in the history, which cannot be written: the "
                "next start tries again",
                key[:12],
            )
            if self._journal is not None:
                self._journal.flush()
            return False
        log.info("contact %s forgotten: %d rows deleted from the history", key[:12], rows)
        if self._journal is not None:
            self._journal.done(key)
        return True

    def _forget_in_file(self, forget: Callable[[Path, str], int | None], key: str) -> int | None:
        """A forget in the file a history off by configuration left: 0 without one, so that
        the forget is done; None without the file's path (a history on that cannot be used)."""
        return forget(self._history_file, key) if self._history_file is not None else None

    def forget_former(self, key: str, request_id: str) -> None:
        """A remove request with `forget` for a key the radio does not hold, a former contact:
        only forgotten, and the event `forgotten` names it as the gateway heard it."""
        tracked = self.mesh.nodes.get(key)
        node = tracked.node if tracked is not None else None
        done = self.forget(key)
        event = contact_event(
            "forgotten",
            key,
            node,
            request="remove",
            request_id=request_id,
            reason=None if done else "not_forgotten",
            forgotten=True,
        )
        self._event(self._topics.contact_event, event)

    def _forget_recent(self, key: str, *, refill: bool) -> None:
        """Its entries leave the recent messages; the newest the history holds take their
        place."""
        recent = (e for e in self._recent if e.contact_key != key)
        self._recent = deque(recent, maxlen=RECENT_MESSAGES)
        if refill:
            self._refill_recent()
        self._publish(self._topics.history, history_document(self._published_recent()))

    def _refill_recent(self) -> None:
        """The recent messages are the newest the history holds that `history` shows; while the
        history cannot be read, they stay as they are."""
        if self._history is None:
            return
        newest = self._history.recent_messages(RECENT_MESSAGES, self._shown_entry)
        if not self._history.broken:  # also when this read broke it
            self._recent = deque(reversed(newest), maxlen=RECENT_MESSAGES)

    def _forget_state(self, key: str) -> None:
        """Its presence, kept document, advert check and the memories of it; `included`; its
        retained topic, unless this run cleared it already."""
        self.companions.records.pop(key, None)
        self._save_ages()
        memories: tuple[dict[str, Any], ...] = (
            self._held_fixes,
            self._stored_fixes,
            self._answered,
            self._shown,
            self._logged,
            self._pending,
            self._current,
        )
        for kept in memories:
            kept.pop(key, None)
        self._logged_adverts = deque(
            (e for e in self._logged_adverts if e.key != key), maxlen=adverts.MAX_LOGGED
        )
        self.flush()
        self._store_advert_checks()
        self.exclusions.forget(key)
        topic = self._topics.contact(key)
        if self._published.get(topic) != b"":
            self._clear(topic)

    def _finish_forgets(self, handled: set[str]) -> None:
        """At the first table read, after its events: the forgets an earlier run began and did
        not end, whose contact the read did not report as removed (`handled`, forgotten with
        its event). One whose contact is on the radio again was dropped before the events."""
        if self._journal is None:
            return
        for key, began in self._journal.entries:
            if key in handled or key not in self._to_forget or ("removed", key) in self._expected:
                continue
            self._to_forget.discard(key)
            log.info("contact %s: the forget begun at %s goes on", key[:12], iso(began))
            self.forget(key)

    def _advert(self, advert: codec.Advert, at: float, frame: adverts.FrameId) -> None:
        self.counts.add("adverts")
        key = advert.public_key.hex()
        self._prune_adverts(at)
        logged_at, signal = self._logged.pop(key, (0.0, Signal()))
        if at - logged_at > LOGGED_ADVERT_S:
            signal = Signal()
        near = None
        if self._no_rx_delay():  # the radio handles each packet in the pass that logs it (ADR 0025)
            last = self._logged_adverts[-1] if self._logged_adverts else None
            near = adverts.adjacent(last, key, frame)
            # it writes an advert's log directly before its push: any other log is another
            # packet, a late copy of an older advert or a forged one (ADR 0025). Without
            # its own log the advert has no signal, as one that was not logged at all.
            signal = near.signal if near is not None and self._own_log(near, advert) else Signal()
        # the advert the radio took, for the next table read; later logs do not count for it
        pushed = adverts.Pushed(at, near, adverts.candidates(self._logged_adverts, key, at))
        heard = Heard(at, "advert", signal)
        if advert.record is None:  # a contact: its record follows with the next table read
            self._pending[key] = pushed
            self._report(key, at, "advert")
            if self.mesh.contact_heard(key, heard):
                tracked = self.mesh.contacts[key]
                self._store_heard(key, tracked.node, heard)
                self._publish_contact(key)
            return
        node = _node(advert.record, self.clean_names)
        new = self.mesh.node_heard(node, heard, advert=True)
        if key in self.mesh.contacts:  # firmware 1.11: a contact it has just added
            self._pending[key] = pushed
            self._report(key, at, "advert")
            self._store_heard(key, node, heard)
            self._publish_contact(key)
            return
        if node.node_type == COMPANION:  # checked at once: its record came with it (ADR 0025)
            found = adverts.heard(pushed, node)
            if found.check is not None:
                self.mesh.advert_heard(key, found.check)
            if found.problem in ("copies_differ", "record_differs"):  # no household matter
                log.debug(
                    "node %s: a logged copy of its advert differs from the one the radio took",
                    key[:12],
                )
            elif found.problem == "not_logged":  # the read that adds it logs no second line
                log.debug(
                    "node %s: its advert at %s was not checked (not logged)",
                    key[:12],
                    iso(node.last_advert),
                )
        # the newest advert's record: a replayed older one does not replace it, also not in the
        # history (its advert time comes back with it after a restart)
        self._store_heard(key, self.mesh.nodes[key].node, heard)
        self._publish_nodes()
        if new and self.heard_nodes != "off" and self._node_events.allow(at):
            full = self.heard_nodes == "full"  # else the key and the type (SEC-015)
            self._event(
                self._topics.node_event,
                {
                    "event_type": "new",
                    "key": key,
                    "prefix": key[:12],
                    "name": node.name if full else None,
                    "type": type_name(node.node_type),
                    "hops": signal.hops if full else None,
                    "snr_db": signal.snr_db if full else None,
                    "rssi_dbm": signal.rssi_dbm if full else None,
                    "heard_at": iso(at) if full else None,
                    "look_alike": key in look_alike_nodes(self.mesh, self._protected),
                    "name_taken": key in name_taken_nodes(self.mesh, self._names),
                },
            )

    def _own_log(self, near: adverts.Logged, advert: codec.Advert) -> bool:
        """Whether the log directly before a push can be its advert's own (ADR 0025). For a
        NEW_ADVERT it has the time of the record the radio made from that advert. The radio pushes
        a contact's advert only when it is newer than its record (BaseChatMesh.cpp:133-136), which
        is no older than the one the gateway read (a client's write aside): a log no newer than
        that is a late copy of an older advert. Until the gateway reads the newer record, a copy
        of an advert between the two passes. A contact the gateway does not hold yet has no record
        here, and the signal of its push is not kept (`Mesh.contact_heard`)."""
        if advert.record is not None:
            return near.timestamp == advert.record.last_advert
        tracked = self.mesh.contacts.get(near.key)
        return tracked is None or near.timestamp > tracked.node.last_advert

    def _packet(self, rx: codec.RxLog, at: float, frame: adverts.FrameId) -> None:
        """An advert in the packet log: its signal, for the radio's push that follows, and what it
        carries, for the check of the advert the radio takes (unverified until then)."""
        packet = parse_packet(rx.raw)
        advert = parse_advert(packet) if packet else None
        if packet is None or advert is None:
            return
        key = advert.public_key.hex()
        hops = len(packet.path_hashes) if packet.flood else None
        signal = Signal(hops, rx.snr_db, rx.rssi_dbm)
        self._logged = {k: v for k, v in self._logged.items() if at - v[0] <= LOGGED_ADVERT_S}
        self._logged[key] = (at, signal)
        self._prune_adverts(at)
        self._logged_adverts.append(
            adverts.Logged(
                key,
                at,
                frame,
                advert.timestamp,
                advert.shares_position,
                advert.position,
                signal,
            )
        )

    def _store_heard(self, key: str, node: Node, heard: Heard) -> None:
        """Of a node not added, only what `heard_nodes` publishes, and when it was heard (for the
        retention); with `off` nothing (SEC-015). A heard node's advert counts and position flag
        only with `full` (#173)."""
        if self._history is None:
            return
        tracked = self.mesh.nodes.get(key)
        adverts, shares = (tracked.adverts, tracked.shares_position) if tracked else (None, None)
        if key not in self.mesh.contacts and self.heard_nodes != "full":
            if self.heard_nodes == "off":
                return
            node, heard = replace(node, name=""), Heard(heard.at, heard.how)
            adverts = shares = None
        self._history.node_heard(
            key,
            node.name,
            node.node_type,
            heard,
            node.last_advert,
            adverts=adverts,
            shares_position=shares,
        )

    def _store_fix(self, key: str, fix: Fix | None) -> None:
        if fix is None or self._history is None or self._stored_fixes.get(key) == fix:
            return
        self._history.add_position(key, fix)
        self._stored_fixes[key] = fix

    def _type(self, contact: Contact) -> int:
        tracked = self.mesh.contacts.get(contact.public_key)
        return tracked.node.node_type if tracked else 0

    def _publish_contact(self, key: str) -> None:
        """Its document; before the first table read, the one of the last run, if it is kept."""
        tracked = self.mesh.contacts.get(key)
        if tracked is not None:
            presence, recent, position = self._shown[key] = self._status(key)
            if self._settled(key, tracked, position):
                presence, recent, position = self._shown[key] = self._status(key)
            if presence in ("quiet", "long_quiet"):
                self._catch_up(key, tracked)
            document = contact_document(
                tracked,
                protected=key in self._protected,
                manage=self.manage,
                telemetry_state=self._state_of(tracked),
                excluded=key in self.exclusions,
                presence=presence,
                recent=recent,
                position_state=position,
                motion=self.telemetry_motion(key),
            )
            self._publish(self._topics.contact(key), document)
            self._keep(key, document)
        elif key in self._current:  # before the first table read: later each kept is a contact
            self._restate(key)

    def _settled(self, key: str, tracked: Tracked, position: PositionState | None) -> bool:
        """A held excursion once the gateway no longer stands behind the published position
        (ADR 0035, R4). Silence (`last_known`) settles it: the held fix, the newest place the
        companion reported, becomes the published one with its own time and is stored; the
        tracker does not show it while the companion is silent. Anything else ends it
        unpublished: a withdrawal or the horizon (`None`), or an advert whose position took the
        place of the fix it was measured from. True when it settled."""
        if position in ("current", "ageing") or key not in self._held_fixes:
            return False
        held = self._held_fixes.pop(key)
        fix = tracked.fix
        if position != "last_known" or fix is None or fix.source != "telemetry":
            return False
        log.debug(
            "telemetry %s: held fix settled by silence, %.0f m from the published fix",
            key[:12],
            distance_m(fix.position, held.position),
        )
        self.mesh.telemetry_fix(key, held)
        self._store_fix(key, held)
        return True

    def _restate_all(self, *, connect: bool = False) -> None:
        """Before the first table read: each document of the last run follows its state."""
        if self._first_read:
            for key in list(self._current):
                self._restate(key, connect=connect)

    def _restate(self, key: str, *, connect: bool = False) -> None:
        """A document of the last run, published again when its contact's state changed (its
        answers expired, it was excluded or included, telemetry is off), also while the radio
        stays away. Kept in every state until the first table read; each change stored at once.
        With `clean_received` its contact's name is cleaned, as a run with it off stored it
        as it came (#137)."""
        stored = self._current[key]
        excluded = key in self.exclusions
        document = restated(
            stored,
            self._companion_state(key),
            excluded=excluded,
            now=self._wall(),
            horizon_s=self.last_known_s,
        )
        if self.clean_names and isinstance(document.get("name"), str):
            document["name"] = canonical_name(document["name"])
        if document != stored:
            self._publish(self._topics.contact(key), document)
            self._current[key] = document
            self.flush()
        elif connect:  # the broker may have missed it: a run that stopped before it was back
            self._publish(self._topics.contact(key), document)

    def _keep(self, key: str, document: dict[str, Any]) -> None:
        """The document of a contact whose answers count as current, for a restart. Stored at once
        when one turns current or no longer (an expiry, an exclusion), or loses a position from
        adverts (to a check without one, or to telemetry: a crash must not bring it back,
        ADR 0025), else at the next tick."""
        had = self._current.get(key)
        if document["telemetry_current"]:
            self._current[key] = document
        else:
            self._current.pop(key, None)
        from_adverts = had is not None and had.get("position_source") == "advert"
        if (had is not None) != (key in self._current) or (
            from_adverts and document["position_source"] != "advert"
        ):
            self.flush()

    def _state_of(self, tracked: Tracked) -> TelemetryState | None:
        """A companion's telemetry state, or a sensor's when sensors are asked; None for a
        contact that is never asked."""
        if tracked.node.node_type not in self.telemetry_types:
            return None
        return self._companion_state(tracked.node.public_key)

    def _companion_state(self, key: str) -> TelemetryState:
        if key in self.exclusions:
            return "excluded"
        if self.telemetry_state is None:
            return "off"
        return self.telemetry_state(key) or "waiting"

    def _publish_index(self) -> None:
        # the keys not asked: those excluded, and with `ask = household` the contacts not included
        excluded = self.exclusions.keys | {k for k in self.mesh.contacts if k in self.exclusions}
        index = contacts_document(
            self.mesh,
            protected=self._protected,
            manage=self.manage,
            excluded=excluded,
            manage_reason=self.manage_reason,
            recent={k for k in self.mesh.contacts if self.companions.recent(k)},
        )
        self._publish(self._topics.contacts, index)

    def _publish_nodes(self, *, read: bool = False) -> None:
        """The heard nodes may have changed: the listeners hear of it at once; the document goes
        out at once when a contact joined or left the table (`read`) or the interval since the
        last one is over, else with the tick after it (SEC-011)."""
        now = self._wall()
        if read or self._nodes_due(now):
            self._send_nodes(now)
        else:
            self._nodes_waiting = True
        for listener in self.on_nodes:
            try:
                listener(read)
            except Exception:  # a front end's bug must not stop the documents
                log.exception("node listener failed")

    def _nodes_due(self, now: float) -> bool:
        sent = self._nodes_sent_at
        return sent is None or not 0 <= now - sent < NODES_DOCUMENT_INTERVAL_S

    def _send_nodes(self, now: float) -> None:
        self._nodes_waiting = False
        self._nodes_sent_at = now
        self._publish(
            self._topics.nodes,
            nodes_document(
                self.mesh, protected=self._protected, heard=self.heard_nodes, reserved=self._names
            ),
        )

    # --- radio ----------------------------------------------------------------------------------

    def _stats(self, event: StatsRead) -> None:
        self._readings = RadioReadings(
            event.battery, event.core, event.radio, event.packets, event.read_at
        )
        if event.radio is not None:
            self._meter.add(event.read_at, event.radio.tx_airtime_s)
        self._publish(self._topics.stats, stats_document(self._readings, self._meter, self._tuning))

    # --- history and publishing ---------------------------------------------------------------

    def _record(self, entry: HistoryEntry) -> None:
        if entry.contact_key in self._forgotten:  # a late result of a forgotten contact's message
            return
        self._recent.append(entry)
        if self._history is not None:
            self._history.add_message(entry)
        self._publish(self._topics.history, history_document(self._published_recent()))

    def _published_recent(self) -> Sequence[HistoryEntry]:
        """The recent messages as the `history` document carries them: with `clean_received`,
        each one's text and name canonical (ADR 0034), a received one's sender's or claimed name
        and a sent one's contact's, also for the messages the history kept before, when a sent
        text could carry tags and a contact's name control characters; the history's rows stay as
        they are. What this run sent and named is canonical already, and stays as it is."""
        if not self.clean_names:
            return list(self._recent)
        return [
            replace(e, text=canonical_text(e.text), name=e.name and canonical_name(e.name))
            for e in self._recent
        ]

    def _publish(self, topic: str, document: dict[str, Any], *, force: bool = False) -> None:
        payload = encode(document)
        if not force and self._published.get(topic) == payload:
            return
        self._published[topic] = payload
        self._bus.publish(topic, payload, retain=True)
        for listener in self.on_document:
            listener(topic, document)

    def _clear(self, topic: str) -> None:
        self._published[topic] = b""  # an empty retained message clears the topic (again)
        self._bus.publish(topic, b"", retain=True)
        for listener in self.on_document:
            listener(topic, None)

    def _event(self, topic: str, payload: dict[str, Any]) -> None:
        self._bus.publish(topic, encode(payload))


def _carries(tracked: Tracked) -> bool:
    """The contact's last checked advert carried its position: not the record's value while its
    newest advert is unchecked (ADR 0025), which raises no event."""
    return tracked.advert is not None and tracked.advert.carries


def _published(reading: lpp.Reading) -> bool:
    """A reading of a published type, or the position (GPS on the companion's own channel)."""
    own_gps = reading.lpp_type == lpp.GPS and reading.channel == lpp.SELF_CHANNEL
    return reading.lpp_type in lpp.UNITS or own_gps


def _values(readings: Readings | None) -> dict[str, float]:
    """An answer's values as the history stores them: battery, MCU temperature, the readings."""
    if readings is None:
        return {}
    named = readings.named
    return {
        **({lpp.BATTERY_V: named.battery_v} if named.battery_v is not None else {}),
        **(
            {lpp.MCU_TEMPERATURE_C: named.mcu_temperature_c}
            if named.mcu_temperature_c is not None
            else {}
        ),
        **named.readings,
    }


def _node(record: codec.ContactRecord, clean: bool) -> Node:
    """The radio's record as the observer keeps it; `clean`: its name cleaned (#137)."""
    return Node(
        public_key=record.public_key.hex(),
        name=canonical_name(record.name) if clean else record.name,
        node_type=record.node_type,
        flags=record.flags,
        path_hops=record.path_hops,
        last_advert=record.last_advert,
        position=record.position,
    )
