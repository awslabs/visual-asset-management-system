"""
Pytest configuration file for VAMS backend tests.

This file contains fixtures and configuration for pytest tests.
"""

import boto3
import json
import os
import sys
import pytest
from datetime import datetime
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

from moto import mock_aws

# Set AWS region and core table env vars BEFORE any handler module is imported below.
# Several handlers create boto3 clients at module load time; without a region this
# fails collection with botocore.exceptions.NoRegionError. The fuller env var set is
# (re)applied further down, but it must exist before the handler imports at the bottom
# of this file run.
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("REGION", "us-east-1")

# Mock the customLogging.logger.safeLogger function.
#
# The real safeLogger() returns an AWS Lambda Powertools `Logger`, so this stand-in has to accept
# everything that object accepts or a handler that logs perfectly reasonably blows up inside a test.
# Two ways that bit before:
#
#   * `debug` and `warn` were missing. The backend calls `logger.debug` 22 times and `logger.warn` 3
#     times, so 25 call sites raised AttributeError as soon as a test reached one. The failure was
#     order-dependent and therefore baffling: `handlers/authz/__init__.py:111` logs at debug level only
#     on the "reuse cached enforcer" branch, and the enforcer cache is module-level global state — cold
#     when the authz tests run alone (branch never taken, suite green) and warm in a full run once any
#     earlier test has built an enforcer (branch taken, 27 failures in files that had not changed).
#   * The methods took exactly `(self, message)`. Powertools is routinely called as
#     `logger.info(msg, extra={...})`, which a single-positional signature rejects.
#
# So: every level the real Logger exposes, each accepting arbitrary args. A mock that is narrower than
# the thing it replaces turns ordinary logging into a test failure at a distance from its cause.
class MockSafeLogger:
    def __init__(self, service=None, service_name=None, **kwargs):
        self.service = service_name if service_name is not None else service

    def debug(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    # Powertools keeps the deprecated alias; the backend still uses it in three places.
    def warn(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass

    def critical(self, *args, **kwargs):
        pass

    def exception(self, *args, **kwargs):
        pass

    def append_keys(self, **kwargs):
        pass

    def remove_keys(self, keys=None):
        pass

    def set_correlation_id(self, value=None):
        pass

# Create a mock safeLogger function that returns a MockSafeLogger instance
# Takes `child` like the real safeLogger, so a module that builds a child logger loads under the mock.
def mock_safe_logger(service=None, service_name=None, child=False):
    return MockSafeLogger(service, service_name)

# Create mock modules
sys.modules['handlers'] = MagicMock()
sys.modules['handlers.auth'] = MagicMock()
sys.modules['handlers.auth'].request_to_claims = lambda event: {"tokens": ["test_token"]}
# The authMethod values handlers compare a caller's claims with; tests/handlers/auth/
# test_request_to_claims_authMethod.py pins the real module's values to these.
sys.modules['handlers.auth'].AUTH_METHOD_JWT = "jwt"
sys.modules['handlers.auth'].AUTH_METHOD_API_KEY = "apiKey"  # pragma: allowlist secret - test fixture, a placeholder or field name, not a credential
# The claims key request_to_claims sets when the custom claims check raised (pinned to the real
# module's value in tests/handlers/auth/test_init.py).
sys.modules['handlers.auth'].CLAIMS_CHECK_FAILED = "claimsCheckFailed"
# `handlers.auth` is a stand-in, so `import handlers.auth.routes` would find no module: this entry loads the
# real routes.py by path on its first attribute read. (The probe-marked denial batch that the audit search and
# the bucket answers use is common/denialAuditBatch.py, loaded below.)
import importlib.util as _routes_importlib_util
import types as _routes_types

_REAL_AUTH_ROUTES_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), 'backend', 'handlers', 'auth', 'routes.py')
_real_auth_routes = {}


def _auth_routes_attribute(name):
    if name.startswith('__'):
        raise AttributeError(name)
    module = _real_auth_routes.get('module')
    if module is None:
        spec = _routes_importlib_util.spec_from_file_location(
            '_vams_tests_real_handlers_auth_routes', _REAL_AUTH_ROUTES_PATH)
        module = _routes_importlib_util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _real_auth_routes['module'] = module
    return getattr(module, name)


_auth_routes_stand_in = _routes_types.ModuleType('handlers.auth.routes')
_auth_routes_stand_in.__getattr__ = _auth_routes_attribute
sys.modules['handlers.auth.routes'] = _auth_routes_stand_in
sys.modules['handlers.authz'] = MagicMock()
sys.modules['handlers.authz'].CasbinEnforcer = MagicMock()
sys.modules['common'] = MagicMock()
# common.validators is registered as the REAL module further below (after
# common.s3PathPatterns, which it imports). A bare MagicMock here would resolve
# its pattern constants (e.g. bucket_existing_key_pattern) to MagicMocks, which
# pydantic v1 then passes to re.compile(regex=...) at model-class-definition time,
# crashing collection of any test that imports models.assetsV3.
sys.modules['common.dynamodb'] = MagicMock()


def _mock_get_asset_object_from_id(database_id=None, asset_id=None, include_archived=False):
    """Stand-in for common.dynamodb.get_asset_object_from_id.

    Mirrors the real signature ``(database_id, asset_id, include_archived)``: an asset is read by
    its database and asset id together. The real function returns None when the database holds
    no such asset, so a test covering that path patches this to return None.
    """
    return {"databaseId": database_id, "assetId": asset_id, "object__type": "asset"}


sys.modules['common.dynamodb'].get_asset_object_from_id = _mock_get_asset_object_from_id
sys.modules['common.constants'] = MagicMock()
# The reserved system identity is compared and written by value, and common.validators reads it when
# it loads below; a mock attribute would never equal a user id. Pinned to the real constant's value
# (tests/handlers/auth/test_systemIdentity_reserved.py asserts they match).
sys.modules['common.constants'].SYSTEM_USER_ID = "SYSTEM_USER"
sys.modules['common.constants'].STANDARD_JSON_RESPONSE = {
    "statusCode": 200,
    "headers": {
        "Content-Type": "application/json",
        'Cache-Control': 'no-cache, no-store',
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type,Authorization"
    },
    "body": ""
}
# s3MetadataKeys is pure constants (no AWS deps), so load the REAL module by path
# rather than a MagicMock. A bare MagicMock for `common` cannot resolve the
# `from common.s3MetadataKeys import ...` submodule import at collection time.
import importlib.util as _s3mk_importlib_util
_s3mk_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.s3MetadataKeys',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 's3MetadataKeys.py')
)
_s3mk_module = _s3mk_importlib_util.module_from_spec(_s3mk_spec)
_s3mk_spec.loader.exec_module(_s3mk_module)
sys.modules['common.s3MetadataKeys'] = _s3mk_module
# s3PathPatterns is pure constants (no AWS deps), so load the REAL module by path
# rather than a MagicMock (same approach as s3MetadataKeys above).
_s3pp_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.s3PathPatterns',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 's3PathPatterns.py')
)
_s3pp_module = _s3mk_importlib_util.module_from_spec(_s3pp_spec)
_s3pp_spec.loader.exec_module(_s3pp_module)
sys.modules['common.s3PathPatterns'] = _s3pp_module
# assetLocations holds the location-key rules (they import common.s3PathPatterns, registered above)
# and the location-index reads. It builds no client at import (index reads take the caller's table
# handle; the readiness check builds its SSM client on first use), so load the REAL module by path.
# It must come before downloadEligibility below, which imports it.
_alc_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.assetLocations',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'assetLocations.py')
)
_alc_module = _s3mk_importlib_util.module_from_spec(_alc_spec)
_alc_spec.loader.exec_module(_alc_module)
sys.modules['common.assetLocations'] = _alc_module
sys.modules['common'].assetLocations = _alc_module
# bucketRegistrations is pure (the retired and duplicate rules of a bucket registration row), so load
# the REAL module by path, after assetLocations (whose prefix normalizer it uses) and before
# fileAttribution and the workflow helpers, which import it.
_brg_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.bucketRegistrations',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'bucketRegistrations.py')
)
_brg_module = _s3mk_importlib_util.module_from_spec(_brg_spec)
_brg_spec.loader.exec_module(_brg_module)
sys.modules['common.bucketRegistrations'] = _brg_module
sys.modules['common'].bucketRegistrations = _brg_module
# fileAttribution decides which asset an S3 object belongs to from the record's binding, the location
# index and, before the index is ready, the stamp and the first folder. It builds no client (callers pass
# their table handles), so load the REAL module by path, after assetLocations, which it imports.
_fat_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.fileAttribution',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'fileAttribution.py')
)
_fat_module = _s3mk_importlib_util.module_from_spec(_fat_spec)
_fat_spec.loader.exec_module(_fat_module)
sys.modules['common.fileAttribution'] = _fat_module
sys.modules['common'].fileAttribution = _fat_module
# auxBaseCollisions refuses a location whose auxiliary base overlaps that of an asset of the same database in
# another bucket. It builds no client (callers pass their table handles), so load the REAL module by path,
# after assetLocations, which it imports.
_abc_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.auxBaseCollisions',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'auxBaseCollisions.py')
)
_abc_module = _s3mk_importlib_util.module_from_spec(_abc_spec)
_abc_spec.loader.exec_module(_abc_module)
sys.modules['common.auxBaseCollisions'] = _abc_module
sys.modules['common'].auxBaseCollisions = _abc_module
# storageAccessDenied is the one answer for a bucket or AWS KMS key grant S3 refuses; it builds no client and
# imports only bucketOwnerMismatch (also pure) and models.common, so load both REAL modules by path.
for _name in ('bucketOwnerMismatch', 'storageAccessDenied'):
    _sad_spec = _s3mk_importlib_util.spec_from_file_location(
        'common.' + _name,
        os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', _name + '.py')
    )
    _sad_module = _s3mk_importlib_util.module_from_spec(_sad_spec)
    sys.modules['common.' + _name] = _sad_module
    _sad_spec.loader.exec_module(_sad_module)
    setattr(sys.modules['common'], _name, _sad_module)
