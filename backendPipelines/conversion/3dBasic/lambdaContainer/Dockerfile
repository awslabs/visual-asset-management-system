# check=skip=FromPlatformFlagConstDisallowed
# Pinned by digest, not by tag. `lambda/python:3.12` is a moving reference: a rebuild months apart can
# produce a different image from identical sources, so an image that stops working cannot be told apart
# from a change in this repository. The tag is kept alongside the digest for readability -- Docker
# resolves the digest and ignores the tag.
#
# The digest is the multi-arch INDEX (a manifest list), not a single platform's manifest, which is what
# keeps `--platform=linux/amd64` resolving. To move it, resolve the new digest and confirm it is an index
# carrying linux/amd64 BEFORE editing -- a wrong digest fails the build rather than falling back:
#   TOK=$(curl -s "https://public.ecr.aws/token/?scope=repository:lambda/python:pull&service=public.ecr.aws" | jq -r .token)
#   curl -sI -H "Authorization: Bearer $TOK" \
#        -H "Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json" \
#        https://public.ecr.aws/v2/lambda/python/manifests/3.12 | grep -i docker-content-digest
#
# The builder stage starts from the same digest as the final image, so the Assimp binary it compiles is
# linked against the glibc and libstdc++ the function runs with.
FROM --platform=linux/amd64 public.ecr.aws/lambda/python:3.12@sha256:f2f1d47d1c51bb8d9b23406641644cec5a593d19798eb03221e8d705cddc6c44 AS assimp-builder

# FBX input is read by the Assimp command-line tool. Assimp publishes no prebuilt Linux command-line
# binary (its linux-x64 release archive holds only the shared library) and no source archive of its own
# (GitHub generates the tag archives, so their bytes and hash can change), so the tool is built from a
# shallow git clone of the release tag, and the build fails unless the clone's commit is the pinned
# ASSIMP_COMMIT. Only the FBX importer and the glTF exporter are built (the tool also links the assbin
# and assxml exporters its dump command needs), statically linked to Assimp. ASSIMP_REPO points the
# build at a mirror (a build host without GitHub access); the commit is still checked.
ARG ASSIMP_VERSION=6.0.6
ARG ASSIMP_REPO=https://github.com/assimp/assimp.git
ARG ASSIMP_TAG=v6.0.6
ARG ASSIMP_COMMIT=a79ff6bbce54d3e01186a918dc6374ed55317426
RUN dnf install -y gcc-c++ cmake make git && dnf clean all
RUN git -c advice.detachedHead=false clone --quiet --depth 1 --branch "${ASSIMP_TAG}" "${ASSIMP_REPO}" /tmp/assimp \
    && test "$(git -C /tmp/assimp rev-parse HEAD)" = "${ASSIMP_COMMIT}" \
    && cmake -S /tmp/assimp -B /tmp/assimp/build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
       -DASSIMP_BUILD_TESTS=OFF -DASSIMP_BUILD_ASSIMP_TOOLS=ON -DASSIMP_BUILD_SAMPLES=OFF \
       -DASSIMP_INSTALL=OFF -DASSIMP_WARNINGS_AS_ERRORS=OFF -DASSIMP_BUILD_ZLIB=ON \
       -DASSIMP_BUILD_ALL_IMPORTERS_BY_DEFAULT=OFF -DASSIMP_BUILD_FBX_IMPORTER=ON \
       -DASSIMP_BUILD_ALL_EXPORTERS_BY_DEFAULT=OFF -DASSIMP_BUILD_GLTF_EXPORTER=ON \
       -DASSIMP_BUILD_ASSBIN_EXPORTER=ON -DASSIMP_BUILD_ASSXML_EXPORTER=ON \
    && cmake --build /tmp/assimp/build --target assimp_cmd -j"$(nproc)" \
    && install -m 0755 /tmp/assimp/build/bin/assimp /opt/assimp \
    && /opt/assimp version

# One image source, three final targets (`--target lambda`, `--target batch` or `--target batch-cad`; the
# last is a separate Debian stage, see below). Everything up to
# `base-with-code` is shared, so both targets hold the same glibc, libstdc++, Assimp binary, locked
# wheels and conversion code; they differ only in the last layer (how the container starts). A build
# without --target produces the last stage, `lambda`, which is the image the function has always run.
FROM --platform=linux/amd64 public.ecr.aws/lambda/python:3.12@sha256:f2f1d47d1c51bb8d9b23406641644cec5a593d19798eb03221e8d705cddc6c44 AS base-with-code

#Note: Lambda containers automatically use a non-root user that is created in the base image

