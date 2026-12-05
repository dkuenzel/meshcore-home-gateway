"""A Home Assistant device for every contact of the radio (ADR 0017, docs/home-assistant.md).

Each contact gets its own discovery document on `<prefix>/device/<gateway>/contact_<key>/config`,
one level below the gateway's device ID, so one subscription sees all of them and a removal touches
one contact only. Rules checked against Home Assistant 2026.10 (home-assistant/tests):

* Components only with data: a position tracker from the start for a companion or an asked
  contact, and once another contact has a position, sending and messages only for node types
  that send texts, a sensor for the battery, the MCU temperature and each reading once a
  companion's telemetry answer has the value (at most 16 readings). The button that removes the
  contact from the radio is on every one and available while a request would be taken (not for
  a protected contact, not with management off, not while the radio is away). Every companion
  has the switch that excludes it from telemetry, its telemetry state and whether its adverts
  carry its position at once (ADR 0018); a companion or an asked contact also has *Heard* and
  *Last known position* (ADR 0035). At most one entity carries coordinates at a time, because
  the map shows every entity with `latitude` and `longitude` attributes.
  A tracker of a telemetry position and the telemetry sensors are unavailable while the answers
  are not current (ADR 0024).
  None is disabled by default:
  Home Assistant clears the discovery topic itself when it removes a device with a disabled
  entity, and warns about the echo.
* Entity IDs `<platform>.mesh_<slug>_<component>`, the slug taken from the contact's name when
  its device first appears and kept, so renaming a contact renames its device only, and recorder
  globs can match every contact's messages.
* Home Assistant removes a device on an empty document only if it discovered the device since its
  own start: each removal is sent as placeholders first, which bind what it kept, and once more
  after its next birth message if it may not have been running.
* An empty document the gateway did not send is the user deleting the device in Home Assistant:
  the contact stays hidden there until it leaves the radio's table or the user shows it again.
* Entity names, models and reading types follow `[homeassistant] language` (ADR 0019); a
  contact's name and the type of a node this version does not know are data and stay as given.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from meshcore_home_gateway import i18n
from meshcore_home_gateway.config import Config
from meshcore_home_gateway.core import lpp
from meshcore_home_gateway.core.companion import PRESENCES
from meshcore_home_gateway.core.contacts import name_key, shows_a_name
from meshcore_home_gateway.core.mesh import Mesh, Tracked, type_name
from meshcore_home_gateway.core.telemetry import STATES
from meshcore_home_gateway.core.untrusted import reorders
from meshcore_home_gateway.i18n import N_ha
from meshcore_home_gateway.mqtt.discovery import (
    RADIO_CONNECTED,
    controls_off,
    device_id,
    draft_options,
    gateway_names,
    never_available,
    origin,
    placeholder,
    text_room,
)
from meshcore_home_gateway.mqtt.payloads import encode
from meshcore_home_gateway.mqtt.topics import Topics
from meshcore_home_gateway.protocol.codes import ContactFlag, NodeType
from meshcore_home_gateway.state import REMOVAL_KEEP_S, DeviceRecord, RemovedDevice
from meshcore_home_gateway.views import contact_event

if TYPE_CHECKING:
    from meshcore_home_gateway.observer import Publisher
    from meshcore_home_gateway.state import ContactDeviceRecords

log = logging.getLogger(__name__)

# Translators: the model of a contact's device in Home Assistant: the MeshCore node type
# (companion: a person's radio; room server: a node that keeps messages for a group)
MODELS: dict[int, str] = {
    NodeType.CHAT: N_ha("Companion"),
    NodeType.REPEATER: N_ha("Repeater"),
    NodeType.ROOM_SERVER: N_ha("Room server"),
    NodeType.SENSOR: N_ha("Sensor"),
}
TEXT_TYPES = frozenset({NodeType.CHAT, NodeType.ROOM_SERVER})  # nodes that send texts
ECHO_S = 10.0  # an empty document seen this long after the gateway sent one is its own
SLUG_CHARS = 32
TAKEN_DIGITS = 8  # of the key, after a device name another device has (SEC-007)
# letters that Unicode does not decompose into an ASCII letter and a mark
_LETTERS = str.maketrans(
    {
        "ß": "ss",
        "æ": "ae",
        "Æ": "AE",
        "œ": "oe",
        "Œ": "OE",
        "ø": "o",
        "Ø": "O",
        "ł": "l",
        "Ł": "L",
        "đ": "d",
        "Đ": "D",
        "þ": "th",
        "Þ": "TH",
    }
)
_OBJECT = re.compile(r"contact_([0-9a-f]{64})")
POSITION_KNOWN = "value_json.latitude is number and value_json.longitude is number"
# `is true`: a document retained by an earlier version, without the key, reads as offline and logs
# no warning in Home Assistant (docs/platform-notes.md)
REMOVABLE = (
    "{{ 'online' if value_json is defined and value_json.removable is true else 'offline' }}"
)
ACCURACY_KNOWN = (
    "value_json.position_accuracy_m is defined and value_json.position_accuracy_m is number"
)
_POSITION_KEYS = ("latitude", "longitude", "altitude_m", "position_at", "position_source")
# the keys newer than 1.1.0a1 (telemetry): `is false`, `is number` and `is string` log nothing
TELEMETRY_CURRENT = (
    "{{ 'offline' if value_json is defined and value_json.telemetry_current is false "
    "else 'online' }}"
)
POSITION_AVAILABLE = (  # a position, and by `position_state` (2.3, ADR 0035) current, ageing or
    # fixed; for a document before it, also gone while a position from telemetry is not current
    "{{ 'online' if value_json is defined and "
    + POSITION_KNOWN
    + " and (value_json.position_state in ['current', 'ageing', 'fixed'] if "
    "value_json.position_state is defined else value_json.position_current is not false) "
    "else 'offline' }}"
)
TELEMETRY_STATE = (
    "{{ value_json.telemetry_state if value_json is defined "
    "and value_json.telemetry_state is string else None }}"
)
TELEMETRY_SWITCH = (  # on unless excluded: a document of 1.1.0a1 excluded nobody
    "{{ 'off' if value_json is defined and value_json.telemetry_excluded is true else 'on' }}"
)
ADVERT_POSITION = (  # unknown for a document of 1.1.0a2 and for `null` (no companion any more)
    "{{ ('ON' if value_json.advert_carries_position else 'OFF') if value_json is defined "
    "and value_json.advert_carries_position is boolean else None }}"
)
PRESENCE = (  # unknown for a document before 2.3
    "{{ value_json.presence if value_json is defined and value_json.presence is string else None }}"
)
PRESENCE_ATTRIBUTES = (
    "{{ {'recent': value_json.recent if value_json is defined "
    "and value_json.recent is boolean else None} | tojson }}"
)
ADVERT_HEARD = (  # when the gateway heard the contact's newest advert, for its age (ADR 0035)
    "{{ {'advert_heard_at': value_json.advert_heard_at if value_json is defined "
    "and value_json.advert_heard_at is string else None} | tojson }}"
)
MAX_READING_COMPONENTS = 16  # besides battery and MCU temperature: channels shift at a boot
EXCLUDE_HINT = "unless excluded (meshcore-home-gateway contacts telemetry KEY off)"


@dataclass(frozen=True, slots=True)
class ReadingEntity:
    """How Home Assistant shows a reading of one CayenneLPP type."""

    name: str  # "Temperature": "Temperature 2" for channel 2, "Temperature 2 (2)" for the second
    device_class: str | None
    unit: str | None
    precision: int


# by LPP type: the types the documents publish (lpp.UNITS). Luminosity has no class and no unit:
# lux on most boards, 0-100 on the T1000-E
# Translators: a reading of a contact's sensor board, a sensor in Home Assistant. It shows the
# channel after the name ("Temperature 2"), and the occurrence when a channel has two
# ("Temperature 2 (2)").
READING_ENTITIES: Mapping[int, ReadingEntity] = MappingProxyType(
    {
        116: ReadingEntity(N_ha("Voltage"), "voltage", "V", 2),
        117: ReadingEntity(N_ha("Current"), "current", "A", 3),
        128: ReadingEntity(N_ha("Power"), "power", "W", 0),
        103: ReadingEntity(N_ha("Temperature"), "temperature", "°C", 1),
        104: ReadingEntity(N_ha("Humidity"), "humidity", "%", 1),
        115: ReadingEntity(N_ha("Pressure"), "atmospheric_pressure", "hPa", 1),
        121: ReadingEntity(N_ha("Altitude"), "distance", "m", 0),  # barometric
        101: ReadingEntity(N_ha("Luminosity"), None, None, 0),
        100: ReadingEntity(N_ha("Generic"), None, None, 0),
        2: ReadingEntity(N_ha("Analog input"), None, None, 2),
        120: ReadingEntity(N_ha("Percentage"), None, "%", 0),
        118: ReadingEntity(N_ha("Frequency"), "frequency", "Hz", 0),
        130: ReadingEntity(N_ha("Distance"), "distance", "m", 3),
    }
)


def number_at(*path: str) -> str:
    """A template for a number in the document at `path` (`hops`, `battery_v`, or `readings`
    and a reading key), None where it is missing, also in a document of an earlier version and
    in the empty message that clears the document."""
    value = "value_json." + ".".join(path)
    guards = ["value_json is defined"]
    guards += [f"value_json.{'.'.join(path[:end])} is defined" for end in range(1, len(path))]
    return f"{{{{ {value} if {' and '.join(guards)} and {value} is number else None }}}}"


def _position_attributes(extra: str = "") -> str:
    # `motion` and `motion_since` (2.3, ADR 0035): null for a document of an older version
    motion = "".join(
        f", '{k}': (value_json.{k} if value_json.{k} is string else None)"
        for k in ("motion", "motion_since")
    )
    keys = ", ".join(f"'{k}': value_json.{k}" for k in _POSITION_KEYS)
    return "{" + keys + motion + extra + "}"


# the tracker's attributes; gps_accuracy only from telemetry (a number: null would count as 0
# with a warning), read only where the position is known, so the empty clearing message gives {}
POSITION_ATTRIBUTES = (
    "{{ (("
    + _position_attributes(", 'gps_accuracy': value_json.position_accuracy_m")
    + f" if {ACCURACY_KNOWN} else "
    + _position_attributes()
    + f") if value_json is defined and {POSITION_KNOWN} else {{}}) | tojson }}}}"
)
# *Last known position* (ADR 0035): the time of the last report while the position is ageing or
# last known; its coordinates only while last known, when the tracker is unavailable, so that at
# most one entity of a contact carries them; unknown for a document before 2.3
_STATE_IS = "value_json is defined and value_json.position_state is string and "
LAST_POSITION = (
    "{{ value_json.position_reported_at if "
    + _STATE_IS
    + "value_json.position_state in ['ageing', 'last_known'] else None }}"
)
_LAST_KEYS = (
    "'latitude': value_json.latitude, 'longitude': value_json.longitude, "
    "'position_source': value_json.position_source"
)
LAST_POSITION_ATTRIBUTES = (
    "{{ (({"
    + _LAST_KEYS
    + ", 'gps_accuracy': value_json.position_accuracy_m} if "
    + ACCURACY_KNOWN
    + " else {"
    + _LAST_KEYS
    + "}) if "
    + _STATE_IS
    + "value_json.position_state == 'last_known' and "
    + POSITION_KNOWN
    + " else {}) | tojson }}"
)


def slugify(name: str) -> str:
    """The name as lower-case ASCII letters and digits, anything else as single underscores."""
    plain = unicodedata.normalize("NFKD", name.translate(_LETTERS))
    ascii_name = plain.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "_", ascii_name).strip("_")[:SLUG_CHARS].rstrip("_")


def target_keys(config: Config) -> frozenset[str]:
    """The keys of the contact targets, hidden or not: their chats are the targets' own."""
    return frozenset(t.public_key for t in config.targets if t.public_key is not None)


