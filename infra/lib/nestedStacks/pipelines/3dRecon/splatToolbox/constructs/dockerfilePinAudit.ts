/* Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
   SPDX-License-Identifier: Apache-2.0 */

/**
 * Pin audit for the Splat Toolbox container Dockerfile.
 *
 * The Dockerfile is upstream-owned: it is gitignored and rewritten from the pinned upstream commit on
 * every synth, so its third-party sources are not visible in a diff and a hand edit does not survive.
 * The audit records which of those sources resolve at image-build time rather than at a fixed revision,
 * and fails the synth when that set changes in either direction — a new unrecorded unpinned source, or
 * a recorded one upstream has since pinned. Both directions matter: the second is what keeps the record
 * from silently going stale.
 *
 * The audit does not pin anything. Rewriting upstream's own clone commands and choosing revisions that
 * cannot be shown to compile without a GPU image build is separate work.
 *
 * The module also holds the rewrites the sync applies to that Dockerfile after the copy
 * (`disableColmapOnnxFetch`, `narrowCudaArchitectures`, `boundCompileJobs`). Each is idempotent and
 * throws when its anchor is missing, so a changed upstream Dockerfile fails the synth.
 */

/** A source whose contents are decided at image-build time rather than by a fixed revision. */
export interface UnpinnedSource {
    kind: "git-clone" | "pip-git" | "raw-ref" | "download";
    /** As written in the Dockerfile, with variables left unexpanded so a version bump is not a change. */
    url: string;
    line: number;
    /** The revision the source expresses, or "" when it expresses none. */
    ref: string;
}

/**
 * The sources the pinned upstream commit resolves at build time.
 *
 * Derived by running `auditDockerfilePins` over the synced Dockerfile, not written by hand. Each entry
 * is `"<kind> <url>"`; `assertRecordedPinPosture` compares the audit's output against this set exactly.
 */
export const RECORDED_UNPINNED_SOURCES: readonly string[] = [
    "download https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip",
    "download https://deb.nodesource.com/setup_${NODE_VERSION}.x",
    "git-clone https://github.com/Anonym0u3/AttentiveEraser.git",
    "git-clone https://github.com/KevinXu02/splatfacto-w",
    "git-clone https://github.com/ZachMckennedyFWig/ColmapFaissVocabTrees.git",
    "git-clone https://github.com/maturk/dn-splatter.git",
    "pip-git https://github.com/KevinXu02/splatfacto-w",
    "pip-git https://github.com/NVlabs/tiny-cuda-nn.git",
    "pip-git https://github.com/cvg/LightGlue.git",
    "raw-ref https://raw.githubusercontent.com/Anonym0u3/AttentiveEraser/master/pipelines/pipeline_stable_diffusion_xl_attentive_eraser.py",
    "raw-ref https://raw.githubusercontent.com/Anonym0u3/AttentiveEraser/master/pipelines/pipeline_stable_diffusion_xl_attentive_eraser_inversion.py",
];

/** A 40-character object name, or a version-shaped tag. Both are immutable once published. */
const COMMIT_REF = /^[0-9a-f]{40}$/i;
const VERSION_REF = /^v?\d+(?:\.\d+)*$/;

/** Collects `ENV`/`ARG` declarations so a `${VAR}` revision can be classified by its value. */
function collectVariables(content: string): Map<string, string> {
    const variables = new Map<string, string>();
    const assigned =
        /^\s*(?:ENV|ARG)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|(\S+))/gm;
    const spaced = /^\s*ENV\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:"([^"]*)"|'([^']*)'|(\S+))\s*$/gm;
    for (const pattern of [assigned, spaced]) {
        let match: RegExpExecArray | null;
        while ((match = pattern.exec(content)) !== null) {
            const value = match[2] ?? match[3] ?? match[4] ?? "";
            if (!variables.has(match[1])) {
                variables.set(match[1], value);
            }
        }
    }
    return variables;
}

function expand(text: string, variables: Map<string, string>): string {
    let expanded = text;
    // Three passes, because a version variable is often composed from another one.
    for (let pass = 0; pass < 3; pass++) {
        expanded = expanded.replace(
            /\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)/g,
            (whole, braced, bare) => variables.get(braced ?? bare) ?? whole
        );
    }
    return expanded;
}

