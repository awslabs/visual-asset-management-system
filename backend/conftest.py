import sys
import os

# Add the necessary paths to the Python path
sys.path.append(os.path.abspath('.'))
sys.path.append(os.path.abspath('..'))
sys.path.append(os.path.abspath('backend'))
sys.path.append(os.path.abspath('backend/backend'))
sys.path.append(os.path.abspath('tests/mocks'))

# Set environment variables for testing directly
import os

# Set environment variables for testing
os.environ['AWS_REGION'] = 'us-east-1'
os.environ['AWS_DEFAULT_REGION'] = 'us-east-1'  # boto3 clients created at module import time
os.environ['REGION'] = 'us-east-1'  # Some handlers use REGION instead of AWS_REGION
os.environ['COGNITO_AUTH_ENABLED'] = 'true'
os.environ['COGNITO_AUTH'] = 'cognito-idp.us-east-1.amazonaws.com/us-east-1_example'
os.environ['IDENTITY_POOL_ID'] = 'us-east-1:example'
os.environ['CRED_TOKEN_TIMEOUT_SECONDS'] = '3600'
os.environ['ROLE_ARN'] = 'arn:aws:iam::123456789012:role/example-role'
os.environ['AWS_PARTITION'] = 'aws'
os.environ['KMS_KEY_ARN'] = 'arn:aws:kms:us-east-1:123456789012:key/example-key'
os.environ['S3_BUCKET'] = 'example-bucket'
os.environ['DYNAMODB_TABLE'] = 'example-table'
os.environ['USER_ROLE_TABLE'] = 'example-user-role-table'
os.environ['AUTH_ENT_TABLE'] = 'example-auth-ent-table'
os.environ['USE_LOCAL_MOCKS'] = 'false'
os.environ['USE_EXTERNAL_OAUTH'] = 'false'

# Additional environment variables needed for tests
os.environ['ROLES_TABLE_NAME'] = 'example-roles-table'
os.environ['COMMENT_STORAGE_TABLE_NAME'] = 'commentStorageTable'
os.environ['METADATA_STORAGE_TABLE_NAME'] = 'metadataStorageTable'
os.environ['ASSET_STORAGE_TABLE_NAME'] = 'assetStorageTable'
os.environ['ASSET_BUCKET_NAME'] = 'test-asset-bucket'
os.environ['ASSET_LINKS_STORAGE_TABLE_NAME'] = 'assetLinksStorageTable'
os.environ['TABLE_NAME'] = 'example-constraints-table'
os.environ['AUTH_TABLE_NAME'] = 'example-auth-table'
os.environ['CONSTRAINTS_TABLE_NAME'] = 'test-constraint-table'
os.environ['USER_ROLES_TABLE_NAME'] = 'example-user-roles-table'

# The subscription handlers resolve these at module load and RAISE when they cannot, so the test
# environment has to supply them or importing any of the three fails at collection. The break-glass env
# override is the documented path for pytest (backend/CLAUDE.md Rule 10 resolution order); without it a
# handler that correctly fails closed is indistinguishable from one that is broken.
os.environ['SUBSCRIPTIONS_STORAGE_TABLE_NAME'] = 'subscriptionsStorageTable'
os.environ['USER_STORAGE_TABLE_NAME'] = 'userStorageTable'

# Pipeline/workflow V2 data-model tables (break-glass env overrides so V2 handlers resolve test
# names without an SSM call at import).
os.environ['PIPELINE_STORAGE_TABLE_V2_NAME'] = 'pipelineStorageTableV2'
os.environ['PIPELINE_TEMPLATES_STORAGE_TABLE_NAME'] = 'pipelineTemplatesStorageTable'
os.environ['PIPELINE_TEMPLATE_TAG_SCHEMA_STORAGE_TABLE_NAME'] = 'pipelineTemplateTagSchemaStorageTable'
os.environ['WORKFLOW_STORAGE_TABLE_V2_NAME'] = 'workflowStorageTableV2'
os.environ['WORKFLOW_TRIGGERS_STORAGE_TABLE_NAME'] = 'workflowTriggersStorageTable'
# setdefault (not assignment): some handler test modules pin their own value for this table via
# os.environ.setdefault at import and assert on it (e.g. test_processOutput_records). Seed a
# default only when unset so workflowService can resolve it at import without overriding those.
os.environ.setdefault('WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME', 'workflowExecutionsStorageTableV2')
os.environ['S3_ASSET_BUCKETS_STORAGE_TABLE_NAME'] = 's3AssetBucketsStorageTable'
# The workflow launch, end-state, error and execution-service handlers resolve the lock table at
# import; setdefault so a test module that pins its own name keeps it.
os.environ.setdefault('WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE_NAME', 'workflowExecutionLocksStorageTable')

