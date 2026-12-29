/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The backend route registry and the CDK route registry must describe the same API.
 *
 * S3-CONTRACTS-038. `backend/backend/common/apiRoutes.py` is the authoritative surface: the custom
 * Lambda authorizer resolves a request against it, handlers dispatch on `ApiRoute.matches()`, and
 * `GET /auth/routes/api` lists it for constraint authoring. The CDK side registers routes through
 * `attachFunctionToApi()` into `RouteRegistry`, which is rendered into one inline OpenAPI document on the
 * `SpecRestApi`. Nothing compared the two, on what root `CLAUDE.md` calls the seam where "a handler
 * without a route is dead code; a route without a handler will 500".
 *
 * The two directions are NOT symmetric, so they are asserted separately:
 *
 * *   **CDK ⊆ backend is unconditional and is the dangerous direction.** A method+path registered with
 *     API Gateway but absent from `apiRoutes.py` reaches a handler that does not recognise it. Depending
 *     on the handler that is a 500 or, worse, a path the authorizer has no constraint mapping for.
 * *   **backend ⊆ CDK holds only once every route-contributing feature is enabled.** Routes can be
 *     feature-gated: `GET /addon/physna/viewer` is registered by the Physna add-on stack, which ships
 *     disabled, so against the stock commercial template the backend surface is legitimately one pair
 *     larger. Measured — that single route is the whole difference (164 backend pairs vs 163); the
 *     Miris add-on's two routes are gated the same way. Asserting
 *     equality against the stock template would therefore have to hardcode an allowance, which would
 *     grow silently with each new optional route; enabling the add-on instead keeps the assertion exact.
 *
 * The backend side is parsed from the Python SOURCE rather than executed, so the test needs no Python
 * interpreter. That is a real constraint: this suite runs under Jest, and a `python` dependency would
 * make an infra test fail on a machine with no backend environment — which is the same class of problem
 * as the Docker dependency removed from `infra.test.ts`.
 *
 * Parsing brings its own risk, so the parse is guarded: the declared-constant count and the pair count
 * are both asserted against known-good figures, and every declared constant must be reachable from a
 * category group array. That last one catches the defect root `CLAUDE.md` warns about directly — a
 * constant defined but never added to a group is absent from `get_public_api_routes()`, so it is invisible
 * to the authorizer listing and to the CLI while still looking present in the file.
 */

import * as fs from "fs";
import * as path from "path";
import { SynthResult, restApiPairs, synthTemplate } from "../support/templateSynth";
import { enableRouteContributingAddons } from "../addon/support/addonTestHooks";

const API_ROUTES_PY = path.resolve(__dirname, "..", "../../backend/backend/common/apiRoutes.py");
// The route lists apiRoutes.py splices into ALL_API_ROUTES from other files.
const SPLICED_ROUTE_LISTS_PY = [
    path.resolve(__dirname, "..", "../../backend/backend/common/addonApiRoutes.py"),
    path.resolve(__dirname, "..", "../../backend/backend/custom/customApiRoutes.py"),
];

interface DeclaredRoute {
    name: string;
    methodPathPairs: string[];
    internal: boolean;
}

