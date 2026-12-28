#!/bin/sh
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# One image, three entry points: the AWS Batch (Fargate) extractor runs the module named below when the job sets
# CATALOG_RUN_MODE=batch, the ROS 2 batch job (ros2Job.py) when it sets CATALOG_RUN_MODE=ros2; every Lambda function of the pipeline runs the Lambda runtime interface client with the
# CMD (the handler) its function sets.
set -eu
if [ "${CATALOG_RUN_MODE:-}" = "batch" ]; then
    cd /var/task
    exec python -m fargateExtract
fi
if [ "${CATALOG_RUN_MODE:-}" = "ros2" ]; then
    cd /var/task
    exec python -m ros2Job
fi
exec /lambda-entrypoint.sh "$@"
