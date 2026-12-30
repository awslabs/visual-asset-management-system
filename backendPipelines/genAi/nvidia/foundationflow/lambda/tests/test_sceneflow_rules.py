#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The FoundationFlow input rules: options, member names, roles, sequences and archive limits."""

import hashlib
import os

import pytest

import sceneflow_rules as rules
from sceneflow_rules import RuleError

pytestmark = pytest.mark.unit

LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def entry(name, uncompressed=100, compressed=50, method=8, encrypted=False, symlink=False):
    return {"name": name, "uncompressed": uncompressed, "compressed": compressed, "method": method,
            "encrypted": encrypted, "symlink": symlink}


PAIR = [entry(n) for n in ("rgb1.png", "rgb2.png", "depth1.png", "depth2.png", "K.txt")]


class TestOptions:
    def test_defaults_when_the_body_is_empty_or_holds_empty_strings(self):
        assert rules.parse_options({}) == rules.DEFAULT_OPTIONS
        assert rules.parse_options({"DEPTH_SCALE": "", "PRECISION": " "}) == rules.DEFAULT_OPTIONS

    def test_typed_values_and_their_string_forms(self):
        options = rules.parse_options({"DEPTH_SCALE": "0.19", "CAMERA_MOTION_FUSION": "false", "MAX_PAIRS": 10.0,
                                       "DOWNSCALE_TO_FIT": True, "PRECISION": "fp32"})
        assert options["DEPTH_SCALE"] == pytest.approx(0.19)
        assert options["CAMERA_MOTION_FUSION"] is False
        assert options["MAX_PAIRS"] == 10 and isinstance(options["MAX_PAIRS"], int)
        assert options["DOWNSCALE_TO_FIT"] is True and options["PRECISION"] == "fp32"

    @pytest.mark.parametrize("key,value,named", [
        ("DEPTH_SCALE", 0, "DEPTH_SCALE"), ("DEPTH_SCALE", 100.5, "at most 100"), ("DEPTH_SCALE", "nan", "finite"),
        ("DEPTH_PNG_UNITS_PER_METER", -1, "DEPTH_PNG_UNITS_PER_METER"), ("PRECISION", "fp16", "bf16 or fp32"),
        ("MAX_PAIRS", 501, "between 1 and 500"), ("PAIR_STRIDE", 0, "PAIR_STRIDE"), ("PAIR_STRIDE", 31, "30"),
        ("POINT_CLOUD_MAX_POINTS", 0, "POINT_CLOUD_MAX_POINTS"), ("MAX_PAIRS", 1.5, "whole number"),
        ("CAMERA_MOTION_FUSION", "yes", "true or false"), ("DEPTH_SCALE", True, "a number"),
    ])
    def test_a_value_outside_its_limit_is_refused_naming_the_option(self, key, value, named):
        with pytest.raises(RuleError, match=named):
            rules.parse_options({key: value})

    def test_input_form(self):
        assert rules.input_form_of({}) == rules.INPUT_FORM_PAIR_BUNDLE
        assert rules.input_form_of({"INPUT_FORM": "sequenceBundle"}) == rules.INPUT_FORM_SEQUENCE_BUNDLE
        with pytest.raises(RuleError, match="INPUT_FORM"):
            rules.input_form_of({"INPUT_FORM": "video"})


class TestMemberNames:
    @pytest.mark.parametrize("name,problem", [
        ("", "empty name"), ("../x.png", "'..'"), ("a/../x.png", "'..'"), ("/abs.png", "absolute"),
        ("C:/x.png", "drive letter"), ("a\\b.png", "backslash"), ("a\x07.png", "control character"),
        ("a//b.png", "empty"), ("./x.png", "'.'"), ("x" * 513, "longer than 512"),
    ])
    def test_refused(self, name, problem):
        assert problem in rules.member_name_problem(name)

    @pytest.mark.parametrize("name", ["rgb1.png", "pair/rgb1.png", "rgb/000001.png", "dir/", "élan/K.txt"])
    def test_accepted(self, name):
        assert rules.member_name_problem(name) is None


