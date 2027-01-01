/* eslint-disable @typescript-eslint/no-unused-vars */
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as iam from "aws-cdk-lib/aws-iam";
import * as cdk from "aws-cdk-lib";
import * as fs from "fs";
import * as path from "path";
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
    SEED_USER_LIST_KEY_TIME,
} from "../../../helper/seedCustomResource";
import { Construct } from "constructs";
import { Config } from "../../../../config/config";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { NagSuppressions } from "cdk-nag";
import { kmsKeyPolicyStatementGenerator } from "../../../helper/security";
import { addonAdminDefaultConstraints } from "../../addon/addonDefaultConstraints";
import { SYSTEM_USER_ID } from "../../../../common/systemIdentity";

export interface DynamoDbAuthDefaultsAdminConstructStackProps extends cdk.StackProps {
    customResourceRole: iam.Role;
    lambdaCommonBaseLayer: LayerVersion;
    storageResources: storageResources;
    config: Config;
}

/** Warning ID for an external OAuth MFA scope configured while the external MFA hook is unchanged. */
export const EXTERNAL_OAUTH_MFA_HOOK_WARNING_ID = "VAMS:AuthDefaults:externalOAuthMfaHookDefault";

/** The MFA hook the authorizer Lambda bundles (`authFunctions.ts` packages `backend/backend`). */
export const MFA_HOOK_SOURCE_PATH = path.join(
    __dirname,
    "../../../../../backend/backend/customConfigCommon/customAuthClaimsCheck.py"
);

/**
 * True when the external OAuth slot of `customMFATokenScopeCheckOverride` holds only the shipped
 * `mfaLoginEnabled = False`. The slot is the block after the three-line banner naming
 * "ADD CUSTOM EXTERNAL OAUTH IDP LOGIC", up to the next all-`#` line; comments and blank lines are
 * ignored. A missing banner or an unterminated slot counts as customized.
 */
export function isExternalMfaHookDefault(source: string): boolean {
    const lines = source.replace(/\r/g, "").split("\n");
    const isHashRow = (line: string) => /^#+$/.test(line.trim());
    const banner = lines.findIndex((line) => line.includes("ADD CUSTOM EXTERNAL OAUTH IDP LOGIC"));
    if (banner < 0) {
        return false;
    }
    const slotStart = lines.findIndex((line, i) => i > banner && isHashRow(line));
    if (slotStart < 0) {
        return false;
    }
    const slotEnd = lines.findIndex((line, i) => i > slotStart && isHashRow(line));
    if (slotEnd < 0) {
        return false;
    }
    const code = lines
        .slice(slotStart + 1, slotEnd)
        .map((line) => line.trim())
        .filter((line) => line !== "" && !line.startsWith("#"));
    return code.length === 1 && code[0] === "mfaLoginEnabled = False";
}

