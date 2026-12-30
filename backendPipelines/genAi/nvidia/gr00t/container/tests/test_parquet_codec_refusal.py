#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The run refuses Brotli-compressed Parquet before anything reads it (GHSA-9v8h-qqgm-4m35).

The image's pyarrow bundles a Brotli decoder with an out-of-bounds write, and the fixed pyarrow needs a
Python and NumPy this image does not have. pyarrow picks each column chunk's decompressor from the codec
its footer names, so ``refuse_brotli_parquet`` reads only footers and stops the run when any column
chunk is Brotli, or when a footer cannot be read. These tests hold:

*   what is refused (all-Brotli, one Brotli column, a nested folder, a file not named ``.parquet``) and
    what passes (Snappy, no Parquet at all, files that are not Parquet);
*   that the footer read decodes no page: with every column chunk's bytes overwritten, the codecs read
    the same and the refusal still holds, while a data read of the same file fails;
*   that a footer that cannot be read refuses the run;
*   that ``main()`` runs the check before training, before the checkpoint download and before evaluation.

No test reads a Brotli page.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

_CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _CONTAINER_DIR not in sys.path:
    sys.path.insert(0, _CONTAINER_DIR)


def _load_container_entrypoint():
    """``__main__.py`` loaded from its path under an alias, as the other suites here do."""
    spec = importlib.util.spec_from_file_location(
        "gr00t_container_entrypoint_parquet_codecs", os.path.join(_CONTAINER_DIR, "__main__.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


container = _load_container_entrypoint()

EPISODE = "data/chunk-000/episode_000000.parquet"


def _episode_table(rows=8):
    """A LeRobot v2 episode: vector columns as lists of float32, scalars beside them."""
    return pa.table({
        "observation.state": pa.array([[0.1 * i] * 6 for i in range(rows)], type=pa.list_(pa.float32())),
        "action": pa.array([[0.2 * i] * 6 for i in range(rows)], type=pa.list_(pa.float32())),
        "timestamp": pa.array([i / 30.0 for i in range(rows)], type=pa.float32()),
        "frame_index": pa.array(list(range(rows)), type=pa.int64()),
        "episode_index": pa.array([0] * rows, type=pa.int64()),
        "index": pa.array(list(range(rows)), type=pa.int64()),
        "task_index": pa.array([0] * rows, type=pa.int64()),
    })


def _write(path: Path, compression, table=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table if table is not None else _episode_table(), str(path), compression=compression)
    return path


def _dataset(root: Path, compression="snappy", episodes=2) -> Path:
    """A LeRobot dataset folder under ``root``: meta files and ``episodes`` episode files."""
    dataset = root / "dataset"
    (dataset / "meta").mkdir(parents=True, exist_ok=True)
    (dataset / "meta" / "info.json").write_text(json.dumps({
        "data_path": "data/chunk-{episode_chunk:03d}/episode_{episode_index:06d}.parquet",
        "video_path": "videos/chunk-{episode_chunk:03d}/{video_key}/episode_{episode_index:06d}.mp4",
    }), encoding="utf-8")
    for episode in range(episodes):
        _write(dataset / f"data/chunk-000/episode_{episode:06d}.parquet", compression)
    return dataset


def _codecs(path: Path):
    metadata = pq.read_metadata(str(path))
    return {
        str(metadata.row_group(g).column(c).compression).upper()
        for g in range(metadata.num_row_groups) for c in range(metadata.row_group(g).num_columns)
    }


# ==================== what passes ====================

class TestAccepted:

    def test_snappy_dataset_passes_and_every_file_is_checked(self, tmp_path):
        _dataset(tmp_path, "snappy", episodes=3)
        assert container.refuse_brotli_parquet(tmp_path, "the asset") == 3

    @pytest.mark.parametrize("compression", ["none", "gzip", "zstd", "lz4"])
    def test_other_codecs_pass(self, tmp_path, compression):
        _dataset(tmp_path, compression)
        assert container.refuse_brotli_parquet(tmp_path, "the asset") == 2

    def test_no_parquet_files_pass_without_importing_pyarrow(self, tmp_path, monkeypatch):
        """Videos, JSON and the asset's config file only: nothing to check, and the run does not depend
        on pyarrow being importable (the suites that load this module have no pyarrow)."""
        (tmp_path / "dataset" / "meta").mkdir(parents=True)
        (tmp_path / "dataset" / "meta" / "info.json").write_text("{}", encoding="utf-8")
        (tmp_path / "dataset" / "videos").mkdir()
        (tmp_path / "dataset" / "videos" / "episode_000000.mp4").write_bytes(os.urandom(4096) + b"moov")
        (tmp_path / "gr00t_config.json").write_text("{}", encoding="utf-8")
        (tmp_path / "tiny").write_bytes(b"PA")
        monkeypatch.setitem(sys.modules, "pyarrow.parquet", None)  # an import of it would raise
        assert container.refuse_brotli_parquet(tmp_path, "the asset") == 0

    def test_a_missing_folder_has_nothing_to_check(self, tmp_path):
        assert container.refuse_brotli_parquet(tmp_path / "absent", "the checkpoint folder") == 0


# ==================== what is refused ====================

class TestRefused:

    def test_all_brotli_dataset_is_refused_with_the_file_and_the_fix(self, tmp_path):
        _dataset(tmp_path, "brotli")
        with pytest.raises(container.ParquetCompressionError) as raised:
            container.refuse_brotli_parquet(tmp_path, "the asset")
        message = str(raised.value)
        assert "2 Parquet file(s) in the asset use Brotli compression" in message
        assert repr(os.path.join("dataset", "data", "chunk-000", "episode_000000.parquet")) in message
        assert "Snappy" in message

    def test_one_brotli_column_is_refused(self, tmp_path):
        """Codecs are per column chunk: one Brotli column among Snappy ones is enough."""
        probe = _write(tmp_path / "probe.parquet", "snappy")
        metadata = pq.read_metadata(str(probe))
        leaves = [metadata.row_group(0).column(c).path_in_schema for c in range(metadata.num_columns)]
        probe.unlink()
        per_column = {leaf: "snappy" for leaf in leaves}
        per_column[next(leaf for leaf in leaves if leaf.startswith("action."))] = "brotli"
        path = _write(tmp_path / "dataset" / EPISODE, per_column)
        assert _codecs(path) == {"SNAPPY", "BROTLI"}
        with pytest.raises(container.ParquetCompressionError, match="use Brotli compression"):
            container.refuse_brotli_parquet(tmp_path, "the asset")

    def test_brotli_with_several_row_groups_is_refused(self, tmp_path):
        path = tmp_path / "dataset" / EPISODE
        path.parent.mkdir(parents=True)
        pq.write_table(_episode_table(rows=64), str(path), compression="brotli", row_group_size=16)
        assert pq.read_metadata(str(path)).num_row_groups == 4
        with pytest.raises(container.ParquetCompressionError, match="1 Parquet file"):
            container.refuse_brotli_parquet(tmp_path, "the asset")

    def test_brotli_deep_in_nested_folders_is_refused(self, tmp_path):
        _dataset(tmp_path, "snappy")
        _write(tmp_path / "other" / "a" / "b" / "c" / "table.parquet", "brotli")
        with pytest.raises(container.ParquetCompressionError) as raised:
            container.refuse_brotli_parquet(tmp_path, "the asset")
        assert "1 Parquet file(s)" in str(raised.value)
        assert repr(os.path.join("other", "a", "b", "c", "table.parquet")) in str(raised.value)

    @pytest.mark.parametrize("name", ["episode_000000.bin", "episode_000000", "EPISODE.PARQUET"])
    def test_a_parquet_file_under_another_name_is_checked(self, tmp_path, name):
        """``meta/info.json``'s ``data_path`` names the episode files, so pandas may read a file of any
        name: the trailing magic decides, not the extension."""
        _write(tmp_path / "dataset" / "data" / name, "brotli")
        with pytest.raises(container.ParquetCompressionError, match="use Brotli compression"):
            container.refuse_brotli_parquet(tmp_path, "the asset")

    def test_the_checkpoint_folder_is_named_in_the_error(self, tmp_path):
        _write(tmp_path / "experiment_cfg" / "x.parquet", "brotli")
        with pytest.raises(container.ParquetCompressionError, match="in the checkpoint folder use Brotli"):
            container.refuse_brotli_parquet(tmp_path, "the checkpoint folder")

    def test_a_control_character_in_a_file_name_is_escaped(self, tmp_path):
        _write(tmp_path / "dataset" / "a\nb.parquet", "brotli")
        with pytest.raises(container.ParquetCompressionError) as raised:
            container.refuse_brotli_parquet(tmp_path, "the asset")
        assert "\n" not in str(raised.value)


# ==================== a footer that cannot be read is refused ====================

class TestUnreadableFooterIsRefused:

    def _refused(self, root):
        with pytest.raises(container.ParquetCompressionError, match="footer of 1 file"):
            container.refuse_brotli_parquet(root, "the asset")

    def test_garbage_named_parquet(self, tmp_path):
        (tmp_path / "dataset" / "data").mkdir(parents=True)
        (tmp_path / "dataset" / "data" / "episode_000000.parquet").write_bytes(os.urandom(2048))
        self._refused(tmp_path)

    def test_empty_file_named_parquet(self, tmp_path):
        (tmp_path / "dataset").mkdir()
        (tmp_path / "dataset" / "episode_000000.parquet").write_bytes(b"")
        self._refused(tmp_path)

    def test_truncated_file(self, tmp_path):
        """An upload cut short: no footer at the end of a file named ``.parquet``."""
        path = _write(tmp_path / "dataset" / EPISODE, "brotli")
        data = path.read_bytes()
        path.write_bytes(data[: len(data) // 2])
        self._refused(tmp_path)

    def test_footer_length_past_the_start_of_the_file(self, tmp_path):
        path = _write(tmp_path / "dataset" / EPISODE, "snappy")
        data = path.read_bytes()
        path.write_bytes(data[:-8] + (len(data) * 4).to_bytes(4, "little") + b"PAR1")
        self._refused(tmp_path)

    def test_corrupt_thrift_footer(self, tmp_path):
        path = _write(tmp_path / "dataset" / EPISODE, "snappy")
        data = bytearray(path.read_bytes())
        footer_length = int.from_bytes(data[-8:-4], "little")
        start = len(data) - 8 - footer_length
        data[start:len(data) - 8] = b"\xff" * footer_length
        path.write_bytes(bytes(data))
        self._refused(tmp_path)

    def test_encrypted_footer_magic(self, tmp_path):
        """``PARE``: the footer is encrypted and the run has no key, so its codecs cannot be read."""
        path = _write(tmp_path / "dataset" / EPISODE, "brotli")
        path.write_bytes(path.read_bytes()[:-4] + b"PARE")
        self._refused(tmp_path)

    def test_footer_magic_on_a_file_that_is_not_parquet(self, tmp_path):
        (tmp_path / "dataset").mkdir()
        (tmp_path / "dataset" / "notes.txt").write_bytes(b"some text that ends in PAR1")
        self._refused(tmp_path)


# ==================== the footer read decodes no page ====================

def _overwrite_column_chunks(path: Path):
    """Overwrite every byte of every column chunk (dictionary and data pages, page headers included)
    with 0xFF, from the offsets the footer records; return the byte ranges written."""
    metadata = pq.read_metadata(str(path))
    data = bytearray(path.read_bytes())
    ranges = []
    for g in range(metadata.num_row_groups):
        for c in range(metadata.row_group(g).num_columns):
            column = metadata.row_group(g).column(c)
            start = column.dictionary_page_offset if column.has_dictionary_page else column.data_page_offset
            end = start + column.total_compressed_size
            data[start:end] = b"\xff" * (end - start)
            ranges.append((start, end))
    footer_start = len(data) - 8 - int.from_bytes(data[-8:-4], "little")
    assert all(4 <= start < end <= footer_start for start, end in ranges)
    path.write_bytes(bytes(data))
    return ranges


class TestFooterReadDecodesNoPage:

    def test_codecs_read_the_same_with_every_page_overwritten(self, tmp_path):
        path = _write(tmp_path / "dataset" / EPISODE, "brotli")
        before = _codecs(path)
        ranges = _overwrite_column_chunks(path)
        assert len(ranges) == _episode_table().num_columns
        assert _codecs(path) == before == {"BROTLI"}
        with pytest.raises(container.ParquetCompressionError, match="use Brotli compression"):
            container.refuse_brotli_parquet(tmp_path, "the asset")

    def test_control_the_overwrite_breaks_a_data_read(self, tmp_path):
        """With Snappy, so no Brotli page is decoded: the same overwrite makes reading the data fail, so
        the footer read above did not touch a page, and the check passes this file (its codec is not
        Brotli) without reading one."""
        path = _write(tmp_path / "dataset" / EPISODE, "snappy")
        _overwrite_column_chunks(path)
        with pytest.raises(Exception):
            pq.read_table(str(path))
        assert container.refuse_brotli_parquet(tmp_path, "the asset") == 1


# ==================== main() checks before anything reads the data ====================

def _stage_run(monkeypatch, tmp_path, mode):
    """A ``main()`` run with the AWS and GPU work replaced by recorders. The checkpoint download writes a
    model into the checkpoint folder, so a test can add a Parquet file there."""
    input_dir = tmp_path / "input"
    checkpoint_dir = tmp_path / "checkpoint"
    calls = {"training": [], "evaluation": [], "checkpoint": [], "checkpoint_files": []}

    def _training(**kwargs):
        calls["training"].append(kwargs)
        (container.OUTPUT_DIR / "model.safetensors").write_text("weights", encoding="utf-8")

    def _evaluation(**kwargs):
        calls["evaluation"].append(kwargs)
        (container.OUTPUT_DIR / "gr00tEvalMetrics.json").write_text("{}", encoding="utf-8")
        return {"averageMse": 0.5}

    def _download_checkpoint(asset_path, folder, local_dir, nested):
        calls["checkpoint"].append(folder)
        Path(local_dir).mkdir(parents=True, exist_ok=True)
        (Path(local_dir) / "config.json").write_text("{}", encoding="utf-8")
        for relative, compression in calls["checkpoint_files"]:
            _write(Path(local_dir) / relative, compression)
        return str(local_dir)

    monkeypatch.setattr(container, "INPUT_DIR", input_dir)
    monkeypatch.setattr(container, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(container, "CHECKPOINT_DIR", checkpoint_dir)
    monkeypatch.setenv("S3_MODEL_BUCKET", "model-cache-bucket")
    monkeypatch.setattr(container, "load_pipeline_definition", lambda: {
        "inputS3AssetPath": "s3://abkt/xidM/",
        "outputS3AssetFilesPath": "s3://abkt/pipelines/p1/MJOB/output/E1/files/",
        "assetId": "xidM",
        "gr00tConfig": "{}",
        "mode": mode,
        "inputManifestS3Location": "s3://abkt/pipelines/E1/manifest.json",
        "inputAssetRootBucket": "abkt",
        "inputAssetRootS3Key": "xidM/",
    })
    monkeypatch.setattr(container.manifest_io, "_get_json", lambda location: {
        "assetNestedLocations": [{"bucket": "abkt", "assetRootS3Key": "xidM/", "locations": []}]})
    monkeypatch.setattr(container.manifest_io, "fetch_input_configuration", lambda *args, **kwargs: {})
    monkeypatch.setattr(container, "ensure_models_cached", lambda **kwargs: None)
    monkeypatch.setattr(container, "download_asset_from_s3", lambda *args, **kwargs: None)
    monkeypatch.setattr(container, "backup_cache_to_s3", lambda **kwargs: None)
    monkeypatch.setattr(container, "upload_output_to_s3",
                        lambda local_dir, s3_output_path, name: f"{s3_output_path}{name}/")
    monkeypatch.setattr(container, "run_training", _training)
    monkeypatch.setattr(container, "run_evaluation", _evaluation)
    monkeypatch.setattr(container, "resolve_checkpoint_folder",
                        lambda *args, **kwargs: "gr00tOutput_N1.5-3B_trainingjob_20260101T000000_abcd")
    monkeypatch.setattr(container, "download_checkpoint_from_s3", _download_checkpoint)
    return input_dir, calls


class TestMainRefusesBeforeReading:

    @pytest.mark.parametrize("mode", ["finetune", "evaluate"])
    def test_brotli_dataset_stops_the_run_before_training_checkpoint_and_evaluation(
            self, monkeypatch, tmp_path, mode):
        input_dir, calls = _stage_run(monkeypatch, tmp_path, mode)
        _dataset(input_dir, "brotli")
        with pytest.raises(container.ParquetCompressionError):
            container.main()
        assert calls["training"] == [] and calls["evaluation"] == [] and calls["checkpoint"] == []

    def test_brotli_outside_the_dataset_folder_stops_the_run(self, monkeypatch, tmp_path):
        """``data_path`` may lead out of the dataset folder, so the whole downloaded asset is checked."""
        input_dir, calls = _stage_run(monkeypatch, tmp_path, "finetune")
        _dataset(input_dir, "snappy")
        _write(input_dir / "elsewhere" / "episode.parquet", "brotli")
        with pytest.raises(container.ParquetCompressionError):
            container.main()
        assert calls["training"] == []

    def test_brotli_in_the_checkpoint_folder_stops_the_evaluation(self, monkeypatch, tmp_path):
        input_dir, calls = _stage_run(monkeypatch, tmp_path, "evaluate")
        _dataset(input_dir, "snappy")
        calls["checkpoint_files"].append(("experiment_cfg/episode.parquet", "brotli"))
        with pytest.raises(container.ParquetCompressionError, match="checkpoint folder"):
            container.main()
        assert calls["checkpoint"] and calls["evaluation"] == []

    @pytest.mark.parametrize("mode", ["finetune", "evaluate"])
    def test_snappy_dataset_runs(self, monkeypatch, tmp_path, mode):
        input_dir, calls = _stage_run(monkeypatch, tmp_path, mode)
        _dataset(input_dir, "snappy")
        container.main()
        assert len(calls["training"] if mode == "finetune" else calls["evaluation"]) == 1
