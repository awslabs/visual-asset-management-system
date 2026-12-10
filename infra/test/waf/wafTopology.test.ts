/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Where the deployment's web ACLs attach, and the routing premises a scoped rule exclusion rests on,
 * in full synths of the fronting modes.
 *
 * A scoped rule exclusion lives on both web ACLs, under stage-prefixed route paths. The regional ACL
 * is the one on the REST API stage, so it evaluates every API request with the path the stage
 * receives, the same whether the request is made to the invoke URL or forwarded by CloudFront. The
 * CloudFront ACL evaluates a request to the distribution first, on the viewer's path, and the same
 * prefixes match it there because CloudFront forwards `/api/*` with no origin path. What is pinned
 * here:
 *   * associations: the regional ACL on the stage in every mode and on the ALB when there is one,
 *     the CloudFront ACL on the distribution only;
 *   * each ARN reaches only the resources that need it, outputs, parameters and conditions included:
 *     its associations or the distribution and, on a CloudFront deployment, the origin verification
 *     rotation function, which reads both ACLs and updates the regional one;
 *   * CloudFront forwards `/api/*` to the stage host with no origin path, so the stage receives the
 *     viewer's path, and the two anonymous routes, the only spec paths under `/api/`, through
 *     exact-path behaviors whose origin path is the stage;
 *   * the ALB, in each partition, redirects `/api/*` and `/secure-config*` to the stage with a 302,
 *     ahead of every rule a `/api/` path can also match, so it proxies nothing to API Gateway: the
 *     two anonymous routes with the stage prefixed, as the CloudFront exact-path behaviors forward
 *     them, and every other `/api/*` path as it is, as the CloudFront `/api/*` behavior does; its
 *     rules sit on the listener of the load balancer the regional ACL is associated with, and none
 *     takes a priority or construct id a deployed rule set can still hold;
 *   * the gateway responses, WAF_FILTERED included, carry the CORS headers, ride on the deployment and
 *     are in the API definition as well;
 *   * with WAF off, no template holds a web ACL, an association or a WAF ARN, and the gateway
 *     responses are the ones a deployment with WAF on has.
 *
 * The WAF ARNs are sentinels, so each one can be traced through the templates.
 */

import { API_GATEWAY_STAGE_NAME, API_STAGE_PREFIXED_ROUTE_PATHS } from "../../config/config";
import { ACCOUNT, Resource, SynthResult, synthTemplate } from "../support/templateSynth";

jest.setTimeout(600_000);

const sentinels = (partition: string, region: string) => ({
    regional: `arn:${partition}:wafv2:${region}:${ACCOUNT}:regional/webacl/vams-t1-sentinel-regional/00000000-0000-4000-8000-000000000001`,
    cloudfront: `arn:${partition}:wafv2:us-east-1:${ACCOUNT}:global/webacl/vams-t1-sentinel-cloudfront/00000000-0000-4000-8000-000000000002`,
});

const TARGET: Record<
    "commercial" | "govcloud" | "eusovereign",
    { partition: string; region: string }
> = {
    commercial: { partition: "aws", region: "us-east-1" },
    govcloud: { partition: "aws-us-gov", region: "us-gov-west-1" },
    eusovereign: { partition: "aws-eusc", region: "eusc-de-east-1" },
};

interface Topology {
    title: string;
    template: "commercial" | "govcloud" | "eusovereign";
    mutate: (c: any) => void;
    mutateKey: string;
}

const CLOUDFRONT: Topology = {
    title: "commercial, CloudFront",
    template: "commercial",
    mutate: () => {
        // The shipped commercial template fronts the app with CloudFront.
    },
    mutateKey: "waf-topology-cloudfront",
};
const ALB: Topology = {
    title: "govcloud, ALB",
    template: "govcloud",
    mutate: () => {
        // The shipped govcloud template fronts the app with the ALB.
    },
    mutateKey: "waf-topology-alb",
};
const ALB_PRIVATE: Topology = {
    title: "govcloud, ALB, PRIVATE API",
    template: "govcloud",
    mutate: (c) => {
        c.app.api.apiGatewayRest.endpointType = "PRIVATE";
    },
    mutateKey: "waf-topology-alb-private",
};
const API_ONLY: Topology = {
    title: "commercial, API only",
    template: "commercial",
    mutate: (c) => {
        c.app.useCloudFront.enabled = false;
        c.app.useAlb.enabled = false;
    },
    mutateKey: "waf-topology-api-only",
};

