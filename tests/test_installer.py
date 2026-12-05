"""The Proxmox installer, run with stub Proxmox commands (pct, pveam, pvesm, pvesh, whiptail).

The stubs record every call and answer like a Proxmox VE 9 host would (output formats from the
Proxmox sources, see docs/deployment.md). The tests check the container that would be created,
the commands run inside it, and that the answers sent into the container render to a valid
configuration. The `pct exec` stub refuses commands that do not start from a clean environment,
and keeps what a command reads from its input as the file it writes (`cat >/root/NAME`).
The scripts sent into the container run on their own, against a directory that stands in for the
container's file system.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import grp
import hashlib
import http.server
import io
import os
import pty
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import textwrap
import threading
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from meshcore_home_gateway import __version__, i18n
from meshcore_home_gateway.cli import common as cli_common
from meshcore_home_gateway.cli import probe as cli_probe
from meshcore_home_gateway.cli.common import _json_text
from meshcore_home_gateway.config import Config, parse_config, render_config
from tests import dialog_texts

ROOT = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash") or "/bin/bash"
SCRIPT = ROOT / "deploy" / "proxmox" / "meshcore-home-gateway-lxc.sh"
ALICE = "a1" * 32
RELAY = "b2" * 32
TEMPLATE = "debian-13-standard_13.6-1_amd64.tar.zst"
SEP = "\x1f"  # between arguments in the call log
NL = "\x1e"  # stands for a newline inside an argument
LIB = "/usr/local/lib/meshcore-home-gateway"
CONFIG = "/etc/meshcore-home-gateway/config.toml"
ANSWERS = "/root/meshcore-home-gateway-answers"
SELF_TEST = "meshcore-home-gateway doctor --help"  # a line of the self-test's script

STUBS = {
    "pct": r"""
        log pct "$@"
        state="$STUB/ct-${2-}"
        case $1 in
          status)
            [[ -f $state ]] || { echo "Configuration file does not exist" >&2; exit 2; }
            echo "status: $(cat "$state")" ;;
          create) echo stopped >"$state" ;;
          list)  # the containers of the host, as pve-container prints them
            printf '%-10s %-10s %-12s %-20s\n' VMID Status Lock Name
            for file in "$STUB"/ct-*; do
              [[ -e $file ]] || continue
              id=${file##*/ct-}
              printf '%-10s %-10s %-12s %-20s\n' "$id" "$(cat "$file")" "" "ct$id"
            done ;;
          config) [[ ! -f $STUB/config-$2 ]] || cat "$STUB/config-$2" ;;
          start|reboot) echo running >"$state" ;;
          push) mkdir -p "$STUB/pushed"; cp "$3" "$STUB/pushed/$(basename "$4")" ;;
          exec)
            shift 3
            if [[ ${1-} != env || ${2-} != -i ]]; then echo "stub: no env -i" >&2; exit 97; fi
            shift 2
            language=""
            while [[ ${1-} == *=* ]]; do
              if [[ $1 == LANGUAGE=* ]]; then language=${1#LANGUAGE=}; fi
              shift
            done
            say() {  # a line of the program, in the pseudo-language when LANGUAGE names it
              printf 'meshcore-home-gateway: '
              if [[ $language == xx ]]; then printf '‹%s›\n' "$1"; else printf '%s\n' "$1"; fi
            }
            plan() {  # the plan's texts of `probe --list profile`: the log's, the box's in the
              local line  # pseudo-language when LANGUAGE names it
              for line; do printf 'plan\tlog\t%s\n' "$line"; done
              for line; do
                if [[ $language == xx ]]; then line="‹$line›"; fi
                printf 'plan\tbox\t%s\n' "$line"
              done
            }
            if [[ -p /dev/stdin ]]; then  # files sent into the container through the input
              mkdir -p "$STUB/pushed"
              cat >"$STUB/input"
              written='cat >/root/([^[:space:])]+)'
              if [[ $* =~ $written ]]; then
                cp "$STUB/input" "$STUB/pushed/${BASH_REMATCH[1]}"
              fi
            fi
            # exec, not a child: a signal to the group while bash forks reaches the parent only
            [[ -z ${SLEEP_AT-} || $* != *"$SLEEP_AT"* ]] || exec sleep 60
            case "$*" in
              *"meshcore-home-gateway doctor"*)  # the self-test: statuses in turn, DOCTOR_ANSWERS
                n=$(cat "$STUB/doctor-runs" 2>/dev/null || echo 0)
                echo $(( n + 1 )) >"$STUB/doctor-runs"
                # lxc-attach gives the command a terminal when one of its descriptors is one: on
                # Proxmox doctor's script left it and was hung up (SIGHUP, nothing printed)
                if [[ -t 0 || -t 1 || -t 2 ]]; then exit 129; fi
                read -ra codes <<<"${DOCTOR_ANSWERS:-0}"
                code=${codes[n]:-${codes[-1]}}  # the last one repeats; 3: a version without it
                case $code in
                  0) printf '  ok       the gateway is online\n'
                     [[ -z ${DOCTOR_WARNING-} ]] || printf '  warning  %s\n' "$DOCTOR_WARNING" ;;
                  1) printf '  ok       the gateway is online\n'
                     printf '  problem  the radio is not connected\n' >&2 ;;  # both streams count
                esac
                exit "$code" ;;
              *"--broker"*)  # the login check: exit statuses in turn from BROKER_ANSWERS
                n=$(cat "$STUB/broker-checks" 2>/dev/null || echo 0)
                echo $(( n + 1 )) >"$STUB/broker-checks"
                read -ra codes <<<"${BROKER_ANSWERS:-0}"
                code=${codes[n]:-${codes[-1]}}  # the last one repeats
                case $code in  # 3: a version without the check, 4: the settings refused
                  1) say 'broker refused the connection: Not authorized' ;;
                  4) say 'configuration error: mqtt.port: not a number' ;;
                esac
                exit "$code" ;;
              *'--output $dir/config.toml'*)  # the settings check
                [[ -z ${CHECK_FAILS-} ]] || { say bad >&2; exit 78; } ;;
              *"--interpreter"*)  # the staging: the staged version
                [[ -z ${INSTALL_FAILS-} ]] || exit 1
                echo "${STUB_VERSION:-0.0.0}" ;;
              *"config review"*"--list"*) printf '%b' "${REVIEW_LIST-}" ;;
              *"config review"*"--plan"*) printf '%b' "${REVIEW_PLAN-}" ;;
              *"config review"*"--notes")
                [[ -z ${NOTES_STATUS-} ]] || { say 'bad file' >&2; exit "$NOTES_STATUS"; }
                printf '%b' "${REVIEW_NOTES-}" ;;
              *"config review"*"--apply"*)  # the answers in $STUB/input
                [[ -z ${REVIEW_REFUSES-} ]] || exit 2
                [[ -z ${REVIEW_WRITES-} ]] || : >"$STUB/config-new" ;;
              "test -f /etc/meshcore-home-gateway/config.toml.new") [[ -e $STUB/config-new ]] ;;
              "rm -f /etc/meshcore-home-gateway/config.toml.new") rm -f "$STUB/config-new" ;;
              *"install switch --config-new"*) [[ -z ${SWITCH_FAILS-} ]] || exit 1 ;;
              *"mv -f /etc/meshcore-home-gateway/config.toml.reconfigure "*)  # put back by die
                [[ -z ${RESTORE_FAILS-} ]] || exit 1 ;;
              *"daemon-reload"*)  # the installation step: the switch
                [[ -z ${SWITCH_FAILS-} ]] || exit 1
                echo "${STUB_VERSION:-0.0.0}" ;;
              "meshcore-home-gateway --version")
                echo "meshcore-home-gateway ${STUB_VERSION:-0.0.0}" ;;
              *"--list channels"*)
                [[ -z ${PROBE_FAILS-} ]] || exit 1
                printf '%b' "${PROBE_CHANNELS:-0\\tPublic\\n1\\tAlerts\\n2\\tpublic\\n}" ;;
              *"--list contacts"*)
                [[ -n ${PROBE_ONLY_REPEATER-} ]] || printf '%s\tAlice Example\tchat\n' "$ALICE"
                printf '%s\tRelay\trepeater\n' "$RELAY" ;;
              *'--config $dir/profile.toml'*)  # the plan, with the answers as configuration
                if [[ -n ${PROBE_PLAN-} ]]; then printf '%b' "$PROBE_PLAN"; exit 0; fi
                found=$(printf '%b' "${PROBE_PROFILE:-$PROBE_DEFAULT}")
                current=$(sed -n 's/^name\t//p' <<<"$found")
                tested=$(sed -n 's/^tested\t//p' <<<"$found")
                manage=$(sed -n 's/^radio\.profile\.manage=//p' "$STUB/input")
                name=$(sed -n 's/^radio\.profile\.name=//p' "$STUB/input")
                case ${manage:-auto}/$tested in
                  observe/*|auto/no) action=reported ;;
                  *) action=set ;;
                esac
                printf 'name\t%s\ntested\t%s\n' "$current" "$tested"
                printf 'change\tmanual_add\tfalse\ttrue\t%s\n' "$action"
                lines=("the plan ($action):" "  manual_add: false -> true")
                if [[ -n $name && $name != "$current" ]]; then
                  printf 'change\tname\t"%s"\t"%s"\t%s\n' "$current" "$name" "$action"
                  lines+=("  name: \"$current\" -> \"$name\"")
                fi
                plan "${lines[@]}" ;;
              *"--list profile"*)  # a version before the managed profile: no such list
                [[ -z ${PROBE_NO_PROFILE-} ]] || exit 2
                [[ -z ${PROBE_PROFILE_FAILS-} ]] || exit 1  # the radio did not answer
                printf '%b' "${PROBE_PROFILE:-$PROBE_DEFAULT}" ;;
              "getent group dialout") printf 'dialout:x:%s:\n' "${CT_DIALOUT_GID:-20}" ;;
              *"config answers"*) cat "$STUB/current" ;;
              "test -f /run/meshcore-home-gateway/update-check") [[ -n ${CHECK_MARKER-} ]] ;;
              "test -f "*) [[ -e $STUB/current ]] ;;
            esac ;;
        esac
    """,
    "pvesh": r"""
        log pvesh "$@"
        [[ -z ${PVESH_FAILS-} ]] || exit 1
        if [[ $* == *--vmid* ]]; then
          id=${!#}
          if [[ -e $STUB/ct-$id || -e $STUB/vm-$id ]]; then
            echo "VM $id already exists" >&2; exit 255
          fi
          echo "$id"
        else
          echo 105
        fi
    """,
    "pvesm": r"""
        log pvesm "$@"
        [[ -z ${PVESM_FAILS-} ]] || exit 1
        echo "Name         Type     Status     Total (KiB)    Used (KiB) Available (KiB)    %"
        if [[ $* == *rootdir* ]]; then
          echo "local-zfs    zfspool  inactive          0             0               0  N/A"
          echo "local-lvm    lvmthin  active      1048576        104857          943719 10.00%"
        fi
        if [[ $* == *vztmpl* ]]; then
          echo "local        dir      active      1048576        104857          943719 10.00%"
        fi
    """,
    "pveam": r"""
        log pveam "$@"
        case $1 in
          update)
            if [[ -n ${PVEAM_UPDATE_FAILS-} ]]; then
              echo "update failed - see /var/log/pveam.log for details" >&2
            else
              echo "update successful"
            fi ;;
          available)
            printf '%-15s %-60s %s\n' \
              system debian-12-standard_12.12-1_amd64.tar.zst amd64 \
              system debian-13-standard_13.1-2_amd64.tar.zst amd64 \
              system debian-13-standard_13.6-1_amd64.tar.zst amd64 \
              system debian-13-standard_13.6-1_arm64.tar.zst arm64 ;;
          download)
            if [[ -n ${PVEAM_DOWNLOAD_FAILS-} ]]; then
              echo "TASK ERROR: download failed" >&2
            else
              : >"$STUB/tmpl-$3"
            fi ;;
          list)
            printf '%-60s %-6s\n' NAME SIZE
            for file in "$STUB"/tmpl-*; do
              if [[ -e $file ]]; then printf '%-60s %s\n' "$2:vztmpl/${file##*/tmpl-}" 123.93MB; fi
            done ;;
        esac
    """,
    "wget": r"""
        log wget "$@"
        [[ -z ${WGET_FAILS-} ]] || exit 4  # a network failure
        address=${!#}
        file=$STUB/www/${address#https://}  # what the test serves at that address
        [[ -f $file ]] || exit 8  # the server answered with an error
        cat -- "$file"
    """,
    "pveversion": 'echo "pve-manager/${PVE_VERSION:-9.0.10}/0123abcd (running kernel: 6.14)"',
    "dpkg-query": 'printf "%s" "${PVE_CONTAINER:-6.1.14}"',
    "id": 'echo "${STUB_UID:-0}"',
    "whiptail": r"""
        log whiptail "$@"
        printf '%s\n' "${LC_ALL-unset}" >>"$STUB/whiptail-locale"
        positional=0 ended=0  # like popt: after the box type, '-' starts an option unless after --
        for arg in "$@"; do
          if (( positional && ! ended )); then
            if [[ $arg == -- ]]; then ended=1; continue; fi
            if [[ $arg == -* ]]; then echo "$arg: unknown option" >&2; exit 1; fi
          fi
          case $arg in
            --inputbox|--passwordbox|--yesno|--menu|--checklist|--msgbox) positional=1 ;;
          esac
        done
        printf '\033[H[screen]'  # the real one draws on stdout; captured, it would corrupt answers
        [[ $* == *--msgbox* ]] && exit 0
        answer=$(head -n 1 "$STUB/dialog"); sed -i 1d "$STUB/dialog"
        [[ $answer != '<cancel>' ]] || exit 1  # the Cancel button
        if [[ $* == *--yesno* ]]; then [[ $answer == yes ]]; exit; fi
        printf '%s' "$answer" | tr '|' '\n' >&2
    """,
}

CURRENT = f"""\
radio.transport=serial
radio.device={{serial}}
mqtt.host=old.example.org
mqtt.username=bridge
mqtt.password=old-secret
mqtt.node_id=gw1
mqtt.insecure=true
messages.queue_size=50
commands.senders={ALICE}
commands.words=status
target.my-alerts=channel:1
target.alice=contact:{ALICE}
"""


@dataclass
class Host:
    root: Path
    serial: Path
    installer: Path = SCRIPT  # the script the tests run

    def calls(self, tool: str | None = None) -> list[list[str]]:
        log = self.root / "calls.log"
        text = log.read_text(encoding="utf-8") if log.exists() else ""
        lines = [line for line in text.split("\n") if line]  # not splitlines(): it splits at NL
        records = [[arg.replace(NL, "\n") for arg in line.split(SEP)] for line in lines]
        return [r for r in records if tool is None or r[0] == tool]

    def pct(self, action: str) -> list[list[str]]:
        return [c for c in self.calls("pct") if c[1] == action]

    def inside_args(self) -> list[list[str]]:
        """Commands run in the container, without the `env -i NAME=value ...` prefix."""
        commands = []
        for call in self.pct("exec"):
            args = call[6:]  # pct exec ID -- env -i
            while args and "=" in args[0]:
                args = args[1:]
            commands.append(args)
        return commands

    def inside(self) -> list[str]:
        return [" ".join(args) for args in self.inside_args()]

    def script(self, marker: str) -> str:
        """The `bash -c` script run in the container that contains `marker`."""
        (script,) = [a[2] for a in self.inside_args() if a[:2] == ["bash", "-c"] and marker in a[2]]
        return script

    def dialogs(self) -> list[list[str]]:
        return [c for c in self.calls("whiptail") if "--msgbox" not in c]

    def pushed(self, name: str) -> str:
        return (self.root / "pushed" / name).read_text(encoding="utf-8")

    def config(self) -> Config:
        return parse_config(render_config(self.pushed("meshcore-home-gateway-answers")))

    def log_text(self) -> str:
        return (self.root / "calls.log").read_text(encoding="utf-8")


def install_stubs(root: Path, real: frozenset[str] = frozenset()) -> Host:
    """Write the stub commands to `root/bin`, except those in `real`, and a serial device."""
    bin_dir = root / "bin"
    bin_dir.mkdir()
    serial_dir = root / "by-id"
    serial_dir.mkdir()
    serial = serial_dir / "usb-Example_Radio_0001-if00"
    serial.write_text("", encoding="utf-8")
    prelude = (
        "#!/usr/bin/env bash\nset -eu\n"
        f"log() {{ local IFS=$'{SEP}'; local line=\"$*\"; line=${{line//$'\\n'/$'{NL}'}}; "
        'printf "%s\\n" "$line" >>"$STUB/calls.log"; }\n'
        # what `probe --list profile` finds on the radio, unless PROBE_PROFILE says otherwise
        "PROBE_DEFAULT='name\\tMeshCore-ab12\\ntested\\tyes\\nwrites\\tyes\\n"
        "change\\tmanual_add\\tfalse\\ttrue\\tset\\n'\n"
    )
    for name, body in STUBS.items():
        if name not in real:
            path = bin_dir / name
            path.write_text(prelude + textwrap.dedent(body).lstrip(), encoding="utf-8")
            path.chmod(0o755)
    return Host(root, serial)


# the installer's block of language packs, between its marker lines (tools/i18n.py)
LANGUAGE_PACKS = re.compile(
    r"^# --- language packs: .*?\n(.*?)^# --- end of language packs$", re.MULTILINE | re.DOTALL
)
ENGLISH_ONLY = "L10N_ORDER=(en)\ndeclare -A L10N_NAME=([en]=English)\ndeclare -A L10N_SHA256=()\n"


def own_checkout(root: Path, text: str) -> Path:
    """The installer `text` in a checkout of its own, with the checkout's src, tools and unit
    linked and no language packs next to it: it would download main's."""
    (root / "deploy" / "proxmox").mkdir(parents=True)
    for part in ("src", "tools", "deploy/systemd"):
        (root / part).symlink_to(ROOT / part)
    script = root / SCRIPT.relative_to(ROOT)
    script.write_text(text, encoding="utf-8")
    return script


@pytest.fixture(scope="session")
def english_only(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The installer as it runs while it offers English only, whatever languages this version
    ships: these tests answer its English dialogs, test_installer_language.py the language menu.
    In a checkout of its own."""
    text = SCRIPT.read_text(encoding="utf-8")
    (block,) = LANGUAGE_PACKS.finditer(text)
    return own_checkout(
        tmp_path_factory.mktemp("english-only"),
        text[: block.start(1)] + ENGLISH_ONLY + text[block.end(1) :],
    )


@pytest.fixture
def host(tmp_path: Path, english_only: Path) -> Host:
    return dataclasses.replace(install_stubs(tmp_path), installer=english_only)


def test_the_tests_run_the_script_with_english_only(host: Host) -> None:
    """Only its block of language packs differs from the script's (docs/translations.md, Adding
    a language)."""
    assert host.installer != SCRIPT
    ours, real = host.installer.read_text(encoding="utf-8"), SCRIPT.read_text(encoding="utf-8")
    (block,) = LANGUAGE_PACKS.finditer(ours)
    (original,) = LANGUAGE_PACKS.finditer(real)
    assert block.group(1) == ENGLISH_ONLY
    assert ours[: block.start(1)] == real[: original.start(1)]
    assert ours[block.end(1) :] == real[original.end(1) :]


def installer_env(host: Host, env: dict[str, str] | None = None) -> dict[str, str]:
    return {
        "PATH": f"{host.root / 'bin'}:{os.environ['PATH']}",
        "STUB": str(host.root),
        "ALICE": ALICE,
        "RELAY": RELAY,
        "MESHCORE_HOME_GATEWAY_SERIAL_DIR": str(host.serial.parent),
        "MESHCORE_HOME_GATEWAY_SELF_TEST_WAIT_S": "0",
        "STUB_VERSION": __version__,
        **(env or {}),
    }


def run_installer(
    host: Host,
    *args: str,
    dialog: list[str] | None = None,
    env: dict[str, str] | None = None,
    script: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    if dialog is not None:
        (host.root / "dialog").write_text("\n".join(dialog) + "\n", encoding="utf-8")
    path = host.installer if script is None else script
    return subprocess.run(  # noqa: S603 - our script with fixed arguments
        [BASH, str(path), *args],
        env=installer_env(host, env),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )


def interrupt_installer(
    host: Host, sig: signal.Signals, during: str, *args: str
) -> subprocess.CompletedProcess[str]:
    """Run the installer and send `sig` to its process group during a command in the container.

    Like Ctrl-C or a closed SSH session, which signal the whole foreground process group.
    """
    process = subprocess.Popen(  # noqa: S603 - our script with fixed arguments
        [BASH, str(host.installer), *args],
        env=installer_env(host, {"SLEEP_AT": during}),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not any(during in c for c in host.inside()):
            assert process.poll() is None, process.communicate()[1]
            assert time.monotonic() < deadline, f"the installer did not reach {during!r}"
            time.sleep(0.05)
        os.killpg(process.pid, sig)
        stdout, stderr = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)


def path_without(host: Host, *commands: str) -> str:
    """The stubs and the test's PATH without `commands`: directories that hold one become links."""
    for command in commands:
        (host.root / "bin" / command).unlink(missing_ok=True)
    directories = [host.root / "bin"]
    for number, entry in enumerate(os.environ["PATH"].split(os.pathsep)):
        directory = Path(entry)
        if any((directory / command).exists() for command in commands):
            directory, original = host.root / f"path-{number}", directory
            directory.mkdir()
            for path in original.iterdir():
                if path.name not in commands:
                    (directory / path.name).symlink_to(path)
        directories.append(directory)
    return os.pathsep.join(str(d) for d in directories)


def answers_file(host: Host, text: str | None = None) -> Path:
    path = host.root / "answers.txt"
    if text is None:
        text = (
            f"radio.choice={host.serial}\nmqtt.host=broker.example.org\n"
            "mqtt.username=meshcore-home-gateway\nmqtt.password=s3cret=x\n"
            f"targets.channels=1\ntargets.contacts={ALICE}\ncommands.senders={ALICE}\n"
            "commands.words=status,arm\nmqtt.insecure=true\n"  # commands without TLS (SEC-004)
        )
    path.write_text(text, encoding="utf-8")
    return path


def existing_container(host: Host, state: str = "running") -> None:
    (host.root / "ct-105").write_text(state, encoding="utf-8")
    (host.root / "current").write_text(CURRENT.format(serial=host.serial), encoding="utf-8")


def create_options(host: Host) -> dict[str, str]:
    (create,) = host.pct("create")
    return dict(zip(create[4::2], create[5::2], strict=True))


@dataclass
class Container:
    """A container's file system below `root`, to run the scripts the installer sends into it.

    Absolute paths in a script move below `root`. `python3` and the container's /usr/bin/python3
    are the Python running the tests; `systemctl` and the commands added with `stub` record their
    arguments.
    """

    root: Path

    def path(self, absolute: str) -> Path:
        return self.root / absolute.lstrip("/")

    def stub(self, name: str, body: str = "") -> None:
        path = self.root / "stubs" / name
        path.write_text(
            f'#!/bin/sh\nprintf "%s\\n" "$*" >>"{self.root}/{name}.log"\n{body}\n', encoding="utf-8"
        )
        path.chmod(0o755)

    def calls(self, name: str) -> list[str]:
        log = self.root / f"{name}.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def receive(self, host: Host, path: str) -> None:
        """Put the file the installer sent to `path` (through a command's input) there."""
        shutil.copy(host.root / "pushed" / Path(path).name, self.path(path))

    def run(
        self, script: str, stdin: str = "", args: tuple[str, ...] = ()
    ) -> subprocess.CompletedProcess[str]:
        absolute = r"(?<![\w.-])/(?=(?:etc|root|usr/local)/)"
        script = re.sub(absolute, lambda _: f"{self.root}/", script)
        script = re.sub(r"(?<=\s)/usr/bin/python3\b", lambda _: sys.executable, script)
        return subprocess.run(  # noqa: S603 - a script of the installer
            [BASH, "-c", script, "-", *args],
            env={"PATH": f"{self.root / 'stubs'}:{os.environ['PATH']}"},
            input=stdin,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )


def install_in(
    host: Host, container: Container, prefix: str = ""
) -> subprocess.CompletedProcess[str]:
    """The staging, then the switch the installer sent into the container: the shell's, since
    the program's needs root (tests/test_install_switch.py). Returns the staging's run."""
    staged = container.run(prefix + host.script("build_pyz.py"))
    if staged.returncode == 0:
        switched = container.run(host.script("install switch"), args=(staged.stdout.strip(), ""))
        assert switched.returncode == 0, switched.stderr
    return staged


@pytest.fixture
def container(tmp_path: Path) -> Container:
    root = tmp_path / "container"
    for directory in (
        "stubs",
        "root",
        "etc/meshcore-home-gateway",
        "etc/systemd/system",
        "usr/local/bin",
    ):
        (root / directory).mkdir(parents=True)
    container = Container(root)
    container.stub("python3", f'exec "{sys.executable}" "$@"')
    container.stub("systemctl")
    # not root, as in CI: as root the switch would call the program, whose path check sees the
    # real /usr/local/lib and not the one below `root` (tests/test_install_switch.py covers it)
    container.stub("id", "echo 1000")
    return container


# --- installation ------------------------------------------------------------------------------


def test_unattended_install_creates_and_configures_the_container(host: Host) -> None:
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 0, result.stderr

    (create,) = host.pct("create")
    assert create[2:4] == ["105", f"local:vztmpl/{TEMPLATE}"]  # newest Debian 13, amd64
    options = create_options(host)
    assert options["--unprivileged"] == "1"  # not the default on Proxmox VE 8
    assert options["--features"] == "nesting=1"  # systemd 257 needs it
    assert options["--rootfs"] == "local-lvm:2"  # first *active* storage for containers
    assert options["--net0"] == "name=eth0,bridge=vmbr0,ip=dhcp"
    assert (options["--onboot"], options["--timezone"]) == ("1", "host")
    assert ["pveam", "download", "local", TEMPLATE] in host.calls()
    assert ["pct", "set", "105", "--dev0", f"path={host.serial},gid=20,mode=0660"] in host.calls()
    assert not host.pct("reboot")  # dialout has GID 20 in the container

    order = [c[1] for c in host.calls("pct")]
    assert order.index("create") < order.index("set") < order.index("start") < order.index("exec")
    assert all(c[3:6] == ["--", "env", "-i"] for c in host.pct("exec"))
    assert not host.pct("push")  # files go through the input of commands: none on the host

    inside = host.inside()
    (packages,) = [c for c in inside if "apt-get install" in c]
    assert "python3-paho-mqtt" in packages
    # Debian's security updates (OPS-001); the downloaded packages are not kept (OPS-013)
    assert "unattended-upgrades" in packages
    assert packages.endswith("&& apt-get clean")
    assert any("SystemMaxUse=100M" in c for c in inside)  # OPS-009
    assert any("build_pyz.py" in c and "/usr/bin/python3 -I" in c for c in inside)
    assert any("config render" in c and "--group meshcore-home-gateway" in c for c in inside)
    assert inside[-4:] == [
        "systemctl enable --now meshcore-home-gateway",
        "systemctl is-active --quiet meshcore-home-gateway",
        "test -f /run/meshcore-home-gateway/update-check",  # ADR 0039, for the summary
        f"bash -c {host.script(SELF_TEST)}",
    ]

    config = host.config()
    assert config.radio.device == str(host.serial)
    assert config.mqtt.password == "s3cret=x"
    assert {t.alias: t.channel_index for t in config.targets if t.channel_index is not None} == {
        "alerts": 1
    }
    assert {t.alias: t.public_key for t in config.targets if t.public_key} == {
        "alice-example": ALICE
    }
    assert config.commands.senders == frozenset({ALICE})
    assert config.commands.words == frozenset({"status", "arm"})
    # a new installation publishes only the channels the household chose (SEC-012); of other
    # people's radios it keeps what the default keeps (ADR 0032), as the installer writes none
    assert config.messages.publish_channels == "targets"
    assert config.contacts.heard_nodes == "full"
    assert "heard_nodes" not in host.pushed("meshcore-home-gateway-answers")
    assert config.telemetry.ask == "household"  # SEC-016
    assert "s3cret" not in result.stderr + host.log_text()  # the password is never logged


PREFERENCES = ("homeassistant.discovery", "homeassistant.device_name", "messages.ascii_only")


def test_the_installer_writes_a_preference_only_when_set_or_changed(host: Host) -> None:
    """ADR 0036, rule 7: the defaults stay the program's, so that the file follows them; an
    answer, also one equal to the default, and a value the file had stay written."""
    assert run_installer(host, "--answers", str(answers_file(host))).returncode == 0
    pushed = host.pushed("meshcore-home-gateway-answers")
    assert not [key for key in PREFERENCES if f"\n{key}=" in f"\n{pushed}"]
    assert "\nmqtt.base_topic=meshcore\n" in f"\n{pushed}"  # identity settings stay written
    (host.root / "ct-105").unlink()  # the same installation again
    text = answers_file(host).read_text(encoding="utf-8") + "messages.ascii_only=false\n"
    answers = answers_file(host, text + "homeassistant.device_name=Haus\n")
    assert run_installer(host, "--answers", str(answers)).returncode == 0
    pushed = host.pushed("meshcore-home-gateway-answers")
    assert "\nmessages.ascii_only=false\n" in f"\n{pushed}"
    assert "\nhomeassistant.device_name=Haus\n" in f"\n{pushed}"
    assert "homeassistant.discovery=" not in pushed


def test_reconfigure_keeps_the_preferences_the_file_pins(host: Host) -> None:
    existing_container(host)
    current = host.root / "current"
    current.write_text(
        current.read_text(encoding="utf-8") + "messages.ascii_only=false\n", encoding="utf-8"
    )
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    assert run_installer(host, "--reconfigure", "105", "--answers", str(answers)).returncode == 0
    pushed = host.pushed("meshcore-home-gateway-answers")
    assert "\nmessages.ascii_only=false\n" in f"\n{pushed}"
    assert "homeassistant.discovery=" not in pushed


def test_an_answer_keeps_publishing_every_channel(host: Host) -> None:
    answers = answers_file(host)
    extra = "messages.publish_channels=all\ncontacts.heard_nodes=full\ntelemetry.ask=all\n"
    answers.write_text(answers.read_text(encoding="utf-8") + extra)
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert host.config().messages.publish_channels == "all"
    assert host.config().contacts.heard_nodes == "full"
    assert host.config().telemetry.ask == "all"


def test_device_group_is_corrected_when_dialout_differs(host: Host) -> None:
    result = run_installer(host, "--answers", str(answers_file(host)), env={"CT_DIALOUT_GID": "30"})
    assert result.returncode == 0, result.stderr
    assert ["pct", "set", "105", "--dev0", f"path={host.serial},gid=30,mode=0660"] in host.calls()
    assert ["pct", "reboot", "105"] in host.calls()


def test_radio_over_tcp_needs_no_device(host: Host) -> None:
    answers = answers_file(
        host,
        "radio.choice=tcp\nradio.host=192.0.2.30\nradio.port=5001\nmqtt.host=broker\n"
        "radio.tcp_unauthenticated=true\n",
    )
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert not host.pct("set")
    assert any("probe --tcp 192.0.2.30:5001 --list channels" in c for c in host.inside())
    config = host.config()
    assert (config.radio.transport, config.radio.host, config.radio.port) == (
        "tcp",
        "192.0.2.30",
        5001,
    )
    assert config.radio.tcp_unauthenticated is True
    # the summary says what was chosen (OPS-010), in place of the note on re-plugging a USB radio
    assert (
        "The radio is reached over TCP without authentication (192.0.2.30:5001): whoever "
        "reaches it can control it and read its private key."
    ) in result.stderr
    assert "re-plugging" not in result.stderr


@pytest.mark.parametrize(
    ("login", "posture"),
    [
        ("mqtt.tls=true\nmqtt.username=bridge\nmqtt.password=pw\n", "TLS, user 'bridge'"),
        ("mqtt.tls=false\nmqtt.username=bridge\nmqtt.password=pw\n", "no TLS, user 'bridge'"),
        ("mqtt.tls=true\n", "TLS, no user name"),
        ("mqtt.tls=false\n", "no TLS, no user name"),
    ],
)
def test_the_summary_names_how_the_broker_connection_is_secured(
    host: Host, login: str, posture: str
) -> None:
    """OPS-010: "login accepted" alone does not say that the messages cross the network in
    the clear, or that the broker may let anyone in."""
    answers = answers_file(
        host,
        f"radio.choice={host.serial}\nmqtt.host=broker.example.org\n{login}targets.channels=1\n",
    )
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert f"Broker:       login accepted ({posture})\n" in result.stderr
    assert "After re-plugging the radio: pct reboot 105" in result.stderr


UPDATE_CHECK_NOTE = (
    "Once a day the container asks GitHub for a new version, which Home Assistant shows; "
    f"GitHub sees its public address. Off: [updates] check = false in {CONFIG}, then restart "
    "the service."
)


@pytest.mark.parametrize("check", ["1", ""])
def test_the_summary_says_what_the_daily_update_check_shows_github(host: Host, check: str) -> None:
    """ADR 0039: while the started service has switched the check on, the last screen of a new
    installation says that GitHub sees the container's address once a day, and how to switch it
    off; a version that has no check, or a configuration with it off, gets no such line."""
    result = run_installer(host, "--answers", str(answers_file(host)), env={"CHECK_MARKER": check})
    assert result.returncode == 0, result.stderr
    assert (UPDATE_CHECK_NOTE in " ".join(result.stderr.split())) is bool(check)
    assert "test -f /run/meshcore-home-gateway/update-check" in host.inside()


def test_a_reconfigure_does_not_name_the_update_check_again(host: Host) -> None:
    """The installation named it; a reconfigure, which never asks for it, does not again."""
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_installer(
        host, "--reconfigure", "105", "--answers", str(answers), env={"CHECK_MARKER": "1"}
    )
    assert result.returncode == 0, result.stderr
    assert "Once a day the container asks GitHub" not in result.stderr
    assert "test -f /run/meshcore-home-gateway/update-check" not in host.inside()


def doctor_runs(host: Host) -> int:
    runs = host.root / "doctor-runs"
    return int(runs.read_text(encoding="utf-8")) if runs.exists() else 0


def test_the_installation_ends_with_the_gateway_s_own_check(host: Host) -> None:
    """Once the service runs, the gateway checks itself (`doctor`: the configuration, the broker,
    the radio it reports, the host). Passed, the summary says so in one line."""
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 0, result.stderr
    assert host.inside()[-1] == f"bash -c {host.script(SELF_TEST)}"
    assert doctor_runs(host) == 1
    assert "self-test passed (meshcore-home-gateway doctor in container 105)" in result.stderr
    assert "Self-test:    passed\n" in result.stderr


def test_the_warnings_of_a_self_test_that_passed_are_shown(host: Host) -> None:
    """doctor passes with warnings, such as the code secret of a sender that --reconfigure
    dropped (#80): the warning, which the journal alone showed before, is in the report the
    installer shows, as are the lines that are ok."""
    warning = "commands.codes_file: the secret is ignored"
    answers = str(answers_file(host))
    result = run_installer(host, "--answers", answers, env={"DOCTOR_WARNING": warning})
    assert result.returncode == 0, result.stderr
    _, report = result.stderr.split("self-test passed (meshcore-home-gateway doctor in container")
    assert f"  ok       the gateway is online\n  warning  {warning}\n" in report
    assert result.stderr.count(warning) == 1
    assert "Self-test:    passed\n" in result.stderr


def test_the_self_test_waits_for_the_radio(host: Host) -> None:
    """The service reports itself ready before its radio connects: the check runs again until
    it passes."""
    answers = str(answers_file(host))
    result = run_installer(host, "--answers", answers, env={"DOCTOR_ANSWERS": "1 1 0"})
    assert result.returncode == 0, result.stderr
    assert doctor_runs(host) == 3
    assert "Self-test:    passed\n" in result.stderr
    assert "problem  the radio" not in result.stderr


def test_problems_of_the_self_test_are_shown_and_the_installation_stays(host: Host) -> None:
    """After about a minute the report is shown, both of doctor's streams, once: the service keeps
    running, the container stays."""
    answers = str(answers_file(host))
    result = run_installer(host, "--answers", answers, env={"DOCTOR_ANSWERS": "1"})
    assert result.returncode == 0, result.stderr
    assert doctor_runs(host) == 8
    _, report = result.stderr.split("warning: the self-test found problems")
    assert "  ok       the gateway is online\n  problem  the radio is not connected\n" in report
    assert result.stderr.count("problem  the radio") == 1
    command = "pct exec 105 -- /usr/local/bin/meshcore-home-gateway doctor"
    assert f"Self-test:    problems found (see above): {command}\n" in result.stderr
    assert not host.pct("destroy")


def test_a_self_test_that_prints_nothing_shows_its_status(host: Host) -> None:
    """Never an empty report: doctor hung up on Proxmox printed nothing, and the warning stood
    alone."""
    answers = str(answers_file(host))
    result = run_installer(host, "--answers", answers, env={"DOCTOR_ANSWERS": "129"})
    assert result.returncode == 0, result.stderr
    assert (
        "(meshcore-home-gateway doctor in container 105):\n"
        "(doctor printed nothing, exit status 129)\n"
    ) in result.stderr


def run_from_a_terminal(host: Host, *args: str) -> tuple[int, str]:
    """The installer with its messages on a terminal, as on a Proxmox host: its exit status and
    what the terminal showed."""
    controller, terminal = pty.openpty()
    process = subprocess.Popen(  # noqa: S603 - our script with fixed arguments
        [BASH, str(host.installer), *args],
        env=installer_env(host),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=terminal,
    )
    os.close(terminal)
    shown = bytearray()
    deadline = time.monotonic() + 60
    try:
        while time.monotonic() < deadline:
            if not select.select([controller], [], [], 1)[0]:
                continue
            try:
                chunk = os.read(controller, 4096)
            except OSError:  # Linux: EIO once nothing holds the terminal
                break
            if not chunk:
                break
            shown += chunk
    finally:
        os.close(controller)
        if process.poll() is None:
            process.kill()
    return process.wait(timeout=10), shown.decode().replace("\r\n", "\n")


def test_the_self_test_runs_doctor_without_a_terminal(host: Host) -> None:
    """Run from a terminal, as on a Proxmox host: lxc-attach gives the command a terminal when one
    of its own descriptors is one, and doctor was hung up (an empty report). It gets none."""
    status, shown = run_from_a_terminal(host, "--answers", str(answers_file(host)))
    assert status == 0, shown
    assert doctor_runs(host) == 1
    assert "Self-test:    passed\n" in shown


def test_a_version_without_doctor_is_not_checked(host: Host) -> None:
    answers = str(answers_file(host))
    result = run_installer(host, "--answers", answers, env={"DOCTOR_ANSWERS": "3"})
    assert result.returncode == 0, result.stderr
    assert doctor_runs(host) == 1
    assert f"Self-test:    not run (version {__version__} has no doctor command)\n" in (
        result.stderr
    )


@pytest.mark.parametrize(
    ("program", "status", "streams"),
    [
        ('[ "$*" != "doctor --help" ] || exit 2', 3, ("", "")),  # a version without the command
        (
            '[ "$*" != doctor ] || { echo "  ok  online"; echo "  problem  radio" >&2; exit 1; }',
            1,
            ("  ok  online\n", "  problem  radio\n"),
        ),
        ('[ "$*" != doctor ] || echo "  ok  online"', 0, ("  ok  online\n", "")),
    ],
)
def test_the_self_test_script_tells_a_version_without_doctor(
    host: Host, container: Container, program: str, status: int, streams: tuple[str, str]
) -> None:
    """The script run in the container: exit 3 when the program has no `doctor`, else doctor's
    status and its two streams as they are; the installer joins them on its side."""
    assert run_installer(host, "--answers", str(answers_file(host))).returncode == 0
    container.stub("meshcore-home-gateway", program)
    run = container.run(host.script(SELF_TEST))
    assert (run.returncode, (run.stdout, run.stderr)) == (status, streams)


def test_a_radio_over_tcp_needs_the_acknowledgement(host: Host) -> None:
    """SEC-003: whoever reaches the TCP interface owns the radio and its key. Without the answer
    the settings check names the setting, before anything is created."""
    answers = answers_file(host, "radio.choice=tcp\nradio.host=192.0.2.30\nmqtt.host=broker\n")
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 1
    assert "radio.tcp_unauthenticated: the radio's TCP interface has no authentication" in (
        result.stderr
    )
    assert not host.pct("create")


def test_a_declined_tcp_radio_offers_the_radios_again(host: Host) -> None:
    """The dialog says what TCP exposes; no: the menu again, here for the USB radio."""
    dialog = [
        "default",
        "tcp",
        "192.0.2.30",
        "5000",  # setup, radio, its address and port
        "no",  # TCP declined
        str(host.serial),  # the radio again
        "broker.example.org",
        "no",
        "bridge",
        "pw",
        "yes",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    assert len(host.dialogs()) == len(dialog)
    (warning,) = [
        c for c in host.dialogs() if "--yesno" in c and any("no authentication" in a for a in c)
    ]
    assert "--defaultno" in warning
    assert any("read its private key" in a for a in warning)
    config = host.config()
    assert (config.radio.transport, config.radio.device) == ("serial", str(host.serial))
    assert config.radio.tcp_unauthenticated is False


def test_an_accepted_tcp_radio_is_written_with_the_acknowledgement(host: Host) -> None:
    dialog = [
        "default",
        "tcp",
        "192.0.2.30",
        "5000",
        "yes",  # TCP accepted
        "broker.example.org",
        "no",
        "bridge",
        "pw",
        "yes",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    config = host.config()
    assert (config.radio.transport, config.radio.tcp_unauthenticated) == ("tcp", True)


@pytest.mark.parametrize("radio", ["serial", "tcp"])
def test_the_final_message_names_the_radio_after_its_first_line(host: Host, radio: str) -> None:
    """whiptail cuts the end of a text its box does not hold: the line about the radio, above all
    the warning about a radio over TCP, follows the first line, before the rows a long user name
    or a long command makes longer (#190). The log has the same text."""
    chosen = ["tcp", "192.0.2.30", "5000", "yes"] if radio == "tcp" else [str(host.serial)]
    dialog = ["default", *chosen, "broker.example.org", "no", "bridge", "pw", "yes", "1", "", ""]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    (box,) = [c for c in host.calls("whiptail") if any("runs in container" in a for a in c)]
    text = box[-3]
    lines = text.split("\n")
    assert lines[0] == f"meshcore-home-gateway {__version__} runs in container 105."
    if radio == "tcp":
        assert lines[1] == (
            "The radio is reached over TCP without authentication (192.0.2.30:5000): whoever "
            "reaches it can control it and read its private key."
        )
        rows = lines[2:]
    else:
        assert lines[1:3] == [
            "The container starts only while the radio is plugged in.",
            "After re-plugging the radio: pct reboot 105",
        ]
        rows = lines[3:]
    assert rows[:2] == ["", "Broker:       login accepted (no TLS, user 'bridge')"]
    assert rows[-1].startswith("Update:       ")
    assert f"meshcore-home-gateway: {text}\n" in result.stderr


def test_an_ipv6_radio_address_reaches_probe_in_brackets(host: Host) -> None:
    answers = answers_file(
        host,
        "radio.choice=tcp\nradio.host=2001:db8::30\nradio.port=5001\nmqtt.host=broker\n"
        "radio.tcp_unauthenticated=true\n",
    )
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert any("probe --tcp [2001:db8::30]:5001 --list channels" in c for c in host.inside())
    assert host.config().radio.host == "2001:db8::30"
    assert "over TCP without authentication ([2001:db8::30]:5001): whoever" in result.stderr


def other_container(host: Host, ctid: str, line: str) -> None:
    """Another container of the host, with `line` in its configuration."""
    (host.root / f"ct-{ctid}").write_text("running", encoding="utf-8")
    config = f"arch: amd64\ncores: 1\nhostname: ct{ctid}\n{line}\nmemory: 512\n"
    (host.root / f"config-{ctid}").write_text(config, encoding="utf-8")


@pytest.mark.parametrize(
    "line",
    [
        "dev0: path={serial},gid=20,mode=0660",
        "dev1: {serial},mode=0666",  # path= is the default key
        "dev0: path={link},gid=20,mode=0660",  # another name of the same device
        "lxc.mount.entry: {serial} dev/ttyACM0 none bind,optional,create=file",
    ],
)
def test_a_radio_another_container_passes_through_is_refused(host: Host, line: str) -> None:
    """OPS-021: a radio takes one client at a time; two containers would compete for it."""
    link = host.root / "ttyACM0"
    link.symlink_to(host.serial)
    other_container(host, "104", line.format(serial=host.serial, link=link))
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 1
    assert f"{host.serial} is already passed through to another container (ID 104)" in (
        result.stderr
    )
    assert not host.pct("create")


def test_a_radio_passed_through_under_its_kernel_name_is_refused(host: Host) -> None:
    """The menu offers /dev/serial/by-id/..., a link to the device node that another container
    may name directly (/dev/ttyACM0); both containers would get the same radio."""
    node = host.root / "ttyACM0"
    node.write_text("", encoding="utf-8")
    by_id = host.serial.parent / "usb-Example_Radio_0002-if00"
    by_id.symlink_to(node)
    other_container(host, "104", f"dev0: path={node},gid=20,mode=0660")
    other_container(host, "108", f"dev0: path={by_id}")
    answers = answers_file(host)
    answers.write_text(
        answers.read_text(encoding="utf-8").replace(str(host.serial), str(by_id)), encoding="utf-8"
    )
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 1
    assert f"{by_id} is already passed through to another container (ID 104, 108)" in (
        result.stderr
    )
    assert not host.pct("create")


def test_a_radio_in_use_offers_the_radios_again(host: Host) -> None:
    other_container(host, "104", "dev0: /dev/ttyS0")  # another device: not in the way
    other_container(host, "107", f"dev0: path={host.serial},gid=20,mode=0660")
    second = host.serial.parent / "usb-Example_Radio_0002-if00"
    second.write_text("", encoding="utf-8")
    dialog = [
        "default",
        str(host.serial),  # the radio of container 107: a box, then the menu again
        str(second),
        "broker.example.org",
        "no",
        "bridge",
        "pw",
        "yes",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    assert len(host.dialogs()) == len(dialog)
    (box,) = [c for c in host.calls("whiptail") if any("already passed" in a for a in c)]
    assert "--msgbox" in box
    assert any(
        a.startswith(f"{host.serial} is already passed through to another container (ID 107).")
        for a in box
    )
    assert host.config().radio.device == str(second)
    assert ["pct", "set", "105", "--dev0", f"path={second},gid=20,mode=0660"] in host.calls()


def test_the_devices_of_other_containers_do_not_count(host: Host) -> None:
    other_container(host, "104", "dev0: path=/dev/ttyUSB7,gid=20,mode=0660")
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 0, result.stderr
    assert [c[2] for c in host.pct("config")] == ["104"]  # not the header line of pct list


def test_interactive_default_setup_asks_only_what_has_no_default(host: Host) -> None:
    """And TLS, whose default leaves the password readable on the network (SEC-004)."""
    dialog = [
        "default",  # setup
        str(host.serial),  # radio
        "",
        "broker.example.org",  # broker address: required, asked again
        "no",  # TLS
        "bridge",
        "pw-secret",  # user, password
        "yes",  # create the container
        "0|1|2",  # channels
        ALICE,  # contacts
        "",  # command senders: none
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    assert len(host.dialogs()) == len(dialog)
    options = create_options(host)
    assert (options["--rootfs"], options["--memory"], options["--hostname"]) == (
        "local-lvm:2",
        "256",
        "meshcore-home-gateway",
    )
    config = host.config()
    assert config.mqtt.node_id == "radio1"
    assert {t.alias for t in config.targets} == {"public", "alerts", "public-2", "alice-example"}
    assert config.commands.senders == frozenset()
    assert "pw-secret" not in result.stderr + host.log_text()


def test_interactive_advanced_setup_asks_for_everything(host: Host) -> None:
    dialog = [
        "advanced",
        # id, name, disk, memory, bridge
        "106",
        "meshcore-home-gateway",
        "local-lvm",
        "4",
        "512",
        "vmbr1",
        "192.0.2.20/24",
        "192.0.2.1",
        "local",  # address, gateway, template storage
        str(host.serial),
        "broker.example.org",
        "no",
        "1883",
        "bridge",
        "pw",
        "meshcore",
        "gw1",  # broker, topics
        "yes",
        "Mesh radio",
        "yes",  # discovery, device name, ASCII only
        "yes",  # create the container
        "0|1",
        ALICE,
        ALICE,
        "status,arm",  # channels, contacts, senders, words
        "yes",  # commands without TLS: accepted (SEC-004)
        "Mesh gateway",  # the radio's name (the profile)
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    assert host.config().radio.profile.name == "Mesh gateway"
    assert host.config().mqtt.insecure is True
    options = create_options(host)
    assert host.pct("create")[0][2] == "106"
    assert options["--net0"] == "name=eth0,bridge=vmbr1,ip=192.0.2.20/24,gw=192.0.2.1"
    assert (options["--rootfs"], options["--memory"]) == ("local-lvm:4", "512")
    config = host.config()
    assert (config.mqtt.node_id, config.homeassistant.device_name) == ("gw1", "Mesh radio")
    assert config.messages.ascii_only is True
    assert config.commands.words == frozenset({"status", "arm"})
    checklists = [c for c in host.dialogs() if "--checklist" in c]
    assert all("Relay" not in c for c in checklists)  # repeaters are not offered as targets


def test_without_a_user_name_no_password_is_asked(host: Host) -> None:
    """The broker takes a password only with a user name; an empty one is confirmed (SEC-004),
    the default answer is no."""
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "",
        "no",
        "",
        "yes",
        "yes",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    assert len(host.dialogs()) == len(dialog)
    assert not [c for c in host.dialogs() if "--passwordbox" in c]
    confirmations = [c for c in host.dialogs() if any("No user name:" in a for a in c)]
    assert len(confirmations) == 2  # declined, then confirmed
    assert all("--defaultno" in c for c in confirmations)
    config = host.config()
    assert (config.mqtt.username, config.mqtt.password) == (None, None)


def test_the_dialogs_run_in_a_utf8_locale(host: Host) -> None:
    """In a locale the host lacks, whiptail drops every non-ASCII character typed."""
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "pässwört§",
        "yes",
        "1",
        "",
        "",
    ]
    env = {"LANG": "de_DE.UTF-8", "LC_CTYPE": "UTF-8"}  # as ssh passes them on
    result = run_installer(host, dialog=dialog, env=env)
    assert result.returncode == 0, result.stderr
    locales = (host.root / "whiptail-locale").read_text(encoding="utf-8").split()
    assert locales
    assert set(locales) == {"C.UTF-8"}
    assert host.config().mqtt.password == "pässwört§"


def test_the_user_name_field_starts_empty_and_the_password_names_the_user(host: Host) -> None:
    """whiptail adds what is typed to a suggested name instead of replacing it."""
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "pw",
        "yes",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    (user,) = [c for c in host.dialogs() if any("MQTT user name" in a for a in c)]
    assert user[-1] == ""  # the field's content
    assert any("meshcore-home-gateway" in a for a in user)  # suggested in the text
    (password,) = [c for c in host.dialogs() if "--passwordbox" in c]
    assert any("Password of MQTT user 'bridge'" in a for a in password)
    (confirm,) = [c for c in host.dialogs() if any("Create container" in a for a in c)]
    assert any("Login:    user 'bridge' with a password" in a for a in confirm)
    assert "pw" not in " ".join(confirm).split()


def test_the_broker_login_is_checked_before_the_radio_is_read(host: Host) -> None:
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 0, result.stderr
    inside = host.inside()
    login = next(i for i, c in enumerate(inside) if "--broker" in c)
    probe = next(i for i, c in enumerate(inside) if "--list channels" in c)
    assert login < probe
    script = host.script("--broker")
    assert script.index("umask 077") < script.index("cat >$dir/answers")
    assert "trap 'rm -rf $dir' EXIT" in script
    assert "--config $dir/login.toml --broker" in script  # not the configuration itself
    assert "Broker:       login accepted" in result.stderr


def test_a_refused_login_offers_the_broker_settings_again(host: Host) -> None:
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "wrong",
        "yes",
        "yes",  # the login failed: enter the broker settings again
        "broker.example.org",
        "no",
        "1883",
        "bridge",
        "right",  # all of them this time
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog, env={"BROKER_ANSWERS": "1 0"})
    assert result.returncode == 0, result.stderr
    assert len(host.dialogs()) == len(dialog)
    again = next(c for c in host.dialogs() if any("The broker login failed" in a for a in c))
    assert any("broker refused the connection: Not authorized" in a for a in again)
    # whiptail adds what is typed to a field's content: the refused name is only in the text
    users = [c for c in host.dialogs() if any("MQTT user name" in a for a in c)]
    assert [c[-1] for c in users] == ["", ""]
    assert any("(it was 'bridge')" in a for a in users[1])
    assert host.config().mqtt.password == "right"
    assert len([c for c in host.inside() if "--broker" in c]) == 2
    assert "login accepted" in result.stderr


def test_a_refused_login_asks_first_and_logs_the_whole_reason(host: Host) -> None:
    """The question comes before the program's message, so that a message longer than the box
    shows cuts no question; the message is logged before the box as well (#190)."""
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "wrong",
        "yes",
        "yes",  # the login failed: enter the broker settings again
        "broker.example.org",
        "no",
        "1883",
        "bridge",
        "right",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog, env={"BROKER_ANSWERS": "1 0"})
    assert result.returncode == 0, result.stderr
    (question,) = [c for c in host.dialogs() if any("The broker login failed" in a for a in c)]
    text = question[question.index("--") + 1]
    assert text.startswith("The broker login failed. Enter the broker settings again? (No: ")
    assert text.endswith("\n\nbroker refused the connection: Not authorized")
    assert question[-2:] == ["24", "78"]
    warning = "warning: the broker login failed: broker refused the connection: Not authorized"
    assert warning in result.stderr


def test_a_refused_login_can_be_kept(host: Host) -> None:
    """No: the installation goes on, the service keeps trying, and the message says so."""
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "pw",
        "yes",
        "no",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog, env={"BROKER_ANSWERS": "1"})
    assert result.returncode == 0, result.stderr
    assert "warning: the broker login failed: broker refused the connection" in result.stderr
    assert "login failed (see above), the service keeps trying" in result.stderr
    assert host.inside()[-2].startswith("systemctl is-active")  # no self-test after it
    assert "Self-test:    not run (the broker login failed)\n" in result.stderr


def test_without_dialogs_a_refused_login_is_a_warning(host: Host) -> None:
    """The broker may be down while the gateway is installed: the service keeps trying."""
    result = run_installer(host, "--answers", str(answers_file(host)), env={"BROKER_ANSWERS": "1"})
    assert result.returncode == 0, result.stderr
    assert "warning: the broker login failed" in result.stderr
    assert len([c for c in host.inside() if "--broker" in c]) == 1


def test_settings_typed_again_that_are_refused_are_asked_once_more(host: Host) -> None:
    """No login was tried: going on would only fail when the configuration is written."""
    retry = ["broker.example.org", "no", "x1883", "bridge", "pw"]
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "wrong",
        "yes",
        "yes",
        *retry,
        *retry[:2],
        "1883",
        *retry[3:],
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog, env={"BROKER_ANSWERS": "1 4 0"})
    assert result.returncode == 0, result.stderr
    assert len(host.dialogs()) == len(dialog)
    refused = [c for c in host.calls("whiptail") if any("were not accepted" in a for a in c)]
    assert len(refused) == 1
    assert "--msgbox" in refused[0]  # no way to go on with them
    assert any("mqtt.port: not a number" in a for a in refused[0])


def test_without_dialogs_refused_settings_stop_before_the_radio_is_read(host: Host) -> None:
    result = run_installer(host, "--answers", str(answers_file(host)), env={"BROKER_ANSWERS": "4"})
    assert result.returncode == 1
    assert "the broker settings were not accepted: configuration error" in result.stderr
    assert not [c for c in host.inside() if "--list channels" in c]


def test_changing_tls_when_typing_again_offers_the_other_port(host: Host) -> None:
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "pw",
        "yes",
        "yes",
        "broker.example.org",
        "yes",
        "8883",
        "bridge",
        "pw",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog, env={"BROKER_ANSWERS": "1 0"})
    assert result.returncode == 0, result.stderr
    (port,) = [c for c in host.dialogs() if any("MQTT broker port" in a for a in c)]
    assert port[-1] == "8883"
    assert (host.config().mqtt.tls, host.config().mqtt.port) == (True, 8883)


