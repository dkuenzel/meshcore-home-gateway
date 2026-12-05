"""The guard of codes and texts (design §6.12, #273): a document or event publishes codes, and
each reader that words them gives every code a text from a shipped catalog: the dashboard's
mappings, the installer's review through `config review --list`, and `doctor`. The lists are
those the public-interface snapshot records of the MQTT documents and events, and those of the
program that it does not: the companion's state (ADR 0035), the review's codes and the burst's
source (ADR 0036). A list nobody declared here, a code without a text in a reader, and a branch
for a code the list no longer has fail. Codes built where they are published, with no list in
the snapshot or the program (the `reason` of the `delivery` and `contact` events), are not
checked until they get one."""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import get_args

import pytest

from meshcore_home_gateway import findings, i18n, outbox
from meshcore_home_gateway.catalog import read_po
from meshcore_home_gateway.cli import review as cli_review
from meshcore_home_gateway.cli.common import _speaking
from meshcore_home_gateway.config import parse_config
from meshcore_home_gateway.core import companion, settings
from meshcore_home_gateway.core.review import Item, Kind
from meshcore_home_gateway.core.settings import Concern, Effect
from meshcore_home_gateway.texts import Text
from tests.dashboard_rules import cards, msgids
from tests.test_findings import ANONYMOUS, _everything, apt_config
from tests.test_settings import TAKING

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = (ROOT / "src" / "meshcore_home_gateway" / "dashboard.yaml").read_text(encoding="utf-8")
SNAPSHOT = json.loads((ROOT / "tests" / "public_interface.json").read_text(encoding="utf-8"))
SHIPPED = sorted(language for language in i18n.LANGUAGES if language != "en")
DASHBOARD = "dashboard"  # the context of the dashboard's texts in the catalogs


def _translated(language: str) -> frozenset[str]:
    """The keys (context, EOT, msgid) of the entries a shipped catalog translates."""
    path = ROOT / "src" / "meshcore_home_gateway" / "locale" / f"{language}.po"
    _, entries = read_po(path.read_text(encoding="utf-8"), path.name)
    return frozenset(e.key for e in entries if any(e.msgstr) and "fuzzy" not in e.flags)


CATALOGS = {language: _translated(language) for language in SHIPPED}


@dataclass(frozen=True)
class Macro:
    """The branches of every copy of a dashboard macro, on its parameter or on `subject`."""

    name: str
    subject: str | None = None


@dataclass(frozen=True)
class Near:
    """The comparisons of `subject` in the dashboard's cards that hold `marker`."""

    marker: str
    subject: str


@dataclass(frozen=True)
class Worded:
    """How the dashboard words a list: its sources, the codes it leaves without words on
    purpose and the codes of its own it words beside them, each with why."""

    sources: tuple[Macro | Near, ...]
    silent: frozenset[str] = frozenset()
    extra: frozenset[str] = frozenset()
    why: str = ""


