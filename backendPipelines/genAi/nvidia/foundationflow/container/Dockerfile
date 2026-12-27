# VAMS NVIDIA FoundationFlow scene-flow pipeline container
# Upstream: https://github.com/nvidia-isaac/FoundationFlow (NVIDIA License: non-commercial research or
# evaluation use only). The image is built in the operator's own account and is not distributed.
#
# Two stages. The builder compiles FoundationFlow's CUDA correlation kernel on the CUDA development image;
# the runtime stage is the CUDA base image of the same release with the built virtual environment copied
# in, so no compiler ships in the image that runs.

# ---------------------------------------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------------------------------------
# Base pinned by digest: the tag records which release the digest resolves to. Move the tag and the digest
# together.
FROM nvidia/cuda:12.8.1-devel-ubuntu24.04@sha256:520292dbb4f755fd360766059e62956e9379485d9e073bbd2f6e3c20c270ed66 AS builder

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    curl \
    git \
    python3 \
    python3-dev \
    python3-venv \
    unzip \
    && rm -rf /var/lib/apt/lists/*

# AWS CLI v2 at a fixed version, checked against its SHA-256 in the same instruction. It installs into
# /usr/local/aws-cli, which the runtime stage copies.
ARG AWS_CLI_VERSION=2.36.39
ARG AWS_CLI_SHA256=2b337174417c159f8fd825637841f5425308108bd6f99681664409fb0d7ebe01
RUN curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64-${AWS_CLI_VERSION}.zip" -o "awscliv2.zip" && \
    echo "${AWS_CLI_SHA256}  awscliv2.zip" | sha256sum -c - && \
    unzip -q awscliv2.zip && \
    ./aws/install && \
    rm -rf aws awscliv2.zip

# The image's Python set: the hashed exports of this folder's uv.lock, wheels only. torch comes from the
# PyTorch CUDA 12.8 index; every other package from PyPI.
RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
ENV VIRTUAL_ENV=/opt/venv
COPY requirements-build.lock requirements.lock out-of-lock.json /opt/locks/
RUN pip install --no-cache-dir --require-hashes --no-deps --only-binary :all: -r /opt/locks/requirements-build.lock
RUN pip install --no-cache-dir --require-hashes --no-deps --only-binary :all: \
    --extra-index-url https://download.pytorch.org/whl/cu128 \
    -r /opt/locks/requirements.lock

# FoundationFlow, pinned to a commit: a clone with no ref would make the model code part of WHEN the image
# was built. Override with --build-arg to move the pin; a full 40-character commit id is required, since the
# rev-parse check rejects a branch or tag name.
ARG FOUNDATIONFLOW_REPO=https://github.com/nvidia-isaac/FoundationFlow.git
ARG FOUNDATIONFLOW_COMMIT=62f8dfbddf5872aba05513385640edcb49d37aca
RUN git clone ${FOUNDATIONFLOW_REPO} /opt/FoundationFlow && \
    cd /opt/FoundationFlow && \
    git checkout --detach ${FOUNDATIONFLOW_COMMIT} && \
    test "$(git rev-parse HEAD)" = "${FOUNDATIONFLOW_COMMIT}" && \
    git rev-parse HEAD > /opt/FoundationFlow/VAMS_UPSTREAM_COMMIT && \
    git log -1 --format="FoundationFlow %H %ai %s"

# The package and its CUDA correlation kernel, built against the locked torch (no build isolation, no
# dependency resolution). The kernel is compiled for NVIDIA Ampere (A100 8.0, A10G 8.6), Ada Lovelace
# (L4 and L40S 8.9) and Hopper (H100 9.0), with PTX for later GPUs; Turing and Volta are not supported.
ENV TORCH_CUDA_ARCH_LIST="8.0;8.6;8.9;9.0+PTX"
ENV MAX_JOBS=4
RUN pip install --no-cache-dir --no-deps --no-build-isolation /opt/FoundationFlow && \
    pip install --no-cache-dir --no-deps --no-build-isolation \
        /opt/FoundationFlow/foundationflow/model/motion/correlation_cuda

# The build fails here, not at run time, when the kernel is missing or lacks an architecture: upstream falls
# back to a slower pure-PyTorch lookup when the extension cannot be imported, which would hide a broken build
# as a slow pipeline. The extension links torch's own libraries (libc10.so), so torch is imported before it
# in every check. pip check fails on a missing or conflicting dependency.
RUN python -c "import torch, foundationflow, foundationflow_correlation; print('torch', torch.__version__, 'cuda', torch.version.cuda)" && \
    KERNEL="$(python -c 'import torch, foundationflow_correlation as m; print(m.__file__)')" && \
    for arch in sm_80 sm_86 sm_89 sm_90; do \
        cuobjdump --list-elf "$KERNEL" | grep -q "$arch" || { echo "correlation kernel lacks $arch"; exit 1; }; \
    done && \
    pip check

# ---------------------------------------------------------------------------------------------------------
# Runtime
# ---------------------------------------------------------------------------------------------------------
FROM nvidia/cuda:12.8.1-base-ubuntu24.04@sha256:133c78a0575303be34164d0b90137a042172bdf60696af01a3c424ab402d86e2

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1

# The interpreter the virtual environment was made from, and ffmpeg for the sequence video (H.264).
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    ffmpeg \
    python3 \
    && rm -rf /var/lib/apt/lists/*

# glibc and shadow security updates, pinned. Every glibc package the image has installed (dpkg names glibc as its
# source package), held or not, is upgraded to exactly 2.39-0ubuntu8.13, and every shadow package (login, passwd
# and any other the image has) to exactly 1:4.13+dfsg1-4ubuntu3.4; a held one stops the build, because apt changes
# no held package under -y. The packages come from dated Ubuntu snapshots, snapshot.ubuntu.com, noble-security
# pocket only (the step reads no other apt source), so two builds of one commit install the same packages, as the
# named Amazon Linux release does for the Lambda images; the live archive lists only its newest version, so a pin
# against it would fail once Ubuntu publishes a later one. Two snapshots, because no single one lists both versions
# at the 7-day release age: shadow 1:4.13+dfsg1-4ubuntu3.4 reached 7 days in noble-security on 2026-12-23, after
# glibc 2.39-0ubuntu8.14 had replaced 2.39-0ubuntu8.13 there. apt takes a version from the first entry that lists
# it, so shadow comes from the 2026-12-24 snapshot and glibc from the 2026-12-18 one, the only one of the two that
# lists it. The checks at the end fail the build if the installed package names changed (the updates add and remove
# nothing) or if any of those packages is still below its fixed version.
RUN printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s noble-security main\n' \
        "https://snapshot.ubuntu.com/ubuntu/20261224T000000Z" \
        "https://snapshot.ubuntu.com/ubuntu/20261218T000000Z" > /tmp/vams-glibc-snapshot.list && \
    pkgs="$(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${source:Package}\n' | awk 'substr($1, 2, 1) == "i" && $3 == "glibc" {print $2}')" && \
    test -n "$pkgs" && echo "glibc packages: $pkgs" && \
    shadow_pkgs="$(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${source:Package}\n' | awk 'substr($1, 2, 1) == "i" && $3 == "shadow" {print $2}')" && \
    test -n "$shadow_pkgs" && echo "shadow packages: $shadow_pkgs" && \
    before="$(dpkg-query -W -f='${binary:Package}\n')" && \
    apt-get -o Dir::Etc::SourceList=/tmp/vams-glibc-snapshot.list -o Dir::Etc::SourceParts=- update && \
    apt-get -o Dir::Etc::SourceList=/tmp/vams-glibc-snapshot.list -o Dir::Etc::SourceParts=- \
        install -y --no-install-recommends --only-upgrade $(for p in $pkgs; do echo "$p=2.39-0ubuntu8.13"; done) \
        $(for p in $shadow_pkgs; do echo "$p=1:4.13+dfsg1-4ubuntu3.4"; done) && \
    rm -rf /var/lib/apt/lists/* /tmp/vams-glibc-snapshot.list && \
    { test "$(dpkg-query -W -f='${binary:Package}\n')" = "$before" || { echo "the glibc and shadow update changed the installed package names"; exit 1; }; } && \
    for p in $pkgs; do \
        v="$(dpkg-query -W -f='${Version}' "$p")"; \
        dpkg --compare-versions "$v" ge 2.39-0ubuntu8.13 || { echo "$p is $v, below 2.39-0ubuntu8.13"; exit 1; }; \
    done && \
    for p in $shadow_pkgs; do \
        v="$(dpkg-query -W -f='${Version}' "$p")"; \
        dpkg --compare-versions "$v" ge 1:4.13+dfsg1-4ubuntu3.4 || { echo "$p is $v, below 1:4.13+dfsg1-4ubuntu3.4"; exit 1; }; \
    done

# Non-root runtime user. The shared model cache on EFS is owned by this uid/gid (launch template userdata).
RUN groupadd -g 10000 vams && \
    useradd -u 10000 -g 10000 -m -d /home/vams -s /bin/bash vams
ENV HOME=/home/vams

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /usr/local/aws-cli /usr/local/aws-cli
COPY --from=builder /opt/FoundationFlow/VAMS_UPSTREAM_COMMIT /opt/foundationflow/VAMS_UPSTREAM_COMMIT
COPY --from=builder /opt/FoundationFlow/LICENSE /opt/foundationflow/LICENSE
COPY --from=builder /opt/FoundationFlow/THIRD_PARTY_NOTICES.md /opt/foundationflow/THIRD_PARTY_NOTICES.md
COPY --from=builder /opt/FoundationFlow/foundationflow/model/backbones/dinov3/LICENSE.md /opt/foundationflow/DINOv3_LICENSE.md
RUN ln -s /usr/local/aws-cli/v2/current/bin/aws /usr/local/bin/aws && \
    /opt/venv/bin/python -c "import torch, foundationflow, foundationflow_correlation" && \
    aws --version
ENV PATH="/opt/venv/bin:$PATH"
ENV VIRTUAL_ENV=/opt/venv

# VAMS container code. a+rX on the line after the COPY: COPY keeps the build host's umask, and a hardened host
# would leave files the non-root user cannot read.
RUN mkdir -p /opt/ml/code && chown vams:vams /opt/ml/code
COPY __main__.py entrypoint.sh inference.py inputs.py manifest_io.py model_manager.py outputs.py sceneflow_rules.py /opt/ml/code/
RUN chmod -R a+rX /opt/ml/code && \
    sed -i 's/\r$//' /opt/ml/code/entrypoint.sh && chmod +x /opt/ml/code/entrypoint.sh

WORKDIR /opt/ml/code

# Numeric form so a runAsNonRoot check can verify it without reading the image's /etc/passwd.
USER 10000:10000

ENTRYPOINT ["/opt/ml/code/entrypoint.sh"]
