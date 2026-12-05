"""Release notes come from the version's section of CHANGELOG.md, which must exist and be dated."""

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "release_notes", ROOT / "tools" / "release_notes.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["release_notes"] = module
    spec.loader.exec_module(module)
    return module


release_notes = _load_tool()

CHANGELOG = """\
# Changelog

Intro.

## [Unreleased]

### Added

- Something new.

## [0.2.0] - 2026-12-01

### Fixed

- A bug.

## [0.1.0] - 2026-11-02

### Added

- The first release.

[unreleased]: https://github.com/example/project/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/example/project/compare/v0.1.0...v0.2.0
"""


def test_the_section_of_a_version_is_returned_without_its_heading() -> None:
    assert release_notes.section(CHANGELOG, "0.2.0") == "### Fixed\n\n- A bug."


def test_the_last_section_ends_before_the_link_definitions() -> None:
    assert release_notes.section(CHANGELOG, "0.1.0") == "### Added\n\n- The first release."


@pytest.mark.parametrize("version", ["0.3.0", "0.2", "Unreleased"])
def test_a_version_without_a_dated_section_is_refused(version: str) -> None:
    with pytest.raises(ValueError, match="no section"):
        release_notes.section(CHANGELOG, version)


def test_an_undated_or_empty_section_is_refused() -> None:
    with pytest.raises(ValueError, match="no section"):
        release_notes.section("## [1.0.0]\n\n- Undated.\n", "1.0.0")
    with pytest.raises(ValueError, match="empty"):
        release_notes.section("## [1.0.0] - 2026-11-02\n\n## [0.9.0] - 2026-10-01\n", "1.0.0")


def test_the_command_line_prints_the_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG, encoding="utf-8")
    assert release_notes.main(["0.2.0", "--changelog", str(changelog)]) == 0
    assert capsys.readouterr().out == "### Fixed\n\n- A bug.\n"
    with pytest.raises(SystemExit, match="no section"):
        release_notes.main(["9.9.9", "--changelog", str(changelog)])


@pytest.mark.parametrize(
    "version",
    ["0.1.0", "1.2.3a1", "1.2.3b2", "1.2.3rc1", "1.2.3.dev4", "1.2.3rc1.dev2", "1.2.3.post1"],
)
def test_the_documented_version_forms_are_accepted(version: str) -> None:
    release_notes.check_version(version)


@pytest.mark.parametrize(
    "version",
    ["1.0.0rc1.post1", "1.0.0a1.post2", "1.0.0rc1+build", "1.0.0c1", "1.0.0rc", "1.0", "v1.0.0"],
)
def test_other_version_forms_are_refused(version: str) -> None:
    """The release workflow tells pre-releases by the end of the tag; these would be published as
    the latest full release, or are not canonical."""
    with pytest.raises(ValueError, match="version"):
        release_notes.check_version(version)


