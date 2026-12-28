import * as cdk from "aws-cdk-lib";
import { HttpMethod } from "aws-cdk-lib/aws-apigatewayv2";
import { ApiBuilder4NestedStack } from "../../lib/nestedStacks/apiLambda/apiBuilder4-nestedStack";
import { RouteRegistry } from "../../lib/nestedStacks/apiLambda/apiRouteRegistry";
import { newTestApp } from "../support/testApp";

// A feature places its routes in ApiBuilder4 with attachRoutes (#3165).
describe("ApiBuilder4NestedStack.attachRoutes", () => {
    const build = (registry: RouteRegistry): ApiBuilder4NestedStack => {
        const root = new cdk.Stack(newTestApp(), "Root");
        return new ApiBuilder4NestedStack(root, "ApiBuilder4", {
            registry,
        } as any);
    };
    const fakeFn: any = { functionArn: "arn", functionName: "fn" };

    it("registers each route into the shared registry", () => {
        const registry = new RouteRegistry();
        const stack = build(registry);
        stack.attachRoutes(fakeFn, [
            { routePath: "/example", method: HttpMethod.GET },
            { routePath: "/example", method: HttpMethod.POST },
        ]);
        expect(registry.list().map((r) => `${r.method} ${r.path}`)).toEqual([
            "GET /example",
            "POST /example",
        ]);
    });

    it("registers nothing on its own", () => {
        const registry = new RouteRegistry();
        build(registry);
        expect(registry.list()).toEqual([]);
    });

    it("refuses a duplicate route", () => {
        const registry = new RouteRegistry();
        const stack = build(registry);
        stack.attachRoutes(fakeFn, [{ routePath: "/x", method: HttpMethod.GET }]);
        expect(() =>
            stack.attachRoutes(fakeFn, [{ routePath: "/x", method: HttpMethod.GET }])
        ).toThrow(/duplicate/i);
    });
});
