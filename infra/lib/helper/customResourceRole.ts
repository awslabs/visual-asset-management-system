/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Stack } from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import { AwsCustomResource, AwsCustomResourceProps } from "aws-cdk-lib/custom-resources";
import { Construct } from "constructs";
import { Service } from "./service-helper";

/** Construct id of the role every `vamsAwsCustomResource` call of a stack runs as. */
export const VAMS_AWS_CUSTOM_RESOURCE_ROLE_ID = "VamsAwsCustomResourceRole";

/**
 * The one role the deploy-time AWS SDK calls (`AwsCustomResource`) of the stack that holds `scope` run as.
 *
 * The AWS CDK keeps one provider Lambda function per stack for all of its `AwsCustomResource` calls, and
 * that function runs as one role. Given a `policy`, the construct attaches a `CustomResourcePolicy`
 * (`AWS::IAM::Policy`) to that role, an IAM write at deploy time that role customization cannot report:
 * with pre-created VAMS stack roles the deploy role would need `iam:PutRolePolicy` on a role VAMS does not
 * own. A role of VAMS's own, with the statements added as part of the role, is mapped and reported like
 * every other VAMS role, so its permissions reach whoever creates the roles.
 */
export function vamsAwsCustomResourceRole(scope: Construct): iam.Role {
    const stack = Stack.of(scope);
    const existing = stack.node.tryFindChild(VAMS_AWS_CUSTOM_RESOURCE_ROLE_ID);
    if (existing) {
        return existing as iam.Role;
    }
    return new iam.Role(stack, VAMS_AWS_CUSTOM_RESOURCE_ROLE_ID, {
        assumedBy: Service("LAMBDA").Principal,
        description:
            "Runs the deploy-time AWS SDK custom resource calls of this stack (feature switch rows, " +
            "service-linked roles, cluster settings); its permissions are the statements those calls need.",
        managedPolicies: [
            iam.ManagedPolicy.fromAwsManagedPolicyName("service-role/AWSLambdaBasicExecutionRole"),
        ],
    });
}

/** Statements already on a stack's custom resource role, so a repeated call adds each only once. */
const addedStatements = new WeakMap<iam.Role, Set<string>>();

function addStatementsOnce(role: iam.Role, statements: iam.PolicyStatement[]): void {
    const stack = Stack.of(role);
    let seen = addedStatements.get(role);
    if (!seen) {
        seen = new Set();
        addedStatements.set(role, seen);
    }
    for (const statement of statements) {
        const key = JSON.stringify(stack.resolve(statement.toStatementJson()));
        if (!seen.has(key)) {
            seen.add(key);
            role.addToPrincipalPolicy(statement);
        }
    }
}

export interface VamsAwsCustomResourceProps
    extends Omit<AwsCustomResourceProps, "policy" | "role"> {
    /** What the SDK calls need, as IAM statements (scope each to its resource). */
    readonly statements: iam.PolicyStatement[];
}

/**
 * The only way VAMS creates an `AwsCustomResource`. The call runs as the stack's VAMS custom resource role
 * (`vamsAwsCustomResourceRole`) and its statements become part of that role, so under pre-created VAMS
 * stack roles they appear in the IAM policy report and no policy is written onto a role at deploy time.
 * `infra/test/security/precreatedRolesNoIamWrites.test.ts` fails a synth that attaches a policy to a
 * pre-created role, and the source guard in the same test fails a direct `new AwsCustomResource`.
 */
export function vamsAwsCustomResource(
    scope: Construct,
    id: string,
    props: VamsAwsCustomResourceProps
): AwsCustomResource {
    const { statements, ...rest } = props;
    const role = vamsAwsCustomResourceRole(scope);
    addStatementsOnce(role, statements);
    const resource = new AwsCustomResource(scope, id, { ...rest, role });
    // The call must not run before the role's permissions exist.
    resource.node.addDependency(role);
    return resource;
}