const sentinelsOf = (t: Topology) =>
    sentinels(TARGET[t.template].partition, TARGET[t.template].region);

const synth = (t: Topology): SynthResult =>
    synthTemplate(t.template, {
        mutate: t.mutate,
        mutateKey: t.mutateKey,
        wafArns: sentinelsOf(t),
    });

const where = (r: { stack: string; logicalId: string }) => `${r.stack}/${r.logicalId}`;

/** Templates holding `needle` outside their resources, which `SynthResult.grep` does not search. */
const outsideResources = (s: SynthResult, needle: string): string[] =>
    Object.entries<any>(s.templates)
        .filter(([, template]) =>
            Object.entries<any>(template).some(
                ([section, body]) =>
                    section !== "Resources" && JSON.stringify(body).includes(needle)
            )
        )
        .map(([stack]) => stack);

const associations = (s: SynthResult) => s.ofType("AWS::WAFv2::WebACLAssociation");

const stageAssociations = (s: SynthResult) =>
    associations(s).filter((a) =>
        SynthResult.flatten(a.properties.ResourceArn).endsWith("/stages/api")
    );

/** Associations whose resource is a `Ref` to a load balancer of their own template. */
const loadBalancerAssociations = (s: SynthResult) => {
    const loadBalancers = s.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer");
    return associations(s).filter((a) =>
        loadBalancers.some(
            (lb) => lb.stack === a.stack && a.properties.ResourceArn?.Ref === lb.logicalId
        )
    );
};

const restApi = (s: SynthResult): Resource => {
    const apis = s.ofType("AWS::ApiGateway::RestApi");
    expect(apis).toHaveLength(1);
    return apis[0];
};

/** The origin verification secret's rotation function: one on a CloudFront deployment, else none. */
const rotationFunctions = (s: SynthResult): Resource[] =>
    s.where(
        "AWS::Lambda::Function",
        (r) =>
            SynthResult.flatten(r.properties.Handler) ===
            "handlers.auth.apiOriginVerifyRotation.lambda_handler"
    );

/** The policies attached to the rotation function's role that have a statement naming `arn`. */
const rotationPoliciesNaming = (s: SynthResult, arn: string): Resource[] =>
    rotationFunctions(s).flatMap((fn) =>
        s.where(
            "AWS::IAM::Policy",
            (p) =>
                p.stack === fn.stack &&
                ((p.properties.Roles ?? []) as any[]).some(
                    (ref) => ref?.Ref === fn.properties.Role?.["Fn::GetAtt"]?.[0]
                ) &&
                statementsNaming([p], arn).length > 0
        )
    );

/** The statements of `policies` whose resources include `arn`. */
const statementsNaming = (policies: Resource[], arn: string): any[] =>
    policies
        .flatMap((p) => (p.properties.PolicyDocument?.Statement ?? []) as any[])
        .filter((st) => ([] as unknown[]).concat(st.Resource ?? []).includes(arn));

const specPaths = (s: SynthResult): string[] => Object.keys(restApi(s).properties.Body.paths);

/**
 * Every gateway response resource of the REST API is in its definition too, with the same status
 * code, headers and body: an import of the definition resets each response it omits.
 */
const expectGatewayResponsesInDefinition = (s: SynthResult) => {
    const inDefinition = restApi(s).properties.Body["x-amazon-apigateway-gateway-responses"] ?? {};
    const responses = s.ofType("AWS::ApiGateway::GatewayResponse");
    expect(responses).toHaveLength(3);
    expect(Object.keys(inDefinition).sort()).toEqual(
        responses.map((r) => r.properties.ResponseType).sort()
    );
    for (const r of responses) {
        expect(inDefinition[r.properties.ResponseType]).toEqual({
            ...(r.properties.StatusCode ? { statusCode: r.properties.StatusCode } : {}),
            responseParameters: r.properties.ResponseParameters,
            ...(r.properties.ResponseTemplates
                ? { responseTemplates: r.properties.ResponseTemplates }
                : {}),
        });
    }
};