# the lists the snapshot does not record: the companion's state in the `contacts/<key>`
# document, the review's codes in the `config` document and the burst's source in `state`
PROGRAM: dict[str, tuple[str, ...]] = {
    "contacts/<key>:presence": companion.PRESENCES,
    "contacts/<key>:position_state": companion.POSITION_STATES,
    "contacts/<key>:motion": companion.MOTIONS,
    "config:review.open.kind": tuple(k.value for k in Kind if k is not Kind.CHANGES_NOW),
    "config:review.open.concern": tuple(c.value for c in Concern),
    "config:review.open.effect": tuple(e.value for e in Effect),
    "state:airtime_burst_source": outbox.BURST_SOURCES,
}
LISTS: dict[str, tuple[str, ...]] = {
    **{name: tuple(str(v) for v in values) for name, values in SNAPSHOT["mqtt"]["values"].items()},
    **PROGRAM,
}
AUTOMATIONS = "an automation reads it; the dashboard words what follows from it"
# Home Assistant's own states of an entity, which a macro may word beside the gateway's codes
HOME_ASSISTANT = frozenset({"", "unknown", "unavailable"})
SETTING_STATES = frozenset({"ok", "differs", "unmanaged", "unsupported", "disabled"})
# the dashboard's words for each list it shows
WORDED: dict[str, Worded] = {
    "advert:event_type": Worded((Near("event.@gw@_advert", "step"),)),
    "advert:reason": Worded((Macro("cause"),), extra=frozenset({"table_full"}), why="rule 2"),
    "contact:event_type": Worded((Macro("what"),)),
    "enrolling:advert_waiting": Worded((Macro("waits"),)),
    "contacts/<key>:telemetry_state": Worded((Macro("telemetry"),)),
    "contacts/<key>:type": Worded((Macro("node"),)),
    "delivery:event_type": Worded(
        (Macro("mark"), Near("event.@gw@_delivery", "step")),
        extra=frozenset({"suspect"}),
        why="a confirmation sooner than the way through the mesh allows (D-19)",
    ),
    "findings:findings.code": Worded(
        (Macro("finding", "c"),),
        silent=frozenset({"radio_clock_ahead", "radio_clock_behind", "radio_link_contested"})
        | {"disk_low"},
        why="the parts of Health above show them by the same bounds (ADR 0040, amended)",
    ),
    "findings:findings.where": Worded((Macro("where_to_fix"),)),
    "received:command.reason": Worded((Macro("why"),)),
    "refused_commands:commands.reason": Worded((Macro("why"),)),
    "setting:event_type": Worded(
        (Macro("status"),), extra=SETTING_STATES, why="the macro words a setting's status too"
    ),
    "settings:settings": Worded((Macro("setting"),)),
    "settings:settings.advert_location.live": Worded((Macro("advert"),)),
    "settings:settings.telemetry.live.*": Worded(
        (Macro("audience"),), silent=frozenset({"unknown"}), why="no value yet: m() shows it"
    ),
    "settings:status": Worded((Macro("profile"),)),
    "state:telemetry_reason": Worded((Macro("paused"),)),
    "telemetry:state": Worded(
        (Macro("telemetry"),),
        extra=frozenset(LISTS["contacts/<key>:telemetry_state"])
        - {"answering", "away"}
        - {"no_position"},
        why="the macro words every state of a contact; an event carries three",
    ),
    "contacts/<key>:presence": Worded(
        (Near("long_quiet", "r.presence"),),
        silent=frozenset({"heard"}),
        why="a companion heard shows when, as every row does",
    ),
    "state:airtime_burst_source": Worded(
        (Near("burst_source", "'burst_source') =="),),
        silent=frozenset({"configured"}),
        why="the row shows the burst that the file sets",
    ),
}
# the lists no reader words, each with why
UNWORDED: dict[str, str] = {
    "availability": "Home Assistant's availability of every entity; the cards say offline",
    "advert:source": AUTOMATIONS,
    "contact:request": AUTOMATIONS,
    "contacts/<key>:flags": "the radio's flags; Contacts words the ones that matter as problems",
    "findings:findings.level": "a finding's words say what to do; the level orders and colours",
    "node:event_type": "one type: the card of new nodes names each",
    "pending:messages.step": "the chat words the delivery events, of which the steps are two",
    "received:event_type": "the chats are channels and persons, each a page of its own",
    "received:text_type": AUTOMATIONS,
    "settings:mode": "the Settings row words [radio.profile] manage, which the file sets",
    "settings:settings.autoadd.live": "Settings lists the node types the radio adds by itself",
    "state:radio": "the radio's binary sensor: connected or not",
    "state:telemetry": "the Settings row words it as on, off, paused or not supported",
    "stats:errors": "the radio's counters: the Health part errors counts them",
    "telemetry:event_type": "two types: the card says answers again or stopped answering",
    "contacts/<key>:position_state": (
        "Home Assistant's tracker and the last known position show it (ADR 0035, amended)"
    ),
    "contacts/<key>:motion": "Home Assistant's tracker shows it (ADR 0035, amended)",
    "config:review.open.kind": "Settings shows open and kept recommendations alike",
    "config:review.open.concern": "Settings gives each recommendation its reason instead",
    "config:review.open.effect": "the review's marks on Settings, by card, below",
}


_BRANCH_END = re.compile(r"\{%-?\s*(?:elif|else|endif)\b")