/** Strip Python comments and docstrings so a commented-out declaration is not parsed as live. */
function pythonCode(source: string): string {
    return source
        .replace(/"""[\s\S]*?"""/g, '""')
        .replace(/'''[\s\S]*?'''/g, "''")
        .split("\n")
        .map((line) => {
            const hash = line.indexOf("#");
            if (hash === -1) return line;
            // A '#' inside a string literal is not a comment. Path templates contain no '#', so a
            // simple quote count is enough here and is checked by the count assertions below.
            const before = line.slice(0, hash);
            const quotes = (before.match(/"/g) || []).length;
            return quotes % 2 === 0 ? before : line;
        })
        .join("\n");
}

/**
 * Every `NAME = ApiRoute(...)` declaration, with its method+path pairs.
 *
 * The argument list is extracted by BALANCED PARENTHESES rather than by a single regex, because many
 * declarations wrap across lines. A one-line regex parsed only 144 of the 164 pairs and the 20 it missed
 * were reported as routes API Gateway serves but the backend does not declare — a parse failure wearing
 * the costume of the exact defect this file exists to detect.
 */
function declaredRoutes(code: string): DeclaredRoute[] {
    const routes: DeclaredRoute[] = [];
    const start = /^([A-Z][A-Z0-9_]*)\s*=\s*ApiRoute\(/gm;
    let match: RegExpExecArray | null;
    while ((match = start.exec(code)) !== null) {
        const name = match[1];
        // Walk from the opening paren to its match, so a nested methods tuple does not end the scan.
        let depth = 0;
        let end = -1;
        for (let i = match.index + match[0].length - 1; i < code.length; i++) {
            if (code[i] === "(") depth++;
            else if (code[i] === ")") {
                depth--;
                if (depth === 0) {
                    end = i;
                    break;
                }
            }
        }
        if (end === -1) continue;
        const args = code.slice(match.index + match[0].length, end);

        const routePath = /"([^"]+)"/.exec(args)?.[1];
        const methodsRaw = /\(([^)]*)\)/.exec(args)?.[1];
        if (!routePath || methodsRaw === undefined) continue;

        // Methods are the module's GET/POST/PUT/DELETE/HEAD constants, whose values equal their names.
        const methods = methodsRaw
            .split(",")
            .map((m) => m.trim())
            .filter(Boolean);
        routes.push({
            name,
            methodPathPairs: methods.map((m) => `${m} ${routePath}`),
            internal: /internal\s*=\s*True/.test(args),
        });
    }
    return routes;
}

/**
 * The names referenced by any `*_ROUTES` group tuple, which is what ALL_API_ROUTES is composed from.
 *
 * Balanced parentheses again, for the same reason as `declaredRoutes` and with a sharper failure mode: a
 * lazy `[\s\S]*?\n\)` body match OVERSHOOTS a single-line tuple. `SEARCH_ROUTES: ... = (API_SEARCH, ...)`
 * closes on its own line with no `\n)`, so the lazy scan ran on to the next `\n)` far below and swallowed
 * every intervening declaration into that group's membership. The effect was that EVERY constant looked
 * grouped, so the orphan assertion below could not fail — verified by sabotage: an injected constant
 * belonging to no group was reported as a member of SEARCH_ROUTES.
 */
