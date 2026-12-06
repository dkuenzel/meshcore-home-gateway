"""An end-to-end scan of the text the gateway did not write (ADR 0034, #254).

The corpus goes in through the emulated radio, the bus and the command line, the whole service
runs as `run` starts it (`wiring.serve`: the MQTT client, Home Assistant's discovery, Homie,
telemetry, the history and the state file) on a private broker, and each way out that `WAYS_OUT`
names is read for characters that the record does not let reach it: with `[messages]
clean_received` on and off, and after a start with it on over a history kept with it off.

What the record lets through is written out here, not taken from `core.untrusted`, so that a
wrong rule there fails the scan as well as a sink that passes it by: the characters canonical
text never holds (`NEVER`, the tags of the three flags), the bounds of the repertoire
(`unbounded`), what a line never holds (`STEERS`, `LINE_CATEGORIES`), the formula guard of a CSV
cell (`a_formula`) and how a name is decoded from the radio's bytes (`record_name`). Taken from
the module, and checked by those rules in turn: `kept_in_line`, the joiners and tags a line keeps;
`cut_utf8`, `canonical_name` and `contact_name`, which make the expected names. The fixed points
of `canonical_text`, `canonical_name` and `csv_cell` are a second layer.

What goes in (`feed`):

* the radio's contact table at the connect: one contact per name of `NAMES`, companions,
  repeaters, room servers and sensors; the command sender's name is hostile too;
* adverts: of contacts, newer than their records, which rename them to hostile names, and of
  nodes the radio does not hold (heard nodes);
* a direct message per text of `TEXTS`, each from a contact;
* a channel text per text that claims a name, `<name>: <text>`, on a channel whose name in the
  radio's table is hostile;
* a command per text, `status <text>`, from the allowlisted sender, and commands of contacts
  with hostile names that it does not name: refused, and kept in the state file;
* a telemetry answer of the command sender, a protected companion: its `telemetry` event, which
  names it;
* from the bus: texts to send to a channel and to a companion, one over the radio's room, texts
  and bytes that are not UTF-8 on Homie's `send/set`, a draft of Home Assistant's chat and its
  press, the label of a heard node on *Add heard node*, during a window of Enrolling;
* from the command line, on the bus: `send`, `contacts add` with a contact link that claims a
  name, with a contact card whose name's bytes are not UTF-8, and with the label of a heard node,
  `contacts remove` and `contacts telemetry` of contacts with hostile names, a removal the radio
  refuses among them, and `advert`.

What comes out, and what each way out may hold, is `WAYS_OUT`: `scan` has a check under each of
its names, and fails when the two differ. The command line's other commands print no name or
text from the mesh. Not read here:

* Home Assistant's device registry, which takes the device names that the discovery here
  carries (#297), and the dashboard's cards as Home Assistant renders them: both need Home
  Assistant. The cards take names and texts only through Home Assistant's states, from the
  messages read here, and each copy of the template's `m()` removes the module's class (rule
  19, `tests/test_dashboard.py`). The contract tests render hostile names and texts of their
  own in every card, which `make ha-markdown` runs through the frontend's Markdown pipeline
  (`home-assistant/tests/test_dashboard.py`), and the corpus's names in the *Enrolling* block
  (`home-assistant/tests/test_enrolling.py`); no test renders the whole corpus in every card yet
  (#301);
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
from meshcore_home_gateway.core.commands import REFUSALS_KEPT
from meshcore_home_gateway.core.text import ELLIPSIS, contact_name, cut_utf8
from meshcore_home_gateway.core.untrusted import (
    canonical_name,
    canonical_text,
    csv_cell,
    kept_in_line,
)
from meshcore_home_gateway.mqtt import homie, manage_entities
from meshcore_home_gateway.protocol.codec import MAX_NAME_BYTES, MAX_TEXT_BYTES
from meshcore_home_gateway.protocol.codes import Command, ErrorCode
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
    advert_packet,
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
    # VS17 after a stroke, a radical and a compatibility ideograph, which are not unified
    # ideographs, and after a compatibility ideograph and an ideograph that are
    "\u31c0\U000e0100 \u2e80\U000e0100 \uf900\U000e0100 \ufa0e\U000e0100 \u6f22\U000e0101",
]
# the command sender, a contact target too: a name with an escape and an override; a neighbour
# (a path of no hops), so that telemetry asks it without waiting for its advert
SENDER = EmulatedContact(bytes.fromhex("a1" * 32), "\x1b[31mAl\u202eice", out_path_len=0)
CHANNEL_NAME = "Fa\u202emily\x1b[0m"  # the radio's table names channel 1 so
TYPES = (1, 2, 3, 4)  # companion, repeater, room server, sensor
RENAMED = 7  # the first contacts rename themselves with an advert, to hostile names
# commands of contacts the allowlist does not name, with names a rule changes: refused, and
# kept in the state file, as many as it keeps
REFUSED = [
    NAMES.index(n)
    for n in (
        "\ufeffbom",
        "Al\x01ice",
        "\x9b31mred\x9b0m",
        "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069x",
        "hi\U000e0049\U000e0047\U000e004e\U000e004f\U000e0052\U000e0045 there",
    )
][:REFUSALS_KEPT]
# from the bus: texts to send (index into TEXTS), a draft, the name a contact link claims
SENT = [i for i, t in enumerate(TEXTS) if isinstance(t, str) and t in HOSTILE][:4]
# a text to send over the radio's room, which the gateway cuts and ends with "..."
LONG_SENT = "\x1b[31m\u202e" + "\u20ac" * 70 + "\u200b\u200b\U000e0041 end"
# on Homie's send/set: a text that starts with a byte order mark, an escape, bytes that are not
# UTF-8, a text over the radio's room
HOMIE_SENT: list[bytes] = [
    b"\xef\xbb\xbfbom \x1b[2J",
    "Al\u202eice\x00".encode(),
    RAW[0],
    LONG_SENT.encode(),
]
CLI_SENT = "\x1b]8;;https://example.org/\x07link\x1b]8;;\x07 \u2066sent\u2069"
# a draft, Home Assistant's own text and not text from the mesh: its echo hands it back as it was
# written, the press sends it canonical (ADR 0034, amended); the echoes a draft topic may carry:
# the empty draft, which the gateway publishes, and this one. The gateway also cuts a draft to a
# lower `max` when the radio's room shrinks (drafts.py); the room stays here, so no cut of it.
DRAFT = "\x1b[2JAl\u202eice\u200b\u200b, a draft"
ECHOES = ({"text": ""}, {"text": DRAFT})
LINK_NAME = "\u202eecilA\x1b[2J\U000e0041"
LINK_KEY = "e1" * 32
# a contact card, the hex of an advert: its name's bytes hold an escape, an override, a byte that
# is not UTF-8 and an emoji cut at the end
CARD = EmulatedContact(
    bytes.fromhex("d1" * 32),
    "",
    1,
    raw_name=b"\x1b[2J" + "\u202e".encode() + b"Card\xff" + "\U0001f600".encode()[:3],
)
# the heard nodes added, each with a name that a rule changes and that keeps letters: on Home
# Assistant's *Add heard node* and by `contacts add` with its label
ADDED_BY_SELECT = NAMES.index("\x1b[2J\x1b[31mred")
ADDED_BY_LABEL = NAMES.index("\u202eecilA")
REMOVED = NAMES.index("\u2066evil\u2069")  # a contact `contacts remove` removes
# a contact whose removal the radio refuses: the result names it as the record has it
NOT_REMOVED = NAMES.index("line\u2028break\u2029para\x85nel")
EXCLUDED = NAMES.index("\x1b[2J\x1b[31mred")  # a companion `contacts telemetry` excludes
CHANNEL_ROOM = 165  # bytes of a channel text in a frame of the radio (176 bytes, 11 before it)
HOMIE_SETTLE_S = 1.0  # Homie describes the nodes again this long after a change (5 s)
WAIT_S = "20"  # how long a command of the command line waits for its result

# --- what the record lets through, written out (ADR 0034, The repertoire) -----------------------


def span(first: int, last: int) -> frozenset[str]:
    return frozenset(chr(c) for c in range(first, last + 1))


# The nine explicit direction formatting characters of UAX #9: embeddings, overrides, isolates.
DIRECTION_FORMATTING = span(0x202A, 0x202E) | span(0x2066, 0x2069)
# What canonical text never holds: the C0 controls but the line feed, DEL, the C1 controls, the
# line and paragraph separators (made line feeds), the nine explicit direction formatting
# characters of UAX #9, the byte order mark, the interlinear annotation characters, and the
# default-ignorable code points that Unicode 15.1.0 leaves unassigned.
NEVER = (
    span(0x00, 0x09)
    | span(0x0B, 0x1F)
    | span(0x7F, 0x9F)
    | span(0x2028, 0x2029)
    | DIRECTION_FORMATTING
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
    | DIRECTION_FORMATTING
    | frozenset("\u200e\u200f\u061c\ufeff")
    | span(0xE0001, 0xE0001)
    | span(0xE0020, 0xE007F)
)
# The general categories a line shows as a space or a \u escape: controls, format characters,
# line and paragraph separators (What each sink does: Command line).
LINE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
NEVER_OR_TAG = NEVER | TAGS

# The bounds of the repertoire. What draws as nothing, which canonical text keeps only alone
# between two visible characters: the default-ignorable format characters of Unicode 15.1.0 that
# no other rule names, the grapheme joiner, the Khmer inherent vowels and the Hangul fillers.
DRAWN_AS_NOTHING = (
    span(0x00AD, 0x00AD)  # soft hyphen
    | span(0x034F, 0x034F)  # combining grapheme joiner
    | span(0x061C, 0x061C)  # Arabic letter mark
    | span(0x115F, 0x1160)  # Hangul choseong and jungseong fillers
    | span(0x17B4, 0x17B5)  # Khmer inherent vowels
    | span(0x180E, 0x180E)  # Mongolian vowel separator
    | span(0x200B, 0x200F)  # zero-width space, non-joiner and joiner, direction marks
    | span(0x2060, 0x2064)  # word joiner, invisible operators
    | span(0x206A, 0x206F)  # deprecated format characters
    | span(0x3164, 0x3164)  # Hangul filler
    | span(0xFFA0, 0xFFA0)  # halfwidth Hangul filler
    | span(0x1BCA0, 0x1BCA3)  # shorthand format controls
    | span(0x1D173, 0x1D17A)  # musical beam, tie, slur and phrase controls
)
# One of them may also stand alone at an edge of a line or beside a space (#198).
DIRECTION_MARKS = frozenset("\u200e\u200f\u061c")
# Variation selectors 1 to 16 and the Mongolian free variation selectors: one after a visible
# base. VS17 to VS256: one, only right after a unified ideograph (Unified_Ideograph): those that
# Unicode names CJK UNIFIED IDEOGRAPH, and the twelve compatibility ideographs that are unified.
SELECTORS = span(0xFE00, 0xFE0F) | span(0x180B, 0x180D) | span(0x180F, 0x180F)
IDEOGRAPHIC_SELECTORS = span(0xE0100, 0xE01EF)
UNIFIED_COMPATIBILITY = frozenset(
    "\ufa0e\ufa0f\ufa11\ufa13\ufa14\ufa1f\ufa21\ufa23\ufa24\ufa27\ufa28\ufa29"
)
MARKS = frozenset({"Mn", "Mc", "Me"})
MARK_CAP = 30  # combining marks after one base: UAX #15's stream-safe format, \u00a713


def outside(text: str, *, name: bool = False, line: bool = False) -> set[str]:
    """The characters of `text` that the record keeps from canonical text (`line`: from a line);
    a name is on one line."""
    found = set(FLAGS.sub("", text)) & (STEERS if line else NEVER_OR_TAG)
    return found | ({"\n"} if name and "\n" in text else set())


def spacing(ch: str) -> bool:
    """A space of any kind (Zs), or the braille blank, which draws as one."""
    return ch == "\u2800" or unicodedata.category(ch) == "Zs"


def unbounded(text: str) -> str | None:
    """The first bound of the repertoire that canonical text breaks, or None: a character that
    draws as nothing alone between two visible ones, or a direction mark alone at an edge of a
    line or beside a space; one variation selector after a visible base, VS17 to VS256 only
    after a unified ideograph; at most 30 marks after a base; no run of spaces, none at an edge
    of a line. Each tag stands in a flag, which `outside` checks."""
    marks, selected = 0, False
    for i, ch in enumerate(text):
        before = text[i - 1] if i else "\n"  # an edge of a line reads as a line feed
        after = text[i + 1] if i + 1 < len(text) else "\n"
        if spacing(ch) or ch == "\n":
            if spacing(ch) and (spacing(before) or "\n" in (before, after)):
                return "a run of spaces, or a space at an edge of a line"
            marks, selected = 0, False
        elif ch in SELECTORS or ch in IDEOGRAPHIC_SELECTORS:
            if selected or not selects(before, ch):
                return f"a variation selector U+{ord(ch):04X} after {before!r}"
            selected = True
        elif ch in DRAWN_AS_NOTHING:
            if not alone(before, ch, after):
                return f"U+{ord(ch):04X} not alone between two visible characters"
        elif unicodedata.category(ch) in MARKS:
            marks += 1
            if marks > MARK_CAP:
                return f"more than {MARK_CAP} marks after a base"
        elif ch not in TAGS:
            marks, selected = 0, False
    return None


def drawn(ch: str) -> bool:
    """Whether a character draws, or belongs to one that does: a base, a mark, a selector, a
    tag; not a space, a line feed or an edge, or a character that draws as nothing."""
    return ch != "\n" and not spacing(ch) and ch not in DRAWN_AS_NOTHING


def visible_base(ch: str) -> bool:
    """Whether a character is a visible base: one that draws, and no mark, selector or tag."""
    hangs = SELECTORS | IDEOGRAPHIC_SELECTORS | TAGS
    return drawn(ch) and ch not in hangs and unicodedata.category(ch) not in MARKS


def selects(before: str, selector: str) -> bool:
    """Whether a variation selector may follow `before`: VS1 to VS16 and the Mongolian ones a
    base or its marks, VS17 to VS256 a unified ideograph (by its Unicode name, or one of the
    twelve compatibility ideographs that are unified); not a stroke, a radical or another
    compatibility ideograph."""
    if selector in IDEOGRAPHIC_SELECTORS:
        unified = unicodedata.name(before, "").startswith("CJK UNIFIED IDEOGRAPH-")
        return unified or before in UNIFIED_COMPATIBILITY
    return drawn(before) and before not in SELECTORS | IDEOGRAPHIC_SELECTORS | TAGS


def alone(before: str, ch: str, after: str) -> bool:
    """Whether a character that draws as nothing stands alone between two visible ones, or is a
    direction mark alone at an edge of a line or beside a space."""
    at_edge = ch in DIRECTION_MARKS and any(c == "\n" or spacing(c) for c in (before, after))
    return before not in DRAWN_AS_NOTHING and ((drawn(before) and visible_base(after)) or at_edge)


# --- the ways out, and what each may hold --------------------------------------------------------

# Canonical text (`clean_received` on): no character of `NEVER`, tags only in the three flags, a
# name on one line, and the bounds `unbounded` checks; then, a second layer, a fixed point of
# `canonical_text` (of `canonical_name` for a name). A name from the mesh holds at most the
# radio's 31 bytes, and a sequence cut at its end is left out, whatever the setting
# (`record_name`). A line (the command line, a label, a CSV cell): no character of `STEERS`, and
# no other character of `LINE_CATEGORIES` but a joiner inside a sequence and the tags of a flag
# (`kept_in_line`). Each way out has its check in `scan`, under its name here.
WAYS_OUT = {
    "mqtt": "every message on the broker: the gateway's documents and events, Home Assistant's "
    "discovery and its drafts, Homie. Always: an ASCII topic, UTF-8, JSON that parses strictly, "
    "no byte order mark, no lone surrogate, the labels of *Add heard node* lines, names from the "
    "mesh in 31 bytes, a text sent canonical and Homie's echo of `send/set` too, a draft's echo "
    "only an empty draft or a text Home Assistant wrote, as it was written, or cut to a lower "
    "`max` when the radio's room shrinks, which it does not here (drafts.py): Home "
    "Assistant's own text, not text from the mesh; the record takes text from the bus on its way "
    "to the radio, where the press sends it canonical. On: every string canonical, a draft's "
    "echo aside. Off: names and received texts as they came; a contact's device name that keeps "
    "a direction override ends with its key's first digits",
    "names": "the contacts' documents, the heard nodes' events and the refused commands name "
    "each key as the record takes its name from the radio: its 31 bytes, without a sequence cut "
    "at the end, canonical with the setting",
    "log": "every record of the gateway's loggers, at debug level: printable, as %r writes a "
    "name or a text (no control, format or separator character, no line break)",
    "radio": "what the gateway writes to the radio: texts canonical, a text over the room cut, "
    "names canonical in 31 bytes, a heard node's and a card's as an add writes them, whatever the "
    "setting; but the name of a protected contact, which the write of its favourite flag writes "
    "back as the radio keeps it",
    "history": "the rows of history.sqlite3: names in 31 bytes; canonical with the setting, as "
    "they came without; a start with the setting publishes those of a start without it canonical "
    "and keeps them",
    "state": "state.json, the refused commands among it: canonical with the setting",
    "cli": "listen, send, contacts list, contacts list --json, contacts add (a link, a card, a "
    "label), contacts remove (one the radio refuses too), contacts telemetry, contacts link, "
    "advert, status, status --json, enrolling, history export (jsonl, csv), probe, probe --json, "
    "probe --list channels, contacts and profile, and the notes of dashboard: each line, split "
    "at its line feeds only, a line, a tab between the fields; a CSV cell that reads as a "
    "formula guarded",
    "dashboard": "`dashboard`'s YAML, all of it: no character the template and ASCII do not hold, "
    "whatever the setting: names reach the cards only through Home Assistant's states",
}
Leaks = dict[str, list[str]]  # by way out, as `WAYS_OUT` names them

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
    describes the corpus in thousands of messages at once (#298). A message lost so would go
    unread."""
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
    """The corpus arrives at once: the rates that bound a flood (SEC-012, SEC-013), the delays
    that spread the documents or keep telemetry behind the messages, and the pace of *Add heard
    node*'s options are not what this scan is about. With that pace, a change sent while the
    heard nodes come in, as when Home Assistant's birth is handled among them, can spend the last
    change of its budget, and the options with the nodes to add then wait a minute, longer than
    the scan waits for them."""
    monkeypatch.setattr(inbox, "RECEIVED_PER_SENDER_BURST", 1000.0)
    monkeypatch.setattr(inbox, "RECEIVED_PER_CHANNEL_BURST", 1000.0)
    monkeypatch.setattr(observer, "NODE_EVENTS_BURST", 1000.0)
    monkeypatch.setattr(observer, "NODES_DOCUMENT_INTERVAL_S", 0.0)
    monkeypatch.setattr(announcer, "DISCOVERY_DELAY_S", (0.0, 0.0))
    monkeypatch.setattr(announcer, "ANNOUNCE_MIN_INTERVAL_S", 0)
    monkeypatch.setattr(session, "CONTACTS_REFRESH_DELAY_S", 0.05)
    monkeypatch.setattr(homie, "SETTLE_S", HOMIE_SETTLE_S)
    monkeypatch.setattr(manage_entities, "OPTIONS_INTERVAL_S", 0.0)
    monkeypatch.setattr(manage_entities, "OPTIONS_PER_S", 1000.0)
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
    """The corpus, by every way this scan has, each step once the gateway took the one before;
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
    for n, i in enumerate(REFUSED):  # from contacts the allowlist does not name
        server.call(partial(emulated.queue_direct_message, key(i)[:6], "status", now - 50 + n))
    refused = {key(i).hex() for i in REFUSED}
    await bus.until(
        lambda: any(
            {c["sender_key"] for c in d["commands"]} == refused
            for d in bus.documents(f"{NODE}/refused_commands")
        ),
        "the refused commands",
    )
    return await from_the_bus(bus, server, emulated, command)


async def from_the_bus(
    bus: OnTheBroker, server: TcpRadioServer, emulated: EmulatedRadio, command: Commands
) -> dict[str, str]:
    """The requests from the bus and from the command line: texts to send, one over the room, a
    draft and its press, Enrolling with four adds (a link, a card, two heard nodes), a removal
    and one the radio refuses, an exclusion; each until its result came."""

    def documents(topic: str) -> list[Any]:
        return bus.documents(f"{NODE}/{topic}")

    async def run(*argv: str) -> str:
        return await asyncio.to_thread(command, *argv)

    companion = key(TYPES.index(1)).hex()
    outputs: dict[str, str] = {}
    for text in [*(as_text(TEXTS[i]) for i in SENT[:2]), LONG_SENT]:
        bus.publish(f"{NODE}/send/family", text)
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
    card = "meshcore://" + advert_packet(CARD, int(time.time())).hex()
    outputs["contacts add card"] = await run("contacts", "add", card, "--wait", WAIT_S)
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
    # the firmware's one error for it, "not found, or unable to remove" (MyMesh.cpp:1349-1358)
    server.call(partial(emulated.errors.update, {Command.REMOVE_CONTACT: ErrorCode.NOT_FOUND}))
    not_removed = key(NOT_REMOVED).hex()
    outputs["contacts remove refused"] = await run(
        "contacts", "remove", not_removed, "--wait", WAIT_S
    )
    excluded = key(EXCLUDED).hex()
    outputs["contacts telemetry"] = await run(
        "contacts", "telemetry", excluded, "off", "--wait", WAIT_S
    )
    outputs["advert"] = await run("advert", "--wait", WAIT_S)
    outputs["contacts link"] = await run("contacts", "link")
    added = {LINK_KEY, CARD.public_key.hex()} | {
        heard_key(i).hex() for i in (ADDED_BY_SELECT, ADDED_BY_LABEL)
    }
    wanted = {("added", k) for k in added} | {("removed", removed), ("failed", not_removed)}
    await bus.until(
        lambda: {(e["event_type"], e["key"]) for e in documents("contact")} >= wanted,
        "the adds and the removals",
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
            # and the long text's, the draft's and the command line's
            == len(SENT) + len(HOMIE_SENT) + 3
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
        """What it printed, once it ended; raises where it is not UTF-8."""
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
    """Why a text is not canonical, or None: a character the record keeps out of it, a bound it
    breaks, else not a fixed point of `canonical_text` (`canonical_name` for a name)."""
    name = is_name(where)
    if found := outside(text, name=name):
        return "holds " + " ".join(f"U+{ord(ch):04X}" for ch in sorted(found))
    if why := unbounded(text):
        return why
    if canonical_text(text) != text or (name and canonical_name(text) != text):
        return "no fixed point"
    return None


def a_line(text: str) -> bool:
    """Whether a line holds no character a terminal obeys, but those `kept_in_line` names."""
    kept = kept_in_line(text)
    return not outside(text, line=True) and all(
        i in kept or unicodedata.category(ch) not in LINE_CATEGORIES for i, ch in enumerate(text)
    )


def a_formula(cell: str) -> bool:
    """Whether a spreadsheet takes a cell for a formula: its first character after leading
    spaces, after NFKC, is =, +, - or @ (What each sink does: CSV export)."""
    return unicodedata.normalize("NFKC", cell.lstrip(" ")[:1])[:1] in tuple("=+-@")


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
        if echo and value not in ECHOES:
            leaks.append(f"{topic}: a draft Home Assistant did not write: {value!r}")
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


def cut_at_the_end(data: bytes) -> int:
    """How many bytes at the end of `data` start a UTF-8 sequence that the end cuts: a lead byte
    and the continuation bytes that may follow it (RFC 3629, §4); 0 for none."""
    for n in (1, 2, 3):
        lead, rest = data[-n:][:1], data[-n:][1:]
        if len(data) < n or not lead:
            return 0
        length = (lead[0] >= 0xC2) + (lead[0] >= 0xE0) + (lead[0] >= 0xF0) + 1
        # ED takes 80..9F only; `decoded()` drops a trailing ED A0..BF instead (#300), and no
        # name of the corpus ends so until that is decided
        second = {0xE0: (0xA0, 0xBF), 0xED: (0x80, 0x9F), 0xF0: (0x90, 0xBF), 0xF4: (0x80, 0x8F)}
        low, high = second.get(lead[0], (0x80, 0xBF))
        if (
            0xC2 <= lead[0] <= 0xF4
            and n < length
            and all(0x80 <= b <= 0xBF for b in rest)
            and (not rest or low <= rest[0] <= high)
        ):
            return n
    return 0


def record_name(raw: bytes, *, clean: bool) -> str:
    """A name as the record says the gateway takes it from the radio (Lengths and the codec): the
    radio's 31 bytes up to a NUL, U+FFFD for what is not UTF-8 but nothing for a sequence cut at
    the end, cut between whole characters (`cut_utf8`); canonical with the setting."""
    data = raw[:MAX_NAME_BYTES].split(b"\x00", 1)[0]
    data = data[: len(data) - cut_at_the_end(data)]
    name = cut_utf8(data.decode("utf-8", errors="replace"), MAX_NAME_BYTES)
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
    card = record_name(advert_name_bytes(CARD, None), clean=False)  # as an advert's name is read
    contacts[CARD.public_key.hex()] = contact_name(card)
    for i in (ADDED_BY_SELECT, ADDED_BY_LABEL):  # written as an add writes it, read back
        contacts[heard_key(i).hex()] = record_name(
            contact_name(nodes[heard_key(i).hex()]).encode(), clean=clean
        )
    return contacts, nodes


def name_leaks(bus: OnTheBroker, *, clean: bool) -> list[str]:
    """Each contact's latest document, each heard node's events and each refused command name
    its key as expected."""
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
    leaks += [
        f"refused {c['sender_key'][:12]}: {c['sender_name']!r}, not {wanted!r}"
        for document in bus.documents(f"{NODE}/refused_commands")
        for c in document["commands"]
        if c["sender_name"] != (wanted := contacts.get(c["sender_key"]))
    ]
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
            name = raw.decode()  # raises where it is not UTF-8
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
    list` in six fields, the name the last. A line ends at a line feed only: `str.splitlines`
    would also end it at the separators a line must not hold, and drop them. A CSV cell of a
    name or a text is a line that no spreadsheet takes for a formula, and a fixed point of
    `csv_cell`."""
    leaks = [
        f"{command}: {line!r}"
        for command, out in outputs.items()
        for line in out.split("\n")
        if not all(a_line(field) for field in line.split("\t"))
        or (line.startswith(("contact\t", "node\t")) and line.count("\t") != 5)
    ]
    for row in csv.DictReader(io.StringIO(outputs["history export --format csv"])):
        leaks += [
            f"csv: {row[c]!r}"
            for c in ("name", "text")
            if a_formula(row[c]) or not a_line(row[c]) or csv_cell(row[c]) != row[c]
        ]
    return leaks


