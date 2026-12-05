"""The update review (ADR 0036): its items by the consent rules, and `config review`."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from meshcore_home_gateway import history as history_module
from meshcore_home_gateway import i18n
from meshcore_home_gateway.cli import main
from meshcore_home_gateway.cli import review as cli_review
from meshcore_home_gateway.cli.common import EX_CONFIG, EX_OK, EX_USAGE, _speaking
from meshcore_home_gateway.cli.review import HISTORY_FILE, _version
from meshcore_home_gateway.config import parse_config, read_text
from meshcore_home_gateway.config_view import effective, review_section
from meshcore_home_gateway.core import settings
from meshcore_home_gateway.core.review import (
    Answer,
    Item,
    Kind,
    decided,
    review,
    unanswered,
    unattended,
)
from meshcore_home_gateway.core.settings import REGISTRY, Effect
from meshcore_home_gateway.history import CHANNELS_TO_FORGET, History
from meshcore_home_gateway.inbox import published_channels
from meshcore_home_gateway.views import HistoryEntry
from tests.dialog_texts import reflow, text_width
from tests.hostile_corpus import HOSTILE

T = 1_800_000_000.0
ROOT = Path(__file__).resolve().parent.parent

BASE = (
    '[radio]\ntransport = "tcp"\nhost = "192.0.2.10"\ntcp_unauthenticated = true\n'
    '[mqtt]\nhost = "broker.example.org"\nnode_id = "radio1"\ninsecure = true\n'
)
DEFAULTS = {
    "messages.clean_received": True,
    "contacts.heard_nodes": "full",
    "messages.publish_channels": "targets",
    "diagnostics.log_level": "info",
    "diagnostics.publish_rx_log": False,
}


def _items(  # type: ignore[no-untyped-def]
    file: Mapping[str, object], installed: str | None = "2.2.1", kept: tuple[str, ...] = ()
):
    return {i.key.key: i for i in review(file, {**DEFAULTS, **file}, installed, kept)}


def test_a_changed_default_the_file_does_not_set_changes_now() -> None:
    """The first item of 2.3 (ADR 0034): neutral, so taking it is preselected."""
    item = _items({})["messages.clean_received"]
    assert (item.kind, item.old, item.proposed, item.effect) == (
        Kind.CHANGES_NOW,
        False,
        True,
        Effect.NEUTRAL,
    )
    assert item.preselected is Answer.RECOMMENDED
    assert item.answers == (Answer.RECOMMENDED, Answer.KEEP)
    assert "messages.clean_received" not in _items({}, installed="2.3.0")
    assert "messages.clean_received" not in _items({}, installed=None)


def test_a_file_that_sets_the_old_value_deviates() -> None:
    item = _items({"messages.clean_received": False})["messages.clean_received"]
    assert (item.kind, item.preselected) == (Kind.DEVIATES, Answer.RECOMMENDED)
    assert Answer.LATER in item.answers


def test_a_move_that_widens_or_deletes_is_never_preselected() -> None:
    """Rule 1."""
    heard = _items({"contacts.heard_nodes": "keys"}, installed="2.2.1")["contacts.heard_nodes"]
    assert (heard.effect, heard.preselected) == (Effect.WIDENS, Answer.KEEP)
    channels = _items({"messages.publish_channels": "all"})["messages.publish_channels"]
    assert (channels.effect, channels.preselected) == (Effect.DELETES, Answer.KEEP)


def test_an_item_that_deletes_offers_the_answers_of_its_kind() -> None:
    """ADR 0036: no answer exports. Taking an item that deletes is a choice like the others,
    with *Keep* preselected, also for a default the release changed; the way to a copy is in
    configuration.md, behind the item's More link."""
    channels = _items({"messages.publish_channels": "all"})["messages.publish_channels"]
    assert channels.answers == (Answer.RECOMMENDED, Answer.KEEP, Answer.LATER)
    changed = Item(channels.key, Kind.CHANGES_NOW, "all", "targets", Effect.DELETES, "all", "2.3.0")
    assert changed.answers == (Answer.RECOMMENDED, Answer.KEEP)
    assert changed.preselected is Answer.KEEP
    assert "export" not in {answer.value for answer in Answer}


