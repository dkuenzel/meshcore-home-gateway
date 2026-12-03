"""A restart after an update replaced what the running service loaded (#185): Debian installs
Python, paho-mqtt and the libraries they load while the service runs, which goes on with the old
ones until it restarts."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import pytest

from meshcore_home_gateway import bridge as bridge_module
from meshcore_home_gateway.replaced import Replaced
from tests.bridge_harness import (
    fast_timers,  # noqa: F401 - autouse
    make_config,
    running,
)
from tests.radio_emulator import EmulatedRadio

MAPS = """\
55d0c0a00000-55d0c0a2f000 r--p 00000000 08:01 1234 /usr/bin/python3.13
7f1c2a000000-7f1c2a021000 r--p 00000000 08:01 5678 /usr/lib/x86_64-linux-gnu/libssl.so.3 (deleted)
7f1c2a021000-7f1c2a0a0000 r-xp 00021000 08:01 5678 /usr/lib/x86_64-linux-gnu/libssl.so.3 (deleted)
7f1c2b000000-7f1c2b001000 rw-s 00000000 00:01 9 /memfd:libffi (deleted)
7f1c2c000000-7f1c2c001000 rw-p 00000000 00:00 0 [heap]
"""


def replace_file(path: Path, text: str) -> None:
    """As dpkg installs a file: written beside it and renamed over it, a new inode."""
    new = path.with_name(path.name + ".dpkg-new")
    new.write_text(text)
    os.replace(new, path)


def test_a_file_replaced_or_removed_since_the_start_is_found(tmp_path: Path) -> None:
    python, paho, kept = tmp_path / "python3.13", tmp_path / "client.py", tmp_path / "os.py"
    for path in (python, paho, kept):
        path.write_text("old")
    replaced = Replaced([python, paho, kept], maps=tmp_path / "no-maps")
    assert replaced.check() == []
    replace_file(python, "new")
    paho.unlink()
    assert replaced.check() == [str(paho), str(python)]


def test_a_library_replaced_under_the_process_is_found_in_its_maps(tmp_path: Path) -> None:
    """As needrestart: a mapped file the update deleted; not memory that never was a file."""
    maps = tmp_path / "maps"
    maps.write_text(MAPS)
    assert Replaced([], maps=maps).check() == ["/usr/lib/x86_64-linux-gnu/libssl.so.3"]


def test_the_running_service_watches_python_and_paho() -> None:
    watched = {path.name for path in Replaced.running().files}
    assert {"client.py", "os.py"} <= watched
    assert len(watched) == 3


class Found(Replaced):
    def __init__(self) -> None:
        super().__init__([])
        self.found: list[str] = []

    def check(self) -> list[str]:
        return self.found


def test_the_gateway_restarts_itself_once_no_message_is_on_its_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """At a quiet moment, as for the radio's clock: no message queued or being delivered. The
    stop keeps what a stop keeps, and the exit status asks systemd for the restart."""
    monkeypatch.setattr(bridge_module, "STATUS_INTERVAL_S", 0.05)
    caplog.set_level(logging.INFO, logger=bridge_module.log.name)
    found = Found()

    async def main() -> None:
        async with running(make_config(), EmulatedRadio(), tmp_path, replaced=found) as (
            bridge,
            _,
            notes,
        ):
            bridge.outbox.activity.delivering(True)
            found.found = ["/usr/bin/python3.13"]
            await asyncio.sleep(0.3)
            assert "STOPPING=1" not in notes
            bridge.outbox.activity.delivering(False)
            for _ in range(100):
                if "STOPPING=1" in notes:
                    break
                await asyncio.sleep(0.02)
            assert "STOPPING=1" in notes
            assert bridge.exit_status == bridge_module.EX_TEMPFAIL

    asyncio.run(main())
    logged = [r.getMessage() for r in caplog.records if "replaced" in r.getMessage()]
    found_it = "an update replaced /usr/bin/python3.13: the gateway restarts once no message is "
    assert logged == [
        found_it + "queued or being delivered",
        "an update replaced /usr/bin/python3.13: the gateway restarts now to use it",
    ]
