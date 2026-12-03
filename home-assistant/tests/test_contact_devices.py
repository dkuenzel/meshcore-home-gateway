"""The contacts' devices against the real Home Assistant MQTT integration (ADR 0017).

The gateway's own code (ContactDevices) produces the messages, and they reach Home Assistant as
the broker would deliver them. The tests check what docs/home-assistant.md promises: a device per
contact under the gateway's, its entity IDs and names, its states, the map only for trackers, the
removal also after a restart of Home Assistant, and a device the user deleted staying away.
"""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from ha_plugin import async_fire_mqtt_message
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from test_contract import (
    CLEARS_PER_ENTITY,
    CONFIG,
    GUIDE,
    PREFIX,
    RADIO,
    TOPICS,
    announce,
    fire,
    problems,
    published,
)

from meshcore_home_gateway.core.mesh import Heard, Mesh, Node, Signal
from meshcore_home_gateway.core.model import InboundMessage, MessageKind, Position
from meshcore_home_gateway.mqtt.contact_devices import (
    ContactDevices,
    contact_discovery_topic,
    slugify,
)
from meshcore_home_gateway.mqtt.discovery import discovery_payload
from meshcore_home_gateway.mqtt.payloads import received_payload
from meshcore_home_gateway.state import ContactDeviceRecords, JsonStateFile
from meshcore_home_gateway.views import (
    contact_document,
    contacts_document,
    encode,
    nodes_document,
    stats_document,
)

ALICE, HILL = "a1" * 32, "e5" * 32
NOW = 1_800_000_000.0
COMPANION, REPEATER = 1, 2


