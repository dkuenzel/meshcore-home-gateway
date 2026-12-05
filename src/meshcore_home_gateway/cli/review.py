"""`config review`: what this version recommends or changed, against one configuration file, and
the answers written back (ADR 0036). It never connects to the radio or the broker."""

from __future__ import annotations

import argparse
import grp
import json
import math
import re
import sqlite3
import sys
import tomllib
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from meshcore_home_gateway import i18n
from meshcore_home_gateway.cli.common import (
    EX_CONFIG,
    EX_FAILURE,
    EX_OK,
    EX_USAGE,
    PREFIX,
    _json_text,
    _safe_text,
    _speaking,
    tr,
    tr_help,
    tr_text,
    trn,
)
from meshcore_home_gateway.cli.config_cmd import write_private
from meshcore_home_gateway.config import (
    Config,
    ConfigError,
    _answer_value,
    config_answers,
    parse_config,
    read_text,
    render_config,
)
from meshcore_home_gateway.config_view import effective
from meshcore_home_gateway.core import settings
from meshcore_home_gateway.core.airtime import BURST_FLOOR_S, derived_burst_s
from meshcore_home_gateway.core.review import (
    Answer,
    Item,
    Kind,
    decided,
    review,
    unanswered,
    unattended,
)
from meshcore_home_gateway.history import CHANNELS_TO_FORGET
from meshcore_home_gateway.inbox import published_channels
from meshcore_home_gateway.mqtt.topics import Topics, home_assistant_acl
from meshcore_home_gateway.protocol.codec import MAX_TEXT_BYTES
from meshcore_home_gateway.state import AirtimeLevel, JsonStateFile

HISTORY_FILE = "history.sqlite3"
DELETING = "messages.publish_channels"  # the one item of 2.3 whose taking deletes stored data
BURST = "airtime.burst_s"  # derived since 2.3 (#181)
# an answer's word (recommended, keep, later), and after an @ the version of the question it
# answers, as the report prints it (#281): a release, as a kept mark writes one, in ASCII digits
# as the installer takes it
ANSWER = re.compile(rf"({'|'.join(a.value for a in Answer)})(?:@([0-9]+\.[0-9]+\.[0-9]+))?")


def file_keys(text: str) -> dict[str, object]:
    """The dotted keys a configuration file sets, with their values."""
    found: dict[str, object] = {}

    def walk(prefix: str, table: dict[str, Any]) -> None:
        for name, value in table.items():
            key = f"{prefix}{name}"
            if isinstance(value, dict) and not key.startswith("targets"):
                walk(f"{key}.", value)
            else:
                found[key] = value

    walk("", tomllib.loads(text))
    return found


def _written(value: object) -> str:
    """A value as the file writes it."""
    return "\u2013" if value is None else json.dumps(value, ensure_ascii=False)


def _shown(item: Item, value: object) -> str:
    """A value of an item as the file writes it; unset, a key the gateway derives says so."""
    if value is None and item.key.how is settings.How.GATEWAY:
        return tr("set by the gateway")
    return _written(value)


def _item_json(item: Item) -> dict[str, object]:
    title = item.key.title
    reason = item.key.recommended.reason if item.key.recommended is not None else None
    return {
        "key": item.key.key,
        "written": item.key.written,
        "kind": str(item.kind),
        "current": item.current,
        "proposed": item.proposed,
        "effect": str(item.effect),
        "preselected": str(item.preselected),
        "answers": [str(a) for a in item.answers],
        "since": item.since,  # the version an answer line names (#281)
        "title": tr_text(title) if title is not None else None,
        "reason": tr_text(reason) if reason is not None else None,
    }


