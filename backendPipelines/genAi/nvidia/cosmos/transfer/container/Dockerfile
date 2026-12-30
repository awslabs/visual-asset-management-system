# VAMS Cosmos Transfer 2.5 Pipeline Container
# Based on the official NVIDIA Cosmos-Transfer2.5 pattern
# https://github.com/nvidia-cosmos/cosmos-transfer2.5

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

# Install uv package manager
COPY --from=ghcr.io/astral-sh/uv:0.8.12@sha256:f64ad69940b634e75d2e4d799eb5238066c5eeda49f76e782d4873c3d014ea33 /uv /uvx /usr/local/bin/

# Create the non-root runtime user up front (issue #327) so HOME is fixed BEFORE the uv steps
# below, but stay root for the build: /opt is root-owned, so cloning into /opt/cosmos-transfer2.5,
# apt-get, the /usr/local/cuda symlink and creating /opt/ml/code all need root. uv resolves its
# download cache (~/.cache/uv) and managed CPython (~/.local/share/uv/python) from $HOME and the
# venv's python is a symlink into that install; building with HOME=/home/vams puts them where uid
# 10000 can reach them. Ownership of the venv tree is fixed up in the uv sync layer below; USER is
# switched to 10000 only after the last root step.
RUN groupadd -g 10000 vams && \
    useradd -u 10000 -g 10000 -m -d /home/vams -s /bin/bash vams
ENV HOME=/home/vams

# Clone cosmos-transfer2.5, pinned to a commit. A clone with no ref makes the framework version
# part of WHEN the image was built rather than of what VAMS commit built it, and two things here
# depend on the revision being fixed: `uv sync --locked` below resolves against the lockfile AT
# this commit, and entrypoint.sh patches checkpoint_db.py by matching an exact upstream source
# line, which silently no-ops when upstream edits that line. Override with --build-arg to move the
# pin; a full 40-character commit id is required, since the rev-parse check below rejects a branch
# or tag name (both of which move).
ARG COSMOS_TRANSFER_REPO=https://github.com/nvidia-cosmos/cosmos-transfer2.5.git
ARG COSMOS_TRANSFER_COMMIT=2ff49d0717af02057ae79bc75c00fbff9da1b4e7
RUN git clone ${COSMOS_TRANSFER_REPO} /opt/cosmos-transfer2.5 && \
    cd /opt/cosmos-transfer2.5 && \
    git checkout --detach ${COSMOS_TRANSFER_COMMIT} && \
    test "$(git rev-parse HEAD)" = "${COSMOS_TRANSFER_COMMIT}" && \
    git rev-parse HEAD > /opt/cosmos-transfer2.5/VAMS_UPSTREAM_COMMIT && \
    git log -1 --format="cosmos-transfer2.5 %H %ai %s"

# Install Python dependencies using uv
WORKDIR /opt/cosmos-transfer2.5
# Pin Python 3.10 because flash-attn==2.7.3+cu128.torch27 only ships a cp310 wheel.
# Upstream cosmos-transfer2.5 previously provided a .python-version pin; if that pin
# is absent uv will default to the newest CPython (3.13+) and the flash-attn install fails.
RUN uv python pin 3.10
RUN uv sync --locked --extra=cu128 --python 3.10

# Upgrade NCCL to a CUDA 12.8 compatible version.
# The uv sync installs NCCL 2.26.2+cuda12.2 which is incompatible with CUDA 12.8 compat driver.
# This must match the CUDA version provided by the compat libraries. The version and its hashes come from
# requirements-nccl.lock, the uv export of uv.lock (its header holds the command).
COPY requirements-nccl.lock /tmp/requirements-nccl.lock
# --no-config: the project's [tool.uv] override-dependencies (numpy>=2.0.0) are for its own sync; under
# --require-hashes uv would refuse them as unpinned requirements of this install.
# This is the last step that changes the venv, and entrypoint.sh does not sync it again: a later
# `uv sync` would put upstream's locked NCCL back.
RUN uv pip install --no-config --python .venv/bin/python --require-hashes --only-binary :all: \
    -r /tmp/requirements-nccl.lock

