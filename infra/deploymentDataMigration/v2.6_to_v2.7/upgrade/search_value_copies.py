# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``searchValueCopies`` step of the v2.6 to v2.7 migration (#1302).

From v2.7 the asset and file indexers write each document's metadata and attribute values, lower-cased, into
two plain keyword array fields (``txt_md_values`` on both indexes, ``txt_ab_values`` on the file index), and a
keyword search matches a "contains" term against them ignoring case. A flat_object ``_value`` field cannot be
searched ignoring case on OpenSearch 3.x, so the lower-cased copy is the one way that works on every engine.

Two things have to happen on a deployment that already holds data:

1. The two fields have to exist in the indexes' mappings. The search-index custom resource of the CDK
   deployment adds them to an existing index on every deploy (a mapping update that only adds fields, never
   changes one), so this needs nothing from the operator once the v2.7 deploy has finished. Check that the
   deploy's custom resource did not report ``value-copy fields NOT added`` (the README says where).
2. Every existing document has to be written again, so it carries the copy. Until then a keyword search keeps
   matching metadata and attribute values case-sensitively, as before (the old clauses stay in the query), and
   finds a value that differs only in case in the documents re-indexed so far.

This step does the second part: it invokes the deployed OpenSearch reindexer (``crOsReindexer``), which reads
the assets and files from Amazon DynamoDB and Amazon S3 and re-sends them through the indexers. It is the
reindexer ``tools/reindex_utility.py`` invokes, with the same payload, and is idempotent: a repeat writes the
same documents again. A dry run (the default) asks the reindexer to count and writes nothing. The step is
skipped, successfully, on a deployment without OpenSearch (the reindexer is not published there).

