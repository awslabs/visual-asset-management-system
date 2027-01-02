#!/bin/sh
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# One image, three entry points: the AWS Batch (Fargate) extractor runs the module named below when the job sets
# CATALOG_RUN_MODE=batch, the ROS 2 batch job (ros2Job.py) when it sets CATALOG_RUN_MODE=ros2; every Lambda function
# of the pipeline runs the Lambda runtime interface client with the CMD (the handler) its function sets.
#
# A module that other modules import by name is never started with `python -m` here (tests/test_sysdata_catalog_
# entrypoint.py checks it): the module would run twice under two names and keep two sets of module state.
set -eu
if [ "${CATALOG_RUN_MODE:-}" = "batch" ]; then
    cd /var/task
    exec python -m fargateExtract
fi
if [ "${CATALOG_RUN_MODE:-}" = "ros2" ]; then
    cd /var/task
    # Imported by its package name, not run with `python -m`: a module started that way is `__main__`, a second
    # copy beside the `ros2Job` the handler modules import, and the handlers would register into the copy that
    # `main` does not read.
    exec python -c "import sys, ros2Job; sys.exit(ros2Job.main())"
fi
exec /lambda-entrypoint.sh "$@"