def _report(items: list[Item]) -> list[str]:
    """The review for people: each item with its exact answer line, as an answers file takes it
    and `--apply` too."""
    if not items:
        return [tr("Nothing to review: every setting is as this version recommends.")]
    lines: list[str] = []
    for item in items:
        values = {
            "key": item.key.written,
            "current": _shown(item, item.old if item.kind is Kind.CHANGES_NOW else item.current),
            "proposed": _shown(item, item.proposed),
        }
        if item.kind is Kind.CHANGES_NOW:
            # Translators: a changed default; current and proposed are values as the file writes
            # them
            lines.append(tr("{key}: the default changes from {current} to {proposed}", **values))
        elif item.kind is Kind.DEVIATES:
            lines.append(tr("{key}: the file sets {current}, recommended {proposed}", **values))
        else:
            lines.append(tr("{key}: the default {current}, recommended {proposed}", **values))
        if item.key.title is not None:
            lines.append("  " + tr_text(item.key.title))
        if item.key.recommended is not None:
            lines.append("  " + tr("Why: {reason}", reason=tr_text(item.key.recommended.reason)))
        if (effect := _effect_text(item, None)) is not None:  # as the dialog says it
            lines.append("  " + effect)
        # each answer with its question's version (#281), so that every word written answers
        # this question only, the one that consents too
        answers = " | ".join(f"{a}@{item.since}" for a in item.answers)
        lines.append(
            "  "
            + tr(
                "Answer: {key}={answer} (or {answers})",
                key=f"review.{item.key.key}",
                answer=f"{item.preselected}@{item.since}",
                answers=answers,
            )
        )
    return lines


# --- the installer's dialogs (`--list`, `--plan`, `--notes`): texts fitted to whiptail's boxes

WIDTH = 74  # the cells of a line in a 78-column box: whiptail's text area is the box less 4
LABEL = 72  # the cells of a choice in that menu
ITEM_LINES = {2: 11, 3: 10, 4: 9}  # the lines of text a 20-line menu shows above its choices
PLAN_LINES = 9  # of the final screen's 14 above 3 choices: the installer's first line and the
# line on the kept file take up to two each, and a blank line one (tests/test_dialog_texts.py)
BULK = 4  # this many items to ask, or more, get a menu first
NOTES = 13  # of the update's last box's 18 lines, the notes' with their heading: the installer's
# first line and the self-test's take up to two each, and a blank line one (test_dialog_texts.py)


def _cells(text: str) -> int:
    """The terminal cells of a text: a wide letter takes two, a combining or format one none."""
    return sum(
        0
        if unicodedata.category(c) in {"Mn", "Me", "Cf"}
        else 2
        if unicodedata.east_asian_width(c) in {"W", "F"}
        else 1
        for c in text
    )


def _wrapped(text: str, indent: str = "") -> list[str]:
    """A paragraph in lines of at most WIDTH cells, broken between words, so that whiptail
    breaks none of them again."""
    lines: list[str] = []
    line = ""
    for word in text.split(" "):
        longer = f"{line} {word}" if line else word
        if line and _cells(indent + longer) > WIDTH:
            lines.append(indent + line)
            line = word
        else:
            line = longer
    return [*lines, indent + line]


def _cut(text: str, width: int) -> str:
    """A line within `width` cells, cut with an ellipsis."""
    if _cells(text) <= width:
        return text
    while _cells(text + "\u2026") > width:
        text = text[:-1]
    return text + "\u2026"


def _short(version: str) -> str:
    """A version as the dialogs say it: 2.3 for 2.3.0."""
    major, minor, patch = settings.version(version)
    return f"{major}.{minor}" if patch == 0 else f"{major}.{minor}.{patch}"


def _concern(concern: settings.Concern) -> str:
    return {
        settings.Concern.SECURITY: tr("security"),
        settings.Concern.PRIVACY: tr("privacy"),
        settings.Concern.RELIABILITY: tr("reliability"),
        settings.Concern.FEATURE: tr("feature"),
    }[concern]


def _marked(item: Item) -> str:
    """An item's key in the menu before many items, with what taking it does in a few words;
    without them when that changes nothing now (`early`, as in `_effect_text`)."""
    word = {
        settings.Effect.DELETES: tr("deletes data"),
        settings.Effect.GRANTS: tr("gives a right"),
        settings.Effect.WIDENS: tr("shares more"),
        settings.Effect.NEUTRAL: None,
    }[item.effect]
    return item.key.written if word is None or item.early else f"{item.key.written} ({word})"


def asked(item: Item) -> bool:
    """Every item gets a dialog of its own but a neutral changed default, which the final screen
    lists."""
    return not (item.kind is Kind.CHANGES_NOW and item.effect is settings.Effect.NEUTRAL)


