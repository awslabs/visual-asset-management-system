#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Amazon SNS Publish subject rules, shared by every handler that sets a Subject.

SNS takes a subject of UTF-8 text with no line breaks or control characters, shorter than 100
characters (Publish API reference). Subjects are kept to 99 characters counted in UTF-16 code
units, where a character outside the Basic Multilingual Plane, such as an emoji, counts as two;
that is at most 99 code points and 297 UTF-8 bytes.
"""

import unicodedata

SNS_SUBJECT_MAX_LENGTH = 99
SUBJECT_ELLIPSIS = "..."

# Folded to a space together with every whitespace character: controls, format characters
# (zero-width and bidirectional controls, which change how a subject reads without showing in it)
# and unpaired surrogates, which have no UTF-8 form.
_FOLDED_CATEGORIES = frozenset(("Cc", "Cf", "Cs"))
_REGIONAL_INDICATORS = range(0x1F1E6, 0x1F200)
_EMOJI_MODIFIERS = range(0x1F3FB, 0x1F400)


def clean_subject_text(text: str) -> str:
    """`text` with each run of whitespace, line break, control and format characters made one ASCII
    space, and none at either end. Every other character is kept as it is."""
    folded = "".join(
        " " if ch.isspace() or unicodedata.category(ch) in _FOLDED_CATEGORIES else ch
        for ch in text)
    return " ".join(folded.split())


def subject_length(text: str) -> int:
    """The length a subject is bounded by, in UTF-16 code units."""
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)


def _joins_previous(ch: str) -> bool:
    return unicodedata.category(ch).startswith("M") or ord(ch) in _EMOJI_MODIFIERS


def cut_subject(text: str, limit: int = SNS_SUBJECT_MAX_LENGTH) -> str:
    """The longest start of `text` within `limit` UTF-16 code units that ends on a whole character:
    the cut never splits a surrogate pair, separates a character from its combining marks or emoji
    modifier, or splits the pair of regional indicators that makes a flag."""
    used = end = 0
    for ch in text:
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > limit:
            break
        end += 1
    if end == len(text):
        return text
    while end > 0 and _joins_previous(text[end]):
        end -= 1
    if ord(text[end]) in _REGIONAL_INDICATORS:
        run = 0
        while run < end and ord(text[end - 1 - run]) in _REGIONAL_INDICATORS:
            run += 1
        end -= run % 2
    return text[:end]
