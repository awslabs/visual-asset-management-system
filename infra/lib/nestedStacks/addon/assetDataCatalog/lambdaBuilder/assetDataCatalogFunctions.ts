/*
 * Asset Data Catalog add-on: backend Lambda function builders (two API services, two queue consumers
 * and the reconcile sweep).
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as path from "path";
import { Duration } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { Construct } from "constructs";
import * as Config from "../../../../../config/config";
import {
    API_GATEWAY_DEFAULT_TIMEOUT_SECONDS,
    LAMBDA_PYTHON_RUNTIME,
} from "../../../../../config/config";
import {
    globalLambdaEnvironmentsAndPermissions,
    kmsKeyLambdaPermissionAddToResourcePolicy,
    setupSecurityAndLoggingEnvironmentAndPermissions,
    suppressCdkNagErrorsByGrantReadWrite,
    suppressCdkNagLambda,
} from "../../../../helper/security";
import { storageResources } from "../../../storage/storageBuilder-nestedStack";
import { dataCatalogRecursiveLoop } from "./catalogLauncherFunctions";

/** What every builder takes. `environment` is merged over the configuration environment. */
export interface AssetDataCatalogFunctionProps {
    config: Config.Config;
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    vpc?: ec2.IVpc;
    subnets?: ec2.ISubnet[];
    /** The four `ASSET_DATA_CATALOG_*` names and any function-specific variable. */
    environment: Record<string, string>;
}

/** `catalog.useFargateExtractor` -> `CATALOG_USE_FARGATE_EXTRACTOR`. */
function upperSnake(keyPath: string): string {
    return keyPath
        .split(".")
        .map((segment) => segment.replace(/([a-z0-9])([A-Z])/g, "$1_$2").toUpperCase())
        .join("_");
}

/**
 * One `DATA_CATALOG_{UPPER_SNAKE(path)}` entry per configuration key of the add-on except `enabled`
 * (13 entries). Booleans are `"true"` or `"false"`.
 */
export function dataCatalogConfigEnvironment(config: Config.Config): Record<string, string> {
    const block = config.app.addons.useAssetDataCatalog as unknown as Record<string, unknown>;
    const environment: Record<string, string> = {};
    for (const group of Object.keys(block)) {
        const value = block[group];
        if (group === "enabled" || typeof value !== "object" || value === null) continue;
        for (const [key, leaf] of Object.entries(value as Record<string, unknown>)) {
            environment[`DATA_CATALOG_${upperSnake(`${group}.${key}`)}`] = String(leaf);
        }
    }
    return environment;
}

type FunctionKind = "api" | "worker";

interface BackendFunctionSpec {
    name: string;
    kind: FunctionKind;
    recursiveLoop?: lambda.RecursiveLoop;
}

function buildBackendFunction(
    scope: Construct,
    spec: BackendFunctionSpec,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    const { name, kind, recursiveLoop } = spec;
    const { config } = props;
    const inVpc =
        config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas && !!props.vpc;
    const fn = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../../../../backend/backend`)),
        handler: `handlers.addon.assetDataCatalog.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [props.lambdaCommonBaseLayer],
        timeout:
            kind === "api"
                ? Duration.seconds(API_GATEWAY_DEFAULT_TIMEOUT_SECONDS)
                : Duration.seconds(900),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? props.vpc : undefined,
        vpcSubnets: inVpc && props.subnets ? { subnets: props.subnets } : undefined,
        recursiveLoop,
        environment: { ...dataCatalogConfigEnvironment(config), ...props.environment },
    });
    kmsKeyLambdaPermissionAddToResourcePolicy(fn, props.storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fn, props.storageResources);
    globalLambdaEnvironmentsAndPermissions(fn, config);
    // Covers the AWSLambdaVPCAccessExecutionRole managed policy the VPC ENI aspect adds.
    suppressCdkNagLambda(fn);
    // Names the table `index/*`, `grantInvoke` and bucket-object `/*` shapes the data plane grants emit.
    suppressCdkNagErrorsByGrantReadWrite(scope);
    return fn;
}

/** Backs A1, A2, A3 and A5. API default timeout. */
export function buildAssetDataCatalogServiceFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(scope, { name: "assetDataCatalogService", kind: "api" }, props);
}

/** Backs A4, A6 to A9 and the five-minute query reaper. API default timeout. */
export function buildDataCatalogQueryServiceFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(scope, { name: "dataCatalogQueryService", kind: "api" }, props);
}

/**
 * Consumes the file topic's queue. Recursive-loop detection stays on: a catalog write that reaches it
 * again carries the catalog stamp and is dropped, so a chain ends within three to four hops.
 */
export function buildAssetDataCatalogFileSyncFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(scope, { name: "assetDataCatalogFileSync", kind: "worker" }, props);
}

/** Consumes the asset topic's queue. Recursive-loop detection stays on; its alarm reports any drop. */
export function buildAssetDataCatalogAssetSyncFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(
        scope,
        { name: "assetDataCatalogAssetSync", kind: "worker" },
        props
    );
}

/**
 * The reconcile sweep, started by a schedule or an operator. The sweep invokes itself asynchronously to
 * continue a long pass, as the vector reindexer does (`vectorSelfContinuationRecursiveLoop`), and bounds
 * that chain itself; the detection exists in `aws` and `aws-eusc` only.
 */
export function buildAssetDataCatalogReconcileSweepFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(
        scope,
        {
            name: "assetDataCatalogReconcileSweep",
            kind: "worker",
            recursiveLoop: dataCatalogRecursiveLoop(props.config),
        },
        props
    );
}
