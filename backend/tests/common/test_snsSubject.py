# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The shared Amazon SNS subject rules (`common/snsSubject.py`): whitespace, line breaks and control
characters fold to one ASCII space, every other character is kept, and the 99-unit bound is counted
in UTF-16 code units, the unit SNS counts, without cutting a character in half."""

import re
import sys
import unicodedata

import pytest

from common import snsSubject
from common.snsSubject import SNS_SUBJECT_MAX_LENGTH, clean_subject_text, cut_subject, subject_length
from common.validators import object_name_pattern

EMOJI = "\U0001F600"
THUMBS_UP, SKIN_TONE = "\U0001F44D", "\U0001F3FD"
FLAG_DE, FLAG_FR = "\U0001F1E9\U0001F1EA", "\U0001F1EB\U0001F1F7"


def _utf16_units(text):
    return len(text.encode("utf-16-le")) // 2


def _sns_valid(subject):
    """The subject rules as SNS enforces them: no line break or control character, and the length
    in UTF-16 code units within the 99-unit bound."""
    return (subject_length(subject) <= SNS_SUBJECT_MAX_LENGTH
            and _utf16_units(subject) <= SNS_SUBJECT_MAX_LENGTH
            and not any(unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp") for ch in subject))


@pytest.mark.unit
class TestCleanSubjectText:

    @pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029", "\n", "\r\n", "\t", "\x0b",
                                           "\x0c", "\x1c", "\x1f"])
    def test_line_breaks_fold_to_one_ascii_space(self, separator):
        assert clean_subject_text(f"Blade{separator}Two") == "Blade Two"

    @pytest.mark.parametrize("space", ["\u00a0", "\u1680", "\u2000", "\u2005", "\u2009", "\u200a",
                                       "\u202f", "\u205f", "\u3000"])
    def test_unicode_spaces_fold_to_one_ascii_space(self, space):
        assert clean_subject_text(f"Blade{space}Two") == "Blade Two"

    def test_every_non_ascii_character_an_asset_name_may_hold_folds_to_a_space(self):
        """The asset name rule (`OBJECT_NAME`) admits outside ASCII only what `\\s` matches. Each of
        those characters, and each ASCII one it admits besides the printable range, folds."""
        name_rule = re.compile(object_name_pattern)
        admitted = [chr(cp) for cp in range(sys.maxunicode + 1)
                    if not (" " <= chr(cp) <= "~") and name_rule.fullmatch(chr(cp))]
        assert "\u0085" in admitted and "\u2028" in admitted and "\u3000" in admitted
        for ch in admitted:
            assert clean_subject_text(f"a{ch}b") == "a b", hex(ord(ch))

    def test_runs_collapse_and_the_ends_are_trimmed(self):
        assert clean_subject_text("\u3000 Blade \u00a0\n\t Two\u2028") == "Blade Two"

    @pytest.mark.parametrize("control", ["\x00", "\x7f", "\x9b", "\u200b", "\u200d", "\u202e",
                                         "\u2066", "\ufeff", "\ud800"])
    def test_control_format_and_surrogate_characters_fold(self, control):
        assert clean_subject_text(f"a{control}b") == "a b"

    @pytest.mark.parametrize("text", [
        "Turbine Blade v2.1",                     # ASCII only
        "Turbine \u00e9tude",                     # accented
        "\u6d4b\u8bd5\u8d44\u4ea7",               # CJK only
        f"{EMOJI} launch {EMOJI}",                # emoji
        "e\u0301cole",                            # combining mark
        "\u05e9\u05dc\u05d5\u05dd",               # right-to-left
        "\u0645\u0631\u062d\u0628\u0627",         # right-to-left
        f"{THUMBS_UP}{SKIN_TONE} {FLAG_DE}",      # modifier, flag
        "\ue000 private use",
    ])
    def test_every_other_character_is_kept(self, text):
        assert clean_subject_text(text) == text

    def test_an_empty_or_blank_text_is_empty(self):
        assert clean_subject_text("") == ""
        assert clean_subject_text("\u00a0\u3000\n\t ") == ""


@pytest.mark.unit
class TestSubjectLength:

    @pytest.mark.parametrize("text", ["", "abc", "\u00e9" * 10, "\u4e2d" * 99, EMOJI * 3,
                                      f"{FLAG_DE}e\u0301{THUMBS_UP}{SKIN_TONE}"])
    def test_counts_utf16_code_units(self, text):
        assert subject_length(text) == _utf16_units(text)

    def test_a_character_outside_the_bmp_counts_twice(self):
        assert subject_length(EMOJI) == 2 and subject_length("\u4e2d") == 1


@pytest.mark.unit
class TestCutSubject:

    def test_text_exactly_at_the_bound_is_kept(self):
        for text in ("a" * 99, "\u4e2d" * 99, EMOJI * 49 + "a"):
            assert cut_subject(text) == text

    def test_text_one_unit_over_the_bound_loses_one_character(self):
        assert cut_subject("a" * 100) == "a" * 99
        assert cut_subject("\u4e2d" * 100) == "\u4e2d" * 99

    def test_a_character_of_two_units_across_the_bound_is_dropped_whole(self):
        cut = cut_subject("a" * 98 + EMOJI)
        assert cut == "a" * 98
        assert cut_subject(EMOJI * 50) == EMOJI * 49

    def test_a_multibyte_character_ending_on_the_bound_is_kept(self):
        assert cut_subject("a" * 98 + "\u4e2d" + "b") == "a" * 98 + "\u4e2d"

    def test_a_base_character_is_not_separated_from_its_combining_marks(self):
        assert cut_subject("a" * 98 + "e\u0301") == "a" * 98
        assert cut_subject("a" * 97 + "e\u0301\u0323") == "a" * 97

    def test_an_emoji_is_not_separated_from_its_modifier(self):
        assert cut_subject("a" * 97 + THUMBS_UP + SKIN_TONE) == "a" * 97

    def test_a_flag_is_not_split(self):
        assert cut_subject("a" * 95 + FLAG_DE + FLAG_FR) == "a" * 95 + FLAG_DE
        assert cut_subject("a" * 96 + FLAG_DE + FLAG_FR) == "a" * 96

    def test_a_shorter_bound(self):
        assert cut_subject("\u00e9" * 10, 4) == "\u00e9" * 4

    @pytest.mark.parametrize("text", [
        "a" * 300, "\u4e2d" * 300, EMOJI * 300, "e\u0301" * 200, (FLAG_DE + "x") * 60,
        (THUMBS_UP + SKIN_TONE) * 60, "\u05e9" * 150 + "abc",
    ])
    def test_every_cut_is_valid_for_sns(self, text):
        cut = cut_subject(text)
        assert _sns_valid(cut) and text.startswith(cut)

    def test_the_bound_is_below_the_documented_limit(self):
        assert snsSubject.SNS_SUBJECT_MAX_LENGTH < 100
