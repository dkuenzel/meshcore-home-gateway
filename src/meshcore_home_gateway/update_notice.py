"""The update entity (ADR 0039): what the daily check found, as the service shows it.

The check runs in a unit of its own and writes `update/` of the state directory; the service
reads that at its start and each hour and publishes the retained `update` document, which Home
Assistant's update entity reads. The service fetches nothing and imports nothing of the module
that does (`updates`): it reads two files and words them in `[homeassistant] language`.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from meshcore_home_gateway import __version__, i18n
from meshcore_home_gateway.core.release import (
    ASSET,
    REPOSITORY,
    Release,
    fixes_security,
    is_update,
    needs_acl,
    needs_home_assistant,
    parse_release,
    questions,
)
from meshcore_home_gateway.i18n import Translator
from meshcore_home_gateway.units import DIRECTORY

TITLE: Final = "meshcore-home-gateway"
SUMMARY_LIMIT: Final = 255  # Home Assistant's `release_summary`
READ_INTERVAL_S: Final = 3600.0
FILE_LIMIT: Final = 64 * 1024  # what the check takes of a release.json
CHECKED: Final = "checked.json"


def release_url(version: str) -> str:
    """The release's page, made from the validated version, never taken from the file."""
    return f"https://github.com/{REPOSITORY}/releases/tag/v{version}"


def _load(path: Path) -> object:
    """A JSON file the check wrote; None when it is missing, too large or no JSON, also JSON
    nested deeper than Python reads."""
    try:
        with path.open("rb") as file:
            data = file.read(FILE_LIMIT + 1)
    except OSError:
        return None
    if len(data) > FILE_LIMIT:
        return None
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


def _instant(value: object) -> str | None:
    """An ISO 8601 time with its offset, as the check writes it."""
    if not isinstance(value, str):
        return None
    try:
        return value if datetime.fromisoformat(value).tzinfo is not None else None
    except ValueError:
        return None


def read_checked(state_dir: Path) -> tuple[str | None, str | None]:
    """When a check last succeeded, and the last check's error, from `checked.json`."""
    checked = _load(state_dir / DIRECTORY / CHECKED)
    if not isinstance(checked, dict):
        return None, None
    error = checked.get("error")
    return _instant(checked.get("succeeded_at")), error if isinstance(error, str) else None


def read_found(state_dir: Path) -> tuple[Release | None, str | None]:
    """The release the last good check found, and when it found it: a check that failed since
    keeps both."""
    return parse_release(_load(state_dir / DIRECTORY / ASSET)), read_checked(state_dir)[0]


def summary(release: Release, installed: str, firmware: int | None, t: Translator) -> str:
    """What the update means here, in at most 255 characters: a security problem it fixes, how
    many new settings its review may ask about, the broker's new lines, the radio's firmware
    code (`firmware`, None where the firmware does not decide if contact requests are taken)
    when the release takes no contact requests from it, and the dashboard, with the Home
    Assistant it needs when that is newer. New settings only: release.json does not know the
    household's values, and the review may also ask again about an earlier recommendation that
    the configuration differs from without a kept mark (ADR 0039, amended)."""

    def tr(msgid: str, /, **values: object) -> str:
        return t.text(msgid, **values)

    def trn(singular: str, plural: str, n: int, /, **values: object) -> str:
        return t.plural(singular, plural, n, **values)

    sentences = []
    if fixes_security(release, installed):
        # Translators: security text (docs/translations.md): the summary of the update entity:
        # a version after the installed one fixed a vulnerability (SECURITY.md)
        sentences.append(tr("It fixes a security problem."))
    count = questions(release, installed)
    if count:
        # Translators: the summary of the update entity in Home Assistant (ADR 0039)
        sentences.append(
            trn(
                "The update may ask about {count} new setting.",
                "The update may ask about {count} new settings.",
                count,
            )
        )
    else:
        # Translators: the summary of the update entity in Home Assistant (ADR 0039)
        sentences.append(tr("The update asks about no new setting."))
    if needs_acl(release, installed):
        # Translators: the summary of the update entity; the command stays as it is. A broker
        # without a topic ACL needs no new lines
        sentences.append(
            tr(
                "With a topic ACL on the broker, give it the new lines first: "
                "meshcore-home-gateway broker acl."
            )
        )
    if firmware is not None and firmware not in release.firmware_codes:
        # Translators: the summary of the update entity: the new version refuses requests to add
        # or remove contacts with a firmware it is not tested with (core/profile.py)
        sentences.append(
            tr("It is not tested with the radio's firmware: it takes no contact requests.")
        )
    if needs_home_assistant(release):
        # Translators: the summary of the update entity: the generated dashboard (ADR 0019);
        # {version} is a release of Home Assistant, such as 2026.12
        sentences.append(
            tr(
                "Make the dashboard again after it; it needs Home Assistant {version} or later.",
                version=release.home_assistant,
            )
        )
    elif release.dashboard:
        # Translators: the summary of the update entity: the generated dashboard (ADR 0019)
        sentences.append(tr("Make the dashboard again after it."))
    return _fitting(sentences)


def _fitting(sentences: list[str]) -> str:
    """The sentences in their order, as many as fit in Home Assistant's 255 characters: one
    that does not fit is left out whole, with those after it; the release's page says all."""
    text = sentences[0]
    for sentence in sentences[1:]:
        if len(text) + 1 + len(sentence) > SUMMARY_LIMIT:
            break
        text = f"{text} {sentence}"
    return text


def document(
    installed: str,
    found: tuple[Release | None, str | None],
    firmware: int | None,
    t: Translator,
) -> dict[str, Any]:
    """The `update` document: the release found when it is an update for the installed
    version, else the installed version as the latest, which Home Assistant shows as no
    update."""
    release, checked_at = found
    shown = release if release is not None and is_update(release, installed) else None
    latest = shown.version if shown is not None else installed
    return {
        "installed_version": installed,
        "latest_version": latest,
        "title": TITLE,
        "release_url": release_url(latest),
        "release_summary": summary(shown, installed, firmware, t) if shown is not None else None,
        "checked_at": checked_at,
    }


class UpdateNotice:
    """The `update` document as it is now: the files read at the first call and then each
    hour, the radio's firmware code as `firmware` gives it now. While `[updates] check` is off
    nothing is read and there is no document: discovery announces no entity, and the observer
    clears the topic."""

    def __init__(
        self,
        state_dir: Path,
        language: str,
        *,
        check: bool,
        firmware: Callable[[], int | None],
        installed: str = __version__,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """`language`: `[homeassistant] language`, the summary's."""
        self._state_dir, self._t, self._check = state_dir, i18n.translator(language), check
        self._firmware, self._installed, self._mono = firmware, installed, monotonic
        self._found: tuple[Release | None, str | None] = (None, None)
        self._read_at: float | None = None

    def __call__(self) -> dict[str, Any] | None:
        if not self._check:
            return None
        now = self._mono()
        if self._read_at is None or now - self._read_at >= READ_INTERVAL_S:
            self._found, self._read_at = read_found(self._state_dir), now
        return document(self._installed, self._found, self._firmware(), self._t)
