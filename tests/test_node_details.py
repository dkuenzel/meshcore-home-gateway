"""What the gateway knows of a heard node beyond its advert (#173, ADR 0032): how many of its
adverts it heard on the last 7 days, and whether its newest carries a position, never where."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

from meshcore_home_gateway.core.contacts import HeardNodes
from meshcore_home_gateway.core.mesh import ADVERT_DAYS, Heard, Mesh, Node, advert_day
from meshcore_home_gateway.core.model import Position
from meshcore_home_gateway.history import History
from meshcore_home_gateway.observer import Observer
from meshcore_home_gateway.ports import AdvertHeard, ContactsRead
from meshcore_home_gateway.protocol import codec
from meshcore_home_gateway.views import nodes_document
from tests.bridge_harness import NOW, FakeBus
from tests.radio_emulator import EmulatedContact
from tests.test_observer import ROOT, TOPICS, Clock, contact_record, last

DAY = 86_400
HOME = Position(53.55, 9.99)
HILLTOP = EmulatedContact(
    bytes.fromhex("c3" * 32),
    "Hilltop",
    node_type=2,
    latitude_e6=53_550_000,
    longitude_e6=9_990_000,
    last_advert=int(NOW) - 60,
)
KEY = HILLTOP.public_key.hex()


def test_each_advert_counts_once_on_its_day_and_the_newest_tells_about_a_position() -> None:
    """A copy of an advert or a replayed older one is not counted again; a position only as a
    flag, of the newest advert."""
    mesh = Mesh()
    node = Node(KEY, "Hilltop", 2, last_advert=int(NOW), position=HOME)
    assert mesh.node_heard(node, Heard(NOW, "advert"), advert=True)
    mesh.node_heard(node, Heard(NOW + 1, "advert"), advert=True)  # a copy
    older = replace(node, last_advert=int(NOW) - 600, position=None)
    mesh.node_heard(older, Heard(NOW + 2, "advert"), advert=True)  # a replay
    tracked = mesh.nodes[KEY]
    today = advert_day(NOW)
    assert (tracked.adverts, tracked.shares_position) == ({today: 1}, True)
    assert tracked.node.position is None  # never where
    newer = replace(node, last_advert=int(NOW) + DAY, position=None)
    mesh.node_heard(newer, Heard(NOW + DAY, "advert"), advert=True)
    assert (tracked.adverts, tracked.shares_position) == ({today: 1, today + 1: 1}, False)
    restored = Node("d4" * 32, "Dave", 1, last_advert=int(NOW))
    mesh.node_heard(restored, Heard(NOW, "advert"))  # from the history, not heard: not counted
    assert (mesh.nodes["d4" * 32].adverts, mesh.nodes["d4" * 32].shares_position) == (None, None)


def test_the_counts_of_days_before_the_last_seven_go() -> None:
    mesh = Mesh()
    node = Node(KEY, "Hilltop", 2, last_advert=int(NOW))
    mesh.node_heard(node, Heard(NOW, "advert"), advert=True)
    later = replace(node, last_advert=int(NOW) + 3 * DAY)
    mesh.node_heard(later, Heard(NOW + 3 * DAY, "advert"), advert=True)
    first = advert_day(NOW)
    start_of_last_day = (first + ADVERT_DAYS - 1) * DAY
    assert not mesh.age_adverts(start_of_last_day)  # the 7th day: both still count
    assert mesh.age_adverts(start_of_last_day + DAY)
    assert mesh.nodes[KEY].adverts == {first + 3: 1}
    assert not mesh.age_adverts(start_of_last_day + DAY)


def test_the_nodes_document_gives_the_count_and_the_flag_only_with_full() -> None:
    mesh = Mesh()
    node = Node(KEY, "Hilltop", 2, last_advert=int(NOW), position=HOME)
    mesh.node_heard(node, Heard(NOW, "advert"), advert=True)
    mesh.node_heard(replace(node, last_advert=int(NOW) + 1), Heard(NOW + 1, "advert"), advert=True)
    (full,) = nodes_document(mesh)["nodes"]
    assert (full["adverts_7d"], full["shares_position"]) == (2, True)
    (keys,) = nodes_document(mesh, heard="keys")["nodes"]
    assert (keys["adverts_7d"], keys["shares_position"]) == (None, None)


def advert(observer: Observer, contact: EmulatedContact, at: float) -> None:
    record = contact_record(contact)
    observer.radio_event(AdvertHeard(codec.Advert(record.public_key, True, record), at))


def run(
    path: Path, clock: Clock, heard_nodes: HeardNodes = "full"
) -> tuple[Observer, FakeBus, History]:
    history = History.open(path)
    assert history is not None
    bus = FakeBus()
    observer = Observer(bus, TOPICS, history=history, wall_clock=clock)
    observer.heard_nodes = heard_nodes
    observer.radio_event(ContactsRead({}, clock.now))
    return observer, bus, history


def test_the_count_and_the_flag_come_back_after_a_restart(tmp_path: Path) -> None:
    path, clock = tmp_path / "history.sqlite3", Clock(NOW)
    observer, bus, history = run(path, clock)
    advert(observer, HILLTOP, NOW)
    advert(observer, HILLTOP, NOW + 5)  # the same advert again
    clock.now = NOW + DAY
    without = replace(HILLTOP, last_advert=int(NOW) + DAY - 30, latitude_e6=0, longitude_e6=0)
    advert(observer, without, clock.now)
    (entry,) = last(bus, f"{ROOT}/nodes")["nodes"]
    assert (entry["adverts_7d"], entry["shares_position"]) == (2, False)
    history.close()

    clock.now = NOW + DAY + 60
    observer, bus, history = run(path, clock)
    (entry,) = last(bus, f"{ROOT}/nodes")["nodes"]
    assert (entry["adverts_7d"], entry["shares_position"]) == (2, False)
    history.close()


def test_adverts_heard_before_the_first_table_read_join_the_count_of_the_last_run(
    tmp_path: Path,
) -> None:
    """A newer advert adds to the history's count; a replay of an older one, which the last run
    may have counted, leaves it as it was."""
    path, clock = tmp_path / "history.sqlite3", Clock(NOW)
    observer, _, history = run(path, clock)
    advert(observer, HILLTOP, NOW)
    history.close()
    for heard, count in ((HILLTOP.last_advert - 900, 1), (HILLTOP.last_advert + 500, 2)):
        reopened = History.open(path)
        assert reopened is not None
        bus = FakeBus()
        observer = Observer(bus, TOPICS, history=reopened, wall_clock=clock)
        advert(observer, replace(HILLTOP, last_advert=heard), NOW + 600)  # before the read
        observer.radio_event(ContactsRead({}, NOW + 600))
        (entry,) = last(bus, f"{ROOT}/nodes")["nodes"]
        assert entry["adverts_7d"] == count
        assert [row.adverts for row in reopened.nodes()] == [{advert_day(NOW): count}]
        reopened.close()


def test_the_count_falls_at_the_turn_of_a_day_without_an_advert(tmp_path: Path) -> None:
    path, clock = tmp_path / "history.sqlite3", Clock(NOW)
    observer, bus, history = run(path, clock)
    advert(observer, HILLTOP, NOW)
    clock.now = NOW + 3 * DAY
    advert(observer, replace(HILLTOP, last_advert=int(NOW) + 3 * DAY), clock.now)
    clock.now = (advert_day(NOW) + ADVERT_DAYS) * DAY + 1  # the first day is out of the window
    observer.tick()
    (entry,) = last(bus, f"{ROOT}/nodes")["nodes"]
    assert entry["adverts_7d"] == 1
    history.close()


def test_with_keys_neither_is_published_nor_kept(tmp_path: Path) -> None:
    path, clock = tmp_path / "history.sqlite3", Clock(NOW)
    observer, bus, history = run(path, clock, "keys")
    clock.now = NOW + 60  # after the interval of the nodes document
    advert(observer, HILLTOP, clock.now)
    (entry,) = last(bus, f"{ROOT}/nodes")["nodes"]
    assert (entry["adverts_7d"], entry["shares_position"]) == (None, None)
    (row,) = history.nodes()
    assert (row.adverts, row.shares_position) == (None, None)
    history.close()


def test_a_history_without_them_or_with_damaged_counts_gives_none(tmp_path: Path) -> None:
    """A row of a version before 2.3 has neither; counts that are not counts are dropped."""
    path = tmp_path / "history.sqlite3"
    history = History.open(path)
    assert history is not None
    history.node_heard(KEY, "Hilltop", 2, Heard(NOW, "advert"), int(NOW))
    history.node_heard(
        "d4" * 32, "Dave", 1, Heard(NOW, "advert"), int(NOW), adverts={7: 2}, shares_position=True
    )
    history.close()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE node SET adverts = '{\"x\": -1}' WHERE key = ?", ("d4" * 32,))
    db.close()
    history = History.open(path)
    assert history is not None
    rows = {row.key: (row.adverts, row.shares_position) for row in history.nodes()}
    assert rows == {KEY: (None, None), "d4" * 32: (None, True)}
    history.close()
