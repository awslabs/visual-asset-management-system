"""Asset bucket registrations: the listing both `database list-buckets` and `bucket list` page through,
their text views, and the wait of `bucket validate --wait`.

The listing is GET /buckets (every deployment). The registration routes (POST /buckets/register,
/buckets/{bucketId}, /buckets/{bucketId}/validate) exist only when
app.assetBuckets.runtimeRegistration.enabled is true. Every state shown here is the one the API
returned: the CLI never decides whether a registration may be read, changed or enabled.
"""

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..constants import (
    BUCKET_CHECK_FAIL,
    BUCKET_CHECK_NOT_RUN,
    BUCKET_CHECK_NOT_RUN_REASON,
    BUCKET_CHECK_PASS,
    BUCKET_CHECK_TO_PASS,
    BUCKET_CHECK_WARN,
    BUCKET_QUERY_SHOW_DISCONNECTED,
    BUCKET_QUERY_SHOW_INACTIVE,
    BUCKET_VALIDATION_FAILED,
    BUCKET_VALIDATION_PASSED,
    BUCKET_VALIDATION_POLL_INTERVAL_SECONDS,
    BUCKET_VALIDATION_RUNNING,
    RUNTIME_BUCKETS_DISABLED_MESSAGE,
    RUNTIME_BUCKETS_DISABLED_OR_UNSUPPORTED_MESSAGE,
    RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE,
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
    """The GET /buckets query parameters of the listing options.

    `show_inactive` also sends showDisconnected: a server of this version reads showInactive as a superset of
    it (the answer is the same), and a server from before showInactive ignores that parameter, so it still
    lists the disconnected registrations `--show-inactive` promises.
    """
    params: Dict[str, str] = {}
    if show_disconnected or show_inactive:
        params[BUCKET_QUERY_SHOW_DISCONNECTED] = 'true'
    if show_inactive:
        params[BUCKET_QUERY_SHOW_INACTIVE] = 'true'
    return params


def runtime_buckets_off_message(profile_manager) -> str:
    """What a `bucket` registration command says when the profile's feature list lacks RUNTIMEBUCKETS: the
    switch is off (the deployment answered the run-time bucket field at sign-in), the deployment's VAMS
    version does not support it (it did not), or either one (the sign-in recorded neither)."""
    try:
        reported = profile_manager.reports_runtime_bucket_registration()
    except Exception:
        reported = None
    if reported is True:
        return RUNTIME_BUCKETS_DISABLED_MESSAGE
    if reported is False:
        return RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE
    return RUNTIME_BUCKETS_DISABLED_OR_UNSUPPORTED_MESSAGE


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


# The labels the `bucket` commands print for the API's values, as the web's Bucket Management page shows them
# (web/src/features/buckets/constants.ts); `--json-output` keeps the values. A value the CLI does not know is
# printed as it is.
SOURCE_LABELS = {"static": "Deployment configuration", "runtime": "Added at run time"}
STATUS_LABELS = {"active": "Active", "pending": "Pending", "disabled": "Disabled", "disconnected": "Disconnected"}
RUN_STATE_LABELS = {BUCKET_VALIDATION_RUNNING: "Running", BUCKET_VALIDATION_PASSED: "Passed",
                    BUCKET_VALIDATION_FAILED: "Failed"}
CHECK_RESULT_LABELS = {BUCKET_CHECK_PASS: "Passed", BUCKET_CHECK_FAIL: "Failed", BUCKET_CHECK_WARN: "Warning",
                       BUCKET_CHECK_NOT_RUN: "Not run"}


def _parse_time(value: Any) -> Optional[datetime]:
    """An ISO 8601 timestamp of the API (`Z` or an offset; one without either is read as UTC), or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def time_text(value: Any) -> Optional[str]:
    """A timestamp as every `bucket` command prints it, `2026-12-25 04:10:14 UTC` (the web report's form), or
    None when it is not a timestamp."""
    parsed = _parse_time(value)
    return parsed.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC') if parsed else None


# ----- The history line (the web's `historyLine`, web/src/features/buckets/bucketRegistrations.ts) -----
# The same rule as the web page: one step for each `transitions` entry that names one, oldest first, then the
# row's timestamps for the steps the trimmed entries no longer hold. The shared cases in
# backend/tests/fixtures/bucketHistoryLines.json hold the web and the CLI to one answer.

HISTORY_TEXT = {
    "addedByDeployment": "added by the deployment",
    "registeredAtRunTime": "added at run time",
    "registered": "registered",
    "revived": "brought back at run time",
    "activated": "enabled",
    "adopted": "adopted by the deployment",
    "retiredConfiguration": "removed from the deployment configuration",
    "addedAgainByDeployment": "added again by the deployment",
    "adoptionRolledBack": "returned to run time by a rollback",
    "retiredRuntime": "deleted",
}
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_CONFIGURED = "static:active"
_RUNTIME_PENDING = "runtime:pending"
_RUNTIME_ACTIVE = "runtime:active"


def _ends_disconnected(label: Any) -> bool:
    return isinstance(label, str) and label.endswith(":disconnected")


def _is_configuration_row(bucket: Dict[str, Any]) -> bool:
    return (bucket.get('source') or 'static') != 'runtime'


def _ms(value: Any) -> Optional[int]:
    """A timestamp in whole milliseconds (the web compares instants by `Date.parse`)."""
    parsed = _parse_time(value)
    if parsed is None:
        return None
    return (parsed - _EPOCH) // timedelta(milliseconds=1)


def _transition_step(entry: Dict[str, Any], bucket: Dict[str, Any],
                     awaiting_enable: bool) -> Optional[Tuple[str, str]]:
    """The (kind, text) of one `transitions` entry, or None for a change the line does not name."""
    source = entry.get('from') if isinstance(entry.get('from'), str) else ""
    target = entry.get('to') if isinstance(entry.get('to'), str) else ""
    if source == "none" and target == _CONFIGURED:
        return ("created", HISTORY_TEXT["addedByDeployment"]) if entry.get('by') == "deployment" else None
    if target == _RUNTIME_PENDING and source == "none":
        return ("registration", HISTORY_TEXT["registeredAtRunTime"] if _is_configuration_row(bucket)
                else HISTORY_TEXT["registered"])
    if target == _RUNTIME_PENDING and _ends_disconnected(source):
        return "registration", HISTORY_TEXT["revived"]
    if target == _RUNTIME_ACTIVE and source == _RUNTIME_PENDING and awaiting_enable:
        return "enabled", HISTORY_TEXT["activated"]
    if target == _CONFIGURED and source.startswith("runtime:"):
        return "adopted", HISTORY_TEXT["adopted"]
    if target == _CONFIGURED and _ends_disconnected(source) and source.startswith("static:"):
        return "returned", HISTORY_TEXT["addedAgainByDeployment"]
    if source.startswith("static:") and target.startswith("runtime:"):
        return "rolledBack", HISTORY_TEXT["adoptionRolledBack"]
    if _ends_disconnected(target) and not _ends_disconnected(source):
        return ("left", HISTORY_TEXT["retiredConfiguration"] if target.startswith("static:")
                else HISTORY_TEXT["retiredRuntime"])
    return None


def history_steps(bucket: Dict[str, Any]) -> List[Tuple[str, str]]:
    """The registration's history, oldest first, as (text, UTC day) pairs."""
    steps: List[Tuple[int, str, str, str]] = []

    def add(value: Any, kind: str, text: str) -> None:
        at = _ms(value)
        if at is not None:
            steps.append((at, kind, text, (_EPOCH + timedelta(milliseconds=at)).strftime('%Y-%m-%d')))

    transitions = bucket.get('transitions')
    entries = [entry for entry in (transitions if isinstance(transitions, list) else []) if isinstance(entry, dict)]
    awaiting_enable = False
    for entry in reversed(entries):
        step = _transition_step(entry, bucket, awaiting_enable)
        if step:
            add(entry.get('at'), *step)
        if step and step[0] == "registration":
            awaiting_enable = True
        if entry.get('to') == _RUNTIME_ACTIVE or _ends_disconnected(entry.get('to')):
            awaiting_enable = False

    def fallback(value: Any, kind: str, text: str) -> None:
        at = _ms(value)
        if not any(step[1] == kind and step[0] == at for step in steps):
            add(value, kind, text)

    registered_text = (HISTORY_TEXT["registeredAtRunTime"] if _is_configuration_row(bucket)
                       else HISTORY_TEXT["registered"])
    fallback(bucket.get('createdAt'), "registration", registered_text)
    registered, activated = _ms(bucket.get('registeredAt')), _ms(bucket.get('activatedAt'))
    fallback(bucket.get('registeredAt'), "registration",
             HISTORY_TEXT["revived"] if registered is not None and activated is not None and activated < registered
             else registered_text)
    fallback(bucket.get('activatedAt'), "enabled", HISTORY_TEXT["activated"])
    fallback(bucket.get('adoptedAt'), "adopted", HISTORY_TEXT["adopted"])
    fallback(bucket.get('retiredAt'), "left", HISTORY_TEXT["retiredConfiguration"] if _is_configuration_row(bucket)
             else HISTORY_TEXT["retiredRuntime"])
    # sorted() is stable: steps of one instant keep the entries' order, then the timestamps'.
    return [(text, day) for _, _, text, day in sorted(steps, key=lambda step: step[0])]


def history_line(bucket: Dict[str, Any]) -> Optional[str]:
    """The registration's history in one line, as the web shows it ("Registered on 2027-01-05, enabled on
    2027-01-06"), or None when the row records none."""
    steps = history_steps(bucket)
    if not steps:
        return None
    parts = []
    for index, (text, day) in enumerate(steps):
        parts.append(f"{text[:1].upper() + text[1:] if index == 0 else text} on {day}")
    return ", ".join(parts)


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
    # from an earlier release carries neither. `database list-buckets` keeps the values it has always printed;
    # the `bucket` commands print the web page's labels.
    source = bucket.get('source') or 'static'
    status = bucket.get('status') or 'active'
    if detailed:
        source = SOURCE_LABELS.get(source, source)
        status = STATUS_LABELS.get(status, status)
    lines.append(f"{indent}Source: {source}")
    lines.append(f"{indent}Status: {status}")
    # The folder layout of new assets under the prefix and the direct-write settings; a response from an
    # earlier release carries none, which is the {assetId} layout creating assets and not databases.
    lines.append(f"{indent}Asset Layout: {bucket.get('assetLayout') or '{assetId}'}")
    lines.append(f"{indent}Create Assets For Direct Writes: "
                 f"{'No' if bucket.get('autoCreateAssets') is False else 'Yes'}")
    lines.append(f"{indent}Create Databases For Direct Writes: {_yes_no(bucket.get('autoCreateDatabases'))}")
    if not detailed:
        return lines
    lines.append(f"{indent}Fallback Database: {bucket.get('defaultSyncDatabaseId') or 'N/A'}")
    # A server from before the field answers none: it tags synced objects unless the configuration says no, and
    # this version's server reads a row without the field the same way, so only an explicit false is "No".
    lines.append(f"{indent}Tag Synced Objects: {'No' if bucket.get('tagSyncedObjects') is False else 'Yes'}")
    # The customer managed key the registration validates the bucket's encryption against; a server from before
    # the field does not report it, which is not the same as no key.
    if 'bucketKmsKeyArn' in bucket:
        lines.append(f"{indent}KMS Key: {bucket.get('bucketKmsKeyArn') or 'none (SSE-S3)'}")
    else:
        lines.append(f"{indent}KMS Key: not reported")
    # A second row of the same bucket and prefix: a change through either id applies to both.
    if bucket.get('duplicateOfBucketId'):
        lines.append(f"{indent}Duplicate Of: {bucket.get('duplicateOfBucketId')}")
    if bucket.get('description'):
        lines.append(f"{indent}Description: {bucket.get('description')}")
    # The web's history line; `--json-output` keeps the timestamps and every `transitions` entry.
    history = history_line(bucket)
    if history:
        lines.append(f"{indent}History: {history}")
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


_RESULT_MARKS = {BUCKET_CHECK_PASS: "✓", BUCKET_CHECK_FAIL: "✗", BUCKET_CHECK_WARN: "!", BUCKET_CHECK_NOT_RUN: "–"}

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
    # The one check of a run that stopped on an unexpected error.
    "run": "Validation run",
}


def check_name(check_id: Any) -> str:
    """`<label> (<id>)` for a check the CLI knows, else the id."""
    check_id = str(check_id) if check_id is not None else "?"
    label = CHECK_LABELS.get(check_id)
    return f"{label} ({check_id})" if label else check_id


def check_label(check_id: Any) -> str:
    """A check's label alone (the summary and the failure line), else its id."""
    check_id = str(check_id) if check_id is not None else "?"
    return CHECK_LABELS.get(check_id, check_id)


def check_result(check: Dict[str, Any]) -> str:
    """A check's result as the CLI reads it: `notRun` for a check that did not run, also when a server from before
    that value answers it as `fail` with the fixed not-run reason; else the API's result."""
    result = check.get('result')
    if result == BUCKET_CHECK_FAIL and check.get('reason') == BUCKET_CHECK_NOT_RUN_REASON:
        return BUCKET_CHECK_NOT_RUN
    return str(result) if result is not None else "?"


def failed_checks(validation: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The checks of a run that failed (only `fail`; a check that did not run is not a failure)."""
    checks = (validation or {}).get('checks') if isinstance(validation, dict) else None
    return [check for check in checks or [] if isinstance(check, dict) and check_result(check) == BUCKET_CHECK_FAIL]


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def validation_summary(validation: Optional[Dict[str, Any]]) -> Optional[str]:
    """One line that names the failed checks and counts those that did not run, or None when none failed."""
    failed = failed_checks(validation)
    if not failed:
        return None
    checks = (validation or {}).get('checks') or []
    not_run = [check for check in checks if isinstance(check, dict) and check_result(check) == BUCKET_CHECK_NOT_RUN]
    line = (f"{_count(len(failed), 'check', 'checks')} failed: "
            f"{', '.join(check_label(check.get('check')) for check in failed)}.")
    if not_run:
        line += f" {_count(len(not_run), 'check', 'checks')} did not run because of {'it' if len(failed) == 1 else 'them'}."
    return line


def validation_lines(validation: Optional[Dict[str, Any]], indent: str = "  ") -> List[str]:
    """The text lines of a registration's latest validation run (`validation`), checks in run order."""
    if not isinstance(validation, dict) or not validation.get('runId'):
        return [f"{indent}No validation run yet. Start one with 'vamscli bucket validate'."]
    state = validation.get('state', 'N/A')
    lines = [
        f"{indent}Run ID: {validation.get('runId')}",
        f"{indent}State: {RUN_STATE_LABELS.get(state, state)}",
    ]
    if validation.get('startedAt'):
        lines.append(f"{indent}Started: {time_text(validation.get('startedAt')) or validation.get('startedAt')}")
    if validation.get('finishedAt'):
        lines.append(f"{indent}Finished: {time_text(validation.get('finishedAt')) or validation.get('finishedAt')}")
    if validation.get('current') is False and validation.get('state') != BUCKET_VALIDATION_RUNNING:
        lines.append(f"{indent}Current: No (the settings changed after this run; it does not enable the "
                     "registration)")
    summary = validation_summary(validation)
    if summary:
        lines.append(f"{indent}Summary: {summary}")
    checks = validation.get('checks') or []
    if checks:
        lines.append(f"{indent}Checks:")
    for check in checks:
        if not isinstance(check, dict):
            continue
        result = check_result(check)
        mark = _RESULT_MARKS.get(result, "?")
        text = f"{indent}  {mark} {check_name(check.get('check'))}: {CHECK_RESULT_LABELS.get(result, result)}"
        if check.get('reason'):
            text += f" - {check.get('reason')}"
        lines.append(text)
        # What the bucket needs, under a check to act on: a failure or a warning (a check that did not run
        # waits on the failed one, and a passed one needs nothing).
        to_pass = BUCKET_CHECK_TO_PASS.get(str(check.get('check'))) \
            if result in (BUCKET_CHECK_FAIL, BUCKET_CHECK_WARN) else None
        if to_pass:
            lines.append(f"{indent}    To pass: {to_pass}")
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
                               on_progress: Optional[Callable[[Optional[str], float], None]] = None,
                               poll_interval: float = BUCKET_VALIDATION_POLL_INTERVAL_SECONDS,
                               sleep: Optional[Callable[[float], None]] = None,
                               clock: Optional[Callable[[], float]] = None) -> Dict[str, Any]:
    """Read the registration until its validation run `run_id` ends, and return the registration.
    `on_progress(state, elapsed_seconds)` is called after each read that finds the run still going.

    Raises:
        BucketValidationFailedError: The run ended `failed` (a run that could not start is failed at
            once with the one check `start`)
        BucketRegistrationConflictError: A newer run replaced this one (its result is not written)
        BucketValidationTimeoutError: `timeout` seconds passed first (the run keeps going)
    """
    sleep = sleep or _sleep
    clock = clock or _now
    started = clock()
    deadline = started + max(0.0, float(timeout))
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
                failed = [check_label(check.get('check')) for check in failed_checks(validation)]
                raise BucketValidationFailedError(
                    f"Validation run '{run_id}' of bucket '{bucket_id}' failed"
                    + (f": {', '.join(failed)}" if failed else ""),
                    bucket_id, validation)
            return bucket
        now = clock()
        remaining = deadline - now
        if on_progress and remaining > 0:
            on_progress(state, now - started)
        if remaining <= 0:
            raise BucketValidationTimeoutError(
                f"Validation run '{run_id}' of bucket '{bucket_id}' is still {state or 'not recorded'} after "
                f"{int(timeout)} seconds; it keeps running. Check it with 'vamscli bucket get -b {bucket_id}'",
                bucket_id, run_id, state)
        sleep(min(poll_interval, remaining))
