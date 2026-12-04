"""The units of the daily update check (ADR 0039): a timer and a service in a sandbox at least
as tight as the gateway's, without the radio and without the configuration; and the file by which
the service says whether the check runs."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

from meshcore_home_gateway import units

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "meshcore_home_gateway"
GATEWAY = (ROOT / "deploy" / "systemd" / "meshcore-home-gateway.service").read_text(
    encoding="utf-8"
)
HARDENING = re.compile(
    r"^(NoNewPrivileges|CapabilityBoundingSet|AmbientCapabilities|Protect\w+|PrivateTmp|"
    r"ProcSubset|Restrict(?!AddressFamilies)\w+|LockPersonality|MemoryDenyWriteExecute|"
    r"SystemCall\w+|UMask|User|Group)=.*$",
    re.MULTILINE,
)


def directives(text: str) -> list[str]:
    return [line for line in text.splitlines() if line and not line.startswith(("#", "["))]


def test_the_check_runs_in_the_gateways_sandbox_and_more() -> None:
    check = units.CHECK_UNITS[units.CHECK_SERVICE]
    lines = directives(check)
    assert {m.group(0) for m in HARDENING.finditer(GATEWAY)} <= set(lines)
    assert {
        "ConditionPathExists=/var/lib/meshcore-home-gateway/update/check",
        "InaccessiblePaths=/etc/meshcore-home-gateway",
        "ReadWritePaths=/var/lib/meshcore-home-gateway/update",
        "PrivateDevices=yes",
        "RestrictAddressFamilies=AF_INET AF_INET6",
        "MemoryMax=64M",
        "TimeoutStartSec=120",
        "Type=oneshot",
        (
            "ExecStart=/usr/local/bin/meshcore-home-gateway update check "
            "--state-dir /var/lib/meshcore-home-gateway"
        ),
    } <= set(lines)
    assert not any(line.startswith(("SupplementaryGroups", "StateDirectory")) for line in lines)


def test_the_check_is_bounded_in_time_as_a_oneshot_unit_is() -> None:
    """systemd ignores `RuntimeMaxSec=` for `Type=oneshot`, whose run is its start: its time is
    bounded by `TimeoutStartSec=`, which is off by default for such a unit
    (docs/platform-notes.md). `make unit-check` fails on the warning of `systemd-analyze verify`."""
    lines = directives(units.CHECK_UNITS[units.CHECK_SERVICE])
    assert "Type=oneshot" in lines
    assert "TimeoutStartSec=120" in lines
    assert not any(line.startswith("RuntimeMaxSec=") for line in lines)


def test_the_timer_runs_it_once_a_day_spread_over_twelve_hours() -> None:
    lines = directives(units.CHECK_UNITS[units.CHECK_TIMER])
    assert {
        "OnCalendar=daily",
        "RandomizedDelaySec=12h",
        "Persistent=true",
        "WantedBy=timers.target",
    } <= set(lines)


def test_the_service_marks_whether_the_check_runs(tmp_path: Path) -> None:
    marker = tmp_path / units.DIRECTORY / "check"
    units.mark(tmp_path, check=True)
    assert marker.is_file()
    assert (tmp_path / units.DIRECTORY).stat().st_mode & 0o777 == 0o700
    units.mark(tmp_path, check=True)  # again: no change
    assert marker.is_file()
    units.mark(tmp_path, check=False)
    assert not marker.exists()
    units.mark(tmp_path, check=False)
    assert not marker.exists()


def _imports(path: Path) -> set[str]:
    """The package's modules a module imports, at its top or inside a function."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found |= {f"{node.module}.{alias.name}" for alias in node.names}
    return {name for name in found if name.startswith(PACKAGE + ".")}


def _module_path(name: str) -> Path | None:
    base = ROOT / "src" / Path(*name.split("."))
    for path in (base.with_suffix(".py"), base / "__init__.py"):
        if path.is_file():
            return path
    return None


def test_only_the_check_reaches_into_the_internet() -> None:
    """#185: the service that faces the mesh gets no new reach; the check runs in its own unit,
    and nothing the service runs imports the module that fetches (ADR 0039)."""
    package = ROOT / "src" / PACKAGE
    fetching = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if re.search(
            r"^\s*(?:import|from) (?:urllib\.request|urllib\.error|http\.client)",
            path.read_text(),
            re.MULTILINE,
        )
    }
    assert fetching == {"updates.py"}
    reached, waiting = set(), [f"{PACKAGE}.wiring"]
    while waiting:
        name = waiting.pop()
        path = _module_path(name)
        if name in reached or path is None:
            continue
        reached.add(name)
        waiting += _imports(path)
    assert f"{PACKAGE}.update_notice" in reached  # the walk follows the service's imports
    assert f"{PACKAGE}.updates" not in reached


def test_the_services_entry_point_does_not_load_the_check() -> None:
    """The service starts as `meshcore-home-gateway run`, through the command line's module,
    which imports every command's module: in a fresh interpreter, that and the run path load
    nothing of the module that fetches (ADR 0039). urllib.request is no measure: paho-mqtt
    imports it."""
    code = (
        "import sys\n"
        "from meshcore_home_gateway import cli, wiring\n"
        "from meshcore_home_gateway.cli import run\n"
        "cli._parser().parse_args(['run'])\n"
        "print(sorted(m for m in sys.modules if m.startswith('meshcore_home_gateway.')))\n"
    )
    loaded = subprocess.run(  # noqa: S603 - this interpreter, a fixed program
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert f"'{PACKAGE}.wiring'" in loaded
    assert f"'{PACKAGE}.cli.update'" in loaded
    assert f"'{PACKAGE}.updates'" not in loaded
