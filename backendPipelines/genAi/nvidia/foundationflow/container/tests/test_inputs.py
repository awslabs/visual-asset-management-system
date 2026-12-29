#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The container's input checks: bundle extraction, frames, depth, intrinsics and GPU sizing."""

import zipfile

import numpy as np
import pytest

import inputs
import sceneflow_rules
from conftest import (K_TEXT, depth_png_bytes, pair_members, png_bytes, synthetic_pair,
                      write_zip)
from sceneflow_rules import RuleError

pytestmark = pytest.mark.unit


def open_pair(tmp_path, members, options, form=sceneflow_rules.INPUT_FORM_PAIR_BUNDLE):
    archive = write_zip(tmp_path / "pair.zip", members)
    return inputs.open_bundle(archive, tmp_path / "x", form, options)


class TestBundles:
    def test_a_pair_bundle_extracts_its_five_files(self, tmp_path, options):
        bundle = open_pair(tmp_path, pair_members(), options)
        (pair,) = bundle.pairs
        assert pair.rgb1.name == "rgb1.png" and pair.intrinsics.name == "K.txt"
        assert all(p.is_file() and str(p).startswith(str(tmp_path / "x")) for p in
                   (pair.rgb1, pair.rgb2, pair.depth1, pair.depth2, pair.intrinsics))

    def test_a_zipped_folder_is_accepted(self, tmp_path, options):
        bundle = open_pair(tmp_path, {f"capture/{k}": v for k, v in pair_members().items()}, options)
        assert bundle.pairs[0].depth2.name == "depth2.png"

    def test_settings_rename_files_and_override_options(self, tmp_path, options):
        members = pair_members()
        renamed = {"a.png": members["rgb1.png"], "b.png": members["rgb2.png"], "depth1.png": members["depth1.png"],
                   "depth2.png": members["depth2.png"], "K.txt": K_TEXT,
                   "sceneflow.json": b'{"rgb1": "a.png", "rgb2": "b.png", "depthScale": 0.19}'}
        bundle = open_pair(tmp_path, renamed, options)
        assert bundle.pairs[0].rgb1.name == "a.png"
        assert bundle.overrides == {"DEPTH_SCALE": 0.19}

    def test_a_sequence_extracts_only_the_frames_its_pairs_use(self, tmp_path, options):
        rgb, _r2, depth, _d2 = synthetic_pair()
        members = {"K.txt": K_TEXT}
        for i in range(6):
            members[f"rgb/{i:06d}.png"] = png_bytes(rgb)
            members[f"depth/{i:06d}.png"] = depth_png_bytes(depth)
        options.update(MAX_PAIRS=2, PAIR_STRIDE=1)
        bundle = open_pair(tmp_path, members, options, sceneflow_rules.INPUT_FORM_SEQUENCE_BUNDLE)
        assert [p.name for p in bundle.pairs] == ["pair_000000", "pair_000001"]
        extracted = sorted(p.name for p in (tmp_path / "x" / "rgb").iterdir())
        assert extracted == ["000000.png", "000001.png", "000002.png"]

    def test_a_member_with_a_parent_segment_is_refused_before_extraction(self, tmp_path, options):
        members = dict(pair_members(), **{"../outside.png": b"x"})
        with pytest.raises(RuleError, match="'..'"):
            open_pair(tmp_path, members, options)
        assert not (tmp_path / "outside.png").exists()

    def test_not_a_zip(self, tmp_path, options):
        path = tmp_path / "pair.zip"
        path.write_bytes(b"not a zip")
        with pytest.raises(RuleError, match="not a readable ZIP"):
            inputs.open_bundle(path, tmp_path / "x", sceneflow_rules.INPUT_FORM_PAIR_BUNDLE, options)

    def test_a_bundle_bigger_than_the_free_disk_is_refused(self, tmp_path, options, monkeypatch):
        class Usage:
            free = 1024
        monkeypatch.setattr(inputs.shutil, "disk_usage", lambda _path: Usage())
        with pytest.raises(RuleError, match="bytes of disk"):
            open_pair(tmp_path, pair_members(), options)

    def test_a_symbolic_link_member_is_refused(self, tmp_path, options):
        path = tmp_path / "pair.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in pair_members().items():
                archive.writestr(name, data)
            info = zipfile.ZipInfo("link.png")
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "/etc/passwd")
        with pytest.raises(RuleError, match="symbolic link"):
            inputs.open_bundle(path, tmp_path / "x", sceneflow_rules.INPUT_FORM_PAIR_BUNDLE, options)


