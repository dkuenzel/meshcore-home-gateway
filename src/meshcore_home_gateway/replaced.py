"""What an update replaced under the running service (#185, design §13.1).

Debian's daily updates (unattended-upgrades) install new versions of Python, paho-mqtt and the
libraries they load, such as OpenSSL, while the service runs; it goes on with the old ones until
it restarts. Two signs, as needrestart reads them: a file the service started with that now has
another inode or is gone (dpkg installs a file by renaming a new one over it), and a library the
process mapped that the update deleted, which /proc/self/maps marks with "(deleted)". The bridge
checks at its status tick and restarts the service once no message is on its way.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from pathlib import Path

MAPS = Path("/proc/self/maps")
_DELETED = " (deleted)"


def _identity(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_dev, stat.st_ino


class Replaced:
    """The files watched, with their identity at the start, and the process's mapped files."""

    def __init__(self, files: Iterable[Path], *, maps: Path = MAPS) -> None:
        self.files = {path: _identity(path) for path in files}
        self._maps = maps

    @classmethod
    def running(cls) -> Replaced:
        """The interpreter, its standard library and paho-mqtt, as this process loaded them."""
        import paho.mqtt.client  # noqa: PLC0415 - loaded already, by the MQTT adapter

        return cls(
            [
                Path(os.path.realpath(sys.executable)),
                Path(os.__file__),
                Path(paho.mqtt.client.__file__),
            ]
        )

    def check(self) -> list[str]:
        """What was replaced since the start, sorted; empty when nothing was."""
        found = {str(path) for path, known in self.files.items() if _identity(path) != known}
        try:
            lines = self._maps.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:  # not Linux
            lines = []
        for line in lines:
            fields = line.split(maxsplit=5)  # address, perms, offset, dev, inode, path
            path = fields[5] if len(fields) == 6 else ""
            if path.startswith("/usr/") and path.endswith(_DELETED):
                found.add(path.removesuffix(_DELETED))
        return sorted(found)
