"""`update check`: the daily update check (ADR 0039), run by its own timer unit. The command
line imports this module for every command, the service's `run` too: so the module that fetches
(`updates`) is imported only when the check runs, and the service never loads it."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from meshcore_home_gateway import __version__
from meshcore_home_gateway.cli.common import DEFAULT_STATE_DIR, EX_FAILURE, EX_OK, tr, tr_help


def check_command(args: argparse.Namespace) -> int:
    from meshcore_home_gateway import updates  # noqa: PLC0415 - never in the service (ADR 0039)

    state_dir = args.state_dir or Path(os.environ.get("STATE_DIRECTORY", DEFAULT_STATE_DIR))
    error = updates.check(state_dir, __version__, updates.https_fetch())
    if error is not None:
        # Translators: {code} is a short code such as network or http_404
        print(tr("update check failed: {code}", code=error))
        return EX_FAILURE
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