# assetLocationConversion reads a v2.6 to v2.7 move's record from the asset row and deletes the old versions
# it left through the S3 client its caller passes; it builds no client, so load the REAL module by path,
# after assetLocations and s3MetadataKeys, which it imports.
_alcv_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.assetLocationConversion',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'assetLocationConversion.py')
)
_alcv_module = _s3mk_importlib_util.module_from_spec(_alcv_spec)
_alcv_spec.loader.exec_module(_alcv_module)
sys.modules['common.assetLocationConversion'] = _alcv_module
sys.modules['common'].assetLocationConversion = _alcv_module
# catalogPaths composes the key of an asset's catalog folder and the asset-relative path of an object key from
# the asset's row and its registration (pure; it imports common.assetLocations and common.fileAttribution,
# registered above), so load the REAL module by path. test_catalog_layout_root_agreement.py imports
# it at module level, before the autouse fixture of backend/conftest.py runs.
_cpt_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.catalogPaths',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'catalogPaths.py')
)
_cpt_module = _s3mk_importlib_util.module_from_spec(_cpt_spec)
_cpt_spec.loader.exec_module(_cpt_module)
sys.modules['common.catalogPaths'] = _cpt_module
sys.modules['common'].catalogPaths = _cpt_module
# vamsObjectTags writes the two VAMS object tags through the S3 client its caller passes and builds no
# client of its own, so load the REAL module by path.
_vot_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.vamsObjectTags',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'vamsObjectTags.py')
)
_vot_module = _s3mk_importlib_util.module_from_spec(_vot_spec)
_vot_spec.loader.exec_module(_vot_module)
sys.modules['common.vamsObjectTags'] = _vot_module
sys.modules['common'].vamsObjectTags = _vot_module
# validators is pure (re + json + common.s3PathPatterns, registered above; no AWS
# deps), so load the REAL module by path. Its regex pattern CONSTANTS must be real
# strings: models (e.g. assetsV3) pass them to pydantic v1 Field(regex=...), which
# re.compile()s them at class-definition time -- a MagicMock there crashes collection.
# The validate() dispatcher is the REAL one: handlers bind it at import, so replacing it with a
# permissive stub made every handler test fail open — a handler that skipped or mis-declared an
# input check still passed. Tests that need validation bypassed should patch it locally.
_validators_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.validators',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'validators.py')
)
_validators_module = _s3mk_importlib_util.module_from_spec(_validators_spec)
_validators_spec.loader.exec_module(_validators_module)
sys.modules['common.validators'] = _validators_module
# `common` is a MagicMock package, so bind the real submodule as an attribute too so
# `from common import validators` resolves the real module rather than a mock attribute.
sys.modules['common'].validators = _validators_module
# timestamps is the pure current-time helper (stdlib only), so load the REAL module by path and
# bind it on the MagicMock package, so `from common.timestamps import utc_now` resolves real code.
_ts_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.timestamps',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'timestamps.py')
)
_ts_module = _s3mk_importlib_util.module_from_spec(_ts_spec)
_ts_spec.loader.exec_module(_ts_module)
sys.modules['common.timestamps'] = _ts_module
sys.modules['common'].timestamps = _ts_module
# userRoleListing is the pure key helper of the user-role listing index (stdlib only), loaded real.
_url_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.userRoleListing',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'userRoleListing.py')
)
_url_module = _s3mk_importlib_util.module_from_spec(_url_spec)
_url_spec.loader.exec_module(_url_module)
sys.modules['common.userRoleListing'] = _url_module
sys.modules['common'].userRoleListing = _url_module
# dynamoDbMetadataKeys is pure constants (no AWS deps), so load the REAL module
# by path rather than a MagicMock (same approach as s3MetadataKeys above).
_ddbmk_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.dynamoDbMetadataKeys',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'dynamoDbMetadataKeys.py')
)
_ddbmk_module = _s3mk_importlib_util.module_from_spec(_ddbmk_spec)
_ddbmk_spec.loader.exec_module(_ddbmk_module)
sys.modules['common.dynamoDbMetadataKeys'] = _ddbmk_module
# batchItemFailures is pure dict/list arithmetic over an event (no AWS deps), so load the REAL module
# for the same reason as the two above. It MUST be registered here: `common` is a MagicMock, which is
# not a package, so `from common.batchItemFailures import ...` in a handler raises
# "No module named 'common.batchItemFailures'; 'common' is not a package" at collection — a failure that
# names the importing handler rather than this file.
_bif_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.batchItemFailures',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'batchItemFailures.py')
)
_bif_module = _s3mk_importlib_util.module_from_spec(_bif_spec)
_bif_spec.loader.exec_module(_bif_module)
sys.modules['common.batchItemFailures'] = _bif_module
sys.modules['common'].batchItemFailures = _bif_module
# indexerEvents is pure JSON/dict walking over a file-indexer message (no AWS deps). The file indexer
# and the compliance trigger both import it at module level, so it is registered here for the same
# reason as batchItemFailures: a MagicMock `common` cannot resolve the submodule import.
_ixe_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.indexerEvents',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'indexerEvents.py')
)
_ixe_module = _s3mk_importlib_util.module_from_spec(_ixe_spec)
_ixe_spec.loader.exec_module(_ixe_module)
sys.modules['common.indexerEvents'] = _ixe_module
sys.modules['common'].indexerEvents = _ixe_module
# eventLogSummary describes an event for a log line from its shape alone (stdlib only). The indexers,
# the bucket sync and the Garnet add-on indexers import it at module level, so it is registered for
# the same reason as indexerEvents.
_els_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.eventLogSummary',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'eventLogSummary.py')
)
_els_module = _s3mk_importlib_util.module_from_spec(_els_spec)
_els_spec.loader.exec_module(_els_module)
sys.modules['common.eventLogSummary'] = _els_module
sys.modules['common'].eventLogSummary = _els_module
# envelopeWalker is pure JSON walking over an indexing consumer's SQS batch, over the three real modules
# registered above (batchItemFailures, indexerEvents, eventLogSummary). Consumers import the leaf at module
# level (never the `common.indexing` package), so it is registered for the same reason as indexerEvents.
_ew_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.indexing.envelopeWalker',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'indexing', 'envelopeWalker.py')
)
_ew_module = _s3mk_importlib_util.module_from_spec(_ew_spec)
_ew_spec.loader.exec_module(_ew_module)
sys.modules['common.indexing.envelopeWalker'] = _ew_module
if 'common.indexing' in sys.modules:
    sys.modules['common.indexing'].envelopeWalker = _ew_module
