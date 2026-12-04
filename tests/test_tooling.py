"""Development tooling: the Makefile targets, the pre-push hook and the Dependabot configuration.

The Makefile targets run in dry runs or against temporary directories, never on the checkout's
environments or build output.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAKE = shutil.which("make") or "/usr/bin/make"
BASH = shutil.which("bash") or "/bin/bash"
GIT = shutil.which("git") or "/usr/bin/git"
# Set by a make that runs these tests (`make test`); they would leak its options into ours.
MAKE_ENVIRONMENT = {"MAKEFLAGS", "MFLAGS", "GNUMAKEFLAGS", "MAKELEVEL", "MAKEOVERRIDES"}


def make(*args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in MAKE_ENVIRONMENT}
    return subprocess.run(  # noqa: S603 - our Makefile with fixed arguments
        [MAKE, "--no-print-directory", "-C", str(ROOT), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def git(cwd: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed arguments in a temporary repository
        [GIT, *args], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )


def executable(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_the_formatter_has_the_last_word() -> None:
    """CODE-007: the output of `ruff format` is the style; no line of the code opts out of it."""
    marker = "# fmt" + ": "  # not in this file's own text
    opted_out = [
        f"{path.relative_to(ROOT)}:{number}"
        for folder in ("src", "tests", "tools")
        for path in sorted((ROOT / folder).rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if marker in line
    ]
    assert opted_out == []


def test_check_builds_the_zipapp_once() -> None:
    """`unit-check` takes the zipapp of `dist`; a second build could race `rm -rf dist` (-j)."""
    dry_run = make("--dry-run", "check")
    assert dry_run.returncode == 0, dry_run.stderr
    assert dry_run.stdout.count("tools/build_pyz.py") == 1, dry_run.stdout


def test_check_leaves_the_firmware_tests_out() -> None:
    """`make check` needs no compiler and no network: the firmware tests run with
    `make firmware-test` (docs/testing.md), and `pytest` alone does not collect them."""
    dry_run = make("--dry-run", "check")
    assert dry_run.returncode == 0, dry_run.stderr
    assert "firmware" not in dry_run.stdout
    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "--quiet", "-p", "no:cacheprovider"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert collected.returncode == 0, collected.stdout
    assert "tests/test_tooling.py::" in collected.stdout
    # no test of tests/firmware/ (a test of another module may name a file there)
    lines = collected.stdout.splitlines()
    assert not [line for line in lines if line.startswith("tests/firmware/")]


def test_matrix_fails_when_a_python_is_missing() -> None:
    """A Python that is not installed is not a pass: CI tests every one of them."""
    # MAKE=true stands in for the `make test` of each installed Python.
    partial = make("matrix", f"PYTHONS={sys.executable} python3.98", "MAKE=true")
    assert partial.returncode != 0, partial.stdout
    assert "not installed: python3.98" in partial.stdout
    assert "all passed" not in partial.stdout
    complete = make("matrix", f"PYTHONS={sys.executable}", "MAKE=true")
    assert complete.returncode == 0, complete.stdout + complete.stderr
    assert "matrix: all passed" in complete.stdout


def test_a_changed_lock_gives_a_fresh_environment(tmp_path: Path) -> None:
    """A package dropped from the lock must not stay importable, as it would not in CI."""
    environment = tmp_path / "venv"
    # The real venv module, without pip (fast); the stand-in python skips the installs.
    wrapper = f'#!/bin/sh\nexec {sys.executable} "$@" --without-pip\n'
    python = executable(tmp_path / "python", wrapper)
    tools = tmp_path / "tools"
    tools.mkdir()
    executable(tools / "python", "#!/bin/sh\n")
    options = [f"PYTHON={python}", f"VENV={environment}", f"BIN={tools}"]
    assert make("venv", *options).returncode == 0
    stale = next(environment.glob("lib/python*/site-packages")) / "dropped_from_the_lock.py"
    stale.write_text("", encoding="utf-8")
    os.utime(environment / ".locked", (0, 0))  # older than requirements/dev.txt
    refresh = make("venv", *options)
    assert refresh.returncode == 0, refresh.stderr
    assert not stale.exists()


@pytest.mark.parametrize("variable", ["VENV", "HA_VENV"])
def test_only_an_existing_environment_is_cleared(tmp_path: Path, variable: str) -> None:
    """`venv --clear` empties the directory: never one that VENV names by mistake."""
    environment = tmp_path / "venv"
    environment.mkdir()
    (environment / "notes.txt").write_text("keep\n", encoding="utf-8")
    target = f"{environment}/.installed"
    other = make("--dry-run", f"{variable}={environment}", target)
    assert other.returncode == 0, other.stderr
    assert "-m venv" in other.stdout
    assert "--clear" not in other.stdout
    (environment / "pyvenv.cfg").write_text("", encoding="utf-8")
    existing = make("--dry-run", f"{variable}={environment}", target)
    assert f"-m venv --clear {environment}" in existing.stdout


@dataclass
class Clone:
    """A clone with the repository's hooks; `make` is a stand-in that logs its arguments."""

    path: Path
    env: dict[str, str]
    make_log: Path

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return git(self.path, self.env, *args)

    def commit(self, name: str, text: str) -> None:
        (self.path / name).write_text(text, encoding="utf-8")
        assert self.git("add", name).returncode == 0
        assert self.git("commit", "--quiet", "--message", f"Change {name}").returncode == 0

    def pushed(self) -> str:
        return self.git("ls-remote", "origin").stdout

    def checks(self) -> list[str]:
        if not self.make_log.exists():
            return []
        return self.make_log.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def clone(tmp_path: Path) -> Clone:
    tools = tmp_path / "tools"
    tools.mkdir()
    executable(tools / "make", '#!/bin/sh\necho "$*" >>"$MAKE_LOG"\nexit "${MAKE_STATUS:-0}"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {
        "PATH": f"{tools}{os.pathsep}{env['PATH']}",
        "MAKE_LOG": str(tmp_path / "make.log"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.org",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.org",
    }
    for repository in (["--bare", "origin.git"], ["--initial-branch=main", "work"]):
        assert git(tmp_path, env, "init", "--quiet", *repository).returncode == 0
    work = Clone(tmp_path / "work", env, tmp_path / "make.log")
    assert work.git("config", "core.hooksPath", str(ROOT / ".githooks")).returncode == 0
    assert work.git("remote", "add", "origin", str(tmp_path / "origin.git")).returncode == 0
    work.commit("app.py", "VALUE = 1\n")
    return work


def test_pre_push_checks_the_checked_out_commit(clone: Clone) -> None:
    result = clone.git("push", "origin", "main")
    assert result.returncode == 0, result.stderr
    assert clone.checks() == ["check"]
    assert "refs/heads/main" in clone.pushed()


@pytest.mark.parametrize("change", ["untracked", "uncommitted"])
def test_pre_push_refuses_a_working_tree_that_differs_from_the_commit(
    clone: Clone, change: str
) -> None:
    """`make check` sees the working tree, CI the commit: a forgotten `git add` fails only in CI."""
    if change == "untracked":
        (clone.path / "module.py").write_text("VALUE = 2\n", encoding="utf-8")
    else:
        (clone.path / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    result = clone.git("push", "origin", "main")
    assert result.returncode != 0
    assert "uncommitted changes or untracked files" in result.stderr
    assert clone.checks() == []
    assert clone.pushed() == ""


def test_pre_push_refuses_a_commit_that_is_not_checked_out(clone: Clone) -> None:
    assert clone.git("branch", "older").returncode == 0
    clone.commit("app.py", "VALUE = 2\n")
    result = clone.git("push", "origin", "main", "older")
    assert result.returncode != 0
    assert "refs/heads/older is not the checked-out commit" in result.stderr
    assert clone.checks() == []
    assert clone.pushed() == ""


def test_pre_push_accepts_a_tag_of_the_commit_and_deletions(clone: Clone) -> None:
    assert clone.git("tag", "--annotate", "--message", "Release", "v1.0.0").returncode == 0
    tagged = clone.git("push", "origin", "main", "v1.0.0")
    assert tagged.returncode == 0, tagged.stderr
    (clone.path / "notes.txt").write_text("not for the repository\n", encoding="utf-8")
    deleted = clone.git("push", "origin", ":v1.0.0")  # nothing to check
    assert deleted.returncode == 0, deleted.stderr
    assert clone.checks() == ["check"]
    assert "refs/tags/v1.0.0" not in clone.pushed()


def test_pre_push_stops_the_push_when_the_check_fails(clone: Clone) -> None:
    clone.env["MAKE_STATUS"] = "2"
    result = clone.git("push", "origin", "main")
    assert result.returncode != 0
    assert "checks failed, push aborted" in result.stderr
    assert clone.pushed() == ""


def test_dependabot_leaves_paho_mqtt_at_the_debian_version() -> None:
    """The development lock tests the paho-mqtt of the deployment target (ADR 0005)."""
    dev_in = (ROOT / "requirements/dev.in").read_text(encoding="utf-8")
    pin = re.search(r"^paho-mqtt==(\S+)", dev_in, re.MULTILINE)
    assert pin is not None
    assert f"python3-paho-mqtt {pin[1]}" in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    text = (ROOT / ".github/dependabot.yml").read_text(encoding="utf-8")
    entries = re.split(r"^  - package-ecosystem: ", text, flags=re.MULTILINE)[1:]
    (requirements,) = [e for e in entries if "\n    directory: /requirements\n" in e]
    ignore = re.search(r"^    ignore:\n((?:      .*\n)+)", requirements, re.MULTILINE)
    assert ignore is not None
    assert re.search(r'^      - dependency-name: "?paho-mqtt"?\s', ignore[1], re.MULTILINE)


def test_a_changed_pyproject_keeps_the_environment(tmp_path: Path) -> None:
    """Only the lock decides what is installed; clearing for any other change would make
    `make check` fail without network access."""
    environment = tmp_path / "venv"
    wrapper = f'#!/bin/sh\nexec {sys.executable} "$@" --without-pip\n'
    python = executable(tmp_path / "python", wrapper)
    tools = tmp_path / "tools"
    tools.mkdir()
    executable(tools / "python", "#!/bin/sh\n")
    options = [f"PYTHON={python}", f"VENV={environment}", f"BIN={tools}"]
    assert make("venv", *options).returncode == 0
    kept = next(environment.glob("lib/python*/site-packages")) / "installed_from_the_lock.py"
    kept.write_text("", encoding="utf-8")
    os.utime(environment / ".installed", (0, 0))  # older than pyproject.toml, lock unchanged
    refresh = make("venv", *options)
    assert refresh.returncode == 0, refresh.stderr
    assert "--clear" not in refresh.stdout
    assert kept.exists()


def job_commands(job: str) -> list[str]:
    """The shell commands of a workflow job: each `run:` line and the lines of a `run: |` block."""
    commands: list[str] = []
    block: int | None = None
    for line in job.splitlines():
        indent = len(line) - len(line.lstrip())
        if block is not None and line.strip() and indent > block:
            commands.append(line.strip())
            continue
        block = None
        run = re.match(r"\s*(?:- )?run: (.*)$", line)
        if run and run[1].strip() in {"|", ">"}:
            block = indent
        elif run:
            commands.append(run[1])
    return commands


def make_targets(command: str) -> set[str]:
    """The targets a command passes to make (options and variables left out)."""
    targets: set[str] = set()
    for arguments in re.findall(r"(?:^|[;&|(]\s*)make((?:\s+[^\s;&|]+)*)", command):
        targets.update(a for a in arguments.split() if not a.startswith("-") and "=" not in a)
    return targets


def test_jobs_that_run_the_tests_install_their_tools() -> None:
    """Without mosquitto or GNU gettext the tests fail (CONTRIBUTING.md): in the release
    workflow that would lose the version of the tag (docs/development.md)."""
    testing = []
    for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        jobs = workflow.read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
        for job in re.split(r"^  (?=[\w-]+:$)", jobs, flags=re.MULTILINE)[1:]:
            commands = job_commands(job)
            if not {"check", "test", "matrix"} & set().union(*map(make_targets, commands)):
                continue
            testing.append(f"{workflow.name}: {job.split(':', 1)[0]}")
            installs = [c for c in commands if "apt-get install" in c]
            assert any(
                re.search(r"\bmosquitto\b", c) and re.search(r"\bgettext\b", c) for c in installs
            ), f"{testing[-1]} installs {installs}"
    assert testing == ["ci.yml: test", "release.yml: check"]


def workflow_jobs(name: str) -> dict[str, str]:
    """The jobs of a workflow by their id, each with its text."""
    workflow = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    jobs = re.split(r"^  (?=[\w-]+:$)", workflow.split("\njobs:\n", 1)[1], flags=re.MULTILINE)
    return {job.split(":", 1)[0]: job for job in jobs[1:]}


def test_the_release_is_built_where_no_test_or_lint_tool_runs() -> None:
    """SUP-002: a test or lint tool (or one of their dependencies) cannot touch the release files.
    They are made in an environment of the build tools alone, made again on another runner and
    compared byte for byte, and published only after the checks, the build and the rebuild."""
    jobs = workflow_jobs("release.yml")
    release = "make release VENV=.venv-release REQUIREMENTS=requirements/release.txt"
    assert [job for job, text in jobs.items() if release in job_commands(text)] == [
        "build",
        "rebuild",
    ]
    assert job_commands(jobs["check"])[-1] == "make check"
    releasing = [
        job
        for job, text in jobs.items()
        if "release" in set().union(*map(make_targets, job_commands(text)))
    ]
    assert releasing == ["build", "rebuild"]
    assert "diff built/release/SHA256SUMS dist/release/SHA256SUMS" in job_commands(jobs["rebuild"])
    assert "    needs: [admit, check, build, rebuild]\n" in jobs["publish"]
    lock = (ROOT / "requirements" / "release.txt").read_text(encoding="utf-8")
    locked = set(re.findall(r"^([\w.-]+)==", lock, flags=re.MULTILINE))
    assert {"build", "flit-core"} <= locked
    assert not locked & {"pytest", "coverage", "ruff", "mypy", "zizmor", "shellcheck-py"}
    environment = make(
        "--dry-run", "VENV=.venv-x", "REQUIREMENTS=requirements/release.txt", ".venv-x/.locked"
    )
    assert "--require-hashes --no-deps -r requirements/release.txt" in environment.stdout


# the locks of the Home Assistant series: requirements.txt, and one per HA_SERIES once it exists
HOME_ASSISTANT_LOCKS = sorted(ROOT.glob("home-assistant/requirements*.txt"))

# the cooldown's cutoff as the lock recipes pass it to uv: a time, COOLDOWN_DAYS (14) days back
COOLDOWN_CUTOFF = "$(date -u -d '14 days ago' +%Y-%m-%dT%H:%M:%SZ)"


@pytest.mark.parametrize("target", ["lock", "ha-lock", "ha-lock HA_SERIES=2026.11"])
def test_the_lock_cutoff_is_a_time_a_full_cooldown_back(target: str) -> None:
    """uv reads a bare date given to --exclude-newer as the end of that day: a release uploaded
    late on the cutoff day passed at 13 days old (platform-notes.md#python). The recipes give
    the time instead, COOLDOWN_DAYS before the run, and COOLDOWN_DAYS=0 takes everything."""
    for days, expected in (("14", 14), ("0", 0)):
        run = make("--dry-run", *target.split(), f"COOLDOWN_DAYS={days}")
        assert run.returncode == 0, run.stderr
        given = re.findall(r'--exclude-newer "\$\(([^)]*)\)"', run.stdout)
        assert given, run.stdout
        for command in given:
            cutoff = subprocess.run(  # noqa: S603 - the recipe's own date command
                [BASH, "-c", command], capture_output=True, text=True, check=True
            ).stdout.strip()
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", cutoff), cutoff
            moment = datetime.strptime(cutoff, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            back = datetime.now(UTC) - timedelta(days=expected) - moment
            assert timedelta(0) <= back < timedelta(minutes=1), (cutoff, back)


@pytest.mark.parametrize(
    "lock",
    [
        "requirements/dev.txt",
        "requirements/release.txt",
        "requirements/audit.txt",
        *(lock.relative_to(ROOT).as_posix() for lock in HOME_ASSISTANT_LOCKS),
    ],
)
def test_a_lock_file_has_the_form_dependabot_writes(lock: str) -> None:
    """SUP-004: resolved for Linux alone and from inside its directory, as `make lock` and
    `make ha-lock` write it; a pull request of Dependabot then changes versions and hashes only."""
    text = (ROOT / lock).read_text(encoding="utf-8")
    command = text.splitlines()[1]
    assert command.startswith(f"#    uv pip compile {Path(lock).with_suffix('.in').name} ")
    assert "--python-platform linux --no-strip-extras --generate-hashes" in command
    assert "--universal" not in command
    assert not re.findall(r"^\S+==\S+ ;", text, flags=re.MULTILINE)  # no environment markers
    assert not re.findall(r"# via -r \S+/", text)


def test_every_lock_file_is_audited_and_the_tool_chains_fail_the_audit() -> None:
    """SUP-005: CI looks up each lock file in the advisory database. A vulnerability in a tool
    chain fails it; in the Home Assistant test environment, whose versions the pinned Home
    Assistant decides, it warns (home-assistant/overrides.txt raises a version past one)."""
    dry_run = make("--dry-run", "audit")
    assert dry_run.returncode == 0, dry_run.stderr
    lines = dry_run.stdout.replace("\\\n", " ").splitlines()  # a command with its continuations
    audits = [line for line in lines if "/pip-audit " in line]
    locks = [*sorted(ROOT.glob("requirements/*.txt")), *HOME_ASSISTANT_LOCKS]
    assert ROOT / "home-assistant/requirements.txt" in locks
    for lock in locks:
        name = lock.relative_to(ROOT).as_posix()
        [audit] = [line for line in audits if f"-r {name}" in line]
        assert ("||" in audit) is name.startswith("home-assistant/"), audit
    assert all("--require-hashes --strict" in audit for audit in audits)
    ci = job_commands(workflow_jobs("ci.yml")["check"])
    assert "audit" in set().union(*map(make_targets, ci))


def test_the_lock_of_each_home_assistant_series_is_audited_on_its_own(tmp_path: Path) -> None:
    """A series' lock, once `make ha-lock HA_SERIES=…` wrote it, is audited as the first one is,
    in a run of its own: the two pin different releases of the same packages."""
    locks = ["home-assistant/requirements.txt", "home-assistant/requirements-2099.1.txt"]
    for name in (
        "requirements/dev.txt",
        "requirements/release.txt",
        "requirements/audit.txt",
        *locks,
    ):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in MAKE_ENVIRONMENT}
    dry_run = subprocess.run(  # noqa: S603 - our Makefile with fixed arguments
        [
            MAKE,
            "--no-print-directory",
            "--dry-run",
            "-f",
            str(ROOT / "Makefile"),
            "-C",
            str(tmp_path),
            "audit",
            "MAKE=true",  # the environment of pip-audit: not made here
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry_run.returncode == 0, dry_run.stderr
    runs = dry_run.stdout.replace("\\\n", " ").replace(";", "\n").splitlines()
    for lock in locks:
        [run] = [line for line in runs if f"-r {lock} " in line]
        assert "/pip-audit " in run
        assert run.count(" -r ") == 1
        assert "|| echo" in run


def ruleset(name: str) -> dict[str, Any]:
    """A ruleset as exported from the repository's settings to .github/rulesets (SECURITY.md)."""
    path = ROOT / ".github" / "rulesets" / f"{name}.json"
    exported: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return exported


def test_release_tags_cannot_be_moved_or_deleted() -> None:
    """ADR 0022 relies on it and SUP-007 asks to show it: the tag ruleset keeps every release tag
    on the commit CI tagged."""
    tags = ruleset("v-star")
    assert (tags["target"], tags["enforcement"]) == ("tag", "active")
    assert tags["conditions"]["ref_name"]["include"] == ["refs/tags/v*"]
    assert {"deletion", "non_fast_forward", "update"} <= {rule["type"] for rule in tags["rules"]}


BYPASS = {  # what SECURITY.md says of a ruleset whose bypass actors have this mode
    "always": "can bypass it at any time",
    "pull_request": "can bypass it only through a pull request",
}


def test_security_md_names_who_can_bypass_each_ruleset() -> None:
    """#102: SECURITY.md stated the protections of main and of the release tags as if they held
    for everyone, while both rulesets let a repository role bypass them always; the maintainer's
    login has it (`current_user_can_bypass: always`), and the agent works through that login.
    The bullet of each ruleset says who can bypass it, and how, as the export has it."""
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    bullets = re.split(r"\n(?=- )", security.partition("## How the repository")[2])
    for name in ("main", "v-star"):
        [bullet] = [b for b in bullets if f"(ruleset `{name}`)" in b]
        bullet = " ".join(bullet.split())
        modes = {actor["bypass_mode"] for actor in ruleset(name)["bypass_actors"]}
        expected = {BYPASS[mode] for mode in modes} or {"nobody can bypass it"}
        for phrase in expected:
            assert phrase in bullet, f"{name}: {phrase!r} not in {bullet!r}"
        if modes:
            assert "the maintainer's login, and the agent through it," in bullet, bullet


GITHUB_ACTIONS = 15368  # the app id of GitHub Actions: no other app can report a required check


def test_main_takes_pull_requests_that_passed_every_job_of_ci() -> None:
    """SUP-007: no push, force push or deletion on main, and a squash merge only after the jobs
    CI runs on a pull request passed. A job renamed in ci.yml without the ruleset would block
    every merge, so the required checks are the names of those jobs, the matrix spelt out as a
    pull request runs it (without a version it would exclude there)."""
    main = ruleset("main")
    assert (main["target"], main["enforcement"]) == ("branch", "active")
    assert main["conditions"]["ref_name"]["include"] == ["~DEFAULT_BRANCH"]
    rules = {rule["type"]: rule.get("parameters", {}) for rule in main["rules"]}
    assert {"deletion", "non_fast_forward", "pull_request", "required_status_checks"} <= set(rules)
    assert rules["pull_request"]["allowed_merge_methods"] == ["squash"]
    checks = rules["required_status_checks"]["required_status_checks"]
    assert {check["integration_id"] for check in checks} == {GITHUB_ACTIONS}
    names = set()
    for text in workflow_jobs("ci.yml").values():
        if "github.event_name == 'push'" in text:  # the release: on main, never on a pull request
            continue
        [name] = re.findall(r"^    name: (.+)$", text, flags=re.MULTILINE)
        versions = re.findall(r"^\s+python: \[(.+)\]$", text, flags=re.MULTILINE)
        values = [v.strip(' "') for v in versions[0].split(",")] if versions else [""]
        excluded = re.search(r"'pull_request'\s+&& fromJSON\('(\[.*?\])'\)", text)
        if excluded:
            values = [v for v in values if {"python": v} not in json.loads(excluded[1])]
        names |= {name.replace("${{ matrix.python }}", value) for value in values}
    assert {check["context"] for check in checks} == names
    assert {f"test (Python 3.{minor})" for minor in (11, 12, 13, 14)} <= names


def test_a_release_is_tagged_by_ci_or_by_release_due_while_releases_wait() -> None:
    """SUP-001: CI's job tags a pre-release, a release candidate too, at once, and a release too
    while there is no cooldown; with one it leaves a release to release-due.yml, which every hour
    tags the version commit of main once it is due and CI passed on it, and starts its release
    once: it had tagged 2.0.0a1 before CI on main had finished. Its hourly schedule is there
    exactly while releases wait: without a cooldown each run only took Actions minutes, with one
    and no schedule nothing would tag a release."""
    release = workflow_jobs("ci.yml")["release"]
    assert "python3 -I tools/release_plan.py tag --base" in release
    assert release.count("steps.plan.outputs.waits != 'true'") == 2
    due = (ROOT / ".github" / "workflows" / "release-due.yml").read_text(encoding="utf-8")
    plan = (ROOT / "tools" / "release_plan.py").read_text(encoding="utf-8")
    cooldown = re.search(r"^COOLDOWN_S = (.+)$", plan, flags=re.MULTILINE)
    assert cooldown is not None
    triggers = due.partition("\non:\n")[2].partition("\n\n")[0]
    hourly = re.search(r'^  schedule:\n    - cron: "\d+ \* \* \* \*"$', triggers, re.MULTILINE)
    assert (hourly is not None) is (cooldown[1] != "0"), triggers
    assert "  workflow_dispatch:" in triggers  # a workflow needs a trigger; by hand it is harmless
    assert "python3 -I tools/release_plan.py due" in due
    assert "SHA: ${{ steps.plan.outputs.sha }}" in due
    assert 'ask run list --workflow ci.yml --commit "$SHA" --event push --status success' in due


def test_the_guides_say_that_a_release_waits_a_day_while_it_does() -> None:
    """After 2026-12-01, with COOLDOWN_S a day again, CONTRIBUTING.md's list of what stands between
    the agent and a signed release still said that a release is tagged at once, and the comment of
    CI's release job that there is no cooldown: a reader was told that the day to stop a release
    did not exist. What each says follows COOLDOWN_S."""
    plan = (ROOT / "tools" / "release_plan.py").read_text(encoding="utf-8")
    cooldown = re.search(r"^COOLDOWN_S = (.+)$", plan, flags=re.MULTILINE)
    assert cooldown is not None
    stated = {
        "CONTRIBUTING.md": "A release is tagged a day after its version reached `main`",
        ".github/workflows/ci.yml": (
            "While a release waits a day (SUP-001; COOLDOWN_S in tools/release_plan.py)"
        ),
    }
    for path, statement in stated.items():
        text = " ".join((ROOT / path).read_text(encoding="utf-8").replace("# ", "").split())
        assert (statement in text) is (cooldown[1] != "0"), path


def test_development_md_says_how_to_export_a_ruleset_again() -> None:
    """The tests read the export of the rulesets, not the settings, which SECURITY.md calls the
    authority: an export edited by hand passes them while the settings differ. development.md says
    how to export a ruleset again from GitHub's API, and each export has the fields that command
    keeps, in the form it writes: gh's --jq sorts the keys of an object, so an export in the API's
    order showed every key moved, as if it were drift, the first time it was exported again."""
    guide = (ROOT / "docs" / "development.md").read_text(encoding="utf-8")
    command = re.search(
        r"^gh api repos/dkuenzel/meshcore-home-gateway/rulesets/<id> \\\n"
        r"  --jq '\{([\w, ]+)\}' \\\n"
        r"  \| python3 -m json\.tool --indent 2 --sort-keys >\.github/rulesets/<name>\.json$",
        guide,
        flags=re.MULTILINE,
    )
    assert command is not None
    kept = {field.strip() for field in command[1].split(",")}
    for name in ("main", "v-star"):
        assert set(ruleset(name)) == kept, name
        assert ruleset(name)["name"] == name
        text = (ROOT / ".github" / "rulesets" / f"{name}.json").read_text(encoding="utf-8")
        assert text == json.dumps(ruleset(name), indent=2, sort_keys=True) + "\n", name


def step_condition(workflow: str, job: str, name: str) -> str:
    """The `if:` of the step called `name` in a job of a workflow, folded to one line."""
    for step in re.split(r"\n(?=      - )", workflow_jobs(workflow)[job]):
        if re.search(rf"^(?:      - |        )name: {re.escape(name)}$", step, flags=re.MULTILINE):
            found = re.search(r"^        if: (?:>-\n)?((?:.+\n)*?)        \w+:", step, re.MULTILINE)
            assert found is not None, f"{workflow}, {job}: the step {name!r} has no if:"
            return " ".join(found[1].split())
    raise AssertionError(f"{workflow}, {job}: no step {name!r}")


def test_release_due_starts_a_release_only_once_ci_passed_on_it() -> None:
    """#84 review: release-due.yml asked CI only before it made the tag. On a release tag pushed by
    hand it would start release.yml every hour, now that a run admit refused does not count, and
    admit would refuse each while CI had not passed on the commit. It asks CI before it starts a
    release too; a pre-release that has its tag is started as before, as CI's job would."""
    tested = "steps.plan.outputs.due == 'true' && steps.released.outputs.released != 'true'"
    assert step_condition("release-due.yml", "due", "CI passed on the version commit") == tested
    tagged = "steps.tested.outputs.passed == 'true' && steps.plan.outputs.exists != 'true'"
    assert step_condition("release-due.yml", "due", "Annotated tag on the version commit") == tagged
    started = (
        "steps.plan.outputs.due == 'true' && steps.released.outputs.released != 'true'"
        " && (steps.tested.outputs.passed == 'true'"
        " || (steps.plan.outputs.exists == 'true' && steps.plan.outputs.final != 'true'))"
    )
    assert step_condition("release-due.yml", "due", "Start the release on the tag") == started


def test_release_yml_publishes_only_a_tag_ci_would_have_made() -> None:
    """#84: a tag pushed by hand started the release at once, without the commit on main, CI on
    main or the day of waiting. The first job admits a tag on main, a release only where
    release-due.yml would tag it, with CI passed and the workflow enabled (the steps run below);
    nothing is built or published before it. A tag on a commit off main brings its own
    release.yml, which may lack the job (SECURITY.md)."""
    jobs = workflow_jobs("release.yml")
    admit = jobs["admit"]
    assert "      - uses: actions/checkout@" in admit
    assert "          fetch-depth: 0 # main, the version commit and the tags\n" in admit
    assert 'python3 -I tools/release_plan.py admit "$TAG" >>"$GITHUB_OUTPUT"' in admit
    assert admit.count("if: startsWith(github.ref, 'refs/tags/v')\n") == 2  # a branch: dry run
    assert admit.count("        if: steps.plan.outputs.final == 'true'\n") == 2  # the steps below
    permissions = re.search(r"\n    permissions:\n((?:      .*\n)+)", admit)
    assert permissions is not None
    assert permissions[1].splitlines() == [
        "      contents: read",
        "      actions: read # whether CI passed on a release, and release-due.yml is enabled",
    ]
    assert "    needs: admit\n" in jobs["check"]
    assert "    needs: admit\n" in jobs["build"]
    assert "    needs: [admit, check, build, rebuild]\n" in jobs["publish"]
    assert next(iter(jobs)) == "admit"  # before every other job


def step_script(workflow: str, job: str, name: str) -> str:
    """The script of the step called `name` in a job of a workflow: its `run: |` block."""
    for step in re.split(r"\n(?=      - )", workflow_jobs(workflow)[job]):
        if re.search(rf"^(?:      - |        )name: {re.escape(name)}$", step, flags=re.MULTILINE):
            script = step.partition("        run: |\n")[2]
            assert script, f"{workflow}, {job}: the step {name!r} has no run: | block"
            return textwrap.dedent(script)
    raise AssertionError(f"{workflow}, {job}: no step {name!r}")


# How a Linux runner runs a step without `shell:`, as all of ours are: `bash -e {0}`, without
# pipefail, so a failure within a pipeline stops a step only by its own `set -euo pipefail`.
STEP_SHELL = (BASH, "-e")


@dataclass
class Ran:
    status: int
    output: str
    calls: list[str]  # the arguments of each call of gh
    naps: list[str]  # the seconds of each call of sleep


Reply = tuple[str, int]  # what gh prints, and its exit status


def _replies(path: Path, replies: list[Reply]) -> str:
    """The case branch of a stub gh that gives the n-th reply at the n-th call (counted in the
    file `path`), and the last one after that."""
    lines = [f"    n=$(( $(cat {shlex.quote(str(path))} 2>/dev/null || echo 0) + 1 ))"]
    lines += [f'    echo "$n" >{shlex.quote(str(path))}', '    case "$n" in']
    for n, (text, status) in enumerate(replies, 1):
        if status == 0:
            said = f"printf '%s' {shlex.quote(text)}"
        else:  # as gh on an HTTP error: the error's document on stdout, its message on stderr
            message = json.dumps({"message": text})
            said = f"printf '%s' {shlex.quote(message)}; echo {shlex.quote(f'gh: {text}')} >&2"
        lines.append(f"      {n if n < len(replies) else '*'}) {said}; exit {status} ;;")
    return "\n".join([*lines, "    esac ;;"])


def run_step(
    tmp_path: Path, script: str, answers: dict[str, Reply | list[Reply]], **env: str
) -> Ran:
    """Runs a step's script as a GitHub runner does (STEP_SHELL) with the step's `env`.
    The `gh` it calls answers arguments that start with a key of `answers` with its reply, or
    with the n-th of a list of replies at the n-th such call and the last one after that. A reply
    with status 0 prints its text (what gh prints after --jq); any other fails as gh does on an
    HTTP error, with the text as its message (`Server Error (HTTP 502)`). Any other call fails.
    Its `sleep` returns at once."""
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    log, naps, counts = tmp_path / "gh.log", tmp_path / "naps", tmp_path / "counts"
    log.unlink(missing_ok=True)
    naps.unlink(missing_ok=True)
    shutil.rmtree(counts, ignore_errors=True)
    counts.mkdir()
    cases = "".join(
        f"  {shlex.quote(start)}*)\n"
        + _replies(counts / str(i), replies if isinstance(replies, list) else [replies])
        + "\n"
        for i, (start, replies) in enumerate(answers.items())
    )
    executable(
        tools / "gh",
        f'#!/bin/bash\necho "$*" >>{shlex.quote(str(log))}\ncase "$*" in\n{cases}esac\n'
        'echo "gh: no answer for $*" >&2\nexit 2\n',
    )
    executable(tools / "sleep", f'#!/bin/bash\necho "$1" >>{shlex.quote(str(naps))}\n')
    (tmp_path / "step.sh").write_text(script, encoding="utf-8")
    ran = subprocess.run(  # noqa: S603 - our workflow's own script with a stub gh
        [*STEP_SHELL, str(tmp_path / "step.sh")],
        env={"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", **env},
        capture_output=True,
        text=True,
        check=False,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    napped = naps.read_text(encoding="utf-8").split() if naps.exists() else []
    return Ran(ran.returncode, ran.stdout + ran.stderr, calls, napped)


SHA = "1" * 40
CI_PASSED = f"run list --workflow ci.yml --commit {SHA} --event push --status success"
SERVER_ERROR = ("Server Error (HTTP 502)", 1)  # GitHub's API at times


def test_release_yml_refuses_a_release_without_ci_passed_on_main(tmp_path: Path) -> None:
    """#84 review: the step was only read as text; with its refusal turned into a warning, a
    release without CI passed on main was published, and every test stayed green. It asks six
    times, half a minute apart, for the run that started it on main to end, and refuses within
    the job's time: ten questions with a nap after each, the last one too, slept the job's five
    minutes away, and GitHub stopped it before the refusal, as if the runner had failed."""
    script = step_script("release.yml", "admit", "CI passed on the commit of a release")
    env = {"SHA": SHA, "GH_REPO": "owner/repo", "GH_TOKEN": "token"}
    failed = run_step(tmp_path, script, {CI_PASSED: ("0", 0)}, **env)
    assert failed.status == 1
    assert f"::error::CI has not passed on {SHA} on main" in failed.output
    assert failed.calls == [f"{CI_PASSED} --json databaseId --jq length"] * 6
    assert failed.naps == ["30"] * 5
    admit = workflow_jobs("release.yml")["admit"]
    timeout = re.search(r"^    timeout-minutes: (\d+)$", admit, flags=re.MULTILINE)
    assert timeout is not None
    # two minutes for the rest: the checkout of the whole history, the plan and the questions
    assert sum(map(int, failed.naps)) + 120 <= int(timeout[1]) * 60
    assert run_step(tmp_path, script, {CI_PASSED: ("1", 0)}, **env).status == 0
    assert run_step(tmp_path, script, {CI_PASSED: ("", 1)}, **env).status == 1  # gh failed


def test_release_yml_admits_a_release_once_the_ci_run_that_started_it_passed(
    tmp_path: Path,
) -> None:
    """Without a cooldown CI's job tags a release and starts release.yml from within its own run,
    which has not ended when admit asks: a run on main counts once it passed, moments later."""
    script = step_script("release.yml", "admit", "CI passed on the commit of a release")
    tools = tmp_path / "tools"
    tools.mkdir()
    asked = tmp_path / "asked"
    executable(  # the run is in progress at the first question, passed at the second
        tools / "gh",
        f'#!/bin/bash\necho "$*" >>{shlex.quote(str(asked))}\n'
        f"if (( $(wc -l <{shlex.quote(str(asked))}) > 1 )); then echo 1; else echo 0; fi\n",
    )
    executable(tools / "sleep", "#!/bin/bash\n")
    (tmp_path / "step.sh").write_text(script, encoding="utf-8")
    ran = subprocess.run(  # noqa: S603 - our workflow's own script with a stub gh
        [*STEP_SHELL, str(tmp_path / "step.sh")],
        env={"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "SHA": SHA},
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert len(asked.read_text(encoding="utf-8").splitlines()) == 2


STATE = "api repos/owner/repo/actions/workflows/release-due.yml --jq .state"


@pytest.mark.parametrize("state", ["disabled_manually", "disabled_inactivity", "deleted"])
def test_release_yml_refuses_a_release_while_release_due_is_disabled(
    tmp_path: Path, state: str
) -> None:
    """#84 review: disabling release-due.yml stops a release within its day, but a tag pushed by
    hand after the day was still published. The first job now refuses a release while the
    workflow is not active; a pre-release does not ask."""
    script = step_script("release.yml", "admit", "No release while release-due.yml is disabled")
    env = {"GH_REPO": "owner/repo", "GH_TOKEN": "token"}
    stopped = run_step(tmp_path, script, {STATE: (state, 0)}, **env)
    assert stopped.status == 1
    assert f"::error::release-due.yml is {state}" in stopped.output
    assert stopped.calls == [STATE]
    assert run_step(tmp_path, script, {STATE: ("active", 0)}, **env).status == 0
    assert run_step(tmp_path, script, {STATE: ("", 1)}, **env).status == 1  # gh failed


ADMIT_JOB = re.search(r"^    name: (.+)$", workflow_jobs("release.yml")["admit"], re.MULTILINE)
RUNS = "run list --workflow release.yml --branch v2.0.1 --json databaseId --jq .[].databaseId"
REFUSED = (
    '--json jobs --jq [.jobs[] | select(.name == "a tag that CI would make" and .conclusion'
    ' == "failure")] | length'
)


@pytest.mark.parametrize(
    ("runs", "refused", "started"),
    [
        ("", {}, True),  # no run yet
        ("7\n", {"7": "1"}, True),  # a tag pushed by hand within the day: admit refused it
        ("7\n8\n", {"7": "1", "8": "1"}, True),
        ("7\n", {"7": "0"}, False),  # it ran: a release that failed is followed by the next
        ("7\n8\n", {"7": "1", "8": "0"}, False),
    ],
)
def test_release_due_starts_a_release_that_admit_refused_before(
    tmp_path: Path, runs: str, refused: dict[str, str], started: bool
) -> None:
    """#84 review: a release tag pushed by hand within the day made a run that admit refused;
    release-due.yml counted it as the release's run and never started the release once it was
    due. A run whose job admit failed has not tried the release; any other run has."""
    assert ADMIT_JOB is not None
    assert ADMIT_JOB[1] == "a tag that CI would make"  # the name REFUSED selects
    script = step_script("release-due.yml", "due", "Start the release on the tag")
    answers: dict[str, Reply | list[Reply]] = {RUNS: (runs, 0), "workflow run": ("", 0)}
    answers |= {f"run view {run} {REFUSED}": (count, 0) for run, count in refused.items()}
    env = {"TAG": "v2.0.1", "GH_REPO": "owner/repo", "GH_TOKEN": "token"}
    ran = run_step(tmp_path, script, answers, **env)
    assert ran.status == 0, ran.output
    assert ("workflow run release.yml --ref v2.0.1" in ran.calls) is started, ran.calls
    assert ("release.yml ran on v2.0.1 already" in ran.output) is not started


def test_release_due_starts_no_release_while_it_cannot_list_the_runs(tmp_path: Path) -> None:
    """#84 review: the runs on the tag were listed in a `for` loop's word list, where a failing gh
    does not stop the step (bash checks the loop's body, not its words). An API error counted as
    no run and started a release that had failed already, or a second run of one still running.
    The step stops instead, as it did before #84, once it asked again in vain, and the next hour
    asks again."""
    script = step_script("release-due.yml", "due", "Start the release on the tag")
    answers: dict[str, Reply | list[Reply]] = {RUNS: SERVER_ERROR, "workflow run": ("", 0)}
    env = {"TAG": "v2.0.1", "GH_REPO": "owner/repo", "GH_TOKEN": "token"}
    ran = run_step(tmp_path, script, answers, **env)
    assert ran.status != 0, ran.output
    assert not any(call.startswith("workflow run") for call in ran.calls), ran.calls
    assert ran.naps == ["10", "20", "40"]


RELEASED = ("release-due.yml", "due", "The tag's release")
RELEASE = "api repos/owner/repo/releases/tags/v2.0.1 --jq .tag_name"
NOT_FOUND = ("Not Found (HTTP 404)", 1)
DUE_ENV = {"TAG": "v2.0.1", "SHA": SHA, "GH_REPO": "owner/repo", "GH_TOKEN": "token"}


def test_release_due_asks_only_whether_the_release_is_out_once_it_is(tmp_path: Path) -> None:
    """An hourly run for a version that was released asked whether CI had passed, listed the runs
    of release.yml and asked for each, and only then whether the release was out: an HTTP 502 of
    GitHub's API to any of these turned a run red that had nothing to do. It asks first whether
    the tag's release is out, and then asks nothing more."""
    job = workflow_jobs(RELEASED[0])["due"]
    steps = re.findall(r"^      - (?:id: \w+\n        )?name: (.+)$", job, flags=re.MULTILINE)
    assert steps.index(RELEASED[2]) == steps.index("CI passed on the version commit") - 1
    exists = "steps.plan.outputs.due == 'true' && steps.plan.outputs.exists == 'true'"
    assert step_condition(*RELEASED) == exists
    output = tmp_path / "output"
    env = DUE_ENV | {"GITHUB_OUTPUT": str(output)}
    ran = run_step(tmp_path, step_script(*RELEASED), {RELEASE: ("v2.0.1", 0)}, **env)
    assert ran.status == 0, ran.output
    assert (ran.calls, ran.naps) == ([RELEASE], [])
    assert "v2.0.1 is released already" in ran.output
    assert output.read_text(encoding="utf-8") == "released=true\n"
    skipped = "steps.released.outputs.released != 'true'"
    for later in ("CI passed on the version commit", "Start the release on the tag"):
        assert skipped in step_condition(RELEASED[0], "due", later)


@pytest.mark.parametrize(
    ("replies", "released", "naps"),
    [
        ([NOT_FOUND], False, []),  # not released yet: an answer, not a failure
        ([SERVER_ERROR, SERVER_ERROR, ("v2.0.1", 0)], True, ["10", "20"]),
        ([SERVER_ERROR, NOT_FOUND], False, ["10"]),
    ],
)
def test_release_due_asks_again_while_githubs_api_fails(
    tmp_path: Path, replies: list[Reply], released: bool, naps: list[str]
) -> None:
    """GitHub's API answers with an HTTP 5xx at times. A failure is no answer: the step asks again
    after 10, 20 and 40 s. A release not found is an answer: the release is not out yet."""
    output = tmp_path / "output"
    env = DUE_ENV | {"GITHUB_OUTPUT": str(output)}
    ran = run_step(tmp_path, step_script(*RELEASED), {RELEASE: replies}, **env)
    assert ran.status == 0, ran.output
    assert (len(ran.calls), ran.naps) == (len(replies), naps)
    assert output.exists() is released


def test_release_due_stops_when_githubs_api_fails_each_time(tmp_path: Path) -> None:
    """A failure that lasts is not taken for an answer: the run fails, and nothing is tagged or
    started (the steps after it ask for themselves, and fail as well)."""
    output = tmp_path / "output"
    env = DUE_ENV | {"GITHUB_OUTPUT": str(output)}
    ran = run_step(tmp_path, step_script(*RELEASED), {RELEASE: SERVER_ERROR}, **env)
    assert ran.status != 0
    assert (len(ran.calls), ran.naps) == (4, ["10", "20", "40"])
    assert "gh: Server Error (HTTP 502)" in ran.output
    assert not output.exists()


def test_release_due_asks_its_other_questions_again_while_githubs_api_fails(
    tmp_path: Path,
) -> None:
    """While a release is not out, the run asks more: whether CI passed, the runs of release.yml
    and each run's job admit. Each is asked again while the API fails, and what gh prints of a
    failure (the error's document) is no answer, such as a run."""
    output = tmp_path / "output"
    env = DUE_ENV | {"GITHUB_OUTPUT": str(output)}
    tested = step_script("release-due.yml", "due", "CI passed on the version commit")
    flaky: dict[str, Reply | list[Reply]] = {CI_PASSED: [SERVER_ERROR, ("1", 0)]}
    ran = run_step(tmp_path, tested, flaky, **env)
    assert ran.status == 0, ran.output
    assert (output.read_text(encoding="utf-8"), ran.naps) == ("passed=true\n", ["10"])
    output.unlink()
    failing = run_step(tmp_path, tested, {CI_PASSED: SERVER_ERROR}, **env)
    assert failing.status != 0
    assert failing.naps == ["10", "20", "40"]
    assert not output.exists()
    started = step_script("release-due.yml", "due", "Start the release on the tag")
    flaky = {
        RUNS: [SERVER_ERROR, ("7\n", 0)],
        f"run view 7 {REFUSED}": [SERVER_ERROR, SERVER_ERROR, ("0", 0)],
        "workflow run": ("", 0),
    }
    ran = run_step(tmp_path, started, flaky, **env)
    assert ran.status == 0, ran.output
    assert "release.yml ran on v2.0.1 already" in ran.output
    assert ran.naps == ["10", "10", "20"]
    assert not any(call.startswith("workflow run") for call in ran.calls), ran.calls
    asks = set()
    for script in (tested, started):
        found = re.search(r"^ask\(\) \{.*?^\}$", script, re.MULTILINE | re.DOTALL)
        assert found is not None
        asks.add(found[0])
    assert len(asks) == 1  # the same function in both steps


VISIBILITY = "api repos/owner/repo --jq .visibility"
ATTEST = "Attest the build provenance of every file"
RELEASES = "api repos/owner/repo/releases?per_page=100 --paginate"
FINALS = "--jq .[] | select((.draft or .prerelease) | not) | .tag_name"


@pytest.mark.parametrize(("visibility", "public"), [("public", "true"), ("private", "false")])
def test_release_yml_attests_only_while_the_repository_is_public(
    tmp_path: Path, visibility: str, public: str
) -> None:
    """#201: GitHub attests in a private repository of a personal account only on Enterprise
    Cloud, so the publish job of a private repository would fail at the attestation. It attests
    while the repository is public; a gh that fails stops the release instead of leaving the
    attestation out."""
    script = step_script("release.yml", "publish", "Whether the repository is public")
    output = tmp_path / "output"
    env = {"GH_REPO": "owner/repo", "GH_TOKEN": "token", "GITHUB_OUTPUT": str(output)}
    ran = run_step(tmp_path, script, {VISIBILITY: (visibility, 0)}, **env)
    assert ran.status == 0, ran.output
    assert output.read_text(encoding="utf-8") == f"public={public}\n"
    output.unlink()
    assert run_step(tmp_path, script, {VISIBILITY: ("", 1)}, **env).status != 0
    assert not output.exists()
    condition = "steps.visibility.outputs.public == 'true'"
    assert step_condition("release.yml", "publish", ATTEST) == condition


@pytest.mark.parametrize("tag", ["v2.2.1", "v2.3.0a1"])
def test_release_yml_says_in_the_notes_that_a_release_has_no_attestation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tag: str
) -> None:
    """#201: a release without an attestation says so in its notes, and to check its files
    against SHA256SUMS; one with an attestation publishes its bundle beside the files."""
    script = step_script("release.yml", "publish", "Publish the release")
    monkeypatch.chdir(tmp_path)  # the step works in the directory the files were downloaded to
    (tmp_path / "release").mkdir()
    (tmp_path / "release" / "SHA256SUMS").write_text("sums\n", encoding="utf-8")
    notes = tmp_path / "release-notes.md"
    notes.write_text("Notes.\n", encoding="utf-8")
    env = {"GH_REPO": "owner/repo", "GH_TOKEN": "token", "TAG": tag, "BUNDLE": ""}
    version = tag.removeprefix("v")
    answers: dict[str, Reply | list[Reply]] = {"release create": ("", 0), RELEASES: ("v2.2.0", 0)}
    ran = run_step(tmp_path, script, answers, **env)
    assert ran.status == 0, ran.output
    assert notes.read_text(encoding="utf-8") == (
        "Notes.\n\nThis release was made while the repository was private: it has no attestation"
        " of its build provenance. Check its files against `SHA256SUMS`.\n"
    )
    [call] = [call for call in ran.calls if call.startswith("release create")]
    title = f"--title meshcore-home-gateway {version} --notes-file release-notes.md"
    assert call.startswith(f"release create {tag} --verify-tag {title}"), call
    assert ("--prerelease" in call) is (tag != "v2.2.1")
    assert call.endswith(" -- release/SHA256SUMS"), call
    bundle = tmp_path / "bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    notes.write_text("Notes.\n", encoding="utf-8")
    env["BUNDLE"] = str(bundle)
    attested = run_step(tmp_path, script, answers, **env)
    assert attested.status == 0, attested.output
    assert notes.read_text(encoding="utf-8") == "Notes.\n"
    published = tmp_path / "release" / f"meshcore-home-gateway-{version}.sigstore.json"
    assert published.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize(
    ("tag", "published", "latest"),
    [
        ("v2.3.1", "v2.3.0\nv2.2.1", "true"),
        ("v2.10.0", "v2.9.0\nv2.8.1", "true"),  # by version, not by text
        ("v1.0.0", "", "true"),  # the first release
        ("v2.2.2", "v2.3.0\nv2.2.1", "false"),  # a fix of an older line, beside a newer release
        ("v2.3.0", "v2.3.1\nv2.2.1", "false"),  # an older release's failed publication run again
    ],
)
def test_release_yml_makes_a_release_the_latest_unless_a_newer_one_is_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tag: str, published: str, latest: str
) -> None:
    """The latest release is what `releases/latest` serves, the address of the documented install
    and update command. GitHub makes a newly published release the latest one unless told, so a
    release published after one of a higher version would have become what every update installs.
    The step passes --latest with each publication: true unless a release of a higher version is
    out, which it asks GitHub when it publishes, and false for a pre-release."""
    script = step_script("release.yml", "publish", "Publish the release")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "release").mkdir()
    (tmp_path / "release" / "SHA256SUMS").write_text("sums\n", encoding="utf-8")
    (tmp_path / "release-notes.md").write_text("Notes.\n", encoding="utf-8")
    bundle = tmp_path / "bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    env = {"GH_REPO": "owner/repo", "GH_TOKEN": "token", "TAG": tag, "BUNDLE": str(bundle)}
    answers: dict[str, Reply | list[Reply]] = {"release create": ("", 0), RELEASES: (published, 0)}
    ran = run_step(tmp_path, script, answers, **env)
    assert ran.status == 0, ran.output
    asked, created = ran.calls
    assert asked == f"{RELEASES} {FINALS}"
    assert created.startswith(f"release create {tag} --verify-tag "), created
    assert f" --notes-file release-notes.md --latest={latest} -- release/" in created, created
    # a failing question stops the release, which a re-run then publishes
    failed = run_step(tmp_path, script, {**answers, RELEASES: SERVER_ERROR}, **env)
    assert failed.status != 0
    assert failed.calls == [f"{RELEASES} {FINALS}"]
    # a pre-release is never the latest: nothing to ask
    env["TAG"] = f"{tag}rc1"
    pre = run_step(tmp_path, script, answers, **env)
    assert pre.status == 0, pre.output
    [created] = pre.calls
    assert " --notes-file release-notes.md --prerelease --latest=false -- release/" in created


REACH = ("ci.yml", "firmware", "Whether the change reaches the firmware tests")


@pytest.mark.parametrize(
    ("changed", "reached"),
    [
        (["docs/design.md", "CHANGELOG.md", "tests/firmware/README.md"], False),
        (
            ["src/meshcore_home_gateway/dashboard.yaml", "src/meshcore_home_gateway/dashboard.py"],
            False,
        ),
        (
            ["src/meshcore_home_gateway/locale/de.po", "home-assistant/tests/test_overview.py"],
            False,
        ),
        (["tests/test_dashboard.py", "deploy/proxmox/meshcore-home-gateway-lxc.sh"], False),
        (["src/meshcore_home_gateway/bridge.py"], True),
        (["docs/design.md", "src/meshcore_home_gateway/radio/session.py"], True),
        (["tests/firmware/test_clock.py"], True),
        (["tools/fetch_firmware.py"], True),
        ([".github/workflows/ci.yml"], True),
    ],
)
def test_a_pull_request_runs_the_firmware_tests_where_it_reaches_them(
    tmp_path: Path, changed: list[str], reached: bool
) -> None:
    """The firmware tests take 20 minutes of a pull request's run: a change of only the docs, the
    dashboard, the translations, Home Assistant's tests, the installer or the unit tests leaves
    them to main, which runs them on every push. Any other change runs them, as does every push
    and every run by hand."""
    script = step_script(*REACH)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.org",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.org",
    }
    work = tmp_path / "work"
    assert git(tmp_path, env, "init", "--quiet", "--initial-branch=main", "work").returncode == 0
    for files, message in (([*changed, "README.md"], "base"), (changed, "change")):
        for name in files:  # the base, then the pull request's merge commit on it
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(f"{message}\n", encoding="utf-8")
        assert git(work, env, "add", "-A").returncode == 0
        assert git(work, env, "commit", "--quiet", "-m", message).returncode == 0
    (tmp_path / "step.sh").write_text(script, encoding="utf-8")
    for event, runs in (("pull_request", reached), ("push", True), ("workflow_dispatch", True)):
        output = tmp_path / f"{event}.output"
        ran = subprocess.run(  # noqa: S603 - our workflow's own script in a temporary repository
            [*STEP_SHELL, str(tmp_path / "step.sh")],
            cwd=work,
            env=env | {"EVENT": event, "GITHUB_OUTPUT": str(output)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert ran.returncode == 0, ran.stdout + ran.stderr
        wrote = output.read_text(encoding="utf-8") if output.exists() else ""
        assert (wrote == "run=true\n") is runs, (event, wrote, ran.stdout)
    fetch = "Fetch and build the firmware, then the tests against it"
    assert step_condition("ci.yml", "firmware", fetch) == "steps.reach.outputs.run == 'true'"


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def test_the_home_assistant_lock_keeps_its_overrides() -> None:
    """SUP-005: home-assistant/overrides.txt raises versions past known vulnerabilities, and only
    `make ha-lock` applies it: Dependabot's lock in #56 dropped them. Every package it names is
    locked at a version it allows."""
    home_assistant = ROOT / "home-assistant"
    overrides = (home_assistant / "overrides.txt").read_text(encoding="utf-8")
    raised = re.findall(r"^([\w.-]+)(>=|==)([\d.]+)$", overrides, flags=re.MULTILINE)
    assert raised
    for path in HOME_ASSISTANT_LOCKS:  # every series' lock: make ha-lock applies the same file
        lock = path.read_text(encoding="utf-8")
        locked = {
            name.lower().replace("_", "-"): version
            for name, version in re.findall(r"^([\w.-]+)==([\d.]+) ", lock, flags=re.MULTILINE)
        }
        for name, operator, version in raised:
            found = locked.get(name.lower().replace("_", "-"))
            assert found is not None, f"{name} is not in {path.name}: make ha-lock"
            allowed = _numbers(found) >= _numbers(version) if operator == ">=" else found == version
            assert allowed, f"{name}=={found} in {path.name}, {operator}{version} in overrides.txt"


def test_each_home_assistant_series_has_its_own_lock_and_environment(tmp_path: Path) -> None:
    """Since 2026.11 Home Assistant brings its own test plugin, and no lock holds both series
    (#115): HA_SERIES picks the series' lock and environment. Without its lock the series
    is not tested; only `make ha-lock HA_SERIES=…` writes it, under the cooldown."""
    default = make("--dry-run", "ha-lock")
    assert "uv pip compile requirements.in " in default.stdout
    assert "--output-file requirements.txt" in default.stdout
    series = make("--dry-run", "ha-lock", "HA_SERIES=2026.11")
    assert series.returncode == 0, series.stderr
    assert "uv pip compile requirements-2026.11.in " in series.stdout
    assert "--output-file requirements-2026.11.txt" in series.stdout
    assert f'--exclude-newer "{COOLDOWN_CUTOFF}"' in series.stdout
    assert (ROOT / "home-assistant" / "requirements-2026.11.in").is_file()
    for name, lock, venv in (
        ("", "requirements.txt", ".venv-homeassistant"),
        ("2026.11", "requirements-2026.11.txt", ".venv-homeassistant-2026.11"),
    ):
        environment = tmp_path / f"venv{name}"
        installed = make(
            "--dry-run",
            f"HA_SERIES={name}",
            f"HA_VENV={environment}",
            f"{environment}/.installed",
        )
        assert f"-r home-assistant/{lock}" in installed.stdout
        tested = make("--dry-run", "ha-test", f"HA_SERIES={name}")
        assert f"{venv}/bin/python -m pytest -c home-assistant/pytest.ini" in tested.stdout
    environment = tmp_path / "venv"
    missing = make("ha-test", "HA_SERIES=2000.1", f"HA_VENV={environment}")
    assert missing.returncode != 0
    assert (
        "no lock home-assistant/requirements-2000.1.txt yet; make ha-lock HA_SERIES=2000.1"
        in missing.stderr
    )
    assert not environment.exists()


def test_ci_tests_the_second_home_assistant_series() -> None:
    """The contract suite runs on both series in CI, each from its own lock (#115)."""
    job = workflow_jobs("ci.yml")["homeassistant-2026-11"]
    commands = job_commands(job)
    [run] = [c for c in commands if "ha-test" in make_targets(c)]
    assert "HA_SERIES=2026.11" in run
    assert "if:" not in job
    assert (ROOT / "home-assistant" / "requirements-2026.11.txt").is_file()
    release = workflow_jobs("ci.yml")["release"]
    assert re.search(r"needs: \[[^]]*\bhomeassistant-2026-11\b", release)


def test_make_targets_are_read_from_commands() -> None:
    assert make_targets("make check") == {"check"}
    assert make_targets('make --jobs="$(nproc)" firmware-test') == {"firmware-test"}
    assert make_targets("make ha-test HA_PYTHON=python") == {"ha-test"}
    assert make_targets("sudo apt-get update && make lint test") == {"lint", "test"}
    assert make_targets("python3 -I tools/release_plan.py tag") == set()


def test_dist_refuses_a_compiled_catalog(tmp_path: Path) -> None:
    """flit packs every file of the package, untracked ones too: a catalog Poedit compiled next
    to its PO file would reach the wheel and the sdist."""
    locale = tmp_path / "src" / "meshcore_home_gateway" / "locale"
    locale.mkdir(parents=True)
    (locale / "xx.po").write_text("", encoding="utf-8")
    (tmp_path / "requirements").mkdir()
    for name in ("requirements/dev.txt", "pyproject.toml"):
        (tmp_path / name).write_text("", encoding="utf-8")
    environment = tmp_path / "venv"
    environment.mkdir()
    for stamp in (".locked", ".installed"):  # newer than the lock and pyproject.toml
        (environment / stamp).write_text("", encoding="utf-8")
    tools = tmp_path / "tools"
    tools.mkdir()
    executable(tools / "python", '#!/bin/sh\necho "python $*" >>"$0.log"\n')
    options = [f"VENV={environment}", f"BIN={tools}", "MAKE=true"]
    env = {k: v for k, v in os.environ.items() if k not in MAKE_ENVIRONMENT}

    def dist() -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - our Makefile with fixed arguments
            [
                MAKE,
                "--no-print-directory",
                "-f",
                str(ROOT / "Makefile"),
                "-C",
                str(tmp_path),
                "dist",
                *options,
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    clean = dist()
    assert clean.returncode == 0, clean.stderr
    assert "-m build" in (tools / "python.log").read_text(encoding="utf-8")
    (tools / "python.log").unlink()
    (locale / "xx.mo").write_bytes(b"\xde\x12\x04\x95")
    refused = dist()
    assert refused.returncode != 0
    assert "src/meshcore_home_gateway/locale/xx.mo" in refused.stderr
    assert "flit would pack it" in refused.stderr
    assert not (tools / "python.log").exists()  # refused before the build


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("i18n_tool", ROOT / "tools" / "i18n.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["i18n_tool"] = module
    spec.loader.exec_module(module)
    return module


# `make release` with stubs for the build: a zipapp that names its version, release notes
STUB_PYTHON = """#!/bin/sh
case "$1" in
  -c) echo 9.9.9 ;;
  tools/build_pyz.py) printf '#!/bin/sh\\necho 9.9.9\\n' >"$5" && chmod +x "$5" ;;
  tools/release_notes.py) echo notes ;;
  tools/release_json.py) echo '{{}}' ;;
  *) exec {python} "$@" ;;
esac
"""


def test_a_release_publishes_the_pack_of_each_language_its_installer_offers(
    tmp_path: Path,
) -> None:
    """Beside the installer, which fetches it from its release (lxc.sh pack_text), listed in
    SHA256SUMS; refused when it is not the pack the installer pins."""
    tool = _load_tool()
    (tmp_path / "requirements").mkdir()
    for name in ("requirements/dev.txt", "pyproject.toml"):
        (tmp_path / name).write_text("", encoding="utf-8")
    environment = tmp_path / "venv"
    environment.mkdir()
    for stamp in (".locked", ".installed"):  # newer than the lock and pyproject.toml
        (environment / stamp).write_text("", encoding="utf-8")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    executable(stubs / "python", STUB_PYTHON.format(python=sys.executable))
    (tmp_path / "tools").mkdir()
    shutil.copy(ROOT / "tools" / "i18n.py", tmp_path / "tools" / "i18n.py")
    # EXT-004: the AsyncAPI document, from the snapshot, for the version the release builds
    asyncapi = ROOT / "tools" / "asyncapi.py"
    shutil.copy(asyncapi, tmp_path / "tools" / "asyncapi.py")
    spec = importlib.util.spec_from_file_location("asyncapi_tool", asyncapi)
    assert spec is not None
    assert spec.loader is not None
    snapshot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(snapshot)
    (tmp_path / "tests").mkdir()
    shutil.copy(snapshot.SNAPSHOT, tmp_path / snapshot.SNAPSHOT.relative_to(ROOT))
    (tmp_path / "docs").mkdir()

    def interface(version: str) -> None:
        subprocess.run(  # noqa: S603 - our tool with fixed arguments
            [
                sys.executable,
                str(tmp_path / "tools" / "asyncapi.py"),
                "--write",
                "--release",
                version,
            ],
            capture_output=True,
            check=True,
        )

    interface("9.9.9")
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in (
        "meshcore_home_gateway-9.9.9-py3-none-any.whl",
        "meshcore_home_gateway-9.9.9.tar.gz",
    ):
        (dist / name).write_text("", encoding="utf-8")
    (tmp_path / "deploy" / "systemd").mkdir(parents=True)
    unit = "deploy/systemd/meshcore-home-gateway.service"
    shutil.copy(ROOT / unit, tmp_path / unit)
    locale = tmp_path / "deploy" / "proxmox" / "locale"
    locale.mkdir(parents=True)
    pack = "# meshcore-home-gateway installer messages, xx\nmsg\tYes\t‹Yes›\n"
    (locale / "xx.messages").write_text(pack, encoding="utf-8")
    block = tool.pin_block({"en": "English", "xx": "Pseudo"}, {"xx": pack})
    pins = 'RELEASE_PYZ_SHA256=""\nRELEASE_UNIT_SHA256=""\n'
    script = f'#!/usr/bin/env bash\nRELEASE=""     # make release\n{pins}{block}'
    (locale.parent / "meshcore-home-gateway-lxc.sh").write_text(script, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in MAKE_ENVIRONMENT}

    def release() -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - our Makefile with fixed arguments
            [
                MAKE,
                "--no-print-directory",
                "-f",
                str(ROOT / "Makefile"),
                "-C",
                str(tmp_path),
                "release",
                f"VENV={environment}",
                f"BIN={stubs}",
                "MAKE=true",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    made = release()
    assert made.returncode == 0, made.stderr
    published = dist / "release" / "meshcore-home-gateway-lxc.xx.messages"
    assert published.read_text(encoding="utf-8") == pack
    digest = hashlib.sha256(pack.encode("utf-8")).hexdigest()
    sums = (dist / "release" / "SHA256SUMS").read_text(encoding="utf-8")
    assert f"{digest}  meshcore-home-gateway-lxc.xx.messages\n" in sums
    assert "  release.json\n" in sums  # ADR 0039
    assert f"[xx]={digest}" in (dist / "release" / "meshcore-home-gateway-lxc.sh").read_text(
        encoding="utf-8"
    )
    # OPS-016: the unit names the release it came with, also once a rollback keeps it
    released = (dist / "release" / "meshcore-home-gateway.service").read_text(encoding="utf-8")
    source = (ROOT / unit).read_text(encoding="utf-8").split("\n")
    assert released.split("\n") == [source[0], "# Version: 9.9.9", *source[2:]]
    assert "  meshcore-home-gateway.service\n" in sums
    # OPS-002: the installer pins what it installs, so its attestation covers the program
    pinning = (dist / "release" / "meshcore-home-gateway-lxc.sh").read_text(encoding="utf-8")
    for name, file in (
        ("PYZ", "meshcore-home-gateway-9.9.9.pyz"),
        ("UNIT", "meshcore-home-gateway.service"),
    ):
        digest = hashlib.sha256((dist / "release" / file).read_bytes()).hexdigest()
        assert f'\nRELEASE_{name}_SHA256="{digest}"\n' in pinning
        assert f"{digest}  {file}\n" in sums
    # EXT-004: the MQTT API for machines, as of this release
    api = (dist / "release" / "meshcore-home-gateway-9.9.9.asyncapi.yaml").read_bytes()
    assert api == (tmp_path / "docs" / "mqtt-api.asyncapi.yaml").read_bytes()
    assert b'\n    "version": "9.9.9",\n' in api
    assert f"{hashlib.sha256(api).hexdigest()}  meshcore-home-gateway-9.9.9.asyncapi.yaml\n" in sums

    (locale / "xx.messages").write_text(pack + "msg\tNo\t‹No›\n", encoding="utf-8")
    refused = release()
    assert refused.returncode != 0
    assert "deploy/proxmox/locale/xx.messages: not the pack the installer pins" in refused.stderr
    assert not (dist / "release" / "SHA256SUMS").exists()

    (locale / "xx.messages").write_text(pack, encoding="utf-8")
    text = (tmp_path / unit).read_text(encoding="utf-8")
    (tmp_path / unit).write_text(text.replace("# Version:", "# Release:"), encoding="utf-8")
    unnamed = release()
    assert unnamed.returncode != 0
    assert "release: the unit names no version" in unnamed.stderr
    assert not (dist / "release" / "SHA256SUMS").exists()

    (tmp_path / unit).write_text(text, encoding="utf-8")
    installer = locale.parent / "meshcore-home-gateway-lxc.sh"
    installer.write_text(script.replace(pins, 'RELEASE_PYZ_SHA256=""\n'), encoding="utf-8")
    unpinned = release()
    assert unpinned.returncode != 0
    assert "release: the installer pins no digests" in unpinned.stderr
    assert not (dist / "release" / "SHA256SUMS").exists()

    installer.write_text(script, encoding="utf-8")
    interface("9.9.8")
    stale = release()  # a version written without `make interface`
    assert stale.returncode != 0
    assert "docs/mqtt-api.asyncapi.yaml is not the snapshot's: make interface" in stale.stderr
    assert not (dist / "release" / "SHA256SUMS").exists()
