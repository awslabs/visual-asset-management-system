#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Both pcPotreeViewer stages clear the destination before uploading, so a conversion that produced
nothing must be reported as a failure BEFORE the delete rather than after it.

Each stage runs its converter as a child process and previously discarded the exit status: the POTREE
stage inferred success from a directory listing and the PDAL stage reported a hardcoded output name,
so a failed converter reached ``s3.delete_all_path_contents`` and then returned a success response --
destroying an existing viewer artifact and reporting SUCCESS.

The converters are replaced by a fake ``subprocess.Popen`` that writes the files a real run would (or
none) and exits with a chosen status, so neither PotreeConverter nor PDAL has to be installed. The S3
helpers are patched; the local directories are real, so ``os.listdir`` and ``os.path.isfile`` report
on files the fake converter actually wrote."""

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from conftest import load_stage_module  # noqa: E402

objects = load_stage_module("utils.pipeline.objects")
PipelineStage = objects.PipelineStage
PipelineStatus = objects.PipelineStatus

OUTPUT_DIR_KEY = "dbM/xidM/scan.laz/preview/PotreeViewer/"


def fake_popen(returncode, writes=(), output="", content="point cloud bytes"):
    """Stand in for a converter subprocess: write ``writes`` (absolute paths) with ``content``, then
    exit with ``returncode``, printing ``output`` (what ``communicate`` returns)."""

    class _Popen:
        def __init__(self, cmd, *args, **kwargs):
            self.cmd = cmd
            for path in writes:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(content)
            self.returncode = None

        def wait(self):
            self.returncode = returncode
            return returncode

        def communicate(self, *args, **kwargs):
            self.returncode = returncode
            return output, None

    return _Popen


def make_stage(stage_type, object_key):
    return PipelineStage(
        type=stage_type,
        inputFile={"bucketName": "abkt", "objectKey": object_key,
                   "fileExtension": os.path.splitext(object_key)[1]},
        outputFiles={"bucketName": "aux-bkt", "objectDir": OUTPUT_DIR_KEY},
        outputMetadata={"bucketName": "", "objectDir": ""},
        temporaryFiles={"bucketName": "", "objectDir": ""},
    )


class StageHarness:
    """Patched S3 + local directories for one ``pipeline.run`` call."""

    def __init__(self, module, tmp_path):
        self.module = module
        self.tmp_path = tmp_path
        self.input_dir = str(tmp_path / "input")
        self.output_dir = str(tmp_path / "output")
        os.makedirs(self.input_dir, exist_ok=True)
        os.makedirs(self.output_dir, exist_ok=True)
        self.delete = MagicMock()
        self.upload = MagicMock(side_effect=lambda bucket, key, path: key)
        # The PDAL stage replaces the destination's contents rather than clearing the prefix, so it
        # lists the destination and deletes per object. Stubbed for both stages, or the unpatched
        # helpers reach Amazon S3 for real.
        self.list_existing = MagicMock(return_value=[])
        self.delete_object = MagicMock(side_effect=lambda bucket, key: key)

    def _create_dir(self, parts):
        return self.output_dir if parts[-1] == "output" else self.input_dir

    def _download(self, bucket, object_key, file_path):
        with open(file_path, "w", encoding="utf-8") as handle:
            handle.write("point cloud bytes")
        return file_path

    def run(self, stage, popen):
        module = self.module
        with patch.object(module.ext, "create_dir", side_effect=self._create_dir), \
                patch.object(module.s3, "download", side_effect=self._download), \
                patch.object(module.s3, "delete_all_path_contents", self.delete), \
                patch.object(module.s3, "get_all_files_in_path", self.list_existing), \
                patch.object(module.s3, "delete", self.delete_object), \
                patch.object(module.s3, "uploadV2", self.upload), \
                patch.object(module.subprocess, "Popen", popen):
            return module.run(stage, "", "", False)


@pytest.mark.unit
class TestPotreeStage:
    def _module(self):
        return load_stage_module("pipelines.potree.pipeline")

    def test_converter_failure_leaves_existing_output_and_fails(self, tmp_path):
        """PotreeConverter exits non-zero: the destination must not be cleared and the stage must
        report FAILED. Against the unfixed stage the exit status is discarded, the empty directory
        listing is treated as the output, the destination IS cleared and the stage returns COMPLETE."""
        harness = StageHarness(self._module(), tmp_path)
        result = harness.run(make_stage("POTREE", "xidM/scan.laz"), fake_popen(1))

        assert result.status == PipelineStatus.FAILED
        assert "exited with code 1" in result.errorMessage
        harness.delete.assert_not_called()
        harness.upload.assert_not_called()

    def test_exit_code_123_says_the_point_cloud_has_no_extent(self, tmp_path):
        """PotreeConverter exits with code 123 when the largest extent of the points is 0 (no points,
        or all of them at one position). The failure says so instead of only naming the exit code
        (#2230), and the destination is left as it was."""
        harness = StageHarness(self._module(), tmp_path)
        result = harness.run(make_stage("POTREE", "xidM/scan.laz"), fake_popen(123))

        assert result.status == PipelineStatus.FAILED
        assert "has no extent" in result.errorMessage
        assert "no points" in result.errorMessage
        assert "at one position" in result.errorMessage
        assert "code 123" in result.errorMessage
        harness.delete.assert_not_called()
        harness.upload.assert_not_called()

    @pytest.mark.parametrize("returncode", [1, 2, 122, 124, -9])
    def test_another_exit_code_keeps_the_exit_code_message(self, tmp_path, returncode):
        harness = StageHarness(self._module(), tmp_path)
        result = harness.run(make_stage("POTREE", "xidM/scan.laz"), fake_popen(returncode))

        assert result.status == PipelineStatus.FAILED
        assert f"exited with code {returncode}" in result.errorMessage
        assert "extent" not in result.errorMessage

    def test_converter_success_with_no_output_fails(self, tmp_path):
        """Exit 0 but nothing written: still a failure, and still no delete. Unfixed, this is the
        exact silent-no-output path -- it clears the destination and reports COMPLETE."""
        harness = StageHarness(self._module(), tmp_path)
        result = harness.run(make_stage("POTREE", "xidM/scan.laz"), fake_popen(0))

        assert result.status == PipelineStatus.FAILED
        assert "no output files" in result.errorMessage
        harness.delete.assert_not_called()
        harness.upload.assert_not_called()

    def test_successful_conversion_uploads_every_file(self, tmp_path):
        """No-regression: a real conversion still uploads every file the converter produced.

        The destination is no longer CLEARED before the upload — it is replaced afterwards, so that a
        failed upload cannot leave the asset with neither the previous octree nor the new one. The
        ordering itself is asserted by ``test_potree_destination_replace_order.py``, which records every
        S3 call in one log; this test keeps its scope to "the conversion still produces and uploads its
        output".
        """
        harness = StageHarness(self._module(), tmp_path)
        writes = [os.path.join(harness.output_dir, "metadata.json"),
                  os.path.join(harness.output_dir, "octree.bin")]
        result = harness.run(make_stage("POTREE", "xidM/scan.laz"), fake_popen(0, writes))

        assert result.status == PipelineStatus.COMPLETE
        harness.delete.assert_not_called()
        assert harness.upload.call_count == 2
        uploaded_keys = sorted(call.args[1] for call in harness.upload.call_args_list)
        assert uploaded_keys == sorted([os.path.join(OUTPUT_DIR_KEY, "metadata.json"),
                                        os.path.join(OUTPUT_DIR_KEY, "octree.bin")])

    def test_failed_upload_fails_the_stage(self, tmp_path):
        """``uploadV2`` returns None on a ClientError, and the stage must report FAILED rather than
        swallowing it into a silent no-output COMPLETE.

        The destination is no longer cleared before the upload, so the previous octree survives this
        failure — that property is asserted in ``test_potree_destination_replace_order.py``. What
        remains this test's subject is that the failure is reported at all."""
        harness = StageHarness(self._module(), tmp_path)
        harness.upload = MagicMock(return_value=None)
        writes = [os.path.join(harness.output_dir, "metadata.json")]
        result = harness.run(make_stage("POTREE", "xidM/scan.laz"), fake_popen(0, writes))

        assert result.status == PipelineStatus.FAILED
        assert "Failed to upload" in result.errorMessage

    def test_uppercase_extension_is_converted(self, tmp_path):
        """VAMS accepts an uppercase extension at every upstream gate (the execute API matches
        ``inputFileFilters`` case-insensitively and openPipeline lowercases before its check), so the
        stage must too. Unfixed, the case-sensitive ``endswith`` rejects it as an unsupported file
        type and the converter never runs."""
        harness = StageHarness(self._module(), tmp_path)
        writes = [os.path.join(harness.output_dir, "metadata.json")]
        result = harness.run(make_stage("POTREE", "xidM/SCAN.LAZ"), fake_popen(0, writes))

        assert result.status == PipelineStatus.COMPLETE
        harness.upload.assert_called_once()


@pytest.mark.unit
class TestPdalStage:
    def _module(self):
        return load_stage_module("pipelines.pdal.pipeline")

    def test_converter_failure_leaves_existing_output_and_fails(self, tmp_path):
        """PDAL exits non-zero: no delete, stage FAILED. Unfixed, the exit status is discarded and
        the hardcoded output list carries the stage past the delete."""
        harness = StageHarness(self._module(), tmp_path)
        result = harness.run(make_stage("PDAL", "xidM/scan.ply"), fake_popen(1))

        assert result.status == PipelineStatus.FAILED
        assert "exited with code 1" in result.errorMessage
        harness.delete.assert_not_called()
        harness.upload.assert_not_called()

    def test_unreadable_e57_names_the_cause_and_carries_pdal_text(self, tmp_path):
        """#1203: PDAL 2.7.0 failed on a valid E57 and the run reported only an exit code; the PDAL
        text ("PDAL: E57 exception") reached nobody but the container log. The stage now names an
        unreadable E57 and carries PDAL's own last line. Unfixed, the message is the generic exit-code
        text and the PDAL output is not captured at all."""
        harness = StageHarness(self._module(), tmp_path)
        laz = os.path.join(harness.output_dir, "scan.laz")
        popen = fake_popen(1, writes=[laz], content="",
                           output="Warning: something earlier\nPDAL: E57 exception\n")
        result = harness.run(make_stage("PDAL", "xidM/scan.e57"), popen)

        assert result.status == PipelineStatus.FAILED
        assert result.errorMessage == "E57 file could not be read by the converter: PDAL: E57 exception"
        harness.upload.assert_not_called()

    def test_failed_read_leaves_no_zero_byte_output(self, tmp_path):
        """#1203: PDAL opens the LAZ writer before reading, so a failed read leaves a 0-byte .laz. The
        converter result must not list it, and it is removed from the output directory. Unfixed, the
        0-byte file is reported as the stage's output file."""
        module = self._module()
        out_dir = str(tmp_path / "out")
        os.makedirs(out_dir)
        laz = os.path.join(out_dir, "scan.laz")
        with patch.object(module.subprocess, "Popen",
                          fake_popen(1, writes=[laz], content="", output="PDAL: E57 exception")):
            response = module.allconvert_pdalconversion_pipeline(str(tmp_path / "scan.e57"), out_dir)

        assert response["returncode"] == 1
        assert response["output_files"] == []
        assert not os.path.exists(laz)

    def test_exit_zero_with_zero_byte_output_fails(self, tmp_path):
        """A clean exit that wrote an empty file is not a conversion: no upload, stage FAILED."""
        harness = StageHarness(self._module(), tmp_path)
        laz = os.path.join(harness.output_dir, "scan.laz")
        result = harness.run(make_stage("PDAL", "xidM/scan.e57"), fake_popen(0, writes=[laz], content=""))

        assert result.status == PipelineStatus.FAILED
        assert "Failed to convert to LAS/LAZ format" in result.errorMessage
        harness.upload.assert_not_called()
        assert not os.path.exists(laz)

    def test_long_pdal_text_is_bounded(self, tmp_path):
        """The message heads the Step Functions task failure `error` (256 characters, after its
        "Pipeline Failure: " prefix), so PDAL's text is cut to fit."""
        harness = StageHarness(self._module(), tmp_path)
        result = harness.run(make_stage("PDAL", "xidM/scan.e57"), fake_popen(1, output="PDAL: " + "x" * 2000))

        assert result.errorMessage.startswith("E57 file could not be read by the converter: PDAL: x")
        assert len("Pipeline Failure: " + result.errorMessage) <= 256

    def test_command_keeps_the_las_1_2_format_3_output_shape(self, tmp_path):
        """PDAL 2.10 writes LAS 1.4 / point format 7 by default; the stage pins the LAS 1.2 / format 3
        shape PDAL 2.7.0 wrote, so the PotreeConverter input does not change."""
        module = self._module()
        seen = {}
        base = fake_popen(0)

        class _Recording(base):
            def __init__(self, cmd, *args, **kwargs):
                seen["cmd"] = cmd
                super().__init__(cmd, *args, **kwargs)

        with patch.object(module.subprocess, "Popen", _Recording):
            module.allconvert_pdalconversion_pipeline(str(tmp_path / "scan.e57"), str(tmp_path))

        assert seen["cmd"][:2] == ["pdal", "translate"]
        assert "--writers.las.minor_version=2" in seen["cmd"]
        assert "--writers.las.dataformat_id=3" in seen["cmd"]

    def test_exit_zero_without_a_written_file_fails(self, tmp_path):
        """Exit 0 but no .laz on disk: the hardcoded output name must not be reported. Unfixed, the
        destination is cleared and the upload is attempted against a file that does not exist."""
        harness = StageHarness(self._module(), tmp_path)
        result = harness.run(make_stage("PDAL", "xidM/scan.e57"), fake_popen(0))

        assert result.status == PipelineStatus.FAILED
        assert "Failed to convert to LAS/LAZ format" in result.errorMessage
        harness.delete.assert_not_called()
        harness.upload.assert_not_called()

    def test_successful_conversion_uploads_and_removes_nothing(self, tmp_path):
        """No-regression: a real conversion still uploads the .laz. The stage removes nothing from its
        destination (#1028); the POTREE stage alone replaces the viewer folder. Pinned in
        test_pdal_destination_replace_order.py and test_potree_run_isolation.py."""
        harness = StageHarness(self._module(), tmp_path)
        writes = [os.path.join(harness.output_dir, "scan.laz")]
        result = harness.run(make_stage("PDAL", "xidM/scan.e57"), fake_popen(0, writes))

        assert result.status == PipelineStatus.COMPLETE
        harness.delete.assert_not_called()
        harness.list_existing.assert_not_called()
        harness.upload.assert_called_once_with(
            "aux-bkt", os.path.join(OUTPUT_DIR_KEY, "scan.laz"),
            os.path.join(harness.output_dir, "scan.laz"))

    def test_failed_upload_fails_the_stage(self, tmp_path):
        """The destination has NOT been touched at that point, so the previous viewer data survives an
        upload failure."""
        harness = StageHarness(self._module(), tmp_path)
        harness.upload = MagicMock(return_value=None)
        writes = [os.path.join(harness.output_dir, "scan.laz")]
        result = harness.run(make_stage("PDAL", "xidM/scan.e57"), fake_popen(0, writes))

        assert result.status == PipelineStatus.FAILED
        assert "Failed to upload" in result.errorMessage
        harness.delete.assert_not_called()
        harness.delete_object.assert_not_called()

    def test_uppercase_extension_is_converted(self, tmp_path):
        """Unfixed, the case-sensitive ``endswith`` rejects ``SCAN.E57`` and the converter never
        runs."""
        harness = StageHarness(self._module(), tmp_path)
        writes = [os.path.join(harness.output_dir, "SCAN.laz")]
        result = harness.run(make_stage("PDAL", "xidM/SCAN.E57"), fake_popen(0, writes))

        assert result.status == PipelineStatus.COMPLETE
        harness.upload.assert_called_once()


@pytest.mark.unit
class TestPdalStageLasInput:
    """#1215: constructPipeline sends a LAS/LAZ in a point format PotreeConverter cannot read (8 to 10)
    to the PDAL stage, which rewrites it as LAS 1.2 / format 3 for the POTREE stage. Unfixed, the
    stage refused every LAS/LAZ input ("requires no PDAL conversion") and the run failed."""

    def _module(self):
        return load_stage_module("pipelines.pdal.pipeline")

    @pytest.mark.parametrize("key", ["xidM/scan.laz", "xidM/scan.las", "xidM/SCAN.LAZ"])
    def test_las_input_is_translated_and_uploaded(self, tmp_path, key):
        harness = StageHarness(self._module(), tmp_path)
        stem = os.path.splitext(os.path.basename(key))[0]
        writes = [os.path.join(harness.output_dir, stem + ".laz")]
        seen = {}
        base = fake_popen(0, writes)

        class _Recording(base):
            def __init__(self, cmd, *args, **kwargs):
                seen["cmd"] = cmd
                super().__init__(cmd, *args, **kwargs)

        result = harness.run(make_stage("PDAL", key), _Recording)

        assert result.status == PipelineStatus.COMPLETE
        assert seen["cmd"][:3] == ["pdal", "translate", "-i"]
        assert seen["cmd"][3] == os.path.join(harness.input_dir, os.path.basename(key))
        assert seen["cmd"][4:6] == ["-o", os.path.join(harness.output_dir, stem + ".laz")]
        assert seen["cmd"][6:] == ["--writers.las.minor_version=2", "--writers.las.dataformat_id=3"]
        harness.upload.assert_called_once_with(
            "aux-bkt", os.path.join(OUTPUT_DIR_KEY, stem + ".laz"), writes[0])

    def test_a_failed_las_translation_names_pdal_and_its_text(self, tmp_path):
        harness = StageHarness(self._module(), tmp_path)
        result = harness.run(make_stage("PDAL", "xidM/scan.laz"),
                             fake_popen(1, output="PDAL: readers.las: Invalid LAS header\n"))

        assert result.status == PipelineStatus.FAILED
        assert result.errorMessage == "PDAL translate exited with code 1: PDAL: readers.las: Invalid LAS header"
        harness.upload.assert_not_called()