def test_export_is_no_answer_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--apply` and `--plan` refuse `KEY=export`, and an unattended `--apply` refuses
    `review.KEY=export`: exit 2, and no file is written."""
    path, output = tmp_path / "config.toml", tmp_path / "new.toml"
    path.write_text(BASE + '[messages]\npublish_channels = "all"\n', encoding="utf-8")
    decisions = tmp_path / "decisions"
    argv = ["config", "review", "--config", str(path), "--from-version", "2.2.1"]
    decisions.write_text("messages.publish_channels=export\n", encoding="utf-8")
    assert main([*argv, "--apply", str(decisions), "--output", str(output)]) == EX_USAGE
    assert main([*argv, "--plan", str(decisions)]) == EX_USAGE
    decisions.write_text("review.messages.publish_channels=export\n", encoding="utf-8")
    unattended_apply = [*argv, "--apply", str(decisions), "--unattended", "--output", str(output)]
    assert main(unattended_apply) == EX_USAGE
    assert not output.exists()
    assert "export" not in capsys.readouterr().out


def test_the_item_that_deletes_says_how_many_messages_its_start_deletes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With --state-dir the effect line names the count `deleted_rows` gives."""
    history = History.open(tmp_path / HISTORY_FILE)
    assert history is not None
    for n in range(3):
        history.add_message(HistoryEntry(T + n, "in", "channel", f"{n}", channel_index=1))
    history.close()
    path = tmp_path / "config.toml"
    path.write_text(BASE + '[messages]\npublish_channels = "all"\n', encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--from-version", "2.2.1"]
    assert main([*argv, "--state-dir", str(tmp_path), "--list"]) == EX_OK
    (item,) = [
        line.split("\t")
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("item\tmessages.publish_channels\t")
    ]
    assert "Taking it deletes 3 stored messages at the next start." in item[6].replace("\\n", " ")


def test_a_kept_mark_hides_its_recommendation_up_to_its_version() -> None:
    file = {"messages.clean_received": False}
    assert "messages.clean_received" not in _items(file, kept=("messages.clean_received@2.3.0",))
    assert "messages.clean_received" in _items(file, kept=("messages.clean_received@2.2.0",))


def test_a_kept_mark_of_its_release_asks_again_while_a_pre_release_is_installed() -> None:
    """ADR 0036, Pre-releases: an installed pre-release counts as the release before it for what
    grants or widens, so *Keep* answered in a pre-release does not end the question at the
    release; a neutral recommendation stays kept, and so does one kept in a release."""
    kept = ("telemetry.last_known_days@2.3.0", "messages.clean_received@2.3.0")
    file = {"telemetry.last_known_days": 0, "messages.clean_received": False}
    for installed in ("2.3.0a1", "2.3.0rc1"):
        items = _items(file, installed=installed, kept=kept)
        item = items["telemetry.last_known_days"]
        assert (item.kind, item.effect, item.preselected) == (
            Kind.DEVIATES,
            Effect.WIDENS,
            Answer.KEEP,
        )
        assert "messages.clean_received" not in items  # neutral: kept
    for other in ("2.3.0", "2.3.1", "2.2.1", None):
        assert "telemetry.last_known_days" not in _items(file, installed=other, kept=kept)
    early = ("telemetry.last_known_days@2.2.0",)  # a mark of an older release: asked anyway
    assert "telemetry.last_known_days" in _items(file, installed="2.3.0", kept=early)


def test_a_recommendation_that_does_not_apply_is_not_asked() -> None:
    """log_level is asked only while the file has "debug"."""
    assert "diagnostics.log_level" not in _items({"diagnostics.log_level": "warning"})
    assert "diagnostics.log_level" in _items({"diagnostics.log_level": "debug"})


def test_answers_write_values_and_kept_marks() -> None:
    items = list(
        _items({"messages.clean_received": False, "diagnostics.log_level": "debug"}).values()
    )
    values, kept = decided(
        items,
        {"messages.clean_received": Answer.KEEP, "diagnostics.log_level": Answer.RECOMMENDED},
        ["contacts.heard_nodes@2.2.0"],
    )
    assert values == {"diagnostics.log_level": None}  # rule 6: the default removes the line
    assert kept == ["contacts.heard_nodes@2.2.0", "messages.clean_received@2.3.0"]  # rule 5
    changes_now = list(_items({}).values())
    values, kept = decided(changes_now, {"messages.clean_received": Answer.KEEP}, [])
    assert values == {"messages.clean_received": False}  # the old behaviour, written
    with pytest.raises(KeyError):
        decided(changes_now, {"mqtt.host": Answer.RECOMMENDED}, [])  # not an open item
    with pytest.raises(ValueError, match="later"):
        decided(changes_now, {"messages.clean_received": Answer.LATER}, [])


def test_no_item_carries_text_from_the_mesh(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR 0034: the review shows settings and the registry's texts, never a name or a text."""
    path = tmp_path / "config.toml"
    path.write_text(BASE, encoding="utf-8")
    assert (
        main(["config", "review", "--config", str(path), "--from-version", "2.2.1", "--json"])
        == EX_OK
    )
    out = capsys.readouterr().out
    assert not any(h in out for h in HOSTILE if len(h) > 3)


def test_config_review_reports_and_applies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, output = tmp_path / "config.toml", tmp_path / "new.toml"
    path.write_text(BASE + '[messages]\npublish_channels = "all"\n', encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--from-version", "2.2.1"]
    assert main(argv) == EX_OK
    report = capsys.readouterr().out
    assert "[messages] clean_received: the default changes from false to true\n" in report
    # every answer with the version of its question, the consent word too (#281)
    assert (
        "Answer: review.messages.publish_channels=keep@2.0.0 "
        "(or recommended@2.0.0 | keep@2.0.0 | later@2.0.0)\n"
    ) in report
    decisions = tmp_path / "decisions"
    decisions.write_text("messages.publish_channels=keep\nmessages.clean_received=recommended\n")
    assert main([*argv, "--apply", str(decisions), "--output", str(output)]) == EX_OK
    written = parse_config(read_text(output))
    assert written.messages.publish_channels == "all"
    assert written.messages.clean_received is True
    assert written.settings.kept == ("messages.publish_channels@2.0.0",)
    decisions.write_text("mqtt.host=recommended\n")
    output.unlink()
    assert main([*argv, "--apply", str(decisions), "--output", str(output)]) == EX_USAGE
    assert not output.exists()  # anything else writes nothing
    assert main(["config", "review", "--config", str(tmp_path / "none.toml")]) == EX_CONFIG
    assert main([*argv[:4], "--from-version", "two"]) == EX_USAGE


def test_the_reports_answer_lines_are_taken_by_an_answers_file_and_by_apply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One grammar: the report prints each item's answer as `review.KEY=WORD@X.Y.Z`, with the
    version of its question (#281), the line an answers file takes; `--plan` and `--apply` take
    it too, so the report's lines give the same file with and without `--unattended`. A
    person's `--plan` and `--apply` refuse a line of another version's question, as any line
    that answers no question of this review."""
    path = tmp_path / "config.toml"
    file = BASE + '[messages]\nclean_received = false\n[diagnostics]\nlog_level = "debug"\n'
    path.write_text(file, encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--from-version", "2.2.1"]
    assert main(argv) == EX_OK
    answers = [
        line.split("Answer: ", 1)[1].partition(" (or ")[0]
        for line in capsys.readouterr().out.splitlines()
        if "Answer: " in line
    ]
    assert "review.messages.clean_received=recommended@2.3.0" in answers
    assert "review.telemetry.last_known_days=keep@2.3.0" in answers
    assert "review.diagnostics.log_level=recommended@2.0.0" in answers
    decisions = tmp_path / "decisions"
    decisions.write_text("".join(f"{line}\n" for line in answers), encoding="utf-8")
    assert main([*argv, "--plan", str(decisions)]) == EX_OK
    applied, unattended = tmp_path / "applied.toml", tmp_path / "unattended.toml"
    assert main([*argv, "--apply", str(decisions), "--output", str(applied)]) == EX_OK
    apply = [*argv, "--apply", str(decisions), "--unattended", "--output", str(unattended)]
    assert main(apply) == EX_OK
    assert read_text(applied) == read_text(unattended)
    written = parse_config(read_text(applied))
    assert (written.messages.clean_received, written.diagnostics.log_level) == (True, "info")
    capsys.readouterr()
    other = tmp_path / "other.toml"
    decisions.write_text("review.messages.clean_received=recommended@2.4.0\n", encoding="utf-8")
    assert main([*argv, "--plan", str(decisions)]) == EX_USAGE
    assert main([*argv, "--apply", str(decisions), "--output", str(other)]) == EX_USAGE
    assert not other.exists()
    refused = (
        "decisions refused: review.messages.clean_received=recommended@2.4.0 answers the "
        "question of 2.4.0, not this one of 2.3.0"
    )
    assert capsys.readouterr().err.count(refused) == 2


def test_the_help_of_apply_names_the_version_a_line_may_carry(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#281: `--apply` takes a line with the version of its question, as the report prints it,
    or without one; its help says so."""
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit) as stopped:
        main(["config", "review", "--help"])
    assert stopped.value.code == EX_OK
    assert (
        "write the answers of a file of review.KEY=recommended|keep|later[@X.Y.Z] lines (- for "
        "stdin)"
    ) in capsys.readouterr().out


@pytest.mark.parametrize(
    "line",
    [
        "review.messages.clean_received=recommended@2.3",
        "review.messages.clean_received=recommended@two",
        "review.messages.clean_received=recommended@2.3.0rc1",
        "review.messages.clean_received=recommended@\uff12.\uff13.\uff10",  # fullwidth digits
        "review.messages.clean_received=recommended@",
        "review.messages.clean_received=@2.3.0",
        "review=recommended@2.3.0",
    ],
)
def test_a_version_that_is_no_release_is_refused_as_a_malformed_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], line: str
) -> None:
    """#281: the version after the @ is a release, X.Y.Z in ASCII digits, as in a kept mark, and
    only a `review.KEY` line names one. The line with X.Y.Z is taken; any other version is
    refused before anything is written, as a malformed line is, with and without
    `--unattended`, and as the installer refuses it."""
    path, output, decisions = tmp_path / "config.toml", tmp_path / "new.toml", tmp_path / "d"
    path.write_text(BASE + "[messages]\nclean_received = false\n", encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--from-version", "2.2.1"]
    modes: list[list[str]] = [[], ["--unattended"]]
    decisions.write_text("review.messages.clean_received=recommended@2.3.0\n", encoding="utf-8")
    for mode in modes:
        output.unlink(missing_ok=True)
        assert main([*argv, *mode, "--apply", str(decisions), "--output", str(output)]) == EX_OK
        assert parse_config(read_text(output)).messages.clean_received is True
    output.unlink()
    capsys.readouterr()
    decisions.write_text(f"{line}\n", encoding="utf-8")
    for mode in modes:
        assert main([*argv, *mode, "--apply", str(decisions), "--output", str(output)]) == EX_USAGE
        assert not output.exists()
    assert "decisions refused: answers line 1: expected review=WORD" in capsys.readouterr().err


def test_the_derived_burst_is_an_item_only_where_it_changes() -> None:
    """#181, ADR 0036: a changed default the gateway derives is an item only where this
    installation's value differs from the old 10 s: none at EU/UK Narrow or unknown, one at a
    slow preset, neutral and taken as the file is (unset); *Keep* writes 10 s and marks it. A
    file that sets it deviates from "let the gateway decide" until it is kept."""

    def burst(derived: Mapping[str, object] | None) -> Item | None:
        effective = {**DEFAULTS, BURST: None}
        return {i.key.key: i for i in review({}, effective, "2.2.1", (), derived)}.get(BURST)

    assert burst(None) is None
    assert burst({BURST: 10.0}) is None
    item = burst({BURST: 13.0})
    assert item is not None
    assert (item.kind, item.old, item.proposed, item.effect, item.preselected) == (
        Kind.CHANGES_NOW,
        10.0,
        13.0,
        Effect.NEUTRAL,
        Answer.RECOMMENDED,
    )
    unknown = burst({BURST: None})  # a state of 2.2 at a slow preset
    assert unknown is not None
    assert (unknown.old, unknown.proposed) == (10.0, None)
    assert decided([item], {BURST: Answer.RECOMMENDED}, []) == ({BURST: None}, [])
    assert decided([item], {BURST: Answer.KEEP}, []) == ({BURST: 10.0}, [f"{BURST}@2.3.0"])
    deviates = _items({BURST: 10.0})[BURST]
    assert (deviates.kind, deviates.proposed, deviates.preselected) == (
        Kind.DEVIATES,
        None,
        Answer.RECOMMENDED,
    )
    assert decided([deviates], {BURST: Answer.RECOMMENDED}, []) == ({BURST: None}, [])
    assert BURST not in _items({BURST: 10.0}, kept=(f"{BURST}@2.3.0",))


def test_config_review_reads_the_derived_burst_from_the_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#181: `--state-dir` tells the radio's last modulation (2.3) or a long message's airtime
    (2.2), which says when the burst stays 10 s; nothing to say, no item."""
    path, state = tmp_path / "config.toml", tmp_path / "state"
    path.write_text(BASE, encoding="utf-8")
    state.mkdir()

    def burst(airtime: dict[str, object] | None) -> dict[str, object] | None:
        document = {} if airtime is None else {"airtime": airtime}
        (state / "state.json").write_text(json.dumps(document), encoding="utf-8")
        argv = ["config", "review", "--config", str(path), "--from-version", "2.2.1"]
        assert main([*argv, "--state-dir", str(state), "--json"]) == EX_OK
        items = json.loads(capsys.readouterr().out)["items"]
        return next((i for i in items if i["key"] == BURST), None)

    def modulation(sf: int) -> dict[str, object]:
        return {"modulation": {"bandwidth_hz": 62_500, "spreading_factor": sf, "coding_rate": 8}}

    assert burst(modulation(8)) is None  # EU/UK Narrow
    slow = burst(modulation(10))
    assert slow is not None
    assert (slow["kind"], slow["proposed"], slow["preselected"], slow["since"]) == (
        "changes_now",
        13.0,
        "recommended",
        "2.3.0",  # the version an answer line names (#281)
    )
    assert burst({"longest_s": 2.13}) is None  # 2.2: both take less than twice that, 10 s
    unknown = burst({"longest_s": 8.0})
    assert unknown is not None
    assert unknown["proposed"] is None
    assert burst(None) is None


# a value that deviates from each recommendation, so that it is asked (log_level only at debug)
DEVIATING = {
    "messages.publish_channels": "all",
    "messages.clean_received": False,
    "airtime.burst_s": 10.0,
    "contacts.heard_nodes": "keys",
    "telemetry.last_known_days": 0,
    "diagnostics.publish_rx_log": True,
    "diagnostics.log_level": "debug",
    "updates.check": False,
}
LANGUAGES = (*i18n.LANGUAGES, "xx")  # the languages this version ships, and the pseudo-language
BURST = "airtime.burst_s"


def _every_item() -> list[Item]:
    """Every recommendation asked, and every default changed since 2.0.0; the derived burst with
    its longest text, a value unknown."""
    recommended = {key.key for key in REGISTRY if key.recommended is not None}
    assert set(DEVIATING) == recommended, "a new recommendation needs a value here"
    defaults = effective(parse_config(BASE))
    deviates = review(DEVIATING, defaults | DEVIATING, None)
    changes_now = review({}, defaults, "2.0.0", derived={BURST: None})
    return [*deviates, *changes_now]


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_dialog_text_fits_its_box(language: str) -> None:
    """ADR 0036: each item's text within the lines its menu shows above its choices, each label
    within 72 columns, by the model of whiptail's wrap (tests/dialog_texts.py); the menu before
    many items and the final screen too."""
    items = _every_item()
    assert {i.kind for i in items} == {Kind.CHANGES_NOW, Kind.DEVIATES}
    with _speaking(i18n.translator(language)):
        for item in items:
            text = "\n".join(cli_review.item_text(item, 10, 10, deleted=123_456))
            shown = reflow(text, cli_review.WIDTH)
            assert len(shown) <= cli_review.ITEM_LINES[len(item.answers)], (item.key.key, shown)
            assert shown == text.split("\n"), item.key.key  # whiptail breaks no line again
            for _, label in cli_review.choices(item):
                assert text_width(label) <= cli_review.LABEL, label
        asked = [i for i in items if cli_review.asked(i)]
        lines, menu = cli_review.bulk(asked)
        assert len(reflow("\n".join(lines), cli_review.WIDTH)) <= cli_review.ITEM_LINES[3], lines
        assert all(text_width(label) <= cli_review.LABEL for _, label in menu)
        for answer in Answer:
            decisions = {i.key.key: answer for i in items if answer in i.answers}
            lines = cli_review.plan(items, decisions)
            assert len(lines) <= cli_review.PLAN_LINES, lines
            assert all(text_width(line) <= cli_review.WIDTH for line in lines), lines
        notes = cli_review.after_update(parse_config(BASE), "0.0.1")  # every ACL line is new
        lines = cli_review.notes_box(notes)
        assert len(lines) == cli_review.NOTES, lines
        assert all(text_width(line) <= cli_review.WIDTH for line in lines), lines
        assert "\u2026" not in "".join(cli_review.notes_box(notes[:3])), notes  # whole


def test_a_widening_item_says_that_it_shares_more_not_whose_data() -> None:
    """*Widens* counts the household's own data too: the daily update check sends this home's
    address to GitHub, nobody else's data. The dialog says that taking it keeps, shows or sends
    more than now, and the menu before many items marks it "(shares more)"; its reason says what
    goes where."""
    items = _items({"contacts.heard_nodes": "keys"}, installed="2.2.1")
    check = items["updates.check"]
    text = " ".join(cli_review.item_text(check, 1, 1))
    assert "Taking it keeps, shows or sends more than now." in text
    assert "other people" not in text
    widening = [items[k] for k in ("contacts.heard_nodes", "telemetry.last_known_days", CHECK)]
    lines, _ = cli_review.bulk([*widening, items["messages.clean_received"]])
    listed = " ".join(lines)
    assert "[updates] check (shares more)" in listed
    assert "publishes more" not in listed


def test_an_installed_pre_release_is_asked_again_what_grants_or_widens() -> None:
    """The maintainer's decision (2026-11-16, #186): a pre-release counts as its release, but as
    the release before it for a default that grants or widens; unattended, the update keeps the
    value the pre-release had."""
    changed = {key.key: entry for key, entry in settings.changed_after("2.2.0rc1")}
    assert changed["contacts.heard_nodes"].since == "2.2.0"  # widens: asked again
    assert "contacts.heard_nodes" not in {k.key for k, _ in settings.changed_after("2.2.0")}
    assert "messages.clean_received" not in {
        k.key for k, _ in settings.changed_after("2.3.0rc1")
    }  # neutral: the pre-release had it, nothing to ask
    heard = _items({}, installed="2.2.0rc1")["contacts.heard_nodes"]
    assert (heard.kind, heard.early) == (Kind.CHANGES_NOW, True)
    assert heard.preselected is Answer.RECOMMENDED  # rule 1: the value it has
    decisions, unmarked = unattended([heard], None, {}, {})
    assert (decisions, unmarked) == ({"contacts.heard_nodes": Answer.RECOMMENDED}, set())
    later = _items({}, installed="2.1.1")["contacts.heard_nodes"]
    assert later.early is False
    assert unattended([later], None, {}, {}) == (
        {"contacts.heard_nodes": Answer.KEEP},
        {later.key.key},
    )


def test_last_known_positions_wait_for_a_persons_answer() -> None:
    """ADR 0035: up to 2.2 no last known position showed, as 0 does. The update into 2.3 asks
    before it shows them, never preselected; unattended it keeps 2.2's behaviour and writes 0.
    After 2.3.0a1, which had no such key, it is asked as well."""
    item = _items({}, installed="2.2.1")["telemetry.last_known_days"]
    assert (item.kind, item.old, item.proposed) == (Kind.CHANGES_NOW, 0, 7)
    assert item.preselected is not Answer.RECOMMENDED
    decisions, unmarked = unattended([item], None, {}, {})
    assert decisions == {"telemetry.last_known_days": Answer.KEEP}
    values, _ = decided([item], decisions, [], unmarked)
    assert values == {"telemetry.last_known_days": 0}
    assert _items({}, installed="2.3.0a1")["telemetry.last_known_days"].kind is Kind.CHANGES_NOW


LAST, CHECK = "telemetry.last_known_days", "updates.check"


def test_an_installed_pre_release_had_only_the_defaults_it_brought() -> None:
    """2.3.0a1 had neither `last_known_days` nor the update check, 2.3.0a2 `last_known_days`
    alone: unattended, an update keeps the old behaviour of a default the installed pre-release
    did not have yet (rule 3), and the value of one it had."""
    for installed, had in (
        ("2.3.0a1", set()),
        ("2.3.0a2", {LAST}),
        ("2.3.0a3", {LAST, CHECK}),
    ):
        items = _items({}, installed=installed)
        both = [items[LAST], items[CHECK]]
        assert {i.key.key for i in both if i.early} == had, installed
        decisions, unmarked = unattended(both, None, {}, {})
        assert unmarked == {LAST, CHECK} - had, installed
        values, kept = decided(both, decisions, [], unmarked)
        old = {LAST: 0, CHECK: False}
        assert values == {k: None if k in had else old[k] for k in (LAST, CHECK)}, installed
        assert kept == [], installed


@pytest.mark.parametrize(
    ("installed", "answer", "shown"),
    [
        ("2.3.0a3", "recommended", {LAST: "Yours: +7", CHECK: "Yours: +true"}),
        ("2.2.1", "keep", {LAST: "Until now: +0", CHECK: "Until now: +false"}),
    ],
)
def test_the_preselected_answer_leaves_the_value_in_effect(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    installed: str,
    answer: str,
    shown: dict[str, str],
) -> None:
    """Rule 1: after a pre-release that had the new default already, the dialog shows the value
    in effect as yours and preselects taking it, so that Enter changes nothing; from 2.2.1 the
    old value is in effect, shown as until now, and *Keep* is preselected."""
    path = tmp_path / "config.toml"
    path.write_text(BASE, encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--from-version", installed, "--list"]
    assert main(argv) == EX_OK
    lines = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    items = {line[1]: line for line in lines if line[0] == "item"}
    for key, label in shown.items():
        assert items[key][4] == answer, key
        text = items[key][6].split("\\n")
        assert any(re.fullmatch(label, line) for line in text), (key, text)


@pytest.mark.parametrize(("installed", "said"), [("2.3.0a3", False), ("2.2.1", True)])
def test_an_item_the_pre_release_had_does_not_say_that_taking_it_shares_more(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], installed: str, said: bool
) -> None:
    """After a pre-release that had the new default already, taking it leaves the value in
    effect: its dialog has no sentence on what taking it does, and the menu before four or more
    items lists it without a mark. From 2.2.1 taking it shows and sends more than now, and both
    say so."""
    path = tmp_path / "config.toml"
    path.write_text(
        BASE + '[contacts]\nheard_nodes = "keys"\n[messages]\nclean_received = false\n'
        '[diagnostics]\nlog_level = "debug"\n',
        encoding="utf-8",
    )
    argv = ["config", "review", "--config", str(path), "--from-version", installed, "--list"]
    assert main(argv) == EX_OK
    lines = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    items = {line[1]: line[6].replace("\\n", " ") for line in lines if line[0] == "item"}
    (listed,) = (
        " ".join(line[1].replace("\\n", " ").split()) for line in lines if line[0] == "bulk"
    )
    for key, written in ((LAST, "[telemetry] last_known_days"), (CHECK, "[updates] check")):
        assert ("Taking it keeps, shows or sends more than now." in items[key]) is said, key
        assert (f"{written} (shares more)" in listed) is said, listed
        assert written in listed
    assert "[contacts] heard_nodes (shares more)" in listed  # deviates: taking it shares more


@pytest.mark.parametrize(
    ("installed", "written"),
    [("2.3.0a1", {LAST: 0, CHECK: False}), ("2.3.0a2", {CHECK: False})],
)
def test_an_unattended_update_from_a_pre_release_writes_and_logs_what_it_did_not_have(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    installed: str,
    written: dict[str, object],
) -> None:
    """`config review --unattended --apply`: the daily update check stays off after a
    pre-release that did not have it, and the log names it."""
    path, output, decisions = tmp_path / "config.toml", tmp_path / "new.toml", tmp_path / "none"
    path.write_text(BASE, encoding="utf-8")
    decisions.write_text("", encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--from-version", installed]
    argv += ["--unattended", "--apply", str(decisions), "--output", str(output)]
    assert main(argv) == EX_OK
    out = capsys.readouterr().out
    config = parse_config(read_text(output))
    assert (config.telemetry.last_known_days, config.updates.check) == (
        written.get(LAST, 7),
        written.get(CHECK, True),
    )
    assert config.settings.kept == ()
    assert ("[telemetry] last_known_days stays 0" in out) is (LAST in written)
    assert (
        "review: [updates] check stays false, new default true since 2.3.0 (security); the old "
        "value is written"
    ) in out


def test_an_unattended_run_follows_the_consent_rules() -> None:
    """Rules 2 to 4 and the table of *Unattended runs*."""
    items = _items(
        {
            "messages.publish_channels": "all",
            "diagnostics.log_level": "debug",
            "contacts.heard_nodes": "keys",
        },
        installed="2.2.1",
    )
    changed = items["messages.clean_received"]  # a neutral changed default
    asked = [items[k] for k in ("messages.publish_channels", "diagnostics.log_level")]
    widening = items["contacts.heard_nodes"]
    every = [changed, *asked, widening]
    assert unattended(every, None, {}, {}) == (
        {"messages.clean_received": Answer.RECOMMENDED},
        set(),
    )
    decisions, _ = unattended(every, Answer.RECOMMENDED, {}, {})
    assert decisions == {  # rule 4: neutral items only
        "messages.clean_received": Answer.RECOMMENDED,
        "diagnostics.log_level": Answer.RECOMMENDED,
    }
    decisions, _ = unattended(every, Answer.KEEP, {}, {})
    assert set(decisions.values()) == {Answer.KEEP}
    named = {"messages.publish_channels": Answer.RECOMMENDED}
    decisions, _ = unattended(every, Answer.LATER, named, {})
    assert decisions == {
        "messages.clean_received": Answer.RECOMMENDED,
        "messages.publish_channels": Answer.RECOMMENDED,
    }
    with pytest.raises(KeyError):
        unattended(every, None, {"mqtt.host": Answer.KEEP}, {})
    values, kept = decided(every, {"messages.clean_received": Answer.KEEP}, [])
    assert (values, kept) == ({"messages.clean_received": False}, ["messages.clean_received@2.3.0"])
    values, kept = decided(every, {"messages.clean_received": Answer.KEEP}, [], {changed.key.key})
    assert (values, kept) == ({"messages.clean_received": False}, [])  # rule 3: not kept


def test_a_versioned_answer_answers_only_the_question_of_its_version() -> None:
    """#281 (the maintainer, 2026-12-05): `review.KEY=WORD@X.Y.Z` answers the question of that
    version only, as rule 4 keeps `review=recommended` from consenting to a later release's
    grants. Another question about its key, a later release's that deletes or widens or a
    neutral one, and one older than the line, is decided as if the line were absent, by rules 2
    to 4 and the table: `review=keep` keeps it, and a changed default that deletes applies as
    released. A line without a version answers every question of its key, as before."""
    items = _items({"messages.publish_channels": "all", "diagnostics.log_level": "debug"})
    deleting, neutral = items["messages.publish_channels"], items["diagnostics.log_level"]
    assert (deleting.effect, deleting.since, neutral.effect, neutral.since) == (
        Effect.DELETES,
        "2.0.0",
        Effect.NEUTRAL,
        "2.0.0",
    )
    named = dict.fromkeys((deleting.key.key, neutral.key.key), Answer.RECOMMENDED)
    versions = dict.fromkeys(named, "2.0.0")
    assert unattended([deleting, neutral], None, named, versions) == (named, set())
    assert unanswered([deleting, neutral], versions) == []
    # the same keys asked again by a later release's recommendation
    later = [replace(deleting, since="2.4.0"), replace(neutral, since="2.4.0")]
    assert unanswered(later, versions) == later
    assert unattended(later, None, named, versions) == ({}, set())  # open, nothing recorded
    decisions, _ = unattended(later, Answer.RECOMMENDED, named, versions)
    assert decisions == {neutral.key.key: Answer.RECOMMENDED}  # rule 4: the neutral one
    decisions, _ = unattended(later, Answer.KEEP, named, versions)
    assert decisions == dict.fromkeys(named, Answer.KEEP)
    newer = dict.fromkeys(named, "2.4.0")  # a line of a version after the question's
    assert unattended([deleting, neutral], None, named, newer) == ({}, set())
    assert unattended(later, None, named, {}) == (named, set())  # without a version: every one
    # the issue's case: a later recommendation that widens, against a line of an earlier one
    widening = _items({"contacts.heard_nodes": "keys"})["contacts.heard_nodes"]
    assert (widening.kind, widening.effect, widening.since) == (
        Kind.DEVIATES,
        Effect.WIDENS,
        "2.2.0",
    )
    heard = {widening.key.key: Answer.RECOMMENDED}
    earlier = {widening.key.key: "2.2.0"}
    assert unattended([widening], None, heard, earlier) == (heard, set())
    widens_later = [replace(widening, since="2.4.0")]
    for general in (None, Answer.RECOMMENDED, Answer.LATER):
        assert unattended(widens_later, general, heard, earlier) == ({}, set()), general
    assert unattended(widens_later, None, heard, {}) == (heard, set())  # the plain line takes it
    # rule 3: a changed default that widens keeps its old value but for a line of its version
    check = _items({})[CHECK]
    assert (check.kind, check.effect, check.since) == (Kind.CHANGES_NOW, Effect.WIDENS, "2.3.0")
    taken = {CHECK: Answer.RECOMMENDED}
    assert unattended([check], None, taken, {CHECK: "2.3.0"}) == (taken, set())
    assert unattended([check], None, taken, {CHECK: "2.2.0"}) == ({CHECK: Answer.KEEP}, {CHECK})
    # a changed default that deletes applies as released, as without the line: the release
    # decided it, and the key unset follows the new default whatever is decided
    deletes = replace(check, effect=Effect.DELETES)
    assert unattended([deletes], None, taken, {CHECK: "2.2.0"}) == (taken, set())


def test_the_count_of_what_taking_an_item_deletes_is_what_the_start_deletes(
    tmp_path: Path,
) -> None:
    """With --state-dir, *publish_channels* says how many received channel messages its first
    start deletes, counted read only; the start's own deletion deletes as many."""
    path = tmp_path / HISTORY_FILE
    history = History.open(path)
    assert history is not None
    for n in range(5):
        history.add_message(HistoryEntry(T + n, "in", "channel", f"{n}", channel_index=n % 2))
    history.add_message(HistoryEntry(T + 9, "out", "channel", "own", channel_index=1))
    history.close()
    config = parse_config(BASE + "[targets.family]\nchannel = 0\n")
    assert cli_review.deleted_rows(tmp_path, config) == 2  # the received ones of channel 1
    assert cli_review.deleted_rows(tmp_path / "none", config) is None
    history = History.open(path)
    assert history is not None
    assert history.forget_received_channels(published_channels(config)) == 2
    history.close()
    where = "FROM message WHERE "
    forgotten = history_module._CHANNELS_FORGOTTEN
    assert CHANNELS_TO_FORGET.partition(where)[2] == forgotten.partition(where)[2]


def test_the_installer_reads_the_review_as_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--list` in the file's language: a header, each item with its text for `printf %b`, its
    choices, and the menu before four items or more; `--plan` and an unattended `--apply`."""
    path = tmp_path / "config.toml"
    file = BASE + '[messages]\npublish_channels = "all"\nclean_received = false\n'
    # taken already: three items, no menu
    file += "[telemetry]\nlast_known_days = 7\n[updates]\ncheck = true\n"
    path.write_text(file + '[diagnostics]\nlog_level = "debug"\n', encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--from-version", "2.2.1"]
    assert main([*argv, "--list"]) == EX_OK
    lines = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert lines[0] == ["header", _version(), "2.2.1", "en", "3", "3"]
    items = [line for line in lines if line[0] == "item"]
    assert [line[1] for line in items] == [
        "messages.publish_channels",
        "messages.clean_received",
        "diagnostics.log_level",
    ]
    assert items[0][2:6] == ["deviates", "deletes", "keep", "yes"]
    printed = subprocess.run(  # noqa: S603 - bash from PATH, a fixed script
        ["bash", "-c", 'printf "%b" "$1"', "-", items[0][6]],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert printed.split("\n")[:2] == [
        "1 of 3: Channel messages published",
        "[messages] publish_channels",
    ]
    choices = [line[2] for line in lines if line[0] == "choice" and line[1] == items[0][1]]
    assert choices == ["recommended", "keep", "later"]
    assert not any(line[0] == "bulk" for line in lines)
    decisions = tmp_path / "decisions"
    decisions.write_text("messages.publish_channels=keep\n", encoding="utf-8")
    assert main([*argv, "--plan", str(decisions)]) == EX_OK
    assert capsys.readouterr().out.splitlines() == [  # the notes come after the update
        "Your answers:",
        '  [messages] publish_channels  "all"  kept, not asked again',
        "  [messages] clean_received  false  asked again at the next update",
        '  [diagnostics] log_level  "debug"  asked again at the next update',
    ]
    output = tmp_path / "new.toml"
    decisions.write_text("review=later\n", encoding="utf-8")
    assert (
        main([*argv, "--apply", str(decisions), "--unattended", "--output", str(output)]) == EX_OK
    )
    out = capsys.readouterr().out
    assert "nothing to write" in out
    assert "review.messages.clean_received=recommended@2.3.0 in --answers" in out  # #281
    assert "After the update" not in out
    assert "Make the dashboard again" not in out
    assert not output.exists()
    decisions.write_text("review=recommended\nreview.messages.publish_channels=recommended\n")
    assert (
        main([*argv, "--apply", str(decisions), "--unattended", "--output", str(output)]) == EX_OK
    )
    written = parse_config(read_text(output))
    assert (written.messages.publish_channels, written.messages.clean_received) == ("targets", True)
    assert written.diagnostics.log_level == "info"
    decisions.write_text("messages.publish_channels=keep\n")
    assert (
        main([*argv, "--apply", str(decisions), "--unattended", "--output", str(output)])
        == EX_USAGE
    )


def test_the_config_document_shows_open_and_kept_recommendations() -> None:
    """ADR 0036: codes and values only, of the settings the document shows; the others counted;
    a key the file does not set but whose default is not the recommendation is offered."""
    config = parse_config(
        BASE
        + '[messages]\nclean_received = false\n[contacts]\nheard_nodes = "keys"\n'
        + '[diagnostics]\nlog_level = "debug"\n'
        + '[settings]\nkept = ["contacts.heard_nodes@2.2.0"]\n'
    )
    assert config.settings.present >= {"messages.clean_received", "diagnostics.log_level"}
    assert "messages.publish_channels" not in config.settings.present
    assert review_section(config) == {
        "version": _version(),
        "open": [
            {
                "key": "messages.clean_received",
                "kind": "deviates",
                "current": False,
                "recommended": True,
                "derived": False,
                "since": "2.3.0",
                "concern": "security",
                "effect": "neutral",
            }
        ],
        "kept": [{"key": "contacts.heard_nodes", "since": "2.2.0"}],
        "other_open": 1,  # log_level: the document does not show it
    }
    assert review_section(parse_config(BASE))["open"] == []


def _documented_acl() -> list[str]:
    """The lines of Home Assistant's user in docs/mqtt-api.md's example ACL."""
    text = (ROOT / "docs" / "mqtt-api.md").read_text(encoding="utf-8")
    block = text.split("\nuser homeassistant\n", 1)[1].split("\n\n", 1)[0]
    return block.split("\n")


def test_broker_acl_is_the_documented_one_and_says_what_an_update_needs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR 0036: one table of Home Assistant's topics with the release each appeared in; the
    docs' example comes from it, and an update names the lines that are new since."""
    path = tmp_path / "config.toml"
    path.write_text(BASE, encoding="utf-8")
    assert main(["broker", "acl", "--config", str(path)]) == EX_OK
    assert capsys.readouterr().out.splitlines() == _documented_acl()
    assert main(["broker", "acl", "--config", str(path), "--since", "2.1.1"]) == EX_OK
    assert capsys.readouterr().out.splitlines() == ["topic write meshcore/radio1/advert/send"]
    assert main(["broker", "acl", "--config", str(path), "--since", "two"]) == EX_USAGE
    config = parse_config(BASE)
    assert cli_review.after_update(config, _version()) == []
    assert cli_review.after_update(config, None) == []
    notes = cli_review.after_update(config, "2.0.0")
    assert notes == [
        "With a topic ACL on the broker, Home Assistant's user needs these lines:",
        "  topic write meshcore/radio1/homeassistant/draft/+/+/request",
        "  topic write meshcore/radio1/advert/send",
        "Make the dashboard again: docs/home-assistant.md#dashboard",
    ]


