"""`install switch`: the staged program becomes the installed one, then the configuration the
update review wrote, then the units (ADR 0036, amends ADR 0006). The Proxmox installer stages
the program in the container and runs it as root; the shell keeps the packages, the user, the
download and the dialogs. Everything this needs is imported before the program renames its own
file: zipimport reads a module by its path."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from meshcore_home_gateway import units
from meshcore_home_gateway.cli.common import (
    DEFAULT_CONFIG,
    EX_FAILURE,
    EX_OK,
    PREFIX,
    tr,
    tr_help,
)

LIB = Path("/usr/local/lib/meshcore-home-gateway")
BIN = Path("/usr/local/bin/meshcore-home-gateway")
UNITS = Path("/etc/systemd/system")


def _replace_link(link: Path, target: str) -> None:
    """Point `link` at `target` at once: a new link beside it, renamed over it."""
    fresh = link.with_name(f".{link.name}.new")
    fresh.unlink(missing_ok=True)
    fresh.symlink_to(target)
    fresh.replace(link)


def _install_unit(unit: Path) -> None:
    """The unit file into systemd's directory, mode 0644, renamed into place."""
    _install_text(unit.name, unit.read_bytes())


def _install_text(name: str, text: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=UNITS, prefix=f".{name}.", delete=False) as fresh:
        fresh.write(text)
    os.chmod(fresh.name, 0o644)
    os.replace(fresh.name, UNITS / name)


def _keep_config(config: Path, kept: Path) -> None:
    """The old configuration kept under `kept` with its mode, owner and group."""
    status = config.stat()
    shutil.copy2(config, kept)
    os.chown(kept, status.st_uid, status.st_gid)
    os.chmod(kept, status.st_mode & 0o777)


def switch(
    program: Path,
    version: str,
    unit: Path | None,
    config: Path,
    config_new: tuple[Path, Path] | None = None,
) -> Path:
    """The switch, step 6 of ADR 0036, in an order that leaves the program and its
    configuration matching wherever a step fails: with `config_new` (the new file and where the
    old one is kept) the old file kept first; the program under its versioned name, `current.pyz`
    and the command pointing at it; the new file renamed into place, as `config review --apply`
    wrote it (mode 0640, the service's group); only then the unit with the update check's units
    that the program carries (ADR 0039), systemd reloaded and the check's timer enabled. Returns
    where the program now is."""
    if config_new is not None:
        _keep_config(config, config_new[1])
    target = LIB / f"meshcore-home-gateway-{version}.pyz"
    if program.resolve() != target.resolve():
        os.replace(program, target)
    _replace_link(LIB / "current.pyz", target.name)
    _replace_link(BIN, str(LIB / "current.pyz"))
    if config_new is not None:
        os.replace(config_new[0], config)
    if unit is not None:
        _install_unit(unit)
        for name, text in units.CHECK_UNITS.items():
            _install_text(name, text.encode())
        subprocess.run(["systemctl", "daemon-reload"], check=True)  # noqa: S607 - systemd's own
        timer = ["systemctl", "enable", "--now", units.CHECK_TIMER]
        subprocess.run(timer, check=True)  # noqa: S603 - a fixed command of systemd's
    return target


def switch_command(args: argparse.Namespace) -> int:
    from meshcore_home_gateway import __version__  # noqa: PLC0415 - before the rename

    if os.geteuid() != 0:
        print(PREFIX + tr("install switch must run as root"), file=sys.stderr)
        return EX_FAILURE
    program = Path(sys.argv[0]).resolve()  # current.pyz is a link to the versioned file
    if program.parent != LIB.resolve() or not program.is_file():
        print(
            PREFIX + tr("install switch runs only as a program file in {path}", path=LIB),
            file=sys.stderr,
        )
        return EX_FAILURE
    if (args.config_new is None) != (args.keep is None):
        print(PREFIX + tr("--config-new and --keep go together"), file=sys.stderr)
        return EX_FAILURE
    new = None if args.config_new is None else (args.config_new, args.keep)
    try:
        switch(program, __version__, args.unit, args.config, new)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(PREFIX + tr("install switch failed: {detail}", detail=exc), file=sys.stderr)
        return EX_FAILURE
    print(__version__)
    return EX_OK


def add_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    install = commands.add_parser(
        "install", help=tr_help("steps of the Proxmox installer inside the container (as root)")
    )
    actions = install.add_subparsers(required=True, metavar="action")
    parser = actions.add_parser(
        "switch",
        help=tr_help("make this staged program the installed one, then the new configuration"),
    )
    parser.set_defaults(handler=switch_command)
    parser.add_argument(
        "--unit", type=Path, default=None, help=tr_help("the systemd unit file to install")
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument(
        "--config-new",
        type=Path,
        default=None,
        help=tr_help("the configuration that `config review --apply` wrote, moved into place"),
    )
    parser.add_argument(
        "--keep", type=Path, default=None, help=tr_help("where the configuration before is kept")
    )