def _compared(text: str, subject: str) -> dict[str, list[str]]:
    """Each code that `text` compares `subject` with (`== 'code'`, `in ['a', 'b']`), with the
    msgids of the branch that follows, up to the next `elif`, `else` or `endif`."""
    pattern = re.compile(
        rf"(?<![\w.']){re.escape(subject)}(?: == '(\w+)'| in \[([^\]]*)\])"
        if subject[-1].isalnum() or subject[-1] in "')"
        else rf"{re.escape(subject)} '(\w+)'()"
    )
    found: dict[str, list[str]] = {}
    for match in pattern.finditer(text):
        codes = [match.group(1)] if match.group(1) else re.findall(r"'(\w+)'", match.group(2))
        start = text.index("%}", match.end()) + 2
        end = _BRANCH_END.search(text, start)
        branch = text[start : end.start() if end else len(text)]
        for code in codes:
            found.setdefault(code, []).extend(msgids(branch))
    return found


def _copies(name: str) -> list[tuple[str, str]]:
    """Each copy of the dashboard macro `name`: its parameter and its body."""
    pattern = re.compile(
        rf"\{{%-?\s*macro {name}\((\w+)[^)]*\)\s*-?%\}}(.*?)\{{%-?\s*endmacro", re.DOTALL
    )
    return [(m.group(1), m.group(2)) for m in pattern.finditer(TEMPLATE)]


def _scopes(source: Macro | Near) -> Iterator[dict[str, list[str]]]:
    if isinstance(source, Macro):
        for parameter, body in _copies(source.name):
            yield _compared(body, source.subject or parameter)
    else:
        for card in cards(TEMPLATE):
            text = "\n".join(card.lines)
            if source.marker in text:
                yield _compared(text, source.subject)


def _worded(name: str, codes: tuple[str, ...]) -> dict[str, list[str]]:
    """What the dashboard words of a list: each code with the msgids of its branches. A macro
    with copies of different lists (the reasons of three cards) counts by the copies that word
    at least half of it."""
    found: dict[str, list[str]] = {}
    for source in WORDED[name].sources:
        scopes = [
            s
            for s in _scopes(source)
            if isinstance(source, Near) or len(set(s) & set(codes)) * 2 >= len(codes)
        ]
        assert scopes, (name, source)
        for scope in scopes:
            for code, texts in scope.items():
                if code not in HOME_ASSISTANT:
                    found.setdefault(code, []).extend(texts)
    return found


def test_every_published_list_is_declared_with_its_readers() -> None:
    """A list published by a new document or event, or a new list of the program, is declared
    here: with the dashboard's words or with why no reader words it."""
    assert set(WORDED).isdisjoint(UNWORDED)
    assert set(WORDED) | set(UNWORDED) == set(LISTS)


@pytest.mark.parametrize("name", sorted(WORDED))
def test_the_dashboard_words_every_code_of_a_list(name: str) -> None:
    """Every code of the list has a branch with a text in every shipped catalog, but the codes
    left without words on purpose; the branches word no code the list does not have."""
    codes, words = LISTS[name], WORDED[name]
    assert words.silent <= set(codes), name
    worded = _worded(name, codes)
    assert set(worded) == (set(codes) - words.silent) | words.extra, name
    for code, texts in worded.items():
        assert texts, (name, code)
        for language, catalog in CATALOGS.items():
            missing = [t for t in texts if f"{DASHBOARD}\x04{t}" not in catalog]
            assert not missing, (name, code, language, missing)


def _reviewed_keys(text: str) -> set[str]:
    return set(re.findall(r"reviewed\('([\w.]+)'\)", text))


def test_the_review_marks_on_settings_word_what_taking_each_card_s_keys_does() -> None:
    """ADR 0036: Settings marks an open recommendation with what taking it does, as the
    installer's dialog does; each card words every effect of its keys' recommendations but the
    neutral one, from the registry's effect table."""
    effects = {key: {effect for k, _, effect in TAKING if k == key} for key, _, _ in TAKING}
    checked = 0
    for card in cards(TEMPLATE):
        text = "\n".join(card.lines)
        keys = _reviewed_keys(text)
        copies = re.findall(r"\{%-?\s*macro reviewed\(key\)(.*?)endmacro", text, re.DOTALL)
        if not keys or not copies:
            continue
        expected = {e.value for key in keys for e in effects[key]} - {Effect.NEUTRAL.value}
        worded = _compared(copies[0], "o.get('effect')")
        assert expected <= set(worded) <= set(Effect) - {Effect.NEUTRAL}, (card.first, keys)
        assert all(worded.values()), card.first
        texts = [f"{DASHBOARD}\x04{t}" for found in worded.values() for t in found]
        assert not _in_catalogs(texts), card.first
        checked += 1
    assert checked == 4


