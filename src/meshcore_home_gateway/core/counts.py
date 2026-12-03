"""The gateway's activity counters (#170): monotonic, kept across restarts in the state file, and
published as the `counts` document, which Home Assistant reads as `total_increasing` sensors
whose long-term statistics give the counts per day."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Literal

Counter = Literal[
    "received_direct",
    "received_channel",
    "sent_direct",
    "sent_channel",
    "commands",
    "commands_refused",
    "adverts",
    "telemetry_answers",
]
# in the order of the document and of Home Assistant's sensors
COUNTERS: Final[tuple[Counter, ...]] = (
    "received_direct",  # direct messages received and published
    "received_channel",  # channel messages received and published
    "sent_direct",  # direct messages whose first attempt the radio sent
    "sent_channel",  # channel messages the radio sent
    "commands",  # commands accepted (a `command` event)
    "commands_refused",  # commands refused (one of `refused_commands`)
    "adverts",  # adverts the radio reported, of contacts and of other nodes
    "telemetry_answers",  # telemetry answers taken
)


class Counts:
    """The counters and since when they count (the gateway's clock): the first start with them,
    or the first after the state file lost them."""

    def __init__(self, since: float, values: Mapping[str, object] | None = None) -> None:
        self.since = since
        self.values: dict[Counter, int] = dict.fromkeys(COUNTERS, 0)
        for name in COUNTERS:
            value = (values or {}).get(name)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                self.values[name] = value

    def add(self, name: Counter) -> None:
        self.values[name] += 1
