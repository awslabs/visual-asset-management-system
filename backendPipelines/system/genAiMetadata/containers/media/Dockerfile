# check=skip=FromPlatformFlagConstDisallowed
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Lambda image for the MEDIA branch of the SYSTEM GenAI metadata pipeline: images, SVG, video, audio, PDF,
# office documents, text, tabular data and 3D Tiles tilesets, plus the per-window video analysis function
# (segment_handler) the same image serves under a different CMD. Video facts and keyframes come from a
# static FFmpeg release build, run through imageio-ffmpeg; stream facts are parsed from ffmpeg's own header
# output.
#
# Pinned by digest, not by tag. `lambda/python:3.12` is a moving reference: AWS republishes it with runtime
# patches, so a rebuild months apart can produce a different image from identical sources. The tag is kept
# alongside the digest for readability -- Docker resolves the digest and ignores the tag. The digest is the
# multi-arch manifest LIST, which is what keeps `--platform=linux/amd64` resolving.
#
# To move it: resolve the new digest and confirm it is a manifest list carrying linux/amd64 BEFORE editing.
#   TOK=$(curl -s "https://public.ecr.aws/token/?scope=repository:lambda/python:pull&service=public.ecr.aws" | jq -r .token)
#   curl -sI -H "Authorization: Bearer $TOK" \
#        -H "Accept: application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.index.v1+json" \
#        https://public.ecr.aws/v2/lambda/python/manifests/3.12 | grep -i docker-content-digest
FROM --platform=linux/amd64 public.ecr.aws/lambda/python:3.12@sha256:b327a528f50b83d3f53d7a6179de586e6439893dba7647c10746aade8cfff4c9

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# shadow-utils supplies useradd; the AL2023 minimal base image does not carry it. The digest's Amazon Linux
# release lock predates the security updates of rpm, glibc, gpgme, krb5, sqlite, libyaml and shadow-utils, so
# those packages are then upgraded from one named Amazon Linux 2023 release, which keeps two builds of one
# commit on the same packages. dnf upgrade never
# downgrades: once the pinned base carries these versions the upgrade installs nothing, and it can go with
# the next digest move. tar and xz unpack the FFmpeg archive below.
RUN dnf install -y shadow-utils tar xz \
    && dnf upgrade -y --releasever=2023.12.20261215 rpm rpm-libs glibc glibc-common glibc-langpack-en glibc-minimal-langpack gpgme krb5-libs sqlite-libs libyaml shadow-utils \
    && dnf clean all

# Every wheel here is self-contained (manylinux: Pillow, pypdfium2, imageio-ffmpeg), so no native development
# packages are installed. The packages come from requirements.txt, exported from uv.lock (the command is in
# its header; direct dependencies are in pyproject.toml), installed with --require-hashes so two builds of
# one commit ship the same code, transitive dependencies included. The ffmpeg binary the imageio-ffmpeg wheel
# bundles trails FFmpeg's security releases, so it is deleted in the same layer and the wheel runs the
# release build below instead (IMAGEIO_FFMPEG_EXE).
COPY requirements.txt ${LAMBDA_TASK_ROOT}/requirements.txt
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r ${LAMBDA_TASK_ROOT}/requirements.txt \
    && FFMPEG_WHEEL_BINARIES="$(python -c 'import os, imageio_ffmpeg; print(os.path.join(os.path.dirname(imageio_ffmpeg.__file__), "binaries"))')" \
    && rm -f "${FFMPEG_WHEEL_BINARIES}"/ffmpeg-* \
    && ! ls "${FFMPEG_WHEEL_BINARIES}"/ffmpeg-* 2>/dev/null

# FFmpeg 9.1 from FFmpeg-Builds (formerly BtbN/FFmpeg-Builds), the static linux64 GPL build of the
# release/9.1 branch. FFMPEG_SHA256 is the archive's line in that release's checksums.sha256 (and the GitHub
# asset digest); verifying it in the SAME layer as the download makes a tampered or truncated archive fail the
# build. The URL names a dated release that FFmpeg-Builds keeps for two years as the last build of its month;
# FFMPEG_URL can point a build without GitHub access at a mirror of the same archive, whose checksum is still
# checked. Only bin/ffmpeg is kept, under a stable path, so imageio-ffmpeg never has to find or validate a
# binary at cold start; the wheel ships no ffprobe, so stream facts are parsed from ffmpeg's header output.
ARG FFMPEG_VERSION=9.1
ARG FFMPEG_URL=https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/ffmpeg-n9.1-7-gb19b76de55-linux64-gpl-9.1.tar.xz
ARG FFMPEG_SHA256=1baa4ab43583a6c9882e7c7e61ed3bf16f8f09254c9a4265d616c30fe1fdf173
RUN curl -fL --connect-timeout 30 --retry 2 "${FFMPEG_URL}" -o /tmp/ffmpeg.tar.xz \
    && echo "${FFMPEG_SHA256}  /tmp/ffmpeg.tar.xz" | sha256sum -c - \
    && mkdir -p /opt/ffmpeg \
    && tar -xJf /tmp/ffmpeg.tar.xz -C /opt/ffmpeg --no-same-owner --strip-components=2 --wildcards '*/bin/ffmpeg' \
    && rm /tmp/ffmpeg.tar.xz \
    && chmod a+rx /opt/ffmpeg /opt/ffmpeg/ffmpeg && ln -s /opt/ffmpeg/ffmpeg /usr/local/bin/ffmpeg \
    && /usr/local/bin/ffmpeg -hide_banner -version | head -n 1 | grep -q "^ffmpeg version n${FFMPEG_VERSION}"
ENV IMAGEIO_FFMPEG_EXE=/usr/local/bin/ffmpeg
# The segment child reads its frames over a presigned URL, so the bundled ffmpeg must speak https; the build
# fails here rather than the first window.
RUN /usr/local/bin/ffmpeg -hide_banner -protocols | sed -n '/^Input:/,/^Output:/p' | grep -qw https

COPY handler.py ${LAMBDA_TASK_ROOT}/handler.py
COPY customLogging ${LAMBDA_TASK_ROOT}/customLogging
COPY media_extractors ${LAMBDA_TASK_ROOT}/media_extractors
COPY videoSegments.py ${LAMBDA_TASK_ROOT}/videoSegments.py
COPY contentChunks.py ${LAMBDA_TASK_ROOT}/contentChunks.py
COPY bedrockGuardrail.py ${LAMBDA_TASK_ROOT}/bedrockGuardrail.py
COPY executionLogKeys.py ${LAMBDA_TASK_ROOT}/executionLogKeys.py
COPY segment_handler.py ${LAMBDA_TASK_ROOT}/segment_handler.py
COPY vectorsearch ${LAMBDA_TASK_ROOT}/vectorsearch

# Lambda runs the function as its own least-privileged default user whatever USER says, so the task root is
# made world-readable for that user; the explicit non-root USER covers the runtime interface emulator and any
# other host that honours it. Only /tmp is writable at run time, and the handler works there. useradd is
# called by its full path: the base image's PATH carries /usr/bin but not /usr/sbin.
RUN /usr/sbin/useradd --create-home --uid 10001 --user-group appuser \
    && chmod -R a+rX ${LAMBDA_TASK_ROOT}
ENV HOME=/home/appuser
USER appuser

ENTRYPOINT ["/lambda-entrypoint.sh"]
CMD ["handler.lambda_handler"]