def test_the_command_line_checks_the_version_first(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("## [1.0.0rc1.post1] - 2026-11-02\n\n- Notes.\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="version"):
        release_notes.main(["1.0.0rc1.post1", "--changelog", str(changelog)])


def test_relative_links_point_at_the_files_of_the_tag() -> None:
    """A release page lives under /releases/tag/: a link relative to the repository would
    break there."""
    base = "https://github.com/example/project/blob/v0.2.0/"
    text = (
        "See [the design](docs/design.md#13-roadmap), [ADR 1](docs/decisions/0001-x.md), "
        "[a site](https://example.org/a), [mail](mailto:a@example.org), [here](#fixed) and "
        "[root](/LICENSE)."
    )
    assert release_notes.absolute_links(text, base) == (
        f"See [the design]({base}docs/design.md#13-roadmap), "
        f"[ADR 1]({base}docs/decisions/0001-x.md), "
        "[a site](https://example.org/a), [mail](mailto:a@example.org), [here](#fixed) and "
        "[root](/LICENSE)."
    )


def test_the_command_line_links_to_the_repository_of_the_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("## [1.0.0] - 2026-11-02\n\n- [Docs](docs/x.md).\n", encoding="utf-8")
    assert release_notes.main(["1.0.0", "--changelog", str(changelog)]) == 0
    source = release_notes.source_url()  # the project's Source URL in pyproject.toml
    assert source.startswith("https://github.com/")
    assert capsys.readouterr().out == f"- [Docs]({source}/blob/v1.0.0/docs/x.md).\n"


# The form of a release's section (docs/development.md, Release, step 2): it opens with
# paragraphs for the household, then for the administrator, then the known limits, and last
# names the sections of its pre-releases, which list every change.
FIRST_FORMED = (2, 1, 0)  # earlier releases' sections follow no form; they stay as tagged
RELEASE = re.compile(r"^## \[(\d+)\.(\d+)\.(\d+)\] - \d{4}-\d{2}-\d{2}[ \t]*$", re.MULTILINE)
ADMINISTRATOR, LIMITS = "For the administrator", "Known limits"


def releases(changelog: str) -> list[str]:
    """The releases, no pre-release, from FIRST_FORMED on that the changelog dates."""
    found = [tuple(int(n) for n in m.groups()) for m in RELEASE.finditer(changelog)]
    return [".".join(map(str, v)) for v in found if v >= FIRST_FORMED]


def opening_faults(changelog: str, version: str) -> list[str]:
    """What the opening of a release's section lacks: the text above its first ###, in
    paragraphs: the household's changes, then For the administrator, then Known limits, and a
    last paragraph that names its oldest and its newest pre-release."""
    body = release_notes.section(changelog, version)
    opening = re.split(r"^### ", body, maxsplit=1, flags=re.MULTILINE)[0]
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n[ \t]*\n", opening) if p.strip()]
    kinds = "".join(
        "A" if p.startswith(ADMINISTRATOR) else "L" if p.startswith(LIMITS) else "H"
        for p in paragraphs
    )
    found = []
    if not re.fullmatch(r"H+ALH?", kinds):
        found.append(
            f"{version}: opens with {kinds or 'nothing'} (H the household's changes, "
            f"A '{ADMINISTRATOR}', L '{LIMITS}')"
        )
    pre = re.findall(rf"^## \[({re.escape(version)}(?:a|b|rc)\d+)\] - ", changelog, re.MULTILINE)
    last = paragraphs[-1] if paragraphs else ""
    found.extend(
        f"{version}: its last paragraph does not name the section of {name}"
        for name in sorted({pre[0], pre[-1]} if pre else set())
        if not re.search(rf"(?<![\w.]){re.escape(name)}(?!\d)", last)
    )
    return found


def test_a_release_section_opens_for_the_household() -> None:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    checked = releases(text)
    assert len(checked) >= 4, checked  # 2.1.0, 2.1.1, 2.2.0, 2.2.1
    assert [f for v in checked for f in opening_faults(text, v)] == []


FORMED = """\
# Changelog

## [Unreleased]

## [1.1.0] - 2026-12-10

The household's chats show who wrote. It ships the program of 1.1.0rc1.

For the administrator: update with the installer's `--update`, then make the dashboard again.
From 1.1.0a1, *Gateway update* cannot show this release.

Known limits: a long name is cut (#1). The sections from 1.1.0a1 to 1.1.0rc1 list every change
since 1.0.0.

### Security

- A fix.

## [1.1.0rc1] - 2026-12-09

### Fixed

- A bug.

## [1.1.0a1] - 2026-12-01

### Added

- A feature.

## [1.0.0] - 2026-11-01

### Added

- The first release.
"""


def test_the_opening_check_passes_a_formed_section() -> None:
    assert opening_faults(FORMED, "1.1.0") == []
    assert releases(FORMED) == []  # below FIRST_FORMED


BAD = {  # each one fault in FORMED
    "the administrator first": FORMED.replace(
        "The household's chats show who wrote. It ships the program of 1.1.0rc1.\n\n", ""
    ),
    "no known limits": FORMED.replace("Known limits: a long name is cut (#1). ", ""),
    "limits before the administrator": FORMED.replace(
        "For the administrator: update", "Known limits first. For the administrator: update"
    ),
    "no pointer to the oldest pre-release": FORMED.replace(
        "from 1.1.0a1 to 1.1.0rc1", "of 1.1.0rc1"
    ),
    "entries only": FORMED.replace(
        FORMED.partition("## [1.1.0] - 2026-12-10\n\n")[2].partition("### Security")[0], ""
    ),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_the_opening_check_finds_each_fault(name: str) -> None:
    assert BAD[name] != FORMED, name
    assert opening_faults(BAD[name], "1.1.0"), name
