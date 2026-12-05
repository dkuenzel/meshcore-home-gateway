"""Updates from every version (#255): the update review run without a person on the file a
version's installer leaves, from each version the changelog dates since the review's horizon.
The expectation is a rule over the registry's history, not a file kept for each version."""

from __future__ import annotations

import contextlib
import io
import re
from pathlib import Path

import pytest

from meshcore_home_gateway.cli import main
from meshcore_home_gateway.cli.common import EX_OK, EX_USAGE
from meshcore_home_gateway.cli.review import _version
from meshcore_home_gateway.config import parse_config, read_text
from meshcore_home_gateway.config_view import effective
from meshcore_home_gateway.core import settings
from meshcore_home_gateway.core.settings import ASKS_AGAIN, REGISTRY, SAME, How, Key
from tests.test_config import MINIMAL

ROOT = Path(__file__).resolve().parent.parent
_DATED = re.compile(r"^## \[([^\]]+)\] - \d{4}-\d{2}-\d{2}$", re.MULTILINE)
# every version an update can come from that the review serves: the changelog's dated
# sections, pre-releases too, from the first version of the review's horizon on
VERSIONS = [
    v
    for v in _DATED.findall((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    if settings.version(v) >= settings.version(settings.FIRST)
]
CHANGED = [key for key in REGISTRY if len(key.defaults) > 1 or key.defaults[0].before is not SAME]


def _shipped(entry: settings.Default, version: str) -> bool:
    """Whether an installation of `version` had the default `entry`: an earlier release had
    it, or `version` is its release, or a pre-release of it from the one that brought it."""
    if settings.version(entry.since) != settings.version(version):
        return settings.version(entry.since) < settings.version(version)
    return (
        not settings.prerelease(version)
        or entry.pre is None
        or not settings.newer(entry.pre, version)
    )


def _had(key: Key, version: str) -> object:
    """The behaviour an installation of `version` had where its file does not set the key:
    the newest default it shipped, or what the version before the key behaved as. SAME: the
    key is new and changes nothing."""
    shipped = [d.value for d in key.defaults if _shipped(d, version)]
    return shipped[-1] if shipped else key.defaults[0].before


def _derived(key: Key) -> bool:
    """A key the gateway decides at each installation: unset, the review cannot tell without
    the service's state whether its value changes, so it asks nothing (#181)."""
    return key.how is How.GATEWAY and key.default is None


def _consent(key: Key, version: str) -> bool:
    """Whether the move from what `version` had to this version's default needs a person's
    answer: one of the defaults it did not ship grants or widens."""
    return any(d.effect in ASKS_AGAIN for d in key.defaults if not _shipped(d, version))


def _old(key: Key, version: str) -> object:
    """The old behaviour that *Keep* writes: what `version` had, where it did not have this
    version's default; from a pre-release that had a default of its release that grants or
    widens, which is asked again, the behaviour before that default (ADR 0036,
    *Pre-releases*). SAME: no item."""
    had = _had(key, version)
    if had is SAME or had != key.default:
        return had
    entry = key.defaults[-1]
    if not settings.prerelease(version) or entry.effect not in ASKS_AGAIN:
        return SAME
    if settings.version(entry.since) != settings.version(version):
        return SAME
    index = key.defaults.index(entry)
    return key.defaults[index - 1].value if index > 0 else entry.before


def test_the_versions_an_update_can_come_from() -> None:
    assert VERSIONS[-1] == "2.0.0a1"
    assert {"2.2.0rc1", "2.2.1", "2.3.0a1", "2.3.0a2", "2.3.0a3"} <= set(VERSIONS)


def _after(tmp_path: Path, version: str, answers: str, text: str = MINIMAL) -> dict[str, object]:
    """The values in effect after `config review --unattended --apply` from `version`."""
    path, output, lines = tmp_path / "config.toml", tmp_path / "new.toml", tmp_path / "answers"
    path.write_text(text, encoding="utf-8")
    lines.write_text(answers, encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--from-version", version, "--unattended"]
    assert main([*argv, "--apply", str(lines), "--output", str(output)]) == EX_OK
    return effective(parse_config(read_text(output if output.exists() else path)))


@pytest.mark.parametrize("general", [None, "recommended"])
@pytest.mark.parametrize("version", VERSIONS)
def test_an_unattended_update_from_each_version_keeps_what_needs_consent(
    tmp_path: Path, version: str, general: str | None
) -> None:
    """ADR 0036, *Unattended runs*, for the file each version's installer leaves: the file
    loads; a changed default that grants or widens stays as the version had it, and the others
    change, as released."""
    after = _after(tmp_path, version, "" if general is None else f"review={general}\n")
    for key in CHANGED:
        had = _had(key, version)
        consent = had is not SAME and not _derived(key) and _consent(key, version)
        assert after[key.key] == (had if consent else key.default), (key.key, version)


@pytest.mark.parametrize("version", VERSIONS)
def test_review_keep_from_each_version_writes_the_old_behaviour(
    tmp_path: Path, version: str
) -> None:
    """`review=keep` writes the old behaviour of each changed default the review asks about
    and marks it kept; a key the gateway derives is no item without the service's state."""
    after = _after(tmp_path, version, "review=keep\n")
    expected = {key.key: _old(key, version) for key in CHANGED if not _derived(key)}
    for key in CHANGED:
        old = expected.get(key.key, SAME)
        assert after[key.key] == (key.default if old is SAME else old), (key.key, version)
    marks = {mark.partition("@")[0] for mark in after["settings.kept"]}  # type: ignore[attr-defined]
    assert marks == {key for key, old in expected.items() if old is not SAME}, version


def _run(tmp_path: Path, text: str, version: str, answers: str = "") -> tuple[str, str | None]:
    """`config review --unattended --apply` on `text`: its output and the file it wrote."""
    path, output, lines = tmp_path / "config.toml", tmp_path / "new.toml", tmp_path / "answers"
    path.write_text(text, encoding="utf-8")
    lines.write_text(answers, encoding="utf-8")
    output.unlink(missing_ok=True)
    argv = ["config", "review", "--config", str(path), "--from-version", version, "--unattended"]
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert main([*argv, "--apply", str(lines), "--output", str(output)]) == EX_OK
    return out.getvalue(), read_text(output) if output.exists() else None


def test_answers_that_change_no_line_write_no_file(tmp_path: Path) -> None:
    """ADR 0036: a file is written only when an answer writes. Taking a changed default that
    the file does not set leaves the key unset, so a run that does only that keeps the file
    with its comments, and so does the same review run again on what it wrote."""
    text = "# the gateway of Alice and Bob\n" + MINIMAL
    out, written = _run(tmp_path, text, "2.3.0a3")  # the pre-release had both new defaults
    assert written is None, written
    assert "nothing to write" in out
    out, written = _run(tmp_path, text, "2.2.1")  # writes the old values that need consent
    assert written is not None
    assert (_run(tmp_path, written, "2.2.1")[1], _run(tmp_path, written, _version())[1]) == (
        None,
        None,
    )


def test_an_answers_file_passed_again_skips_the_questions_it_answered(tmp_path: Path) -> None:
    """ADR 0036 (amended 2026-12-05): an installation's answers file is passed again at each
    update, so a `review.KEY` line for a key the review asks about, but not in this run, waits
    for the next one, with a line in the log; a key the review never asks about, a typo, still
    stops the run before anything is written."""
    text = MINIMAL + '[contacts]\nheard_nodes = "keys"\n'
    answers = "review.contacts.heard_nodes=keep\n"
    out, written = _run(tmp_path, text, "2.2.1", answers)
    assert written is not None
    assert parse_config(written).settings.kept == ("contacts.heard_nodes@2.2.0",)
    out, again = _run(tmp_path, written, _version(), answers)
    assert again is None
    assert "review: review.contacts.heard_nodes answers no question of this review" in out
    path, lines = tmp_path / "config.toml", tmp_path / "answers"
    lines.write_text(answers + "review.mqtt.host=keep\n", encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--from-version", "2.2.1", "--unattended"]
    with contextlib.redirect_stderr(io.StringIO()) as err:
        status = main([*argv, "--apply", str(lines), "--output", str(tmp_path / "x.toml")])
    assert (status, "mqtt.host" in err.getvalue()) == (EX_USAGE, True)
    assert not (tmp_path / "x.toml").exists()