class TestRoles:
    def test_pair_roles_by_name_case_insensitively(self):
        roles = rules.pair_roles(["IMAGE1.PNG", "image2.jpg", "depth1.npy", "depth2.png", "intrinsics.json"])
        assert roles == {"rgb1": "IMAGE1.PNG", "rgb2": "image2.jpg", "depth1": "depth1.npy",
                         "depth2": "depth2.png", "intrinsics": "intrinsics.json"}

    def test_a_missing_role_is_named(self):
        with pytest.raises(RuleError, match="no depth2"):
            rules.pair_roles(["rgb1.png", "rgb2.png", "depth1.png", "K.txt"])

    def test_two_files_for_one_role(self):
        with pytest.raises(RuleError, match="two files for rgb1"):
            rules.pair_roles(["rgb1.png", "image1.png", "rgb2.png", "depth1.png", "depth2.png", "K.txt"])

    def test_depth_with_an_image_extension_it_may_not_have_gives_no_role(self):
        assert rules.role_of("depth1.jpg") is None
        assert rules.role_of("K.png") is None

    def test_five_files_get_their_roles_from_their_names_not_their_order(self):
        files = ["s3://b/a/K.txt", "s3://b/a/depth2.png", "s3://b/a/rgb2.png", "s3://b/a/depth1.png",
                 "s3://b/a/rgb1.png"]
        assert rules.pair_file_roles(files)["rgb1"] == "s3://b/a/rgb1.png"

    def test_a_file_naming_no_role_is_refused(self):
        with pytest.raises(RuleError, match="scene.png does not name a role"):
            rules.pair_file_roles(["s3://b/scene.png"])

    def test_a_repeated_role_is_refused(self):
        with pytest.raises(RuleError, match="two selected files claim rgb1"):
            rules.pair_file_roles(["s3://b/x/rgb1.png", "s3://b/y/image1.png"])


class TestSequences:
    def test_consecutive_pairs_with_a_stride_and_a_cap(self):
        names = [f"rgb/{i:06d}.png" for i in range(5)] + [f"depth/{i:06d}.npy" for i in range(5)] + ["K.txt"]
        _rgb, _depth, k, pairs = rules.sequence_frames(names, pair_stride=2, max_pairs=2)
        assert k == "K.txt" and pairs == [(0, 2), (1, 3)]

    def test_an_unmatched_frame_is_refused(self):
        names = ["rgb/000001.png", "rgb/000002.png", "depth/000001.png", "K.txt"]
        with pytest.raises(RuleError, match="frame 2"):
            rules.sequence_frames(names)

    def test_no_intrinsics_is_refused(self):
        with pytest.raises(RuleError, match="no K.txt"):
            rules.sequence_frames(["rgb/1.png", "rgb/2.png", "depth/1.png", "depth/2.png"])

    def test_a_stride_longer_than_the_sequence(self):
        names = ["rgb/1.png", "rgb/2.png", "depth/1.png", "depth/2.png", "K.txt"]
        with pytest.raises(RuleError, match="leaves no frame pair"):
            rules.sequence_frames(names, pair_stride=5)