def test_a_version_without_the_login_check_is_not_taken_for_a_refusal(host: Host) -> None:
    """--reconfigure uses the program installed in the container, which may be older."""
    existing_container(host)
    dialog = ["default", "old.example.org", "no", "bridge", "", "1", ALICE, ALICE, "status"]
    result = run_installer(host, "--reconfigure", "105", dialog=dialog, env={"BROKER_ANSWERS": "3"})
    assert result.returncode == 0, result.stderr
    assert len(host.dialogs()) == len(dialog)  # no question about the login
    assert "cannot check the broker login" in result.stderr
    assert "Broker:       not checked" in result.stderr
    assert "warning" not in result.stderr


def test_reconfigure_typed_again_can_keep_the_installed_password(host: Host) -> None:
    existing_container(host)
    dialog = [
        "default",
        "old.example.org",
        "no",
        "bridge",
        "new-but-wrong",
        "yes",
        "old.example.org",
        "no",
        "1883",
        "bridge",
        "",  # typed again: keep the installed one
        "1",
        ALICE,
        ALICE,
        "status",
    ]
    result = run_installer(
        host, "--reconfigure", "105", dialog=dialog, env={"BROKER_ANSWERS": "1 0"}
    )
    assert result.returncode == 0, result.stderr
    passwords = [c for c in host.dialogs() if "--passwordbox" in c]
    assert any("(empty: keep the installed one)" in a for a in passwords[1])
    assert host.config().mqtt.password == "old-secret"


