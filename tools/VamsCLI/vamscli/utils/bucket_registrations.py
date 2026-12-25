"""Asset bucket registrations: the listing both `database list-buckets` and `bucket list` page through,
their text views, and the wait of `bucket validate --wait`.

The listing is GET /buckets (every deployment). The registration routes (POST /buckets/register,
/buckets/{bucketId}, /buckets/{bucketId}/validate) exist only when
app.assetBuckets.runtimeRegistration.enabled is true. Every state shown here is the one the API
returned: the CLI never decides whether a registration may be read, changed or enabled.
"""

import json
import time
from typing import Any, Callable, Dict, List, Optional

from ..constants import (
    BUCKET_QUERY_SHOW_DISCONNECTED,
    BUCKET_QUERY_SHOW_INACTIVE,
    BUCKET_VALIDATION_FAILED,
    BUCKET_VALIDATION_POLL_INTERVAL_SECONDS,
    BUCKET_VALIDATION_RUNNING,
)
from .exceptions import (
    BucketRegistrationConflictError,
    BucketValidationFailedError,
    BucketValidationTimeoutError,
)
from .json_output import output_status

# The most rows `--auto-paginate` gathers when `--max-items` is not given.
DEFAULT_AUTO_PAGINATE_MAX_ITEMS = 10000


def listing_params(show_disconnected: bool = False, show_inactive: bool = False) -> Dict[str, str]:
    """The GET /buckets query parameters of the listing options."""
    params: Dict[str, str] = {}
    if show_disconnected:
        params[BUCKET_QUERY_SHOW_DISCONNECTED] = 'true'
    if show_inactive:
        params[BUCKET_QUERY_SHOW_INACTIVE] = 'true'
    return params


def collect_bucket_listing(api_client, filters: Dict[str, str], page_size: Optional[int],
                           max_items: Optional[int], starting_token: Optional[str], auto_paginate: bool,
                           json_output: bool) -> Dict[str, Any]:
    """One page of GET /buckets, or with `auto_paginate` every page up to `max_items` rows.

    `max_items` is a CLI-side bound (never sent); one page answers the API body `{Items, NextToken}` as
    received, the auto-paginated walk `{Items, totalItems, autoPaginated, pageCount}` plus `note` when
    it stopped at the bound with rows left. The caller has refused `auto_paginate` with
    `starting_token` and dropped `max_items` without `auto_paginate`.
    """
    if not auto_paginate:
        output_status("Retrieving bucket configurations...", json_output)
        params: Dict[str, Any] = dict(filters)
        if page_size:
            params['pageSize'] = page_size
        if starting_token:
            params['startingToken'] = starting_token
        return api_client.list_buckets(params)

    max_total_items = max_items or DEFAULT_AUTO_PAGINATE_MAX_ITEMS
    output_status(f"Retrieving bucket configurations (auto-paginating up to {max_total_items} items)...",
                  json_output)
    all_items: List[Dict[str, Any]] = []
    next_token = None
    total_fetched = 0
    page_count = 0
    has_more_items = False
    while True:
        page_count += 1
        params = dict(filters)
        if page_size:
            params['pageSize'] = page_size
        if next_token:
            params['startingToken'] = next_token
        page_result = api_client.list_buckets(params)

        items = page_result.get('Items', [])
        remaining_slots = max_total_items - total_fetched
        page_had_more = len(items) > remaining_slots
        if page_had_more:
            items = items[:remaining_slots]
        all_items.extend(items)
        total_fetched += len(items)
        if not json_output:
            output_status(f"Fetched {total_fetched} bucket configurations (page {page_count})...", False)

        next_token = page_result.get('NextToken')
        has_more_items = page_had_more or bool(next_token)
        if not next_token or total_fetched >= max_total_items:
            break

    result: Dict[str, Any] = {
        'Items': all_items,
        'totalItems': len(all_items),
        'autoPaginated': True,
        'pageCount': page_count,
    }
    if total_fetched >= max_total_items and has_more_items:
        result['note'] = f"Reached maximum of {max_total_items} items. More items may be available."
    return result


def _yes_no(value: Any) -> str:
    return 'Yes' if value is True else 'No'