def _effect_text(item: Item, deleted: int | None) -> str | None:
    """What taking an item does; nothing for a changed default the installed pre-release had
    already, whose taking leaves the value in effect (`early`)."""
    if item.early:
        return None
    if item.effect is settings.Effect.GRANTS:
        return tr("Taking it gives someone a right.")
    if item.effect is settings.Effect.WIDENS:  # whose data, the reason says (ADR 0036)
        return tr("Taking it keeps, shows or sends more than now.")
    if item.effect is settings.Effect.DELETES:
        if deleted is None:
            return tr("Taking it deletes stored data at the next start.")
        return trn(
            "Taking it deletes {count} stored message at the next start.",
            "Taking it deletes {count} stored messages at the next start.",
            deleted,
            count=deleted,
        )
    return None


def item_text(item: Item, number: int, total: int, deleted: int | None = None) -> list[str]:
    """The text of an item's menu, at most ITEM_LINES lines above its choices."""
    title = tr_text(item.key.title) if item.key.title is not None else item.key.written
    if item.kind is Kind.CHANGES_NOW and item.early:  # the new default is in effect already
        labels, values = (tr("Yours:"), tr("New default:")), (item.current, item.proposed)
    elif item.kind is Kind.CHANGES_NOW:
        labels, values = (tr("Until now:"), tr("New default:")), (item.old, item.proposed)
    else:
        labels, values = (tr("Yours:"), tr("Recommended:")), (item.current, item.proposed)
    pad = max(_cells(label) for label in labels) + 2
    first, second = (label + " " * (pad - _cells(label)) for label in labels)
    since = tr("since {version}", version=_short(item.since))
    recommended = item.key.recommended
    if recommended is not None:
        since = f"{since}, {_concern(recommended.concern)}"
    lines = [
        *_wrapped(tr("{number} of {total}: {title}", number=number, total=total, title=title)),
        item.key.written,
        "",
        _cut(first + _shown(item, values[0]), WIDTH),
        _cut(f"{second}{_shown(item, values[1])}    {since}", WIDTH),
        "",
    ]
    if recommended is not None:
        lines += _wrapped(tr_text(recommended.reason))
    effect = _effect_text(item, deleted)
    if effect is not None:
        lines += _wrapped(effect)
    lines.append(tr("More: {page}", page=f"docs/{item.key.docs}"))
    limit = ITEM_LINES[len(item.answers)]
    while len(lines) > limit and "" in lines:  # the blank lines go first, the last one first
        del lines[len(lines) - 1 - lines[::-1].index("")]
    return lines


def choices(item: Item) -> list[tuple[Answer, str]]:
    """An item's choices in its menu: the answer word and its label."""
    now = item.kind is Kind.CHANGES_NOW
    proposed = _shown(item, item.proposed)
    mine = _shown(item, item.old if now else item.current)
    labels = {
        Answer.RECOMMENDED: tr("Take the new behaviour: {value}", value=proposed)
        if now
        else tr("Take the recommended: {value}", value=proposed),
        Answer.KEEP: tr("Keep the old behaviour: {value}", value=mine)
        if now
        else tr("Keep mine: {value} (not asked again)", value=mine),
        Answer.LATER: tr("Decide later (asked at the next update)"),
    }
    return [(answer, _cut(labels[answer], LABEL)) for answer in item.answers]


def bulk(items: list[Item]) -> tuple[list[str], list[tuple[str, str]]]:
    """The menu before many items: the neutral ones in one answer, the others one by one."""
    neutral = [i for i in items if i.effect is settings.Effect.NEUTRAL]
    others = [i for i in items if i.effect is not settings.Effect.NEUTRAL]
    count = len(items)
    lines = [trn("{count} setting to decide.", "{count} settings to decide.", count, count=count)]
    if neutral:
        lines += [
            "",
            trn(
                "{count} grants nothing, widens nothing and deletes nothing:",
                "{count} grant nothing, widen nothing and delete nothing:",
                len(neutral),
                count=len(neutral),
            ),
            *_wrapped(", ".join(i.key.written for i in neutral), "  "),
        ]
    if others:
        lines += [
            trn(
                "{count} needs your answer:",
                "{count} need your answer:",
                len(others),
                count=len(others),
            ),
            *_wrapped(", ".join(_marked(i) for i in others), "  "),
        ]
    menu: list[tuple[str, str]] = []
    if neutral and others:
        menu.append(
            (
                "recommended",
                tr(
                    "Take the {count} recommended values, then ask about the other {others}",
                    count=len(neutral),
                    others=len(others),
                ),
            )
        )
    elif neutral:
        menu.append(("recommended", tr("Take the {count} recommended values", count=count)))
    menu += [
        ("each", tr("Ask about each of the {count}", count=count)),
        ("later", tr("Decide later: ask again at the next update")),
    ]
    return _fitted(lines, ITEM_LINES[len(menu)]), [
        (word, _cut(label, LABEL)) for word, label in menu
    ]


