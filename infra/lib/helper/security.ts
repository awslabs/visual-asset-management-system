/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as iam from "aws-cdk-lib/aws-iam";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as crypto from "crypto";
import { CATALOG_FOLDER_NAME } from "../../common/addonSystemFolders";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import * as Config from "../../config/config";
import { Construct, IConstruct } from "constructs";
import { Service, IAMArn } from "../helper/service-helper";
import { NagPackSuppression, NagSuppressions } from "cdk-nag";
import { CfnResource, Stack, Tags, Token } from "aws-cdk-lib";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";
import * as s3AssetBuckets from "./s3AssetBuckets";
import { readFileSync, rmSync } from "fs";
import { join } from "path";
import { INDEX_HTML_INLINE_SCRIPT_HASHES } from "./cspInlineScriptHashes";
import { addonCspSources } from "../nestedStacks/addon/addonCsp";
import { addonTagsOfGrantMode } from "../../common/addonRuntimeBucketAccess";

/**
 * Interface for additional CSP configuration
 */
interface CSPAdditionalConfig {
    connectSrc?: string[];
    scriptSrc?: string[];
    workerSrc?: string[];
    imgSrc?: string[];
    mediaSrc?: string[];
    fontSrc?: string[];
    styleSrc?: string[];
    frameSrc?: string[];
}

/**
 * `'unsafe-inline'` spellings refused in a `script-src` addition. Inline scripts are allowed
 * by SHA-256 hash, and a source list carrying a hash source never allows all inline script —
 * browsers ignore the keyword in that list — so the keyword grants nothing while making the
 * emitted policy read as though it did. Sources that widen `script-src` without touching the
 * hash sources are merged as given, including script origins and `'unsafe-eval'`, which
 * `app.webUi.allowUnsafeEvalFeatures` also controls.
 */
const SCRIPT_SRC_UNSAFE_INLINE_TOKENS = ["'unsafe-inline'", "unsafe-inline"];

/**
 * Returns the `'unsafe-inline'` token in a `script-src` addition, or undefined when it carries
 * none. An entry may hold a whole space-separated source list, each token of which the browser
 * parses on its own, so every token is checked; CSP keyword sources are ASCII case-insensitive.
 */
function findUnsafeInlineToken(entry: string): string | undefined {
    return entry
        .trim()
        .split(/\s+/)
        .find((token) => SCRIPT_SRC_UNSAFE_INLINE_TOKENS.includes(token.toLowerCase()));
}

/**
 * Loads additional CSP configuration from JSON file with proper error handling
 * @returns CSPAdditionalConfig object or undefined if file doesn't exist or is invalid
 */
function loadCSPAdditionalConfig(): CSPAdditionalConfig | undefined {
    try {
        const configPath = join(__dirname, "../../config/csp/cspAdditionalConfig.json");
        const fileContent = readFileSync(configPath, { encoding: "utf8", flag: "r" });

        if (!fileContent || fileContent.trim().length === 0) {
            console.log(
                "CSP additional config file is empty, using default CSP configuration only"
            );
            return undefined;
        }

        const config: CSPAdditionalConfig = JSON.parse(fileContent);

        // Validate that the config is an object
        if (typeof config !== "object" || config === null) {
            console.warn(
                "CSP additional config is not a valid object, using default CSP configuration only"
            );
            return undefined;
        }

        // Filter out invalid entries (non-strings) and log warnings
        const validatedConfig: CSPAdditionalConfig = {};

        for (const [key, value] of Object.entries(config)) {
            if (Array.isArray(value)) {
                const validEntries = value.filter((entry) => {
                    if (typeof entry === "string" && entry.trim().length > 0) {
                        const unsafeInline =
                            key === "scriptSrc" ? findUnsafeInlineToken(entry) : undefined;
                        if (unsafeInline) {
                            console.warn(
                                `CSP additional config: ${unsafeInline} in scriptSrc is not accepted, ` +
                                    `skipping entry "${entry}". Inline scripts are allowed by SHA-256 hash, ` +
                                    `and browsers ignore ${unsafeInline} in a source list that carries a hash, ` +
                                    `so the keyword permits nothing. Hash the script instead ` +
                                    `(web/scripts/cspInlineScriptHashes.js).`
                            );
                            return false;
                        }
                        return true;
                    } else {
                        console.warn(
                            `CSP additional config: Invalid entry "${entry}" in ${key}, skipping`
                        );
                        return false;
                    }
                });

                if (validEntries.length > 0) {
                    validatedConfig[key as keyof CSPAdditionalConfig] = validEntries;
                }
            } else if (value !== undefined && value !== null) {
                console.warn(`CSP additional config: ${key} should be an array, skipping`);
            }
        }

        console.log("CSP additional config loaded successfully");
        return validatedConfig;
    } catch (error) {
        if ((error as NodeJS.ErrnoException).code === "ENOENT") {
            console.log(
                "CSP additional config file not found, using default CSP configuration only"
            );
        } else if (error instanceof SyntaxError) {
            console.warn(
                "CSP additional config file contains invalid JSON, using default CSP configuration only:",
                error.message
            );
        } else {
            console.warn(
                "Error loading CSP additional config, using default CSP configuration only:",
                error
            );
        }
        return undefined;
    }
}

/**
 * Merges additional CSP sources with existing sources, avoiding duplicates.
 * Additional sources arrive already screened by loadCSPAdditionalConfig().
 * @param existingSources Current CSP sources array
 * @param additionalSources Additional sources to merge
 * @returns Merged array without duplicates
 */
function mergeCSPSources(existingSources: string[], additionalSources?: string[]): string[] {
    if (!additionalSources || additionalSources.length === 0) {
        return existingSources;
    }

    const merged = [...existingSources];

    for (const source of additionalSources) {
        if (!merged.includes(source)) {
            merged.push(source);
        }
    }

    return merged;
}

/**
 * Module-level set to guard against duplicate SSM lookup stack suppressions.
 * Used by globalLambdaEnvironmentsAndPermissions() to apply the SSM parameter
 * wildcard suppression only once per stack, since many Lambda functions in the
 * same stack share the SSM policy grant.
 *
 * Keyed by the Stack object, not by `node.addr`: the address is derived from the
 * construct path, so a second app in the same process (every Jest file that
 * synthesizes the same template twice) has stacks with the SAME addresses, and an
 * address-keyed set skipped their suppression.
 */
const ssmLookupSuppressedStacks = new WeakSet<Stack>();

/**
 * Module-level set to guard against duplicate audit log group stack suppressions.
 * Used by setupSecurityAndLoggingEnvironmentAndPermissions() to apply the audit
 * log group wildcard suppression only once per stack, since many Lambda functions
 * in the same stack share the audit logging policy grant. Keyed by the Stack object
 * for the reason given on ssmLookupSuppressedStacks.
 */
const auditLogSuppressedStacks = new WeakSet<Stack>();

/**
 * Whether the API Gateway authorizer Lambda can reach Amazon Cognito to perform the
 * MFA-preference check. The check runs only in the authorizer (its result is passed to
 * handler Lambdas through the authorizer context), so only the authorizer's own VPC
 * placement matters.
 *
 * VAMS does not create Cognito VPC interface endpoints, so an authorizer running inside
 * the VPC has no in-VPC path to Amazon Cognito. The check is therefore enabled only when
 * the authorizer runs outside the VPC — that is, when Lambda functions are not placed in
 * the VPC (`useForAllLambdas`). When the authorizer runs in the VPC the check is disabled
 * regardless of partition, and `mfaRequired` on a role has no effect.
 */
export function isCognitoMfaCheckEnabled(config: Config.Config): boolean {
    const authorizerInVpc =
        config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas;
    return config.app.authProvider.useCognito.enabled && !authorizerInVpc;
}

export function globalLambdaEnvironmentsAndPermissions(
    lambdaFunction: lambda.Function,
    config: Config.Config
) {
    // Resource-name resolution: prefix for SSM Parameter Store lookups
    lambdaFunction.addEnvironment("VAMS_RESOURCE_PARAM_PREFIX", config.resourceNamesSSMParamPrefix);
    const resourceParamPathNoSlash = config.resourceNamesSSMParamPrefix.replace(/^\//, "");
    lambdaFunction.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath"],
            resources: [
                IAMArn(resourceParamPathNoSlash).ssm,
                IAMArn(`${resourceParamPathNoSlash}/*`).ssm,
            ],
        })
    );
    // The resource-name chunk parameters (<prefix>Chunks/<i>, resourceNameChunks.ts), a sibling
    // path the statement above does not cover: read with GetParameters only.
    lambdaFunction.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["ssm:GetParameters"],
            resources: [IAMArn(`${resourceParamPathNoSlash}Chunks/*`).ssm],
        })
    );

    // Apply stack-level CDK Nag suppression for the SSM parameter grant. Stack suppressions
    // are evaluated at check time against every finding in the stack, so they cover synthesis-
    // time resources (OverflowPolicy1, OverflowPolicy2, etc.) that do not exist when per-construct
    // suppressions are applied. Only add once per stack (many Lambdas in the same stack share
    // the SSM policy grant).
    const lambdaStack = Stack.of(lambdaFunction);
    if (!ssmLookupSuppressedStacks.has(lambdaStack)) {
        ssmLookupSuppressedStacks.add(lambdaStack);
        NagSuppressions.addStackSuppressions(lambdaStack, [
            {
                id: "AwsSolutions-IAM5",
                reason: "Wildcard is scoped to the deployment-specific SSM resource-name parameter prefix (/{name}-{baseStackName}/resourceNames/*) and its chunk parameters (/{name}-{baseStackName}/resourceNamesChunks/*), which Lambda functions read at cold start to resolve DynamoDB table, S3 bucket, and CloudWatch log group names.",
                appliesTo: [
                    {
                        regex: "/^Resource::arn:.*:ssm:.*:parameter\\/.*\\/resourceNames(\\/\\*|Chunks\\/\\*)?$/g",
                    },
                ],
            },
        ]);
    }

    // Whether read actions (gets, lists, searches) write audit records (app.auditLogging.recordReads).
    // customLogging/auditLogging.py records reads unless the value is "false", so a function
    // without the variable keeps recording them.
    lambdaFunction.addEnvironment(
        "AUDIT_RECORD_READS",
        config.app.auditLogging?.recordReads === false ? "false" : "true"
    );

    // Optional default role granted to authenticated users with no assigned role
    // (used by the Casbin enforcer). Empty string disables the behavior.
    lambdaFunction.addEnvironment(
        "DEFAULT_ROLE_NAME",
        config.app.authProvider.authorizerOptions?.defaultUserRoleName || ""
    );

    // Whether the handler Lambdas run inside the VPC. In the VPC an asset bucket in another Region
    // is reached through an Amazon S3 interface endpoint, which does not serve CopyObject between
    // Regions, so the handlers stream such copies instead (common/s3.py copy_s3_object).
    lambdaFunction.addEnvironment(
        "VAMS_LAMBDAS_IN_VPC",
        config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
            ? "true"
            : "false"
    );

    // The optional REST API custom domain (app.api.apiGatewayRest.customDomain). Through it, a
    // proxy event's `path` keeps the base path its mapping routes to the stage (`/api/database`,
    // where execute-api delivers `/database`). common/auth/apiEvent.py removes that base path for
    // an event whose requestContext.domainName is this host, so handlers and the authorizer see
    // the stage-relative path on every host. The base path is the stage name
    // (rest-api-gateway-construct BasePathMapping). Set only when the domain is enabled, so a
    // deployment without it synthesizes unchanged.
    const customDomainHost = Config.apiCustomDomainHost(config);
    if (customDomainHost) {
        lambdaFunction.addEnvironment("API_CUSTOM_DOMAIN_NAME", customDomainHost);
        lambdaFunction.addEnvironment("API_CUSTOM_DOMAIN_BASE_PATH", Config.API_GATEWAY_STAGE_NAME);
    }
}

