/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Syncs the pinned upstream point cloud detection sources into the pipeline's container directory.
 *
 * The sync copies a fixed allow-list of upstream paths, not the whole tree: upstream also holds a web
 * frontend, infrastructure code, documentation and cluster material the image never reads, and the
 * CodeBuild source asset uploads the entire container directory. Paths that belong to this
 * repository (the VAMS entry-point package, its tests, the buildspec and the ignore file) are never
 * written by the sync, and the sync refuses a plan that would write one.
 *
 * The upstream revision is a 40-character commit hash. The clone is fetched by that hash and the
 * checked-out `HEAD` is compared with it before any file is copied, so a tag or branch that moved,
 * or a partial fetch, cannot put unexpected sources in the image.
 */

import { execFileSync } from "child_process";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { assertRecordedPinPosture } from "../../../3dRecon/splatToolbox/constructs/dockerfilePinAudit";

/** Upstream project that holds the detector sources the image builds. */
export const POINT_CLOUD_DETECT_REPO_URL =
    "https://github.com/aws-samples/sample-point-cloud-object-detection-on-aws.git";

/** Upstream revision the image is built from. */
// pragma: allowlist nextline secret
export const POINT_CLOUD_DETECT_COMMIT_HASH = "7bb113336d5d25931524100ef669dade11f99f53";

/** Marker file recording which upstream commit the container directory was synced from. */
export const SYNCED_COMMIT_FILE = ".synced-commit";

/** The Dockerfile the image builds, relative to the container directory. */
export const UPSTREAM_DOCKERFILE = "Dockerfile.gpu";

/**
 * Upstream paths the sync copies. A trailing `/` names a directory whose whole tree is copied.
 * Everything else is one file.
 */
export const UPSTREAM_SYNC_ALLOW_LIST: readonly string[] = [
    "Dockerfile.gpu",
    ".dockerignore",
    "pyproject.toml",
    "uv.lock",
    "README.md",
    "LICENSE",
    "NOTICE",
    "THIRD-PARTY-LICENSES",
    "scripts/patch_mmengine_metadata.py",
    "scripts/patch_mmdet3d_lyft.py",
    "src/pointcloud_detect/",
];

/**
 * Paths of the container directory that belong to this repository. The sync never writes below
 * any of them.
 */
export const VAMS_OWNED_CONTAINER_PATHS: readonly string[] = [
    "src/vams_pointcloud_labeling",
    "tests",
    "buildspec.yml",
    ".gitignore",
];

/**
 * Dockerfile sources the pin audit records as unpinned. Empty: the audit looks at base images, git
 * fetches and downloads, and the upstream Dockerfile pins its one git dependency by commit and
 * checks it, and its one download carries a checksum. The audit does not look at pip installs.
 * The Dockerfile installs torch, the OpenMMLab packages and a few others by version without
 * hashes, and their transitive packages resolve at image build time (the upstream header says so),
 * so two builds of one commit can differ in those packages.
 */
export const RECORDED_UNPINNED_SOURCES_POINT_CLOUD_LABELING: readonly string[] = [];

const COMMIT_HASH_PATTERN = /^[0-9a-f]{40}$/;

/** Runs `git` with the given arguments and returns its standard output. */
export type GitRunner = (args: string[]) => string;

export interface UpstreamSyncOptions {
    /** `https://` URL or absolute path of the upstream repository. */
    repoUrl: string;
    /** 40-character lowercase hexadecimal commit hash. */
    commit: string;
    /** The container directory the sources are written into. */
    targetDir: string;
    /** Replaces the `git` call. Only a test supplies one. */
    runGit?: GitRunner;
}

const defaultGitRunner: GitRunner = (args) =>
    // execFileSync with an argument array: no shell, so the URL and commit reach git verbatim.
    // nosemgrep: detect-child-process
    execFileSync("git", args, { encoding: "utf8", stdio: ["ignore", "pipe", "inherit"] });

