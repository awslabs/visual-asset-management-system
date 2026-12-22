#  Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import importlib.util
import io
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
from zipimport import zipimporter

PACKAGE = (
    Path(__file__).resolve().parents[2]
    / "infra/lib/artefacts/sample_lambda_pipeline/lambda_pipeline_deployment_package.zip"
)


class SamplePipelineTest(unittest.TestCase):
    def setUp(self):
        # Exercise the handler that new functions actually receive.
        with patch("boto3.client") as client, patch("boto3.resource") as resource:
            spec = zipimporter(str(PACKAGE)).find_spec("lambda_function")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        self.handler = module.lambda_handler
        self.client = client.return_value
        self.bucket = resource.return_value.Bucket.return_value

    def test_package_matches_source(self):
        with ZipFile(PACKAGE) as archive:
            self.assertEqual(archive.read("lambda_function.py"),
                             PACKAGE.with_name("lambda_function.py").read_bytes())

    def test_current_task_copies_first_input_at_selected_version(self):
        manifest = {
            "schemaVersion": 1,
            "inputFiles": [
                {"bucket": "assets", "key": "models/a #1.obj", "versionId": "v1"},
                {"bucket": "assets", "key": "models/b.obj"},
            ],
            "outputs": {"bucket": "runs", "files": "run/outputs/files/"},
        }
        self.client.get_object.return_value = {"Body": io.BytesIO(json.dumps(manifest).encode())}
        body = {"inputManifestS3Location": "s3://runs/run/manifest.json"}
        result = self.handler({"body": json.dumps(body)}, None)
        self.assertEqual(result["statusCode"], 200)
        self.client.get_object.assert_called_once_with(Bucket="runs", Key="run/manifest.json")
        self.client.copy.assert_called_once_with(
            {"Bucket": "assets", "Key": "models/a #1.obj", "VersionId": "v1"},
            "runs", "run/outputs/files/a #1.obj"
        )

    def test_empty_manifest_does_not_fall_back_to_inline_paths(self):
        self.client.get_object.return_value = {"Body": io.BytesIO(b'{"inputFiles": []}')}
        body = {"inputManifestS3Location": "s3://runs/run/manifest.json",
                "inputS3AssetFilePath": "s3://assets/old", "outputS3AssetFilesPath": "s3://runs/old/"}
        with self.assertRaisesRegex(ValueError, "inputFiles"):
            self.handler({"body": body}, None)
        self.client.copy.assert_not_called()

    def test_legacy_folder_keeps_relative_paths(self):
        self.bucket.objects.filter.return_value = [SimpleNamespace(key="dir/sub/a.obj")]
        body = {"inputS3AssetFilePath": "s3://assets/dir/", "outputS3AssetFilesPath": "s3://runs/out/"}
        self.handler({"body": body}, None)
        self.client.get_object.assert_not_called()
        self.client.copy.assert_called_once_with(
            {"Bucket": "assets", "Key": "dir/sub/a.obj"}, "runs", "out/sub/a.obj"
        )
