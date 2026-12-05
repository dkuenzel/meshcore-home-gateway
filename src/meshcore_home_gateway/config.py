"""Configuration file (TOML) with strict validation, and rendering from installer answers.

Every setting is documented in docs/configuration.md. Unknown keys are errors, so a typo cannot
silently fall back to a default.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import math
import os
import re
import tomllib
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final, Literal, cast

from meshcore_home_gateway import i18n
from meshcore_home_gateway.core import settings
from meshcore_home_gateway.core.commands import MIN_SECRET_BYTES, REPLIES, CommandRules
from meshcore_home_gateway.core.contacts import HEARD_NODES, HeardNodes, normalise_key
from meshcore_home_gateway.core.model import MessageKind, Target
from meshcore_home_gateway.protocol.codes import NodeType
from meshcore_home_gateway.texts import Text, TextError

ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
# Translators: the rule of node IDs and target aliases, after "use" or "alias must be".
ID_RULE = Text(
    "1-32 of a-z, 0-9, '-', '_', starting with a letter or digit, not ending with '-' or '_', "
    "and no two of them in a row"
)
# Home Assistant collapses runs of '-' and '_' in entity IDs and drops a trailing one: 'radio-'
# would share the entity IDs of 'radio'
_MERGED_BY_HOME_ASSISTANT = re.compile(r"[-_]{2}|[-_]$")
TOPIC_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")
# the start of an entity ID's object part: Home Assistant allows no leading, trailing or double
# underscore there
ENTITY_PREFIX = re.compile(r"(?=.{1,20}\Z)[a-z0-9]+(?:_[a-z0-9]+)*")
# a host name in its ASCII form (also an IPv4 address); a trailing dot names the root
HOST_NAME = re.compile(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*\.?")
LOG_LEVELS = ("debug", "info", "warning", "error")
CHANNEL_INDEX_MAX = 255  # one byte in the protocol; the radio's own limit is checked at runtime
MAX_CONTACT_DEVICES = 1000  # above the largest contact table of current firmware
MAX_LAST_KNOWN_DAYS = 30  # a last known position is a retention (ADR 0035)
# the rest radius R of the movement rule (ADR 0035): above a fix's noise, below a short walk
MIN_REST_RADIUS_M, MAX_REST_RADIUS_M = 25, 500
MAX_RADIO_NAME_BYTES = 31  # the radio keeps 32 bytes with the terminating NUL
MIN_BURST_S = (
    5.0  # must hold the longest single packet (about 2 s at SF 8 / 62.5 kHz, configuration.md)
)
DEFAULT_DEVICE_NAME = "MeshCore radio"  # sent in the language of the names (docs/configuration.md)


class ConfigError(TextError):
    """Invalid configuration; the message names the key. str() is English (the journal), `.text`
    is for the command line, which shows it in its language."""


@dataclass(frozen=True, slots=True)
class ProfileConfig:
    """The managed radio profile (ADR 0020); the observer's policy itself is fixed."""

    manage: Literal["auto", "observe", "always"] = "auto"
    name: str | None = None  # None: as found on the radio
    duty_cycle_percent: float | None = None  # None: 10 % in the 10 % sub-band, else as found
    protect_contacts: bool = True  # targets and command senders kept on the radio as favourites


@dataclass(frozen=True, slots=True)
class RadioConfig:
    transport: Literal["serial", "tcp"]
    device: str | None = None
    host: str | None = None
    port: int = 5000
    # the TCP interface has no authentication: anyone who reaches it owns the radio (SEC-003)
    tcp_unauthenticated: bool = False
    set_clock: bool = True
    set_clock_max_days: int = 30  # 0: no limit
    profile: ProfileConfig = field(default_factory=ProfileConfig)


@dataclass(frozen=True, slots=True)
class MqttConfig:
    host: str
    node_id: str
    port: int = 1883
    username: str | None = None
    password: str | None = None  # as given, or as load_config read it from password_file
    password_file: str | None = None  # the password in a file of its own (SEC-009)
    tls: bool = False
    ca_file: str | None = None
    cert_file: str | None = None
    key_file: str | None = None
    client_id: str | None = None
    keepalive_s: int = 60
    base_topic: str = "meshcore"
    insecure: bool = False  # accepts a broker connection without credentials or TLS (SEC-004)
    protocol: str = "3.1.1"  # or "5": message expiry, correlation data, user properties

    @property
    def topic_root(self) -> str:
        return f"{self.base_topic}/{self.node_id}"

    @property
    def local(self) -> bool:
        """Whether the broker is on this host or the link (loopback, link-local address): its
        traffic does not cross a network that others share."""
        if self.host.lower() == "localhost":
            return True
        try:
            address = ipaddress.ip_address(self.host)
        except ValueError:  # a host name
            return False
        return address.is_loopback or address.is_link_local


@dataclass(frozen=True, slots=True)
class HomeAssistantConfig:
    discovery: bool = True
    prefix: str = "homeassistant"
    device_name: str = DEFAULT_DEVICE_NAME
    status_topic: str = "homeassistant/status"
    contact_devices: int = 50  # contacts with a device of their own (ADR 0017)
    language: str = "en"  # of the names sent to Home Assistant (ADR 0019)
    # Home Assistant's controls (contact requests, telemetry switches, show hidden) can be used;
    # without, they are unavailable there, and MQTT and the command line still work (SEC-008)
    controls: bool = True
    # Home Assistant's button "Send advert nearby" (ADR 0033) and Enrolling's switch and button
    # (ADR 0038): anyone who uses Home Assistant may use them; without, they are unavailable
    # there, and MQTT and the command line still work
    radio_controls: bool = True
    hidden_targets: frozenset[str] = frozenset()  # targets without a notify entity (SEC-008)
    contact_entity_prefix: str = "mesh"  # of the contact devices' entity IDs (ARC-015)