class TestFrames:
    def test_a_pair_loads_with_its_depth_in_metres(self, tmp_path, options):
        frames = inputs.load_frames(open_pair(tmp_path, pair_members(), options).pairs[0], options, None)
        assert frames.rgb1.shape == (48, 64, 3) and frames.rgb1.dtype == np.uint8
        assert frames.depth1.dtype == np.float32 and frames.depth1.max() == pytest.approx(2.0)
        assert frames.intrinsics[0, 0] == 60 and frames.valid_fraction == pytest.approx(1.0)

    def test_npy_depth_in_metres(self, tmp_path, options):
        frames = inputs.load_frames(open_pair(tmp_path, pair_members(depth_format="npy"), options).pairs[0],
                                    options, None)
        assert frames.depth1.min() == pytest.approx(1.0)

    def _pair_with(self, tmp_path, options, **replace):
        members = pair_members()
        members.update(replace)
        return open_pair(tmp_path, members, options).pairs[0]

    def test_frames_of_two_sizes(self, tmp_path, options):
        other = png_bytes(np.zeros((40, 64, 3), dtype=np.uint8))
        with pytest.raises(RuleError, match="both frames"):
            inputs.load_frames(self._pair_with(tmp_path, options, **{"rgb2.png": other}), options, None)

    def test_an_8_bit_depth_png(self, tmp_path, options):
        eight_bit = png_bytes(np.zeros((48, 64), dtype=np.uint8))
        with pytest.raises(RuleError, match="16-bit single-channel"):
            inputs.load_frames(self._pair_with(tmp_path, options, **{"depth1.png": eight_bit}), options, None)

    def test_a_depth_of_another_size(self, tmp_path, options):
        small = depth_png_bytes(np.ones((24, 32)) * 1000)
        with pytest.raises(RuleError, match="not the 64x48"):
            inputs.load_frames(self._pair_with(tmp_path, options, **{"depth2.png": small}), options, None)

    def test_an_object_npy_is_refused_without_unpickling(self, tmp_path, options):
        import io
        buffer = io.BytesIO()
        np.save(buffer, np.array([{"a": 1}], dtype=object), allow_pickle=True)
        members = pair_members(depth_format="npy")
        members["depth1.npy"] = buffer.getvalue()
        with pytest.raises(RuleError, match="pickled objects are refused"):
            inputs.load_frames(open_pair(tmp_path, members, options).pairs[0], options, None)

    def test_a_truncated_png(self, tmp_path, options):
        truncated = pair_members()["rgb1.png"][:60]
        with pytest.raises(RuleError, match="rgb1.png"):
            inputs.load_frames(self._pair_with(tmp_path, options, **{"rgb1.png": truncated}), options, None)

    @pytest.mark.parametrize("text,match", [
        (b"0 0 32\n0 60 24\n0 0 1\n", "focal lengths"),
        (b"60 0 320\n0 60 24\n0 0 1\n", "principal point"),
        (b"60 0 32 0 60 24", "holds 6 numbers"),
        (b"60 0 32\n0 60 24\n0 1 1\n", "pinhole"),
        (b"sixty", "not a number"),
    ])
    def test_intrinsics_refusals(self, tmp_path, options, text, match):
        with pytest.raises(RuleError, match=match):
            inputs.load_frames(self._pair_with(tmp_path, options, **{"K.txt": text}), options, None)

    def test_intrinsics_json(self, tmp_path):
        path = tmp_path / "intrinsics.json"
        path.write_text('{"fx": 600, "fy": 610, "cx": 320, "cy": 240}')
        matrix = inputs.load_intrinsics(path, (640, 480))
        assert matrix[1, 1] == 610 and matrix[2, 2] == 1

    def test_too_little_valid_depth(self, tmp_path, options):
        zeros = depth_png_bytes(np.zeros((48, 64)))
        with pytest.raises(RuleError, match="valid depth"):
            inputs.load_frames(self._pair_with(tmp_path, options, **{"depth1.png": zeros}), options, None)


class TestSizing:
    def test_the_budget_follows_the_fitted_memory_line(self):
        free = 22 * 1024 ** 3
        budget = inputs.pixel_budget(free, "bf16")
        assert 3_500_000 < budget < 5_000_000, budget  # about 4 MP on a 24 GB GPU: 1080p fits
        assert inputs.pixel_budget(free, "fp32") < budget
        assert inputs.pixel_budget(10, "bf16") == 0

    def test_a_frame_over_the_budget_fails_before_decoding_unless_downscale_is_on(self, tmp_path, options):
        pair = open_pair(tmp_path, pair_members(), options).pairs[0]
        with pytest.raises(RuleError, match="3072 pixels.*fits about 1000"):
            inputs.load_frames(pair, options, 1000)
        options["DOWNSCALE_TO_FIT"] = True
        frames = inputs.load_frames(pair, options, 1000)
        assert frames.rgb1.shape[0] * frames.rgb1.shape[1] <= 1000
        assert frames.depth1.shape == frames.rgb1.shape[:2]
        assert frames.downscale_factor < 1
        assert frames.intrinsics[0, 0] == pytest.approx(60 * frames.rgb1.shape[1] / 64)
        assert set(np.unique(frames.depth1)) <= {1.0, 2.0}, "depth is resized by nearest neighbour"

    def test_intrinsics_keep_pixel_centres_aligned(self):
        matrix = np.array([[100.0, 0, 49.5], [0, 100.0, 29.5], [0, 0, 1]])
        scaled = inputs.scale_intrinsics(matrix, 0.5, 0.5)
        assert scaled[0, 2] == pytest.approx(24.5) and scaled[1, 2] == pytest.approx(14.5)
        assert scaled[0, 0] == 50
