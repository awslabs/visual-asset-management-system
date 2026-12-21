# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""One CAD agent job, from definition document to task-token report.

Both entrypoints (AWS Batch and Amazon Bedrock AgentCore Runtime) call ``run_job``. The outcome is
derived from the tool state, not from the model's prose: a run that produced at least one validated STEP
file succeeds (``succeeded`` or ``partial`` per the agent's own unresolved list); a run that produced
none fails. A modify run whose input STEP file does not load as a solid part fails before the agent
starts and writes nothing (``read_input``). Every failure route reports the task token; a run
stopped from outside (``cancellation``) uploads nothing and leaves the token to the workflow that
stopped it. At ``maxRunSeconds`` the watchdog fails the token and then stops the agent the same
cooperative way.
"""

import json
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import agent as agent_module
from . import cad_io, cad_step_naming, cancellation, guardrail as guardrail_module, report, tools

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md: the container talks to
# Amazon S3 and Step Functions for the length of a run.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

# An asset bucket may be in another Region than this container. The definition's ``bucketRegions``
# (bucket name -> Region; constructPipeline builds it from the manifest's bucket Regions) names it, and
# every request for a named bucket is signed with a client for that Region; a bucket the map leaves out
# (one in the deployment Region, any bucket of a definition from an older Lambda) uses the run's default
# client. Per-Region clients keep the adaptive retry mode and address the regional us-east-1 endpoint,
# which an interface endpoint's private DNS covers where the global s3.amazonaws.com name is not.
regional_retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'},
                               s3={'us_east_1_regional_endpoint': 'regional'})
_regional_clients = {}
_regional_clients_lock = threading.Lock()

logger = logging.getLogger("cad_step_agent")
TASK_TOKEN_ENV = "TASK_TOKEN"  # nosec B105 - environment variable name, not a secret
DEFAULT_MAX_RUN_SECONDS = 3600
FAILURE_ERROR_CODE = "CadStepAgentRunFailed"
INPUT_FILE_NAME = "input.step"
# Step Functions answers these when the task the token belongs to has already ended: the workflow was
# aborted or timed out upstream, and the outcome it recorded stands.
TOKEN_GONE_ERROR_CODES = ("TaskTimedOut", "TaskDoesNotExist")

RunCancelled = cancellation.RunCancelled


class RunFailed(RuntimeError):
    """The run produced no valid STEP file (or could not start)."""


# A modify run edits its input, so the input has to load as a solid part before anything is spent on the
# run. Handed an input it could not load, the agent built a placeholder solid of its own, and the run saved
# it as a new version of the input file under a success status.
INPUT_UNREADABLE_PREFIX = "The input STEP file could not be read as a solid part"


def unreadable_input_message(summary):
    """The failure reason for an input STEP file that did not load as a solid part (``summary`` is its
    ``cad_io.StepSummary``, or None when the input was never inspected)."""
    reason = ((summary.error if summary is not None else "") or "it was not inspected").strip().rstrip(".")
    return f"{INPUT_UNREADABLE_PREFIX}: {reason}. No output was written."


def read_input(input_step):
    """The ``cad_io.StepSummary`` of the input STEP file at ``input_step``. Raises ``RunFailed`` when the
    file does not load as at least one solid -- a file the STEP reader refuses, or one that holds no solid
    -- so the run ends before any model call and before anything is written."""
    summary = cad_io.inspect_step(input_step)
    if not summary.valid:
        raise RunFailed(unreadable_input_message(summary))
    return summary


def _token_gone(exc):
    """True when a callback failed because the task token's task no longer exists."""
    return isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") in TOKEN_GONE_ERROR_CODES


def fail_task(task_token, message, sfn=None):
    """Fail ``task_token`` with ``message`` as its cause. Never raises: the failure is already logged,
    and a stale token must not mask it. No call without a token (a direct or local invocation)."""
    if not task_token:
        return
    try:
        sfn = sfn or _clients()[1]
        sfn.send_task_failure(taskToken=task_token, error=FAILURE_ERROR_CODE,
                              cause=report.failure_cause(message))
    except Exception as exc:
        if _token_gone(exc):
            logger.info("the workflow task has already ended (%s): the run was aborted upstream",
                        exc.response["Error"]["Code"])
        else:
            logger.error("send_task_failure failed: %s", exc)


def require_live_token(sfn, task_token):
    """Raise ``RunCancelled`` when the task ``task_token`` belongs to has already ended.

    A heartbeat is the one call that tells whether a task is still waiting on its token without
    naming the execution. It is sent before anything is uploaded: an abort reaches the Fargate
    container as a SIGTERM, but nothing reaches an AgentCore session from outside, so a run that
    finishes after its execution was aborted would otherwise leave objects nobody registers. A probe
    that fails for any other reason is logged and does not stand in the way of a healthy run. No
    probe without a token (a direct or local invocation)."""
    if not task_token:
        return
    try:
        sfn.send_task_heartbeat(taskToken=task_token)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "ClientError")
        if _token_gone(exc):
            raise RunCancelled(f"the workflow ({code}): its task ended before the result was uploaded") from None
        logger.warning("workflow task probe failed (%s); uploading the result anyway", code)
    except BotoCoreError as exc:
        logger.warning("workflow task probe failed (%s); uploading the result anyway", type(exc).__name__)