def test_the_notes_after_an_update_are_lines_for_the_installer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0036: the installer ends every update with the new version's notes, whether or not
    its review had items: `--notes` prints them for its log in English (`log`) and for its last
    box in the command line's language, the installer's through LANGUAGE (`box`), each line
    within the box's width and at most NOTES lines, the rest counted. No update, no notes."""
    path = tmp_path / "config.toml"
    path.write_text(BASE, encoding="utf-8")
    argv = ["config", "review", "--config", str(path), "--notes", "--from-version"]

    def printed(installed: str) -> dict[str, list[str]]:
        assert main([*argv, installed]) == EX_OK
        lines: dict[str, list[str]] = {}
        for line in capsys.readouterr().out.splitlines():
            form, text = line.split("\t")
            lines.setdefault(form, []).append(text)
        return lines

    english = [
        "After the update:",
        "  With a topic ACL on the broker, Home Assistant's user needs these lines:",
        "    topic write meshcore/radio1/homeassistant/draft/+/+/request",
        "    topic write meshcore/radio1/advert/send",
        "  Make the dashboard again: docs/home-assistant.md#dashboard",
    ]
    assert printed("2.0.0") == {"log": english, "box": english}
    monkeypatch.setenv("LANGUAGE", "de")
    assert printed("2.0.0") == {
        "log": english,  # the installer's log is English
        "box": [
            "Nach dem Update:",
            "  Mit Topic-ACL am Broker braucht Home Assistants Benutzer diese Zeilen:",
            "    topic write meshcore/radio1/homeassistant/draft/+/+/request",
            "    topic write meshcore/radio1/advert/send",
            "  Das Dashboard neu erstellen: docs/home-assistant.md#dashboard",
        ],
    }
    monkeypatch.delenv("LANGUAGE")
    every = printed("0.0.1")  # every broker line is new
    config = parse_config(BASE)
    assert every["log"][2:-1] == [f"    {line}" for line in cli_review.acl_lines(config)]
    assert len(every["box"]) == cli_review.NOTES
    # the broker lines that do not fit are counted; the dashboard, which every household needs,
    # stays the box's last line
    left = len(every["log"]) - cli_review.NOTES + 1
    assert every["box"][-2:] == [f"  and {left} more (in the log)", every["log"][-1]]
    assert every["box"][:-2] == every["log"][: cli_review.NOTES - 2]
    assert printed(_version()) == {}