def contact_device_id(config: Config, key: str) -> str:
    return f"{device_id(config)}_contact_{key}"


def contact_discovery_topic(config: Config, key: str) -> str:
    return f"{config.homeassistant.prefix}/device/{device_id(config)}/contact_{key}/config"


def contact_discovery_subscription(config: Config) -> str:
    return f"{config.homeassistant.prefix}/device/{device_id(config)}/+/config"


def key_from_discovery_topic(config: Config, topic: str) -> str | None:
    prefix = f"{config.homeassistant.prefix}/device/{device_id(config)}/"
    if not (topic.startswith(prefix) and topic.endswith("/config")):
        return None
    match = _OBJECT.fullmatch(topic[len(prefix) : -len("/config")])
    return match.group(1) if match else None


def contact_payload(
    config: Config,
    topics: Topics,
    tracked: Tracked,
    slug: str,
    keep: Iterable[str] = (),
    *,
    name_taken: bool = False,
) -> dict[str, Any]:
    """The discovery document of one contact. Components it was announced with earlier (`keep`)
    stay, also without data: Home Assistant clears the whole device's topic when it removes a
    disabled entity, and the gateway would take that for a deletion by the user. `name_taken`:
    another device has its name, so its device's name ends in its key's first digits."""
    keep = tuple(keep)  # in order: the reading components announced first come first
    kept = frozenset(keep)
    node = tracked.node
    key = node.public_key
    uid = contact_device_id(config, key)
    document = topics.contact(key)
    ha_name = i18n.translator(config.homeassistant.language).ha_name
    entity = config.homeassistant.contact_entity_prefix  # a second gateway takes another
    off = controls_off(config, topics)

    def component(key: str, platform: str, suffix: str, **options: Any) -> dict[str, Any]:
        return {
            "p": platform,
            "unique_id": f"{uid}_{key}",
            "default_entity_id": f"{platform}.{entity}_{slug}{suffix}",
            **options,
        }

    # every template asks whether the document is JSON: the empty message that clears it can
    # reach Home Assistant before the removal of the device took effect
    state = {"state_topic": document}
    components: dict[str, dict[str, Any]] = {
        "last_heard": component(
            "last_heard",
            "sensor",
            "_last_heard",
            # Translators: sensor (timestamp) of a contact: when the gateway's radio last heard
            # it. Home Assistant shows the contact's name first.
            name=ha_name("Last heard"),
            device_class="timestamp",
            value_template="{{ value_json.heard_at if value_json is defined else None }}",
            **state,
        ),
        "hops": component(
            "hops",
            "sensor",
            "_hops",
            # Translators: sensor of a contact: how many repeaters its last packet passed
            name=ha_name("Hops"),
            icon="mdi:transit-connection-variant",
            entity_category="diagnostic",
            value_template=number_at("hops"),
            **state,
        ),
        "snr": component(  # no name: Home Assistant names it after the class, translated
            "snr",
            "sensor",
            "_snr",
            device_class="signal_strength",
            unit_of_measurement="dB",
            state_class="measurement",
            suggested_display_precision=2,
            entity_category="diagnostic",
            value_template=number_at("snr_db"),
            **state,
        ),
    }
    if node.node_type in TEXT_TYPES or "message" in kept:  # the text is an event attribute
        components["message"] = component(
            "message",
            "event",
            "_message",
            # Translators: event entity of a contact: a message from it
            name=ha_name("Message"),
            state_topic=topics.contact_received(key),
            event_types=["contact"],
        )
    if node.node_type == NodeType.CHAT or "send" in kept:
        components["send"] = component(  # no name: the device's main feature, named like it
            "send", "notify", "", name=None, command_topic=topics.contact_send(key)
        )
    # the chat's draft and its Send button (design §6.7), not for a contact target's key, hidden
    # or not: its chat is the target's, with its prefix, suffix and priority. One announced
    # before stays (the keep rule), always unavailable.
    writes = "send" in components and key not in target_keys(config)
    if writes or "write" in kept:
        text, send = draft_options(
            topics.contact_draft(key),
            topics.contact_draft_request(key),
            text_room(config, None, None),
        )
        unavailable: dict[str, Any] = {}
        if not writes:
            unavailable = {
                "availability": [{"topic": topics.availability}, never_available(topics)],
                "availability_mode": "all",
            }
        components["write"] = component(
            "write",
            "text",
            "_write",
            # Translators: text entity of a companion: the draft of a message to it, kept by
            # the gateway until it is sent. Home Assistant shows the contact's name first.
            name=ha_name("Write"),
            **text,
            **unavailable,
        )
        components["write_send"] = component(
            "write_send",
            "button",
            "_write_send",
            # Translators: button of a companion: sends the draft of "Write"
            name=ha_name("Send what is written"),
            **send,
            **unavailable,
        )
    components["remove"] = component(  # on every contact; available while it would be taken
        "remove",
        "button",
        "_remove",
        # Translators: button of a contact: removes it from the contacts of the gateway's radio
        name=ha_name("Remove from radio"),
        command_topic=topics.contact_remove(key),
        payload_press="remove",
        entity_category="config",
        icon="mdi:account-remove",
        availability=[
            {"topic": topics.availability},
            {"topic": topics.state, "value_template": RADIO_CONNECTED},
            {"topic": document, "value_template": REMOVABLE},
            *off,
        ],
        availability_mode="all",
    )
    components["forget"] = component(  # beside it; the dashboard's Remove presses this one
        "forget",
        "button",
        "_forget",
        # Translators: button of a contact: removes it from the radio, and the gateway deletes
        # what it keeps of it (its chat, history, positions and readings)
        name=ha_name("Remove and delete"),
        command_topic=topics.contact_remove(key),
        payload_press='{"forget": true}',  # ADR 0037
        entity_category="config",
        icon="mdi:account-remove-outline",
        availability=[
            {"topic": topics.availability},
            {"topic": topics.state, "value_template": RADIO_CONNECTED},
            {"topic": document, "value_template": REMOVABLE},
            *off,
        ],
        availability_mode="all",
    )
    companion = node.node_type == NodeType.CHAT
    asked = node.node_type in config.telemetry.node_types  # companions, also sensors (EXT-005)
    if asked or "telemetry" in kept:  # also with telemetry off: exclude before it asks
        components["telemetry"] = component(
            "telemetry",
            "switch",
            "_telemetry",
            # Translators: switch of a companion: whether the gateway asks it for telemetry
            name=ha_name("Telemetry"),
            entity_category="config",
            command_topic=topics.contact_telemetry(key),
            payload_on="on",
            payload_off="off",
            value_template=TELEMETRY_SWITCH,
            **state,
            **(
                {"availability": [{"topic": topics.availability}, *off], "availability_mode": "all"}
                if off
                else {}
            ),
        )
    if asked or "telemetry_state" in kept:
        components["telemetry_state"] = component(
            "telemetry_state",
            "sensor",
            "_telemetry_state",
            # Translators: sensor (enum) of a companion: whether it answers the gateway's
            # telemetry requests; keep it apart from "Telemetry status" of the gateway
            name=ha_name("Telemetry state"),
            device_class="enum",
            options=list(STATES),
            value_template=TELEMETRY_STATE,
            **state,
        )
    if companion or asked or "presence" in kept:  # ADR 0035: enabled, no category
        components["presence"] = component(
            "presence",
            "sensor",
            "_heard",
            # Translators: sensor (enum) of a companion: whether the gateway's radio heard from
            # it lately: heard, quiet, long quiet or never
            name=ha_name("Heard"),
            device_class="enum",
            options=list(PRESENCES),
            value_template=PRESENCE,
            json_attributes_topic=document,
            json_attributes_template=PRESENCE_ATTRIBUTES,
            **state,
        )
    if companion or asked or "last_position" in kept:
        components["last_position"] = component(
            "last_position",
            "sensor",
            "_last_position",
            # Translators: sensor (timestamp) of a companion: when it last reported the position
            # the gateway still shows, once nobody confirms it any more; on the map, where it was
            name=ha_name("Last known position"),
            device_class="timestamp",
            icon="mdi:map-clock-outline",
            value_template=LAST_POSITION,
            json_attributes_topic=document,
            json_attributes_template=LAST_POSITION_ATTRIBUTES,
            **state,
        )
    if companion or "advert_position" in kept:  # the household acts on it: no category
        components["advert_position"] = component(
            # Translators: binary sensor (problem) of a companion: on while its adverts carry
            # its position, which every node hears
            "advert_position",
            "binary_sensor",
            "_advert_position",
            name=ha_name("Position in adverts"),
            device_class="problem",
            value_template=ADVERT_POSITION,
            json_attributes_topic=document,
            json_attributes_template=ADVERT_HEARD,
            **state,
        )
    sensors = _telemetry_sensors(
        tracked, keep, component, topics, document, ha_name=ha_name, asked=asked
    )
    components.update(sensors)
    # ADR 0035: every companion and every contact asked has it from the start, unavailable until
    # it has a position; another contact gets it with its first position
    if companion or asked or tracked.fix is not None or "position" in kept:
        components["position"] = component(
            "position",
            "device_tracker",
            "",
            # Translators: device tracker of a contact: its position on the map
            name=ha_name("Position"),
            source_type="gps",
            json_attributes_topic=document,
            json_attributes_template=POSITION_ATTRIBUTES,
            # replaces the shared availability: also gone while no position is known
            availability=[
                {"topic": topics.availability},
                {"topic": document, "value_template": POSITION_AVAILABLE},
            ],
            availability_mode="all",
        )
    model = MODELS.get(node.node_type)  # an unknown type is shown as the radio names it
    name = node.name
    if not shows_a_name(name):  # no name to read in Home Assistant's lists (#137)
        name = key[:12]
    elif name_taken:
        name = f"{name} ({key[:TAKEN_DIGITS]})"
    return {
        "dev": {
            "ids": [uid],
            "name": name,
            "mf": "MeshCore",
            "mdl": ha_name(model) if model else type_name(node.node_type),
            "sn": key,
            "via_device": device_id(config),
        },
        "o": origin(),
        "availability": [{"topic": topics.availability}],
        "qos": 1,
        "cmps": components,
    }


