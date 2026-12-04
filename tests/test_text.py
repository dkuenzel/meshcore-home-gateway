"""Rules for outgoing text: cleaning, byte limit, optional ASCII transliteration."""

import re

import pytest

from meshcore_home_gateway.core.text import (
    CONFIRM_NONCE_BYTES,
    TextPolicy,
    TextRejectedError,
    contact_name,
    cut_chars,
    cut_utf8,
    prepare_text,
    room_bytes,
    text_limit,
    with_nonce,
    without_nonce,
)
from meshcore_home_gateway.core.untrusted import canonical_name, canonical_text

UTF8 = TextPolicy(max_bytes=20)
ASCII = TextPolicy(max_bytes=40, ascii_only=True)


def test_a_nonce_is_eight_random_hex_digits_after_the_text() -> None:
    """`[messages] confirm_nonce` (SEC-001): 32 bits nobody can guess, in ASCII."""
    sent = {with_nonce("Smoke in the kitchen") for _ in range(20)}
    assert len(sent) > 1  # all 20 alike: never in practice
    for text in sent:
        assert re.fullmatch(r"Smoke in the kitchen #[0-9a-f]{8}", text)
        assert len(text.encode()) == len("Smoke in the kitchen") + CONFIRM_NONCE_BYTES == 30
        assert without_nonce(text) == "Smoke in the kitchen"


def test_only_one_nonce_comes_off() -> None:
    assert without_nonce("Gate #0a1b2c3d #4e5f6a7b") == "Gate #0a1b2c3d"
    for text in (
        "Gate open",
        "Gate #0A1B2C3D",
        "Gate #0a1b2c3",
        "Gate#0a1b2c3d",
        "Gate #0a1b2c3d ",
    ):
        assert without_nonce(text) == text


def test_a_received_text_is_cleaned_like_an_outgoing_one() -> None:
    """`[messages] clean_received` (SEC-017): what a terminal could take for instructions goes,
    the rest stays, also joiners and the length."""
    hostile = "\x1b[2Jalarm\u202eoff\u2066 \x07ok\r\nnext\u200dline \U0001f468\u200d\U0001f469"
    assert canonical_text(hostile) == "[2Jalarmoff ok\nnext\u200dline \U0001f468\u200d\U0001f469"
    assert canonical_text("x" * 500) == "x" * 500


def test_a_received_name_is_cleaned_on_one_line() -> None:
    """`[messages] clean_received` also cleans the names of contacts and heard nodes (#137): as a
    received text, and its line breaks become single spaces; neither normalised nor cut, as the
    name came. Joiners and marks stay: they belong to the name; a Hangul filler alone draws
    nothing and goes (ADR 0034)."""
    hostile = " Da\x1b[2Jve\u202e\r\n\u2028\x07Bob\t\u2066  \U0001f468\u200d\U0001f469 "
    assert canonical_name(hostile) == "Da[2Jve Bob \U0001f468\u200d\U0001f469"
    assert canonical_name("Ali\n\nce") == "Ali ce"
    assert canonical_name("Cafe\u0301") == "Cafe\u0301"  # not composed (NFC would)
    assert canonical_name("\u3164") == ""
    assert canonical_name("x" * 40) == "x" * 40  # not cut
    assert canonical_name("\x1b\u202e") == ""


def test_plain_ascii_passes_unchanged() -> None:
    assert prepare_text("Gate open", UTF8) == "Gate open"


def test_whitespace_is_trimmed_and_line_endings_normalised() -> None:
    assert prepare_text("  a\r\nb\rc\t d  ", UTF8) == "a\nb\nc d"


def test_spaces_around_line_breaks_are_removed() -> None:
    assert prepare_text("a  \n  b", UTF8) == "a\nb"


def test_control_characters_are_removed() -> None:
    assert prepare_text("a\x00b\x07c\x1bd", UTF8) == "abcd"


def test_empty_after_cleaning_is_rejected() -> None:
    with pytest.raises(TextRejectedError, match="empty"):
        prepare_text(" \x00\t ", UTF8)


def test_umlauts_are_transliterated_in_ascii_mode() -> None:
    assert prepare_text("Tür offen, Größe Übermaß", ASCII) == "Tuer offen, Groesse Uebermass"


def test_typography_and_accents_become_ascii() -> None:
    # typographic quotes, en dash, degree sign, ellipsis
    text = "\u201eCaf\u00e9\u201c \u2013 5 \u00b0C \u2026 \u2019ok\u2019"
    assert prepare_text(text, ASCII) == "\"Cafe\" - 5 degC ... 'ok'"


def test_unknown_characters_become_question_marks_in_ascii_mode() -> None:
    assert prepare_text("Alarm 🚨 ✓", ASCII) == "Alarm ? ?"


def test_combining_characters_are_normalised_before_transliteration() -> None:
    decomposed = "Tür"  # u + combining diaeresis
    assert prepare_text(decomposed, ASCII) == "Tuer"


def test_utf8_mode_keeps_unicode() -> None:
    assert prepare_text("Tür 🚪", UTF8) == "Tür 🚪"