@dataclass(frozen=True, slots=True)
class MessagesConfig:
    ascii_only: bool = False
    truncate: bool = True
    dedup_window_s: float = 300.0
    queue_size: int = 20
    queue_ttl_s: float = 600.0
    max_attempts: int = 3
    flood_after: int = 2
    ignore_channels: frozenset[int] = frozenset()
    # "targets": only the channels of `[targets.*]` entries are published and kept (SEC-012)
    publish_channels: Literal["all", "targets"] = "targets"
    clean_received: bool = True  # canonical received texts and names (ADR 0034), since 2.3
    confirm_nonce: bool = False  # a random suffix on direct messages: unforgeable acks (SEC-001)
    # targets whose messages overtake the others in the outgoing queue (IMP-032)
    alert_targets: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class AirtimeConfig:
    budget_s_per_hour: float = 36.0
    burst_s: float | None = None  # None: derived from the radio's settings at each connect (#181)


@dataclass(frozen=True, slots=True)
class HistoryConfig:
    """The local history (ADR 0016)."""

    enabled: bool = True
    messages_days: float = 30.0
    positions_days: float = 30.0
    readings_days: float = 30.0


@dataclass(frozen=True, slots=True)
class ContactsConfig:
    """Managing the radio's contact table on request (ADR 0017), and what is published of the
    nodes heard but not added (SEC-015; everything by default, ADR 0032)."""

    manage: bool = True
    heard_nodes: HeardNodes = "full"


TelemetryAsk = Literal["all", "household"]
TELEMETRY_ASK: tuple[TelemetryAsk, ...] = ("all", "household")
# the node types a telemetry request may go to (EXT-005): a sensor answers only a radio in its
# access list, which its owner adds there (docs/companions.md)
TELEMETRY_TYPES: Mapping[str, int] = {"chat": NodeType.CHAT, "sensor": NodeType.SENSOR}


@dataclass(frozen=True, slots=True)
class TelemetryConfig:
    """Asking the radio's companions for their telemetry (ADR 0018): every one not excluded
    (`all`), or only those the household included and the protected keys (`household`,
    SEC-016). `ask_types`: which contacts count, by type: companions, also sensors."""

    enabled: bool = True
    ask: TelemetryAsk = "household"
    ask_types: frozenset[str] = frozenset({"chat"})
    # how long a position nobody confirms stays last known (ADR 0035); 0: never
    last_known_days: int = 7
    # a fix farther than this from the rest fix is an excursion, probed before it is published
    rest_radius_m: int = 50

    @property
    def node_types(self) -> frozenset[int]:
        return frozenset(TELEMETRY_TYPES[name] for name in self.ask_types)


@dataclass(frozen=True, slots=True)
class DiagnosticsConfig:
    publish_rx_log: bool = False
    log_level: str = "info"


@dataclass(frozen=True, slots=True)
class HomieConfig:
    """The contacts as a Homie device, for openHAB and the other Homie controllers (EXT-011)."""

    enabled: bool = False
    contacts: int = 50  # contacts with a node, chosen as for their devices in Home Assistant


@dataclass(frozen=True, slots=True)
class UpdatesConfig:
    """The daily check for a new version, in a unit of its own (ADR 0039)."""

    check: bool = True


@dataclass(frozen=True, slots=True)
class SettingsConfig:
    """What the update review remembers (ADR 0036): `kept`, the recommendations an administrator
    answered "Keep mine" to, as `KEY@X.Y.Z`. It changes no behaviour of the gateway."""

    kept: tuple[str, ...] = ()
    # the registry's keys the file sets, read from it rather than written: the review tells a
    # value the file chose from a default (the `config` document's `review`, ADR 0036)
    present: frozenset[str] = field(default=frozenset(), compare=False)


@dataclass(frozen=True, slots=True)
class Config:
    radio: RadioConfig
    mqtt: MqttConfig
    homeassistant: HomeAssistantConfig = field(default_factory=HomeAssistantConfig)
    messages: MessagesConfig = field(default_factory=MessagesConfig)
    airtime: AirtimeConfig = field(default_factory=AirtimeConfig)
    commands: CommandRules = field(default_factory=lambda: CommandRules(frozenset(), frozenset()))
    targets: tuple[Target, ...] = ()
    history: HistoryConfig = field(default_factory=HistoryConfig)
    contacts: ContactsConfig = field(default_factory=ContactsConfig)
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    diagnostics: DiagnosticsConfig = field(default_factory=DiagnosticsConfig)
    homie: HomieConfig = field(default_factory=HomieConfig)
    updates: UpdatesConfig = field(default_factory=UpdatesConfig)
    settings: SettingsConfig = field(default_factory=SettingsConfig)


def load_config(path: Path) -> Config:
    """The configuration in the file, with the broker password read from `password_file` and the
    command senders' code secrets from `codes_file`."""
    config = parse_config(read_text(path))
    if config.mqtt.password_file is not None:
        password = read_password(Path(config.mqtt.password_file))
        config = replace(config, mqtt=replace(config.mqtt, password=password))
    if config.commands.codes_file is not None:
        codes = read_code_secrets(Path(config.commands.codes_file))
        senders = config.commands.senders
        commands = replace(
            config.commands,
            secrets=tuple((key, secret) for key, secret in codes if key in senders),
            ignored_code_keys=tuple(key for key, _ in codes if key not in senders),
        )
        config = replace(config, commands=commands)
    return config


