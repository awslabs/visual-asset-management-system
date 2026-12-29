# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The batched, probe-marked authorization denial audit of the permission-check endpoints and of the advisory
decisions an answer carries beside its data.

A permission-check endpoint (``POST /auth/routes``, ``GET /auth/routes/api/allowed``), the audit search's
hidden log groups and the advisory ``permissions`` of the bucket answers (``common/bucketRegistrations``) make
checks the caller did not attempt. Their refusals are written here, never as ordinary denials: each record is
the record ``log_authorization`` writes for a denial plus a fixed ``[probe: <endpoint>]`` segment, and all of
an answer's records go to the authorization log group in as few ``PutLogEvents`` calls as the limits allow.
The endpoint constant is the caller's (``handlers/auth/routes.PROBE_ENDPOINT_*``,
``handlers/audit/auditLogService.PROBE_ENDPOINT_*``, ``common/bucketRegistrations.PROBE_ENDPOINT_*``).
"""

import json

from common.resourceNames import ResourceKeys, get_log_group_name
from customLogging import auditLogging
from customLogging.logger import safeLogger

logger = safeLogger()

# CloudWatch PutLogEvents accepts at most 10,000 events and 1,048,576 bytes per call,
# counting 26 bytes of overhead per event, and rejects the whole batch past either limit.
AUDIT_BATCH_MAX_EVENTS = 10000
AUDIT_BATCH_MAX_BYTES = 1048576
AUDIT_EVENT_OVERHEAD_BYTES = 26


class DenialAuditBatch:
    """Runs the Casbin checks of a bulk route check and batches the denial audit records.

    ``CasbinEnforcer.enforce`` writes one CloudWatch audit record per denial, so evaluating
    every route/method pair costs one synchronous write per denied pair. Checks run here
    against the enforcer's service object and each denial is kept; :meth:`flush` writes them
    through ``_write_batch_to_cloudwatch`` -- the same records, in the same authorization log
    group, one event per denial, each marked with the probe endpoint that made the check.
    """

    def __init__(self, claims, casbin_enforcer, probe_endpoint):
        tokens = claims.get("tokens") or []
        self._claims = claims
        self._user = tokens[0] if tokens else "UNKNOWN"
        self._casbin_enforcer = casbin_enforcer
        self._probe_endpoint = probe_endpoint
        self._denials = []

    def enforce(self, obj, act):
        """Return the Casbin verdict for ``obj``/``act``, keeping a denial for the batch."""
        allowed = self._casbin_enforcer.service_object.enforce(obj, act)
        if not allowed:
            self._denials.append((dict(obj), act))
        return allowed

    def add_denial(self, obj, act):
        """Keep one denial found by a check made elsewhere (a summary of several denied checks)."""
        self._denials.append((dict(obj), act))

    def _denial_record(self, obj, act):
        """One denial record, in the format ``log_authorization`` writes plus the probe marker."""
        return auditLogging.format_authorization_denial_record(
            self._claims, self._probe_endpoint, {"action": act, "obj": obj})

    def flush(self):
        """Write every kept denial, chunked to stay inside the PutLogEvents batch limits."""
        denials, self._denials = self._denials, []
        if not denials:
            return
        # Records not yet handed to the writer; the writer reports the ones it cannot deliver.
        pending = [None] * len(denials)
        try:
            pending = [self._denial_record(obj, act) for obj, act in denials]
            try:
                log_group_name = get_log_group_name(ResourceKeys.AUDIT_LOG_AUTHORIZATION)
            except Exception as e:
                logger.error(f"AUDIT_LOG_AUTHORIZATION resource name not resolved: {e}")
                log_group_name = None
            if not log_group_name:
                auditLogging.report_undelivered_audit_records(
                    ResourceKeys.AUDIT_LOG_AUTHORIZATION, "logGroupUnresolved", pending)
                return
            audit_event = {
                'requestContext': {'authorizer': {'jwt': {'claims': {'sub': self._user}}}}
            }
            # The writer appends the audit event echo to every entry, so it counts against
            # the batch byte budget once per event.
            event_overhead = AUDIT_EVENT_OVERHEAD_BYTES + len(
                f" --- [event: {json.dumps(audit_event)}]".encode('utf-8')
            )
            batches = []
            batch = []
            batch_bytes = 0
            for record in pending:
                record_bytes = len(record.encode('utf-8')) + event_overhead
                if batch and (len(batch) >= AUDIT_BATCH_MAX_EVENTS
                              or batch_bytes + record_bytes > AUDIT_BATCH_MAX_BYTES):
                    batches.append(batch)
                    batch = []
                    batch_bytes = 0
                batch.append(record)
                batch_bytes += record_bytes
            if batch:
                batches.append(batch)
            for batch in batches:
                auditLogging._write_batch_to_cloudwatch(log_group_name, batch, audit_event)
                pending = pending[len(batch):]
        except Exception as e:
            logger.exception(f"Failed to write authorization denial audit records: {e}")
            auditLogging.report_undelivered_audit_records(
                ResourceKeys.AUDIT_LOG_AUTHORIZATION, "unexpectedError", pending)