def test_declining_the_confirmation_creates_nothing(host: Host) -> None:
    dialog = ["default", str(host.serial), "broker.example.org", "no", "bridge", "pw", "no"]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 1
    assert "cancelled" in result.stderr
    assert not host.pct("create")
    assert not [c for c in host.calls("whiptail") if "--msgbox" in c]  # no error box


def test_names_that_look_like_options_are_offered_safely(host: Host) -> None:
    dialog = ["default", str(host.serial), "broker", "no", "bridge", "pw", "yes", "0", "", ""]
    env = {"PROBE_CHANNELS": "0\\t-=Ops=-\\n"}
    result = run_installer(host, dialog=dialog, env=env)
    assert result.returncode == 0, result.stderr
    assert {t.alias: t.channel_index for t in host.config().targets} == {"ops": 0}


def test_the_settings_check_writes_no_bytecode_into_the_checkout(
    host: Host, tmp_path: Path
) -> None:
    """The checkout may belong to a user who could not remove root's __pycache__ directories."""
    checkout = tmp_path / "checkout"
    for part in ("src", "tools", "deploy"):
        shutil.copytree(ROOT / part, checkout / part, ignore=shutil.ignore_patterns("__pycache__"))
    script = checkout / SCRIPT.relative_to(ROOT)
    result = run_installer(host, "--answers", str(answers_file(host)), script=script)
    assert result.returncode == 0, result.stderr
    assert not list(checkout.rglob("__pycache__"))


