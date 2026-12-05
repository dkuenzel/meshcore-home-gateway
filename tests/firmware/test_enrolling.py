"""Enrolling (ADR 0038) with the real firmware, the gateway's service and the broker.

A window switched on over MQTT makes radio A send its advert zero hop without a position, and no
repeater passes it on. A companion with the firmware's default, automatic adding, adds the
gateway from the window's first advert; one that adds by hand lists it and adds nothing. The new
companion's advert puts it first in *Add heard node*; added there, it is included and asked at
once, and asked again at its next advert, which it answers once its owner allowed it telemetry.
A later start with another name in the managed profile sends one advert with the new name, which
the companion takes; a start that only observes the radio sends none."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from meshcore_home_gateway import bridge
from meshcore_home_gateway.core.contacts import node_label
from meshcore_home_gateway.mqtt import manage_entities
from meshcore_home_gateway.mqtt.manage_entities import manage_topic
from meshcore_home_gateway.protocol import codec
from meshcore_home_gateway.protocol.codes import ContactFlag, Push
from meshcore_home_gateway.protocol.packet import AdvertData, parse_advert, parse_packet
from tests.firmware.air import Transmission
from tests.firmware.app import BY_CONTACT, App
from tests.firmware.conftest import Scene
from tests.firmware.gateway import Published, Watcher, log_mark, logged, running
from tests.firmware.household import SNR, introduce, start

NAME = "Home gateway"  # the name the gateway's profile gives radio A
RENAMED = "Kitchen radio"  # the name A's app gives it while the gateway only observes
PROFILE = f'[radio.profile]\nname = "{NAME}"\n'
OBSERVED = '[radio.profile]\nmanage = "observe"\n'
QUIET = "[telemetry]\nenabled = false\n"
CHAT = 1  # the node type of a companion
# the names the apps give the companions (a node starts with its key's first digits): by name,
# Ann's would come before Bob's in *Add heard node*
ANN, BOB = "Ann", "Bob"
HEARD_S = 10.0  # a zero-hop advert reaches a neighbour within a second or two
REPEATED_S = 5.0  # longer than a repeater's longest delay for an advert
WINDOW_S = 1800.0  # the window `on` opens


def advert_in(transmission: Transmission) -> AdvertData | None:
    packet = parse_packet(transmission.packet)
    return parse_advert(packet) if packet is not None else None


def adverts_of(scene: Scene, sender: int, key: bytes, after: int) -> list[Transmission]:
    """The sender's transmissions of the adverts of `key` after the first `after`."""
    return [
        t
        for t in scene.air.transmissions()[after:]
        if t.sender == sender and (found := advert_in(t)) and found.public_key == key
    ]


def offered(document: Any) -> list[str] | None:
    """The options of *Add heard node* in the controls' discovery document."""
    return document["cmps"]["add_node"]["options"] if document else None


def entry(document: Any, key: str) -> dict[str, Any] | None:
    """The device `key` in the `enrolling` document's list of devices added."""
    found = [e for e in document["added"] if e["key"] == key] if document else []
    return found[0] if found else None


def has(key: str, check: Callable[[dict[str, Any]], bool]) -> Callable[[Any], bool]:
    """A document whose entry of `key` passes `check`."""
    return lambda document: (found := entry(document, key)) is not None and check(found)