/**
 * Sets up common security and logging environment variables and permissions for Lambda functions.
 * This includes authentication and authorization tables required for all Lambda functions to perform
 * global authorization and authentication operations.
 *
 * @param lambdaFunction The Lambda function to configure
 * @param storageResources The storage resources object containing DynamoDB table references
 */
export function setupSecurityAndLoggingEnvironmentAndPermissions(
    lambdaFunction: lambda.Function,
    storageResources: storageResources
): void {
    // Grant read permissions to authentication and authorization tables
    storageResources.dynamo.constraintsStorageTable.grantReadData(lambdaFunction);
    storageResources.dynamo.userRolesStorageTable.grantReadData(lambdaFunction);
    storageResources.dynamo.rolesStorageTable.grantReadData(lambdaFunction);

    grantAuditLogWritePermissions(lambdaFunction, storageResources);
}

/**
 * Lets one API listing Lambda issue and read listing continuation tokens (backend
 * common/pagingToken.py): `PAGING_TOKEN_SECRET_ARN` names the per-deployment secret the storage stack
 * creates, and the role may read that one secret. Decrypting it with the deployment's CMK is covered
 * by `kmsKeyLambdaPermissionAddToResourcePolicy`, which every listing Lambda already has; with no CMK
 * the secret uses the AWS managed key and needs no key grant. Call it only for a Lambda that serves a
 * listing returning NextToken or reading a startingToken.
 */
export function grantPagingTokenSecretRead(
    lambdaFunction: lambda.Function,
    storageResources: storageResources
): void {
    const secretArn = storageResources.encryption.pagingTokenSecret.secretArn;
    lambdaFunction.addEnvironment("PAGING_TOKEN_SECRET_ARN", secretArn);
    lambdaFunction.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["secretsmanager:GetSecretValue"],
            resources: [secretArn],
        })
    );
}

/**
 * The audit log write grant alone: `logs:CreateLogStream` and `logs:PutLogEvents` on the streams of
 * the nine VAMS audit log groups, with the stack-level cdk-nag suppression for the `:*` stream
 * wildcard. For a function that writes audit records but makes no authorization decision, so it
 * needs none of the authorization tables `setupSecurityAndLoggingEnvironmentAndPermissions` grants
 * (the deploy-time compliance schema seed). Use it with `globalLambdaEnvironmentsAndPermissions`,
 * which sets the resource-name prefix the audit writer resolves the log group names from.
 */
export function grantAuditLogWritePermissions(
    lambdaFunction: lambda.Function,
    storageResources: storageResources
): void {
    // Grant CloudWatch Logs permissions for audit logging
    lambdaFunction.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["logs:CreateLogStream", "logs:PutLogEvents"],
            resources: [
                `${storageResources.cloudWatchAuditLogGroups.authentication.logGroupArn}:*`,
                `${storageResources.cloudWatchAuditLogGroups.authorization.logGroupArn}:*`,
                `${storageResources.cloudWatchAuditLogGroups.fileUpload.logGroupArn}:*`,
                `${storageResources.cloudWatchAuditLogGroups.fileDownload.logGroupArn}:*`,
                `${storageResources.cloudWatchAuditLogGroups.fileDownloadStreamed.logGroupArn}:*`,
                `${storageResources.cloudWatchAuditLogGroups.authOther.logGroupArn}:*`,
                `${storageResources.cloudWatchAuditLogGroups.authChanges.logGroupArn}:*`,
                `${storageResources.cloudWatchAuditLogGroups.actions.logGroupArn}:*`,
                `${storageResources.cloudWatchAuditLogGroups.errors.logGroupArn}:*`,
            ],
        })
    );

    // Apply stack-level CDK Nag suppression for the audit log group grant. Stack
    // suppressions are evaluated at check time against every finding in the stack, so
    // they cover synthesis-time resources (OverflowPolicy1, OverflowPolicy2, etc. created
    // when a role's policy document is split) that do not exist when per-construct
    // suppressions are applied. Only add once per stack (many Lambdas in the same stack
    // share the audit logging policy grant).
    const lambdaStack = Stack.of(lambdaFunction);
    if (!auditLogSuppressedStacks.has(lambdaStack)) {
        auditLogSuppressedStacks.add(lambdaStack);
        NagSuppressions.addStackSuppressions(lambdaStack, [
            {
                id: "AwsSolutions-IAM5",
                reason: "Wildcard is scoped to log streams (:*) within the nine deployment-specific VAMS audit CloudWatch log groups that every Lambda function writes audit events to.",
                appliesTo: [
                    {
                        regex: "/^Resource::<.*AuditLogGroup.*\\.Arn>:\\*$/g",
                    },
                ],
            },
        ]);
    }
}

/**
 * The audit write grant on the actions log group alone: `logs:CreateLogStream` and
 * `logs:PutLogEvents` on its streams. For a deploy-time function whose only audit records are
 * system actions (the asset buckets table populator), which needs none of the other eight groups.
 * The function sets `AUDIT_LOG_ACTIONS` to the group's name itself. The `:*` stream wildcard is
 * suppressed on the function's role, so the suppression holds in any stack the function is built in.
 */
export function grantAuditActionsLogWritePermissions(
    lambdaFunction: lambda.Function,
    actionsLogGroup: logs.ILogGroup
): void {
    lambdaFunction.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["logs:CreateLogStream", "logs:PutLogEvents"],
            resources: [`${actionsLogGroup.logGroupArn}:*`],
        })
    );
    if (lambdaFunction.role) {
        NagSuppressions.addResourceSuppressions(
            lambdaFunction.role,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Wildcard is scoped to the log streams (:*) of the one deployment-specific VAMS audit actions log group, to which this function writes its system audit records (one stream per day).",
                    appliesTo: [{ regex: "/^Resource::<.*AuditLogGroup.*\\.Arn>:\\*$/g" }],
                },
            ],
            true
        );
    }
}

export function requireTLSAndAdditionalPolicyAddToResourcePolicy(
    bucket: s3.IBucket,
    config: Config.Config
) {
    bucket.addToResourcePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.DENY,
            principals: [new iam.AnyPrincipal()],
            actions: ["s3:*"],
            resources: [`${bucket.bucketArn}/*`, bucket.bucketArn],
            conditions: {
                Bool: { "aws:SecureTransport": "false" },
            },
        })
    );

    if (config.s3AdditionalBucketPolicyJSON && config.s3AdditionalBucketPolicyJSON != undefined) {
        //Update policy statement for the current bucket resources
        const policyStatementJSON = config.s3AdditionalBucketPolicyJSON;
        policyStatementJSON.Resource = [`${bucket.bucketArn}/*`, bucket.bucketArn];

        //console.log(policyStatementJSON)
        //console.log(iam.PolicyStatement.fromJson(policyStatementJSON).toJSON())

        bucket.addToResourcePolicy(iam.PolicyStatement.fromJson(policyStatementJSON));
    }
}

/**
 * Adds a bucket policy Deny statement restricting where S3 presigned URLs for the
 * bucket may be used from (allowed IP CIDR ranges and/or VPC endpoint IDs). The
 * statement is scoped to query-string-authenticated requests (s3:authType =
 * REST-QUERY-STRING), so SDK header-authenticated calls from Lambda functions and
 * pipeline containers are never affected. No-op when no restrictions are configured.
 * Only applies to VAMS-owned buckets; imported buckets do not receive resource
 * policies from VAMS (the bucket owner applies an equivalent policy — see the
 * external S3 setup documentation).
 */
