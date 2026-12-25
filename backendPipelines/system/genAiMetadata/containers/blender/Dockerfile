# check=skip=FromPlatformFlagConstDisallowed
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Lambda container image for the SYSTEM - GenAI Metadata pipeline's BLENDER render branch: Blender 5.2 LTS
# rendering 3D scenes headless on CPU (Cycles), plus trimesh for geometry attributes. Blender (GPL-3.0) is
# downloaded and verified at build time in the deploying account and invoked as a subprocess by handler.py;
# GPL3-license.txt travels beside renderScene.py, the only file that imports bpy.

# Pinned by digest, not by tag. The digest is the multi-arch manifest LIST for `lambda/python:3.12`, which is
# what keeps `--platform=linux/amd64` resolving; a per-platform digest would break any build on another
# architecture. To move it:
#   TOK=$(curl -s "https://public.ecr.aws/token/?scope=repository:lambda/python:pull" | jq -r .token)
#   curl -s -H "Authorization: Bearer $TOK" -H "Accept: application/vnd.docker.distribution.manifest.list.v2+json" \
#        https://public.ecr.aws/v2/lambda/python/manifests/3.12 | sha256sum
FROM --platform=linux/amd64 public.ecr.aws/lambda/python:3.12@sha256:f2f1d47d1c51bb8d9b23406641644cec5a593d19798eb03221e8d705cddc6c44

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Blender links X11, GL, and audio libraries and dlopens them even in --background mode; mesa-dri-drivers
# supplies the software GL that Cycles' display code probes at start-up. shadow-utils supplies useradd for the
# runtime user below (harmless when the base already carries it). The digest's Amazon Linux release lock
# predates the security updates of rpm, glibc, gpgme, krb5, sqlite, libyaml, dbus, expat and shadow-utils, so those packages are then
# upgraded from one named Amazon Linux 2023 release, which keeps two builds of one commit on the same packages. dnf upgrade never downgrades: once the
# pinned base carries these versions the upgrade installs nothing, and it can go with the next digest move.
RUN dnf install -y \
    tar \
    xz \
    libGL \
    libGLU \
    libX11 \
    libXext \
    libXrender \
    libXi \
    libXxf86vm \
    libxkbcommon \
    libSM \
    libICE \
    libXfixes \
    libXcursor \
    libXrandr \
    libXinerama \
    mesa-libGL \
    mesa-dri-drivers \
    alsa-lib \
    pulseaudio-libs \
    shadow-utils \
    && dnf upgrade -y --releasever=2023.12.20261215 \
        rpm rpm-libs glibc glibc-common glibc-langpack-en glibc-minimal-langpack gpgme krb5-libs sqlite-libs \
        libyaml dbus-libs expat shadow-utils \
    && dnf clean all \
    && rm -rf /var/cache/dnf

# Blender 5.2 LTS. Its bundled OpenUSD (26.03) is the library Blender's USD importer and renderScene.py's
# dependency check open the user's USD with; releases before 25.11 carry OpenUSD parser advisories
# (GHSA-58p5-r2f6-g2cj, GHSA-grjp-54v3-c442), which Blender 4.5 (25.02) and 5.0/5.1 (25.08) bundle. The
# checksum is the one Blender publishes in blender-<version>.sha256 beside the release; verifying it in the
# SAME layer as the download makes a tampered or truncated archive fail the build. download.blender.org is
# not reachable from every build network, so the build tries BLENDER_DOWNLOAD_BASE first and then two public
# Blender mirrors, which serve byte-identical archives. `cdk deploy` passes no build arguments; a manual
# `docker build --build-arg BLENDER_DOWNLOAD_BASE=...` can point the first try at a private mirror. Each
# candidate must match BLENDER_SHA256; one that does not is discarded and the next is tried, and the build
# fails when none matches. --connect-timeout bounds only the connection setup, so a source whose traffic is
# dropped costs about a minute and a half rather than about seven, and the 385 MB transfer itself is not
# limited. The browser User-Agent is sent because the primary host has refused automated clients before.
ARG BLENDER_SERIES=5.2
ARG BLENDER_VERSION=5.2.5
ARG BLENDER_SHA256=6a93f1316ea794dec3027129fbc05f48b368184be25a8f993dd0301a6020a204
ARG BLENDER_DOWNLOAD_BASE=https://download.blender.org/release
RUN for base in "${BLENDER_DOWNLOAD_BASE}" \
                "https://ftp.nluug.nl/pub/graphics/blender/release" \
                "https://mirrors.dotsrc.org/blender/blender-release"; do \
        rm -f /tmp/blender.tar.xz; \
        if curl -fL --connect-timeout 30 --retry 2 -A "Mozilla/5.0" \
                "${base}/Blender${BLENDER_SERIES}/blender-${BLENDER_VERSION}-linux-x64.tar.xz" \
                -o /tmp/blender.tar.xz \
           && echo "${BLENDER_SHA256}  /tmp/blender.tar.xz" | sha256sum -c -; then \
            break; \
        fi; \
        echo "Rejected Blender ${BLENDER_VERSION} from ${base}: download failed or BLENDER_SHA256 did not match"; \
        rm -f /tmp/blender.tar.xz; \
    done \
    && { test -s /tmp/blender.tar.xz \
         || { echo "No source served Blender ${BLENDER_VERSION} matching BLENDER_SHA256" >&2; exit 1; }; } \
    && mkdir -p /opt/blender \
    && tar -xJf /tmp/blender.tar.xz -C /opt/blender --strip-components=1 \
    && rm /tmp/blender.tar.xz \
    && ln -s /opt/blender/blender /usr/local/bin/blender \
    && chmod -R a+rX /opt/blender
