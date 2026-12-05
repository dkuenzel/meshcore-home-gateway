"""An end-to-end scan of the text the gateway did not write (ADR 0034, #254).

The corpus goes in through the emulated radio and through the bus, the whole service runs as
`run` starts it (`wiring.serve`: the MQTT client, Home Assistant's discovery, Homie, the history
and the state file) on a private broker, and every way out is read for characters that the
record does not let reach it: with `[messages] clean_received` on and off, and after a start
with it on over a history kept with it off.

What goes in (`feed`):

* the radio's contact table at the connect: one contact per name of `NAMES`, companions,
  repeaters, room servers and sensors; the command sender's name is hostile too;
* adverts: of contacts, which rename them, and of nodes the radio does not hold (heard nodes);
* a direct message per text of `TEXTS`, each from a contact;
* a channel text per text that claims a name, `<name>: <text>`, on a channel whose name in the
  radio's table is hostile;
* a command per text, `status <text>`, from the allowlisted sender;
* from the bus: texts to send to a channel and to a companion, a draft of Home Assistant's chat
  and its press, a contact link that claims a name and the label of a heard node (*Add heard
  node*), both added during a window of Enrolling, and the removal of a contact.

Telemetry is off: a CayenneLPP answer carries numbers only, no text (`core/lpp.py`).

What comes out, and what each way out may hold, is `WAYS_OUT`: each has its check below. Two
ways out are Home Assistant's own and need it: its device registry, which takes the device names
that the discovery here carries, and the frontend's Markdown pipeline, which `make ha-markdown`
runs on every card with the contract tests' own hostile names (ADR 0034). The real firmware is
not run here: the emulated radio answers as companion-v1.18.0's source says, and hands over any
bytes, as the firmware checks no UTF-8 (ADR 0034).
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import json
import logging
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

from meshcore_home_gateway import announcer, inbox, observer
from meshcore_home_gateway.cli import main
from meshcore_home_gateway.config import Config, parse_config
from meshcore_home_gateway.core.untrusted import (
    DIRECTION_FORMATTING,
    DROPPED,
    LINE_UNSAFE,
    canonical_name,
    canonical_text,
    csv_cell,
    kept_in_line,
)
from meshcore_home_gateway.mqtt import homie
from meshcore_home_gateway.protocol.codec import MAX_NAME_BYTES, MAX_TEXT_BYTES
from meshcore_home_gateway.protocol.codes import Command
from meshcore_home_gateway.radio import session
from meshcore_home_gateway.wiring import serve
from tests.conftest import SKIP_BROKER, Broker, free_port, start_mosquitto, stop_mosquitto
from tests.hostile_corpus import HOSTILE, LEGITIMATE, LONG, NEUTRAL, RAW
from tests.radio_emulator import (
    EmulatedContact,
    EmulatedRadio,
    TcpRadioServer,
    advert_name_bytes,
)

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "src" / "meshcore_home_gateway" / "dashboard.yaml"
NODE = "meshcore/radio1"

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
# the command sender, a contact target too: a name with an escape and an override
SENDER = EmulatedContact(bytes.fromhex("a1" * 32), "\x1b[31mAl\u202eice")
CHANNEL_NAME = "Fa\u202emily\x1b[0m"  # the radio's table names channel 1 so
TYPES = (1, 2, 3, 4)  # companion, repeater, room server, sensor
RENAMED = 7  # the first contacts rename themselves with an advert, to hostile names
# from the bus: texts to send (index into TEXTS), a draft, the name a contact link claims
SENT = [i for i, t in enumerate(TEXTS) if isinstance(t, str) and t in HOSTILE][:4]
DRAFT = "\x1b[2JAl\u202eice\u200b\u200b, a draft"
LINK_NAME = "\u202eecilA\x1b[2J\U000e0041"
LINK_KEY = "e1" * 32
CHANNEL_ROOM = 165  # bytes of a channel text in a frame of the radio (176 bytes, 11 before it)
HOMIE_SETTLE_S = 1.0  # Homie describes the nodes again this long after a change (5 s)

# --- the ways out, and what each may hold --------------------------------------------------------

# Canonical text (`clean_received` on): a fixed point of `canonical_text`, and of
# `canonical_name` where it is a name; so none of DROPPED (C0 and C1 controls but the line feed,
# DEL, the explicit direction formatting characters, the byte order mark, the interlinear
# annotation characters, unassigned default ignorables), tags only in the three subdivision flags,
# a character that draws as nothing only alone between two visible ones (or a direction mark at an
# edge), one variation selector after a visible base, at most 30 marks on a letter, no run of
# spaces. A line (the command line, a label, a CSV cell): no control, format or separator
# character (LINE_UNSAFE) but a joiner inside a sequence and the tags of a flag (`kept_in_line`).
WAYS_OUT = {
    "mqtt": "every message on the broker: the gateway's documents and events, Home Assistant's "
    "discovery and its drafts, Homie. Always: an ASCII topic, UTF-8, JSON that parses strictly, "
    "no byte order mark, no lone surrogate, the labels of *Add heard node* lines, a text sent "
    "canonical. On: every string canonical, but a draft's echo: Home Assistant's own text, back "
    "to the field it came from as it was written (drafts.py); its press sends it canonical. Off: "
    "names and received texts as they came; a contact's device name that keeps a direction "
    "override ends with its key's first digits",
    "log": "every record of the gateway's loggers, at debug level: printable, as %r writes a "
    "name or a text (no control, format or separator character, no line break)",
    "radio": "what the gateway writes to the radio: texts canonical, names canonical in 31 bytes, "
    "whatever the setting; but a name the radio's table held for the key, which a write that "
    "keeps a record writes back as the radio keeps it",
    "history": "the rows of history.sqlite3: canonical with the setting, as they came without; a "
    "start with the setting publishes those of a start without it canonical and keeps them",
    "state": "state.json: no character of DROPPED with the setting",
    "cli": "listen, contacts list, contacts list --json, status --json, enrolling, history export "
    "(jsonl, csv), probe, probe --json and probe --list channels, contacts and profile: every "
    "field of a line a line, a tab between the fields; a CSV cell of a text also guarded",
    "dashboard": "`dashboard`'s YAML: no character the template and ASCII do not hold, whatever "
    "the setting: names reach the cards only through Home Assistant's states",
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


def radio() -> EmulatedRadio:
    contacts = [node(key(i), n, TYPES[i % 4]) for i, n in enumerate(NAMES)]
    return EmulatedRadio(
        contacts=[SENDER, *contacts],
        channels={0: "Public", 1: CHANNEL_NAME},
        max_contacts=4 * len(contacts),  # DEVICE_INFO reports half
        ack_round_trip_ms=0,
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
        "[telemetry]\nenabled = false\n"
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
    delays that spread the documents are not what this scan is about."""
    monkeypatch.setattr(inbox, "RECEIVED_PER_SENDER_BURST", 1000.0)
    monkeypatch.setattr(inbox, "RECEIVED_PER_CHANNEL_BURST", 1000.0)
    monkeypatch.setattr(observer, "NODE_EVENTS_BURST", 1000.0)
    monkeypatch.setattr(observer, "NODES_DOCUMENT_INTERVAL_S", 0.0)
    monkeypatch.setattr(announcer, "DISCOVERY_DELAY_S", (0.0, 0.0))
    monkeypatch.setattr(announcer, "ANNOUNCE_MIN_INTERVAL_S", 0)
    monkeypatch.setattr(session, "CONTACTS_REFRESH_DELAY_S", 0.05)
    monkeypatch.setattr(homie, "SETTLE_S", HOMIE_SETTLE_S)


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
        return [json.loads(payload) for payload, _ in self.on(topic)]

    def publish(self, topic: str, payload: str) -> None:
        self.requests.add((topic, payload.encode()))
        self.client.publish(topic, payload, qos=1).wait_for_publish(5)

    def out(self) -> list[tuple[str, bytes, bool]]:
        """What the gateway published."""
        return [m for m in self.all() if (m[0], m[1]) not in self.requests]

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