def _credential(path: Path) -> Path:
    """systemd's copy of a secret file (`LoadCredential=` with the file's name), so that the file
    itself may be root's alone (docs/deployment.md); else the file."""
    credentials = os.environ.get("CREDENTIALS_DIRECTORY")
    if credentials and (copy := Path(credentials) / path.name).is_file():
        return copy
    return path


def read_password(path: Path) -> str:
    """The broker password in its file: the text without one line break at the end. A file that
    cannot be read, or holds none, is a configuration error: the service would not log in. A
    systemd credential of the file's name is read instead."""
    key = "mqtt.password_file"
    path = _credential(path)
    text = _secret_text(key, path)
    password = text.removesuffix("\n").removesuffix("\r")
    if not password:
        raise ConfigError("{key}: {path} holds no password", key=key, path=path)
    return password


def read_code_secrets(path: Path) -> tuple[tuple[str, bytes], ...]:
    """The code secrets of command senders (IMP-002), by key: a TOML file of `<public key> =
    "<base32>"` lines, as `commands enrol` writes it. A file that cannot be read is a
    configuration error, also a missing one: commands would no longer need the codes. A systemd
    credential of the file's name is read instead. The secret of a key that is no sender (any
    more) is the caller's to leave out (#80)."""
    key = "commands.codes_file"
    path = _credential(path)
    try:
        entries = tomllib.loads(_secret_text(key, path))
    except tomllib.TOMLDecodeError as exc:
        # Translators: detail is the TOML reader's English text, with the line and column.
        raise ConfigError("{key}: {path}: {detail}", key=key, path=path, detail=str(exc)) from exc
    secrets = []
    for sender, value in entries.items():
        try:
            public_key = normalise_key(sender)
        except TextError as exc:
            raise ConfigError("{key}: {detail}", key=key, detail=exc.text) from exc
        secret = decode_secret(value) if isinstance(value, str) else None
        if secret is None or len(secret) < MIN_SECRET_BYTES:
            raise ConfigError(
                "{key}: the secret of {sender} must be base32 of at least {bits} bits",
                key=key,
                sender=public_key,
                bits=MIN_SECRET_BYTES * 8,
            )
        secrets.append((public_key, secret))
    return tuple(sorted(secrets))


def decode_secret(text: str) -> bytes | None:
    """A base32 secret as authenticator apps show it: any case, spaces and padding optional."""
    compact = "".join(text.split()).upper().rstrip("=")
    try:
        return base64.b32decode(compact + "=" * (-len(compact) % 8))
    except (binascii.Error, ValueError):
        return None