export function addPresignedUrlNetworkRestrictionsToBucketPolicy(
    bucket: s3.IBucket,
    restrictions: Config.ConfigPresignedUrlNetworkRestrictions | undefined
): void {
    const allowedIpRanges = restrictions?.allowedIpRanges || [];
    const allowedVpceIds = restrictions?.allowedVpceIds || [];
    if (allowedIpRanges.length == 0 && allowedVpceIds.length == 0) {
        return;
    }

    // Conditions AND together: the Deny fires only for a presigned request outside
    // every allowed CIDR AND not through an allowed VPC endpoint (interface or
    // gateway), exempting AWS-service forwarded calls. IP and VPCE conditions are
    // included only when configured so an unconfigured dimension does not deny its
    // entire request class.
    const conditions: { [operator: string]: { [key: string]: string | string[] } } = {
        StringEquals: { "s3:authType": "REST-QUERY-STRING" },
        BoolIfExists: { "aws:ViaAWSService": "false" },
    };
    if (allowedIpRanges.length > 0) {
        conditions["NotIpAddressIfExists"] = { "aws:SourceIp": allowedIpRanges };
    }
    if (allowedVpceIds.length > 0) {
        conditions["StringNotEqualsIfExists"] = { "aws:SourceVpce": allowedVpceIds };
    }

    bucket.addToResourcePolicy(
        new iam.PolicyStatement({
            sid: "DenyPresignedUrlOutsideAllowedNetworks",
            effect: iam.Effect.DENY,
            principals: [new iam.AnyPrincipal()],
            actions: ["s3:*"],
            resources: [`${bucket.bucketArn}/*`],
            conditions: conditions,
        })
    );
}

export function kmsKeyLambdaPermissionAddToResourcePolicy(
    lambdaFunction: lambda.IFunction,
    kmsKey?: kms.IKey
) {
    if (kmsKey) {
        lambdaFunction.addToRolePolicy(kmsKeyPolicyStatementGenerator(kmsKey));
    }
}

export function kmsKeyPolicyStatementGenerator(kmsKey?: kms.IKey): iam.PolicyStatement {
    if (!kmsKey) {
        throw new Error("Cannot generate policy statement for KMS key if no KMS key provided.");
    }

    return new iam.PolicyStatement({
        actions: [
            "kms:Decrypt",
            "kms:DescribeKey",
            "kms:Encrypt",
            "kms:GenerateDataKey*",
            "kms:ReEncrypt*",
            "kms:ListKeys",
            "kms:CreateGrant",
            "kms:ListAliases",
        ],
        effect: iam.Effect.ALLOW,
        resources: [kmsKey.keyArn],
    });
}

export function kmsKeyPolicyStatementPrincipalGenerator(
    config: Config.Config,
    kmsKey?: kms.IKey
): iam.PolicyStatement {
    if (!kmsKey) {
        throw new Error("Cannot generate policy statement for KMS key if no KMS key provided.");
    }

    const policyStatement = new iam.PolicyStatement({
        actions: [
            "kms:GenerateDataKey*",
            "kms:Decrypt",
            "kms:ReEncrypt*",
            "kms:DescribeKey",
            "kms:ListKeys",
            "kms:CreateGrant",
            "kms:ListAliases",
            "kms:Encrypt",
        ],
        effect: iam.Effect.ALLOW,
        principals: [
            Service("S3").Principal,
            Service("DYNAMODB").Principal,
            Service("SQS").Principal,
            Service("SNS").Principal,
            Service("ECS").Principal,
            Service("EKS").Principal,
            Service("ECS_TASKS").Principal,
            Service("LOGS").Principal,
            Service("LAMBDA").Principal,
            Service("STS").Principal,
            Service("CLOUDFORMATION").Principal,
            Service("EVENTS").Principal,
        ],
        resources: ["*"],
    });

    // Add account root principal for custom resource Lambda roles and CloudFormation
    policyStatement.addPrincipals(new iam.AccountRootPrincipal());

    if (config.app.useCloudFront.enabled) {
        policyStatement.addPrincipals(Service("CLOUDFRONT").Principal);
    }

    if (config.app.openSearch.useProvisioned.enabled) {
        policyStatement.addPrincipals(Service("ES").Principal);
    }

    if (config.app.openSearch.useServerless.enabled) {
        policyStatement.addPrincipals(Service("AOSS").Principal);
    }

    return policyStatement;
}

/**
 * A deployment-unique, deterministic name fragment: the SHA-1 of the stack name, account and a
 * resource identifier, truncated.
 *
 * Every input must be a resolved string. An unresolved CDK Token (a `functionArn`, a `roleArn`, a
 * nested stack's `stackName`) stringifies to `${Token[TOKEN.n]}`, where `n` is a process-wide allocation
 * counter -- so the hash encodes construct-creation ORDER, not the resource, and moves whenever anything
 * earlier in the tree allocates a different number of tokens. Emitted as a logical id that makes
 * CloudFormation replace the resource on every deploy; emitted as a `name`, it renames (and so replaces)
 * the live resource. Two real synths of one unchanged configuration produced different values at every
 * site that did this, which is why a Token is refused here rather than hashed: a synth-time error names
 * the call site, a deploy-time replacement names nothing.
 */
export function generateUniqueNameHash(
    stackName: string,
    accountId: string,
    resourceIdentifier: string,
    maxLength = 32
) {
    for (const [label, value] of [
        ["stackName", stackName],
        ["accountId", accountId],
        ["resourceIdentifier", resourceIdentifier],
    ] as const) {
        if (Token.isUnresolved(value)) {
            throw new Error(
                `generateUniqueNameHash: ${label} is an unresolved CDK Token (${value}). Its string form ` +
                    `is an allocation counter, not the resource, so the hash would change between synths. ` +
                    `Pass a resolved string -- the construct's node.path, or a literal that names the resource.`
            );
        }
    }
    const hashPwd = crypto
        .createHash("sha1")
        .update(stackName + accountId + resourceIdentifier)
        .digest("hex")
        .toString()
        .toLowerCase();
    return hashPwd.substring(0, maxLength);
}

export function generateContentSecurityPolicy(
    storageResources: storageResources,
    authenticationDomain: string,
    apiUrl: string,
    config: Config.Config
): string {
    // Load additional CSP configuration
    const additionalCSPConfig = loadCSPAdditionalConfig();

    // Presigned URLs reach asset buckets in any Region (an external bucket can sit outside the
    // deployment Region), and the Region is a label inside the S3 host, so no single regional host
    // covers them. A CSP wildcard matches only the leading label, so the source is the partition's
    // service DNS suffix. It also admits virtual-hosted and S3 Transfer Acceleration hosts. The
    // trade-off is documented in docs/architecture/security.md.
    const awsServiceHosts = `https://*.${Service("S3", false).DnsSuffix}`;

    // Base CSP sources
    let connectSrc = ["'self'", "blob:", "data:", `https://${apiUrl}`, awsServiceHosts];

    // The REST API custom domain, which amplify-config hands the clients when it is enabled. The
    // execute-api host above stays allowed for a browser still holding the earlier base URL.
    const customDomainHost = Config.apiCustomDomainHost(config);
    if (customDomainHost) {
        connectSrc.push(`https://${customDomainHost}`);
    }

    // Inline scripts in index.html are allowed by SHA-256 hash rather than by
    // `'unsafe-inline'`, so an injected inline script is still blocked. The
    // hashes cover the exact bytes of each block's text content, including
    // indentation, so they are generated rather than hand-written:
    //
    //     cd web && npm run build && node scripts/cspInlineScriptHashes.js --ts
    //
    // Regenerate whenever an inline block in web/index.html changes — a
    // Prettier run over that file is enough to invalidate them. The value is
    // asserted against the built HTML by web/scripts/cspInlineScriptHashes.js
    // and by the CSP hash test, so drift fails a test rather than the browser.
    //
    // The list covers web/index.html only. This policy is a response header on
    // the whole distribution, so it governs every HTML document served from
    // web/public as well. The inline block in the SuperSplat viewer's
    // index.html unregisters every service worker on the origin, including the
    // root /coi-serviceworker.js that web/index.html registers for cross-origin
    // isolation, so it must stay blocked: never add its hash here. A served
    // document that needs its own inline script needs its own hashes, taken
    // from that document.
    //
    // `'wasm-unsafe-eval'` permits WebAssembly compilation for the WASM-based
    // viewer plugins. It is not an inline-script keyword, so it neither relies
    // on nor competes with the hash sources; the broader `'unsafe-eval'`, which
    // those viewers' JavaScript loaders still require, stays gated on
    // `allowUnsafeEvalFeatures` below.
    let scriptSrc = [
        "'self'",
        "'unsafe-hashes'",
        "'wasm-unsafe-eval'",
        ...INDEX_HTML_INLINE_SCRIPT_HASHES,
    ];

    let workerSrc = ["'self'", "blob:", "data:"];

    let imgSrc = ["'self'", "blob:", "data:", awsServiceHosts];

    let mediaSrc = ["'self'", "blob:", "data:", awsServiceHosts];

    let fontSrc = ["'self'"];
    let styleSrc = ["'self'", "'unsafe-inline'"];

    // frame-src controls what URLs can be loaded into <iframe>s. Without an
    // explicit directive the browser falls back to default-src ('none'), which
    // blocks every iframe. 'self' covers the VAMS-hosted iframe viewers (e.g.
    // the SuperSplat editor under /viewers/supersplat/) and blob: covers
    // blob-URL iframes. The Amazon S3 endpoint is here for the same reason it is
    // on img-src and media-src above: the HTML viewer frames an asset file by its
    // presigned S3 URL, and without the origin the frame is blocked and the panel
    // renders empty. A viewer that frames a third-party document needs that
    // document's origin added, as the add-on sources below do.
    let frameSrc = ["'self'", "blob:", awsServiceHosts];

    //Add cognito
    if (config.app.authProvider.useCognito.enabled) {
        connectSrc.push(`https://${Service("COGNITO_IDP", false).Endpoint}/`);
        connectSrc.push(`https://${Service("COGNITO_IDENTITY", false).Endpoint}/`);
    }

    //If authDomain is non-null and not empty string, add to connectSrc
    if (authenticationDomain && authenticationDomain != "") {
        connectSrc.push(authenticationDomain);
    }

    //Add unsafe eval when enabled
    if (config.app.webUi.allowUnsafeEvalFeatures) {
        scriptSrc.push(`'unsafe-eval'`);
    }

    //Add GeoLocation service URL if feature turned on
    if (config.app.useLocationService.enabled) {
        connectSrc.push(`https://maps.${Service("GEO", false).Endpoint}/`);
    }

    // Sources the enabled add-ons need (lib/nestedStacks/addon/addonCsp.ts)
    const addonSources = addonCspSources(config);
    connectSrc.push(...addonSources.connectSrc);
    frameSrc.push(...addonSources.frameSrc);
    scriptSrc = mergeCSPSources(scriptSrc, addonSources.scriptSrc);

    // Merge additional CSP sources if configuration is loaded
    if (additionalCSPConfig) {
        connectSrc = mergeCSPSources(connectSrc, additionalCSPConfig.connectSrc);
        scriptSrc = mergeCSPSources(scriptSrc, additionalCSPConfig.scriptSrc);
        workerSrc = mergeCSPSources(workerSrc, additionalCSPConfig.workerSrc);
        imgSrc = mergeCSPSources(imgSrc, additionalCSPConfig.imgSrc);
        mediaSrc = mergeCSPSources(mediaSrc, additionalCSPConfig.mediaSrc);
        fontSrc = mergeCSPSources(fontSrc, additionalCSPConfig.fontSrc);
        styleSrc = mergeCSPSources(styleSrc, additionalCSPConfig.styleSrc);
        frameSrc = mergeCSPSources(frameSrc, additionalCSPConfig.frameSrc);
    }

    const csp =
        `base-uri 'none';` +
        `default-src 'none'; style-src ${styleSrc.join(" ")}; upgrade-insecure-requests;` +
        `connect-src ${connectSrc.join(" ")}; ` +
        `script-src ${scriptSrc.join(" ")}; ` +
        `worker-src ${workerSrc.join(" ")}; ` +
        `img-src ${imgSrc.join(" ")}; ` +
        `media-src ${mediaSrc.join(" ")}; ` +
        `frame-src ${frameSrc.join(" ")}; ` +
        `object-src 'none'; ` +
        // frame-ancestors controls who may embed VAMS pages in a frame. 'self'
        // permits same-origin framing only, which is required by iframe-embedded
        // viewers that load a VAMS-hosted document (e.g. the SuperSplat editor under
        // /viewers/supersplat/). External sites still cannot frame VAMS, so this does
        // not reintroduce clickjacking exposure. Keep in sync with the X-Frame-Options
        // SAMEORIGIN setting on the CloudFront ResponseHeadersPolicy.
        `frame-ancestors 'self'; font-src ${fontSrc.join(" ")}; ` +
        `manifest-src 'self'`;

    return csp;
}