# Compliance tables (break-glass env overrides so the compliance handlers and the evaluation store
# resolve test names without an SSM call at import). The other tables the evaluation store resolves
# (database, asset file metadata, metadata schema V2, pipeline executions, output results) are NOT
# seeded here: the handler suites for those domains setdefault their own values at import and assert
# on them, so a root default would pre-empt theirs. The compliance test conftest seeds them.
os.environ['COMPLIANCE_SCHEMA_STORAGE_TABLE_NAME'] = 'complianceSchemaStorageTable'
os.environ['COMPLIANCE_ASSET_STATE_STORAGE_TABLE_NAME'] = 'complianceAssetStateStorageTable'
os.environ['COMPLIANCE_EVALUATION_STORAGE_TABLE_NAME'] = 'complianceEvaluationStorageTable'
os.environ['COMPLIANCE_CASCADE_STORAGE_TABLE_NAME'] = 'complianceCascadeStorageTable'
os.environ['COMPLIANCE_AUDIT_STORAGE_TABLE_NAME'] = 'complianceAuditStorageTable'
os.environ['AUDIT_LOG_QUERIES_STORAGE_TABLE_NAME'] = 'auditLogQueriesStorageTable'
os.environ['JOBS_STORAGE_TABLE_NAME'] = 'jobsStorageTable'

# AWS credentials for testing
os.environ['AWS_ACCESS_KEY_ID'] = 'test-access-key'
os.environ['AWS_SECRET_ACCESS_KEY'] = 'test-secret-key'  # pragma: allowlist secret
os.environ['AWS_SESSION_TOKEN'] = 'test-session-token'
import pytest

# Skip problematic test modules
collect_ignore = [
]

# Add the necessary paths to the Python path
sys.path.append(os.path.abspath('.'))
sys.path.append(os.path.abspath('..'))
sys.path.append(os.path.abspath('backend'))
sys.path.append(os.path.abspath('backend/backend'))
sys.path.append(os.path.abspath('tests/mocks'))

# No test sends a real AWS request: one that no stub answered is refused before it leaves the host
# (tests/awsRequestGuard.py), and the test that sent it fails. Installed before the early loads below
# build any client, so the module-client defaults (tests/moduleClientStubs.py) reach every client.
from tests import awsRequestGuard, moduleClientStubs

awsRequestGuard.install()
moduleClientStubs.install()

# Create backend directory structure for imports
backend_path = os.path.join(os.path.dirname(__file__), 'backend')
if not os.path.exists(backend_path):
    os.makedirs(backend_path, exist_ok=True)

# Early setup: load common.auth modules BEFORE test collection (handlers import them at module level)
import importlib.util

def import_module_from_path_early(module_name, file_path):
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

# Load common.auth package and apiEvent module early (handlers import at top-level)
common_auth_pkg = import_module_from_path_early(
    'common.auth',
    os.path.join(os.path.dirname(__file__), 'backend', 'common', 'auth', '__init__.py')
)
sys.modules['common.auth'] = common_auth_pkg

common_auth_apievent = import_module_from_path_early(
    'common.auth.apiEvent',
    os.path.join(os.path.dirname(__file__), 'backend', 'common', 'auth', 'apiEvent.py')
)
sys.modules['common.auth.apiEvent'] = common_auth_apievent

# Load resourceNames and syncTracking early too: addon handler test modules
# (tests/handlers/addon/physna) import the real handler modules at collection
# time, and those handlers import common.syncTracking at module level.
common_resource_names_early = import_module_from_path_early(
    'common.resourceNames',
    os.path.join(os.path.dirname(__file__), 'backend', 'common', 'resourceNames.py')
)
sys.modules['common.resourceNames'] = common_resource_names_early

common_sync_tracking_early = import_module_from_path_early(
    'common.syncTracking',
    os.path.join(os.path.dirname(__file__), 'backend', 'common', 'syncTracking.py')
)
sys.modules['common.syncTracking'] = common_sync_tracking_early

# fileClassIntent is pure stdlib; models/vectorsearch reads its class ids at module level, and the model
# test modules import that model at collection time.
common_file_class_intent_early = import_module_from_path_early(
    'common.vectorsearch.fileClassIntent',
    os.path.join(os.path.dirname(__file__), 'backend', 'common', 'vectorsearch', 'fileClassIntent.py')
)
sys.modules['common.vectorsearch.fileClassIntent'] = common_file_class_intent_early

# logRedaction is pure regex logic; load early since executionService imports it at module level.
common_log_redaction_early = import_module_from_path_early(
    'common.logRedaction',
    os.path.join(os.path.dirname(__file__), 'backend', 'common', 'logRedaction.py')
)
sys.modules['common.logRedaction'] = common_log_redaction_early

# responseBudget is pure standard library; load early since executionService imports it at module level.
common_response_budget_early = import_module_from_path_early(
    'common.responseBudget',
    os.path.join(os.path.dirname(__file__), 'backend', 'common', 'responseBudget.py')
)
sys.modules['common.responseBudget'] = common_response_budget_early