async def feed(bus: OnTheBroker, server: TcpRadioServer, emulated: EmulatedRadio) -> None:
    """The corpus, by every way in, each step once the gateway took the one before."""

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
    for i, name in enumerate(NAMES):
        heard = node(heard_key(i), name, TYPES[i % 4], last_advert=now - 600)
        server.call(partial(emulated.send_advert, heard, timestamp=now - 60))
    for i in range(RENAMED):
        renamed = node(key(i), HOSTILE[i], TYPES[i % 4])
        server.call(partial(emulated.send_advert, renamed, timestamp=now - 30))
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
    # commands once the connect is over: one fetched while connecting is judged unverified
    for i, text in enumerate(TEXTS):
        command = (b"status " + as_bytes(text))[:MAX_TEXT_BYTES]
        server.call(
            partial(emulated.queue_direct_message, SENDER.public_key[:6], command, now - 100 + i)
        )
    await bus.until(
        lambda: received(lambda e: e["sender_key"] == SENDER.public_key.hex()) == len(TEXTS),
        "each command judged",
    )
    await from_the_bus(bus)


async def from_the_bus(bus: OnTheBroker) -> None:
    """The requests from the bus: texts to send, a draft and its press, Enrolling with two adds,
    a removal; each until its result came."""

    def documents(topic: str) -> list[Any]:
        return bus.documents(f"{NODE}/{topic}")

    companion = key(TYPES.index(1)).hex()
    for i in SENT[:2]:
        bus.publish(f"{NODE}/send/family", as_text(TEXTS[i]))
    for i in SENT[2:4]:
        bus.publish(f"{NODE}/contacts/{companion}/send", as_text(TEXTS[i]))
    draft = f"{NODE}/homeassistant/draft/target/family"
    bus.publish(f"{draft}/request", json.dumps({"text": DRAFT}))
    await bus.until(lambda: {"text": DRAFT} in bus.documents(draft), "the draft's echo")
    bus.publish(f"{draft}/request", json.dumps({"send": True}))
    bus.publish(f"{NODE}/advert/send", json.dumps({"enrolling": "on", "id": "scan"}))
    await bus.until(lambda: any(d["state"] == "on" for d in documents("enrolling")), "Enrolling")
    link = f"meshcore://contact/add?public_key={LINK_KEY}&name={quote(LINK_NAME)}&type=1"
    bus.publish(f"{NODE}/add_contact", json.dumps({"contact": link, "id": "link"}))
    # a label that *Add heard node* offers, of a node whose name is hostile
    hostile = {heard_key(i).hex()[:12]: i for i, n in enumerate(NAMES) if n in HOSTILE}
    label = next(label for label in discovery_labels(bus) if label[:12] in hostile)
    bus.publish(f"{NODE}/homeassistant/add_node", label)
    removed = key(NAMES.index(HOSTILE[2])).hex()
    bus.publish(f"{NODE}/contacts/{removed}/remove", json.dumps({"id": "remove"}))
    wanted = {("added", LINK_KEY), ("added", heard_key(hostile[label[:12]]).hex())}
    await bus.until(
        lambda: (
            {(e["event_type"], e["key"]) for e in documents("contact")}
            >= wanted | {("removed", removed)}
        ),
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
            == len(SENT) + 1
        ),
        "each text sent, the draft's too",
    )
    await bus.until(
        lambda: any(d["added_total"] == 2 for d in documents("enrolling")),
        "Enrolling lists the adds",
    )
    homie_name = f"homie/meshcore-radio1/{LINK_KEY}/$name"
    await bus.until(lambda: bool(bus.on(homie_name)), "Homie's node of the add")
    await bus.quiet(HOMIE_SETTLE_S + 0.5)


