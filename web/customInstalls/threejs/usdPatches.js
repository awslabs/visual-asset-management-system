/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Build-time patch of a three.js USD source file (three is MIT-licensed). The patch fails the
 * build when its anchor is missing or when three already has the behaviour, so a three upgrade can
 * neither drop the patch silently nor keep it when it is no longer needed. The pinned version below
 * must be bumped on purpose, after the patch is re-read against the new source.
 *
 * - USDCParser.js, #2901: `_readInlinedValue` has no case for inlined Vec2d, Vec3d and Vec4d, so a
 *   small inlined double3 such as `xformOp:translate = (0, 0, 5)` came back as a packed number and the
 *   loader failed with "Cannot read properties of undefined (reading 'isVector3')". The USD crate
 *   format stores these inline as signed 8-bit integers per component, exactly as for Vec2f/3f/4f.
 */

const PATCHED_THREE_VERSION = "0.187.0";

const INLINED_VECTOR_CASES = [
    { vec: "Vec2", re: /case TypeEnum\.Vec2f:(\s*)case TypeEnum\.Vec2i:/ },
    { vec: "Vec3", re: /case TypeEnum\.Vec3f:(\s*)case TypeEnum\.Vec3i:/ },
    { vec: "Vec4", re: /case TypeEnum\.Vec4f:(\s*)case TypeEnum\.Vec4i:/ },
];

function fail(file, message) {
    throw new Error(
        `three.js patch for ${file} cannot be applied: ${message}. ` +
            "Re-read web/customInstalls/threejs/usdPatches.js against the new three source; remove " +
            "the patch when three fixes the gap, or update it, then change PATCHED_THREE_VERSION."
    );
}

function patchUsdcParser(source) {
    const start = source.indexOf("_readInlinedValue( valueRep ) {");
    const end = source.indexOf("_readTimeSamples( valueRep ) {");
    if (start < 0 || end < start) {
        fail("USDCParser.js", "_readInlinedValue was not found");
    }
    let body = source.slice(start, end);
    for (const { vec, re } of INLINED_VECTOR_CASES) {
        if (body.includes(`TypeEnum.${vec}d`)) {
            fail("USDCParser.js", `_readInlinedValue already handles ${vec}d (fixed upstream?)`);
        }
        const matches = body.match(new RegExp(re.source, "g")) || [];
        if (matches.length !== 1) {
            fail("USDCParser.js", `the ${vec}f/${vec}i case was found ${matches.length} times`);
        }
        body = body.replace(
            re,
            (all, gap) =>
                `case TypeEnum.${vec}f:${gap}case TypeEnum.${vec}d:${gap}case TypeEnum.${vec}i:`
        );
    }
    return source.slice(0, start) + body + source.slice(end);
}

/** Returns the patched source for a three USD file, or the source unchanged for any other file. */
function applyUsdPatches(resourcePath, source, threeVersion) {
    const file = resourcePath.replace(/\\/g, "/");
    const isParser = file.endsWith("/three/examples/jsm/loaders/usd/USDCParser.js");
    if (!isParser) return source;
    if (threeVersion !== PATCHED_THREE_VERSION) {
        fail(
            file,
            `three is ${threeVersion} but the patch was written for ${PATCHED_THREE_VERSION}`
        );
    }
    return patchUsdcParser(source);
}

module.exports = { applyUsdPatches, PATCHED_THREE_VERSION };
