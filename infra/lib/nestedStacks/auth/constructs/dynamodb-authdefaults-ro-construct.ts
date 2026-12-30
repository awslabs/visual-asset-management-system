/* eslint-disable @typescript-eslint/no-unused-vars */
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as iam from "aws-cdk-lib/aws-iam";
import * as cdk from "aws-cdk-lib";
import { storageResources } from "../../storage/storageBuilder-nestedStack";
import {
    AwsCustomResource,
    AwsSdkCall,
    PhysicalResourceId,
    PhysicalResourceIdReference,
} from "aws-cdk-lib/custom-resources";
import {
    SEED_CUSTOM_RESOURCE_SERVICE_TIMEOUT,
    AUTH_DEFAULTS_SEED_TIMESTAMP,
} from "../../../helper/seedCustomResource";
import { Construct } from "constructs";
import { Config } from "../../../../config/config";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { NagSuppressions } from "cdk-nag";
import { kmsKeyPolicyStatementGenerator } from "../../../helper/security";
import { Service } from "../../../../lib/helper/service-helper";
import * as ServiceHelper from "../../../../lib/helper/service-helper";
import {
    addonReadOnlyApiPostRouteCriteria,
    addonReadOnlyApiRouteCriteria,
    addonReadOnlyWebRouteCriteria,
} from "../../addon/addonDefaultRoutes";
import { addonReadOnlyDefaultConstraints } from "../../addon/addonDefaultConstraints";
import { SYSTEM_USER_ID } from "../../../../common/systemIdentity";

export interface DynamoDbAuthDefaultsROConstructStackProps extends cdk.StackProps {
    customResourceRole: iam.Role;
    lambdaCommonBaseLayer: LayerVersion;
    storageResources: storageResources;
    config: Config;
}

/**
 * Helper function to convert constraint data to denormalized table format
 * Creates one item per UNIQUE group/user for efficient GSI queries
 * Multiple permissions for same group are stored in the groupPermissions JSON
 */
function convertConstraintToNewFormat(constraint: any): any[] {
    const items: any[] = [];

    // Base constraint data shared across all denormalized items
    const baseConstraint = {
        name: constraint.name,
        description: constraint.description,
        objectType: constraint.objectType,
        // Convert complex fields to JSON strings
        criteriaAnd: {
            S: JSON.stringify(
                constraint.criteriaAnd?.L?.map((c: any) => ({
                    field: c.M.field.S,
                    id: c.M.id.S,
                    operator: c.M.operator.S,
                    value: c.M.value.S,
                })) || []
            ),
        },
        criteriaOr: {
            S: JSON.stringify(
                constraint.criteriaOr?.L?.map((c: any) => ({
                    field: c.M.field.S,
                    id: c.M.id.S,
                    operator: c.M.operator.S,
                    value: c.M.value.S,
                })) || []
            ),
        },
        groupPermissions: {
            S: JSON.stringify(
                constraint.groupPermissions?.L?.map((p: any) => ({
                    groupId: p.M.groupId.S,
                    id: p.M.id.S,
                    permission: p.M.permission.S,
                    permissionType: p.M.permissionType.S,
                })) || []
            ),
        },
        userPermissions: {
            S: JSON.stringify(
                constraint.userPermissions?.L?.map((p: any) => ({
                    userId: p.M.userId.S,
                    id: p.M.id.S,
                    permission: p.M.permission.S,
                    permissionType: p.M.permissionType.S,
                })) || []
            ),
        },
        dateCreated: {
            S: AUTH_DEFAULTS_SEED_TIMESTAMP,
        },
        dateModified: {
            S: AUTH_DEFAULTS_SEED_TIMESTAMP,
        },
        createdBy: {
            S: SYSTEM_USER_ID,
        },
        modifiedBy: {
            S: SYSTEM_USER_ID,
        },
    };

    // Create one item per UNIQUE groupId (not per permission)
    // Multiple permissions for same group are stored in the groupPermissions JSON
    const groupPermissions = constraint.groupPermissions?.L || [];
    const uniqueGroupIds = new Set<string>();
    for (const groupPerm of groupPermissions) {
        const groupId = groupPerm.M.groupId.S;
        if (!uniqueGroupIds.has(groupId)) {
            uniqueGroupIds.add(groupId);
            items.push({
                constraintId: {
                    S: `${constraint.constraintId.S}#group#${groupId}`,
                },
                groupId: { S: groupId }, // For GroupPermissionsIndex GSI
                ...baseConstraint,
            });
        }
    }

    // Create one item per UNIQUE userId (not per permission)
    // Multiple permissions for same user are stored in the userPermissions JSON
    const userPermissions = constraint.userPermissions?.L || [];
    const uniqueUserIds = new Set<string>();
    for (const userPerm of userPermissions) {
        const userId = userPerm.M.userId.S;
        if (!uniqueUserIds.has(userId)) {
            uniqueUserIds.add(userId);
            items.push({
                constraintId: {
                    S: `${constraint.constraintId.S}#user#${userId}`,
                },
                userId: { S: userId }, // For UserPermissionsIndex GSI
                ...baseConstraint,
            });
        }
    }

    // Safety: If no permissions exist, create one base item (shouldn't happen in practice)
    if (items.length === 0) {
        items.push({
            constraintId: constraint.constraintId,
            ...baseConstraint,
        });
    }

    return items;
}