def _secret_text(key: str, path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(
            "{key}: cannot read {path}: {detail}", key=key, path=path, detail=exc.strerror
        ) from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(
            "{key}: cannot read {path}: not valid UTF-8 (byte {byte})",
            key=key,
            path=path,
            byte=exc.start,
        ) from exc


def with_password_file(answers: str, path: Path) -> tuple[str, str | None]:
    """Installer answers whose `mqtt.password` goes into a file of its own (SEC-009): the answers
    with `mqtt.password_file` = `path` in its place, and the password; the answers as they are
    and None when they hold no password (an empty answer is none)."""
    kept, password = [], None
    for line in answers.split("\n"):
        key, sep, value = line.removesuffix("\r").partition("=")
        if sep and key.strip() == "mqtt.password":
            password = value or password
        elif not (sep and key.strip() == "mqtt.password_file"):
            kept.append(line)
    if password is None:
        return answers, None
    return "\n".join([*kept, f"mqtt.password_file={path}", ""]), password


def read_text(path: Path) -> str:
    """A configuration or answers file as text; unreadable files are configuration errors."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        # Translators: detail is the system's reason, such as "No such file or directory".
        raise ConfigError("cannot read {path}: {detail}", path=path, detail=exc.strerror) from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(
            "cannot read {path}: not valid UTF-8 (byte {byte})", path=path, byte=exc.start
        ) from exc


def parse_config(text: str) -> Config:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        # Translators: detail is the TOML reader's English text, with the line and column.
        raise ConfigError("invalid TOML: {detail}", detail=str(exc)) from exc
    config = _build(_Section(data, ""))
    return replace(config, settings=replace(config.settings, present=_present(data)))


def _present(data: Mapping[str, Any]) -> frozenset[str]:
    """The registry's keys that the file sets."""
    found = set()
    for key in settings.KEYS:
        node: Any = data
        for part in key.split("."):
            if not isinstance(node, Mapping) or part not in node:
                break
            node = node[part]
        else:
            found.add(key)
    return frozenset(found)


# --- validation helpers -----------------------------------------------------------------------


class _Section:
    """A TOML table that remembers which keys were read, to report unknown ones."""

    def __init__(self, data: Mapping[str, Any], path: str) -> None:
        self._data = data
        self._path = path
        self._read: set[str] = set()

    def key(self, name: str) -> str:
        return f"{self._path}.{name}" if self._path else name

    def has(self, name: str) -> bool:
        return name in self._data

    def raw(self, name: str) -> Any:
        self._read.add(name)
        return self._data.get(name)

    def section(self, name: str) -> _Section:
        value = self.raw(name)
        if value is None:
            value = {}
        if not isinstance(value, dict):
            # Translators: key is a setting or table of the file, such as mqtt or mqtt.port.
            raise ConfigError("{key}: expected a table", key=self.key(name))
        return _Section(value, self.key(name))

    def string(
        self, name: str, default: str | None = None, *, required: bool = False
    ) -> str | None:
        value = self.raw(name)
        if value is None:
            if required:
                raise ConfigError("{key}: required", key=self.key(name))
            return default
        if not isinstance(value, str) or not value.strip():
            raise ConfigError("{key}: expected a non-empty string", key=self.key(name))
        return value

    def boolean(self, name: str, default: bool) -> bool:
        value = self.raw(name)
        if value is None:
            return default
        if not isinstance(value, bool):
            raise ConfigError("{key}: expected true or false", key=self.key(name))
        return value

    def integer(self, name: str, default: int, lo: int, hi: int) -> int:
        value = self.raw(name)
        if value is None:
            return default
        if not isinstance(value, int) or isinstance(value, bool):
            raise ConfigError("{key}: expected an integer", key=self.key(name))
        if not lo <= value <= hi:
            raise _out_of_range(self.key(name), lo, hi, value)
        return value

    def number(self, name: str, default: float, lo: float, hi: float = math.inf) -> float:
        value = self.raw(name)
        if value is None:
            return default
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise ConfigError("{key}: expected a number", key=self.key(name))
        if not lo <= value <= hi:
            raise _out_of_range(self.key(name), lo, hi, value)
        return float(value)

    def strings(self, name: str) -> list[str]:
        value = self.raw(name)
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError("{key}: expected a list of strings", key=self.key(name))
        return cast(list[str], value)

    def integers(self, name: str, lo: int, hi: int) -> list[int]:
        value = self.raw(name)
        if value is None:
            return []
        if not isinstance(value, list) or not all(
            isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi for v in value
        ):
            raise ConfigError(
                "{key}: expected a list of integers {lo}..{hi}", key=self.key(name), lo=lo, hi=hi
            )
        return cast(list[int], value)

    def names(self) -> list[str]:
        return list(self._data)

    def check_unknown(self) -> None:
        for name in self._data:
            if name not in self._read:
                raise ConfigError("{key}: unknown setting", key=self.key(name))


def _out_of_range(key: str, lo: float, hi: float, value: float) -> ConfigError:
    return ConfigError(
        "{key}: must be between {lo} and {hi}, got {value}", key=key, lo=lo, hi=hi, value=value
    )


def _one_of(key: str, choices: Iterable[str], value: object) -> ConfigError:
    # Translators: choices are the values the setting takes, such as "debug, info, warning, error".
    return ConfigError(
        "{key}: one of {choices}, got {value!r}", key=key, choices=", ".join(choices), value=value
    )


def _checked(section: _Section, builder: Callable[[_Section], Any]) -> Any:
    result = builder(section)
    section.check_unknown()
    return result


def _build(root: _Section) -> Config:
    config = Config(
        radio=_checked(root.section("radio"), _radio),
        mqtt=_checked(root.section("mqtt"), _mqtt),
        homeassistant=_checked(root.section("homeassistant"), _homeassistant),
        messages=_checked(root.section("messages"), _messages),
        airtime=_checked(root.section("airtime"), _airtime),
        commands=_checked(root.section("commands"), _commands),
        targets=_targets(root.section("targets")),
        history=_checked(root.section("history"), _history),
        contacts=_checked(root.section("contacts"), _contacts),
        telemetry=_checked(root.section("telemetry"), _telemetry),
        diagnostics=_checked(root.section("diagnostics"), _diagnostics),
        homie=_checked(root.section("homie"), _homie),
        updates=_checked(root.section("updates"), _updates),
        settings=_checked(root.section("settings"), _settings),
    )
    root.check_unknown()
    _check_commands_broker(config)
    _check_target_lists(config)
    return config


def _check_target_lists(config: Config) -> None:
    aliases = {t.alias for t in config.targets}
    for key, listed in (
        ("homeassistant.hidden_targets", config.homeassistant.hidden_targets),
        ("messages.alert_targets", config.messages.alert_targets),
    ):
        for alias in sorted(listed - aliases):
            raise ConfigError("{key}: {alias!r} is not a target", key=key, alias=alias)


def _check_commands_broker(config: Config) -> None:
    """Commands from the mesh reach the automations as events on the broker: a broker that
    anyone can log in to, or a password that crosses a shared network in the clear, lets any
    client publish such events (SEC-004). Then `insecure = true` must say so."""
    mqtt = config.mqtt
    if not config.commands.senders or mqtt.insecure:
        return
    if mqtt.username is None:
        # Translators: security text (docs/translations.md): the broker connection has no user
        # name and password
        missing = Text("credentials")
    elif not mqtt.tls and not mqtt.local:
        # Translators: security text (docs/translations.md): the broker connection has no TLS
        missing = Text("TLS")
    else:
        return
    # Translators: security text (docs/translations.md): what is missing is "credentials" or
    # "TLS"; insecure = true is a setting
    raise ConfigError(
        "{key}: commands are configured and the broker connection has no {missing}: any client "
        "that reaches the broker could publish command events. Add it, or set insecure = true "
        "(docs/mqtt-api.md, Securing the broker)",
        key="mqtt.insecure",
        missing=missing,
    )


def _radio(s: _Section) -> RadioConfig:
    transport = s.string("transport", required=True)
    if transport not in ("serial", "tcp"):
        raise ConfigError(
            "{key}: must be 'serial' or 'tcp', got {value!r}",
            key=s.key("transport"),
            value=transport,
        )
    for name, used_by in (
        ("device", "serial"),
        ("host", "tcp"),
        ("port", "tcp"),
        ("tcp_unauthenticated", "tcp"),
    ):
        if s.has(name) and transport != used_by:  # it would have no effect
            raise ConfigError(
                "{key}: only used with transport = {transport!r}",
                key=s.key(name),
                transport=used_by,
            )
    device = _absolute_path(s, "device")
    host = _host(s)
    if transport == "serial" and device is None:
        raise ConfigError("{key}: required for the serial transport", key=s.key("device"))
    if transport == "tcp" and host is None:
        raise ConfigError("{key}: required for the tcp transport", key=s.key("host"))
    unauthenticated = s.boolean("tcp_unauthenticated", False)
    if transport == "tcp" and not unauthenticated:
        # Translators: security text (docs/translations.md); tcp_unauthenticated = true is a
        # setting, keep it as it is.
        raise ConfigError(
            "{key}: the radio's TCP interface has no authentication: anyone who reaches it "
            "controls the radio and can read its private key, which decrypts every direct "
            "message of the radio, also earlier ones recorded from the air. Use USB, or set "
            "tcp_unauthenticated = true for a radio in a network that only the gateway reaches "
            "(docs/configuration.md, [radio])",
            key=s.key("tcp_unauthenticated"),
        )
    return RadioConfig(
        transport=cast(Literal["serial", "tcp"], transport),
        device=device,
        host=host,
        port=s.integer("port", 5000, 1, 65535),
        tcp_unauthenticated=unauthenticated,
        set_clock=s.boolean("set_clock", True),
        set_clock_max_days=s.integer("set_clock_max_days", 30, 0, 3650),
        profile=_checked(s.section("profile"), _profile),
    )


def _profile(s: _Section) -> ProfileConfig:
    manage = s.string("manage", "auto")
    if manage not in ("auto", "observe", "always"):
        raise _one_of(s.key("manage"), ("auto", "observe", "always"), manage)
    name = s.string("name")
    if name is not None:
        size = len(name.encode("utf-8"))
        if not 1 <= size <= MAX_RADIO_NAME_BYTES or any(ord(c) < 0x20 or c == "\x7f" for c in name):
            raise ConfigError(
                "{key}: 1 to {most} bytes of UTF-8 without control characters, got {value!r}",
                key=s.key("name"),
                most=MAX_RADIO_NAME_BYTES,
                value=name,
            )
    duty = None
    if s.has("duty_cycle_percent"):  # the firmware cannot limit below 10 % (ADR 0020)
        duty = s.number("duty_cycle_percent", 10.0, 10.0, 100.0)
    return ProfileConfig(
        manage=cast(Literal["auto", "observe", "always"], manage),
        name=name,
        duty_cycle_percent=duty,
        protect_contacts=s.boolean("protect_contacts", True),
    )


def _host(s: _Section, *, required: bool = False) -> str | None:
    """A host name or address. A URL or `host:port` would only fail when connecting; a name that
    the resolver cannot encode (an empty or overlong part) would end paho's network thread."""
    host = s.string("host", required=required)
    problem = None if host is None else _host_problem(host)
    if problem is None:
        return host
    # Translators: key is a setting; detail is a whole text of its own, such as "a host name
    # or IP address only, got 'mqtt://broker'".
    raise ConfigError("{key}: {detail}", key=s.key("host"), detail=problem)


def _ipv6_address(host: str) -> bool:
    address, percent, zone = host.partition("%")
    try:
        ipaddress.IPv6Address(address)
    except ValueError:
        return False
    return not percent or HOST_NAME.fullmatch(zone) is not None


def _host_problem(host: str) -> Text | None:
    """None for a usable host, else what is wrong with it, one whole text per case."""
    if "://" in host:
        return Text(
            "a host name or IP address only, without a scheme such as mqtt:// (TLS and port are "
            "settings of their own), got {value!r}",
            value=host,
        )
    if "]:" in host or (host.count(":") == 1 and "[" not in host):
        return Text(
            "a host name or IP address only, without the port (that is the setting port), "
            "got {value!r}",
            value=host,
        )
    if "[" in host or "]" in host:
        return Text(
            "a host name or IP address only, an IPv6 address without brackets, got {value!r}",
            value=host,
        )
    anything_else = Text("a host name or IP address only, got {value!r}", value=host)
    if ":" in host:  # an IPv6 address, with a zone for a link-local one
        return None if _ipv6_address(host) else anything_else
    try:
        name = host.encode("idna").decode("ascii")  # what the resolver gets, as Python sends it
    except UnicodeError:
        return Text(
            "a host name or IP address only (a part between dots is empty or longer than 63 "
            "characters), got {value!r}",
            value=host,
        )
    return None if HOST_NAME.fullmatch(name) else anything_else


def _absolute_path(s: _Section, name: str) -> str | None:
    """A file path that does not depend on the working directory: the service runs in /."""
    value = s.string(name)
    if value is not None and not Path(value).is_absolute():
        raise ConfigError(
            "{key}: must be an absolute path, got {value!r}", key=s.key(name), value=value
        )
    return value


def _is_id(name: str) -> bool:
    return bool(ID_PATTERN.fullmatch(name)) and not _MERGED_BY_HOME_ASSISTANT.search(name)


def _mqtt(s: _Section) -> MqttConfig:
    node_id = cast(str, s.string("node_id", required=True))
    if not _is_id(node_id):
        raise ConfigError(
            "{key}: use {rule}, got {value!r}", key=s.key("node_id"), rule=ID_RULE, value=node_id
        )
    base = cast(str, s.string("base_topic", "meshcore"))
    if not all(TOPIC_SEGMENT.fullmatch(part) for part in base.split("/")):
        raise _not_segments(s.key("base_topic"), base)
    tls = s.boolean("tls", False)
    files = {name: _absolute_path(s, name) for name in ("ca_file", "cert_file", "key_file")}
    for name, value in files.items():
        if value is not None and not tls:  # never fall back to a plain connection silently
            raise ConfigError("{key}: only used with tls = true", key=s.key(name))
    if files["key_file"] is not None and files["cert_file"] is None:
        raise ConfigError("{key}: needs cert_file", key=s.key("key_file"))
    username, password = s.string("username"), s.string("password")
    password_file = _absolute_path(s, "password_file")
    if password is not None and password_file is not None:
        raise ConfigError("{key}: set password or password_file, not both", key=s.key("password"))
    secret = "password" if password is not None else "password_file" if password_file else None
    if secret is not None and username is None:  # the client would not send it
        raise ConfigError("{key}: needs username", key=s.key(secret))
    if username is not None and username != username.strip():  # copied with a blank, mostly
        raise ConfigError(
            "{key}: no blank at the start or end, got {value!r}",
            key=s.key("username"),
            value=username,
        )
    return MqttConfig(
        host=cast(str, _host(s, required=True)),
        node_id=node_id,
        port=s.integer("port", 1883, 1, 65535),
        username=username,
        password=password,
        password_file=password_file,
        tls=tls,
        ca_file=files["ca_file"],
        cert_file=files["cert_file"],
        key_file=files["key_file"],
        client_id=s.string("client_id"),
        keepalive_s=s.integer("keepalive_s", 60, 10, 3600),
        base_topic=base,
        insecure=s.boolean("insecure", False),
        protocol=_protocol(s),
    )


MQTT_PROTOCOLS = ("3.1.1", "5")


def _protocol(s: _Section) -> str:
    protocol = cast(str, s.string("protocol", "3.1.1"))
    if protocol not in MQTT_PROTOCOLS:
        raise _one_of(s.key("protocol"), MQTT_PROTOCOLS, protocol)
    return protocol


def _homeassistant(s: _Section) -> HomeAssistantConfig:
    prefix = cast(str, s.string("prefix", "homeassistant"))
    if not TOPIC_SEGMENT.fullmatch(prefix):
        raise ConfigError(
            "{key}: a single topic segment, got {value!r}", key=s.key("prefix"), value=prefix
        )
    status_topic = cast(str, s.string("status_topic", "homeassistant/status"))
    if not all(TOPIC_SEGMENT.fullmatch(part) for part in status_topic.split("/")):
        raise _not_segments(s.key("status_topic"), status_topic)
    language = cast(str, s.string("language", "en"))
    if language not in i18n.LANGUAGES:  # read now: the tests offer a language of their own
        raise _one_of(s.key("language"), i18n.LANGUAGES, language)
    entity_prefix = cast(str, s.string("contact_entity_prefix", "mesh"))
    if not ENTITY_PREFIX.fullmatch(entity_prefix):
        raise ConfigError(
            "{key}: lower-case letters and digits, words joined by single underscores, at most "
            "20 characters, got {value!r}",
            key=s.key("contact_entity_prefix"),
            value=entity_prefix,
        )
    return HomeAssistantConfig(
        discovery=s.boolean("discovery", True),
        prefix=prefix,
        device_name=cast(str, s.string("device_name", DEFAULT_DEVICE_NAME)),
        status_topic=status_topic,
        contact_devices=s.integer("contact_devices", 50, 0, MAX_CONTACT_DEVICES),
        language=language,
        controls=s.boolean("controls", True),
        radio_controls=s.boolean("radio_controls", True),
        hidden_targets=frozenset(s.strings("hidden_targets")),
        contact_entity_prefix=entity_prefix,
    )


def _not_segments(key: str, value: str) -> ConfigError:
    return ConfigError(
        "{key}: segments of A-Z, a-z, 0-9, '-', '_' separated by '/', got {value!r}",
        key=key,
        value=value,
    )


def _messages(s: _Section) -> MessagesConfig:
    max_attempts = s.integer("max_attempts", 3, 1, 4)  # the radio's attempt counter is 0..3
    publish_channels = s.string("publish_channels", "targets")
    if publish_channels not in ("all", "targets"):
        raise _one_of(s.key("publish_channels"), ("all", "targets"), publish_channels)
    return MessagesConfig(
        ascii_only=s.boolean("ascii_only", False),
        truncate=s.boolean("truncate", True),
        dedup_window_s=s.number("dedup_window_s", 300.0, 0.0, 86_400.0),
        queue_size=s.integer("queue_size", 20, 1, 1000),
        queue_ttl_s=s.number("queue_ttl_s", 600.0, 1.0, 86_400.0),
        max_attempts=max_attempts,
        flood_after=s.integer("flood_after", 2, 1, max(1, max_attempts)),
        ignore_channels=frozenset(s.integers("ignore_channels", 0, CHANNEL_INDEX_MAX)),
        publish_channels=cast(Literal["all", "targets"], publish_channels),
        clean_received=s.boolean("clean_received", True),
        confirm_nonce=s.boolean("confirm_nonce", False),
        alert_targets=frozenset(s.strings("alert_targets")),
    )


def _airtime(s: _Section) -> AirtimeConfig:
    burst = None if s.raw("burst_s") is None else s.number("burst_s", 0.0, MIN_BURST_S, 3600.0)
    return AirtimeConfig(
        budget_s_per_hour=s.number("budget_s_per_hour", 36.0, 0.001, 3600.0), burst_s=burst
    )


def _commands(s: _Section) -> CommandRules:
    senders, words = s.strings("senders"), s.strings("words")
    max_age = s.number("max_age_s", 900.0, 0.0, 86_400.0)
    codes_file = _absolute_path(s, "codes_file")
    reply = cast(str, s.string("reply", "none"))
    if reply not in REPLIES:
        raise _one_of(s.key("reply"), REPLIES, reply)
    try:
        return CommandRules.create(
            senders=senders, words=words, max_age_s=max_age, codes_file=codes_file, reply=reply
        )
    except TextError as exc:
        name = "senders" if "public key" in str(exc) else "words"
        raise ConfigError("{key}: {detail}", key=s.key(name), detail=exc.text) from exc


def _targets(s: _Section) -> tuple[Target, ...]:
    targets = []
    for alias in s.names():
        t = s.section(alias)
        if not _is_id(alias):
            raise ConfigError("{key}: alias must be {rule}", key=t.key("")[:-1], rule=ID_RULE)
        if t.has("channel") == t.has("contact"):
            raise ConfigError(
                "{key}: set exactly one of 'channel' or 'contact'", key=t.key("")[:-1]
            )
        if t.has("channel"):
            index = t.integer("channel", 0, 0, CHANNEL_INDEX_MAX)
            target = Target(alias, MessageKind.CHANNEL, channel_index=index)
        else:
            try:
                key = normalise_key(cast(str, t.string("contact", required=True)))
            except TextError as exc:
                raise ConfigError("{key}: {detail}", key=t.key("contact"), detail=exc.text) from exc
            target = Target(alias, MessageKind.CONTACT, public_key=key)
        targets.append(replace(target, prefix=_affix(t, "prefix"), suffix=_affix(t, "suffix")))
        t.check_unknown()
    return tuple(targets)


MAX_AFFIX_BYTES = 32  # both, even transliterated, leave most of a channel text's room to the text
TARGET_AFFIXES = ("prefix", "suffix")


def _affix(s: _Section, name: str) -> str:
    """A target's prefix or suffix: printable text, as written, spaces included."""
    value = s.raw(name)
    if value is None:
        return ""
    if not isinstance(value, str) or not value or not value.isprintable():
        raise ConfigError("{key}: expected printable text", key=s.key(name))
    value = unicodedata.normalize("NFC", value)  # as the text it goes around
    if len(value.encode("utf-8")) > MAX_AFFIX_BYTES:
        raise ConfigError(
            "{key}: at most {limit} bytes, got {size}",
            key=s.key(name),
            limit=MAX_AFFIX_BYTES,
            size=len(value.encode("utf-8")),
        )
    return value


def _history(s: _Section) -> HistoryConfig:
    return HistoryConfig(
        enabled=s.boolean("enabled", True),
        messages_days=s.number("messages_days", 30.0, 1.0, 3650.0),
        positions_days=s.number("positions_days", 30.0, 1.0, 3650.0),
        readings_days=s.number("readings_days", 30.0, 1.0, 3650.0),
    )


def _contacts(s: _Section) -> ContactsConfig:
    heard_nodes = s.string("heard_nodes", "full")
    if heard_nodes not in HEARD_NODES:
        raise _one_of(s.key("heard_nodes"), HEARD_NODES, heard_nodes)
    return ContactsConfig(manage=s.boolean("manage", True), heard_nodes=heard_nodes)


def _telemetry(s: _Section) -> TelemetryConfig:
    ask = s.string("ask", "household")
    if ask not in TELEMETRY_ASK:
        raise _one_of(s.key("ask"), TELEMETRY_ASK, ask)
    types = s.strings("ask_types") if s.raw("ask_types") is not None else ["chat"]
    for name in types:
        if name not in TELEMETRY_TYPES:
            raise _one_of(s.key("ask_types"), tuple(TELEMETRY_TYPES), name)
    if not types:
        raise ConfigError(
            "{key}: name at least one type; to ask none, set enabled = false",
            key=s.key("ask_types"),
        )
    return TelemetryConfig(
        enabled=s.boolean("enabled", True),
        ask=ask,
        ask_types=frozenset(types),
        last_known_days=s.integer("last_known_days", 7, 0, MAX_LAST_KNOWN_DAYS),
        rest_radius_m=s.integer("rest_radius_m", 50, MIN_REST_RADIUS_M, MAX_REST_RADIUS_M),
    )


def _diagnostics(s: _Section) -> DiagnosticsConfig:
    level = cast(str, s.string("log_level", "info"))
    if level not in LOG_LEVELS:
        raise _one_of(s.key("log_level"), LOG_LEVELS, level)
    return DiagnosticsConfig(publish_rx_log=s.boolean("publish_rx_log", False), log_level=level)


def _homie(s: _Section) -> HomieConfig:
    return HomieConfig(
        enabled=s.boolean("enabled", False),
        contacts=s.integer("contacts", 50, 0, MAX_CONTACT_DEVICES),
    )


def _updates(s: _Section) -> UpdatesConfig:
    return UpdatesConfig(check=s.boolean("check", True))


def _settings(s: _Section) -> SettingsConfig:
    """`[settings] kept`: each entry `KEY@X.Y.Z`; a key this version does not know is accepted,
    as a newer version may have written it."""
    kept = s.strings("kept")
    for entry in kept:
        if settings.KEPT.fullmatch(entry) is None:
            # Translators: an entry of [settings] kept, such as messages.clean_received@2.3.0
            raise ConfigError("{key}: not KEY@X.Y.Z: {value!r}", key=s.key("kept"), value=entry)
    return SettingsConfig(kept=tuple(kept))


# --- rendering from installer answers -------------------------------------------------------

# from the settings registry (ADR 0036): one table of keys and their answer types
_ANSWER_TYPES: Final[dict[str, type]] = settings.answer_types()

HEADER = """\
# meshcore-home-gateway configuration, written by the installer.
# Reference: docs/configuration.md. Check after editing: meshcore-home-gateway check-config
"""


def render_config(answers: str) -> str:
    """Build a validated TOML configuration from `key=value` lines (installer answers).

    Keys are dotted settings (`mqtt.host`) or `target.<alias>` with `channel:<index>` or
    `contact:<public key>`. Lists are comma-separated. Empty values are skipped.
    """
    tables: dict[str, dict[str, Any]] = {}
    # split at "\n" only: str.splitlines() would also split at characters a password may contain
    for number, raw_line in enumerate(answers.split("\n"), start=1):
        line = raw_line.removesuffix("\r")
        if not line.strip():
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep:
            raise ConfigError("answers line {number}: expected key=value", number=number)
        if value == "":
            continue
        table, _, name = key.rpartition(".")
        if table.startswith("target.") and name in TARGET_AFFIXES:
            alias = table.removeprefix("target.")
            if not _is_id(alias):
                raise ConfigError("{key}: alias must be {rule}", key=key, rule=ID_RULE)
            tables.setdefault(f"targets.{alias}", {})[name] = value
            continue
        if table == "target":
            if not _is_id(name):  # before it becomes a TOML table header
                raise ConfigError("{key}: alias must be {rule}", key=key, rule=ID_RULE)
            tables.setdefault(f"targets.{name}", {}).update(_target_answer(key, value))
            continue
        kind = _ANSWER_TYPES.get(key)
        if kind is None:
            raise ConfigError("{key}: unknown answer", key=key)
        tables.setdefault(table, {})[name] = _convert(key, value, kind)
    text = HEADER + "".join(_toml_table(name, values) for name, values in tables.items())
    parse_config(text)  # the same validation as at startup
    return text


def config_answers(text: str) -> str:
    """The installer answers for a configuration: the inverse of `render_config`.

    Only the settings present in the file are listed, so settings left at their default keep
    following the default. Public keys are normalised. The installer uses the answers as the
    defaults when it reconfigures an installation, so settings it does not ask for are kept.
    """
    parse_config(text)  # only valid files
    lines = []
    for table, values in tomllib.loads(text).items():
        for name, value in values.items():
            if table == "targets":
                kind = "channel" if "channel" in value else "contact"
                ref = value[kind] if kind == "channel" else normalise_key(value[kind])
                lines.append(f"target.{name}={kind}:{ref}")
                lines += [f"target.{name}.{a}={value[a]}" for a in TARGET_AFFIXES if a in value]
            elif (table, name) == ("commands", "senders"):
                lines.append(f"commands.senders={','.join(normalise_key(k) for k in value)}")
            elif isinstance(value, dict):  # a sub-table, such as [radio.profile]
                lines += [
                    f"{table}.{name}.{key}={_answer_value(f'{table}.{name}.{key}', item)}"
                    for key, item in value.items()
                ]
            else:
                lines.append(f"{table}.{name}={_answer_value(f'{table}.{name}', value)}")
    return "".join(f"{line}\n" for line in lines)


def _answer_value(key: str, value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        if any("," in str(item) for item in value):
            raise ConfigError(
                "{key}: an item contains a comma, which the answers cannot express", key=key
            )
        text = ",".join(str(item) for item in value)
    else:
        text = str(value)
    if "\n" in text or "\r" in text:
        raise ConfigError("{key}: contains a line break, which the answers cannot express", key=key)
    return text


def _target_answer(key: str, value: str) -> dict[str, Any]:
    kind, _, ref = value.partition(":")
    if kind == "channel" and ref.isascii() and ref.isdigit():  # isdigit() alone accepts "²"
        return {"channel": int(ref)}
    if kind == "contact" and ref:
        return {"contact": ref}
    raise ConfigError(
        "{key}: expected channel:<index> or contact:<public key>, got {value!r}",
        key=key,
        value=value,
    )


def _convert(key: str, value: str, kind: type) -> Any:
    if kind is bool and value in ("true", "false"):
        return value == "true"
    try:
        if kind is list:
            items = [v.strip() for v in value.split(",") if v.strip()]
            return [int(v) for v in items] if key.endswith("channels") else items
        if kind is not bool:
            return kind(value)
    except ValueError:
        pass
    # Translators: kind is a Python type: str, int, float, bool or list.
    raise ConfigError(
        "{key}: cannot read {value!r} as {kind}", key=key, value=value, kind=kind.__name__
    )


def _toml_table(name: str, values: Mapping[str, Any]) -> str:
    lines = [f"\n[{name}]"]
    lines += [f"{key} = {_toml_value(value)}" for key, value in values.items()]
    return "\n".join(lines) + "\n"


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, Iterable):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"cannot write {type(value).__name__} to TOML")


# Written as escapes (CODE-015): controls, which TOML refuses raw, and line and paragraph
# separators and format characters (zero-width, bidirectional), which it takes but an editor may
# not show. Surrogates (Cs) cannot be escaped in TOML and never come from text a user typed.
_ESCAPED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


def _toml_string(value: str) -> str:
    out = []
    for ch in value:
        if ch in ('"', "\\"):
            out.append("\\" + ch)
        elif unicodedata.category(ch) in _ESCAPED_CATEGORIES:
            out.append(f"\\u{ord(ch):04x}" if ord(ch) <= 0xFFFF else f"\\U{ord(ch):08x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'
