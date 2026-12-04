"""The local history in SQLite (ADR 0016): messages in and out, positions of contacts, when
each node was last heard, and the readings of the contacts' telemetry answers.

One file in the state directory, written only by the service. A history that cannot be opened or
written is logged and switched off for the rest of the run: it never stops messaging. A file that
is not a database is moved aside and a new one started. The hourly purge runs in a thread on a
connection of its own, so the event loop goes on meanwhile (CODE-002); the writes that come in
the meantime wait in memory and follow it.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from meshcore_home_gateway.core import lpp
from meshcore_home_gateway.core.mesh import Fix, Heard, Readings, Signal
from meshcore_home_gateway.core.model import Position
from meshcore_home_gateway.health import FAILURES
from meshcore_home_gateway.views import HistoryEntry

log = logging.getLogger(__name__)
log.addFilter(FAILURES)  # a bug in the purge's thread is counted like the others

SCHEMA_VERSION = 2  # 2: node.last_advert
DAY_S = 86_400.0
MAX_MESSAGES = 10_000
MAX_POSITIONS = 100_000  # beyond it the oldest go, except each contact's newest
MAX_READINGS = 200_000  # beyond it the oldest go, never a contact's newest answer
MAX_HELD = 10_000  # writes held while a purge runs; beyond them, rows are lost (logged once)
PURGE_BUSY_S = 10.0  # the purge's connection waits this long for the lock (sqlite3 timeout)
READ_PAGE = 500  # rows read at a time when messages are sought past others
_SCHEMA = """
CREATE TABLE message (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    direction TEXT NOT NULL,
    kind TEXT NOT NULL,
    contact_key TEXT,
    channel_index INTEGER,
    name TEXT,
    text TEXT NOT NULL,
    state TEXT,
    hops INTEGER,
    snr_db REAL
);
CREATE INDEX message_at ON message (at);
CREATE TABLE position (
    id INTEGER PRIMARY KEY,
    contact_key TEXT NOT NULL,
    at REAL NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    altitude_m REAL,
    source TEXT NOT NULL
);
CREATE INDEX position_contact_at ON position (contact_key, at);
CREATE TABLE node (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type INTEGER NOT NULL,
    first_heard REAL NOT NULL,
    heard_at REAL NOT NULL,
    how TEXT NOT NULL,
    hops INTEGER,
    snr_db REAL,
    rssi_dbm INTEGER,
    last_advert INTEGER NOT NULL DEFAULT 0
);
"""
_MIGRATIONS = {  # from version n to n + 1
    1: ["ALTER TABLE node ADD COLUMN last_advert INTEGER NOT NULL DEFAULT 0"],
}
# added to every file of the current version without a new one: older versions of the program
# ignore these tables, so a downgrade keeps the rest of the history
_ADDED = (
    (
        "CREATE TABLE IF NOT EXISTS reading (id INTEGER PRIMARY KEY, contact_key TEXT NOT NULL, "
        "at REAL NOT NULL, quantity TEXT NOT NULL, value REAL NOT NULL)"
    ),
    "CREATE INDEX IF NOT EXISTS reading_contact_at ON reading (contact_key, at)",
)
# columns added the same way, after a look at the table: older versions name their columns in
# every statement, so they leave these empty. `delivery_id`: the message table has an `id`.
# Since 2.1 the first five; since 2.2 `nonce` (#142), empty in the rows of 2.1 (no backfill).
# Since 2.3 a heard node's `adverts` (JSON {day: count}) and `shares_position` (#173), empty in
# the rows of a contact, of `heard_nodes = "keys"` and of earlier versions.
_ADDED_COLUMNS = (
    ("message", "target", "TEXT"),
    ("message", "delivery_id", "TEXT"),
    ("message", "queued_at", "REAL"),
    ("message", "suspect", "INTEGER"),
    ("message", "reason", "TEXT"),
    ("message", "nonce", "INTEGER"),
    ("node", "adverts", "TEXT"),
    ("node", "shares_position", "INTEGER"),
)


_RECENT_MESSAGES = (
    "SELECT at, direction, kind, text, contact_key, channel_index, name, state, hops, snr_db, "
    "target, delivery_id, queued_at, suspect, reason, nonce FROM message "
    "ORDER BY at DESC, id DESC LIMIT ? OFFSET ?"
)
_MESSAGES_BEYOND_CAP = (
    "DELETE FROM message WHERE id <= (SELECT id FROM message ORDER BY id DESC LIMIT 1 OFFSET ?)"
)
# never the newest of a contact: the row last_fixes() reads
_POSITIONS_BEYOND_CAP = (
    "DELETE FROM position WHERE id <= (SELECT id FROM position ORDER BY id DESC LIMIT 1 OFFSET ?) "
    "AND id NOT IN (SELECT (SELECT id FROM position WHERE contact_key = p.contact_key "
    "ORDER BY at DESC, id DESC LIMIT 1) FROM (SELECT DISTINCT contact_key FROM position) p)"
)
# the received messages of the channels not in a JSON list of indexes, also without an index
# (#136); the gateway's own messages to a channel stay
_CHANNELS_FORGOTTEN = (
    "DELETE FROM message WHERE direction = 'in' AND kind = 'channel' AND "
    "(channel_index IS NULL OR channel_index NOT IN (SELECT value FROM json_each(?)))"
)
# the rows _CHANNELS_FORGOTTEN deletes, counted read only (`config review --state-dir`)
CHANNELS_TO_FORGET = (
    "SELECT count(*) FROM message WHERE direction = 'in' AND kind = 'channel' AND "
    "(channel_index IS NULL OR channel_index NOT IN (SELECT value FROM json_each(?)))"
)
# the rows of a contact's key, by table (ADR 0037), and those of its telemetry: deleted in the
# history the gateway keeps, or in the file a history off by configuration left (forget_*_in)
_CONTACT_ROWS = (
    ("message", "DELETE FROM message WHERE contact_key = ?"),
    ("position", "DELETE FROM position WHERE contact_key = ?"),
    ("reading", "DELETE FROM reading WHERE contact_key = ?"),
    ("node", "DELETE FROM node WHERE key = ?"),
)
_TELEMETRY_ROWS = (
    ("reading", "DELETE FROM reading WHERE contact_key = ?"),
    ("position", "DELETE FROM position WHERE contact_key = ? AND source = 'telemetry'"),
)
# the rows of the nodes the gateway forgot: all but those in a JSON list of keys
_NODES_FORGOTTEN = "DELETE FROM node WHERE key NOT IN (SELECT value FROM json_each(?))"
# never the rows of a contact's newest answer: those last_readings() reads
_READINGS_BEYOND_CAP = (
    "DELETE FROM reading WHERE id <= (SELECT id FROM reading ORDER BY id DESC LIMIT 1 OFFSET ?) "
    "AND at < (SELECT MAX(at) FROM reading n WHERE n.contact_key = reading.contact_key)"
)


@dataclass(frozen=True, slots=True)
class Retention:
    messages_days: float = 30.0
    positions_days: float = 30.0
    nodes_days: float = 7.0  # as the heard nodes in memory (core.mesh.NODE_TTL_S, ADR 0016)
    readings_days: float = 30.0


@dataclass(frozen=True, slots=True)
class NodeRow:
    key: str
    name: str
    node_type: int
    first_heard: float
    heard: Heard
    last_advert: int = 0  # the node's clock at the advert behind name and type
    adverts: dict[int, int] | None = None  # a heard node's adverts per day (#173)
    shares_position: bool | None = None  # whether its newest advert carries one


def _advert_counts(raw: object) -> dict[int, int] | None:
    """The `adverts` column: JSON {day: count}; None if empty or not counts."""
    try:
        counts = json.loads(raw) if isinstance(raw, str) else None
        parsed = {int(day): n for day, n in counts.items()} if isinstance(counts, dict) else None
    except ValueError:
        return None
    if parsed is None or any(type(n) is not int or n < 0 for n in parsed.values()):
        return None
    return parsed


class NewerSchemaError(Exception):
    """The file was written by a newer version of the program."""


Steps = list[tuple[str, list[tuple[Any, ...]]]]  # statements, each with its rows of arguments


class History:
    def __init__(
        self, connection: sqlite3.Connection, retention: Retention, path: Path | None = None
    ) -> None:
        """`path`: the file, for the purge's own connection; None: the purge runs inline."""
        self._db = connection
        self._retention = retention
        self._path = path
        self.broken = False
        self._purging: concurrent.futures.Future[None] | None = None  # in its thread
        self._held: list[Steps] = []  # the writes that came while it ran, in their order
        self._dropped = 0  # writes beyond MAX_HELD
        self._worker: concurrent.futures.ThreadPoolExecutor | None = None

    @classmethod
    def open(cls, path: Path, retention: Retention | None = None) -> History | None:
        """The history at `path`, created if missing; None if it cannot be used."""
        retention = retention or Retention()
        try:
            return cls(_connect(path), retention, path)
        except NewerSchemaError as exc:
            log.warning("history %s: %s; running without it (a downgrade?)", path, exc)
        except sqlite3.DatabaseError as exc:
            if not isinstance(exc, sqlite3.OperationalError) or "not a database" in str(exc):
                aside = path.with_name(path.name + ".corrupt")
                with contextlib.suppress(OSError):
                    path.replace(aside)  # SQLite has removed its log files on closing it
                    log.warning("history %s unreadable (%s), moved to %s", path, exc, aside)
                    with contextlib.suppress(sqlite3.Error, OSError):
                        return cls(_connect(path), retention, path)
            log.warning("history %s cannot be used (%s): running without", path, exc)
        except OSError as exc:
            log.warning("history %s cannot be used (%s): running without", path, exc)
        return None

    def close(self) -> None:
        """Waits for a purge that runs and writes what it held."""
        self._finish_purge()
        if self._worker is not None:
            self._worker.shutdown()
        with contextlib.suppress(sqlite3.Error):
            self._db.close()

    # --- writing --------------------------------------------------------------------------------

    def add_message(self, entry: HistoryEntry) -> None:
        self._write(
            "INSERT INTO message (at, direction, kind, contact_key, channel_index, name, text, "
            "state, hops, snr_db, target, delivery_id, queued_at, suspect, reason, nonce) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry.at,
                entry.direction,
                entry.kind,
                entry.contact_key,
                entry.channel_index,
                entry.name,
                entry.text,
                entry.state,
                entry.hops,
                entry.snr_db,
                entry.target,
                entry.id,
                entry.queued_at,
                entry.suspect,
                entry.reason,
                entry.nonce,
            ),
        )

    def add_position(self, key: str, fix: Fix) -> None:
        position = fix.position
        self._write(
            "INSERT INTO position (contact_key, at, latitude, longitude, altitude_m, source) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (key, fix.at, position.latitude, position.longitude, fix.altitude_m, fix.source),
        )

    def add_readings(self, key: str, at: float, values: Mapping[str, float]) -> None:
        """The values of one telemetry answer (`battery_v`, `mcu_temperature_c`, the reading
        keys), one row each, all or none."""
        rows = [(key, at, quantity, value) for quantity, value in values.items()]
        self._write_all(
            [("INSERT INTO reading (contact_key, at, quantity, value) VALUES (?, ?, ?, ?)", rows)]
        )

    def forget_telemetry(self, key: str) -> int | None:
        """Delete the contact's readings and its positions from telemetry, all or none; its
        positions from adverts stay. The rows deleted, or None without a working history. A
        purge that runs is waited for (rare: the household excludes a contact and forgets)."""
        self._finish_purge()
        return self._write_all([(sql, [(key,)]) for _, sql in _TELEMETRY_ROWS])

    def forget_contact(self, key: str) -> int | None:
        """Delete every row of the contact's key, all or none (ADR 0037): its messages both
        ways, its positions, its readings and its node row. The rows deleted, or None without a
        working history. A purge that runs is waited for."""
        self._finish_purge()
        return self._write_all([(sql, [(key,)]) for _, sql in _CONTACT_ROWS])

    def forget_received_channels(self, kept: Iterable[int]) -> int | None:
        """Delete the received messages of every channel but those `kept`, for good (#136): the
        rows an earlier version kept of channels that are not published. The gateway's own
        messages stay. The rows deleted, or None without a working history. A purge that runs
        is waited for, and the writes it held go first."""
        self._finish_purge()
        return self._write_all([(_CHANNELS_FORGOTTEN, [(json.dumps(sorted(set(kept))),)])])

    def node_heard(
        self,
        key: str,
        name: str,
        node_type: int,
        heard: Heard,
        last_advert: int = 0,
        *,
        adverts: Mapping[int, int] | None = None,
        shares_position: bool | None = None,
    ) -> None:
        """`last_advert`: the node's clock at the advert that gave name and type; `adverts` and
        `shares_position`: of a heard node (#173), None for a contact and with `keys`."""
        signal = heard.signal
        counts = None if adverts is None else json.dumps({str(d): n for d, n in adverts.items()})
        self._write(
            "INSERT INTO node (key, name, type, first_heard, heard_at, how, hops, snr_db, "
            "rssi_dbm, last_advert, adverts, shares_position) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (key) DO "
            "UPDATE SET name = excluded.name, type = excluded.type, "
            "heard_at = excluded.heard_at, how = excluded.how, hops = excluded.hops, "
            "snr_db = excluded.snr_db, rssi_dbm = excluded.rssi_dbm, "
            "last_advert = excluded.last_advert, adverts = excluded.adverts, "
            "shares_position = excluded.shares_position WHERE excluded.heard_at >= node.heard_at",
            (
                key,
                name,
                node_type,
                heard.at,
                heard.at,
                heard.how,
                signal.hops,
                signal.snr_db,
                signal.rssi_dbm,
                last_advert,
                counts,
                shares_position,
            ),
        )

    def purge(self, now: float, nodes: Iterable[str] | None = None) -> None:
        """Drop what is older than the retention, and rows beyond the caps (the oldest first;
        never a contact's newest position or answer, which only its age removes), in one
        transaction. `nodes`: the keys of the nodes the gateway keeps, its contacts and heard
        nodes; the rows of all others go, so that a flood of adverts with invented keys leaves
        no more rows than the gateway keeps in memory (SEC-010). None before the first table
        read of a run, while the rows are the heard nodes still to restore: only their age."""
        self._finish_purge()
        self._write_all(self._purge_steps(now, nodes))

    def purge_in_thread(self, now: float, nodes: Iterable[str] | None = None) -> None:
        """purge() in a thread on a connection of its own while the event loop goes on
        (CODE-002): its cost grows with the tables and the disk. The writes that come meanwhile
        are held in memory and follow it, in their order, in one transaction. Inline without a
        running loop (the command line, tests) or without the file's path; nothing while the
        last one still runs."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None or self._path is None or self.broken:
            self.purge(now, nodes)
            return
        if self._purging is not None:
            return
        if self._worker is None:
            self._worker = concurrent.futures.ThreadPoolExecutor(1, "history-purge")
        future = self._worker.submit(_purge_apart, self._path, self._purge_steps(now, nodes))
        self._purging = future

        def done(_: concurrent.futures.Future[None]) -> None:  # in the purge's thread
            with contextlib.suppress(RuntimeError):  # the loop has closed: close() finished it
                loop.call_soon_threadsafe(self._purged, future)

        future.add_done_callback(done)

    def _purge_steps(self, now: float, nodes: Iterable[str] | None) -> Steps:
        r = self._retention
        steps: Steps = [
            ("DELETE FROM message WHERE at < ?", [(now - r.messages_days * DAY_S,)]),
            (_MESSAGES_BEYOND_CAP, [(MAX_MESSAGES,)]),
            ("DELETE FROM position WHERE at < ?", [(now - r.positions_days * DAY_S,)]),
            (_POSITIONS_BEYOND_CAP, [(MAX_POSITIONS,)]),
            ("DELETE FROM node WHERE heard_at < ?", [(now - r.nodes_days * DAY_S,)]),
            ("DELETE FROM reading WHERE at < ?", [(now - r.readings_days * DAY_S,)]),
            (_READINGS_BEYOND_CAP, [(MAX_READINGS,)]),
        ]
        if nodes is not None:
            steps.append((_NODES_FORGOTTEN, [(json.dumps(sorted(set(nodes))),)]))
        return steps

    def _purged(self, future: concurrent.futures.Future[None]) -> None:
        """The purge's thread has finished: its error breaks the history as one of a write
        does; the writes it held follow."""
        if future is not self._purging:
            return  # finished by close() or forget_telemetry()
        self._purging = None
        error = future.exception()
        if isinstance(error, sqlite3.Error):
            self._broke(error)
        elif error is not None:
            log.error("history: the purge failed", exc_info=error)
        held, self._held = self._held, []
        if held:
            self._write_all([step for steps in held for step in steps])

    def _finish_purge(self) -> None:
        """Wait for a purge that runs in its thread, and write what it held."""
        future = self._purging
        if future is not None:
            concurrent.futures.wait([future])
            self._purged(future)

    def _hold(self, steps: Steps) -> None:
        """A write for after the purge that runs."""
        if len(self._held) < MAX_HELD:
            self._held.append(steps)
            return
        if not self._dropped:
            log.warning(
                "history: more than %d writes while the purge ran; later ones lost", MAX_HELD
            )
        self._dropped += 1

    def _write(self, sql: str, args: tuple[Any, ...]) -> None:
        if self.broken:
            return
        if self._purging is not None:
            self._hold([(sql, [args])])
            return
        try:
            self._db.execute(sql, args)
        except sqlite3.Error as exc:
            self._broke(exc)

    def _write_all(self, steps: Iterable[tuple[str, Iterable[tuple[Any, ...]]]]) -> int | None:
        """Statements with their rows of arguments in one transaction; the rows they changed,
        or None when the history is broken (a failure breaks it, as in _write) or a purge
        runs (they follow it)."""
        if self.broken:
            return None
        if self._purging is not None:
            self._hold([(sql, list(rows)) for sql, rows in steps])
            return None
        changed = 0
        try:
            with _transaction(self._db):
                for sql, rows in steps:
                    changed += self._db.executemany(sql, rows).rowcount
        except sqlite3.Error as exc:
            self._broke(exc)
            return None
        return changed

    def _broke(self, exc: sqlite3.Error) -> None:
        self.broken = True
        log.warning("history cannot be written (%s): running without it until restart", exc)

    # --- reading --------------------------------------------------------------------------------

    def recent_messages(
        self, limit: int, shown: Callable[[HistoryEntry], bool] | None = None
    ) -> list[HistoryEntry]:
        """The newest `limit` messages, the newest first. With `shown`, the newest `limit` of
        those it shows: read page by page past the others (#103), through at most the
        MAX_MESSAGES rows the table holds."""
        entries: list[HistoryEntry] = []
        offset, page = 0, limit if shown is None else max(limit, READ_PAGE)
        while True:
            rows = self._read(_RECENT_MESSAGES, (page, offset))
            entries += [e for e in map(_message, rows) if shown is None or shown(e)]
            if len(entries) >= limit or len(rows) < page:
                return entries[:limit]
            offset += page

    def last_fixes(self) -> dict[str, Fix]:
        """The newest position of every contact that has one."""
        rows = self._read(
            "SELECT contact_key, at, latitude, longitude, altitude_m, source FROM position p "
            "WHERE id = (SELECT id FROM position WHERE contact_key = p.contact_key "
            "ORDER BY at DESC, id DESC LIMIT 1)",
            (),
        )
        return {
            key: Fix(Position(lat, lon), at, source, altitude)
            for key, at, lat, lon, altitude, source in rows
        }

    def nodes(self) -> list[NodeRow]:
        rows = self._read(
            "SELECT key, name, type, first_heard, heard_at, how, hops, snr_db, rssi_dbm, "
            "last_advert, adverts, shares_position FROM node ORDER BY heard_at",
            (),
        )
        return [
            NodeRow(
                key,
                name,
                kind,
                first,
                Heard(at, how, Signal(hops, snr, rssi)),
                advert,
                _advert_counts(counts),
                None if shares is None else bool(shares),
            )
            for key, name, kind, first, at, how, hops, snr, rssi, advert, counts, shares in rows
        ]

    def trace(self, key: str, since: float) -> list[Fix]:
        rows = self._read(
            "SELECT at, latitude, longitude, altitude_m, source FROM position "
            "WHERE contact_key = ? AND at >= ? ORDER BY at, id",
            (key, since),
        )
        return [Fix(Position(lat, lon), at, source, alt) for at, lat, lon, alt, source in rows]

    def last_readings(self) -> dict[str, Readings]:
        """The newest answer of every contact that has one, its values in the order written. A
        quantity this version does not name (a later version's) is left out."""
        rows = self._read(
            "SELECT r.contact_key, r.at, r.quantity, r.value FROM reading r JOIN "
            "(SELECT contact_key, MAX(at) AS at FROM reading GROUP BY contact_key) n "
            "ON r.contact_key = n.contact_key AND r.at = n.at ORDER BY r.contact_key, r.id",
            (),
        )
        answers: dict[str, tuple[float, dict[str, float]]] = {}
        for key, at, quantity, value in rows:
            answers.setdefault(key, (at, {}))[1][quantity] = value
        return {key: Readings(at, _named(values)) for key, (at, values) in answers.items()}

    def _read(self, sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if self.broken:
            return []
        try:
            return list(self._db.execute(sql, args))
        except sqlite3.Error as exc:
            self.broken = True
            log.warning("history cannot be read (%s): running without it until restart", exc)
            return []


def forget_contact_in(path: Path, key: str) -> int | None:
    """History.forget_contact() in the file at `path`, which no History holds: the one a
    history off by configuration left (ADR 0037). The rows deleted; 0 without a file."""
    return _forget_in(path, _CONTACT_ROWS, key)


def forget_telemetry_in(path: Path, key: str) -> int | None:
    """History.forget_telemetry() in the file a history off by configuration left."""
    return _forget_in(path, _TELEMETRY_ROWS, key)


def _forget_in(path: Path, statements: Iterable[tuple[str, str]], key: str) -> int | None:
    """The statements, each on its table where the file has it, in one transaction. The file
    is opened as it is: never made, migrated or moved aside. None for one of a newer version or
    one that is not a database, which keeps its rows."""
    if not path.exists():
        return 0
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, isolation_level=None)
    except sqlite3.Error as exc:
        log.warning("history %s cannot be opened (%s): the contact's rows stay", path, exc)
        return None
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            log.warning(
                "history %s: schema version %d is newer than %d; the contact's rows stay",
                path,
                version,
                SCHEMA_VERSION,
            )
            return None
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
        changed = 0
        with _transaction(db):
            for table, sql in statements:
                if table in tables:
                    changed += db.execute(sql, (key,)).rowcount
    except sqlite3.Error as exc:
        log.warning("history %s cannot be written (%s): the contact's rows stay", path, exc)
        return None
    else:
        return changed
    finally:
        db.close()


def _message(row: tuple[Any, ...]) -> HistoryEntry:
    entry = HistoryEntry(*row)
    # SQLite keeps a truth value as 1 or 0
    return replace(
        entry,
        suspect=None if entry.suspect is None else bool(entry.suspect),
        nonce=None if entry.nonce is None else bool(entry.nonce),
    )


def _named(values: Mapping[str, float]) -> lpp.Named:
    """An answer's values as the documents name them, from its rows."""
    readings = {q: value for q, value in values.items() if lpp.component_of(q) is not None}
    return lpp.Named(values.get(lpp.BATTERY_V), values.get(lpp.MCU_TEMPERATURE_C), readings)


def _purge_apart(path: Path, steps: Steps) -> None:
    """The purge on a connection of its own, in one transaction (the purge's thread)."""
    db = sqlite3.connect(path, timeout=PURGE_BUSY_S, isolation_level=None)
    try:
        with _transaction(db):
            for sql, rows in steps:
                db.executemany(sql, rows)
    finally:
        db.close()


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # autocommit: every statement is its own transaction; with the write-ahead log and
    # synchronous NORMAL a power cut can lose the last ones, never the database
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=True)
    try:
        path.chmod(0o600)
        _prepare(db)
    except BaseException:
        db.close()
        raise
    return db


def _prepare(db: sqlite3.Connection) -> None:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA synchronous = NORMAL")
    if version > SCHEMA_VERSION:
        raise NewerSchemaError(f"schema version {version} is newer than {SCHEMA_VERSION}")
    if version == 0:
        with _transaction(db):
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        version = SCHEMA_VERSION
    while version < SCHEMA_VERSION:
        with _transaction(db):
            for statement in _MIGRATIONS[version]:
                db.execute(statement)
            version += 1
            db.execute(f"PRAGMA user_version = {version}")
    with _transaction(db):
        for statement in _ADDED:
            db.execute(statement)
        for table, column, kind in _ADDED_COLUMNS:
            known = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if column not in known:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


@contextlib.contextmanager
def _transaction(db: sqlite3.Connection) -> Iterator[None]:
    db.execute("BEGIN")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")
