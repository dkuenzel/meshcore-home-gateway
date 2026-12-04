"""`install switch` (ADR 0036): the staged program becomes the installed one, then the
configuration the review wrote; refused unless root runs it from the program directory."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from meshcore_home_gateway import __version__, units
from meshcore_home_gateway.cli import install, main
from meshcore_home_gateway.cli.common import EX_FAILURE, EX_OK


@dataclass
class Host:
    """An installation's directories in a temporary root, and the systemctl calls."""

    root: Path
    calls: list[list[str]] = field(default_factory=list)

    @property
    def lib(self) -> Path:
        return self.root / "lib"

    @property
    def command(self) -> Path:
        return self.root / "bin" / "meshcore-home-gateway"

    @property
    def units(self) -> Path:
        return self.root / "units"

    @property
    def staged(self) -> Path:
        return self.lib / ".meshcore-home-gateway.pyz.new"

    @property
    def unit(self) -> Path:
        return self.root / "meshcore-home-gateway.service"

    @property
    def config(self) -> Path:
        return self.root / "config.toml"

    @property
    def new(self) -> Path:
        return self.root / "config.toml.new"


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    found = Host(tmp_path)
    for folder in (found.lib, found.command.parent, found.units):
        folder.mkdir()
    monkeypatch.setattr(install, "LIB", found.lib)
    monkeypatch.setattr(install, "BIN", found.command)
    monkeypatch.setattr(install, "UNITS", found.units)
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        found.calls.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    found.staged.write_bytes(b"new program")
    monkeypatch.setattr(sys, "argv", [str(found.staged)])
    found.unit.write_text("[Service]\n", encoding="utf-8")
    for path, text in ((found.config, "old\n"), (found.new, "new\n")):
        path.write_text(text, encoding="utf-8")
        path.chmod(0o640)
    return found


def test_the_program_switches_first_then_the_configuration(host: Host) -> None:
    kept = host.config.with_name("config.toml.2.2.1")
    argv = ["install", "switch", "--unit", str(host.unit), "--config", str(host.config)]
    assert main([*argv, "--config-new", str(host.new), "--keep", str(kept)]) == EX_OK
    target = host.lib / f"meshcore-home-gateway-{__version__}.pyz"
    assert target.read_bytes() == b"new program"
    assert not host.staged.exists()
    assert os.readlink(host.lib / "current.pyz") == target.name
    assert os.readlink(host.command) == str(host.lib / "current.pyz")
    installed = host.units / "meshcore-home-gateway.service"
    assert installed.read_text(encoding="utf-8") == "[Service]\n"
    assert stat.S_IMODE(installed.stat().st_mode) == 0o644
    for name, text in units.CHECK_UNITS.items():  # ADR 0039: the program carries them
        check = host.units / name
        assert check.read_text(encoding="utf-8") == text
        assert stat.S_IMODE(check.stat().st_mode) == 0o644
    assert host.calls == [
        ["systemctl", "daemon-reload"],
        ["systemctl", "enable", "--now", units.CHECK_TIMER],
    ]
    assert host.config.read_text(encoding="utf-8") == "new\n"
    assert kept.read_text(encoding="utf-8") == "old\n"
    assert stat.S_IMODE(kept.stat().st_mode) == 0o640
    assert not host.new.exists()


def test_a_configuration_that_cannot_be_kept_stops_the_switch_before_the_program(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy of the old configuration comes first: when it fails (a full disk), nothing is
    switched, and the old version runs on with its file."""

    def full(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shutil, "copy2", full)
    kept = host.config.with_name("config.toml.2.2.1")
    argv = ["install", "switch", "--unit", str(host.unit), "--config", str(host.config)]
    assert main([*argv, "--config-new", str(host.new), "--keep", str(kept)]) == EX_FAILURE
    assert host.staged.read_bytes() == b"new program"
    assert not (host.lib / "current.pyz").is_symlink()
    assert not host.command.is_symlink()
    assert list(host.units.iterdir()) == []
    assert host.calls == []
    assert host.config.read_text(encoding="utf-8") == "old\n"


def test_a_failing_systemd_leaves_the_program_and_its_configuration_switched(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The units come after the configuration: the next start of the new program reads the
    file the review wrote for it, not the old one."""

    def failing(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        host.calls.append(command)
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", failing)
    kept = host.config.with_name("config.toml.2.2.1")
    argv = ["install", "switch", "--unit", str(host.unit), "--config", str(host.config)]
    assert main([*argv, "--config-new", str(host.new), "--keep", str(kept)]) == EX_FAILURE
    target = host.lib / f"meshcore-home-gateway-{__version__}.pyz"
    assert os.readlink(host.lib / "current.pyz") == target.name
    assert host.calls == [["systemctl", "daemon-reload"]]
    assert host.config.read_text(encoding="utf-8") == "new\n"
    assert kept.read_text(encoding="utf-8") == "old\n"


def test_without_a_new_configuration_only_the_program_switches(host: Host) -> None:
    """Without --unit the units stay; the installed program itself stays where it is."""
    assert main(["install", "switch", "--config", str(host.config)]) == EX_OK
    assert host.config.read_text(encoding="utf-8") == "old\n"
    assert host.calls == []
    target = host.lib / f"meshcore-home-gateway-{__version__}.pyz"
    assert install.switch(target, __version__, None, host.config) == target
    assert target.read_bytes() == b"new program"


def test_the_installed_program_switches_only_the_configuration(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--review`: run through current.pyz, a link to the versioned file, which stays."""
    target = host.lib / f"meshcore-home-gateway-{__version__}.pyz"
    host.staged.rename(target)
    (host.lib / "current.pyz").symlink_to(target.name)
    monkeypatch.setattr(sys, "argv", [str(host.lib / "current.pyz")])
    kept = host.config.with_name(f"config.toml.{__version__}.review")
    argv = ["install", "switch", "--config", str(host.config), "--config-new", str(host.new)]
    assert main([*argv, "--keep", str(kept)]) == EX_OK
    assert target.read_bytes() == b"new program"
    assert os.readlink(host.lib / "current.pyz") == target.name
    assert (host.config.read_text(encoding="utf-8"), kept.read_text(encoding="utf-8")) == (
        "new\n",
        "old\n",
    )


def test_the_switch_is_refused_but_to_root_running_the_program_from_its_directory(
    host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", [str(host.unit)])
    assert main(["install", "switch"]) == EX_FAILURE
    assert "runs only as a program file in" in capsys.readouterr().err
    monkeypatch.setattr(sys, "argv", [str(host.staged)])
    assert main(["install", "switch", "--config-new", str(host.new)]) == EX_FAILURE
    assert "--config-new and --keep go together" in capsys.readouterr().err
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert main(["install", "switch"]) == EX_FAILURE
    assert "must run as root" in capsys.readouterr().err
    assert host.staged.exists()
