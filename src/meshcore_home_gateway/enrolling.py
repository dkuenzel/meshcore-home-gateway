"""Enrolling (ADR 0038): a household mode that ends by itself. The rules are core.enrolling's;
this is the part that keeps them: the state file's section `enrolling` (state.EnrollingRecord),
settled with the host's clock at the start.

It is the advertiser's ledger. The claim of an advert at the radio's lock puts its time into the
section, and for one of the gateway's own one more into the daily cap; the charge of its airtime
writes the file at once, with the budget's level. A claim taken back (the radio built no advert,
or the file could not take the time of the gateway's own) puts the section back. The advertiser
starts its 10 minutes from the stored time of the last advert (`advert_at`), so that a restart
does not allow one at once.
"""

from __future__ import annotations

from collections.abc import Callable

from meshcore_home_gateway.core import enrolling
from meshcore_home_gateway.core.enrolling import Stored
from meshcore_home_gateway.state import EnrollingRecord
from meshcore_home_gateway.views import AdvertSource


class Enrolling:
    def __init__(self, record: EnrollingRecord, *, wall_clock: Callable[[], float]) -> None:
        """The section as stored, settled: a time ahead of the host's clock is set to now, an
        end more than 2 hours ahead closes the window, and the next write of the state file
        stores what changed."""
        self._record = record
        loaded = record.load()
        self._stored = enrolling.settle(loaded, wall_clock())
        if self._stored != loaded:
            record.put(self._stored)
        self._before: Stored | None = None  # the section before the last claim
        # why the gateway's own advert has not gone: the document's `advert_waiting`
        self.advert_waiting: str | None = None

    @property
    def advert_at(self) -> float | None:
        """The last advert written to the radio, of any source (wall clock); never ahead of the
        host's clock at the start."""
        return self._stored.advert_at

    # --- the advertiser's ledger ----------------------------------------------------------------

    def claim(self, at: float, name: str, source: AdvertSource) -> None:
        """An advert claimed at the radio's lock at `at`, carrying `name`: put into the section,
        which the charge of its airtime writes."""
        self._before = self._stored
        self._put(enrolling.claim(self._stored, at, name, own=source != "request"))

    def unclaim(self) -> None:
        """The last claim taken back: the section as before it, with what changed meanwhile;
        the refund of its airtime writes it."""
        if self._before is not None:
            self._put(enrolling.unclaim(self._stored, self._before))
            self._before = None

    def written(self, source: AdvertSource) -> None:
        """The radio queued the advert."""
        if source != "request":
            self.advert_waiting = None

    def refused(self, reason: str) -> None:
        """One of the gateway's own adverts was not written, for `reason`."""
        self.advert_waiting = reason

    def _put(self, stored: Stored) -> None:
        self._stored = stored
        self._record.put(stored)