# tagScope is imported at module level by the tag/tagType handlers.
common_tag_scope_early = import_module_from_path_early(
    'common.tagScope',
    os.path.join(os.path.dirname(__file__), 'backend', 'common', 'tagScope.py')
)
sys.modules['common.tagScope'] = common_tag_scope_early

# tagScope imports models.common, which binds `log_errors` from the REAL customLogging.auditLogging
# here, before tests/conftest.py installs the suite's no-op mock of that module (tests/mocks/
# customLogging). Bind the mock's `log_errors` instead: otherwise every error response a handler test
# builds writes through the real module's CloudWatch Logs client.
sys.modules['models.common'].log_errors = import_module_from_path_early(
    'customLogging.auditLogging',
    os.path.join(os.path.dirname(__file__), 'tests', 'mocks', 'customLogging', 'auditLogging.py')
).log_errors

# Set up mock imports
import pytest
from unittest.mock import MagicMock


@pytest.fixture(autouse=True)
def _no_unstubbed_aws_request():
    first = len(awsRequestGuard.refused_requests)
    yield
    refused = awsRequestGuard.claim(first)
    if refused:
        pytest.fail("the test sent AWS requests that no stub answered (refused, not sent): "
                    + "; ".join(str(entry) for entry in refused), pytrace=False)


# Module-level clients that handler tests reach on non-critical paths without stubbing them answer as
# for a missing resource, unless the test stubs them itself (tests/moduleClientStubs.py).
@pytest.fixture(autouse=True)
def _module_clients_find_no_resource():
    with moduleClientStubs.active():
        yield


# A refused request that no test claimed (sent during collection, by a module or session fixture, or by
# a thread that outlived its test) fails the run, under pytest-xdist as well.
@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    awsRequestGuard.collect_worker_entries(node)


def pytest_sessionfinish(session, exitstatus):
    awsRequestGuard.finish_session(session)


def pytest_terminal_summary(terminalreporter):
    unclaimed = awsRequestGuard.unclaimed_descriptions()
    if unclaimed:
        terminalreporter.section("AWS requests sent outside a test (refused, not sent)", red=True)
        for entry in unclaimed:
            terminalreporter.line(entry)


