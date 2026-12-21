# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Harness for the compliance handler suite.

The root harness replaces `common` and `handlers` with mock packages, so the two REAL compliance
packages (`common.compliance`, `handlers.compliance`) are registered here as package objects whose
`__path__` points at the source tree -- the same way `tests/conftest.py` registers
`common.workflows`. Every test module imports the handlers under the `handlers.compliance.*` /
`common.compliance.*` names the production code itself uses, so a patch on
`handlers.compliance.complianceEvaluationStore` reaches the one module instance every handler holds
(importing the same file under `backend.backend.handlers.compliance.*` would create a second module
object that no handler reads).

Env vars the evaluation store and the workflow callback resolve at import and that the root harness
leaves unset are seeded here with `setdefault`, using the SAME values the workflow suites setdefault
and assert on: this directory is collected before `tests/handlers/workflows/`, so a different value
here would pre-empt theirs.

Shared event builders and stand-ins live in `_harness.py` next to this file.
"""

import functools
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

_BACKEND_SOURCE = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend"))

for _package_name, _source_parts in (
    ("common.compliance", ("common", "compliance")),
    ("handlers.compliance", ("handlers", "compliance")),
):
    if _package_name not in sys.modules:
        _package = types.ModuleType(_package_name)
        _package.__path__ = [os.path.join(_BACKEND_SOURCE, *_source_parts)]
        _package.__package__ = _package_name
        sys.modules[_package_name] = _package
    _parent_name, _child_name = _package_name.split(".")
    setattr(sys.modules[_parent_name], _child_name, sys.modules[_package_name])

for _key, _value in {
    "PIPELINE_EXECUTIONS_STORAGE_TABLE_NAME": "t-pexec",
    "PIPELINE_EXECUTION_OUTPUT_RESULTS_STORAGE_TABLE_NAME": "t-or",
    # The execution rows a failed rule's reason is read from and authorized against.
    "WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME": "t-exec-v2",
    "WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME": "t-wf-inputs",
    "WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME": "t-wf-cfg",
}.items():
    os.environ.setdefault(_key, _value)

# The evaluation store, the trigger and the cascade executor import the notifications module lazily
# (`from handlers.compliance.complianceNotifications import ...` inside the function that fires the
# notification). Load it once under that name so the autouse fixture below can stub its clients
# before the lazy import resolves it, rather than letting the first quarantine verdict build real
# boto3 clients mid-test.
import handlers.compliance.complianceNotifications as _notifications  # noqa: E402


@pytest.fixture(autouse=True)
def _no_pending_denials():
    """Start and end each test with an empty denial queue. `assetAccess` queues the asset denials of a
    request at module level and the handler flushes them; a test that decides access without a handler
    leaves its denials queued, and the next test's flush counted them as its own (#1514)."""
    from common.compliance import assetAccess as _asset_access

    _asset_access._PENDING_DENIALS.clear()
    yield
    _asset_access._PENDING_DENIALS.clear()


@pytest.fixture(autouse=True)
def notifications_aws():
    """Stub the notifications module's DynamoDB and SNS clients for every test in this directory, so a
    quarantine verdict or a cascade completion publishes to a mock rather than reaching AWS. Yields
    the two mocks so a test can script the asset-topic lookup and assert on the publish.

    The subscriber check made before the publish (`clear_recipients`) is stubbed too, answering one
    subscriber still notified, so a test of when a notification fires is not also a test of who may
    receive it. `test_complianceNotificationRecipients.py` runs the real check."""
    dynamodb_client = MagicMock(name="notifications.dynamodb_client")
    dynamodb_client.query.return_value = {"Items": []}
    sns_client = MagicMock(name="notifications.sns_client")
    clear_recipients = MagicMock(name="notifications.clear_recipients", return_value=1)
    with patch.object(_notifications, "dynamodb_client", dynamodb_client), \
            patch.object(_notifications, "sns_client", sns_client), \
            patch.object(_notifications, "clear_recipients", clear_recipients):
        yield types.SimpleNamespace(dynamodb_client=dynamodb_client, sns_client=sns_client,
                                    clear_recipients=clear_recipients)


from common.compliance import databaseRetirement as _retirement  # noqa: E402


@pytest.fixture(autouse=True)
def no_database_retirement(request):
    """The table doubles of most tests here model no deleted database: the retirement record of a
    deleted database's compliance move (`databaseRetirement`) is read as absent, so the fence of
    reads and actions on a live id never applies. A test module that drives the move against real
    (moto) tables sets `USES_RETIREMENT_RECORD = True` and reads the record from its tables."""
    if getattr(request.module, "USES_RETIREMENT_RECORD", False):
        yield
        return
    with patch.object(_retirement, "move_in_progress", return_value=False), \
            patch.object(_retirement, "moves_in_progress", return_value={}), \
            patch.object(_retirement, "retirement_states", return_value={}), \
            patch.object(_retirement, "last_deleted_at", return_value=None), \
            patch.object(_retirement, "has_history", return_value=False):
        yield


@pytest.fixture(autouse=True)
def no_binding_apply(request):
    """The table doubles of most tests here hold no apply record of a database binding change
    applied in the background (`complianceBindingApply`, D161): it is read as absent, so no change
    reads as being applied. A test module whose (moto) tables hold the record sets
    `USES_BINDING_APPLY_RECORD = True` and reads it from its tables."""
    if getattr(request.module, "USES_BINDING_APPLY_RECORD", False):
        yield
        return
    from handlers.compliance import complianceBindingApply as binding_apply
    with patch.object(binding_apply, "get_record", return_value=None):
        yield


from common.compliance import listing as _listing  # noqa: E402


def _decided_untimed(page):
    """`page` (`listing.query_page` or `listing.merge_query_page`) with its row decisions timed on a
    clock that does not move, unless the caller passes its own `clock`. `inspect.unwrap` gives the
    helper itself, on its default clock."""
    @functools.wraps(page)
    def untimed(*args, clock=None, **kwargs):
        return page(*args, clock=clock or (lambda: 0.0), **kwargs)
    return untimed


@pytest.fixture(autouse=True)
def untimed_listing_decisions():
    """A listing ends its page once its row decisions took `listing.DEFAULT_DECISION_BUDGET_SECONDS`
    of host time, returning a token. A test here that reads one page expects every row its world
    holds, so a host stall during one decision (a garbage collection, a loaded CI runner) would end
    that page after one row. The decisions are timed on a clock that does not move unless the test
    passes its own `clock`; the budget has its own tests, on injected clocks and on the host clock
    (test_complianceListings_scopedReader)."""
    with patch.object(_listing, "query_page", _decided_untimed(_listing.query_page)), \
            patch.object(_listing, "merge_query_page", _decided_untimed(_listing.merge_query_page)):
        yield
