# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compliance notification subjects fit the SNS subject rules (printable ASCII, no line breaks,
under 100 characters) without cutting the fixed words or an asset name without an ellipsis. The
message body carries the full asset name (#2467)."""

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

    def test_characters_sns_refuses_are_replaced(self):
        subject = notifications.build_subject("[QUARANTINED]", "Tur\u00e9bine\nBlade\t\u2014x\x00",
                                              "compliance failure")
        assert subject == "[QUARANTINED] Tur?bine Blade ?x? - compliance failure"
        assert subject.isascii() and subject.isprintable()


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