/*
 * Shared CDK Nag suppression reasons.
 *
 * Rule 4 requires a reason to justify WHY a finding is acceptable in VAMS, not to restate the rule.
 * These replace a set of placeholders that did the latter — "Intend to use AWSLambdaBasicExecutionRole
 * as is at this stage of this project", "The IAM role for ECS Container execution uses AWS Managed
 * Policies" — which tell a reviewer nothing they could not read off the finding itself.
 *
 * They are CONSTANTS, and each value is deliberately ONE SHORT SENTENCE, because a reason is not free:
 * cdk-nag stamps it onto the metadata of every resource the suppression covers, and the shared Lambda
 * and grant suppressions cover every Lambda role and policy in a stack, so the text is multiplied by
 * the resource count. Replacing one catch-all entry with six verbose ones once moved the apiBuilder template
 * from ~0.40 MB to ~0.57 MB against a 1 MB per-template ceiling. The reasoning therefore lives in these
 * doc comments, which cost no template bytes, and only the one-sentence conclusion is emitted.
 */

/**
 * `AWSLambdaBasicExecutionRole` — acceptable because its entire content is CloudWatch Logs write.
 *
 * The policy grants exactly `logs:CreateLogGroup`, `logs:CreateLogStream` and `logs:PutLogEvents`. Every
 * VAMS handler writes logs, and the alternative is a hand-rolled per-function policy granting the same
 * three actions, which is strictly more code for the same access.
 */
export const NAG_REASON_LAMBDA_BASIC_EXECUTION =
    "Grants only CloudWatch Logs create/put, which every VAMS handler needs.";

/**
 * `AWSLambdaVPCAccessExecutionRole` — acceptable because its content is ENI management only.
 *
 * Adds `ec2:CreateNetworkInterface`, `DescribeNetworkInterfaces` and `DeleteNetworkInterface`. A Lambda
 * attached to the VAMS VPC cannot start without them, and they act on the function's own ENIs. While the
 * VPC is enabled, the role of a function outside the VPC keeps the policy too, so Lambda can delete the
 * function's ENIs after it leaves the VPC; that function's code is denied the ENI changes
 * (`LambdaVpcEniPermissionsAspect`).
 */
export const NAG_REASON_LAMBDA_VPC_ACCESS =
    "Grants only the ENI create/describe/delete a VPC-attached Lambda needs.";

/** `AWSLambdaBasicExecutionRole` as an AwsSolutions-IAM4 finding names it, for an exact `appliesTo`. */
export const NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY =
    "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole";

/** `AWSLambdaVPCAccessExecutionRole` as an AwsSolutions-IAM4 finding names it, for an exact `appliesTo`. */
export const NAG_IAM4_LAMBDA_VPC_ACCESS_POLICY =
    "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole";

/**
 * The AwsSolutions-IAM4 suppression of `AWSLambdaVPCAccessExecutionRole` on the role of a function that
 * runs outside the VPC (a custom resource provider, a CodeBuild build trigger).
 *
 * While the deployment has a VPC, `LambdaVpcEniPermissionsAspect` attaches the policy to the role of every
 * Lambda function, so Lambda can delete a function's network interfaces after the function leaves the VPC,
 * and denies the network interface changes to the function's code. A construct that scopes its IAM4
 * suppressions with `appliesTo` instead of calling `suppressCdkNagLambda` adds this entry beside its
 * `NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY` entry; without a VPC it suppresses nothing.
 */
export const NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC: NagPackSuppression = {
    id: "AwsSolutions-IAM4",
    reason:
        "While the deployment has a VPC, every Lambda role carries AWSLambdaVPCAccessExecutionRole " +
        "so Lambda can manage the function's network interfaces; an inline Deny keeps those calls " +
        "from the function's code.",
    appliesTo: [NAG_IAM4_LAMBDA_VPC_ACCESS_POLICY],
};

/**
 * `AmazonECSTaskExecutionRolePolicy` + `AWSXrayWriteOnlyAccess` on a container role.
 *
 * The first grants the ECR image pull and the CloudWatch Logs write that the ECS agent performs before
 * the container runs — a task cannot start without it. The second grants X-Ray segment write only. This
 * is the ECS agent's own access, not the container's: a container's AWS calls are signed with the task
 * role, which carries the deployment's scoped bucket and Step Functions policies instead.
 */
export const NAG_REASON_ECS_TASK_EXECUTION_MANAGED =
    "Grants the ECR pull and Logs write the ECS agent needs to start a task; X-Ray is segment-write only.";

/**
 * The resource types cdk-nag's AwsSolutions-IAM4 and AwsSolutions-IAM5 rules evaluate
 * (cdk-nag `IAMNoManagedPolicies` and `IAMNoWildcardPermissions`). A suppression of either rule on
 * any other resource is never read.
 */
const NAG_IAM_RULE_RESOURCE_TYPES: Record<
    string,
    ReadonlyArray<abstract new (...args: any[]) => CfnResource>
> = {
    "AwsSolutions-IAM4": [iam.CfnRole, iam.CfnUser, iam.CfnGroup],
    "AwsSolutions-IAM5": [
        iam.CfnRole,
        iam.CfnUser,
        iam.CfnGroup,
        iam.CfnPolicy,
        iam.CfnManagedPolicy,
    ],
};

/**
 * Whether cdk-nag reads a suppression of `ruleId` on `resource`: false only for an IAM4 or IAM5
 * suppression on a resource type the rule does not evaluate. Any other rule id is kept (true).
 */
export function nagRuleReadsResource(ruleId: string, resource: CfnResource): boolean {
    const types = NAG_IAM_RULE_RESOURCE_TYPES[ruleId];
    return !types || types.some((type) => resource instanceof type);
}

/**
 * Adds AwsSolutions-IAM4 / AwsSolutions-IAM5 suppressions to the resources under `scope` (the scope
 * itself included) that the rule evaluates, instead of to every resource under it.
 *
 * `NagSuppressions.addResourceSuppressions(scope, ..., true)` writes the suppression into the
 * template metadata of every CloudFormation resource under the scope: the function, its security
 * group, its permissions and event source mappings, and for a stack every bucket, queue and log
 * group in it. cdk-nag reads an IAM4 suppression only on a role, user or group, and an IAM5
 * suppression only on those and on a policy or managed policy, so the copies on any other resource
 * cost template bytes and suppress nothing. The nested API stacks' templates are bounded at
 * 1,000,000 bytes by CloudFormation. An IAM5 suppression is also left off a role that has
 * no inline policies when its default policy is suppressed in the same call
 * (`iam5IsReadOnDefaultPolicy`). Like `addResourceSuppressions`, this reaches the resources
 * that exist when it is called; overflow policies split off later get their role's suppressions from
 * `OverflowPolicyNagSuppressionAspect`.
 *
 * @param scope The construct whose resources are suppressed (a function, a state machine, a stack)
 * @param suppressions IAM4 or IAM5 suppressions only; any other rule id throws
 */
export function addIamNagSuppressions(scope: IConstruct, suppressions: NagPackSuppression[]): void {
    const resources = new Set<CfnResource>();
    for (const node of scope.node.findAll()) {
        const resource = node.node.defaultChild ?? node;
        if (resource instanceof CfnResource) {
            resources.add(resource);
        }
    }
    for (const suppression of suppressions) {
        const types = NAG_IAM_RULE_RESOURCE_TYPES[suppression.id];
        if (!types) {
            throw new Error(
                `addIamNagSuppressions: ${suppression.id} is not an IAM rule; suppress it with NagSuppressions`
            );
        }
        const targets = [...resources].filter(
            (resource) =>
                nagRuleReadsResource(suppression.id, resource) &&
                !(
                    suppression.id === "AwsSolutions-IAM5" &&
                    iam5IsReadOnDefaultPolicy(resource, resources)
                )
        );
        if (targets.length > 0) {
            NagSuppressions.addResourceSuppressions(targets, [suppression]);
        }
    }
}

