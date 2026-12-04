"""The table *Recommended values and changed defaults* of docs/configuration.md, from the settings
registry (ADR 0036). `python3 tools/recommendations.py` writes it between its markers;
tests/test_settings.py fails while it differs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from meshcore_home_gateway.core import settings  # noqa: E402
from meshcore_home_gateway.core.settings import SAME, Effect  # noqa: E402

DOC = ROOT / "docs" / "configuration.md"
START = "<!-- recommendations: tools/recommendations.py -->\n"
END = "<!-- end of the recommendations -->\n"


NONE = "\u2013"  # the docs' en dash for no value
DERIVED = "derived"  # unset, a key the gateway decides (the burst, #181)


def _written(value: object, key: settings.Key) -> str:
    """A value as the file writes it; unset, a key the gateway decides says so."""
    if value is None:
        return DERIVED if key.how is settings.How.GATEWAY else NONE
    return f"`{json.dumps(value)}`"


def _history(key: settings.Key) -> str:
    """The defaults the key has had, with the effect of each change; a dash if it never changed."""
    first = key.defaults[0]
    if len(key.defaults) == 1 and first.before is SAME:
        return NONE
    parts = [] if first.before is SAME else [f"{_written(first.before, key)} before {first.since}"]
    for i, entry in enumerate(key.defaults):
        changed = i > 0 or first.before is not SAME
        effect = f", {entry.effect}" if changed and entry.effect is not Effect.NEUTRAL else ""
        parts.append(f"{_written(entry.value, key)} ({entry.since}{effect})")
    return ", ".join(parts)


def table() -> str:
    """The table's Markdown, one row per key that recommends a value or whose default changed,
    with who changes the key (`How`)."""
    lines = [
        "| Key | Default | Changed by | History of the default | Recommended | Why |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for key in settings.REGISTRY:
        history = _history(key)
        if key.recommended is None and history == NONE:
            continue
        recommended = why = NONE
        if key.recommended is not None:
            r = key.recommended
            recommended = f"{_written(r.value, key)} since {r.since} ({r.concern})"
            why = r.reason.msgid
        default = _written(key.default, key)
        row = (f"`{key.written}`", default, str(key.how), history, recommended, why)
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines) + "\n"


def written(text: str) -> str:
    """The document with the table between its markers."""
    before, _, rest = text.partition(START)
    return before + START + table() + END + rest.partition(END)[2]


def main() -> int:
    text = DOC.read_text(encoding="utf-8")
    if START not in text or END not in text:
        print(f"{DOC}: no markers {START.strip()} ... {END.strip()}", file=sys.stderr)
        return 1
    DOC.write_text(written(text), encoding="utf-8")
    print(f"{DOC.name}: recommendations written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