/** Values of every `path-pattern` condition of a listener rule. */
const pathPatterns = (rule: Resource): string[] =>
    ((rule.properties.Conditions ?? []) as any[])
        .filter((c) => c.Field === "path-pattern")
        .flatMap((c) => c.PathPatternConfig?.Values ?? c.Values ?? []);

describe.each([CLOUDFRONT, ALB, ALB_PRIVATE, API_ONLY])("WAF topology: $title", (t) => {
    let s: SynthResult;
    const { regional, cloudfront } = sentinelsOf(t);

    beforeAll(() => {
        s = synth(t);
    });

    it("associates the regional web ACL with the REST API stage, once", () => {
        const stage = stageAssociations(s);
        expect(stage).toHaveLength(1);
        expect(stage[0].properties.WebACLArn).toBe(regional);
    });

    it("carries the regional ACL ARN on the associations and the origin verification rotation alone", () => {
        // The rotation function updates the regional ACL's scope-down during a rotation, so on a
        // CloudFront deployment it has the ARN in its environment and in its role policy.
        const rotation =
            t === CLOUDFRONT
                ? [...rotationFunctions(s), ...rotationPoliciesNaming(s, regional)]
                : [];
        expect(s.grep(regional).map(where).sort()).toEqual(
            [...associations(s), ...rotation].map(where).sort()
        );
        expect(outsideResources(s, regional)).toEqual([]);
    });

    it("carries the CloudFront ACL ARN on the distribution and the rotation policy alone, and only with CloudFront", () => {
        // UpdateDistribution resubmits the distribution's web ACL, so the rotation role may read it.
        const expected =
            t === CLOUDFRONT
                ? [
                      ...s.ofType("AWS::CloudFront::Distribution"),
                      ...rotationPoliciesNaming(s, cloudfront),
                  ]
                : [];
        expect(s.grep(cloudfront).map(where).sort()).toEqual(expected.map(where).sort());
        expect(outsideResources(s, cloudfront)).toEqual([]);
    });

    it("builds the origin verification rotation only with CloudFront, reading both ACLs and updating the regional one", () => {
        if (t !== CLOUDFRONT) {
            expect(rotationFunctions(s)).toEqual([]);
            return;
        }
        const functions = rotationFunctions(s);
        expect(functions).toHaveLength(1);
        expect(functions[0].properties.Environment.Variables.ORIGIN_VERIFY_WEB_ACL_ARN).toBe(
            regional
        );
        const policiesOf = (arn: string) => rotationPoliciesNaming(s, arn);
        expect(policiesOf(regional)).toHaveLength(1);
        expect(statementsNaming(policiesOf(regional), regional)).toEqual([
            {
                Action: ["wafv2:GetWebACL", "wafv2:UpdateWebACL"],
                Effect: "Allow",
                Resource: regional,
            },
        ]);
        expect(statementsNaming(policiesOf(cloudfront), cloudfront)).toEqual([
            { Action: "wafv2:GetWebACL", Effect: "Allow", Resource: cloudfront },
        ]);
    });

    it("keeps the logical ids of the DEFAULT_4XX and DEFAULT_5XX responses", () => {
        // A new logical id makes CloudFormation create the new response and then delete the old
        // one, which resets that response type on the API to its default, CORS headers included.
        const ids = Object.fromEntries(
            s
                .ofType("AWS::ApiGateway::GatewayResponse")
                .map((r) => [r.properties.ResponseType, r.logicalId])
        );
        expect(ids.DEFAULT_4XX).toBe("RestApiGatewayGatewayResponseDefault4XX2DDDF540");
        expect(ids.DEFAULT_5XX).toBe("RestApiGatewayGatewayResponseDefault5XXE69C23CE");
    });

    it("builds the gateway responses on the REST API and ties them to its deployment", () => {
        const api = restApi(s);
        const responses = s.ofType("AWS::ApiGateway::GatewayResponse");
        expect(responses.map((r) => r.properties.ResponseType).sort()).toEqual([
            "DEFAULT_4XX",
            "DEFAULT_5XX",
            "WAF_FILTERED",
        ]);
        for (const r of responses) {
            expect(r.stack).toBe(api.stack);
            expect(r.properties.RestApiId).toEqual({ Ref: api.logicalId });
        }
        const waf = responses.find((r) => r.properties.ResponseType === "WAF_FILTERED");
        expect(waf?.properties.StatusCode).toBe("403");
        const body = JSON.parse(waf?.properties.ResponseTemplates?.["application/json"] ?? "{}");
        expect(body.blockedBy).toBe("waf");
        expect(body.requestId).toBe("$context.extendedRequestId");

        const deployments = s.ofType("AWS::ApiGateway::Deployment");
        expect(deployments).toHaveLength(1);
        expect(deployments[0].raw.DependsOn ?? []).toEqual(
            expect.arrayContaining(responses.map((r) => r.logicalId))
        );
    });

    it("carries the gateway responses in the REST API definition, as the resources have them", () => {
        expectGatewayResponsesInDefinition(s);
    });

    it("puts the CORS headers on every gateway response, allowing the preflight's headers", () => {
        // A browser reads a cross-origin response only when it carries Access-Control-Allow-Origin,
        // so without it the web app never sees the WAF_FILTERED body.
        const allowHeaders = Array.from(
            new Set(
                Object.values<any>(restApi(s).properties.Body.paths).map(
                    (operations) =>
                        operations.options?.["x-amazon-apigateway-integration"]?.responses?.default
                            ?.responseParameters?.[
                            "method.response.header.Access-Control-Allow-Headers"
                        ]
                )
            )
        );
        expect(allowHeaders).toHaveLength(1);
        expect(allowHeaders[0]).toContain("Authorization");
        const responses = s.ofType("AWS::ApiGateway::GatewayResponse");
        expect(responses).toHaveLength(3);
        for (const r of responses) {
            expect(r.properties.ResponseParameters).toEqual({
                "gatewayresponse.header.Access-Control-Allow-Origin": "'*'",
                "gatewayresponse.header.Access-Control-Allow-Headers": allowHeaders[0],
            });
        }
    });
});

