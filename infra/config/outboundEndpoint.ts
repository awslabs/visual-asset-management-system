/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The check `getConfig()` applies to a configured outbound endpoint that VAMS sends credentials to:
 * the Physna Sync API base and token endpoints and the Miris API base URL. The ConfigBuilder mirrors
 * it in `isInternalEndpointHost` (documentation/docusaurus-site/src/components/ConfigBuilder/ruleHelpers.ts).
 *
 * Kept free of other imports so config.ts and the add-on configuration modules under addon/ can both
 * use it.
 */

/**
 * True when a URL host names the local host, the deployment's network or another address that is not
 * a public service.
 *
 * `hostname` is `URL.hostname`, which the URL parser has already normalized: a dotless or decimal IPv4
 * form (`https://0/`, `https://2130706433/`) arrives dotted, and an IPv6 address that embeds an IPv4
 * address arrives in hex (`[::ffff:127.0.0.1]` as `::ffff:7f00:1`, `[::127.0.0.1]` as `::7f00:1`), so
 * the patterns below see one spelling per address. A domain name keeps its trailing dots
 * (`localhost.`), which name the same host, so they are removed before the name checks. The check
 * reads the host string and does not resolve DNS.
 */
export function isInternalEndpointHost(hostname: string): boolean {
    const host = hostname
        .toLowerCase()
        .replace(/^\[|\]$/g, "")
        .replace(/\.+$/, "");
    return (
        // A name with no dot (`instance-data`, `localhost`, or nothing at all) is completed by the
        // resolver's search domains. An IPv4 address always has dots and an IPv6 address colons.
        (!host.includes(".") && !host.includes(":")) ||
        host === "localhost" ||
        host.endsWith(".localhost") ||
        host.endsWith(".local") ||
        host.endsWith(".internal") ||
        host === "::1" ||
        host === "::" || // IPv6 unspecified
        /^::([0-9a-f]{1,4}(:[0-9a-f]{1,4})?)?$/.test(host) || // ::/96, IPv4-compatible IPv6
        /^64:ff9b::([0-9a-f]{1,4}(:[0-9a-f]{1,4})?)?$/.test(host) || // 64:ff9b::/96, NAT64
        /^64:ff9b:1:/.test(host) || // 64:ff9b:1::/48, local-use NAT64
        /^0\./.test(host) || // 0.0.0.0/8, which reaches the local host on Linux
        /^127\./.test(host) ||
        /^169\.254\./.test(host) || // link-local, including the instance metadata endpoint
        /^10\./.test(host) ||
        /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(host) || // 100.64.0.0/10, shared address space
        /^192\.168\./.test(host) ||
        /^172\.(1[6-9]|2\d|3[01])\./.test(host) ||
        /^::ffff:/.test(host) || // IPv4-mapped IPv6, whatever IPv4 address it maps
        /^fe[89ab][0-9a-f]:/.test(host) || // IPv6 link-local, fe80::/10
        /^(fc|fd)[0-9a-f]{2}:/.test(host) // IPv6 unique-local
    );
}

/**
 * Requires a configured outbound endpoint to be HTTPS and to name an external service.
 *
 * `new URL(x)` succeeds for `http://169.254.169.254/` and `http://internal.corp/token` alike, so
 * parseability establishes nothing about either confidentiality or destination. The caller checks
 * that `endpoint` parses first and reports a malformed value with its own message.
 */
export function validateOutboundHttpsEndpoint(endpoint: string, configPath: string): void {
    const url = new URL(endpoint);
    if (url.protocol !== "https:") {
        throw new Error(
            `Configuration Error: ${configPath} must use https, or the credentials VAMS sends to it ` +
                `travel in cleartext. Got: ${endpoint}`
        );
    }
    if (isInternalEndpointHost(url.hostname)) {
        throw new Error(
            `Configuration Error: ${configPath} must name an external service. Its host ` +
                `(${url.hostname}) is a loopback, link-local, or private address, another reserved ` +
                `address, or a single-label, localhost, .local or .internal name. The check reads the ` +
                `host as written and does not resolve it. Got: ${endpoint}`
        );
    }
}
