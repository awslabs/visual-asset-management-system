/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Finds cycles in the resource graph of one CloudFormation template, the check CloudFormation makes
 * when it creates a change set ("Circular dependency between resources"). An edge goes from a resource
 * to every resource it names through `Ref`, `Fn::GetAtt`, `Fn::Sub` (`${Id}` and `${Id.Attribute}`) and
 * `DependsOn`. Synth and a test that only asserts `DependsOn` is present do not see a cycle.
 */

type Json = unknown;

function collectReferences(value: Json, ids: Set<string>, out: Set<string>): void {
    if (Array.isArray(value)) {
        for (const item of value) collectReferences(item, ids, out);
        return;
    }
    if (value === null || typeof value !== "object") return;
    const obj = value as Record<string, Json>;
    for (const [key, child] of Object.entries(obj)) {
        if (key === "Ref" && typeof child === "string" && ids.has(child)) out.add(child);
        else if (key === "Fn::GetAtt") {
            const first = Array.isArray(child) ? child[0] : String(child).split(".")[0];
            if (typeof first === "string" && ids.has(first)) out.add(first);
            if (Array.isArray(child)) collectReferences(child.slice(1), ids, out);
        } else if (key === "Fn::Sub") {
            const text = Array.isArray(child) ? child[0] : child;
            if (typeof text === "string") {
                for (const m of text.matchAll(/\$\{([A-Za-z0-9]+)(?:\.[A-Za-z0-9.]+)?\}/g)) {
                    if (ids.has(m[1])) out.add(m[1]);
                }
            }
            if (Array.isArray(child)) collectReferences(child[1], ids, out);
        } else collectReferences(child, ids, out);
    }
}

/** The logical ids of one template's resources with the ids each depends on. */
export function resourceGraph(template: any): Map<string, Set<string>> {
    const resources: Record<string, any> = template?.Resources ?? {};
    const ids = new Set(Object.keys(resources));
    const graph = new Map<string, Set<string>>();
    for (const [id, resource] of Object.entries(resources)) {
        const edges = new Set<string>();
        collectReferences(resource.Properties, ids, edges);
        collectReferences(resource.Metadata, ids, edges);
        collectReferences(resource.UpdatePolicy, ids, edges);
        collectReferences(resource.CreationPolicy, ids, edges);
        for (const dep of ([] as string[]).concat(resource.DependsOn ?? [])) {
            if (ids.has(dep)) edges.add(dep);
        }
        graph.set(id, edges);
    }
    return graph;
}

/** Each cycle as the list of logical ids around it, found by depth-first search. Empty when acyclic. */
export function findCycles(template: any): string[][] {
    const graph = resourceGraph(template);
    const state = new Map<string, 1 | 2>();
    const cycles: string[][] = [];
    const stack: string[] = [];
    const visit = (id: string) => {
        state.set(id, 1);
        stack.push(id);
        for (const next of graph.get(id) ?? []) {
            if (state.get(next) === 1) cycles.push([...stack.slice(stack.indexOf(next)), next]);
            else if (!state.has(next)) visit(next);
        }
        stack.pop();
        state.set(id, 2);
    };
    for (const id of graph.keys()) if (!state.has(id)) visit(id);
    return cycles;
}