# commentSubscriptionKeys is pure (key names and key builders for the comment and subscription
# tables), so load the REAL module by path: a MagicMock would build keys no test could compare.
_csk_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.commentSubscriptionKeys',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'commentSubscriptionKeys.py')
)
_csk_module = _s3mk_importlib_util.module_from_spec(_csk_spec)
_csk_spec.loader.exec_module(_csk_module)
sys.modules['common.commentSubscriptionKeys'] = _csk_module
sys.modules['common'].commentSubscriptionKeys = _csk_module
# subscriptionCaller is pure (the caller rule the subscription routes share, over the real
# common.validators registered above), so load the REAL module by path as well.
_sbc_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.subscriptionCaller',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'subscriptionCaller.py')
)
_sbc_module = _s3mk_importlib_util.module_from_spec(_sbc_spec)
_sbc_spec.loader.exec_module(_sbc_module)
sys.modules['common.subscriptionCaller'] = _sbc_module
sys.modules['common'].subscriptionCaller = _sbc_module
# assetProvenance builds the asset-row change-provenance attributes (stdlib + the s3MetadataKeys
# constants). The upload and large-file completion handlers import it at module level.
_apv_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.assetProvenance',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'assetProvenance.py')
)
_apv_module = _s3mk_importlib_util.module_from_spec(_apv_spec)
_apv_spec.loader.exec_module(_apv_module)
sys.modules['common.assetProvenance'] = _apv_module
sys.modules['common'].assetProvenance = _apv_module
# assetUploads holds the record-level upload completion checks (stdlib only). The upload completion
# and the ingest-asset handler import it at module level.
_aup_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.assetUploads',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'assetUploads.py')
)
_aup_module = _s3mk_importlib_util.module_from_spec(_aup_spec)
_aup_spec.loader.exec_module(_aup_module)
sys.modules['common.assetUploads'] = _aup_module
sys.modules['common'].assetUploads = _aup_module
# metadataSchemaValidation owns `extract_file_extension`, which the compliance evaluation engine
# imports at module level to apply a metadata schema's fileKeyTypeRestriction exactly as the metadata
# write path does. Registered for the same reason as indexerEvents. tests/handlers/metadata/conftest.py
# loads its own copy over this one for that directory.
_msv_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.metadataSchemaValidation',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common',
                 'metadataSchemaValidation.py')
)
_msv_module = _s3mk_importlib_util.module_from_spec(_msv_spec)
_msv_spec.loader.exec_module(_msv_module)
sys.modules['common.metadataSchemaValidation'] = _msv_module
sys.modules['common'].metadataSchemaValidation = _msv_module
# searchAuthzFilter turns policy lines into OpenSearch clauses (pure dicts and `re`), so load the REAL
# module for the same reason. It reads common.constants when it translates, not at import, so it sees
# the real constants a directory conftest installs.
_saf_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.searchAuthzFilter',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'searchAuthzFilter.py')
)
_saf_module = _s3mk_importlib_util.module_from_spec(_saf_spec)
_saf_spec.loader.exec_module(_saf_module)
sys.modules['common.searchAuthzFilter'] = _saf_module
sys.modules['common'].searchAuthzFilter = _saf_module
# assetScopeClassification wraps the enforcer's classify and imports only customLogging, so load the REAL
# module too; a handler imports it at module level.
_asc_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.assetScopeClassification',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'assetScopeClassification.py')
)
_asc_module = _s3mk_importlib_util.module_from_spec(_asc_spec)
_asc_spec.loader.exec_module(_asc_module)
sys.modules['common.assetScopeClassification'] = _asc_module
sys.modules['common'].assetScopeClassification = _asc_module
# searchTerms parses a keyword search text and builds the case-insensitive keyword clauses (pure `re`
# and dicts), so load the REAL module here too; the search handler and models.search import it.
_st_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.searchTerms',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'searchTerms.py')
)
_st_module = _s3mk_importlib_util.module_from_spec(_st_spec)
_st_spec.loader.exec_module(_st_module)
sys.modules['common.searchTerms'] = _st_module
sys.modules['common'].searchTerms = _st_module
# valueCopies builds the lower-cased metadata and attribute value copies the indexers write (pure Python);
# models.indexing and the search handler import it, and `common.indexing` is a mock package here.
_vc_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.indexing.valueCopies',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'indexing', 'valueCopies.py')
)
_vc_module = _s3mk_importlib_util.module_from_spec(_vc_spec)
_vc_spec.loader.exec_module(_vc_module)
sys.modules['common.indexing.valueCopies'] = _vc_module
if 'common.indexing' in sys.modules:
    sys.modules['common.indexing'].valueCopies = _vc_module
# `query_all_items` is the shared read-to-exhaustion helper (backend/CLAUDE.md Rule 14). Bind the
# REAL one onto the MagicMock module, for the same reason `get_asset_object_from_id` is bound above:
# a handler does `from common.dynamodb import query_all_items` at import time, so it captures
# whatever this attribute is THEN. Left as a MagicMock attribute, every paged read in
# assetVersions, assetLinksService, createAssetLink, assetFiles and assetExportService returns a
# MagicMock; `MagicMock.__iter__` yields nothing, so the caller sees an empty list, the table stub is
# never read, and a test written to prove the loop reaches page two passes its own stub zero times
# and asserts against `[]`. That failure names the handler, not the mock, which is why it cost a full
# wave-end run to attribute.
#
# Safe against an under-stubbed table: the real helper decides on `'LastEvaluatedKey' not in
# response`, and `MagicMock.__contains__` is False, so a bare mock reader is read exactly once and
# the loop ends rather than spinning.
_real_ddb_spec = _s3mk_importlib_util.spec_from_file_location(
    '_real_common_dynamodb_for_query_all_items',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'dynamodb.py')
)
_real_ddb_module = _s3mk_importlib_util.module_from_spec(_real_ddb_spec)
_real_ddb_spec.loader.exec_module(_real_ddb_module)
sys.modules['common.dynamodb'].query_all_items = _real_ddb_module.query_all_items
# validate_pagination_info MUTATES the query-parameter dict to fill maxItems/pageSize/startingToken,
# and its callers then subscript those keys. A MagicMock stand-in accepts the call and fills nothing,
# so the next line raises KeyError and the handler answers 500 — a failure that reads as a paging
# defect in the handler. The real helper is pure dict arithmetic with no AWS dependency.
sys.modules['common.dynamodb'].validate_pagination_info = _real_ddb_module.validate_pagination_info
# The paginator-budget ceilings are plain ints that handlers import at module level and then compare
# against with min(). A MagicMock attribute raises `'<' not supported between instances of MagicMock
# and int` inside the handler, which reads as a paging defect there rather than as a mock gap. Bound
# from the real module so a test asserting a bounded PaginationConfig sees the deployed number.
sys.modules['common.dynamodb'].MAX_PAGINATION_MAX_ITEMS = _real_ddb_module.MAX_PAGINATION_MAX_ITEMS
sys.modules['common.dynamodb'].MAX_PAGINATION_PAGE_SIZE = _real_ddb_module.MAX_PAGINATION_PAGE_SIZE
# query_has_match is the existence-check half of the same pair, and needs binding for the same reason
# and with a sharper consequence: it returns a BOOL, so a MagicMock stand-in returns a truthy mock and
# every existence check answers "yes". The Garnet indexers import it at module level
# (`from common.dynamodb import query_all_items, query_has_match`), unlike the indexing indexers, which
# define their own copy — so only the Garnet suite was exposed, and it read every relationship flag as
# the same shared mock object rather than True/False.
#
# It was ALSO an ordering dependency, which is the part worth keeping in mind: the Garnet paging suite
# passed in a full run and failed 7 of 19 when run alone, because the value this attribute holds at the
# moment a module executes `from common.dynamodb import ...` depends on what has already run. A suite
# that is the sole coverage for a finding must not depend on its neighbours being collected first.
sys.modules['common.dynamodb'].query_has_match = _real_ddb_module.query_has_match
# batch_get_items is the shared BatchGetItem chunk + UnprocessedKeys loop, bound for the same reason
# as the two pagers above: it returns a (rows, unresolved_keys) TUPLE that every caller unpacks, so a
# MagicMock stand-in raises "not enough values to unpack" inside the handler. Its retry constants are
# bound alongside so a test asserting a read count sees the deployed budget.
sys.modules['common.dynamodb'].batch_get_items = _real_ddb_module.batch_get_items
sys.modules['common.dynamodb'].BATCH_GET_CHUNK_SIZE = _real_ddb_module.BATCH_GET_CHUNK_SIZE
sys.modules['common.dynamodb'].BATCH_GET_MAX_RETRIES = _real_ddb_module.BATCH_GET_MAX_RETRIES
sys.modules['common.dynamodb'].BATCH_GET_RETRY_BACKOFF_SECONDS = \
    _real_ddb_module.BATCH_GET_RETRY_BACKOFF_SECONDS