/** Reads the bundled MFA hook; an unreadable file counts as customized. */
function bundledExternalMfaHookIsDefault(): boolean {
    try {
        return isExternalMfaHookDefault(fs.readFileSync(MFA_HOOK_SOURCE_PATH, "utf8"));
    } catch {
        return false;
    }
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
export class DynamoDbAuthDefaultsAdminConstructStack extends Construct {
    constructor(
        parent: Construct,
        name: string,
        props: DynamoDbAuthDefaultsAdminConstructStackProps
    ) {
        super(parent, name);

        const roleNameAdmin = "admin";
        const roleNameIDCleanAdmin = "admin";

        const awsSdkCallRoleAdmin: AwsSdkCall = {
            service: "DynamoDB",
            action: "putItem",
            parameters: {
                TableName: props.storageResources.dynamo.rolesStorageTable.tableName,
                Item: {
                    roleName: {
                        S: roleNameAdmin,
                    },
                    description: {
                        S: "System Administrator",
                    },
                    id: {
                        S: `initial_${roleNameIDCleanAdmin}_role_creation`,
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
                    `_${roleNameIDCleanAdmin}initialization`
            ),
        };

        //Deploy custom resources to tables
        new AwsCustomResource(this, `rolesStorageTable_${roleNameIDCleanAdmin}CustomResource`, {
            onCreate: awsSdkCallRoleAdmin,
            onUpdate: awsSdkCallRoleAdmin,
            role: props.customResourceRole,
            serviceTimeout: SEED_CUSTOM_RESOURCE_SERVICE_TIMEOUT,
        });

        // The seeded role above is written with mfaRequired false, and user pool MFA is optional, so
        // the administrator account reaches every administrative route with a password alone until MFA
        // is enrolled for it. Reported only when Amazon Cognito holds that password: with an external
        // OAuth IDP the second factor belongs to the provider, and the MFA claim the authorizer
        // resolves is always false there, which makes an mfaRequired role inactive rather than safer.
        if (props.config.app.authProvider.useCognito.enabled) {
            cdk.Annotations.of(this).addWarningV2(
                "VAMS:AuthDefaults:bootstrapAdminMfaNotRequired",
                `The seeded "${roleNameAdmin}" role is created with mfaRequired false, so the ` +
                    `bootstrap administrator "${props.config.app.adminUserId}" is not MFA ` +
                    `protected. This role is rewritten when a release or a configuration change changes the seed, so change it by ` +
                    `registering an MFA factor for that user and setting mfaRequired on a separate ` +
                    `role that carries the administrative permissions.`
            );
        }

        // An MFA scope makes the external OAuth login page offer "Log in with MFA", but the
        // authorizer resolves the MFA claim through the hook's external OAuth slot, which ships
        // reporting false, so roles marked mfaRequired stay inactive for those users.
        const externalOAuth = props.config.app.authProvider.useExternalOAuthIdp;
        const mfaScope = externalOAuth?.idpAuthProviderScopeMfa;
        if (
            externalOAuth?.enabled &&
            mfaScope &&
            mfaScope !== "undefined" &&
            mfaScope.trim() !== "" &&
            bundledExternalMfaHookIsDefault()
        ) {
            cdk.Annotations.of(this).addWarningV2(
                EXTERNAL_OAUTH_MFA_HOOK_WARNING_ID,
                `app.authProvider.useExternalOAuthIdp.idpAuthProviderScopeMfa is set, so the login ` +
                    `page offers "Log in with MFA", but the external OAuth slot of ` +
                    `customMFATokenScopeCheckOverride in ` +
                    `backend/backend/customConfigCommon/customAuthClaimsCheck.py still returns ` +
                    `false, so roles marked mfaRequired never apply to external OAuth users. ` +
                    `Implement that slot; see developer/security.md#authentication-override-hooks ` +
                    `in the VAMS documentation.`
            );
        }

        const awsSdkCallUserRolesSystem: AwsSdkCall = {
            service: "DynamoDB",
            action: "putItem",
            parameters: {
                TableName: props.storageResources.dynamo.userRolesStorageTable.tableName,
                Item: {
                    userId: {
                        S: SYSTEM_USER_ID,
                    },
                    roleName: {
                        S: roleNameAdmin,
                    },
                    createdOn: {
                        S: AUTH_DEFAULTS_SEED_TIMESTAMP,
                    },
                    object__type: {
                        S: "userRole",
                    },
                    // Keys of the user-role listing index (backend/common/userRoleListing.py).
                    allListPartition: {
                        S: "userRole",
                    },
                    userListKey: {
                        S: `${SEED_USER_LIST_KEY_TIME}#${SYSTEM_USER_ID}`,
                    },
                },
                // A row that already carries its listing key keeps it: the user's key is the one its
                // other rows share, and a re-put with the seed key would split the user in the index.
                // The key's time part never changes (SEED_USER_LIST_KEY_TIME), and the listing moves a
                // seeded user whose other rows carry another key onto one.
                ConditionExpression: "attribute_not_exists(userListKey)",
            },
            ignoreErrorCodesMatching: "ConditionalCheckFailedException",
            physicalResourceId: PhysicalResourceId.of(
                props.storageResources.dynamo.userRolesStorageTable.tableName +
                    `_SystemUserInitialization`
            ),
        };

        new AwsCustomResource(this, `userRolesStorageTable_SystemUserCustomResource`, {
            onCreate: awsSdkCallUserRolesSystem,
            onUpdate: awsSdkCallUserRolesSystem,
            role: props.customResourceRole,
            serviceTimeout: SEED_CUSTOM_RESOURCE_SERVICE_TIMEOUT,
        });

        const awsSdkCallUserRolesAdmin: AwsSdkCall = {
            service: "DynamoDB",
            action: "putItem",
            parameters: {
                TableName: props.storageResources.dynamo.userRolesStorageTable.tableName,
                Item: {
                    userId: {
                        S: props.config.app.adminUserId,
                    },
                    roleName: {
                        S: roleNameAdmin,
                    },
                    createdOn: {
                        S: AUTH_DEFAULTS_SEED_TIMESTAMP,
                    },
                    object__type: {
                        S: "userRole",
                    },
                    // Keys of the user-role listing index (backend/common/userRoleListing.py).
                    allListPartition: {
                        S: "userRole",
                    },
                    userListKey: {
                        S: `${SEED_USER_LIST_KEY_TIME}#${props.config.app.adminUserId}`,
                    },
                },
                // A row that already carries its listing key keeps it: the user's key is the one its
                // other rows share, and a re-put with the seed key would split the user in the index.
                // The key's time part never changes (SEED_USER_LIST_KEY_TIME), and the listing moves a
                // seeded user whose other rows carry another key onto one.
                ConditionExpression: "attribute_not_exists(userListKey)",
            },
            ignoreErrorCodesMatching: "ConditionalCheckFailedException",
            physicalResourceId: PhysicalResourceId.of(
                props.storageResources.dynamo.userRolesStorageTable.tableName +
                    `_${roleNameIDCleanAdmin}initialization`
            ),
        };

        new AwsCustomResource(this, `userRolesStorageTable_${roleNameIDCleanAdmin}CustomResource`, {
            onCreate: awsSdkCallUserRolesAdmin,
            onUpdate: awsSdkCallUserRolesAdmin,
            role: props.customResourceRole,
            serviceTimeout: SEED_CUSTOM_RESOURCE_SERVICE_TIMEOUT,
        });

        const adminInitialConstraints = [
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: "initial_admin_allow_all_web_paths",
                },
                constraintId: {
                    S: "initial_admin_allow_all_web_paths",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: "all_web_paths",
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
                    S: "Allow GET/PUT/POST/DELETE on all Web Paths for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-web-paths",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-web-paths",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-web-paths",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-web-paths",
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
                    S: "admin-allow-all-web-paths",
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
                    S: "initial_admin_allow_all_apis",
                },
                constraintId: {
                    S: "initial_admin_allow_all_apis",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "route__path",
                                },
                                id: {
                                    S: "all_api_paths",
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
                    S: "Allow GET/PUT/POST/DELETE on all API paths for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-apis",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-apis",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-apis",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-apis",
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
                    S: "admin-allow-all-apis",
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
                    S: "initial_admin_allow_all_databases",
                },
                constraintId: {
                    S: "initial_admin_allow_all_databases",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: "all_databases",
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
                    S: "Allow GET/PUT/POST/DELETE on all databases for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-databases",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-databases",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-databases",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-databases",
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
                    S: "admin-allow-all-databases",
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
                    S: "initial_admin_allow_all_assets",
                },
                constraintId: {
                    S: "initial_admin_allow_all_assets",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: "all_assets",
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
                    S: "Allow GET/PUT/POST/DELETE on all assets for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-assets",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-assets",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-assets",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-assets",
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
                    S: "admin-allow-all-assets",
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
                    S: "initial_admin_allow_all_pipelines",
                },
                constraintId: {
                    S: "initial_admin_allow_all_pipelines",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: "all_pipelines",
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
                    S: "Allow GET/PUT/POST/DELETE on all pipelines for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-pipelines",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-pipelines",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-pipelines",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-pipelines",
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
                    S: "admin-allow-all-pipelines",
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
                    S: "initial_admin_allow_all_workflows",
                },
                constraintId: {
                    S: "initial_admin_allow_all_workflows",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: "all_workflows",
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
                    S: "Allow GET/PUT/POST/DELETE on all workflows for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-workflows",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-workflows",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-workflows",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-workflows",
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
                    S: "admin-allow-all-workflows",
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
                    S: "initial_admin_allow_all_metadataschemas",
                },
                constraintId: {
                    S: "initial_admin_allow_all_metadataschemas",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: "all_metadataschemas",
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
                    S: "Allow GET/PUT/POST/DELETE on all metadataSchemas for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-metadataschemas",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-metadataschemas",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-metadataschemas",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-metadataschemas",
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
                    S: "admin-allow-all-metadataschemas",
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
                    S: "initial_admin_allow_all_tags",
                },
                constraintId: {
                    S: "initial_admin_allow_all_tags",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "tagName",
                                },
                                id: {
                                    S: "all_tags",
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
                    S: "Allow GET/PUT/POST/DELETE on all tags for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-tags",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-tags",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-tags",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-tags",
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
                    S: "admin-allow-all-tags",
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
                    S: "initial_admin_allow_all_tagtypes",
                },
                constraintId: {
                    S: "initial_admin_allow_all_tagtypes",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "tagTypeName",
                                },
                                id: {
                                    S: "admin_all_tagtypes",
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
                    S: "Allow GET/PUT/POST/DELETE on all tagTypes for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-tagtypes",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-tagtypes",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-tagtypes",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-tagtypes",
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
                    S: "admin-allow-all-tagtypes",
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
                    S: "initial_admin_allow_all_roles",
                },
                constraintId: {
                    S: "initial_admin_allow_all_roles",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "roleName",
                                },
                                id: {
                                    S: "all_roles",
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
                    S: "Allow GET/PUT/POST/DELETE on all roles for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-roles",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-roles",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-roles",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-roles",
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
                    S: "admin-allow-all-roles",
                },
                objectType: {
                    S: "role",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: "initial_admin_allow_all_userroles",
                },
                constraintId: {
                    S: "initial_admin_allow_all_userroles",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "roleName",
                                },
                                id: {
                                    S: "admin_all_userroles",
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
                    S: "Allow GET/PUT/POST/DELETE on all userRoles for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-userroles",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-userroles",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-userroles",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-userroles",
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
                    S: "admin-allow-all-userroles",
                },
                objectType: {
                    S: "userRole",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: "initial_admin_allow_all_complianceschemas",
                },
                constraintId: {
                    S: "initial_admin_allow_all_complianceschemas",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "complianceSchemaName",
                                },
                                id: {
                                    S: "admin_all_complianceschemas",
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
                    S: "Allow GET/PUT/POST/DELETE on all compliance schemas for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-complianceschemas",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-complianceschemas",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-complianceschemas",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-complianceschemas",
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
                    S: "admin-allow-all-complianceschemas",
                },
                objectType: {
                    S: "complianceSchema",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: "initial_admin_allow_all_complianceevaluations",
                },
                constraintId: {
                    S: "initial_admin_allow_all_complianceevaluations",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: "admin_all_complianceevaluations",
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
                    S: "Allow GET/PUT/POST/DELETE on all compliance evaluations for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-complianceevaluations",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-complianceevaluations",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-complianceevaluations",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-complianceevaluations",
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
                    S: "admin-allow-all-complianceevaluations",
                },
                objectType: {
                    S: "complianceEvaluation",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: "initial_admin_allow_all_compliancecascades",
                },
                constraintId: {
                    S: "initial_admin_allow_all_compliancecascades",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "cascadeId",
                                },
                                id: {
                                    S: "admin_all_compliancecascades",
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
                    S: "Allow GET/PUT/POST/DELETE on all compliance cascades for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-compliancecascades",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-compliancecascades",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-compliancecascades",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-compliancecascades",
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
                    S: "admin-allow-all-compliancecascades",
                },
                objectType: {
                    S: "complianceCascade",
                },
            },
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: "initial_admin_allow_all_compliancebindings",
                },
                constraintId: {
                    S: "initial_admin_allow_all_compliancebindings",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "databaseId",
                                },
                                id: {
                                    S: "admin_all_compliancebindings",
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
                    S: "Allow GET/PUT/POST/DELETE on all compliance bindings for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-compliancebindings",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-compliancebindings",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-compliancebindings",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-compliancebindings",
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
                    S: "admin-allow-all-compliancebindings",
                },
                objectType: {
                    S: "complianceBinding",
                },
            },
            // Only admin is seeded for auditLog (fail-closed for every other role).
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: "initial_admin_allow_auditlog",
                },
                constraintId: {
                    S: "initial_admin_allow_auditlog",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "auditLogGroup",
                                },
                                id: {
                                    S: "admin_all_auditlog",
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
                    S: "Allow GET/PUT/POST/DELETE on all audit log groups for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-auditlog",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-auditlog",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-auditlog",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-auditlog",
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
                    S: "admin-allow-all-auditlog",
                },
                objectType: {
                    S: "auditLog",
                },
            },
            // Asset bucket registrations: the bucket listing and the bucket a database is put on.
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: "initial_admin_allow_all_buckets",
                },
                constraintId: {
                    S: "initial_admin_allow_all_buckets",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "bucketId",
                                },
                                id: {
                                    S: "admin_all_buckets",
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
                    S: "Allow GET/PUT/POST/DELETE on all asset bucket registrations for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-buckets",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-buckets",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-buckets",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-buckets",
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
                    S: "admin-allow-all-buckets",
                },
                objectType: {
                    S: "bucket",
                },
            },
            // Jobs of the core Jobs framework: the shared view (GET /jobs/all-users) for admin only.
            // Appended after the bucket item so no earlier seed resource moves.
            {
                entityType: {
                    S: "constraint",
                },
                sk: {
                    S: "initial_admin_allow_all_jobs",
                },
                constraintId: {
                    S: "initial_admin_allow_all_jobs",
                },
                criteriaAnd: {
                    L: [
                        {
                            M: {
                                field: {
                                    S: "jobId",
                                },
                                id: {
                                    S: "admin_all_jobs",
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
                    S: "Allow GET/PUT/POST/DELETE on all jobs for admin",
                },
                groupPermissions: {
                    L: [
                        {
                            M: {
                                groupId: {
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-get-all-jobs",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-put-all-jobs",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-post-all-jobs",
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
                                    S: roleNameAdmin,
                                },
                                id: {
                                    S: "admin-allow-delete-all-jobs",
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
                    S: "admin-allow-all-jobs",
                },
                objectType: {
                    S: "job",
                },
            },
            ...addonAdminDefaultConstraints(props.config, roleNameAdmin),
        ];

        let i = 0;
        for (const constraint of adminInitialConstraints) {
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
                        `${props.storageResources.dynamo.constraintsStorageTable.tableName}_initialization${roleNameIDCleanAdmin}_${i}`
                    ),
                };

                new AwsCustomResource(
                    this,
                    `constraintsStorageTable_${roleNameIDCleanAdmin}CustomResource_${i}`,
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