# The digest's Amazon Linux release lock predates the security updates of rpm, glibc, gpgme, krb5, sqlite and
# libyaml, so those packages are upgraded from one named Amazon Linux 2023 release, which keeps two builds of
# one commit on the same packages. dnf upgrade never downgrades: once the pinned base carries these versions
# the step installs nothing, and it can go with the next digest move.
RUN dnf upgrade -y --releasever=2023.12.20261209 \
        rpm rpm-libs glibc glibc-common glibc-langpack-en glibc-minimal-langpack gpgme krb5-libs sqlite-libs \
        libyaml \
    && dnf clean all && rm -rf /var/cache/dnf

# STEP input (app.pipelines.useConversion3dBasic.enableStepInput, passed by CDK as this build argument).
# When false, the image holds no Open CASCADE code: cascadio is not installed and the handler refuses a
# STEP run before anything is downloaded, naming the configuration key.
ARG ENABLE_STEP_INPUT=false
ENV ENABLE_STEP_INPUT=${ENABLE_STEP_INPUT}

# Copies requirements.txt file into the container. It is exported from uv.lock WITH hashes
# (`uv export --frozen --no-emit-project --no-dev --no-annotate -o requirements.txt`), never edited by
# hand. requirements-step.txt is the `step` group (`uv export --only-group step`). uv is a development
# and CI tool only: the image installs the committed exports with pip.
COPY requirements.txt requirements-step.txt ./
# Installs exactly the locked packages: pip refuses any file whose SHA-256 is not in requirements.txt.
RUN pip install --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r requirements.txt
RUN if [ "${ENABLE_STEP_INPUT}" = "true" ]; then \
        pip install --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r requirements-step.txt; \
    fi

COPY --from=assimp-builder /opt/assimp /opt/assimp/bin/assimp

# Be sure to copy over the function itself! `.dockerignore` keeps the tests, the uv project files and any
# local caches out of this copy, so the image holds the runtime modules only.
COPY . .

# The AWS Batch (Fargate) target: the same code, started by batch_entry.py instead of the Lambda runtime
# interface client, as a non-root user. A Batch job definition can override a container's command but
# not its entrypoint, so the entrypoint is set here, and the image's Lambda entrypoint
# (/lambda-entrypoint.sh) is replaced. The files are made readable by every user, since the task user
# is not the one that owns them.
FROM base-with-code AS batch
RUN chmod -R a+rX /var/task /opt/assimp
USER 10001:10001
ENTRYPOINT ["python", "-u", "batch_entry.py"]
CMD []

# The native CAD target (app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled, issue 2852): an AWS
# Batch (Fargate, X86_64) image that holds NVIDIA's `usd-convert-cad` converter. It is a separate stage on
# a separate base because the converter's wheel is tagged manylinux_2_35 and needs glibc 2.35 or newer,
# while the Amazon Linux 2023 base of the stages above carries glibc 2.34, so the wheel cannot be
# installed there. The content of the `lambda` and `batch` targets does not change: neither depends on
# this stage and a build of either target does not build it. The Dockerfile is part of the build context
# CDK hashes, so both images are published under a new tag on the upgrade that adds this stage.
#
# The base is Debian 12 (bookworm, glibc 2.36) with Python 3.12, pinned by digest like the other Debian
# pipeline images. The digest is the multi-arch INDEX carrying linux/amd64, resolved with:
#   TOK=$(curl -s "https://public.ecr.aws/token/?scope=repository:docker/library/python:pull&service=public.ecr.aws" | jq -r .token)
#   curl -sI -H "Authorization: Bearer $TOK" -H "Accept: application/vnd.oci.image.index.v1+json" \
#        https://public.ecr.aws/v2/docker/library/python/manifests/3.12-slim-bookworm | grep -i docker-content-digest
# The digest pins the Debian packages at the day it was built, so the package layer runs
# `apt-get upgrade -y` first: AWS Batch on AWS Fargate patches the host, not the image's packages.
FROM --platform=linux/amd64 public.ecr.aws/docker/library/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS batch-cad

# The converter wheel is fetched from PyPI at build time and installed only if its SHA-256 matches. VAMS
# does not store or redistribute it; whoever builds the image accepts NVIDIA's license terms for it. A
# version change is a deliberate edit of both values, after re-reading the third-party notices.
ARG NATIVE_CAD_WHEEL_VERSION=0.4.0
ARG NATIVE_CAD_WHEEL_SHA256=22f84d43545512ee04d32404443043097e614d6bd81ddcdde8681d9b048a40da

RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /var/task