def history_line(bucket: Dict[str, Any]) -> Optional[str]:
    """The registration's latest change of kind or state, newest first (`transitions`), or None."""
    transitions = bucket.get('transitions') or []
    if not isinstance(transitions, list) or not transitions or not isinstance(transitions[0], dict):
        return None
    latest = transitions[0]
    return (f"{latest.get('from', '?')} -> {latest.get('to', '?')} at {latest.get('at', '?')} "
            f"by {latest.get('by', '?')}")


def bucket_lines(bucket: Dict[str, Any], indent: str = "", detailed: bool = False) -> List[str]:
    """The text lines of one registration. `detailed` adds the fields of a run-time registration (the
    `bucket` commands); `database list-buckets` keeps the lines it has always printed."""
    lines = [
        f"{indent}ID: {bucket.get('bucketId', 'N/A')}",
        f"{indent}Name: {bucket.get('bucketName', 'N/A')}",
        f"{indent}Base Assets Prefix: {bucket.get('baseAssetsPrefix', 'N/A')}",
        # A bucket may be in another Region (or account) than the deployment; a row that carries neither is
        # in the deployment Region and account.
        f"{indent}Region: {bucket.get('bucketRegion') or 'deployment Region'}",
    ]
    if bucket.get('bucketAccountId'):
        lines.append(f"{indent}Account: {bucket.get('bucketAccountId')}")
    # S3 Transfer Acceleration status; only a real true counts, so a row without the field is not accelerated.
    lines.append(f"{indent}Accelerated: {_yes_no(bucket.get('isAccelerated'))}")
    # The default bucket houses pipeline template data and execution run I/O, so call it out rather than
    # leaving the operator to infer it.
    lines.append(f"{indent}VAMS Default Bucket: {'Yes' if bucket.get('isDefault') else 'No'}")
    # Where the registration comes from (static: the deployment's configuration) and its state; a response
    # from an earlier release carries neither.
    lines.append(f"{indent}Source: {bucket.get('source') or 'static'}")
    lines.append(f"{indent}Status: {bucket.get('status') or 'active'}")
    # The folder layout of new assets under the prefix and the direct-write settings; a response from an
    # earlier release carries none, which is the {assetId} layout creating assets and not databases.
    lines.append(f"{indent}Asset Layout: {bucket.get('assetLayout') or '{assetId}'}")
    lines.append(f"{indent}Create Assets For Direct Writes: "
                 f"{'No' if bucket.get('autoCreateAssets') is False else 'Yes'}")
    lines.append(f"{indent}Create Databases For Direct Writes: {_yes_no(bucket.get('autoCreateDatabases'))}")
    if not detailed:
        return lines
    lines.append(f"{indent}Fallback Database: {bucket.get('defaultSyncDatabaseId') or 'N/A'}")
    lines.append(f"{indent}Tag Synced Objects: {_yes_no(bucket.get('tagSyncedObjects'))}")
    # The customer managed key the registration validates the bucket's encryption against.
    lines.append(f"{indent}KMS Key: {bucket.get('bucketKmsKeyArn') or 'none (SSE-S3)'}")
    # A second row of the same bucket and prefix: a change through either id applies to both.
    if bucket.get('duplicateOfBucketId'):
        lines.append(f"{indent}Duplicate Of: {bucket.get('duplicateOfBucketId')}")
    if bucket.get('description'):
        lines.append(f"{indent}Description: {bucket.get('description')}")
    for label, key in (("Registered", 'registeredAt'), ("First Enabled", 'activatedAt'),
                       ("Adopted By The Deployment", 'adoptedAt'), ("Disconnected", 'retiredAt')):
        if bucket.get(key):
            lines.append(f"{indent}{label}: {bucket.get(key)}")
    latest = history_line(bucket)
    if latest:
        lines.append(f"{indent}Latest Change: {latest}")
    return lines


