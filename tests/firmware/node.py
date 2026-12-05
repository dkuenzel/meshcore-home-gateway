"""A firmware node as a process on the simulated air (board/runtime.cpp has its environment).

Each node has a directory of its own: `flash/` (its file system), `serial` (a symlink to its
pseudo terminal, the USB serial port) and `node.log` (its packet log, debug output and, for the
repeater, its command line's replies). Control lines on its standard input steer the board:
`gps <lat> <lon> [<alt>]`, `gps nofix`, `gps detach`, `batt <mV>`, `temp <C>`, `reboot`,
`advert` presses a companion's Advert button, and `hold` keeps its loop between two passes until
`go` (`held()`). The end of its input stops it, so no node outlives the test that started it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

READY = "setup done"  # board/runtime.cpp, after the firmware's setup()
# board/runtime.cpp, between two passes of the loop: the control line `hold`, the loop waits, the
# control line `go`, the loop goes on
HOLD, HELD, GO, GOES_ON = "control: hold\n", "loop held\n", "control: go\n", "loop goes on\n"
RECEIVED = ": RX, "  # the packet log's line of a packet the radio took (src/Dispatcher.cpp)
START_S = 10.0
HOLD_S = 5.0
STOP_S = 5.0


class NodeError(Exception):
    pass


def received_line(packet: bytes) -> str:
    """The start of the packet log's line for this packet once the radio took it
    (src/Dispatcher.cpp:221-223): its length and payload type."""
    return f"{RECEIVED}len={len(packet)} (type={(packet[0] >> 2) & 0x0F},"


@dataclass
class Node:
    name: str
    node_id: int  # on the air
    directory: Path
    process: subprocess.Popen[bytes]

    @property
    def serial(self) -> Path:
        return self.directory / "serial"

    @property
    def log(self) -> Path:
        return self.directory / "node.log"

    def log_text(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def control(self, line: str) -> None:
        if self.process.stdin is None or self.process.poll() is not None:
            raise NodeError(f"{self.name} is not running")
        self.process.stdin.write(line.encode() + b"\n")
        self.process.stdin.flush()

    def wait_ready(self, timeout: float = START_S, *, starts: int = 1) -> None:
        """Until the firmware's setup() is done (the `starts`th time) and the serial port is
        there. A node without GPS takes about 5 s: the firmware looks that long for one."""
        deadline = time.monotonic() + timeout
        while self.process.poll() is None and time.monotonic() < deadline:
            if self.serial.is_symlink() and self.log_text().count(READY) >= starts:
                return
            time.sleep(0.02)
        self.stop()
        tail = "\n".join(self.log_text().splitlines()[-20:])
        raise NodeError(f"{self.name} did not start, exit {self.process.returncode}:\n{tail}")

    @contextlib.asynccontextmanager
    async def held(self) -> AsyncIterator[None]:
        """The node's loop held between two passes for the block (`hold`, then `go`): a packet
        that reaches its radio and a command that reaches its serial port meanwhile both wait for
        the same next pass. The block starts once the node logged that its loop waits;
        `received_after_hold()` then shows that it took no packet meanwhile."""
        holds = self.log_text().count(HELD)
        self.control("hold")
        deadline = time.monotonic() + HOLD_S
        while self.log_text().count(HELD) == holds:
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise NodeError(f"{self.name} did not hold its loop within {HOLD_S:g} s")
            await asyncio.sleep(0.005)
        try:
            yield
        finally:
            self.control("go")

    def received_after_hold(self) -> list[str]:
        """The packet log's lines of the packets the node took after its latest hold, in order.
        They count only if the hold held: from `hold` on, the log shows that the loop waited,
        then `go`, then that the loop went on, with no packet taken in between. Otherwise this
        raises."""
        text = self.log_text()
        marks = [text.rfind(HOLD)]
        for mark in (HELD, GO, GOES_ON):
            marks.append(text.find(mark, marks[-1]) if marks[-1] >= 0 else -1)
        if min(marks) < 0:
            raise NodeError(f"{self.name}'s log shows no hold from `hold` to `go`")
        if RECEIVED in text[marks[0] : marks[-1]]:
            raise NodeError(f"{self.name} took a packet while its loop was held")
        return [line for line in text[marks[-1] :].splitlines() if RECEIVED in line]

    def reboot(self) -> None:
        """Restart the firmware on the same flash and serial port, and wait for its setup()."""
        starts = self.log_text().count(READY)
        self.control("reboot")
        self.wait_ready(starts=starts + 1)

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(STOP_S)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(STOP_S)
        if self.process.stdin is not None:
            self.process.stdin.close()


def start_node(
    binary: Path,
    directory: Path,
    *,
    name: str,
    node_id: int,
    air_port: int,
    seed: int | None = None,
    gps: str | None = None,
) -> Node:
    """Start the firmware; `Node.wait_ready()` waits for its setup() to finish.

    `seed` gives the node the same keys at every start; `gps` is `"lat,lon,alt"` or `"nofix"`
    (a GPS module without a fix); without it the board has no GPS.
    """
    directory.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "SIM_NAME": name,
        "SIM_NODE_ID": str(node_id),
        "SIM_AIR_PORT": str(air_port),
        "SIM_FS_DIR": str(directory / "flash"),
        "SIM_PTY_LINK": str(directory / "serial"),
    }
    if seed is not None:
        env["SIM_SEED"] = str(seed)
    if gps is not None:
        env["SIM_GPS"] = gps
    with (directory / "node.log").open("ab") as log:
        process = subprocess.Popen(  # noqa: S603 - the firmware built from the pinned sources
            [str(binary)],
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=directory,
        )
    return Node(name, node_id, directory, process)