describe("WAF topology: commercial, CloudFront", () => {
    let s: SynthResult;
    const { regional, cloudfront } = sentinelsOf(CLOUDFRONT);

    beforeAll(() => {
        s = synth(CLOUDFRONT);
    });

    it("attaches the CloudFront web ACL to the one distribution", () => {
        const distributions = s.ofType("AWS::CloudFront::Distribution");
        expect(distributions).toHaveLength(1);
        expect(distributions[0].properties.DistributionConfig.WebACLId).toBe(cloudfront);
    });

    it("has the stage association alone, and none on a load balancer", () => {
        expect(loadBalancerAssociations(s)).toEqual([]);
        expect(s.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer")).toEqual([]);
        expect(associations(s).map(where)).toEqual(stageAssociations(s).map(where));
        expect(associations(s)).toHaveLength(1);
        expect(associations(s)[0].properties.WebACLArn).toBe(regional);
    });

    it("forwards /api/* to the stage host with the viewer's path, and the anonymous routes under the stage", () => {
        const config = s.ofType("AWS::CloudFront::Distribution")[0].properties.DistributionConfig;
        const behaviors: any[] = config.CacheBehaviors ?? [];
        const apiBehaviors = behaviors.filter((b) => String(b.PathPattern).startsWith("/api"));
        expect(apiBehaviors.map((b) => b.PathPattern).sort()).toEqual(
            ["/api/*", ...API_STAGE_PREFIXED_ROUTE_PATHS].sort()
        );
        const originOf = (b: any) =>
            (config.Origins as any[]).find((o) => o.Id === b.TargetOriginId);
        for (const b of apiBehaviors) {
            const origin = originOf(b);
            expect(origin?.CustomOriginConfig).toBeDefined();
            expect(SynthResult.flatten(origin.DomainName)).toMatch(
                new RegExp(`\\.execute-api\\.${TARGET.commercial.region}\\.amazonaws\\.com$`)
            );
            // `/api/*` keeps the viewer's path, which already starts with the stage; the exact
            // paths are routes registered under the stage's own `/api/`, so the stage is prepended.
            expect(origin.OriginPath ?? "").toBe(
                b.PathPattern === "/api/*" ? "" : `/${API_GATEWAY_STAGE_NAME}`
            );
        }
        const apiOrigins = new Set(apiBehaviors.map((b) => b.TargetOriginId));
        const others = [
            config.DefaultCacheBehavior,
            ...behaviors.filter((b) => !apiBehaviors.includes(b)),
        ];
        expect(others.filter((b) => apiOrigins.has(b.TargetOriginId))).toEqual([]);
    });

    it("has only the two anonymous routes under /api/ in the spec, and no greedy path there", () => {
        const paths = specPaths(s);
        // Control: the full spec is present (the commercial template emits 100 paths).
        expect(paths.length).toBeGreaterThan(90);
        expect(paths.filter((p) => p.startsWith("/api/")).sort()).toEqual(
            [...API_STAGE_PREFIXED_ROUTE_PATHS].sort()
        );
        expect(paths.filter((p) => p.startsWith("/{"))).toEqual([]);
        expect(paths.filter((p) => p.startsWith("/api/") && p.includes("+}"))).toEqual([]);
    });
});

describe.each([ALB, ALB_PRIVATE])("WAF topology: $title", (t) => {
    let s: SynthResult;
    const { regional } = sentinelsOf(t);

    beforeAll(() => {
        s = synth(t);
    });

    it("builds the REST API with the endpoint type under test", () => {
        expect(restApi(s).properties.EndpointConfiguration.Types).toEqual([
            t === ALB_PRIVATE ? "PRIVATE" : "REGIONAL",
        ]);
    });

    it("associates the regional web ACL with the stage and the load balancer, and nothing else", () => {
        const loadBalancers = s.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer");
        expect(loadBalancers).toHaveLength(1);
        const onLoadBalancer = loadBalancerAssociations(s);
        expect(onLoadBalancer).toHaveLength(1);
        expect(onLoadBalancer[0].properties.ResourceArn).toEqual({
            Ref: loadBalancers[0].logicalId,
        });
        expect(onLoadBalancer[0].properties.WebACLArn).toBe(regional);
        expect(associations(s)).toHaveLength(2);
        expect(associations(s).map(where).sort()).toEqual(
            [...stageAssociations(s), ...onLoadBalancer].map(where).sort()
        );
    });

    it("has no CloudFront distribution", () => {
        expect(s.ofType("AWS::CloudFront::Distribution")).toEqual([]);
    });
});

/**
 * Whether an ALB path pattern matches a request path: case-sensitive, `*` for any run of characters
 * (none included) and `?` for exactly one, over the path alone, never the query string.
 */
const albPathMatches = (pattern: string, requestPath: string): boolean =>
    new RegExp(
        `^${Array.from(pattern, (ch) =>
            ch === "*" ? ".*" : ch === "?" ? "." : ch.replace(/[.+^${}()|[\]\\]/g, "\\$&")
        ).join("")}$`
    ).test(requestPath);

/**
 * What the listener answers for `url` (a path with an optional query), from its rules in priority
 * order: `forward`, or the redirect location. `#{path}` is the request path without its leading
 * slash, and a redirect with no `Query` keeps the request's query string.
 */
const albAnswer = (rules: Resource[], url: string): string => {
    const [requestPath, query] = url.split("?");
    const rule = [...rules]
        .sort((a, b) => Number(a.properties.Priority) - Number(b.properties.Priority))
        .find((r) => pathPatterns(r).some((p) => albPathMatches(p, requestPath)));
    if (!rule) return "default";
    const action = (rule.properties.Actions as any[])[0];
    if (action.Type !== "redirect") return action.Type;
    const config = action.RedirectConfig;
    const location = `${config.Host ? `https://${SynthResult.flatten(config.Host)}` : ""}${(
        config.Path ?? "/#{path}"
    ).replace("#{path}", requestPath.slice(1))}`;
    return config.Query === undefined && query !== undefined ? `${location}?${query}` : location;
};

const ALB_COMMERCIAL: Topology = {
    title: "commercial, ALB",
    template: "commercial",
    mutate: (c) => {
        c.app.useCloudFront.enabled = false;
        c.app.useAlb.enabled = true;
        c.app.useAlb.usePublicSubnet = false;
        c.app.useAlb.addAlbS3SpecialVpcEndpoint = true;
        c.app.useAlb.domainHost = "vams-t1-alb.example.com";
        c.app.useAlb.certificateArn = `arn:aws:acm:us-east-1:${ACCOUNT}:certificate/11111111-2222-3333-4444-555555555555`;
        c.app.useAlb.optionalHostedZoneId = "";
        c.app.useGlobalVpc.enabled = true;
    },
    mutateKey: "waf-topology-alb-commercial",
};
const ALB_EUSC: Topology = {
    title: "eusovereign, ALB",
    template: "eusovereign",
    mutate: () => {
        // The shipped eusovereign template fronts the app with the ALB.
    },
    mutateKey: "waf-topology-alb-eusc",
};

describe.each([
    { t: ALB_COMMERCIAL, partition: "aws" },
    { t: ALB, partition: "aws-us-gov" },
    { t: ALB_EUSC, partition: "aws-eusc" },
])("WAF topology: $t.title listener rules", ({ t, partition }) => {
    let s: SynthResult;
    let rules: Resource[];
    let api: string;

    /** The one rule whose path patterns are exactly `patterns`. */
    const ruleFor = (...patterns: string[]): Resource => {
        const found = rules.filter(
            (r) => JSON.stringify(pathPatterns(r)) === JSON.stringify(patterns)
        );
        expect(found).toHaveLength(1);
        return found[0];
    };
    const priorityOf = (...patterns: string[]): number =>
        Number(ruleFor(...patterns).properties.Priority);

    beforeAll(() => {
        s = synth(t);
        rules = s.ofType("AWS::ElasticLoadBalancingV2::ListenerRule");
        api = `https://${SynthResult.flatten(
            ruleFor("/secure-config*").properties.Actions[0].RedirectConfig.Host
        )}`;
    });

    it("synthesizes the partition under test, with every rule on the one HTTPS listener", () => {
        expect(s.partition).toBe(partition);
        expect(rules.length).toBe(7);
        const listeners = new Set(rules.map((r) => JSON.stringify(r.properties.ListenerArn)));
        expect(listeners.size).toBe(1);
        expect(api).toMatch(/^https:\/\/\$\{[^}]+\}\.execute-api\./);
    });

    it("redirects the stage-prefixed routes to /api/#{path} and every other /api/* path to /#{path}", () => {
        const prefixed = ruleFor(...API_STAGE_PREFIXED_ROUTE_PATHS);
        const catchAll = ruleFor("/api/*");
        for (const [rule, path] of [
            [prefixed, `/${API_GATEWAY_STAGE_NAME}/#{path}`],
            [catchAll, "/#{path}"],
        ] as Array<[Resource, string]>) {
            const actions: any[] = rule.properties.Actions;
            expect(actions).toHaveLength(1);
            expect(actions[0].Type).toBe("redirect");
            expect(actions[0].RedirectConfig).toEqual({
                Host: ruleFor("/secure-config*").properties.Actions[0].RedirectConfig.Host,
                Path: path,
                Port: "443",
                Protocol: "HTTPS",
                StatusCode: "HTTP_302",
            });
        }
    });

    it("keeps the /secure-config* redirect to the stage", () => {
        const actions: any[] = ruleFor("/secure-config*").properties.Actions;
        expect(actions).toHaveLength(1);
        expect(actions[0].RedirectConfig.Path).toBe(`/${API_GATEWAY_STAGE_NAME}/#{path}`);
        expect(actions[0].RedirectConfig.StatusCode).toBe("HTTP_302");
        expect(actions[0].RedirectConfig.Query).toBeUndefined();
    });

    it("evaluates both /api rules ahead of '*/*.*' and every other rule a /api/ path can match", () => {
        const prefixed = priorityOf(...API_STAGE_PREFIXED_ROUTE_PATHS);
        const catchAll = priorityOf("/api/*");
        expect(prefixed).toBeLessThan(catchAll);
        for (const later of ["*/*.*", "*/", "/*"]) {
            expect(catchAll).toBeLessThan(priorityOf(later));
        }
        // A rule ahead of them starts with a literal that rules out every /api/ path.
        const disjointFromApi = (pattern: string): boolean => {
            const literal = pattern.split(/[*?]/)[0];
            return !literal.startsWith("/api/") && !"/api/".startsWith(literal);
        };
        const earlier = rules.filter((r) => Number(r.properties.Priority) < prefixed);
        expect(earlier.flatMap(pathPatterns).sort()).toEqual(["/index.html*", "/secure-config*"]);
        for (const rule of earlier) {
            expect(pathPatterns(rule).every(disjointFromApi)).toBe(true);
        }
        expect(["/*", "*/", "*/*.*"].map(disjointFromApi)).toEqual([false, false, false]);
    });

    it.each([
        ["/api/amplify-config", "/api/api/amplify-config"],
        ["/api/version", "/api/api/version"],
        ["/api/version?probe=1", "/api/api/version?probe=1"],
        ["/api/database", "/api/database"],
        ["/api/a/b", "/api/a/b"],
        ["/api/database/db1/assets/a1/model.glb", "/api/database/db1/assets/a1/model.glb"],
        ["/api/database?maxItems=5&startingToken=x", "/api/database?maxItems=5&startingToken=x"],
        ["/api/", "/api/"],
        ["/api/amplify-config/", "/api/amplify-config/"],
        ["/secure-config", "/api/secure-config"],
    ])("answers %s with a redirect to the stage URL %s", (url, stagePath) => {
        expect(albAnswer(rules, url)).toBe(`${api}${stagePath}`);
    });

    it.each([
        ["/api", "/index.html"],
        ["/apifoo", "/index.html"],
        ["/", "/index.html"],
        ["/assets/index-abc.js", "forward"],
        ["/index.html", "forward"],
    ])("answers %s, which is not under /api/, from the web app: %s", (url, answer) => {
        expect(albAnswer(rules, url)).toBe(answer);
    });

    // A stack deployed with the earlier rule set holds priorities 1 to 6 under the
    // WebAppnListenerRule* ids. CloudFormation creates a renamed rule before it deletes the old one and
    // changes priorities in place, so a number shared with a rule still present fails the update
    // (PriorityInUse), and a rollback restores the earlier numbers before it deletes added rules.
    it("never reuses a priority or a construct id a deployed rule set can still hold", () => {
        expect(rules.some((r) => r.logicalId.includes("WebAppnListenerRuleBackendAPI"))).toBe(
            false
        );
        const priorities = rules.map((r) => Number(r.properties.Priority));
        expect(new Set(priorities).size).toBe(priorities.length);
        const kept: Record<string, number> = {
            WebAppnListenerRuleBackendSecureConfig: 2,
            WebAppnListenerRuleBackendIndex: 3,
        };
        for (const rule of rules) {
            const id = Object.keys(kept).find((k) => rule.logicalId.includes(k));
            const priority = Number(rule.properties.Priority);
            if (id) {
                expect(priority).toBe(kept[id]);
            } else {
                expect(priority).toBeGreaterThan(6);
            }
        }
    });

    it("moves the three wide rules widest first, so they keep their order at every step", () => {
        const dependsOn = (r: Resource): string[] => ([] as string[]).concat(r.raw.DependsOn ?? []);
        expect(dependsOn(ruleFor("*/*.*"))).toContain(ruleFor("*/").logicalId);
        expect(dependsOn(ruleFor("*/"))).toContain(ruleFor("/*").logicalId);
    });

    it("sits on the load balancer the regional web ACL is associated with", () => {
        const loadBalancers = s.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer");
        expect(loadBalancers).toHaveLength(1);
        const onLoadBalancer = loadBalancerAssociations(s);
        expect(onLoadBalancer).toHaveLength(1);
        expect(onLoadBalancer[0].properties.WebACLArn).toBe(sentinelsOf(t).regional);
        const listener = s
            .ofType("AWS::ElasticLoadBalancingV2::Listener")
            .find((l) => l.properties.Port === 443);
        expect(listener?.properties.LoadBalancerArn).toEqual({ Ref: loadBalancers[0].logicalId });
        for (const rule of rules) {
            expect(rule.properties.ListenerArn).toEqual({ Ref: listener!.logicalId });
        }
    });
});

