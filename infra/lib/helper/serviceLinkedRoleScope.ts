/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";

const CREATE_SLR = "iam:CreateServiceLinkedRole";

/**
 * The service names of the Amazon EKS and Amazon EKS node group service-linked roles
 * (AWSServiceRoleForAmazonEKS and AWSServiceRoleForAmazonEKSNodegroup), as the service-linked role
 * documentation lists them. They are the same in every partition and are not the service principal
 * names of the partition's endpoint table.
 */
export const EKS_SERVICE_LINKED_ROLE_SERVICE_NAMES = [
    "eks.amazonaws.com",
    "eks-nodegroup.amazonaws.com",
];

/**
 * A policy document JSON in which `iam:CreateServiceLinkedRole` is split out of every statement that
 * carries it and granted on its own, limited by `iam:AWSServiceName` to `serviceNames`. The action
 * needs the wildcard resource; the condition is what keeps it to the named services' roles.
 */
export function scopeServiceLinkedRoleCreation(document: any, serviceNames: string[]): any {
    const statements: any[] = [];
    let found = false;
    for (const statement of document.Statement ?? []) {
        const actions: string[] = Array.isArray(statement.Action)
            ? statement.Action
            : [statement.Action];
        if (statement.Effect !== "Allow" || !actions.includes(CREATE_SLR)) {
            statements.push(statement);
            continue;
        }
        found = true;
        const rest = actions.filter((a) => a !== CREATE_SLR);
        if (rest.length > 0) {
            statements.push({ ...statement, Action: rest.length === 1 ? rest[0] : rest });
        }
        statements.push({
            Effect: "Allow",
            Action: CREATE_SLR,
            Resource: statement.Resource,
            Condition: { StringEquals: { "iam:AWSServiceName": serviceNames } },
        });
    }
    if (!found) {
        throw new Error(`Expected a statement granting ${CREATE_SLR} in the policy being scoped`);
    }
    return { ...document, Statement: statements };
}

/**
 * Limits `iam:CreateServiceLinkedRole` in `policy` to `serviceNames` when the template is synthesized,
 * after every statement CDK adds to the policy is in.
 */
export function limitServiceLinkedRoleCreation(policy: iam.Policy, serviceNames: string[]): void {
    const cfnPolicy = policy.node.defaultChild as iam.CfnPolicy;
    cfnPolicy.addPropertyOverride(
        "PolicyDocument",
        cdk.Lazy.any({
            produce: () =>
                scopeServiceLinkedRoleCreation(
                    cdk.Stack.of(policy).resolve(policy.document),
                    serviceNames
                ),
        })
    );
}
