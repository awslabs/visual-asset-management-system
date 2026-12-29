#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Fakes for the native CAD worker tests: an in-memory Amazon S3, the module of ``lambda.py`` bound to it,
a request and manifest builder, and a converter runner that writes what the real converter writes."""

import importlib.util
import io
import json
import os
import shutil
import sys
from unittest.mock import MagicMock, patch

_HERE = os.path.dirname(os.path.abspath(__file__))
_LAMBDA_DIR = os.path.dirname(_HERE)
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

ASSET_BUCKET = "assets-bucket"
ROOT = "assets/a1/"
OUTPUT_BUCKET = "assets-bucket"
OUTPUT_FILES = "pipelines/p/j/output/e1/"
RESULTS = "pipelines/p/j/results/e1/"


class FakeS3:
    """Just the calls ``lambda.py`` and ``native_cad.py`` make."""

    def __init__(self, objects=None):
        self.objects = {(b, k): v for (b, k), v in (objects or {}).items()}
        self.uploaded = {}
        self.puts = {}
        self.list_calls = []
        self.fail_download = set()

    def get_object(self, Bucket, Key, **kwargs):
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def head_object(self, Bucket, Key, **kwargs):
        body = self.objects[(Bucket, Key)]
        return {"ContentLength": len(body), "ETag": '"etag"'}

    def download_fileobj(self, bucket, key, handle, ExtraArgs=None):
        handle.write(self.objects[(bucket, key)])

    def download_file(self, bucket, key, path):
        if key in self.fail_download:
            raise RuntimeError("download refused")
        with open(path, "wb") as handle:
            handle.write(self.objects[(bucket, key)])

    def upload_file(self, path, bucket, key, ExtraArgs=None, Config=None, Callback=None):
        with open(path, "rb") as handle:
            self.uploaded[(bucket, key)] = handle.read()

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self.puts[(Bucket, Key)] = Body

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        outer = self

        class Paginator:
            def paginate(self, Bucket, Prefix=""):
                outer.list_calls.append((Bucket, Prefix))
                keys = sorted(k for (b, k) in outer.objects if b == Bucket and k.startswith(Prefix))
                yield {"Contents": [{"Key": k, "Size": len(outer.objects[(Bucket, k)])} for k in keys]}

        return Paginator()


def load_implementation(s3):
    """The module of lambda.py with its S3 clients replaced by ``s3`` and a quiet logger."""
    spec = importlib.util.spec_from_file_location("native_cad_test_impl", os.path.join(_LAMBDA_DIR, "lambda.py"))
    module = importlib.util.module_from_spec(spec)
    with patch("boto3.client", MagicMock()), patch("boto3.resource", MagicMock()):
        spec.loader.exec_module(module)
    module._s3_client_for_bucket = lambda bucket: s3
    module.s3_client = s3
    module.logger = MagicMock()
    # On a task the real one ends every other process of the user, the test runner included.
    module.reap_stray_processes = lambda: []
    return module


def manifest(input_relative="model.sldasm", nested=None, include_nested=True, root=ROOT, input_key=None,
             output_extension=None):
    document = {
        "inputFiles": [{
            "bucket": ASSET_BUCKET, "key": input_key or (ROOT + input_relative), "relativePath": input_relative,
            "assetRootS3Key": root, "assetRootBucket": ASSET_BUCKET, "versionId": "",
        }],
        "outputs": {"bucket": OUTPUT_BUCKET, "files": OUTPUT_FILES, "results": RESULTS},
    }
    if output_extension is not None:
        document["outputTarget"] = {"fileBaseExecutionPathExtension": output_extension}
    if include_nested:
        document["assetNestedLocations"] = (
            [] if nested is None else [{"bucket": ASSET_BUCKET, "assetRootS3Key": root, "locations": nested}])
    return document


def request(s3, input_relative="model.sldasm", configuration=None, nested=None, include_nested=True,
            input_content=b"cad-bytes", siblings=None, **manifest_options):
    """Populate ``s3`` with a manifest, an input configuration, the input and its siblings; return the
    request body ``native_cad.convert_native_cad`` takes."""
    input_key = manifest_options.pop("input_key", None) or (ROOT + input_relative)
    s3.objects[(ASSET_BUCKET, input_key)] = input_content
    for key, body in (siblings or {}).items():
        s3.objects[(ASSET_BUCKET, key)] = body
    s3.objects[("aux", "manifest.json")] = json.dumps(
        manifest(input_relative, nested, include_nested, input_key=input_key, **manifest_options)).encode()
    s3.objects[("aux", "config.json")] = json.dumps(configuration or {"outputType": ".usdc"}).encode()
    return {"inputManifestS3Location": "s3://aux/manifest.json", "inputConfigurationS3Location": "s3://aux/config.json",
            "workflowExecutionId": "w1", "pipelineExecutionId": "p1"}


def status_text(meshes=1, curves=0, triangles=10):
    return (f"[omni.converter.hoops_log]*status*Result:\n"
            f"[omni.converter.hoops_log]*status*  Total Meshes in USD = {meshes}\n"
            f"[omni.converter.hoops_log]*status*  Total Triangles in USD = {triangles}\n"
            f"[omni.converter.hoops_log]*status*  Total Curves in USD = {curves}\n")


class FakeRunner:
    """Stands in for ``native_cad.run_converter``: records its call, writes ``files`` (relative name ->
    bytes) next to the ``-o`` output path and returns a canned ``ConverterResult``."""

    def __init__(self, output=None, returncode=0, files=None, timed_out=False, signal_number=None,
                 write_output=True):
        import native_cad
        self.native_cad = native_cad
        self.output = status_text() if output is None else output
        self.returncode = returncode
        self.files = files
        self.timed_out = timed_out
        self.signal_number = signal_number
        self.write_output = write_output
        self.calls = []

    def __call__(self, argv, work_dir, timeout_seconds, environ, address_space_bytes, file_size_bytes, **kwargs):
        self.calls.append({"argv": list(argv), "work_dir": work_dir, "timeout": timeout_seconds,
                           "environ": dict(environ), "address_space": address_space_bytes,
                           "file_size": file_size_bytes, "staged": sorted(
                               os.path.relpath(os.path.join(root, name), os.path.join(work_dir, "input"))
                               for root, _, names in os.walk(os.path.join(work_dir, "input")) for name in names)})
        output_path = argv[argv.index("-o") + 1]
        directory = os.path.dirname(output_path)
        if self.write_output and self.returncode == 0:
            files = self.files if self.files is not None else {os.path.basename(output_path): b"usd-layer"}
            for name, body in files.items():
                path = os.path.join(directory, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(body)
        return self.native_cad.ConverterResult(self.returncode, self.output, self.timed_out, self.signal_number)