/**
 * Whether `resource` is a role with no inline policies whose default policy is in `targets`.
 *
 * AwsSolutions-IAM5 reads a role's inline `Policies` only, which CDK renders when it creates the role.
 * Such a role's statements live in its default policy, which gets the same suppression, and
 * `OverflowPolicyNagSuppressionAspect` copies it from there onto any overflow policy, so the copy on
 * the role suppresses nothing.
 */
function iam5IsReadOnDefaultPolicy(resource: CfnResource, targets: Set<CfnResource>): boolean {
    if (!(resource instanceof iam.CfnRole) || resource.policies !== undefined) {
        return false;
    }
    const defaultPolicy =
        resource.node.scope?.node.tryFindChild("DefaultPolicy")?.node.defaultChild;
    return defaultPolicy instanceof iam.CfnPolicy && targets.has(defaultPolicy);
}

/** The construct path suffix of a role's default policy resource. */
const ROLE_DEFAULT_POLICY_PATH_SUFFIX = "/DefaultPolicy/Resource";

/**
 * `NagSuppressions.addResourceSuppressionsByPath` for a role's default policy
 * (`<role path>/DefaultPolicy/Resource`), skipped when the role has no default policy.
 *
 * With VAMS stack role customization (`app.iamRoleConfig.useCustomVamsStackRoles`, which calls
 * `iam.Role.customizeRoles`), AWS CDK records a role's statements in the IAM policy report and never
 * creates its `DefaultPolicy`, in both `generateReportOnly` modes. A suppression by path on that policy
 * then matches nothing and cdk-nag stops the synth. With no policy there is no finding to suppress, so
 * the call is skipped. Any other path, including one whose role does not exist, goes to cdk-nag
 * unchanged, so a mistyped path still fails the synth. Every suppression on a role's default policy
 * path goes through here (`test/security/nagSuppressionScope.test.ts`).
 */
export function addRoleDefaultPolicySuppressionsByPath(
    stack: Stack,
    path: string,
    suppressions: NagPackSuppression[],
    applyToChildren?: boolean
): void {
    if (!path.endsWith(ROLE_DEFAULT_POLICY_PATH_SUFFIX)) {
        throw new Error(
            `addRoleDefaultPolicySuppressionsByPath: "${path}" does not end in ${ROLE_DEFAULT_POLICY_PATH_SUFFIX}`
        );
    }
    const rolePath = path.slice(0, -ROLE_DEFAULT_POLICY_PATH_SUFFIX.length).replace(/^\//, "");
    const role = stack.node.findAll().find((node) => node.node.path === rolePath);
    if (role instanceof iam.Role && !role.node.tryFindChild("DefaultPolicy")) {
        return;
    }
    NagSuppressions.addResourceSuppressionsByPath(stack, path, suppressions, applyToChildren);
}

/**
 * Applies the standard CDK Nag suppressions required by every VAMS Lambda function,
 * scoped to the function's own execution role and policies rather than the whole stack.
 *
 * A stack-level `applyToChildren=true` suppression would stamp the metadata onto every
 * resource in every nested stack (cdk-nag recurses across nested-stack boundaries), so these
 * are applied per function. They are written only on the IAM resources under the function (its
 * service role, default policy and any policy it holds when this is called), the only ones the
 * two rules read (`addIamNagSuppressions`); the function resource, its security group,
 * permissions and event source mappings carry none.
 *
 * Suppresses:
 * - AwsSolutions-IAM5: wildcard KMS actions (kms:*) for VAMS-generated keys
 * - AwsSolutions-IAM4: AWSLambdaVPCAccessExecutionRole managed policy
 * - AwsSolutions-IAM4: AWSLambdaBasicExecutionRole managed policy
 *
 * @param lambdaFunction The Lambda function to suppress findings for
 */
export function suppressCdkNagLambda(lambdaFunction: lambda.IFunction) {
    addIamNagSuppressions(lambdaFunction, [
        {
            id: "AwsSolutions-IAM5",
            reason: "Allow permissions for KMS unencryption/re-encryption for keys generated within VAMS. Policy statements additions on imported keys are No-Op statements and must be set externally to the deployment.",
            appliesTo: [
                {
                    regex: "/^Action::kms:(.*)\\*$/g",
                },
            ],
        },
        {
            id: "AwsSolutions-IAM4",
            reason: NAG_REASON_LAMBDA_VPC_ACCESS,
            appliesTo: [
                {
                    regex: "/.*AWSLambdaVPCAccessExecutionRole$/g",
                },
            ],
        },
        {
            id: "AwsSolutions-IAM4",
            reason: NAG_REASON_LAMBDA_BASIC_EXECUTION,
            appliesTo: [
                {
                    regex: "/.*AWSLambdaBasicExecutionRole$/g",
                },
            ],
        },
    ]);
}

/**
 * Applies the standard Lambda IAM4/IAM5 suppressions to IAM roles and policies that are
 * generated by CDK framework constructs (custom-resource providers, bucket deployments, bucket
 * notification handlers, AwsCustomResource) or by VAMS custom-resource roles that intentionally
 * use AWS managed execution policies.
 *
 * These resources are not created by the VAMS Lambda builders, so suppressCdkNagLambda() cannot
 * reach them. Previously they were covered by the stack-wide applyToChildren suppression in
 * CoreVAMSStack. To keep the metadata footprint small, this walks the construct tree and applies
 * the suppressions only to the IAM CfnRole/CfnPolicy resources that match well-known framework
 * markers — never to non-IAM resources, and never to the authored-function roles already handled
 * by suppressCdkNagLambda() (which live under a Function construct, not these markers).
 *
 * @param scope The stack (or construct) whose tree should be walked. findAll() recurses into
 *              nested stacks, so calling this once on the core stack covers every nested stack.
 */
export function suppressCdkNagLambdaFrameworkResources(scope: Construct) {
    // Stable path fragments for CDK-generated framework constructs and VAMS custom-resource roles
    // whose execution roles use AWS managed policies (AWSLambdaBasicExecutionRole /
    // AWSLambdaVPCAccessExecutionRole) and/or wildcard KMS actions for VAMS-owned keys.
    const frameworkMarkers = [
        "framework-onEvent",
        "BucketNotificationsHandler",
        "CDKBucketDeployment",
        "AWS679f53fac002430cb0da5b7982bd2287", // CDK AwsCustomResource provider singleton
        "CustomResourcePolicy",
        "VamsAwsCustomResourceRole",
        "lambdaPipelineRole",
        "MetadataSchemaDefaultCustomResourceRole",
        "AuthDefaultCustomResourceRole",
        "CRAuthKmsPolicy",
        "OpensearchProvisionedDeploySchema",
    ];

    scope.node.findAll().forEach((node) => {
        const isRoleOrPolicy =
            node instanceof iam.CfnRole ||
            node instanceof iam.CfnPolicy ||
            node instanceof iam.Role ||
            node instanceof iam.Policy;
        if (!isRoleOrPolicy) {
            return;
        }

        if (!frameworkMarkers.some((marker) => node.node.path.includes(marker))) {
            return;
        }

        addIamNagSuppressions(node, [
            {
                id: "AwsSolutions-IAM5",
                reason: "Allow permissions for KMS unencryption/re-encryption for keys generated within VAMS. Policy statements additions on imported keys are No-Op statements and must be set externally to the deployment.",
                appliesTo: [
                    {
                        regex: "/^Action::kms:(.*)\\*$/g",
                    },
                ],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: "CDK framework roles (BucketDeployment uploader, custom-resource providers) require wildcard S3 object access on the CDK staging + destination buckets to stage assets, and a function-qualifier ':*' wildcard to invoke their target Lambda. Scope is the framework resource's own generated policy.",
                appliesTo: [
                    {
                        regex: "/^Action::s3:(.*)\\*$/g",
                    },
                    {
                        regex: "/^Resource::.*\\*$/g",
                    },
                ],
            },
            {
                id: "AwsSolutions-IAM4",
                reason: NAG_REASON_LAMBDA_VPC_ACCESS,
                appliesTo: [
                    {
                        regex: "/.*AWSLambdaVPCAccessExecutionRole$/g",
                    },
                ],
            },
            {
                id: "AwsSolutions-IAM4",
                reason: NAG_REASON_LAMBDA_BASIC_EXECUTION,
                appliesTo: [
                    {
                        regex: "/.*AWSLambdaBasicExecutionRole$/g",
                    },
                ],
            },
        ]);
    });
}

/**
 * Suppresses the `Resource::*` finding that `Table.grantStreamRead()` necessarily produces.
 *
 * CDK renders that grant as two statements: the stream ARN actions, scoped to the table's stream, and
 * `dynamodb:ListStreams` on `*`. ListStreams enumerates the streams in the account and publishes no
 * resource to scope to, so the wildcard is the only form Amazon DynamoDB accepts for it.
 *
 * Opt-in per function rather than folded into the shared grant suppression, because a bare
 * `Resource::*` covers every action on every resource — a handler that acquires an unrelated wildcard
 * later should surface at synth, not inherit this one.
 */
export function suppressCdkNagDynamoStreamListWildcard(lambdaFunction: lambda.IFunction) {
    addIamNagSuppressions(lambdaFunction, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Table.grantStreamRead() adds dynamodb:ListStreams, which enumerates the account's " +
                "streams and supports no resource-level permissions, so Resource must be '*'. The " +
                "stream read actions in the same grant are scoped to the table's own stream ARN.",
            appliesTo: [{ regex: "/^Resource::\\*$/g" }],
        },
    ]);
}

/**
 * Suppresses the `Resource::*` finding of read-only actions that publish no resource type, for one
 * function. Opt-in per function with the reason stated by the caller, because a bare `Resource::*`
 * covers every action on every resource: a handler that acquires an unrelated wildcard later
 * surfaces at synth instead of inheriting this one.
 *
 * @param scope The function whose `Resource::*` finding is justified
 * @param reason Which actions need `*` and why no narrower scope exists
 */
