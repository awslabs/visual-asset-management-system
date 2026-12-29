# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which audit log groups the audit module resolves when a function starts (#1735).

The asset buckets table populator is a deploy-time function that runs before the deployment publishes its
resource-name parameters: it has no ``VAMS_RESOURCE_PARAM_PREFIX`` and names the one audit group it writes
(``AUDIT_LOG_ACTIONS``) in its environment. Its cold start must log no error for the groups it never writes.
A function with the prefix, or one that names no group, still resolves every group at start.

The tests run the module's import-time pass (``_resolve_audit_log_groups_at_start``) with a resolver that
fails as it does in a function without the prefix, and read what the pass logged.
"""

import os

import pytest

from backend.backend.customLogging import auditLogging
from backend.backend.common.resourceNames import ResourceKeys

EVERY_ENV_NAME = {"VAMS_RESOURCE_PARAM_PREFIX"} | {
    name for key in auditLogging._AUDIT_LOG_GROUP_KEYS for name in key.env_var_names}


class _Resolver:
    """Answers a group named in the environment, and fails like a function without the prefix otherwise."""

    def __init__(self):
        self.asked = []

    def __call__(self, key):
        self.asked.append(key.param_key)
        for name in key.env_var_names:
            if os.environ.get(name):
                return os.environ[name]
        raise KeyError("VAMS_RESOURCE_PARAM_PREFIX")


@pytest.fixture
def start(monkeypatch):
    """Run the import-time pass with `env` as the function's environment; answer (resolver, error lines)."""

    def run(env):
        for name in EVERY_ENV_NAME:
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        resolver = _Resolver()
        errors = []
        monkeypatch.setattr(auditLogging, "get_log_group_name", resolver)
        monkeypatch.setattr(auditLogging, "_audit_log_group_names", {})
        monkeypatch.setattr(auditLogging, "_audit_log_types_by_name", {})
        monkeypatch.setattr(auditLogging.logger, "error", lambda message, *a, **k: errors.append(message))
        pass_at_start = getattr(auditLogging, "_resolve_audit_log_groups_at_start", None)
        if pass_at_start is None:
            # A module without the named pass (before #1735's fix) ran this loop at import.
            for key in auditLogging._AUDIT_LOG_GROUP_KEYS:
                auditLogging._audit_log_group_names[key.param_key] = auditLogging._resolve_audit_log_group(key)
        else:
            pass_at_start()
        return resolver, errors

    return run


@pytest.mark.unit
class TestImportTimeAuditGroups:
    def test_the_populator_start_logs_no_error_and_resolves_its_actions_group(self, start):
        resolver, errors = start({"AUDIT_LOG_ACTIONS": "vams-actions-log"})
        assert errors == []
        assert resolver.asked == ["cloudwatchLogGroups/auditActions"]
        assert auditLogging._audit_log_group(ResourceKeys.AUDIT_LOG_ACTIONS) == "vams-actions-log"
        assert resolver.asked == ["cloudwatchLogGroups/auditActions"]  # a hit makes no lookup

    def test_a_function_without_the_prefix_or_a_named_group_still_resolves_every_group(self, start):
        # [control] The same failing resolver without AUDIT_LOG_ACTIONS: every group is looked up at start
        # and each failure is logged, so a misconfigured function stays visible.
        resolver, errors = start({})
        assert len(resolver.asked) == len(auditLogging._AUDIT_LOG_GROUP_KEYS) == 9
        assert len(errors) == 9 and all("not resolved" in e for e in errors)

    def test_a_function_with_the_prefix_resolves_every_group(self, start):
        resolver, _errors = start({"VAMS_RESOURCE_PARAM_PREFIX": "/vams/example",
                                   "AUDIT_LOG_ACTIONS": "vams-actions-log"})
        assert len(resolver.asked) == len(auditLogging._AUDIT_LOG_GROUP_KEYS)

    def test_a_group_left_out_at_start_is_resolved_on_its_first_write(self, start, monkeypatch):
        resolver, _errors = start({"AUDIT_LOG_ACTIONS": "vams-actions-log"})
        monkeypatch.setenv("AUDIT_LOG_ERRORS", "vams-errors-log")
        assert auditLogging._audit_log_group(ResourceKeys.AUDIT_LOG_ERRORS) == "vams-errors-log"
        assert resolver.asked[-1] == "cloudwatchLogGroups/auditErrors"
