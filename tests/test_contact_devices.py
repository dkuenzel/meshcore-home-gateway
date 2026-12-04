"""Home Assistant devices for the radio's contacts (ADR 0017, docs/home-assistant.md)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from meshcore_home_gateway import i18n
from meshcore_home_gateway.config import Config, parse_config
from meshcore_home_gateway.core import lpp
from meshcore_home_gateway.core.lpp import Named
from meshcore_home_gateway.core.mesh import Heard, Mesh, Node, Readings, Tracked
from meshcore_home_gateway.core.model import InboundMessage, MessageKind, Position
from meshcore_home_gateway.core.telemetry import STATES
from meshcore_home_gateway.mqtt.contact_devices import (
    ACCURACY_KNOWN,
    ADVERT_HEARD,
    ADVERT_POSITION,
    ECHO_S,
    MAX_READING_COMPONENTS,
    POSITION_AVAILABLE,
    READING_ENTITIES,
    TELEMETRY_CURRENT,
    TELEMETRY_STATE,
    TELEMETRY_SWITCH,
    ContactDevices,
    contact_discovery_subscription,
    contact_discovery_topic,
    contact_payload,
    key_from_discovery_topic,
    number_at,
    removal_payload,
    slugify,
)
from meshcore_home_gateway.mqtt.payloads import received_payload
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.protocol.codes import ContactFlag, NodeType
from meshcore_home_gateway.state import SLUG_KEEP_S, ContactDeviceRecords, JsonStateFile
from meshcore_home_gateway.views import contact_document
from tests.radio_emulator import LPP_ALL_READINGS
from tests.test_discovery import SPOKEN, STATE_KEYS, speak, template_keys

ALICE, BOB, HILL, CAROL = "a1" * 32, "b2" * 32, "c3" * 32, "d4" * 32
NOW = 1_800_000_000.0
BASE_CONFIG = (
    '[radio]\ntransport = "tcp"\ntcp_unauthenticated = true\n'
    'host = "h"\n[mqtt]\nhost = "h"\nnode_id = "radio1"\n'
)
CONFIG = parse_config(BASE_CONFIG)
TELEMETRY_ON = parse_config(BASE_CONFIG + "[telemetry]\nenabled = true\n")
TELEMETRY_OFF = parse_config(BASE_CONFIG + "[telemetry]\nenabled = false\n")
TOPICS = Topics(CONFIG.mqtt.base_topic, CONFIG.mqtt.node_id)
GATEWAY = "meshcore_home_gateway_radio1"
DOCUMENT = f"meshcore/radio1/contacts/{ALICE}"
LOGGER = "meshcore_home_gateway.mqtt.contact_devices"


class Recorder:
    def __init__(self) -> None:
        self.published: list[tuple[str, bytes]] = []

    def publish(self, topic: str, payload: bytes, retain: bool = False, qos: int = 1) -> None:
        assert not retain  # discovery documents are never retained (ADR 0010)
        self.published.append((topic, payload))

    def take(self) -> list[tuple[str, Any]]:
        sent = [(t, json.loads(p) if p else None) for t, p in self.published]
        self.published.clear()
        return sent


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


def node(key: str, name: str, node_type: int = NodeType.CHAT, **fields: Any) -> Node:
    return Node(key, name, node_type, **fields)


def mesh_of(*nodes: Node, mesh: Mesh | None = None) -> Mesh:
    mesh = mesh or Mesh()
    mesh.contacts_read(nodes, NOW)
    return mesh


def devices(
    tmp_path: Path,
    limit: int = 50,
    clock: Clock | None = None,
    config: Config = CONFIG,
    **options: Any,
) -> tuple[ContactDevices, Recorder]:
    """A run of the gateway on the state in `tmp_path`; another call is its restart, after the
    stop has written the state (as the bridge does)."""
    config = replace(config, homeassistant=replace(config.homeassistant, contact_devices=limit))
    bus = Recorder()
    store = _RUNNING[tmp_path] = stopped(tmp_path)
    records = ContactDeviceRecords(store)
    return ContactDevices(config, TOPICS, bus, records, wall_clock=clock or Clock(), **options), bus


_RUNNING: dict[Path, JsonStateFile] = {}  # the state file of the last run per directory


def stopped(tmp_path: Path) -> JsonStateFile:
    """The state file as the last run on it left it at its stop."""
    if (store := _RUNNING.pop(tmp_path, None)) is not None:
        assert store.flush()
    return JsonStateFile(tmp_path / "state.json")


def topic(key: str) -> str:
    return contact_discovery_topic(CONFIG, key)


def answered(
    key: str,
    name: str,
    readings: Mapping[str, float] = LPP_ALL_READINGS,
    *,
    battery: float | None = 4.12,
    mcu: float | None = 23.4,
    node_type: int = NodeType.CHAT,
) -> Tracked:
    """A contact with the readings of a telemetry answer."""
    named = Named(battery, mcu, readings)
    return Tracked(node(key, name, node_type), readings=Readings(NOW, named))


# --- the document --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Alice", "alice"),
        ("Jürgen's Handy", "jurgen_s_handy"),
        ("Łódź 2", "lodz_2"),
        ("Groß", "gross"),
        ("  --Bob--  ", "bob"),
        ("🙂", ""),
        ("Ærø", "aero"),
        ("x" * 40, "x" * 32),
        ("a" * 31 + " b", "a" * 31),
    ],
)
def test_slugs_are_valid_entity_id_parts(name: str, slug: str) -> None:
    assert slugify(name) == slug
    assert re.fullmatch(r"([a-z0-9]+(_[a-z0-9]+)*)?", slug)


def test_topics_sit_below_the_gateway_device() -> None:
    assert topic(ALICE) == f"homeassistant/device/{GATEWAY}/contact_{ALICE}/config"
    assert contact_discovery_subscription(CONFIG) == f"homeassistant/device/{GATEWAY}/+/config"
    assert key_from_discovery_topic(CONFIG, topic(ALICE)) == ALICE
    for other in (
        f"homeassistant/device/{GATEWAY}/config",
        topic(ALICE)[:-7] + "/state",
        f"homeassistant/device/{GATEWAY}/contact_{ALICE.upper()}/config",
        f"homeassistant/device/{GATEWAY}/contact_a1/config",
    ):
        assert key_from_discovery_topic(CONFIG, other) is None


def test_a_companion_can_be_messaged_and_sends_messages() -> None:
    tracked = Tracked(node(ALICE, "Alice"))
    document = contact_payload(CONFIG, TOPICS, tracked, "alice")
    cmps = document["cmps"]
    assert set(cmps) == {
        "last_heard",
        "hops",
        "snr",
        "message",
        "send",
        "write",
        "write_send",
        "remove",
        "forget",
        "telemetry",
        "telemetry_state",
        "presence",
        "last_position",
        "advert_position",
        "position",  # unavailable until it has one (ADR 0035)
    }
    assert cmps["send"]["name"] is None  # named like the device
    assert cmps["send"]["command_topic"] == f"meshcore/radio1/contacts/{ALICE}/send"
    assert cmps["message"]["state_topic"] == f"meshcore/radio1/contacts/{ALICE}/received"
    assert cmps["message"]["event_types"] == ["contact"]
    # Home Assistant clears the topic itself on removing a device with a disabled entity
    assert all("enabled_by_default" not in c for c in cmps.values())
    assert "name" not in cmps["snr"]  # Home Assistant names it after its class, translated
    assert {c["default_entity_id"] for c in cmps.values()} == {
        "sensor.mesh_alice_last_heard",
        "sensor.mesh_alice_hops",
        "sensor.mesh_alice_snr",
        "event.mesh_alice_message",
        "notify.mesh_alice",
        "text.mesh_alice_write",
        "button.mesh_alice_write_send",
        "button.mesh_alice_remove",
        "button.mesh_alice_forget",
        "switch.mesh_alice_telemetry",
        "sensor.mesh_alice_telemetry_state",
        "sensor.mesh_alice_heard",
        "sensor.mesh_alice_last_position",
        "binary_sensor.mesh_alice_advert_position",
        "device_tracker.mesh_alice",
    }
    for key, component in cmps.items():
        assert component["unique_id"] == f"{GATEWAY}_contact_{ALICE}_{key}"
    assert document["dev"] == {
        "ids": [f"{GATEWAY}_contact_{ALICE}"],
        "name": "Alice",
        "mf": "MeshCore",
        "mdl": "Companion",
        "sn": ALICE,
        "via_device": GATEWAY,
    }
    assert document["availability"] == [{"topic": "meshcore/radio1/availability"}]


def test_the_remove_button_is_available_only_while_a_request_would_be_taken() -> None:
    """Its availability replaces the device's: the gateway online, the radio connected, the
    contact removable. A document an earlier version retained, or one that is no JSON (an empty
    one clears the topic), reads as offline (home-assistant/tests)."""
    cmps = contact_payload(CONFIG, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    button = cmps["remove"]
    assert (button["p"], button["entity_category"]) == ("button", "config")
    assert button["command_topic"] == f"meshcore/radio1/contacts/{ALICE}/remove"
    assert button["availability_mode"] == "all"
    assert [a["topic"] for a in button["availability"]] == [
        "meshcore/radio1/availability",
        "meshcore/radio1/state",
        f"meshcore/radio1/contacts/{ALICE}",
    ]
    for entry in button["availability"][1:]:
        assert entry["value_template"].startswith("{{ 'online' if value_json is defined and ")
    assert "value_json.removable is true" in button["availability"][2]["value_template"]
    assert "availability" not in cmps["telemetry"]  # the device's
    forget = cmps["forget"]  # ADR 0037: the same request with `forget`, as available
    assert (forget["p"], forget["entity_category"]) == ("button", "config")
    assert forget["command_topic"] == button["command_topic"]
    assert json.loads(forget["payload_press"]) == {"forget": True}
    assert forget["default_entity_id"] == "button.mesh_alice_forget"
    assert (forget["availability"], forget["availability_mode"]) == (
        button["availability"],
        "all",
    )


def test_with_controls_off_remove_and_telemetry_are_unavailable() -> None:
    """SEC-008: `[homeassistant] controls = false` adds an availability that is always offline
    to the remove button and the telemetry switch; ARC-015: `contact_entity_prefix` starts the
    entity IDs, for a second gateway."""
    ha = replace(CONFIG.homeassistant, controls=False, contact_entity_prefix="mesh_2")
    config = replace(CONFIG, homeassistant=ha)
    cmps = contact_payload(config, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    offline = {
        "topic": "meshcore/radio1/homeassistant/off",  # never published: unavailable
        "value_template": "{{ 'offline' }}",
    }
    for button in (cmps["remove"], cmps["forget"]):
        assert button["availability"][-1] == offline
        assert len(button["availability"]) == 4
    switch = cmps["telemetry"]
    assert switch["availability"] == [{"topic": "meshcore/radio1/availability"}, offline]
    assert switch["availability_mode"] == "all"
    assert "availability" not in cmps["send"]  # sending stays
    assert cmps["last_heard"]["default_entity_id"] == "sensor.mesh_2_alice_last_heard"


def test_a_repeater_with_a_position_gets_a_tracker_only() -> None:
    """Only the tracker carries coordinates: the map shows every entity that has them."""
    repeater = node(HILL, "Hilltop", NodeType.REPEATER, position=Position(52.1, 9.2))
    mesh = mesh_of(repeater)
    cmps = contact_payload(CONFIG, TOPICS, mesh.contacts[HILL], "hilltop")["cmps"]
    assert set(cmps) == {"last_heard", "hops", "snr", "position", "remove", "forget"}
    tracker = cmps["position"]
    assert tracker["default_entity_id"] == "device_tracker.mesh_hilltop"
    assert tracker["json_attributes_topic"] == f"meshcore/radio1/contacts/{HILL}"
    assert tracker["availability_mode"] == "all"
    assert tracker["availability"][0] == {"topic": "meshcore/radio1/availability"}
    # an accuracy only where the document has one (telemetry): it widens Home Assistant's zone
    # test, and a document of an earlier version has no such key
    template = tracker["json_attributes_template"]
    assert template.count("'gps_accuracy': value_json.position_accuracy_m") == 1
    assert template.index(ACCURACY_KNOWN) > template.index("'gps_accuracy'")
    others = [c for k, c in cmps.items() if k != "position"]
    assert all("json_attributes_topic" not in c for c in others)
    unnamed = contact_payload(CONFIG, TOPICS, Tracked(node(HILL, "")), "x")
    assert unnamed["dev"]["name"] == HILL[:12]


def test_a_room_server_sends_messages_but_takes_none() -> None:
    cmps = contact_payload(CONFIG, TOPICS, Tracked(node(BOB, "Club", 3)), "club")["cmps"]
    assert "message" in cmps
    assert "send" not in cmps


def test_heard_comes_with_every_companion_and_every_contact_asked() -> None:
    """ADR 0035: an enum of the contact's presence, with `recent` as its attribute, enabled and
    without a category (the household acts on it); unknown for a document before 2.3. A
    repeater, which is never asked, has none; a sensor has one once sensors are asked."""
    cmps = contact_payload(CONFIG, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    heard = cmps["presence"]
    assert (heard["p"], heard["name"], heard["device_class"]) == ("sensor", "Heard", "enum")
    assert heard["options"] == ["heard", "quiet", "long_quiet", "never"]
    assert heard["default_entity_id"] == "sensor.mesh_alice_heard"
    assert heard["unique_id"] == f"{GATEWAY}_contact_{ALICE}_presence"
    assert heard["state_topic"] == heard["json_attributes_topic"] == DOCUMENT
    assert "entity_category" not in heard
    assert "value_json.presence is string" in heard["value_template"]
    assert "value_json.recent is boolean" in heard["json_attributes_template"]
    repeater = contact_payload(CONFIG, TOPICS, Tracked(node(HILL, "Hill", 2)), "hill")
    assert "presence" not in repeater["cmps"]
    asked = parse_config(BASE_CONFIG + '[telemetry]\nask_types = ["chat", "sensor"]\n')
    sensor = Tracked(node(HILL, "Shed", NodeType.SENSOR))
    assert "presence" in contact_payload(asked, TOPICS, sensor, "shed")["cmps"]
    assert "presence" in contact_payload(CONFIG, TOPICS, sensor, "shed", ["presence"])["cmps"]


def test_every_template_reads_a_key_of_its_document() -> None:
    """Also each reading: `readings.<key>`."""
    mesh = mesh_of(node(ALICE, "Alice", position=Position(52.1, 9.2)))
    readings = Readings(NOW, Named(4.12, 23.4, LPP_ALL_READINGS))
    mesh.contact_answered(ALICE, NOW, Position(52.2, 9.3), 120.0, readings)
    tracked = mesh.contacts[ALICE]
    cmps = contact_payload(CONFIG, TOPICS, tracked, "alice")["cmps"]
    contact = contact_document(tracked, telemetry_state="answering")
    documents = {
        TOPICS.contact(ALICE): set(contact) | {f"readings.{key}" for key in contact["readings"]},
        TOPICS.contact_received(ALICE): set(_received()),
        TOPICS.state: STATE_KEYS,
        TOPICS.contact_draft(ALICE): {"text"},  # the draft the gateway holds (drafts.py)
    }
    assert len(cmps) == 17 + len(LPP_ALL_READINGS)  # every component a contact can have
    for component in cmps.values():
        templates = [
            component.get("value_template", ""),
            component.get("json_attributes_template", ""),
            *(a.get("value_template", "") for a in component.get("availability", [])),
        ]
        read = {k for t in templates for k in template_keys(t) | _inner_keys(t)}
        sources = {component.get("state_topic"), component.get("json_attributes_topic")}
        sources |= {a["topic"] for a in component.get("availability", [])}
        known = set().union(*(documents.get(s, set()) for s in sources))
        assert read <= known, component["unique_id"]


def test_every_template_reads_the_document_only_when_it_is_json() -> None:
    """The empty message that clears a contact's document can reach Home Assistant before the
    removal of its device took effect; a template that reads `value_json` without asking whether
    it is defined then logs an error (home-assistant/tests/test_telemetry.py)."""
    mesh = mesh_of(node(ALICE, "Alice", position=Position(52.1, 9.2)))
    readings = Readings(NOW, Named(4.12, 23.4, LPP_ALL_READINGS))
    mesh.contact_answered(ALICE, NOW, Position(52.2, 9.3), 120.0, readings)
    cmps = contact_payload(CONFIG, TOPICS, mesh.contacts[ALICE], "alice")["cmps"]
    for key, component in cmps.items():
        templates = [
            (component.get("state_topic"), component.get("value_template", "")),
            (component.get("json_attributes_topic"), component.get("json_attributes_template", "")),
            *((a["topic"], a.get("value_template", "")) for a in component.get("availability", [])),
        ]
        for topic, template in templates:
            if topic == DOCUMENT and "value_json" in template:
                assert "value_json is defined" in template, (key, template)
    assert cmps["last_heard"]["value_template"] == (
        "{{ value_json.heard_at if value_json is defined else None }}"
    )
    assert cmps["hops"]["value_template"] == number_at("hops")
    assert cmps["snr"]["value_template"] == number_at("snr_db")


def _inner_keys(template: str) -> set[str]:
    """The keys inside an object that a template reads, as `<key>.<inner key>`."""
    found = re.findall(r"value_json\.(\w+)\.(\w+)", template)
    return {f"{outer}.{inner}" for outer, inner in found}


def _received() -> dict[str, Any]:
    message = InboundMessage(MessageKind.CONTACT, "hi", int(NOW), NOW, sender_prefix=ALICE[:12])
    return received_payload(message, None, None)


# --- telemetry (ADR 0018) ------------------------------------------------------------------------


@pytest.mark.parametrize("config", [TELEMETRY_ON, TELEMETRY_OFF], ids=["on", "off"])
def test_a_companion_gets_the_telemetry_switch_and_state_at_once(config: Config) -> None:
    """Also with telemetry off, so a companion can be excluded before it is asked. The request
    needs no radio: both share the device's availability."""
    cmps = contact_payload(config, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    assert cmps["telemetry"] == {
        "p": "switch",
        "unique_id": f"{GATEWAY}_contact_{ALICE}_telemetry",
        "default_entity_id": "switch.mesh_alice_telemetry",
        "name": "Telemetry",
        "entity_category": "config",
        "command_topic": f"{DOCUMENT}/telemetry",
        "payload_on": "on",
        "payload_off": "off",
        "state_topic": DOCUMENT,
        "value_template": TELEMETRY_SWITCH,
    }
    assert cmps["telemetry_state"] == {
        "p": "sensor",
        "unique_id": f"{GATEWAY}_contact_{ALICE}_telemetry_state",
        "default_entity_id": "sensor.mesh_alice_telemetry_state",
        "name": "Telemetry state",
        "device_class": "enum",
        "options": list(STATES),
        "state_topic": DOCUMENT,
        "value_template": TELEMETRY_STATE,
    }


@pytest.mark.parametrize("config", [TELEMETRY_ON, TELEMETRY_OFF], ids=["on", "off"])
def test_every_companion_shows_whether_its_adverts_carry_its_position(config: Config) -> None:
    """At once: its document has a value from the first table read, also before the gateway
    checked an advert, and the check runs with telemetry off too (ADR 0025). No
    entity category: a trigger aimed at the device skips entities that have one."""
    cmps = contact_payload(config, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    assert cmps["advert_position"] == {
        "p": "binary_sensor",
        "unique_id": f"{GATEWAY}_contact_{ALICE}_advert_position",
        "default_entity_id": "binary_sensor.mesh_alice_advert_position",
        "name": "Position in adverts",
        "device_class": "problem",
        "state_topic": DOCUMENT,
        "value_template": ADVERT_POSITION,
        # when the advert with the position was heard, so a warning can say its age (ADR 0035)
        "json_attributes_topic": DOCUMENT,
        "json_attributes_template": ADVERT_HEARD,
    }


def test_position_in_adverts_reads_the_check_and_knows_no_value_without_one() -> None:
    """On, off, or unknown: for a document of 1.1.0a2 without the key, for `null` (no
    companion any more) and for the empty message that clears the document; `is boolean` logs
    nothing in Home Assistant (home-assistant/tests/test_adverts.py). No coordinates."""
    assert ADVERT_POSITION == (
        "{{ ('ON' if value_json.advert_carries_position else 'OFF') if value_json is defined "
        "and value_json.advert_carries_position is boolean else None }}"
    )
    assert template_keys(ADVERT_POSITION) == {"advert_carries_position"}


def test_the_last_known_position_shows_once_nobody_confirms_it() -> None:
    """ADR 0035: a timestamp of the last report while the position is ageing or last known,
    with the coordinates only while last known, when the tracker is unavailable: at most one
    entity of a contact carries them. Every companion has it from the start; a repeater, whose
    site is fixed, has none. The tracker follows the position state; a document before 2.3 keeps
    the rule of 2.2."""
    cmps = contact_payload(CONFIG, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    last = cmps["last_position"]
    assert (last["p"], last["name"], last["device_class"]) == (
        "sensor",
        "Last known position",
        "timestamp",
    )
    assert (last["icon"], last["default_entity_id"]) == (
        "mdi:map-clock-outline",
        "sensor.mesh_alice_last_position",
    )
    assert last["state_topic"] == last["json_attributes_topic"] == DOCUMENT
    assert "entity_category" not in last
    assert "value_json.position_state in ['ageing', 'last_known']" in last["value_template"]
    attributes = last["json_attributes_template"]
    assert "value_json.position_state == 'last_known'" in attributes
    assert template_keys(last["value_template"]) == {"position_state", "position_reported_at"}
    assert {"latitude", "longitude", "position_source"} <= template_keys(attributes)
    repeater = node(HILL, "Hilltop", NodeType.REPEATER, position=Position(52.1, 9.2))
    assert "last_position" not in contact_payload(CONFIG, TOPICS, Tracked(repeater), "hill")["cmps"]
    assert "value_json.position_state in ['current', 'ageing', 'fixed']" in POSITION_AVAILABLE
    assert "if value_json.position_state is defined else" in POSITION_AVAILABLE
    assert "value_json.advert_heard_at is string" in ADVERT_HEARD


@pytest.mark.parametrize("node_type", [NodeType.REPEATER, NodeType.ROOM_SERVER, NodeType.SENSOR])
def test_only_companions_are_asked_so_only_they_get_telemetry_entities(node_type: int) -> None:
    tracked = answered(HILL, "Hilltop", node_type=node_type)  # readings it cannot have had
    cmps = contact_payload(CONFIG, TOPICS, tracked, "hilltop")["cmps"]
    assert set(cmps) <= {"last_heard", "hops", "snr", "message", "remove", "forget"}


def test_with_sensors_asked_a_sensor_gets_the_telemetry_entities_and_its_readings() -> None:
    """EXT-005: `ask_types = ["chat", "sensor"]` asks the household's sensors as it asks
    companions. The position in adverts stays the companions' (a sensor shares its position by
    design), and a repeater is still never asked."""
    config = parse_config(BASE_CONFIG + '[telemetry]\nask_types = ["chat", "sensor"]\n')
    cmps = contact_payload(
        config, TOPICS, answered(HILL, "Shed", node_type=NodeType.SENSOR), "shed"
    )
    assert {"telemetry", "telemetry_state", "battery", "mcu_temperature"} <= set(cmps["cmps"])
    assert cmps["cmps"]["telemetry"]["default_entity_id"] == "switch.mesh_shed_telemetry"
    assert {"advert_position", "send"}.isdisjoint(cmps["cmps"])
    repeater = answered(HILL, "Hilltop", node_type=NodeType.REPEATER)
    assert "telemetry" not in contact_payload(config, TOPICS, repeater, "hilltop")["cmps"]
    only_sensors = parse_config(BASE_CONFIG + '[telemetry]\nask_types = ["sensor"]\n')
    companion = contact_payload(only_sensors, TOPICS, answered(ALICE, "Alice"), "alice")["cmps"]
    assert {"telemetry", "telemetry_state", "battery"}.isdisjoint(companion)
    assert "advert_position" in companion  # adverts are checked also when it is not asked


def test_the_readings_get_their_sensors_with_their_data() -> None:
    """Battery, MCU temperature and each reading with its class, unit and precision; all of
    them unavailable while the answers are not current."""
    cmps = contact_payload(CONFIG, TOPICS, answered(ALICE, "Alice"), "alice")["cmps"]
    availability = {
        "availability": [
            {"topic": "meshcore/radio1/availability"},
            {"topic": DOCUMENT, "value_template": TELEMETRY_CURRENT},
        ],
        "availability_mode": "all",
    }
    assert cmps["battery"] == {
        "p": "sensor",
        "unique_id": f"{GATEWAY}_contact_{ALICE}_battery",
        "default_entity_id": "sensor.mesh_alice_battery",
        "name": "Battery",
        "device_class": "voltage",
        "unit_of_measurement": "V",
        "state_class": "measurement",
        "suggested_display_precision": 2,
        "state_topic": DOCUMENT,
        "value_template": number_at("battery_v"),
        **availability,
    }
    assert cmps["mcu_temperature"] == {
        "p": "sensor",
        "unique_id": f"{GATEWAY}_contact_{ALICE}_mcu_temperature",
        "default_entity_id": "sensor.mesh_alice_mcu_temperature",
        "name": "MCU temperature",
        "device_class": "temperature",
        "unit_of_measurement": "°C",
        "state_class": "measurement",
        "suggested_display_precision": 1,
        "entity_category": "diagnostic",
        "state_topic": DOCUMENT,
        "value_template": number_at("mcu_temperature_c"),
        **availability,
    }
    readings = [name for name in cmps if name.startswith("ch")]
    assert readings == [lpp.component_of(key) for key in LPP_ALL_READINGS]  # the answer's order
    for key in LPP_ALL_READINGS:
        component = lpp.component_of(key)
        assert component is not None
        parsed = lpp.parse_component(component)
        assert parsed is not None
        entity = READING_ENTITIES[parsed[1]]
        expected = {
            "p": "sensor",
            "unique_id": f"{GATEWAY}_contact_{ALICE}_{component}",
            "default_entity_id": f"sensor.mesh_alice_{component}",
            "name": cmps[component]["name"],
            "device_class": entity.device_class,
            "unit_of_measurement": entity.unit,
            "state_class": "measurement",
            "suggested_display_precision": entity.precision,
            "state_topic": DOCUMENT,
            "value_template": number_at("readings", key),
            **availability,
        }
        assert cmps[component] == {k: v for k, v in expected.items() if v is not None}
    names = {
        k: cmps[k]["name"]
        for k in ("ch1_temperature", "ch2_temperature_2", "ch2_barometric_pressure", "ch2_altitude")
    }
    assert names == {
        "ch1_temperature": "Temperature 1",
        "ch2_temperature_2": "Temperature 2 (2)",
        "ch2_barometric_pressure": "Pressure 2",
        "ch2_altitude": "Altitude 2",
    }
    # no class and no unit, also no null: lux on most boards, 0-100 on the T1000-E
    assert not {"device_class", "unit_of_measurement"} & set(cmps["ch1_luminosity"])


def test_each_value_gets_its_sensor_only_with_its_data() -> None:
    plain = contact_payload(CONFIG, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    assert not {"battery", "mcu_temperature"} & set(plain)
    assert not any(name.startswith("ch") for name in plain)
    mcu_only = answered(ALICE, "Alice", readings={}, battery=None)
    assert {"battery", "mcu_temperature"} & set(
        contact_payload(CONFIG, TOPICS, mcu_only, "alice")["cmps"]
    ) == {"mcu_temperature"}
    battery_only = answered(ALICE, "Alice", readings={}, mcu=None)
    assert {"battery", "mcu_temperature"} & set(
        contact_payload(CONFIG, TOPICS, battery_only, "alice")["cmps"]
    ) == {"battery"}


@pytest.mark.parametrize("language", SPOKEN)
def test_data_stays_data_in_every_language(language: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A contact's name, the start of its key and the type of a node this version does not know
    are data; the models and reading types are names (ADR 0019)."""
    speak(language, monkeypatch)
    config = replace(CONFIG, homeassistant=replace(CONFIG.homeassistant, language=language))
    ha_name = i18n.translator(language).ha_name
    for node_type, model in (
        (NodeType.CHAT, ha_name("Companion")),
        (NodeType.SENSOR, ha_name("Sensor")),
        (NodeType.NONE, "type_0"),
        (7, "type_7"),
    ):
        tracked = Tracked(node(ALICE, "Jürgen's Handy", node_type))
        device = contact_payload(config, TOPICS, tracked, "alice")["dev"]
        assert (device["name"], device["mdl"]) == ("Jürgen's Handy", model)
    unnamed = contact_payload(config, TOPICS, Tracked(node(ALICE, "")), "alice")["dev"]
    assert unnamed["name"] == ALICE[:12]
    assert removal_payload(config, TOPICS, ALICE, {"send": "notify"})["dev"]["name"] == ALICE[:12]
    cmps = contact_payload(config, TOPICS, answered(ALICE, "Alice"), "alice")["cmps"]
    assert cmps["ch2_temperature_2"]["name"] == f"{ha_name('Temperature')} 2 (2)"
    assert cmps["ch1_luminosity"]["name"] == f"{ha_name('Luminosity')} 1"


def test_the_reading_entities_are_those_of_the_published_types() -> None:
    entities = {
        lpp_type: (entity.name, entity.device_class, entity.unit, entity.precision)
        for lpp_type, entity in READING_ENTITIES.items()
    }
    assert entities == {
        116: ("Voltage", "voltage", "V", 2),
        117: ("Current", "current", "A", 3),
        128: ("Power", "power", "W", 0),
        103: ("Temperature", "temperature", "°C", 1),
        104: ("Humidity", "humidity", "%", 1),
        115: ("Pressure", "atmospheric_pressure", "hPa", 1),
        121: ("Altitude", "distance", "m", 0),
        101: ("Luminosity", None, None, 0),
        100: ("Generic", None, None, 0),
        2: ("Analog input", None, None, 2),
        120: ("Percentage", None, "%", 0),
        118: ("Frequency", "frequency", "Hz", 0),
        130: ("Distance", "distance", "m", 3),
    }
    assert set(READING_ENTITIES) == set(lpp.UNITS)


def test_at_most_16_reading_sensors_those_announced_first() -> None:
    """Channels that shift at a boot must not fill the entity registry."""
    many = {f"ch{channel}_temperature_c": 20.0 for channel in range(1, 19)}
    tracked = answered(ALICE, "Alice", readings=many)
    cmps = contact_payload(CONFIG, TOPICS, tracked, "alice")["cmps"]
    assert [n for n in cmps if n.startswith("ch")] == [f"ch{c}_temperature" for c in range(1, 17)]
    assert MAX_READING_COMPONENTS == 16
    kept = ["ch18_temperature", "ch17_temperature"]
    cmps = contact_payload(CONFIG, TOPICS, tracked, "alice", keep=kept)["cmps"]
    assert [n for n in cmps if n.startswith("ch")] == [
        *kept,
        *(f"ch{c}_temperature" for c in range(1, 15)),
    ]


def test_kept_components_are_announced_as_before_without_data() -> None:
    """Rebuilt from their names; a name this version cannot read is left out."""
    full = contact_payload(CONFIG, TOPICS, answered(ALICE, "Alice"), "alice")["cmps"]
    keep = [*full, "ch2_gps", "ch2_temperature_1", "ch0_voltage", "weather"]
    bare = contact_payload(CONFIG, TOPICS, Tracked(node(ALICE, "Alice")), "alice", keep=keep)
    assert list(bare["cmps"].items()) == list(full.items())


def test_the_tracker_is_available_while_its_position_is_current() -> None:
    mesh = mesh_of(node(ALICE, "Alice", position=Position(52.1, 9.2)))
    tracker = contact_payload(CONFIG, TOPICS, mesh.contacts[ALICE], "alice")["cmps"]["position"]
    assert tracker["availability"] == [
        {"topic": "meshcore/radio1/availability"},
        {"topic": DOCUMENT, "value_template": POSITION_AVAILABLE},
    ]
    assert "value_json.position_current is not false" in POSITION_AVAILABLE


def test_every_companion_has_its_tracker_from_the_start() -> None:
    """ADR 0035 (#169, step 1): a companion, and a contact of a type the gateway asks, gets its
    tracker with its device, unavailable while it has no position (its document has no
    `position_state` then); a repeater gets one with its first position."""
    sensors = replace(CONFIG.telemetry, ask_types=frozenset({"chat", "sensor"}))
    config = replace(CONFIG, telemetry=sensors)
    for tracked in (Tracked(node(ALICE, "Alice")), Tracked(node(BOB, "Weather", NodeType.SENSOR))):
        cmps = contact_payload(config, TOPICS, tracked, "x")["cmps"]
        assert cmps["position"]["p"] == "device_tracker"
    hill = Tracked(node(BOB, "Hill", NodeType.REPEATER))
    assert "position" not in contact_payload(CONFIG, TOPICS, hill, "hill")["cmps"]
    placed = mesh_of(node(BOB, "Hill", NodeType.REPEATER, position=Position(52.1, 9.2)))
    assert "position" in contact_payload(CONFIG, TOPICS, placed.contacts[BOB], "hill")["cmps"]


def test_templates_of_keys_newer_than_the_documents_log_nothing() -> None:
    """A document an earlier version retained lacks them, and the empty message that clears a
    document is no JSON: `is defined`, `is false`, `is number` log nothing in Home Assistant."""
    assert number_at("battery_v") == (
        "{{ value_json.battery_v if value_json is defined and value_json.battery_v is number "
        "else None }}"
    )
    assert number_at("readings", "ch2_temperature_c") == (
        "{{ value_json.readings.ch2_temperature_c if value_json is defined and "
        "value_json.readings is defined and value_json.readings.ch2_temperature_c is number "
        "else None }}"
    )
    for template in (
        TELEMETRY_CURRENT,
        POSITION_AVAILABLE,
        TELEMETRY_STATE,
        TELEMETRY_SWITCH,
        ADVERT_POSITION,
    ):
        assert template.count("value_json is defined and ") == 1
    assert "telemetry_current is false" in TELEMETRY_CURRENT  # online for an older document
    assert "telemetry_excluded is true" in TELEMETRY_SWITCH  # on: it excluded nobody
    assert "telemetry_state is string" in TELEMETRY_STATE


def test_a_removed_contact_takes_its_telemetry_entities() -> None:
    components = {
        "telemetry": "switch",
        "telemetry_state": "sensor",
        "battery": "sensor",
        "ch2_temperature": "sensor",
    }
    stand_ins = removal_payload(CONFIG, TOPICS, ALICE, components)["cmps"]
    assert set(stand_ins) == set(components)
    assert stand_ins["telemetry"]["command_topic"] == "meshcore/radio1/removed"


def test_the_sensors_come_with_the_first_answer_and_stay(tmp_path: Path) -> None:
    """Never removed alone, also when the contact is excluded and its values are forgotten."""
    contacts, bus = devices(tmp_path)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    ((_, first),) = bus.take()
    assert {"telemetry", "telemetry_state"} <= set(first["cmps"])
    assert "battery" not in first["cmps"]
    readings = Readings(NOW, Named(4.12, 23.4, {"ch2_temperature_c": 21.3}))
    mesh.contact_answered(ALICE, NOW, None, None, readings)
    contacts.update(mesh)  # the observer: a new value's component
    ((_, second),) = bus.take()
    assert {"battery", "mcu_temperature", "ch2_temperature"} <= set(second["cmps"])
    assert mesh.forget_telemetry(ALICE, NOW)
    contacts.update(mesh)
    assert bus.take() == []  # announced as before


def test_a_reading_beyond_the_limit_is_logged_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, LOGGER)
    contacts, _ = devices(tmp_path)
    mesh = mesh_of(node(ALICE, "Alice"))
    many = {f"ch{channel}_temperature_c": 20.0 for channel in range(1, 19)}
    mesh.contact_answered(ALICE, NOW, None, None, Readings(NOW, Named(None, None, many)))
    contacts.update(mesh)
    contacts.announce_all()
    contacts.update(mesh)
    beyond = [r.getMessage() for r in caplog.records if "readings" in r.getMessage()]
    assert beyond == [
        f"Home Assistant: contact {ALICE[:12]} sends more than 16 readings: "
        f"{key} only in its document"
        for key in ("ch17_temperature_c", "ch18_temperature_c")
    ]
    caplog.clear()
    repeater, _ = devices(tmp_path / "again")
    mesh = mesh_of(node(ALICE, "Alice", NodeType.REPEATER), mesh=mesh)  # flashed: never asked
    repeater.update(mesh)
    assert "readings" not in caplog.text
    sensors = parse_config(BASE_CONFIG + '[telemetry]\nask_types = ["chat", "sensor"]\n')
    sensor, _ = devices(tmp_path / "sensor", config=sensors)
    mesh = mesh_of(node(ALICE, "Shed", NodeType.SENSOR), mesh=mesh)  # EXT-005: asked
    mesh.contact_answered(ALICE, NOW, None, None, Readings(NOW, Named(None, None, many)))
    sensor.update(mesh)
    assert "ch17_temperature_c only in its document" in caplog.text


def test_contacts_without_a_device_are_still_asked_unless_excluded(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Hiding or the device limit is no exclusion: the log says how to exclude one."""
    caplog.set_level(logging.INFO, LOGGER)
    for config in (TELEMETRY_ON, TELEMETRY_OFF):
        caplog.clear()
        contacts, _ = devices(tmp_path / str(config.telemetry.enabled), limit=1, config=config)
        contacts.update(mesh_of(node(ALICE, "Alice"), node(BOB, "Bob", NodeType.REPEATER)))
        contacts.discovery_message(topic(ALICE), b"", retained=False)  # the user deleted it
        hint = "contacts telemetry KEY off"
        lines = [r.getMessage() for r in caplog.records]
        without = next(line for line in lines if "without a device" in line)
        deleted = next(line for line in lines if "deleted by the user" in line)
        assert (hint in without, hint in deleted) == (config.telemetry.enabled,) * 2


def test_a_deleted_contact_without_the_switch_gets_no_hint(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, LOGGER)
    contacts, _ = devices(tmp_path, config=TELEMETRY_ON)
    contacts.update(mesh_of(node(HILL, "Hilltop", NodeType.REPEATER)))
    contacts.discovery_message(topic(HILL), b"", retained=False)
    assert "deleted by the user, hidden there" in caplog.text
    assert "telemetry" not in caplog.text


# --- announcing and removing ---------------------------------------------------------------------


def test_a_contact_gets_its_device_once(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    ((sent_topic, document),) = bus.take()
    assert sent_topic == topic(ALICE)
    assert document["dev"]["name"] == "Alice"
    contacts.update(mesh)
    assert bus.take() == []  # unchanged


def test_a_renamed_contact_keeps_its_entity_ids(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    contacts.update(mesh_of(node(ALICE, "Alice")))
    bus.take()
    contacts.update(mesh_of(node(ALICE, "Alice phone")))
    ((_, document),) = bus.take()
    assert document["dev"]["name"] == "Alice phone"
    assert document["cmps"]["send"]["default_entity_id"] == "notify.mesh_alice"


def test_a_removed_contact_loses_its_device(tmp_path: Path) -> None:
    """Placeholders first: they bind what Home Assistant kept from before its start. They are
    enabled: removing a disabled entity makes Home Assistant clear the device's topic itself."""
    contacts, bus = devices(tmp_path)
    mesh = mesh_of(node(ALICE, "Alice"), node(BOB, "Bob"))
    contacts.update(mesh)
    bus.take()
    contacts.update(mesh_of(node(BOB, "Bob"), mesh=mesh))
    (bind_topic, bind), (empty_topic, empty) = bus.take()
    assert bind_topic == empty_topic == topic(ALICE)
    assert empty is None
    assert set(bind["cmps"]) == {
        "last_heard",
        "hops",
        "snr",
        "message",
        "send",
        "write",
        "write_send",
        "remove",
        "forget",
        "telemetry",
        "telemetry_state",
        "presence",
        "last_position",
        "advert_position",
        "position",  # unavailable until it has one (ADR 0035)
    }
    assert all("enabled_by_default" not in c for c in bind["cmps"].values())
    assert bind["cmps"]["send"]["unique_id"] == f"{GATEWAY}_contact_{ALICE}_send"
    switch = bind["cmps"]["telemetry"]
    assert (switch["p"], switch["command_topic"]) == ("switch", "meshcore/radio1/removed")


def test_a_removal_is_sent_again_after_home_assistant_starts_then_done(tmp_path: Path) -> None:
    """Not known to run (no birth message seen since the connect): the removal waits for its
    start, is sent once more then, and is done."""
    contacts, bus = devices(tmp_path)
    mesh = mesh_of(node(ALICE, "Alice"), node(BOB, "Bob"))
    contacts.update(mesh)
    contacts.update(mesh_of(node(BOB, "Bob"), mesh=mesh))
    bus.take()
    contacts.announce_all()  # the broker connected: Home Assistant's state is not known
    assert [t for t, _ in bus.take()] == [topic(BOB)]
    contacts.announce_all(birth=True)
    sent = bus.take()
    assert [t for t, _ in sent] == [topic(ALICE), topic(ALICE), topic(BOB)]
    assert sent[1][1] is None
    contacts.announce_all(birth=True)
    assert [t for t, _ in bus.take()] == [topic(BOB)]  # done


def test_a_removal_while_home_assistant_runs_is_not_repeated(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    contacts.announce_all(birth=True)
    mesh = mesh_of(node(ALICE, "Alice"), node(BOB, "Bob"))
    contacts.update(mesh)
    contacts.update(mesh_of(node(BOB, "Bob"), mesh=mesh))
    bus.take()
    contacts.announce_all(birth=True)
    assert [t for t, _ in bus.take()] == [topic(BOB)]
    contacts.ha_offline()  # stopped: a removal now waits for its next start
    contacts.update(mesh_of(mesh=mesh))
    bus.take()
    contacts.announce_all(birth=True)
    assert [t for t, d in bus.take()] == [topic(BOB), topic(BOB)]


def test_removals_and_slugs_survive_a_restart(tmp_path: Path) -> None:
    first, _ = devices(tmp_path)
    first.update(mesh_of(node(ALICE, "Alice"), node(BOB, "Bob")))
    first.update(mesh_of(node(ALICE, "Alice renamed"), node(BOB, "Bob")))
    second, bus = devices(tmp_path)  # Bob was removed while the gateway was stopped
    second.update(mesh_of(node(ALICE, "Alice renamed")))
    sent = bus.take()
    assert [t for t, _ in sent] == [topic(BOB), topic(BOB), topic(ALICE)]
    assert sent[2][1]["cmps"]["send"]["default_entity_id"] == "notify.mesh_alice"
    third, bus = devices(tmp_path)
    third.announce_all(birth=True)  # before the first table read: only the pending removal
    assert [t for t, _ in bus.take()] == [topic(BOB), topic(BOB)]


def test_a_contact_that_returns_keeps_its_entity_ids(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    contacts.update(mesh_of(mesh=mesh))
    restarted, bus = devices(tmp_path)
    restarted.update(mesh_of(node(ALICE, "Alice phone"), node(BOB, "Alice")))
    ids = {d["dev"]["name"]: d["cmps"]["send"]["default_entity_id"] for _, d in bus.take() if d}
    assert ids == {"Alice phone": "notify.mesh_alice", "Alice": f"notify.mesh_alice_{BOB[:4]}"}


def test_a_contact_gone_for_months_is_named_anew(tmp_path: Path) -> None:
    """CODE-003: a slug stays SLUG_KEEP_S after its contact left the table, then it goes."""
    clock = Clock()
    contacts, bus = devices(tmp_path, clock=clock)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    contacts.update(mesh_of(mesh=mesh))  # Alice left
    clock.now += SLUG_KEEP_S
    contacts.update(mesh_of(mesh=mesh))
    bus.take()
    contacts.update(mesh_of(node(ALICE, "Alice phone"), mesh=mesh))
    ((_, document),) = [(t, d) for t, d in bus.take() if t == topic(ALICE) and d]
    assert document["cmps"]["send"]["default_entity_id"] == "notify.mesh_alice_phone"


def test_a_pending_removal_ends_after_a_month(tmp_path: Path) -> None:
    clock = Clock()
    contacts, bus = devices(tmp_path, clock=clock)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    contacts.update(mesh_of(mesh=mesh))
    clock.now += 31 * 86_400
    contacts.update(mesh)  # still gone
    bus.take()
    contacts.announce_all(birth=True)
    assert bus.take() == []


def test_equal_names_get_distinct_slugs(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    contacts.update(mesh_of(node(ALICE, "Alice"), node(BOB, "alice")))
    ids = {d["cmps"]["send"]["default_entity_id"] for _, d in bus.take()}
    assert ids == {"notify.mesh_alice", f"notify.mesh_alice_{BOB[:4]}"}


def test_a_slug_another_contact_already_has_is_never_given_twice(tmp_path: Path) -> None:
    """A node chooses its own name, so it can take the slug a later contact of the same name
    would get with its key's first digits; two keys can also share their first digits. The
    later contact then gets the next four digits of its key that no other slug has, and every
    contact keeps a slug and entity IDs of its own."""
    later, twin = "1234abcd" + "0" * 56, "1234ef56" + "0" * 56
    first = [node(ALICE, "Alice"), node(CAROL, "alice 1234")]
    contacts, bus = devices(tmp_path)
    contacts.update(mesh_of(*first))
    bus.take()
    contacts.update(mesh_of(*first, node(later, "alice")))
    contacts.update(mesh_of(*first, node(later, "alice"), node(twin, "ALICE")))
    ids = {
        key_from_discovery_topic(CONFIG, t): d["cmps"]["send"]["default_entity_id"]
        for t, d in bus.take()
    }
    assert ids[later] == "notify.mesh_alice_abcd"
    assert ids[twin] == "notify.mesh_alice_ef56"


def test_a_device_name_another_device_has_gets_the_key_digits(tmp_path: Path) -> None:
    """SEC-007: the contact whose device came first keeps its name; a later one of the same name
    (as a person reads it: case, look-alike letters) and one named like the gateway's device get
    their key's first 8 digits. Once the first leaves, the other gets its plain name."""
    contacts, bus = devices(tmp_path)
    contacts.update(mesh_of(node(ALICE, "Alice")))
    bus.take()
    mesh = mesh_of(node(ALICE, "Alice"), node(BOB, "\u0410LICE"), node(CAROL, "MeshCore radio"))
    contacts.update(mesh)
    names = {key_from_discovery_topic(CONFIG, t): d["dev"]["name"] for t, d in bus.take()}
    assert names == {BOB: f"\u0410LICE ({BOB[:8]})", CAROL: f"MeshCore radio ({CAROL[:8]})"}
    contacts.update(mesh_of(node(BOB, "\u0410LICE"), node(CAROL, "MeshCore radio"), mesh=Mesh()))
    (renamed,) = [d for t, d in bus.take() if t == topic(BOB)]
    assert renamed["dev"]["name"] == "\u0410LICE"


def test_a_name_that_reorders_or_imitates_another_gets_the_key_digits(tmp_path: Path) -> None:
    """SEC-007, ADR 0034 (#179 SEC-2): with `clean_received = false` a name keeps a direction
    override, and a screen may show its letters in another order than they compare (U+202E and
    `ecilA` read as `Alice`): such a name counts as taken whatever its letters, also with no Alice
    beside it. Digits for letters and a capital I for an l read as the names they imitate."""
    reordered = "\u202eecilA"
    contacts, bus = devices(tmp_path)
    contacts.update(mesh_of(node(CAROL, reordered)))
    ((_, alone),) = bus.take()
    assert alone["dev"]["name"] == f"{reordered} ({CAROL[:8]})"
    household = [node(ALICE, "Alice"), node(BOB, "Bob")]
    contacts.update(mesh_of(*household))
    bus.take()
    imitations = {"e5" * 32: "AIice", "f6" * 32: "A1ice", "07" * 32: "B0b"}
    contacts.update(mesh_of(*household, *(node(k, n) for k, n in imitations.items())))
    names = {key_from_discovery_topic(CONFIG, t): d["dev"]["name"] for t, d in bus.take()}
    assert names == {k: f"{n} ({k[:8]})" for k, n in imitations.items()}


@pytest.mark.parametrize(
    "name",
    ["", " ", "\u200b", "\u200b\u200d", "\u00ad", "\u3164", "\u2800", "\x07"],
    ids=["empty", "space", "zwsp", "zwsp-zwj", "soft-hyphen", "hangul-filler", "braille", "bel"],
)
def test_a_device_whose_name_shows_nothing_is_named_by_its_key(tmp_path: Path, name: str) -> None:
    """#137: a name that is empty, made only of invisible characters, or drawn as nothing
    (#89: a Hangul filler, the braille blank) would give a device that reads as no name in Home
    Assistant's lists: the device is named by its key's first 12 digits, also when a contact
    before it had the same name (SEC-007)."""
    contacts, bus = devices(tmp_path)
    contacts.update(mesh_of(node(ALICE, name)))
    ((_, alice),) = bus.take()
    assert alice["dev"]["name"] == ALICE[:12]
    contacts.update(mesh_of(node(ALICE, name), node(BOB, name)))
    names = {key_from_discovery_topic(CONFIG, t): d["dev"]["name"] for t, d in bus.take()}
    assert names == {BOB: BOB[:12]}


def test_a_name_without_letters_uses_the_key(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    contacts.update(mesh_of(node(ALICE, "🙂")))
    ((_, document),) = bus.take()
    assert document["cmps"]["send"]["default_entity_id"] == f"notify.mesh_{ALICE[:8]}"


def test_a_position_adds_the_tracker(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    mesh = mesh_of(node(HILL, "Hilltop", NodeType.REPEATER))
    contacts.update(mesh)
    assert "position" not in bus.take()[0][1]["cmps"]
    positioned = node(HILL, "Hilltop", NodeType.REPEATER, position=Position(52.1, 9.2))
    contacts.update(mesh_of(positioned, mesh=mesh))
    assert "position" in bus.take()[0][1]["cmps"]


def test_a_component_stays_when_its_data_goes(tmp_path: Path) -> None:
    """Never removed alone: Home Assistant would clear the whole device for a disabled one, and
    the gateway would take that for a deletion by the user."""
    contacts, bus = devices(tmp_path)
    positioned = node(ALICE, "Alice", position=Position(52.1, 9.2))
    contacts.update(mesh_of(positioned))
    bus.take()
    sensor = mesh_of(node(ALICE, "Alice", NodeType.SENSOR))  # flashed as a sensor, no position
    restarted, bus = devices(tmp_path)
    restarted.update(sensor)
    ((_, document),) = bus.take()
    kept = {"send", "message", "position", "telemetry", "telemetry_state", "advert_position"}
    assert kept <= set(document["cmps"])
    assert document["cmps"]["send"]["command_topic"].endswith("/send")
    assert document["dev"]["mdl"] == "Sensor"
    assert all(set(c) != {"p"} for c in document["cmps"].values())


# --- limit ---------------------------------------------------------------------------------------


def test_the_household_comes_first_when_there_are_too_many(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path, limit=2, protected=frozenset({CAROL}))
    favourite = node(BOB, "Bob", flags=ContactFlag.FAVOURITE)
    mesh = mesh_of(
        node(ALICE, "Alice"),
        favourite,
        node(HILL, "Hill", NodeType.REPEATER),
        node(CAROL, "Carol", last_advert=int(NOW)),
    )
    contacts.update(mesh)
    assert {t for t, _ in bus.take()} == {topic(CAROL), topic(BOB)}


def test_a_protected_contact_gets_its_device_with_its_first_advert(tmp_path: Path) -> None:
    """The radio profile puts a protected contact on the radio before it was heard: a key and a
    configured name, nothing to show yet."""
    contacts, bus = devices(tmp_path, protected=frozenset({CAROL}))
    mesh = mesh_of(node(ALICE, "Alice"), node(CAROL, "Carol"))
    contacts.update(mesh)
    assert [t for t, _ in bus.take()] == [topic(ALICE)]
    contacts.update(
        mesh_of(node(ALICE, "Alice"), node(CAROL, "Carol", last_advert=int(NOW)), mesh=mesh)
    )
    assert [t for t, _ in bus.take()] == [topic(CAROL)]
    contacts.update(mesh_of(node(ALICE, "Alice"), node(CAROL, "Carol"), mesh=mesh))
    assert bus.take() == []  # once it has a device, it keeps it


def test_a_protected_contact_whose_record_has_a_position_gets_its_device_at_once(
    tmp_path: Path,
) -> None:
    """Written by another client of the radio (a phone app): no advert time, but a name and
    position of its own, which the profile never writes."""
    contacts, bus = devices(tmp_path, protected=frozenset({CAROL}))
    contacts.update(mesh_of(node(CAROL, "Carol", position=Position(52.1, 9.2))))
    assert [t for t, _ in bus.take()] == [topic(CAROL)]


def test_a_protected_contact_put_back_on_the_radio_gets_its_device_back(tmp_path: Path) -> None:
    """Deleted from the radio meanwhile (the phone app): the profile puts it back without an
    advert, and its device comes back at the same connect, with its entity IDs."""
    contacts, bus = devices(tmp_path, protected=frozenset({CAROL}))
    mesh = mesh_of(node(CAROL, "Carol", last_advert=int(NOW)))
    contacts.update(mesh)
    ((_, document),) = bus.take()
    contacts.update(mesh_of(mesh=mesh))  # the first table read of the connect: gone
    bus.take()
    contacts.update(mesh_of(node(CAROL, "sender-d4d4"), mesh=mesh))  # put back by the profile
    ((topic_back, again),) = bus.take()
    assert topic_back == topic(CAROL)

    def entity_ids(doc: dict[str, Any]) -> set[str]:
        return {c["default_entity_id"] for c in doc["cmps"].values() if "default_entity_id" in c}

    assert entity_ids(again) == entity_ids(document)
    assert all("mesh_carol" in e for e in entity_ids(again))


def test_a_device_keeps_its_place_and_the_recently_heard_come_next(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path, limit=2)
    mesh = mesh_of(node(ALICE, "Alice"), node(HILL, "Hill", NodeType.REPEATER))
    contacts.update(mesh)
    bus.take()
    mesh.contact_heard(BOB, Heard(NOW, "advert"))  # not yet a contact: no effect
    mesh = mesh_of(
        node(ALICE, "Alice"),
        node(HILL, "Hill", NodeType.REPEATER),
        node(BOB, "Bob", flags=ContactFlag.FAVOURITE),
        mesh=mesh,
    )
    contacts.update(mesh)
    assert bus.take() == []  # no slot free: Bob waits
    contacts.update(
        mesh_of(
            node(ALICE, "Alice"),
            node(BOB, "Bob", flags=ContactFlag.FAVOURITE),
            node(CAROL, "Carol"),
            mesh=mesh,
        )
    )
    sent = bus.take()  # Hill left: Bob before Carol
    assert [t for t, _ in sent] == [topic(HILL), topic(HILL), topic(BOB)]


def test_no_devices_when_the_limit_is_zero(tmp_path: Path) -> None:
    contacts, _ = devices(tmp_path)
    contacts.update(mesh_of(node(ALICE, "Alice")))
    none, bus = devices(tmp_path, limit=0)
    assert not none.watching
    none.update(mesh_of(node(ALICE, "Alice")))
    assert [d for _, d in bus.take()][1:] == [None]  # removed


# --- deleted in Home Assistant --------------------------------------------------------------------


def test_a_device_deleted_in_home_assistant_stays_hidden(tmp_path: Path) -> None:
    clock = Clock()
    contacts, bus = devices(tmp_path, clock=clock)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    bus.take()
    contacts.discovery_message(topic(ALICE), b"{}", retained=False)  # its own document
    contacts.discovery_message(topic(ALICE), b"", retained=True)  # a left-over
    contacts.discovery_message(topic(ALICE), b"", retained=False)  # the user deleted it
    ((event_topic, event),) = bus.take()
    assert event_topic == "meshcore/radio1/contact"
    assert event == {
        "event_type": "hidden",
        "key": ALICE,
        "prefix": ALICE[:12],
        "name": "Alice",
        "type": "chat",
        "request": None,
        "id": None,
        "reason": None,
        "forgotten": None,
    }
    contacts.update(mesh)
    contacts.announce_all()
    assert bus.take() == []
    restarted, bus = devices(tmp_path, clock=clock)
    restarted.update(mesh)
    assert bus.take() == []


def test_the_copies_of_one_deletion_are_one_deletion(tmp_path: Path) -> None:
    """Home Assistant 2026.11 clears a deleted device's topic once for each of its entities: nine
    identical empty messages for a companion are one deletion (#115)."""
    contacts, bus = devices(tmp_path)
    contacts.update(mesh_of(node(ALICE, "Alice")))
    bus.take()
    for _ in range(9):
        contacts.discovery_message(topic(ALICE), b"", retained=False)
    assert [(t, e["event_type"], e["key"]) for t, e in bus.take()] == [
        ("meshcore/radio1/contact", "hidden", ALICE)
    ]
    records = ContactDeviceRecords(stopped(tmp_path))
    assert (records.hidden, set(records.announced)) == ({ALICE}, set())


def test_its_own_late_echo_is_no_deletion(tmp_path: Path) -> None:
    """After a broker outage the queued removal arrives late, also after the contact came back:
    it is counted, not timed."""
    clock = Clock()
    contacts, bus = devices(tmp_path, clock=clock)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    contacts.update(mesh_of(mesh=mesh))
    contacts.update(mesh_of(node(ALICE, "Alice"), mesh=mesh))
    bus.take()
    clock.now += 60 * ECHO_S
    contacts.discovery_message(topic(ALICE), b"", retained=False)
    assert bus.take() == []
    contacts.discovery_message(topic(ALICE), b"", retained=False)
    assert bus.take()[0][1]["event_type"] == "hidden"


def test_its_own_removal_is_no_deletion(tmp_path: Path) -> None:
    clock = Clock()
    contacts, bus = devices(tmp_path, clock=clock)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    contacts.update(mesh_of(mesh=mesh))
    contacts.update(mesh_of(node(ALICE, "Alice"), mesh=mesh))  # back at once
    bus.take()
    contacts.discovery_message(topic(ALICE), b"", retained=False)  # the echo of the removal
    assert bus.take() == []
    clock.now += ECHO_S
    contacts.discovery_message(topic(ALICE), b"", retained=False)
    assert bus.take()[0][1]["event_type"] == "hidden"


def test_hidden_contacts_can_be_shown_again(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    contacts.discovery_message(topic(ALICE), b"", retained=False)
    bus.take()
    contacts.show_hidden()
    (event_topic, event), (device_topic, _) = bus.take()
    assert (event_topic, event["event_type"]) == ("meshcore/radio1/contact", "shown")
    assert device_topic == topic(ALICE)


def test_a_hidden_contact_that_returns_to_the_table_is_shown(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    contacts.discovery_message(topic(ALICE), b"", retained=False)
    contacts.update(mesh_of(mesh=mesh))
    bus.take()
    contacts.update(mesh_of(node(ALICE, "Alice"), mesh=mesh))
    assert [t for t, _ in bus.take()] == [topic(ALICE)]


def test_an_empty_document_of_a_device_it_does_not_know_is_ignored(tmp_path: Path) -> None:
    contacts, bus = devices(tmp_path)
    contacts.update(mesh_of(node(ALICE, "Alice")))
    bus.take()
    contacts.discovery_message(topic(BOB), b"", retained=False)
    contacts.discovery_message(f"homeassistant/device/{GATEWAY}/config", b"", retained=False)
    assert bus.take() == []
    assert set(ContactDeviceRecords(stopped(tmp_path)).announced) == {ALICE}


def test_showing_hidden_contacts_before_the_first_table_read(tmp_path: Path) -> None:
    contacts, _ = devices(tmp_path)
    contacts.update(mesh_of(node(ALICE, "Alice")))
    contacts.discovery_message(topic(ALICE), b"", retained=False)
    restarted, bus = devices(tmp_path)
    restarted.show_hidden()
    assert [e["event_type"] for _, e in bus.take()] == ["shown"]
    assert ContactDeviceRecords(stopped(tmp_path)).hidden == set()


def test_the_copies_home_assistant_sends_while_it_removes_are_no_deletion(tmp_path: Path) -> None:
    """Removing a device with an entity disabled by hand, Home Assistant clears the topic too."""
    contacts, bus = devices(tmp_path)
    mesh = mesh_of(node(ALICE, "Alice"))
    contacts.update(mesh)
    contacts.update(mesh_of(mesh=mesh))
    contacts.update(mesh_of(node(ALICE, "Alice"), mesh=mesh))  # back at once
    bus.take()
    for _ in range(3):  # its own echo, then Home Assistant's copies
        contacts.discovery_message(topic(ALICE), b"", retained=False)
    assert bus.take() == []


# --- a companion's draft and its Send button (drafts.py, docs/mqtt-api.md) ----------------------


def _with_targets(text: str) -> Config:
    return parse_config(BASE_CONFIG + text)


def test_a_companion_has_a_draft_and_a_send_button_on_one_request_topic() -> None:
    cmps = contact_payload(CONFIG, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    request = f"meshcore/radio1/homeassistant/draft/contact/{ALICE}/request"
    assert cmps["write"] == {
        "p": "text",
        "unique_id": f"{GATEWAY}_contact_{ALICE}_write",
        "default_entity_id": "text.mesh_alice_write",
        "name": "Write",
        "command_topic": request,
        "command_template": '{{ {"text": value} | tojson }}',
        "state_topic": f"meshcore/radio1/homeassistant/draft/contact/{ALICE}",
        "value_template": (
            "{{ value_json.text if value_json is defined and value_json.text is string else '' }}"
        ),
        "mode": "text",
        "max": 160,  # a direct message's room
        "icon": "mdi:message-draw",
        "qos": 0,  # over the device's shared QoS 1
    }
    assert cmps["write_send"] == {
        "p": "button",
        "unique_id": f"{GATEWAY}_contact_{ALICE}_write_send",
        "default_entity_id": "button.mesh_alice_write_send",
        "name": "Send what is written",
        "command_topic": request,
        "payload_press": '{"send": true}',
        "icon": "mdi:send",
        "qos": 0,
    }
    nonce = _with_targets("[messages]\nconfirm_nonce = true\n")
    assert (
        contact_payload(nonce, TOPICS, Tracked(node(ALICE, "Alice")), "a")["cmps"]["write"]["max"]
        == 150
    )
    for node_type in (NodeType.REPEATER, NodeType.ROOM_SERVER, NodeType.SENSOR):
        other = contact_payload(CONFIG, TOPICS, Tracked(node(ALICE, "Hill", node_type)), "h")
        assert {"write", "write_send"}.isdisjoint(other["cmps"])  # no `send` either
    off = replace(CONFIG, homeassistant=replace(CONFIG.homeassistant, controls=False))
    kept = contact_payload(off, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    assert (kept["write"], kept["write_send"]) == (cmps["write"], cmps["write_send"])


def test_a_contact_targets_key_has_no_draft_of_its_own_hidden_or_not() -> None:
    """Its chat is the target's: a companion pair beside it would send without the target's
    prefix, suffix and priority."""
    visible = _with_targets(f'[targets.alice]\ncontact = "{ALICE}"\n')
    hidden = _with_targets(
        f'[targets.alice]\ncontact = "{ALICE}"\n[homeassistant]\nhidden_targets = ["alice"]\n'
    )
    for config in (visible, hidden):
        cmps = contact_payload(config, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
        assert "send" in cmps
        assert {"write", "write_send"}.isdisjoint(cmps)


def test_a_kept_draft_of_a_key_that_became_a_contact_target_is_always_unavailable() -> None:
    """Home Assistant would drop the whole device if the component went (the keep rule); a
    topic nobody publishes keeps it unavailable, also with controls on."""
    visible = _with_targets(f'[targets.alice]\ncontact = "{ALICE}"\n')
    hidden = _with_targets(
        f'[targets.alice]\ncontact = "{ALICE}"\n[homeassistant]\nhidden_targets = ["alice"]\n'
    )
    alone = contact_payload(CONFIG, TOPICS, Tracked(node(ALICE, "Alice")), "alice")["cmps"]
    for config in (visible, hidden):
        cmps = contact_payload(config, TOPICS, Tracked(node(ALICE, "Alice")), "alice", keep=alone)[
            "cmps"
        ]
        for key in ("write", "write_send"):
            assert cmps[key]["availability_mode"] == "all"
            assert cmps[key]["availability"] == [
                {"topic": TOPICS.availability},
                {"topic": f"{TOPICS.root}/homeassistant/off", "value_template": "{{ 'offline' }}"},
            ]
            rest = {k: v for k, v in cmps[key].items() if not k.startswith("availability")}
            assert rest == alone[key]
    assert "availability" not in alone["write"]


def test_the_drafts_hear_which_companions_have_one(tmp_path: Path) -> None:
    """After each change of the devices: a companion with a device, not a contact target's key,
    and not a contact the user deleted in Home Assistant."""
    config = _with_targets(f'[targets.bob]\ncontact = "{BOB}"\n')
    contacts, _ = devices(tmp_path, config=config)
    told: list[frozenset[str]] = []
    contacts.on_writable.append(told.append)
    mesh = mesh_of(node(ALICE, "Alice"), node(BOB, "Bob"), node(HILL, "Hill", NodeType.REPEATER))
    contacts.update(mesh)
    assert told[-1] == contacts.writable() == {ALICE}
    contacts.discovery_message(topic(ALICE), b"", False)  # deleted in Home Assistant
    assert told[-1] == frozenset()
    contacts.show_hidden()
    assert told[-1] == {ALICE}
    contacts.update(mesh_of(node(BOB, "Bob"), mesh=mesh))  # Alice left the radio
    assert told[-1] == frozenset()
    contacts.update(mesh_of(node(ALICE, "Alice"), mesh=mesh))
    again, _ = devices(tmp_path, config=config)  # a restart: as announced last
    assert again.writable() == {ALICE}