class Broker:
    """Collects what the gateway publishes; `deliver` hands it to Home Assistant in order."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes]] = []

    def publish(self, topic: str, payload: bytes, retain: bool = False, qos: int = 1) -> None:
        self.sent.append((topic, payload))

    async def deliver(self, hass: HomeAssistant) -> None:
        sent, self.sent = self.sent, []
        for topic, payload in sent:
            async_fire_mqtt_message(hass, topic, payload.decode("utf-8"))
        await hass.async_block_till_done()
        await hass.async_block_till_done()


def mesh_of(*nodes: Node, mesh: Mesh | None = None) -> Mesh:
    mesh = mesh or Mesh()
    mesh.contacts_read(nodes, NOW)
    return mesh


ALICE_NODE = Node(ALICE, "Alice", COMPANION)
HILL_NODE = Node(HILL, "Hilltop", REPEATER, position=Position(52.123456, 9.654321))


@pytest.fixture
def broker() -> Broker:
    return Broker()


@pytest.fixture
def store(tmp_path: Path) -> JsonStateFile:
    return JsonStateFile(tmp_path / "state.json")


class Ticking(JsonStateFile):
    """A state file written after every change, for a test that reads it from the disk (a
    restart, the dashboard): the service writes it at its status tick (ARC-004)."""

    def put(self, key: str, value: Any) -> None:
        super().put(key, value)
        assert self.flush()


def gateway_devices(broker: Broker, store: JsonStateFile) -> ContactDevices:
    return ContactDevices(
        CONFIG, TOPICS, broker, ContactDeviceRecords(store), wall_clock=lambda: NOW
    )


async def with_gateway(hass: HomeAssistant) -> None:
    await announce(hass, discovery_payload(CONFIG, TOPICS, RADIO))
    await online(hass)


async def online(hass: HomeAssistant) -> None:
    """The retained availability, as the broker sends it for each new subscription."""
    await fire(hass, TOPICS.availability, "online", retain=True)


def registry_devices(hass: HomeAssistant) -> dict[str, dr.DeviceEntry]:
    (entry,) = hass.config_entries.async_entries("mqtt")
    found = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return {next(iter(d.identifiers))[1]: d for d in found}


def contact_entities(hass: HomeAssistant, key: str) -> dict[str, er.RegistryEntry]:
    device = registry_devices(hass).get(f"{PREFIX}_contact_{key}")
    if device is None:
        return {}
    entries = er.async_entries_for_device(
        er.async_get(hass), device.id, include_disabled_entities=True
    )
    return {e.entity_id: e for e in entries}


def friendly(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return str(state.attributes["friendly_name"])


ALICE_IDS = {
    "notify.mesh_alice",
    "event.mesh_alice_message",
    "sensor.mesh_alice_last_heard",
    "sensor.mesh_alice_hops",
    "sensor.mesh_alice_snr",
    "button.mesh_alice_remove",
    "button.mesh_alice_forget",
    "switch.mesh_alice_telemetry",
    "sensor.mesh_alice_telemetry_state",
    "sensor.mesh_alice_heard",
    "sensor.mesh_alice_last_position",
    "binary_sensor.mesh_alice_advert_position",
    "device_tracker.mesh_alice",  # from the start, unavailable until a position (ADR 0035)
}
ALICE_ANSWER_IDS = {  # with her answers (tests/test_telemetry.py): GPS and a BME280 on channel 2
    "sensor.mesh_alice_battery",
    "sensor.mesh_alice_mcu_temperature",
    "sensor.mesh_alice_ch2_temperature",
    "sensor.mesh_alice_ch2_humidity",
    "sensor.mesh_alice_ch2_barometric_pressure",
    "sensor.mesh_alice_ch2_altitude",
}
# a companion that is no contact target can be written to from Home Assistant (in CONFIG Alice's
# key is the target `operator`'s, whose chat is the target's)
ALICE_WRITE_IDS = {"text.mesh_alice_write", "button.mesh_alice_write_send"}
HILL_IDS = {
    "device_tracker.mesh_hilltop",
    "sensor.mesh_hilltop_last_heard",
    "sensor.mesh_hilltop_hops",
    "sensor.mesh_hilltop_snr",
    "button.mesh_hilltop_remove",
    "button.mesh_hilltop_forget",
}


async def test_every_contact_gets_a_device_below_the_gateway(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await with_gateway(hass)
    gateway_devices(broker, store).update(mesh_of(ALICE_NODE, HILL_NODE))
    await broker.deliver(hass)
    devices = registry_devices(hass)
    gateway, alice = devices[PREFIX], devices[f"{PREFIX}_contact_{ALICE}"]
    assert alice.via_device_id == gateway.id
    assert (alice.name, alice.manufacturer, alice.model, alice.serial_number) == (
        "Alice",
        "MeshCore",
        "Companion",
        ALICE,
    )
    assert set(contact_entities(hass, ALICE)) == ALICE_IDS
    assert hass.states.get("device_tracker.mesh_alice").state == "unavailable"  # no position yet
    assert set(contact_entities(hass, HILL)) == HILL_IDS
    assert not any(entry.disabled_by for entry in contact_entities(hass, ALICE).values())
    assert friendly(hass, "notify.mesh_alice") == "Alice"
    assert friendly(hass, "sensor.mesh_alice_last_heard") == "Alice Last heard"
    assert friendly(hass, "device_tracker.mesh_hilltop") == "Hilltop Position"
    documented = set(re.findall(r"\b[a-z_]+\.mesh_alice\w*", GUIDE.read_text(encoding="utf-8")))
    assert documented <= ALICE_IDS | ALICE_ANSWER_IDS | ALICE_WRITE_IDS
    assert problems(caplog) == []


async def test_a_contact_named_by_an_invisible_character_has_its_key_as_device_name(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#137: a name of a zero-width space alone would leave the device without a name to
    read in Home Assistant's lists: the device has the first 12 digits of the key."""
    await with_gateway(hass)
    gateway_devices(broker, store).update(mesh_of(Node(ALICE, "\u200b", COMPANION)))
    await broker.deliver(hass)
    alice = registry_devices(hass)[f"{PREFIX}_contact_{ALICE}"]
    assert (alice.name, alice.name_by_user) == (ALICE[:12], None)
    assert friendly(hass, f"notify.mesh_{ALICE[:8]}") == ALICE[:12]
    assert problems(caplog) == []