def test_answers_file_with_windows_line_ends(host: Host) -> None:
    answers = answers_file(host)
    answers.write_bytes(answers.read_bytes().replace(b"\n", b"\r\n"))
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert host.config().radio.device == str(host.serial)


# --- refusals and failures ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"PVE_VERSION": "7.4-3"}, "too old"),
        ({"PVE_CONTAINER": "5.2.0"}, "pve-container 5.2.0"),
        ({"STUB_UID": "1000"}, "run as root"),
    ],
)
def test_preflight_refuses_unsuitable_hosts(host: Host, env: dict[str, str], message: str) -> None:
    result = run_installer(host, "--answers", str(answers_file(host)), env=env)
    assert result.returncode == 1
    assert message in result.stderr
    assert not host.calls("pct")


def test_invalid_settings_are_refused_before_anything_is_created(host: Host) -> None:
    answers = answers_file(host, f"radio.choice={host.serial}\nmqtt.host=b\nmqtt.node_id=Bad Id\n")
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 1
    assert "mqtt.node_id" in result.stderr
    assert not host.calls("pveam")
    assert not host.pct("create")


def test_missing_broker_address_is_refused(host: Host) -> None:
    result = run_installer(host, "--answers", str(answers_file(host, "radio.choice=tcp\n")))
    assert result.returncode == 1
    assert "Radio address" in result.stderr
    result = run_installer(
        host, "--answers", str(answers_file(host, f"radio.choice={host.serial}\n"))
    )
    assert result.returncode == 1
    assert "mqtt.host (MQTT broker: host name or IP address" in result.stderr


def test_id_used_by_a_virtual_machine_is_refused(host: Host) -> None:
    (host.root / "vm-105").write_text("", encoding="utf-8")
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 1
    assert "already used" in result.stderr
    assert not host.pct("create")


def test_failed_template_list_update_uses_the_cached_list(host: Host) -> None:
    (host.root / f"tmpl-{TEMPLATE}").write_text("", encoding="utf-8")
    result = run_installer(
        host, "--answers", str(answers_file(host)), env={"PVEAM_UPDATE_FAILS": "1"}
    )
    assert result.returncode == 0, result.stderr
    assert "template list update failed" in result.stderr
    assert not [c for c in host.calls("pveam") if c[1] == "download"]  # already there


def test_failed_template_download_stops_before_creating(host: Host) -> None:
    env = {"PVEAM_DOWNLOAD_FAILS": "1"}
    result = run_installer(host, "--answers", str(answers_file(host)), env=env)
    assert result.returncode == 1
    assert "could not download" in result.stderr
    assert not host.pct("create")


@pytest.mark.parametrize(
    ("env", "message"),
    [({"PVESH_FAILS": "1"}, "next free container ID"), ({"PVESM_FAILS": "1"}, "storages")],
)
def test_a_failing_query_for_a_default_stops_before_anything_is_created(
    host: Host, env: dict[str, str], message: str
) -> None:
    """The answers give the storages; still the failed query is not reported and then ignored."""
    answers = answers_file(host)
    storages = "ct.storage=local-lvm\nct.template_storage=local\n"
    answers.write_text(answers.read_text(encoding="utf-8") + storages, encoding="utf-8")
    result = run_installer(host, "--answers", str(answers), env=env)
    assert result.returncode == 1
    assert result.stderr.count("error:") == 1
    assert message in result.stderr
    assert not host.pct("create")


def test_failure_after_creation_is_reported_once_and_names_the_container(host: Host) -> None:
    result = run_installer(host, "--answers", str(answers_file(host)), env={"PROBE_FAILS": "1"})
    assert result.returncode == 1
    assert result.stderr.count("error:") == 1
    assert "cannot read the radio" in result.stderr
    assert "pct destroy 105" in result.stderr


def test_unknown_answers_are_refused(host: Host) -> None:
    answers = answers_file(host)
    answers.write_text(answers.read_text(encoding="utf-8") + "ct.memroy_mb=512\n", encoding="utf-8")
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 1
    assert "ct.memroy_mb" in result.stderr
    assert not host.pct("create")


def test_answers_pass_every_setting_through(host: Host) -> None:
    extra = (
        "messages.queue_size=50\nairtime.budget_s_per_hour=18\ndiagnostics.log_level=debug\n"
        "homeassistant.prefix=ha\ncommands.max_age_s=600\n"
    )
    answers = answers_file(host)
    answers.write_text(answers.read_text(encoding="utf-8") + extra, encoding="utf-8")
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    config = host.config()
    assert (config.messages.queue_size, config.airtime.budget_s_per_hour) == (50, 18.0)
    assert (config.diagnostics.log_level, config.homeassistant.prefix) == ("debug", "ha")
    assert config.commands.max_age_s == 600


def test_a_malformed_answers_line_is_reported_without_its_content(host: Host) -> None:
    """The line may hold the broker password."""
    answers = answers_file(host, f"radio.choice={host.serial}\nmqtt.password: s3cret\n")
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 1
    assert "line 2" in result.stderr
    assert "s3cret" not in result.stderr


@pytest.mark.parametrize("separator", [": ", " "])
def test_a_password_with_equals_signs_in_a_malformed_line_stays_secret(
    host: Host, separator: str
) -> None:
    secret = "Zm9vYmFyYmF6cXV4MTIzNA=="  # base64: the line has an '=' after all
    lines = f"radio.choice={host.serial}\nmqtt.password{separator}{secret}\n"
    result = run_installer(host, "--answers", str(answers_file(host, lines)))
    assert result.returncode == 1
    assert "line 2" in result.stderr
    assert secret.rstrip("=") not in result.stderr


def test_an_answers_file_that_is_not_utf8_is_reported_clearly(host: Host) -> None:
    answers = answers_file(host)
    with answers.open("ab") as file:
        file.write(b"homeassistant.device_name=K\xfcche\r\n")
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 1
    assert "UTF-8" in result.stderr
    assert "Traceback" not in result.stderr
    assert not host.pct("create")


def test_a_container_id_below_100_is_refused(host: Host) -> None:
    answers = answers_file(host)
    answers.write_text(
        answers.read_text(encoding="utf-8") + "setup=advanced\nct.id=50\n", encoding="utf-8"
    )
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 1
    assert "at least 100" in result.stderr
    assert "already used" not in result.stderr
    assert not host.pct("create")


@pytest.mark.parametrize(
    "answer", ["targets.channels=one", "targets.channels=256", f"targets.contacts={ALICE[:-2]}"]
)
def test_malformed_targets_are_refused_before_anything_is_created(host: Host, answer: str) -> None:
    """The targets are chosen after the container is created; their answers are checked first."""
    answers = answers_file(host, f"radio.choice={host.serial}\nmqtt.host=broker\n{answer}\n")
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 1
    assert answer.partition("=")[0] in result.stderr
    assert not host.pct("create")


def test_targets_the_radio_does_not_offer_are_added_with_a_warning(host: Host) -> None:
    """For example a channel set up on the radio later; keys are matched in any case."""
    other = "c3" * 32
    answers = answers_file(
        host,
        f"radio.choice={host.serial}\nmqtt.host=broker\ntargets.channels=1, 7\n"
        f"targets.contacts={ALICE.upper()},{other}\n",
    )
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert {t.alias: (t.channel_index, t.public_key) for t in host.config().targets} == {
        "alerts": (1, None),
        "channel-7": (7, None),
        "alice-example": (None, ALICE),
        "contact": (None, other),
    }
    warnings = [line for line in result.stderr.splitlines() if "warning:" in line]
    assert len(warnings) == 2
    assert "channel 7 " in warnings[0]
    assert f"contact {other} " in warnings[1]


def test_unattended_install_needs_the_radio_named(host: Host) -> None:
    """Without it the first serial device would be taken, possibly a Zigbee stick."""
    result = run_installer(host, "--answers", str(answers_file(host, "mqtt.host=broker\n")))
    assert result.returncode == 1
    assert "radio.choice" in result.stderr
    assert not host.pct("create")


# --- update and reconfigure --------------------------------------------------------------------


def test_update_installs_this_checkout_and_restarts_the_service(
    host: Host, container: Container
) -> None:
    existing_container(host)
    result = run_installer(host, "--update", "105")
    assert result.returncode == 0, result.stderr
    assert host.inside()[-3:] == [
        "systemctl restart meshcore-home-gateway",
        f"bash -c {host.script(SELF_TEST)}",
        NOTES_COMMAND,
    ]
    assert not host.pct("create")

    container.receive(host, "/root/meshcore-home-gateway-src.tar.gz")
    config = render_config(CURRENT.format(serial=host.serial))
    container.path(CONFIG).write_text(config, encoding="utf-8")
    run = install_in(host, container, "umask 077\n")  # pct exec keeps the host's
    assert run.returncode == 0, run.stderr
    lib = container.path(LIB)
    assert stat.S_IMODE(lib.stat().st_mode) == 0o755  # the service user reads the program
    assert zipfile.is_zipfile(lib / f"meshcore-home-gateway-{__version__}.pyz")
    assert (lib / "current.pyz").readlink() == Path(f"meshcore-home-gateway-{__version__}.pyz")
    command = container.path("/usr/local/bin/meshcore-home-gateway")
    assert command.readlink() == lib / "current.pyz"
    unit = container.path("/etc/systemd/system/meshcore-home-gateway.service")
    assert unit.stat().st_mode & 0o777 == 0o644
    assert container.calls("systemctl") == ["daemon-reload"]
    assert not list(container.path("/root").iterdir())  # the sources are removed
    assert sorted(p.name for p in lib.iterdir()) == [
        "current.pyz",
        f"meshcore-home-gateway-{__version__}.pyz",
    ]


def test_update_keeps_the_active_version_when_the_configuration_does_not_pass(
    host: Host, container: Container
) -> None:
    """Also when the active zipapp has the same version: it is replaced only after the check."""
    existing_container(host)
    assert run_installer(host, "--update", "105").returncode == 0
    container.receive(host, "/root/meshcore-home-gateway-src.tar.gz")
    config = render_config(CURRENT.format(serial=host.serial)) + "[future]\nsetting = 1\n"
    container.path(CONFIG).write_text(config, encoding="utf-8")
    lib = container.path(LIB)
    lib.mkdir(parents=True)
    active = lib / f"meshcore-home-gateway-{__version__}.pyz"
    active.write_text("the active zipapp", encoding="utf-8")
    (lib / "current.pyz").symlink_to(active.name)
    run = container.run(host.script("build_pyz.py"))
    assert run.returncode != 0
    assert "future" in run.stderr  # check-config's message
    assert active.read_text(encoding="utf-8") == "the active zipapp"
    assert sorted(p.name for p in lib.iterdir()) == ["current.pyz", active.name]  # no .new
    assert not list(container.path("/root").iterdir())
    assert container.calls("systemctl") == []


def test_update_checks_the_gateway_after_the_restart(host: Host) -> None:
    existing_container(host)
    result = run_installer(host, "--update", "105", env={"DOCTOR_ANSWERS": "1 0"})
    assert result.returncode == 0, result.stderr
    inside = host.inside()
    restart = inside.index("systemctl restart meshcore-home-gateway")
    after = inside[restart + 1 : -1]  # then the notes
    assert len(after) == 2
    assert all(c.startswith("bash -c ") and SELF_TEST in c for c in after)
    assert "self-test passed" in result.stderr


def test_update_with_problems_says_how_to_go_back(host: Host) -> None:
    """The new version keeps running: going back is the user's choice (docs/deployment.md)."""
    existing_container(host)
    result = run_installer(host, "--update", "105", env={"DOCTOR_ANSWERS": "1"})
    assert result.returncode == 0, result.stderr
    assert "warning: the self-test found problems" in result.stderr
    assert "  problem  the radio is not connected\n" in result.stderr
    assert "to go back to the version before: docs/deployment.md, Roll back" in result.stderr


def test_update_with_problems_names_the_configuration_to_put_back(host: Host) -> None:
    """After an update that wrote a configuration, the version before may refuse it: the log
    names the copy to put back with the roll back."""
    existing_container(host)
    env = {**REVIEW_ENV, "DOCTOR_ANSWERS": "1"}
    result = run_installer(host, "--update", "105", env=env)
    assert result.returncode == 0, result.stderr
    assert (
        f"with that roll back, put the configuration before back first: pct exec 105 -- cp -p "
        f"{CONFIG}.{__version__} {CONFIG}"
    ) in result.stderr
    assert "needs its configuration back" not in result.stderr  # no command to run on its own
    result = run_installer(host, "--update", "105", env={"DOCTOR_ANSWERS": "1"})
    assert "put the configuration before back" not in result.stderr  # nothing written or kept


def test_a_failed_switch_does_not_say_that_nothing_was_installed(host: Host) -> None:
    """The switch may stop after the program, or after the configuration too (ADR 0036): an
    update again finishes it before the service restarts into half of it."""
    existing_container(host)
    result = run_installer(host, "--update", "105", env={"SWITCH_FAILS": "1"})
    assert result.returncode == 1
    assert "was not installed" not in result.stderr
    assert (
        f"error: switching container 105 to meshcore-home-gateway {__version__} stopped part "
        "way (see above); run --update again before the service restarts"
    ) in result.stderr
    assert "systemctl restart meshcore-home-gateway" not in host.inside()


def test_a_failed_switch_of_a_new_container_says_that_it_was_not_installed(host: Host) -> None:
    """A new container has no configuration yet, which --update refuses: its failed switch says
    that the version was not installed, next to how to remove the container."""
    result = run_installer(host, "--answers", str(answers_file(host)), env={"SWITCH_FAILS": "1"})
    assert result.returncode == 1
    assert (
        f"error: meshcore-home-gateway {__version__} was not installed in container 105 (see above)"
    ) in result.stderr
    assert "run --update again" not in result.stderr
    assert "container 105 was created but is not finished" in result.stderr


def test_the_journal_keeps_at_most_100_mb(host: Host, container: Container) -> None:
    """OPS-009: the journal shares the container's 2 GB with the history and the state file;
    Debian's default lets it take a tenth. An update sets the limit on an older installation."""
    existing_container(host)
    assert run_installer(host, "--update", "105").returncode == 0
    script = host.script("SystemMaxUse")
    assert host.inside().index(f"bash -c {script}") < host.inside().index(
        f"bash -c {host.script('build_pyz.py')}"
    )
    run = container.run(script)
    assert run.returncode == 0, run.stderr
    conf = container.path("/etc/systemd/journald.conf.d/meshcore-home-gateway.conf")
    assert conf.read_text(encoding="utf-8").split("\n")[1:] == [
        "[Journal]",
        "SystemMaxUse=100M",
        "",
    ]
    assert stat.S_IMODE(conf.stat().st_mode) == 0o644
    assert container.calls("systemctl") == ["try-restart systemd-journald"]
    assert container.run(script).returncode == 0  # again at the next update


def test_update_needs_no_whiptail(host: Host) -> None:
    """It shows no dialogs, and no Proxmox VE package depends on whiptail."""
    existing_container(host)
    result = run_installer(host, "--update", "105", env={"PATH": path_without(host, "whiptail")})
    assert result.returncode == 0, result.stderr


def test_update_needs_a_running_container(host: Host) -> None:
    existing_container(host, state="stopped")
    result = run_installer(host, "--update", "105")
    assert result.returncode == 1
    assert "not running" in result.stderr


def test_update_refuses_a_container_without_an_installation(host: Host) -> None:
    """A mistyped container ID must not get packages, a user and a service installed."""
    (host.root / "ct-106").write_text("running", encoding="utf-8")
    result = run_installer(host, "--update", "106")
    assert result.returncode == 1
    assert "no meshcore-home-gateway installation" in result.stderr


# --- the settings review (ADR 0036) ------------------------------------------------------------

