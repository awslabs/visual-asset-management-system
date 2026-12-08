# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compliance notification subjects fit the SNS subject rules (UTF-8 text, no line breaks or control
characters, under 100 UTF-16 code units) without cutting the fixed words or an asset name without an
ellipsis, and keep the name as stored with its whitespace folded. The message body carries the full
asset name (#2467)."""

import unicodedata
from unittest.mock import MagicMock, patch

import pytest

from handlers.compliance import complianceNotifications as notifications

PARTS = [("[QUARANTINED]", "compliance failure"),
         ("[CASCADE PENDING]", "approval required"),
         ("[CASCADE COMPLETE]", "re-evaluation finished")]


@pytest.mark.unit
class TestBuildSubject:

    @pytest.mark.parametrize("prefix,suffix", PARTS)
    def test_a_short_name_is_kept_whole(self, prefix, suffix):
        assert notifications.build_subject(prefix, "Turbine Blade", suffix) == \
            f"{prefix} Turbine Blade - {suffix}"

    @pytest.mark.parametrize("prefix,suffix", PARTS)
    @pytest.mark.parametrize("length", [40, 56, 65, 80, 100, 300])
    def test_a_long_name_is_cut_with_an_ellipsis_and_the_fixed_words_stay_whole(
            self, prefix, suffix, length):
        subject = notifications.build_subject(prefix, "a" * length, suffix)
        assert len(subject) <= notifications.SNS_SUBJECT_MAX_LENGTH
        assert subject.startswith(prefix + " ") and subject.endswith(" - " + suffix)
        name = subject[len(prefix) + 1:-len(" - " + suffix)]
        if length <= len(subject) - len(prefix) - len(suffix) - 4:
            assert name == "a" * length
        else:
            assert name.endswith("...") and set(name[:-3]) == {"a"}

    def test_a_name_that_just_fits_is_not_cut(self):
        fixed = len("[QUARANTINED]") + len("compliance failure") + 4
        room = notifications.SNS_SUBJECT_MAX_LENGTH - fixed
        name = "n" * room
        assert notifications.build_subject("[QUARANTINED]", name, "compliance failure") == \
            f"[QUARANTINED] {name} - compliance failure"
        assert "..." in notifications.build_subject("[QUARANTINED]", name + "n",
                                                    "compliance failure")

    def test_whitespace_and_control_characters_fold_to_one_space(self):
        subject = notifications.build_subject("[QUARANTINED]", "Tur\u00e9bine\nBlade\t\u2014x\x00",
                                              "compliance failure")
        assert subject == "[QUARANTINED] Tur\u00e9bine Blade \u2014x - compliance failure"

    @pytest.mark.parametrize("prefix,suffix", PARTS)
    @pytest.mark.parametrize("separator", ["\u00a0", "\u3000", "\u2009", "\u202f", "\u0085",
                                           "\u2028", "\u2029", "\u00a0\u3000\n"])
    def test_unicode_whitespace_in_a_name_reads_as_a_space(self, prefix, suffix, separator):
        """The asset name rule admits Unicode whitespace (`\\s`); each run of it reads as one space,
        never as `?`, and no line break reaches SNS."""
        assert notifications.build_subject(prefix, f"Blade{separator}Two", suffix) == \
            f"{prefix} Blade Two - {suffix}"

    @pytest.mark.parametrize("name", ["Turbine \u00e9tude", "\u6d4b\u8bd5\u8d44\u4ea7",
                                      "\U0001F600 launch", "e\u0301cole",
                                      "\u05e9\u05dc\u05d5\u05dd"])
    def test_other_characters_of_a_name_are_kept(self, name):
        assert notifications.build_subject("[QUARANTINED]", name, "compliance failure") == \
            f"[QUARANTINED] {name} - compliance failure"

    @pytest.mark.parametrize("prefix,suffix", PARTS)
    @pytest.mark.parametrize("name", ["", "   ", "\u00a0\u3000", "\n\t"])
    def test_an_empty_name_leaves_one_space_between_the_fixed_words(self, prefix, suffix, name):
        assert notifications.build_subject(prefix, name, suffix) == f"{prefix} - {suffix}"
        assert notifications.build_subject(prefix, None, suffix) == f"{prefix} - {suffix}"

    @pytest.mark.parametrize("prefix,suffix", PARTS)
    @pytest.mark.parametrize("name", ["\u4e2d" * 120, "\U0001F600" * 120, "e\u0301" * 120,
                                      "\U0001F1E9\U0001F1EA" * 60, "a" * 70 + "\U0001F600" * 30])
    def test_a_long_name_is_cut_on_a_whole_character_within_the_sns_unit_count(
            self, prefix, suffix, name):
        """SNS counts the subject in UTF-16 code units, so an emoji counts twice."""
        subject = notifications.build_subject(prefix, name, suffix)
        assert len(subject.encode("utf-16-le")) // 2 <= notifications.SNS_SUBJECT_MAX_LENGTH
        assert subject.startswith(prefix + " ") and subject.endswith("... - " + suffix)
        kept = subject[len(prefix) + 1:-len("... - " + suffix)]
        assert name.startswith(kept)
        assert unicodedata.category(name[len(kept)])[0] != "M"
        if name.startswith("\U0001F1E9"):
            assert len(kept) % 2 == 0, "a flag's regional indicators stay paired"


@pytest.mark.unit
class TestPublishedNotification:

    def test_the_full_asset_name_is_in_the_body_and_the_subject_is_valid(self):
        name = "Very long asset name " * 5
        sns = MagicMock()
        with patch.object(notifications, "_get_asset_topic",
                          return_value=(name, "arn:aws:sns:us-east-1:1:t", {})), \
                patch.object(notifications, "clear_recipients", return_value=1), \
                patch.object(notifications, "sns_client", sns):
            notifications.notify_quarantine("db1", "a1", "schema")
        call = sns.publish.call_args.kwargs
        assert len(call["Subject"]) < 100 and call["Subject"].isascii()
        assert call["Subject"].endswith(" - compliance failure")
        assert f"Asset '{name}'" in call["Message"]
