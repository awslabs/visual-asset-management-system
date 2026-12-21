/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as cdk from "aws-cdk-lib";
import { IConstruct } from "constructs";

/** The AWS managed policy CDK attaches to the role of a function it places in a VPC. */
export const LAMBDA_VPC_ACCESS_POLICY_NAME = "service-role/AWSLambdaVPCAccessExecutionRole";

/**
 * The network interface changes `AWSLambdaVPCAccessExecutionRole` allows. Lambda makes these calls itself,
 * outside the function's execution environment; no VAMS function code calls them. The two read actions
 * the policy also allows (`ec2:DescribeNetworkInterfaces`, `ec2:DescribeSubnets`) are left out because
 * some VAMS function code calls them.
 */
export const LAMBDA_ENI_CHANGE_ACTIONS = [
    "ec2:AssignPrivateIpAddresses",
    "ec2:CreateNetworkInterface",
    "ec2:DeleteNetworkInterface",
    "ec2:UnassignPrivateIpAddresses",
];

/** Statement id of the function-code Deny. */
export const LAMBDA_ENI_DENY_SID = "DenyEniChangesByFunctionCode";

/** Construct id of the per-stack inline policy (`AWS::IAM::Policy`) that holds the function-code Deny. */
export const LAMBDA_ENI_DENY_POLICY_ID = "LambdaEniChangesDeniedToFunctionCode";

/** Denies the network interface changes to calls made by Lambda function code. */
export function lambdaEniCodeDenyStatement(): iam.PolicyStatement {
    return new iam.PolicyStatement({
        sid: LAMBDA_ENI_DENY_SID,
        effect: iam.Effect.DENY,
        actions: LAMBDA_ENI_CHANGE_ACTIONS,
        resources: ["*"],
        conditions: { Null: { "lambda:SourceFunctionArn": "false" } },
    });
}

/**
 * Keeps the network interface permissions on every Lambda execution role while the deployment has a VPC.
 *
 * VAMS puts most functions in the VPC only when `app.useGlobalVpc.useForAllLambdas` is on, and CDK attaches
 * `AWSLambdaVPCAccessExecutionRole` to a function's role only while the function is in the VPC. An update
 * that takes a function out of the VPC therefore detaches the policy (the role is updated first, because
 * the function references it) and then removes the function's `VpcConfig`. Lambda deletes the function's
 * network interfaces afterwards, asynchronously and as the execution role, so the call is denied; Lambda
 * does not retry it, and the orphaned interfaces then block deleting the old security groups and the VPC
 * subnets. A rolled-back update that put the function in the VPC fails the same way.
 *
 * With a VPC present, this aspect attaches the policy to the role of every function, in the VPC or not, so
 * an update that moves a function never removes it. CDK renders `ManagedPolicyArns` as a set, so a role
 * that already has the policy is unchanged. The allow stays on `Resource: "*"`, which Lambda requires for
 * these actions. For a function outside the VPC, the role also gets an inline policy with a Deny of the
 * network interface changes for calls made by function code: Lambda adds
 * `lambda:SourceFunctionArn` to the credentials of the execution environment and not to its own network
 * interface calls, so the Deny takes nothing from Lambda and gives the code of a function outside the VPC
 * no new EC2 access. A partition without that condition key leaves the Deny inert, never stricter.
 *
 * shortcut: turning `app.useGlobalVpc.enabled` off removes the VPC and this aspect in one update, so the
 * functions still in the VPC at that point lose the policy as they leave it; the troubleshooting guide's
 * two-update procedure avoids that. For a one-step path, keep the grants for one update after the VPC goes.
 */
export class LambdaVpcEniPermissionsAspect implements cdk.IAspect {
    private readonly vpcAccessPolicy = iam.ManagedPolicy.fromAwsManagedPolicyName(
        LAMBDA_VPC_ACCESS_POLICY_NAME
    );
    private readonly codeDenyPolicies = new WeakMap<cdk.Stack, iam.Policy>();
    private readonly deniedRoles = new WeakSet<iam.Role>();

    public visit(node: IConstruct): void {
        // Imported roles are managed outside VAMS. A pre-created role (app.iamRoleConfig.useCustomVamsStackRoles)
        // is a customer's: `addManagedPolicy` and `attachInlinePolicy` record the policy and the Deny in the
        // IAM policy report and emit nothing for it. `policy.attachToRole` would name it in the policy's
        // `Roles` and write the Deny onto the customer's role.
        if (!(node instanceof lambda.Function) || !(node.role instanceof iam.Role)) {
            return;
        }
        const role = node.role;
        role.addManagedPolicy(this.vpcAccessPolicy);
        // Once per role: the report would repeat the statement, and its Sid, for each function sharing it.
        if (!node.isBoundToVpc && !this.deniedRoles.has(role)) {
            this.deniedRoles.add(role);
            role.attachInlinePolicy(this.codeDenyPolicy(cdk.Stack.of(role)));
        }
    }

    /**
     * One inline policy per stack, attached to each role outside the VPC. VAMS creates no customer managed
     * policy of its own, and a policy separate from the role's default policy leaves CDK's overflow split
     * of that default policy as it is, so the Deny adds no `AWS::IAM::ManagedPolicy`.
     */
    private codeDenyPolicy(stack: cdk.Stack): iam.Policy {
        let policy = this.codeDenyPolicies.get(stack);
        if (!policy) {
            policy = new iam.Policy(stack, LAMBDA_ENI_DENY_POLICY_ID, {
                statements: [lambdaEniCodeDenyStatement()],
            });
            this.codeDenyPolicies.set(stack, policy);
        }
        return policy;
    }
}
