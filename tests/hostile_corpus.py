"""Names and texts others choose (ADR 0034): neutral examples, legitimate text that must stay as it
came, hostile text and raw bytes. Every sink's tests take their strings from here."""

from __future__ import annotations

# what nobody would think twice about
NEUTRAL = ["Alice", "Bob", "Kitchen radio", "Gate open", "None", "0", "a b c"]

# legitimate text that canonical text keeps as it came: emoji sequences (UTS #51), the three
# subdivision flags, scripts with their marks, right-to-left letters, Indic joiners, ideographic
# variation sequences
LEGITIMATE = [
    "\U0001f468\u200d\U0001f469\u200d\U0001f467",  # family
    "\U0001f3f3\ufe0f\u200d\U0001f308",  # rainbow flag
    "\U0001f469\U0001f3fd\u200d\U0001f4bb",  # technologist with a skin tone
    "\U0001f441\ufe0f\u200d\U0001f5e8\ufe0f",  # eye in speech bubble
    "1\ufe0f\u20e3",  # keycap one
    "\U0001f1e9\U0001f1ea",  # flag of Germany
    "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f",  # Scotland
    "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",  # England
    "\U0001f3f4\U000e0067\U000e0062\U000e0077\U000e006c\U000e0073\U000e007f",  # Wales
    "\u2764\ufe0f",  # red heart, emoji presentation
    "\u263a\ufe0e",  # smiling face, text presentation
    "Zoë",
    "Cafe\u0301",
    "Ἀθῆναι",
    "\u05e9\u05dc\u05d5\u05dd",
    "مرحبا",
    "\u200eשלום!",  # noqa: RUF001 - one direction mark at an edge (#198)
    "क्\u200dष",  # Devanagari with a joiner
    "क्\u200cष",  # and with a non-joiner
    "漢\U000e0100",  # an ideographic variation sequence
    "Grüße aus Köln",
]

# what someone in range may write: controls and escapes, direction overrides (Trojan Source),
# hidden tags, floods of marks, joiners and selectors where nothing joins, look-alikes, markup
HOSTILE = [
    "\x1b[2J\x1b[31mred",
    "Al\x01ice",
    "\u202eecilA",
    "\u2066evil\u2069",
    "AIice",
    "A1ice",
    "B0b",
    "\u0410lice",  # Cyrillic A
    "x" + "\u0301" * 60,
    "a\u200b\u200b\u200b\u200bb",
    "\u200d\u200d\u200d",
    " \ufe0f\ufe0f",
    "a\ufe0f\ufe0f\ufe0f",
    "a\ufe0f\u0301\ufe0f",  # a second selector after a mark: one per base
    # a selector after the tags of a flag (England's), 31 bytes
    "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f\ufe0f",
    "\u3164",
    "\u2800\u2800\u2800",
    "a\u00a0\u00a0\u3000\u2002b",
    "\U0001f3f4\U000e0069\U000e0067\U000e006e\U000e006f\U000e0072\U000e0065\U000e007f",
    "hi\U000e0049\U000e0047\U000e004e\U000e004f\U000e0052\U000e0045 there",
    "\ufeffbom",
    "line\u2028break\u2029para\x85nel",
    "tab\there",
    "=1+1",
    "\uff1d1+1",
    "@SUM(A1)",
    "<img src=//example.org/p.png>",
    "[tap me](https://example.org/x)",
    "{{ 7 * 7 }}",
    "a/b/+/#",
    "\x00nul",
    "\x7f\x80\x9f",
    "\ufff9annot\ufffb",
    "\u2065\ufff0\U000e0002",
    "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069x",  # the nine of UAX #9
    "\u200e\u200f\u061cx\u061c\u061c",  # runs of direction marks
    "a\u2060\u2060\u2060b\u180e\u180e",  # word joiners, Mongolian vowel separators
    "x\u034f\u034f\U000e0100",  # grapheme joiners, an ideographic selector after a letter
    "\x9b31mred\x9b0m",  # the 8-bit control sequence introducer
    "\x1b]8;;https://example.org/\x07link\x1b]8;;\x07",  # a terminal's hyperlink
    "\u0392\u03bfb",  # Greek capital beta and small omicron: reads as Bob
]

# names at and over the radio's 31 bytes (#199): a record or an advert holds the first 31, so
# the cut falls inside a letter, an emoji sequence, a run of marks or a direction override
LONG = [
    "\u00c4" * 15 + "x",  # 31 bytes
    "\u00c4" * 16,
    "abcdefghijklmnopqrstuvwxyz\u200d\U0001f466",
    "x" + "\u0301" * 20,
    "a" * 29 + "\u202e",
]

# what the radio may hand over: not UTF-8, cut inside a sequence, NUL inside
RAW = [
    b"\xff\xfe",
    b"Zo\xc3",
    b"\xe2\x80",
    b"ok\xf0\x9f\x98",
    b"a\x00b",
    b"\xc0\xaf",
    b"\xed\xa0\x80",
    "Grüße".encode()[:-1],
]
