/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `StateMachineRoleSourceAccountInjector` sees every `iam.Role` the app constructs. This synthesizes the
 * commercial template twice, once as shipped and once with the injector's `inject` returning the props
 * it was given, and compares every role's trust policy. Only the role a `StateMachine` creates for
 * itself (the `Role` child of a `StateMachine`) may differ, and only by `StringEquals aws:SourceAccount`.
 * A selector widened to more roles fails here.
 */

import * as cxapi from "aws-cdk-lib/cx-api";
import { StateMachineRoleSourceAccountInjector } from "../../lib/aspects/state-machine-role-source-account";
import { Resource, SynthResult, expectAbsent, synthTemplate } from "../support/templateSynth";

// Two full-app synths.
jest.setTimeout(1_200_000);

// Construct paths in the template metadata, to tell a state machine's own role from any other role.
const PATH_CONTEXT = { [cxapi.PATH_METADATA_ENABLE_CONTEXT]: true };

interface RoleTrust {
    role: Resource;
    path: string;
    trust: any;
}

function cdkPath(resource: Resource): string {
    return String(resource.raw.Metadata?.["aws:cdk:path"] ?? "");
}

function roleTrusts(s: SynthResult): Map<string, RoleTrust> {
    const trusts = new Map<string, RoleTrust>();
    for (const role of s.ofType("AWS::IAM::Role")) {
        trusts.set(`${role.stack}/${role.logicalId}`, {
            role,
            path: cdkPath(role),
            trust: role.properties.AssumeRolePolicyDocument,
        });
    }
    return trusts;
}

/** Construct paths of the roles each `StateMachine` creates when it is given no `role`. */
function defaultStateMachineRolePaths(s: SynthResult): Set<string> {
    const paths = new Set<string>();
    for (const machine of s.ofType("AWS::StepFunctions::StateMachine")) {
        const machinePath = cdkPath(machine);
        if (machinePath.endsWith("/Resource")) {
            paths.add(`${machinePath.slice(0, -"/Resource".length)}/Role/Resource`);
        }
    }
    return paths;
}

/** The trust with `StringEquals aws:SourceAccount` taken out of every statement. */
function withoutSourceAccount(trust: any): any {
    const copy = JSON.parse(JSON.stringify(trust));
    for (const statement of copy.Statement ?? []) {
        const stringEquals = statement.Condition?.StringEquals;
        if (stringEquals && "aws:SourceAccount" in stringEquals) {
            delete stringEquals["aws:SourceAccount"];
            if (Object.keys(stringEquals).length === 0) {
                delete statement.Condition.StringEquals;
            }
        }
    }
    return copy;
}

describe("the state machine role injector across the commercial template", () => {
    it("changes the trust of the default state machine roles only, and only by aws:SourceAccount", () => {
        const shipped = synthTemplate("commercial", { context: PATH_CONTEXT });

        const passThrough = jest
            .spyOn(StateMachineRoleSourceAccountInjector.prototype, "inject")
            .mockImplementation((props) => props);
        let bare: SynthResult;
        try {
            bare = synthTemplate("commercial", {
                context: PATH_CONTEXT,
                mutate: () => undefined,
                mutateKey: "state-machine-role-injector-pass-through",
                sharedCache: false,
            });
            expect(passThrough).toHaveBeenCalled();
        } finally {
            passThrough.mockRestore();
        }

        const withInjector = roleTrusts(shipped);
        const withoutInjector = roleTrusts(bare);
        expect([...withInjector.keys()].sort()).toEqual([...withoutInjector.keys()].sort());
        // Control: path metadata is present, so every role can be placed.
        expect([...withInjector.values()].filter((t) => t.path === "")).toEqual([]);

        const defaultRoles = defaultStateMachineRolePaths(shipped);
        expect(defaultRoles.size).toBeGreaterThan(0);

        const changed = [...withInjector.entries()].filter(
            ([key, t]) =>
                JSON.stringify(t.trust) !== JSON.stringify(withoutInjector.get(key)!.trust)
        );
        // Control: the injector does act, on the default state machine roles.
        expect(changed.length).toBeGreaterThan(0);

        const outside = changed.filter(([, t]) => !defaultRoles.has(t.path)).map(([, t]) => t.path);
        expectAbsent(
            "a role outside the default state machine roles whose trust changed",
            outside,
            {
                description: "the commercial template has roles the injector sees",
                count: withInjector.size,
            }
        );

        for (const [key, t] of changed) {
            expect({ role: t.path, trust: withoutSourceAccount(t.trust) }).toEqual({
                role: t.path,
                trust: withoutInjector.get(key)!.trust,
            });
        }
    });
});