def test_an_update_from_a_pre_release_of_its_release_has_its_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2.3.0a1 to 2.3.0a2, or to 2.3.0: the dashboard is made again, and the broker lines of the
    release are named, since the table does not say which pre-release brought one; the same
    version, or an older one, has none."""
    config = parse_config(BASE)
    monkeypatch.setattr(cli_review, "_version", lambda: "2.2.0a2")
    notes = cli_review.after_update(config, "2.2.0a1")
    assert notes == [
        "With a topic ACL on the broker, Home Assistant's user needs this line:",
        "  topic write meshcore/radio1/advert/send",
        "Make the dashboard again: docs/home-assistant.md#dashboard",
    ]
    monkeypatch.setattr(cli_review, "_version", lambda: "2.2.0")
    assert cli_review.after_update(config, "2.2.0rc1") == notes
    assert cli_review.after_update(config, "2.2.0") == []
    monkeypatch.setattr(cli_review, "_version", lambda: "2.2.0a1")
    assert cli_review.after_update(config, "2.2.0a2") == []  # back to an older one
    assert cli_review.after_update(config, "2.2.0") == []
    assert cli_review.acl_lines(config, "2.2.0") == []
    assert cli_review.acl_lines(config, "2.2.0b1") == ["topic write meshcore/radio1/advert/send"]