# get_asset_record is the shared live-then-archived asset read. It takes the caller's table handle,
# so binding the real one keeps each handler test reading through the table stub it patches; a
# MagicMock stand-in would return a truthy mock record for every asset, archived or not.
sys.modules['common.dynamodb'].get_asset_record = _real_ddb_module.get_asset_record
# asset_authorization_object builds the record or stand-in Tier 2 decides; a MagicMock stand-in
# would hand enforce() a mock instead of the identifiers a test asserts on.
sys.modules['common.dynamodb'].asset_authorization_object = _real_ddb_module.asset_authorization_object
sys.modules['common.dynamodb'].database_authorization_object = _real_ddb_module.database_authorization_object
sys.modules['common.dynamodb'].ARCHIVED_ASSET_DATABASE_SUFFIX = \
    _real_ddb_module.ARCHIVED_ASSET_DATABASE_SUFFIX
# apiRoutes is pure constants (no AWS deps), so load the REAL module by path
# rather than a MagicMock (same approach as s3MetadataKeys above). The route type module, the add-on
# feature switches (common/addonFeatures.py, which the add-on route list and apiRoutes import; it reads
# its environment variable on each call) and the add-on route list are loaded first, for the same reason.
# The add-on scoped listing table (common/addonScopedListingChecks.py, route constants only) follows: the
# real handlers/auth/routes.py imports it through common/auth/scopedListingChecks.py when the stand-in
# above first loads it, and a load that fails there leaves the route tests reading the mock.
for _apir_dep in ('apiRouteTypes', 'addonFeatures', 'addonApiRoutes', 'addonScopedListingChecks'):
    _apir_dep_spec = _s3mk_importlib_util.spec_from_file_location(
        f'common.{_apir_dep}',
        os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', f'{_apir_dep}.py')
    )
    _apir_dep_module = _s3mk_importlib_util.module_from_spec(_apir_dep_spec)
    sys.modules[f'common.{_apir_dep}'] = _apir_dep_module
    _apir_dep_spec.loader.exec_module(_apir_dep_module)
_apir_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.apiRoutes',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'apiRoutes.py')
)
_apir_module = _s3mk_importlib_util.module_from_spec(_apir_spec)
_apir_spec.loader.exec_module(_apir_module)
sys.modules['common.apiRoutes'] = _apir_module
# The audit action registry is pure constants over the route list, so load the REAL modules by path
# for the same reason: the route type module first, then the add-on lane and the merged registry
# (which imports the fork-owned custom/customAuditActions.py by name).
# common.auditSearchText (the redacted searchText key of a search record) is pure Python and joins them,
# as does the audit log group registry that the merged registry and the writer derive their groups from.
for _audit_reg in ('auditActionTypes', 'addonAuditActions', 'auditLogGroups', 'auditActions', 'auditSearchText'):
    _audit_reg_spec = _s3mk_importlib_util.spec_from_file_location(
        f'common.{_audit_reg}',
        os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', f'{_audit_reg}.py')
    )
    _audit_reg_module = _s3mk_importlib_util.module_from_spec(_audit_reg_spec)
    sys.modules[f'common.{_audit_reg}'] = _audit_reg_module
    _audit_reg_spec.loader.exec_module(_audit_reg_module)
# common.constants is a MagicMock here, but the per-directory conftests and the tests that need the
# real Casbin field list load constants.py by path, and it imports the add-on constants lane
# (common/addonConstants.py, pure data). `common` is a MagicMock, not a package, so register the real
# lane module up front, as for the route modules above.
_addon_constants_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.addonConstants',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'addonConstants.py')
)
_addon_constants_module = _s3mk_importlib_util.module_from_spec(_addon_constants_spec)
_addon_constants_spec.loader.exec_module(_addon_constants_module)
sys.modules['common.addonConstants'] = _addon_constants_module
# systemFolders merges the system-owned folder lanes (the add-on lane above and custom/customConstants.py,
# both pure data); load the REAL module so the write-path refusals and the indexer skips are exercised.
_system_folders_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.systemFolders',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'systemFolders.py')
)
_system_folders_module = _s3mk_importlib_util.module_from_spec(_system_folders_spec)
_system_folders_spec.loader.exec_module(_system_folders_module)
sys.modules['common.systemFolders'] = _system_folders_module
# The asset capability registry (common/assetCapabilities.py) merges its add-on lane (common/
# addonAssetCapabilities.py, typing only) and the fork lane. models/assetsV3.py and models/databases.py
# import it at module level, and test modules import those models at collection, before the autouse
# fixture runs, so both modules are registered here by path, add-on lane first, and bound on the
# `common` MagicMock.
for _cap_module_name in ('addonAssetCapabilities', 'assetCapabilities'):
    _cap_spec = _s3mk_importlib_util.spec_from_file_location(
        f'common.{_cap_module_name}',
        os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', f'{_cap_module_name}.py')
    )
    _cap_module = _s3mk_importlib_util.module_from_spec(_cap_spec)
    sys.modules[f'common.{_cap_module_name}'] = _cap_module
    _cap_spec.loader.exec_module(_cap_module)
    setattr(sys.modules['common'], _cap_module_name, _cap_module)
# The two log redactors (customLogging/logger.py, common/logRedaction.py) import their merged key
# lists from common.constants at import. Under the MagicMock above that import reads a mock attribute,
# which iterates as empty, so a test of the real redactor would redact nothing. Load constants.py
# privately (it imports only the pure-data lane modules) and pin its merged log-key tuples on the mock.
_log_keys_spec = _s3mk_importlib_util.spec_from_file_location(
    '_real_common_constants_for_log_keys',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'constants.py')
)
_log_keys_module = _s3mk_importlib_util.module_from_spec(_log_keys_spec)
_log_keys_spec.loader.exec_module(_log_keys_module)
sys.modules['common.constants'].LOG_SENSITIVE_KEYS = _log_keys_module.LOG_SENSITIVE_KEYS
sys.modules['common.constants'].LOG_TEXT_SENSITIVE_KEYS = _log_keys_module.LOG_TEXT_SENSITIVE_KEYS
# The execution/pipeline/workflow helpers live in the common.workflows subpackage.
# `common` is a MagicMock, so register a REAL package object for `common.workflows`
# (and bind it as an attribute on the mock `common`) before loading its submodules,
# so `from common.workflows import X` / `from common.workflows.X import Y` resolve the
# real code rather than MagicMock attributes.
# metadataSchemaValidation is pure helpers over an injected DynamoDB client (its imports are the
# logger and the metadata models; no client is built at import), so load the REAL module by path for
# the same reason as batchItemFailures above: the workflow execute handler imports it at module level,
# and without this registration a run of the workflow tests alone fails collection with "'common' is
# not a package". (tests/handlers/metadata/conftest.py loads its own copy, which replaces this one in a
# run that collects that directory.)
_msv_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.metadataSchemaValidation',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common',
                 'metadataSchemaValidation.py')
)
_msv_module = _s3mk_importlib_util.module_from_spec(_msv_spec)
_msv_spec.loader.exec_module(_msv_module)
sys.modules['common.metadataSchemaValidation'] = _msv_module
sys.modules['common'].metadataSchemaValidation = _msv_module
_cw_pkg = __import__('types').ModuleType('common.workflows')
_cw_pkg.__path__ = [os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'workflows')]
sys.modules['common.workflows'] = _cw_pkg
sys.modules['common'].workflows = _cw_pkg
# The REAL common.compliance package, for the same reason: the workflow execute handler and assetFiles
# import common.compliance.quarantineGuard at module level, and the handlers suites that import them
# outside the directories registering it (assets, zipDownloads, compliance; each registers it only when
# absent, so they share this object) would otherwise fail collection with "'common' is not a package".
if 'common.compliance' not in sys.modules:
    _cc_pkg = __import__('types').ModuleType('common.compliance')
    _cc_pkg.__path__ = [os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common',
                                     'compliance')]
    _cc_pkg.__package__ = 'common.compliance'
    sys.modules['common.compliance'] = _cc_pkg