def _clients():
    return (boto3.client("s3", config=retry_config),
            boto3.client("stepfunctions", config=retry_config))


def regional_s3_client(region):
    """The S3 client for ``region``, built once per Region and reused by later runs in the session."""
    with _regional_clients_lock:
        client = _regional_clients.get(region)
        if client is None:
            client = boto3.client("s3", region_name=region, config=regional_retry_config)
            _regional_clients[region] = client
        return client


def bucket_regions(definition):
    """The definition's bucket name -> Region map, with empty names and Regions dropped; ``{}`` when the
    definition carries none (a definition built by an older Lambda)."""
    regions = definition.get("bucketRegions")
    if not isinstance(regions, dict):
        return {}
    return {name: region for name, region in regions.items()
            if isinstance(name, str) and name and isinstance(region, str) and region}


def bucket_client(s3, definition, bucket_name):
    """The S3 client for ``bucket_name``: one for the Region the definition's ``bucketRegions`` names for
    it, or ``s3`` (the run's default client) when the map leaves the bucket out or names the default
    client's own Region."""
    region = bucket_regions(definition).get(bucket_name or "", "")
    if not region or region == getattr(getattr(s3, "meta", None), "region_name", None):
        return s3
    return regional_s3_client(region)


def parse_definition(raw):
    """The definition document as a dict, whichever of its transport shapes it arrived in."""
    if isinstance(raw, list):
        raw = raw[0]
    if isinstance(raw, (str, bytes)):
        raw = json.loads(raw)
    if isinstance(raw, str):  # a JSON string that itself encodes JSON
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        raise RunFailed("definition is not a JSON object")
    for key in ("mode", "outputFiles", "agent"):
        if key not in raw:
            raise RunFailed(f"definition is missing '{key}'")
    return raw


def output_key(definition):
    """The S3 key of the STEP file: the output dir + the input's relative subdir + the file name."""
    out = definition["outputFiles"]
    object_dir = out.get("objectDir", "") or ""
    if object_dir and not object_dir.endswith("/"):
        object_dir += "/"
    return f"{object_dir}{out.get('relativeSubdir', '') or ''}{out['fileName']}"


def metadata_key(definition, suffix=".metadata.json"):
    """The S3 key of a file-level metadata document (``.metadata.json``, or ``.attribute.json`` for the
    file attributes), named after the output's asset-relative path."""
    meta = definition.get("outputMetadata") or {}
    object_dir = meta.get("objectDir", "") or ""
    if not meta.get("bucketName") or not object_dir:
        return None
    if not object_dir.endswith("/"):
        object_dir += "/"
    out = definition["outputFiles"]
    return f"{object_dir}{out.get('relativeSubdir', '') or ''}{out['fileName']}{suffix}"


def attribute_key(definition):
    """The S3 key of the file-attribute document, beside the metadata document."""
    return metadata_key(definition, ".attribute.json")


def write_agent_metadata(definition):
    """True when the run's WRITE_AGENT_METADATA tag was set, which constructPipeline carries as the boolean
    ``agent.writeAgentMetadata``. A definition without the key (one built by an older Lambda) or with any
    other value is off: the run then writes no ``cadAgent*`` file metadata and no status or mode attribute."""
    return (definition.get("agent") or {}).get("writeAgentMetadata") is True


def results_prefix(definition):
    """(bucket, prefix) of the execution's results folder, or None when the definition names none (a
    definition built from a manifest that predates the results output)."""
    results = definition.get("outputResults") or {}
    object_dir = results.get("objectDir", "") or ""
    if not results.get("bucketName") or not object_dir:
        return None
    return results["bucketName"], object_dir if object_dir.endswith("/") else object_dir + "/"


