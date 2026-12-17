#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Byte parity of the files this pipeline vendors from the backend."""

import hashlib
import os

import pytest

from sysdata_catalog_harness import LAMBDA_DIR, REPO_ROOT

pytestmark = pytest.mark.unit

CANONICAL_DIR = os.path.join(REPO_ROOT, "backend", "backend", "handlers", "addon", "assetDataCatalog")


def _md5(path):
    with open(path, "rb") as handle:
        return hashlib.md5(handle.read(), usedforsecurity=False).hexdigest()  # nosec B324 - a parity digest


def test_glue_types_copy_is_byte_identical():
    canonical = os.path.join(CANONICAL_DIR, "dataCatalogGlueTypes.py")
    copy = os.path.join(LAMBDA_DIR, "dataCatalogGlueTypes.py")
    assert os.path.isfile(canonical) and os.path.isfile(copy)
    assert _md5(canonical) == _md5(copy)


def test_preflight_copy_is_byte_identical():
    canonical = os.path.join(CANONICAL_DIR, "dataCatalogPreflight.py")
    copy = os.path.join(LAMBDA_DIR, "dataCatalogPreflight.py")
    assert os.path.isfile(canonical) and os.path.isfile(copy)
    assert _md5(canonical) == _md5(copy)


# Each vendored file and the source it is a byte copy of. The sources are read at the repository's current commit:
# a copy taken from an older commit fails here (and, for manifestHelper, in the repository-wide identity test).
GENAI_LAMBDA = os.path.join(REPO_ROOT, "backendPipelines", "system", "genAiMetadata", "lambda")
VENDORED = {
    "manifestHelper.py": os.path.join(REPO_ROOT, "backendPipelines", "preview", "3dThumbnail", "lambda",
                                      "manifestHelper.py"),
    os.path.join("customLogging", "logger.py"): os.path.join(GENAI_LAMBDA, "customLogging", "logger.py"),
    os.path.join("customLogging", "__init__.py"): os.path.join(GENAI_LAMBDA, "customLogging", "__init__.py"),
    "executionLogKeys.py": os.path.join(GENAI_LAMBDA, "executionLogKeys.py"),
    "dataCatalogKeys.py": os.path.join(CANONICAL_DIR, "dataCatalogKeys.py"),
    "workflowProvenance.py": os.path.join(REPO_ROOT, "backend", "backend", "common", "workflows",
                                          "workflowProvenance.py"),
    "__init__.py": os.path.join(GENAI_LAMBDA, "__init__.py"),
    # The CodeBuild image wait handler (catalog.useCodeBuild), the CAD STEP agent pipeline's.
    "catalogImageBuildWait.py": os.path.join(REPO_ROOT, "backendPipelines", "genAi", "cadStepAgent", "lambda",
                                             "imageBuildCustomResource.py"),
}


@pytest.mark.parametrize("name", sorted(VENDORED))
def test_vendored_copy_is_byte_identical(name):
    source, copy = VENDORED[name], os.path.join(LAMBDA_DIR, name)
    assert os.path.isfile(source) and os.path.isfile(copy), name
    assert _md5(source) == _md5(copy)


# Every module the pipeline's Lambdas import by bare name, each present beside the handlers. A module missing from
# the directory fails the image at its first import, so the list is explicit rather than discovered.
_COPY_MANIFEST = (
    "catalogClients.py", "catalogConstants.py", "catalogInference.py", "catalogLayout.py", "catalogResolve.py",
    "catalogSchema.py", "dataCatalogGlueTypes.py", "dataCatalogKeys.py", "dataCatalogPreflight.py",
    "executionLogKeys.py", "folderExclusivity.py", "manifestHelper.py", "openPipeline.py", "pipelineEnd.py",
    "schemaEvolution.py", "vamsExecuteAssetDataCatalogPipeline.py", "workflowProvenance.py",
    "s3MetadataEncoding.py", "catalogWrites.py", "catalogClaims.py", "catalogExtract.py", "catalogMessages.py", "claimAndRoute.py",
    "extractFile.py", "fargateExtract.py", "collectFargateResult.py", "commitLease.py", "mapResults.py",
    "compaction.py", "fileIndex.py", "appendTables.py", "catalogCommit.py", "catalogFailures.py",
    os.path.join("customLogging", "logger.py"), os.path.join("schema", "catalog-schema-v1.json"),
    os.path.join("schema", "catalog-template-v1.json"),
)


def test_the_lambda_directory_carries_the_copy_manifest():
    missing = [name for name in _COPY_MANIFEST if not os.path.isfile(os.path.join(LAMBDA_DIR, name))]
    assert missing == []
