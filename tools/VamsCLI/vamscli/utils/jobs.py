"""Helpers of the `vamscli job` commands: building the params object and rendering jobs.

Nothing here decides access. The API answers what the caller may see, create or cancel; the
`capabilities.canCancel` value shown for a job is the API's advisory decision, not one made here.
"""

import json
import os
from typing import Any, Dict, Optional, Tuple

from .exceptions import InvalidJobRequestError


def parse_param(text: str) -> Tuple[str, Any]:
    """Split one ``--param KEY=VALUE``. VALUE is read as JSON when it is valid JSON (``5``, ``true``,
    ``["a"]``, ``{"x": 1}``), otherwise it is the string as typed."""
    key, sep, raw = text.partition('=')
    key = key.strip()
    if not sep or not key:
        raise InvalidJobRequestError(f"--param expects KEY=VALUE, got '{key or text}'")
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw
    return key, value


def load_params_file(path: str) -> Dict[str, Any]:
    """Read a params object from a JSON file (an object). The size limit is the kind's; the API names it."""
    if not os.path.isfile(path):
        raise InvalidJobRequestError(f"Cannot read the params file '{path}'")
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        raise InvalidJobRequestError(f"The params file '{path}' is not readable JSON")
    if not isinstance(data, dict):
        raise InvalidJobRequestError("The params file must hold a JSON object")
    return data


def build_params(params_file: Optional[str], param_options: Tuple[str, ...]) -> Dict[str, Any]:
    """The params object: the file first, then each ``--param`` over it (a repeated key: last wins)."""
    params: Dict[str, Any] = load_params_file(params_file) if params_file else {}
    for option in param_options:
        key, value = parse_param(option)
        params[key] = value
    return params


def _progress_text(job: Dict[str, Any]) -> str:
    text = str(job.get('state', 'UNKNOWN'))
    if job.get('stateReason'):
        text += f" ({job['stateReason']})"
    if job.get('cancelRequestedAt') and job.get('state') in ('QUEUED', 'RUNNING'):
        text += ", cancel requested"
    return text


def format_job(job: Dict[str, Any]) -> str:
    """Text-mode rendering of one job."""
    if not isinstance(job, dict):
        return str(job)
    lines = [
        f"Job ID: {job.get('jobId', 'N/A')}",
        f"Kind: {job.get('kind', 'N/A')} (version {job.get('kindVersion', 'N/A')})",
        f"State: {_progress_text(job)}",
    ]
    if job.get('ownerUserId'):
        lines.append(f"Owner: {job['ownerUserId']}")
    if job.get('databaseId') or job.get('assetId'):
        lines.append(f"Asset: {job.get('databaseId', 'N/A')}/{job.get('assetId', 'N/A')}")
    if job.get('progress'):
        lines.append(f"Progress: {json.dumps(job['progress'], sort_keys=True)}")
    outputs = job.get('outputs') or []
    if outputs:
        lines.append(f"Outputs: {len(outputs)}")
        for output in outputs:
            if isinstance(output, dict):
                label = output.get('name') or output.get('fileName') or output.get('label')
                lines.append(f"  Output ID: {output.get('id', 'N/A')}" + (f"  ({label})" if label else ""))
        for output in outputs:
            if isinstance(output, dict):
                label = output.get('name') or output.get('fileName') or output.get('label')
                lines.append(f"  Output ID: {output.get('id', 'N/A')}" + (f"  ({label})" if label else ""))
    lines.append(f"Created: {job.get('createdAt', 'N/A')}")
    if job.get('endedAt'):
        lines.append(f"Ended: {job['endedAt']}")
    if job.get('expiresAt'):
        lines.append(f"Expires: {job['expiresAt']}")
    capabilities = job.get('capabilities')
    if isinstance(capabilities, dict) and 'canCancel' in capabilities:
        lines.append(f"Can cancel: {'yes' if capabilities['canCancel'] else 'no'}")
    return "\n".join(lines)


def format_job_list(result: Dict[str, Any]) -> str:
    """Text-mode rendering of a job listing."""
    items = result.get('Items', []) if isinstance(result, dict) else []
    if not items:
        return "No jobs found."
    lines = []
    for job in items:
        owner = f"  owner {job['ownerUserId']}" if job.get('ownerUserId') else ""
        lines.append(f"{job.get('jobId', 'N/A')}  {job.get('kind', 'N/A')}  "
                     f"{_progress_text(job)}  {job.get('createdAt', 'N/A')}{owner}")
    if isinstance(result, dict) and result.get('NextToken'):
        lines.append(f"\nMore jobs follow. Next page: --starting-token {result['NextToken']}")
    return "\n".join(lines)


def format_kind_list(result: Dict[str, Any]) -> str:
    """Text-mode rendering of the kinds listing."""
    items = result.get('Items', []) if isinstance(result, dict) else []
    if not items:
        return "No job kinds are available."
    lines = []
    for kind in items:
        lines.append(
            f"{kind.get('kind', 'N/A')}  v{kind.get('version', 'N/A')}  "
            f"cancellable: {'yes' if kind.get('cancellable') else 'no'}  "
            f"max open per user: {kind.get('maxOpenPerUser', 'N/A')}  "
            f"retention: {kind.get('retentionDays', 'N/A')} day(s)")
    return "\n".join(lines)


def format_output_url(result: Dict[str, Any]) -> str:
    """Text-mode rendering of an output link. The URL is shown once; it is a bearer credential."""
    if not isinstance(result, dict):
        return str(result)
    return "\n".join([
        f"Job ID: {result.get('jobId', 'N/A')}",
        f"Output ID: {result.get('outputId', 'N/A')}",
        f"Expires in: {result.get('expiresInSeconds', 'N/A')} seconds",
        f"URL: {result.get('url', 'N/A')}",
    ])