def _fitted(lines: list[str], limit: int) -> list[str]:
    """At most `limit` lines: the blank lines go first, then the last lines of the lists of
    keys, the one before them ending in … (each key is asked or listed after this menu)."""
    lines = list(lines)
    while len(lines) > limit and "" in lines:
        lines.remove("")
    while len(lines) > limit:
        more = [n for n in range(1, len(lines)) if lines[n - 1].startswith("  ")]
        more = [n for n in more if lines[n].startswith("  ")]
        if not more:
            break
        cut = more[-1]
        del lines[cut]
        lines[cut - 1] = _cut(lines[cut - 1] + " …", WIDTH)
    return lines


def plan(items: list[Item], decisions: dict[str, Answer]) -> list[str]:
    """The final screen's part on the settings: what changes and what was answered. An item
    without a decision takes the new behaviour if it is a changed default, and stays
    otherwise."""
    changes: list[str] = []
    answers: list[str] = []
    for item in items:
        answer = decisions.get(
            item.key.key, Answer.RECOMMENDED if item.kind is Kind.CHANGES_NOW else Answer.LATER
        )
        if item.kind is Kind.CHANGES_NOW and answer is Answer.RECOMMENDED and not asked(item):
            value = tr(
                "{value} (was {old})",
                value=_shown(item, item.proposed),
                old=_shown(item, item.old),
            )
            changes.append(f"  {item.key.written}  {value}")
            continue
        if answer is Answer.KEEP:
            value = _shown(item, item.old if item.kind is Kind.CHANGES_NOW else item.current)
            state = tr("kept, not asked again")
        elif answer is Answer.LATER:
            value, state = _shown(item, item.current), tr("asked again at the next update")
        else:
            value, state = _shown(item, item.proposed), tr("taken")
        answers.append(f"  {item.key.written}  {value}  {state}")
    lines: list[str] = []
    if changes:
        lines += [tr("Changes with this update:"), *changes]
    if answers:
        lines += [tr("Your answers:"), *answers]
    lines = [_cut(line, WIDTH) for line in lines]
    if len(lines) > PLAN_LINES:
        more = len(lines) - PLAN_LINES + 1
        lines = [*lines[: PLAN_LINES - 1], tr("and {count} more (in the log)", count=more)]
    return lines


def acl_lines(config: Config, since: str | None = None) -> list[str]:
    """Home Assistant's broker user's topic ACL (`broker acl`); with `since`, only the lines that
    a release after it needs, and after a pre-release those of its release too: the table names
    releases, not which pre-release brought a line."""
    topics = Topics(config.mqtt.base_topic, config.mqtt.node_id)
    after = None if since is None else settings.version(since)
    early = since is not None and settings.prerelease(since)
    return [
        f"topic {access} {topic}"
        for access, topic, first in home_assistant_acl(topics, config.homeassistant.prefix)
        if after is None
        or settings.version(first) > after
        or (early and settings.version(first) == after)
    ]


def after_update(config: Config, installed: str | None) -> list[str]:
    """The notes for after an update from `installed` (ADR 0036): the broker lines Home
    Assistant's user needs since, where the broker has a topic ACL, and the dashboard made again
    (until #169). An update from a pre-release of the same release has them too."""
    if installed is None or not settings.newer(_version(), installed):
        return []
    notes: list[str] = []
    new = acl_lines(config, installed)
    if new:
        # Translators: a note after an update, above the lines of Mosquitto's ACL file; a broker
        # without a topic ACL needs none
        notes.append(
            trn(
                "With a topic ACL on the broker, Home Assistant's user needs this line:",
                "With a topic ACL on the broker, Home Assistant's user needs these lines:",
                len(new),
            )
        )
        notes += [f"  {line}" for line in new]
    notes.append(tr("Make the dashboard again: docs/home-assistant.md#dashboard"))
    return notes


