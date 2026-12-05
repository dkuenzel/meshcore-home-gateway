"""Enrolling (ADR 0038): the pure rules of core/enrolling.py, without the service, and the
`enrolling` document that views.py builds from them."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from meshcore_home_gateway.core import enrolling
from meshcore_home_gateway.core.companion import DAY_S
from meshcore_home_gateway.core.enrolling import (
    ADDED_MAX,
    COPY_S,
    DAILY_CAP,
    KEY_CHANGED_S,
    LONGEST_S,
    WINDOW_S,
    Stored,
)
from meshcore_home_gateway.views import (
    ATTRIBUTE_LIMIT_BYTES,
    AddedDevice,
    encode,
    enrolling_document,
)
from tests.hostile_corpus import HOSTILE, LEGITIMATE, NEUTRAL

T0 = 1_796_378_400.0  # 2026-12-04T10:00:00+00:00, the record's example
KEY, NEW_KEY = "a1" * 32, "b2" * 32
NAMED = Stored(radio_key=KEY, radio_name="Gateway")


def window(stored: Stored) -> tuple[object, ...]:
    """What a request may change beside the id."""
    return (stored.started_at, stored.until, stored.added, stored.key_changed_at)


# --- the window ---------------------------------------------------------------------------------


def test_on_opens_a_window_of_30_minutes_and_empties_the_list_of_devices() -> None:
    """The last window's devices go, and so does the finding of a new key, which lasts until a
    window opens."""
    before = Stored(added=((KEY, T0 - 100.0),), key_changed_at=T0 - 50.0)
    opened = enrolling.request(before, "on", "r1", T0)
    assert (opened.started_at, opened.until, opened.id) == (T0, T0 + WINDOW_S, "r1")
    assert (opened.added, opened.key_changed_at) == ((), None)
    assert enrolling.is_open(opened, T0)
    assert enrolling.is_open(opened, T0 + WINDOW_S - 1)
    assert not enrolling.is_open(opened, T0 + WINDOW_S)
    assert enrolling.until_max(opened, T0) == T0 + LONGEST_S
    assert (WINDOW_S, LONGEST_S) == (1800, 7200)


def test_on_while_open_and_off_while_closed_change_nothing_but_the_id() -> None:
    opened = enrolling.request(Stored(), "on", "r1", T0)
    again = enrolling.request(opened, "on", "r2", T0 + 600)
    assert (window(again), again.id) == (window(opened), "r2")
    closed = enrolling.request(opened, "off", "r3", T0 + 60)
    off_again = enrolling.request(closed, "off", "r4", T0 + 120)
    assert (window(off_again), off_again.id) == (window(closed), "r4")
    assert window(enrolling.request(Stored(), "off", "r5", T0)) == window(Stored())


def test_off_closes_the_window_at_once_and_keeps_its_start() -> None:
    opened = enrolling.request(Stored(), "on", "r1", T0)
    closed = enrolling.request(opened, "off", "r2", T0 + 60)
    assert (closed.started_at, closed.until) == (T0, T0 + 60)
    assert not enrolling.is_open(closed, T0 + 60)


def test_extend_adds_30_minutes_up_to_2_hours_after_the_start() -> None:
    """Review point 2: to the end, not to now; never beyond until_max."""
    stored = enrolling.request(Stored(), "on", "r1", T0)
    for n, until in enumerate((T0 + 3600, T0 + 5400, T0 + 7200, T0 + 7200)):
        stored = enrolling.request(stored, "extend", f"e{n}", T0 + 60 * (n + 1))
        assert (stored.started_at, stored.until) == (T0, until)
    assert enrolling.until_max(stored, T0 + 300) == T0 + LONGEST_S
    late = enrolling.request(Stored(), "on", "r1", T0)
    late = enrolling.request(late, "extend", "e", T0 + WINDOW_S - 10)
    assert late.until == T0 + 2 * WINDOW_S


def test_extend_while_closed_opens_a_window_as_on_does() -> None:
    last = Stored(started_at=T0 - DAY_S, until=T0 - DAY_S + WINDOW_S, added=((KEY, T0 - DAY_S),))
    for stored in (Stored(), last):
        opened = enrolling.request(stored, "extend", "e", T0)
        assert window(opened) == window(enrolling.request(stored, "on", "o", T0))
        assert (opened.started_at, opened.until, opened.added) == (T0, T0 + WINDOW_S, ())


def test_a_request_with_the_id_of_the_last_one_taken_within_10_minutes_is_a_copy() -> None:
    """On the monotonic clock; a request without an id is never a copy."""
    last = ("cli-1a2b3c4d", 100.0)
    assert enrolling.is_copy("cli-1a2b3c4d", last, 100.0)
    assert enrolling.is_copy("cli-1a2b3c4d", last, 100.0 + COPY_S - 1)
    assert not enrolling.is_copy("cli-1a2b3c4d", last, 100.0 + COPY_S)
    assert not enrolling.is_copy("cli-5e6f7a8b", last, 101.0)
    assert not enrolling.is_copy(None, last, 101.0)
    assert not enrolling.is_copy("cli-1a2b3c4d", None, 101.0)
    assert COPY_S == 600


def test_no_section_is_no_window_and_nothing_due() -> None:
    """What a section that cannot be read counts as: it cannot cause an advert."""
    none = Stored()
    assert not enrolling.is_open(none, T0)
    assert enrolling.due(none, T0) is None
    assert enrolling.next_advert_at(none, T0, None) is None
    assert enrolling.until_max(none, T0) is None
    assert enrolling.changed_key(none, T0) is None
    assert (enrolling.adverts_24h(none, T0), enrolling.cap_free_at(none, T0)) == (0, None)


# --- the gateway's own adverts ------------------------------------------------------------------


def test_at_most_12_adverts_of_the_gateways_own_in_any_24_hours() -> None:
    """The 13th waits for the cap (`daily_cap`) until the oldest is 24 hours old; a press or a
    request is not counted; a window opened with the cap spent still opens."""
    stored = Stored()
    for n in range(DAILY_CAP):
        at = T0 + n * 600
        assert enrolling.cap_free_at(stored, at) is None
        stored = enrolling.claim(stored, at, "Gateway", own=True)
    later = T0 + DAILY_CAP * 600
    assert enrolling.adverts_24h(stored, later) == DAILY_CAP == 12
    assert enrolling.cap_free_at(stored, later) == T0 + DAY_S
    assert enrolling.cap_free_at(stored, T0 + DAY_S - 1) == T0 + DAY_S
    assert enrolling.cap_free_at(stored, T0 + DAY_S) is None
    assert enrolling.adverts_24h(stored, T0 + DAY_S) == DAILY_CAP - 1
    pressed = enrolling.claim(stored, later, "Gateway", own=False)
    assert (pressed.adverts, pressed.advert_at) == (stored.adverts, later)
    opened = enrolling.request(stored, "extend", "r1", later)
    assert enrolling.is_open(opened, later)
    assert enrolling.due(opened, later) == "enrolling"


def test_a_claim_keeps_the_newest_12_oldest_first() -> None:
    stored = Stored(adverts=tuple(T0 + n for n in range(DAILY_CAP)))
    claimed = enrolling.claim(stored, T0 - 5, "Gateway", own=True)  # a clock that went back
    assert claimed.adverts == tuple(T0 + n for n in range(DAILY_CAP))
    assert claimed.advert_at == T0 - 5


def test_the_next_advert_is_the_later_of_the_10_minutes_and_the_cap() -> None:
    """`after` is the advertiser's next time, None once its 10 minutes are over. Null when
    nothing is due, when the window ends first, and when nothing holds the advert back."""
    opened = enrolling.request(Stored(), "on", "r1", T0)
    assert enrolling.next_advert_at(opened, T0, None) is None  # it goes at the tick
    sent = enrolling.claim(opened, T0 + 1, "Gateway", own=True)
    assert enrolling.next_advert_at(sent, T0 + 60, T0 + 601) == T0 + 601
    spent = tuple(T0 - DAY_S + 3600 + n for n in range(DAILY_CAP))  # the oldest frees at T0 + 1 h
    longest = replace(opened, until=T0 + LONGEST_S, adverts=spent)
    assert enrolling.next_advert_at(longest, T0 + 60, T0 + 601) == T0 + 3600
    assert enrolling.next_advert_at(longest, T0 + 60, T0 + 4000) == T0 + 4000
    assert enrolling.next_advert_at(replace(longest, until=T0 + 3600), T0 + 60, None) is None
    assert enrolling.next_advert_at(replace(opened, adverts=spent), T0 + 60, None) is None
    named = replace(opened, adverts=spent, name_advert="Home")  # due after the window too
    assert enrolling.next_advert_at(named, T0 + 60, None) == T0 + 3600
    assert enrolling.next_advert_at(Stored(), T0, T0 + 300) is None  # closed, no name due
    assert enrolling.next_advert_at(Stored(name_advert="Home"), T0, T0 + 300) == T0 + 300
    assert enrolling.next_advert_at(Stored(name_advert="Home"), T0, None) is None


def test_a_radio_error_takes_the_claim_back_and_keeps_what_changed_meanwhile() -> None:
    before = replace(enrolling.request(NAMED, "on", "r1", T0), name_advert="Home")
    claimed = enrolling.claim(before, T0 + 1, "Home", own=True)
    assert (claimed.adverts, claimed.advert_at, claimed.name_advert) == ((T0 + 1,), T0 + 1, None)
    meanwhile = enrolling.request(claimed, "extend", "r2", T0 + 2)
    back = enrolling.unclaim(meanwhile, before)
    assert (back.adverts, back.advert_at, back.name_advert) == ((), None, "Home")
    assert (back.until, back.id) == (meanwhile.until, "r2")


# --- a restart and the clock --------------------------------------------------------------------


def test_a_restart_inside_a_window_resumes_it_and_one_after_its_end_finds_it_closed() -> None:
    opened = enrolling.request(Stored(), "on", "r1", T0)
    resumed = enrolling.settle(opened, T0 + 600)
    assert resumed == opened
    assert enrolling.is_open(resumed, T0 + 600)
    ended = enrolling.settle(opened, T0 + WINDOW_S + 5)
    assert not enrolling.is_open(ended, T0 + WINDOW_S + 5)
    assert enrolling.due(ended, T0 + WINDOW_S + 5) is None


def test_a_clock_that_went_back_sets_the_stored_times_ahead_to_now() -> None:
    """They then age out 24 hours (the adverts) and 7 days (the finding) after the step; the
    change is there to be written back, once."""
    stored = Stored(
        started_at=T0,
        until=T0 + WINDOW_S,
        adverts=(T0 - 7200, T0 - 100, T0, T0 + 600),
        advert_at=T0 + 600,
        radio_key=KEY,
        key_changed_at=T0 + 600,
    )
    back = T0 - 3600  # an hour back
    settled = enrolling.settle(stored, back)
    assert settled != stored
    assert settled.adverts == (T0 - 7200, back, back, back)
    assert (settled.advert_at, settled.started_at, settled.key_changed_at) == (back,) * 3
    assert settled.until == T0 + WINDOW_S  # 1.5 hours ahead: still open
    assert enrolling.is_open(settled, back)
    assert enrolling.settle(settled, back) == settled
    assert enrolling.adverts_24h(settled, back + DAY_S - 1) == 3
    assert enrolling.adverts_24h(settled, back + DAY_S) == 0
    assert enrolling.changed_key(settled, back + KEY_CHANGED_S - 1) == KEY[:12]
    assert enrolling.changed_key(settled, back + KEY_CHANGED_S) is None


def test_an_end_more_than_2_hours_ahead_closes_the_window() -> None:
    stored = enrolling.request(Stored(), "on", "r1", T0)
    back = T0 + WINDOW_S - LONGEST_S - 1
    settled = enrolling.settle(stored, back)
    assert not enrolling.is_open(settled, back)
    assert (settled.started_at, settled.until) == (back, back)
    assert enrolling.is_open(enrolling.settle(stored, back + 1), back + 1)  # 2 hours: open


def test_until_max_is_at_most_2_hours_ahead_so_extend_never_sets_an_end_a_settle_closes() -> None:
    """Between two settles the clock went back: the start is ahead of now."""
    stored = enrolling.request(Stored(), "on", "r1", T0)
    back = T0 - 3000
    assert enrolling.until_max(stored, back) == back + LONGEST_S
    for n in range(4):
        stored = enrolling.request(stored, "extend", f"e{n}", back)
    assert stored.until == back + LONGEST_S
    assert enrolling.is_open(enrolling.settle(stored, back + 1), back + 1)


def test_a_clock_that_stepped_forward_lets_at_most_12_more_go() -> None:
    """The stored adverts age out early; the 10 minutes between them are the advertiser's, on
    the monotonic clock."""
    stored = Stored()
    for n in range(DAILY_CAP):
        stored = enrolling.claim(stored, T0 + n * 600, "Gateway", own=True)
    ahead = T0 + 2 * DAY_S
    settled = enrolling.settle(stored, ahead)
    assert settled.adverts == ()
    for n in range(DAILY_CAP):
        assert enrolling.cap_free_at(settled, ahead + n * 600) is None
        settled = enrolling.claim(settled, ahead + n * 600, "Gateway", own=True)
    assert enrolling.cap_free_at(settled, ahead + DAILY_CAP * 600) == ahead + DAY_S


# --- after a new name, after a new key ----------------------------------------------------------


def test_at_the_first_connect_the_key_and_the_name_are_stored_and_nothing_is_due() -> None:
    first = enrolling.connected(Stored(), KEY, "Gateway", profile_writes=True, now=T0)
    assert first == NAMED
    assert enrolling.due(first, T0) is None


def test_another_name_is_due_once_and_any_advert_that_carries_it_settles_it() -> None:
    renamed = enrolling.connected(NAMED, KEY, "Home", profile_writes=True, now=T0)
    assert (renamed.radio_name, renamed.name_advert) == ("Home", "Home")
    assert enrolling.due(renamed, T0) == "new_name"
    again = enrolling.connected(renamed, KEY, "Home", profile_writes=True, now=T0 + 60)
    assert again == renamed  # a reconnect: still one due
    old = enrolling.claim(renamed, T0 + 1, "Gateway", own=True)
    assert old.name_advert == "Home"
    for own in (True, False):  # the gateway's own, or a press
        settled = enrolling.claim(renamed, T0 + 1, "Home", own=own)
        assert settled.name_advert is None
        assert enrolling.due(settled, T0 + 1) is None
    newer = enrolling.connected(renamed, KEY, "Home 2", profile_writes=True, now=T0 + 60)
    assert newer.name_advert == "Home 2"
    nameless = enrolling.connected(renamed, KEY, "", profile_writes=True, now=T0 + 60)
    assert nameless.name_advert is None  # every node drops an advert without a name


def test_under_observe_a_new_name_is_stored_and_nothing_is_due() -> None:
    renamed = enrolling.connected(NAMED, KEY, "Home", profile_writes=False, now=T0)
    assert (renamed.radio_name, renamed.name_advert) == ("Home", None)
    due = enrolling.connected(NAMED, KEY, "Home", profile_writes=True, now=T0)
    observed = enrolling.connected(due, KEY, "Home", profile_writes=False, now=T0 + 60)
    assert observed.name_advert is None  # `observe` at a later connect stops it


def test_a_new_key_sends_no_advert_and_is_a_finding_until_a_window_opens_or_7_days_pass() -> None:
    known = replace(NAMED, name_advert="Gateway")
    changed = enrolling.connected(known, NEW_KEY, "Home", profile_writes=True, now=T0)
    assert (changed.radio_key, changed.radio_name) == (NEW_KEY, "Home")
    assert (changed.name_advert, changed.key_changed_at) == (None, T0)
    assert enrolling.due(changed, T0) is None
    assert enrolling.changed_key(changed, T0) == NEW_KEY[:12]
    assert enrolling.changed_key(changed, T0 + KEY_CHANGED_S - 1) == NEW_KEY[:12]
    assert enrolling.changed_key(changed, T0 + KEY_CHANGED_S) is None
    assert enrolling.settle(changed, T0 + KEY_CHANGED_S).key_changed_at is None
    assert enrolling.changed_key(enrolling.request(changed, "on", "r1", T0 + 60), T0 + 60) is None
    assert KEY_CHANGED_S == 7 * DAY_S


def test_a_new_key_closes_an_open_window() -> None:
    """A new identity is announced only when a person opens a window for it."""
    opened = enrolling.request(NAMED, "on", "r1", T0)
    changed = enrolling.connected(opened, NEW_KEY, "Gateway", profile_writes=True, now=T0 + 60)
    assert (changed.started_at, changed.until) == (T0, T0 + 60)
    assert enrolling.due(changed, T0 + 60) is None
    assert enrolling.changed_key(changed, T0 + 60) == NEW_KEY[:12]
    last = enrolling.request(NAMED, "off", "r1", T0)  # a closed window stays as it was
    assert enrolling.connected(last, NEW_KEY, "Gateway", profile_writes=True, now=T0).until is None


# --- the devices added during a window ----------------------------------------------------------

KEYS = [f"{n:064x}" for n in range(ADDED_MAX + 1)]


def test_the_devices_added_during_a_window_are_kept_newest_first_at_most_16() -> None:
    opened = enrolling.request(Stored(), "on", "r1", T0)
    assert enrolling.add(Stored(), KEY, T0) is None  # no window: not added during one
    assert enrolling.add(opened, KEY, T0 + WINDOW_S) is None  # after its end
    stored = opened
    for n, key in enumerate(KEYS):
        added = enrolling.add(stored, key, T0 + n)
        assert added is not None
        stored = added
    assert len(stored.added) == ADDED_MAX == 16
    assert stored.added == tuple((key, T0 + n) for n, key in reversed(list(enumerate(KEYS))))[:16]
    again = enrolling.add(stored, KEYS[5], T0 + 30)
    assert again is not None
    assert again.added[0] == (KEYS[5], T0 + 30)
    assert [key for key, _ in again.added].count(KEYS[5]) == 1
    assert len(again.added) == ADDED_MAX
    document = enrolling_document(stored, T0 + 20, added_total=ADDED_MAX + 1)
    assert (document["added_total"], document["truncated"]) == (17, True)
    assert len(document["added"]) == ADDED_MAX


def test_a_forget_and_a_contact_that_left_the_table_drop_the_key() -> None:
    stored = Stored(added=((KEYS[2], T0 + 2), (KEYS[1], T0 + 1), (KEYS[0], T0)))
    assert enrolling.drop(stored, {KEYS[1]}).added == ((KEYS[2], T0 + 2), (KEYS[0], T0))
    assert enrolling.drop(stored, {KEYS[0], KEYS[2], KEY}).added == ((KEYS[1], T0 + 1),)
    assert enrolling.drop(stored, set()) == stored


# --- the document -------------------------------------------------------------------------------

DOCUMENT_KEYS = {
    "state",
    "id",
    "started_at",
    "until",
    "until_max",
    "advert_at",
    "next_advert_at",
    "advert_waiting",
    "adverts_24h",
    "adverts_max_24h",
    "added",
    "added_total",
    "truncated",
}
ENTRY_KEYS = {
    "key",
    "prefix",
    "name",
    "type",
    "added_at",
    "asked_at",
    "heard_at",
    "presence",
    "telemetry_state",
}


def test_the_document_before_the_first_window_has_every_key_with_nulls() -> None:
    assert enrolling_document(Stored(), T0) == {
        "state": "off",
        "id": None,
        "started_at": None,
        "until": None,
        "until_max": None,
        "advert_at": None,
        "next_advert_at": None,
        "advert_waiting": None,
        "adverts_24h": 0,
        "adverts_max_24h": 12,
        "added": [],
        "added_total": 0,
        "truncated": False,
    }


def test_the_document_of_an_open_window_as_the_record_shows_it() -> None:
    stored = Stored(
        started_at=T0,
        until=T0 + WINDOW_S,
        id="cli-1a2b3c4d",
        adverts=(T0 + 1,),
        advert_at=T0 + 1,
        added=((KEY, T0 + 400.4),),
    )
    heard = "2026-12-04T10:06:50+00:00"
    devices = {KEY: AddedDevice("Handheld", "chat", T0 + 401, "heard", "no_answer", heard)}
    document = enrolling_document(stored, T0 + 420, next_advert_at=T0 + 601, devices=devices)
    assert document == {
        "state": "on",
        "id": "cli-1a2b3c4d",
        "started_at": "2026-12-04T10:00:00+00:00",
        "until": "2026-12-04T10:30:00+00:00",
        "until_max": "2026-12-04T12:00:00+00:00",
        "advert_at": "2026-12-04T10:00:01+00:00",
        "next_advert_at": "2026-12-04T10:10:01+00:00",
        "advert_waiting": None,
        "adverts_24h": 1,
        "adverts_max_24h": 12,
        "added": [
            {
                "key": KEY,
                "prefix": KEY[:12],
                "name": "Handheld",
                "type": "chat",
                "added_at": "2026-12-04T10:06:40+00:00",
                "asked_at": "2026-12-04T10:06:41+00:00",
                "heard_at": heard,
                "presence": "heard",
                "telemetry_state": "no_answer",
            }
        ],
        "added_total": 1,
        "truncated": False,
    }
    closed = enrolling_document(stored, T0 + WINDOW_S, advert_waiting="daily_cap")
    assert (closed["state"], closed["advert_waiting"]) == ("off", "daily_cap")


def test_a_device_asked_before_it_was_added_reads_not_asked_yet() -> None:
    """A contact removed and added again within a day keeps the time it was last asked: that
    request is not this enrolment's. A device the gateway knows nothing of has nulls."""
    stored = Stored(added=((KEY, T0), (NEW_KEY, T0 - 5)))
    devices = {KEY: AddedDevice("Handheld", "chat", T0 - 1, "quiet", "waiting")}
    first, second = enrolling_document(stored, T0 + 60, devices=devices)["added"]
    assert (first["asked_at"], first["name"], first["presence"]) == (None, "Handheld", "quiet")
    assert {k: v for k, v in second.items() if v is not None} == {
        "key": NEW_KEY,
        "prefix": NEW_KEY[:12],
        "added_at": "2026-12-04T09:59:55+00:00",
    }
    assert set(first) == set(second) == ENTRY_KEYS


