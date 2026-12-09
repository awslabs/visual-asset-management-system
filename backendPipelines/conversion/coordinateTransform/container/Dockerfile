# check=skip=FromPlatformFlagConstDisallowed
# Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Pinned by digest; the tag records which release the digest resolves to (3.11.17-slim-trixie).
FROM --platform=linux/amd64 public.ecr.aws/docker/library/python:3.11-slim@sha256:cce12316475d7d56d605f76e1d811d0dc4e7227f2d4afd29951521264f504ff8

# Apply the Debian security updates published since the base image was built, then install the
# system dependencies for the spatial libraries, in one layer so the package lists never persist
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
    libproj-dev \
    proj-data \
    # Sonames the open3d wheel links that the slim base does not carry:
    # libGL.so.1, libgomp.so.1, libX11.so.6 (libtbb and libc++ ship inside the wheel)
    libgl1 \
    libgomp1 \
    libx11-6 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Python environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Install Python dependencies: every package at the version and hash in the lock (the `uv export` of
# uv.lock; its header holds the command that regenerates it), as wheels only.
COPY ./requirements.lock ./requirements.lock
RUN pip3 install --no-cache-dir --require-hashes --only-binary :all: -r requirements.lock

# Copy coord_xform library source
# (bundled into build context by CDK from coord-xform-pipeline/src/coord_xform/)
COPY ./coord_xform/ ./coord_xform/

# Copy container pipeline application
COPY ./coord_transform_pipeline/ ./coord_transform_pipeline/

# Normalize read bits: COPY preserves the build host's umask, so a hardened checkout (umask 077/027)
# leaves these root-owned 600/640 and unreadable to the non-root USER below.
RUN chmod -R a+rX ./coord_xform ./coord_transform_pipeline

# Drop root; the pipeline reads /app and writes only to a temporary directory under /tmp
RUN useradd --create-home --uid 10001 --user-group coordxform
USER coordxform

# Set entry point
ENTRYPOINT ["python3", "-m", "coord_transform_pipeline"]
