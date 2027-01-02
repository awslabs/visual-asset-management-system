# check=skip=FromPlatformFlagConstDisallowed
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Lambda container image of the Asset Data Catalog catalog pipeline. One image serves every function of the
# pipeline's state machine (the gate, the schema resolver, the extractors, the committer and the rest, each under
# its own CMD) and, with CATALOG_RUN_MODE=batch, the AWS Batch (Fargate) extractor.
#
# Pinned by digest, not by tag. `lambda/python:3.12` is a moving reference: AWS republishes it with runtime
# patches, so a rebuild months apart can produce a different image from identical sources. The tag is kept
# alongside the digest for readability -- Docker resolves the digest and ignores the tag. The digest is the
# multi-arch manifest LIST, which is what keeps `--platform=linux/amd64` resolving. To move it, resolve the new
# digest and confirm it is a manifest list carrying linux/amd64 BEFORE editing (the command is in
# backendPipelines/system/genAiMetadata/containers/media/Dockerfile).
FROM --platform=linux/amd64 public.ecr.aws/lambda/python:3.12@sha256:b327a528f50b83d3f53d7a6179de586e6439893dba7647c10746aade8cfff4c9

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# shadow-utils supplies useradd; the AL2023 minimal base image does not carry it.
RUN dnf install -y shadow-utils && dnf clean all

# The packages come from requirements.txt, exported from uv.lock (the command is in its header; direct
# dependencies are in pyproject.toml), installed with --require-hashes so two builds of one commit ship the same
# code, transitive dependencies included. This is the image's only pip install.
COPY requirements.txt ${LAMBDA_TASK_ROOT}/requirements.txt
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r ${LAMBDA_TASK_ROOT}/requirements.txt

# Every module of the pipeline (the gate, the extractors, the committer, the Fargate entry) ships with this copy.
# .dockerignore keeps the tests, the lock and the project file out.
COPY . ${LAMBDA_TASK_ROOT}/

# Lambda runs the function as its own least-privileged default user whatever USER says, so the task root is made
# world-readable for that user; the AWS Batch Fargate job runs as appuser. Both write only under /tmp. useradd is
# called by its full path: the base image's PATH carries /usr/bin but not /usr/sbin.
RUN /usr/sbin/useradd --create-home --uid 10001 --user-group appuser \
    && chmod -R a+rX ${LAMBDA_TASK_ROOT} \
    && chmod a+rx ${LAMBDA_TASK_ROOT}/catalogEntrypoint.sh
ENV HOME=/home/appuser
USER appuser

ENTRYPOINT ["/var/task/catalogEntrypoint.sh"]