def _items() -> Iterator[Item]:
    """An item of each kind and effect, as the review gives them."""
    key = settings.KEYS["contacts.heard_nodes"]
    for kind in Kind:
        for effect in Effect:
            yield Item(key, kind, "keys", "full", effect, "keys", "2.2.0")


@pytest.fixture
def looked_up(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The catalog keys that the code under test looks up, in order."""
    keys: list[str] = []
    lookup = i18n.Translator._lookup

    def recorded(
        translator: i18n.Translator, context: str | None, msgid: str, plural: str | None, n: int
    ) -> str:
        keys.append(msgid if context is None else f"{context}\x04{msgid}")
        return lookup(translator, context, msgid, plural, n)

    monkeypatch.setattr(i18n.Translator, "_lookup", recorded)
    return keys


def _in_catalogs(keys: list[str]) -> list[tuple[str, str]]:
    return [(lang, key) for lang, catalog in CATALOGS.items() for key in keys if key not in catalog]


def test_the_installer_s_review_words_every_kind_concern_and_effect(looked_up: list[str]) -> None:
    """`config review --list` words each kind by its labels and choices, each concern, and each
    effect but the neutral one (whose taking changes nothing to warn of), from the catalogs."""
    with _speaking(i18n.translator("en")):
        for concern in Concern:
            looked_up.clear()
            cli_review._concern(concern)
            assert looked_up, concern
            assert not _in_catalogs(looked_up), concern
        for item in _items():
            for words in (
                cli_review._marked(item).removeprefix(item.key.written),
                cli_review._effect_text(item, None),
            ):
                assert (words is None or not words) is (item.effect is Effect.NEUTRAL), item
            looked_up.clear()
            lines = [*cli_review.item_text(item, 1, 1), *(c for _, c in cli_review.choices(item))]
            assert not any(code in line for line in lines for code in {k.value for k in Kind})
            assert looked_up, item
            assert not _in_catalogs(looked_up), item


def test_the_review_s_report_words_what_taking_an_item_does() -> None:
    """The report for people words the effect as the installer's dialog does, not by its code
    in brackets inside a translated line."""
    with _speaking(i18n.translator("en")):
        for item in _items():
            report = "\n".join(cli_review._report([item]))
            assert f"({item.effect.value})" not in report, report
            text = cli_review._effect_text(item, None)
            assert text is None or text in report, report


def _every_finding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[findings.Finding]:
    """A finding of every code, from the checks as `doctor` runs them and from the service's
    document as it reads it."""
    found = findings.configuration(_everything()) + findings.configuration(parse_config(ANONYMOUS))
    found += findings.host(tmp_path)  # conftest: no unattended-upgrade
    usage = type("Usage", (), {"free": 42_000_000})
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage)
    waiting = tmp_path / "reboot-required"
    waiting.touch()
    monkeypatch.setattr(findings, "REBOOT_REQUIRED", waiting)
    monkeypatch.setattr(findings, "UPGRADER", tmp_path)
    for output, status in (("SETTING0='0'\n", 0), ("", 1)):
        monkeypatch.setattr(findings, "APT_CONFIG", apt_config(tmp_path, output, status))
        found += findings.host(tmp_path)
    state = {"radio_clock_offset_s": 120.0, "radio_link_contested": True, "firmware": "v1"}
    found += findings.radio(state, {"manage_reason": "untested_firmware"})
    found += findings.radio({"radio_clock_offset_s": -90.0}, None)
    values = {"error": "network", "key": "0123456789ab"}  # a failing check, a new radio key
    entries = [{"code": code, "values": values} for code in findings.FROM_SERVICE]
    found += findings.from_service({"findings": entries})
    return found


def test_doctor_words_every_finding_and_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0040: `doctor` prints each finding's text and its level in the command line's
    language: every code and level has a text in every shipped catalog."""
    found = _every_finding(tmp_path, monkeypatch)
    assert {f.code for f in found} == set(findings.CODES)
    texts: list[Text] = [f.text for f in found]
    keys = [t.msgid for t in texts] + ["ok", *get_args(findings.Level)]
    assert not _in_catalogs(keys)