# `config review --list` as the stub prints it with printf %b: a neutral changed default, which the
# final screen lists, and a recommendation that widens, which is asked
REVIEW_LIST = "\\n".join(
    [
        "header\\t2.3.0\\t0.0.0\\ten\\t2\\t1",
        (
            "item\\tmessages.clean_received\\tchanges_now\\tneutral\\trecommended\\tno"
            "\\t1 of 1: Clean names\\\\n[messages] clean_received"
        ),
        "choice\\tmessages.clean_received\\trecommended\\tTake the new behaviour: true",
        "choice\\tmessages.clean_received\\tkeep\\tKeep the old behaviour: false",
        (
            "item\\tcontacts.heard_nodes\\tdeviates\\twidens\\tkeep\\tyes"
            "\\t1 of 1: Radios nearby\\\\n[contacts] heard_nodes"
        ),
        "choice\\tcontacts.heard_nodes\\trecommended\\tTake the recommended: full",
        "choice\\tcontacts.heard_nodes\\tkeep\\tKeep mine: keys (not asked again)",
        "choice\\tcontacts.heard_nodes\\tlater\\tDecide later (asked at the next update)",
        "",
    ]
)
REVIEW_ENV = {"REVIEW_LIST": REVIEW_LIST, "REVIEW_WRITES": "1", "REVIEW_PLAN": "Your answers:"}


# the update's last step: the notes of the version installed, for an update from it (the stub's)
NOTES_COMMAND = (
    f"meshcore-home-gateway config review --config {CONFIG} --from-version {__version__} --notes"
)
# `config review --notes` as the stub prints it with printf %b: the log's lines, the box's
REVIEW_NOTES = "\\n".join(
    [
        "log\\tAfter the update:",
        "log\\t  Make the dashboard again: docs/home-assistant.md#dashboard",
        "box\\tNach dem Update:",
        "box\\t  Das Dashboard neu erstellen: docs/home-assistant.md#dashboard",
        "",
    ]
)


def test_every_update_ends_with_the_notes_of_the_new_version(host: Host) -> None:
    """ADR 0036: after the restart and the self-test, the new version's notes for after the
    update, whether or not its review had items (here none): in the log, and no box without a
    terminal."""
    existing_container(host)
    result = run_installer(host, "--update", "105", env={"REVIEW_NOTES": REVIEW_NOTES})
    assert result.returncode == 0, result.stderr
    assert host.inside()[-2:] == [
        f"bash -c {host.script(SELF_TEST)}",
        NOTES_COMMAND,
    ]
    logged = (
        "meshcore-home-gateway: After the update:\n"
        "    Make the dashboard again: docs/home-assistant.md#dashboard\n"
    )
    assert logged in result.stderr
    assert result.stderr.index("self-test passed") < result.stderr.index(logged)
    assert not host.calls("whiptail")


@pytest.mark.parametrize("status", ["2", "78"])
def test_notes_that_fail_are_named_unless_the_version_has_none(host: Host, status: str) -> None:
    """A version before the notes refuses --notes as a usage error (2): it has none to give. Any
    other failure of the new version's --notes shows its error and a line in the log, and the
    update ends as it would without notes."""
    existing_container(host)
    result = run_installer(host, "--update", "105", env={"NOTES_STATUS": status})
    assert result.returncode == 0, result.stderr
    named = "the notes for after the update could not be read (see above)" in result.stderr
    assert named is (status != "2")
    assert ("meshcore-home-gateway: bad file" in result.stderr) is (status != "2")


def test_an_update_in_a_terminal_ends_with_a_box(tmp_path: Path) -> None:
    """In a terminal the update's last box says which version runs, the self-test's result and
    the notes, in the configuration's language as the review speaks it, also when the review
    had no item (ADR 0036): the program writes its notes in it through LANGUAGE."""
    host = install_stubs(tmp_path)  # the script with its languages, its packs next to it
    existing_container(host)
    env = {"REVIEW_LIST": "header\\t2.3.0\\t0.0.0\\tde\\t0\\t0\\n", "REVIEW_NOTES": REVIEW_NOTES}
    assert run_in_a_terminal(host, "--update", "105", env=env) == 0
    (box,) = [c for c in host.calls("whiptail") if "--msgbox" in c]
    assert box[-3:] == [
        (
            f"meshcore-home-gateway {__version__} läuft in Container 105.\n"
            "Selbsttest: bestanden\n"
            "\n"
            "Nach dem Update:\n"
            "  Das Dashboard neu erstellen: docs/home-assistant.md#dashboard"
        ),
        "24",
        "78",
    ]
    (notes,) = [c for c in host.pct("exec") if "--notes" in c]
    assert "LANGUAGE=de" in notes[: notes.index("meshcore-home-gateway")]


# REVIEW_LIST of a configuration whose names are German
GERMAN_REVIEW = {**REVIEW_ENV, "REVIEW_LIST": REVIEW_LIST.replace("\\ten\\t", "\\tde\\t", 1)}


def test_a_language_pack_that_cannot_be_loaded_is_tried_once(tmp_path: Path) -> None:
    """The review that asks and the update's last box both take the file's language: a pack that
    cannot be loaded for the review is named once, and the box stays English without another
    download of up to 20 seconds."""
    host = install_stubs(tmp_path)
    alone = own_checkout(tmp_path / "checkout", SCRIPT.read_text(encoding="utf-8"))
    host = dataclasses.replace(host, installer=alone)  # it downloads main's pack
    existing_container(host)
    (host.root / "dialog").write_text("keep\nnow\n", encoding="utf-8")
    env = {**GERMAN_REVIEW, "REVIEW_NOTES": REVIEW_NOTES, "WGET_FAILS": "1"}
    assert run_in_a_terminal(host, "--update", "105", env=env) == 0
    assert len(host.calls("wget")) == 1
    boxes = [c[-3] for c in host.calls("whiptail") if "--msgbox" in c]
    assert [b for b in boxes if "could not be loaded" in b] == [
        "Deutsch: the language pack could not be loaded; the installer continues in English."
    ]
    assert boxes[-1].startswith(f"meshcore-home-gateway {__version__} runs in container 105.\n")


@pytest.mark.parametrize(
    ("mode", "header", "label"),
    [
        ("--update", "Container 105 von {v} auf {v} aktualisieren.", "Jetzt aktualisieren"),
        (
            "--review",
            "Einstellungen von Container 105, meshcore-home-gateway {v}.",
            "Jetzt übernehmen",
        ),
    ],
)
def test_a_review_that_asks_has_its_first_line_and_label_in_the_files_language(
    tmp_path: Path, mode: str, header: str, label: str
) -> None:
    """--update and --review have no menu: a review that asks speaks the language of
    [homeassistant] language, its final screen's first line and its label of going on too."""
    host = install_stubs(tmp_path)  # the script with its languages, its packs next to it
    existing_container(host)
    (host.root / "dialog").write_text("keep\nnow\n", encoding="utf-8")
    assert run_in_a_terminal(host, mode, "105", env=GERMAN_REVIEW) == 0
    final = [c for c in host.dialogs() if "--menu" in c][-1]
    assert final[final.index("--") + 1].startswith(header.format(v=__version__) + "\n\n")
    assert final[final.index("--") + 5 :] == [
        "now",
        label,
        "each",
        "Die Änderungen einzeln durchgehen",
        "cancel",
        "Abbrechen",
    ]


def test_an_update_without_whiptail_loads_no_pack_for_a_box_it_cannot_show(
    tmp_path: Path,
) -> None:
    """In a terminal without whiptail the update shows no last box, so no pack is loaded for it:
    the notes come in the log, as without a terminal."""
    host = install_stubs(tmp_path)  # the script with its languages, its packs next to it
    existing_container(host)
    env = {
        "REVIEW_LIST": "header\\t2.3.0\\t0.0.0\\tde\\t0\\t0\\n",
        "REVIEW_NOTES": REVIEW_NOTES,
        "PATH": path_without(host, "whiptail"),
    }
    assert run_in_a_terminal(host, "--update", "105", env=env) == 0
    assert [c for c in host.pct("exec") if "--notes" in c]
    assert not [c for c in host.pct("exec") if "LANGUAGE=de" in c]


def test_a_reconfigure_keeps_the_language_chosen_when_the_review_asks_nothing(
    tmp_path: Path,
) -> None:
    """The menu chose English for a configuration whose names are German: a review with no item
    shows nothing, so the run stays English to its end, the program's messages and the summary
    included. Only a review that asks, and the update's last box, speak the file's language."""
    host = install_stubs(tmp_path)  # the script with its languages, its packs next to it
    existing_container(host)
    dialog = ["en", "default", "old.example.org", "no", "bridge", "", "1", ALICE, ALICE, "status"]
    (host.root / "dialog").write_text("\n".join(dialog) + "\n", encoding="utf-8")
    env = {"REVIEW_LIST": "header\\t2.3.0\\t2.3.0\\tde\\t0\\t0\\n"}
    assert run_in_a_terminal(host, "--reconfigure", "105", env=env) == 0
    summary = [c for c in host.calls("whiptail") if "--msgbox" in c][-1][-3]
    assert "Self-test:    passed" in summary, summary
    assert not [c for c in host.pct("exec") if "LANGUAGE=de" in c]


def review_commands(host: Host, action: str) -> list[str]:
    return [c for c in host.inside() if "config review" in c and action in c]


def test_an_unattended_update_takes_the_answers_review_lines(host: Host) -> None:
    """Without a terminal or with --answers the program applies the rules of an update without a
    person, with the answers file's review lines; the configuration it wrote is checked with the
    staged program and switched after it, the old one kept under the installed version."""
    existing_container(host)
    answers = answers_file(host, "review=recommended\nreview.contacts.heard_nodes=keep\n")
    result = run_installer(host, "--answers", str(answers), "--update", "105", env=REVIEW_ENV)
    assert result.returncode == 0, result.stderr
    (listed,) = review_commands(host, "--list")
    assert f"/usr/bin/python3 -I {LIB}/.meshcore-home-gateway.pyz.new config review" in listed
    assert f"--from-version {__version__} --state-dir /var/lib/meshcore-home-gateway --list" in (
        listed
    )
    (applied,) = review_commands(host, "--apply")
    assert f"--unattended --apply - --output {CONFIG}.new --group meshcore-home-gateway" in applied
    assert sorted((host.root / "input").read_text(encoding="utf-8").split()) == [
        "review.contacts.heard_nodes=keep",
        "review=recommended",
    ]
    inside = host.inside()
    checked = inside.index(
        f"/usr/bin/python3 -I {LIB}/.meshcore-home-gateway.pyz.new "
        f"check-config --config {CONFIG}.new"
    )
    switched = [n for n, c in enumerate(inside) if "install switch" in c]
    assert switched
    assert switched[0] > checked
    assert inside[switched[0]].endswith(f" - {__version__} {CONFIG}.{__version__}")
    assert f"the configuration before is kept as {CONFIG}.{__version__}" in result.stderr
    assert "--update ignores the settings in the answers file" not in result.stderr


def test_an_update_without_an_answer_to_write_switches_the_program_only(host: Host) -> None:
    existing_container(host)
    env = {**REVIEW_ENV, "REVIEW_WRITES": ""}
    result = run_installer(host, "--update", "105", env=env)
    assert result.returncode == 0, result.stderr
    (switch,) = [c for c in host.inside() if "install switch" in c]
    assert switch.endswith(f" - {__version__} ")  # no file to keep
    assert not any(
        "check-config --config /etc/meshcore-home-gateway/config.toml.new" in c
        for c in host.inside()
    )


def test_a_reviewed_configuration_left_by_an_earlier_run_is_not_taken(host: Host) -> None:
    """A run killed between the review and the switch can leave config.toml.new behind (die
    removes it, a lost container or a kill does not): answers that write nothing must not put
    that file in place."""
    existing_container(host)
    (host.root / "config-new").write_text("", encoding="utf-8")  # the earlier run's
    result = run_installer(host, "--update", "105", env={**REVIEW_ENV, "REVIEW_WRITES": ""})
    assert result.returncode == 0, result.stderr
    (switch,) = [c for c in host.inside() if "install switch" in c]
    assert switch.endswith(f" - {__version__} ")  # no file to keep
    (applied,) = review_commands(host, "--apply")
    assert host.inside().index(f"rm -f {CONFIG}.new") < host.inside().index(applied)
    assert "the configuration before is kept" not in result.stderr


def test_review_answers_are_checked_and_settings_are_not_applied_by_an_update(host: Host) -> None:
    existing_container(host)
    answers = answers_file(host, "review=maybe\n")
    result = run_installer(host, "--answers", str(answers), "--update", "105")
    assert result.returncode == 1
    assert "answers file: review: expected recommended, keep or later" in result.stderr
    answers = answers_file(host, "mqtt.host=elsewhere.example.org\n")
    result = run_installer(host, "--answers", str(answers), "--update", "105")
    assert result.returncode == 0, result.stderr
    assert "--update ignores the settings in the answers file; --reconfigure 105" in result.stderr


def test_an_answers_file_that_exports_stops_before_anything_is_written(host: Host) -> None:
    """ADR 0036: no answer exports; `review.KEY=export` stops the run while it reads the
    answers, before anything runs in the container."""
    existing_container(host)
    answers = answers_file(host, "review.messages.publish_channels=export\n")
    result = run_installer(host, "--answers", str(answers), "--update", "105")
    assert result.returncode == 1
    assert (
        "answers file: review.messages.publish_channels: expected recommended, keep or later"
    ) in result.stderr
    assert host.inside() == []


def test_an_answers_line_may_name_the_version_of_its_question(host: Host) -> None:
    """#281: `review.KEY=WORD@X.Y.Z`, the line `config review` prints, goes to the program as the
    file has it; the program decides whether it answers this update's question."""
    existing_container(host)
    answers = answers_file(host, "review=keep\nreview.contacts.heard_nodes=recommended@2.2.0\n")
    result = run_installer(host, "--answers", str(answers), "--update", "105", env=REVIEW_ENV)
    assert result.returncode == 0, result.stderr
    assert sorted((host.root / "input").read_text(encoding="utf-8").split()) == [
        "review.contacts.heard_nodes=recommended@2.2.0",
        "review=keep",
    ]


VERSION_REFUSED = (
    "answers file: review.contacts.heard_nodes: expected recommended, keep or later, with @X.Y.Z "
    "or without"
)


@pytest.mark.parametrize(
    ("line", "said"),
    [
        ("review.contacts.heard_nodes=recommended@2.2", VERSION_REFUSED),
        ("review.contacts.heard_nodes=keep@2.2.0rc1", VERSION_REFUSED),
        ("review.contacts.heard_nodes=keep@", VERSION_REFUSED),
        (
            "review.contacts.heard_nodes=keep@\uff12.\uff12.\uff10",
            VERSION_REFUSED,
        ),  # as the program
        ("review=recommended@2.3.0", "answers file: review: expected recommended, keep or later"),
    ],
)
def test_an_answers_line_whose_version_is_no_release_stops_before_anything_runs(
    host: Host, line: str, said: str
) -> None:
    """#281: the version is a release, X.Y.Z, as in a kept mark, and only a `review.KEY` line
    names one; another is refused as a malformed line is, before anything runs in the
    container."""
    existing_container(host)
    result = run_installer(
        host, "--answers", str(answers_file(host, f"{line}\n")), "--update", "105"
    )
    assert result.returncode == 1
    assert said in result.stderr
    assert host.inside() == []


def test_answers_the_program_refuses_stop_the_update_before_the_switch(host: Host) -> None:
    existing_container(host)
    answers = answers_file(host, "review.mqtt.host=keep\n")
    env = {**REVIEW_ENV, "REVIEW_REFUSES": "1"}
    result = run_installer(host, "--answers", str(answers), "--update", "105", env=env)
    assert result.returncode == 1
    assert "the answers to the settings review were refused" in result.stderr
    assert not any("install switch" in c for c in host.inside())
    assert host.inside()[-1] == (
        f"rm -rf {STAGE} {STAGE}.tar.gz {LIB}/.meshcore-home-gateway.pyz.new {CONFIG}.new"
    )


def test_review_asks_with_the_installed_program_and_restarts(host: Host) -> None:
    """`--review CTID`: no packages, no staging; the new file put in place by the installed
    program, the old one kept as config.toml.VERSION.review."""
    existing_container(host)
    answers = answers_file(host, "review.contacts.heard_nodes=recommended\n")
    result = run_installer(host, "--answers", str(answers), "--review", "105", env=REVIEW_ENV)
    assert result.returncode == 0, result.stderr
    (listed,) = review_commands(host, "--list")
    assert f"/usr/bin/python3 -I {LIB}/current.pyz config review" in listed
    assert not any("apt-get" in c for c in host.inside())
    assert (
        f"/usr/bin/python3 -I {LIB}/current.pyz install switch --config-new {CONFIG}.new "
        f"--keep {CONFIG}.{__version__}.review"
    ) in host.inside()
    assert "systemctl restart meshcore-home-gateway" in host.inside()
    assert "--review CTID" in run_installer(host, "--help").stdout


