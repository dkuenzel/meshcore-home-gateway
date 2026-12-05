"""The findings the service publishes (ADR 0040): the retained `findings` document of codes,
which every front end words in its own language. The configuration's findings are found at the
start, the host's at the start and then hourly (in a thread: apt-config may take seconds) with
the daily update check's, the radio's with each state document, an update that waits for a
restart while it waits, and a new radio key while Enrolling says it lasts (ADR 0038)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from meshcore_home_gateway import findings, update_notice
from meshcore_home_gateway.config import Config
from meshcore_home_gateway.findings import Finding
from meshcore_home_gateway.views import iso

log = logging.getLogger(__name__)

HOST_INTERVAL_S: Final = 3600.0
MAX_FINDINGS: Final = 32
MAX_BYTES: Final = 15 * 1024


class FindingsBoard:
    """What is found now, each with since when this run found it; `publish` gets the document
    whenever it may have changed (the observer publishes only a changed one)."""

    def __init__(
        self,
        config: Config,
        publish: Callable[[dict[str, Any]], None],
        *,
        state_dir: Path | None,
        wall_clock: Callable[[], float] = time.time,
        host: Callable[[Path], list[Finding]] = findings.host,
    ) -> None:
        self._publish, self._state_dir, self._wall, self._check_host = (
            publish,
            state_dir,
            wall_clock,
            host,
        )
        self._update_check, self._started = config.updates.check, wall_clock()
        self._parts: dict[str, list[Finding]] = {
            "configuration": findings.configuration(config),
            "host": [],
            "update_check": [],
            "radio": [],
            "restart": [],
            "link": [],
            "enrolling": [],
        }
        self._replugged = self._download_mode = False
        self._since: dict[tuple[str, str], float] = {}
        self._checked_at = self._started

    def radio(self, state: Mapping[str, Any], manage_reason: str | None) -> None:
        """The state document just published, and why contact requests are refused."""
        self._set("radio", findings.radio(state, {"manage_reason": manage_reason}))

    def radio_connected(self) -> None:
        """The radio answered: whatever kept it away is over."""
        self._replugged = self._download_mode = False
        self._link()

    def radio_failed(self, *, replugged: bool) -> None:
        """A connect failed; `replugged`: its device was plugged in again under another number."""
        self._replugged = replugged
        self._link()

    def radio_in_download_mode(self) -> None:
        """A session saw the radio restart into its download mode: until it answers again."""
        self._download_mode = True
        self._link()

    def _link(self) -> None:
        self._set(
            "link", findings.link(replugged=self._replugged, download_mode=self._download_mode)
        )

    def radio_key(self, changed: str | None) -> None:
        """Enrolling (ADR 0038): the radio's new key, its first 12 digits, while the finding
        lasts; None once it ended."""
        self._set("enrolling", findings.radio_key(changed))

    def restart_waiting(self, replaced: Sequence[str]) -> None:
        """An update replaced what the service loaded; it restarts once nothing is on its way."""
        self._set("restart", findings.restart(replaced))

    async def run(self) -> None:
        """The host's findings at the start and then hourly."""
        if self._state_dir is None:
            return
        while True:
            await self.hourly()
            await asyncio.sleep(HOST_INTERVAL_S)

    async def hourly(self) -> None:
        """The host's findings, and while `[updates] check` is on, whether the daily update check
        succeeded in time (ADR 0039, amended)."""
        if self._state_dir is None:
            return
        try:
            found = await asyncio.to_thread(self._check_host, self._state_dir)
        except Exception:  # the next hour tries again
            log.exception("findings: the host's check failed")
        else:
            self._checked_at = self._wall()
            self._parts["host"] = found
        if self._update_check:
            succeeded_at, error = update_notice.read_checked(self._state_dir)
            self._parts["update_check"] = findings.update_check(
                None if succeeded_at is None else datetime.fromisoformat(succeeded_at).timestamp(),
                error,
                started=self._started,
                now=self._wall(),
            )
        self.publish()

    def _set(self, part: str, found: list[Finding]) -> None:
        self._parts[part] = found
        self.publish()

    def publish(self) -> None:
        self._publish(self.document())

    def document(self) -> dict[str, Any]:
        """The `findings` document: the problems first, at most 32 findings and 15 KiB."""
        now = self._wall()
        found = [f for part in self._parts.values() for f in part]
        found.sort(key=lambda f: f.level != findings.PROBLEM)  # stable: the order found
        # a finding is the same while its code and its names are: a number it measures may move
        keys = [
            (f.code, json.dumps({k: v for k, v in f.values.items() if isinstance(v, str)}))
            for f in found
        ]
        self._since = {key: self._since.get(key, now) for key in keys}
        entries = [
            {
                "code": f.code,
                "level": f.level,
                "where": f.where,
                "since": iso(self._since[key]),
                "values": dict(f.values),
            }
            for f, key in zip(found, keys, strict=True)
        ]
        document: dict[str, Any] = {
            "checked_at": iso(self._checked_at),
            "total": len(entries),
            "truncated": False,
            "findings": entries[:MAX_FINDINGS],
        }
        while document["findings"] and len(json.dumps(document).encode()) > MAX_BYTES:
            document["findings"].pop()
        document["truncated"] = len(document["findings"]) < len(entries)
        return document