function groupedNames(code: string): Set<string> {
    const grouped = new Set<string>();
    const start = /^[A-Z][A-Z0-9_]*_ROUTES\s*:\s*Tuple\[ApiRoute,\s*\.\.\.\]\s*=\s*\(/gm;
    let match: RegExpExecArray | null;
    while ((match = start.exec(code)) !== null) {
        let depth = 0;
        let end = -1;
        for (let i = match.index + match[0].length - 1; i < code.length; i++) {
            if (code[i] === "(") depth++;
            else if (code[i] === ")") {
                depth--;
                if (depth === 0) {
                    end = i;
                    break;
                }
            }
        }
        if (end === -1) continue;
        const body = code.slice(match.index + match[0].length, end);
        for (const token of body.match(/[A-Z][A-Z0-9_]*/g) || []) {
            grouped.add(token);
        }
    }
    return grouped;
}

const CODE = [API_ROUTES_PY, ...SPLICED_ROUTE_LISTS_PY]
    .map((file) => pythonCode(fs.readFileSync(file, "utf-8")))
    .join("\n");
const DECLARED = declaredRoutes(CODE);
const GROUPED = groupedNames(CODE);

/**
 * Route constants declared ahead of their handler and CDK registration, with the reason. They are in
 * `apiRoutes.py` so the permission templates, the route listing and the seeded roles cover them before
 * the routes exist. The slice that registers a route removes its entry here; the test below fails
 * if an entry is registered with API Gateway or no longer declared.
 */
const PENDING_ROUTE_CONSTANTS: Record<string, string> = {
    API_FAVORITES:
        "usage metrics and favorites: handler and registration come with the favorites slice",
    API_ASSET_FAVORITE:
        "usage metrics and favorites: handler and registration come with the favorites slice",
    API_ASSET_METRICS: "usage metrics: handler and registration come with the download-side slice",
    API_ASSET_METRICS_FILES:
        "usage metrics: handler and registration come with the download-side slice",
};

/** Public (non-internal) method+path pairs the backend recognises and serves. */
const BACKEND_PAIRS = new Set(
    DECLARED.filter((r) => !r.internal && !(r.name in PENDING_ROUTE_CONSTANTS)).flatMap(
        (r) => r.methodPathPairs
    )
);

/** Enable every optional feature that contributes an API route. */
function withRouteContributingFeatures(c: any) {
    c.app.useGlobalVpc.enabled = true;
    // Vector search registers POST /search/nlp. The commercial template ships it on and the GovCloud and
    // EU Sovereign templates off, so it is set here rather than taken from the template.
    c.app.vectorSearch.enabled = true;
    // Run-time bucket registration registers /buckets/register and /buckets/{bucketId} and ships off.
    c.app.assetBuckets.runtimeRegistration = { enabled: true, regions: [], maxBuckets: 25 };
    // Every add-on that registers routes ships disabled; the hook turns each one on.
    enableRouteContributingAddons(c);
}

describe("apiRoutes.py parses as expected", () => {
    // The parse is the weak link in this file: a regex that silently matched nothing would make every
    // comparison below trivially true. These four assertions are what stop that.
    test("the files were found and read", () => {
        expect(fs.existsSync(API_ROUTES_PY)).toBe(true);
        for (const file of SPLICED_ROUTE_LISTS_PY) expect(fs.existsSync(file)).toBe(true);
        expect(CODE.length).toBeGreaterThan(5000);
    });

    test("the spliced add-on route list was parsed", () => {
        // apiRoutes.py imports ADDON_ROUTES rather than declaring it, so without the add-on file
        // its routes would be neither declared nor grouped here.
        expect(DECLARED.map((r) => r.name)).toContain("API_ADDON_PHYSNA_VIEWER");
        expect(GROUPED.has("API_ADDON_PHYSNA_VIEWER")).toBe(true);
    });

    test("a plausible number of route constants were parsed", () => {
        expect(DECLARED.length).toBeGreaterThan(90);
    });

    test("a plausible number of public method+path pairs were derived", () => {
        // Measured at 164 when written. A bound rather than an equality so adding an endpoint does not
        // fail this file for the wrong reason — the parity assertions below are what must hold exactly.
        expect(BACKEND_PAIRS.size).toBeGreaterThan(150);
    });

    test("category group arrays were parsed", () => {
        expect(GROUPED.size).toBeGreaterThan(90);
    });

    test("every declared route constant is referenced by a category group array", () => {
        // Root CLAUDE.md: the group arrays feed handler dispatch and the GET /auth/routes/api listing,
        // "so a missing entry is invisible to constraint authoring and the CLI". A constant absent from
        // every group is excluded from get_public_api_routes() while still reading as present.
        const orphans = DECLARED.filter((r) => !GROUPED.has(r.name)).map((r) => r.name);
        expect(orphans).toEqual([]);
    });
});

describe("routes declared ahead of their registration", () => {
    test("PENDING_ROUTES in apiRoutes.py names exactly the pending route constants here", () => {
        // The listings read PENDING_ROUTES, the CDK registration reads this list: a route removed from one
        // and not the other is served but never listed, or listed but not served.
        const match = /PENDING_ROUTES\s*:\s*Tuple\[[^\]]*\]\s*=\s*\(([^)]*)\)/.exec(CODE);
        expect(match).not.toBeNull();
        const names = (match as RegExpExecArray)[1].match(/API_[A-Z0-9_]+/g) ?? [];
        expect([...names].sort()).toEqual(Object.keys(PENDING_ROUTE_CONSTANTS).sort());
    });

    test("each pending constant is still declared, grouped and has a reason", () => {
        for (const [name, reason] of Object.entries(PENDING_ROUTE_CONSTANTS)) {
            expect(DECLARED.map((r) => r.name)).toContain(name);
            expect(GROUPED.has(name)).toBe(true);
            expect(reason.length).toBeGreaterThan(10);
        }
    });

    test("no pending route is registered with API Gateway (remove its entry when it is wired)", () => {
        const synth = synthTemplate("commercial", {
            mutate: withRouteContributingFeatures,
            mutateKey: "route-parity-pending",
        });
        const pending = DECLARED.filter((r) => r.name in PENDING_ROUTE_CONSTANTS).flatMap(
            (r) => r.methodPathPairs
        );
        expect(pending.length).toBeGreaterThan(0);
        expect(pending.filter((pair) => restApiPairs(synth).has(pair))).toEqual([]);
    });
});