def run_in_a_terminal(host: Host, *args: str, keys: str = "", env: dict[str, str]) -> int:
    """The installer with a terminal as its input (an interactive run); `keys` typed into it."""
    controller, terminal = pty.openpty()
    process = subprocess.Popen(  # noqa: S603 - our script with fixed arguments
        [BASH, str(host.installer), *args],
        env=installer_env(host, env),
        stdin=terminal,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    os.close(terminal)
    os.write(controller, keys.encode())
    try:
        return process.wait(timeout=60)
    finally:
        os.close(controller)


def test_an_update_in_a_terminal_asks_and_shows_the_final_screen(host: Host) -> None:
    """Each item that is asked gets a menu with its preselected answer; the final screen shows
    the plan and goes on with the update; the answers go to --apply."""
    existing_container(host)
    (host.root / "dialog").write_text("later\nnow\n", encoding="utf-8")
    assert run_in_a_terminal(host, "--update", "105", env=REVIEW_ENV) == 0
    item, final = [c for c in host.dialogs() if "--menu" in c]
    assert item[item.index("--default-item") + 1] == "keep"
    assert "1 of 1: Radios nearby\n[contacts] heard_nodes" in item
    text = final[final.index("--") + 1]
    version = __version__
    assert text.startswith(f"Update container 105 from {version} to {version}.\n\nYour answers:\n")
    assert f"config.toml.{version}." in text
    assert final[final.index("--") + 5 :] == [
        "now",
        "Update now",
        "each",
        "Go through the changes one by one",
        "cancel",
        "Cancel",
    ]
    assert (host.root / "input").read_text(encoding="utf-8") == "contacts.heard_nodes=later\n"
    (applied,) = review_commands(host, "--apply")
    assert "--unattended" not in applied


def test_without_whiptail_the_review_asks_with_numbered_prompts(host: Host) -> None:
    """An empty line takes the preselected answer: Keep mine for an item that widens."""
    existing_container(host)
    env = {**REVIEW_ENV, "PATH": path_without(host, "whiptail")}
    assert run_in_a_terminal(host, "--update", "105", keys="\n\n", env=env) == 0
    assert (host.root / "input").read_text(encoding="utf-8") == "contacts.heard_nodes=keep\n"


def test_reconfigure_keeps_the_settings_it_does_not_ask_for(host: Host) -> None:
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    config = host.config()
    assert config.mqtt.host == "new.example.org"
    assert (config.mqtt.node_id, config.mqtt.password) == ("gw1", "old-secret")
    assert config.messages.queue_size == 50
    assert {t.alias: (t.channel_index, t.public_key) for t in config.targets} == {
        "my-alerts": (1, None),
        "alice": (None, ALICE),
    }
    assert (config.commands.senders, config.commands.words) == (
        frozenset({ALICE}),
        frozenset({"status"}),
    )
    inside = host.inside()
    assert (
        inside[0]
        == "meshcore-home-gateway config answers --config /etc/meshcore-home-gateway/config.toml"
    )
    assert inside.index("systemctl stop meshcore-home-gateway") < next(
        i for i, c in enumerate(inside) if "--list channels" in c
    )


def test_the_password_goes_into_a_file_of_its_own(host: Host) -> None:
    """SEC-009: the program in the container writes it there, where it knows how."""
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 0, result.stderr
    script = host.script("config render --answers /root/meshcore-home-gateway-answers")
    assert "grep -q -e --password-file" in script
    assert "--password-file /etc/meshcore-home-gateway/mqtt-password" in script


def test_reconfigure_keeps_a_password_in_its_file(host: Host) -> None:
    """The answers name the file, never the password; a new password replaces the file's."""
    existing_container(host)
    current = host.root / "current"
    text = current.read_text(encoding="utf-8").replace(
        "mqtt.password=old-secret\n",
        "mqtt.password_file=/etc/meshcore-home-gateway/mqtt-password\n",
    )
    current.write_text(text, encoding="utf-8")
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    pushed = host.pushed("meshcore-home-gateway-answers")
    assert "mqtt.password_file=/etc/meshcore-home-gateway/mqtt-password\n" in pushed
    assert "mqtt.password=" not in pushed
    dialog = [
        "default",
        "old.example.org",
        "no",
        "bridge",
        "new-secret",
        "1",
        ALICE,
        ALICE,
        "status",
    ]
    result = run_installer(host, "--reconfigure", "105", dialog=dialog)
    assert result.returncode == 0, result.stderr
    pushed = host.pushed("meshcore-home-gateway-answers")
    assert "mqtt.password=new-secret\n" in pushed
    assert "mqtt.password_file" not in pushed


def test_reconfigure_keeps_an_anonymous_broker_and_the_default_port(host: Host) -> None:
    """Settings missing from the file stay at the program's defaults, not the installer's."""
    existing_container(host)
    current = host.root / "current"
    text = current.read_text(encoding="utf-8")
    text = text.replace("mqtt.username=bridge\n", "").replace("mqtt.password=old-secret\n", "")
    current.write_text(text + "mqtt.tls=true\n", encoding="utf-8")
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    config = host.config()
    assert (config.mqtt.username, config.mqtt.password) == (None, None)
    assert (config.mqtt.tls, config.mqtt.port) == (True, 1883)


def test_reconfigure_with_a_new_user_name_does_not_keep_the_old_password(host: Host) -> None:
    """The current password belongs to the current user."""
    existing_container(host)
    answers = answers_file(host, "mqtt.username=david\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert (host.config().mqtt.username, host.config().mqtt.password) == ("david", None)
    dialog = ["default", "old.example.org", "no", "erika", "", "1", ALICE, ALICE, "status"]
    result = run_installer(host, "--reconfigure", "105", dialog=dialog)
    assert result.returncode == 0, result.stderr
    (password,) = [c for c in host.dialogs() if "--passwordbox" in c]
    assert any("Password of MQTT user 'erika' (empty: none)" in a for a in password)


def test_reconfigure_checks_the_login_while_the_service_runs(host: Host) -> None:
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    inside = host.inside()
    login = next(i for i, c in enumerate(inside) if "--broker" in c)
    assert login < inside.index("systemctl stop meshcore-home-gateway")


def test_reconfigure_without_a_user_name_drops_the_password(host: Host) -> None:
    existing_container(host)
    answers = answers_file(host, "mqtt.username=\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    config = host.config()
    assert (config.mqtt.username, config.mqtt.password) == (None, None)


def test_reconfigure_keeps_every_alias_of_a_channel_or_contact(host: Host) -> None:
    existing_container(host)
    current = host.root / "current"
    current.write_text(
        current.read_text(encoding="utf-8")
        + f"target.alarm=channel:1\ntarget.alice-direct=contact:{ALICE}\n",
        encoding="utf-8",
    )
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert {t.alias: (t.channel_index, t.public_key) for t in host.config().targets} == {
        "my-alerts": (1, None),
        "alarm": (1, None),
        "alice": (None, ALICE),
        "alice-direct": (None, ALICE),
    }


@pytest.mark.parametrize("answer", ["radio.choice=tcp", "ct.memory_mb=512"])
def test_reconfigure_refuses_answers_it_cannot_apply(host: Host, answer: str) -> None:
    existing_container(host)
    answers = answers_file(host, f"{answer}\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 1
    assert answer.partition("=")[0] in result.stderr
    assert "systemctl stop meshcore-home-gateway" not in host.inside()


@pytest.mark.parametrize("accepted", [True, False])
def test_reconfiguring_a_tcp_radio_asks_for_the_acknowledgement(host: Host, accepted: bool) -> None:
    """The configuration of an earlier version lacks it, and a version with the rule refuses
    the radio without it (SEC-003): declined, nothing changes."""
    existing_container(host)
    current = host.root / "current"
    serial = f"radio.transport=serial\nradio.device={host.serial}\n"
    text = current.read_text(encoding="utf-8")
    current.write_text(text.replace(serial, "radio.transport=tcp\nradio.host=192.0.2.30\n"))
    dialog = [
        "default",
        "old.example.org",
        "no",
        "bridge",
        "",  # setup, broker
        "yes" if accepted else "no",  # TCP
        "1|2",
        ALICE,
        ALICE,
        "status",  # channels, contacts, senders, words
    ]
    result = run_installer(
        host, "--reconfigure", "105", dialog=dialog, env={"STUB_VERSION": "2.0.0"}
    )
    if accepted:
        assert result.returncode == 0, result.stderr
        assert host.config().radio.tcp_unauthenticated is True
    else:
        assert result.returncode == 1
        assert "a radio over TCP needs radio.tcp_unauthenticated = true" in result.stderr
        assert "systemctl stop meshcore-home-gateway" not in host.inside()


def test_interactive_reconfigure_offers_the_current_settings(host: Host) -> None:
    existing_container(host)
    dialog = [
        "default",
        "old.example.org",
        "no",
        "bridge",
        "",  # broker, TLS, user, password: empty keeps it
        "1|2",
        ALICE,
        ALICE,
        "status",  # channels, contacts, senders, words
    ]
    result = run_installer(host, "--reconfigure", "105", dialog=dialog)
    assert result.returncode == 0, result.stderr
    dialogs = host.dialogs()
    assert dialogs[1][-1] == "old.example.org"  # the current value is the default
    assert "--defaultno" in dialogs[2]  # TLS as it is: off
    channels = next(c for c in dialogs if "Channels to send to" in c)
    assert channels[-9:] == ["0", "Public", "off", "1", "Alerts", "on", "2", "public", "off"]
    config = host.config()
    assert config.mqtt.password == "old-secret"
    assert {t.alias for t in config.targets} == {"my-alerts", "public", "alice"}


def test_interactive_reconfigure_keeps_targets_the_radio_does_not_offer(host: Host) -> None:
    existing_container(host)
    current = host.root / "current"
    current.write_text(
        current.read_text(encoding="utf-8").replace(
            f"commands.senders={ALICE}", f"commands.senders={ALICE},{RELAY}"
        )
        + f"target.relay=contact:{RELAY}\ntarget.old=channel:7\n",
        encoding="utf-8",
    )
    dialog = ["default", "old.example.org", "no", "bridge", "", "1", ALICE, ALICE, "status"]
    result = run_installer(host, "--reconfigure", "105", dialog=dialog)
    assert result.returncode == 0, result.stderr
    config = host.config()
    targets = {t.alias: (t.channel_index, t.public_key) for t in config.targets}
    assert targets["relay"] == (None, RELAY)  # a repeater: not offered, kept
    assert targets["old"] == (7, None)  # no longer named on the radio: not offered, kept
    assert config.commands.senders == frozenset({ALICE, RELAY})
    assert "kept" in result.stderr


@pytest.mark.parametrize("channels", ["0", "1"])
def test_reconfigure_keeps_a_target_s_prefix_with_the_target(host: Host, channels: str) -> None:
    """EXT-017: `target.<alias>.prefix` is no target of its own, even with a value that reads
    like one; it stays with a target chosen again, spaces included, and goes with one no longer
    chosen."""
    existing_container(host)
    current = host.root / "current"
    current.write_text(
        current.read_text(encoding="utf-8")
        + "target.my-alerts.prefix=channel:0\ntarget.alice.suffix= (gw)\n",
        encoding="utf-8",
    )
    dialog = ["default", "old.example.org", "no", "bridge", "", channels, ALICE, ALICE, "status"]
    result = run_installer(host, "--reconfigure", "105", dialog=dialog)
    assert result.returncode == 0, result.stderr
    targets = {t.alias: (t.channel_index, t.prefix, t.suffix) for t in host.config().targets}
    assert targets["alice"] == (None, "", " (gw)")
    if channels == "1":
        assert targets["my-alerts"] == (1, "channel:0", "")
    else:  # channel 1 is offered and was not chosen again; channel 0 is a new target
        assert "my-alerts" not in targets
        assert "my-alerts" not in host.pushed("meshcore-home-gateway-answers")
        assert (0, "", "") in targets.values()
    assert ".prefix" not in result.stderr


def test_unattended_reconfigure_lists_a_kept_sender_once(host: Host) -> None:
    existing_container(host)
    current = host.root / "current"
    senders = f"commands.senders={ALICE},{RELAY}"
    current.write_text(
        current.read_text(encoding="utf-8").replace(f"commands.senders={ALICE}", senders),
        encoding="utf-8",
    )
    answers = answers_file(host, senders + "\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    lines = host.pushed("meshcore-home-gateway-answers").splitlines()
    assert [line for line in lines if line.startswith("commands.senders=")] == [senders]


def test_failed_reconfigure_starts_the_service_again(host: Host) -> None:
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    env = {"PROBE_FAILS": "1"}
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers), env=env)
    assert result.returncode == 1
    assert host.inside()[-1] == "systemctl start meshcore-home-gateway"


RESTORE = f"mv -f {CONFIG}.reconfigure {CONFIG}"  # the script die runs to put it back


@pytest.mark.parametrize(
    "env",
    [
        {**REVIEW_ENV, "REVIEW_REFUSES": "1"},  # answers the program refuses
        {**REVIEW_ENV, "SWITCH_FAILS": "1"},  # the reviewed file not put in place
    ],
)
def test_a_reconfigure_that_fails_after_writing_runs_the_previous_configuration_again(
    host: Host, env: dict[str, str]
) -> None:
    """The configuration and the password file before are kept until the review is done; a
    refused or cancelled review puts both back before the service starts again, as the log
    says."""
    existing_container(host)
    answers = "mqtt.host=new.example.org\nreview.messages.clean_received=recommended\n"
    result = run_installer(
        host, "--reconfigure", "105", "--answers", str(answers_file(host, answers)), env=env
    )
    assert result.returncode == 1
    inside = host.inside()
    rendered = next(n for n, c in enumerate(inside) if f"--output {CONFIG}" in c)
    keep = host.script(f"cp -p {CONFIG} {CONFIG}.reconfigure")
    assert inside.index(f"bash -c {keep}") < rendered
    assert RESTORE in inside[-2]
    assert inside[-1] == "systemctl start meshcore-home-gateway"
    assert "runs again with its previous configuration" in result.stderr


def test_a_configuration_not_put_back_is_not_called_the_previous_one(host: Host) -> None:
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    env = {**REVIEW_ENV, "REVIEW_REFUSES": "1", "RESTORE_FAILS": "1"}
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers), env=env)
    assert result.returncode == 1
    assert host.inside()[-1] == "systemctl start meshcore-home-gateway"
    assert "runs again with its previous configuration" not in result.stderr
    assert (
        "the service in container 105 runs again, but its previous configuration could not be "
        "put back (see above)"
    ) in result.stderr


def test_a_successful_reconfigure_keeps_no_copy(host: Host) -> None:
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_installer(host, "--reconfigure", "105", "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    inside = host.inside()
    dropped = inside.index(
        f"rm -f {CONFIG}.reconfigure /etc/meshcore-home-gateway/mqtt-password.reconfigure"
    )
    assert dropped < inside.index("systemctl enable --now meshcore-home-gateway")
    assert not any(RESTORE in c for c in inside)


@pytest.mark.parametrize("password", [True, False])
def test_the_configuration_and_password_before_are_put_back_as_they_were(
    host: Host, container: Container, password: bool
) -> None:
    """In the container: what `configure` wrote over both files, or the password file it made,
    goes; the kept copies take their place with their modes."""
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    env = {**REVIEW_ENV, "REVIEW_REFUSES": "1"}
    assert run_installer(host, "--reconfigure", "105", "--answers", str(answers), env=env).stderr
    config = container.path(CONFIG)
    secret = container.path("/etc/meshcore-home-gateway/mqtt-password")
    config.write_text("old\n", encoding="utf-8")
    config.chmod(0o640)
    if password:
        secret.write_text("old-secret\n", encoding="utf-8")
        secret.chmod(0o640)
    keep = container.run(host.script(f"cp -p {CONFIG} {CONFIG}.reconfigure"))
    assert keep.returncode == 0, keep.stderr
    config.write_text("new\n", encoding="utf-8")  # what configure writes
    secret.write_text("new-secret\n", encoding="utf-8")
    restore = container.run(host.script(RESTORE))
    assert restore.returncode == 0, restore.stderr
    assert config.read_text(encoding="utf-8") == "old\n"
    assert stat.S_IMODE(config.stat().st_mode) == 0o640
    if password:
        assert secret.read_text(encoding="utf-8") == "old-secret\n"
        assert stat.S_IMODE(secret.stat().st_mode) == 0o640
    else:
        assert not secret.exists()
    assert sorted(p.name for p in config.parent.iterdir()) == sorted(
        ["config.toml", *(["mqtt-password"] if password else [])]
    )


@pytest.mark.parametrize(
    ("sig", "during"),
    [
        (signal.SIGINT, "--list channels"),
        (signal.SIGTERM, "--list channels"),
        (signal.SIGHUP, "--list channels"),
        (signal.SIGINT, "systemctl stop"),
    ],
)
def test_interrupted_reconfigure_starts_the_service_again(
    host: Host, sig: signal.Signals, during: str
) -> None:
    """Ctrl-C, a kill or a closed SSH session while the service is stopped, or stopping."""
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = interrupt_installer(
        host, sig, during, "--reconfigure", "105", "--answers", str(answers)
    )
    assert result.returncode == 1
    assert "cancelled" in result.stderr
    assert host.inside()[-1] == "systemctl start meshcore-home-gateway"


def test_interrupted_install_names_the_container_to_remove(host: Host) -> None:
    answers = str(answers_file(host))
    result = interrupt_installer(host, signal.SIGINT, "--list channels", "--answers", answers)
    assert result.returncode == 1
    assert "pct destroy 105" in result.stderr


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
def test_failed_reconfigure_starts_the_service_again_when_messages_cannot_be_written(
    host: Host,
) -> None:
    """After a closed SSH session, writes to the terminal fail."""
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    with Path("/dev/full").open("w") as full:  # every write fails
        result = subprocess.run(  # noqa: S603 - our script with fixed arguments
            [BASH, str(host.installer), "--reconfigure", "105", "--answers", str(answers)],
            env=installer_env(host, {"PROBE_FAILS": "1"}),
            stdout=subprocess.DEVNULL,
            stderr=full,
            timeout=60,
            check=False,
        )
    assert result.returncode == 1
    assert host.inside()[-1] == "systemctl start meshcore-home-gateway"


@pytest.mark.parametrize("status", [0, 1])
def test_the_answers_are_private_and_removed_after_rendering(
    host: Host, container: Container, status: int
) -> None:
    """They hold the broker password, also when the configuration is not accepted."""
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 0, result.stderr
    script = host.script(f"--output {CONFIG}")
    record = f'umask >>"{container.root}/umask.log"; stat -c %a "$4" >>"{container.root}/mode.log"'
    container.stub("meshcore-home-gateway", f"{record}\nexit {status}")
    answers = host.pushed("meshcore-home-gateway-answers")
    run = container.run(f"umask 077\n{script}", stdin=answers)  # pct exec keeps the host's
    assert run.returncode == status
    # a program without --password-file (this stub's help names none) gets the password inline
    render = (
        f"config render --answers {container.path(ANSWERS)} --output {container.path(CONFIG)} "
        "--group meshcore-home-gateway"
    )
    assert container.calls("meshcore-home-gateway") == ["config render --help", render]
    assert container.calls("mode") == ["600"]  # the answers, while they exist
    assert set(container.calls("umask")) == {"0022"}  # not 077 for the configuration's directory
    assert not container.path(ANSWERS).exists()


def test_the_service_user_can_reach_the_written_configuration(
    host: Host, container: Container
) -> None:
    """With the real program: the directory it creates is not only root's."""
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 0, result.stderr
    group = grp.getgrgid(os.getgid()).gr_name  # the container's service group stands in for it
    script = host.script(f"--output {CONFIG}")
    assert script.count("--group meshcore-home-gateway ") == 1
    script = script.replace("--group meshcore-home-gateway ", f"--group {group} ")
    program = f'PYTHONPATH="{ROOT / "src"}" exec "{sys.executable}" -m meshcore_home_gateway "$@"'
    container.stub("meshcore-home-gateway", program)
    container.path(CONFIG).parent.rmdir()  # the first installation creates it
    run = container.run(f"umask 077\n{script}", stdin=host.pushed("meshcore-home-gateway-answers"))
    assert run.returncode == 0, run.stderr
    assert stat.S_IMODE(container.path(CONFIG).parent.stat().st_mode) == 0o755
    config = container.path(CONFIG).stat()
    assert (stat.S_IMODE(config.st_mode), config.st_gid) == (0o640, os.getgid())
    # the real program takes --password-file: the password is in its file, not the configuration
    secret = container.path("/etc/meshcore-home-gateway/mqtt-password")
    assert (stat.S_IMODE(secret.stat().st_mode), secret.stat().st_gid) == (0o640, os.getgid())
    assert secret.read_text(encoding="utf-8") == "s3cret=x\n"
    assert "s3cret" not in container.path(CONFIG).read_text(encoding="utf-8")


def test_help_and_unknown_options(host: Host) -> None:
    assert "--update CTID" in run_installer(host, "--help").stdout
    result = run_installer(host, "--bogus")
    assert result.returncode == 1
    assert "unknown option" in result.stderr


def test_reconfigure_starts_the_service_again_when_its_output_pipe_is_gone(host: Host) -> None:
    """`... 2>&1 | tee log` and Ctrl-C: tee is gone too, and a write would raise SIGPIPE."""
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    read, write = os.pipe()
    os.close(read)  # nobody reads what the installer writes
    try:
        result = subprocess.run(  # noqa: S603 - our script with fixed arguments
            [BASH, str(host.installer), "--reconfigure", "105", "--answers", str(answers)],
            env=installer_env(host, {"PROBE_FAILS": "1"}),
            stdout=write,
            stderr=write,
            timeout=60,
            check=False,
        )
    finally:
        os.close(write)
    assert result.returncode == 1  # not killed by SIGPIPE (-13)
    assert host.inside()[-1] == "systemctl start meshcore-home-gateway"


@pytest.mark.parametrize("kind", ["contacts", "channels"])
def test_target_answers_count_also_when_the_radio_offers_none(host: Host, kind: str) -> None:
    """A new radio without chat contacts, or without named channels."""
    lines = f"radio.choice={host.serial}\nmqtt.host=broker\n"
    lines += f"targets.contacts={ALICE}\n" if kind == "contacts" else "targets.channels=3\n"
    env = {"PROBE_ONLY_REPEATER": "1"} if kind == "contacts" else {"PROBE_CHANNELS": "\\n"}
    result = run_installer(host, "--answers", str(answers_file(host, lines)), env=env)
    assert result.returncode == 0, result.stderr
    targets = {(t.channel_index, t.public_key) for t in host.config().targets}
    assert ((None, ALICE) if kind == "contacts" else (3, None)) in targets
    assert sum("warning:" in line for line in result.stderr.splitlines()) == 1


# --- run from a URL: nothing on the host, the program is downloaded in the container ------------

ARCHIVE = "https://github.com/dkuenzel/meshcore-home-gateway/archive/main.tar.gz"
RELEASES = "https://github.com/dkuenzel/meshcore-home-gateway/releases/download/"
MAIN_INSTALLER = (
    "https://raw.githubusercontent.com/dkuenzel/meshcore-home-gateway/main/"
    "deploy/proxmox/meshcore-home-gateway-lxc.sh"
)
STAGE = "/root/meshcore-home-gateway-src"


def run_from_url(
    host: Host,
    *args: str,
    release: str = "",
    env: dict[str, str] | None = None,
    pins: tuple[str, str] = ("", ""),
) -> subprocess.CompletedProcess[str]:
    """Like `bash -c "$(wget -qO- URL)" -- ARGS`: the script is no file, so there is no checkout.
    `release` is the version that `make release` writes into the published copy, `pins` the
    digests of its zipapp and unit."""
    text = host.installer.read_text(encoding="utf-8")
    if release:
        text = text.replace('\nRELEASE=""', f'\nRELEASE="{release}"', 1)
    for name, pin in zip(("PYZ", "UNIT"), pins, strict=True):
        text = text.replace(f'\nRELEASE_{name}_SHA256=""', f'\nRELEASE_{name}_SHA256="{pin}"', 1)
    temporary = host.root / "tmp"
    temporary.mkdir(exist_ok=True)
    return subprocess.run(  # noqa: S603 - our script with fixed arguments
        [BASH, "-c", text, "--", *args],
        env=installer_env(host, {"TMPDIR": str(temporary), **(env or {})}),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )


def fetches(host: Host) -> list[list[str]]:
    """The downloads in the container: the arguments after `python3 -I -c FETCH_PY`."""
    return [a[4:] for a in host.inside_args() if a[:3] == ["python3", "-I", "-c"]]


def test_from_a_url_the_source_of_main_is_built_in_the_container(host: Host) -> None:
    """Before the first release; the host needs neither python3 nor tar, and keeps no file."""
    env = {"PATH": path_without(host, "python3", "tar")}
    result = run_from_url(host, "--answers", str(answers_file(host)), env=env)
    assert result.returncode == 0, result.stderr
    assert fetches(host) == [["source", ARCHIVE, STAGE]]
    assert not [c for c in host.inside() if f"cat >{STAGE}.tar.gz" in c]  # nothing from the host
    assert not host.pct("push")
    assert not list((host.root / "tmp").iterdir())
    inside = host.inside()
    install = next(i for i, c in enumerate(inside) if "build_pyz.py" in c)
    check = next(i for i, c in enumerate(inside) if "--output $dir/config.toml" in c)
    probe = next(i for i, c in enumerate(inside) if "--list channels" in c)
    assert install < check < probe  # the settings are checked with the installed program
    assert host.config().mqtt.host == "broker.example.org"
    assert f'wget -qO- {MAIN_INSTALLER})" -- --update 105' in result.stderr
    assert f"meshcore-home-gateway {__version__} runs in container 105" in result.stderr
    # pct exec takes the host's PATH, which may lack /usr/local/bin
    assert "pct exec 105 -- /usr/local/bin/meshcore-home-gateway check-config" in result.stderr


def test_from_a_release_its_checked_files_are_downloaded_in_the_container(host: Host) -> None:
    result = run_from_url(
        host, "--answers", str(answers_file(host)), release="1.2.3", env={"STUB_VERSION": "1.2.3"}
    )
    assert result.returncode == 0, result.stderr
    assert fetches(host) == [["release", f"{RELEASES}v1.2.3/", "1.2.3", "-", "-", STAGE]]
    assert "meshcore-home-gateway 1.2.3 in container 105" in result.stderr  # known in advance
    assert 'releases/latest/download/meshcore-home-gateway-lxc.sh)" -- --update 105' in (
        result.stderr
    )


def test_a_pre_release_names_its_own_installer(host: Host) -> None:
    """releases/latest skips pre-releases: it would not find one, or install an older release."""
    result = run_from_url(
        host,
        "--answers",
        str(answers_file(host)),
        release="0.2.0rc1",
        env={"STUB_VERSION": "0.2.0rc1"},
    )
    assert result.returncode == 0, result.stderr
    installer = f"{RELEASES}v0.2.0rc1/meshcore-home-gateway-lxc.sh"
    assert f'wget -qO- {installer})" -- --reconfigure 105' in result.stderr
    assert "the installer of a newer release" in result.stderr
    assert "releases/latest" not in result.stderr


def test_another_ref_is_installed_again_with_the_installer_of_main(host: Host) -> None:
    """The installer at an older ref may not run from an address."""
    result = run_from_url(host, "--ref", "v0.1.0", "--answers", str(answers_file(host)))
    assert result.returncode == 0, result.stderr
    assert fetches(host) == [["source", ARCHIVE.replace("main", "v0.1.0"), STAGE]]
    assert f'wget -qO- {MAIN_INSTALLER})" -- --ref v0.1.0 --update 105' in result.stderr


@pytest.mark.parametrize("release", ["", "9.9.9"])
def test_reconfigure_names_the_version_that_runs_in_the_container(host: Host, release: str) -> None:
    """Not the version of the installer: nothing is installed."""
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_from_url(
        host,
        "--reconfigure",
        "105",
        "--answers",
        str(answers),
        release=release,
        env={"STUB_VERSION": "1.2.3"},
    )
    assert result.returncode == 0, result.stderr
    assert "meshcore-home-gateway 1.2.3 runs in container 105" in result.stderr
    assert not fetches(host)


def test_reconfigure_names_the_installer_by_its_own_release(host: Host) -> None:
    """Not by the version in the container: main's 0.1.0.dev0 was never published."""
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_from_url(
        host,
        "--reconfigure",
        "105",
        "--answers",
        str(answers),
        release="0.1.0",
        env={"STUB_VERSION": "0.1.0.dev0"},
    )
    assert result.returncode == 0, result.stderr
    assert "meshcore-home-gateway 0.1.0.dev0 runs in container 105" in result.stderr
    assert 'releases/latest/download/meshcore-home-gateway-lxc.sh)" -- --update 105' in (
        result.stderr
    )
    assert "v0.1.0.dev0" not in result.stderr


def test_reconfigure_with_refused_settings_leaves_the_service_running(host: Host) -> None:
    existing_container(host)
    answers = answers_file(host, "mqtt.host=new.example.org\n")
    result = run_from_url(
        host, "--reconfigure", "105", "--answers", str(answers), env={"CHECK_FAILS": "1"}
    )
    assert result.returncode == 1
    assert "invalid settings" in result.stderr
    assert not [c for c in host.inside() if "systemctl" in c or "--group" in c]


@pytest.mark.parametrize(("answers", "status"), [("mqtt.port=1884\n", 0), ("mqtt.port=abc\n", 1)])
def test_the_settings_check_in_the_container_renders_the_answers(
    host: Host, container: Container, answers: str, status: int
) -> None:
    """With the installed program, into temporary files that hold the password only meanwhile;
    the configuration stays as it is."""
    existing_container(host)
    reconfigure = answers_file(host, "mqtt.host=new.example.org\n")
    assert run_from_url(host, "--reconfigure", "105", "--answers", str(reconfigure)).returncode == 0
    script = host.script("--output $dir/config.toml")
    assert script.index("umask 077") < script.index("mktemp")
    program = f'PYTHONPATH="{ROOT / "src"}" exec "{sys.executable}" -m meshcore_home_gateway "$@"'
    container.stub("meshcore-home-gateway", program)
    temporary = container.path("/tmp")
    temporary.mkdir()
    current = CURRENT.format(serial=host.serial)
    run = container.run(f"export TMPDIR={temporary}\n{script}", stdin=current + answers)
    assert (run.returncode != 0) == bool(status), run.stderr
    assert ("mqtt.port" in run.stderr) == bool(status)
    (render,) = container.calls("meshcore-home-gateway")
    assert render.startswith(f"config render --answers {temporary}/")
    assert not list(temporary.iterdir())
    assert not container.path(CONFIG).exists()


def test_from_a_url_refused_settings_are_reported_before_the_radio_is_read(host: Host) -> None:
    result = run_from_url(host, "--answers", str(answers_file(host)), env={"CHECK_FAILS": "1"})
    assert result.returncode == 1
    assert "invalid settings" in result.stderr
    assert "pct destroy 105" in result.stderr
    assert not [c for c in host.inside() if "--list channels" in c]


def test_update_from_a_url_downloads_into_the_container(host: Host) -> None:
    existing_container(host)
    result = run_from_url(host, "--update", "105", release="1.2.3")
    assert result.returncode == 0, result.stderr
    assert fetches(host)[0][:3] == ["release", fetches(host)[0][1], "1.2.3"]
    assert host.inside()[-3] == "systemctl restart meshcore-home-gateway"  # self-test, notes


PYZ_PIN, UNIT_PIN = "a1" * 32, "b2" * 32


@pytest.mark.parametrize(
    ("args", "pins"),
    [
        ((), [PYZ_PIN, UNIT_PIN]),  # its own release: the files it was published with
        (("--release", "1.2.3"), [PYZ_PIN, UNIT_PIN]),
        (("--release", "1.2.2"), ["-", "-"]),  # another release: its SHA256SUMS alone
    ],
)
def test_the_published_copy_installs_the_files_it_pins(
    host: Host, args: tuple[str, ...], pins: list[str]
) -> None:
    """OPS-002: whoever can replace the zipapp of a release can replace its SHA256SUMS too; the
    installer's attestation covers the digests it carries."""
    existing_container(host)
    result = run_from_url(host, *args, "--update", "105", release="1.2.3", pins=(PYZ_PIN, UNIT_PIN))
    assert result.returncode == 0, result.stderr
    (fetched,) = fetches(host)
    assert fetched[3:5] == pins


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--release", "2.0.0"], ["release", f"{RELEASES}v2.0.0/", "2.0.0", "-", "-", STAGE]),
        (["--ref", "v0.1.0"], ["source", ARCHIVE.replace("main", "v0.1.0"), STAGE]),
    ],
)
def test_a_release_or_a_ref_can_be_chosen_also_from_a_checkout(
    host: Host, args: list[str], expected: list[str]
) -> None:
    existing_container(host)
    result = run_installer(host, *args, "--update", "105")
    assert result.returncode == 0, result.stderr
    assert fetches(host) == [expected]