def dashboard_leaks(yaml: str) -> list[str]:
    allowed = set(TEMPLATE.read_text(encoding="utf-8")) | set(string.printable) - set("\x0b\x0c\r")
    return [f"dashboard: {ch!r} U+{ord(ch):04X}" for ch in sorted(set(yaml) - allowed)]


# --- the scans ----------------------------------------------------------------------------------


def scan(
    tmp_path: Path,
    broker: Broker,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    *,
    clean: bool,
) -> tuple[Leaks, OnTheBroker, Path, EmulatedRadio]:
    """The corpus through a fresh service; the leaks of each way out of `WAYS_OUT`, with what the
    broker carried, the state directory and the radio."""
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
                await listening.subscribed(bus)  # before the service: it misses no event
                async with service(config, state_dir):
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
    assert any(t.endswith(ELLIPSIS) for _, t, _ in emulated.channel_texts), "the long text cut"
    # the heard nodes added: written as an add writes them, a name and not the key's digits
    written = written_names(emulated)
    _, nodes = expected_names(clean=clean)
    for i in (ADDED_BY_SELECT, ADDED_BY_LABEL):
        name = contact_name(nodes[heard_key(i).hex()])
        assert name, i
        assert name != heard_key(i).hex()[:12], name
        assert set(written[heard_key(i)]) == {name.encode()}
    leaks = {
        "mqtt": mqtt_leaks(bus.out(), clean=clean),
        "names": name_leaks(bus, clean=clean),
        "log": log_leaks(caplog.records),
        "radio": radio_leaks(emulated),
        "history": history_leaks(state_dir, clean=clean),
        "state": state_leaks(state_dir) if clean else [],
        "cli": cli_leaks(outputs),
        "dashboard": dashboard_leaks(dashboard),
    }
    assert set(leaks) == set(WAYS_OUT), "each way out read, and only those"
    return leaks, bus, state_dir, emulated


def no_leak(leaks: Leaks) -> None:
    found = [f"{way}: {leak}" for way, listed in leaks.items() for leak in listed]
    assert not found, f"{len(found)} leaks:\n" + "\n".join(found)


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
    leaks, bus, _, _ = scan(tmp_path, broker, capsys, caplog, clean=True)
    no_leak(leaks)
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
    leaks, bus, _, _ = scan(tmp_path, broker, capsys, caplog, clean=False)
    no_leak(leaks)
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
    """The history and the state file a start without the setting wrote, its refused commands
    among it, and the radio's table as it left it: a start with the setting publishes them
    canonical, live and retained, and the history's rows stay as they came."""
    caplog.set_level(logging.DEBUG)
    leaks, _, state_dir, emulated = scan(tmp_path, broker, capsys, caplog, clean=False)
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
    no_leak(
        {
            "mqtt": mqtt_leaks(live, clean=True) + mqtt_leaks(late.out(), clean=True),
            "state": state_leaks(state_dir),
            "log": log_leaks(caplog.records),
        }
    )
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