def _telemetry_sensors(
    tracked: Tracked,
    keep: Iterable[str],
    component: Callable[..., dict[str, Any]],
    topics: Topics,
    document: str,
    *,
    ha_name: Callable[..., str],
    asked: bool,
) -> dict[str, dict[str, Any]]:
    """Battery, MCU temperature and the readings of the newest answer of a contact that is
    asked, and those it was announced with; unavailable while its answers are not current."""
    kept = frozenset(keep)
    readings = tracked.readings if asked else None
    named = readings.named if readings is not None else None
    options = {
        "state_class": "measurement",
        "state_topic": document,
        "availability": [
            {"topic": topics.availability},
            {"topic": document, "value_template": TELEMETRY_CURRENT},
        ],
        "availability_mode": "all",
    }
    sensors: dict[str, dict[str, Any]] = {}
    if (named is not None and named.battery_v is not None) or "battery" in kept:
        sensors["battery"] = component(
            "battery",
            "sensor",
            "_battery",
            # Translators: sensor (voltage) of a companion: the battery of its radio
            name=ha_name("Battery"),
            device_class="voltage",
            unit_of_measurement="V",
            suggested_display_precision=2,
            value_template=number_at(lpp.BATTERY_V),
            **options,
        )
    if (named is not None and named.mcu_temperature_c is not None) or "mcu_temperature" in kept:
        sensors["mcu_temperature"] = component(
            "mcu_temperature",
            "sensor",
            "_mcu_temperature",
            # Translators: sensor (temperature) of a companion: the temperature of its radio's
            # microcontroller (MCU), not of the air
            name=ha_name("MCU temperature"),
            device_class="temperature",
            unit_of_measurement="°C",
            suggested_display_precision=1,
            entity_category="diagnostic",
            value_template=number_at(lpp.MCU_TEMPERATURE_C),
            **options,
        )
    keys = named.readings if named is not None else {}
    for name, (key, channel, lpp_type, n) in _readings(keep, keys).items():
        entity = READING_ENTITIES[lpp_type]
        known = (("device_class", entity.device_class), ("unit_of_measurement", entity.unit))
        sensors[name] = component(
            name,
            "sensor",
            f"_{name}",
            name=f"{ha_name(entity.name)} {channel}" + (f" ({n})" if n > 1 else ""),
            **{option: value for option, value in known if value is not None},
            suggested_display_precision=entity.precision,
            value_template=number_at("readings", key),
            **options,
        )
    return sensors


