"""The settings registry (ADR 0036): every key the parser reads has one entry, its history is true
to the parser, and its texts fit."""

from __future__ import annotations

import dataclasses
import importlib.util
import itertools
import json
import re
from pathlib import Path

import pytest

from meshcore_home_gateway import config as config_module
from meshcore_home_gateway import i18n
from meshcore_home_gateway.config import parse_config
from meshcore_home_gateway.core import settings
from meshcore_home_gateway.core.settings import REGISTRY, SAME, Effect
from tests.test_config import FULL, MINIMAL, settings_read

ROOT = Path(__file__).resolve().parent.parent
LANGUAGES = (*i18n.LANGUAGES, "xx")  # the languages this version ships, and the pseudo-language


def _value(parsed: object, key: str) -> object:
    node = parsed
    for part in key.split("."):
        node = getattr(node, part)
    if isinstance(node, frozenset | set):
        return sorted(node, key=str)
    return list(node) if isinstance(node, tuple) else node


def test_every_key_the_parser_reads_has_one_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    read = settings_read(monkeypatch, MINIMAL, FULL)
    tables = {key.rpartition(".")[0] for key in read}
    keys = {
        key for key in read if "." in key and not key.startswith("targets.") and key not in tables
    }
    assert keys == set(settings.KEYS)
    assert len(REGISTRY) == len(settings.KEYS)  # one entry each
    assert settings.answer_types() == config_module._ANSWER_TYPES