def notes_box(notes: Sequence[str]) -> list[str]:
    """The notes for after the update under their heading, as the update's last box shows them:
    a note wrapped between words and a broker line cut, each line within WIDTH, at most NOTES
    lines. The last note, the dashboard that every household makes again, is always shown; a
    note before it that does not fit is counted with those after it."""
    if not notes:
        return []
    *before, last = (
        [_cut(f"  {note}", WIDTH)]  # a broker line, which wrapped would not be one
        if note.startswith(" ")
        else [_cut(line, WIDTH) for line in _wrapped(note, "  ")]
        for note in notes
    )
    shown = [tr("After the update:")]
    room = NOTES - len(last)
    for n, lines in enumerate(before):
        if len(shown) + len(lines) > room - (n < len(before) - 1):
            more = tr("and {count} more (in the log)", count=len(before) - n)
            shown.append(f"  {more}")
            break
        shown += lines
    return [*shown, *last]


def _notes(config: Config, installed: str | None) -> None:
    """`--notes`: the lines the installer reads after an update (ADR 0036), `log` with the notes
    in English, `box` with them in the command line's language, fitted to its last box."""
    with _speaking(i18n.ENGLISH):
        logged = after_update(config, installed)
        if logged:
            logged = [tr("After the update:"), *(f"  {note}" for note in logged)]
    for form, lines in (("log", logged), ("box", notes_box(after_update(config, installed)))):
        for line in lines:
            print(f"{form}\t{_safe_text(line)}")


def _listed(text: str) -> str:
    """A text in a tab-separated line, for the installer's `printf %b`: backslashes doubled,
    line breaks as \\n."""
    return _safe_text(text.replace("\\", "\\\\").replace("\n", "\\n"))


def _list(items: list[Item], installed: str | None, language: str, deleted: int | None) -> None:
    """`--list`: the lines the installer reads (ADR 0036). Kinds of line: `header`, `item`,
    `choice`, `bulk` and `bulk_choice`; the text last, and new kinds may follow."""
    ask = [i for i in items if asked(i)]
    print(f"header\t{_version()}\t{installed or '-'}\t{language}\t{len(items)}\t{len(ask)}")
    rest = [i for i in items if not asked(i)]  # numbered on their own, for one by one
    numbers = {i.key.key: (n, len(ask)) for n, i in enumerate(ask, start=1)}
    numbers |= {i.key.key: (n, len(rest)) for n, i in enumerate(rest, start=1)}
    for item in items:
        number, total = numbers[item.key.key]
        text = "\n".join(item_text(item, number, total, deleted))
        print(
            f"item\t{item.key.key}\t{item.kind}\t{item.effect}\t{item.preselected}"
            f"\t{'yes' if asked(item) else 'no'}\t{_listed(text)}"
        )
        for answer, label in choices(item):
            print(f"choice\t{item.key.key}\t{answer}\t{_listed(label)}")
    if len(ask) >= BULK:
        lines, menu = bulk(ask)
        print(f"bulk\t{_listed(chr(10).join(lines))}")
        for word, label in menu:
            print(f"bulk_choice\t{word}\t{_listed(label)}")


def _answer(word: str) -> tuple[Answer, str | None] | None:
    """An answer's word and the version of the question it names, if any; None for no answer."""
    match = ANSWER.fullmatch(word)
    return None if match is None else (Answer(match[1]), match[2])


def _decisions(text: str) -> tuple[dict[str, Answer], dict[str, str]]:
    """`--apply` and `--plan`: `review.KEY=WORD@X.Y.Z` lines, as the report prints them, or
    `review.KEY=WORD`, as an answers file may hold them; the installer sends them without
    `review.`. The answers, and the version each line names that names one (#281)."""
    found: dict[str, Answer] = {}
    versions: dict[str, str] = {}
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        key, sep, word = (part.strip() for part in line.partition("="))
        answer = _answer(word)
        if not sep or answer is None:
            raise ValueError(
                tr(
                    "decisions line {number}: expected review.KEY=recommended|keep|later, "
                    "optionally with @X.Y.Z",
                    number=number,
                )
            )
        key = key.removeprefix("review.")
        found[key], since = answer
        _versioned(versions, key, since)
    return found, versions


def _versioned(versions: dict[str, str], key: str, since: str | None) -> None:
    """The version a line of `key` names; a later line of the key without one names none."""
    if since is None:
        versions.pop(key, None)
    else:
        versions[key] = since


