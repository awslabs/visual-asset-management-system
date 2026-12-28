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
            # zipimport ignores the permissions Lambda uses after extraction.
            mode = archive.getinfo("lambda_function.py").external_attr >> 16
            self.assertEqual(mode & 0o777, 0o644)
            self.assertEqual(archive.read("lambda_function.py"),
                             PACKAGE.with_name("lambda_function.py").read_bytes())

    def test_current_task_copies_first_input_at_selected_version(self):
        manifest = {
            "schemaVersion": 1,
            "inputFiles": [
                {"bucket": "assets", "key": "models/a #1.obj", "relativePath": "/models/a #1.obj", "versionId": "v1"},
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
            "runs", "run/outputs/files/models/a #1.obj"
        )

    def test_folder_keeps_relative_path_and_excludes_nested_assets_and_generated_files(self):
        entry = {
            "bucket": "assets", "key": "a/scans/", "relativePath": "/scans/",
            "excludeLocations": ["a/scans/b/", "a/scans/other.obj"],
        }
        self.copy_folder(entry, ["", "b/", "b/hidden.obj", "other.obj", "other.obj/hidden",
                                 "other.obj.previewFile.png", "preview.previewFile.jpg",
                                 "sub/", "sub/keep.obj", "other.obj.bak", "bc/data"])
        self.assertEqual(
            [call.args[2] for call in self.client.copy.call_args_list],
            ["run/files/scans/sub/keep.obj", "run/files/scans/other.obj.bak", "run/files/scans/bc/data"],
        )

    def test_whole_asset_does_not_flatten_or_include_excluded_files(self):
        entry = {"bucket": "assets", "key": "a/", "relativePath": "/",
                 "excludeLocations": ["a/private/", "a/shared//"]}
        self.copy_folder(entry, ["private/excluded", "shared//excluded", "shared/item"])
        self.client.copy.assert_called_once_with(
            {"Bucket": "assets", "Key": "a/shared/item"}, "runs", "run/files/shared/item"
        )

    def copy_folder(self, entry, suffixes):
        self.bucket.objects.filter.return_value = [
            SimpleNamespace(key=entry["key"] + suffix) for suffix in suffixes
        ]
        manifest = {"inputFiles": [entry], "outputs": {"bucket": "runs", "files": "run/files/"}}
        self.client.get_object.return_value = {"Body": io.BytesIO(json.dumps(manifest).encode())}
        self.handler({"body": {"inputManifestS3Location": "s3://runs/run/manifest.json"}}, None)
        self.bucket.objects.filter.assert_called_once_with(Prefix=entry["key"])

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