export function suppressCdkNagUnscopableResourceWildcard(scope: Construct, reason: string) {
    addIamNagSuppressions(scope, [
        {
            id: "AwsSolutions-IAM5",
            reason: reason,
            appliesTo: [{ regex: "/^Resource::\\*$/g" }],
        },
    ]);
}

/**
 * Suppresses the `Resource::*` finding for `ecr:GetAuthorizationToken`.
 *
 * The action exchanges the caller's IAM identity for a registry credential. It acts on the account's
 * registry rather than on a repository, publishes no resource, and is documented as requiring `*`;
 * every task or build that pulls from Amazon ECR needs it. The repository-scoped pull actions that
 * accompany it are granted on the repository ARN.
 */
export function suppressCdkNagEcrAuthTokenWildcard(scope: Construct) {
    addIamNagSuppressions(scope, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "ecr:GetAuthorizationToken acts on the account's registry, not on a repository, and " +
                "supports no resource-level permissions, so Resource must be '*'. The pull actions " +
                "granted alongside it are scoped to the repository ARN.",
            appliesTo: [{ regex: "/^Resource::\\*$/g" }],
        },
    ]);
}

/**
 * Suppresses the resource wildcards that CDK's own `grant*` helpers produce, each shape justified on
 * its own terms.
 *
 * This used to carry a single catch-all entry — a regex matching every `Resource::` finding — which
 * suppressed every IAM5 resource-wildcard finding under the scope it was given. 58 of its 76 call
 * sites passed the nested stack, so the
 * repository's primary IAM guardrail was off for most of the Lambda roles in the deployment. Measured
 * against a real `cdk synth` of the commercial configuration, that one entry was hiding 148 findings.
 *
 * The four shapes below are the ones a CDK grant emits and cannot avoid emitting: the caller asks for
 * access to a bucket, a table, a function or a callback and CDK renders the wildcard the API requires.
 * Listing them separately is what makes the suppression a statement rather than a blanket — a wildcard
 * of any OTHER shape now surfaces at synth, which is the property the blanket removed.
 *
 * Measured counts, commercial configuration: 65 S3 object ARNs, 34 Lambda version ARNs, 17 Step
 * Functions execution ARNs, 14 DynamoDB index ARNs.
 */
export function suppressCdkNagErrorsByGrantReadWrite(scope: Construct) {
    addIamNagSuppressions(scope, [
        {
            id: "AwsSolutions-IAM5",
            reason: "This lambda needs access to the data in this bucket and should have full access to control its assets.",
            appliesTo: [
                {
                    regex: "/Action::s3:.*/g",
                },
            ],
        },
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Object ARN of one named bucket: a bucket grant covers its objects, and Amazon S3 " +
                "expresses that only as the bucket ARN plus a key wildcard.",
            appliesTo: [
                {
                    // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                    regex: "/^Resource::<.*Bucket.*\\.Arn>/\\*$/g",
                },
                {
                    // The same grant on an imported external asset bucket, whose ARN is a
                    // configured literal rather than a stack reference. The bucket name
                    // excludes `*` and `?`, so a wildcard bucket ARN is still reported as a
                    // finding: this entry covers only a grant on one named bucket.
                    regex: "/^Resource::arn:[a-z-]+:s3:::[^/\\*?]+/\\*$/g",
                },
            ],
        },
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Index ARNs of one named table: a table grant covers its global secondary indexes, " +
                "and a GSI query is denied without them.",
            appliesTo: [
                {
                    regex: "/^Resource::<.*Table.*\\.Arn>/index/\\*$/g",
                },
            ],
        },
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Qualifier ARNs of one named function: grantInvoke covers its versions and aliases, " +
                "which reaches no other function.",
            appliesTo: [
                {
                    regex: "/^Resource::<.*\\.Arn>:\\*$/g",
                },
            ],
        },
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Per-asset topic AssetTopic<databaseId>-<assetId>-<digest>, created at runtime. Account and " +
                "Region are pinned; the wildcard is over the database id, asset id and digest only.",
            appliesTo: [{ regex: "/^Resource::arn:.*:sns:.*:AssetTopic\\*$/g" }],
        },
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Task-token callback: the execution holding the token is created per run, so its " +
                "ARN is unknown at synthesis. Scoped to this account and Region.",
            appliesTo: [
                {
                    regex: "/^Resource::arn:.*:states:.*:\\*$/g",
                },
            ],
        },
    ]);
}

/**
 * Grants a principal access to the customer managed KMS keys of any external asset
 * buckets that declare one. The bucket grant covers S3 object actions, but a bucket
 * encrypted with a key the VAMS account does not own additionally requires explicit
 * KMS permissions on that external key (the VAMS-owned key grant does not cover it).
 * No-op for buckets without an external key, so same-account/SSE-managed setups are
 * unaffected.
 * @param grantable The IAM grantable (lambda function or role) to grant permissions to
 */
export function grantExternalAssetBucketKmsKeys(grantable: iam.IGrantable): void {
    const externalKeyArns = Array.from(
        new Set(
            s3AssetBuckets
                .getS3AssetBucketRecords()
                .map((record) => record.kmsKeyArn)
                .filter((keyArn): keyArn is string => !!keyArn)
        )
    );

    if (externalKeyArns.length > 0) {
        grantable.grantPrincipal.addToPrincipalPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
                resources: externalKeyArns,
            })
        );
    }
}

/**
 * Grants read permissions to a lambda function for all asset buckets defined in s3AssetBuckets.
 * With app.assetBuckets.runtimeRegistration on, also gives its role the read tag of the buckets
 * registered at run time (`tagRuntimeBucketAccess`).
 * @param lambdaFunction The lambda function to grant permissions to
 */
export function grantReadPermissionsToAllAssetBuckets(lambdaFunction: lambda.Function): void {
    const bucketRecords = s3AssetBuckets.getS3AssetBucketRecords();

    for (const record of bucketRecords) {
        record.bucket.grantRead(lambdaFunction);
    }

    // Grant external bucket KMS keys (no-op when no external keys are configured)
    grantExternalAssetBucketKmsKeys(lambdaFunction);

    tagRuntimeBucketAccess(lambdaFunction.role, "read");

    // // Add CDK Nag suppressions
    // const reason = "Lambda needs read access to all asset buckets to perform its operations";
    // NagSuppressions.addResourceSuppressions(
    //     lambdaFunction,
    //     [
    //         {
    //             id: "AwsSolutions-IAM5",
    //             reason: reason,
    //             appliesTo: [
    //                 {
    //                     regex: "/Action::s3:Get.*/g",
    //                 },
    //                 {
    //                     regex: "/Action::s3:List.*/g",
    //                 },
    //             ],
    //         },
    //     ],
    //     true
    // );
}

/**
 * Grants read/write permissions to a lambda function for all asset buckets defined in s3AssetBuckets.
 *
 * On the buckets registered at run time the grant follows least privilege instead (#1735): the role
 * gets the read tag only, unless `runtimeBucketAccess` is "readWrite". Pass "readWrite" only for a
 * function that writes asset locations (uploads, file operations, the large object copy, bucket sync,
 * the output step); a pipeline function that writes only its run area in the default bucket passes
 * "read", because a run-time bucket is never the default bucket. The argument has no default, so every
 * caller states the access it needs. The set of writers is pinned by
 * `test/security/runtimeBucketAccessTags.test.ts`.
 * @param lambdaFunction The lambda function to grant permissions to
 * @param runtimeBucketAccess The access tag(s) its role gets with app.assetBuckets.runtimeRegistration on
 */
export function grantReadWritePermissionsToAllAssetBuckets(
    lambdaFunction: lambda.Function,
    runtimeBucketAccess: RuntimeBucketAccess
): void {
    const bucketRecords = s3AssetBuckets.getS3AssetBucketRecords();

    for (const record of bucketRecords) {
        record.bucket.grantReadWrite(lambdaFunction);
    }

    // Grant external bucket KMS keys (no-op when no external keys are configured)
    grantExternalAssetBucketKmsKeys(lambdaFunction);

    tagRuntimeBucketAccess(lambdaFunction.role, runtimeBucketAccess);

    // Add CDK Nag suppressions
    //suppressCdkNagErrorsByGrantReadWrite(lambdaFunction);
}

/** Principal tag a role carries to read the buckets registered at run time (the bucket policy admits it). */
export const RUNTIME_BUCKET_READ_TAG_KEY = "vams:assetBucketsRead";
/** Principal tag a role carries to write the buckets registered at run time (the bucket policy admits it). */
export const RUNTIME_BUCKET_WRITE_TAG_KEY = "vams:assetBucketsWrite";
/** The value of both access tags. */
export const RUNTIME_BUCKET_ACCESS_TAG_VALUE = "true";

/** The access a role has on the buckets registered at run time: read, or read and write. */
export type RuntimeBucketAccess = "read" | "readWrite";

/**
 * Per app (the construct tree's root): whether app.assetBuckets.runtimeRegistration is on, as the core
 * stack recorded it, and every role tagged so far with its access. Keyed by the root, so a second app in
 * the same process (the test harness) starts empty and nothing needs a reset.
 */
interface RuntimeBucketAccessState {
    enabled: boolean;
    roles: Map<iam.IRole, RuntimeBucketAccess>;
    /** The add-on lane tags (`tagRuntimeBucketAddonAccess`) of each role: tag key to value. */
    addonTags: Map<iam.IRole, Record<string, string>>;
}
const runtimeBucketAccessByApp = new WeakMap<IConstruct, RuntimeBucketAccessState>();

function runtimeBucketAccessState(scope: IConstruct): RuntimeBucketAccessState {
    const root = scope.node.root;
    let state = runtimeBucketAccessByApp.get(root);
    if (!state) {
        state = { enabled: false, roles: new Map(), addonTags: new Map() };
        runtimeBucketAccessByApp.set(root, state);
    }
    return state;
}

/**
 * Records for the app whether app.assetBuckets.runtimeRegistration is on, so the asset-bucket grant helpers,
 * which take no configuration, know whether to tag. The core stack calls it before it builds anything.
 */