def _only_their_questions(
    items: list[Item], decisions: dict[str, Answer], versions: dict[str, str]
) -> None:
    """A person's `--plan` and `--apply`: a line that names another version than its item's
    question answers no question of this review, and is refused as any other such line."""
    other = unanswered(items, versions)
    if other:
        key = other[0].key.key
        raise ValueError(
            tr(
                "review.{key}={answer}@{version} answers the question of {version}, not this "
                "one of {since}",
                key=key,
                answer=decisions[key],
                version=versions[key],
                since=other[0].since,
            )
        )


def _answers_with(text: str, values: dict[str, object | None], kept: list[str]) -> str:
    """The file's installer answers with the decided values and kept marks."""
    lines = [line for line in config_answers(text).split("\n") if line]
    changed = {**values, "settings.kept": kept or None}
    lines = [line for line in lines if line.partition("=")[0] not in changed]
    lines += [
        f"{key}={_answer_value(key, value)}" for key, value in changed.items() if value is not None
    ]
    return "".join(f"{line}\n" for line in lines)


def _unattended_answers(
    text: str,
) -> tuple[Answer | None, dict[str, Answer], dict[str, str]]:
    """An answers file's `review=…` and `review.KEY=…` lines (ADR 0036, *Unattended runs*), and
    the version each `review.KEY=WORD@X.Y.Z` line names (#281); `review` names none."""
    general: Answer | None = None
    named: dict[str, Answer] = {}
    versions: dict[str, str] = {}
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        key, sep, word = (part.strip() for part in line.partition("="))
        answer = _answer(word)
        general_line = key == "review" and answer is not None and answer[1] is None
        if not sep or answer is None or not (general_line or key.startswith("review.")):
            raise ValueError(
                tr(
                    "answers line {number}: expected review=WORD, review.KEY=WORD or "
                    "review.KEY=WORD@X.Y.Z",
                    number=number,
                )
            )
        if general_line:
            general = answer[0]
        else:
            key = key.removeprefix("review.")
            named[key], since = answer
            _versioned(versions, key, since)
    return general, named, versions


def deleted_rows(state_dir: Path, config: Config) -> int | None:
    """The received channel messages that the first start with `publish_channels = "targets"`
    deletes (#136), counted read only in the history; None without a readable one."""
    path = state_dir / HISTORY_FILE
    if not path.is_file():
        return None
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            kept = json.dumps(sorted(published_channels(config)))
            (count,) = db.execute(CHANNELS_TO_FORGET, (kept,)).fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return None
    return int(count)


def derived_values(state_dir: Path | None, config: Config) -> dict[str, object]:
    """What the gateway derives at this installation, as far as the service's state file tells,
    read only (ADR 0036): the burst from the radio's last modulation (#181). A state of 2.2 keeps
    a long message's airtime alone, which tells when the burst stays 10 s: an advert is shorter,
    so both take less than twice that; otherwise the burst is derived, its value unknown (None).
    Nothing without a state: the burst is no item then."""
    if state_dir is None:
        return {}
    level = AirtimeLevel(JsonStateFile(state_dir / "state.json", read_only=True))
    level.load(0.0)
    if level.lora is not None:
        budget = config.airtime.budget_s_per_hour
        return {BURST: derived_burst_s(MAX_TEXT_BYTES, level.lora, budget)}
    if level.longest_s is not None:
        stays = math.ceil(2 * level.longest_s) <= BURST_FLOOR_S
        return {BURST: BURST_FLOOR_S if stays else None}
    return {}


def review_command(args: argparse.Namespace) -> int:  # noqa: PLR0911 - one return per mode
    try:
        text = read_text(args.config)
        config = parse_config(text)
    except (OSError, ConfigError) as exc:
        print(
            PREFIX + _safe_text(tr_text(exc) if isinstance(exc, ConfigError) else str(exc)),
            file=sys.stderr,
        )
        return EX_CONFIG
    if args.from_version is not None:
        try:
            settings.version(args.from_version)
        except ValueError:
            print(PREFIX + tr("not a version: {value}", value=args.from_version), file=sys.stderr)
            return EX_USAGE
    derived = derived_values(args.state_dir, config)
    items = review(
        file_keys(text), effective(config), args.from_version, config.settings.kept, derived
    )
    deleted = None
    if args.state_dir is not None and any(i.key.key == DELETING for i in items):
        deleted = deleted_rows(args.state_dir, config)
    if args.json:
        listed = [_item_json(i) | _deleted(i, deleted) for i in items]
        print(_json_text({"version": _version(), "items": listed}, indent=2))
        return EX_OK
    language = config.homeassistant.language
    if args.list:  # in the file's language, as the dashboard (ADR 0036)
        with _speaking(i18n.translator(language)):
            _list(items, args.from_version, language, deleted)
        return EX_OK
    if args.plan is not None:
        return _plan(args.plan, items, config)
    if args.notes:
        _notes(config, args.from_version)
        return EX_OK
    if args.apply is None:
        for line in _report(items):
            print(_safe_text(line))
        return EX_OK
    return _apply(args, text, config, items)


