/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";

const STATES_SERVICE = "states.amazonaws.com";

/**
 * Adds `StringEquals aws:SourceAccount` to the trust of the role a `StateMachine` creates when it is given
 * no `role`.
 *
 * CDK writes that role's trust as `states.amazonaws.com` under `ArnLike aws:SourceArn` with a wildcard
 * state machine name and no `aws:SourceAccount` condition. The IAM roles tool's trust guard
 * (`tools/VamsIamRoles/vams_iam_roles/trust.py`) refuses a wildcard `aws:SourceArn` without
 * `aws:SourceAccount` in the same statement, so every VAMS state machine role carries both. The value is
 * the account of the stack that holds the state machine.
 *
 * CDK dropped the condition in 2.279.0 (aws/aws-cdk#39562) because it broke state machine tasks that run
 * with cross-account `credentials`: Step Functions then assumes the role with the other account as
 * `aws:SourceAccount`, which the condition refuses. No VAMS task sets `credentials`.
 * shortcut: a task that sets cross-account `credentials` fails under this trust, so its state machine
 * needs a role of its own (passed in through `role`) before such a task is added.
 *
 * This is a property injector on `iam.Role` rather than an aspect: with pre-created roles
 * (`iam.Role.customizeRoles`), CDK records a role's trust in the IAM policy report while the role is
 * constructed, before any aspect runs. The injector changes the principal the state machine passes to
 * its `Role` child, so the template and the report carry the same trust. It acts only on a `Role` with
 * the id `Role` directly under a `StateMachine` whose principal is the Step Functions service principal;
 * a role passed in through `role`, and every other role, is left as it is.
 */
export class StateMachineRoleSourceAccountInjector implements cdk.IPropertyInjector {
    public readonly constructUniqueId = iam.Role.PROPERTY_INJECTION_ID;

    public inject(originalProps: iam.RoleProps, context: cdk.InjectionContext): iam.RoleProps {
        if (!(context.scope instanceof sfn.StateMachine) || context.id !== "Role") {
            return originalProps;
        }
        const principal = originalProps.assumedBy;
        if (!(principal instanceof iam.ServicePrincipal) || principal.service !== STATES_SERVICE) {
            return originalProps;
        }
        const conditions = principal.policyFragment.conditions;
        const stringEquals = (conditions.StringEquals ?? {}) as Record<string, unknown>;
        if (stringEquals["aws:SourceAccount"] !== undefined) {
            return originalProps;
        }
        return {
            ...originalProps,
            assumedBy: new iam.ServicePrincipal(STATES_SERVICE, {
                conditions: {
                    ...conditions,
                    StringEquals: {
                        ...stringEquals,
                        "aws:SourceAccount": cdk.Stack.of(context.scope).account,
                    },
                },
            }),
        };
    }
}