export function recordRuntimeBucketSwitch(scope: IConstruct, config: Config.ConfigPublic): void {
    runtimeBucketAccessState(scope).enabled = Config.isRuntimeBucketsEnabled(config);
}

/**
 * Tags a role with the access tags of the buckets registered at run time (#1735): `vams:assetBucketsRead`,
 * and `vams:assetBucketsWrite` as well for "readWrite". VAMS writes no IAM at run time: the bucket policy
 * an administrator applies to a run-time bucket admits the deployment's roles by these tags together with
 * `vams:stackname` (the core stack tags every resource of its nested stacks with it) and the account, so
 * the role needs no identity grant on the bucket. A no-op when app.assetBuckets.runtimeRegistration is off,
 * so a deployment without the switch synthesizes no new tag: the switch comes from `config` when given,
 * else from what the core stack recorded for this app (`recordRuntimeBucketSwitch`).
 *
 * Every role that reaches the asset buckets calls it: the two grant helpers do, and every direct asset-bucket
 * statement site calls it beside its statement (`test/security/runtimeBucketAccessTags.test.ts` fails on a
 * missed one). With app.iamRoleConfig.useCustomVamsStackRoles VAMS creates no role: the recorded access goes
 * into the IAM role bundle (`runtimeBucketAccessTagsOf`) and `vams-iam-roles` sets the tags.
 */
export function tagRuntimeBucketAccess(
    role: iam.IRole | undefined,
    access: RuntimeBucketAccess,
    config?: Config.ConfigPublic
): void {
    if (!role) {
        return;
    }
    const state = runtimeBucketAccessState(role);
    const enabled = config ? Config.isRuntimeBucketsEnabled(config) : state.enabled;
    if (!enabled) {
        return;
    }
    Tags.of(role).add(RUNTIME_BUCKET_READ_TAG_KEY, RUNTIME_BUCKET_ACCESS_TAG_VALUE);
    if (access === "readWrite") {
        Tags.of(role).add(RUNTIME_BUCKET_WRITE_TAG_KEY, RUNTIME_BUCKET_ACCESS_TAG_VALUE);
    }
    if (state.roles.get(role) !== "readWrite") {
        state.roles.set(role, access);
    }
}

/**
 * Tags a role with the principal tag of an add-on's contribution to the access of run-time buckets
 * (`common/addonRuntimeBucketAccess.ts`): the contribution's key and one of the values its statements admit.
 * The add-on calls it beside its own grants. A no-op when app.assetBuckets.runtimeRegistration is off. The role
 * is tagged in the bundle for pre-created roles like the core tags (`runtimeBucketAccessTagsOf`). It does not
 * add the core read or write tag: call `tagRuntimeBucketAccess` for those.
 */
export function tagRuntimeBucketAddonAccess(
    role: iam.IRole | undefined,
    tagKey: string,
    tagValue: string,
    config?: Config.ConfigPublic
): void {
    if (!role) {
        return;
    }
    if (
        !/^vams:[A-Za-z][A-Za-z0-9]{1,63}$/.test(tagKey) ||
        tagKey === "vams:stackname" ||
        tagKey === RUNTIME_BUCKET_READ_TAG_KEY ||
        tagKey === RUNTIME_BUCKET_WRITE_TAG_KEY ||
        !/^[a-z0-9][a-z0-9-]{0,31}$/.test(tagValue)
    ) {
        throw new Error(`${tagKey}=${tagValue} is not an add-on run-time bucket access tag`);
    }
    const state = runtimeBucketAccessState(role);
    const enabled = config ? Config.isRuntimeBucketsEnabled(config) : state.enabled;
    if (!enabled) {
        return;
    }
    Tags.of(role).add(tagKey, tagValue);
    state.addonTags.set(role, { ...(state.addonTags.get(role) ?? {}), [tagKey]: tagValue });
}

/**
 * The access tags `tagRuntimeBucketAccess` gave a role of this app, by the role's construct path: what the
 * IAM role bundle lists for a pre-created role. Empty with the switch off.
 */
export function runtimeBucketAccessTagsOf(scope: IConstruct): Map<string, Record<string, string>> {
    const out = new Map<string, Record<string, string>>();
    const state = runtimeBucketAccessState(scope);
    for (const [role, access] of state.roles) {
        out.set(role.node.path, {
            [RUNTIME_BUCKET_READ_TAG_KEY]: RUNTIME_BUCKET_ACCESS_TAG_VALUE,
            ...(access === "readWrite"
                ? { [RUNTIME_BUCKET_WRITE_TAG_KEY]: RUNTIME_BUCKET_ACCESS_TAG_VALUE }
                : {}),
            ...(state.addonTags.get(role) ?? {}),
        });
    }
    for (const [role, tags] of state.addonTags) {
        if (!state.roles.has(role)) out.set(role.node.path, { ...tags });
    }
    return out;
}

/**
 * The three ways a role reaches the asset buckets' files for catalog work (`grantCatalogAccessToAllAssetBuckets`).
 *
 * - `queryRead`: reads the current objects (an Athena query reads S3 as the calling role).
 * - `catalogWrite`: reads, lists versions, checks a bucket's versioning and default encryption, and writes and
 *   deletes versions at any key under the registration's base prefix that has a `.vams-catalog/` folder segment (the handlers confine them to each asset's own folder).
 * - `subscriberRead`: reads, and lists versions anywhere in the bucket (current truth lists any file key).
 * - `catalogStage`: `catalogWrite` without the versioning and encryption checks and without version deletes: it
 *   reads, lists versions and writes new objects under a `.vams-catalog/` folder segment (a step that stages parts and
 *   never removes one).
 * - `catalogRos2Stage`: the isolated ROS 2 batch job's grant. It reads and lists versions like `catalogStage`
 *   and writes new objects only under a `.vams-catalog/ros2/` folder segment (the job's own run folder, which the job
 *   code confines to `.vams-catalog/ros2/<run>/`); the mode writes nothing under `.vams-catalog/tables/` and deletes nothing. That holds for the role only if the role holds
 *   no other catalog write: give this mode to a role of its own (the ROS 2 job's `Ros2JobRole` does), never to the
 *   extractor's job role, which holds `catalogStage`.
 */
export type CatalogBucketAccessMode =
    | "queryRead"
    | "catalogWrite"
    | "catalogStage"
    | "catalogRos2Stage"
    | "subscriberRead";

/**
 * Reason for the object-ARN wildcard of `queryRead` and `subscriberRead`.
 *
 * The bucket ARNs are enumerated from the deployment's asset bucket records, so a bucket is named in full: the
 * wildcard is the key part Amazon S3 requires to cover the objects of one named bucket, and a bucket in another
 * Region (which Athena and Glue cannot read in place) is never named.
 */
export const CATALOG_ACCESS_READ_NAG_REASON =
    "Object ARNs of the named same-Region asset buckets: the read covers their asset files, which Amazon S3 expresses only as a bucket ARN plus a key wildcard.";

/**
 * Reason for the object-ARN wildcards of `catalogWrite`.
 *
 * Reads cover the asset files as above. Writes and version deletes use one pattern per registration: the
 * bucket ARN, the registration's base prefix, then `*`, `/.vams-catalog/` and `*`. IAM `*` spans `/`, so the
 * pattern reaches any key under that base prefix that has a `.vams-catalog/` folder segment: the `.vams-catalog/` folder
 * of every asset the registration holds whatever its layout, and also a folder with that name deeper inside
 * an asset or inside another folder of the prefix. The grant cannot name each asset's own root (it differs
 * per row); the handlers confine every write and version delete to the asset's own catalog folder through
 * `catalogPaths.catalog_key`, which also refuses a key held by a nested asset.
 */
export const CATALOG_ACCESS_WRITE_NAG_REASON =
    "Object ARNs of the named same-Region asset buckets: reads cover their asset files, and writes and version deletes reach any key under the registration's base prefix that has a .vams-catalog/ folder segment, which the handlers confine to each asset's own catalog folder.";

/**
 * The asset bucket records a catalog role may be granted on: those in the deployment Region (the record's
 * `region` is unset, or equal to `deploymentRegion`). Athena and Glue read a Location in the deployment Region,
 * so a bucket in another Region is not catalogued and no statement names it.
 */
export function catalogEligibleAssetBucketRecords(
    deploymentRegion: string
): s3AssetBuckets.S3AssetBucketRecord[] {
    return s3AssetBuckets
        .getS3AssetBucketRecords()
        .filter((record) => !record.region || record.region === deploymentRegion);
}

/** A registration's base prefix as an object-key prefix: no leading slash, a trailing slash, `""` for the root. */
/** The one ACL a catalog write sends (core's asset writes send it too). */
export const CATALOG_OBJECT_ACL = "bucket-owner-full-control";

export function catalogBasePrefix(prefix: string | undefined): string {
    const trimmed = (prefix ?? "").replace(/^\/+|\/+$/g, "");
    return trimmed ? `${trimmed}/` : "";
}

/**
 * Grants a role the explicit S3 and KMS actions one catalog mode needs on every eligible asset bucket
 * (`catalogEligibleAssetBucketRecords`). Names no feature: the callers decide which role gets which mode.
 *
 * | mode | objects | bucket | writes (`<base prefix>*` + `/.vams-catalog/*`) | external keys |
 * | --- | --- | --- | --- | --- |
 * | queryRead | GetObject, GetObjectVersion | ListBucket, GetBucketLocation | none | Decrypt, DescribeKey |
 * | catalogWrite | GetObject, GetObjectVersion | ListBucket, GetBucketLocation, GetBucketVersioning, GetEncryptionConfiguration, ListBucketVersions | PutObject, PutObjectAcl, DeleteObjectVersion, AbortMultipartUpload | Decrypt, GenerateDataKey*, DescribeKey |
 * | catalogStage | GetObject, GetObjectVersion | ListBucket, GetBucketLocation, ListBucketVersions | PutObject, PutObjectAcl, AbortMultipartUpload on `<base prefix>*` + `/.vams-catalog/tables/*` only | Decrypt, GenerateDataKey*, DescribeKey |
 * | subscriberRead | GetObject, GetObjectVersion | ListBucketVersions, ListBucket, GetBucketLocation | none | Decrypt, DescribeKey |
 *
 * `s3:ListBucketVersions` is granted on the bucket ARN with no prefix condition, as `ListObjectVersions` is
 * authorized on the bucket. The key statements name the key of the eligible records only
 * (`kmsKeyArn || registrationKmsKeyArn`); the shared key of a VAMS-created bucket stays with each consumer's
 * own KMS grant. The IAM5 entry for the object wildcards is written with `addIamNagSuppressions` when the
 * grantee is a construct, with `nagReason` or the mode's default reason.
 */