describe("WAF topology: commercial, API only", () => {
    let s: SynthResult;

    beforeAll(() => {
        s = synth(API_ONLY);
    });

    it("has the stage association alone, with no distribution and no load balancer", () => {
        expect(s.ofType("AWS::CloudFront::Distribution")).toEqual([]);
        expect(s.ofType("AWS::ElasticLoadBalancingV2::LoadBalancer")).toEqual([]);
        expect(associations(s)).toHaveLength(1);
        expect(associations(s).map(where)).toEqual(stageAssociations(s).map(where));
    });
});

const WAF_OFF_CLOUDFRONT: Topology = {
    title: "commercial, CloudFront, WAF off",
    template: "commercial",
    mutate: (c) => {
        c.app.useWaf = false;
    },
    mutateKey: "waf-topology-cloudfront-waf-off",
};
const WAF_OFF_ALB: Topology = {
    title: "govcloud, ALB, WAF off",
    template: "govcloud",
    mutate: (c) => {
        c.app.useWaf = false;
    },
    mutateKey: "waf-topology-alb-waf-off",
};

/** Whether a resource's properties hold an AWS WAF ARN or ARN part. */
const propertiesNameWaf = (r: Resource): boolean =>
    JSON.stringify(r.properties ?? {}).includes(":wafv2:");