async def test_a_companion_that_is_no_contact_target_has_a_draft(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Its *Write* and *Send what is written*; a contact target's companion has none, its chat
    is the target's (above)."""
    from test_contract import make_config  # noqa: PLC0415

    no_target = make_config("[targets.alerts]\nchannel = 1\n")
    await announce(hass, discovery_payload(no_target, TOPICS, RADIO))
    await online(hass)
    devices = ContactDevices(
        no_target, TOPICS, broker, ContactDeviceRecords(store), wall_clock=lambda: NOW
    )
    devices.update(mesh_of(ALICE_NODE))
    await broker.deliver(hass)
    assert set(contact_entities(hass, ALICE)) == ALICE_IDS | ALICE_WRITE_IDS
    assert friendly(hass, "text.mesh_alice_write") == "Alice Write"
    assert friendly(hass, "button.mesh_alice_write_send") == "Alice Send what is written"
    assert problems(caplog) == []


async def test_the_contact_document_fills_its_entities(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await with_gateway(hass)
    mesh = mesh_of(ALICE_NODE, HILL_NODE)
    mesh.contact_heard(ALICE, Heard(NOW, "message", Signal(2, 6.25, -101)))
    gateway_devices(broker, store).update(mesh)
    await broker.deliver(hass)
    await online(hass)
    for key in (ALICE, HILL):
        await fire(hass, TOPICS.contact(key), published(mesh.contacts[key]), retain=True)
    assert hass.states.get("sensor.mesh_alice_last_heard").state == "2027-01-15T08:00:00+00:00"
    assert hass.states.get("sensor.mesh_alice_hops").state == "2"
    assert hass.states.get("sensor.mesh_hilltop_last_heard").state == "unknown"
    tracker = hass.states.get("device_tracker.mesh_hilltop")
    assert tracker.state == "not_home"
    assert (tracker.attributes["latitude"], tracker.attributes["longitude"]) == (
        52.123456,
        9.654321,
    )
    assert tracker.attributes["position_source"] == "advert"
    on_map = {
        s.entity_id
        for s in hass.states.async_all()
        if "latitude" in s.attributes and "longitude" in s.attributes
    }
    assert on_map == {"device_tracker.mesh_hilltop", "zone.home"}  # nothing else on the map
    assert problems(caplog) == []


async def test_heard_shows_the_presence_and_whether_it_is_recent(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ADR 0035: an enum of the four values with the attribute `recent`; unknown, without a
    warning, for a document of an earlier version. Its attribute carries no position: it stays
    off the map."""
    await with_gateway(hass)
    mesh = mesh_of(ALICE_NODE)
    gateway_devices(broker, store).update(mesh)
    await broker.deliver(hass)
    await online(hass)
    tracked = mesh.contacts[ALICE]
    older = {k: v for k, v in contact_document(tracked).items() if k not in ("presence", "recent")}
    await fire(hass, TOPICS.contact(ALICE), older, retain=True)
    heard = hass.states.get("sensor.mesh_alice_heard")
    assert (heard.state, heard.attributes.get("recent")) == ("unknown", None)
    assert heard.attributes["options"] == ["heard", "quiet", "long_quiet", "never"]
    assert friendly(hass, "sensor.mesh_alice_heard") == "Alice Heard"
    quiet = contact_document(tracked, presence="quiet", recent=True)
    await fire(hass, TOPICS.contact(ALICE), quiet)
    heard = hass.states.get("sensor.mesh_alice_heard")
    assert (heard.state, heard.attributes["recent"]) == ("quiet", True)
    assert "latitude" not in heard.attributes
    assert problems(caplog) == []


async def test_a_last_known_position_shows_where_it_was_with_its_age(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ADR 0035: current, the tracker carries the position and *Last known position* is
    unknown; ageing, the tracker still carries it and the sensor shows the report time; last
    known, the tracker is unavailable and the sensor carries the coordinates: at most one entity
    of a contact is on the map. Withdrawn or past the horizon, neither. A document without
    `position_state`, of 2.2, keeps its rule for the tracker, and the sensor is unknown."""
    await with_gateway(hass)
    mesh = mesh_of(ALICE_NODE)
    mesh.contact_answered(ALICE, NOW, Position(52.1, 9.2), 12.0)
    gateway_devices(broker, store).update(mesh)
    await broker.deliver(hass)
    await online(hass)
    tracked = mesh.contacts[ALICE]
    tracker, last = "device_tracker.mesh_alice", "sensor.mesh_alice_last_position"

    def on_map() -> set[str]:
        return {
            s.entity_id
            for s in hass.states.async_all()
            if "latitude" in s.attributes and s.entity_id.endswith(("mesh_alice", "_position"))
        }

    reported = "2027-01-15T08:00:00+00:00"
    steps = (
        ("current", "not_home", "unknown", {tracker}),
        ("ageing", "not_home", reported, {tracker}),
        ("last_known", "unavailable", reported, {last}),
        (None, "unavailable", "unknown", set()),
    )
    for n, (state, where, shown, carrying) in enumerate(steps):
        document = contact_document(tracked, telemetry_state="answering", position_state=state)
        await fire(hass, TOPICS.contact(ALICE), document, retain=n == 0)
        assert hass.states.get(tracker).state == where, state
        assert hass.states.get(last).state == shown, state
        assert on_map() == carrying, state
        if state == "last_known":
            attributes = hass.states.get(last).attributes
            assert (attributes["latitude"], attributes["longitude"]) == (52.1, 9.2)
            assert (attributes["gps_accuracy"], attributes["position_source"]) == (15, "telemetry")
    older = contact_document(tracked, telemetry_state="answering")
    del older["position_state"]
    await fire(hass, TOPICS.contact(ALICE), older)
    assert hass.states.get(tracker).state == "not_home"  # position_current, as in 2.2
    assert hass.states.get(last).state == "unknown"
    assert problems(caplog) == []


async def test_a_position_from_telemetry_carries_its_accuracy(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A telemetry position has `gps_accuracy` 15, which widens the zone test: 110 m from the
    centre of a 100 m home zone is `home`. An advert's has none (0). A resting companion's
    answers change no tracker state."""
    await with_gateway(hass)
    near_home = Position(hass.config.latitude + 110 / 111_195, hass.config.longitude)
    mesh = mesh_of(ALICE_NODE, HILL_NODE)
    mesh.contact_answered(ALICE, NOW, near_home, 12.0)
    gateway_devices(broker, store).update(mesh)
    await broker.deliver(hass)
    await online(hass)
    first = published(mesh.contacts[ALICE], telemetry_state="answering")  # current
    await fire(hass, TOPICS.contact(ALICE), first, retain=True)
    await fire(hass, TOPICS.contact(HILL), published(mesh.contacts[HILL]), retain=True)
    alice = hass.states.get("device_tracker.mesh_alice")
    assert alice.state == "home"
    assert alice.attributes["gps_accuracy"] == 15
    assert (alice.attributes["position_source"], alice.attributes["altitude_m"]) == (
        "telemetry",
        12.0,
    )
    hill = hass.states.get("device_tracker.mesh_hilltop")
    assert hill.attributes["gps_accuracy"] == 0
    mesh.contact_answered(ALICE, NOW + 900, near_home, 12.0, moved=False)  # at rest: kept
    document = published(mesh.contacts[ALICE], telemetry_state="answering")
    assert document != first  # its time received moved
    await fire(hass, TOPICS.contact(ALICE), document)
    assert hass.states.get("device_tracker.mesh_alice").last_updated == alice.last_updated
    moved = Position(near_home.latitude + 30 / 111_195, near_home.longitude)  # published
    mesh.contact_answered(ALICE, NOW + 1800, moved, 12.0)
    moved_document = published(mesh.contacts[ALICE], telemetry_state="answering")
    moving = {"motion": "moving", "motion_since": "2027-01-15T08:30:00+00:00"}  # ADR 0035
    await fire(hass, TOPICS.contact(ALICE), moved_document | moving)
    alice = hass.states.get("device_tracker.mesh_alice")
    assert alice.attributes["latitude"] == pytest.approx(moved.latitude)
    assert (alice.attributes["motion"], alice.attributes["motion_since"]) == (
        "moving",
        "2027-01-15T08:30:00+00:00",
    )
    old = published(mesh.contacts[HILL])  # a document of an earlier version: no warning
    del old["position_accuracy_m"], old["position_received_at"], old["position_state"]
    del old["motion"], old["motion_since"]
    await fire(hass, TOPICS.contact(HILL), {**old, "latitude": 52.2})
    hill = hass.states.get("device_tracker.mesh_hilltop")
    assert (hill.attributes["latitude"], hill.attributes["gps_accuracy"]) == (52.2, 0)
    assert (hill.attributes["motion"], hill.attributes["motion_since"]) == (None, None)
    assert problems(caplog) == []


async def test_a_tracker_without_a_position_leaves_the_map(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await with_gateway(hass)
    mesh = mesh_of(HILL_NODE)
    gateway_devices(broker, store).update(mesh)
    await broker.deliver(hass)
    await online(hass)
    document = published(mesh.contacts[HILL])
    await fire(hass, TOPICS.contact(HILL), document, retain=True)
    assert hass.states.get("device_tracker.mesh_hilltop").state == "not_home"
    await fire(hass, TOPICS.contact(HILL), {**document, "latitude": None, "longitude": None})
    tracker = hass.states.get("device_tracker.mesh_hilltop")
    assert tracker.state == "unavailable"
    assert "latitude" not in tracker.attributes
    assert hass.states.get("sensor.mesh_hilltop_hops").state != "unavailable"
    await fire(hass, TOPICS.availability, "offline")  # live: no retain flag
    assert hass.states.get("sensor.mesh_hilltop_hops").state == "unavailable"
    assert problems(caplog) == []


async def test_messages_and_sending_per_contact(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await with_gateway(hass)
    gateway_devices(broker, store).update(mesh_of(ALICE_NODE))
    await broker.deliver(hass)
    await online(hass)
    message = InboundMessage(
        MessageKind.CONTACT, "x" * 300, int(NOW), NOW, sender_prefix=ALICE[:12]
    )
    payload = received_payload(message, None, None)
    await fire(hass, TOPICS.contact_received(ALICE), payload)
    event = hass.states.get("event.mesh_alice_message")
    assert event.attributes["event_type"] == "contact"
    assert event.attributes["text"] == "x" * 300  # attributes have no length limit
    mqtt.async_publish.reset_mock()
    await hass.services.async_call(
        "notify",
        "send_message",
        {"message": "Dinner is ready"},
        blocking=True,
        target={"entity_id": "notify.mesh_alice"},
    )
    (send,) = [c.args for c in mqtt.async_publish.call_args_list]
    assert send[:4] == (f"meshcore/radio1/contacts/{ALICE}/send", "Dinner is ready", 1, False)
    assert problems(caplog) == []


async def test_a_contact_that_left_loses_its_device(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await with_gateway(hass)
    devices = gateway_devices(broker, store)
    mesh = mesh_of(ALICE_NODE, HILL_NODE)
    devices.update(mesh)
    await broker.deliver(hass)
    devices.update(mesh_of(HILL_NODE, mesh=mesh))
    await broker.deliver(hass)
    assert f"{PREFIX}_contact_{ALICE}" not in registry_devices(hass)
    assert not ALICE_IDS & {e.entity_id for e in er.async_get(hass).entities.values()}
    assert set(contact_entities(hass, HILL)) == HILL_IDS  # the others stay
    assert problems(caplog) == []


@pytest.mark.parametrize("pending", [False, True], ids=["left-while-stopped", "pending"])
async def test_the_removal_works_after_a_restart_of_home_assistant(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    *,
    caplog: pytest.LogCaptureFixture,
    pending: bool,
) -> None:
    """Home Assistant ignores an empty document for a device it has not discovered since its own
    start; the placeholders sent first bind the entities it kept."""
    await with_gateway(hass)
    gateway_devices(broker, store).update(mesh_of(ALICE_NODE, HILL_NODE))
    await broker.deliver(hass)
    if pending:  # removed while Home Assistant was down: sent again after its birth message
        gateway_devices(broker, store).update(mesh_of(HILL_NODE))
        broker.sent.clear()
    await hass.config_entries.async_reload(hass.config_entries.async_entries("mqtt")[0].entry_id)
    await hass.async_block_till_done()
    assert set(contact_entities(hass, ALICE)) == ALICE_IDS  # kept from before the restart
    await with_gateway(hass)
    restarted = gateway_devices(broker, store)
    if pending:
        restarted.announce_all(birth=True)
    else:  # the gateway restarts too, and Alice left meanwhile
        restarted.update(mesh_of(HILL_NODE))
    await broker.deliver(hass)
    assert f"{PREFIX}_contact_{ALICE}" not in registry_devices(hass)
    assert contact_entities(hass, ALICE) == {}
    assert problems(caplog) == []


async def test_a_device_the_user_deletes_stays_hidden_until_shown(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    *,
    hass_ws_client: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert await async_setup_component(hass, "config", {})
    await with_gateway(hass)
    devices = gateway_devices(broker, store)
    mesh = mesh_of(ALICE_NODE, HILL_NODE)
    devices.update(mesh)
    await broker.deliver(hass)
    registry = dr.async_get(hass)
    alice = registry_devices(hass)[f"{PREFIX}_contact_{ALICE}"]
    registry.async_update_device(alice.id, name_by_user="Alice (phone)")
    mqtt.async_publish.reset_mock()
    client = await hass_ws_client()
    # the "Delete" button of the device page
    await client.send_json(
        {"id": 1, "type": "config/device_registry/remove", "device_id": alice.id}
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    published = [c.args[:4] for c in mqtt.async_publish.call_args_list]
    copies = len(ALICE_IDS) if CLEARS_PER_ENTITY else 1  # since 2026.11 one for each entity
    assert published == [(contact_discovery_topic(CONFIG, ALICE), None, 0, True)] * copies
    # since 2026.11 Home Assistant finds nothing left to clean up at a copy of its own
    leftover = (
        "WARNING homeassistant.components.mqtt.discovery: No device components to cleanup for "
        f"contact_{ALICE}, node_id '{PREFIX}'"
    )
    assert problems(caplog) == ([leftover] if CLEARS_PER_ENTITY else [])
    caplog.clear()
    # the broker hands each to the gateway's subscription, with the retain flag cleared (live):
    # they are one deletion (#115)
    for topic, _payload, _qos, _retain in published:
        devices.discovery_message(topic, b"", retained=False)
    (event_topic, event), *others = broker.sent
    assert (event_topic, json.loads(event)["event_type"]) == (TOPICS.contact_event, "hidden")
    assert others == []
    broker.sent.clear()
    devices.update(mesh)
    devices.announce_all()  # also after Home Assistant's next start
    assert contact_discovery_topic(CONFIG, ALICE) not in {t for t, _ in broker.sent}
    await broker.deliver(hass)
    assert f"{PREFIX}_contact_{ALICE}" not in registry_devices(hass)

    devices.show_hidden()
    await broker.deliver(hass)
    back = registry_devices(hass)[f"{PREFIX}_contact_{ALICE}"]
    assert (back.id, back.name_by_user) == (alice.id, "Alice (phone)")  # as the user had it
    assert set(contact_entities(hass, ALICE)) == ALICE_IDS
    assert problems(caplog) == []


async def test_equal_names_on_two_gateways_get_numbered_entity_ids(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from test_contract import make_config  # noqa: PLC0415

    from meshcore_home_gateway.mqtt.topics import Topics  # noqa: PLC0415

    await with_gateway(hass)
    gateway_devices(broker, JsonStateFile(tmp_path / "one.json")).update(mesh_of(ALICE_NODE))
    other = make_config(node_id="radio2")
    other_topics = Topics(other.mqtt.base_topic, "radio2")
    records = ContactDeviceRecords(JsonStateFile(tmp_path / "two.json"))
    ContactDevices(other, other_topics, broker, records).update(mesh_of(ALICE_NODE))
    await broker.deliver(hass)
    ids = {e.entity_id for e in er.async_get(hass).entities.values()}
    assert {"notify.mesh_alice", "notify.mesh_alice_2"} <= ids
    assert problems(caplog) == []


def home_assistant_publishes(mqtt: Any) -> list[tuple[Any, ...]]:
    published = [c.args[:4] for c in mqtt.async_publish.call_args_list]
    mqtt.async_publish.reset_mock()
    return published


def warnings_of(caplog: pytest.LogCaptureFixture) -> set[str]:
    return {re.sub(r" for .*| <.*", "", p) for p in problems(caplog)}


async def test_a_removal_sent_again_after_home_assistant_started_leaves_nothing(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Home Assistant took the removal, then restarted: the removal sent once more brings the
    device back for a moment and removes it again, with cosmetic warnings only."""
    await with_gateway(hass)
    devices = gateway_devices(broker, store)
    mesh = mesh_of(ALICE_NODE, HILL_NODE)
    devices.update(mesh)
    await broker.deliver(hass)
    devices.update(mesh_of(HILL_NODE, mesh=mesh))
    await broker.deliver(hass)
    await hass.config_entries.async_reload(hass.config_entries.async_entries("mqtt")[0].entry_id)
    await hass.async_block_till_done()
    await with_gateway(hass)
    devices.announce_all(birth=True)
    await broker.deliver(hass)
    assert f"{PREFIX}_contact_{ALICE}" not in registry_devices(hass)
    assert home_assistant_publishes(mqtt) == []
    assert warnings_of(caplog) <= {
        "WARNING homeassistant.helpers.dispatcher: Unable to remove unknown dispatcher",
    }
    devices.announce_all(birth=True)  # done: not sent again
    assert all(t != contact_discovery_topic(CONFIG, ALICE) for t, _ in broker.sent)


async def test_an_entity_the_user_disabled_never_hides_the_contact(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Before 2026.11, Home Assistant clears a device's topic itself when it removes a disabled
    entity (since then a cleared topic removes the disabled entities too: CLEARS_PER_ENTITY). The
    gateway never removes a single component, and the copy of a removal it sees is no deletion."""
    await with_gateway(hass)
    devices = gateway_devices(broker, store)
    mesh = mesh_of(ALICE_NODE, HILL_NODE)
    devices.update(mesh)
    await broker.deliver(hass)
    registry = er.async_get(hass)
    registry.async_update_entity(
        "sensor.mesh_alice_hops", disabled_by=er.RegistryEntryDisabler.USER
    )
    registry.async_update_entity(
        "event.mesh_alice_message", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    home_assistant_publishes(mqtt)
    devices.update(mesh_of(Node(ALICE, "Alice", 4), HILL_NODE, mesh=mesh))  # now a sensor
    await broker.deliver(hass)
    assert home_assistant_publishes(mqtt) == []
    assert set(contact_entities(hass, ALICE)) == ALICE_IDS  # nothing removed
    assert problems(caplog) == []
    devices.update(mesh_of(HILL_NODE, mesh=mesh))  # Alice leaves the table
    await broker.deliver(hass)
    cleared = home_assistant_publishes(mqtt)
    disabled = 0 if CLEARS_PER_ENTITY else 2  # one for each disabled entity before 2026.11
    assert cleared == [(contact_discovery_topic(CONFIG, ALICE), None, 0, True)] * disabled
    for topic, _payload, _qos, _retain in cleared:
        devices.discovery_message(topic, b"", retained=False)  # the broker hands it on, live
    assert ContactDeviceRecords(store).hidden == set()
    assert broker.sent == []  # no "hidden" event
    assert contact_entities(hass, ALICE) == {}
    # before 2026.11: its own empty messages, which the broker hands back to it too
    assert warnings_of(caplog) == (
        set()
        if CLEARS_PER_ENTITY
        else {"WARNING homeassistant.components.mqtt.discovery: No device components to cleanup"}
    )


# --- the gateway's own entities for the observer's documents -------------------------------------


async def test_the_observer_documents_fill_the_gateway_entities(
    hass: HomeAssistant, mqtt: Any, caplog: pytest.LogCaptureFixture
) -> None:
    await with_gateway(hass)
    mesh = mesh_of(ALICE_NODE, Node(HILL, "Hilltop", REPEATER, flags=0x10))
    from meshcore_home_gateway.core.mesh import AirtimeMeter  # noqa: PLC0415

    await fire(hass, TOPICS.contacts, contacts_document(mesh), retain=True)
    await fire(hass, TOPICS.nodes, nodes_document(mesh), retain=True)
    await fire(hass, TOPICS.stats, stats_document(None, AirtimeMeter(), None), retain=True)
    states = {s.entity_id: s for s in hass.states.async_all()}
    assert states[f"sensor.{PREFIX}_contacts"].state == "2"
    assert states[f"sensor.{PREFIX}_nodes"].state == "0"
    remote = states[f"binary_sensor.{PREFIX}_remote_cli"]
    assert (remote.state, remote.attributes["contacts"]) == ("on", [HILL])
    advert = states[f"binary_sensor.{PREFIX}_advert_position"]  # Alice's record has no position
    assert (advert.state, advert.attributes["contacts"], advert.attributes["total"]) == (
        "off",
        [],
        0,
    )
    assert states[f"sensor.{PREFIX}_noise_floor"].state == "unknown"
    await fire(
        hass,
        TOPICS.contact_event,
        {"event_type": "hidden", "key": ALICE, "name": "Alice", "type": "chat"},
    )
    assert hass.states.get(f"event.{PREFIX}_contact").attributes["event_type"] == "hidden"
    mqtt.async_publish.reset_mock()
    await hass.services.async_call(
        "button", "press", {"entity_id": f"button.{PREFIX}_show_hidden"}, blocking=True
    )
    (press,) = [c.args[:2] for c in mqtt.async_publish.call_args_list]
    assert press == ("meshcore/radio1/homeassistant/show_hidden", "show")
    assert problems(caplog) == []


# --- the recorder exclusions of the guide ---------------------------------------------------------


def guide_recorders() -> list[dict[str, Any]]:
    """The recorder exclusions of the guide, one per block: the texts, and telemetry."""
    blocks = re.findall(r"```yaml\n(.*?)```", GUIDE.read_text(encoding="utf-8"), re.DOTALL)
    loaded = [yaml.safe_load(b) for b in blocks if b.startswith("recorder:")]
    return [dict(recorder["recorder"]["exclude"]) for recorder in loaded]


def guide_recorder(names: str) -> list[str]:
    """The globs of the block that names `names`."""
    (globs,) = [r["entity_globs"] for r in guide_recorders() if names in r["entity_globs"]]
    return list(globs)


def contact_entity_ids() -> Iterator[str]:
    for entity_id in ALICE_IDS | ALICE_ANSWER_IDS | HILL_IDS:
        yield entity_id
        yield f"{entity_id}_2"  # numbered by Home Assistant (another gateway, the same name)


def excluded_by(globs: list[str], entity_ids: Iterable[str]) -> set[str]:
    return {e for e in entity_ids if any(fnmatch.fnmatch(e, g) for g in globs)}


GATEWAY_IDS = {
    f"event.{PREFIX}_message",
    f"sensor.{PREFIX}_contacts",
    f"event.{PREFIX}_contact",
    f"event.{PREFIX}_telemetry",
    f"sensor.{PREFIX}_telemetry_status",
    f"sensor.{PREFIX}_battery",
}


async def test_the_recorder_exclusions_keep_every_text_out_and_nothing_else(
    hass: HomeAssistant,
    mqtt: Any,
    broker: Broker,
    store: JsonStateFile,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#116: the guide's first block keeps out every entity that holds a message's text: the
    messages received, the steps of those sent, a command's arguments, the history, the messages
    on their way, and the drafts of the targets and of the contacts, as Home Assistant names
    them, also numbered `_2` and for another node ID and contact prefix; and no other entity.
    The lines for the contacts are the last two, which the guide says to change for one's own
    `contact_entity_prefix`."""
    from test_contract import entity_ids, make_config  # noqa: PLC0415

    from meshcore_home_gateway.mqtt.manage_entities import (  # noqa: PLC0415
        manage_payload,
        manage_topic,
    )

    config = make_config("[targets.alerts]\nchannel = 1\n[targets.my-target]\nchannel = 2\n")
    await announce(hass, discovery_payload(config, TOPICS, RADIO))
    await fire(hass, manage_topic(config), manage_payload(config, TOPICS, []))
    await online(hass)
    devices = ContactDevices(
        config, TOPICS, broker, ContactDeviceRecords(store), wall_clock=lambda: NOW
    )
    devices.update(mesh_of(ALICE_NODE, HILL_NODE))
    await broker.deliver(hass)
    texts = {
        f"event.{PREFIX}_message",
        f"event.{PREFIX}_delivery",
        f"event.{PREFIX}_command",
        f"sensor.{PREFIX}_message_history",
        f"sensor.{PREFIX}_pending_messages",
        f"text.{PREFIX}_write_alerts",
        f"text.{PREFIX}_write_my_target",
        "event.mesh_alice_message",
        "text.mesh_alice_write",
    }
    ids = entity_ids(hass)
    assert texts <= ids
    assert f"button.{PREFIX}_write_alerts_send" in ids  # a button holds no text
    globs = guide_recorder("event.mesh_*_message*")
    assert excluded_by(globs, ids) == texts
    numbered = {f"{e}_2" for e in ids}  # equal names of a second gateway
    assert excluded_by(globs, numbered) == {f"{e}_2" for e in texts}

    def second(entity_id: str) -> str:  # node radio2, contact_entity_prefix = "mesh_2"
        return entity_id.replace("_radio1_", "_radio2_").replace(".mesh_", ".mesh_2_")

    assert excluded_by(globs, {second(e) for e in ids}) == {second(e) for e in texts}
    assert [g for g in globs if ".mesh_" in g] == globs[-2:]
    assert encode({"text": "ä"}) == '{"text":"ä"}'.encode()
    assert problems(caplog) == []


def test_the_telemetry_exclusions_keep_the_telemetry_out() -> None:
    """The trackers, Alice's telemetry entities, *Heard* and the gateway's telemetry event, also
    numbered `_2`; the pattern of *Heard* takes *Last heard* too, which the guide says. A contact
    whose name gives such a part of an entity ID (`_ch` and a digit, `_battery`) loses the history
    of its other sensors too, which the guide says."""
    globs = guide_recorder("device_tracker.mesh_*")
    telemetry = {
        "device_tracker.mesh_hilltop",
        "device_tracker.mesh_alice",
        "switch.mesh_alice_telemetry",
        "sensor.mesh_alice_telemetry_state",
        "sensor.mesh_alice_heard",
        "sensor.mesh_alice_last_heard",
        "sensor.mesh_alice_last_position",
        "sensor.mesh_hilltop_last_heard",
        *ALICE_ANSWER_IDS,
    }
    assert excluded_by(globs, contact_entity_ids()) == telemetry | {f"{e}_2" for e in telemetry}
    assert excluded_by(globs, GATEWAY_IDS) == {f"event.{PREFIX}_telemetry"}
    # whether and when a companion's adverts carried its position, never where (the guide)
    assert not excluded_by(globs, {"binary_sensor.mesh_alice_advert_position"})
    for name in ("Team ch2", "Old battery"):
        slug = slugify(name)
        others = {f"sensor.mesh_{slug}_{s}" for s in ("last_heard", "hops", "snr")}
        assert excluded_by(globs, others | {f"event.mesh_{slug}_message"}) == others
