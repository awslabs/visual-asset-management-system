#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The one place this pipeline builds boto3 clients and DynamoDB tables.

Every client carries the adaptive retry configuration (backendPipelines/CLAUDE.md). The Region comes from the
runtime's ``AWS_REGION``; no module of this pipeline names a Region or reads Parameter Store.
"""

import boto3
from botocore.config import Config

RETRY_CONFIG = Config(retries={"max_attempts": 5, "mode": "adaptive"})

# openPipeline's timeout is 900 s. The invoke is synchronous and not safe to repeat (each call starts a
# sub-state-machine run on the same task token), so botocore neither retries it nor gives up on it while
# openPipeline runs: the read timeout is above openPipeline's own.
OPEN_PIPELINE_READ_TIMEOUT_SECONDS = 910


def client(service_name: str):
    return boto3.client(service_name, config=RETRY_CONFIG)


def table(table_name: str):
    return boto3.resource("dynamodb", config=RETRY_CONFIG).Table(table_name)


def open_pipeline_invoke_client():
    return boto3.client("lambda", config=Config(retries={"total_max_attempts": 1},
                                                read_timeout=OPEN_PIPELINE_READ_TIMEOUT_SECONDS,
                                                connect_timeout=10))
