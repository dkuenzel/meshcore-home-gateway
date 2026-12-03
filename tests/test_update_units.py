"""The units of the daily update check (ADR 0039): a timer and a service in a sandbox at least
as tight as the gateway's, without the radio and without the configuration; and the file by which
the service says whether the check runs."""

from __future__ import annotations

import re
from pathlib import Path

from meshcore_home_gateway import units

ROOT = Path(__file__).resolve().parent.parent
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
        "RuntimeMaxSec=120",
        "Type=oneshot",
        (
            "ExecStart=/usr/local/bin/meshcore-home-gateway update check "
            "--state-dir /var/lib/meshcore-home-gateway"
        ),
    } <= set(lines)
    assert not any(line.startswith(("SupplementaryGroups", "StateDirectory")) for line in lines)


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


def test_only_the_check_reaches_into_the_internet() -> None:
    """#185: the service that faces the mesh gets no new reach; the check runs in its own unit."""
    package = ROOT / "src" / "meshcore_home_gateway"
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
    assert "meshcore_home_gateway.updates" not in (package / "wiring.py").read_text()
