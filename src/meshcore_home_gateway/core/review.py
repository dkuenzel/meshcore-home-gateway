"""The update review (ADR 0036): what a version recommends or changed, against one configuration
file. Pure: the caller gives the keys the file sets, the values in effect and the installed
version; `config review` (the command line) reads the file and writes the answers back."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from meshcore_home_gateway.core import settings
from meshcore_home_gateway.core.settings import WEIGHT, Context, Effect, Key


class Kind(StrEnum):
    CHANGES_NOW = "changes_now"  # a default changed; the file does not set the key
    DEVIATES = "deviates"  # the file sets another value than the recommended one
    OFFERED = "offered"  # the file does not set the key; the default is not the recommended one


class Answer(StrEnum):
    RECOMMENDED = "recommended"  # take the recommended value, or the new behaviour
    KEEP = "keep"  # keep mine (marked kept), or the old behaviour (written)
    LATER = "later"  # ask again at the next review
    EXPORT = "export"  # export the data first, then take it (an item that deletes)


@dataclass(frozen=True, slots=True)
class Item:
    key: Key
    kind: Kind
    current: object  # the value in effect
    proposed: object  # what taking it gives: the recommended value or the new default
    effect: Effect  # of taking it
    old: object = None  # changes_now: the default before, which "keep" writes
    since: str = ""  # the recommendation's or the change's version, for a kept mark

    @property
    def answers(self) -> tuple[Answer, ...]:
        """The answers this item takes, in the order they are offered."""
        words: tuple[Answer, ...]
        if self.kind is Kind.CHANGES_NOW:
            words = (Answer.RECOMMENDED, Answer.KEEP)
        else:
            words = (Answer.RECOMMENDED, Answer.KEEP, Answer.LATER)
        return (*words, Answer.EXPORT) if self.effect is Effect.DELETES else words

    @property
    def preselected(self) -> Answer:
        """Rule 1: the recommended value only when taking it is neutral; before a deletion the
        release decided, *Export first*; otherwise *Keep*."""
        if self.effect is Effect.NEUTRAL:
            return Answer.RECOMMENDED
        if self.effect is Effect.DELETES and self.kind is Kind.CHANGES_NOW:
            return Answer.EXPORT
        return Answer.KEEP


def review(
    file: Mapping[str, object],
    effective: Mapping[str, object],
    installed: str | None,
    kept: Iterable[str] = (),
) -> list[Item]:
    """The items of a review: `file` holds the keys the file sets, `effective` every value in
    effect, `installed` the version the update comes from (None: no changed defaults), `kept`
    the file's `[settings] kept` entries."""
    marks = settings.kept_marks(kept)
    context = Context(effective)
    changed = {k.key: d for k, d in settings.changed_after(installed)} if installed else {}
    items: list[Item] = []
    for key in settings.REGISTRY:
        current = effective.get(key.key)
        entry = changed.get(key.key)
        if entry is not None and key.key not in file:
            old = _before(key, entry)
            if old != entry.value:
                items.append(
                    Item(
                        key, Kind.CHANGES_NOW, current, entry.value, entry.effect, old, entry.since
                    )
                )
            continue
        recommended = key.recommended
        if recommended is None or current == recommended.value or not recommended.applies(context):
            continue
        mark = marks.get(key.key)
        if mark is not None and settings.version(mark) >= settings.version(recommended.since):
            continue
        kind = Kind.DEVIATES if key.key in file else Kind.OFFERED
        items.append(
            Item(
                key,
                kind,
                current,
                recommended.value,
                recommended.effect_from(current),
                since=recommended.since,
            )
        )
    return sorted(items, key=lambda i: WEIGHT[i.effect])


def _before(key: Key, entry: settings.Default) -> object:
    """The default before `entry`: the entry before it, or what behaved as the version before
    the key."""
    index = key.defaults.index(entry)
    return key.defaults[index - 1].value if index > 0 else entry.before


def decided(
    items: Iterable[Item], decisions: Mapping[str, Answer], kept: Iterable[str]
) -> tuple[dict[str, object | None], list[str]]:
    """What the answers change: each key's new value (None: remove the line, so the file follows
    the default) and the new `[settings] kept`. Only keys of open items may be decided."""
    by_key = {item.key.key: item for item in items}
    unknown = sorted(set(decisions) - set(by_key))
    if unknown:
        raise KeyError(", ".join(unknown))
    values: dict[str, object | None] = {}
    marks = list(kept)
    for key, answer in decisions.items():
        item = by_key[key]
        if answer not in item.answers:
            raise ValueError(f"{key}={answer}")
        if answer in (Answer.RECOMMENDED, Answer.EXPORT):
            # rule 6: taking a value equal to the default removes the line, and its kept mark
            values[key] = None if item.proposed == item.key.default else item.proposed
            marks = [m for m in marks if not m.startswith(f"{key}@")]
        elif answer is Answer.KEEP:
            if item.kind is Kind.CHANGES_NOW:
                values[key] = item.old  # the old behaviour, written
            else:
                marks = [m for m in marks if not m.startswith(f"{key}@")]
                marks.append(f"{key}@{item.since}")  # rule 5
    return values, marks
