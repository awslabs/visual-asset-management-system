# VAMS Cosmos 3 (omni) Pipeline Container
# Built on the NVIDIA Cosmos framework (https://github.com/NVIDIA/cosmos-framework)

# Base pinned by digest: the tag records which release the digest resolves to, and a re-pointed tag
# cannot change what a rebuild of this commit pulls. Move the tag and the digest together.
FROM nvidia/cuda:12.8.1-cudnn-devel-ubuntu24.04@sha256:24c8e3581ea6330038b0d374920721983312627f8adbfcf390bdb4b399d280ed

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1

# Install system dependencies
RUN apt-get update && apt-get install -y \
    curl \
    ffmpeg \
    git \
    git-lfs \
    tree \
    wget \
    unzip \
    && rm -rf /var/lib/apt/lists/*

# glibc security update, pinned. Every glibc package the image has installed (dpkg names glibc as its
# source package), held or not, is upgraded to exactly 2.39-0ubuntu8.13; a held one stops the build, because
# apt changes no held package under -y. The packages come from one dated Ubuntu snapshot, snapshot.ubuntu.com,
# noble-security pocket only (the step reads no other apt source), so two builds of one commit install the
# same packages, as the named Amazon Linux release does for the Lambda images; the live archive lists only its
# newest version, so a pin against it would fail once Ubuntu publishes a later one. The checks at the end fail
# the build if the installed package names changed (the update adds and removes nothing) or if any of those
# packages is still below the fixed version.
RUN printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s noble-security main\n' \
        "https://snapshot.ubuntu.com/ubuntu/20261218T000000Z" > /tmp/vams-glibc-snapshot.list && \
    pkgs="$(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${source:Package}\n' | awk 'substr($1, 2, 1) == "i" && $3 == "glibc" {print $2}')" && \
    test -n "$pkgs" && echo "glibc packages: $pkgs" && \
    before="$(dpkg-query -W -f='${binary:Package}\n')" && \
    apt-get -o Dir::Etc::SourceList=/tmp/vams-glibc-snapshot.list -o Dir::Etc::SourceParts=- update && \
    apt-get -o Dir::Etc::SourceList=/tmp/vams-glibc-snapshot.list -o Dir::Etc::SourceParts=- \
        install -y --no-install-recommends --only-upgrade $(for p in $pkgs; do echo "$p=2.39-0ubuntu8.13"; done) && \
    rm -rf /var/lib/apt/lists/* /tmp/vams-glibc-snapshot.list && \
    { test "$(dpkg-query -W -f='${binary:Package}\n')" = "$before" || { echo "the glibc update changed the installed package names"; exit 1; }; } && \
    for p in $pkgs; do \
        v="$(dpkg-query -W -f='${Version}' "$p")"; \
        dpkg --compare-versions "$v" ge 2.39-0ubuntu8.13 || { echo "$p is $v, below 2.39-0ubuntu8.13"; exit 1; }; \
    done

# Initialize git-lfs
RUN git lfs install

# Install AWS CLI v2
# The installer URL carries the version, so a rebuild installs the CLI this image was built and
# validated with rather than whatever is current. Override with --build-arg to move it.
ARG AWS_CLI_VERSION=2.36.39
RUN curl "https://awscli.amazonaws.com/awscli-exe-linux-x86_64-${AWS_CLI_VERSION}.zip" -o "awscliv2.zip" && \
    unzip awscliv2.zip && \
    ./aws/install && \
    rm -rf aws awscliv2.zip

# Install uv package manager (cosmos-framework requires uv >= 0.11.3)
COPY --from=ghcr.io/astral-sh/uv:0.11.28 /uv /uvx /usr/local/bin/

# Clone the NVIDIA Cosmos framework (serves all Cosmos 3 variants), pinned to a commit.
# The upstream default branch advances daily, so a clone with no ref makes the framework version part
# of WHEN the image was built: two builds of the same VAMS commit carry different inference code, and
# a rebuild to pick up a VAMS change also silently takes months of upstream change with it. Override
# with --build-arg to move the pin; a full 40-character commit id is required, since the rev-parse
# check below rejects a branch or tag name (both of which move).
ARG COSMOS_FRAMEWORK_REPO=https://github.com/NVIDIA/cosmos-framework.git
ARG COSMOS_FRAMEWORK_COMMIT=6ea69664ab873320d026fcaebda3f9674332028e
RUN git clone ${COSMOS_FRAMEWORK_REPO} /opt/cosmos-framework && \
    cd /opt/cosmos-framework && \
    git checkout --detach ${COSMOS_FRAMEWORK_COMMIT} && \
    test "$(git rev-parse HEAD)" = "${COSMOS_FRAMEWORK_COMMIT}" && \
    git rev-parse HEAD > /opt/cosmos-framework/VAMS_UPSTREAM_COMMIT && \
    git log -1 --format="cosmos-framework %H %ai %s"

# Install Python dependencies using uv. The extras carry the runtime libraries
# the inference entrypoint imports (iopath, fvcore, and friends); the
# `cu128-train` group pins the CUDA 12.8 torch stack (torch, flash-attn, natten,
# transformer-engine) from the NVIDIA cosmos and PyTorch indexes.
WORKDIR /opt/cosmos-framework
RUN uv sync --all-extras --group cu128-train

# Create code directory and copy VAMS container code
RUN mkdir -p /opt/ml/code
COPY __main__.py model_manager.py inference.py manifest_io.py entrypoint.sh /opt/ml/code/
# Strip CRLF line endings from entrypoint.sh in case the source was bundled
# from a Windows working tree; otherwise the shebang becomes `/bin/bash\r`
# and the kernel returns ENOENT ("no such file or directory") on exec.
RUN sed -i 's/\r$//' /opt/ml/code/entrypoint.sh && chmod +x /opt/ml/code/entrypoint.sh

# Add the venv bin to PATH so python/torchrun are available without activation
ENV PATH="/opt/cosmos-framework/.venv/bin:$PATH"

WORKDIR /opt/ml/code
# Isolated AWS Batch GPU job (no inbound listener) built on a root-only NVIDIA base image; running
# as a non-root USER needs a uid/volume-permission design first -- suppressed for the 2.6.1 gate per
# release policy, flagged for follow-up.
# nosemgrep: dockerfile.security.missing-user-entrypoint.missing-user-entrypoint
ENTRYPOINT ["/opt/ml/code/entrypoint.sh"]
