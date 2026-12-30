/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

// Webpack loader that applies the build-time patch of usdPatches.js to three's USD parser.
const fs = require("fs");
const path = require("path");
const { applyUsdPatches } = require("./usdPatches");

module.exports = function usdPatchLoader(source) {
    const marker = `${path.sep}three${path.sep}examples${path.sep}`;
    const at = this.resourcePath.lastIndexOf(marker);
    const root = this.resourcePath.slice(0, at + `${path.sep}three`.length);
    const version = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")).version;
    return applyUsdPatches(this.resourcePath, source, version);
};