Standard library and boto3 only; it imports no backend code.
"""

import json
import time
from typing import Dict, NamedTuple, Optional

from botocore.exceptions import ClientError, ReadTimeoutError

STEP = 'searchValueCopies'
SKIPPED_NO_OPENSEARCH = "skipped: OpenSearch is not enabled (no OpenSearch reindexer is published)"


class ValueCopiesPlan(NamedTuple):
    action: str  # 'run' | 'skip' | 'error'
    function_name: Optional[str] = None
    reason: Optional[str] = None


def plan_search_value_copies(published_reindexer: Optional[str], override: Optional[str]) -> ValueCopiesPlan:
    """The OpenSearch reindexer to invoke: the config override, else the name the deployment publishes under
    ``lambdaFunctions/crOsReindexer``. None of the two means OpenSearch is not enabled, and the step is skipped."""
    name = override or published_reindexer
    if not name:
        return ValueCopiesPlan('skip', reason=SKIPPED_NO_OPENSEARCH)
    return ValueCopiesPlan('run', function_name=name)


def build_reindexer_payload(dry_run: bool, limit: Optional[int] = None) -> Dict:
    """The reindexer's direct-invoke payload (the one ``tools/reindex_utility.py`` sends): both indexes, the
    existing documents overwritten in place (no ``clear_indexes``, so search keeps answering during the run)."""
    # refresh_location_index: the reindexer reads the location index's marker uncached, because the marker is written
    # seconds before this call and a warm container may hold a cached "not ready" (#2388)
    payload = {'operation': 'both', 'dry_run': bool(dry_run), 'clear_indexes': False, 'refresh_location_index': True}
    if limit is not None:
        payload['limit'] = int(limit)
    return payload


def _summarize(body: Dict) -> str:
    results = (body or {}).get('results') or {}
    parts = []
    for name in ('assets', 'files'):
        section = results.get(name) or {}
        if section:
            parts.append(f"{name}: total {section.get('total_count', 0)}, "
                         f"success {section.get('success_count', 0)}, failed {section.get('failed_count', 0)}")
    return '; '.join(parts) or 'no per-index results returned'


def run_step(lambda_client, plan: ValueCopiesPlan, dry_run: bool, limit: Optional[int], async_invoke: bool,
             logger) -> Dict:
    """Invoke the reindexer once. Returns ``{'rc': int, 'outcome': str}``; never raises for an AWS error."""
    if plan.action == 'skip':
        logger.info(plan.reason)
        return {'rc': 0, 'outcome': plan.reason}
    if plan.action == 'error':
        logger.error(plan.reason)
        return {'rc': 1, 'outcome': f"failed: {plan.reason}"}

    payload = build_reindexer_payload(dry_run, limit)
    invocation_type = 'Event' if async_invoke else 'RequestResponse'
    logger.info("=" * 80)
    logger.info("VAMS v2.6 -> v2.7 SEARCH VALUE COPIES (re-index existing documents)")
    logger.info(f"Function: {plan.function_name}")
    logger.info(f"Payload: {json.dumps(payload)}   Invocation Type: {invocation_type}")
    logger.info("=" * 80)
    started = time.time()
    try:
        response = lambda_client.invoke(FunctionName=plan.function_name, InvocationType=invocation_type,
                                        Payload=json.dumps(payload))
    except ReadTimeoutError:
        logger.warning("The invocation outlived the client read timeout; the reindexer keeps running. "
                       "Use --async next time, or tools/reindex_utility.py --mode direct for a very large index.")
        return {'rc': 0, 'outcome': "completed: the invocation timed out on the client; the reindexer continues"}
    except ClientError as e:
        message = e.response['Error']['Message']
        logger.error(f"AWS Error ({e.response['Error']['Code']}): {message}")
        return {'rc': 1, 'outcome': f"failed: {message}"}

    if invocation_type == 'Event':
        ok = response.get('StatusCode') == 202
        return {'rc': 0 if ok else 1,
                'outcome': "completed: submitted asynchronously" if ok
                else f"failed: status {response.get('StatusCode')}"}

    out = json.loads(response['Payload'].read())
    if response.get('StatusCode') != 200 or 'FunctionError' in response:
        logger.error(f"Reindexer failed: {json.dumps(out, default=str)[:2000]}")
        return {'rc': 1, 'outcome': f"failed: {response.get('FunctionError') or response.get('StatusCode')}"}
    inner = out.get('statusCode', 200)
    body = json.loads(out['body']) if isinstance(out.get('body'), str) else (out.get('body') or {})
    if inner >= 400:
        logger.error(f"Reindexer answered {inner}: {json.dumps(body, default=str)[:2000]}")
        return {'rc': 1, 'outcome': f"failed: reindexer answered {inner}"}
    summary = _summarize(body)
    logger.info(f"Reindex finished in {time.time() - started:.1f} s: {summary}")
    results = body.get('results') or {}
    failed = sum((results.get(n) or {}).get('failed_count', 0) for n in ('assets', 'files'))
    if failed:
        return {'rc': 1, 'outcome': f"failed: {failed} document(s) could not be re-sent ({summary})"}
    # A part the reindexer did not finish is a partial run even when no document failed: it answers 200 with a
    # `failures` list, and a scan stopped near its time limit sets `aborted` and lists `errors` on the section.
    problems = [str(f) for f in (body.get('failures') or [])]
    if body.get('locationIndexUsed') is False:
        if dry_run:
            logger.warning("The reindexer counted without the asset location index (a dry run before the index "
                           "exists): its counts leave out every asset not stored at {assetId}/.")
        else:
            problems.append("the file walk ran without the asset location index and skipped every file of an "
                            "asset not stored at {assetId}/")
    for name in ('assets', 'files'):
        section = results.get(name) or {}
        if section.get('aborted'):
            problems.append(f"{name} re-index aborted before every document was read")
        problems.extend(f"{name}: {json.dumps(e, default=str) if isinstance(e, (dict, list)) else e}"
                        for e in (section.get('errors') or []))
    if problems:
        for problem in problems:
            logger.error(f"Reindexer reported: {problem}")
        logger.error("Re-run the step: a repeat writes the same documents again and covers what was left.")
        return {'rc': 1, 'outcome': f"failed: the reindexer did not finish ({len(problems)} problem(s); {summary})"}
    return {'rc': 0, 'outcome': ("completed (dry run: nothing re-sent): " if dry_run else "completed: ") + summary}