def derive_outcome(state, definition, model_label, run_id, wall_seconds):
    """The RunOutcome a finished agent run stands for; raises RunFailed when no STEP was produced, or when
    the run has an input file that was not read as a solid part."""
    # A modify run's output is a change to its input. With no readable input there is nothing the output
    # could be a change of, whatever the agent built, so it is never reported as a result.
    if state.input_step and not (state.input_summary and state.input_summary.valid):
        raise RunFailed(unreadable_input_message(state.input_summary))
    if not state.best_output:
        detail = state.attempts[-1].summary if state.attempts else "the agent produced no script attempt"
        raise RunFailed(f"No valid STEP file was produced after {len(state.attempts)} attempt(s): {detail}")
    unresolved = list(state.final_unresolved)
    if not state.finished:
        unresolved.append("The agent ended without recording a final summary; review the output before use.")
    # A check the agent itself marked as a mismatch outranks its status word: the outcome comes from the
    # tool state, never from the prose.
    for check in state.final_checks:
        if tools.MISMATCH_MARKER in check.lower() and check not in unresolved:
            unresolved.append(f"Verification mismatch: {check}")
    if state.finished and not state.final_checks:
        unresolved.append("The agent recorded no per-feature verification checks; review the output before use.")
    status = report.STATUS_PARTIAL if (unresolved or state.final_status_hint == report.STATUS_PARTIAL) \
        else report.STATUS_SUCCEEDED
    summary = state.final_summary or (state.attempts[-1].summary if state.attempts else "")
    # The input's annotation geometry that the output leaves out is stated by the pipeline, not left to the
    # model's wording: one summary line, and a geometry entry unless the drop from the output file is
    # already recorded there.
    geometry, notes = state.best_geometry, []
    left_out = tools.input_non_solid_geometry_left_out(state)
    if left_out:
        notes.append(tools.solids_only_note(left_out))
        if not (geometry or {}).get("dropped_non_solid_geometry"):
            geometry = {**(geometry or {}), tools.INPUT_NON_SOLID_GEOMETRY_KEY: left_out}
    return report.RunOutcome(
        status=status,
        prompt=str(definition["agent"].get("prompt", "")),
        mode=definition["mode"],
        output_file_name=definition["outputFiles"]["fileName"],
        model=model_label,
        run_id=run_id,
        attempts=list(state.attempts),
        summary=summary,
        unresolved=unresolved,
        sources=list(state.sources),
        geometry=geometry,
        wall_seconds=wall_seconds,
        research_allowed=state.research_allowed,
        checks=list(state.final_checks),
        pipeline_notes=notes,
    )


def upload_outputs(s3, definition, outcome, step_path):
    """Write the STEP file, its report, the attribute document (and, with the agent metadata on, the
    metadata document) and the results-folder mirror. Each write uses the client for its bucket's Region
    (``bucket_client``); in a manifest-driven run all of them are in the one output bucket."""
    bucket = definition["outputFiles"]["bucketName"]
    key = output_key(definition)
    out_s3 = bucket_client(s3, definition, bucket)
    out_s3.upload_file(step_path, bucket, key)
    logger.info("uploaded STEP s3://%s/%s", bucket, key)
    report_key = f"{key[: -len(definition['outputFiles']['fileName'])]}{report.report_file_name(definition['outputFiles']['fileName'])}"
    report_body = report.markdown_report(outcome).encode("utf-8")
    out_s3.put_object(Bucket=bucket, Key=report_key, Body=report_body, ContentType="text/markdown")
    meta_key = metadata_key(definition)
    if meta_key:
        agent_metadata = write_agent_metadata(definition)
        meta_bucket = definition["outputMetadata"]["bucketName"]
        meta_s3 = bucket_client(s3, definition, meta_bucket)
        if agent_metadata:
            meta_s3.put_object(Bucket=meta_bucket, Key=meta_key,
                               Body=json.dumps(report.metadata_document(outcome)).encode("utf-8"),
                               ContentType="application/json")
        else:
            logger.info("agent metadata is off for this run: no cadAgent* file metadata is written")
        meta_s3.put_object(Bucket=meta_bucket, Key=attribute_key(definition),
                           Body=json.dumps(report.attribute_document(
                               outcome, agent_metadata=agent_metadata)).encode("utf-8"),
                           ContentType="application/json")
    results = results_prefix(definition)
    if results:
        # Each results file becomes one execution-record row, so both are written within the row's bound;
        # the report beside the STEP file above stays whole.
        results_bucket, prefix = results
        results_s3 = bucket_client(s3, definition, results_bucket)
        results_s3.put_object(Bucket=results_bucket, Key=f"{prefix}{report.RESULT_FILE_NAME}",
                              Body=report.result_json(report.result_document(outcome)),
                              ContentType="application/json")
        results_s3.put_object(Bucket=results_bucket, Key=f"{prefix}{report.RESULT_REPORT_FILE_NAME}",
                              Body=report.markdown_report(outcome, report.RESULT_MAX_BYTES).encode("utf-8"),
                              ContentType="text/markdown")
    else:
        logger.info("the definition names no results folder; the structured result is not written")
    return key