class TestArchiveEntries:
    options = rules.DEFAULT_OPTIONS

    def test_a_pair_bundle_passes_and_its_top_folder_is_removed(self):
        relative = rules.check_archive_entries([entry("pair/")] + [entry("pair/" + e["name"]) for e in PAIR],
                                               rules.INPUT_FORM_PAIR_BUNDLE, self.options)
        assert "rgb1.png" in relative

    @pytest.mark.parametrize("bad,match", [
        (entry("../x.png"), "'..'"),
        (entry("x.png", symlink=True), "symbolic link"),
        (entry("x.png", encrypted=True), "encrypted"),
        (entry("x.png", method=14), "compression method 14"),
        (entry("big.npy", uncompressed=2 * 1024 ** 3, compressed=1024), "expands"),
    ])
    def test_each_structure_rule(self, bad, match):
        with pytest.raises(RuleError, match=match):
            rules.check_archive_entries(PAIR + [bad], rules.INPUT_FORM_PAIR_BUNDLE, self.options)

    def test_a_small_very_regular_member_may_expand_past_the_ratio(self):
        flat = entry("extra.npy", uncompressed=8 * 1024 ** 2, compressed=1024)
        rules.check_archive_entries(PAIR + [flat], rules.INPUT_FORM_PAIR_BUNDLE, self.options)

    def test_member_count_and_total_size(self):
        with pytest.raises(RuleError, match="more than the 16"):
            rules.check_archive_entries(PAIR + [entry(f"x{i}.txt") for i in range(12)],
                                        rules.INPUT_FORM_PAIR_BUNDLE, self.options)
        with pytest.raises(RuleError, match="expands to"):
            rules.check_archive_entries(PAIR + [entry("big.npy", uncompressed=3 * 1024 ** 3,
                                                      compressed=2 * 1024 ** 3)],
                                        rules.INPUT_FORM_PAIR_BUNDLE, self.options)

    def test_an_empty_archive_and_missing_roles(self):
        with pytest.raises(RuleError, match="empty archive"):
            rules.check_archive_entries([], rules.INPUT_FORM_PAIR_BUNDLE, self.options)
        with pytest.raises(RuleError, match="no rgb2"):
            rules.check_archive_entries([e for e in PAIR if e["name"] != "rgb2.png"],
                                        rules.INPUT_FORM_PAIR_BUNDLE, self.options)

    def test_a_settings_file_defers_the_role_check(self):
        renamed = [entry("left_a.png"), entry("left_b.png"), entry("d_a.png"), entry("d_b.png"),
                   entry("cam.txt"), entry("sceneflow.json")]
        rules.check_archive_entries(renamed, rules.INPUT_FORM_PAIR_BUNDLE, self.options)

    def test_a_sequence_bundle_is_held_to_its_frame_rules(self):
        names = [f"rgb/{i:06d}.png" for i in range(3)] + [f"depth/{i:06d}.png" for i in range(3)] + ["K.txt"]
        rules.check_archive_entries([entry(n) for n in names], rules.INPUT_FORM_SEQUENCE_BUNDLE, self.options)
        with pytest.raises(RuleError, match="no K.txt"):
            rules.check_archive_entries([entry(n) for n in names[:-1]], rules.INPUT_FORM_SEQUENCE_BUNDLE,
                                        self.options)


class TestBundleSettings:
    def test_names_and_overrides(self):
        roles, overrides = rules.parse_bundle_settings(
            '{"rgb1": "a.png", "depthScale": 0.19}', {"a.png", "b.png"})
        assert roles == {"rgb1": "a.png"} and overrides == {"DEPTH_SCALE": 0.19}

    @pytest.mark.parametrize("text,match", [
        ("not json", "not valid JSON"), ("[1]", "JSON object"), ('{"rgb3": "a.png"}', "does not know: rgb3"),
        ('{"rgb1": "missing.png"}', "not a file in the bundle"), ('{"depth1": "a.jpg"}', "extension"),
    ])
    def test_refusals(self, text, match):
        with pytest.raises(RuleError, match=match):
            rules.parse_bundle_settings(text, {"a.png", "a.jpg"})


def test_the_lambda_and_container_copies_are_byte_identical():
    container = os.path.join(os.path.dirname(LAMBDA_DIR), "container", "sceneflow_rules.py")
    digests = {hashlib.sha256(open(path, "rb").read()).hexdigest()
               for path in (os.path.join(LAMBDA_DIR, "sceneflow_rules.py"), container)}
    assert len(digests) == 1, "edit lambda/sceneflow_rules.py, then copy it over container/sceneflow_rules.py"
