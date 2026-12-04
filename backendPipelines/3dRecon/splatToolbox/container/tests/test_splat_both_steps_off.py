#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A run with camera reconstruction and splat training both off is refused on a plain capture.

With both off `main.py` only exports from an earlier run's archive. On an input that holds only images
or video its component loop repeats `VideoToImages` without advancing, so the job never ends. The entry
point refuses that combination before it starts `main.py`.
"""

import io
import json
import os
import zipfile
from unittest.mock import MagicMock

import pytest


def _zip_bytes(names):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            if name.endswith("/"):
                archive.writestr(zipfile.ZipInfo(name), b"")
            else:
                archive.writestr(name, b"x" * 64)
    return buffer.getvalue()


class _RangeS3:
    """An S3 stand-in that serves one object by HeadObject and ranged GetObject, and records the calls."""

    def __init__(self, body):
        self.body = body
        self.calls = []

    def head_object(self, **kwargs):
        self.calls.append(("head_object", kwargs))
        return {"ContentLength": len(self.body)}

    def get_object(self, **kwargs):
        self.calls.append(("get_object", kwargs))
        first, last = kwargs["Range"][len("bytes="):].split("-")
        return {"Body": io.BytesIO(self.body[int(first):int(last) + 1])}


@pytest.mark.unit
class TestSwitchIsOff:
    @pytest.mark.parametrize("value", ["false", "False", " FALSE ", False])
    def test_a_false_setting_is_off(self, container_main, value):
        assert container_main.switch_is_off(value) is True

    @pytest.mark.parametrize("value", [None, "true", "True", True, "", "0", "off"])
    def test_anything_else_is_not(self, container_main, value):
        assert container_main.switch_is_off(value) is False


@pytest.mark.unit
class TestPlainCapture:
    @pytest.mark.parametrize("filename", ["walk.mov", "scans/Walk.MP4"])
    def test_a_video_is_a_plain_capture(self, container_main, filename):
        assert container_main.is_plain_capture(filename) is True

    def test_an_archive_of_images_is_a_plain_capture(self, container_main):
        names = ["images/", "images/0001.JPG", "images/0002.png", "__MACOSX/images/._0001.JPG",
                 ".DS_Store", "images/Thumbs.db", "clip.mp4"]
        assert container_main.is_plain_capture("capture.zip", names) is True

    @pytest.mark.parametrize("extra", ["sparse/0/cameras.bin", "model.tar.gz", "transforms.json",
                                       "notes.txt"])
    def test_an_archive_with_any_other_file_is_not(self, container_main, extra):
        assert container_main.is_plain_capture("capture.zip", ["images/0001.jpg", extra]) is False

    def test_an_archive_whose_listing_was_not_read_is_not(self, container_main):
        assert container_main.is_plain_capture("capture.zip", None) is False

    def test_an_archive_with_no_capture_file_is_not(self, container_main):
        assert container_main.is_plain_capture("capture.zip", ["images/", ".DS_Store"]) is False

    def test_another_file_type_is_not(self, container_main):
        assert container_main.is_plain_capture("model.tar.gz") is False


@pytest.mark.unit
class TestBothStepsOffCause:
    def test_both_off_on_a_plain_capture_is_refused(self, container_main):
        cause = container_main.both_steps_off_cause("False", "False", "capture.zip", ["a.jpg", "b.jpg"])

        assert "RUN_RECON" in cause and "RUN_TRAIN" in cause
        assert "nothing to export" in cause
        assert len(cause) <= container_main.FAILURE_CAUSE_MAX_LENGTH

    @pytest.mark.parametrize("recon,train", [("True", "True"), ("False", "True"), ("True", "False"),
                                             (None, "False"), ("False", None), (None, None)])
    def test_a_run_with_either_step_on_is_not(self, container_main, recon, train):
        assert container_main.both_steps_off_cause(recon, train, "capture.zip", ["a.jpg"]) is None

    def test_both_off_on_an_input_with_an_archive_to_export_from_is_not(self, container_main):
        assert container_main.both_steps_off_cause(
            "false", "false", "run.zip", ["images/a.jpg", "model.tar.gz"]) is None

    def test_both_off_on_an_unread_listing_is_not(self, container_main):
        assert container_main.both_steps_off_cause("false", "false", "run.zip", None) is None


@pytest.mark.unit
class TestInputArchiveNames:
    def test_the_listing_is_read_by_range_requests_at_the_launch_version(self, container_main):
        names = ["images/"] + [f"images/{i:04d}.jpg" for i in range(300)]
        s3 = _RangeS3(_zip_bytes(names))

        listed = container_main.input_archive_names("bucket", "a1/capture.zip", "v7", s3_client=s3)

        assert listed == names
        assert all(kwargs["VersionId"] == "v7" and kwargs["Key"] == "a1/capture.zip"
                   for _, kwargs in s3.calls)
        assert sum(1 for name, _ in s3.calls if name == "get_object") <= 3

    def test_no_version_sends_no_version_id(self, container_main):
        s3 = _RangeS3(_zip_bytes(["a.jpg"]))

        assert container_main.input_archive_names("bucket", "capture.zip", "", s3_client=s3) == ["a.jpg"]
        assert all("VersionId" not in kwargs for _, kwargs in s3.calls)

    def test_an_input_that_is_not_a_zip_is_not_read(self, container_main):
        s3 = _RangeS3(b"")

        assert container_main.input_archive_names("bucket", "walk.mov", "", s3_client=s3) is None
        assert s3.calls == []

    def test_an_unreadable_archive_gives_no_listing(self, container_main):
        s3 = _RangeS3(b"this is not a zip archive" * 10)

        assert container_main.input_archive_names("bucket", "capture.zip", "", s3_client=s3) is None

    def test_a_failed_read_gives_no_listing(self, container_main):
        s3 = MagicMock()
        s3.head_object.side_effect = RuntimeError("AccessDenied")

        assert container_main.input_archive_names("bucket", "capture.zip", "", s3_client=s3) is None

    def test_the_requests_are_bounded(self, container_main, monkeypatch):
        monkeypatch.setattr(container_main, "ARCHIVE_LISTING_RANGE_BYTES", 8)
        monkeypatch.setattr(container_main, "ARCHIVE_LISTING_MAX_REQUESTS", 2)
        s3 = _RangeS3(_zip_bytes([f"images/{i:04d}.jpg" for i in range(50)]))

        assert container_main.input_archive_names("bucket", "capture.zip", "", s3_client=s3) is None
        assert sum(1 for name, _ in s3.calls if name == "get_object") == 2


def _definition(object_key):
    return json.dumps({
        "jobName": "job-1",
        "externalSfnTaskToken": "token-1",
        "stages": [{
            "inputFile": {"bucketName": "assets", "objectKey": object_key, "versionId": ""},
            "outputFiles": {"bucketName": "assets", "objectDir": "out/"},
        }],
    })


@pytest.mark.unit
class TestMainRefusesBeforeMainPyStarts:
    _EXPORTED = ("RUN_RECON", "RUN_TRAIN", "MODEL", "NUM_GAUSSIANS", "S3_INPUT", "FILENAME",
                 "VAMS_INPUT_PARAMETERS", "VAMS_INPUT_METADATA")

    def _run_main(self, container_main, monkeypatch, tmp_path, config, object_key, listing):
        (tmp_path / "config.json").write_text(json.dumps({"RUN_RECON": "", "RUN_TRAIN": "", "MODEL": ""}))
        monkeypatch.chdir(tmp_path)
        # Registered with monkeypatch first, so whatever main() exports is removed after the test.
        for key in self._EXPORTED + (container_main.BUCKET_REGIONS_ENV, container_main.INPUT_VERSION_ENV):
            monkeypatch.setenv(key, "")
            os.environ.pop(key)
        monkeypatch.setattr(container_main.sys, "argv", ["__main__.py", _definition(object_key)])
        monkeypatch.setattr(container_main, "resolve_asset_metadata", lambda metadata: {})
        monkeypatch.setattr(container_main, "input_archive_names",
                            listing if callable(listing) else lambda *args, **kwargs: listing)
        sfn = MagicMock()
        started = []

        def reached_main_py(*args, **kwargs):
            started.append(True)
            raise SystemExit(99)

        monkeypatch.setattr(container_main, "resolve_output_env", reached_main_py)
        # The entry module's manifest_io and vams_s3 are stand-ins shared by the module's tests, so they
        # are replaced whole for the call rather than attribute by attribute.
        manifest_io = MagicMock()
        manifest_io.fetch_metadata.return_value = {}
        manifest_io.fetch_input_configuration.return_value = config
        vams_s3 = MagicMock()
        vams_s3.input_version_missing_cause.return_value = ""
        boto3 = MagicMock()
        boto3.client.return_value = sfn
        monkeypatch.setattr(container_main, "manifest_io", manifest_io)
        monkeypatch.setattr(container_main, "vams_s3", vams_s3)
        monkeypatch.setattr(container_main, "boto3", boto3)
        with pytest.raises(SystemExit) as exit_info:
            container_main.main()
        return exit_info.value.code, sfn, started

    def test_both_off_on_a_capture_fails_at_once_with_the_reason(self, container_main, monkeypatch, tmp_path):
        code, sfn, started = self._run_main(
            container_main, monkeypatch, tmp_path, {"RUN_RECON": False, "RUN_TRAIN": False},
            "a1/capture.zip", ["images/0001.jpg", "images/0002.jpg"])

        assert code == 1
        assert started == []
        failure = sfn.send_task_failure.call_args.kwargs
        assert failure["taskToken"] == "token-1"
        assert "RUN_RECON and RUN_TRAIN are both off" in failure["cause"]

    def test_both_off_on_an_input_with_a_model_archive_goes_ahead(self, container_main, monkeypatch, tmp_path):
        code, sfn, started = self._run_main(
            container_main, monkeypatch, tmp_path, {"RUN_RECON": False, "RUN_TRAIN": False},
            "a1/run.zip", ["images/0001.jpg", "model.tar.gz"])

        assert code == 99
        assert started == [True]
        sfn.send_task_failure.assert_not_called()

    def test_the_defaults_read_no_listing_and_go_ahead(self, container_main, monkeypatch, tmp_path):
        def no_listing_expected(*args, **kwargs):
            raise AssertionError("the input archive is listed only when both steps are off")

        code, sfn, started = self._run_main(
            container_main, monkeypatch, tmp_path, {"RUN_RECON": True, "RUN_TRAIN": True},
            "a1/capture.zip", no_listing_expected)

        assert code == 99
        assert started == [True]
        sfn.send_task_failure.assert_not_called()
