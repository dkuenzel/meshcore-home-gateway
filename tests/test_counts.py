"""The activity counters (#170): the `counts` document, kept across restarts in the state file."""

from __future__ import annotations

import json
from pathlib import Path

from meshcore_home_gateway.core.counts import COUNTERS, Counts
from meshcore_home_gateway.core.model import (
    DeliveryEvent,
    DeliveryState,
    InboundMessage,
    MessageKind,
    Target,
)
from meshcore_home_gateway.observer import Observer
from meshcore_home_gateway.ports import ContactsRead
from meshcore_home_gateway.state import CountsRecord, JsonStateFile
from meshcore_home_gateway.views import iso
from tests.bridge_harness import (
    ALICE,
    BOB,
    NOW,
    FakeBus,
    fast_timers,  # noqa: F401 - autouse
    make_config,
    new_run,
    run_state,
    running,
    scenario,
)
from tests.radio_emulator import LPP_FULL, EmulatedRadio
from tests.test_observer import DAVE, ROOT, TOPICS, Clock, answer, last, table

ZERO: dict[str, int] = dict.fromkeys(COUNTERS, 0)


def counting(tmp_path: Path, clock: Clock) -> tuple[Observer, FakeBus]:
    bus = FakeBus()
    store = new_run(tmp_path)
    observer = Observer(bus, TOPICS, counts=CountsRecord(store), wall_clock=clock)
    observer.radio_connected(100, None)
    observer.radio_event(ContactsRead(table(ALICE, DAVE), clock.now))
    return observer, bus


def direct(key: str, text: str, at: float) -> InboundMessage:
    return InboundMessage(MessageKind.CONTACT, text, int(at), at, sender_prefix=key[:12])


def test_the_counters_count_and_go_out_with_the_tick(tmp_path: Path) -> None:
    """Each message received and published, each message the radio sent (its first attempt,
    not a repeat), each advert the radio reported and each telemetry answer; the document goes
    out with the tick, not with every change, and says since when it counts."""
    clock = Clock(NOW)
    observer, bus = counting(tmp_path, clock)
    alice, dave = ALICE.public_key.hex(), DAVE.public_key.hex()
    observer.message(direct(alice, "hi", NOW), None)
    channel = InboundMessage(MessageKind.CHANNEL, "Carol: hello", int(NOW), NOW, channel_index=0)
    observer.message(channel, None)
    to_dave = Target(dave, MessageKind.CONTACT, public_key=dave)
    for attempt in (1, 2):  # a repeat is the same message
        sent = DeliveryEvent("d1", dave, DeliveryState.SENT, text="x", attempt=attempt)
        observer.delivery(sent, to_dave)
    alerts = Target("alerts", MessageKind.CHANNEL, channel_index=0)
    observer.delivery(DeliveryEvent("c1", "alerts", DeliveryState.SENT, attempt=1), alerts)
    observer.delivery(DeliveryEvent("c2", "alerts", DeliveryState.QUEUED), alerts)
    observer.telemetry(dave, answer(NOW, LPP_FULL))
    observer.count("commands")
    observer.count("commands_refused")
    observer.count("commands_refused")
    assert bus.payloads(f"{ROOT}/counts") == []  # until the tick
    observer.tick()
    assert last(bus, f"{ROOT}/counts") == {
        "since": iso(NOW),
        **ZERO,
        "received_direct": 1,
        "received_channel": 1,
        "sent_direct": 1,
        "sent_channel": 1,
        "commands": 1,
        "commands_refused": 2,
        "telemetry_answers": 1,
    }
    observer.tick()
    assert len(bus.payloads(f"{ROOT}/counts")) == 1  # unchanged: not again


def test_the_counters_go_on_after_a_restart(tmp_path: Path) -> None:
    """The state file keeps them from tick to tick and at the stop; the next run counts on from
    there, since the same time. A state file without them, or with values that are no counts,
    starts them at zero from now."""
    clock = Clock(NOW)
    observer, _bus = counting(tmp_path, clock)
    observer.message(direct(ALICE.public_key.hex(), "hi", NOW), None)
    observer.stopped()
    clock.now += 3600
    observer, bus = counting(tmp_path, clock)
    observer.count("adverts")
    observer.tick()
    document = last(bus, f"{ROOT}/counts")
    assert (document["since"], document["received_direct"], document["adverts"]) == (
        iso(NOW),
        1,
        1,
    )
    store = JsonStateFile(tmp_path / "state.json")
    store.save({"counts": {"since": "yesterday", "values": {"adverts": -1}}})
    fresh = CountsRecord(store).load(NOW + 7200)
    assert (fresh.since, fresh.values) == (NOW + 7200, ZERO)
    store.save({"counts": {"since": NOW, "values": {"adverts": 5, "commands": True, "x": 3}}})
    kept = CountsRecord(store).load(NOW + 7200)
    assert (kept.since, kept.values) == (NOW, {**ZERO, "adverts": 5})


def test_adverts_and_commands_are_counted_through_the_bridge(tmp_path: Path) -> None:
    """The adverts the radio reports, also of a node that is no contact; the commands the
    inbox accepts and those it refuses; the stop stores them."""
    radio = EmulatedRadio(contacts=[ALICE, BOB])

    def observer(bus: FakeBus) -> Observer:  # as the service builds it, on the run's state file
        return Observer(
            bus, TOPICS, counts=CountsRecord(run_state(tmp_path)), wall_clock=lambda: NOW
        )

    async def main() -> None:
        async with running(make_config(), radio, tmp_path, observer=observer) as (_, bus, _n):
            radio.advertise(DAVE)
            await bus.wait_for(f"{ROOT}/node", lambda e: True)
            radio.queue_direct_message(ALICE.public_key[:6], "arm", NOW - 10)
            await bus.wait_for(f"{ROOT}/command", lambda c: True)
            radio.queue_direct_message(BOB.public_key[:6], "status", NOW - 5)  # not allowed
            await bus.wait_for(f"{ROOT}/refused_commands", lambda d: d["total"] == 1)

    scenario(main)
    stored = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["counts"]
    assert stored["since"] == NOW
    assert stored["values"] == {
        **ZERO,
        "received_direct": 2,
        "commands": 1,
        "commands_refused": 1,
        "adverts": 1,
    }


def test_counts_hold_only_counters() -> None:
    counts = Counts(NOW, {"adverts": 2, "sent_direct": 1.5})
    counts.add("adverts")
    assert counts.values == {**ZERO, "adverts": 3}