def _plan(path: Path, items: list[Item], config: Config) -> int:
    """`--plan DECISIONS`: the final screen's lines on the settings, in the file's language."""
    try:
        decisions, versions = _decisions(_read(path))
        _only_their_questions(items, decisions, versions)
        decided(items, decisions, config.settings.kept)
    except (ValueError, KeyError, OSError) as exc:
        detail = exc.args[0] if exc.args else exc
        print(PREFIX + tr("decisions refused: {detail}", detail=detail), file=sys.stderr)
        return EX_USAGE
    with _speaking(i18n.translator(config.homeassistant.language)):
        for line in plan(items, decisions):
            print(_safe_text(line))
    return EX_OK


def _deleted(item: Item, deleted: int | None) -> dict[str, object]:
    return {"deletes_rows": deleted} if item.key.key == DELETING and deleted is not None else {}


def _read(path: Path) -> str:
    return sys.stdin.read() if str(path) == "-" else read_text(path)


def _open_items(items: list[Item], decisions: dict[str, Answer], unmarked: set[str]) -> list[str]:
    """An unattended run's log, in English: each item it left open or wrote without an answer,
    and how to decide it."""
    lines = []
    for item in items:
        key = item.key.key
        if key in decisions and key not in unmarked:
            continue
        recommended = item.key.recommended
        why = recommended.concern if recommended is not None else item.effect
        proposed = f"{_written(item.proposed)} since {item.since} ({why})"
        if key in unmarked:
            said = f"stays {_written(item.old)}, new default {proposed}; the old value is written"
        else:
            said = f"is {_written(item.current)}, recommended {proposed}; unchanged"
        lines.append(
            f"review: {item.key.written} {said}. Decide with the installer's --review in a "
            f"terminal, or review.{key}=recommended@{item.since} in --answers"
        )
    return lines


def _waiting(key: str, answer: Answer, version: str | None) -> str:
    """The log's line on a `review.KEY` line that answers no question of this review: it waits
    for the key's next question, or one that names a version for the question of that version
    (#281). In English, as the open items."""
    if version is None:
        return f"review: review.{key} answers no question of this review; it waits for one"
    return (
        f"review: review.{key}={answer}@{version} answers no question of this review; it waits "
        f"for the question of {version}"
    )


def _apply(args: argparse.Namespace, text: str, config: Config, items: list[Item]) -> int:
    """`--apply DECISIONS --output FILE`: only keys of open items; anything else writes nothing.
    With `--unattended`, DECISIONS holds an answers file's review lines, and the rules of a run
    without a person decide the rest. Nothing to change writes no file."""
    if args.output is None:
        print(PREFIX + tr("--apply needs --output"), file=sys.stderr)
        return EX_USAGE
    unmarked: set[str] = set()
    named: dict[str, Answer] = {}
    versions: dict[str, str] = {}
    try:
        source = _read(args.apply)
        if args.unattended:
            general, named, versions = _unattended_answers(source)
            decisions, unmarked = unattended(items, general, named, versions)
        else:
            decisions, versions = _decisions(source)
            _only_their_questions(items, decisions, versions)
        values, kept = decided(items, decisions, config.settings.kept, unmarked)
    except (ValueError, KeyError, OSError) as exc:
        detail = exc.args[0] if exc.args else exc
        print(PREFIX + tr("decisions refused: {detail}", detail=detail), file=sys.stderr)
        return EX_USAGE
    if args.unattended:
        for item in unanswered(items, versions):  # #281: in English, as the lines below
            key, version = item.key.key, versions[item.key.key]
            line = (
                f"review: review.{key}={named[key]}@{version} answers the question of {version}, "
                f"not this one of {item.since}; decided as if the line were absent"
            )
            print(_safe_text(line))
        for line in _open_items(items, decisions, unmarked):
            print(_safe_text(line))
        for key in sorted(set(named) - {item.key.key for item in items}):
            print(_safe_text(_waiting(key, named[key], versions.get(key))))
    values = _changing(file_keys(text), values)
    if not values and kept == list(config.settings.kept):
        print(tr("nothing to write: the configuration stays as it is"))
        return EX_OK
    try:
        written = render_config(_answers_with(text, values, kept))
        gid = None if args.group is None else grp.getgrnam(args.group).gr_gid
        write_private(args.output, written, gid)
    except KeyError:
        print(PREFIX + tr("no group {group!r}", group=args.group), file=sys.stderr)
        return EX_FAILURE
    except OSError as exc:
        print(
            PREFIX
            + tr("cannot write {path}: {detail}", path=args.output, detail=exc.strerror or exc),
            file=sys.stderr,
        )
        return EX_FAILURE
    print(tr("wrote {path}", path=args.output))
    return EX_OK