def test_truncation_does_not_split_a_utf8_sequence() -> None:
    policy = TextPolicy(max_bytes=10)
    # nine two-byte characters: 7 bytes remain for content, a fourth "ä" would be split
    assert prepare_text("äääääääää", policy) == "äää..."


@pytest.mark.parametrize(
    ("text", "max_bytes", "expected"),
    [
        # a flag is two regional indicators
        ("Status 12345 \U0001f1e9\U0001f1ea more", 20, "Status 12345..."),
        ("\U0001f1e9\U0001f1ea\U0001f1eb\U0001f1f7 ok", 15, "\U0001f1e9\U0001f1ea..."),
        # emoji joined by U+200D, a skin tone modifier, a keycap (variation selector and mark)
        ("Home \U0001f468\u200d\U0001f469\u200d\U0001f467 is back", 16, "Home..."),
        ("OK \U0001f44d\U0001f3fd thanks", 10, "OK..."),
        ("OK \U0001f44d\U0001f3fd thanks", 14, "OK \U0001f44d\U0001f3fd..."),
        ("Code 1\ufe0f\u20e3 now", 9, "Code..."),
        ("Hi \u0915\u093e\u0915\u093e", 9, "Hi..."),  # Devanagari vowel sign
    ],
)
def test_truncation_keeps_characters_with_their_marks_and_joiners(
    text: str, max_bytes: int, expected: str
) -> None:
    """A cut must not leave half a flag, an emoji without its modifier or a dangling joiner."""
    assert prepare_text(text, TextPolicy(max_bytes)) == expected


def test_truncation_keeps_as_much_as_fits() -> None:
    assert prepare_text("0123456789ABCDEF", TextPolicy(max_bytes=10)) == "0123456..."


def test_truncation_drops_the_space_before_the_ellipsis() -> None:
    assert prepare_text("0123 56789ABC", TextPolicy(max_bytes=8)) == "0123..."


def test_too_long_text_is_rejected_when_truncation_is_off() -> None:
    with pytest.raises(TextRejectedError, match="too long"):
        prepare_text("0123456789ABCDEF", TextPolicy(max_bytes=10, truncate=False))


def test_exact_limit_is_not_truncated() -> None:
    assert prepare_text("0123456789", TextPolicy(max_bytes=10)) == "0123456789"


def test_a_target_s_prefix_and_suffix_go_around_the_text_within_the_limit() -> None:
    """EXT-017: they count toward the limit and stay whole when the text is cut."""
    policy = TextPolicy(max_bytes=20)
    assert (
        prepare_text(" Gate  open ", policy, prefix="Shed: ", suffix=" #h") == "Shed: Gate open #h"
    )
    assert (
        prepare_text("0123456789", TextPolicy(15), prefix="P: ", suffix=" S") == "P: 0123456789 S"
    )
    cut = prepare_text("0123456789ABCDEF", policy, prefix="P: ", suffix=" S")
    assert cut == "P: 0123456789AB... S"
    with pytest.raises(TextRejectedError, match="text too long: 21 bytes, limit 20"):
        prepare_text("0123456789ABCDEF", TextPolicy(20, truncate=False), prefix="P: ", suffix=" S")


def test_an_empty_text_stays_empty_with_a_prefix() -> None:
    """The prefix alone is no message: the request is rejected as without one."""
    with pytest.raises(TextRejectedError) as raised:
        prepare_text(" \x00\u200b ", UTF8, prefix="Shed: ", suffix=" #h")
    assert raised.value.reason == "empty"


def test_a_prefix_and_suffix_are_transliterated_with_the_text() -> None:
    assert prepare_text("T\u00fcr offen", ASCII, prefix="K\u00fcche: ", suffix=" \u00b0") == (
        "Kueche: Tuer offen deg"
    )


def test_policy_rejects_limits_too_small_for_the_ellipsis() -> None:
    with pytest.raises(ValueError, match="max_bytes"):
        TextPolicy(max_bytes=3)


def test_only_control_and_direction_characters_are_removed() -> None:
    """Joiners and variation selectors are part of the text (emoji sequences, scripts); direction
    overrides could make a text read differently than it is; line and page breaks separate."""
    roomy = TextPolicy(max_bytes=160)
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"  # one emoji: joined by U+200D
    assert prepare_text(f"Home {family} \u2764\ufe0f", roomy) == f"Home {family} \u2764\ufe0f"
    assert prepare_text("abc\u202edef\u2066x\u2069\ufeff", roomy) == "abcdefx"
    assert prepare_text("one\x0btwo\x0cthree\x85four\u2028five", roomy) == (
        "one\ntwo\nthree\nfour\nfive"
    )


def test_spaces_from_transliteration_are_collapsed() -> None:
    policy = TextPolicy(max_bytes=160, ascii_only=True)
    assert prepare_text("a \u00a0 b\u2003c", policy) == "a b c"


