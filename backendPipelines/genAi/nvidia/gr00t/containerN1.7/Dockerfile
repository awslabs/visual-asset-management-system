# VAMS GR00T N1.7 Fine-Tuning Pipeline Container
# Based on the NVIDIA Isaac-GR00T Dockerfile (docker/Dockerfile at the pinned commit)
# https://github.com/NVIDIA/Isaac-GR00T

# Base pinned by digest: the tag records which release the digest resolves to, and a re-pointed tag
# cannot change what a rebuild of this commit pulls. Move the tag and the digest together. Same base as the
# Cosmos Predict 2.5 image: CUDA 12.8 (what the torch cu128 wheels and the flash-attn cu12 wheel need) on
# Ubuntu 24.04, whose Python 3.12 is the version Isaac-GR00T N1.7 requires.
FROM nvidia/cuda:12.8.1-cudnn-devel-ubuntu24.04@sha256:24c8e3581ea6330038b0d374920721983312627f8adbfcf390bdb4b399d280ed

ARG STABLE_COMMIT=83485ee431d67abd90f3d7032e917df368bef05f

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1

# System dependencies. FFmpeg 6 from Ubuntu 24.04 is in the 4-7 range torchcodec 0.8 decodes with; the compiler
# and Python headers are for the one source-only package of the lock (antlr4-python3-runtime) and Triton's
# kernel launcher, which torch compiles at run time.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl unzip \
    git git-lfs \
    build-essential \
    ffmpeg \
    python3.12 python3.12-dev python3.12-venv \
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

# Non-root runtime user (issue #327), created up front so HOME is fixed BEFORE the uv steps below, which keep
# their cache under $HOME. Ubuntu 24.04 images ship a uid 1000 `ubuntu` user; the VAMS user is uid/gid 10000, the
# owner the launch template's EFS chown sets.
RUN groupadd -g 10000 vams && \
    useradd -u 10000 -g 10000 -m -d /home/vams -s /bin/bash vams
ENV HOME=/home/vams

# Initialize git-lfs (writes $HOME/.gitconfig, i.e. /home/vams/.gitconfig, so the runtime user sees it)
RUN git lfs install