def format_bucket_listing(data: Dict[str, Any], detailed: bool = False) -> str:
    """The text view of a GET /buckets page or auto-paginated walk."""
    buckets = data.get('Items', [])
    if not buckets:
        return "No bucket configurations found."

    lines: List[str] = []
    if data.get('autoPaginated'):
        lines.append(f"\nAuto-paginated: Retrieved {data.get('totalItems', 0)} items in "
                     f"{data.get('pageCount', 0)} page(s)")
        if data.get('note'):
            lines.append(f"⚠️  {data['note']}")
        lines.append("")

    lines.append(f"Found {len(buckets)} bucket configuration(s):")
    lines.append("-" * 80)
    for bucket in buckets:
        lines.extend(bucket_lines(bucket, detailed=detailed))
        lines.append("-" * 80)

    if not data.get('autoPaginated') and data.get('NextToken'):
        lines.append(f"\nNext token: {data['NextToken']}")
        lines.append("Use --starting-token to get the next page")
    return '\n'.join(lines)


_RESULT_MARKS = {"pass": "✓", "fail": "✗", "warn": "!"}

# A check's name as the text output shows it, with its id (the JSON output and the docs use the id). The web
# report uses the same names; an id the CLI does not know is shown as it is.
CHECK_LABELS = {
    "start": "Run start",
    "ownerAndRegion": "Owner and Region",
    "versioning": "Versioning",
    "encryption": "Encryption",
    "notPublic": "Not public",
    "layout": "Layout",
    "probeReadWrite": "Read and write test",
    "prefixScope": "Prefix scope",
    "canaryDenied": "Untagged role refused",
    "events": "Events",
    "cors": "CORS",
    "location": "Location",
    "accessLogging": "Access logging",
    "bucketPolicy": "Bucket policy",
}


def check_name(check_id: Any) -> str:
    """`<label> (<id>)` for a check the CLI knows, else the id."""
    check_id = str(check_id) if check_id is not None else "?"
    label = CHECK_LABELS.get(check_id)
    return f"{label} ({check_id})" if label else check_id


def validation_lines(validation: Optional[Dict[str, Any]], indent: str = "  ") -> List[str]:
    """The text lines of a registration's latest validation run (`validation`), checks in run order."""
    if not isinstance(validation, dict) or not validation.get('runId'):
        return [f"{indent}No validation run yet. Start one with 'vamscli bucket validate'."]
    lines = [
        f"{indent}Run ID: {validation.get('runId')}",
        f"{indent}State: {validation.get('state', 'N/A')}",
    ]
    if validation.get('startedAt'):
        lines.append(f"{indent}Started: {validation.get('startedAt')}")
    if validation.get('finishedAt'):
        lines.append(f"{indent}Finished: {validation.get('finishedAt')}")
    if validation.get('current') is False and validation.get('state') != BUCKET_VALIDATION_RUNNING:
        lines.append(f"{indent}Current: No (the settings changed after this run; it does not enable the "
                     "registration)")
    checks = validation.get('checks') or []
    if checks:
        lines.append(f"{indent}Checks:")
    for check in checks:
        if not isinstance(check, dict):
            continue
        result = check.get('result', '?')
        mark = _RESULT_MARKS.get(result, "?")
        text = f"{indent}  {mark} {check_name(check.get('check'))}: {result}"
        if check.get('reason'):
            text += f" - {check.get('reason')}"
        lines.append(text)
    return lines


def format_bucket_detail(bucket: Dict[str, Any]) -> str:
    """The text view of one registration (GET /buckets/{bucketId}) with its latest validation run."""
    lines = ["Bucket Registration:"]
    lines.extend(bucket_lines(bucket, indent="  ", detailed=True))
    lines.append("Validation:")
    lines.extend(validation_lines(bucket.get('validation'), indent="  "))
    return '\n'.join(lines)


def _json_block(value: Any, indent: str) -> List[str]:
    return [indent + line for line in json.dumps(value, indent=2).splitlines()]