def test_ascii_mode_drops_invisible_format_characters() -> None:
    """Soft hyphens and zero-width spaces from copied text would become visible '?'."""
    policy = TextPolicy(160, ascii_only=True)
    assert prepare_text("Temperatur\u00adf\u00fchler", policy) == "Temperaturfuehler"
    assert prepare_text("a\u200bb\u200ec\u2060d", policy) == "abcd"


@pytest.mark.parametrize("text", ["\u200b", "\u00ad \u2060", "\u200d"])
def test_a_text_without_visible_characters_is_rejected(text: str) -> None:
    with pytest.raises(TextRejectedError) as rejected:
        prepare_text(text, TextPolicy(160))
    assert rejected.value.reason == "empty"


@pytest.mark.parametrize(
    ("text", "max_bytes", "expected"),
    [
        ("Hi \u0e19\u0e49\u0e33 more text here", 12, "Hi..."),  # Thai sara am
        ("Hi \u0ea5\u0eb3 more text", 11, "Hi..."),  # Lao am
        ("ok \uff76\uff9e" + "xyz" * 30, 9, "ok..."),  # halfwidth katakana voiced mark
    ],
)
def test_truncation_keeps_signs_that_follow_their_letter(
    text: str, max_bytes: int, expected: str
) -> None:
    """These belong to the letter before them although they are no marks (Unicode UAX #29)."""
    assert prepare_text(text, TextPolicy(max_bytes)) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Bob", "Bob"),
        ("  Bob\n the\thiker \u202e ", "Bob the hiker"),  # one line, no direction override
        ("x" * 29 + "äb", "x" * 29 + "ä"),  # 31 bytes
        ("x" * 30 + "ä", "x" * 30),  # "ä" would not fit
        ("x" * 27 + "\U0001f44d\U0001f3fd", "x" * 27),  # an emoji with its skin tone: not cut
        ("x" * 23 + "\U0001f1e9\U0001f1ea", "x" * 23 + "\U0001f1e9\U0001f1ea"),  # a flag fits
        ("x" * 25 + "\U0001f1e9\U0001f1ea", "x" * 25),  # a flag would not fit whole
        ("e\u0301" * 16, "\u00e9" * 15),  # NFC first: 2 bytes each
        ("\x00\x01", ""),
    ],
)
def test_a_contact_name_fits_the_radio_between_whole_characters(name: str, expected: str) -> None:
    assert contact_name(name) == expected
    assert len(contact_name(name).encode()) <= 31


def test_cut_utf8_keeps_whole_characters() -> None:
    assert cut_utf8("aä", 2) == "a"
    assert cut_utf8("abc", 10) == "abc"


# --- the room of a text and the cut by characters (the drafts' `max`, design §6.7) ---------------


def test_the_limit_of_a_channel_text_leaves_the_radios_name_out() -> None:
    """The firmware puts "<name>: " before a channel text, the name's bytes as the radio holds
    them; without the name, the room of the shortest one, as the outbox limits such a text once
    more when it sends it."""
    assert text_limit(160, channel=True, name_bytes=7, nonce=True) == 160 - 7 - 2
    assert text_limit(160, channel=True, name_bytes=31, nonce=False) == 160 - 31 - 2
    assert text_limit(160, channel=True, name_bytes=None, nonce=False) == 158


def test_the_limit_of_a_direct_text_leaves_room_for_the_nonce() -> None:
    assert text_limit(160, channel=False, name_bytes=7, nonce=False) == 160
    assert text_limit(160, channel=False, name_bytes=7, nonce=True) == 160 - 10


def test_the_room_beside_a_prefix_and_suffix_is_what_prepare_text_fills() -> None:
    policy = TextPolicy(max_bytes=40)
    room = room_bytes(policy, prefix="Hof: ", suffix=" (gw)")
    assert room == 40 - 5 - 5
    fits = prepare_text("x" * room, policy, prefix="Hof: ", suffix=" (gw)")
    assert fits == "Hof: " + "x" * room + " (gw)"  # not cut
    cut = prepare_text("x" * (room + 1), policy, prefix="Hof: ", suffix=" (gw)")
    assert cut.endswith("... (gw)")
    # transliterated affixes take their ASCII room: "°" is "deg"
    ascii_policy = TextPolicy(max_bytes=40, ascii_only=True)
    assert room_bytes(ascii_policy, prefix="° ") == 40 - 4
    assert room_bytes(policy, prefix="° ") == 40 - 3


@pytest.mark.parametrize(
    ("text", "chars", "expected"),
    [
        ("Hello", 10, "Hello"),
        ("Hello", 4, "Hell"),
        ("éte", 1, ""),  # an e with its accent stays whole
        ("éte", 2, "é"),
        ("👍🏽 ok", 1, ""),  # an emoji with its skin tone stays whole
        ("ab👍🏽", 3, "ab"),
        ("", 5, ""),
    ],
)
def test_cut_chars_keeps_whole_characters(text: str, chars: int, expected: str) -> None:
    assert cut_chars(text, chars) == expected
    assert len(cut_chars(text, chars)) <= chars