/** The gateway responses by response type, without the stack they are in. */
const gatewayResponsesByType = (s: SynthResult) =>
    Object.fromEntries(
        s
            .ofType("AWS::ApiGateway::GatewayResponse")
            .map((r) => [r.properties.ResponseType, { logicalId: r.logicalId, ...r.properties }])
    );

describe.each([
    { off: WAF_OFF_CLOUDFRONT, on: CLOUDFRONT },
    { off: WAF_OFF_ALB, on: ALB },
])("WAF topology: $off.title", ({ off, on }) => {
    let s: SynthResult;
    let withWaf: SynthResult;

    beforeAll(() => {
        // The core stack gets no ACL ARN with WAF off, as in the no-WAF branch of bin/infra.ts.
        s = synthTemplate(off.template, { mutate: off.mutate, mutateKey: off.mutateKey });
        withWaf = synth(on);
    });

    it("synthesizes the same fronting as with WAF on", () => {
        expect(s.ofType("AWS::ApiGateway::RestApi")).toHaveLength(1);
        for (const type of [
            "AWS::CloudFront::Distribution",
            "AWS::ElasticLoadBalancingV2::LoadBalancer",
        ]) {
            expect(s.ofType(type)).toHaveLength(withWaf.ofType(type).length);
        }
    });

    it("has no web ACL, no association and no WAF ARN in any template", () => {
        expect(associations(withWaf).length).toBeGreaterThan(0);
        expect(s.ofType("AWS::WAFv2::WebACL")).toEqual([]);
        expect(associations(s)).toEqual([]);
        // Properties only: a resource's Metadata carries the CDK Nag suppressions, one of which is a
        // pattern for the managed rule group ARNs the rotation function may name with WAF on.
        expect(s.resources.filter(propertiesNameWaf).map(where)).toEqual([]);
        // Control: with WAF on, the properties name the web ACLs.
        expect(withWaf.resources.filter(propertiesNameWaf).length).toBeGreaterThan(0);
        expect(outsideResources(s, ":wafv2:")).toEqual([]);
    });

    it("attaches no web ACL to the distribution", () => {
        for (const d of s.ofType("AWS::CloudFront::Distribution")) {
            expect(d.properties.DistributionConfig.WebACLId ?? "").toBe("");
        }
    });

    it("carries the gateway responses in the REST API definition, as the resources have them", () => {
        expectGatewayResponsesInDefinition(s);
    });

    it("keeps every gateway response, with the same logical ids, headers and bodies", () => {
        const responses = gatewayResponsesByType(s);
        expect(Object.keys(responses).sort()).toEqual([
            "DEFAULT_4XX",
            "DEFAULT_5XX",
            "WAF_FILTERED",
        ]);
        expect(responses).toEqual(gatewayResponsesByType(withWaf));
    });
});