sys.modules['common'].compliance = sys.modules['common.compliance']
# executionRecords is pure helpers (no AWS deps), so load the REAL module by path
# rather than a MagicMock (same approach as s3MetadataKeys above).
_execrec_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.workflows.executionRecords',
    os.path.join(_cw_pkg.__path__[0], 'executionRecords.py')
)
_execrec_module = _s3mk_importlib_util.module_from_spec(_execrec_spec)
_execrec_spec.loader.exec_module(_execrec_module)
sys.modules['common.workflows.executionRecords'] = _execrec_module
# Bind the real module as an attribute on the package so `from common.workflows import
# executionRecords` resolves the real submodule.
_cw_pkg.executionRecords = _execrec_module
# executionOutputs is pure helpers too (imports only common.workflows.executionRecords;
# boto3 clients are injected by callers, none constructed at import). Load the REAL module.
_execout_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.workflows.executionOutputs',
    os.path.join(_cw_pkg.__path__[0], 'executionOutputs.py')
)
_execout_module = _s3mk_importlib_util.module_from_spec(_execout_spec)
_execout_spec.loader.exec_module(_execout_module)
sys.modules['common.workflows.executionOutputs'] = _execout_module
_cw_pkg.executionOutputs = _execout_module
# stepfunctions_builder is a pure ASL builder (imports only json + typing, no AWS
# side effects at import), so load the REAL module by path rather than a MagicMock.
# This makes the per-test stubs in the workflow tests harmless no-ops and removes a
# test-collection-order dependency.
_sfb_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.workflows.stepfunctions_builder',
    os.path.join(_cw_pkg.__path__[0], 'stepfunctions_builder.py')
)
_sfb_module = _s3mk_importlib_util.module_from_spec(_sfb_spec)
_sfb_spec.loader.exec_module(_sfb_module)
sys.modules['common.workflows.stepfunctions_builder'] = _sfb_module
# Bind the real submodule as an attribute too so `from common.workflows import
# stepfunctions_builder` / `from common.workflows.stepfunctions_builder import X` resolve real code.
_cw_pkg.stepfunctions_builder = _sfb_module
# s3 is a simple validation module with no AWS side effects at import, but it is not
# in the root conftest mock layer. Load the mock s3 module by path so tests that import
# handlers which depend on common.s3 can collect cleanly.
_s3_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.s3',
    os.path.join(os.path.dirname(__file__), 'mocks', 'common', 's3.py')
)
_s3_module = _s3mk_importlib_util.module_from_spec(_s3_spec)
_s3_spec.loader.exec_module(_s3_module)
sys.modules['common.s3'] = _s3_module
# resourceNames resolves table/bucket/log-group names (env-var override first, SSM
# second). Handlers import it at module level, so it must be resolvable at collection
# time. Load the REAL module by path — its boto3 ssm client is created lazily and the
# conftest env vars satisfy the override path, so no AWS call happens during tests.
_rn_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.resourceNames',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'resourceNames.py')
)
_rn_module = _s3mk_importlib_util.module_from_spec(_rn_spec)
_rn_spec.loader.exec_module(_rn_module)
sys.modules['common.resourceNames'] = _rn_module
# downloadEligibility is the shared download-eligibility check set (downloadAsset imports it at module
# level). It builds no client and reads no table at import -- every S3 client, getter and resolver is
# passed in by the caller -- so load the REAL module by path. It must come after common.s3 above, which
# it imports. Bound on the MagicMock `common` too, so `from common import downloadEligibility` resolves
# the real module rather than a mock attribute.
_de_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.downloadEligibility',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'downloadEligibility.py')
)
_de_module = _s3mk_importlib_util.module_from_spec(_de_spec)
_de_spec.loader.exec_module(_de_module)
sys.modules['common.downloadEligibility'] = _de_module
sys.modules['common'].downloadEligibility = _de_module

# snsTopicNames is pure naming logic; register the real module so handlers that
# import it at load time collect cleanly under the MagicMock `common` package.
_sns_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.snsTopicNames',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'snsTopicNames.py')
)
_sns_module = _s3mk_importlib_util.module_from_spec(_sns_spec)
_sns_spec.loader.exec_module(_sns_module)
sys.modules['common.snsTopicNames'] = _sns_module
sys.modules['common'].snsTopicNames = _sns_module
# The add-on resource-name keys (common/addonResourceNames.py, pure data over ResourceParamKey) are
# imported by add-on handlers at module load; `common` is a MagicMock, so register the real module.
_addon_rn_spec = _s3mk_importlib_util.spec_from_file_location(
    'common.addonResourceNames',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'addonResourceNames.py')
)
_addon_rn_module = _s3mk_importlib_util.module_from_spec(_addon_rn_spec)
_addon_rn_spec.loader.exec_module(_addon_rn_module)
sys.modules['common.addonResourceNames'] = _addon_rn_module
# s3EventBridge (stdlib only: the EventBridge S3 event in the S3 notification record shape) and
# runtimeBucketEvents (pure data and helpers over assetLocations and resourceNames, registered above) are
# imported by bucket sync, the bucket routes and the rules reconcile at load; register the REAL modules.
# bucketAccessPolicy (stdlib and assetLocations: the generated access of a run-time bucket) likewise, after
# its add-on lane addonBucketAccess (stdlib only).
for _name in ('s3EventBridge', 'runtimeBucketEvents', 'addonBucketAccess', 'bucketAccessPolicy'):
    _rbe_spec = _s3mk_importlib_util.spec_from_file_location(
        'common.' + _name,
        os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', _name + '.py')
    )
    _rbe_module = _s3mk_importlib_util.module_from_spec(_rbe_spec)
    sys.modules['common.' + _name] = _rbe_module
    _rbe_spec.loader.exec_module(_rbe_module)
    setattr(sys.modules['common'], _name, _rbe_module)
# handlers.assets.assetVersions is imported by assetFiles and metadataService at module load.
# Create a minimal mock package hierarchy: handlers → handlers.assets → handlers.assets.assetVersions
if 'handlers' not in sys.modules:
    sys.modules['handlers'] = MagicMock()
if 'handlers.assets' not in sys.modules:
    _h_assets = MagicMock()
    _h_assets.__name__ = 'handlers.assets'
    _h_assets.__package__ = 'handlers.assets'
    sys.modules['handlers.assets'] = _h_assets
_h_assetVersions = MagicMock()
_h_assetVersions.validate_asset_version_exists = MagicMock()
_h_assetVersions.get_all_asset_versions = MagicMock()
_h_assetVersions.get_asset_metadata_version = MagicMock()
sys.modules['handlers.assets.assetVersions'] = _h_assetVersions
# Load the real mock customLogging package (tests/mocks/customLogging) instead of a bare
# MagicMock. A bare MagicMock has no real submodules, so any handler that does
# `from customLogging.auditLogging import ...` at import time fails collection with
# "No module named 'customLogging.auditLogging'; 'customLogging' is not a package".
# The mock package provides logger.safeLogger, logger.mask_sensitive_data, and
# auditLogging no-ops. Loaded by file path so it is independent of sys.path ordering.
import importlib.util as _importlib_util


def _load_mock_module(_module_name, _file_path, _is_package=False):
    _search = [os.path.dirname(_file_path)] if _is_package else None
    _spec = _importlib_util.spec_from_file_location(
        _module_name, _file_path, submodule_search_locations=_search
    )
    _module = _importlib_util.module_from_spec(_spec)
    sys.modules[_module_name] = _module
    _spec.loader.exec_module(_module)
    return _module


_mocks_customlogging = os.path.join(os.path.dirname(__file__), 'mocks', 'customLogging')
if os.path.isdir(_mocks_customlogging):
    _load_mock_module('customLogging', os.path.join(_mocks_customlogging, '__init__.py'), _is_package=True)
    _load_mock_module('customLogging.logger', os.path.join(_mocks_customlogging, 'logger.py'))
    _load_mock_module('customLogging.auditLogging', os.path.join(_mocks_customlogging, 'auditLogging.py'))
    # Keep the previously-used override so existing tests relying on this exact callable still work.
    sys.modules['customLogging.logger'].safeLogger = mock_safe_logger
