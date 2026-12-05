"""An end-to-end scan of the text the gateway did not write (ADR 0034, #254).

The corpus goes in through the emulated radio, the bus and the command line, the whole service
runs as `run` starts it (`wiring.serve`: the MQTT client, Home Assistant's discovery, Homie,
telemetry, the history and the state file) on a private broker, and each way out that `WAYS_OUT`
names is read for characters that the record does not let reach it: with `[messages]
clean_received` on and off, and after a start with it on over a history kept with it off. What
the record allows is written out here (`NEVER`, `STEERS`, the three flags), not taken from
`core.untrusted`, so that a wrong rule there fails the scan as well as a sink that passes it by;
the fixed points of `canonical_text` and `canonical_name` are a second layer.

What goes in (`feed`):

* the radio's contact table at the connect: one contact per name of `NAMES`, companions,
  repeaters, room servers and sensors; the command sender's name is hostile too;
* adverts: of contacts, newer than their records, which rename them to hostile names, and of
  nodes the radio does not hold (heard nodes);
* a direct message per text of `TEXTS`, each from a contact;
* a channel text per text that claims a name, `<name>: <text>`, on a channel whose name in the
  radio's table is hostile;
* a command per text, `status <text>`, from the allowlisted sender;
* a telemetry answer of the command sender, a protected companion: its `telemetry` event;
* from the bus: texts to send to a channel and to a companion, texts and bytes that are no UTF-8
  on Homie's `send/set`, a draft of Home Assistant's chat and its press, the label of a heard node
  on *Add heard node*, during a window of Enrolling;
* from the command line, on the bus: `send`, `contacts add` with a contact link that claims a
  name and with the label of a heard node, `contacts remove` and `contacts telemetry` of contacts
  with hostile names, and `advert`.

What comes out, and what each way out may hold, is `WAYS_OUT`: each has its check below. The
command line's other commands print no name or text from the mesh. Not read here:

* Home Assistant's device registry, which takes the device names that the discovery here
  carries, and the frontend's Markdown pipeline, which `make ha-markdown` runs on every card with
  the contract tests' own hostile names (ADR 0034): both need Home Assistant;
* the real firmware: the emulated radio answers as companion-v1.18.0's source says, and hands
  over any bytes, as the firmware checks no UTF-8 (ADR 0034).
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import json
import logging
import re
import sqlite3
import string
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import AsyncIterator, Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote

import paho.mqtt.client as paho
import pytest
from paho.mqtt.enums import CallbackAPIVersion

from meshcore_home_gateway import announcer, inbox, observer, telemetry_poller
from meshcore_home_gateway.cli import main
from meshcore_home_gateway.config import Config, parse_config
from meshcore_home_gateway.core import telemetry
from meshcore_home_gateway.core.budget import AirtimeBudget as Budget
from meshcore_home_gateway.core.text import contact_name, cut_utf8
from meshcore_home_gateway.core.untrusted import (
    DIRECTION_FORMATTING,
    LINE_UNSAFE,
    canonical_name,
    canonical_text,
    csv_cell,
    decoded,
    kept_in_line,
)
from meshcore_home_gateway.mqtt import homie
from meshcore_home_gateway.protocol.codec import MAX_NAME_BYTES, MAX_TEXT_BYTES
from meshcore_home_gateway.protocol.codes import Command
from meshcore_home_gateway.radio import session
from meshcore_home_gateway.views import iso
from meshcore_home_gateway.wiring import serve
from tests.conftest import SKIP_BROKER, Broker, free_port, start_mosquitto, stop_mosquitto
from tests.hostile_corpus import HOSTILE, LEGITIMATE, LONG, NEUTRAL, RAW
from tests.radio_emulator import (
    EmulatedContact,
    EmulatedRadio,
    RemoteCompanion,
    TcpRadioServer,
    advert_name_bytes,
)

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "src" / "meshcore_home_gateway" / "dashboard.yaml"
NODE = "meshcore/radio1"
HOMIE_BASE = "homie/meshcore-radio1"
# the topics the gateway takes requests on, and never publishes to (docs/mqtt-api.md)
REQUEST = re.compile(
    rf"{NODE}/(?:send/|add_contact$|advert/send$|homeassistant/add_node$|contacts/[0-9a-f]{{64}}/"
    rf"(?:send|remove|telemetry)$|homeassistant/draft/[^/]+/[^/]+/request$)|{HOMIE_BASE}/.*/set$"
)

# --- the corpus ---------------------------------------------------------------------------------

# the names of contacts and heard nodes, as the radio hands them over: the shared corpus, raw
# bytes among them, and names at and over the radio's 31 bytes
NAMES: list[str | bytes] = [*NEUTRAL, *LEGITIMATE, *HOSTILE, *RAW, *LONG]
# the texts of direct messages, channel texts and commands: the names, and texts as long as a
# frame of the radio holds, one cut inside a character
TEXTS: list[str | bytes] = [
    *NAMES,
    "\u202e" + "\u20ac" * 52 + "x",  # 160 bytes, the radio's text limit
    ("ab" + "\U0001f600" * 40).encode()[:MAX_TEXT_BYTES],  # cut inside the last emoji
    "\x1b]8;;https://example.org/\x07" + "\u0301" * 60 + "\x1b]8;;\x07",
]
# the command sender, a contact target too: a name with an escape and an override; a neighbour
# (a path of no hops), so that telemetry asks it without waiting for its advert
SENDER = EmulatedContact(bytes.fromhex("a1" * 32), "\x1b[31mAl\u202eice", out_path_len=0)
CHANNEL_NAME = "Fa\u202emily\x1b[0m"  # the radio's table names channel 1 so
TYPES = (1, 2, 3, 4)  # companion, repeater, room server, sensor
RENAMED = 7  # the first contacts rename themselves with an advert, to hostile names
# from the bus: texts to send (index into TEXTS), a draft, the name a contact link claims
SENT = [i for i, t in enumerate(TEXTS) if isinstance(t, str) and t in HOSTILE][:4]
# on Homie's send/set: a text that starts with a byte order mark, an escape, bytes no UTF-8
HOMIE_SENT: list[bytes] = [b"\xef\xbb\xbfbom \x1b[2J", "Al\u202eice\x00".encode(), RAW[0]]
CLI_SENT = "\x1b]8;;https://example.org/\x07link\x1b]8;;\x07 \u2066sent\u2069"
DRAFT = "\x1b[2JAl\u202eice\u200b\u200b, a draft"
LINK_NAME = "\u202eecilA\x1b[2J\U000e0041"
LINK_KEY = "e1" * 32
# the heard nodes added, each with a name that a rule changes and that keeps letters: on Home
# Assistant's *Add heard node* and by `contacts add` with its label
ADDED_BY_SELECT = NAMES.index("\x1b[2J\x1b[31mred")
ADDED_BY_LABEL = NAMES.index("\u202eecilA")
REMOVED = NAMES.index("\u2066evil\u2069")  # a contact `contacts remove` removes
EXCLUDED = NAMES.index("\x1b[2J\x1b[31mred")  # a companion `contacts telemetry` excludes
CHANNEL_ROOM = 165  # bytes of a channel text in a frame of the radio (176 bytes, 11 before it)
HOMIE_SETTLE_S = 1.0  # Homie describes the nodes again this long after a change (5 s)
WAIT_S = "20"  # how long a command of the command line waits for its result

# --- what the record lets through, written out (ADR 0034, The repertoire) -----------------------


def span(first: int, last: int) -> frozenset[str]:
    return frozenset(chr(c) for c in range(first, last + 1))


# What canonical text never holds: the C0 controls but the line feed, DEL, the C1 controls, the
# line and paragraph separators (made line feeds), the nine explicit direction formatting
# characters of UAX #9, the byte order mark, the interlinear annotation characters, and the
# default-ignorable code points that Unicode 15.1.0 leaves unassigned.
NEVER = (
    span(0x00, 0x09)
    | span(0x0B, 0x1F)
    | span(0x7F, 0x9F)
    | span(0x2028, 0x2029)
    | span(0x202A, 0x202E)
    | span(0x2066, 0x2069)
    | span(0xFEFF, 0xFEFF)
    | span(0xFFF9, 0xFFFB)
    | span(0x2065, 0x2065)
    | span(0xFFF0, 0xFFF8)
    | span(0xE0000, 0xE0000)
    | span(0xE0002, 0xE001F)
    | span(0xE0080, 0xE00FF)
    | span(0xE01F0, 0xE0FFF)
)
# Tag characters stand only in the three subdivision flags of RGI emoji: England, Scotland, Wales.
TAGS = span(0xE0000, 0xE007F)
FLAGS = re.compile(
    "\U0001f3f4\U000e0067\U000e0062(?:"
    "\U000e0065\U000e006e\U000e0067|\U000e0073\U000e0063\U000e0074|\U000e0077\U000e006c\U000e0073"
    ")\U000e007f"
)
# What a line of the command line never holds, whatever the setting (Command line: controls,
# format characters, separators; the encoders write a space, or a \u escape): no control
# character, no line or paragraph separator, no direction formatting character or direction
# mark, no byte order mark, no tag character outside a flag. The tags that Unicode 15.1.0 leaves
# unassigned are no format characters, and a line keeps them as it keeps any unassigned one.
STEERS = (
    span(0x00, 0x1F)
    | span(0x7F, 0x9F)
    | span(0x2028, 0x2029)
    | span(0x202A, 0x202E)
    | span(0x2066, 0x2069)
    | frozenset("\u200e\u200f\u061c\ufeff")
    | span(0xE0001, 0xE0001)
    | span(0xE0020, 0xE007F)
)
NEVER_OR_TAG = NEVER | TAGS


def outside(text: str, *, name: bool = False, line: bool = False) -> set[str]:
    """The characters of `text` that the record keeps from canonical text (`line`: from a line);
    a name is on one line."""
    found = set(FLAGS.sub("", text)) & (STEERS if line else NEVER_OR_TAG)
    return found | ({"\n"} if name and "\n" in text else set())


# --- the ways out, and what each may hold --------------------------------------------------------

# Canonical text (`clean_received` on): no character of `NEVER`, tags only in the three flags, a
# name on one line, and a fixed point of `canonical_text` (of `canonical_name` for a name): a
# character that draws as nothing only alone between two visible ones (or a direction mark at an
# edge), one variation selector after a visible base, at most 30 marks on a letter, no run of
# spaces. A name from the mesh holds at most the radio's 31 bytes, and a sequence cut at its end
# is left out, whatever the setting (`expected_names`). A line (the command line, a label, a CSV
# cell): no character of `STEERS`, and no other control, format or separator character but a
# joiner inside a sequence and the tags of a flag (`kept_in_line`).
WAYS_OUT = {
    "mqtt": "every message on the broker: the gateway's documents and events, Home Assistant's "
    "discovery and its drafts, Homie. Always: an ASCII topic, UTF-8, JSON that parses strictly, "
    "no byte order mark, no lone surrogate, the labels of *Add heard node* lines, names from the "
    "mesh in 31 bytes, a text sent canonical and Homie's echo of `send/set` too. On: every string "
    "canonical, but a draft's echo: Home Assistant's own text, back to the field it came from as "
    "it was written (drafts.py); its press sends it canonical. Off: names and received texts as "
    "they came; a contact's device name that keeps a direction override ends with its key's "
    "first digits",
    "names": "the contacts' documents and the heard nodes' events name each key as the record "
    "takes its name from the radio: its 31 bytes, without a sequence cut at the end, canonical "
    "with the setting",
    "log": "every record of the gateway's loggers, at debug level: printable, as %r writes a "
    "name or a text (no control, format or separator character, no line break)",
    "radio": "what the gateway writes to the radio: texts canonical, names canonical in 31 bytes, "
    "a heard node's as an add writes it, whatever the setting; but the name of a protected "
    "contact, which the write of its favourite flag writes back as the radio keeps it",
    "history": "the rows of history.sqlite3: names in 31 bytes; canonical with the setting, as "
    "they came without; a start with the setting publishes those of a start without it canonical "
    "and keeps them",
    "state": "state.json: canonical with the setting",
    "cli": "listen, send, contacts list, contacts list --json, contacts add, contacts remove, "
    "contacts telemetry, contacts link, advert, status, status --json, enrolling, history export "
    "(jsonl, csv), probe, probe --json, probe --list channels, contacts and profile, and the "
    "notes of dashboard: every field of a line a line, a tab between the fields; a CSV cell of a "
    "text also guarded",
    "dashboard": "`dashboard`'s YAML, all of it: no character the template and ASCII do not hold, "
    "whatever the setting: names reach the cards only through Home Assistant's states",
}

NAME_KEYS = frozenset({"name", "sender_name", "radio_name"})


def key(i: int) -> bytes:
    """The key of the contact that carries NAMES[i]."""
    return bytes([0x20 + i]) * 32


def heard_key(i: int) -> bytes:
    """The key of the heard node that carries NAMES[i]."""
    return bytes([0xC0, i]) * 16


def as_bytes(text: str | bytes) -> bytes:
    return text if isinstance(text, bytes) else text.encode()


def as_text(text: str | bytes) -> str:
    """What the codec makes of a text: U+FFFD for what is not UTF-8 (ADR 0034)."""
    return text.decode(errors="replace") if isinstance(text, bytes) else text


def node(k: bytes, name: str | bytes, node_type: int, **fields: Any) -> EmulatedContact:
    if isinstance(name, bytes):
        return EmulatedContact(k, "", node_type, raw_name=name, **fields)
    return EmulatedContact(k, name, node_type, **fields)


def renamed(i: int) -> EmulatedContact:
    """The contact of NAMES[i] as its advert renames it."""
    return node(key(i), HOSTILE[i], TYPES[i % 4])


def heard(i: int, **fields: Any) -> EmulatedContact:
    return node(heard_key(i), NAMES[i], TYPES[i % 4], **fields)


def radio() -> EmulatedRadio:
    contacts = [node(key(i), n, TYPES[i % 4]) for i, n in enumerate(NAMES)]
    return EmulatedRadio(
        contacts=[SENDER, *contacts],
        channels={0: "Public", 1: CHANNEL_NAME},
        max_contacts=4 * len(contacts),  # DEVICE_INFO reports half
        ack_round_trip_ms=0,
        remotes={SENDER.public_key: RemoteCompanion()},  # the protected companion answers
    )


def configuration(path: Path, broker: Broker, port: int, *, clean: bool) -> Config:
    path.write_text(
        '[radio]\ntransport = "tcp"\ntcp_unauthenticated = true\n'
        f'host = "127.0.0.1"\nport = {port}\n'
        f'[mqtt]\nhost = "{broker.host}"\nport = {broker.port}\nnode_id = "radio1"\n'
        "insecure = true\n"
        f"[homeassistant]\ncontact_devices = {2 * len(NAMES)}\n"
        f"[homie]\nenabled = true\ncontacts = {2 * len(NAMES)}\n"
        f'[targets.family]\nchannel = 1\n[targets.alice]\ncontact = "{SENDER.public_key.hex()}"\n'
        f'[commands]\nsenders = ["{SENDER.public_key.hex()}"]\nwords = ["status"]\n'
        '[diagnostics]\nlog_level = "debug"\n'
        f"[messages]\nclean_received = {str(clean).lower()}\n",
        encoding="utf-8",
    )
    return parse_config(path.read_text(encoding="utf-8"))


@pytest.fixture
def broker(tmp_path: Path) -> Iterator[Broker]:
    """A broker that keeps every message for a client that reads more slowly than the gateway
    writes: mosquitto drops what a client has not taken beyond 1000 by default, and Homie
    describes the corpus in thousands of messages at once. A message lost so would go unread."""
    if SKIP_BROKER:
        pytest.skip("MESHCORE_HOME_GATEWAY_SKIP_BROKER_TESTS=1")
    port = free_port()
    conf = tmp_path / "mosquitto.conf"
    conf.write_text(
        f"listener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n"
        "max_queued_messages 0\n",
        encoding="utf-8",
    )
    process = start_mosquitto(conf, port)
    try:
        yield Broker("127.0.0.1", port)
    finally:
        stop_mosquitto(process)


@pytest.fixture(autouse=True)
def unhurried(monkeypatch: pytest.MonkeyPatch) -> None:
    """The corpus arrives at once: the rates that bound a flood (SEC-012, SEC-013) and the
    delays that spread the documents or keep telemetry behind the messages are not what this
    scan is about."""
    monkeypatch.setattr(inbox, "RECEIVED_PER_SENDER_BURST", 1000.0)
    monkeypatch.setattr(inbox, "RECEIVED_PER_CHANNEL_BURST", 1000.0)
    monkeypatch.setattr(observer, "NODE_EVENTS_BURST", 1000.0)
    monkeypatch.setattr(observer, "NODES_DOCUMENT_INTERVAL_S", 0.0)
    monkeypatch.setattr(announcer, "DISCOVERY_DELAY_S", (0.0, 0.0))
    monkeypatch.setattr(announcer, "ANNOUNCE_MIN_INTERVAL_S", 0)
    monkeypatch.setattr(session, "CONTACTS_REFRESH_DELAY_S", 0.05)
    monkeypatch.setattr(homie, "SETTLE_S", HOMIE_SETTLE_S)
    monkeypatch.setattr(telemetry_poller, "QUIET_S", 0.0)
    # the lanes of telemetry's airtime start full, not empty
    monkeypatch.setattr(
        telemetry, "build_lanes", lambda _c, now: (Budget(3600, 100, now), Budget(3600, 1000, now))
    )


# --- the service on the broker -------------------------------------------------------------------


class OnTheBroker:
    """Every message on the broker, from the moment of its subscription; by topic too, as the
    checks that wait for a step poll in the service's own loop."""

    def __init__(self, broker: Broker) -> None:
        self.messages: list[tuple[str, bytes, bool]] = []
        self._topics: dict[str, list[tuple[bytes, bool]]] = {}
        self.requests: set[tuple[str, bytes]] = set()  # what this test published: no way out
        self._lock = threading.Lock()
        self.client = paho.Client(callback_api_version=CallbackAPIVersion.VERSION2)
        self.client.on_message = self._on_message
        subscribed = threading.Event()
        self.client.on_subscribe = lambda *_: subscribed.set()
        self.client.connect(broker.host, broker.port)
        self.client.subscribe("#", 1)
        self.client.loop_start()
        assert subscribed.wait(10), "the broker did not answer the subscription"

    def _on_message(self, _c: Any, _u: Any, m: Any) -> None:
        with self._lock:
            self.messages.append((m.topic, bytes(m.payload), bool(m.retain)))
            self._topics.setdefault(m.topic, []).append((bytes(m.payload), bool(m.retain)))

    def all(self) -> list[tuple[str, bytes, bool]]:
        with self._lock:
            return list(self.messages)

    def on(self, topic: str) -> list[tuple[bytes, bool]]:
        """The payloads on one topic, each with whether it came retained."""
        with self._lock:
            return list(self._topics.get(topic, ()))

    def documents(self, topic: str) -> list[Any]:
        return [json.loads(payload) for payload, _ in self.on(topic) if payload]

    def publish(self, topic: str, payload: str | bytes) -> None:
        self.requests.add((topic, as_bytes(payload)))
        self.client.publish(topic, payload, qos=1).wait_for_publish(5)

    def out(self) -> list[tuple[str, bytes, bool]]:
        """What the gateway published: not this test's requests, nor those of the command line."""
        return [
            m for m in self.all() if (m[0], m[1]) not in self.requests and not REQUEST.match(m[0])
        ]

    async def quiet(self, for_s: float = 0.5, within_s: float = 20) -> None:
        """Until no message came for `for_s`."""
        count, since = -1, time.monotonic()
        deadline = since + within_s
        while True:
            now = time.monotonic()
            with self._lock:
                came = len(self.messages)
            if came != count:
                count, since = came, now
            elif now - since >= for_s:
                return
            if now > deadline:
                raise AssertionError(f"the broker not quiet within {within_s} s")
            await asyncio.sleep(0.02)

    async def until(self, check: Callable[[], bool], what: str, within_s: float = 20) -> None:
        deadline = time.monotonic() + within_s
        while not check():
            if time.monotonic() > deadline:
                raise AssertionError(f"not within {within_s} s: {what}")
            await asyncio.sleep(0.02)

    def close(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()


@contextlib.asynccontextmanager
async def service(config: Config, state_dir: Path) -> AsyncIterator[None]:
    """The service as `run` starts it, in this loop, until the block ends."""
    stop = asyncio.Event()
    task = asyncio.create_task(serve(config, state_dir, stop))
    try:
        yield
    finally:
        stop.set()
        assert await asyncio.wait_for(task, 30) == 0


Commands = Callable[..., str]  # a command of the command line run beside the service: its output


async def feed(
    bus: OnTheBroker,
    server: TcpRadioServer,
    emulated: EmulatedRadio,
    command: Commands,
    *,
    clean: bool,
) -> dict[str, str]:
    """The corpus, by every way in this scan has, each step once the gateway took the one before;
    what the commands of the command line among them printed."""
    names, _ = expected_names(clean=clean)

    def received(check: Callable[[dict[str, Any]], bool]) -> int:
        return sum(1 for e in bus.documents(f"{NODE}/received") if check(e))

    await bus.until(
        lambda: any(d.get("total") == len(NAMES) + 1 for d in bus.documents(f"{NODE}/contacts")),
        "the contact table read",
    )
    bus.publish("homeassistant/status", "online")  # Home Assistant's birth: its discovery
    now = int(time.time())
    for i, text in enumerate(TEXTS):
        sender = key(i % len(NAMES))[:6]
        claimed = as_bytes(NAMES[i % len(NAMES)]) + b": " + as_bytes(text)
        at = now - 300 + i
        server.call(partial(emulated.queue_direct_message, sender, text, at))
        server.call(partial(emulated.queue_channel_message, 1, claimed[:CHANNEL_ROOM], at))
    # the heard nodes to add last: *Add heard node* offers the 20 heard most recently
    added = (ADDED_BY_SELECT, ADDED_BY_LABEL)
    for i in [*(i for i in range(len(NAMES)) if i not in added), *added]:
        server.call(partial(emulated.send_advert, heard(i, last_advert=now - 600), timestamp=now))
    for i in range(RENAMED):  # newer than the record (its own + 60), so the radio takes it
        server.call(partial(emulated.send_advert, renamed(i)))
    await bus.until(
        lambda: (
            received(lambda e: e["channel_index"] is None) == len(TEXTS)
            and received(lambda e: e["channel_index"] == 1) == len(TEXTS)
        ),
        "a received event for each message",
    )
    await bus.until(
        lambda: len({e["key"] for e in bus.documents(f"{NODE}/node")}) == len(NAMES),
        "a node event for each heard node",
    )
    await bus.until(
        lambda: all(
            [d.get("name") for d in bus.documents(f"{NODE}/contacts/{key(i).hex()}")][-1:]
            == [names[key(i).hex()]]
            for i in range(RENAMED)
        ),
        "the contacts renamed by their adverts",
    )
    # commands once the connect is over: one fetched while connecting is judged unverified
    for i, text in enumerate(TEXTS):
        line = (b"status " + as_bytes(text))[:MAX_TEXT_BYTES]
        server.call(
            partial(emulated.queue_direct_message, SENDER.public_key[:6], line, now - 100 + i)
        )
    await bus.until(
        lambda: received(lambda e: e["sender_key"] == SENDER.public_key.hex()) == len(TEXTS),
        "each command judged",
    )
    return await from_the_bus(bus, command)


async def from_the_bus(bus: OnTheBroker, command: Commands) -> dict[str, str]:
    """The requests from the bus and from the command line: texts to send, a draft and its
    press, Enrolling with three adds, a removal, an exclusion; each until its result came."""

    def documents(topic: str) -> list[Any]:
        return bus.documents(f"{NODE}/{topic}")

    async def run(*argv: str) -> str:
        return await asyncio.to_thread(command, *argv)

    companion = key(TYPES.index(1)).hex()
    outputs: dict[str, str] = {}
    for i in SENT[:2]:
        bus.publish(f"{NODE}/send/family", as_text(TEXTS[i]))
    for i in SENT[2:4]:
        bus.publish(f"{NODE}/contacts/{companion}/send", as_text(TEXTS[i]))
    for payload in HOMIE_SENT:
        bus.publish(f"{HOMIE_BASE}/{companion}/send/set", payload)
    outputs["send"] = await run("send", "family", CLI_SENT, "--wait", WAIT_S)
    draft = f"{NODE}/homeassistant/draft/target/family"
    bus.publish(f"{draft}/request", json.dumps({"text": DRAFT}))
    await bus.until(lambda: {"text": DRAFT} in bus.documents(draft), "the draft's echo")
    bus.publish(f"{draft}/request", json.dumps({"send": True}))
    bus.publish(f"{NODE}/advert/send", json.dumps({"enrolling": "on", "id": "scan"}))
    await bus.until(lambda: any(d["state"] == "on" for d in documents("enrolling")), "Enrolling")
    link = f"meshcore://contact/add?public_key={LINK_KEY}&name={quote(LINK_NAME)}&type=1"
    outputs["contacts add link"] = await run("contacts", "add", link, "--wait", WAIT_S)
    await bus.until(
        lambda: all(label_of(bus, heard_key(i)) for i in (ADDED_BY_SELECT, ADDED_BY_LABEL)),
        "*Add heard node* offers the nodes to add",
    )
    by_select = label_of(bus, heard_key(ADDED_BY_SELECT))
    bus.publish(f"{NODE}/homeassistant/add_node", by_select)
    by_label = label_of(bus, heard_key(ADDED_BY_LABEL))
    outputs["contacts add label"] = await run("contacts", "add", by_label, "--wait", WAIT_S)
    removed = key(REMOVED).hex()
    outputs["contacts remove"] = await run("contacts", "remove", removed, "--wait", WAIT_S)
    excluded = key(EXCLUDED).hex()
    outputs["contacts telemetry"] = await run(
        "contacts", "telemetry", excluded, "off", "--wait", WAIT_S
    )
    outputs["advert"] = await run("advert", "--wait", WAIT_S)
    outputs["contacts link"] = await run("contacts", "link")
    added = {LINK_KEY, heard_key(ADDED_BY_SELECT).hex(), heard_key(ADDED_BY_LABEL).hex()}
    wanted = {("added", k) for k in added} | {("removed", removed)}
    await bus.until(
        lambda: {(e["event_type"], e["key"]) for e in documents("contact")} >= wanted,
        "the adds and the removal",
    )
    # a channel text ends with `sent`, a direct message with its acknowledgement
    final = {"confirmed", "failed", "rejected", "expired", "duplicate"}
    await bus.until(
        lambda: (
            len(
                {
                    e["id"]
                    for e in documents("delivery")
                    if e["event_type"] in final
                    or (e["event_type"], e["target"]) == ("sent", "family")
                }
            )
            == len(SENT) + len(HOMIE_SENT) + 2  # and the draft's and the command line's
        ),
        "each text sent, the draft's too",
    )
    await bus.until(
        lambda: any(d["added_total"] == len(added) for d in documents("enrolling")),
        "Enrolling lists the adds",
    )
    homie_name = f"{HOMIE_BASE}/{LINK_KEY}/$name"
    await bus.until(lambda: bool(bus.on(homie_name)), "Homie's node of the add")
    await bus.until(
        lambda: any(e["key"] == SENDER.public_key.hex() for e in documents("telemetry")),
        "the protected companion's telemetry event",
    )
    await bus.quiet(HOMIE_SETTLE_S + 0.5)
    return outputs


def label_of(bus: OnTheBroker, k: bytes) -> str:
    """The option of *Add heard node* for a heard node, as its latest discovery has it; empty
    while it offers none."""
    topic = "homeassistant/device/meshcore_home_gateway_radio1/manage_contacts/config"
    documents = bus.documents(topic)
    options: list[str] = documents[-1]["cmps"]["add_node"]["options"] if documents else []
    return next((o for o in options if o.startswith(k.hex()[:12]) and k.hex()[-8:] in o), "")


# --- the command line ----------------------------------------------------------------------------


class Listening:
    """`listen --topic all` as an administrator runs it, from before the corpus to the end: the
    events it printed. A process, since `listen` ends only after a count."""

    def __init__(self, config: Path) -> None:
        self.process = subprocess.Popen(  # noqa: S603 - our own command line
            [sys.executable, "-m", "meshcore_home_gateway", "listen", "--config", str(config)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        self.lines: list[bytes] = []
        self._reader = threading.Thread(target=self._read)
        self._reader.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        with self.process.stdout:
            self.lines.extend(iter(self.process.stdout.readline, b""))

    async def subscribed(self, bus: OnTheBroker) -> None:
        """Once it prints: an event of this test's own until then, as events are not retained."""
        deadline = time.monotonic() + 20
        while not self.lines:
            assert time.monotonic() < deadline, "listen printed nothing"
            bus.publish(f"{NODE}/advert", json.dumps({"event_type": "scan"}))
            await asyncio.sleep(0.1)

    def printed(self) -> str:
        """What it printed, once it ended; raises where it is no UTF-8."""
        self.process.terminate()
        self.process.wait(10)
        self._reader.join(10)
        return b"".join(self.lines).decode("utf-8")


def cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[str, str]:
    """The standard output and error of one command."""
    main(list(argv))
    out, err = capsys.readouterr()
    return out, err


def both(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    return "".join(cli(capsys, *argv))


def command_line(
    capsys: pytest.CaptureFixture[str], config: Path, state_dir: Path
) -> dict[str, str]:
    """What the commands print that read the broker and the history, while the service runs."""
    c, s = ["--config", str(config)], ["--state-dir", str(state_dir)]
    return {
        "contacts list": both(capsys, "contacts", "list", *c),
        "contacts list --json": both(capsys, "contacts", "list", "--json", *c),
        "status": both(capsys, "status", *c),
        "status --json": both(capsys, "status", "--json", *c),
        "enrolling": both(capsys, "enrolling", *c),
        "history export": both(capsys, "history", "export", *s),
        "history export --format csv": both(capsys, "history", "export", "--format", "csv", *s),
    }


# --- the checks ---------------------------------------------------------------------------------


def strings(value: Any, where: str = "") -> Iterator[tuple[str, str]]:
    """Each string of a JSON value, its keys too, with the key it stands under."""
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield where, k
            yield from strings(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v, where)


def _no_constant(name: str) -> None:
    raise ValueError(f"not JSON: {name}")


def parsed(topic: str, payload: bytes) -> Any:
    """A payload as a consumer reads it: UTF-8, without a byte order mark (Homie 5.0.0), JSON if
    it is an object or a list but on Homie's topics, whose values are text; raises where it is
    none of these."""
    text = payload.decode("utf-8")
    if text.startswith("\ufeff"):
        raise ValueError("a byte order mark")
    if not topic.startswith("homie/") and text[:1] in ("{", "["):
        return json.loads(text, parse_constant=_no_constant)
    return text


def is_name(where: str) -> bool:
    return where in NAME_KEYS or where.endswith("$name")


def canonical(where: str, text: str) -> str | None:
    """Why a text is not canonical, or None: a character the record keeps out of it, else not a
    fixed point of `canonical_text` (`canonical_name` for a name)."""
    name = is_name(where)
    if found := outside(text, name=name):
        return "holds " + " ".join(f"U+{ord(ch):04X}" for ch in sorted(found))
    if canonical_text(text) != text or (name and canonical_name(text) != text):
        return "no fixed point"
    return None


def a_line(text: str) -> bool:
    """Whether a line holds no character a terminal obeys, but those `kept_in_line` names."""
    kept = kept_in_line(text)
    return not outside(text, line=True) and all(
        i in kept or unicodedata.category(ch) not in LINE_UNSAFE for i, ch in enumerate(text)
    )


CONTACT_DEVICE = re.compile(r"homeassistant/device/.*/contact_([0-9a-f]{8})[0-9a-f]*/config")
HOMIE_ECHO = re.compile(rf"{HOMIE_BASE}/[0-9a-f]{{64}}/send")
HOMIE_NAME = re.compile(rf"{HOMIE_BASE}/[0-9a-f]{{64}}/\$name")


def mesh_names(topic: str, value: Any) -> Iterator[str]:
    """The names from the mesh a message carries: under a name's key in the gateway's documents
    and events, a Homie node's `$name`, a contact's device name without its key's digits."""
    if topic.startswith(f"{NODE}/") and not topic.startswith(f"{NODE}/homeassistant/"):
        yield from (text for where, text in strings(value) if where in NAME_KEYS)
    elif HOMIE_NAME.fullmatch(topic):
        yield value
    elif (device := CONTACT_DEVICE.fullmatch(topic)) is not None:
        yield value["dev"]["name"].removesuffix(f" ({device.group(1)})")


def mqtt_leaks(messages: list[tuple[str, bytes, bool]], *, clean: bool) -> list[str]:
    leaks = []
    for topic, payload, _ in messages:
        if not (topic.isascii() and topic.isprintable()):
            leaks.append(f"topic {topic!r}")
        if not payload:  # an empty retained message clears its topic
            continue
        try:
            value = parsed(topic, payload)
        except ValueError as exc:  # also UnicodeDecodeError
            leaks.append(f"{topic}: {exc}: {payload[:80]!r}")
            continue
        where = topic.rsplit("/", 1)[-1]
        echo = topic.startswith(f"{NODE}/homeassistant/draft/")
        for under, text in strings(value, where):
            # `prepare_text`, always: a text the gateway sends, and Homie's echo of it
            sent = (topic == f"{NODE}/delivery" and under == "text") or HOMIE_ECHO.fullmatch(topic)
            if any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
                leaks.append(f"{topic} {under}: a lone surrogate {text!r}")
            elif (sent or (clean and not echo)) and (why := canonical(under, text)):
                leaks.append(f"{topic} {under}: {why}: {text!r}")
        leaks += [
            f"{topic}: a name of {len(name.encode())} bytes: {name!r}"
            for name in mesh_names(topic, value)
            if isinstance(name, str) and len(name.encode()) > MAX_NAME_BYTES
        ]
        if topic.endswith("/manage_contacts/config"):
            labels = value["cmps"]["add_node"]["options"]
            leaks += [f"{topic} label: {label!r}" for label in labels if not a_line(label)]
    return leaks


def record_name(raw: bytes, *, clean: bool) -> str:
    """A name as the record says the gateway takes it from the radio (Lengths and the codec): the
    radio's 31 bytes up to a NUL, U+FFFD for what is not UTF-8 but nothing for a sequence cut at
    the end, cut between whole characters; canonical with the setting."""
    name = cut_utf8(decoded(raw[:MAX_NAME_BYTES].split(b"\x00", 1)[0]), MAX_NAME_BYTES)
    return canonical_name(name) if clean else name


def expected_names(*, clean: bool) -> tuple[dict[str, str], dict[str, str]]:
    """The name of each contact and of each heard node, by key, as the gateway should publish it:
    the radio's records, the adverts that renamed contacts, the adds."""
    contacts = {key(i).hex(): record_name(as_bytes(n), clean=clean) for i, n in enumerate(NAMES)}
    for i in range(RENAMED):
        contacts[key(i).hex()] = record_name(advert_name_bytes(renamed(i), None), clean=clean)
    contacts[SENDER.public_key.hex()] = record_name(SENDER.name_bytes, clean=clean)
    nodes = {
        heard_key(i).hex(): record_name(advert_name_bytes(heard(i), None), clean=clean)
        for i in range(len(NAMES))
    }
    contacts[LINK_KEY] = contact_name(LINK_NAME)
    for i in (ADDED_BY_SELECT, ADDED_BY_LABEL):  # written as an add writes it, read back
        contacts[heard_key(i).hex()] = record_name(
            contact_name(nodes[heard_key(i).hex()]).encode(), clean=clean
        )
    return contacts, nodes


def name_leaks(bus: OnTheBroker, *, clean: bool) -> list[str]:
    """Each contact's latest document and each heard node's events name its key as expected."""
    contacts, nodes = expected_names(clean=clean)
    latest: dict[str, bytes] = {}
    for topic, payload, _ in bus.out():
        k = topic.removeprefix(f"{NODE}/contacts/")
        if k != topic and "/" not in k:
            latest[k] = payload
    leaks = [f"no document of contact {k[:12]}" for k in sorted(set(contacts) - set(latest))]
    for k, payload in latest.items():
        name = json.loads(payload).get("name") or "" if payload else None
        wanted = None if k == key(REMOVED).hex() else contacts.get(k)  # its document cleared
        if name != wanted:
            leaks.append(f"contacts/{k[:12]}: {name!r}, not {wanted!r}")
    return leaks + [
        f"node {event['key'][:12]}: {name!r}, not {nodes.get(event['key'])!r}"
        for event in bus.documents(f"{NODE}/node")
        if (name := event.get("name") or "") != nodes.get(event["key"])
    ]


def log_leaks(records: list[logging.LogRecord]) -> list[str]:
    return [
        f"{r.name} {r.levelname}: {r.getMessage()!r}"
        for r in records
        if r.name.startswith("meshcore_home_gateway") and not r.getMessage().isprintable()
    ]


def written_names(emulated: EmulatedRadio) -> dict[bytes, list[bytes]]:
    """The names the gateway wrote to the radio's table, by key."""
    written: dict[bytes, list[bytes]] = {}
    for p in emulated.received:
        if p[0] == Command.ADD_UPDATE_CONTACT:
            written.setdefault(p[1:33], []).append(p[100:132].split(b"\x00", 1)[0])
    return written


def radio_leaks(emulated: EmulatedRadio) -> list[str]:
    """What the gateway wrote to the radio: texts canonical, names canonical in 31 bytes. But the
    name of the protected contact: the write of its favourite flag writes back the name it read,
    which the radio keeps as it came."""
    texts = [t.text for t in emulated.texts] + [t for _, t, _ in emulated.channel_texts]
    leaks = [f"text: {why}: {t!r}" for t in texts if (why := canonical("text", t))]
    for k, names in written_names(emulated).items():
        for raw in names:
            if k == SENDER.public_key and raw == SENDER.name_bytes:
                continue
            name = raw.decode()  # raises where it is no UTF-8
            if (why := canonical("name", name)) or len(raw) > MAX_NAME_BYTES:
                leaks.append(f"contact name of {k.hex()[:12]}: {why}: {name!r}")
    return leaks + [
        f"radio name: {why}: {p[1:]!r}"
        for p in emulated.received
        if p[0] == Command.SET_ADVERT_NAME and (why := canonical("name", p[1:].decode()))
    ]


def history_leaks(state_dir: Path, *, clean: bool) -> list[str]:
    db = sqlite3.connect(f"{(state_dir / 'history.sqlite3').as_uri()}?mode=ro", uri=True)
    try:
        names: list[str] = [
            n
            for (n,) in db.execute("SELECT name FROM message UNION ALL SELECT name FROM node")
            if n is not None
        ]
        texts: list[str] = [t for (t,) in db.execute("SELECT text FROM message")]
    finally:
        db.close()
    leaks = [
        f"history name of {len(n.encode())} bytes: {n!r}"
        for n in names
        if len(n.encode()) > MAX_NAME_BYTES
    ]
    if clean:
        leaks += [f"history name: {why}: {n!r}" for n in names if (why := canonical("name", n))]
        leaks += [f"history text: {why}: {t!r}" for t in texts if (why := canonical("text", t))]
    return leaks


def history_rows(state_dir: Path) -> list[tuple[Any, ...]]:
    db = sqlite3.connect(f"{(state_dir / 'history.sqlite3').as_uri()}?mode=ro", uri=True)
    try:
        return db.execute(
            "SELECT at, direction, kind, contact_key, channel_index, name, text FROM message "
            "ORDER BY id"
        ).fetchall()
    finally:
        db.close()


def state_leaks(state_dir: Path) -> list[str]:
    stored = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    return [f"state.json {k}: {why}: {t!r}" for k, t in strings(stored) if (why := canonical(k, t))]


def cli_leaks(outputs: dict[str, str]) -> list[str]:
    """Every line a line, a tab between the fields of a list; a contact or node of `contacts
    list` in six fields, the name the last."""
    leaks = [
        f"{command}: {line!r}"
        for command, out in outputs.items()
        for line in out.splitlines()
        if not all(a_line(field) for field in line.split("\t"))
        or (line.startswith(("contact\t", "node\t")) and line.count("\t") != 5)
    ]
    for row in csv.DictReader(io.StringIO(outputs["history export --format csv"])):
        leaks += [f"csv: {row[c]!r}" for c in ("name", "text") if csv_cell(row[c]) != row[c]]
    return leaks


def dashboard_leaks(yaml: str) -> list[str]:
    allowed = set(TEMPLATE.read_text(encoding="utf-8")) | set(string.printable) - set("\x0b\x0c\r")
    return [f"dashboard: {ch!r} U+{ord(ch):04X}" for ch in sorted(set(yaml) - allowed)]


# --- the scans ----------------------------------------------------------------------------------


def scan(
    tmp_path: Path,
    broker: Broker,
    capsys: pytest.CaptureFixture[str],
    *,
    clean: bool,
) -> tuple[list[str], OnTheBroker, Path, EmulatedRadio]:
    """The corpus through a fresh service; the leaks the ways out show, with what the broker
    carried, the state directory and the radio."""
    emulated = radio()
    state_dir, config_file = tmp_path / "state", tmp_path / "config.toml"
    state_dir.mkdir()
    bus = OnTheBroker(broker)
    c, s = ["--config", str(config_file)], ["--state-dir", str(state_dir)]
    try:
        with TcpRadioServer(emulated) as server:
            config = configuration(config_file, broker, server.port, clean=clean)
            listening = Listening(config_file)

            def command(*argv: str) -> str:
                return both(capsys, *argv, *c)

            async def run() -> dict[str, str]:
                async with service(config, state_dir):
                    await listening.subscribed(bus)
                    outputs = await feed(bus, server, emulated, command, clean=clean)
                    read = await asyncio.to_thread(command_line, capsys, config_file, state_dir)
                    return outputs | read

            try:
                outputs = asyncio.run(run())
            finally:
                listened = listening.printed()
            outputs["listen"] = listened
            # the radio's table, which keeps names as they came
            tcp = ["--tcp", f"127.0.0.1:{server.port}"]
            outputs["probe"] = both(capsys, "probe", *tcp, *c, *s)
            outputs["probe --json"] = both(capsys, "probe", "--json", *tcp, *c, *s)
            for listed in ("channels", "contacts", "profile"):
                outputs[f"probe --list {listed}"] = both(
                    capsys, "probe", "--list", listed, *tcp, *c, *s
                )
        dashboard, outputs["dashboard notes"] = cli(capsys, "dashboard", *c, *s)
    finally:
        bus.close()
    assert listened.count(f'"{NODE}/received"') >= 2 * len(TEXTS), "listen saw the texts"
    assert listened.count(f'"{NODE}/telemetry"'), "listen saw the telemetry event"
    assert len(dashboard) > 100_000, "the dashboard's YAML"
    assert all(outputs[k] for k in outputs if k.startswith(("contacts add", "contacts remove")))
    # the heard nodes added: written as an add writes them, a name and not the key's digits
    written = written_names(emulated)
    _, nodes = expected_names(clean=clean)
    for i in (ADDED_BY_SELECT, ADDED_BY_LABEL):
        name = contact_name(nodes[heard_key(i).hex()])
        assert name, i
        assert name != heard_key(i).hex()[:12], name
        assert set(written[heard_key(i)]) == {name.encode()}
    leaks = mqtt_leaks(bus.out(), clean=clean) + name_leaks(bus, clean=clean)
    leaks += radio_leaks(emulated) + cli_leaks(outputs) + dashboard_leaks(dashboard)
    leaks += history_leaks(state_dir, clean=clean)
    if clean:
        leaks += state_leaks(state_dir)
    return leaks, bus, state_dir, emulated


def no_leak(leaks: list[str]) -> None:
    assert not leaks, f"{len(leaks)} leaks:\n" + "\n".join(leaks)


def received_texts(bus: OnTheBroker) -> set[str]:
    return {e["text"] for e in bus.documents(f"{NODE}/received") if e["channel_index"] is None}


@pytest.mark.broker
def test_with_clean_received_the_ways_out_hold_canonical_text(
    tmp_path: Path,
    broker: Broker,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    leaks, bus, _, _ = scan(tmp_path, broker, capsys, clean=True)
    no_leak(leaks + log_leaks(caplog.records))
    direct = received_texts(bus) - {f"status {canonical_text(as_text(t))}" for t in TEXTS}
    assert direct >= {canonical_text(as_text(t)) for t in TEXTS} - {""}


@pytest.mark.broker
def test_without_clean_received_texts_leave_as_they_came_and_the_sinks_still_encode(
    tmp_path: Path,
    broker: Broker,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    leaks, bus, _, _ = scan(tmp_path, broker, capsys, clean=False)
    no_leak(leaks + log_leaks(caplog.records))
    assert {as_text(t) for t in TEXTS} <= received_texts(bus)
    # a device name kept with an override counts as taken: it shows the key's digits (an empty
    # payload removes a contact's device)
    overridden = 0
    for topic, payload, _ in bus.all():
        if (device := CONTACT_DEVICE.fullmatch(topic)) is not None and payload:
            name = json.loads(payload)["dev"]["name"]
            assert DIRECTION_FORMATTING.isdisjoint(name) or name.endswith(f" ({device[1]})"), name
            overridden += not DIRECTION_FORMATTING.isdisjoint(name)
    assert overridden


@pytest.mark.broker
def test_a_start_with_clean_received_publishes_canonical_what_a_start_without_it_kept(
    tmp_path: Path,
    broker: Broker,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The history and the state file a start without the setting wrote, and the radio's table
    as it left it: a start with the setting publishes them canonical, live and retained, and the
    history's rows stay as they came."""
    caplog.set_level(logging.DEBUG)
    leaks, _, state_dir, emulated = scan(tmp_path, broker, capsys, clean=False)
    no_leak(leaks)
    rows = history_rows(state_dir)
    assert any(canonical_text(text) != text for *_, text in rows)
    bus = OnTheBroker(broker)
    try:
        with TcpRadioServer(emulated) as server:
            config = configuration(tmp_path / "config.toml", broker, server.port, clean=True)

            async def run() -> None:
                async with service(config, state_dir):
                    await bus.until(
                        lambda: any(not r for _, r in bus.on(f"{NODE}/history")),
                        "the history document",
                    )
                    bus.publish("homeassistant/status", "online")
                    await bus.quiet(HOMIE_SETTLE_S + 0.5)

            asyncio.run(run())
    finally:
        bus.close()
    late = OnTheBroker(broker)  # what the broker kept, as a client that comes later reads it
    try:
        asyncio.run(late.quiet())
    finally:
        late.close()
    live = [m for m in bus.out() if not m[2]]
    leaks = mqtt_leaks(live, clean=True) + mqtt_leaks(late.out(), clean=True)
    no_leak(leaks + state_leaks(state_dir) + log_leaks(caplog.records))
    assert history_rows(state_dir) == rows
    # the newest messages kept before, each shown as its row canonical, those that came hostile
    # too: none left out
    (document,) = late.documents(f"{NODE}/history")
    assert document["total"] == observer.RECENT_MESSAGES
    by_row: dict[tuple[Any, ...], list[tuple[str, str | None, str]]] = {}
    for at, direction, kind, contact, channel, name, text in rows:
        shown = (canonical_text(text), name and canonical_name(name), text)
        by_row.setdefault((iso(at), direction, kind, contact, channel), []).append(shown)
    shown_hostile = 0
    for m in document["messages"]:
        row = (m["at"], m["direction"], m["kind"], m["contact_key"], m["channel_index"])
        found = by_row.get(row, [])
        assert (m["text"], m["name"]) in [(text, name) for text, name, _ in found], m
        shown_hostile += any(text == m["text"] != raw for text, _, raw in found)
    assert shown_hostile