# Install AWS CLI v2
# The installer URL carries the version, so a rebuild installs the CLI this image was built and
# validated with rather than whatever is current. Override with --build-arg to move it.
ARG AWS_CLI_VERSION=2.36.39
RUN curl "https://awscli.amazonaws.com/awscli-exe-linux-x86_64-${AWS_CLI_VERSION}.zip" -o "awscliv2.zip" && \
    unzip awscliv2.zip && \
    ./aws/install && \
    rm -rf awscliv2.zip aws && \
    rm -rf /usr/local/aws-cli/v2/*/dist/awscli/examples

# Install UV package manager
COPY --from=ghcr.io/astral-sh/uv:0.8.12@sha256:f64ad69940b634e75d2e4d799eb5238066c5eeda49f76e782d4873c3d014ea33 /uv /usr/local/bin/uv

# Clone Isaac-GR00T, pinned to a commit of `main` (GR00T N1.7). STABLE_COMMIT is the revision this image's GPU runs
# were validated against; override with --build-arg to move the pin. A full 40-character commit id is required,
# since the rev-parse check below rejects a branch or tag name (both of which move). GIT_LFS_SKIP_SMUDGE leaves the
# repository's demo datasets as pointer files, so they are not baked into the image. The submodules under
# external_dependencies/ (LIBERO, RoboCasa, SimplerEnv) are not cloned: they serve the closed-loop simulation
# benchmarks only, which this pipeline does not run, and the build imports the fine-tune and evaluation entry
# points below without them.
ARG GR00T_REPO=https://github.com/NVIDIA/Isaac-GR00T.git
RUN GIT_LFS_SKIP_SMUDGE=1 git clone ${GR00T_REPO} /workspace && \
    cd /workspace && \
    git checkout --detach ${STABLE_COMMIT} && \
    test "$(git rev-parse HEAD)" = "${STABLE_COMMIT}" && \
    git rev-parse HEAD > /workspace/VAMS_UPSTREAM_COMMIT && \
    git log -1 --format="Isaac-GR00T %H %ai %s"

WORKDIR /workspace

# Stop the build when Isaac-GR00T's dependency list or flash-attn wheel at the clone differ from the copy
# requirements.lock was resolved from (upstream-requirements.json, which pyproject.toml repeats). The check reads both
# with the system Python 3.12 alone (tomllib), before any package is installed.
COPY check_upstream_requirements.py upstream-requirements.json /tmp/gr00t-check/
RUN python3.12 /tmp/gr00t-check/check_upstream_requirements.py /workspace/pyproject.toml /tmp/gr00t-check/upstream-requirements.json && \
    rm -rf /tmp/gr00t-check

# Python environment. Ubuntu 24.04 marks its system Python as externally managed (PEP 668), so the image installs
# into its own virtual environment, built from the system Python 3.12, and puts it first on PATH.
ENV VIRTUAL_ENV=/opt/gr00t-venv
ENV PATH="/opt/gr00t-venv/bin:${PATH}"
RUN uv venv --python /usr/bin/python3.12 /opt/gr00t-venv

# Install dependencies: every file at the version and hash in requirements.lock, the uv export of uv.lock
# (Isaac-GR00T's `dependencies` at the STABLE_COMMIT above, copied into pyproject.toml, with the versions of its
# override-dependencies in place of upstream's pins and without tensorrt, deepspeed and datasets; the header holds
# the command). torch and torchvision are the CUDA 12.8 builds from the PyTorch index and flash-attn the prebuilt
# wheel the lock names by URL. The main lock is installed with the environment's pip (from requirements-build.lock),
# not uv: the PyTorch index also serves CUDA builds of other packages (torchcodec 0.8.0+cu128), which `==0.8.0`
# matches, and pip keeps only the files whose hash the lock holds, so each package comes from the index that serves
# its locked file. One package publishes no wheel (antlr4-python3-runtime), so it builds from its hashed source
# against the build tools of requirements-build.lock (the `build` group), installed first: `--no-build-isolation`
# keeps the build from fetching unhashed tools. Isaac-GR00T itself is then installed from the pinned clone, without
# dependencies.
COPY requirements-build.lock requirements.lock /tmp/gr00t/
RUN uv pip install --no-cache --require-hashes --only-binary :all: -r /tmp/gr00t/requirements-build.lock
RUN python -m pip install --no-cache-dir --require-hashes --no-build-isolation \
        --extra-index-url https://download.pytorch.org/whl/cu128 \
        -r /tmp/gr00t/requirements.lock && \
    python -m pip check
# `pip check` runs above, before gr00t is installed: gr00t's own metadata names upstream's exact pins and the
# packages the lock leaves out on purpose (see pyproject.toml's override-dependencies), which pip check would report.
RUN python -m pip install --no-cache-dir --no-deps --no-build-isolation -e . && \
    rm -rf /tmp/gr00t

# The run's entry points import with this environment: fine-tuning (launch_finetune.py) and open-loop evaluation
# (open_loop_eval.py), plus the GPU and video libraries they load later (flash-attn, torchcodec) and the parquet
# engine pandas looks up only when it reads the dataset (pyarrow). A dependency the lock leaves out, or a moved pin
# that breaks an import, fails the build here instead of a GPU job.
RUN python -c "import importlib, sys; sys.path.insert(0, '/workspace'); \
[importlib.import_module(m) for m in ('gr00t.experiment.launch_finetune', 'gr00t.eval.open_loop_eval', \
'gr00t.data.embodiment_tags', 'flash_attn', 'torchcodec', 'cv2')]; \
import pandas.io.parquet; pandas.io.parquet.get_engine('auto'); print('GR00T N1.7 entry points import')"

# Copy VAMS container code
RUN mkdir -p /opt/ml/code
COPY __main__.py inference.py evaluation.py model_manager.py manifest_io.py n1_7_config.py n1_7_profile.py entrypoint.sh /opt/ml/code/
# The embodiment tags and modality configurations VAMS names (n1_7_profile.py) must exist in this clone: a tag
# upstream renamed or removed, or a modality configuration file that moved, fails the build.
RUN cd /opt/ml/code && python -c "import n1_7_profile, sys; sys.exit(n1_7_profile.check_against_clone('/workspace'))"
# Strip CRLF line endings from entrypoint.sh in case the source was bundled
# from a Windows working tree; otherwise the shebang becomes `/bin/bash\r`
# and the kernel returns ENOENT ("no such file or directory") on exec.
RUN sed -i 's/\r$//' /opt/ml/code/entrypoint.sh && chmod +x /opt/ml/code/entrypoint.sh
# Normalize read/traverse bits: COPY preserves the build host's umask, so on a hardened host
# (umask 077/027) these files land root-owned 600/640 and the non-root USER below cannot read them
# (PermissionError at import). a+rX = world-read files + traverse dirs, no plain-file exec bit.
RUN chmod -R a+rX /opt/ml/code

WORKDIR /opt/ml/code

# Give the runtime user a real HOME plus ownership of every tree it writes at run time: /opt/ml/code (cwd) and
# /workspace (the gr00t package, whose editable install writes nothing at run time, and the working directory
# of the fine-tune and evaluation processes). GR00T's EFS model cache is NOT fronted by an access point (its file
# system lives in gr00tCommon-construct.ts); the launch-template userdata mounts the EFS root and
# `chown -R 10000:10000` the mount dir after mounting, so ownership is handled there. Point the Triton and uv caches
# at home-owned dirs and pre-create them. HF_HOME is deliberately not set here: __main__.py points it at this
# pipeline's directory of the EFS cache, and entrypoint.sh, which runs first, sweeps stale download files under
# /mnt/efs/gr00t-models/hf_cache only while HF_HOME is unset.
ENV UV_CACHE_DIR=/home/vams/.cache/uv \
    TRITON_CACHE_DIR=/home/vams/.triton
RUN mkdir -p /home/vams/.cache/uv /home/vams/.triton && \
    chown -R vams:vams /home/vams /opt/ml/code /workspace

# Run as the non-root vams user (issue #327), switched only after the last root-owned build step.
# The EFS model cache mount point is owned by this uid/gid via the launch-template userdata chown
# after mount, so the container can read/write cached model weights without root.
# Numeric form so runtime runAsNonRoot checks can verify it without reading the image's /etc/passwd.
USER 10000:10000

ENTRYPOINT ["/opt/ml/code/entrypoint.sh"]