else:
    # Fallback to the previous behavior if the mock package is missing.
    sys.modules['customLogging'] = MagicMock()
    sys.modules['customLogging.logger'] = MagicMock()
    sys.modules['customLogging.logger'].safeLogger = mock_safe_logger

# largeObjectCopy is the copy engine's shared logic (settings, part planner, job and batch rows); every
# client and table it touches is passed in, so the REAL module loads with no AWS access. Loaded after
# customLogging (it builds a safeLogger at import) and bound on the `common` MagicMock as well, the same
# way as batchItemFailures: a MagicMock attribute would otherwise answer `from common import
# largeObjectCopy` with a stand-in whose settings and thresholds are all MagicMocks.
_loc_spec = _importlib_util.spec_from_file_location(
    'common.largeObjectCopy',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'largeObjectCopy.py')
)
_loc_module = _importlib_util.module_from_spec(_loc_spec)
sys.modules['common.largeObjectCopy'] = _loc_module
_loc_spec.loader.exec_module(_loc_module)
sys.modules['common'].largeObjectCopy = _loc_module

# denialAuditBatch is the probe-marked denial batch of the permission-check endpoints and of the advisory
# decisions of the bucket answers and the audit search. Load the REAL module by path, after customLogging
# and resourceNames (its log group resolver), and bind it on the `common` MagicMock too, so every handler
# that imports it runs the shipped batch; a test that needs its own double patches the importing module.
_dab_spec = _importlib_util.spec_from_file_location(
    'common.denialAuditBatch',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'denialAuditBatch.py')
)
_dab_module = _importlib_util.module_from_spec(_dab_spec)
sys.modules['common.denialAuditBatch'] = _dab_module
_dab_spec.loader.exec_module(_dab_module)
sys.modules['common'].denialAuditBatch = _dab_module

# notificationRecipients is the subscriber check sendEmail and the compliance notifications make
# before they publish. Load the REAL module by path, after customLogging, commentSubscriptionKeys,
# apiRoutes, resourceNames and the real asset_authorization_object above: it binds handlers.auth and
# handlers.authz (mocks here), which a test patches on the module. Its boto3 clients are built at
# import and never reached unpatched.
_nr_spec = _importlib_util.spec_from_file_location(
    'common.notificationRecipients',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'notificationRecipients.py')
)
_nr_module = _importlib_util.module_from_spec(_nr_spec)
sys.modules['common.notificationRecipients'] = _nr_module
_nr_spec.loader.exec_module(_nr_module)
sys.modules['common'].notificationRecipients = _nr_module

# snsSubject holds the SNS subject rules sendEmail and the compliance notifications share (stdlib
# only), so load the REAL module by path: a MagicMock would build subjects no test could compare.
_sns_subject_spec = _importlib_util.spec_from_file_location(
    'common.snsSubject',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'snsSubject.py')
)
_sns_subject_module = _importlib_util.module_from_spec(_sns_subject_spec)
sys.modules['common.snsSubject'] = _sns_subject_module
_sns_subject_spec.loader.exec_module(_sns_subject_module)
sys.modules['common'].snsSubject = _sns_subject_module

# ssmParameters is the bounded, cached single-parameter lookup that search, the indexers and the
# secure-config handler import at module level. Its SSM client is built on first read, so the REAL
# module loads with no AWS access; tests that read through it give it a fake client
# (tests/ssmParametersStub.py). Loaded after customLogging (it builds a safeLogger at import).
_ssmp_spec = _importlib_util.spec_from_file_location(
    'common.ssmParameters',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'ssmParameters.py')
)
_ssmp_module = _importlib_util.module_from_spec(_ssmp_spec)
sys.modules['common.ssmParameters'] = _ssmp_module
_ssmp_spec.loader.exec_module(_ssmp_module)
sys.modules['common'].ssmParameters = _ssmp_module

# boundedCall is the stdlib-only wall-clock deadline pagingToken and originVerify put around their
# Secrets Manager reads, so load the REAL module by path before either.
_bc_spec = _importlib_util.spec_from_file_location(
    'common.boundedCall',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'boundedCall.py')
)
_bc_module = _importlib_util.module_from_spec(_bc_spec)
sys.modules['common.boundedCall'] = _bc_module
_bc_spec.loader.exec_module(_bc_module)
sys.modules['common'].boundedCall = _bc_module

# pagingToken seals the continuation tokens of every API listing. Its Secrets Manager client is built
# on first read of the key, and the autouse fixture below gives each test a fixed key, so the REAL
# module loads with no AWS access. Loaded after customLogging (it builds a safeLogger at import).
_pt_spec = _importlib_util.spec_from_file_location(
    'common.pagingToken',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'pagingToken.py')
)
_pt_module = _importlib_util.module_from_spec(_pt_spec)
sys.modules['common.pagingToken'] = _pt_module
_pt_spec.loader.exec_module(_pt_module)
sys.modules['common'].pagingToken = _pt_module

# deployTimeValues resolves the OpenSearch, web URL and map key values from the resource names, and
# reads the parameters that held them before through ssmParameters when the names do not carry them
# yet. It builds no client, so the REAL module loads with no AWS access; loaded after both modules it
# imports.
_dtv_spec = _importlib_util.spec_from_file_location(
    'common.deployTimeValues',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'deployTimeValues.py')
)
_dtv_module = _importlib_util.module_from_spec(_dtv_spec)
sys.modules['common.deployTimeValues'] = _dtv_module
_dtv_spec.loader.exec_module(_dtv_module)
sys.modules['common'].deployTimeValues = _dtv_module

# uploadStatus (an upload's asynchronously ingested files) likewise takes its table as an argument, so
# the REAL module is loaded and bound the same way.
_us_spec = _importlib_util.spec_from_file_location(
    'common.uploadStatus',
    os.path.join(os.path.dirname(os.path.dirname(__file__)), 'backend', 'common', 'uploadStatus.py')
)
_us_module = _importlib_util.module_from_spec(_us_spec)
sys.modules['common.uploadStatus'] = _us_module
_us_spec.loader.exec_module(_us_module)
sys.modules['common'].uploadStatus = _us_module

sys.modules['customConfigCommon'] = MagicMock()
sys.modules['customConfigCommon.customAuthClaimsCheck'] = MagicMock()
sys.modules['customConfigCommon.customAuthClaimsCheck'].customAuthClaimsCheckOverride = lambda claims_and_roles, request: claims_and_roles

# Add missing mock modules
sys.modules['customConfigCommon.customAuthLoginProfile'] = MagicMock()
sys.modules['customConfigCommon.customAuthLoginProfile'].customAuthProfileLoginWriteOverride = lambda event, claims: event

sys.modules['handlers.metadata'] = MagicMock()
sys.modules['handlers.metadata'].build_response = lambda status_code, body: {"statusCode": status_code, "body": json.dumps(body)}
sys.modules['handlers.metadata'].create_or_update = MagicMock()
sys.modules['handlers.metadata'].validate_event = MagicMock(return_value=(True, None))
sys.modules['handlers.metadata'].validate_body = MagicMock(return_value=(True, None))
sys.modules['handlers.metadata'].ValidationError = type('ValidationError', (Exception,), {})

sys.modules['handlers.workflows'] = MagicMock()
sys.modules['handlers.workflows'].update_pipeline_workflows = MagicMock()

# Add the necessary paths to the Python path
sys.path.append(os.path.abspath('.'))
sys.path.append(os.path.abspath('..'))
sys.path.append(os.path.abspath('backend'))
sys.path.append(os.path.abspath('backend/backend'))
sys.path.append(os.path.abspath('tests/mocks'))

# Import test utilities
from backend.tests.utils.lambda_test_utils import (
    LambdaContext,
    APIGatewayEvent,
    mock_aws_service
)
from backend.tests.utils.api_test_utils import (
    create_cognito_auth_claims,
    create_api_gateway_event_with_auth
)

# Set default environment variables for tests
os.environ["COMMENT_STORAGE_TABLE_NAME"] = "commentStorageTable"
os.environ["METADATA_STORAGE_TABLE_NAME"] = "metadataStorageTable"
os.environ["ASSET_STORAGE_TABLE_NAME"] = "assetStorageTable"
os.environ["ASSET_BUCKET_NAME"] = "test-asset-bucket"
os.environ["REGION"] = "us-east-1"
os.environ["AWS_REGION"] = "us-east-1"

