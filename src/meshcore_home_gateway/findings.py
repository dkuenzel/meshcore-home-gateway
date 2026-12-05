"""Findings as codes (ADR 0040): what is easily missed, each with a stable code, a level, where to
fix it and the values its text names. `doctor` prints them in the command line's language; the
service publishes them as the retained `findings` document, which every front end words in its
own. A check exists once, here.

Where to fix a finding, so that the household knows whom to ask: `gateway` (its configuration),
`installer` (the installer on the Proxmox host), `host` (the container's system, also a restart of
the service or the container), `radio` (the radio itself: its firmware, its reset button) or
`meshcore_app` (a companion's app). A value is only what the code's text names, never a key
beyond its first 12 digits, a password, a host or an address.

Some codes only the running service can find: why it cannot reach the radio, a restart an
update waits for, an update check that has not succeeded since long enough after the service's
start, and a radio key other than the one of the last connect (`FROM_SERVICE`). `doctor` reads
those from the service's `findings` document and checks the rest itself.
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from meshcore_home_gateway import config_checks
from meshcore_home_gateway.config import Config
from meshcore_home_gateway.core import clock
from meshcore_home_gateway.health import DISK_LOW_MB
from meshcore_home_gateway.texts import Text

Level = Literal["warning", "problem"]
Where = Literal["gateway", "installer", "host", "radio", "meshcore_app"]
Value = str | int

WARNING: Final = "warning"
PROBLEM: Final = "problem"
# a radio clock further off the host's is worth a word (SEC-002); the bound of core.clock, which
# the dashboard takes from here
CLOCK_OFF_S: Final = clock.CLOCK_OFF_S
UPGRADER: Final = Path("/usr/bin/unattended-upgrade")  # installed by the installer (OPS-001)
APT_CONFIG: Final = Path("/usr/bin/apt-config")
# what apt's daily job reads (apt.systemd.daily): it updates the package lists, then runs
# unattended-upgrade, each only while its setting is not "0", which is also its default (#107)
PERIODIC: Final = ("APT::Periodic::Update-Package-Lists", "APT::Periodic::Unattended-Upgrade")
REBOOT_REQUIRED: Final = Path("/run/reboot-required")  # Debian: an update waits for a restart
KEY_DIGITS: Final = 12  # of a key, a finding names its first 12 hex digits only
UPDATE_CHECK_LATE_S: Final = 72 * 3600.0  # three daily update checks (ADR 0039, amended)
_ERROR: Final = re.compile(r"[a-z][a-z0-9_]{0,39}")  # the update check's: network, http_403
_KEY_PREFIX: Final = re.compile(rf"[0-9a-f]{{{KEY_DIGITS}}}")  # as the gateway publishes it

# every code with its level, where to fix it and the names of its values; a code keeps its
# meaning within a major version (ADR 0040)
CODES: Final[Mapping[str, tuple[Level, Where, tuple[str, ...]]]] = {
    "codes_ignored": (WARNING, "gateway", ("key",)),
    "sender_without_code": (WARNING, "gateway", ("key",)),
    "protected_look_alike": (WARNING, "gateway", ("key",)),
    "alias_pair": (WARNING, "gateway", ("aliases",)),
    "homie_device_name": (WARNING, "gateway", ("node_id",)),
    "mqtt_without_user": (WARNING, "gateway", ()),
    "mqtt_without_tls": (WARNING, "gateway", ()),
    "log_level_debug": (WARNING, "gateway", ()),
    "radio_over_tcp": (WARNING, "gateway", ()),
    "update_waits_for_restart": (WARNING, "host", ()),
    "updates_not_installed": (WARNING, "installer", ()),
    "disk_low": (PROBLEM, "host", ("free_mb",)),
    "updates_off": (WARNING, "host", ("setting",)),
    "updates_unknown": (WARNING, "host", ()),
    "reboot_required": (WARNING, "host", ()),
    "update_check_failing": (WARNING, "host", ("error",)),
    "radio_untested_firmware": (WARNING, "radio", ("firmware",)),
    "radio_clock_ahead": (WARNING, "radio", ("seconds",)),
    "radio_clock_behind": (WARNING, "radio", ("seconds",)),
    "radio_link_contested": (WARNING, "radio", ()),
    "radio_replugged": (PROBLEM, "host", ()),
    "radio_download_mode": (PROBLEM, "radio", ()),
    "radio_key_changed": (WARNING, "meshcore_app", ("key",)),
}
PLACES: Final[tuple[Where, ...]] = ("gateway", "installer", "host", "radio", "meshcore_app")
# the codes only the running service can find, in its link to the radio, in what it loaded, since
# its start and against the radio's last connect; doctor takes them from the service's `findings`
# document
FROM_SERVICE: Final = frozenset(
    {
        "update_waits_for_restart",
        "radio_replugged",
        "radio_download_mode",
        "update_check_failing",
        "radio_key_changed",
    }
)


@dataclass(frozen=True, slots=True)
class Finding:
    """A finding: its code, the values its text names (published), and `text`, the line of
    `doctor` and the log, which may say more (a whole key, an error)."""

    code: str
    text: Text
    values: Mapping[str, Value] = field(default_factory=dict)

    @property
    def level(self) -> Level:
        return CODES[self.code][0]

    @property
    def where(self) -> Where:
        return CODES[self.code][1]


def _key(text: object) -> str:
    return str(text)[:KEY_DIGITS]


# --- the configuration ------------------------------------------------------------------------

# the configuration's warnings of two kinds each, told apart by how their texts begin
_KINDS: Final = {
    "commands.codes_file:": "codes_ignored",
    "commands.senders:": "sender_without_code",
    "MQTT without a user name": "mqtt_without_user",
    "MQTT without TLS": "mqtt_without_tls",
}


def _kind(text: Text) -> str:
    return next(code for start, code in _KINDS.items() if text.msgid.startswith(start))


def configuration(config: Config) -> list[Finding]:
    """The configuration's warnings (`config_checks.start_warnings`, which the start logs and
    `check-config` shows), and a radio over TCP."""
    found = [
        Finding("protected_look_alike", text, {"key": _key(_first(text))})
        for text in config_checks.protected_look_alikes(config)
    ]
    found += [
        Finding("alias_pair", text, {"aliases": str(text.values["aliases"])})
        for text in config_checks.alias_pairs(config)
    ]
    found += [
        Finding("homie_device_name", text, {"node_id": str(text.values["node_id"])})
        for text in config_checks.homie_device(config)
    ]
    for text in config_checks.ignored_codes(config):
        key = text.values.get("key", text.values.get("sender"))
        found.append(Finding(_kind(text), text, {"key": _key(key)}))
    found += [Finding(_kind(text), text) for text in config_checks.broker_warnings(config)]
    found += [Finding("log_level_debug", t) for t in config_checks.log_level_warnings(config)]
    if config.radio.transport == "tcp":
        # Translators: security text (docs/translations.md): the radio's TCP interface has no
        # authentication (SEC-003)
        tcp = Text(
            "the radio over TCP: anyone who reaches its port controls the radio and can read its "
            "private key; prefer USB (docs/deployment.md)"
        )
        found.append(Finding("radio_over_tcp", tcp))
    return found


def _first(text: Text) -> object:
    """The key of the first contact a look-alike warning names, shortened as it shows it."""
    first = text.values["first"]
    return first.values["key"] if isinstance(first, Text) else first


# --- the host ---------------------------------------------------------------------------------


def host(state_dir: Path) -> list[Finding]:
    """The host this runs on, which is the gateway's container when run there: the free space
    where the state is kept, the automatic security updates, an update that waits for a restart.
    It runs apt-config, at most 30 s: never on the service's event loop."""
    found = []
    try:
        free = shutil.disk_usage(state_dir).free // 1_000_000
    except OSError:
        free = None
    if free is not None and free < DISK_LOW_MB:
        text = Text("{free} MB free for {path}", free=free, path=state_dir)
        found.append(Finding("disk_low", text, {"free_mb": free}))
    found += updates()
    if REBOOT_REQUIRED.exists():
        found.append(
            Finding("reboot_required", Text("an update waits for a restart of the container"))
        )
    return found