export function grantCatalogAccessToAllAssetBuckets(
    grantee: iam.IGrantable,
    mode: CatalogBucketAccessMode,
    deploymentRegion: string,
    nagReason?: string
): void {
    const records = catalogEligibleAssetBucketRecords(deploymentRegion);
    if (records.length === 0) {
        return;
    }
    // The run-time bucket access tag (#1735): an add-on role reads only, so a catalog role carries the read tag
    // whatever its mode; a run-time bucket's policy does not admit it to write. No-op with the switch off.
    const granteeRole =
        grantee.grantPrincipal instanceof iam.Role
            ? grantee.grantPrincipal
            : (grantee as { role?: iam.IRole }).role;
    tagRuntimeBucketAccess(granteeRole, "read");
    // A mode that writes also carries the tag its add-on contribution gives it (#3315, the add-on lane of
    // common/addonRuntimeBucketAccess.ts): the bucket policy the administrator applies admits it to write the
    // add-on's own folders only. A read-only mode has no entry, so it gets no such tag.
    for (const { tagKey, tagValue } of addonTagsOfGrantMode(mode)) {
        tagRuntimeBucketAddonAccess(granteeRole, tagKey, tagValue);
    }
    const write = mode === "catalogWrite" || mode === "catalogStage" || mode === "catalogRos2Stage";
    const deletesVersions = mode === "catalogWrite";
    const listVersions = mode !== "queryRead";
    const bucketActions = ["s3:ListBucket", "s3:GetBucketLocation"];
    if (listVersions) bucketActions.push("s3:ListBucketVersions");
    if (deletesVersions)
        bucketActions.push("s3:GetBucketVersioning", "s3:GetEncryptionConfiguration");

    const principal = grantee.grantPrincipal;
    principal.addToPrincipalPolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: bucketActions,
            resources: records.map((record) => record.bucket.bucketArn),
        })
    );
    principal.addToPrincipalPolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["s3:GetObject", "s3:GetObjectVersion"],
            resources: records.map((record) => record.bucket.arnForObjects("*")),
        })
    );
    if (write) {
        // catalogStage (the extractor Lambda and the Fargate job, which parse untrusted files) writes only the
        // staged parts, which the handlers put under `.vams-catalog/tables/<table>/<run>/`; the other write modes keep
        // the whole `.vams-catalog/` segment (the commit also writes the file index and copies, the prune deletes).
        const catalogSegment =
            mode === "catalogStage"
                ? `/${CATALOG_FOLDER_NAME}/tables/*`
                : mode === "catalogRos2Stage"
                ? `/${CATALOG_FOLDER_NAME}/ros2/*`
                : `/${CATALOG_FOLDER_NAME}/*`;
        const catalogObjects = records.map((record) =>
            record.bucket.arnForObjects(`${catalogBasePrefix(record.prefix)}*${catalogSegment}`)
        );
        principal.addToPrincipalPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                // PutObjectAcl: VAMS sets the bucket-owner-full-control ACL on every asset bucket write, and S3
                // requires PutObjectAcl for a request that carries x-amz-acl. The condition allows that one ACL
                // only, so the role can never make a catalog object public or readable by another account.
                // Scoped to the registration's base prefix (the bucket root when it has none).
                actions: ["s3:PutObject", "s3:PutObjectAcl"],
                resources: catalogObjects,
                conditions: { StringEquals: { "s3:x-amz-acl": CATALOG_OBJECT_ACL } },
            })
        );
        principal.addToPrincipalPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                // AbortMultipartUpload: a failed multipart write must be able to remove its own parts.
                actions: [
                    ...(deletesVersions ? ["s3:DeleteObjectVersion"] : []),
                    "s3:AbortMultipartUpload",
                ],
                resources: catalogObjects,
            })
        );
    }

    const keyArns = Array.from(
        new Set(
            records
                .map((record) => record.kmsKeyArn || record.registrationKmsKeyArn)
                .filter((keyArn): keyArn is string => !!keyArn)
        )
    );
    if (keyArns.length > 0) {
        principal.addToPrincipalPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: write
                    ? ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"]
                    : ["kms:Decrypt", "kms:DescribeKey"],
                resources: keyArns,
                // The bucket keys are used only through Amazon S3 (Athena's reads too, by forward access session).
                conditions: { StringLike: { "kms:ViaService": "s3.*" } },
            })
        );
    }

    if (Construct.isConstruct(grantee)) {
        const appliesTo = [
            { regex: "/^Resource::<.*Bucket.*\\.Arn>/\\*$/g" },
            { regex: "/^Resource::arn:[a-z-]+:s3:::[^/\\*?]+/\\*$/g" },
        ];
        if (write) {
            appliesTo.push(
                // The base prefix is literal (no `*` or `?`), so a wildcard prefix stays a finding.
                {
                    regex: "/^Resource::<.*Bucket.*\\.Arn>/(?:[^\\*?]+/)?\\*/\\.vams-catalog/(?:tables/|ros2/)?\\*$/g",
                },
                {
                    regex: "/^Resource::arn:[a-z-]+:s3:::[^/\\*?]+/(?:[^\\*?]+/)?\\*/\\.vams-catalog/(?:tables/|ros2/)?\\*$/g",
                }
            );
        }
        addIamNagSuppressions(grantee as Construct, [
            {
                id: "AwsSolutions-IAM5",
                reason:
                    nagReason ??
                    (write ? CATALOG_ACCESS_WRITE_NAG_REASON : CATALOG_ACCESS_READ_NAG_REASON),
                appliesTo,
            },
        ]);
    }
}

/**
 * Suppresses AwsSolutions-IAM5 on the object ARN of each configured external asset bucket, on the
 * IAM resources under `scope`. For a construct that suppresses the stack-reference object ARN in its
 * own entry; `suppressCdkNagErrorsByGrantReadWrite()` already covers both forms.
 *
 * The two grant helpers above grant on every registered asset bucket. For the bucket this deployment
 * creates, the object ARN is a stack reference (`<...Bucket...Arn>/*`); for an imported external bucket
 * it is the configured literal, `arn:<partition>:s3:::<bucket>/*`. Each entry is one such ARN,
 * matched exactly, so a grant on any other bucket, or on a bucket wildcard, stays a finding. The
 * partition comes from the configured ARN, so the same entry holds in every partition. No-op when no
 * external bucket is configured.
 */
export function suppressCdkNagExternalAssetBucketObjects(scope: IConstruct): void {
    const objectArnFindings = Array.from(
        new Set(
            s3AssetBuckets
                .getS3AssetBucketRecords()
                .map((record) => record.bucket.bucketArn)
                .filter((bucketArn) => !Token.isUnresolved(bucketArn))
                .map((bucketArn) => `Resource::${bucketArn}/*`)
        )
    );
    if (objectArnFindings.length === 0) {
        return;
    }
    addIamNagSuppressions(scope, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Object ARNs of the configured external asset buckets: a bucket grant covers its " +
                "objects, and Amazon S3 expresses that only as the bucket ARN plus a key wildcard.",
            appliesTo: objectArnFindings,
        },
    ]);
}

/**
 * Remove a temporary directory that carried a secret into a CDK code asset.
 *
 * `lambda.Code.fromAsset()` stages its source into the cloud assembly while the construct is being
 * created, so by the time the Function exists the staged copy is what will be uploaded and the source
 * directory has no further purpose. Left behind it is a cleartext credential on the build host, one
 * per synth: over a thousand such directories accumulated on a single developer machine, and a CI
 * runner keeps them for the life of its workspace.
 *
 * Failure to remove it is deliberately NOT fatal. This runs during synth of a stack that is otherwise
 * complete and correct, and on Windows a directory can be transiently locked by an indexer or a virus
 * scanner; aborting the deployment over a temp-file cleanup would trade a small exposure for a total
 * outage. The warning names the path so it can be removed by hand.
 */
export function discardStagedSecretAsset(assetDir: string) {
    try {
        rmSync(assetDir, { recursive: true, force: true });
    } catch (err) {
        console.warn(
            `Warning: could not remove the temporary secret asset directory ${assetDir}. It holds ` +
                `the credential in cleartext — delete it by hand. (${err})`
        );
    }
}

/**
 * The SSM parameter ARNs the OpenSearch schema-deploy custom resource is allowed to write.
 *
 * Exactly the three parameters `schemaDeploy/deployschema.ts` issues `PutParameterCommand` for — the
 * domain endpoint and the two index names. It reads nothing, so no Get action is granted.
 *
 * Two details this encodes so neither construct has to:
 *
 *  - The configured names carry a LEADING SLASH and `IAMArn(...).ssm` already supplies the separator
 *    after `parameter`, so the slash is stripped. `parameter//name` matches nothing, which would leave
 *    a grant that authorizes no parameter at all and a schema deploy that fails at the first write.
 *  - A name that is unset is SKIPPED rather than dereferenced. `getConfig()` always sets all three, but
 *    a construct that throws a TypeError on a partial config breaks every test harness that builds one
 *    by hand — and a grant for a parameter the handler was not given is not needed anyway, because the
 *    handler only writes the names passed into its resource properties.
 */
export function schemaDeploySsmParameterArns(config: Config.Config): string[] {
    return [
        config.openSearchDomainEndpointSSMParam,
        config.openSearchAssetIndexNameSSMParam,
        config.openSearchFileIndexNameSSMParam,
    ]
        .filter((param): param is string => typeof param === "string" && param.length > 0)
        .map((param) => IAMArn(param.replace(/^\/+/, "")).ssm);
}