def discovery_labels(bus: OnTheBroker) -> list[str]:
    """The options of *Add heard node*, as its latest discovery has them."""
    topic = "homeassistant/device/meshcore_home_gateway_radio1/manage_contacts/config"
    documents = bus.documents(topic)
    return list(documents[-1]["cmps"]["add_node"]["options"]) if documents else []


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


def cli(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    """The output of one command, standard output and error."""
    main(list(argv))
    out, err = capsys.readouterr()
    return out + err


def command_line(
    capsys: pytest.CaptureFixture[str], config: Path, state_dir: Path
) -> dict[str, str]:
    """What the commands print that read the broker and the history, while the service runs."""
    c, s = ["--config", str(config)], ["--state-dir", str(state_dir)]
    return {
        "contacts list": cli(capsys, "contacts", "list", *c),
        "contacts list --json": cli(capsys, "contacts", "list", "--json", *c),
        "status --json": cli(capsys, "status", "--json", *c),
        "enrolling": cli(capsys, "enrolling", *c),
        "history export": cli(capsys, "history", "export", *s),
        "history export --format csv": cli(capsys, "history", "export", "--format", "csv", *s),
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
    """A payload as a consumer reads it: UTF-8, without a byte order mark (Homie), JSON if it is
    an object or a list but on Homie's topics, whose values are text; raises where it is none of
    these."""
    text = payload.decode("utf-8")
    if text.startswith("\ufeff"):
        raise ValueError("a byte order mark")
    if not topic.startswith("homie/") and text[:1] in ("{", "["):
        return json.loads(text, parse_constant=_no_constant)
    return text


def canonical(where: str, text: str) -> bool:
    name = where in NAME_KEYS or where.endswith("$name")
    return canonical_text(text) == text and (not name or canonical_name(text) == text)


def a_line(text: str) -> bool:
    """Whether a line holds no character a terminal obeys, but those `kept_in_line` names."""
    kept = kept_in_line(text)
    return all(
        i in kept or unicodedata.category(ch) not in LINE_UNSAFE for i, ch in enumerate(text)
    )


def mqtt_leaks(messages: list[tuple[str, bytes, bool]], *, clean: bool) -> list[str]:
    leaks = []
    for topic, payload, _ in messages:
        if not (topic.isascii() and topic.isprintable()):
            leaks.append(f"topic {topic!r}")
        try:
            value = parsed(topic, payload)
        except ValueError as exc:  # also UnicodeDecodeError
            leaks.append(f"{topic}: {exc}: {payload[:80]!r}")
            continue
        where = topic.rsplit("/", 1)[-1]
        echo = topic.startswith(f"{NODE}/homeassistant/draft/")
        for under, text in strings(value, where):
            sent = topic == f"{NODE}/delivery" and under == "text"  # `prepare_text`, always
            if any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
                leaks.append(f"{topic} {under}: a lone surrogate {text!r}")
            elif (sent or (clean and not echo)) and not canonical(under, text):
                leaks.append(f"{topic} {under}: {text!r}")
        if topic.endswith("/manage_contacts/config"):
            labels = value["cmps"]["add_node"]["options"]
            leaks += [f"{topic} label: {label!r}" for label in labels if not a_line(label)]
    return leaks


def log_leaks(records: list[logging.LogRecord]) -> list[str]:
    return [
        f"{r.name} {r.levelname}: {r.getMessage()!r}"
        for r in records
        if r.name.startswith("meshcore_home_gateway") and not r.getMessage().isprintable()
    ]


def held_names() -> dict[bytes, set[bytes]]:
    """The names the radio's table held for each key, as the radio holds them: its records and the
    adverts that renamed them."""
    held = {SENDER.public_key: {SENDER.name_bytes}}
    held |= {key(i): {as_bytes(name)[:MAX_NAME_BYTES]} for i, name in enumerate(NAMES)}
    for i in range(RENAMED):
        held[key(i)].add(advert_name_bytes(node(key(i), HOSTILE[i], TYPES[i % 4]), None))
    return held


def radio_leaks(emulated: EmulatedRadio) -> list[str]:
    """What the gateway wrote to the radio: texts canonical, names canonical in 31 bytes. But a
    name the radio's table held for the key: a write that keeps a record (the favourite flag of
    a protected contact) writes back the name it read, which the radio keeps as it came."""
    leaks = [f"text {t.text!r}" for t in emulated.texts if canonical_text(t.text) != t.text]
    leaks += [f"channel text {t!r}" for _, t, _ in emulated.channel_texts if canonical_text(t) != t]
    held = held_names()
    for p in emulated.received:
        if p[0] == Command.ADD_UPDATE_CONTACT:
            raw = p[100:132].split(b"\x00", 1)[0]
            if raw in held.get(p[1:33], set()):
                continue
            name = raw.decode()  # raises where it is no UTF-8
            if canonical_name(name) != name or len(raw) > MAX_NAME_BYTES:
                leaks.append(f"contact name {name!r}")
        elif p[0] == Command.SET_ADVERT_NAME:
            name = p[1:].decode()
            if canonical_name(name) != name:
                leaks.append(f"radio name {name!r}")
    return leaks


def history_rows(state_dir: Path) -> list[tuple[Any, ...]]:
    db = sqlite3.connect(f"{(state_dir / 'history.sqlite3').as_uri()}?mode=ro", uri=True)
    try:
        return db.execute("SELECT id, direction, name, text FROM message ORDER BY id").fetchall()
    finally:
        db.close()


def history_leaks(state_dir: Path) -> list[str]:
    db = sqlite3.connect(f"{(state_dir / 'history.sqlite3').as_uri()}?mode=ro", uri=True)
    try:
        texts = [r for row in db.execute("SELECT name, text FROM message") for r in row]
        names = [r[0] for r in db.execute("SELECT name FROM node")]
    finally:
        db.close()
    return [f"history {t!r}" for t in texts + names if t is not None and canonical_text(t) != t]


def state_leaks(state_dir: Path) -> list[str]:
    stored = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    return [f"state.json {k}: {t!r}" for k, t in strings(stored) if not DROPPED.isdisjoint(t)]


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
    allowed = set(TEMPLATE.read_text(encoding="utf-8")) | set(string.printable)
    return [f"dashboard: {ch!r} U+{ord(ch):04X}" for ch in sorted(set(yaml) - allowed)]


# --- the scans ----------------------------------------------------------------------------------


def scan(
    tmp_path: Path,
    broker: Broker,
    capsys: pytest.CaptureFixture[str],
    *,
    clean: bool,
) -> tuple[list[str], OnTheBroker, Path, EmulatedRadio]:
    """The corpus through a fresh service; the leaks every way out shows, with what the broker
    carried, the state directory and the radio."""
    emulated = radio()
    state_dir, config_file = tmp_path / "state", tmp_path / "config.toml"
    state_dir.mkdir()
    bus = OnTheBroker(broker)
    try:
        with TcpRadioServer(emulated) as server:
            config = configuration(config_file, broker, server.port, clean=clean)
            listening = Listening(config_file)

            async def run() -> dict[str, str]:
                async with service(config, state_dir):
                    await listening.subscribed(bus)
                    await feed(bus, server, emulated)
                    return await asyncio.to_thread(command_line, capsys, config_file, state_dir)

            try:
                outputs = asyncio.run(run())
            finally:
                listened = listening.printed()
            outputs["listen"] = listened
            # the radio's table, which keeps names as they came
            c, s = ["--config", str(config_file)], ["--state-dir", str(state_dir)]
            tcp = ["--tcp", f"127.0.0.1:{server.port}"]
            outputs["probe"] = cli(capsys, "probe", *tcp, *c, *s)
            outputs["probe --json"] = cli(capsys, "probe", "--json", *tcp, *c, *s)
            for listed in ("channels", "contacts", "profile"):
                outputs[f"probe --list {listed}"] = cli(
                    capsys, "probe", "--list", listed, *tcp, *c, *s
                )
        outputs["dashboard"] = dashboard = cli(capsys, "dashboard", *c, *s)
    finally:
        bus.close()
    assert listened.count(f'"{NODE}/received"') >= 2 * len(TEXTS), "listen saw the texts"
    leaks = mqtt_leaks(bus.out(), clean=clean) + radio_leaks(emulated) + cli_leaks(outputs)
    leaks += dashboard_leaks(dashboard.split("\n# ", 1)[0])
    if clean:
        leaks += history_leaks(state_dir) + state_leaks(state_dir)
    return leaks, bus, state_dir, emulated


def received_texts(bus: OnTheBroker) -> set[str]:
    return {e["text"] for e in bus.documents(f"{NODE}/received") if e["channel_index"] is None}


@pytest.mark.broker
def test_with_clean_received_every_way_out_holds_canonical_text(
    tmp_path: Path,
    broker: Broker,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    leaks, bus, _, _ = scan(tmp_path, broker, capsys, clean=True)
    assert leaks + log_leaks(caplog.records) == []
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
    assert leaks + log_leaks(caplog.records) == []
    assert {as_text(t) for t in TEXTS} <= received_texts(bus)
    # a device name kept with an override counts as taken: it shows the key's digits (an empty
    # payload removes a contact's device)
    overridden = 0
    for topic, payload, _ in bus.all():
        if "/contact_" in topic and topic.endswith("/config") and payload:
            name = json.loads(payload)["dev"]["name"]
            digits = topic.split("/contact_")[1][:8]
            assert DIRECTION_FORMATTING.isdisjoint(name) or name.endswith(f" ({digits})"), name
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
    assert leaks == []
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
    assert any(retained for *_, retained in late.all())
    live = [m for m in bus.out() if not m[2]]
    leaks = mqtt_leaks(live, clean=True) + mqtt_leaks(late.out(), clean=True)
    assert leaks + state_leaks(state_dir) + log_leaks(caplog.records) == []
    assert history_rows(state_dir) == rows