def updates() -> list[Finding]:
    """Whether apt's daily job installs the security updates: unattended-upgrades installed, and
    both of its settings on, as the job reads them (#107)."""
    if not UPGRADER.exists():
        text = Text(
            "unattended-upgrades is not installed: security updates wait for someone to install "
            "them (docs/deployment.md)"
        )
        return [Finding("updates_not_installed", text)]
    names = [f"SETTING{n}" for n in range(len(PERIODIC))]
    pairs = [part for pair in zip(names, PERIODIC, strict=True) for part in pair]
    try:
        answer = subprocess.run(  # noqa: S603 - a fixed program with fixed arguments
            [str(APT_CONFIG), "shell", *pairs],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        values = _shell_values(answer.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        text = Text(
            "cannot read apt's settings for automatic updates ({error}): apt-config dump "
            "APT::Periodic shows them",
            error=_failure(exc),
        )
        return [Finding("updates_unknown", text)]
    for name, setting in zip(names, PERIODIC, strict=True):
        value = values.get(name)
        if value is None:
            # Translators: {setting} is the name of an apt setting, such as
            # APT::Periodic::Unattended-Upgrade
            text = Text(
                "automatic updates are off: apt has no {setting}, which counts as 0: security "
                "updates wait for someone to install them (docs/deployment.md)",
                setting=setting,
            )
            return [Finding("updates_off", text, {"setting": setting})]
        if value.strip() in ("", "0"):
            # Translators: {setting} is the name of an apt setting, {value} its value
            text = Text(
                'automatic updates are off: apt has {setting} "{value}": security updates wait '
                "for someone to install them (docs/deployment.md)",
                setting=setting,
                value=value,
            )
            return [Finding("updates_off", text, {"setting": setting})]
    return []


def _shell_values(output: str) -> dict[str, str]:
    """The `NAME='value'` lines of `apt-config shell`; a ValueError for one it cannot read."""
    values: dict[str, str] = {}
    for line in output.splitlines():
        name, sep, quoted = line.partition("=")
        if not sep:
            raise ValueError(line)
        values[name] = "".join(shlex.split(quoted))
    return values


def _failure(exc: Exception) -> object:
    """Why apt-config gave no answer, in a few words."""
    if isinstance(exc, subprocess.CalledProcessError):
        # Translators: why apt-config gave no answer, shown in brackets in a line of doctor;
        # {status} is the number it exited with
        return Text("exit status {status}", status=exc.returncode)
    if isinstance(exc, OSError):
        return str(exc.strerror or exc)
    return str(exc) or type(exc).__name__


# --- the radio --------------------------------------------------------------------------------


def radio(state: Mapping[str, object], contacts: object) -> list[Finding]:
    """What the gateway's `state` and `contacts` documents say of its radio: its clock, its TCP
    link, its firmware (docs/mqtt-api.md)."""
    found = []
    offset = state.get("radio_clock_offset_s")
    if isinstance(offset, int | float) and offset > CLOCK_OFF_S:
        text = Text(
            "the radio's clock is {seconds} s ahead of the host's: up to an hour ahead, or by "
            "whole jumps of MeshCore's nRF52 clock, the gateway restarts the radio to set it back "
            "once no message is being delivered (docs/deployment.md, Troubleshooting)",
            seconds=offset,
        )
        found.append(Finding("radio_clock_ahead", text, {"seconds": round(offset)}))
    elif isinstance(offset, int | float) and -offset > CLOCK_OFF_S:
        text = Text(
            "the radio's clock is {seconds} s behind the host's: with [radio] set_clock the "
            "gateway moves it forward when the host's clock is plausible (docs/configuration.md)",
            seconds=-offset,
        )
        found.append(Finding("radio_clock_behind", text, {"seconds": round(-offset)}))
    if state.get("radio_link_contested"):
        # Translators: security text (docs/translations.md): another client took the radio's
        # TCP link (SEC-003)
        text = Text("another client took the radio's TCP link in the last hour")
        found.append(Finding("radio_link_contested", text))
    if isinstance(contacts, Mapping) and contacts.get("manage_reason") == "untested_firmware":
        firmware = str(state.get("firmware"))
        text = Text(
            "firmware {firmware} is not one the gateway is tested with: it takes no contact "
            "requests (docs/companions.md)",
            firmware=firmware,
        )
        found.append(Finding("radio_untested_firmware", text, {"firmware": firmware}))
    return found


def link(*, replugged: bool, download_mode: bool) -> list[Finding]:
    """Why the radio cannot be reached, where the gateway knows: plugged in again under another
    device number (radio.transport.device_gone), or restarted into its download mode."""
    found = []
    if replugged:
        text = Text(
            "the radio was plugged in again and got another device number: the container gets "
            "it when it starts again (pct reboot on the Proxmox host)"
        )
        found.append(Finding("radio_replugged", text))
    if download_mode:
        text = Text(
            "the radio restarted into its download mode and waits for a firmware upload: press "
            "its reset button, or switch it off and on, without holding its BOOT button"
        )
        found.append(Finding("radio_download_mode", text))
    return found


# --- the service ------------------------------------------------------------------------------


def restart(replaced: Sequence[str]) -> list[Finding]:
    """An update replaced what the service loaded (replaced.py), which restarts once nothing is
    on its way. The service names what was replaced; the document does not, so `doctor`, which
    reads the finding from there, gives none."""
    if replaced:
        text = Text(
            "an update replaced {replaced}: the gateway restarts once no message is queued or "
            "being delivered",
            replaced=", ".join(replaced),
        )
    else:
        text = Text(
            "an update replaced what the gateway loaded: it restarts once no message is queued "
            "or being delivered"
        )
    return [Finding("update_waits_for_restart", text)]


def update_check(
    succeeded_at: float | None, error: str | None, *, started: float, now: float
) -> list[Finding]:
    """No daily update check succeeded within 72 h of the service running, counted from its
    start or the last success, whichever is later: one rule for every cause, a network or GitHub
    that refuses, a file the check cannot take, a timer that never fires (ADR 0039, amended). It
    names the last check's error, or `not_run` when the last check recorded none."""
    since = started if succeeded_at is None else max(started, succeeded_at)
    if now - since < UPDATE_CHECK_LATE_S:
        return []
    return [_update_check_failing(error if error and _ERROR.fullmatch(error) else "not_run")]


def _update_check_failing(error: str) -> Finding:
    # Translators: {error} is the update check's code, such as network or not_run; the command
    # stays as it is
    text = Text(
        "no update check succeeded for 3 days ({error}): journalctl -u "
        "meshcore-home-gateway-update-check shows why",
        error=error,
    )
    return Finding("update_check_failing", text, {"error": error})


def radio_key(changed: str | None) -> list[Finding]:
    """The radio has another key than at the last connect (ADR 0038): a factory reset, a replaced
    radio, or a host that poses as the radio over TCP (threat model T5). `changed` is the new
    key's first 12 digits while the finding lasts, from the connect that found it until a window
    of Enrolling opens, at most 7 days (core.enrolling.changed_key); None: none. Every companion
    keeps the old key as a contact, so the household fixes it in each one's MeshCore app."""
    if changed is None:
        return []
    # Translators: security text (docs/translations.md): the radio's key changed; {key} is its
    # first 12 hex digits. Enrolling is the name of the gateway's mode in which the radio
    # announces itself to new devices for a while, as its switch in Home Assistant names it;
    # translate all of it, add nothing
    text = Text(
        "the radio has a new key ({key}…), which the household's companions do not know: if it "
        "was reset or replaced on purpose, open Enrolling, so that they add this home again, and "
        "add them to the radio again (docs/companions.md); if nobody did, first check which "
        "radio the gateway reaches: over TCP another host can pose as the radio",
        key=changed,
    )
    return [Finding("radio_key_changed", text, {"key": changed})]


def from_service(document: object) -> list[Finding]:
    """The findings of the service's `findings` document that only the running service can find
    (`FROM_SERVICE`), for `doctor`: so that its report and the household's dashboard say the same
    (ADR 0040). Nothing for a document it cannot read, nor for an entry whose code is no text,
    nor for a failing update check whose error is no code, nor for a new radio key that is not
    12 hex digits."""
    entries = document.get("findings") if isinstance(document, Mapping) else None
    named = {
        entry["code"]: entry.get("values")
        for entry in (entries if isinstance(entries, list) else [])
        if isinstance(entry, Mapping) and isinstance(entry.get("code"), str)
    }
    codes = FROM_SERVICE.intersection(named)
    found = link(replugged="radio_replugged" in codes, download_mode="radio_download_mode" in codes)
    found += restart(()) if "update_waits_for_restart" in codes else []
    values = named.get("update_check_failing")
    error = values.get("error") if isinstance(values, Mapping) else None
    if isinstance(error, str) and _ERROR.fullmatch(error):
        found.append(_update_check_failing(error))
    values = named.get("radio_key_changed")
    key = values.get("key") if isinstance(values, Mapping) else None
    if isinstance(key, str) and _KEY_PREFIX.fullmatch(key):
        found += radio_key(key)
    return found