/** Throws unless `commit` is a full commit hash, so a tag or branch name is never fetched. */
export function assertCommitHash(commit: string): void {
    if (!COMMIT_HASH_PATTERN.test(commit)) {
        throw new Error(
            `upstream revision must be a 40-character lowercase commit hash, got '${commit}'`
        );
    }
}

/** Throws unless `repoUrl` is an `https://` URL or an absolute path. */
export function assertRepoUrl(repoUrl: string): void {
    const isHttps = /^https:\/\/[A-Za-z0-9._~\-/]+$/.test(repoUrl);
    const isAbsolutePath = path.isAbsolute(repoUrl) && !repoUrl.includes("\0");
    if (!isHttps && !isAbsolutePath) {
        throw new Error(`upstream repository must be an https URL or an absolute path: ${repoUrl}`);
    }
}

function isInside(parent: string, child: string): boolean {
    const relative = path.relative(parent, child);
    return relative !== "" && !relative.startsWith("..") && !path.isAbsolute(relative);
}

/**
 * Throws when `relativePath` (an allow-list entry) would write below a path this repository owns, or
 * leaves the container directory.
 */
export function assertNotVamsOwned(targetDir: string, relativePath: string): void {
    const destination = path.resolve(targetDir, relativePath);
    if (!isInside(path.resolve(targetDir), destination)) {
        throw new Error(`sync path '${relativePath}' leaves the container directory`);
    }
    for (const owned of VAMS_OWNED_CONTAINER_PATHS) {
        const ownedPath = path.resolve(targetDir, owned);
        if (destination === ownedPath || isInside(ownedPath, destination)) {
            throw new Error(`sync path '${relativePath}' is in the VAMS-owned path '${owned}'`);
        }
    }
}

function copyTree(source: string, destination: string): void {
    const stat = fs.lstatSync(source);
    if (stat.isSymbolicLink()) {
        throw new Error(`upstream path is a symbolic link, refusing to copy: ${source}`);
    }
    if (stat.isDirectory()) {
        fs.mkdirSync(destination, { recursive: true });
        for (const entry of fs.readdirSync(source)) {
            // The segment is a directory entry of the verified clone, not external input.
            // nosemgrep: javascript.lang.security.audit.path-traversal.path-join-resolve-traversal.path-join-resolve-traversal
            copyTree(path.join(source, entry), path.join(destination, entry));
        }
        return;
    }
    fs.copyFileSync(source, destination);
}

/**
 * Fetches `options.commit` from `options.repoUrl`, verifies it, copies the allow-list into
 * `options.targetDir`, audits the Dockerfile's pins, and writes the `.synced-commit` marker.
 *
 * Nothing is written to `targetDir` until the fetched commit is verified. The clone is removed on
 * every exit.
 */