def test_every_key_is_in_its_sections_table_of_the_docs() -> None:
    found: dict[str, set[str]] = {}
    section = None
    for line in (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            match = re.fullmatch(r"## `\[([\w.]+)\]`", line)
            section = match.group(1) if match else None
        elif section and (row := re.match(r"\| ((?:`\w+`(?:, )?)+) \|", line)):
            found.setdefault(section, set()).update(re.findall(r"`(\w+)`", row.group(1)))
    for key in REGISTRY:
        table, _, name = key.key.rpartition(".")
        assert name in found.get(table, set()), key.key


def test_the_newest_default_is_what_the_parser_gives() -> None:
    """A minimal file leaves every key unset but the required ones (`None` here)."""
    parsed = parse_config(MINIMAL)
    set_by_minimal = {"radio.transport", "radio.device", "mqtt.host", "mqtt.node_id"}
    for key in REGISTRY:
        if key.key in set_by_minimal:
            continue
        assert _value(parsed, key.key) == key.default, key.key


def test_histories_are_ordered_and_say_what_changed() -> None:
    for key in REGISTRY:
        versions = [settings.version(d.since) for d in key.defaults]
        assert versions == sorted(versions), key.key
        assert len(set(versions)) == len(versions), key.key
        assert versions[0] >= settings.version(settings.FIRST), key.key
        first = key.defaults[0]
        if first.effect is not Effect.NEUTRAL:
            assert first.before is not SAME, key.key  # what behaved as the version before
        for before, after in zip(key.defaults, key.defaults[1:], strict=False):
            assert before.value != after.value, key.key


def test_the_pre_release_that_brought_a_default_is_one_of_its_release() -> None:
    """`Default.pre` (#186): only an installed pre-release from it on had the default."""
    for key in REGISTRY:
        for entry in key.defaults:
            if entry.pre is not None:
                assert settings.prerelease(entry.pre), key.key
                assert settings.version(entry.pre) == settings.version(entry.since), key.key
    check = settings.KEYS["updates.check"].defaults[-1]
    last = settings.KEYS["telemetry.last_known_days"].defaults[-1]
    assert (last.pre, check.pre) == ("2.3.0a2", "2.3.0a3")  # git show v2.3.0a1:…/settings.py


def test_a_key_whose_default_changed_recommends_the_new_default() -> None:
    for key in REGISTRY:
        changed = list(key.defaults[1:]) + (
            [key.defaults[0]] if key.defaults[0].before is not SAME else []
        )
        if not changed or key.key == "homeassistant.radio_controls":
            continue  # radio_controls: a new control on by default, nothing to recommend
        newest = changed[-1]
        assert key.recommended is not None, key.key
        assert key.recommended.value == newest.value, key.key
        assert settings.version(key.recommended.since) <= settings.version(newest.since)


def test_a_move_that_shows_more_is_never_neutral() -> None:
    """Rule 1: only a neutral move is preselected, so a move that publishes, keeps or logs more
    must not be classed neutral."""
    heard = settings.KEYS["contacts.heard_nodes"].recommended
    assert heard is not None
    assert heard.effect_from("keys") is Effect.WIDENS
    channels = settings.KEYS["messages.publish_channels"].recommended
    assert channels is not None
    assert channels.effect_from("all") is Effect.DELETES
    assert channels.effect_from("targets") is Effect.NEUTRAL
    clean = settings.KEYS["messages.clean_received"].recommended
    assert clean is not None
    assert clean.effect_from(False) is Effect.NEUTRAL  # deletes nothing stored (ADR 0034)


def test_a_recommendation_has_a_title_and_texts_that_fit() -> None:
    for key in REGISTRY:
        if key.recommended is None:
            continue
        assert key.title is not None, key.key
        for language in LANGUAGES:
            translator = i18n.translator(language)
            title = translator.render(key.title)
            reason = translator.render(key.recommended.reason)
            assert len(title) <= 60, (language, key.key, title)
            assert len(reason) <= 140, (language, key.key, reason)
            assert not re.search(r"[\t\n]", title + reason), (language, key.key)


def test_the_changes_after_a_version() -> None:
    changed = {key.key: entry.value for key, entry in settings.changed_after("2.2.1")}
    # [settings] kept changes nothing; the burst's None: derived by the gateway (#181); the last
    # known positions widen what Home Assistant shows (ADR 0035); the update check sends the
    # container's address to GitHub (ADR 0039)
    assert changed == {
        "messages.clean_received": True,
        "airtime.burst_s": None,
        "telemetry.last_known_days": 7,
        "updates.check": True,
    }
    since_2_1 = {key.key for key, _ in settings.changed_after("2.1.1")}
    assert {"contacts.heard_nodes", "homeassistant.radio_controls"} <= since_2_1
    # a pre-release counts as its release; a change that widens is asked again after one (#186)
    assert [key.key for key, _ in settings.changed_after("2.3.0rc1")] == [
        "telemetry.last_known_days",
        "updates.check",
    ]
    assert settings.changed_after("2.3.0") == []


def test_the_update_check_says_why_it_is_recommended_for_security() -> None:
    """The review files the check under security (ADR 0036): its reason says so, with what
    GitHub learns, since the summary names a security fix (ADR 0039, amended)."""
    recommended = settings.KEYS["updates.check"].recommended
    assert recommended is not None
    assert recommended.concern is settings.Concern.SECURITY
    assert recommended.reason.msgid == (
        "Shows a new version, security fixes among them, in Home Assistant; GitHub sees this "
        "home's address once a day."
    )


def test_the_docs_table_of_recommendations_is_current() -> None:
    """`python3 tools/recommendations.py` writes it from the registry."""
    path = ROOT / "tools" / "recommendations.py"
    spec = importlib.util.spec_from_file_location("recommendations_tool", path)
    assert spec is not None
    assert spec.loader is not None
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    text = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    assert tool.written(text) == text, "run python3 tools/recommendations.py"
    # each key's `How`, the registry's field that nothing else reads: who changes it
    assert "| Key | Default | Changed by | History of the default | Recommended | Why |" in text
    clean = "| `[messages] clean_received` | `true` | file | `false` (2.0.0), `true` (2.3.0) |"
    assert clean in text
    assert "| `[airtime] burst_s` | derived | gateway | `10.0` (2.0.0), derived (2.3.0) |" in text


UNRELEASED = "Unreleased"


def _sections(changelog: str) -> dict[str, str]:
    """The changelog's sections by version, newest first; `[Unreleased]` by its name."""
    parts = re.split(r"^## \[([^\]]+)\][^\n]*$", changelog, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _of(release: str, sections: dict[str, str]) -> list[str]:
    """The sections that ship `release` (X.Y.Z), oldest first: its pre-releases and itself, and
    `[Unreleased]` until its own section is there."""
    names = [
        n for n in sections if n != UNRELEASED and settings.version(n) == settings.version(release)
    ]
    if release not in sections and UNRELEASED in sections:
        names.insert(0, UNRELEASED)
    return names[::-1]


def unnamed(changelog: str, registry: tuple[settings.Key, ...] = REGISTRY) -> list[str]:
    """What the changelog does not name where it shipped (#255): a changed default, in the
    section of the pre-release that brought it (`pre`), else in its release's first section; a
    recommendation of a version after the first the review serves, in a section of its release.
    A key is named as configuration.md writes it, `[messages] clean_received`."""
    sections = _sections(changelog)
    found = []
    for key in registry:
        changes = [d for i, d in enumerate(key.defaults) if i > 0 or d.before is not SAME]
        for entry in changes:
            if entry.pre is None:
                where = _of(entry.since, sections)[:1]
            else:
                where = [entry.pre if entry.pre in sections else UNRELEASED]
            if not any(key.written in sections[n] for n in where):
                found.append(f"{key.written}: its default of {entry.since} in {where}")
        recommended = key.recommended
        if recommended is not None and recommended.since != settings.FIRST:
            where = _of(recommended.since, sections)
            if not any(key.written in sections[n] for n in where):
                found.append(f"{key.written}: its recommendation of {recommended.since} in {where}")
    return found


def test_the_changelog_names_each_changed_default_and_recommendation_where_it_shipped() -> None:
    """ADR 0036 (#255): the section of a release names every key whose default or
    recommendation changes in it, as an administrator reads it before the update; a changed
    default in the pre-release that brought it, so that a `Default` without its `pre` (the
    review would take it for one every pre-release had) shows too."""
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert unnamed(changelog) == []
    # the update check came with 2.3.0a3: its key left out of that section, or its `pre`
    third = changelog.split("## [2.3.0a3]")[1].split("## [2.3.0a2]")[0]
    hidden = changelog.replace(third, third.replace("[updates] check", "the check"))
    assert unnamed(hidden) == ["[updates] check: its default of 2.3.0 in ['2.3.0a3']"]
    check = settings.KEYS["updates.check"]
    early = dataclasses.replace(check, defaults=(dataclasses.replace(check.defaults[0], pre=None),))
    registry = tuple(early if k is check else k for k in REGISTRY)
    assert unnamed(changelog, registry) == ["[updates] check: its default of 2.3.0 in ['2.3.0a1']"]
    # a recommendation of 2.4.0 while [Unreleased] does not name it
    recommended = settings.KEYS["messages.publish_channels"].recommended
    assert recommended is not None
    later = dataclasses.replace(recommended, since="2.4.0")
    channels = dataclasses.replace(settings.KEYS["messages.publish_channels"], recommended=later)
    assert unnamed(
        changelog.replace("[messages] publish_channels", "publish_channels"), (channels,)
    ) == ["[messages] publish_channels: its recommendation of 2.4.0 in ['Unreleased']"]


def test_the_snapshot_records_the_version_of_each_newest_default() -> None:
    """The release plan refuses a default that differs from the last release's while its newest
    `Default` is not newer (#255): it reads that version from the public-interface snapshot,
    which records it for every key of the registry, and for no other setting."""
    records = json.loads((ROOT / "tests" / "public_interface.json").read_text(encoding="utf-8"))
    since = {key: r["since"] for key, r in records["config"].items() if "since" in r}
    assert since == {key.key: key.defaults[-1].since for key in REGISTRY}


def test_kept_marks() -> None:
    marks = settings.kept_marks(["contacts.heard_nodes@2.2.0", "contacts.heard_nodes@2.3.0"])
    assert marks == {"contacts.heard_nodes": "2.3.0"}
    with pytest.raises(ValueError, match="nope"):
        settings.kept_marks(["nope"])


def test_the_file_keeps_its_kept_marks() -> None:
    parsed = parse_config(MINIMAL + '[settings]\nkept = ["messages.clean_received@2.3.0"]\n')
    assert parsed.settings.kept == ("messages.clean_received@2.3.0",)
    unknown = parse_config(MINIMAL + '[settings]\nkept = ["future.key@3.1.0"]\n')
    assert unknown.settings.kept == ("future.key@3.1.0",)  # a newer version wrote it
    with pytest.raises(config_module.ConfigError, match="kept"):
        parse_config(MINIMAL + '[settings]\nkept = ["clean_received"]\n')
    assert dataclasses.replace(parsed.settings).kept == parsed.settings.kept


def test_versions_are_ordered_with_their_pre_releases() -> None:
    """For the notes after an update (ADR 0036): a pre-release comes before its release."""
    order = ["2.2.1", "2.3.0a1", "2.3.0a2", "2.3.0b1", "2.3.0rc1", "2.3.0rc2", "2.3.0", "2.3.1"]
    for earlier, later in itertools.pairwise(order):
        assert settings.newer(later, earlier), (later, earlier)
        assert not settings.newer(earlier, later), (earlier, later)
    assert not settings.newer("2.3.0a1", "2.3.0a1")
    assert settings.newer("2.3.0a1", "2.3.0.dev1")  # a suffix not used: the first pre-release