def _readings(keep: Iterable[str], keys: Iterable[str]) -> dict[str, tuple[str, int, int, int]]:
    """The reading components: those announced earlier that this version can read, then those
    of the newest answer (`keys`) in its order, at most MAX_READING_COMPONENTS in all."""
    chosen = {name: found for name in keep if (found := _reading(name)) is not None}
    for key in keys:  # one announced earlier is found the same again
        name = lpp.component_of(key) or ""
        if len(chosen) < MAX_READING_COMPONENTS and (found := _reading(name)) is not None:
            chosen[name] = found
    return chosen


def _reading(name: str) -> tuple[str, int, int, int] | None:
    """A reading component's key in `readings`, its channel, LPP type and occurrence; None for
    a name this version does not make."""
    parsed = lpp.parse_component(name)
    key = lpp.reading_key(*parsed) if parsed is not None else None
    return (key, *parsed) if parsed is not None and key is not None else None


def removal_payload(
    config: Config, topics: Topics, key: str, components: Mapping[str, str]
) -> dict[str, Any]:
    """Every component of a contact device as a placeholder: binds what Home Assistant kept from
    an earlier run, so that the empty document sent next removes the device."""
    uid = contact_device_id(config, key)
    ha_name = i18n.translator(config.homeassistant.language).ha_name
    stand_ins = {
        name: stand_in
        for name, platform in components.items()
        if (stand_in := placeholder(f"{uid}_{name}", platform, topics, ha_name)) is not None
    }
    return {
        "dev": {"ids": [uid], "name": key[:12], "via_device": device_id(config)},
        "o": origin(),
        "availability": [{"topic": topics.availability}],
        "qos": 1,
        "cmps": stand_ins,
    }


