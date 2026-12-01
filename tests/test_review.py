"""The update review (ADR 0036): its items by the consent rules, and `config review`."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from meshcore_home_gateway.cli import main
from meshcore_home_gateway.cli.common import EX_CONFIG, EX_OK, EX_USAGE
from meshcore_home_gateway.config import parse_config, read_text
from meshcore_home_gateway.core.review import Answer, Kind, decided, review
from meshcore_home_gateway.core.settings import Effect
from tests.hostile_corpus import HOSTILE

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
    assert Answer.EXPORT in channels.answers


def test_a_kept_mark_hides_its_recommendation_up_to_its_version() -> None:
    file = {"messages.clean_received": False}
    assert "messages.clean_received" not in _items(file, kept=("messages.clean_received@2.3.0",))
    assert "messages.clean_received" in _items(file, kept=("messages.clean_received@2.2.0",))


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
    assert "[messages] clean_received: the default changes from false to true (neutral)" in report
    assert "Answer: messages.publish_channels=keep" in report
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