export function syncUpstreamSources(options: UpstreamSyncOptions): void {
    assertCommitHash(options.commit);
    assertRepoUrl(options.repoUrl);
    for (const entry of UPSTREAM_SYNC_ALLOW_LIST) {
        assertNotVamsOwned(options.targetDir, entry.replace(/\/$/, ""));
    }
    const git = options.runGit ?? defaultGitRunner;

    let cloneDir: string | undefined;
    try {
        // A unique directory per call: a fixed path has to be deleted first, which fails on Windows
        // when anything holds a file under it, and two concurrent synths would share it.
        cloneDir = fs.mkdtempSync(path.join(os.tmpdir(), "point-cloud-labeling-"));
        git(["init", "-q", cloneDir]);
        git(["-C", cloneDir, "fetch", "-q", "--depth", "1", options.repoUrl, options.commit]);
        git(["-C", cloneDir, "checkout", "-q", "--detach", "FETCH_HEAD"]);

        const checkedOut = git(["-C", cloneDir, "rev-parse", "HEAD"]).trim();
        if (checkedOut !== options.commit) {
            throw new Error(
                `checked-out commit ${checkedOut} does not match the requested ${options.commit}`
            );
        }

        for (const entry of UPSTREAM_SYNC_ALLOW_LIST) {
            const source = path.resolve(cloneDir, entry);
            if (!isInside(path.resolve(cloneDir), source) || !fs.existsSync(source)) {
                throw new Error(`upstream path '${entry}' is missing at ${options.commit}`);
            }
        }

        fs.mkdirSync(options.targetDir, { recursive: true });
        for (const entry of UPSTREAM_SYNC_ALLOW_LIST) {
            const relative = entry.replace(/\/$/, "");
            const source = path.resolve(cloneDir, relative);
            const destination = path.resolve(options.targetDir, relative);
            if (entry.endsWith("/")) {
                // The detector package is entirely upstream's: replace it so a file removed
                // upstream does not outlive a pin change.
                fs.rmSync(destination, { recursive: true, force: true });
            } else {
                fs.mkdirSync(path.dirname(destination), { recursive: true });
            }
            copyTree(source, destination);
        }

        // The Dockerfile is rewritten from upstream on every synth, so the third-party sources it
        // resolves at image-build time are invisible to review. Compare them with the recorded set
        // here, where the deployment that would build the image is the one that reports a change.
        assertRecordedPinPosture(
            fs.readFileSync(path.join(options.targetDir, UPSTREAM_DOCKERFILE), "utf8"),
            RECORDED_UNPINNED_SOURCES_POINT_CLOUD_LABELING,
            "Point Cloud Labeling"
        );

        fs.writeFileSync(
            path.join(options.targetDir, SYNCED_COMMIT_FILE),
            `${options.commit}\n`,
            "utf8"
        );
        // A second copy under src/, which the image copies whole, so a run can report its commit.
        fs.mkdirSync(path.join(options.targetDir, "src"), { recursive: true });
        fs.writeFileSync(
            path.join(options.targetDir, "src", SYNCED_COMMIT_FILE),
            `${options.commit}\n`,
            "utf8"
        );
    } catch (error) {
        // Fail the synth rather than build from whatever is on disk: a stale container directory
        // would give an image that does not match the pinned commit, with no sign the sync never ran.
        throw new Error(
            `Point Cloud Labeling container source sync failed for commit ${options.commit}. ` +
                `Clone directory: ${cloneDir ?? "(not created)"}. Cause: ${error}`
        );
    } finally {
        if (cloneDir) {
            try {
                fs.rmSync(cloneDir, { recursive: true, force: true });
            } catch {
                /* the clone is in the OS temp directory; leaving it is harmless */
            }
        }
    }
}

/** The container directory: upstream's synced sources plus the VAMS entry-point package. */
export const POINT_CLOUD_LABELING_CONTAINER_DIR = path.resolve(
    __dirname,
    "..",
    "..",
    "..",
    "..",
    "..",
    "..",
    "..",
    "backendPipelines",
    "analysis",
    "pointCloudLabeling",
    "container"
);

let syncedCommit: string | undefined;

/**
 * Syncs once per synth for a given commit. The CodeBuild construct and the pipeline construct both
 * need the sources in place before their source asset is hashed, in either construction order.
 */
export function syncPointCloudLabelingContainerSources(
    targetDir: string = POINT_CLOUD_LABELING_CONTAINER_DIR
): void {
    if (syncedCommit === POINT_CLOUD_DETECT_COMMIT_HASH) {
        return;
    }
    syncUpstreamSources({
        repoUrl: POINT_CLOUD_DETECT_REPO_URL,
        commit: POINT_CLOUD_DETECT_COMMIT_HASH,
        targetDir,
    });
    syncedCommit = POINT_CLOUD_DETECT_COMMIT_HASH;
}

/** Marks the pinned commit as synced for the rest of the process. Only a test calls it. */
export function markPointCloudLabelingSourcesSynced(): void {
    syncedCommit = POINT_CLOUD_DETECT_COMMIT_HASH;
}