@pytest.mark.parametrize(
    ("from_url", "what"),
    [(False, f"meshcore-home-gateway {__version__}"), (True, "meshcore-home-gateway from main")],
)
def test_a_failed_installation_names_what_it_installed(
    host: Host, from_url: bool, what: str
) -> None:
    """The version when it is known before the installation (a checkout, a release), else the
    branch, tag or commit built in the container."""
    answers, env = str(answers_file(host)), {"INSTALL_FAILS": "1"}
    if from_url:
        result = run_from_url(host, "--answers", answers, env=env)
    else:
        result = run_installer(host, "--answers", answers, env=env)
    assert result.returncode == 1
    assert f"error: {what} was not installed in container 105 (see above)" in result.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["--release", "1.0;rm"],
        ["--release"],
        ["--ref", "-x"],
        ["--ref", "a b"],
        ["--release", "1.0.0", "--ref", "main"],
    ],
)
def test_bad_release_and_ref_options_are_refused(host: Host, args: list[str]) -> None:
    result = run_installer(host, *args, "--update", "105")
    assert result.returncode == 1
    assert "--release" in result.stderr or "--ref" in result.stderr
    assert not host.pct("exec")


def test_the_published_copy_names_its_release() -> None:
    """`make release` writes the version and the digests into the lines it replaces."""
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    assert (
        lines.count(
            'RELEASE=""     # the copy published with a release names its version here '
            "(make release)"
        )
        == 1
    )
    assert lines.count('RELEASE_PYZ_SHA256=""') == lines.count('RELEASE_UNIT_SHA256=""') == 1
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "meshcore-home-gateway-lxc.sh" in makefile
    assert 's/^RELEASE=\\"\\"/RELEASE=\\"$$version\\"/' in makefile
    assert 's/^RELEASE_PYZ_SHA256=\\"\\"$$/RELEASE_PYZ_SHA256=\\"$$pyz_sha256\\"/' in makefile


def test_help_needs_no_script_file(host: Host) -> None:
    result = run_from_url(host, "--help")
    assert result.returncode == 0
    assert "--release VERSION" in result.stdout
    assert "wget -qO- URL" in result.stdout


# --- the download inside the container ---------------------------------------------------------

FETCH = re.search(r"\nFETCH_PY='(.*?)'\n", SCRIPT.read_text(encoding="utf-8"), re.DOTALL)
UNIT = "deploy/systemd/meshcore-home-gateway.service"


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """A web server for the files below the directory it yields, and its base URL."""
    files = tmp_path / "www"
    files.mkdir()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(files))
    handler.log_message = lambda *_: None  # type: ignore[attr-defined]
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=web.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{web.server_address[1]}/", files
    finally:
        web.shutdown()
        web.server_close()