describe("every registered API Gateway route is known to the backend", () => {
    // The unconditional, dangerous direction: a route API Gateway serves that apiRoutes.py does not
    // declare reaches a handler that does not recognise it.
    let synth: SynthResult;

    beforeAll(() => {
        synth = synthTemplate("commercial");
    });

    test("[control] the REST API body carries paths", () => {
        expect(restApiPairs(synth).size).toBeGreaterThan(150);
    });

    test("no registered route is missing from apiRoutes.py", () => {
        const unknown = [...restApiPairs(synth)].filter((pair) => !BACKEND_PAIRS.has(pair)).sort();
        expect(unknown).toEqual([]);
    });
});

describe("every backend route is registered with API Gateway", () => {
    // The other direction, which needs the optional route-contributing features on. A declared route
    // with no registration is dead: the CLI and the authorizer listing advertise an endpoint that 403s
    // at the resource policy because the path is not in the spec.
    let synth: SynthResult;

    beforeAll(() => {
        synth = synthTemplate("commercial", {
            mutate: withRouteContributingFeatures,
            mutateKey: "route-parity-all-features",
        });
    });

    test("[control] enabling the add-on added its route", () => {
        // Proves the mutation took effect. Without this, the parity assertion below could pass because
        // the feature never turned on AND the route was dropped from the backend at the same time.
        expect(restApiPairs(synth).has("GET /addon/physna/viewer")).toBe(true);
    });

    test("no backend route is unregistered", () => {
        const unregistered = [...BACKEND_PAIRS]
            .filter((pair) => !restApiPairs(synth).has(pair))
            .sort();
        expect(unregistered).toEqual([]);
    });

    test("the two surfaces are exactly equal with all route features enabled", () => {
        const cdk = restApiPairs(synth);
        expect([...cdk].sort()).toEqual([...BACKEND_PAIRS].sort());
    });
});

describe("with audit log search switched off the audit routes are in neither listing nor spec", () => {
    // The five /audit method+path pairs carry the AUDITLOGSEARCH switch in apiRoutes.py (ApiRoute
    // addon_feature), so a deployment with app.auditLogging.search.enabled false lists none of them and
    // registers none with API Gateway. The backend listing and the spec must still agree on the rest.
    const AUDIT_PAIRS = DECLARED.filter((r) => r.name.startsWith("API_AUDIT_")).flatMap(
        (r) => r.methodPathPairs
    );
    const withoutAudit = (c: any) => {
        withRouteContributingFeatures(c);
        c.app.auditLogging.search.enabled = false;
    };

    test("[control] the audit routes were parsed, five method+path pairs", () => {
        expect(AUDIT_PAIRS).toHaveLength(5);
        for (const pair of AUDIT_PAIRS) expect(BACKEND_PAIRS.has(pair)).toBe(true);
    });

    test("commercial, all route features on, search off: exactly the backend minus the audit pairs", () => {
        const synth = synthTemplate("commercial", {
            mutate: withoutAudit,
            mutateKey: "route-parity-search-off",
        });
        const cdk = restApiPairs(synth);
        for (const pair of AUDIT_PAIRS) expect(cdk.has(pair)).toBe(false);
        expect(cdk.has("GET /addon/physna/viewer")).toBe(true); // control: the mutation took effect
        const expected = [...BACKEND_PAIRS].filter((pair) => !AUDIT_PAIRS.includes(pair)).sort();
        expect([...cdk].sort()).toEqual(expected);
    });

    test("EU Sovereign as shipped (search off): no audit route, and nothing the backend lacks", () => {
        const cdk = restApiPairs(synthTemplate("eusovereign"));
        for (const pair of AUDIT_PAIRS) expect(cdk.has(pair)).toBe(false);
        expect([...cdk].filter((pair) => !BACKEND_PAIRS.has(pair))).toEqual([]);
        expect(cdk.size).toBeGreaterThan(100);
    });
});

