"""Updates from every version (#255): the update review run without a person on the file a
version's installer leaves, from each version the changelog dates since the review's horizon.
The expectation is a rule over the registry's history, not a file kept for each version."""

from __future__ import annotations

import contextlib
import io
import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from meshcore_home_gateway.cli import main
from meshcore_home_gateway.cli.common import EX_OK, EX_USAGE
from meshcore_home_gateway.cli.review import _version, file_keys
from meshcore_home_gateway.config import parse_config, read_text
from meshcore_home_gateway.config_view import effective, review_section
from meshcore_home_gateway.core import settings as registry
from meshcore_home_gateway.core.review import Answer, review
from meshcore_home_gateway.core.settings import ASKS_AGAIN, REGISTRY, SAME, How, Key
from tests.test_config import MINIMAL

ROOT = Path(__file__).resolve().parent.parent
_DATED = re.compile(r"^## \[([^\]]+)\] - \d{4}-\d{2}-\d{2}$", re.MULTILINE)
# every version an update can come from that the review serves: the changelog's dated
# sections, pre-releases too, from the first version of the review's horizon on
VERSIONS = [
    v
    for v in _DATED.findall((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    if registry.version(v) >= registry.version(registry.FIRST)
]
CHANGED = [key for key in REGISTRY if len(key.defaults) > 1 or key.defaults[0].before is not SAME]


def _shipped(entry: registry.Default, version: str) -> bool:
    """Whether an installation of `version` had the default `entry`: an earlier release had
    it, or `version` is its release, or a pre-release of it from the one that brought it."""
    if registry.version(entry.since) != registry.version(version):
        return registry.version(entry.since) < registry.version(version)
    return (
        not registry.prerelease(version)
        or entry.pre is None
        or not registry.newer(entry.pre, version)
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
    if not registry.prerelease(version) or entry.effect not in ASKS_AGAIN:
        return SAME
    if registry.version(entry.since) != registry.version(version):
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
    out, again = _run(tmp_path, written, _version(), "review.contacts.heard_nodes=keep@2.2.0\n")
    assert again is None  # with its version, too, which it names (#281)
    assert (
        "review: review.contacts.heard_nodes=keep@2.2.0 answers no question of this review; it "
        "waits for the question of 2.2.0\n"
    ) in out


def _asked_again(monkeypatch: pytest.MonkeyPatch, key: str, since: str) -> None:
    """A later release's question about `key`: its recommendation as of `since`."""
    asked = [
        replace(k, recommended=replace(k.recommended, since=since))
        if k.key == key and k.recommended is not None
        else k
        for k in REGISTRY
    ]
    monkeypatch.setattr(registry, "REGISTRY", tuple(asked))


def test_a_versioned_line_answers_only_the_question_of_its_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#281 (the maintainer, 2026-12-05): an answers file's line written for one question,
    `review.messages.publish_channels=recommended@2.0.0`, takes that one; once a later release
    asks about the key again, with an answer that deletes as well, it does not: the item stays
    open, and the log names the line and why; so does a later recommendation that widens, also
    beside `review=recommended`. A line without a version answers every question of its key, as
    before, and of two lines of one key the last counts; a neutral question of another version
    is decided as if the line were absent, so `review=recommended` takes it."""
    text = MINIMAL + '[messages]\npublish_channels = "all"\n'
    versioned = "review.messages.publish_channels=recommended@2.0.0\n"
    out, written = _run(tmp_path, text, "2.2.1", versioned)
    assert written is not None
    assert parse_config(written).messages.publish_channels == "targets"
    assert "publish_channels" not in out
    _asked_again(monkeypatch, "messages.publish_channels", "2.4.0")
    out, written = _run(tmp_path, text, "2.2.1", versioned)
    assert written is not None  # the two defaults of 2.3 that widen, written old (rule 3)
    assert parse_config(written).messages.publish_channels == "all"
    assert (
        "review: review.messages.publish_channels=recommended@2.0.0 answers the question of "
        "2.0.0, not this one of 2.4.0; decided as if the line were absent\n"
    ) in out
    assert (
        'review: [messages] publish_channels is "all", recommended "targets" since 2.4.0 '
        "(privacy); unchanged. Decide with the installer's --review in a terminal, or "
        "review.messages.publish_channels=recommended@2.4.0 in --answers\n"
    ) in out
    plain = "review.messages.publish_channels=recommended\n"
    _, written = _run(tmp_path, text, "2.2.1", plain)
    assert parse_config(written or text).messages.publish_channels == "targets"
    # two lines of one key: the last one counts, its version too
    for lines, value in ((versioned + plain, "targets"), (plain + versioned, "all")):
        _, written = _run(tmp_path, text, "2.2.1", lines)
        assert parse_config(written or text).messages.publish_channels == value, lines
    # a later recommendation that widens, with review=recommended too: open, as without the line
    wide = MINIMAL + '[contacts]\nheard_nodes = "keys"\n'
    earlier = "review=recommended\nreview.contacts.heard_nodes=recommended@2.2.0\n"
    _, written = _run(tmp_path, wide, "2.2.1", earlier)
    assert parse_config(written or wide).contacts.heard_nodes == "full"
    _asked_again(monkeypatch, "contacts.heard_nodes", "2.4.0")
    out, written = _run(tmp_path, wide, "2.2.1", earlier)
    assert parse_config(written or wide).contacts.heard_nodes == "keys"
    assert "review.contacts.heard_nodes=recommended@2.2.0 answers the question of 2.2.0" in out
    neutral = MINIMAL + "[messages]\nclean_received = false\n"
    newer = "review.messages.clean_received=keep@2.4.0\n"  # newer than its question
    for general, taken in (("", False), ("review=recommended\n", True)):
        out, written = _run(tmp_path, neutral, "2.2.1", general + newer)
        assert parse_config(written or neutral).messages.clean_received is taken, general
        assert "review.messages.clean_received=keep@2.4.0 answers the question of 2.4.0" in out


# The properties (#255): random files, versions and answers. No example database in the checkout.
PROPERTY = settings(
    database=None,
    deadline=None,
    max_examples=60,
    print_blob=True,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
HEX = "0123456789abcdef"
TOKEN = st.text(alphabet=HEX, min_size=16, max_size=16)
# a value for each key the review asks about, from the values the parser accepts
CHOSEN = {
    "messages.publish_channels": st.sampled_from(["all", "targets"]),
    "messages.clean_received": st.booleans(),
    "airtime.burst_s": st.sampled_from([5.0, 10.0, 30.0, 3600.0]),
    "contacts.heard_nodes": st.sampled_from(["full", "keys", "off"]),
    "telemetry.last_known_days": st.integers(0, 30),
    "diagnostics.publish_rx_log": st.booleans(),
    "diagnostics.log_level": st.sampled_from(["debug", "info", "warning", "error"]),
    "updates.check": st.booleans(),
    "homeassistant.radio_controls": st.booleans(),
}
MARKS = st.lists(
    st.builds("{}@{}".format, st.sampled_from(sorted(CHOSEN)), st.sampled_from(["2.0.0", "2.3.0"])),
    max_size=3,
    unique=True,
)
FROM = st.sampled_from([*VERSIONS, None])


def _file(
    chosen: dict[str, object], marks: list[str], secrets: dict[str, str] | None = None
) -> str:
    """A configuration file with the chosen values and kept marks; with `secrets`, the broker's
    user and password, the hosts, file paths and a sender's key are those tokens."""
    s = secrets or dict.fromkeys(
        ("radio", "broker", "user", "password", "ca", "codes", "key"), "0" * 16
    )
    tables: dict[str, dict[str, object]] = {
        "radio": {"transport": "tcp", "host": f"{s['radio']}.example.org"},
        "mqtt": {
            "host": f"{s['broker']}.example.org",
            "node_id": "radio1",
            "username": s["user"],
            "password": s["password"],
            "tls": True,
            "ca_file": f"/etc/ssl/{s['ca']}.pem",
        },
        "commands": {"senders": [s["key"] * 4], "codes_file": f"/etc/meshcore/{s['codes']}"},
    }
    tables["radio"]["tcp_unauthenticated"] = True
    for key, value in chosen.items():
        table, _, name = key.rpartition(".")
        tables.setdefault(table, {})[name] = value
    if marks:
        tables["settings"] = {"kept": marks}
    return "".join(
        f"[{table}]\n" + "".join(f"{name} = {json.dumps(value)}\n" for name, value in rows.items())
        for table, rows in tables.items()
    )


def _main(argv: list[str]) -> tuple[int, str]:
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
        status = main(argv)
    return status, out.getvalue()


@PROPERTY
@given(
    chosen=st.fixed_dictionaries({}, optional=CHOSEN),
    marks=MARKS,
    version=FROM,
    secrets=st.fixed_dictionaries(
        dict.fromkeys(("radio", "broker", "user", "password", "ca", "codes"), TOKEN)
        | {"key": TOKEN}
    ),
)
def test_no_secret_reaches_what_the_review_prints(
    tmp_path: Path,
    *,
    chosen: dict[str, object],
    marks: list[str],
    version: str | None,
    secrets: dict[str, str],
) -> None:
    """ADR 0036: the review prints codes, keys and the values of the settings it asks about;
    never the broker's user or password, a host, a file path or a sender's key, in the report,
    `--json`, `--list`, `--plan`, the log of an unattended run, or the `config` document's
    `review` section."""
    text = _file(chosen, marks, secrets)
    path, lines, output = tmp_path / "config.toml", tmp_path / "answers", tmp_path / "new.toml"
    path.write_text(text, encoding="utf-8")
    config = parse_config(text)
    items = review(file_keys(text), effective(config), version, config.settings.kept)
    lines.write_text("".join(f"review.{i.key.key}={i.preselected}\n" for i in items))
    argv = ["config", "review", "--config", str(path)]
    if version is not None:
        argv += ["--from-version", version]
    printed = [json.dumps(review_section(config))]
    for mode in ([], ["--json"], ["--list"], ["--plan", str(lines)]):
        status, out = _main([*argv, *mode])
        assert status == EX_OK, out
        printed.append(out)
    unattended = ["--unattended", "--apply", str(lines), "--output", str(output)]
    printed.append(_main([*argv, *unattended])[1])
    for token in secrets.values():
        assert not any(token in out or token.upper() in out for out in printed), token


ANSWERS = st.sampled_from(["recommended", "keep", "later"])


@PROPERTY
@given(
    chosen=st.fixed_dictionaries({}, optional=CHOSEN),
    marks=MARKS,
    version=FROM,
    general=st.sampled_from([None, "recommended", "keep", "later"]),
    named=st.dictionaries(st.sampled_from(sorted(CHOSEN)), ANSWERS),
    asked=st.sampled_from([None, "item", "2.0.0", "2.4.0"]),
)
# a pre-release asks again what its release's marks cover; keeping it again keeps the file
@example(
    chosen={"diagnostics.log_level": "debug"},
    marks=[],
    version="2.3.0a3",
    general="keep",
    named={},
    asked=None,
)
def test_applying_a_review_again_changes_nothing(
    tmp_path: Path,
    *,
    chosen: dict[str, object],
    marks: list[str],
    version: str | None,
    general: str | None,
    named: dict[str, str],
    asked: str | None,
) -> None:
    """ADR 0036: `config review --unattended --apply` with an installation's answers, run
    again on the file it wrote, writes nothing. Again from this version: the file a review
    writes goes with it, since the installer puts it in place with the new program and puts the
    old one back when the update stops. `asked`: the version each `review.KEY` line names
    (#281), the one of its item's question or another, or none."""
    text = _file(chosen, marks)
    config = parse_config(text)
    kept = config.settings.kept
    items = {i.key.key: i for i in review(file_keys(text), effective(config), version, kept)}
    named = {
        key: word
        for key, word in named.items()
        if key in items and Answer(word) in items[key].answers
    }
    since = {key: items[key].since if asked == "item" else asked for key in named}
    answers = "".join(
        f"review.{key}={word}" + ("" if since[key] is None else f"@{since[key]}") + "\n"
        for key, word in named.items()
    )
    answers += "" if general is None else f"review={general}\n"
    first = _run(tmp_path, text, version or _version(), answers)[1]
    if first is None:
        return
    out, written = _run(tmp_path, first, _version(), answers)
    assert written is None, out