# The conversion code layer is the same as the other targets': the same requirements export (installed
# by hash with the image's own Python) and the same modules, so the worker, size checks and logging are
# one copy. The Assimp binary is not carried over; this target reads no FBX.
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r requirements.txt
# The Debian base carries no boto3 (the Amazon Linux Lambda base does). Its pins are their own project and
# lock, native_cad_deps/ (uv.lock and pyproject.toml stay out of the build context through .dockerignore),
# because botocore requires python-dateutil below 3 and the lock above must not change. They are installed
# by hash after the requirements above, in this stage only; python-dateutil is therefore the SDK's version
# here, which the conversion code does not mind.
COPY native_cad_deps/requirements.txt ./requirements-native-cad.txt
RUN python -m pip install --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r requirements-native-cad.txt
COPY . .

# The converter lives in its own virtual environment: it bundles an OpenUSD that conflicts with other
# OpenUSD installs, so the `usd-core` of the conversion code stays in the main interpreter and the
# converter runs as a subprocess of /opt/cad-venv/bin/usd-convert-cad. The wheel has no Python
# dependencies, and --require-hashes makes pip refuse any file whose SHA-256 is not the pinned one. The
# files are made readable by the task user in this same layer: a chmod in a later layer would copy the
# whole 1.9 GB environment up a second time.
#
# The wheel also bundles its own copy of the Python runtime (libpython3.12.so, libpython3.12.so.1.0 and
# libpython3.so in omni/converter/hoops/). They are unused: the converter runs under the image's own
# Python 3.12 interpreter, which already provides libpython3.12.so.1.0, and the wheel's libraries resolve
# to that one. The bundled copy is an older patch level that image scans flag and VAMS cannot patch, so
# the three files are deleted in this same layer and never land in an image layer. The `test -f` checks
# fail the build if a wheel upgrade moves them; the last two steps fail it if the converter needs them.
RUN python -m venv /opt/cad-venv \
    && printf 'usd-convert-cad==%s --hash=sha256:%s\n' "${NATIVE_CAD_WHEEL_VERSION}" "${NATIVE_CAD_WHEEL_SHA256}" > /tmp/native-cad-requirements.txt \
    && /opt/cad-venv/bin/pip install --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r /tmp/native-cad-requirements.txt \
    && rm -f /tmp/native-cad-requirements.txt \
    && HOOPS="$(/opt/cad-venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')/omni/converter/hoops" \
    && test -f "${HOOPS}/libpython3.12.so" && test -f "${HOOPS}/libpython3.12.so.1.0" && test -f "${HOOPS}/libpython3.so" \
    && rm -f "${HOOPS}/libpython3.12.so" "${HOOPS}/libpython3.12.so.1.0" "${HOOPS}/libpython3.so" \
    && /opt/cad-venv/bin/usd-convert-cad --help > /dev/null \
    && /opt/cad-venv/bin/python -c 'import omni.converter.hoops' \
    && chmod -R a+rX /opt/cad-venv

# The license, the third-party notices and the per-package licenses travel with the software. The build
# fails if any of them is missing from the installed wheel.
RUN SITE="$(/opt/cad-venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')" \
    && test -s "${SITE}/usd_convert_cad/LICENSE.md" \
    && test -s "${SITE}/usd_convert_cad/THIRD_PARTY_NOTICES.md" \
    && test -d "${SITE}/PACKAGE-LICENSES" && test -n "$(ls -A "${SITE}/PACKAGE-LICENSES")" \
    && mkdir -p /licenses/native-cad \
    && cp "${SITE}/usd_convert_cad/LICENSE.md" "${SITE}/usd_convert_cad/THIRD_PARTY_NOTICES.md" /licenses/native-cad/ \
    && cp -r "${SITE}/PACKAGE-LICENSES" /licenses/native-cad/PACKAGE-LICENSES \
    && chmod -R a+rX /licenses/native-cad

# The entrypoint is native_cad_entry.py: batch_entry.main (the Batch task hardening, stop signals and exit
# statuses) with the native CAD worker, native_cad.py, in place of the mesh conversion. The AutoCAD and
# Revit switch (enableAutoCadRevitInput) reaches it as the ENABLE_AUTOCAD_REVIT_INPUT environment variable
# of the CAD job definition, not as a build argument, so the image tag does not depend on it.
RUN groupadd --gid 10001 vams && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin vams \
    && chmod -R a+rX /var/task
USER 10001:10001
ENTRYPOINT ["python", "-u", "native_cad_entry.py"]
CMD []

# The Lambda target, last so that a build without --target produces it. It is the previous final stage
# unchanged: the same CMD, no USER.
FROM base-with-code AS lambda
# Points to the handler function of your lambda function
# AWS Lambda runs container-image functions as its own non-root sandbox user regardless of a
# Dockerfile USER, so adding one here changes nothing at runtime.
# nosemgrep: dockerfile.security.missing-user.missing-user
CMD ["lambda.lambda_handler"]