# Add new environment variables required by updated handlers
os.environ["S3_ASSET_BUCKETS_STORAGE_TABLE_NAME"] = "s3AssetBucketsStorageTable"
os.environ["DATABASE_STORAGE_TABLE_NAME"] = "databaseStorageTable"
os.environ["S3_ASSET_AUXILIARY_BUCKET"] = "test-asset-auxiliary-bucket"
os.environ["ASSET_UPLOAD_TABLE_NAME"] = "assetUploadTable"
os.environ["ASSET_LINKS_STORAGE_TABLE_NAME"] = "assetLinksStorageTable"
os.environ["ASSET_VERSIONS_STORAGE_TABLE_NAME"] = "assetVersionsStorageTable"
os.environ["ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME"] = "assetFileVersionsStorageTable"
os.environ["SUBSCRIPTIONS_STORAGE_TABLE_NAME"] = "subscriptionsStorageTable"
os.environ["SEND_EMAIL_FUNCTION_NAME"] = "sendEmailFunction"

# Add environment variables for ingestAsset.py
os.environ["CREATE_ASSET_LAMBDA_FUNCTION_NAME"] = "createAssetLambdaFunction"
os.environ["FILE_UPLOAD_LAMBDA_FUNCTION_NAME"] = "fileUploadLambdaFunction"

# Add environment variables for databaseService.py
os.environ["WORKFLOW_STORAGE_TABLE_NAME"] = "workflowStorageTable"
os.environ["PIPELINE_STORAGE_TABLE_NAME"] = "pipelineStorageTable"

# Add environment variables for assetLinksService.py
os.environ["ASSET_LINKS_STORAGE_TABLE_V2_NAME"] = "assetLinksStorageTableV2"
os.environ["ASSET_LINKS_METADATA_STORAGE_TABLE_NAME"] = "assetLinksMetadataStorageTable"
os.environ["AUTH_TABLE_NAME"] = "authTable"
os.environ['CONSTRAINTS_TABLE_NAME'] = 'constraintTable'
os.environ["USER_ROLES_TABLE_NAME"] = "userRolesTable"
os.environ["ROLES_TABLE_NAME"] = "rolesTable"

# Tag / tag type tables (tags + tagTypes handlers read these at module load)
os.environ["TAGS_STORAGE_TABLE_NAME"] = "tagsTable"
os.environ["TAG_TYPES_STORAGE_TABLE_NAME"] = "tagTypesTable"

# Metadata service tables (metadataService reads these at module load)
os.environ["DATABASE_METADATA_STORAGE_TABLE_NAME"] = "databaseMetadataTable"
os.environ["ASSET_FILE_METADATA_STORAGE_TABLE_NAME"] = "assetFileMetadataTable"
os.environ["FILE_ATTRIBUTE_STORAGE_TABLE_NAME"] = "fileAttributeTable"
os.environ["METADATA_SCHEMA_STORAGE_TABLE_V2_NAME"] = "metadataSchemaTableV2"

# File version history (the sync ledger): bucket sync writes it, the file indexer records indexedAt
os.environ.setdefault("ASSET_FILE_VERSION_HISTORY_STORAGE_TABLE_NAME", "assetFileVersionHistoryTable")

# Download as Zip jobs: the zip download service, and the asset service's permanent delete, read it
os.environ.setdefault("ZIP_DOWNLOAD_REQUESTS_STORAGE_TABLE_NAME", "zipDownloadRequestsTable")

# Vector search + workflow coordination tables
os.environ["VECTOR_EMBEDDINGS_STORAGE_TABLE_NAME"] = "vectorEmbeddingsStorageTable"
os.environ["WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE_NAME"] = "workflowExecutionLocksStorageTable"
# Miris add-on viewer key table (mintViewerKey resolves it at module load)
os.environ["MIRIS_VIEWER_KEY_STORAGE_TABLE_NAME"] = "mirisViewerKeyTable"

# The modules that record their Lambda context in a module global `_invocation_context`: assetFiles (for
# the assetFiles and assetService handlers, assetFiles.record_invocation_context) and the workflow output
# step (its cross-call retries and copy engine calls stop before the context's time limit). Tests import
# them under these names only.
_RECORDED_CONTEXT_MODULES = (
    "backend.backend.handlers.assets.assetFiles",
    "backend.backend.handlers.workflows.sfn.processWorkflowExecutionOutput",
)


def _clear_recorded_lambda_context():
    for name in _RECORDED_CONTEXT_MODULES:
        module = sys.modules.get(name)
        if module is not None and hasattr(module, "_invocation_context"):
            module._invocation_context = None


@pytest.fixture(autouse=True)
def _no_recorded_lambda_context():
    """A handler call records its Lambda context in a module global, and the version row cleanup and the
    output step's retries stop before that context's time limit. Cleared before and after each test, so a
    context one test gives a handler (30 s left, say, or a MagicMock) does not change a later test in the
    same worker."""
    _clear_recorded_lambda_context()
    yield
    _clear_recorded_lambda_context()


def _clear_location_attribution_caches():
    """Forget what the shared attribution modules cache per process: bucket registrations, location
    lookups, nested locations and the location-index readiness answer."""
    for module_name, clearers in (
        ("common.fileAttribution", ("clear_registration_cache",)),
        ("common.assetLocations", ("clear_location_cache", "clear_nested_locations_cache",
                                   "reset_index_ready_cache")),
    ):
        module = sys.modules.get(module_name)
        for clearer in clearers:
            fn = getattr(module, clearer, None)
            if callable(fn) and not isinstance(fn, MagicMock):
                fn()


@pytest.fixture(autouse=True)
def _isolated_location_attribution_caches():
    """The attribution caches live in module state that every test in a worker shares, so a registration
    or readiness answer one test caches would otherwise decide the next test's attribution (the vector
    indexer's permanent-delete tests failed in a parallel run for this reason). Cleared around each test."""
    _clear_location_attribution_caches()
    yield
    _clear_location_attribution_caches()


@pytest.fixture(autouse=True)
def _paging_token_test_key_and_binding():
    """Listing continuation tokens (common.pagingToken) are sealed with a key read from Secrets
    Manager and bound to the request a handler records. Each test gets a fixed test key and a
    default binding, so a test that calls a listing function directly can issue and read tokens; a
    test that calls lambda_handler gets the binding of its own event. Cleared after each test."""
    from common import pagingToken
    pagingToken._state.update(key=b"\x07" * 32, aead=None, aead_key=None, client=None,
                              binding={"u": "test-user", "m": "GET", "p": "/test", "q": {}})
    yield
    pagingToken._state.update(key=None, aead=None, aead_key=None, client=None, binding=None, failure=None)


@pytest.fixture(scope="function")
def lambda_context():
    """
    Fixture that provides a mock Lambda context object.
    
    Returns:
        LambdaContext: A mock Lambda context object
    """
    return LambdaContext()


@pytest.fixture(scope="function")
def api_gateway_event():
    """
    Fixture that provides a function to create API Gateway events.
    
    Returns:
        function: A function that creates API Gateway events
    """
    def _create_event(
        method="GET",
        path="/",
        headers=None,
        query_params=None,
        path_params=None,
        body=None,
        cognito_auth=None
    ):
        return APIGatewayEvent(
            method=method,
            path=path,
            headers=headers,
            query_params=query_params,
            path_params=path_params,
            body=body,
            cognito_auth=cognito_auth
        ).build()
    
    return _create_event


@pytest.fixture(scope="function")
def mock_env_vars():
    """
    Fixture to mock environment variables for testing.
    
    Usage:
        def test_something(mock_env_vars):
            mock_env_vars({
                "TABLE_NAME": "test-table",
                "REGION": "us-east-1"
            })
            # Test code that uses these environment variables
    """
    original_environ = dict(os.environ)
    
    def _set_env_vars(env_vars: Dict[str, str]):
        os.environ.update(env_vars)
        
    yield _set_env_vars
    
    # Restore original environment variables
    os.environ.clear()
    os.environ.update(original_environ)


@pytest.fixture(scope="function")
def ddb_resource():
    """
    Create the dynamoDB resource for testing
    
    Returns:
        boto3.resource: Mocked DynamoDB resource
    """
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-east-1")


@pytest.fixture(scope="function")
def s3_resource():
    """
    Create the S3 resource for testing
    
    Returns:
        boto3.resource: Mocked S3 resource
    """
    with mock_aws():
        yield boto3.resource("s3", region_name="us-east-1")


