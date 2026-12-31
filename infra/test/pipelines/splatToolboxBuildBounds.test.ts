/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Gaussian splat toolbox image build fits its build host (issue #3332).
 *
 * The upstream Dockerfile sets no `MAX_JOBS`, so every PyTorch extension build starts one nvcc job per
 * vCPU, and it compiles every CUDA file for four GPU families. Memory use then follows the host's vCPU
 * count: an 8 vCPU / 15 GB AWS CodeBuild host was killed for running out of memory (exit code 137) in
 * the gsplat build. Four parts fix it, and each is asserted here:
 *
 *   - The sync compiles for the compute capabilities of the GPU families the pipeline's AWS Batch
 *     compute environment launches, derived from its two instance-type lists in `infra/config/config.ts`.
 *   - The sync bounds every compile step by one build argument, `VAMS_BUILD_JOBS`.
 *   - `buildspec.yml` derives that bound from the build host's memory and passes it to `docker build`.
 *   - The CodeBuild project's time limit leaves room for a build with no layer cache.
 *
 * The Dockerfile rewrites are asserted against an EMBEDDED fixture, for the reason
 * `splatDockerfilePinAudit.test.ts` gives: the synced Dockerfile is gitignored and absent from a fresh
 * checkout. The fixture quotes the upstream Dockerfile at the pinned commit verbatim, in the line
 * ranges each chunk marker names: every line that names a CUDA architecture or runs a compile step, and
 * the steps before the first compile step, which the bound is declared after.
 * The sync runs the same rewrites against the real file at synth and throws when an anchor is missing.
 */

import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { spawnSync } from "child_process";
import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import {
    boundCompileJobs,
    BUILD_JOBS_ARG,
    DEFAULT_BUILD_JOBS,
    narrowCudaArchitectures,
} from "../../lib/nestedStacks/pipelines/3dRecon/splatToolbox/constructs/dockerfilePinAudit";
import {
    SPLAT_TOOLBOX_BUILD_TIMEOUT,
    SplatToolboxCodeBuildConstruct,
} from "../../lib/nestedStacks/pipelines/3dRecon/splatToolbox/constructs/splatToolboxCodeBuild-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";

/** Verbatim excerpts of the upstream Dockerfile at `SplatToolboxConstruct.GITHUB_REPO_COMMIT_HASH`. */
const UPSTREAM_DOCKERFILE_LINES: string[] = [
    "# --- Dockerfile lines 53-57 ---",
    "# Only build for supported GPU architectures",
    "# G4dn=7.5, P4d=8.0, g5=8.6, g6/g6e=8.9",
    'ENV TORCH_CUDA_ARCH_LIST="7.5 8.0 8.6 8.9"',
    "ENV TCNN_CUDA_ARCHITECTURES=75;80;86;89",
    "ENV NINJA_JOBS=2",
    "# --- Dockerfile lines 107-108 ---",
    "# Prepare the container environment and directories",
    "RUN mkdir -p ${CODE_PATH}",
    "# --- Dockerfile lines 123-178 ---",
    "RUN DEBIAN_FRONTEND=noninteractive apt-get clean && apt-get update -y && apt-get upgrade -y && apt-get install -y --no-install-recommends \\",
    "    git \\",
    "    unzip \\",
    "    wget \\",
    "# Building from source for specific version    cmake \\ ",
    "    make \\",
    "    ninja-build \\",
    "    build-essential \\",
    "    libboost-program-options-dev \\",
    "    libboost-filesystem-dev \\",
    "    libboost-graph-dev \\",
    "    libboost-system-dev \\",
    "# Building from source for specific version    libeigen3-dev \\",
    "    libflann-dev \\",
    "    libfreeimage-dev \\",
    "    libmetis-dev \\",
    "    libgoogle-glog-dev \\",
    "    libgtest-dev \\",
    "    libsqlite3-dev \\",
    "    libglew-dev \\",
    "    qtbase5-dev \\",
    "    libqt5opengl5-dev \\",
    "    libcgal-dev \\",
    "    libopenimageio-dev \\",
    "# Building from source for specific version    libceres-dev \\",
    "    libffi-dev \\",
    "    libgflags-dev \\",
    "    libatlas-base-dev \\",
    "    libsuitesparse-dev \\",
    "    gcc-10 g++-10 \\",
    "    gfortran \\",
    "    libssl-dev \\",
    "    libbz2-dev \\",
    "    libexpat1-dev \\",
    "    zlib1g-dev \\",
    "    liblzma-dev \\",
    "    libreadline-dev \\",
    "    libncursesw5-dev \\",
    "    libdb-dev \\",
    "    curl \\",
    "    vulkan-tools \\",
    "    libvulkan1 \\",
    "    libvulkan-dev \\",
    "    mesa-vulkan-drivers \\",
    "    libgl1 \\",
    "    libglvnd0 \\",
    "    libglx0 \\",
    "    libegl1 \\",
    "    libxext6 \\",
    "    libboost-thread-dev \\",
    "    libboost-regex-dev \\",
    "    libtiff-dev \\",
    "    libjpeg-dev \\",
    "    libpng-dev \\",
    "    libraw-dev \\",
    "    && rm -rf /var/lib/apt/lists/*",
    "# --- Dockerfile lines 180-188 ---",
    "# Install Python version and make it the default",
    "RUN cd /usr/src \\",
    "    && wget https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tgz \\",
    "    && tar -xzf Python-${PYTHON_VERSION}.tgz \\",
    "    && cd Python-${PYTHON_VERSION} \\",
    "    && ./configure --enable-optimizations --with-openssl=/usr --prefix=/usr/local --with-system-ffi --with-system-expat --enable-loadable-sqlite-extensions \\",
    "    && make -j $(nproc) \\",
    "    && make altinstall \\",
    "    && cd /usr/src && rm -rf Python-${PYTHON_VERSION}*",
    "# --- Dockerfile lines 207-208 ---",
    "# Install tiny-cuda-nn latest stable (requires torch to be installed first)",
    "RUN pip install git+https://github.com/NVlabs/tiny-cuda-nn.git#subdirectory=bindings/torch",
    "# --- Dockerfile lines 240-248 ---",
    "# Build Ceres with cuDSS support",
    "RUN git clone https://github.com/ceres-solver/ceres-solver.git --recursive \\",
    "    && cd ${CODE_PATH}/ceres-solver \\",
    "    && git reset --hard ${CERES_HASH} \\",
    "    && cd ${CODE_PATH} \\",
    "    && mkdir ceres-bin && cd ceres-bin \\",
    '    && cmake -DCUDA=ON -DUSE_CUDSS=ON -DCUDA_ARCHITECTURES="${TCNN_CUDA_ARCHITECTURES}" -Dcudss_DIR=/usr/lib/x86_64-linux-gnu/libcudss/13/cmake/cudss -DBUILD_EXAMPLES=OFF -DBUILD_TESTING=OFF ../ceres-solver \\',
    "    && make -j3 && make install \\",
    "    && cd ${CODE_PATH}",
    "# --- Dockerfile lines 335-361 ---",
    "# Build OpenEXR + OpenImageIO from source (system libopenimageio-dev is built against old OpenEXR",
    "# and its cmake config pins an incompatible version requirement for COLMAP 4.x)",
    "RUN wget https://github.com/AcademySoftwareFoundation/openexr/archive/refs/tags/v${OPENEXR_VERSION}.tar.gz \\",
    "    && tar -xzf v${OPENEXR_VERSION}.tar.gz && rm v${OPENEXR_VERSION}.tar.gz \\",
    "    && cmake -S ${CODE_PATH}/openexr-${OPENEXR_VERSION} -B ${CODE_PATH}/openexr-${OPENEXR_VERSION}/build -GNinja \\",
    "       -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local \\",
    "       -DBUILD_TESTING=OFF -DOPENEXR_BUILD_TOOLS=OFF \\",
    "    && ninja -C ${CODE_PATH}/openexr-${OPENEXR_VERSION}/build -j${NINJA_JOBS} install \\",
    "    && rm -rf ${CODE_PATH}/openexr-${OPENEXR_VERSION} && ldconfig",
    "RUN wget https://github.com/AcademySoftwareFoundation/OpenImageIO/archive/refs/tags/v${OPENIMAGEIO_VERSION}.tar.gz \\",
    "    && tar -xzf v${OPENIMAGEIO_VERSION}.tar.gz && rm v${OPENIMAGEIO_VERSION}.tar.gz \\",
    "    && cmake -S ${CODE_PATH}/OpenImageIO-${OPENIMAGEIO_VERSION} -B ${CODE_PATH}/OpenImageIO-${OPENIMAGEIO_VERSION}/build -GNinja \\",
    "       -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local \\",
    "       -DCMAKE_PREFIX_PATH=/usr/local \\",
    "       -DOIIO_BUILD_TESTS=OFF -DOIIO_BUILD_TOOLS=OFF -DUSE_PYTHON=OFF -DINSTALL_DOCS=OFF \\",
    "    && ninja -C ${CODE_PATH}/OpenImageIO-${OPENIMAGEIO_VERSION}/build -j${NINJA_JOBS} install \\",
    "    && rm -rf ${CODE_PATH}/OpenImageIO-${OPENIMAGEIO_VERSION} && ldconfig \\",
    "    && find /usr/local/lib/cmake -name 'OpenImageIOConfig.cmake'",
    "",
    "# Install COLMAP from source",
    "RUN wget https://github.com/colmap/colmap/archive/refs/tags/${COLMAP_VERSION}.zip \\",
    "    && unzip ${COLMAP_VERSION}.zip && rm ${COLMAP_VERSION}.zip \\",
    "    && cd colmap-${COLMAP_VERSION}/ && mkdir build && cd build \\",
    '    && cmake .. -GNinja -DCMAKE_CUDA_ARCHITECTURES="${TCNN_CUDA_ARCHITECTURES}" -DMARCH_NATIVE=OFF -DCMAKE_PREFIX_PATH=/usr/local -Dcudss_DIR=/usr/lib/x86_64-linux-gnu/libcudss/13/cmake/cudss && ninja -j${NINJA_JOBS} install \\',
    "    && cd ${CODE_PATH}/colmap-${COLMAP_VERSION} \\",
    "    && python -m pip install . \\",
    "    && cd ${CODE_PATH}",
    "# --- Dockerfile lines 514-525 ---",
    "# Build the SPZ tool (New version not supported with Gradio 3D Model Viewer)",
    "RUN wget https://github.com/nianticlabs/spz/archive/refs/tags/v${SPZ_VERSION}.tar.gz \\",
    "    && tar -xzf v${SPZ_VERSION}.tar.gz \\",
    "    && mv spz-${SPZ_VERSION} spz \\",
    "    && rm v${SPZ_VERSION}.tar.gz",
    "WORKDIR ${CODE_PATH}/spz",
    "RUN pip install scikit-build-core nanobind && pip install . \\",
    "    && mkdir -p build \\",
    "    && cd build \\",
    "    && cmake .. -DCMAKE_BUILD_TYPE=Release \\",
    "    && make ply_to_spz \\",
    "    && ln -sf ${CODE_PATH}/spz/build/ply_to_spz /usr/local/bin/ply_to_spz",
];

const UPSTREAM_DOCKERFILE = UPSTREAM_DOCKERFILE_LINES.join("\n");

const CONTAINER_DIR = path.join(
    __dirname,
    "..",
    "..",
    "..",
    "backendPipelines",
    "3dRecon",
    "splatToolbox",
    "container"
);

const CONSTRUCT_SOURCE = path.join(
    __dirname,
    "..",
    "..",
    "lib",
    "nestedStacks",
    "pipelines",
    "3dRecon",
    "splatToolbox",
    "constructs",
    "splatToolbox-construct.ts"
);

/** The sync's two build rewrites, in its order. */
const rewrite = (dockerfile: string): string =>
    boundCompileJobs(narrowCudaArchitectures(dockerfile, Config.splatToolboxCudaArchitectures()));

const count = (text: string, needle: string): number => text.split(needle).length - 1;

describe("the CUDA architectures follow the compute environment's GPU families", () => {
    const instanceTypes = [
        ...Config.DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES,
        ...Config.RESTRICTED_PARTITION_SPLAT_TOOLBOX_INSTANCE_TYPES,
    ];

    it("compiles for compute capability 8.6 (G5, A10G) and 8.9 (G6, L4)", () => {
        expect(Config.splatToolboxCudaArchitectures()).toEqual(["8.6", "8.9"]);
    });

    it("maps every instance family of both splat toolbox lists to a capability in the list", () => {
        // [control] both lists are read, so the families below are not one list's alone.
        expect(instanceTypes.length).toBeGreaterThanOrEqual(6);
        const architectures = Config.splatToolboxCudaArchitectures();
        for (const instanceType of instanceTypes) {
            const family = instanceType.split(".")[0];
            const capability = Config.SPLAT_TOOLBOX_GPU_COMPUTE_CAPABILITY[family];
            expect({ instanceType, capability }).toEqual({
                instanceType,
                capability: expect.stringMatching(/^\d+\.\d$/),
            });
            expect(architectures).toContain(capability);
        }
        // No capability without a family that uses it.
        const families = new Set(instanceTypes.map((t) => t.split(".")[0]));
        expect(
            [...families].map((f) => Config.SPLAT_TOOLBOX_GPU_COMPUTE_CAPABILITY[f]).sort()
        ).toEqual(architectures);
    });

    it("fails the synth for an instance family with no recorded capability", () => {
        expect(() => Config.splatToolboxCudaArchitectures(["g6.4xlarge", "g6e.4xlarge"])).toThrow(
            /g6e\.4xlarge.*family g6e.*SPLAT_TOOLBOX_GPU_COMPUTE_CAPABILITY/
        );
    });
});

describe("narrowCudaArchitectures", () => {
    const narrowed = narrowCudaArchitectures(UPSTREAM_DOCKERFILE, ["8.6", "8.9"]);

    it("[control] the fixture carries upstream's four-family lists and both cmake flags", () => {
        expect(UPSTREAM_DOCKERFILE).toContain('ENV TORCH_CUDA_ARCH_LIST="7.5 8.0 8.6 8.9"');
        expect(UPSTREAM_DOCKERFILE).toContain("ENV TCNN_CUDA_ARCHITECTURES=75;80;86;89");
        expect(count(UPSTREAM_DOCKERFILE, 'CUDA_ARCHITECTURES="${TCNN_CUDA_ARCHITECTURES}"')).toBe(
            2
        );
    });

    it("sets both lists to the given capabilities, in each list's own format", () => {
        expect(narrowed).toContain('ENV TORCH_CUDA_ARCH_LIST="8.6 8.9"');
        expect(narrowed).toContain("ENV TCNN_CUDA_ARCHITECTURES=86;89");
        expect(narrowed).not.toMatch(/7\.5|8\.0|\b75\b|\b80\b/);
    });

    it("leaves the Ceres and COLMAP flags reading TCNN_CUDA_ARCHITECTURES", () => {
        expect(count(narrowed, '-DCUDA_ARCHITECTURES="${TCNN_CUDA_ARCHITECTURES}"')).toBe(1);
        expect(count(narrowed, '-DCMAKE_CUDA_ARCHITECTURES="${TCNN_CUDA_ARCHITECTURES}"')).toBe(1);
    });

    it("replaces upstream's note naming the four families", () => {
        expect(narrowed).not.toContain("G4dn=7.5");
        expect(narrowed).toContain("# VAMS: compute capability 8.6, 8.9 only");
    });

    it("is idempotent", () => {
        expect(narrowCudaArchitectures(narrowed, ["8.6", "8.9"])).toBe(narrowed);
    });

    it("fails the sync when either list is missing", () => {
        for (const line of [
            'ENV TORCH_CUDA_ARCH_LIST="7.5 8.0 8.6 8.9"',
            "ENV TCNN_CUDA_ARCHITECTURES=75;80;86;89",
        ]) {
            const without = UPSTREAM_DOCKERFILE.replace(line, "");
            expect(without).not.toEqual(UPSTREAM_DOCKERFILE);
            expect(() => narrowCudaArchitectures(without, ["8.6", "8.9"])).toThrow(
                new RegExp(`'ENV ${line.split(/[=\s]/)[1]}='`)
            );
        }
    });

    it("fails the sync when another line names an architecture itself", () => {
        for (const added of [
            'RUN cmake .. -DCMAKE_CUDA_ARCHITECTURES="75;86" && ninja -j${NINJA_JOBS}',
            "RUN nvcc -gencode arch=compute_75,code=sm_75 kernel.cu",
            'RUN TORCH_CUDA_ARCH_LIST="7.5" pip install ./ext',
            "ENV CUDAARCHS=75",
        ]) {
            expect(() =>
                narrowCudaArchitectures(`${UPSTREAM_DOCKERFILE}\n${added}`, ["8.6", "8.9"])
            ).toThrow(/names CUDA architectures outside/);
        }
    });

    it("refuses a capability that is not a compute capability", () => {
        expect(() => narrowCudaArchitectures(UPSTREAM_DOCKERFILE, [])).toThrow(
            /compute capabilities/
        );
        expect(() => narrowCudaArchitectures(UPSTREAM_DOCKERFILE, ["86"])).toThrow(
            /compute capabilities/
        );
    });
});

describe("boundCompileJobs", () => {
    const bounded = boundCompileJobs(UPSTREAM_DOCKERFILE);
    const bound = `\${${BUILD_JOBS_ARG}}`;

    it("[control] the fixture carries every compile step upstream runs unbounded or at its own count", () => {
        expect(UPSTREAM_DOCKERFILE).toContain("ENV NINJA_JOBS=2");
        expect(UPSTREAM_DOCKERFILE).toContain("&& make -j $(nproc) \\");
        expect(UPSTREAM_DOCKERFILE).toContain("&& make -j3 && make install");
        expect(count(UPSTREAM_DOCKERFILE, "-j${NINJA_JOBS} install")).toBe(3);
        expect(UPSTREAM_DOCKERFILE).toContain("&& python -m pip install . \\");
        expect(UPSTREAM_DOCKERFILE).toContain("&& pip install . \\");
        expect(UPSTREAM_DOCKERFILE).not.toMatch(/\bMAX_JOBS\b|CMAKE_BUILD_PARALLEL_LEVEL/);
    });

    it("declares one bound, defaulted, and points MAX_JOBS, CMAKE_BUILD_PARALLEL_LEVEL and NINJA_JOBS at it", () => {
        expect(bounded).toContain(`ARG ${BUILD_JOBS_ARG}=${DEFAULT_BUILD_JOBS}\n`);
        expect(bounded).toContain(`ARG MAX_JOBS=${bound}\n`);
        expect(bounded).toContain(`ARG CMAKE_BUILD_PARALLEL_LEVEL=${bound}\n`);
        expect(bounded).toContain(`ARG NINJA_JOBS=${bound}\n`);
        expect(bounded).not.toMatch(/^ENV\s+NINJA_JOBS/m);
    });

    it("keeps the bound out of the image: build arguments, not ENV", () => {
        // An ENV would carry the build host's bound into every job's environment, where the CUDA
        // extensions the image compiles when a job first loads them read MAX_JOBS.
        expect(bounded).toMatch(/^ARG MAX_JOBS=/m);
        expect(bounded).not.toMatch(
            /^ENV\s+(?:MAX_JOBS|CMAKE_BUILD_PARALLEL_LEVEL|VAMS_BUILD_JOBS)/m
        );
    });

    it("declares the bound just before the first compile step, after the last step that compiles nothing", () => {
        // Docker keys every RUN after an ARG on its value, so the RUNs above the block keep their cache
        // when the job count changes. Upstream's first compile step is the Python build; the RUN before
        // it is the apt-get install, whose package list names make and ninja-build without running them.
        const lines = bounded.split("\n");
        const declared = lines.indexOf(`ARG ${BUILD_JOBS_ARG}=${DEFAULT_BUILD_JOBS}`);
        const firstCompile = lines.indexOf("RUN cd /usr/src \\");
        const aptInstall = lines.findIndex((line) => line.includes("apt-get upgrade -y"));
        const aptEnd = lines.indexOf("    && rm -rf /var/lib/apt/lists/*", aptInstall);
        expect(Math.min(declared, firstCompile, aptInstall, aptEnd)).toBeGreaterThan(-1);
        expect(lines.slice(aptInstall, aptEnd + 1)).toContain("    make \\");
        expect(declared).toBeGreaterThan(aptEnd);
        expect(declared).toBeLessThan(firstCompile);
        // Nothing but the block, a blank line and the Python build's own comment sits between them.
        expect(
            lines
                .slice(aptEnd + 1, firstCompile)
                .filter((line) => line !== "" && !/^(?:#|ARG )/.test(line))
        ).toEqual([]);
        expect(lines[firstCompile - 1]).toBe("# Install Python version and make it the default");
    });

    it("keeps every step above the bound free of compile commands", () => {
        const lines = bounded.split("\n");
        const declared = lines.indexOf(`ARG ${BUILD_JOBS_ARG}=${DEFAULT_BUILD_JOBS}`);
        const above = lines.slice(0, declared).filter((line) => /^RUN\b/.test(line));
        // [control] the steps above are there to be checked.
        expect(above).toEqual([
            "RUN mkdir -p ${CODE_PATH}",
            expect.stringContaining("apt-get upgrade -y"),
        ]);
        expect(lines.slice(0, declared).join("\n")).not.toMatch(
            /\$\{(?:VAMS_BUILD_JOBS|NINJA_JOBS)\}/
        );
    });

    it("declares the bound before a pip or python step that comes first", () => {
        const pipFirst = UPSTREAM_DOCKERFILE.replace(
            "# Install Python version and make it the default\n",
            "RUN pip install git+https://github.com/example/extension.git\n" +
                "# Install Python version and make it the default\n"
        );
        expect(pipFirst).not.toEqual(UPSTREAM_DOCKERFILE);
        const lines = boundCompileJobs(pipFirst).split("\n");
        expect(lines.indexOf(`ARG ${BUILD_JOBS_ARG}=${DEFAULT_BUILD_JOBS}`)).toBeLessThan(
            lines.indexOf("RUN pip install git+https://github.com/example/extension.git")
        );
    });

    /** The fixture with `step` added just above its first compile step, the Python build. */
    const withStepFirst = (step: string): string => {
        const added = UPSTREAM_DOCKERFILE.replace(
            "# Install Python version and make it the default\n",
            `${step}\n# Install Python version and make it the default\n`
        );
        expect(added).not.toEqual(UPSTREAM_DOCKERFILE);
        return added;
    };
    /** Where `step`'s first line, the bound and the Python build sit in the bounded file. */
    const placement = (step: string): { step: number; bound: number; pythonBuild: number } => {
        const lines = boundCompileJobs(withStepFirst(step)).split("\n");
        const at = {
            step: lines.indexOf(step.split("\n")[0]),
            bound: lines.indexOf(`ARG ${BUILD_JOBS_ARG}=${DEFAULT_BUILD_JOBS}`),
            pythonBuild: lines.indexOf("RUN cd /usr/src \\"),
        };
        expect(Math.min(at.step, at.bound, at.pythonBuild)).toBeGreaterThan(-1);
        return at;
    };

    it("reads a continued RUN on past a comment or an empty line inside it, as Docker does", () => {
        // Docker drops these lines before it joins the continuation, so the pip step is part of the RUN.
        for (const dropped of [
            "# build the helper extension",
            "  # indented, ending in no backslash",
            "",
        ]) {
            const at = placement(`RUN echo start \\\n${dropped}\n    && pip install ./helper`);
            expect(at.bound).toBeLessThan(at.step);
        }
        // [control] the same RUN without the dropped line.
        const plain = placement("RUN echo start \\\n    && pip install ./helper");
        expect(plain.bound).toBeLessThan(plain.step);
    });

    it("does not read a compile command inside such a comment line as a compile step", () => {
        // [control] the comment is dropped, not read: the RUN compiles nothing, so the bound stays just
        // before the Python build.
        const at = placement("RUN echo start \\\n#    && pip install ./helper\n    && echo done");
        expect(at.step).toBeLessThan(at.bound);
        expect(at.bound).toBeLessThan(at.pythonBuild);
    });

    it("finds a compile step behind RUN flags", () => {
        for (const step of [
            "RUN --mount=type=cache,target=/root/.cache pip install ./helper",
            "RUN --network=none make -C helper",
            "RUN --mount=type=cache,target=/root/.cache --network=host \\\n    pip install ./helper",
            "RUN --some-boolean-flag ninja -C helper -j${NINJA_JOBS}",
        ]) {
            const at = placement(step);
            expect(at.bound).toBeLessThan(at.step);
        }
    });

    it("does not read a RUN with flags that compiles nothing as a compile step", () => {
        // [control] a flagged apt-get install whose package list names make and ninja-build.
        const at = placement(
            "RUN --mount=type=cache,target=/var/cache/apt apt-get install -y make ninja-build"
        );
        expect(at.step).toBeLessThan(at.bound);
        expect(at.bound).toBeLessThan(at.pythonBuild);
    });

    it("bounds the Python build and the Ceres build", () => {
        expect(bounded).toContain(`&& make -j${bound} \\\n    && make altinstall`);
        expect(bounded).toContain(`&& make -j${bound} && make install`);
        expect(bounded).not.toMatch(/nproc|make -j\d/);
    });

    it("leaves the OpenEXR, OpenImageIO and COLMAP ninja steps on NINJA_JOBS", () => {
        expect(count(bounded, "-j${NINJA_JOBS} install")).toBe(3);
    });

    it("is idempotent", () => {
        expect(boundCompileJobs(bounded)).toBe(bounded);
        expect(count(boundCompileJobs(bounded), `ARG ${BUILD_JOBS_ARG}=`)).toBe(1);
    });

    it("composes with narrowCudaArchitectures in either order", () => {
        const archFirst = rewrite(UPSTREAM_DOCKERFILE);
        const jobsFirst = narrowCudaArchitectures(bounded, Config.splatToolboxCudaArchitectures());
        expect(archFirst).toBe(jobsFirst);
    });

    it("fails the sync when the NINJA_JOBS line is missing", () => {
        const without = UPSTREAM_DOCKERFILE.replace("ENV NINJA_JOBS=2", "");
        expect(() => boundCompileJobs(without)).toThrow(/'ENV NINJA_JOBS='/);
    });

    it("fails the sync when the bound comes after a compile step", () => {
        // A file already carrying the block, with a compile step above it.
        const late = bounded.replace(
            "RUN mkdir -p ${CODE_PATH}\n",
            "RUN mkdir -p ${CODE_PATH}\nRUN pip install ./early-extension\n"
        );
        expect(late).not.toEqual(bounded);
        expect(() => boundCompileJobs(late)).toThrow(/declared after a compile step/);
    });

    it("fails the sync when that compile step sits behind RUN flags or a comment inside its RUN", () => {
        for (const early of [
            "RUN --mount=type=cache,target=/root/.cache pip install ./early-extension",
            "RUN echo start \\\n# build the early extension\n    && pip install ./early-extension",
        ]) {
            const late = bounded.replace(
                "RUN mkdir -p ${CODE_PATH}\n",
                `RUN mkdir -p \${CODE_PATH}\n${early}\n`
            );
            expect(late).not.toEqual(bounded);
            expect(() => boundCompileJobs(late)).toThrow(
                /declared after a compile step \(line \d+\)/
            );
        }
        // [control] a RUN that compiles nothing, followed by the same comment, is no compile step.
        const ended = bounded.replace(
            "RUN mkdir -p ${CODE_PATH}\n",
            "RUN mkdir -p ${CODE_PATH}\nRUN echo start\n# build the early extension\n"
        );
        expect(ended).not.toEqual(bounded);
        expect(() => boundCompileJobs(ended)).not.toThrow();
    });

    it("fails the sync when the Dockerfile has no compile step", () => {
        const none = [
            "ENV NINJA_JOBS=2",
            "RUN mkdir -p /opt/ml/code",
            "RUN apt-get install -y --no-install-recommends \\",
            "    make \\",
            "    ninja-build",
        ].join("\n");
        expect(() => boundCompileJobs(none)).toThrow(/first compile step/);
    });

    it("fails the sync on a compile step outside the bound", () => {
        for (const [added, reason] of [
            ["RUN cmake -S a -B a/build -GNinja && ninja -C a/build install", /runs without -j/],
            ["RUN cd b && make -j install", /not bounded/],
            ["RUN cmake --build c --parallel 8", /not bounded/],
            ["RUN cd d && \\\n    ninja -j 16", /not bounded/],
            ["RUN --network=none ninja -C i install", /runs without -j/],
            ["RUN --mount=type=cache,target=/root/.cache make -j8 -C j", /not bounded/],
            ['RUN cmake --build e -j"$(nproc)"', /nproc/],
            ["ENV MAX_JOBS=16", /sets MAX_JOBS itself/],
            [
                "RUN CMAKE_BUILD_PARALLEL_LEVEL=32 pip install ./f",
                /sets CMAKE_BUILD_PARALLEL_LEVEL/,
            ],
        ] as const) {
            expect(() => boundCompileJobs(`${UPSTREAM_DOCKERFILE}\n${added}`)).toThrow(reason);
        }
    });

    it("accepts a serial make and a cmake --build that takes CMAKE_BUILD_PARALLEL_LEVEL", () => {
        const serial = `${UPSTREAM_DOCKERFILE}\nRUN cd g && make install && cmake --build h --target all`;
        expect(() => boundCompileJobs(serial)).not.toThrow();
        // [control] a bounded ninja behind RUN flags.
        const flagged = `${UPSTREAM_DOCKERFILE}\nRUN --network=none ninja -C k -j\${NINJA_JOBS} install`;
        expect(() => boundCompileJobs(flagged)).not.toThrow();
    });

    it("does not read the apt package list or a pip install of ninja as a compile step", () => {
        const packages = [
            UPSTREAM_DOCKERFILE,
            "RUN apt-get install -y --no-install-recommends \\",
            "    make \\",
            "    ninja-build \\",
            "    && rm -rf /var/lib/apt/lists/*",
            'RUN pip install "setuptools<70.0.0" wheel packaging ninja',
        ].join("\n");
        expect(() => boundCompileJobs(packages)).not.toThrow();
    });
});

describe("the container source sync applies both rewrites", () => {
    it("narrows the architectures from the config and bounds the compile jobs before writing", () => {
        const source = fs.readFileSync(CONSTRUCT_SOURCE, "utf8");
        const narrow = source.indexOf("narrowCudaArchitectures(");
        const jobs = source.indexOf("boundCompileJobs(patched)");
        const write = source.indexOf("fs.writeFileSync(dockerfilePath, patched)");
        expect(narrow).toBeGreaterThan(-1);
        expect(source.slice(narrow, jobs)).toContain("Config.splatToolboxCudaArchitectures()");
        expect(jobs).toBeGreaterThan(narrow);
        expect(write).toBeGreaterThan(jobs);
        // Before the pin audit, which reads the final file.
        expect(source.indexOf("assertRecordedPinPosture(finalDockerfile)")).toBeGreaterThan(write);
    });
});

describe("buildspec.yml derives the bound from the build host's memory", () => {
    const buildspec = fs.readFileSync(path.join(CONTAINER_DIR, "buildspec.yml"), "utf8");
    const commands = buildspec
        .split("\n")
        .map((line) => /^\s+- (.*)$/.exec(line)?.[1])
        .filter((command): command is string => command !== undefined);
    const first = commands.findIndex((c) => c.startsWith('test "${VAMS_BUILD_GIB_PER_JOB}"'));
    const last = commands.findIndex((c) => c.startsWith('echo "Compile jobs'));
    const computation = commands.slice(first, last + 1);

    const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "splat-build-jobs-"));
    afterAll(() => fs.rmSync(scratch, { recursive: true, force: true }));

    const GIB_KIB = 1024 * 1024;

    /** Runs the buildspec's own commands against a stand-in host, as CodeBuild does: stop on the first failure. */
    const jobsFor = (host: {
        memTotalKiB: number;
        vcpus: number;
        cgroupV2?: string;
        cgroupV1?: string;
        gibPerJob?: string;
    }) => {
        const dir = fs.mkdtempSync(path.join(scratch, "host-"));
        const meminfo = path.join(dir, "meminfo");
        fs.writeFileSync(
            meminfo,
            `MemTotal:       ${host.memTotalKiB} kB\nMemFree:        1024 kB\n`
        );
        const v2 = path.join(dir, "memory.max");
        const v1 = path.join(dir, "memory.limit_in_bytes");
        if (host.cgroupV2 !== undefined) fs.writeFileSync(v2, `${host.cgroupV2}\n`);
        if (host.cgroupV1 !== undefined) fs.writeFileSync(v1, `${host.cgroupV1}\n`);
        const bin = path.join(dir, "bin");
        fs.mkdirSync(bin);
        fs.writeFileSync(path.join(bin, "nproc"), `#!/bin/sh\necho ${host.vcpus}\n`, {
            mode: 0o755,
        });
        const script = [
            "set -e",
            ...computation.map((c) =>
                c
                    .split("/proc/meminfo")
                    .join(meminfo)
                    .split("/sys/fs/cgroup/memory.max")
                    .join(v2)
                    .split("/sys/fs/cgroup/memory/memory.limit_in_bytes")
                    .join(v1)
            ),
            'echo "RESULT=${VAMS_BUILD_JOBS}"',
        ].join("\n");
        const run = spawnSync("sh", ["-c", script], {
            encoding: "utf8",
            env: {
                ...process.env,
                PATH: `${bin}:${process.env.PATH}`,
                VAMS_BUILD_GIB_PER_JOB: host.gibPerJob ?? "6",
            },
        });
        const result = /RESULT=(\d+)/.exec(run.stdout);
        return { status: run.status, jobs: result ? Number(result[1]) : undefined, run };
    };

    it("[control] reads the computation from the buildspec, with the paths it substitutes", () => {
        expect(first).toBeGreaterThan(-1);
        expect(last).toBeGreaterThan(first);
        expect(computation).toHaveLength(8);
        const text = computation.join("\n");
        expect(text).toContain("/proc/meminfo");
        expect(text).toContain("/sys/fs/cgroup/memory.max");
        expect(text).toContain("/sys/fs/cgroup/memory/memory.limit_in_bytes");
        expect(text).toContain("$(nproc)");
        expect(buildspec).toMatch(/^\s+VAMS_BUILD_GIB_PER_JOB: "6"$/m);
    });

    it("passes the bound to docker build", () => {
        const build = commands.filter((c) => c.startsWith("docker build "));
        expect(build).toHaveLength(1);
        expect(build[0]).toContain(`--build-arg ${BUILD_JOBS_ARG}=\${${BUILD_JOBS_ARG}}`);
        // After the computation, so the variable is set when the build reads it.
        expect(commands.indexOf(build[0])).toBeGreaterThan(last);
    });

    it.each([
        // 8 vCPU / 15 GB: the host the unbounded build ran out of memory on.
        ["8 vCPU, 15 GB", { memTotalKiB: 15_632_000, vcpus: 8 }, 2],
        // What a BUILD_GENERAL1_XLARGE build of the project reported on a test deployment.
        ["48 vCPU, 92.9 GiB", { memTotalKiB: 97_393_528, vcpus: 48 }, 15],
        ["72 vCPU, 145 GB", { memTotalKiB: 145 * GIB_KIB, vcpus: 72 }, 24],
        ["at most one job per vCPU", { memTotalKiB: 145 * GIB_KIB, vcpus: 16 }, 16],
        ["at least one job", { memTotalKiB: 3 * GIB_KIB, vcpus: 2 }, 1],
        [
            "a lower cgroup v2 limit wins",
            { memTotalKiB: 145 * GIB_KIB, vcpus: 72, cgroupV2: String(13 * 1024 ** 3) },
            2,
        ],
        [
            "a lower cgroup v1 limit wins",
            { memTotalKiB: 145 * GIB_KIB, vcpus: 72, cgroupV1: String(30 * 1024 ** 3) },
            5,
        ],
        [
            "an unlimited cgroup is ignored",
            { memTotalKiB: 15_632_000, vcpus: 8, cgroupV2: "max", cgroupV1: "9223372036854771712" },
            2,
        ],
        [
            "VAMS_BUILD_GIB_PER_JOB overrides the memory per job",
            { memTotalKiB: 15_632_000, vcpus: 8, gibPerJob: "3" },
            4,
        ],
    ])("%s", (_name, host, expected) => {
        const { status, jobs, run } = jobsFor(host);
        expect({ status, jobs, stderr: run.stderr }).toEqual({
            status: 0,
            jobs: expected,
            stderr: "",
        });
    });

    it.each(["0", "six"])("stops the build for VAMS_BUILD_GIB_PER_JOB=%s", (gibPerJob) => {
        const { status, jobs, run } = jobsFor({ memTotalKiB: 15_632_000, vcpus: 8, gibPerJob });
        expect(status).not.toBe(0);
        expect(jobs).toBeUndefined();
        expect(run.stdout).toContain("VAMS_BUILD_GIB_PER_JOB must be a whole number of GiB");
    });
});

describe("the CodeBuild project", () => {
    const harness = makePipelineHarness("SplatToolboxBuildBounds");
    new SplatToolboxCodeBuildConstruct(harness.stack, "SplatToolboxCodeBuild", {
        config: harness.config,
        vpc: harness.vpc,
        pipelineSubnets: harness.subnets,
        pipelineSecurityGroups: harness.securityGroups,
    });
    const projects = Object.values(
        Template.fromStack(harness.stack).findResources("AWS::CodeBuild::Project")
    ) as { Properties: { Environment: { ComputeType: string }; TimeoutInMinutes: number } }[];

    it("[control] synthesizes one project", () => {
        expect(projects).toHaveLength(1);
    });

    it("keeps the X_LARGE host, which builds the image faster and with more memory headroom", () => {
        expect(projects[0].Properties.Environment.ComputeType).toBe("BUILD_GENERAL1_XLARGE");
    });

    it("gives a build with no layer cache eight hours, within CodeBuild's 36-hour limit", () => {
        expect(projects[0].Properties.TimeoutInMinutes).toBe(480);
        expect(projects[0].Properties.TimeoutInMinutes).toBeLessThanOrEqual(36 * 60);
        expect(SPLAT_TOOLBOX_BUILD_TIMEOUT.toMinutes()).toBe(480);
    });
});
