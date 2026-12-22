# VAMS Gr00t Fine-Tuning Pipeline Container
# Based on the NVIDIA Isaac-GR00T sample Dockerfile
# https://github.com/NVIDIA/Isaac-GR00T

FROM nvidia/cuda:12.4.1-cudnn-devel-ubuntu22.04

ARG STABLE_COMMIT=db107f03d165060998df166292578f1d7fb3c79a

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1

# System dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget curl ca-certificates unzip \
    git git-lfs \
    build-essential cmake \
    ffmpeg \
    libopencv-dev libgl1-mesa-glx libglib2.0-0 libsm6 libxext6 libxrender-dev \
    python3.10 python3.10-dev python3.10-distutils python3-pip \
    && rm -rf /var/lib/apt/lists/*

# glibc security update, pinned. Every glibc package the image has installed (dpkg names glibc as its source
# package), held or not, is upgraded to exactly 2.35-0ubuntu3.19; a held one stops the build, because apt
# changes no held package under -y. The packages come from one dated Ubuntu snapshot, snapshot.ubuntu.com,
# jammy-security pocket only (the step reads no other apt source), so two builds of one commit install the same
# packages, as the named Amazon Linux release does for the Lambda images; the live archive lists only its newest
# version, so a pin against it would fail once Ubuntu publishes a later one. The checks at the end fail the
# build if the installed package names changed (the update adds and removes nothing) or if any of those
# packages is still below the fixed version.
RUN printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s jammy-security main\n' \
        "https://snapshot.ubuntu.com/ubuntu/20261218T000000Z" > /tmp/vams-glibc-snapshot.list && \
    pkgs="$(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${source:Package}\n' | awk 'substr($1, 2, 1) == "i" && $3 == "glibc" {print $2}')" && \
    test -n "$pkgs" && echo "glibc packages: $pkgs" && \
    before="$(dpkg-query -W -f='${binary:Package}\n')" && \
    apt-get -o Dir::Etc::SourceList=/tmp/vams-glibc-snapshot.list -o Dir::Etc::SourceParts=- update && \
    apt-get -o Dir::Etc::SourceList=/tmp/vams-glibc-snapshot.list -o Dir::Etc::SourceParts=- \
        install -y --no-install-recommends --only-upgrade $(for p in $pkgs; do echo "$p=2.35-0ubuntu3.19"; done) && \
    rm -rf /var/lib/apt/lists/* /tmp/vams-glibc-snapshot.list && \
    { test "$(dpkg-query -W -f='${binary:Package}\n')" = "$before" || { echo "the glibc update changed the installed package names"; exit 1; }; } && \
    for p in $pkgs; do \
        v="$(dpkg-query -W -f='${Version}' "$p")"; \
        dpkg --compare-versions "$v" ge 2.35-0ubuntu3.19 || { echo "$p is $v, below 2.35-0ubuntu3.19"; exit 1; }; \
    done

# Install AWS CLI v2
# The installer URL carries the version, so a rebuild installs the CLI this image was built and
# validated with rather than whatever is current. Override with --build-arg to move it.
ARG AWS_CLI_VERSION=2.36.39
RUN curl "https://awscli.amazonaws.com/awscli-exe-linux-x86_64-${AWS_CLI_VERSION}.zip" -o "awscliv2.zip" && \
    unzip awscliv2.zip && \
    ./aws/install && \
    rm -rf awscliv2.zip aws && \
    rm -rf /usr/local/aws-cli/v2/*/dist/awscli/examples

# Initialize git-lfs
RUN git lfs install

# Set Python 3.10 as default
RUN update-alternatives --install /usr/bin/python python /usr/bin/python3.10 1 && \
    update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.10 1

# Install UV package manager
COPY --from=ghcr.io/astral-sh/uv:0.8.12 /uv /usr/local/bin/uv

ENV UV_SYSTEM_PYTHON=1
ENV PYTHONPATH=/workspace

# Clone Isaac-GR00T, pinned to a commit. STABLE_COMMIT is the revision this image's GPU runs were
# validated against; override with --build-arg to move the pin. A full 40-character commit id is
# required, since the rev-parse check below rejects a branch or tag name (both of which move).
ARG GR00T_REPO=https://github.com/NVIDIA/Isaac-GR00T.git
RUN git clone ${GR00T_REPO} /workspace && \
    cd /workspace && \
    git checkout --detach ${STABLE_COMMIT} && \
    test "$(git rev-parse HEAD)" = "${STABLE_COMMIT}" && \
    git rev-parse HEAD > /workspace/VAMS_UPSTREAM_COMMIT && \
    git log -1 --format="Isaac-GR00T %H %ai %s"

WORKDIR /workspace

# Install dependencies
RUN uv pip install --upgrade pip setuptools wheel
RUN uv pip install --no-cache -e .[base]
RUN pip install --no-build-isolation flash-attn==2.7.1.post4
RUN uv pip install --no-cache gpustat

# Copy VAMS container code
RUN mkdir -p /opt/ml/code
COPY __main__.py inference.py evaluation.py model_manager.py manifest_io.py entrypoint.sh /opt/ml/code/
# Strip CRLF line endings from entrypoint.sh in case the source was bundled
# from a Windows working tree; otherwise the shebang becomes `/bin/bash\r`
# and the kernel returns ENOENT ("no such file or directory") on exec.
RUN sed -i 's/\r$//' /opt/ml/code/entrypoint.sh && chmod +x /opt/ml/code/entrypoint.sh

# Copy finetune training script to expected location
RUN mkdir -p /workspace/scripts
COPY finetune_gr00t.py /workspace/scripts/finetune_gr00t.py

WORKDIR /opt/ml/code
# Isolated AWS Batch GPU job (no inbound listener) built on a root-only NVIDIA base image; running
# as a non-root USER needs a uid/volume-permission design first -- suppressed for the 2.6.1 gate per
# release policy, flagged for follow-up.
# nosemgrep: dockerfile.security.missing-user-entrypoint.missing-user-entrypoint
ENTRYPOINT ["/opt/ml/code/entrypoint.sh"]