@pytest.fixture(scope="function")
def s3_client():
    """
    Create the S3 client for testing
    
    Returns:
        boto3.client: Mocked S3 client
    """
    with mock_aws():
        yield boto3.client("s3", region_name="us-east-1")


@pytest.fixture(scope="function")
def sfn_client():
    """
    Create the Step Functions client for testing
    
    Returns:
        boto3.client: Mocked Step Functions client
    """
    with mock_aws():
        yield boto3.client("stepfunctions", region_name="us-east-1")


@pytest.fixture(scope="function")
def opensearch_client():
    """
    Create the OpenSearch client for testing
    
    Returns:
        boto3.client: Mocked OpenSearch client
    """
    with mock_aws():
        yield boto3.client("opensearch", region_name="us-east-1")


@pytest.fixture(scope="function")
def comments_table(ddb_resource):
    """
    Create a table to store comments for testing
    
    Args:
        ddb_resource: Mocked DynamoDB resource
        
    Returns:
        boto3.resource.Table: Mocked comments table
    """
    comment_table_name = "commentStorageTable"
    # The CommentStorageTableV2 shape (infra storageBuilder): one partition per (databaseId, assetId)
    # and the asset version index
    comments_table = ddb_resource.create_table(
        TableName=comment_table_name,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[
            {"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
            {"AttributeName": "commentId", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "databaseId:assetId", "AttributeType": "S"},
            {"AttributeName": "commentId", "AttributeType": "S"},
            {"AttributeName": "assetVersionId", "AttributeType": "S"},
        ],
        LocalSecondaryIndexes=[
            {
                "IndexName": "AssetVersionIdLSI",
                "KeySchema": [
                    {"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                    {"AttributeName": "assetVersionId", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )

    return comments_table


@pytest.fixture(scope="function")
def metadata_table(ddb_resource):
    """
    Create a table to store metadata for testing
    
    Args:
        ddb_resource: Mocked DynamoDB resource
        
    Returns:
        boto3.resource.Table: Mocked metadata table
    """
    metadata_table_name = "metadataStorageTable"
    metadata_table = ddb_resource.create_table(
        TableName=metadata_table_name,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[
            {"AttributeName": "databaseId", "KeyType": "HASH"},
            {"AttributeName": "assetId", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "databaseId", "AttributeType": "S"},
            {"AttributeName": "assetId", "AttributeType": "S"},
        ],
    )

    return metadata_table


@pytest.fixture(scope="function")
def asset_table(ddb_resource):
    """
    Create a table to store assets for testing
    
    Args:
        ddb_resource: Mocked DynamoDB resource
        
    Returns:
        boto3.resource.Table: Mocked asset table
    """
    asset_table_name = "assetStorageTable"
    asset_table = ddb_resource.create_table(
        TableName=asset_table_name,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[
            {"AttributeName": "databaseId", "KeyType": "HASH"},
            {"AttributeName": "assetId", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "databaseId", "AttributeType": "S"},
            {"AttributeName": "assetId", "AttributeType": "S"},
        ],
    )

    return asset_table


@pytest.fixture(scope="function")
def asset_bucket(s3_resource):
    """
    Create an S3 bucket for storing assets
    
    Args:
        s3_resource: Mocked S3 resource
        
    Returns:
        boto3.resource.Bucket: Mocked S3 bucket
    """
    bucket_name = "test-asset-bucket"
    bucket = s3_resource.create_bucket(Bucket=bucket_name)
    return bucket


@pytest.fixture(scope="function")
def mock_cognito_auth():
    """
    Fixture to create mock Cognito authentication claims
    
    Returns:
        function: A function that creates Cognito authentication claims
    """
    def _create_auth(
        sub="test-user-id",
        email="test@example.com",
        username="testuser",
        groups=None,
        custom_attributes=None
    ):
        return create_cognito_auth_claims(
            sub=sub,
            email=email,
            username=username,
            groups=groups,
            custom_attributes=custom_attributes
        )
    
    return _create_auth


class TestComment:
    """
    Class to easily create comments for testing purposes, in the stored (V2) shape
    """

    __test__ = False

    def __init__(
        self,
        database_id="test-db",
        asset_id="test-id",
        comment_id="test-comment-id",
        asset_version_id="test-version-id",
        comment_body="test comment body",
        comment_owner_id="test_email@amazon.com",
        comment_owner_username="test_email@amazon.com",
        date_created="2023-07-06T21:32:15.066148Z",
    ) -> None:
        """
        Creates a test_comment object based on the specified parameters

        Args:
            database_id: Database of the asset the test comment is attached to
            asset_id: Asset ID for the test comment to be attached to
            comment_id: The comment's own id
            asset_version_id: Version ID the comment is about
            comment_body: Body of the comment
            comment_owner_id: Cognito sub for the creator of the comment
            comment_owner_username: Cognito username for the creator of the comment
            date_created: Date the comment was created
        """
        self.database_id = database_id
        self.asset_id = asset_id
        self.comment_id = comment_id
        self.asset_version_id = asset_version_id
        self.comment_body = comment_body
        self.comment_owner_id = comment_owner_id
        self.comment_owner_username = comment_owner_username
        self.date_created = date_created

    def get_comment(self, deleted=False):
        """
        Return the stored row of the test comment

        Args:
            deleted: The row as soft-deleted (in the asset's "#deleted" partition)

        Returns:
            dict: Dictionary representation of the test comment
        """
        partition = f"{self.database_id}:{self.asset_id}" + ("#deleted" if deleted else "")
        return {
            "databaseId:assetId": partition,
            "commentId": self.comment_id,
            "databaseId": self.database_id,
            "assetId": self.asset_id,
            "assetVersionId": self.asset_version_id,
            "commentBody": self.comment_body,
            "commentOwnerID": self.comment_owner_id,
            "commentOwnerUsername": self.comment_owner_username,
            "dateCreated": self.date_created,
        }


class TestAsset:
    """
    Class to easily create assets for testing purposes
    """
    
    __test__ = False
    
    def __init__(
        self,
        asset_id="test-asset-id",
        database_id="test-database-id",
        asset_name="Test Asset",
        asset_type="model/gltf-binary",
        asset_size=1024,
        asset_owner_id="test_email@amazon.com",
        asset_owner_username="test_email@amazon.com",
        date_created=None,
        date_modified=None,
        metadata=None
    ) -> None:
        """
        Creates a test asset object based on the specified parameters
        
        Args:
            asset_id: Asset ID
            database_id: Database ID
            asset_name: Asset name
            asset_type: Asset MIME type
            asset_size: Asset size in bytes
            asset_owner_id: Cognito sub for the creator of the asset
            asset_owner_username: Cognito username for the creator of the asset
            date_created: Date the asset was created
            date_modified: Date the asset was last modified
            metadata: Additional metadata for the asset
        """
        self.asset_id = asset_id
        self.database_id = database_id
        self.asset_name = asset_name
        self.asset_type = asset_type
        self.asset_size = asset_size
        self.asset_owner_id = asset_owner_id
        self.asset_owner_username = asset_owner_username
        self.date_created = date_created or datetime.now().isoformat()
        self.date_modified = date_modified or self.date_created
        self.metadata = metadata or {}
        
    def get_asset(self):
        """
        Return a dict that can be converted to JSON based on the asset information stored in the class
        
        Returns:
            dict: Dictionary representation of the test asset
        """
        asset = {
            "assetId": self.asset_id,
            "databaseId": self.database_id,
            "assetName": self.asset_name,
            "assetType": self.asset_type,
            "assetSize": self.asset_size,
            "assetOwnerID": self.asset_owner_id,
            "assetOwnerUsername": self.asset_owner_username,
            "dateCreated": self.date_created,
            "dateModified": self.date_modified
        }
        
        # Add metadata if provided
        if self.metadata:
            asset.update(self.metadata)
            
        return asset


@pytest.fixture(scope="function")
def mock_lambda_client():
    """
    Fixture to mock the Lambda client
    
    Returns:
        MagicMock: Mocked Lambda client
    """
    mock_client = MagicMock()
    mock_client.invoke.return_value = {
        "StatusCode": 200,
        "Payload": MagicMock(
            read=MagicMock(
                return_value=json.dumps(
                    {"statusCode": 200, "body": json.dumps({"message": "Success"})}
                ).encode()
            )
        )
    }
    
    with patch("boto3.client", return_value=mock_client):
        yield mock_client
