#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The step manifest these suites' runs read, for the settings that read files of the run's asset by their
path in it (``stageAssetPaths``, ``checkpointPath``, ``customEnvironmentPath``, checkpoint discovery).

openPipeline reads the stored locations of the assets nested in the run's asset from the manifest and refuses
those settings when it does not list them. A suite whose subject is something else serves this manifest, which
lists the run's asset with nothing nested in it, so those settings behave as they do for such an asset. The
nested-asset rules themselves are covered by ``test_isaaclab_stage_nested_assets.py``."""

import io
import json

MANIFEST_URI = "s3://run-bucket/pipelines/workflowExecutionInputs/E1/pipeline1/manifest.json"
ASSET_BUCKET = "asset-bucket"
ROOTS = ("xid130a6/", "asset1/")


def manifest(nested_records=None):
    """A manifest naming each of ROOTS as an input asset root, with ``nested_records`` as its
    ``assetNestedLocations`` (none nested by default), for a run configured by the pipeline's saved template
    (``customTemplateOverrideUsed`` false)."""
    return {"inputFiles": [{"bucket": ASSET_BUCKET, "key": root + "input.usd", "assetRootBucket": ASSET_BUCKET,
                            "assetRootS3Key": root} for root in ROOTS],
            "assetNestedLocations": list(nested_records or []),
            "customTemplateOverrideUsed": False}


def serving_manifest(s3, document=None):
    """``s3`` (a MagicMock client) answering ``get_object`` for MANIFEST_URI with ``document`` (``manifest()``
    by default) and every other key as it did before."""
    body = json.dumps(manifest() if document is None else document).encode("utf-8")
    effect, value = s3.get_object.side_effect, s3.get_object.return_value

    def get_object(Bucket, Key, **kwargs):
        if f"s3://{Bucket}/{Key}" == MANIFEST_URI:
            return {"Body": io.BytesIO(body)}
        if isinstance(effect, BaseException) or (isinstance(effect, type) and issubclass(effect, BaseException)):
            raise effect
        if callable(effect):
            return effect(Bucket=Bucket, Key=Key, **kwargs)
        return value

    s3.get_object.side_effect = get_object
    return s3
