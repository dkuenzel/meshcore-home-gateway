"""The radio's clock against the host's: one bound for how far it may be off (#268). The session,
the advertiser and the findings use it; a change of it is a decision that holds for all three."""

from __future__ import annotations

from typing import Final

# Seconds the radio's clock may be off the host's, for three reasons that are one fact:
# 1. Nodes keep a contact's newest advert time and drop an older advert (BaseChatMesh.cpp:133-136),
#    so an advert stamped up to this far ahead never blocks the next one, which ADR 0033's
#    10 minutes (advertiser.INTERVAL_S) put after it.
# 2. Further ahead, the session restarts the radio to set its clock back (design §6.1), and the
#    advertiser refuses an advert (`clock_ahead`).
# 3. Further off, ahead or behind, the household is told (the findings `radio_clock_ahead` and
#    `radio_clock_behind`, SEC-002).
CLOCK_OFF_S: Final = 60.0
