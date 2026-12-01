"""`config review`: what this version recommends or changed, against one configuration file, and
the answers written back (ADR 0036). It never connects to the radio or the broker."""

from __future__ import annotations

import argparse
import dataclasses
import grp
import json
import sys
import tomllib
from pathlib import Path
from typing import Any

from meshcore_home_gateway.cli.common import (
    EX_CONFIG,
    EX_FAILURE,
    EX_OK,
    EX_USAGE,
    PREFIX,
    _json_text,
    _safe_text,
    tr,
    tr_help,
    tr_text,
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
from meshcore_home_gateway.core import settings
from meshcore_home_gateway.core.review import Answer, Item, Kind, decided, review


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


def effective(config: Config) -> dict[str, object]:
    """Every registry key's value in effect."""
    values: dict[str, object] = {}
    for key in settings.REGISTRY:
        node: Any = config
        for part in key.key.split("."):
            node = getattr(node, part)
        if isinstance(node, frozenset | set):
            node = sorted(node, key=str)
        elif isinstance(node, tuple) and not dataclasses.is_dataclass(node):
            node = list(node)
        values[key.key] = node
    return values


def _written(value: object) -> str:
    """A value as the file writes it."""
    return "\u2013" if value is None else json.dumps(value, ensure_ascii=False)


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
        "title": tr_text(title) if title is not None else None,
        "reason": tr_text(reason) if reason is not None else None,
    }


def _report(items: list[Item]) -> list[str]:
    """The review for people: each item with its exact answer line."""
    if not items:
        return [tr("Nothing to review: every setting is as this version recommends.")]
    lines: list[str] = []
    for item in items:
        values = {
            "key": item.key.written,
            "current": _written(item.old if item.kind is Kind.CHANGES_NOW else item.current),
            "proposed": _written(item.proposed),
            "effect": str(item.effect),
        }
        if item.kind is Kind.CHANGES_NOW:
            # Translators: a changed default; current and proposed are values as the file writes
            # them, effect one of deletes, grants, widens, neutral
            lines.append(
                tr("{key}: the default changes from {current} to {proposed} ({effect})", **values)
            )
        elif item.kind is Kind.DEVIATES:
            lines.append(
                tr("{key}: the file sets {current}, recommended {proposed} ({effect})", **values)
            )
        else:
            lines.append(
                tr("{key}: the default {current}, recommended {proposed} ({effect})", **values)
            )
        if item.key.title is not None:
            lines.append("  " + tr_text(item.key.title))
        if item.key.recommended is not None:
            lines.append("  " + tr("Why: {reason}", reason=tr_text(item.key.recommended.reason)))
        answers = " | ".join(str(a) for a in item.answers)
        lines.append(
            "  "
            + tr(
                "Answer: {key}={answer} (or {answers})",
                key=item.key.key,
                answer=item.preselected,
                answers=answers,
            )
        )
    return lines


def _decisions(text: str) -> dict[str, Answer]:
    found: dict[str, Answer] = {}
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        key, sep, word = (part.strip() for part in line.partition("="))
        if not sep or word not in {a.value for a in Answer}:
            raise ValueError(
                tr(
                    "decisions line {number}: expected KEY=recommended|keep|later|export",
                    number=number,
                )
            )
        found[key] = Answer(word)
    return found


def _answers_with(text: str, values: dict[str, object | None], kept: list[str]) -> str:
    """The file's installer answers with the decided values and kept marks."""
    lines = [line for line in config_answers(text).split("\n") if line]
    changed = {**values, "settings.kept": kept or None}
    lines = [line for line in lines if line.partition("=")[0] not in changed]
    lines += [
        f"{key}={_answer_value(key, value)}" for key, value in changed.items() if value is not None
    ]
    return "".join(f"{line}\n" for line in lines)


def review_command(args: argparse.Namespace) -> int:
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
    items = review(file_keys(text), effective(config), args.from_version, config.settings.kept)
    if args.json:
        print(
            _json_text({"version": _version(), "items": [_item_json(i) for i in items]}, indent=2)
        )
        return EX_OK
    if args.apply is None:
        for line in _report(items):
            print(_safe_text(line))
        return EX_OK
    return _apply(args, text, config, items)


def _apply(args: argparse.Namespace, text: str, config: Config, items: list[Item]) -> int:
    """`--apply DECISIONS --output FILE`: only keys of open items; anything else writes nothing."""
    if args.output is None:
        print(PREFIX + tr("--apply needs --output"), file=sys.stderr)
        return EX_USAGE
    try:
        decisions = _decisions(
            sys.stdin.read() if str(args.apply) == "-" else read_text(args.apply)
        )
        values, kept = decided(items, decisions, config.settings.kept)
    except (ValueError, KeyError, OSError) as exc:
        detail = exc.args[0] if exc.args else exc
        print(PREFIX + tr("decisions refused: {detail}", detail=detail), file=sys.stderr)
        return EX_USAGE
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


def _version() -> str:
    from meshcore_home_gateway import __version__  # noqa: PLC0415 - the package's version

    return __version__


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
    parser.add_argument("--json", action="store_true", help=tr_help("the items as JSON"))
    parser.add_argument(
        "--apply",
        type=Path,
        default=None,
        help=tr_help(
            "write the answers of a file of KEY=recommended|keep|later|export lines (- for stdin)"
        ),
    )
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument(
        "--group", default=None, help=tr_help("group that may read the file (mode 0640)")
    )