# Error codes Amazon S3 answers a read of a version that no longer exists with: NoSuchVersion or
# NoSuchKey (GET), 404 (HEAD of a deleted version), 405 / MethodNotAllowed (a delete marker).
MISSING_VERSION_ERROR_CODES = ("NoSuchVersion", "NoSuchKey", "404", "405", "MethodNotAllowed")


def _download_input(s3, definition, work_root):
    """Download the definition's input, at the version the run was launched on when it names one."""
    input_file = definition.get("inputFile")
    if not input_file:
        return None
    local = os.path.join(work_root, INPUT_FILE_NAME)
    version_id = input_file.get("versionId") or ""
    version = {"ExtraArgs": {"VersionId": version_id}} if version_id else {}
    try:
        bucket_client(s3, definition, input_file["bucketName"]).download_file(
            input_file["bucketName"], input_file["objectKey"], local, **version)
    except ClientError as exc:
        if version_id and str(exc.response.get("Error", {}).get("Code", "")) in MISSING_VERSION_ERROR_CODES:
            raise RunFailed(f"The input file {input_file['objectKey']} at version {version_id} no longer "
                            f"exists; it was deleted after the run started.") from None
        raise
    return local


class Watchdog:
    """Runs ``on_expire`` when a run outlives its budget, whatever the agent is doing: ``run_job`` uses
    it to fail the token and to stop the agent through ``cancellation``."""

    def __init__(self, seconds, on_expire):
        self._timer = threading.Timer(seconds, on_expire)
        self._timer.daemon = True
        self.fired = False

    def start(self):
        self._timer.start()

    def cancel(self):
        self._timer.cancel()