# Install python3-dev for Python.h headers (needed by Triton JIT compilation of cuda_utils.c)
# Must be installed AFTER uv sync to avoid conflicts with uv's standalone Python
RUN apt-get update && apt-get install -y --no-install-recommends python3-dev && rm -rf /var/lib/apt/lists/*

# Triton JIT compiles cuda_utils.c against Python.h at /usr/include/python3.10/. The uv-managed
# standalone Python keeps its headers in the venv, so link them into place here at build time (as
# root) rather than in the entrypoint: the runtime user (uid 10000) cannot write under /usr/include.
RUN PYTHON_INCLUDE=$(/opt/cosmos-transfer2.5/.venv/bin/python -c "import sysconfig; print(sysconfig.get_path('include'))" 2>/dev/null) && \
    if [ -n "$PYTHON_INCLUDE" ] && [ -f "$PYTHON_INCLUDE/Python.h" ]; then \
        mkdir -p /usr/include/python3.10 && ln -sf "$PYTHON_INCLUDE"/* /usr/include/python3.10/; \
    fi

# Fix for Triton JIT compilation in containerized environments:
# Create unversioned libcuda.so symlink (compat dir only has .so.1)
#
# The CUDA forward-compatibility libraries in /usr/local/cuda-12.8/compat are NOT registered with
# ldconfig. Forward compatibility only works when the host driver is older than the container's CUDA
# runtime; when the host driver is newer (the Amazon Linux 2023 NVIDIA AMI ships a CUDA 13 driver),
# a system-wide compat libcuda.so.1 shadows the host driver and CUDA initialization fails with
# error 803, "system has unsupported display driver / cuda driver combination". The compat path stays
# on disk so the Triton JIT link step can still reference it explicitly for compilation.
RUN ln -sf /usr/local/cuda-12.8/compat/libcuda.so.1 /usr/local/cuda-12.8/compat/libcuda.so

# Create code directory and copy VAMS container code
RUN mkdir -p /opt/ml/code
COPY __main__.py model_manager.py inference.py manifest_io.py entrypoint.sh /opt/ml/code/
# Strip CRLF line endings from entrypoint.sh in case the source was bundled
# from a Windows working tree; otherwise the shebang becomes `/bin/bash\r`
# and the kernel returns ENOENT ("no such file or directory") on exec.
RUN sed -i 's/\r$//' /opt/ml/code/entrypoint.sh && chmod +x /opt/ml/code/entrypoint.sh
# Normalize read/traverse bits: COPY preserves the build host's umask, so on a hardened host
# (umask 077/027) these files land root-owned 600/640 and the non-root USER below cannot read them
# (PermissionError at import). a+rX = world-read files + traverse dirs, no plain-file exec bit.
RUN chmod -R a+rX /opt/ml/code

# Add the venv bin to PATH so python/torchrun are available without activation
ENV PATH="/opt/cosmos-transfer2.5/.venv/bin:$PATH"

# Point the uv and Triton caches uid 10000 writes to at home-owned dirs and pre-create them, then hand
# the runtime user ownership of everything it writes: the venv/framework tree (the entrypoint patches
# checkpoint_db.py under it), the code dir, and $HOME. HF_HOME is deliberately not set here: __main__.py
# points it at this pipeline's directory of the EFS cache, and entrypoint.sh, which runs first, sweeps
# stale download files under /mnt/efs/cosmos-models/hf_cache only while HF_HOME is unset. Until then
# huggingface_hub uses its default, $HOME/.cache/huggingface.
ENV UV_CACHE_DIR=/home/vams/.cache/uv \
    TRITON_CACHE_DIR=/home/vams/.triton
RUN mkdir -p /home/vams/.cache/uv /home/vams/.cache/huggingface /home/vams/.triton && \
    chown -R vams:vams /home/vams /opt/cosmos-transfer2.5 /opt/ml/code

WORKDIR /opt/ml/code

# Run as the non-root vams user (issue #327), switched only after the last root-owned build step.
# The EFS model cache mount point is owned by this uid/gid via userdata chown after mount, so the
# container can read/write cached model weights without root.
# Numeric form so runtime runAsNonRoot checks can verify it without reading the image's /etc/passwd.
USER 10000:10000

ENTRYPOINT ["/opt/ml/code/entrypoint.sh"]
