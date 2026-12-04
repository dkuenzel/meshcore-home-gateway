"""The units of the daily update check (ADR 0039), which the program carries and `install switch`
installs beside the gateway's unit: so the zipapp's digest, which the installer checks, covers
them. The service runs `update check` as the gateway's user, in the gateway's sandbox and more:
without the devices (`PrivateDevices=`, so without the radio, though the user is in `dialout`)
and the configuration with the broker's password, writing only `update/` of the state directory,
and only while the gateway's runtime directory holds the file `update-check`, which the gateway
writes at its start while `[updates] check` is on, and systemd removes at its stop."""

from __future__ import annotations

from pathlib import Path
from typing import Final

CHECK_SERVICE: Final = "meshcore-home-gateway-update-check.service"
CHECK_TIMER: Final = "meshcore-home-gateway-update-check.timer"
DIRECTORY: Final = "update"  # in the state directory: what the check found
MARKER: Final = "update-check"  # in the gateway's runtime directory: the check may run
_STATE = "/var/lib/meshcore-home-gateway"
_RUNTIME = "/run/meshcore-home-gateway"  # the gateway's RuntimeDirectory=

_SERVICE = f"""\
# The daily check for a new version (ADR 0039); installed by `install switch`
[Unit]
Description=meshcore-home-gateway daily check for a new version
Documentation=https://github.com/dkuenzel/meshcore-home-gateway/blob/main/docs/configuration.md
After=network-online.target
Wants=network-online.target
ConditionPathExists={_RUNTIME}/{MARKER}

[Service]
Type=oneshot
ExecStart=/usr/local/bin/meshcore-home-gateway update check --state-dir {_STATE}
User=meshcore-home-gateway
Group=meshcore-home-gateway
UMask=0077
MemoryMax=64M
# a oneshot unit's run is its start, which only this bounds (RuntimeMaxSec= is ignored for it)
TimeoutStartSec=120
InaccessiblePaths=/etc/meshcore-home-gateway
ReadWritePaths={_STATE}/update
PrivateDevices=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
ProcSubset=pid
RestrictAddressFamilies=AF_INET AF_INET6
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged @resources @obsolete
"""

_TIMER = """\
# The daily check for a new version (ADR 0039); installed by `install switch`
[Unit]
Description=meshcore-home-gateway daily check for a new version

[Timer]
OnCalendar=daily
RandomizedDelaySec=12h
Persistent=true

[Install]
WantedBy=timers.target
"""

CHECK_UNITS: Final = {CHECK_SERVICE: _SERVICE, CHECK_TIMER: _TIMER}


def mark(state_dir: Path, runtime_dir: Path, *, check: bool) -> None:
    """The service calls this at its start. While `[updates] check` is on: the file
    `update-check` in its runtime directory, whose presence alone lets the check's unit run, and
    `update/` in the state directory, which the unit writes to. While it is off nothing: systemd
    makes the runtime directory empty at the start and removes it at the stop (ADR 0039)."""
    if check:
        (state_dir / DIRECTORY).mkdir(mode=0o700, exist_ok=True)
        (runtime_dir / MARKER).touch(mode=0o600, exist_ok=True)
