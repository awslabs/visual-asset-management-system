# IsaacLab Training Container for VAMS
# Base: NVIDIA Isaac Lab pre-built container (headless)
ARG ISAAC_LAB_VERSION=2.3.0
ARG BASE_IMAGE=nvcr.io/nvidia/isaac-lab:${ISAAC_LAB_VERSION}

# checkov:skip=CKV_DOCKER_7: BASE_IMAGE defaults to the versioned isaac-lab:${ISAAC_LAB_VERSION} tag; checkov does not resolve build args
FROM ${BASE_IMAGE}

# NVIDIA EULA acceptance - must be explicitly set to "Y" at build time
# See: https://docs.nvidia.com/ngc/gpu-cloud/ngc-catalog-user-guide/index.html#ngc-software-license
ARG ACCEPT_EULA
RUN if [ "$ACCEPT_EULA" != "Y" ]; then \
      echo "ERROR: You must accept the NVIDIA EULA by setting ACCEPT_EULA=Y build arg"; \
      exit 1; \
    fi
ENV ACCEPT_EULA=${ACCEPT_EULA}
ENV PYTHONUNBUFFERED=1
ENV NVIDIA_VISIBLE_DEVICES=all
ENV NVIDIA_DRIVER_CAPABILITIES=compute,utility,graphics

# glibc and shadow security updates, pinned. Every glibc package the base image has installed (dpkg names glibc
# as its source package), held or not, is upgraded to exactly 2.39-0ubuntu8.13, and every shadow package (login,
# passwd and any other the image has) to exactly 1:4.13+dfsg1-4ubuntu3.4; a held one stops the build, because
# apt changes no held package under -y. The packages come from dated Ubuntu snapshots, snapshot.ubuntu.com,
# noble-security pocket only (the step reads no other apt source), so two builds of one commit install the
# same packages, as the named Amazon Linux release does for the Lambda images; the live archive lists only its
# newest version, so a pin against it would fail once Ubuntu publishes a later one. Two snapshots, because no
# single one lists both versions at the 7-day release age: shadow 1:4.13+dfsg1-4ubuntu3.4 reached 7 days in
# noble-security on 2026-12-23, after glibc 2.39-0ubuntu8.14 had replaced 2.39-0ubuntu8.13 there. apt takes a
# version from the first entry that lists it, so shadow comes from the 2026-12-24 snapshot and glibc from the
# 2026-12-18 one, the only one of the two that lists it. The checks at the end fail the build if the installed
# package names changed (the updates add and remove nothing) or if any of those packages is still below its
# fixed version.
RUN printf 'deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s noble-security main\n' \
        "https://snapshot.ubuntu.com/ubuntu/20261224T000000Z" \
        "https://snapshot.ubuntu.com/ubuntu/20261218T000000Z" > /tmp/vams-glibc-snapshot.list && \
    pkgs="$(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${source:Package}\n' | awk 'substr($1, 2, 1) == "i" && $3 == "glibc" {print $2}')" && \
    test -n "$pkgs" && echo "glibc packages: $pkgs" && \
    shadow_pkgs="$(dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${source:Package}\n' | awk 'substr($1, 2, 1) == "i" && $3 == "shadow" {print $2}')" && \
    test -n "$shadow_pkgs" && echo "shadow packages: $shadow_pkgs" && \
    before="$(dpkg-query -W -f='${binary:Package}\n')" && \
    apt-get -o Dir::Etc::SourceList=/tmp/vams-glibc-snapshot.list -o Dir::Etc::SourceParts=- update && \
    DEBIAN_FRONTEND=noninteractive apt-get -o Dir::Etc::SourceList=/tmp/vams-glibc-snapshot.list -o Dir::Etc::SourceParts=- \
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

# Install additional dependencies using Isaac Sim's Python
COPY requirements.txt /tmp/requirements.txt
RUN /isaac-sim/kit/python/bin/python3 -m pip install --no-cache-dir -r /tmp/requirements.txt

# Create directories
RUN mkdir -p /app /mnt/efs/checkpoints /tmp/assets

# Copy application code
WORKDIR /app
COPY . /app/

# Strip CRLF line endings from entrypoint.sh in case the source was bundled
# from a Windows working tree; otherwise the shebang becomes `/bin/bash\r`
# and the kernel returns ENOENT ("no such file or directory") on exec.
RUN sed -i 's/\r$//' /app/entrypoint.sh && chmod +x /app/entrypoint.sh

# Set entrypoint
# Isolated AWS Batch GPU job (no inbound listener) built on a root-only NVIDIA base image; running
# as a non-root USER needs a uid/volume-permission design first -- suppressed for the 2.6.1 gate per
# release policy, flagged for follow-up.
# nosemgrep: dockerfile.security.missing-user-entrypoint.missing-user-entrypoint
ENTRYPOINT ["/app/entrypoint.sh"]