@pytest.mark.parametrize("name", NEUTRAL + LEGITIMATE + HOSTILE)
def test_a_name_from_the_mesh_stays_text_in_the_document(name: str) -> None:
    """ADR 0034: only JSON-escaped, never changed or dropped."""
    stored = Stored(added=((KEY, T0),))
    payload = encode(enrolling_document(stored, T0, devices={KEY: AddedDevice(name)}))
    assert not any(byte < 0x20 for byte in payload)
    assert json.loads(payload)["added"][0]["name"] == name


def test_16_devices_with_the_longest_names_stay_below_16_kib_without_a_position() -> None:
    """The worst case: 31 bytes of a name, each a control written as six (with
    `clean_received = false`), the longest id, every time and the longest values."""
    stored = Stored(
        started_at=T0,
        until=T0 + LONGEST_S,
        id="x" * 64,
        adverts=tuple(T0 + n for n in range(DAILY_CAP)),
        advert_at=T0 + 11,
        added=tuple((key, T0 + n + 0.123456789) for n, key in enumerate(KEYS[:ADDED_MAX])),
    )
    worst = AddedDevice(
        "\x01" * 31, "type_255", T0 + 1e6, "long_quiet", "look_alike", "2026-12-04T10:00:00+00:00"
    )
    document = enrolling_document(
        stored,
        T0 + 60,
        next_advert_at=T0 + 600,
        advert_waiting="untested_firmware",
        devices=dict.fromkeys(KEYS, worst),
        added_total=10**9,
    )
    assert len(document["added"]) == ADDED_MAX
    assert len(encode(document)) < ATTRIBUTE_LIMIT_BYTES < 16 * 1024
    assert set(document) == DOCUMENT_KEYS
    assert all(set(entry) == ENTRY_KEYS for entry in document["added"])
    assert not [
        key
        for key in DOCUMENT_KEYS | ENTRY_KEYS
        if any(part in key for part in ("position", "latitude", "longitude", "location"))
    ]