def seconds(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


async def connected(watcher: Watcher, since: int) -> Published:
    """The state document of the run that started after `since`, once it has its radio."""
    return await watcher.wait("state", lambda d: d["radio"] == "connected", since=since)


async def event(watcher: Watcher, topic: str, since: int, check: Callable[[Any], bool]) -> Any:
    return (await watcher.wait(topic, check, since=since)).json()


@pytest.mark.broker
@pytest.mark.usefixtures("fast_schedule")
def test_a_window_brings_a_new_companion_in(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """A, a repeater R, Ann's companion C, which adds contacts by hand, and Bob's new companion
    B, each in A's range only, none knowing another. The gateway runs on A with its managed
    profile and Home Assistant's controls; A hears Ann's advert before the window, so by name Ann
    comes first in *Add heard node*.

    `{"enrolling": "on"}` on `advert/send`: the document `on` with the request's id, the event
    `sent` with the source `enrolling`, and A's advert zero hop with the profile's name and no
    position. R takes it and passes nothing on (then it leaves A's range). B, adding by itself,
    has A as a contact; C pushes it as a new advert (0x8A) and adds nothing. B's Advert button
    puts B first in the select's options, before Ann. Picking B adds it (`added`), includes it
    (`included`, with the request `enrolling` and the add's id), and A floods a telemetry request
    at once. B denies telemetry, as the firmware does by default: no answer, and within a tick
    the document's entry shows when it was asked. Bob allows the gateway base telemetry and
    presses Advert: A floods again, long within its own flood gap of a day, B answers, and the
    entry says `no_position`."""
    # the select's options change as soon as the nodes heard do: Home Assistant's limit of
    # changes in an hour is not what this test shows
    monkeypatch.setattr(manage_entities, "OPTIONS_INTERVAL_S", 0.0)
    monkeypatch.setattr(manage_entities, "OPTIONS_AT_START", manage_entities.OPTIONS_BURST)
    alice = scene.nodes.companion("A", wait=False)
    repeater = scene.nodes.repeater("R", wait=False)
    ann = scene.nodes.companion("C", wait=False)
    bob = scene.nodes.companion("B", wait=False)
    scene.nodes.ready()
    for other in (repeater, ann, bob):
        scene.air.link(alice.node_id, other.node_id, snr=SNR)
    config = scene.configuration(alice, PROFILE, discovery=True)
    watcher, tick_s = scene.watcher, bridge.STATUS_INTERVAL_S
    found: dict[str, Any] = {}

    async def scenario() -> None:
        async with App(alice) as app:
            alice_key = (await app.start()).public_key
        async with App(bob) as bob_app, App(ann) as ann_app:
            bob_key, ann_key = (
                (await bob_app.start()).public_key,
                (await ann_app.start()).public_key,
            )
            await ann_app.settings(0, manual_add=True)
            await ann_app.set_name(ANN)
            await bob_app.set_name(BOB)
            key = found["key"] = bob_key.hex()
            bob_label, ann_label = (
                node_label(key, BOB, CHAT),
                node_label(ann_key.hex(), ANN, CHAT),
            )
            mark = watcher.mark()
            async with running(config, scene.state_dir) as service:
                await connected(watcher, mark)
                select = manage_topic(service.bridge.config)
                watcher.subscribe(select)
                await ann_app.advert(flood=False)
                await watcher.settled(select, lambda d: offered(d) == [ann_label])

                since, after, ann_since = watcher.mark(), scene.air.count(), ann_app.mark()
                watcher.publish("advert/send", json.dumps({"enrolling": "on", "id": "t1"}))
                found["opened"] = await event(
                    watcher, "enrolling", since, lambda d: d is not None and d["id"] == "t1"
                )
                found["sent"] = await event(
                    watcher, "advert", since, lambda e: e["source"] == "enrolling"
                )
                window = await scene.air.next_sent(alice.node_id, "ADVERT/", after=after)
                found["window"], found["after"] = window, after
                found["bob_record"] = await bob_app.wait_for_contact(alice_key, timeout_s=HEARD_S)
                await ann_app.push(Push.NEW_ADVERT, ann_since, alice_key, HEARD_S)
                found["ann_contacts"] = await ann_app.contacts()
                # R had the advert; out of A's range now, it passes no flooded request on into
                # B's answers (collisions are real on this air), and what it sends is still seen
                found["window"] = scene.air.again(window)
                scene.air.unlink(alice.node_id, repeater.node_id)

                bob.control("advert")  # B's Advert button: zero hop
                found["options"] = offered(
                    await watcher.settled(select, lambda d: offered(d) == [bob_label, ann_label])
                )

                since, after = watcher.mark(), scene.air.count()
                watcher.publish("homeassistant/add_node", bob_label)
                found["added"] = await event(
                    watcher, "contact", since, lambda e: e["event_type"] == "added"
                )
                found["included"] = await event(
                    watcher, "contact", since, lambda e: e["event_type"] == "included"
                )
                asked = found["asked"] = await scene.air.next_sent(
                    alice.node_id, "REQ/F", after=after
                )
                shown = await watcher.wait(
                    "enrolling", has(key, lambda e: e["asked_at"]), since=since
                )
                found["shown_after_s"] = shown.at - (scene.air.started + asked.at)
                found["unanswered"] = await watcher.settled(
                    "enrolling", has(key, lambda e: e["telemetry_state"] == "no_answer")
                )
                found["silent"] = [t for t in scene.air.sent_by(bob.node_id) if t.at > asked.at]

                await bob_app.settings(BY_CONTACT)
                await bob_app.grant(alice_key, ContactFlag.TELEMETRY_BASE)
                after = scene.air.count()
                bob.control("advert")
                found["again"] = await scene.air.next_sent(alice.node_id, "REQ/F", after=after)
                found["answered"] = await watcher.settled(
                    "enrolling", has(key, lambda e: e["telemetry_state"] == "no_position")
                )
                found["floods"] = scene.air.sent_by(alice.node_id, "REQ/F")
            found["alice_key"] = alice_key

    asyncio.run(scenario())
    key, alice_key = found["key"], found["alice_key"]
    opened, sent = found["opened"], found["sent"]
    assert (opened["state"], opened["id"]) == ("on", "t1")
    assert seconds(opened["until"]) - seconds(opened["started_at"]) == WINDOW_S
    assert (sent["event_type"], sent["source"], sent["name"]) == ("sent", "enrolling", NAME)
    assert re.fullmatch("[0-9a-f]{8}", sent["id"])  # the gateway's own id, never a request's
    window = found["window"]
    assert window.kind == "ADVERT/D"  # zero hop
    advert = advert_in(window)
    assert advert is not None
    assert (advert.public_key, advert.name, advert.latitude_e6) == (alice_key, NAME, None)
    assert window.outcomes[repeater.node_id] == "received"
    assert adverts_of(scene, repeater.node_id, alice_key, found["after"]) == []  # never passed on
    assert found["bob_record"].name == NAME
    assert alice_key not in found["ann_contacts"]  # listed (0x8A), not added
    added, included = found["added"], found["included"]
    assert (added["key"], added["request"]) == (key, "add")
    assert (included["key"], included["request"], included["id"]) == (key, "enrolling", added["id"])
    assert found["shown_after_s"] <= tick_s + 1.0
    assert not [t for t in found["silent"] if t.kind.startswith(("RESPONSE/", "PATH/"))]
    unanswered = entry(found["unanswered"], key)
    assert unanswered is not None
    assert (unanswered["name"], unanswered["type"]) == (BOB, "chat")
    assert seconds(unanswered["asked_at"]) >= seconds(unanswered["added_at"])
    floods = found["floods"]
    assert [t.at for t in floods] == [found["asked"].at, found["again"].at]  # 2 of the 4 an hour
    answered = entry(found["answered"], key)
    assert answered is not None
    assert seconds(answered["asked_at"]) > seconds(unanswered["asked_at"])


@pytest.mark.broker
@pytest.mark.usefixtures("fast_schedule")
def test_a_new_name_is_announced_once_where_the_profile_writes(scene: Scene) -> None:
    """A and B know each other from their apps' adverts. A first start stores A's key and the
    profile's name. A's app renames the radio; a start that only observes the radio (`manage =
    "observe"`) stores the new name and sends no advert. The next start with the profile writes
    its name again: at its first tick A sends one advert zero hop with it (`sent`, source
    `new_name`), B's radio takes the name, and nothing is due after it."""
    household = start(scene.nodes, scene.air)
    alice = household.alice.node_id
    config = scene.configuration(household.alice, QUIET + PROFILE)
    observed = scene.configuration(household.alice, QUIET + OBSERVED)
    watcher, tick_s = scene.watcher, bridge.STATUS_INTERVAL_S
    found: dict[str, Any] = {}

    async def scenario() -> None:
        async with App(household.bob) as bob:
            async with App(household.alice) as app:
                await introduce(household, app, bob)
            key = household.alice_key
            since = log_mark(scene.caplog)
            async with running(config, scene.state_dir):
                await logged(scene.caplog, f"and its name {NAME!r} stored", since=since)
            async with App(household.alice) as app:
                await app.start()
                await app.ok(codec.set_advert_name(RENAMED), "name")

            since, after = log_mark(scene.caplog), scene.air.count()
            async with running(observed, scene.state_dir):
                await logged(scene.caplog, f"name is {RENAMED!r}: no advert", since=since)
                await asyncio.sleep(2 * tick_s + 1.0)  # two ticks
                found["unsent"] = adverts_of(scene, alice, key, after)

            mark, after, heard = watcher.mark(), scene.air.count(), bob.mark()
            async with running(config, scene.state_dir):
                up = await connected(watcher, mark)
                sent = await watcher.wait("advert", lambda e: e["source"] == "new_name", since=mark)
                found["sent"], found["after_s"] = sent.json(), sent.at - up.at
                await bob.push(Push.ADVERT, heard, key, HEARD_S)
                found["record"] = await bob.contact(key)
                found["document"] = await watcher.settled(
                    "enrolling", lambda d: d is not None and d["adverts_24h"] == 1
                )
                await asyncio.sleep(2 * tick_s + 1.0)
                found["adverts"] = adverts_of(scene, alice, key, after)

    asyncio.run(scenario())
    assert found["unsent"] == []
    sent, document = found["sent"], found["document"]
    assert (sent["event_type"], sent["name"]) == ("sent", NAME)
    assert found["after_s"] <= 2 * tick_s + 1.0  # at the first tick after the connect
    (advert,) = found["adverts"]
    assert advert.kind == "ADVERT/D"
    heard = advert_in(advert)
    assert heard is not None
    assert (heard.name, heard.latitude_e6) == (NAME, None)
    assert found["record"].name == NAME
    assert (document["state"], document["next_advert_at"], document["advert_waiting"]) == (
        "off",
        None,
        None,
    )