ENV BLENDER_VERSION=${BLENDER_VERSION}
ENV DISPLAY=
ENV XDG_RUNTIME_DIR=/tmp/runtime

# Blender's own Python (CPython 3.13 under /opt/blender/<series>/python) ships urllib3, setuptools and docutils
# releases with published advisories. Its pip replaces them from bundledPython/requirements.txt, exported from
# bundledPython/uv.lock, installed with --require-hashes so two builds of one commit ship the same packages;
# nothing else in Blender's Python changes. The interpreter is named by its version, so a Blender release
# that bundles another Python fails here until bundledPython/pyproject.toml follows it.
# Lambda runs the function as a user that owns nothing in the image, so every file pip writes must be readable
# by others. pip writes them 644 and their directories 755 (root's umask 022), so nothing is chmod-ed: a
# chmod -R over the Python tree would copy the whole tree into this layer. The check below fails the build
# unless each pinned package is installed once on Blender's sys.path, at its pin (a second copy Blender
# shipped elsewhere would keep its advisories), then reads only the modes of the files the three installed
# distributions list in their RECORD, and fails on any file that is not world-readable or any directory that
# is not world-traversable.
COPY bundledPython/requirements.txt /tmp/blender-python-requirements.txt
RUN /opt/blender/${BLENDER_SERIES}/python/bin/python3.13 -m pip install --no-cache-dir --no-deps --require-hashes \
        --only-binary=:all: --no-warn-script-location -r /tmp/blender-python-requirements.txt \
    && /opt/blender/${BLENDER_SERIES}/python/bin/python3.13 -c "import importlib.metadata as md, os, stat, urllib3, setuptools, docutils; pins = dict(line.split(';')[0].strip().split('==') for line in open('/tmp/blender-python-requirements.txt') if '==' in line and not line.startswith('#')); found = {name: sorted(d.version for d in md.distributions() if (d.metadata['Name'] or '').lower() == name) for name in pins}; wrong = {name: versions for name, versions in found.items() if versions != [pins[name]]}; assert pins and not wrong, (pins, wrong); paths = [str(f.locate()) for name in ('urllib3', 'setuptools', 'docutils') for f in md.distribution(name).files]; paths = [p for p in paths if os.path.exists(p)]; dirs = sorted({os.path.dirname(p) for p in paths}); bad = [p for p in paths if not os.stat(p).st_mode & stat.S_IROTH] + [d for d in dirs if (os.stat(d).st_mode & (stat.S_IROTH | stat.S_IXOTH)) != (stat.S_IROTH | stat.S_IXOTH)]; assert paths and not bad, bad[:20]; print('blender python', urllib3.__version__, setuptools.__version__, docutils.__version__, 'world-readable files', len(paths))" \
    && rm /tmp/blender-python-requirements.txt

# The handler's Python packages come from requirements.txt, exported from uv.lock (the command is in its
# header; direct dependencies are in pyproject.toml), installed with --require-hashes so two builds of one
# commit ship the same code. usd-core gives the handler's own Python the OpenUSD reader the
# referenced-file walk uses; the build proves it imports.
COPY requirements.txt ${LAMBDA_TASK_ROOT}/requirements.txt
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r ${LAMBDA_TASK_ROOT}/requirements.txt \
    && python -c "from pxr import Sdf, UsdUtils; print('usd-core ok')"

# Prove the installed Blender starts headless in this image and exposes everything renderScene.py uses: the
# importer operators (get_rna_type() raises KeyError for one that does not exist), bmesh for the mesh
# measurements, and the bundled USD Python module (pxr) that reads a stage's metersPerUnit, at an OpenUSD
# release that carries the 25.11 parser fixes (pxr.Usd.GetVersion() is (0, major, minor)). A renamed
# operator, a disabled add-on, a missing shared library or a Blender build without pxr fails here rather
# than on the first execution. Blender exits 0 after a Python exception in --python-expr unless
# --python-exit-code names another code, so the flag is what turns a failed probe into a failed build.
RUN mkdir -p /tmp/build-home && HOME=/tmp/build-home blender --background -noaudio --python-exit-code 1 --python-expr \
    "import bpy, bmesh; from pxr import Usd, UsdGeom; assert Usd.GetVersion() >= (0, 25, 11), Usd.GetVersion(); [getattr(bpy.ops.wm, n).get_rna_type() for n in ('obj_import', 'stl_import', 'ply_import', 'usd_import', 'alembic_import')]; bpy.ops.import_scene.fbx.get_rna_type(); bpy.ops.import_scene.gltf.get_rna_type(); print('importers ok', bpy.app.version_string, 'OpenUSD', Usd.GetVersion())" \
    && rm -rf /tmp/build-home

COPY handler.py meshAttributes.py formatUnits.py containerLogger.py executionLogKeys.py scene_dependencies.py renderScene.py GPL3-license.txt ${LAMBDA_TASK_ROOT}/

# Lambda runs the image under its own least-privileged default user regardless of USER, so every runtime
# file is made world-readable; the explicit non-root USER covers any other runtime of this image. Blender's
# writable directories (HOME, XDG_*, BLENDER_USER_RESOURCES) are placed under the invocation's /tmp work
# directory by handler.py, so no path outside /tmp is written at runtime. useradd is called by its absolute
# path: shadow-utils installs it under /usr/sbin, which the Lambda base image's PATH does not include.
RUN /usr/sbin/useradd --uid 10001 --user-group --no-create-home renderer \
    && chmod -R a+rX ${LAMBDA_TASK_ROOT}
ENV HOME=/tmp/home
USER renderer

CMD ["handler.lambda_handler"]
