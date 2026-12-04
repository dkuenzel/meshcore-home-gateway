"""`update check`: the daily update check (ADR 0039), run by its own timer unit. The command
line imports this module for every command, the service's `run` too: so the module that fetches
(`updates`) is imported only when the check runs, and the service never loads it."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from meshcore_home_gateway import __version__
from meshcore_home_gateway.cli.common import (
    DEFAULT_STATE_DIR,
    EX_FAILURE,
    EX_OK,
    EX_USAGE,
    PREFIX,
    tr,
    tr_help,
)


def check_command(args: argparse.Namespace) -> int:
    """The check as its unit runs it, as the gateway's user. As root it would leave files in
    `update/` that the service cannot read, outside the sandbox the check runs in: by hand,
    `systemctl start` runs the unit."""
    if os.geteuid() == 0:
        print(
            PREFIX
            # Translators: the command stays as it is
            + tr(
                "update check runs as the gateway's user, not as root: systemctl start "
                "meshcore-home-gateway-update-check"
            ),
            file=sys.stderr,
        )
        return EX_USAGE
    from meshcore_home_gateway import updates  # noqa: PLC0415 - never in the service (ADR 0039)

    state_dir = args.state_dir or Path(os.environ.get("STATE_DIRECTORY", DEFAULT_STATE_DIR))
    found = updates.check(state_dir, __version__, updates.https_fetch())
    if isinstance(found, str):
        # Translators: {code} is a short code such as network or http_404
        print(tr("update check failed: {code}", code=found))
        return EX_FAILURE
    # Translators: two versions, such as 2.3.0 and 2.2.1: the newest release offered to the
    # installed one, which a pre-release is only to a pre-release
    newest = tr(
        "the newest release is {newest}, the installed version {installed}",
        newest=found.version,
        installed=__version__,
    )
    print(newest)
    return EX_OK


def add_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    update = commands.add_parser("update", help=tr_help("the daily check for a new version"))
    actions = update.add_subparsers(required=True, metavar="action")
    parser = actions.add_parser(
        "check",
        help=tr_help(
            "fetch the newest release's release.json from GitHub into the state directory"
        ),
    )
    parser.set_defaults(handler=check_command)
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=None,
        help=tr_help("default: $STATE_DIRECTORY or /var/lib/meshcore-home-gateway"),
    )
