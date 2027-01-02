/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type {
    ApiBuilder4NestedStack,
    ApiBuilder4NestedStackProps,
} from "./apiBuilder4-nestedStack";

/**
 * Builds the API route families that live in ApiBuilder4 (#3165). The ApiBuilder4 constructor calls
 * this once with the stack as scope and its props: `config`, `storageResources`,
 * `lambdaCommonBaseLayer`, `vpc` and `subnets` are what a builder in `lib/lambdaBuilder/` takes (see
 * `buildAuditLogService` in ApiBuilder3), and `stack.attachRoutes(fn, routes)` registers each route.
 *
 * It builds nothing yet. A new route family adds its builder call here, for example:
 *
 *     const fn = buildMyService(stack, props.lambdaCommonBaseLayer, props.storageResources,
 *         props.config, props.vpc, props.subnets);
 *     stack.attachRoutes(fn, MY_SERVICE_ROUTES);
 *
 * plus the function's IAM5 nag suppressions, scoped with `appliesTo`, on `stack`.
 */
export function buildApiBuilder4Routes(
    stack: ApiBuilder4NestedStack,
    props: ApiBuilder4NestedStackProps
): void {
    void stack;
    void props;
}