def priority(tracked: Tracked, protected: frozenset[str]) -> tuple[Any, ...]:
    """Which contacts get a device first when there are more than the limit: protected ones,
    favourites, companions, then the most recently heard."""
    node = tracked.node
    return (
        node.public_key not in protected,
        not node.flags & ContactFlag.FAVOURITE,
        node.node_type != NodeType.CHAT,
        -(tracked.heard.at if tracked.heard else 0.0),
        node.name,
        node.public_key,
    )


class ContactDevices:
    """Announces, updates and removes the contact devices as the radio's table changes."""

    def __init__(
        self,
        config: Config,
        topics: Topics,
        bus: Publisher,
        records: ContactDeviceRecords,
        *,
        protected: frozenset[str] = frozenset(),
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._topics = topics
        self._bus = bus
        self._records = records
        self._protected = protected
        self._wall = wall_clock
        self._limit = config.homeassistant.contact_devices
        self._mesh: Mesh | None = None  # None until the first table read
        self._published: dict[str, bytes] = {}  # key -> document last sent
        self._echoes: dict[str, int] = {}  # key -> empty documents sent, not seen back yet
        self._emptied: dict[str, float] = {}  # key -> when the gateway last sent it empty
        self._ha_running = False  # Home Assistant announced itself and has not gone offline
        self._without = 0  # contacts without a device because of the limit, as last logged
        self._taken: frozenset[str] = frozenset()  # contacts whose name another device has
        self._beyond: set[tuple[str, str]] = set()  # (contact, reading key) logged beyond the cap
        # told the companions whose device has the draft and its Send button, after each change
        # of the devices: the chats of the drafts (drafts.py)
        self.on_writable: list[Callable[[frozenset[str]], None]] = []

    def writable(self) -> frozenset[str]:
        """The contacts whose device has the draft and its Send button, available: as the last
        announcement, of this run or the last one, built it."""
        targets = target_keys(self._config)
        return frozenset(
            key
            for key, record in self._records.announced.items()
            if "write" in record.components and key not in targets
        )

    @property
    def watching(self) -> bool:
        """Whether there can be contact devices (and the gateway watches their topics)."""
        return self._limit > 0

    def update(self, mesh: Mesh) -> None:
        """The table was read: announce new and changed contacts, remove those that left."""
        self._mesh = mesh
        records = self._records
        records.hidden &= set(mesh.contacts)  # a contact that left is shown again if it returns
        wanted = self._select(mesh)
        self._taken = self._names_taken(mesh, wanted)
        for key in [k for k in records.announced if k not in wanted]:
            self._remove(key)
        for key in wanted:
            self._announce(mesh.contacts[key])
        now = self._wall()
        records.removed = {
            k: r
            for k, r in records.removed.items()
            if k not in records.announced and now - r.since < REMOVAL_KEEP_S
        }
        records.prune(mesh.contacts.keys(), now)
        records.save()
        self._tell_writable()

    def announce_all(self, *, birth: bool = False) -> None:
        """Send every document again: the broker connected, the radio became known, or (`birth`)
        Home Assistant started. After its start, the pending removals are sent once more and are
        then done: Home Assistant runs and takes them."""
        if birth:
            self._ha_running = True
            for key, removed in self._records.removed.items():
                self._send_removal(key, removed.components)
            self._records.removed.clear()
            self._records.save()
        self._published.clear()
        if self._mesh is not None:
            for key in list(self._records.announced):
                tracked = self._mesh.contacts.get(key)
                if tracked is not None:
                    self._announce(tracked)

    def ha_offline(self) -> None:
        """Home Assistant went offline (or the broker connection was lost, which hides it):
        removals from now on wait for its next start."""
        self._ha_running = False

    def forgotten(self, key: str) -> None:
        """Observer listener: the contact is forgotten (ADR 0037): the slug of its device goes. A
        removal still pending stays until Home Assistant took it."""
        self._records.forget(key)
        self._records.save()

    def discovery_message(self, topic: str, payload: bytes, retained: bool) -> None:
        """A message on one of the contact discovery topics (the gateway's own come back too)."""
        key = key_from_discovery_topic(self._config, topic)
        if key is None or payload or retained:
            return
        if self._echoes.get(key, 0) > 0:  # one of the gateway's own empty documents
            self._echoes[key] -= 1
            return
        if self._wall() - self._emptied.get(key, -ECHO_S) < ECHO_S:
            return  # a copy Home Assistant sends while it removes the device
        record = self._records.announced.pop(key, None)
        if record is None:
            return
        self._published.pop(key, None)
        self._records.hidden.add(key)
        self._records.save()
        self._tell_writable()
        asked = self._config.telemetry.enabled and "telemetry" in record.components
        log.info(
            "Home Assistant: contact %s deleted by the user, hidden there%s",
            key[:12],
            f"; it is still asked for telemetry {EXCLUDE_HINT}" if asked else "",
        )
        self._event("hidden", key)

    def show_hidden(self) -> None:
        """Bring back the contacts the user deleted in Home Assistant."""
        hidden, self._records.hidden = sorted(self._records.hidden), set()
        for key in hidden:
            self._event("shown", key)
        if self._mesh is not None:
            self.update(self._mesh)
        else:
            self._records.save()

    # --- internals -------------------------------------------------------------------------------

    def _tell_writable(self) -> None:
        """After the devices' documents went out: a chat that is gone loses its draft then."""
        writable = self.writable()
        for callback in self.on_writable:
            callback(writable)

    def _select(self, mesh: Mesh) -> list[str]:
        """Contacts with a device: those that have one keep it unless the limit went down."""
        records = self._records
        visible = [
            t
            for k, t in mesh.contacts.items()
            if k not in records.hidden and (k in records.announced or not self._unheard(t))
        ]

        def order(group: Iterable[Tracked]) -> list[str]:
            ranked = sorted(group, key=lambda t: priority(t, self._protected))
            return [t.node.public_key for t in ranked]

        kept = order(t for t in visible if t.node.public_key in records.announced)
        new = order(t for t in visible if t.node.public_key not in records.announced)
        chosen = (kept + new)[: self._limit]
        without = len(visible) - len(chosen)
        if without != self._without:
            self._without = without
            if without:
                asked = self._config.telemetry.enabled
                log.info(
                    "Home Assistant: %d contacts without a device "
                    "(homeassistant.contact_devices = %d)%s",
                    without,
                    self._limit,
                    f"; the companions among them are still asked for telemetry {EXCLUDE_HINT}"
                    if asked
                    else "",
                )
        return chosen

    def _unheard(self, tracked: Tracked) -> bool:
        """A protected contact the radio profile put on the radio that never had a device and has
        not advertised yet: only a key and a placeholder name, which would fix its entity IDs.
        Its device comes with its first advert; one that had a device gets it back at once. A
        record with a position came from another client of the radio: the profile writes none."""
        key, node = tracked.node.public_key, tracked.node
        return (
            key in self._protected
            and not node.last_advert
            and node.position is None
            and key not in self._records.slugs
        )

    def _announce(self, tracked: Tracked) -> None:
        """Send the contact's document if it changed. A component it had keeps its place;
        one this version cannot build any more stays in the record for the device's removal."""
        records, key = self._records, tracked.node.public_key
        record = records.announced.get(key)
        if record is None:
            slug = records.slugs.get(key) or self._new_slug(tracked)
            records.slugs[key] = slug  # the entity IDs stay when the contact comes back
            record = DeviceRecord(slug, {})
            records.announced[key] = record
            records.removed.pop(key, None)
            log.info("Home Assistant: device for contact %r (%s)", tracked.node.name, key[:12])
        document = contact_payload(
            self._config,
            self._topics,
            tracked,
            record.slug,
            keep=record.components,
            name_taken=key in self._taken,
        )
        record.components = {
            **record.components,
            **{n: c["p"] for n, c in document["cmps"].items()},
        }
        self._log_beyond(tracked, document["cmps"])
        payload = encode(document)
        if self._published.get(key) != payload:
            self._published[key] = payload
            self._bus.publish(contact_discovery_topic(self._config, key), payload)

    def _log_beyond(self, tracked: Tracked, components: Mapping[str, Any]) -> None:
        """A reading beyond the limit is in the document only: logged once per key and run."""
        readings, key = tracked.readings, tracked.node.public_key
        if readings is None or tracked.node.node_type not in self._config.telemetry.node_types:
            return
        for reading in readings.named.readings:
            if lpp.component_of(reading) not in components and (key, reading) not in self._beyond:
                self._beyond.add((key, reading))
                log.info(
                    "Home Assistant: contact %s sends more than %d readings: %s only in "
                    "its document",
                    key[:12],
                    MAX_READING_COMPONENTS,
                    reading,
                )

    def _remove(self, key: str) -> None:
        record = self._records.announced.pop(key)
        if not self._ha_running:  # it may not take the removal now: again after its start
            self._records.removed[key] = RemovedDevice(record.components, self._wall())
        self._published.pop(key, None)
        self._send_removal(key, record.components)
        log.info("Home Assistant: device of contact %s removed", key[:12])

    def _send_removal(self, key: str, components: Mapping[str, str]) -> None:
        """Placeholders, then the empty document: removes the device also when Home Assistant
        has not discovered it since its start."""
        topic, now = contact_discovery_topic(self._config, key), self._wall()
        payload = removal_payload(self._config, self._topics, key, components)
        self._bus.publish(topic, encode(payload))
        self._echoes[key] = self._echoes.get(key, 0) + 1
        self._emptied = {k: at for k, at in self._emptied.items() if now - at < ECHO_S}
        self._emptied[key] = now
        self._bus.publish(topic, b"")

    def _names_taken(self, mesh: Mesh, wanted: list[str]) -> frozenset[str]:
        """The contacts whose device would have the name of the gateway's device or of a contact
        whose device came first, compared as `name_key` does (SEC-007), and those whose name
        holds a direction override, which may read as another's (ADR 0034)."""
        chosen = set(wanted)
        first = [k for k in self._records.slugs if k in chosen]  # in the order of their devices
        seen = {name_key(n) for n in gateway_names(self._config)}
        taken: set[str] = set()
        for key in first + [k for k in wanted if k not in self._records.slugs]:
            name = mesh.contacts[key].node.name
            compared = name_key(name)
            if compared in seen or reorders(name):
                taken.add(key)
            elif compared:
                seen.add(compared)
        return frozenset(taken)

    def _new_slug(self, tracked: Tracked) -> str:
        """The contact's name as slug, made unique among every slug given (also to contacts
        that left, for a while: they get theirs back) with the first four digits of its key that
        no other slug has after it: a node chooses its own name, so it can take the slug of
        another one's first digits. With all sixteen taken, the whole key, which no other slug
        can hold (a name's slug has at most SLUG_CHARS characters)."""
        key = tracked.node.public_key
        slug = slugify(tracked.node.name) or key[:8]
        taken = {s for k, s in self._records.slugs.items() if k != key}
        if slug not in taken:
            return slug
        for start in range(0, len(key), 4):
            if (unique := f"{slug}_{key[start : start + 4]}") not in taken:
                return unique
        return f"{slug}_{key}"

    def _event(self, kind: str, key: str) -> None:
        tracked = self._mesh.contacts.get(key) if self._mesh else None
        node = tracked.node if tracked else None
        self._bus.publish(self._topics.contact_event, encode(contact_event(kind, key, node)))