def run_job(definition_raw, task_token, s3=None, sfn=None, agent_factory=None, search_fn=None,
            fetch_fn=None, guardrail=None, now=None):
    """Run one job end to end and report ``task_token``. Returns the success payload, or raises after
    reporting a failure. ``agent_factory(model, tools) -> callable`` and ``guardrail`` (a
    ``guardrail.Guardrail``) are injectable for tests; the guardrail otherwise comes from the
    environment the deployment set, and a run without one does not start."""
    if s3 is None or sfn is None:
        s3_default, sfn_default = _clients()
        s3 = s3 or s3_default
        sfn = sfn or sfn_default
    started = time.time()
    run_id = uuid.uuid4().hex[:12]
    token_lock = threading.Lock()
    token_state = {"reported": False}

    def report_failure(message):
        with token_lock:
            if token_state["reported"] or not task_token:
                token_state["reported"] = True
                return
            token_state["reported"] = True
        fail_task(task_token, message, sfn)

    def report_success(payload):
        with token_lock:
            if token_state["reported"]:
                raise RunFailed("the run's time budget expired before its result was reported")
            token_state["reported"] = True
        if task_token:
            try:
                sfn.send_task_success(taskToken=task_token, output=json.dumps(payload))
            except ClientError as exc:
                if not _token_gone(exc):
                    raise
                raise RunCancelled(
                    f"the workflow ({exc.response['Error']['Code']}): its task ended before the result was reported"
                ) from None

    work_root = tempfile.mkdtemp(prefix="cad-agent-")
    watchdog = None
    try:
        definition = parse_definition(definition_raw)
        agent_cfg = definition["agent"]
        max_run = int(agent_cfg.get("maxRunSeconds") or DEFAULT_MAX_RUN_SECONDS)

        def budget_expired():
            # The token is failed first, so the workflow learns of the outcome at the deadline whatever
            # the agent is doing; then the run is stopped through the same cooperative path a SIGTERM
            # takes -- the running script is killed, the next tool call and the next model call end the
            # loop -- so the compute ends with the report rather than a model turn later.
            report_failure(f"Run exceeded its {max_run}s budget")
            cancellation.request(f"maxRunSeconds ({max_run} s)")

        watchdog = Watchdog(max_run, budget_expired)
        watchdog.start()

        # The output name is passed back through the same naming module the Lambda used, as an
        # override: a name that came out of the rules comes back unchanged, and a definition whose
        # name was hand-edited in transit (a foreign extension, a disallowed character) does not.
        out = definition["outputFiles"]
        input_name = (definition.get("inputFile") or {}).get("objectKey", "").rsplit("/", 1)[-1]
        expected = cad_step_naming.resolve_output_filename(
            definition["mode"], input_name, out.get("fileName", ""), "", "", agent_cfg.get("prompt", ""))
        if out.get("fileName") != expected:
            raise RunFailed("output file name does not follow the mode's naming rules")

        input_step = _download_input(s3, definition, work_root)
        provider, model_id, api_key = agent_module.resolve_model(
            agent_cfg.get("modelProvider"), agent_cfg.get("modelId", ""))
        model_label = f"{provider}:{model_id}"

        # The caller's instruction is the first thing the guardrail sees, whichever provider runs it;
        # an intervention ends the run here with its reason rather than as an empty agent turn.
        guard = guardrail or guardrail_module.Guardrail.from_env()
        guard.screen(str(agent_cfg.get("prompt", "")), "instruction")

        # The input is read once, here, before the agent exists: one that does not load as a solid part
        # ends the run with no model call and nothing written. The summary is the one the agent's
        # inspect_input_step returns and every modify attempt is compared against.
        input_summary = read_input(input_step) if input_step else None

        state = tools.RunState(
            work_root=work_root,
            input_step=input_step,
            output_name=out["fileName"],
            max_attempts=int(agent_cfg.get("maxAttempts") or 4),
            script_timeout_seconds=int(agent_cfg.get("scriptTimeoutSeconds") or 300),
            deadline_epoch=started + max_run,
            research_allowed=bool(agent_cfg.get("allowInternetResearch", False)),
            input_summary=input_summary,
        )
        bound_tools = tools.build_tools(state, search_fn=search_fn, fetch_fn=fetch_fn, screen_fn=guard.screen)
        factory = agent_factory or (lambda m, t: agent_module.build_agent(m, t))
        model = agent_module.build_model(provider, model_id, api_key, guardrail=guard) \
            if agent_factory is None else None
        agent = factory(model, bound_tools)
        logger.info("agent run start id=%s mode=%s provider=%s attempts=%s research=%s guardrail=%s "
                    "agent_metadata=%s", run_id, definition["mode"], provider, state.max_attempts,
                    state.research_allowed, guard.guardrail_id, write_agent_metadata(definition))
        try:
            agent(agent_module.run_instruction(definition, tag_prompt=provider == agent_module.PROVIDER_BEDROCK))
        except Exception as exc:
            if cancellation.requested():
                raise RunCancelled(cancellation.reason()) from None
            logger.exception("agent loop raised")
            if not state.best_output:
                raise RunFailed(f"Agent loop failed: {str(exc)[:200]}") from exc
            state.final_unresolved.append(f"The agent stopped early: {str(exc)[:200]}")
        # A stop that arrived while the model was mid-turn is honoured here, before anything is uploaded.
        cancellation.raise_if_requested()

        outcome = derive_outcome(state, definition, model_label, run_id, time.time() - started)
        # A result the workflow no longer waits for is not uploaded: nothing would register it.
        require_live_token(sfn, task_token)
        key = upload_outputs(s3, definition, outcome, state.best_output)
        payload = report.success_payload(outcome)
        payload["outputKey"] = key
        report_success(payload)
        logger.info("agent run done id=%s status=%s attempts=%s unresolved=%s",
                    run_id, outcome.status, len(outcome.attempts), len(outcome.unresolved))
        return payload
    except RunCancelled as exc:
        # Nothing is uploaded and the token is left alone: the workflow that stopped the run has
        # already recorded its outcome.
        logger.info("run cancelled by %s", exc)
        raise
    except guardrail_module.GuardrailBlocked as exc:
        # The guardrail logged the intervention at WARNING; it is the filter doing its job, not a fault
        # of the run, so the reason travels on the token without a traceback.
        report_failure(str(exc))
        raise RunFailed(str(exc)) from None
    except RunFailed as exc:
        # An outcome the run reached on purpose -- no valid STEP after the attempt budget, a definition
        # that names the wrong file, a result the workflow no longer waits for -- not a fault: one line
        # with the reason, no traceback. The reason travels on the token as well.
        logger.warning("run failed: %s", exc)
        report_failure(str(exc))
        raise
    except Exception as exc:
        logger.exception("run failed")
        report_failure(str(exc))
        raise
    finally:
        if watchdog:
            watchdog.cancel()
        shutil.rmtree(work_root, ignore_errors=True)
