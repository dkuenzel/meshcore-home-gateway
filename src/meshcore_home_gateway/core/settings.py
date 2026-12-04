"""The settings registry (ADR 0036): one entry per configuration key, with what the parser does not
know: the history of its default, the current recommendation and its reason, what a change does,
and who may change the key. The parser (`config.py`) stays the only validator and takes its
answer types from here; `config review` reads everything.

Pure: `Context` carries the values in effect as a dotted mapping; nothing here imports `config`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from meshcore_home_gateway.texts import Text

FIRST: Final = "2.0.0"  # the review serves the 2.x major: histories start here at the latest


class Effect(StrEnum):
    """What moving to a value does; one per move, the weightiest (in this order)."""

    DELETES = "deletes"  # the first start with it deletes stored data
    GRANTS = "grants"  # someone gains a right: a sender, Home Assistant's users, a LAN client
    WIDENS = "widens"  # more data is published, kept, read or sent off the host, whoever's
    NEUTRAL = "neutral"  # none of these


WEIGHT: Final = {e: n for n, e in enumerate(Effect)}  # lower is weightier
# a change that someone has to allow: asked again after a pre-release, and never taken unattended
ASKS_AGAIN: Final = frozenset({Effect.GRANTS, Effect.WIDENS})


class Concern(StrEnum):
    SECURITY = "security"
    PRIVACY = "privacy"
    RELIABILITY = "reliability"
    FEATURE = "feature"


class How(StrEnum):
    """Who may change a key, and where."""

    INSTALLER = "installer"  # a dialog of the installer's default or advanced setup
    FILE = "file"  # an answers file, or the file by hand
    GATEWAY = "gateway"  # the gateway decides unless the file sets the key


class _Same:
    def __repr__(self) -> str:
        return "SAME"


SAME: Final = _Same()  # `Default.before`: the key's first value behaves as the version before it


@dataclass(frozen=True, slots=True)
class Context:
    """What a recommendation or an effect may look at: the values in effect, by dotted key."""

    values: Mapping[str, object] = field(default_factory=dict)


def _always(_: Context) -> bool:
    return True


@dataclass(frozen=True, slots=True)
class Default:
    """One value the default has had, oldest first. `effect` is that of the change from the
    behaviour before: the entry before, or for a key's first entry, the version before the key,
    whose behaviour `before` names when the first entry changes it. `pre`: the pre-release of
    `since` that brought it, where a pre-release before it did not have it; an installed
    pre-release has the default from `pre` on (all of them without `pre`)."""

    since: str
    value: object
    effect: Effect = Effect.NEUTRAL
    before: object = SAME
    pre: str | None = None


@dataclass(frozen=True, slots=True)
class Recommendation:
    value: object
    since: str
    concern: Concern
    reason: Text  # one sentence, at most 140 characters in every language
    effect: Effect | Callable[[object], Effect] = Effect.NEUTRAL  # of taking it, from the value
    applies: Callable[[Context], bool] = _always

    def effect_from(self, value: object) -> Effect:
        """The effect of moving from `value`, the value in effect, to the recommended one."""
        return self.effect(value) if callable(self.effect) else self.effect


@dataclass(frozen=True, slots=True)
class Key:
    key: str  # dotted, as configuration.md writes it: "messages.clean_received"
    answer: type  # the installer answer's type: str, int, float, bool or list
    defaults: tuple[Default, ...]
    how: How = How.FILE
    title: Text | None = None  # at most 60 characters; required with a recommendation
    recommended: Recommendation | None = None

    @property
    def default(self) -> object:
        """The default of this version."""
        return self.defaults[-1].value

    @property
    def docs(self) -> str:
        """Where configuration.md describes the key."""
        table = self.key.rpartition(".")[0]
        return "configuration.md#" + table.replace(".", "")

    @property
    def written(self) -> str:
        """The key as configuration.md writes it: `[messages] clean_received`."""
        table, _, name = self.key.rpartition(".")
        return f"[{table}] {name}"


def _key(
    key: str,
    answer: type,
    default: object,
    *,
    how: How = How.FILE,
    title: Text | None = None,
    recommended: Recommendation | None = None,
) -> Key:
    """A key whose default has not changed since 2.0.0."""
    return Key(key, answer, (Default(FIRST, default),), how, title, recommended)


def _shows_longer(value: object) -> Effect:
    """`last_known_days = 7` taken from a value: from fewer days, last known positions show
    longer (ADR 0035); from more, shorter."""
    return Effect.WIDENS if isinstance(value, int) and value < 7 else Effect.NEUTRAL


def _from_all(value: object) -> Effect:
    """`publish_channels = "targets"` taken from "all": the next start deletes the messages of
    the channels that are not published."""
    return Effect.DELETES if value == "all" else Effect.NEUTRAL


def _debug(context: Context) -> bool:
    return context.values.get("diagnostics.log_level") == "debug"


I, G = How.INSTALLER, How.GATEWAY  # noqa: E741 - short names for the table below
REGISTRY: Final[tuple[Key, ...]] = (
    _key("radio.transport", str, None, how=I),  # required
    _key("radio.device", str, None, how=I),
    _key("radio.host", str, None, how=I),
    _key("radio.port", int, 5000, how=I),
    _key("radio.tcp_unauthenticated", bool, False, how=I),
    _key("radio.set_clock", bool, True),
    _key("radio.set_clock_max_days", int, 30),
    _key("radio.profile.manage", str, "auto", how=I),
    _key("radio.profile.name", str, None, how=I),
    _key("radio.profile.duty_cycle_percent", float, None, how=G),
    _key("radio.profile.protect_contacts", bool, True),
    _key("mqtt.host", str, None, how=I),  # required
    _key("mqtt.port", int, 1883, how=I),
    _key("mqtt.username", str, None, how=I),
    _key("mqtt.password", str, None, how=I),
    _key("mqtt.password_file", str, None, how=I),
    _key("mqtt.tls", bool, False, how=I),
    _key("mqtt.ca_file", str, None),
    _key("mqtt.cert_file", str, None),
    _key("mqtt.key_file", str, None),
    _key("mqtt.client_id", str, None, how=G),
    _key("mqtt.keepalive_s", int, 60),
    _key("mqtt.base_topic", str, "meshcore", how=I),
    _key("mqtt.node_id", str, None, how=I),  # required
    _key("mqtt.insecure", bool, False, how=I),
    _key("mqtt.protocol", str, "3.1.1"),
    _key("homeassistant.discovery", bool, True, how=I),
    _key("homeassistant.prefix", str, "homeassistant"),
    _key("homeassistant.device_name", str, "MeshCore radio", how=I),
    _key("homeassistant.status_topic", str, "homeassistant/status"),
    _key("homeassistant.contact_devices", int, 50),
    _key("homeassistant.language", str, "en", how=I),
    _key("homeassistant.controls", bool, True),
    # ADR 0033: 2.1 had no advert button; Home Assistant's users may press it since 2.2
    Key(
        "homeassistant.radio_controls",
        bool,
        (Default("2.2.0", True, Effect.GRANTS, before=False),),
    ),
    _key("homeassistant.hidden_targets", list, []),
    _key("homeassistant.contact_entity_prefix", str, "mesh"),
    _key("messages.ascii_only", bool, False, how=I),
    _key("messages.truncate", bool, True),
    _key("messages.dedup_window_s", float, 300.0),
    _key("messages.queue_size", int, 20),
    _key("messages.queue_ttl_s", float, 600.0),
    _key("messages.max_attempts", int, 3),
    _key("messages.flood_after", int, 2),
    _key("messages.ignore_channels", list, []),
    _key(
        "messages.publish_channels",
        str,
        "targets",
        title=Text("Channel messages published"),
        recommended=Recommendation(
            "targets",
            FIRST,
            Concern.PRIVACY,
            Text(
                "Only the channels of this home's chats: on the Public channel most messages "
                "are strangers'."
            ),
            _from_all,
        ),
    ),
    # ADR 0034: canonical names and texts by default; no stored row is deleted
    Key(
        "messages.clean_received",
        bool,
        (Default(FIRST, False), Default("2.3.0", True)),
        title=Text("Clean names and texts from the mesh"),
        recommended=Recommendation(
            True,
            "2.3.0",
            Concern.SECURITY,
            # also the explanation of its row on the dashboard's Settings page
            Text(
                "Removes control, direction and hidden characters from received names and texts; "
                "emoji stay."
            ),
        ),
    ),
    _key("messages.confirm_nonce", bool, False),
    _key("messages.alert_targets", list, []),
    _key("airtime.budget_s_per_hour", float, 36.0),
    # ADR 0036 (#181): unset, the gateway derives the burst from the radio's settings at each
    # connect; None is that derived value, which `review(derived=...)` tells for one installation
    Key(
        "airtime.burst_s",
        float,
        (Default(FIRST, 10.0), Default("2.3.0", None)),
        G,
        title=Text("Airtime sent at once"),
        recommended=Recommendation(
            None,
            "2.3.0",
            Concern.RELIABILITY,
            Text(
                "The gateway fits it to the radio's settings, so that an advert and an alert "
                "fit in together."
            ),
        ),
    ),
    _key("commands.senders", list, [], how=I),
    _key("commands.words", list, [], how=I),
    _key("commands.max_age_s", float, 900.0),
    _key("commands.codes_file", str, None),
    _key("commands.reply", str, "none"),
    _key("history.enabled", bool, True),
    _key("history.messages_days", float, 30.0),
    _key("history.positions_days", float, 30.0),
    _key("history.readings_days", float, 30.0),
    _key("contacts.manage", bool, True),
    # ADR 0032: the names, signal and times of the nodes heard nearby are kept by default
    Key(
        "contacts.heard_nodes",
        str,
        (Default(FIRST, "keys"), Default("2.2.0", "full", Effect.WIDENS)),
        title=Text("What is kept of the radios heard nearby"),
        recommended=Recommendation(
            "full",
            "2.2.0",
            Concern.FEATURE,
            Text(
                "Keeps the name, signal and time of each radio heard nearby, so Contacts can "
                "offer it to add."
            ),
            Effect.WIDENS,
        ),
    ),
    _key("telemetry.enabled", bool, True),
    _key("telemetry.ask", str, "household"),
    _key("telemetry.ask_types", list, ["chat"]),
    # ADR 0035: a companion no longer heard shows where it was last, for a week; up to 2.2 no
    # last known position showed, as 0 does; 2.3.0a1 had no such key
    Key(
        "telemetry.last_known_days",
        int,
        (Default("2.3.0", 7, Effect.WIDENS, before=0, pre="2.3.0a2"),),
        title=Text("Days a silent device shows where it was last"),
        recommended=Recommendation(
            7,
            "2.3.0",
            Concern.FEATURE,
            Text(
                "A device no longer heard stays on the map where it was last, with its age, "
                "for a week; every user of Home Assistant sees it."
            ),
            _shows_longer,
        ),
    ),
    # ADR 0035: one movement rule; 50 m was the class's threshold up to 2.2
    Key("telemetry.rest_radius_m", int, (Default("2.3.0", 50),)),
    _key(
        "diagnostics.publish_rx_log",
        bool,
        False,
        title=Text("Every packet heard, on the broker"),
        recommended=Recommendation(
            False,
            FIRST,
            Concern.PRIVACY,
            Text("Publishes every packet the radio hears, strangers' too, to the broker."),
        ),
    ),
    _key(
        "diagnostics.log_level",
        str,
        "info",
        title=Text("Log level"),
        recommended=Recommendation(
            "info",
            FIRST,
            Concern.PRIVACY,
            Text("Debug writes texts, positions and keys into the journal."),
            applies=_debug,
        ),
    ),
    _key("homie.enabled", bool, False),
    _key("homie.contacts", int, 50),
    # ADR 0039: a daily check shows a new version; GitHub sees the container's address
    Key(
        "updates.check",
        bool,
        (Default("2.3.0", True, Effect.WIDENS, before=False, pre="2.3.0a3"),),
        title=Text("Daily check for a new version"),
        recommended=Recommendation(
            True,
            "2.3.0",
            Concern.SECURITY,
            Text(
                "Shows a new version, security fixes among them, in Home Assistant; GitHub sees "
                "this home's address once a day."
            ),
            Effect.WIDENS,
        ),
    ),
    # ADR 0036: "Keep mine" answers, KEY@X.Y.Z; changes no behaviour of the gateway
    Key("settings.kept", list, (Default("2.3.0", []),)),
)
del I, G
KEYS: Final[Mapping[str, Key]] = {k.key: k for k in REGISTRY}
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
KEPT = re.compile(r"(?P<key>[a-z_]+(?:\.[a-z_]+)+)@(?P<version>\d+\.\d+\.\d+)")


def version(text: str) -> tuple[int, int, int]:
    """X.Y.Z as numbers; a pre-release counts as its release (2.3.0rc1 ships 2.3.0's program)."""
    match = _VERSION.match(text)
    if match is None:
        raise ValueError(f"not a version: {text!r}")
    major, minor, patch = (int(n) for n in match.groups())
    return major, minor, patch


def prerelease(text: str) -> bool:
    """Whether a version is a pre-release of its X.Y.Z (2.3.0a1, 2.3.0rc1)."""
    match = _VERSION.match(text)
    return match is not None and match.end() < len(text)


_STAGES: Final = {"a": 0, "b": 1, "rc": 2}
_PRE = re.compile(r"(a|b|rc)(\d+)")


def newer(text: str, than: str) -> bool:
    """Whether version `text` comes after `than`, pre-releases in their order: 2.3.0a1 before
    2.3.0a2, before 2.3.0rc1, before 2.3.0. A suffix the project does not use counts as the
    first pre-release."""

    def order(value: str) -> tuple[tuple[int, int, int], int, int]:
        release = version(value)
        match = _VERSION.match(value)
        suffix = value[match.end() :] if match else ""
        if not suffix:
            return release, len(_STAGES), 0
        stage = _PRE.fullmatch(suffix)
        if stage is None:
            return release, 0, 0
        return release, _STAGES[stage.group(1)], int(stage.group(2))

    return order(text) > order(than)


def answer_types() -> dict[str, type]:
    """The installer answers' types, for `config.render_config`."""
    return {k.key: k.answer for k in REGISTRY}


def changed_after(installed: str) -> list[tuple[Key, Default]]:
    """Each key whose default changed in a version after `installed`, with its newest entry: a
    later entry of a key, or the first entry of a key added later that changes behaviour. An
    installed pre-release counts as the release before it for a change that grants or widens,
    so the review asks about it again (the maintainer's decision, 2026-11-16, #186)."""
    after = version(installed)
    early = prerelease(installed)
    found = []
    for key in REGISTRY:
        for i, entry in reversed(list(enumerate(key.defaults))):
            since = version(entry.since)
            later = since > after or (early and since == after and entry.effect in ASKS_AGAIN)
            if later and (i > 0 or entry.before is not SAME):
                found.append((key, entry))
                break
    return found


def kept_marks(entries: Iterable[str]) -> dict[str, str]:
    """`[settings] kept`: each key with the newest version its mark covers."""
    marks: dict[str, str] = {}
    for entry in entries:
        match = KEPT.fullmatch(entry)
        if match is None:
            raise ValueError(entry)
        key, since = match.group("key"), match.group("version")
        if key not in marks or version(since) > version(marks[key]):
            marks[key] = since
    return marks
