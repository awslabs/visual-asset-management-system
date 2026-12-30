/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as path from "path";
import * as cxapi from "aws-cdk-lib/cx-api";

/**
 * The metadata `cdk synth` and `cdk deploy` write into every template and `app.synth()` does not: each
 * resource's construct path, the asset path of each Lambda and image, and the CDK version-reporting
 * resource. Synthesized with these on, a template is the size of the one a deployment uploads.
 */
export const DEPLOYED_METADATA_CONTEXT = {
    [cxapi.PATH_METADATA_ENABLE_CONTEXT]: true,
    [cxapi.ASSET_RESOURCE_METADATA_ENABLED_CONTEXT]: true,
    [cxapi.ANALYTICS_REPORTING_ENABLED_CONTEXT]: true,
};

/**
 * `aws:asset:path` as a deployment writes it. The test app skips asset staging (`newTestApp`), so CDK
 * records each asset's absolute source path, whose length depends on where the repository is checked
 * out. `cdk deploy` stages the asset and records `asset.<64-hex hash>` plus the source's extension
 * (`path.extname`, as CDK's staging names it), so the stand-in below has that length wherever the
 * checkout is.
 */
const STAGED_ASSET_HASH = "0".repeat(64);

/** A `JSON.stringify` replacer that writes each asset path as its staged name. */
export const asDeployedAssetPath = (key: string, value: unknown): unknown =>
    key === "aws:asset:path" && typeof value === "string" && path.isAbsolute(value)
        ? `asset.${STAGED_ASSET_HASH}${path.extname(value)}`
        : value;

/**
 * Serialized size of one emitted template, in bytes.
 *
 * CDK writes `*.template.json` minified, so `JSON.stringify` of the parsed template is byte-for-byte
 * the object CloudFormation reads from Amazon S3, provided the synth wrote the metadata a deployment
 * writes (`DEPLOYED_METADATA_CONTEXT`) and each asset path is the staged name (`asDeployedAssetPath`).
 */
export const deployedTemplateBytes = (template: unknown): number =>
    Buffer.byteLength(JSON.stringify(template, asDeployedAssetPath), "utf8");
