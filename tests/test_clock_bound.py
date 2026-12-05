"""One bound for the radio's clock (#268): how far its clock may be off the host's before the
session sets it back, the advertiser refuses an advert (`clock_ahead`) and the household is told
(the findings). Its reasons stand beside it in core.clock; behaviour at the bound is each user's
own test (test_advertiser, test_session, test_findings)."""

from __future__ import annotations

from types import ModuleType

import pytest

from meshcore_home_gateway import advertiser, findings
from meshcore_home_gateway.core import clock
from meshcore_home_gateway.radio import session


@pytest.mark.parametrize("module", [session, advertiser, findings], ids=lambda m: m.__name__)
def test_the_session_the_advertiser_and_the_findings_share_one_clock_bound(
    module: ModuleType,
) -> None:
    """The name each module checks against is core.clock's object, not an equal number of its
    own: a change of the bound changes all three."""
    assert vars(module)["CLOCK_OFF_S"] is clock.CLOCK_OFF_S


def test_an_advert_stamped_at_the_bound_never_blocks_the_next() -> None:
    """Nodes keep a contact's newest advert time and drop an older one (BaseChatMesh.cpp:133-136):
    with ADR 0033's 10 minutes between two adverts, one stamped up to the bound ahead is older
    than the next."""
    assert 0 < clock.CLOCK_OFF_S < advertiser.INTERVAL_S
