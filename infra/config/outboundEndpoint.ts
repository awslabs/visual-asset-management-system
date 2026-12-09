/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The host checks `getConfig()` applies to a configured endpoint that VAMS sends credentials to:
 * `isInternalHostname` for an outbound endpoint (the Physna Sync API base and token endpoints and the
 * Miris API base URL), and `isLocalHostname`, its loopback, link-local and unspecified subset, for an
 * endpoint that is reached inside the VPC. The ConfigBuilder mirrors both in
 * documentation/docusaurus-site/src/components/ConfigBuilder/ruleHelpers.ts.
 *
 * Both take `URL.hostname`, which the URL parser has already normalized: a dotless or decimal IPv4
 * form (`https://0/`, `https://2130706433/`) arrives dotted, and an IPv6 address that embeds an IPv4
 * address arrives in hex (`[::ffff:127.0.0.1]` as `::ffff:7f00:1`, `[::127.0.0.1]` as `::7f00:1`), so
 * the patterns below see one spelling per address. A domain name keeps its trailing dots
 * (`localhost.`), which name the same host, so they are removed before the name checks. The checks
 * read the host string and do not resolve DNS.
 *
 * Kept free of other imports so config.ts and the add-on configuration modules under addon/ can all
 * use it.
 */

/** `URL.hostname` in lower case, without IPv6 brackets or a domain name's trailing dots. */
function normalizeHostname(hostname: string): string {
    return hostname
        .toLowerCase()
        .replace(/^\[|\]$/g, "")
        .replace(/\.+$/, "");
}

/**
 * The IPv4 address, dotted, that an IPv6 host carries in its last 32 bits as an IPv4-mapped
 * (`::ffff:0:0/96`), IPv4-translated (`::ffff:0:0:0/96`), IPv4-compatible (`::/96`, which includes
 * `::1` and `::`) or NAT64 (`64:ff9b::/96`, and that layout in `64:ff9b:1::/48`) address; undefined
 * for any other host. The URL parser compresses the zero groups, so each form has one spelling.
 */
function embeddedIpv4(host: string): string | undefined {
    const match =
        /^(?:::ffff:(?:0:)?([0-9a-f]{1,4}):([0-9a-f]{1,4})|::(?:([0-9a-f]{1,4}):)?([0-9a-f]{1,4})?|64:ff9b:(?:1:)?:(?:([0-9a-f]{1,4}):)?([0-9a-f]{1,4})?)$/.exec(
            host
        );
    if (!match) return undefined;
    const high = parseInt(match[1] ?? match[3] ?? match[5] ?? "0", 16);
    const low = parseInt(match[2] ?? match[4] ?? match[6] ?? "0", 16);
    return [high >> 8, high & 255, low >> 8, low & 255].join(".");
}

/**
 * True when a URL host names the local host: a loopback, link-local or unspecified address, in any
 * of the IPv6 forms that embed one, or a localhost name. Private addresses and names are not local.
 */
export function isLocalHostname(hostname: string): boolean {
    const host = normalizeHostname(hostname);
    const ipv4 = embeddedIpv4(host) ?? host;
    return (
        // localhost and the loopback aliases a default hosts file lists
        /^(localhost[46]?|ip6-(localhost|loopback))(\.localdomain[46]?)?$/.test(host) ||
        host.endsWith(".localhost") ||
        /^0\./.test(ipv4) || // 0.0.0.0/8, which reaches the local host on Linux; `::` and `::1` too
        /^127\./.test(ipv4) ||
        /^169\.254\./.test(ipv4) || // link-local, including the instance metadata endpoint
        /^fe[89ab][0-9a-f]:/.test(host) // IPv6 link-local, fe80::/10
    );
}

/**
 * True when a URL host names the local host, the deployment's network or another address that is not
 * a public service.
 */
export function isInternalHostname(hostname: string): boolean {
    const host = normalizeHostname(hostname);
    return (
        isLocalHostname(host) ||
        // A name with no dot (`instance-data`, or nothing at all) is completed by the resolver's
        // search domains. An IPv4 address always has dots and an IPv6 address colons.
        (!host.includes(".") && !host.includes(":")) ||
        host.endsWith(".local") ||
        host.endsWith(".localdomain") ||
        host.endsWith(".internal") ||
        /^::([0-9a-f]{1,4}(:[0-9a-f]{1,4})?)?$/.test(host) || // ::/96, IPv4-compatible IPv6
        /^64:ff9b::([0-9a-f]{1,4}(:[0-9a-f]{1,4})?)?$/.test(host) || // 64:ff9b::/96, NAT64
        /^64:ff9b:1:/.test(host) || // 64:ff9b:1::/48, local-use NAT64
        /^10\./.test(host) ||
        /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(host) || // 100.64.0.0/10, shared address space
        /^192\.168\./.test(host) ||
        /^172\.(1[6-9]|2\d|3[01])\./.test(host) ||
        /^::ffff:/.test(host) || // IPv4-mapped IPv6, whatever IPv4 address it maps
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
    if (isInternalHostname(url.hostname)) {
        throw new Error(
            `Configuration Error: ${configPath} must name an external service. Its host ` +
                `(${url.hostname}) is a loopback, link-local, or private address, another reserved ` +
                `address, or a single-label, localhost, .local, .localdomain or .internal name. The ` +
                `check reads the host as written and does not resolve it. Got: ${endpoint}`
        );
    }
}