/**
 * Deploys Auth Defaults to DynamoDB tables
 */
export class DynamoDbAuthDefaultsROConstructStack extends Construct {
    constructor(parent: Construct, name: string, props: DynamoDbAuthDefaultsROConstructStackProps) {
        super(parent, name);

        const roleName = "basicReadOnly";
        const roleNameIDClean = "basicro";

        const awsSdkCallRoleRo: AwsSdkCall = {
            service: "DynamoDB",
            action: "putItem",
            parameters: {
                TableName: props.storageResources.dynamo.rolesStorageTable.tableName,
                Item: {
                    roleName: {
                        S: roleName,
                    },
                    description: {
                        S: "Basic Read-Only User - Read access to all databases, assets, pipelines, workflows, and metadata schemas",
                    },
                    id: {
                        S: `initial_${roleNameIDClean}_role_creation`,
                    },
                    source: {
                        S: "INTERNAL_SYSTEM",
                    },
                    createdOn: {
                        S: AUTH_DEFAULTS_SEED_TIMESTAMP,
                    },
                    mfaRequired: {
                        BOOL: false,
                    },
                },
                //ConditionExpression: "attribute_not_exists(id)",
            },
            physicalResourceId: PhysicalResourceId.of(
                props.storageResources.dynamo.rolesStorageTable.tableName +
                    `_${roleNameIDClean}initialization`
            ),
        };

        //Deploy custom resources to tables
        new AwsCustomResource(this, `rolesStorageTable_${roleNameIDClean}CustomResource`, {
            onCreate: awsSdkCallRoleRo,
            onUpdate: awsSdkCallRoleRo,
            role: props.customResourceRole,
            serviceTimeout: SEED_CUSTOM_RESOURCE_SERVICE_TIMEOUT,
        });

        const initialConstraints = [
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_web_paths_get`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_web_paths_get`,
                },
                criteriaOr: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `1_${roleNameIDClean}_web_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/assets",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `3_${roleNameIDClean}_web_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/databases",
                                },
                            },
                        },
                        // {
                        //     M: {
                        //         field: {
                        //             S: "route__path",
                        //         },
                        //         id: {
                        //             S: `4_${roleNameIDClean}_web_paths`,
                        //         },
                        //         operator: {
                        //             S: "starts_with",
                        //         },
                        //         value: {
                        //             S: "/metadataschema",
                        //         },
                        //     },
                        // },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `5_${roleNameIDClean}_web_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/pipelines",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `6_${roleNameIDClean}_web_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/search",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `7_${roleNameIDClean}_web_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/workflows",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `7a_${roleNameIDClean}_web_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/executions",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `8_${roleNameIDClean}_web_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/auth/api-keys", //API key management page (user self-service mode)
                                },
                            },
                        },
                        ...zipDownloadReadOnlyWebRouteCriteria(props.config, roleNameIDClean),
                        ...addonReadOnlyWebRouteCriteria(props.config, roleNameIDClean),
                    ],
                },
                description: {
                    S: "Allow GET on Web Paths for basic user read only",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-web-paths`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-get-web-paths`,
                },
                objectType: {
                    S: "web",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_get_apis`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_get_apis`,
                },
                criteriaOr: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `0_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/secure-config", //Technically not needed as no authorization but including anyway
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `1_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/api/amplify-config", //Technically not needed as no authorization but including anyway
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `2_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/auth/routes", //Prefix also authorizes GET /auth/routes/api and /auth/routes/api/allowed (API route listing; these DO enforce authorization)
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `2a_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/auth/loginProfile", //Technically not needed as no authorization currently but including anyway (auth is based on authenticated user)
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `3_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/asset-links",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `4_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/comments",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `5_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/database",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `6_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/assets",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `7_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/metadata",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `7_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/metadataschema",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `8_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/pipelines",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `9_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/search",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `10_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/subscriptions",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `11_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/check-subscription",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `12_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/tags",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `13_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/tag-types",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `15_${roleNameIDClean}_api_paths`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/workflows",
                                },
                            },
                        },
                        ...addonReadOnlyApiRouteCriteria(props.config, roleNameIDClean),
                    ],
                },
                description: {
                    S: "Allow GET on API Paths for basic user read only",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-apis`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-get-apis`,
                },
                objectType: {
                    S: "api",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_deny_execution_logs`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_deny_execution_logs`,
                },
                criteriaOr: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `0_${roleNameIDClean}_execution_logs`,
                                },
                                operator: {
                                    S: "ends_with",
                                },
                                value: {
                                    S: "/logs",
                                },
                            },
                        },
                    ],
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `1_${roleNameIDClean}_execution_logs`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/workflows/executions/", //Scopes the /logs suffix to the execution logs route; "logs" is a legal pipeline/workflow/template/database/asset id
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Withhold the administrative execution logs route. A deny overrides the broader GET allow on /workflows.",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-deny-execution-logs`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "deny",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-deny-execution-logs`,
                },
                objectType: {
                    S: "api",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_post_apis`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_post_apis`,
                },
                criteriaOr: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `0_${roleNameIDClean}_api_paths_post`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/auth/routes", //Prefix also authorizes GET /auth/routes/api and /auth/routes/api/allowed (API route listing; these DO enforce authorization)
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `1_${roleNameIDClean}_api_paths_post`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/search",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `2_${roleNameIDClean}_api_paths_post`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/check-subscription",
                                },
                            },
                        },
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `3_${roleNameIDClean}_api_paths_post`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    // The web app POSTs this on every sign-in to record the user's
                                    // email and last-login. The GET is granted by the read-only
                                    // constraint above; without the POST the write is denied and the
                                    // user row never receives an email address.
                                    S: "/auth/loginProfile",
                                },
                            },
                        },
                        ...addonReadOnlyApiPostRouteCriteria(props.config, roleNameIDClean),
                    ],
                },
                description: {
                    S: "Allow POST on API Paths for basic user read only - these are for APIs that are still considered non-mutating but use POST for additional params",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-post-apis`,
                                },
                                permission: {
                                    S: "POST",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-post-apis`,
                },
                objectType: {
                    S: "api",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_download_api`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_download_api`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `0_${roleNameIDClean}_api_paths_download`,
                                },
                                operator: {
                                    S: "equals",
                                },
                                value: {
                                    // The one route, whatever its path parameters are: a suffix
                                    // match would also reach a write route whose last segment is
                                    // a parameter set to "download".
                                    S: "/database/[^/]+/assets/[^/]+/download",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow POST on the file download route for basic user read only - the file viewers and the download action request a file through it, and the request body names the file and version",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-download-api`,
                                },
                                permission: {
                                    S: "POST",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-download-api`,
                },
                objectType: {
                    S: "api",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_all_databases`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_all_databases`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: `${roleNameIDClean}_all_databases`,
                                },
                                operator: {
                                    S: "contains",
                                },
                                value: {
                                    S: ".*",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow GET on all databases for basic read only",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-all-databases`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-all-databases`,
                },
                objectType: {
                    S: "database",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_all_assets`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_all_assets`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: `${roleNameIDClean}_all_assets`,
                                },
                                operator: {
                                    S: "contains",
                                },
                                value: {
                                    S: ".*",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow GET on all assets for basic read only",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-all-assets`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-all-assets`,
                },
                objectType: {
                    S: "asset",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_get_pipelines`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_get_pipelines`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: `${roleNameIDClean}_all_pipelines`,
                                },
                                operator: {
                                    S: "contains",
                                },
                                value: {
                                    S: ".*",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow GET on all pipelines for basic read only user",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-all-pipelines`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-all-pipelines`,
                },
                objectType: {
                    S: "pipeline",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_all_workflows`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_all_workflows`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: `${roleNameIDClean}_all_workflows`,
                                },
                                operator: {
                                    S: "contains",
                                },
                                value: {
                                    S: ".*",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow GET on all workflows for basic user read-only",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-all-workflows`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-all-workflows`,
                },
                objectType: {
                    S: "workflow",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_all_metadataschemas`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_all_metadataschemas`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: `${roleNameIDClean}_all_metadataschemas`,
                                },
                                operator: {
                                    S: "contains",
                                },
                                value: {
                                    S: ".*",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow GET on all metadataSchemas for basic read only user",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-all-metadataschemas`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-all-metadataschemas`,
                },
                objectType: {
                    S: "metadataSchema",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_all_tags`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_all_tags`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "tagName",
                                },
                                id: {
                                    S: `${roleNameIDClean}_all_tags`,
                                },
                                operator: {
                                    S: "contains",
                                },
                                value: {
                                    S: ".*",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow GET on all tags for basic read only user",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-all-tags`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-all-tags`,
                },
                objectType: {
                    S: "tag",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_all_tagtypes`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_all_tagtypes`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "tagTypeName",
                                },
                                id: {
                                    S: `${roleNameIDClean}_all_tagtypes`,
                                },
                                operator: {
                                    S: "contains",
                                },
                                value: {
                                    S: ".*",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow GET on all tagTypes for basic read only user",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-all-tagtypes`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-all-tagtypes`,
                },
                objectType: {
                    S: "tagType",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_user_api_keys`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_user_api_keys`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `${roleNameIDClean}_user_api_keys_path`,
                                },
                                operator: {
                                    S: "starts_with",
                                },
                                value: {
                                    S: "/auth/user/api-keys", //User self-service API key management (restricted server-side to the user's own keys)
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow self-service API key management (own keys only) for basic read only user",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-user-api-keys-get`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-user-api-keys-post`,
                                },
                                permission: {
                                    S: "POST",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-user-api-keys-put`,
                                },
                                permission: {
                                    S: "PUT",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-user-api-keys-delete`,
                                },
                                permission: {
                                    S: "DELETE",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-user-api-keys`,
                },
                objectType: {
                    S: "api",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_export_api`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_export_api`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `0_${roleNameIDClean}_api_paths_export`,
                                },
                                operator: {
                                    S: "equals",
                                },
                                value: {
                                    // The one route, whatever its path parameters are: a suffix
                                    // match would also reach a write route whose last segment is
                                    // a parameter set to "export".
                                    S: "/database/[^/]+/assets/[^/]+/export",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow POST on the asset export route for basic user read only - the export lists the asset tree, its metadata and its files and can sign download links for them; the request body carries the export options and it changes nothing",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-export-api`,
                                },
                                permission: {
                                    S: "POST",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-export-api`,
                },
                objectType: {
                    S: "api",
                },
            },
            // Last of the core items: the custom resource ids are index-based, so a core item
            // added here moves no earlier core resource (only the add-on items after it).
            // Read of every asset bucket registration. The role holds no route that lists buckets,
            // so it changes nothing today; a route granted later lists every bucket, as for admin.
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_all_buckets`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_all_buckets`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "bucketId",
                                },
                                id: {
                                    S: `${roleNameIDClean}_all_buckets`,
                                },
                                operator: {
                                    S: "contains",
                                },
                                value: {
                                    S: ".*",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow GET on all asset bucket registrations for basic read only",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-get-all-buckets`,
                                },
                                permission: {
                                    S: "GET",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-all-buckets`,
                },
                objectType: {
                    S: "bucket",
                },
            },
            // Appended after the bucket item for the same index-based reason. Unsubscribing yourself
            // from an asset's notifications: the route removes only the caller's own entry and also
            // needs GET on the asset. The role holds no POST /subscriptions, so it cannot subscribe.
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: `initial_${roleNameIDClean}_allow_unsubscribe_api`,
                },
                constraintId: {
                    S: `initial_${roleNameIDClean}_allow_unsubscribe_api`,
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: `0_${roleNameIDClean}_api_paths_unsubscribe`,
                                },
                                operator: {
                                    S: "equals",
                                },
                                value: {
                                    S: "/unsubscribe",
                                },
                            },
                        },
                    ],
                },
                description: {
                    S: "Allow DELETE on /unsubscribe for basic read only - users unsubscribe themselves from asset notifications",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleName,
                                },
                                id: {
                                    S: `${roleNameIDClean}-allow-unsubscribe-api`,
                                },
                                permission: {
                                    S: "DELETE",
                                },
                                permissionType: {
                                    S: "allow",
                                },
                            },
                        },
                    ],
                },
                name: {
                    S: `${roleNameIDClean}-allow-unsubscribe-api`,
                },
                objectType: {
                    S: "api",
                },
            },
            // Appended after the unsubscribe item for the same index-based reason, and only with
            // Download as Zip on.
            ...zipDownloadReadOnlyConstraints(props.config, roleName, roleNameIDClean),
            ...addonReadOnlyDefaultConstraints(props.config, roleName, roleNameIDClean),
        ];

        let i = 0;
        for (const constraint of initialConstraints) {
            // Convert to denormalized table format (returns array of items)
            const denormalizedItems = convertConstraintToNewFormat(constraint);

            // Create a custom resource for each denormalized item
            for (const item of denormalizedItems) {
                const awsSdkCall: AwsSdkCall = {
                    service: "DynamoDB",
                    action: "putItem",
                    parameters: {
                        TableName: props.storageResources.dynamo.constraintsStorageTable.tableName,
                        Item: item,
                        //ConditionExpression: "attribute_not_exists(constraintId)",
                    },
                    physicalResourceId: PhysicalResourceId.of(
                        `${props.storageResources.dynamo.constraintsStorageTable.tableName}_initialization${roleNameIDClean}_${i}`
                    ),
                };

                new AwsCustomResource(
                    this,
                    `constraintsStorageTable_${roleNameIDClean}CustomResource_${i}`,
                    {
                        onCreate: awsSdkCall,
                        onUpdate: awsSdkCall,
                        role: props.customResourceRole,
                        serviceTimeout: SEED_CUSTOM_RESOURCE_SERVICE_TIMEOUT,
                    }
                );
                i++;
            }
        }
    }
}

/**
 * The web route of the My Download Queue page for the seeded read-only role, with Download as Zip on
 * (`app.pipelines.useZipDownloads.enabled`), as the shipped read-only permission templates grant it.
 */
export function zipDownloadReadOnlyWebRouteCriteria(
    config: Config,
    roleNameIDClean: string
): any[] {
    if (!config.app.pipelines.useZipDownloads?.enabled) {
        return [];
    }
    return [
        {
            M: {
                field: {
                    S: "route__path",
                },
                id: {
                    S: `9_${roleNameIDClean}_web_paths`,
                },
                operator: {
                    S: "starts_with",
                },
                value: {
                    S: "/zipdownloads",
                },
            },
        },
    ];
}

/**
 * The Download as Zip API grants of the seeded read-only role, with Download as Zip on, matching the
 * shipped read-only permission templates: create, list and get own jobs on an asset, list every user's
 * jobs of an asset (`/download/zip-all-users`), request download URLs (a POST) and cancel or delete own
 * jobs; and list the caller's own jobs across assets (`GET /download/zip`). Each asset route also needs
 * GET on the asset, which the role's asset constraint decides.
 */
export function zipDownloadReadOnlyConstraints(
    config: Config,
    roleName: string,
    roleNameIDClean: string
): any[] {
    if (!config.app.pipelines.useZipDownloads?.enabled) {
        return [];
    }
    return [
        {
            entityType: {
                S: "constraint",
            },
            sk: {
                S: `initial_${roleNameIDClean}_allow_zip_downloads_api`,
            },
            constraintId: {
                S: `initial_${roleNameIDClean}_allow_zip_downloads_api`,
            },
            criteriaAnd: {
                L: [
                    {
                        M: {
                            field: {
                                S: "route__path",
                            },
                            id: {
                                S: `0_${roleNameIDClean}_api_paths_zip_downloads`,
                            },
                            operator: {
                                S: "starts_with",
                            },
                            value: {
                                S: "/database/",
                            },
                        },
                    },
                    {
                        M: {
                            field: {
                                S: "route__path",
                            },
                            id: {
                                S: `1_${roleNameIDClean}_api_paths_zip_downloads`,
                            },
                            operator: {
                                S: "contains",
                            },
                            value: {
                                S: "/download/zip",
                            },
                        },
                    },
                ],
            },
            description: {
                S: "Allow GET, POST and DELETE on the Download as Zip routes of an asset for basic read only - own jobs on assets the role can read",
            },
            groupPermissions: {
                L: [
                    {
                        M: {
                            groupId: {
                                S: roleName,
                            },
                            id: {
                                S: `${roleNameIDClean}-allow-get-zip-downloads-api`,
                            },
                            permission: {
                                S: "GET",
                            },
                            permissionType: {
                                S: "allow",
                            },
                        },
                    },
                    {
                        M: {
                            groupId: {
                                S: roleName,
                            },
                            id: {
                                S: `${roleNameIDClean}-allow-post-zip-downloads-api`,
                            },
                            permission: {
                                S: "POST",
                            },
                            permissionType: {
                                S: "allow",
                            },
                        },
                    },
                    {
                        M: {
                            groupId: {
                                S: roleName,
                            },
                            id: {
                                S: `${roleNameIDClean}-allow-delete-zip-downloads-api`,
                            },
                            permission: {
                                S: "DELETE",
                            },
                            permissionType: {
                                S: "allow",
                            },
                        },
                    },
                ],
            },
            name: {
                S: `${roleNameIDClean}-allow-zip-downloads-api`,
            },
            objectType: {
                S: "api",
            },
        },
        {
            entityType: {
                S: "constraint",
            },
            sk: {
                S: `initial_${roleNameIDClean}_allow_zip_downloads_list_api`,
            },
            constraintId: {
                S: `initial_${roleNameIDClean}_allow_zip_downloads_list_api`,
            },
            criteriaAnd: {
                L: [
                    {
                        M: {
                            field: {
                                S: "route__path",
                            },
                            id: {
                                S: `0_${roleNameIDClean}_api_paths_zip_downloads_list`,
                            },
                            operator: {
                                S: "starts_with",
                            },
                            value: {
                                S: "/download/zip",
                            },
                        },
                    },
                ],
            },
            description: {
                S: "Allow GET on /download/zip for basic read only - the caller's own Download as Zip jobs across assets",
            },
            groupPermissions: {
                L: [
                    {
                        M: {
                            groupId: {
                                S: roleName,
                            },
                            id: {
                                S: `${roleNameIDClean}-allow-get-zip-downloads-list-api`,
                            },
                            permission: {
                                S: "GET",
                            },
                            permissionType: {
                                S: "allow",
                            },
                        },
                    },
                ],
            },
            name: {
                S: `${roleNameIDClean}-allow-zip-downloads-list-api`,
            },
            objectType: {
                S: "api",
            },
        },
    ];
}