function isPinnedRef(rawRef: string, variables: Map<string, string>): boolean {
    const ref = expand(rawRef, variables)
        .trim()
        .replace(/^['"]|['"]$/g, "");
    return COMMIT_REF.test(ref) || VERSION_REF.test(ref);
}

interface PhysicalLine {
    n: number;
    text: string;
}

/**
 * Groups continued lines into one logical instruction. A `git clone` and the `git reset --hard` that
 * pins it are separate lines of the same `RUN`, and several clones share one `RUN`, so pinning has to
 * be decided per instruction in source order rather than per line.
 */
function groupInstructions(content: string): PhysicalLine[][] {
    const instructions: PhysicalLine[][] = [];
    let current: PhysicalLine[] = [];
    content.split(/\r?\n/).forEach((text, index) => {
        current.push({ n: index + 1, text });
        if (!/\\\s*$/.test(text)) {
            instructions.push(current);
            current = [];
        }
    });
    if (current.length > 0) {
        instructions.push(current);
    }
    return instructions;
}

interface CloneEvent {
    type: "clone";
    at: number;
    line: number;
    url: string;
    branch: string;
}

interface ResetEvent {
    type: "reset";
    at: number;
    line: number;
    ref: string;
}

/** `git clone` accepts its flags on either side of the URL, so the URL is found by shape. */
function readCloneEvents(line: PhysicalLine): CloneEvent[] {
    const events: CloneEvent[] = [];
    const clone = /git\s+clone\b/g;
    let match: RegExpExecArray | null;
    while ((match = clone.exec(line.text)) !== null) {
        const rest = line.text.slice(match.index + match[0].length).split("&&")[0];
        const tokens = rest.split(/\s+/).filter((token) => token.length > 0 && token !== "\\");
        let url = "";
        let branch = "";
        tokens.forEach((token, index) => {
            if (!url && /^(?:https?:\/\/|git@|ssh:\/\/)/.test(token)) {
                url = token;
            }
            if ((token === "--branch" || token === "-b") && index + 1 < tokens.length) {
                branch = tokens[index + 1];
            }
            const inline = /^--branch=(.+)$/.exec(token);
            if (inline) {
                branch = inline[1];
            }
        });
        if (url) {
            events.push({ type: "clone", at: match.index, line: line.n, url, branch });
        }
    }
    return events;
}

function readResetEvents(line: PhysicalLine): ResetEvent[] {
    const events: ResetEvent[] = [];
    const reset = /git\s+(?:-C\s+\S+\s+)?reset\s+--hard\s+(\S+)/g;
    let match: RegExpExecArray | null;
    while ((match = reset.exec(line.text)) !== null) {
        events.push({ type: "reset", at: match.index, line: line.n, ref: match[1] });
    }
    return events;
}

/**
 * A clone is pinned by a `--branch` naming an immutable revision, or by the next `git reset --hard` in
 * the same instruction. A reset belongs to the most recent unresolved clone, which is what separates
 * two clones sharing one `RUN` where only the first is reset.
 */
function auditClones(
    instruction: PhysicalLine[],
    variables: Map<string, string>,
    found: UnpinnedSource[]
): void {
    let pending: CloneEvent | undefined;
    const settle = (clone: CloneEvent, ref: string) => {
        if (!isPinnedRef(ref, variables)) {
            found.push({ kind: "git-clone", url: clone.url, line: clone.line, ref });
        }
    };
    for (const line of instruction) {
        const events = [...readCloneEvents(line), ...readResetEvents(line)].sort(
            (a, b) => a.at - b.at
        );
        for (const event of events) {
            if (event.type === "clone") {
                if (pending) {
                    settle(pending, pending.branch);
                    pending = undefined;
                }
                if (event.branch && isPinnedRef(event.branch, variables)) {
                    continue;
                }
                pending = event;
            } else if (pending) {
                settle(pending, event.ref);
                pending = undefined;
            }
        }
    }
    if (pending) {
        settle(pending, pending.branch);
    }
}

/** `pip install git+<url>` is pinned by an `@<revision>` on the URL, never by a following reset. */
function auditPipGitRefs(
    line: PhysicalLine,
    variables: Map<string, string>,
    found: UnpinnedSource[]
): void {
    const pipGit = /git\+(https?:\/\/[^\s'"`;]+)/g;
    let match: RegExpExecArray | null;
    while ((match = pipGit.exec(line.text)) !== null) {
        const url = match[1].split("#")[0].replace(/[,)\]]+$/, "");
        const atRef = /@([^@/]+)$/.exec(url);
        const ref = atRef ? atRef[1] : "";
        if (!isPinnedRef(ref, variables)) {
            found.push({ kind: "pip-git", url: url.replace(/@[^@/]+$/, ""), line: line.n, ref });
        }
    }
}

/** A raw content URL carries its revision as the third path segment. */
function auditRawRefs(
    line: PhysicalLine,
    variables: Map<string, string>,
    found: UnpinnedSource[]
): void {
    const raw = /https:\/\/raw\.githubusercontent\.com\/[^\s'"`),]+/g;
    let match: RegExpExecArray | null;
    while ((match = raw.exec(line.text)) !== null) {
        const url = match[0];
        const segments = url.split("/").slice(3);
        const ref = segments.length >= 3 ? segments[2] : "";
        if (!isPinnedRef(ref, variables)) {
            found.push({ kind: "raw-ref", url, line: line.n, ref });
        }
    }
}

/**
 * A downloaded archive or installer is treated as pinned when its URL carries a dotted version or a
 * commit-shaped name. That is a heuristic on the URL rather than a revision the audit can resolve, so a
 * new download whose URL happens to contain a dotted number reads as pinned — the set comparison is
 * what carries the guarantee, not this classification.
 */
function auditDownloads(
    line: PhysicalLine,
    variables: Map<string, string>,
    found: UnpinnedSource[]
): void {
    if (!/\b(?:wget|curl)\b/.test(line.text)) {
        return;
    }
    const urls = /https?:\/\/[^\s'"`\\]+/g;
    let match: RegExpExecArray | null;
    while ((match = urls.exec(line.text)) !== null) {
        const url = match[0].replace(/[,)\];]+$/, "");
        const expanded = expand(url, variables);
        if (/\d+\.\d+/.test(expanded) || /[0-9a-f]{40}/i.test(expanded)) {
            continue;
        }
        found.push({ kind: "download", url, line: line.n, ref: "" });
    }
}

/** Every source in the Dockerfile whose contents are decided at image-build time. */
export function auditDockerfilePins(content: string): UnpinnedSource[] {
    const variables = collectVariables(content);
    const found: UnpinnedSource[] = [];
    for (const instruction of groupInstructions(content)) {
        auditClones(instruction, variables, found);
        for (const line of instruction) {
            auditPipGitRefs(line, variables, found);
            auditRawRefs(line, variables, found);
            auditDownloads(line, variables, found);
        }
    }
    return found;
}

/** The `"<kind> <url>"` key a source is recorded under. */
export function pinRecordKey(source: UnpinnedSource): string {
    return `${source.kind} ${source.url}`;
}

/**
 * Fails when the synced Dockerfile's unpinned sources differ from what is recorded, in either
 * direction. Called from the container source sync, so the deployment that would build the image is
 * the one that reports the drift.
 */
export function assertRecordedPinPosture(content: string): void {
    const found = auditDockerfilePins(content);
    const foundKeys = new Set(found.map(pinRecordKey));
    const recorded = new Set(RECORDED_UNPINNED_SOURCES);

    const lineOf = new Map(found.map((source) => [pinRecordKey(source), source.line]));
    const added = [...foundKeys].filter((key) => !recorded.has(key)).sort();
    const nowPinned = [...recorded].filter((key) => !foundKeys.has(key)).sort();

    const problems: string[] = [];
    if (added.length > 0) {
        problems.push(
            `unrecorded unpinned source(s): ${added
                .map((key) => `${key} (line ${lineOf.get(key)})`)
                .join("; ")}`
        );
    }
    if (nowPinned.length > 0) {
        problems.push(`recorded source(s) no longer unpinned: ${nowPinned.join("; ")}`);
    }
    if (problems.length > 0) {
        throw new Error(
            `Splat Toolbox Dockerfile pin posture changed — ${problems.join(" and ")}. ` +
                "Review the source and update RECORDED_UNPINNED_SOURCES in " +
                "constructs/dockerfilePinAudit.ts to match, in the same change."
        );
    }
}

/**
 * The upstream COLMAP build fetches an ONNX Runtime release archive from the onnxruntime GitHub releases while
 * cmake configures (COLMAP's `ONNX_ENABLED` and `FETCH_ONNX` default to on, version and hash pinned in COLMAP's
 * own cmake files). That download no longer resolves (HTTP 404), so the COLMAP step, and with it the whole
 * image build, fails. The pipeline runs COLMAP's classic SIFT feature path and uses none of COLMAP's ONNX-based
 * learned features, so the sync turns the option off for the COLMAP configure step.
 *
 * Idempotent: the configure step is matched with or without the flag this inserts, and a step that already
 * carries it is returned unchanged. Throws when the COLMAP build step is not found, so a changed upstream
 * Dockerfile fails the synth instead of building an image that cannot be produced.
 */
export function disableColmapOnnxFetch(dockerfile: string): string {
    const colmapConfigure =
        /(colmap\/colmap\/archive\/refs\/tags\/\$\{COLMAP_VERSION\}\.zip[\s\S]*?cmake \.\.)( -DONNX_ENABLED=OFF)?( -GNinja)/;
    const match = colmapConfigure.exec(dockerfile);
    if (!match) {
        throw new Error(
            "could not locate the COLMAP 'cmake .. -GNinja' configure step in the upstream Dockerfile " +
                "to disable the ONNX Runtime download. The image build would fail on a download that no longer resolves."
        );
    }
    if (match[2] !== undefined) {
        return dockerfile;
    }
    return dockerfile.replace(colmapConfigure, "$1 -DONNX_ENABLED=OFF$3");
}

const TORCH_ARCH_ENV = /^ENV\s+TORCH_CUDA_ARCH_LIST[=\s].*$/m;
const TCNN_ARCH_ENV = /^ENV\s+TCNN_CUDA_ARCHITECTURES[=\s].*$/m;
/** Upstream's note above the list, which names the four families it builds for. */
const UPSTREAM_ARCH_NOTE = /^# G4dn=7\.5, P4d=8\.0, g5=8\.6, g6\/g6e=8\.9\s*$/m;
/** A CUDA architecture named other than through the two variables. */
const LITERAL_ARCH =
    /-gencode|--gpu-architecture|--gpu-code|-arch[= ]sm_|\bsm_\d{2,3}\b|\bcompute_\d{2,3}\b|\bCUDAARCHS\b/;

/**
 * Compiles the image's CUDA code for `capabilities` only (such as `["8.6", "8.9"]`, from
 * `Config.splatToolboxCudaArchitectures()`), the GPUs the pipeline's AWS Batch compute environment
 * launches. Upstream builds for four GPU families, and nvcc compiles every CUDA file once per family.
 *
 * Rewrites the two ENV lines the build takes the list from: `TORCH_CUDA_ARCH_LIST` for the PyTorch
 * extension builds (and for the extensions the image compiles when a job first loads them), and
 * `TCNN_CUDA_ARCHITECTURES` for tiny-cuda-nn and the Ceres and COLMAP cmake flags that name it.
 *
 * Idempotent. Throws when either line is missing, or when any other line names a CUDA architecture,
 * so a changed upstream Dockerfile fails the synth instead of building an image that lacks a GPU the
 * compute environment launches.
 */
export function narrowCudaArchitectures(
    dockerfile: string,
    capabilities: readonly string[]
): string {
    if (capabilities.length === 0 || capabilities.some((c) => !/^\d+\.\d$/.test(c))) {
        throw new Error(
            `CUDA compute capabilities must be one or more values such as "8.6"; got ${JSON.stringify(
                capabilities
            )}`
        );
    }
    for (const [name, line] of [
        ["TORCH_CUDA_ARCH_LIST", TORCH_ARCH_ENV],
        ["TCNN_CUDA_ARCHITECTURES", TCNN_ARCH_ENV],
    ] as const) {
        if (!line.test(dockerfile)) {
            throw new Error(
                `could not locate the 'ENV ${name}=' line in the upstream Dockerfile to compile the image ` +
                    "for the GPUs of the pipeline's compute environment only."
            );
        }
    }
    const torchEnv = `ENV TORCH_CUDA_ARCH_LIST="${capabilities.join(" ")}"`;
    const tcnnEnv = `ENV TCNN_CUDA_ARCHITECTURES=${capabilities
        .map((c) => c.replace(".", ""))
        .join(";")}`;
    const listed = capabilities.join(", ");
    const note = `# VAMS: compute capability ${listed} only, the GPUs of the pipeline's compute environment`;
    const narrowed = dockerfile
        .replace(TORCH_ARCH_ENV, () => torchEnv)
        .replace(TCNN_ARCH_ENV, () => tcnnEnv)
        .replace(UPSTREAM_ARCH_NOTE, () => note);

    const problems: string[] = [];
    narrowed.split(/\r?\n/).forEach((line, index) => {
        if (/^\s*#/.test(line) || line === torchEnv || line === tcnnEnv) {
            return;
        }
        const where = `line ${index + 1}`;
        if (/TORCH_CUDA_ARCH_LIST/.test(line)) {
            problems.push(`${where} sets TORCH_CUDA_ARCH_LIST again`);
        }
        if (LITERAL_ARCH.test(line)) {
            problems.push(`${where} names a CUDA architecture directly`);
        }
        const flags = /\b[A-Z_]*CUDA_ARCHITECTURES=(\S+)/g;
        let flag: RegExpExecArray | null;
        while ((flag = flags.exec(line)) !== null) {
            if (!/^"?\$\{TCNN_CUDA_ARCHITECTURES\}"?$/.test(flag[1])) {
                problems.push(`${where} sets CUDA architectures to ${flag[1]}`);
            }
        }
    });
    if (problems.length > 0) {
        throw new Error(
            `the upstream Dockerfile names CUDA architectures outside TORCH_CUDA_ARCH_LIST and ` +
                `TCNN_CUDA_ARCHITECTURES (${problems.join(
                    "; "
                )}), so narrowing those two would not decide ` +
                "which GPUs the image runs on. Rewrite that line in the sync as well."
        );
    }
    return narrowed;
}

/** The build argument that bounds every compile step; `buildspec.yml` passes it. */
export const BUILD_JOBS_ARG = "VAMS_BUILD_JOBS";

/** The bound of a build that passes no `VAMS_BUILD_JOBS`: a local `docker build`, or the CDK Docker asset. */
export const DEFAULT_BUILD_JOBS = 4;

/**
 * What the sync declares just before the first compile step. ARG rather than ENV: a build argument is in the
 * environment of every later `RUN` step but is not kept in the image, so the build host's bound does not
 * become the run-time parallelism of the CUDA extensions the image compiles when a job first loads them.
 *
 * Docker keys every `RUN` after an `ARG` on its value, so a build with another job count reuses no cached
 * layer after the block. Declared before the first compile step rather than at the top, the package and
 * CUDA layers above it stay cached whatever the job count.
 */
const BUILD_JOBS_BLOCK = [
    "# VAMS: one bound on the parallel jobs of every compile step. buildspec.yml passes it from the build",
    `# host's memory; a build that passes none uses ${DEFAULT_BUILD_JOBS}. MAX_JOBS bounds the PyTorch extension builds,`,
    "# CMAKE_BUILD_PARALLEL_LEVEL the cmake builds pip runs, NINJA_JOBS and VAMS_BUILD_JOBS the ninja and make steps.",
    "# Declared here, before the first compile step, so the layers above do not depend on the job count.",
    `ARG ${BUILD_JOBS_ARG}=${DEFAULT_BUILD_JOBS}`,
    `ARG NINJA_JOBS=\${${BUILD_JOBS_ARG}}`,
    `ARG MAX_JOBS=\${${BUILD_JOBS_ARG}}`,
    `ARG CMAKE_BUILD_PARALLEL_LEVEL=\${${BUILD_JOBS_ARG}}`,
].join("\n");

/** Upstream's `ENV NINJA_JOBS=` line with its line break. An ENV overrides an ARG of the same name, so it goes. */
const NINJA_JOBS_ENV = /^ENV\s+NINJA_JOBS[=\s].*(?:\r?\n|$)/m;
/**
 * `RUN` and the flags it may carry before its command, `--name` or `--name=value`
 * (`--mount=type=cache,target=/root/.cache`, `--network=none`). Docker takes a flag's value only after `=`.
 */
const RUN_AND_FLAGS = String.raw`\bRUN(?:\s+--[A-Za-z][A-Za-z0-9-]*(?:=\S*)?)*\s+`;
/**
 * A command that compiles, or can (pip and python build extensions), at a command position of a `RUN`:
 * after `RUN` and its flags, `&&`, `||`, `;` or `|`, and after any `NAME=value` assignments. A package name
 * in an `apt-get install` list (`make`, `ninja-build`, `gcc-10`) is not at a command position.
 */
const COMPILE_COMMAND = new RegExp(
    String.raw`(?:${RUN_AND_FLAGS}|&&|\|\||;|\|)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*` +
        String.raw`(?:make|ninja|cmake|nvcc|gcc(?:-\d+)?|g\+\+(?:-\d+)?|\.\/configure|pip3?|python3?(?:\.\d+)?)(?=\s|$)`
);
/** A line Docker drops: a comment, or (inside a continued instruction) a line with nothing on it. */
const DROPPED_LINE = /^\s*(?:#|$)/;
/** The backslash that continues an instruction on the next line. */
const CONTINUATION = /\\\s*$/;

/**
 * The 0-based index of the line that opens the first `RUN` instruction that compiles, or -1. Lines are
 * joined as Docker joins them: a line ending in a backslash continues on the next line, and a comment line
 * or an empty line inside a continued instruction is dropped without ending it, whether or not it ends in
 * a backslash itself.
 */
function firstCompileStepLine(lines: string[]): number {
    let index = 0;
    while (index < lines.length) {
        const opening = index;
        const first = lines[index++];
        if (DROPPED_LINE.test(first)) {
            continue;
        }
        const parts = [first];
        let continued = CONTINUATION.test(first);
        while (continued && index < lines.length) {
            const next = lines[index++];
            if (DROPPED_LINE.test(next)) {
                continue;
            }
            parts.push(next);
            continued = CONTINUATION.test(next);
        }
        if (/^\s*RUN\b/.test(first)) {
            const instruction = parts.map((part) => part.replace(CONTINUATION, " ")).join(" ");
            if (COMPILE_COMMAND.test(instruction)) {
                return opening;
            }
        }
    }
    return -1;
}
/** The values a `-j` of a compile step may carry once the sync has bounded it. */
const BOUND_JOBS = /^"?\$\{?(?:VAMS_BUILD_JOBS|NINJA_JOBS)\}?"?$/;
/** A build tool at a command position (after `RUN` and its flags, `&&`, `||` or `;`), with its arguments. */
const BUILD_TOOL = new RegExp(
    String.raw`(?:${RUN_AND_FLAGS}|&&|\|\||;)\s*(make|ninja|cmake\s+--build)\b([^&|;\n]*)`
);
/** The job-count option of make, ninja and `cmake --build`, with its value (unset when it has none). */
const JOBS_OPTION =
    /(?:^|\s)(?:-j|--jobs|--parallel)(?:=|[ \t]*)("?\$\{?[A-Za-z_][A-Za-z0-9_]*\}?"?|\$\([^)]*\)|\d+)?/;

/**
 * Bounds the parallel jobs of every compile step in the image build by one build argument,
 * `VAMS_BUILD_JOBS`, which `buildspec.yml` derives from the build host's memory. Upstream sets no
 * `MAX_JOBS`, so each PyTorch extension build (gsplat, tiny-cuda-nn, SAM 2, fused-ssim and the others pip
 * builds) starts one nvcc job per vCPU, and its Python build runs `make -j $(nproc)`; memory use then
 * follows the host's vCPU count rather than its memory, and a host with less memory per vCPU than an nvcc
 * job needs is killed for running out of it.
 *
 * Removes upstream's `ENV NINJA_JOBS=` line, declares the ARG block above just before the first compile
 * step (above that step's own comment lines; the ninja steps already read `NINJA_JOBS`) and points every
 * `make -j $(nproc)` and `make -j<n>` at the bound. Idempotent. Throws when the `NINJA_JOBS` line or a
 * compile step is missing, when the bound comes after a compile step, and when a compile step is left
 * unbounded or overrides the bound, so a changed upstream Dockerfile fails the synth.
 */
export function boundCompileJobs(dockerfile: string): string {
    let bounded = dockerfile;
    if (!bounded.includes(`ARG ${BUILD_JOBS_ARG}=`)) {
        if (!NINJA_JOBS_ENV.test(bounded)) {
            throw new Error(
                "could not locate the 'ENV NINJA_JOBS=' line in the upstream Dockerfile to bound the image " +
                    "build's compile jobs. Without the bound, each CUDA extension build starts one job per vCPU " +
                    "of the build host and can run out of memory."
            );
        }
        const lines = bounded.replace(NINJA_JOBS_ENV, "").split("\n");
        let at = firstCompileStepLine(lines);
        if (at === -1) {
            throw new Error(
                "could not locate the first compile step (a RUN that runs make, ninja, cmake, a compiler, pip " +
                    "or python) in the upstream Dockerfile to declare the bound on the image build's compile jobs " +
                    "before it."
            );
        }
        while (at > 0 && /^\s*#/.test(lines[at - 1])) {
            at--;
        }
        lines.splice(at, 0, BUILD_JOBS_BLOCK, "");
        bounded = lines.join("\n");
    }
    bounded = bounded.replace(
        /(&&|\bRUN)(\s*)make(\s+)-j\s*(?:\$\(nproc\)|\d+)/g,
        (_whole, before: string, gap: string, space: string) =>
            `${before}${gap}make${space}-j\${${BUILD_JOBS_ARG}}`
    );

    const problems: string[] = [];
    const lines = bounded.split(/\r?\n/);
    const block = lines.findIndex((line) => line.startsWith(`ARG ${BUILD_JOBS_ARG}=`));
    const firstCompile = firstCompileStepLine(lines);
    if (firstCompile !== -1 && firstCompile < block) {
        problems.push(`the bound is declared after a compile step (line ${firstCompile + 1})`);
    }
    const logical = lines
        .filter((line) => !/^\s*#/.test(line))
        .join("\n")
        .replace(/\\[ \t]*\n/g, " ");
    const buildTools = new RegExp(BUILD_TOOL.source, "g");
    let step: RegExpExecArray | null;
    while ((step = buildTools.exec(logical)) !== null) {
        const [, tool, args] = step;
        const jobs = JOBS_OPTION.exec(args);
        const command = `${tool}${args}`.trim();
        if (!jobs) {
            // A plain make is serial; a plain `cmake --build` takes CMAKE_BUILD_PARALLEL_LEVEL. A plain
            // ninja takes neither and runs one job per vCPU plus two.
            if (tool === "ninja") {
                problems.push(`'${command}' runs without -j`);
            }
        } else if (!jobs[1] || !BOUND_JOBS.test(jobs[1])) {
            problems.push(`'${command}' is not bounded by ${BUILD_JOBS_ARG}`);
        }
    }
    lines.forEach((line, index) => {
        if (/^\s*#/.test(line)) {
            return;
        }
        if (/\bnproc\b/.test(line)) {
            problems.push(`line ${index + 1} sizes a step by nproc`);
        }
        const assignment = /\b(MAX_JOBS|CMAKE_BUILD_PARALLEL_LEVEL|NINJA_JOBS)=/.exec(line);
        if (assignment && !line.startsWith(`ARG ${assignment[1]}=\${${BUILD_JOBS_ARG}}`)) {
            problems.push(`line ${index + 1} sets ${assignment[1]} itself`);
        }
    });
    if (problems.length > 0) {
        throw new Error(
            `the upstream Dockerfile has compile steps outside the ${BUILD_JOBS_ARG} bound (${problems.join(
                "; "
            )}). Point them at the bound in the sync, or the build can run out of memory on a smaller host.`
        );
    }
    return bounded;
}
