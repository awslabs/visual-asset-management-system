#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A .ply input that holds a mesh is refused before the Potree preview's state machine starts (#2230).

3D Basic Conversion writes a mesh as .ply, and the Potree preview accepted every .ply by extension:
the run went through both Batch jobs and ended in "PotreeConverter exited with code 123". openPipeline
now reads the PLY header from one ranged GET of the file's first bytes and refuses a file whose header
declares faces, with a message that says the file is a mesh. A point cloud (no face element, or
``element face 0``), a header that cannot be read and every other file type start the run as before."""

import importlib
import importlib.util
import io
import json
import os
import sys
import types
from unittest.mock import MagicMock

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

if "customLogging" not in sys.modules:
    _cl_pkg = types.ModuleType("customLogging")
    _cl_logger = types.ModuleType("customLogging.logger")
    _cl_logger.safeLogger = lambda **kw: MagicMock()
    _cl_pkg.logger = _cl_logger
    sys.modules["customLogging"] = _cl_pkg
    sys.modules["customLogging.logger"] = _cl_logger

for _k, _v in {
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_REGION": "us-east-1",
    "STATE_MACHINE_ARN": "arn:aws:states:us-east-1:111122223333:stateMachine:sm",
    "ALLOWED_INPUT_FILEEXTENSIONS": ".laz,.las,.e57,.ply",
}.items():
    os.environ.setdefault(_k, _v)

VERSION = "3HL4kqtJlcpXroDTDmJ.rmSpXd3dIbrHY"


def ply_header(faces=None, fmt="ascii 1.0", vertices=8, newline=b"\n", extra=()):
    """A PLY header, as bytes. ``faces`` None writes no face element."""
    lines = [b"ply", b"format " + fmt.encode(), b"comment written by a test",
             b"element vertex %d" % vertices,
             b"property float x", b"property float y", b"property float z"]
    lines.extend(extra)
    if faces is not None:
        lines += [b"element face %d" % faces, b"property list uchar int vertex_indices"]
    lines.append(b"end_header")
    return newline.join(lines) + newline


MESH = ply_header(faces=12) + b"0 0 0\n" * 8 + b"3 0 1 2\n" * 12
POINTS = ply_header() + b"0 0 0\n" * 8
BINARY_MESH = ply_header(faces=12, fmt="binary_little_endian 1.0") + bytes(range(256)) * 4


def _load_ply_header():
    if "plyHeader" in sys.modules:
        return importlib.reload(sys.modules["plyHeader"])
    return importlib.import_module("plyHeader")


def _load_open_pipeline():
    """This pipeline's openPipeline by path under a unique name (every pipeline ships one)."""
    path = os.path.join(_LAMBDA_DIR, "openPipeline.py")
    spec = importlib.util.spec_from_file_location("pcPotreeViewer_openPipeline_ply_mesh", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _open_event(file_key="xid1/model.ply", **extra):
    event = {
        "inputS3AssetFilePath": f"s3://asset-bkt/{file_key}",
        "outputS3AssetFilesPath": "s3://asset-bkt/xid1/",
        "outputS3AssetPreviewPath": "s3://asset-bkt/xid1/",
        "outputS3AssetMetadataPath": "s3://asset-bkt/xid1/",
        "inputOutputS3AssetAuxiliaryFilesPath": f"s3://aux-bkt/db1/{file_key}/preview/PotreeViewer",
    }
    event.update(extra)
    return event


def _s3_returning(content):
    client = MagicMock()
    client.get_object.side_effect = lambda **kwargs: {"Body": io.BytesIO(content)}
    return client


def _opened(content, event=None, s3_error=None):
    """Run openPipeline's handler on ``event`` with S3 returning ``content``; returns
    (result, sfn mock, s3 mock)."""
    mod = _load_open_pipeline()
    mod.sfn = MagicMock()
    mod.sfn.start_execution.return_value = {
        "executionArn": "arn:aws:states:us-east-1:111122223333:execution:sm:x",
        "startDate": __import__("datetime").datetime(2026, 12, 4),
    }
    mod.events_client = MagicMock()
    s3 = _s3_returning(content)
    if s3_error is not None:
        s3.get_object.side_effect = s3_error
    mod.s3_client_for_region = lambda region: s3
    result = mod.lambda_handler(event or _open_event(), None)
    return result, mod.sfn, s3


@pytest.mark.unit
class TestHeaderSniff:
    def test_a_face_element_with_faces_is_a_mesh(self):
        ply = _load_ply_header()
        assert ply.face_count_from_header(MESH) == 12
        assert ply.is_mesh(MESH) is True

    def test_no_face_element_is_a_point_cloud(self):
        ply = _load_ply_header()
        assert ply.face_count_from_header(POINTS) == 0
        assert ply.is_mesh(POINTS) is False

    def test_a_face_element_of_zero_is_a_point_cloud(self):
        assert _load_ply_header().is_mesh(ply_header(faces=0) + b"0 0 0\n") is False

    @pytest.mark.parametrize("fmt", ["binary_little_endian 1.0", "binary_big_endian 1.0"])
    def test_a_binary_body_does_not_matter(self, fmt):
        ply = _load_ply_header()
        body = bytes(range(256)) * 8  # holds newlines and the bytes of any word
        assert ply.is_mesh(ply_header(faces=3, fmt=fmt) + body) is True
        assert ply.is_mesh(ply_header(fmt=fmt) + body) is False

    def test_a_binary_body_that_spells_a_face_element_is_not_read(self):
        ply = _load_ply_header()
        assert ply.is_mesh(ply_header() + b"\nelement face 9\nend_header\n") is False

    def test_crlf_line_endings_are_read(self):
        assert _load_ply_header().is_mesh(ply_header(faces=2, newline=b"\r\n")) is True

    def test_a_comment_that_names_a_face_element_is_not_one(self):
        ply = _load_ply_header()
        header = ply_header(extra=(b"comment element face 12", b"obj_info element face 12"))
        assert ply.is_mesh(header) is False

    def test_another_element_is_not_a_face_element(self):
        header = ply_header(extra=(b"element edge 4", b"property int vertex1", b"property int vertex2"))
        assert _load_ply_header().is_mesh(header) is False

    @pytest.mark.parametrize("prefix", [
        b"",
        b"LASF" + bytes(200),
        b"plyformat ascii 1.0\nend_header\n",
        MESH[:MESH.index(b"end_header")],            # truncated before end_header
        MESH[:MESH.index(b"end_header") + 10],       # end_header without its line end
        ply_header().replace(b"end_header", b"element face many\nend_header"),
        ply_header().replace(b"end_header", b"element face\nend_header"),
        ply_header().replace(b"end_header", b"element face -3\nend_header"),
    ])
    def test_a_header_that_cannot_be_read_is_unknown(self, prefix):
        ply = _load_ply_header()
        assert ply.face_count_from_header(prefix) is None
        assert ply.is_mesh(prefix) is None

    def test_reads_one_bounded_range_of_the_launch_version(self):
        ply = _load_ply_header()
        client = _s3_returning(MESH)
        assert ply.read_is_mesh(client, "asset-bkt", "xid1/model.ply", VERSION) is True
        client.get_object.assert_called_once_with(
            Bucket="asset-bkt", Key="xid1/model.ply",
            Range=f"bytes=0-{ply.HEADER_READ_BYTES - 1}", VersionId=VERSION)
        assert ply.HEADER_READ_BYTES == 64 * 1024

    def test_no_version_reads_the_current_object(self):
        ply = _load_ply_header()
        client = _s3_returning(POINTS)
        assert ply.read_is_mesh(client, "asset-bkt", "xid1/scan.ply") is False
        assert "VersionId" not in client.get_object.call_args.kwargs

    def test_a_header_longer_than_the_read_is_unknown(self):
        ply = _load_ply_header()
        long_header = ply_header(
            faces=5, extra=tuple(b"comment " + b"x" * 70 for _ in range(1000)))
        assert len(long_header) > ply.HEADER_READ_BYTES
        client = MagicMock()
        client.get_object.side_effect = lambda **kwargs: {
            "Body": io.BytesIO(long_header[:ply.HEADER_READ_BYTES])}
        assert ply.read_is_mesh(client, "asset-bkt", "xid1/model.ply") is None

    def test_a_failed_read_is_unknown_not_an_error(self):
        ply = _load_ply_header()
        client = MagicMock()
        client.get_object.side_effect = Exception("AccessDenied")
        assert ply.read_is_mesh(client, "asset-bkt", "xid1/model.ply") is None


@pytest.mark.unit
class TestOpenPipelineRefusesAMesh:
    @pytest.mark.parametrize("file_key", ["xid1/model.ply", "xid1/MODEL.PLY", "xid1/sub/a b.ply"])
    @pytest.mark.parametrize("content", [MESH, BINARY_MESH])
    def test_a_mesh_ply_is_refused_before_the_state_machine_starts(self, file_key, content):
        """Fails without the check: every .ply started the state machine."""
        result, sfn, _ = _opened(content, _open_event(file_key, sfnExternalTaskToken="tok"))

        assert result["statusCode"] == 400
        assert "mesh" in result["body"]["message"]
        assert "point cloud" in result["body"]["message"]
        sfn.start_execution.assert_not_called()
        sfn.send_task_failure.assert_called_once()
        failure = sfn.send_task_failure.call_args.kwargs
        assert failure["taskToken"] == "tok"
        assert "mesh" in failure["error"]
        assert len(failure["error"]) <= 256

    def test_the_refusal_names_no_bucket_or_key(self):
        result, sfn, _ = _opened(MESH, _open_event(sfnExternalTaskToken="tok"))
        text = result["body"]["message"] + sfn.send_task_failure.call_args.kwargs["error"]
        assert "asset-bkt" not in text and "xid1" not in text and "model.ply" not in text

    def test_a_mesh_without_a_task_token_is_refused_without_a_callback(self):
        result, sfn, _ = _opened(MESH)
        assert result["statusCode"] == 400
        sfn.start_execution.assert_not_called()
        sfn.send_task_failure.assert_not_called()

    def test_the_header_is_read_at_the_launch_version_in_the_input_region(self):
        mod = _load_open_pipeline()
        mod.sfn = MagicMock()
        mod.events_client = MagicMock()
        s3 = _s3_returning(MESH)
        regions = []
        mod.s3_client_for_region = lambda region: regions.append(region) or s3
        mod.lambda_handler(
            _open_event(inputVersionId=VERSION, inputBucketRegion="eu-west-1"), None)

        assert regions == ["eu-west-1"]
        assert s3.get_object.call_args.kwargs["VersionId"] == VERSION
        assert s3.get_object.call_args.kwargs["Key"] == "xid1/model.ply"


@pytest.mark.unit
class TestOpenPipelineStartsEverythingElse:
    @pytest.mark.parametrize("content", [
        POINTS,
        ply_header(faces=0) + b"0 0 0\n" * 8,
        MESH[:40],                    # truncated header
        b"not a ply file at all",
        b"",
    ])
    def test_a_ply_that_is_not_a_known_mesh_starts_as_before(self, content):
        result, sfn, _ = _opened(content, _open_event(sfnExternalTaskToken="tok"))

        assert result["statusCode"] == 200
        sfn.start_execution.assert_called_once()
        sfn.send_task_failure.assert_not_called()
        sfn_input = json.loads(sfn.start_execution.call_args.kwargs["input"])
        assert sfn_input["inputS3AssetFilePath"] == "s3://asset-bkt/xid1/model.ply"

    def test_a_failed_header_read_starts_the_run(self):
        result, sfn, _ = _opened(b"", s3_error=Exception("AccessDenied"))
        assert result["statusCode"] == 200
        sfn.start_execution.assert_called_once()

    def test_the_state_machine_input_carries_no_new_field(self):
        """An in-flight definition and constructPipeline read the same input as before."""
        _, sfn, _ = _opened(POINTS)
        sfn_input = json.loads(sfn.start_execution.call_args.kwargs["input"])
        assert sorted(sfn_input) == sorted([
            "jobName", "inputS3AssetFilePath", "outputS3AssetFilesPath", "outputS3AssetPreviewPath",
            "outputS3AssetMetadataPath", "inputOutputS3AssetAuxiliaryFilesPath",
            "inputMetadataS3Location", "inputConfigurationS3Location", "inputBucketRegion",
            "outputBucketRegion", "inputVersionId", "externalSfnTaskToken"])

    @pytest.mark.parametrize("file_key", ["xid1/scan.e57", "xid1/scan.las", "xid1/scan.laz"])
    def test_another_file_type_never_gets_the_ply_read(self, file_key):
        mod = _load_open_pipeline()
        assert mod.input_ply_is_mesh(f"s3://asset-bkt/{file_key}") is None

    def test_an_e57_whose_bytes_spell_a_mesh_ply_starts(self):
        result, sfn, _ = _opened(MESH, _open_event("xid1/scan.e57"))
        assert result["statusCode"] == 200
        sfn.start_execution.assert_called_once()
