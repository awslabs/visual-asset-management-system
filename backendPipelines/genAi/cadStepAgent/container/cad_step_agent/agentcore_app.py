# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Amazon Bedrock AgentCore Runtime entrypoint.

The runtime posts the invocation payload (``{"jobName", "definition", "taskToken"}``) to
``/invocations``. The handler validates it, starts the job as a background task and returns an
acknowledgement at once; the job reports the task token itself when it finishes, and the runtime keeps
the session alive while the task runs (its ping reports busy). One run per session container: a
payload that arrives while a run is active is answered ``accepted: false``. Each run starts with no
process from an earlier run in the session: once a run holds the slot, and again when it ends, every
process in the container other than the init and this server is ended. A SIGTERM (the session
ending) stops the active run through ``cancellation`` and then lets the server shut down. A server that
could not make itself non-dumpable answers every payload ``accepted: false`` and runs nothing.
"""

import asyncio
import contextlib
import logging
import os
import threading

from . import sandbox

# Before any thread exists (the runtime SDK starts its server threads on import below): the agent's
# /proc entry must be closed to the scripts it runs.
_NON_DUMPABLE = sandbox.harden_agent_process()

from bedrock_agentcore.runtime import BedrockAgentCoreApp  # noqa: E402

from . import cancellation, logging_setup, run  # noqa: E402

logging_setup.configure_logging()
logger = logging.getLogger("cad_step_agent.agentcore")


@contextlib.asynccontextmanager
async def _lifespan(app):
    # Installed once the server is up, so the stop request runs first and the server's own
    # graceful-exit handler (installed before the loop started) runs after it.
    cancellation.install_signal_handlers()
    yield


app = BedrockAgentCoreApp(lifespan=_lifespan)

# One run per session container at a time. A warm session slot is one microVM, and two runs sharing
# it would contend for CadQuery memory and share process-wide state; a second run arriving while one
# is active is refused, the invoke Lambda fails its task token and the workflow retries.
_active_lock = threading.Lock()
_active = {"job": None}


def _claim(job_name):
    with _active_lock:
        if _active["job"] is not None:
            return False
        _active["job"] = job_name or "run"
        return True


def _release():
    with _active_lock:
        _active["job"] = None


def active_job():
    """The job name of the run this container is executing, or None."""
    with _active_lock:
        return _active["job"]


def _end_leftover_processes(job_name):
    """End every process in the container other than its init and this server, so a run starts with
    no process from an earlier run in the same session. Called only while this run holds the slot."""
    if not sandbox.end_leftover_processes():
        logger.warning("leftover processes not ended job=%s: the server is not the image init's child "
                       "at PID 1", job_name)


def validate_payload(payload):
    """The (definition, task token, job name) of an invocation payload; raises ValueError when malformed."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    definition = payload.get("definition")
    if definition is None:
        raise ValueError("payload is missing 'definition'")
    task_token = payload.get("taskToken", "") or ""
    if not task_token:
        raise ValueError("payload is missing 'taskToken'")
    return definition, task_token, str(payload.get("jobName", "") or "")


@app.async_task
async def run_in_background(definition, task_token, job_name):
    logger.info("background run start job=%s", job_name)
    try:
        await asyncio.to_thread(run.run_job, definition, task_token)
    except (run.RunCancelled, run.RunFailed) as exc:
        # Both are outcomes run_job has already settled: a cancellation leaves the token to the workflow
        # that stopped the run, a failure has reported it, and each has logged its cause at the level it
        # deserves (a guardrail block is a WARNING, not an application error). This line records the class
        # only; the reason is in run_job's own line -- "run cancelled by ..." at INFO, "run failed: ..." at
        # WARNING -- and, for a failure, on the token.
        logger.info("background run ended job=%s outcome=%s", job_name, type(exc).__name__)
    except Exception:
        # A fault run_job did not classify; it has logged the traceback and reported the token.
        logger.error("background run failed job=%s", job_name)
    else:
        logger.info("background run done job=%s", job_name)
    finally:
        # Before the slot frees, so the processes ended are never a later run's.
        try:
            _end_leftover_processes(job_name)
        finally:
            _release()


@app.entrypoint
async def invoke(payload, context=None):
    logger.info("container.runtime_uid uid=%s euid=%s non_dumpable=%s", os.getuid(), os.geteuid(), _NON_DUMPABLE)
    if not _NON_DUMPABLE:
        # Refused before the slot is claimed. The invoke Lambda fails the task token on any reply that
        # is not accepted (and retries only one that starts with "busy").
        logger.error("rejected invocation: %s", sandbox.NOT_HARDENED_MESSAGE)
        return {"accepted": False, "error": sandbox.NOT_HARDENED_MESSAGE}
    try:
        definition, task_token, job_name = validate_payload(payload)
    except ValueError as exc:
        logger.error("rejected invocation: %s", exc)
        return {"accepted": False, "error": str(exc)}
    if not _claim(job_name):
        logger.warning("rejected invocation job=%s: a run is already active in this session", job_name)
        return {"accepted": False, "error": "busy: a run is already active in this session"}
    try:
        _end_leftover_processes(job_name)
    except Exception:
        _release()
        raise
    asyncio.create_task(run_in_background(definition, task_token, job_name))
    return {"accepted": True, "jobName": job_name}


if __name__ == "__main__":
    app.run()