@pytest.fixture(autouse=True)
def setup_mock_imports():
    """
    Set up mock imports for tests.
    This fixture runs automatically before each test.
    """
    # Import mock modules directly
    import importlib.util
    import os

    def import_module_from_path(module_name, file_path):
        spec = importlib.util.spec_from_file_location(module_name, file_path)
        if spec is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    # Define the base path for mocks
    mocks_base_path = os.path.join(os.path.dirname(__file__), 'tests', 'mocks')
    
    # Import common modules
    common_module = import_module_from_path('common', os.path.join(mocks_base_path, 'common', '__init__.py'))
    sys.modules['common'] = common_module
    
    validators_module = import_module_from_path('common.validators', os.path.join(mocks_base_path, 'common', 'validators.py'))
    sys.modules['common.validators'] = validators_module
    
    # constants is pure data with no AWS dependencies, so load the real module
    # (single source of truth) rather than a duplicate mock copy. The add-on constants lane it
    # merges in loads first; `common` is a mock module here, so the import cannot find it by path.
    sys.modules['common.addonConstants'] = import_module_from_path(
        'common.addonConstants',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'addonConstants.py')
    )
    # systemFolders merges the system-owned folder lanes (pure data, like constants below).
    sys.modules['common.systemFolders'] = import_module_from_path(
        'common.systemFolders',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'systemFolders.py')
    )
    constants_module = import_module_from_path(
        'common.constants',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'constants.py')
    )
    sys.modules['common.constants'] = constants_module

    # The asset capability registry is pure Python (it imports its two lane files and the logger),
    # so load the real modules, add-on lane first. `common` is a mock package here, so the lane
    # import inside assetCapabilities.py cannot find them by path.
    sys.modules['common.addonAssetCapabilities'] = import_module_from_path(
        'common.addonAssetCapabilities',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'addonAssetCapabilities.py')
    )
    sys.modules['common.assetCapabilities'] = import_module_from_path(
        'common.assetCapabilities',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'assetCapabilities.py')
    )
    
    dynamodb_module = import_module_from_path('common.dynamodb', os.path.join(mocks_base_path, 'common', 'dynamodb.py'))
    sys.modules['common.dynamodb'] = dynamodb_module

    # s3MetadataKeys is pure constants with no AWS dependencies, so load the
    # real module (single source of truth) rather than a duplicate mock copy.
    s3_metadata_keys_module = import_module_from_path(
        'common.s3MetadataKeys',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 's3MetadataKeys.py')
    )
    sys.modules['common.s3MetadataKeys'] = s3_metadata_keys_module

    # s3PathPatterns is pure constants with no AWS dependencies, so load the
    # real module (single source of truth) rather than a duplicate mock copy.
    s3_path_patterns_module = import_module_from_path(
        'common.s3PathPatterns',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 's3PathPatterns.py')
    )
    sys.modules['common.s3PathPatterns'] = s3_path_patterns_module

    # zipDownloads holds the Download as Zip rules: stdlib, botocore errors and the two modules above,
    # and no client at import. The asset service's permanent delete calls it, so load the real module.
    zip_downloads_module = import_module_from_path(
        'common.zipDownloads',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'zipDownloads.py')
    )
    sys.modules['common.zipDownloads'] = zip_downloads_module
    common_module.zipDownloads = zip_downloads_module

    # dynamoDbMetadataKeys is pure constants with no AWS dependencies, so load the
    # real module (single source of truth) rather than a duplicate mock copy.
    dynamodb_metadata_keys_module = import_module_from_path(
        'common.dynamoDbMetadataKeys',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'dynamoDbMetadataKeys.py')
    )
    sys.modules['common.dynamoDbMetadataKeys'] = dynamodb_metadata_keys_module

    # apiRoutes is pure constants with no AWS dependencies, so load the
    # real module (single source of truth) rather than a duplicate mock copy.
    # The route type module and the add-on route list it imports load first.
    for api_routes_dep in ('apiRouteTypes', 'addonApiRoutes'):
        sys.modules[f'common.{api_routes_dep}'] = import_module_from_path(
            f'common.{api_routes_dep}',
            os.path.join(os.path.dirname(__file__), 'backend', 'common', f'{api_routes_dep}.py')
        )
    api_routes_module = import_module_from_path(
        'common.apiRoutes',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'apiRoutes.py')
    )
    sys.modules['common.apiRoutes'] = api_routes_module

    # logRedaction is pure regex logic with no AWS dependencies, so load the
    # real module (single source of truth) rather than a duplicate mock copy.
    log_redaction_module = import_module_from_path(
        'common.logRedaction',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'logRedaction.py')
    )
    sys.modules['common.logRedaction'] = log_redaction_module

    # resourceNames is a real module with boto3 and logger dependencies, load it
    resource_names_module = import_module_from_path(
        'common.resourceNames',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'resourceNames.py')
    )
    sys.modules['common.resourceNames'] = resource_names_module

    # ssmParameters (the bounded, cached single-parameter lookup) is a real module too, loaded fresh
    # for every test like resourceNames, so a handler a test loads gets an empty cache, no open
    # back-off window and no client built under another test's patch.
    ssm_parameters_module = import_module_from_path(
        'common.ssmParameters',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'ssmParameters.py')
    )
    sys.modules['common.ssmParameters'] = ssm_parameters_module

    # deployTimeValues (the OpenSearch, web URL and map key values, from the resource names or the
    # parameters that held them before) is loaded fresh after both, so it binds this test's copies.
    deploy_time_values_module = import_module_from_path(
        'common.deployTimeValues',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'deployTimeValues.py')
    )
    sys.modules['common.deployTimeValues'] = deploy_time_values_module

    # assetHistory is a real module (asset lifecycle history writer); load it
    asset_history_module = import_module_from_path(
        'common.assetHistory',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'assetHistory.py')
    )
    sys.modules['common.assetHistory'] = asset_history_module

    # syncTracking is a real module (outbound system sync writer); load it
    sync_tracking_module = import_module_from_path(
        'common.syncTracking',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'syncTracking.py')
    )
    sys.modules['common.syncTracking'] = sync_tracking_module

    # tagScope is a real module (tag/tag-type scope helpers); load it
    tag_scope_module = import_module_from_path(
        'common.tagScope',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'tagScope.py')
    )
    sys.modules['common.tagScope'] = tag_scope_module

    # snsTopicNames is pure naming logic with no AWS dependencies; load the real module
    sns_topic_names_module = import_module_from_path(
        'common.snsTopicNames',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'snsTopicNames.py')
    )
    sys.modules['common.snsTopicNames'] = sns_topic_names_module

    # common.auth modules are pure logic with no AWS state dependencies - load real modules
    auth_pkg_module = import_module_from_path(
        'common.auth',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'auth', '__init__.py')
    )
    sys.modules['common.auth'] = auth_pkg_module

    api_event_module = import_module_from_path(
        'common.auth.apiEvent',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'auth', 'apiEvent.py')
    )
    sys.modules['common.auth.apiEvent'] = api_event_module

    # s3 is a simple validation module; load the mock by path
    s3_mock_module = import_module_from_path('common.s3', os.path.join(mocks_base_path, 'common', 's3.py'))
    sys.modules['common.s3'] = s3_mock_module

    # catalogPaths is pure (it imports common.assetLocations and common.fileAttribution, which stay in
    # sys.modules from the module-level registration in tests/conftest.py); load the real module by path.
    catalog_paths_module = import_module_from_path(
        'common.catalogPaths',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'catalogPaths.py')
    )
    sys.modules['common.catalogPaths'] = catalog_paths_module

    indexing_pkg_module = import_module_from_path('common.indexing', os.path.join(mocks_base_path, 'common', 'indexing', '__init__.py'))
    sys.modules['common.indexing'] = indexing_pkg_module

    geolocation_module = import_module_from_path('common.indexing.geoLocation', os.path.join(mocks_base_path, 'common', 'indexing', 'geoLocation.py'))
    sys.modules['common.indexing.geoLocation'] = geolocation_module

    # documentIds is pure (hashlib + typing) and is the single definition of the OpenSearch _id and
    # the vector sort key, so load the REAL module by path rather than a mock copy.
    document_ids_module = import_module_from_path(
        'common.indexing.documentIds',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'indexing', 'documentIds.py')
    )
    sys.modules['common.indexing.documentIds'] = document_ids_module
    indexing_pkg_module.documentIds = document_ids_module

    # fileEnumeration composes the pure key helpers with the injected S3/DynamoDB clients its callers
    # pass in; it creates no client of its own, so load the REAL module by path.
    file_enumeration_module = import_module_from_path(
        'common.indexing.fileEnumeration',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'indexing', 'fileEnumeration.py')
    )
    sys.modules['common.indexing.fileEnumeration'] = file_enumeration_module
    indexing_pkg_module.fileEnumeration = file_enumeration_module

    # envelopeWalker is pure JSON walking over an SQS batch (it imports batchItemFailures, indexerEvents and
    # eventLogSummary), so load the REAL module by path.
    envelope_walker_module = import_module_from_path(
        'common.indexing.envelopeWalker',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'indexing', 'envelopeWalker.py')
    )
    sys.modules['common.indexing.envelopeWalker'] = envelope_walker_module
    indexing_pkg_module.envelopeWalker = envelope_walker_module
    # openSearchDocumentWrites sends the indexers' single-document writes through an injected client
    # and imports opensearchpy only inside its functions, so load the REAL module by path.
    document_writes_module = import_module_from_path(
        'common.indexing.openSearchDocumentWrites',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'indexing', 'openSearchDocumentWrites.py')
    )
    sys.modules['common.indexing.openSearchDocumentWrites'] = document_writes_module
    indexing_pkg_module.openSearchDocumentWrites = document_writes_module

    # databaseAccess is the search routes' database pre-filter. The real module builds DynamoDB
    # clients and binds CasbinEnforcer at import, so the default here is the mock stand-in; tests of
    # the pre-filter load the real module by path.
    database_access_module = import_module_from_path(
        'common.databaseAccess', os.path.join(mocks_base_path, 'common', 'databaseAccess.py')
    )
    sys.modules['common.databaseAccess'] = database_access_module
    common_module.databaseAccess = database_access_module

    # vectorsearch: embeddings is self-contained (stdlib + boto3, no client at import) and vectorStore
    # is a store over an injected low-level client, so load the REAL package and modules by path.
    vectorsearch_pkg_module = import_module_from_path(
        'common.vectorsearch',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'vectorsearch', '__init__.py')
    )
    sys.modules['common.vectorsearch'] = vectorsearch_pkg_module
    common_module.vectorsearch = vectorsearch_pkg_module
    embeddings_module = import_module_from_path(
        'common.vectorsearch.embeddings',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'vectorsearch', 'embeddings.py')
    )
    sys.modules['common.vectorsearch.embeddings'] = embeddings_module
    vectorsearch_pkg_module.embeddings = embeddings_module
    vector_store_module = import_module_from_path(
        'common.vectorsearch.vectorStore',
        os.path.join(os.path.dirname(__file__), 'backend', 'common', 'vectorsearch', 'vectorStore.py')
    )
    sys.modules['common.vectorsearch.vectorStore'] = vector_store_module
    vectorsearch_pkg_module.vectorStore = vector_store_module
    
    # Import customLogging modules
    customLogging_module = import_module_from_path('customLogging', os.path.join(mocks_base_path, 'customLogging', '__init__.py'))
    sys.modules['customLogging'] = customLogging_module
    
    # Import customConfigCommon modules
    customConfigCommon_module = import_module_from_path('customConfigCommon', os.path.join(mocks_base_path, 'customConfigCommon', '__init__.py'))
    sys.modules['customConfigCommon'] = customConfigCommon_module
    
    customAuthClaimsCheck_module = import_module_from_path('customConfigCommon.customAuthClaimsCheck', os.path.join(mocks_base_path, 'customConfigCommon', 'customAuthClaimsCheck.py'))
    sys.modules['customConfigCommon.customAuthClaimsCheck'] = customAuthClaimsCheck_module
    
    # Import handlers modules
    handlers_module = import_module_from_path('handlers', os.path.join(mocks_base_path, 'handlers', '__init__.py'))
    sys.modules['handlers'] = handlers_module
    
    # Create mock modules for handlers that might not exist
    class MockModule:
        def __init__(self, **kwargs):
            for key, value in kwargs.items():
                setattr(self, key, value)
    
    # Mock handlers.auth and handlers.authz
    sys.modules['handlers.auth'] = MockModule()
    sys.modules['handlers.authz'] = MockModule()

    # Mock handlers.comments
    sys.modules['handlers.comments'] = MockModule()
    sys.modules['handlers.comments.commentService'] = MockModule()
    sys.modules['handlers.comments.editComment'] = MockModule()

    # Mock handlers.assets.assetVersions (imported by assetFiles and metadataService)
    if 'handlers.assets' not in sys.modules:
        sys.modules['handlers.assets'] = MockModule()
    sys.modules['handlers.assets.assetVersions'] = MockModule(
        validate_asset_version_exists=MagicMock(),
        get_all_asset_versions=MagicMock(),
        get_asset_metadata_version=MagicMock()
    )
    
    # Create a base mock class with common attributes
    class MockModule:
        def __init__(self, **kwargs):
            for key, value in kwargs.items():
                setattr(self, key, value)
    
    # For tests that import from backend.handlers or backend.models
    if 'backend' not in sys.modules:
        sys.modules['backend'] = MockModule()
    if 'backend.handlers' not in sys.modules:
        sys.modules['backend.handlers'] = MockModule()
    if 'backend.models' not in sys.modules:
        sys.modules['backend.models'] = MockModule()
    
    # Add mock modules for backend.backend.handlers
    if 'backend.backend' not in sys.modules:
        sys.modules['backend.backend'] = MockModule()
    if 'backend.backend.handlers' not in sys.modules:
        sys.modules['backend.backend.handlers'] = MockModule()
    if 'backend.backend.handlers.auth' not in sys.modules:
        sys.modules['backend.backend.handlers.auth'] = MockModule()
        sys.modules['backend.backend.handlers.auth.authConstraintsService'] = MockModule(lambda_handler=MagicMock())
        sys.modules['backend.backend.handlers.auth.pretokengenv1'] = MockModule(lambda_handler=MagicMock())
    
    # Create directory structure for backend modules
    import os
    
    # Create necessary directories for module imports
    dirs_to_create = [
        os.path.join(os.path.dirname(__file__), 'backend', 'handlers'),
        os.path.join(os.path.dirname(__file__), 'backend', 'models'),
        os.path.join(os.path.dirname(__file__), 'backend', 'handlers', 'indexing'),
        os.path.join(os.path.dirname(__file__), 'backend', 'handlers', 'metadata'),
        os.path.join(os.path.dirname(__file__), 'backend', 'handlers', 'metadataschema'),
        os.path.join(os.path.dirname(__file__), 'backend', 'handlers', 'pipelines'),
        os.path.join(os.path.dirname(__file__), 'backend', 'models', 'assets'),
    ]
    
    for directory in dirs_to_create:
        os.makedirs(directory, exist_ok=True)
        init_file = os.path.join(directory, '__init__.py')
        if not os.path.exists(init_file):
            with open(init_file, 'w') as f:
                f.write('# Auto-generated __init__.py file for testing\n')
    
    # Add mock modules for specific handlers that are imported in tests
    if 'backend.handlers.indexing' not in sys.modules:
        sys.modules['backend.handlers.indexing'] = MockModule()
    
    # Create a more comprehensive mock for streams
    class AOSSIndexAssetMetadata:
        @staticmethod
        def _determine_field_type(field):
            if isinstance(field, str):
                if field.lower() == "true" or field.lower() == "false":
                    return "bool"
                if field.isdigit():
                    return "num"
                try:
                    json_obj = json.loads(field)
                    if isinstance(json_obj, dict) and "loc" in json_obj:
                        return "geo_point_and_polygon"
                    return "json"
                except:
                    pass
                if field.count("-") == 2 and len(field) == 10:  # Simple date check
                    return "date"
            return "str"
        
        @staticmethod
        def _determine_field_name(name, value):
            field_type = AOSSIndexAssetMetadata._determine_field_type(value)
            if field_type == "bool":
                return [(f"bool_{name.lower().replace(' ', '_')}", value.lower() == "true")]
            elif field_type == "num":
                try:
                    return [(f"num_{name.lower().replace(' ', '_')}", float(value))]
                except:
                    return [(f"str_{name.lower().replace(' ', '_')}", str(value))]
            elif field_type == "geo_point_and_polygon":
                return [("gp_location", {"lon": -91.2091897, "lat": 30.5611007}),
                        ("gs_location", {"type": "polygon", "coordinates": [[[-91.2056920994444, 30.565357807147976], [-91.2141893376036, 30.562992834836322], [-91.21676425825763, 30.559814812515683], [-91.21440391432446, 30.55663668610957], [-91.2024734486266, 30.559593086143792], [-91.2056920994444, 30.565357807147976]]]})]
            else:
                return [(f"str_{name.lower().replace(' ', '_')}", str(value))]
        
        @staticmethod
        def _process_item(item):
            result = {'_rectype': 'asset'}
            if 'dynamodb' in item and 'NewImage' in item['dynamodb']:
                for key, value_dict in item['dynamodb']['NewImage'].items():
                    if 'NULL' in value_dict and value_dict['NULL']:
                        continue
                    
                    value = None
                    if 'S' in value_dict:
                        value = value_dict['S']
                    elif 'N' in value_dict:
                        value = value_dict['N']
                    
                    if value is not None:
                        field_names = AOSSIndexAssetMetadata._determine_field_name(key, value)
                        for field_name, field_value in field_names:
                            result[field_name] = field_value
            return result
    
    class MetadataTable:
        @staticmethod
        def generate_prefixes(prefix):
            parts = prefix.split('/')
            result = []
            for i in range(len(parts), 0, -1):
                result.append('/'.join(parts[:i]) + ('/' if i < len(parts) else ''))
            return result
        
        @staticmethod
        def generate_prefixes2(prefix):
            parts = prefix.split('/')
            result = []
            for i in range(1, len(parts) + 1):
                result.append('/'.join(parts[:i]) + ('/' if i < len(parts) else ''))
            return result
    
    # Mock the streams module with more comprehensive functionality
    if 'backend.handlers.indexing.streams' not in sys.modules:
        import json
        
        # Create mock functions
        def lambda_handler_m(event, context, **kwargs):
            index_mock = kwargs.get('index', lambda: MagicMock())()
            s3index_fn = kwargs.get('s3index', lambda: None)
            get_asset_fields_fn = kwargs.get('get_asset_fields_fn', lambda record: {})
            
            if 'Records' in event:
                for record in event['Records']:
                    if record.get('eventName') == 'REMOVE':
                        index_mock.delete_item(record['dynamodb']['Keys']['assetId']['S'])
                    else:
                        # Add fields from get_asset_fields_fn if available
                        if get_asset_fields_fn:
                            fields = get_asset_fields_fn(record)
                            if fields and 'dynamodb' in record and 'NewImage' in record['dynamodb']:
                                for key, value in fields.items():
                                    record['dynamodb']['NewImage'][key] = value
                        
                        index_mock.process_item(record)
            return index_mock
        
        def lambda_handler_a(event, context, **kwargs):
            index_mock = kwargs.get('index', lambda: MagicMock())()
            metadataTable_fn = kwargs.get('metadataTable_fn', lambda: MagicMock())
            meta_table = metadataTable_fn()
            
            if 'Records' in event:
                for record in event['Records']:
                    if record.get('eventName') == 'REMOVE':
                        if 'dynamodb' in record and 'Keys' in record['dynamodb']:
                            assetId = record['dynamodb']['Keys']['assetId']['S']
                            index_mock.delete_item_by_query(assetId)
                    elif record.get('eventName') == 'INSERT':
                        if 'dynamodb' in record and 'Keys' in record['dynamodb']:
                            databaseId = record['dynamodb']['Keys']['databaseId']['S']
                            if not databaseId.endswith('#deleted'):
                                assetId = record['dynamodb']['Keys']['assetId']['S']
                                meta_table.write_asset_table_updated_event(databaseId, assetId)
            return index_mock
        
        def handle_s3_event_record(record, **kwargs):
            s3 = kwargs.get('s3', MagicMock())
            metadata_fn = kwargs.get('metadata_fn', lambda: MagicMock())()
            get_asset_fields_fn = kwargs.get('get_asset_fields_fn', lambda: None)
            s3index_fn = kwargs.get('s3index_fn', lambda: MagicMock())
            sleep_fn = kwargs.get('sleep_fn', lambda x: None)
            
            if record.get('eventSource') == 'aws:s3' and 's3' in record:
                bucket = record['s3']['bucket']['name']
                key = record['s3']['object']['key']
                
                if record.get('eventName', '').startswith('ObjectRemoved:'):
                    s3index = s3index_fn()
                    s3index.delete_item(key)
                    return
                
                # Get object metadata
                try:
                    head_response = s3.head_object(Bucket=bucket, Key=key)
                    
                    # Check if object is in Glacier or marked as deleted
                    if head_response.get('StorageClass') == 'GLACIER' or \
                       (head_response.get('Metadata', {}).get('vams-status') == 'deleted'):
                        s3index = s3index_fn()
                        s3index.delete_item(key)
                        return
                    
                    # Extract metadata
                    metadata = head_response.get('Metadata', {})
                    assetId = metadata.get('assetid')
                    databaseId = metadata.get('databaseid')
                    
                    if assetId and databaseId:
                        # Get asset metadata
                        asset_metadata = metadata_fn.get_metadata(databaseId, assetId)
                        
                        # If metadata not found, retry with sleep
                        if not asset_metadata:
                            for _ in range(120):
                                sleep_fn(1)
                                asset_metadata = metadata_fn.get_metadata(databaseId, assetId)
                                if asset_metadata:
                                    break
                            if not asset_metadata:
                                raise Exception(f"Metadata not found for {databaseId}/{assetId}")
                        
                        # Get asset fields
                        asset_record = get_asset_fields_fn(record) if get_asset_fields_fn else None
                        
                        # Process S3 object
                        s3index = s3index_fn()
                        s3index.process_single_s3_object(
                            databaseId,
                            assetId,
                            {
                                'Key': key,
                                'LastModified': head_response.get('LastModified'),
                                'ETag': head_response.get('ETag'),
                            }
                        )
                except Exception as e:
                    pass
        
        # Create the streams module
        streams_module = MockModule(
            lambda_handler_m=lambda_handler_m,
            lambda_handler_a=lambda_handler_a,
            AOSSIndexAssetMetadata=AOSSIndexAssetMetadata,
            MetadataTable=MetadataTable,
            handle_s3_event_record=handle_s3_event_record
        )
        sys.modules['backend.handlers.indexing.streams'] = streams_module
    
    # Add mock modules for metadata schema
    if 'backend.handlers.metadataschema' not in sys.modules:
        sys.modules['backend.handlers.metadataschema'] = MockModule()
    if 'backend.handlers.metadataschema.schema' not in sys.modules:
        class MetadataSchema:
            def __init__(self, table_name=None, dynamodb=None):
                self.table_name = table_name
                self.dynamodb = dynamodb
                
            def get_schema(self, database_id, schema_id):
                if not self.dynamodb:
                    return None
                return self.dynamodb.get_item(Key={'databaseId': database_id, 'field': schema_id}).get('Item', {}).get('schema')
                
            def get_all_schemas(self, database_id):
                if not self.dynamodb:
                    return []
                return self.dynamodb.query(KeyConditionExpression=None).get('Items', [])
                
            def update_schema(self, database_id, schema_id, schema_data):
                if not self.dynamodb:
                    return
                self.dynamodb.update_item(
                    Key={'databaseId': database_id, 'field': schema_id},
                    UpdateExpression='',
                    ExpressionAttributeNames={},
                    ExpressionAttributeValues={}
                )
                
            def delete_schema(self, database_id, schema_id):
                if not self.dynamodb:
                    return
                self.dynamodb.delete_item(Key={'databaseId': database_id, 'field': schema_id})
                
        class APIGatewayProxyEvent:
            def __init__(self, event_dict):
                self.event = event_dict
                
        def lambda_handler(event, context, **kwargs):
            return {"statusCode": 200, "body": "{}"}
                
        sys.modules['backend.handlers.metadataschema.schema'] = MockModule(
            MetadataSchema=MetadataSchema,
            APIGatewayProxyEvent=APIGatewayProxyEvent,
            lambda_handler=lambda_handler
        )
    
    # Add mock modules for search
    if 'backend.handlers.osSemanticSearch' not in sys.modules:
        sys.modules['backend.handlers.osSemanticSearch'] = MockModule()
    if 'backend.handlers.osSemanticSearch.search' not in sys.modules:
        def property_token_filter_to_opensearch_query(body):
            result = {
                "query": {
                    "bool": {
                        "must": [],
                        "filter": [],
                        "should": [],
                        "must_not": [],
                    }
                }
            }
            
            # Add query if present
            if "query" in body:
                result["query"]["bool"]["must"].append({
                    "multi_match": {
                        "type": "cross_fields",
                        "query": body["query"],
                        "lenient": True,
                    }
                })
            
            # Process tokens if present
            if "tokens" in body:
                for token in body["tokens"]:
                    property_key = token.get("propertyKey", "all")
                    operator = token.get("operator", "=")
                    value = token.get("value", "")
                    
                    if property_key == "all":
                        query_type = "multi_match"
                        query = {
                            query_type: {
                                "type": "best_fields",
                                "query": value,
                                "lenient": True,
                            }
                        }
                    else:
                        query_type = "match"
                        query = {
                            query_type: {
                                property_key: value
                            }
                        }
                    
                    if operator == "=":
                        if body.get("operation") == "OR":
                            result["query"]["bool"]["should"].append(query)
                        else:
                            result["query"]["bool"]["must"].append(query)
                    elif operator == "!=":
                        result["query"]["bool"]["must_not"].append(query)
            
            # Add pagination if present
            if "from" in body:
                result["from"] = body["from"]
            if "size" in body:
                result["size"] = body["size"]
                
            return result
            
        class SearchHandler:
            def __init__(self):
                pass
            def lambda_handler(self, event, context):
                return {"statusCode": 200, "body": "{}"}
                
        sys.modules['backend.handlers.osSemanticSearch.search'] = MockModule(
            SearchHandler=SearchHandler,
            property_token_filter_to_opensearch_query=property_token_filter_to_opensearch_query
        )
    
    # Add mock modules for pipelines
    if 'backend.handlers.pipelines' not in sys.modules:
        sys.modules['backend.handlers.pipelines'] = MockModule()

    # Add mock modules for metadata
    if 'backend.handlers.metadata' not in sys.modules:
        sys.modules['backend.handlers.metadata'] = MockModule()
    if 'backend.handlers.metadata.schema' not in sys.modules:
        sys.modules['backend.handlers.metadata.schema'] = MockModule()