def fetch(*args: str) -> subprocess.CompletedProcess[str]:
    assert FETCH is not None
    return subprocess.run(  # noqa: S603 - the installer's download step
        [sys.executable, "-I", "-c", FETCH.group(1), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def publish_release(
    files: Path, version: str, pyz: bytes = b"PK zipapp", unit: bytes | None = None
) -> None:
    release = files / f"v{version}"
    release.mkdir()
    (release / f"meshcore-home-gateway-{version}.pyz").write_bytes(pyz)
    unit_bytes = (ROOT / UNIT).read_bytes() if unit is None else unit
    (release / "meshcore-home-gateway.service").write_bytes(unit_bytes)
    sums = "".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
        for path in sorted(release.iterdir())
    )
    (release / "SHA256SUMS").write_text(sums, encoding="utf-8")


def test_the_files_of_a_release_are_downloaded_and_checked(
    server: tuple[str, Path], tmp_path: Path
) -> None:
    base, files = server
    publish_release(files, "1.2.3")
    target = tmp_path / "stage"
    result = fetch("release", f"{base}v1.2.3/", "1.2.3", "-", "-", str(target))
    assert result.returncode == 0, result.stderr
    assert (target / "meshcore-home-gateway.pyz").read_bytes() == b"PK zipapp"
    assert (target / UNIT).read_bytes() == (ROOT / UNIT).read_bytes()


def test_the_files_a_published_installer_pins_are_installed(
    server: tuple[str, Path], tmp_path: Path
) -> None:
    base, files = server
    publish_release(files, "1.2.3")
    pins = [
        hashlib.sha256(b"PK zipapp").hexdigest(),
        hashlib.sha256((ROOT / UNIT).read_bytes()).hexdigest(),
    ]
    target = tmp_path / "stage"
    result = fetch("release", f"{base}v1.2.3/", "1.2.3", *pins, str(target))
    assert result.returncode == 0, result.stderr
    assert (target / "meshcore-home-gateway.pyz").read_bytes() == b"PK zipapp"


@pytest.mark.parametrize("replaced", ["pyz", "unit"])
def test_a_release_file_replaced_with_its_checksum_is_not_installed(
    server: tuple[str, Path], tmp_path: Path, replaced: str
) -> None:
    """OPS-002: a zipapp (or unit) replaced in the release together with its SHA256SUMS line is
    not the file the installer was published with; nothing is written."""
    base, files = server
    publish_release(files, "1.2.3")
    pins = [
        hashlib.sha256(b"PK zipapp").hexdigest(),
        hashlib.sha256((ROOT / UNIT).read_bytes()).hexdigest(),
    ]
    shutil.rmtree(files / "v1.2.3")
    if replaced == "pyz":
        publish_release(files, "1.2.3", pyz=b"PK replaced")
    else:
        publish_release(files, "1.2.3", unit=b"[Service]\nExecStart=/bin/sh\n")
    target = tmp_path / "stage"
    result = fetch("release", f"{base}v1.2.3/", "1.2.3", *pins, str(target))
    assert result.returncode == 1
    assert "is not the file this installer was published with: not installed" in result.stderr
    assert not target.exists()  # every file is checked before one is written


def test_a_release_file_that_does_not_match_its_checksum_is_not_installed(
    server: tuple[str, Path], tmp_path: Path
) -> None:
    base, files = server
    publish_release(files, "1.2.3")
    (files / "v1.2.3" / "meshcore-home-gateway-1.2.3.pyz").write_bytes(b"PK tampered")
    target = tmp_path / "stage"
    result = fetch("release", f"{base}v1.2.3/", "1.2.3", "-", "-", str(target))
    assert result.returncode == 1
    assert "does not match the SHA256SUMS" in result.stderr
    assert not (target / "meshcore-home-gateway.pyz").exists()


def test_a_missing_release_is_reported(server: tuple[str, Path], tmp_path: Path) -> None:
    base, _ = server
    result = fetch("release", f"{base}v9.9.9/", "9.9.9", "-", "-", str(tmp_path / "stage"))
    assert result.returncode == 1
    assert "cannot download" in result.stderr
    assert "404" in result.stderr
    assert "Traceback" not in result.stderr


def source_archive(files: Path, *extra: tarfile.TarInfo) -> None:
    """Like GitHub's archive of a ref: everything below one top directory."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in ("src/meshcore_home_gateway", "tools/build_pyz.py", UNIT, "README.md"):
            archive.add(
                ROOT / path,
                f"meshcore-home-gateway-main/{path}",
                filter=lambda i: None if "__pycache__" in i.name else i,
            )
        for member in extra:
            archive.addfile(member, io.BytesIO(b"x" * member.size))
    (files / "main.tar.gz").write_bytes(buffer.getvalue())


def test_the_source_of_a_ref_is_extracted_without_the_rest(
    server: tuple[str, Path], tmp_path: Path
) -> None:
    base, files = server
    escape = tarfile.TarInfo("meshcore-home-gateway-main/../escaped")
    escape.size = 1
    source_archive(files, escape)
    target = tmp_path / "stage"
    result = fetch("source", f"{base}main.tar.gz", str(target))
    assert result.returncode == 0, result.stderr
    assert (target / "src/meshcore_home_gateway/__init__.py").exists()
    assert (target / "tools/build_pyz.py").exists()
    assert (target / UNIT).exists()
    assert not (target / "README.md").exists()
    assert not (tmp_path / "escaped").exists()
    build = subprocess.run(  # noqa: S603 - the build the installation step runs
        [
            sys.executable,
            str(target / "tools/build_pyz.py"),
            "--source",
            str(target / "src"),
            "--output",
            str(tmp_path / "gw.pyz"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr


def test_a_source_archive_with_a_link_out_of_the_tree_is_refused(
    server: tuple[str, Path], tmp_path: Path
) -> None:
    base, files = server
    link = tarfile.TarInfo("meshcore-home-gateway-main/src/meshcore_home_gateway/passwd")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
    source_archive(files, link)
    result = fetch("source", f"{base}main.tar.gz", str(tmp_path / "stage"))
    assert result.returncode == 1
    assert "not a usable source archive" in result.stderr
    assert "Traceback" not in result.stderr


def test_an_archive_without_the_source_is_refused(server: tuple[str, Path], tmp_path: Path) -> None:
    base, files = server
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        archive.add(ROOT / "README.md", "other-main/README.md")
    (files / "main.tar.gz").write_bytes(buffer.getvalue())
    result = fetch("source", f"{base}main.tar.gz", str(tmp_path / "stage"))
    assert result.returncode == 1
    assert "holds no meshcore-home-gateway source" in result.stderr


def test_a_release_file_is_installed_as_it_was_published(
    host: Host, container: Container, tmp_path: Path
) -> None:
    """No build: the zipapp of the release, checked against its SHA256SUMS, is the one used.

    Also when an interrupted run from a checkout left its archive behind."""
    existing_container(host)
    assert run_from_url(host, "--update", "105", release=__version__).returncode == 0
    stage = container.path(STAGE)
    container.path(f"{STAGE}.tar.gz").write_bytes(b"left behind")
    (stage / "deploy/systemd").mkdir(parents=True)
    shutil.copy(ROOT / UNIT, stage / UNIT)
    build = subprocess.run(  # noqa: S603 - a zipapp like the release one
        [
            sys.executable,
            str(ROOT / "tools/build_pyz.py"),
            "--source",
            str(ROOT / "src"),
            "--output",
            str(stage / "meshcore-home-gateway.pyz"),
        ],
        capture_output=True,
        check=False,
    )
    assert build.returncode == 0
    published = (stage / "meshcore-home-gateway.pyz").read_bytes()
    config = render_config(CURRENT.format(serial=host.serial))
    container.path(CONFIG).write_text(config, encoding="utf-8")
    run = install_in(host, container)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == __version__  # reported to the installer
    installed = container.path(LIB) / f"meshcore-home-gateway-{__version__}.pyz"
    assert installed.read_bytes() == published
    assert not stage.exists()
    assert not container.path(f"{STAGE}.tar.gz").exists()


def test_the_source_of_a_ref_is_built_in_the_container(host: Host, container: Container) -> None:
    """Also when an interrupted run from a checkout left its archive behind."""
    existing_container(host)
    assert run_from_url(host, "--update", "105").returncode == 0
    stage = container.path(STAGE)
    for path in ("src/meshcore_home_gateway", "tools/build_pyz.py", UNIT):  # as FETCH_PY leaves it
        copy = shutil.copytree if (ROOT / path).is_dir() else shutil.copy
        (stage / path).parent.mkdir(parents=True, exist_ok=True)
        copy(ROOT / path, stage / path)
    container.path(f"{STAGE}.tar.gz").write_bytes(b"left behind")
    config = render_config(CURRENT.format(serial=host.serial))
    container.path(CONFIG).write_text(config, encoding="utf-8")
    run = install_in(host, container)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == __version__
    assert zipfile.is_zipfile(container.path(LIB) / f"meshcore-home-gateway-{__version__}.pyz")
    assert not stage.exists()
    assert not container.path(f"{STAGE}.tar.gz").exists()


def test_dialogs_refuse_a_script_piped_into_bash(host: Host) -> None:
    """`wget -qO- URL | bash`: the dialogs would read the rest of the script as answers."""
    result = subprocess.run(  # noqa: S603 - our script, fed like `wget -qO- URL | bash`
        [BASH, "-s"],
        input=host.installer.read_text(encoding="utf-8"),
        env=installer_env(host),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 1
    assert 'bash -c "$(wget -qO- URL)"' in result.stderr
    assert not host.calls("whiptail")


def test_the_installer_shows_what_the_profile_changes_and_keeps_the_name(host: Host) -> None:
    """ADR 0020: the radio's name as found unless another is given; the plan is shown."""
    result = run_installer(host, "--answers", str(answers_file(host)))
    assert result.returncode == 0, result.stderr
    assert any("probe --serial" in c and "--list profile" in c for c in host.inside())
    plan = host.script("--config $dir/profile.toml")  # the answers, not the configuration
    assert "config render --answers $dir/answers --output $dir/profile.toml" in plan
    assert "probe --serial " in plan
    assert "--state-dir /var/lib/meshcore-home-gateway" in plan
    assert plan.endswith("--list profile")
    assert "meshcore-home-gateway: the plan (set):\n    manual_add: false -> true\n" in (
        result.stderr
    )
    assert host.config().radio.profile.name is None  # as found


def test_the_radio_gets_the_name_of_the_answers(host: Host) -> None:
    answers = answers_file(host, None)
    answers.write_text(answers.read_text() + "radio.profile.name=Mesh gateway\n")
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert host.config().radio.profile.name == "Mesh gateway"


def test_a_name_too_long_for_the_radio_is_refused(host: Host) -> None:
    answers = answers_file(host, None)
    answers.write_text(answers.read_text() + "radio.profile.name=" + "ä" * 16 + "\n")
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode != 0
    assert "radio.profile.name: 1 to 31 bytes" in result.stderr


def test_a_version_without_the_profile_skips_the_step(host: Host) -> None:
    result = run_installer(
        host, "--answers", str(answers_file(host)), env={"PROBE_NO_PROFILE": "1"}
    )
    assert result.returncode == 0, result.stderr
    assert "does not manage the radio's settings; skipped" in result.stderr


def test_the_plan_is_shown_in_a_dialog(host: Host) -> None:
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "pw-secret",
        "yes",
        "0|1|2",
        ALICE,
        "",
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    boxes = [c for c in host.calls("whiptail") if "--msgbox" in c]
    assert any("the plan (set):" in " ".join(c) for c in boxes)


def test_the_plan_is_logged_and_shown_line_by_line(host: Host) -> None:
    """The program's texts of the plan (ADR 0036): the log's lines in the log (indented), the
    box's in the box, each ending in a line break."""
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "pw",
        "yes",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    plan = "the plan (set):\n  manual_add: false -> true\n"
    assert "meshcore-home-gateway: " + plan.replace("\n  ", "\n    ") in result.stderr
    boxes = [c for c in host.calls("whiptail") if any("the plan (set)" in a for a in c)]
    assert [box[-3] for box in boxes] == [plan]
    assert boxes[0][-2:] == ["24", "78"]


def program_plan(profile: dict[str, Any], language: str) -> str:
    """What the program's `probe --list profile` prints for a radio named Radio whose plan is
    `profile` (changes, contacts and manage, as `probe --json` names them), in `language`, as
    PROBE_PLAN takes it (printf %b)."""
    report = {
        "name": "Radio",
        "profile": {"firmware_tested": True, "writes": True, "old_advert_positions": {}, **profile},
    }
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed), cli_common._speaking(i18n.translator(language)):
        cli_probe._print_profile_lines(report)
    text = printed.getvalue()
    return text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")


def plan_dialog(host: Host, language: str) -> list[str]:
    """The answers of a default setup in `language` up to the plan's box, and its Ok."""
    dialog = ["default", str(host.serial), "broker.example.org", "no", "bridge", "pw", "yes", "1"]
    return [*(["de"] if language == "de" else []), *dialog, "", ""]


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("manage", ["auto", "observe"])
def test_the_installer_shows_the_programs_plan(
    tmp_path: Path, english_only: Path, language: str, manage: str
) -> None:
    """ADR 0036: the plan's texts are the program's, the log's in English and the box's in the
    dialogs' language, which the program gets through LANGUAGE. The installer logs the one and
    shows the other as the program wrote them, here at the worst case of tests/dialog_texts.py
    with a radio's name that whiptail would turn into line breaks and 201 contacts: the box
    holds its text, which names no contact and no part of the names, and the log lists each
    contact (#190)."""
    host = install_stubs(tmp_path)  # the script with its languages, its packs next to it
    if language == "en":
        host = dataclasses.replace(host, installer=english_only)
    program = i18n.translator(language)
    changes = dialog_texts.worst_changes(program, "reported")
    changes["name"] = {
        "live": dialog_texts.PLAN_HIDDEN_NAMES[0],
        "profile": dialog_texts.PLAN_HIDDEN_NAMES[1],
        "action": "reported",
    }
    contacts = {
        f"{n:064x}": {"name": f"Nachbarin Mühlenhöhe {n:03d}", "action": ("missing", "add")[n % 2]}
        for n in range(201)
    }
    profile = {"manage": manage, "changes": changes, "contacts": contacts}
    plan = program_plan(profile, language)
    result = run_installer(host, dialog=plan_dialog(host, language), env={"PROBE_PLAN": plan})
    assert result.returncode == 0, result.stderr
    (box,) = [c for c in host.calls("whiptail") if any("duty_cycle_percent" in a for a in c)]
    assert "--scrolltext" not in box
    assert box[-2:] == ["24", "78"]
    text = box[-3]
    assert text == dialog_texts.plan_box(program, profile)
    assert len(dialog_texts.PLAN_BOX.layout(text)) <= dialog_texts.PLAN_BOX.lines
    assert "\\" not in text  # no part of the names, nothing whiptail turns into a line break
    assert not [contact["name"] for contact in contacts.values() if contact["name"] in text]
    with cli_common._speaking(i18n.ENGLISH):
        logged = cli_probe.plan_texts(profile, box=False)
    assert "meshcore-home-gateway: " + "\n  ".join(logged) + "\n" in result.stderr
    assert f"  name: {_json_text(dialog_texts.PLAN_HIDDEN_NAMES[0])} -> " in result.stderr
    for key, contact in contacts.items():
        assert f"  contact {key[:12]} {contact['name']}: " in result.stderr


def test_a_version_without_the_plans_texts_shows_its_lines(host: Host) -> None:
    """A program before the plan's texts (2.3.0a3 and older, reached through --release or
    --reconfigure) prints only the plan's facts: the installer logs them as they are and shows
    no box."""
    plan = (
        "name\\tGateway\\ntested\\tyes\\nwrites\\tyes\\n"
        "change\\tmanual_add\\tfalse\\ttrue\\tset\\n"
        f"contact\\t{ALICE}\\tfavourite\\tAlice Example\\n"
    )
    dialog = plan_dialog(host, "en")
    result = run_installer(host, dialog=dialog, env={"PROBE_PLAN": plan})
    assert result.returncode == 0, result.stderr
    logged = (
        "meshcore-home-gateway: meshcore-home-gateway in container 105 plans for the radio:\n"
        "  change manual_add false true set\n"
        f"  contact {ALICE} favourite Alice Example\n"
    )
    assert logged in result.stderr
    assert not [c for c in host.calls("whiptail") if any("manual_add" in a for a in c)]


def test_the_menus_show_their_items_and_shorten_a_long_device_name(host: Host) -> None:
    """A menu shows its items without their tags (--notags), which are the answers' values: the
    setup's items start with the names the docs and the answers file give them. A device's name
    longer than 72 columns, as a CP2102N's with its serial number, keeps its start and its end,
    since whiptail would run it over the box's border (#190)."""
    long = "usb-Example_Vendor_USB_to_UART_Bridge_Controller_" + "0123456789abcdef" * 2
    long += "-if00-port0"
    (host.serial.parent / long).write_text("", encoding="utf-8")
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "pw",
        "yes",
        "1",
        "",
        "",
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    menus = [c for c in host.calls("whiptail") if "--menu" in c]
    assert len(menus) == 2  # the setup and the radio
    assert all("--notags" in menu for menu in menus)
    setup = menus[0]
    start = setup.index("--menu") + 6
    assert dict(zip(setup[start::2], setup[start + 1 :: 2], strict=True)) == {  # docs' names
        "default": "default (recommended): asks only for the radio, broker and targets",
        "advanced": "advanced (all settings): container, network, topics, Home Assistant",
    }
    radio = menus[1]
    start = radio.index("--menu") + 6  # --menu -- TEXT HEIGHT WIDTH LIST-HEIGHT
    rows = dict(zip(radio[start::2], radio[start + 1 :: 2], strict=True))
    assert rows[str(host.serial)] == host.serial.name
    assert rows[str(host.serial.parent / long)] == f"{long[:34]}...{long[-35:]}"
    assert rows["tcp"] == "radio with WiFi firmware (TCP, no authentication)"


@pytest.mark.parametrize("starts", [("1a2b3c4d", "5e6f7a8b"), ("1a2b3c4d", "5e6f7a8b", "9c0d1e2f")])
def test_devices_whose_names_differ_in_the_middle_show_their_ends(
    host: Host, starts: tuple[str, ...]
) -> None:
    """ask_radio keeps a long name's start and end; names that differ only between them, as
    those of CP2102N whose serial numbers differ in their first digits, would make equal rows:
    each of them shows more of its end, where the serial numbers differ, so every row shows
    the digits that tell it from the others; another long name keeps its start (#190)."""
    names = [
        f"usb-Silicon_Labs_CP2102N_USB_to_UART_Bridge_Controller_{start}9c2bec11a1c3e2a6a8b1c2d3"
        "-if00-port0"
        for start in starts
    ]
    other = "usb-Example_Vendor_USB_to_UART_Bridge_Controller_" + "0123456789abcdef" * 2
    for name in [*names, other]:
        (host.serial.parent / name).write_text("", encoding="utf-8")
    dialog = ["default", str(host.serial), "broker.example.org", "no", "bridge", "pw", "yes", "1"]
    result = run_installer(host, dialog=[*dialog, "", ""])
    assert result.returncode == 0, result.stderr
    radio = [c for c in host.calls("whiptail") if "--menu" in c][1]
    start = radio.index("--menu") + 6
    rows = dict(zip(radio[start::2], radio[start + 1 :: 2], strict=True))
    shown = [rows[str(host.serial.parent / name)] for name in names]
    assert shown == [f"...{name[-69:]}" for name in names]
    assert all(digits in row for digits, row in zip(starts, shown, strict=True))
    assert rows[str(host.serial.parent / other)] == f"{other[:34]}...{other[-35:]}"
    assert len(set(rows.values())) == len(rows) == len(names) + 3  # the other, ours and TCP
    assert {len(row) for row in shown} == {72}


def test_a_name_the_radio_cut_too_long_is_kept_as_found(host: Host) -> None:
    """A name cut by the firmware inside a character decodes longer than 31 bytes: it is not
    managed, so it is not checked, and nothing loops."""
    cut = "name\\t" + "x" * 30 + "\\ufffd" + "\\ntested\\tyes\\n"
    result = run_installer(host, "--answers", str(answers_file(host)), env={"PROBE_PROFILE": cut})
    assert result.returncode == 0, result.stderr
    assert host.config().radio.profile.name is None
    dialog = [
        "default",
        str(host.serial),
        "broker.example.org",
        "no",
        "bridge",
        "pw-secret",
        "yes",
        "0|1|2",
        ALICE,
        "",
    ]
    second = host.root.parent / "second"
    second.mkdir()
    other = dataclasses.replace(install_stubs(second), installer=host.installer)
    result = run_installer(other, dialog=dialog, env={"PROBE_PROFILE": cut})
    assert result.returncode == 0, result.stderr


def test_the_plan_names_the_new_name_and_follows_the_mode(host: Host) -> None:
    answers = answers_file(host, None)
    answers.write_text(
        answers.read_text() + "radio.profile.name=Gateway\nradio.profile.manage=observe\n"
    )
    result = run_installer(host, "--answers", str(answers))
    assert result.returncode == 0, result.stderr
    assert "meshcore-home-gateway: the plan (reported):\n" in result.stderr
    assert '    name: "MeshCore-ab12" -> "Gateway"\n' in result.stderr


def test_always_writes_to_untested_firmware(host: Host) -> None:
    untested = "name\\tGateway\\ntested\\tno\\n"
    answers = answers_file(host, None)
    answers.write_text(answers.read_text() + "radio.profile.manage=always\n")
    result = run_installer(host, "--answers", str(answers), env={"PROBE_PROFILE": untested})
    assert result.returncode == 0, result.stderr
    assert "meshcore-home-gateway: the plan (set):\n" in result.stderr


def test_a_radio_with_the_profile_needs_no_plan(host: Host) -> None:
    result = run_installer(
        host,
        "--answers",
        str(answers_file(host)),
        env={"PROBE_PLAN": "name\\tGateway\\ntested\\tyes\\n"},
    )
    assert result.returncode == 0, result.stderr
    assert "the radio already has the managed profile" in result.stderr


def test_a_name_too_long_is_asked_again_in_the_dialog(host: Host) -> None:
    dialog = [
        "advanced",
        "106",
        "meshcore-home-gateway",
        "local-lvm",
        "4",
        "512",
        "vmbr1",
        "192.0.2.20/24",
        "192.0.2.1",
        "local",
        str(host.serial),
        "broker.example.org",
        "no",
        "1883",
        "bridge",
        "pw",
        "meshcore",
        "gw1",
        "yes",
        "Mesh radio",
        "yes",
        "yes",
        "0|1",
        ALICE,
        ALICE,
        "status,arm",
        "yes",  # commands without TLS: accepted (SEC-004)
        "x" * 32,
        "Mesh gateway",  # 32 bytes, then one that fits
    ]
    result = run_installer(host, dialog=dialog)
    assert result.returncode == 0, result.stderr
    assert host.config().radio.profile.name == "Mesh gateway"
    names = [c for c in host.dialogs() if any("Name of the radio" in a for a in c)]
    assert len(names) == 2
    assert names[1][-1] == "x" * 32  # the refused name, to correct


def test_a_radio_that_does_not_answer_stops_the_installation(host: Host) -> None:
    """Not taken for a version without the profile: the operator would not see the plan."""
    result = run_installer(
        host, "--answers", str(answers_file(host)), env={"PROBE_PROFILE_FAILS": "1"}
    )
    assert result.returncode != 0
    assert "cannot read the radio's settings" in result.stderr
    assert "does not manage the radio's settings" not in result.stderr
    assert not any("enable --now" in c for c in host.inside())
