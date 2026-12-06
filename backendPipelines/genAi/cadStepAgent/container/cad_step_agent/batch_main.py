# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""AWS Batch entrypoint: ``python -m cad_step_agent.batch_main``.

The definition document arrives in the ``CAD_AGENT_DEFINITION`` environment variable and the inner
task token in ``TASK_TOKEN`` (both set by the executeBatchJob Lambda as container overrides). Neither
travels in the command line: ``/proc/<pid>/cmdline`` is readable by every process in the container,
while the environment of a non-dumpable process is not.

The image's own init process (``init``, PID 1) forwards the SIGTERM that AWS Batch sends when the job is
terminated to this interpreter; the handler stops the run (``cancellation``), which then uploads nothing,
reports nothing on its token and exits with ``EXIT_CANCELLED``, which the init passes on as the
container's exit code.

A process that could not make itself non-dumpable runs no generated script: the job fails its token
with that reason and exits with ``EXIT_NOT_HARDENED``, the code the init uses for the same refusal.
"""

import logging
import os
import sys

from . import cancellation, logging_setup, run, sandbox
from .init import EXIT_NOT_HARDENED

logging_setup.configure_logging()
logger = logging.getLogger("cad_step_agent.batch")

DEFINITION_ENV = "CAD_AGENT_DEFINITION"
# 128 + SIGINT, the shell convention for a process ended by an interrupt.
EXIT_CANCELLED = 130


def main(environ=None):
    environ = os.environ if environ is None else environ
    # First, before any thread exists: the agent's /proc entry must be closed to the scripts it runs.
    hardened = sandbox.harden_agent_process()
    cancellation.install_signal_handlers()
    # The uid the work runs under; a job's outcome says nothing about which account it ran as.
    logger.info("container.runtime_uid uid=%s euid=%s non_dumpable=%s", os.getuid(), os.geteuid(), hardened)
    task_token = environ.get(run.TASK_TOKEN_ENV, "")
    if not hardened:
        logger.error("%s; the job ends without a run", sandbox.NOT_HARDENED_MESSAGE)
        run.fail_task(task_token, sandbox.NOT_HARDENED_MESSAGE)
        return EXIT_NOT_HARDENED
    definition = environ.get(DEFINITION_ENV, "")
    if not definition:
        logger.error("%s is not set; the executeBatchJob Lambda supplies it as a container override", DEFINITION_ENV)
        return 2
    try:
        run.run_job(definition, task_token)
    except run.RunCancelled:
        return EXIT_CANCELLED
    except Exception:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