def _changing(
    file: dict[str, object], values: dict[str, object | None]
) -> dict[str, object | None]:
    """The decided values that change a line: taking a changed default that the file does not
    set leaves the key unset, and a value the file holds already stays, so that such answers
    alone write no file and keep its comments (ADR 0036)."""
    return {
        key: value
        for key, value in values.items()
        if (key in file if value is None else key not in file or file[key] != value)
    }


def _version() -> str:
    from meshcore_home_gateway import __version__  # noqa: PLC0415 - the package's version

    return __version__


def acl_command(args: argparse.Namespace) -> int:
    """`broker acl`: Home Assistant's broker user's topic ACL for this configuration."""
    try:
        config = parse_config(read_text(args.config))
        lines = acl_lines(config, args.since)
    except (OSError, ConfigError) as exc:
        print(
            PREFIX + _safe_text(tr_text(exc) if isinstance(exc, ConfigError) else str(exc)),
            file=sys.stderr,
        )
        return EX_CONFIG
    except ValueError:
        print(PREFIX + tr("not a version: {value}", value=args.since), file=sys.stderr)
        return EX_USAGE
    for line in lines:
        print(line)
    return EX_OK


def add_acl_parser(
    commands: argparse._SubParsersAction[argparse.ArgumentParser], default: Path
) -> None:
    broker = commands.add_parser("broker", help=tr_help("what the broker needs for the gateway"))
    actions = broker.add_subparsers(required=True, metavar="action")
    parser = actions.add_parser(
        "acl",
        help=tr_help("the topic ACL lines of Home Assistant's broker user (Mosquitto's syntax)"),
    )
    parser.set_defaults(handler=acl_command)
    parser.add_argument("--config", type=Path, default=default)
    parser.add_argument(
        "--since",
        default=None,
        help=tr_help("only the lines a version after this one needs"),
    )


def add_parser(
    config_commands: argparse._SubParsersAction[argparse.ArgumentParser], default: Path
) -> None:
    parser = config_commands.add_parser(
        "review", help=tr_help("what this version recommends or changed, against a configuration")
    )
    parser.set_defaults(handler=review_command)
    parser.add_argument("--config", type=Path, default=default)
    parser.add_argument(
        "--from-version",
        default=None,
        help=tr_help("the installed version, for the changed defaults"),
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=None,
        help=tr_help(
            "the state directory, read only: what taking an item would delete, and the burst "
            "the gateway derives"
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help=tr_help("the items as JSON"))
    mode.add_argument(
        "--list",
        action="store_true",
        help=tr_help("the installer's dialogs, as tab-separated lines"),
    )
    mode.add_argument(
        "--plan",
        type=Path,
        default=None,
        help=tr_help(
            "the final screen for a file of review.KEY=answer lines (- for stdin); writes nothing"
        ),
    )
    mode.add_argument(
        "--notes",
        action="store_true",
        help=tr_help("what to do after the update from --from-version, as tab-separated lines"),
    )
    mode.add_argument(
        "--apply",
        type=Path,
        default=None,
        help=tr_help(
            "write the answers of a file of review.KEY=recommended|keep|later[@X.Y.Z] lines (- for "
            "stdin)"
        ),
    )
    parser.add_argument(
        "--unattended",
        action="store_true",
        help=tr_help(
            "with --apply: the file holds review= and review.KEY= answers, no person asked"
        ),
    )
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument(
        "--group", default=None, help=tr_help("group that may read the file (mode 0640)")
    )