describe("with run-time bucket registration switched off its routes are in neither listing nor spec", () => {
    // The /buckets/register and /buckets/{bucketId} method+path pairs carry the RUNTIMEBUCKETS switch in
    // apiRoutes.py, and ApiBuilder3 registers them only with app.assetBuckets.runtimeRegistration.enabled.
    // GET /buckets carries no switch and stays in both.
    const BUCKET_PAIRS = DECLARED.filter((r) =>
        [
            "API_BUCKETS_REGISTER",
            "API_BUCKET_BY_ID",
            "API_BUCKET_VALIDATE",
            "API_BUCKET_ACCESS_POLICY",
        ].includes(r.name)
    ).flatMap((r) => r.methodPathPairs);
    const withoutRuntimeBuckets = (c: any) => {
        withRouteContributingFeatures(c);
        c.app.assetBuckets.runtimeRegistration.enabled = false;
    };

    test("[control] the bucket registration routes were parsed, six method+path pairs", () => {
        expect(BUCKET_PAIRS.sort()).toEqual([
            "DELETE /buckets/{bucketId}",
            "GET /buckets/{bucketId}",
            "GET /buckets/{bucketId}/accessPolicy",
            "POST /buckets/register",
            "POST /buckets/{bucketId}/validate",
            "PUT /buckets/{bucketId}",
        ]);
        for (const pair of BUCKET_PAIRS) expect(BACKEND_PAIRS.has(pair)).toBe(true);
        expect(BACKEND_PAIRS.has("GET /buckets")).toBe(true);
    });

    test("commercial, all route features on, registration off: exactly the backend minus the bucket pairs", () => {
        const synth = synthTemplate("commercial", {
            mutate: withoutRuntimeBuckets,
            mutateKey: "route-parity-runtime-buckets-off",
        });
        const cdk = restApiPairs(synth);
        for (const pair of BUCKET_PAIRS) expect(cdk.has(pair)).toBe(false);
        expect(cdk.has("GET /buckets")).toBe(true);
        expect(cdk.has("GET /addon/physna/viewer")).toBe(true); // control: the mutation took effect
        const expected = [...BACKEND_PAIRS].filter((pair) => !BUCKET_PAIRS.includes(pair)).sort();
        expect([...cdk].sort()).toEqual(expected);
    });
});

describe("with vector search switched off the natural-language search route is in neither listing nor spec", () => {
    // POST /search/nlp carries the VECTORSEARCH switch in apiRoutes.py (ApiRoute addon_feature), and the
    // search nested stack registers it only with app.vectorSearch.enabled, so a deployment with vector
    // search off lists and registers no natural-language search route. Keyword search stays in both.
    const NLP_PAIRS = DECLARED.filter((r) => r.name === "API_SEARCH_NLP").flatMap(
        (r) => r.methodPathPairs
    );
    const KEYWORD_PAIRS = ["GET /search", "POST /search", "POST /search/simple"];
    const withoutVectorSearch = (c: any) => {
        withRouteContributingFeatures(c);
        c.app.vectorSearch.enabled = false;
    };

    test("[control] the natural-language search route was parsed, one method+path pair", () => {
        expect(NLP_PAIRS).toEqual(["POST /search/nlp"]);
        for (const pair of [...NLP_PAIRS, ...KEYWORD_PAIRS])
            expect(BACKEND_PAIRS.has(pair)).toBe(true);
    });

    test("commercial, all route features on, vector search off: exactly the backend minus the NLP pair", () => {
        const synth = synthTemplate("commercial", {
            mutate: withoutVectorSearch,
            mutateKey: "route-parity-vector-search-off",
        });
        const cdk = restApiPairs(synth);
        expect(cdk.has("POST /search/nlp")).toBe(false);
        for (const pair of KEYWORD_PAIRS) expect(cdk.has(pair)).toBe(true);
        expect(cdk.has("GET /addon/physna/viewer")).toBe(true); // control: the mutation took effect
        const expected = [...BACKEND_PAIRS].filter((pair) => !NLP_PAIRS.includes(pair)).sort();
        expect([...cdk].sort()).toEqual(expected);
    });

    test("GovCloud as shipped (vector search off): no natural-language search route, and nothing the backend lacks", () => {
        const cdk = restApiPairs(synthTemplate("govcloud"));
        expect(cdk.has("POST /search/nlp")).toBe(false);
        for (const pair of KEYWORD_PAIRS) expect(cdk.has(pair)).toBe(true);
        expect([...cdk].filter((pair) => !BACKEND_PAIRS.has(pair))).toEqual([]);
        expect(cdk.size).toBeGreaterThan(100);
    });
});
