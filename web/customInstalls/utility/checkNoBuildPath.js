/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

// A viewer bundle must not hold a file URL that names a path on the machine that built it (#1165).
// webpack replaces `import.meta.url` with the file URL of the source module at build time, which put the
// build machine's user name and home directory in the PlayCanvas bundle. A bare "file:///" (a string an
// engine builds URLs from) is not a path and is allowed; "file:///" followed by a path is not. The
// Monaco editor in the robotics viewer builds "file:///node_modules/@types/..." paths for its virtual
// file system: a path that starts at the root "node_modules" folder names no build machine and is
// allowed. A home, user or build directory (or a drive letter) after "file:///" is a build path.
//
// Usage: node customInstalls/utility/checkNoBuildPath.js <directory> [<directory> ...]
// It exits 1 and lists each file and the first offending URL. A viewer's installer calls
// assertNoBuildPath on its output directory; running it on public/viewers checks every viewer.

const fs = require("fs");
const path = require("path");

const BUILD_PATH_URL = /file:\/\/\/[A-Za-z0-9_.~%$@+-][^"'`)\s]*/g;
const VIRTUAL_NODE_MODULES_URL = /^file:\/\/\/node_modules\//;
const SCANNED_EXTENSIONS = new Set([
    ".js",
    ".mjs",
    ".cjs",
    ".css",
    ".html",
    ".json",
    ".wasm",
    ".map",
]);

function* walk(directory) {
    for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
        const full = path.join(directory, entry.name);
        if (entry.isDirectory()) {
            yield* walk(full);
        } else if (SCANNED_EXTENSIONS.has(path.extname(entry.name).toLowerCase())) {
            yield full;
        }
    }
}

/** The files under `directory` that hold a file URL naming a path, as `{ file, url }` (url cut to 120). */
function findBuildPaths(directory) {
    const found = [];
    if (!fs.existsSync(directory)) return found;
    for (const file of walk(directory)) {
        const text = fs.readFileSync(file, "latin1");
        for (const match of text.matchAll(BUILD_PATH_URL)) {
            if (VIRTUAL_NODE_MODULES_URL.test(match[0])) continue;
            found.push({ file, url: match[0].slice(0, 120) });
            break;
        }
    }
    return found;
}

/** Throws when a file under `directory` holds a build path; `label` names the viewer in the message. */
function assertNoBuildPath(directory, label) {
    const found = findBuildPaths(directory);
    if (found.length > 0) {
        const lines = found.map((hit) => `  ${hit.file}: ${hit.url}`).join("\n");
        throw new Error(`${label}: the built files name a path on the build machine:\n${lines}`);
    }
}

module.exports = { findBuildPaths, assertNoBuildPath, BUILD_PATH_URL };

if (require.main === module) {
    const directories = process.argv.slice(2);
    if (directories.length === 0) {
        console.error("usage: node checkNoBuildPath.js <directory> [<directory> ...]");
        process.exit(2);
    }
    let failed = false;
    for (const directory of directories) {
        try {
            assertNoBuildPath(directory, directory);
            console.log(`${directory}: no build path found`);
        } catch (err) {
            console.error(err.message);
            failed = true;
        }
    }
    process.exit(failed ? 1 : 0);
}
