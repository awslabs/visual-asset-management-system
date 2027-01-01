#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Shared loader for the system/assetDataCatalog lambda tests.

Every handler is loaded BY PATH under a name only this suite uses, with ``boto3.client`` and ``boto3.resource``
patched for the duration of the module body, so no real client is built and no other pipeline's same-named module
can answer for this one. A non-handler module is imported by name with ``LAMBDA_DIR`` first on ``sys.path``
(backendPipelines/CLAUDE.md, Test Conventions).
"""

import importlib
import importlib.util
import os
import sys
import types
from typing import Dict, Optional
from unittest import mock
from unittest.mock import MagicMock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
LAMBDA_DIR = os.path.dirname(TESTS_DIR)
PIPELINE_ROOT = os.path.dirname(LAMBDA_DIR)
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(PIPELINE_ROOT)))

# Modules of this pipeline that handlers import by bare name. Each is dropped from sys.modules before a load so
# the copy under LAMBDA_DIR answers, not a same-named module another pipeline's suite loaded.
_LOCAL_MODULES = ("catalogSchema", "catalogLayout", "dataCatalogGlueTypes", "dataCatalogKeys", "catalogInference",
                  "catalogResolve", "folderExclusivity", "schemaEvolution", "dataCatalogPreflight",
                  "catalogConstants", "catalogClients", "manifestHelper", "executionLogKeys", "workflowProvenance",
                  "catalogWrites", "catalogExtract", "catalogMessages", "commitLease", "mapResults", "compaction",
                  "fileIndex", "appendTables", "catalogCommit", "catalogState", "catalogPlan", "catalogOutcome",
                  "catalogClaims", "extractFile", "catalogFailures", "glueRegistration", "guardedCommit",
                  "delayedCleanup", "catalogReport", "outputsManifest", "executionStatus", "itemValidation",
                  "catalogRangeReader", "catalogTransforms")

DEFAULT_ENV: Dict[str, str] = {
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_REGION": "us-east-1",
}


def stub_custom_logging():
    """customLogging is a per-pipeline package with an identical logger in each; stubbed so the handlers import
    without aws_lambda_powertools."""
    if "customLogging" not in sys.modules:
        package = types.ModuleType("customLogging")
        logger = types.ModuleType("customLogging.logger")
        logger.safeLogger = lambda **kwargs: MagicMock()
        package.logger = logger
        sys.modules["customLogging"] = package
        sys.modules["customLogging.logger"] = logger


def _drop_local_modules():
    for name in _LOCAL_MODULES:
        sys.modules.pop(name, None)


def load_handler(stem: str, env: Optional[Dict[str, str]] = None) -> types.ModuleType:
    """This pipeline's ``<stem>.py`` executed fresh under a suite-private name. ``env`` holds only while the
    module body runs."""
    path = os.path.join(LAMBDA_DIR, f"{stem}.py")
    assert os.path.isfile(path), path
    stub_custom_logging()
    _drop_local_modules()
    overrides = dict(DEFAULT_ENV)
    overrides.update(env or {})
    sys.path.insert(0, LAMBDA_DIR)
    module_name = f"sysdata_catalog_{stem}_undertest"
    try:
        with mock.patch.dict(os.environ, overrides), \
                mock.patch("boto3.client", side_effect=lambda *a, **k: MagicMock()), \
                mock.patch("boto3.resource", side_effect=lambda *a, **k: MagicMock()):
            spec = importlib.util.spec_from_file_location(module_name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
    finally:
        sys.path.remove(LAMBDA_DIR)
    loaded = os.path.normcase(os.path.normpath(os.path.abspath(module.__file__)))
    assert loaded == os.path.normcase(os.path.normpath(path)), f"module shadow: loaded {module.__file__}"
    return module


def load_local(name: str) -> types.ModuleType:
    """A non-handler module of this pipeline under its real name, resolved from LAMBDA_DIR."""
    stub_custom_logging()
    _drop_local_modules()
    sys.path.insert(0, LAMBDA_DIR)
    try:
        module = importlib.import_module(name)
    finally:
        sys.path.remove(LAMBDA_DIR)
    expected_dir = os.path.normcase(os.path.normpath(LAMBDA_DIR))
    assert os.path.normcase(os.path.normpath(module.__file__)).startswith(expected_dir), module.__file__
    return module
