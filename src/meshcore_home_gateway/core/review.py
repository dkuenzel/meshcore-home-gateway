"""The update review (ADR 0036): what a version recommends or changed, against one configuration
file. Pure: the caller gives the keys the file sets, the values in effect and the installed
version; `config review` (the command line) reads the file and writes the answers back."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from meshcore_home_gateway.core import settings
from meshcore_home_gateway.core.settings import ASKS_AGAIN, WEIGHT, Context, Effect, How, Key


class Kind(StrEnum):
    CHANGES_NOW = "changes_now"  # a default changed; the file does not set the key
    DEVIATES = "deviates"  # the file sets another value than the recommended one
    OFFERED = "offered"  # the file does not set the key; the default is not the recommended one


class Answer(StrEnum):
    RECOMMENDED = "recommended"  # take the recommended value, or the new behaviour
    KEEP = "keep"  # keep mine (marked kept), or the old behaviour (written)
    LATER = "later"  # ask again at the next review


@dataclass(frozen=True, slots=True)
class Item:
    key: Key
    kind: Kind
    current: object  # the value in effect
    proposed: object  # what taking it gives: the recommended value or the new default
    effect: Effect  # of taking it
    old: object = None  # changes_now: the default before, which "keep" writes
    since: str = ""  # the recommendation's or the change's version, for a kept mark
    early: bool = False  # changes_now: the installed pre-release already had the new default

    @property
    def answers(self) -> tuple[Answer, ...]:
        """The answers this item takes, in the order they are offered."""
        if self.kind is Kind.CHANGES_NOW:
            return (Answer.RECOMMENDED, Answer.KEEP)
        return (Answer.RECOMMENDED, Answer.KEEP, Answer.LATER)

    @property
    def preselected(self) -> Answer:
        """Rule 1: the answer that leaves the value in effect, unless taking the recommended
        value is neutral: so the recommended one for a neutral item, and for a changed default
        the installed pre-release already had (`early`); otherwise *Keep*."""
        return Answer.RECOMMENDED if self.effect is Effect.NEUTRAL or self.early else Answer.KEEP


def review(
    file: Mapping[str, object],
    effective: Mapping[str, object],
    installed: str | None,
    kept: Iterable[str] = (),
    derived: Mapping[str, object] | None = None,
) -> list[Item]:
    """The items of a review: `file` holds the keys the file sets, `effective` every value in
    effect, `installed` the version the update comes from (None: no changed defaults), `kept`
    the file's `[settings] kept` entries, `derived` what a key the gateway decides (a default of
    None, `How.GATEWAY`) gives at this installation, where it is known: its changed default is an
    item only when that differs from the old default (the burst, #181)."""
    marks = settings.kept_marks(kept)
    context = Context(effective)
    changed = {k.key: d for k, d in settings.changed_after(installed)} if installed else {}
    early = installed is not None and settings.prerelease(installed)
    items: list[Item] = []
    for key in settings.REGISTRY:
        current = effective.get(key.key)
        entry = changed.get(key.key)
        if entry is not None and key.key not in file:
            old, new = _before(key, entry), entry.value
            if new is None and key.how is How.GATEWAY:
                new = (derived or {}).get(key.key, old)  # unknown: no item
            if old != new:
                had = early and _had(entry, installed or "")
                items.append(
                    Item(
                        key,
                        Kind.CHANGES_NOW,
                        current,
                        new,
                        entry.effect,
                        old,
                        entry.since,
                        early=had,
                    )
                )
            continue
        recommended = key.recommended
        if recommended is None or current == recommended.value or not recommended.applies(context):
            continue
        mark = marks.get(key.key)
        if mark is not None and settings.version(mark) >= settings.version(recommended.since):
            # Keep answered in a pre-release of the mark's release does not end a question that
            # grants or widens: the pre-release counts as the release before it (ADR 0036)
            same = settings.version(mark) == settings.version(installed or "0.0.0")
            if not (early and same and recommended.effect_from(current) in ASKS_AGAIN):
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


def _had(entry: settings.Default, installed: str) -> bool:
    """Whether the installed pre-release already had the default `entry`: a pre-release of its
    release, from the one that brought it on (#186)."""
    if settings.version(entry.since) != settings.version(installed):
        return False
    return entry.pre is None or not settings.newer(entry.pre, installed)


def _before(key: Key, entry: settings.Default) -> object:
    """The default before `entry`: the entry before it, or what behaved as the version before
    the key."""
    index = key.defaults.index(entry)
    return key.defaults[index - 1].value if index > 0 else entry.before


def decided(
    items: Iterable[Item],
    decisions: Mapping[str, Answer],
    kept: Iterable[str],
    unmarked: Collection[str] = (),
) -> tuple[dict[str, object | None], list[str]]:
    """What the answers change: each key's new value (None: remove the line, so the file follows
    the default) and the new `[settings] kept`. Only keys of open items may be decided. *Keep*
    of a changed default writes the old value and marks it kept, except for a key in
    `unmarked`, whose old value an unattended run wrote without a person's answer (rule 3)."""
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
        others = [m for m in marks if not m.startswith(f"{key}@")]
        if answer is Answer.RECOMMENDED:
            # rule 6: taking a value equal to the default removes the line, and its kept mark; a
            # changed default is taken as the file is: the key unset (a derived one, too)
            new = item.kind is Kind.CHANGES_NOW or item.proposed == item.key.default
            values[key] = None if new else item.proposed
            marks = others
        elif answer is Answer.KEEP:
            if item.kind is Kind.CHANGES_NOW:
                values[key] = item.old  # the old behaviour, written
            covered = settings.kept_marks(m for m in marks if m.startswith(f"{key}@"))
            # a mark that covers it already, one asked again by a pre-release, keeps its place
            if key not in unmarked and not _covers(covered.get(key), item.since):
                marks = [*others, f"{key}@{item.since}"]  # rule 5
    return values, marks


def _covers(mark: str | None, since: str) -> bool:
    return mark is not None and settings.version(mark) >= settings.version(since)


def unattended(
    items: Iterable[Item],
    general: Answer | None,
    named: Mapping[str, Answer],
    versions: Mapping[str, str],
) -> tuple[dict[str, Answer], set[str]]:
    """The answers of a run without a person (rules 2 to 4, the table of *Unattended runs*):
    `general` is the answers file's `review`, `named` its `review.KEY` lines, `versions` the
    version a `review.KEY=WORD@X.Y.Z` line names. Returns the decisions for `decided` and the
    keys whose old value is written without a kept mark; an item left out stays as it is, and
    nothing records it. An answers file is passed again at each update, so a line for a key the
    review asks about, but not in this run, waits for the next (`asked_about`); one the review
    never asks about stops the run. A line that names a version answers the question of that
    version only (`unanswered`): the rules decide another as if the line were absent.
    `versions` has no default, so that no caller passes such lines as lines without one."""
    items = list(items)
    unknown = sorted(set(named) - {item.key.key for item in items} - asked_about())
    if unknown:
        raise KeyError(", ".join(unknown))
    other = {item.key.key for item in unanswered(items, versions)}
    decisions: dict[str, Answer] = {}
    unmarked: set[str] = set()
    for item in items:
        key = item.key.key
        if key in named and key not in other:
            decisions[key] = named[key]
        elif general is Answer.KEEP:
            decisions[key] = Answer.KEEP
        elif item.kind is Kind.CHANGES_NOW:
            if item.effect in ASKS_AGAIN and not item.early:
                decisions[key] = Answer.KEEP  # rule 3: the old value, not kept
                unmarked.add(key)
            else:  # as released; from a pre-release, the value it had
                decisions[key] = Answer.RECOMMENDED
        elif general is Answer.RECOMMENDED and item.effect is Effect.NEUTRAL:
            decisions[key] = Answer.RECOMMENDED  # rule 4: neutral items only
    return decisions, unmarked


def unanswered(items: Iterable[Item], versions: Mapping[str, str]) -> list[Item]:
    """The items whose key a `review.KEY=WORD@X.Y.Z` line names with another version than that
    of their question (`since`). Such a line answers the question of its version only (#281):
    an answers file is passed again at each update, and an answer written for one release's
    question must not consent to a later one's grants, as rule 4 keeps `review=recommended`
    from doing; nor does it answer an earlier one, which it was not written for."""
    return [
        item
        for item in items
        if item.key.key in versions
        and settings.version(versions[item.key.key]) != settings.version(item.since)
    ]


def asked_about() -> set[str]:
    """The keys a review can ask about: those with a recommendation or a changed default."""
    return {
        key.key
        for key in settings.REGISTRY
        if key.recommended is not None
        or len(key.defaults) > 1
        or key.defaults[0].before is not settings.SAME
    }