def format_bucket_access_policy(data: Dict[str, Any]) -> str:
    """The text view of GET /buckets/{bucketId}/accessPolicy: each document in full, so it can be copied, with
    the steps that apply it and the notes. `--json-output` gives the same answer as JSON."""
    location = f"{data.get('bucketName', '')}/{(data.get('baseAssetsPrefix') or '/').lstrip('/')}"
    lines = [f"Access policy for {location} ({data.get('bucketRegion', '-')}), bucket ID {data.get('bucketId', '-')}",
             "", "Bucket policy:"]
    fits = "fits" if data.get('bucketPolicyFits') else "does NOT fit"
    lines.append(f"  {data.get('bucketPolicySizeBytes', '?')} of {data.get('bucketPolicySizeLimitBytes', '?')} bytes "
                 f"({fits} the bucket policy limit on its own; the bucket's other statements count too). "
                 f"Statement ids start with {data.get('statementIdPrefix', 'Vams')}.")
    lines.extend(_json_block(data.get('bucketPolicy') or {}, "  "))
    lines.extend(f"  - {step}" for step in data.get('bucketPolicySteps') or [])
    lines.extend(["", "Key policy statements:"])
    key_statements = data.get('keyPolicyStatements') or []
    if key_statements:
        lines.extend(_json_block(key_statements, "  "))
        lines.extend(f"  - {step}" for step in data.get('keyPolicySteps') or [])
    else:
        lines.append("  none (the registration names no customer managed key)")
    event_bridge = data.get('eventBridge') or {}
    lines.extend(["", "Amazon EventBridge:"])
    lines.extend(_json_block(event_bridge.get('notificationConfigurationEntry') or {}, "  "))
    lines.extend(f"  - {step}" for step in event_bridge.get('steps') or [])
    cors = data.get('cors') or {}
    lines.extend(["", "CORS rule:"])
    if cors.get('corsRule'):
        lines.extend(_json_block(cors['corsRule'], "  "))
    lines.extend(f"  - {step}" for step in cors.get('steps') or [])
    notes = data.get('notes') or []
    if notes:
        lines.extend(["", "Notes:"])
        lines.extend(f"  - {note}" for note in notes)
    return '\n'.join(lines)


def _sleep(seconds: float) -> None:
    """The wait between two reads (a module function, so a test replaces it without touching `time`)."""
    time.sleep(seconds)


def _now() -> float:
    """The clock of the wait's deadline (a module function, so a test replaces it)."""
    return time.monotonic()


def wait_for_bucket_validation(api_client, bucket_id: str, run_id: str, timeout: float,
                               on_update: Optional[Callable[[Dict[str, Any]], None]] = None,
                               poll_interval: float = BUCKET_VALIDATION_POLL_INTERVAL_SECONDS,
                               sleep: Optional[Callable[[float], None]] = None,
                               clock: Optional[Callable[[], float]] = None) -> Dict[str, Any]:
    """Read the registration until its validation run `run_id` ends, and return the registration.

    Raises:
        BucketValidationFailedError: The run ended `failed` (a run that could not start is failed at
            once with the one check `start`)
        BucketRegistrationConflictError: A newer run replaced this one (its result is not written)
        BucketValidationTimeoutError: `timeout` seconds passed first (the run keeps going)
    """
    sleep = sleep or _sleep
    clock = clock or _now
    deadline = clock() + max(0.0, float(timeout))
    while True:
        bucket = api_client.get_bucket(bucket_id)
        validation = bucket.get('validation') if isinstance(bucket, dict) else None
        validation = validation if isinstance(validation, dict) else {}
        if on_update:
            on_update(bucket)
        current_run = validation.get('runId')
        if current_run and current_run != run_id:
            raise BucketRegistrationConflictError(
                f"Validation run '{run_id}' of bucket '{bucket_id}' was replaced by a newer run "
                f"'{current_run}', whose result is the one recorded. Check it with "
                f"'vamscli bucket get -b {bucket_id}'")
        state = validation.get('state')
        if current_run == run_id and state and state != BUCKET_VALIDATION_RUNNING:
            if state == BUCKET_VALIDATION_FAILED:
                failed = [c.get('check') for c in validation.get('checks') or []
                          if isinstance(c, dict) and c.get('result') == 'fail']
                raise BucketValidationFailedError(
                    f"Validation run '{run_id}' of bucket '{bucket_id}' failed"
                    + (f": {', '.join(str(name) for name in failed)}" if failed else ""),
                    bucket_id, validation)
            return bucket
        remaining = deadline - clock()
        if remaining <= 0:
            raise BucketValidationTimeoutError(
                f"Validation run '{run_id}' of bucket '{bucket_id}' is still {state or 'not recorded'} after "
                f"{int(timeout)} seconds; it keeps running. Check it with 'vamscli bucket get -b {bucket_id}'",
                bucket_id, run_id, state)
        sleep(min(poll_interval, remaining))
