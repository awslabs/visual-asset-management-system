/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The endpoint host checks the add-ons share: `isInternalHostname`, the outbound check the Physna Sync
 * and Miris Spatial Streaming endpoints use, and `isLocalHostname`, its loopback, link-local and
 * unspecified subset, which the EDH Workstations API endpoint uses because that endpoint is reached
 * inside the VPC. Each layer has one copy of each: `infra/config/outboundEndpoint.ts` for `getConfig()`
 * and the ConfigBuilder's `ruleHelpers.ts`. Each host form below is checked against both copies
 * directly and through every field that uses them, in `getConfig()` and in the ConfigBuilder rule for
 * that field, so a change to one copy, or a field that stops using it, is reported on its own.
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import {
    isInternalHostname as configIsInternalHostname,
    isLocalHostname as configIsLocalHostname,
    validateOutboundHttpsEndpoint,
} from "../../config/outboundEndpoint";
import { validateInternalHttpsEndpoint } from "../../config/addon/edhWorkstationsConfig";
import { newTestApp } from "../support/testApp";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";
import {
    isInternalHostname as builderIsInternalHostname,
    isLocalHostname as builderIsLocalHostname,
    urlHostname,
} from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/ruleHelpers";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

type Mutate = (c: any) => void;

/** A config built from the commercial template with the placeholders getConfig() requires filled. */
function templateFor(mutate: Mutate): any {
    const config = JSON.parse(JSON.stringify(commercialTemplate));
    config.env.region = "us-east-1";
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    mutate(config);
    return config;
}

/** Serves the mutated template as config.json and returns a thunk calling getConfig(). */
function resolve(mutate: Mutate): () => Config.Config {
    const config = templateFor(mutate);
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (p: string, ...rest: unknown[]) => {
            if (typeof p === "string" && p.endsWith("config.json")) return JSON.stringify(config);
            return realReadFileSync(p, ...rest);
        }
    );
    return () => Config.getConfig(newTestApp());
}

afterEach(() => {
    // Restored to delegating rather than cleared, or a later test in this process reads nothing.
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
});

/** One field that sends credentials to a configured endpoint, and how to enable its add-on. */
interface EndpointField {
    /** The path getConfig() names in its message. */
    configPath: string;
    /** The ConfigBuilder rule that reports an internal host for this field. */
    rule: string;
    /** The prefix of the ConfigBuilder rules this field's add-on reports. */
    rulePrefix: string;
    /** The endpoint URL for an authority (`host[:port]`, with userinfo when given). */
    url: (authority: string) => string;
    /** Enables the add-on with every other field valid and sets this field to `endpoint`. */
    set: (c: any, endpoint: string) => void;
}

const PHYSNA_SECRET_ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:vams/physna-AbCdEf"; // pragma: allowlist secret - test placeholder ARN in the example account
const MIRIS_SECRET_ARN =
    "arn:aws:secretsmanager:us-east-1:123456789012:secret:test-miris-api-key-AbCdEf"; // pragma: allowlist secret - test placeholder ARN in the example account

function enablePhysna(c: any): any {
    const physna = c.app.addons.usePhysnaSync;
    physna.enabled = true;
    physna.tenantId = "3f6c1b52-9d24-4a7e-8b0f-1c2d3e4f5a6b";
    physna.credentialsSecretArn = PHYSNA_SECRET_ARN;
    return physna;
}

const FIELDS: EndpointField[] = [
    {
        configPath: "usePhysnaSync.apiBaseEndpoint",
        rule: "physna-endpoint-private-host-api-base",
        rulePrefix: "physna-endpoint-",
        // The API base must end with a slash, which getConfig() checks before the host.
        url: (authority) => `https://${authority}/v3/`,
        set: (c, endpoint) => (enablePhysna(c).apiBaseEndpoint = endpoint),
    },
    {
        configPath: "usePhysnaSync.authTokenEndpoint",
        rule: "physna-endpoint-private-host-auth-token",
        rulePrefix: "physna-endpoint-",
        url: (authority) => `https://${authority}/oauth2/token`,
        set: (c, endpoint) => (enablePhysna(c).authTokenEndpoint = endpoint),
    },
    {
        configPath: "addons.useMirisStreaming.mirisApiBaseUrl",
        rule: "miris-baseurl-private-host",
        rulePrefix: "miris-",
        url: (authority) => `https://${authority}/v1`,
        set: (c, endpoint) => {
            c.app.webUi.allowUnsafeEvalFeatures = true;
            Object.assign(c.app.addons.useMirisStreaming, {
                enabled: true,
                apiKeySecretArn: MIRIS_SECRET_ARN,
                mirisApiBaseUrl: endpoint,
            });
        },
    },
];

/**
 * [authority, what it is] for hosts every field refuses. The URL parser normalizes each one first,
 * so IPv4 in other notations arrives dotted and IPv6 in its compressed hex form.
 */
const REFUSED: [string, string][] = [
    // Names
    ["localhost", "localhost"],
    ["LOCALHOST", "localhost in upper case"],
    ["dev.localhost", ".localhost name"],
    ["printer.local", ".local name"],
    ["token.internal", ".internal name"],
    ["ip-10-0-0-1.ec2.internal", "EC2 internal name"],
    [".localhost", "leading dot"],
    ["localhost.localdomain", "loopback alias of a default hosts file"],
    ["LOCALHOST.LOCALDOMAIN.", "loopback alias, upper case and a trailing dot"],
    ["localhost4.localdomain4", "IPv4 loopback alias"],
    ["localhost6.localdomain6..", "IPv6 loopback alias with two trailing dots"],
    ["printer.localdomain", ".localdomain name"],
    ["Printer.LocalDomain.", ".localdomain name, mixed case and a trailing dot"],
    ["localhost4", "single-label loopback alias"],
    ["ip6-localhost", "single-label IPv6 loopback alias"],
    // Trailing dots name the same host
    ["localhost.", "trailing dot"],
    ["LocalHost.", "trailing dot, mixed case"],
    ["localhost..", "two trailing dots"],
    ["localhost.:443", "trailing dot and a port"],
    ["svc.internal...", "three trailing dots"],
    ["Printer.LOCAL.", ".local with a trailing dot"],
    ["Ip-10-0-0-1.Ec2.Internal.", ".internal with a trailing dot"],
    ["dev.localhost.", ".localhost with a trailing dot"],
    ["10.0.0.1..", "IPv4 with two trailing dots, kept as a name"],
    ["169.254.169.254..", "link-local IPv4 with two trailing dots"],
    ["%6c%6f%63%61%6c%68%6f%73%74.", "percent-encoded name with a trailing dot"],
    ["localhost%2e", "percent-encoded trailing dot"],
    ["localhost%E3%80%82", "ideographic full stop"],
    ["\uff4c\uff4f\uff43\uff41\uff4c\uff48\uff4f\uff53\uff54\u3002", "fullwidth name"],
    ["user:pass@localhost.", "userinfo before the host"],
    ["app.miris.com@localhost.", "a public name as userinfo"],
    // Names with no dot
    ["instance-data", "single-label name"],
    ["metadata.", "single-label name with a trailing dot"],
    ["intranet:8443", "single-label name and a port"],
    ["xn--nxasmq6b", "single-label punycode name"],
    [".", "no name left once the dot is removed"],
    ["..", "two dots only"],
    ["...", "three dots only"],
    // IPv4 loopback, private and link-local
    ["127.0.0.1", "loopback"],
    ["127.1.2.3", "loopback range"],
    ["2130706433", "loopback as a decimal number"],
    ["0x7f.1", "loopback in hex, short form"],
    ["0177.0.0.1", "loopback in octal"],
    ["169.254.169.254", "link-local, the instance metadata address"],
    ["169.254.43518", "link-local, short form"],
    ["0xa9.0xfe.0xa9.0xfe", "link-local in hex"],
    ["169.254.169.254.", "link-local with one trailing dot"],
    ["0x7f000001.", "loopback in hex with a trailing dot"],
    ["127.0.0.1%2e", "loopback with a percent-encoded trailing dot"],
    ["10\uff0e0\uff0e0\uff0e1", "10.0.0.0/8 with fullwidth dots"],
    ["167772161.", "10.0.0.0/8 as a decimal number with a trailing dot"],
    ["012.0.0.1", "10.0.0.0/8 in octal"],
    ["192.168.257", "192.168.0.0/16, short form"],
    ["10.1.2.3", "10.0.0.0/8"],
    ["10.1", "10.0.0.0/8, short form"],
    ["192.168.5.5", "192.168.0.0/16"],
    ["172.16.0.9", "172.16.0.0/12, low end"],
    ["172.31.255.254", "172.16.0.0/12, high end"],
    // IPv4 unspecified and shared
    ["0.0.0.0", "0.0.0.0/8"],
    ["0", "0.0.0.0/8 as one number"],
    ["0.1.2.3", "0.0.0.0/8, not the all-zero address"],
    ["100.64.0.1", "100.64.0.0/10, low end"],
    ["100.100.100.200", "100.64.0.0/10"],
    ["100.127.255.254", "100.64.0.0/10, high end"],
    // IPv6
    ["[::1]", "IPv6 loopback"],
    ["[::]", "IPv6 unspecified"],
    ["[0:0:0:0:0:0:0:0]", "IPv6 unspecified, uncompressed"],
    ["[::ffff:127.0.0.1]", "IPv4-mapped loopback"],
    ["[::ffff:10.0.0.1]", "IPv4-mapped private"],
    ["[::FFFF:A9FE:A9FE]", "IPv4-mapped link-local in hex"],
    ["[::ffff:203.0.113.10]", "IPv4-mapped, any IPv4 address"],
    ["[::127.0.0.1]", "IPv4-compatible loopback"],
    ["[::a9fe:a9fe]:443", "IPv4-compatible link-local and a port"],
    ["[::0.0.0.1]", "IPv4-compatible form of ::1"],
    ["[::0]", "IPv6 unspecified, short form"],
    ["[0:0:0:0:0:0:a00:1]", "IPv4-compatible private, uncompressed"],
    ["[::10.0.0.1]", "IPv4-compatible private"],
    ["[64:ff9b::10.0.0.1]", "NAT64 64:ff9b::/96"],
    ["[64:FF9B::7F00:1]:8443", "NAT64 64:ff9b::/96, upper case and a port"],
    ["[64:ff9b::]", "NAT64 64:ff9b::/96, its first address"],
    ["[64:ff9b::169.254.169.254]", "NAT64 64:ff9b::/96, link-local"],
    ["[64:ff9b:1::a00:1]", "local-use NAT64 64:ff9b:1::/48"],
    ["[64:ff9b:1::]", "local-use NAT64 64:ff9b:1::/48, its first address"],
    ["[64:FF9B:1:0:0:0:A9FE:A9FE]", "local-use NAT64 64:ff9b:1::/48, uncompressed"],
    ["[64:ff9b:1:ffff:ffff:ffff:ffff:ffff]", "local-use NAT64 64:ff9b:1::/48, its last address"],
    ["[fe80::1]", "IPv6 link-local fe80::/10, low end"],
    ["[febf::1]", "IPv6 link-local fe80::/10, high end"],
    ["[fd00::1]", "IPv6 unique-local"],
    ["[fc12::1]", "IPv6 unique-local, fc half"],
];

/** [authority, what it is] for hosts every field accepts: real endpoints and the nearest neighbours. */
const ACCEPTED: [string, string][] = [
    ["app-api.physna.com", "the Physna API host"],
    ["physna-app.auth.us-east-2.amazoncognito.com", "the Physna token host"],
    ["app.miris.com", "the Miris API host"],
    ["app.miris.com.", "a public name with a trailing dot"],
    ["App.Miris.Com.:443", "a public name, mixed case, trailing dot and a port"],
    ["api.example.com..", "a public name with two trailing dots"],
    ["localhost.example.com", "localhost as the first label of a public name"],
    ["internal.example.com", "internal as the first label of a public name"],
    ["local.example.com", "local as the first label of a public name"],
    ["localdomain.example.com", "localdomain as the first label of a public name"],
    ["api.localdomain.example.com", "localdomain inside a public name"],
    ["localhost.@app.miris.com", "a public host after userinfo"],
    ["[::1]@app.miris.com", "a public host after IPv6-looking userinfo"],
    ["8.8.8.8", "public IPv4"],
    ["0x08080808", "public IPv4 in hex"],
    ["11.0.0.1", "next to 10.0.0.0/8"],
    ["172.15.255.254", "below 172.16.0.0/12"],
    ["172.32.0.1", "above 172.16.0.0/12"],
    ["192.169.0.1", "next to 192.168.0.0/16"],
    ["169.255.0.1", "next to 169.254.0.0/16"],
    ["100.63.0.1", "below 100.64.0.0/10"],
    ["100.63.255.254", "just below 100.64.0.0/10"],
    ["100.128.0.1", "above 100.64.0.0/10"],
    ["[2600:1f18::1]", "public IPv6"],
    ["[fec0::1]", "IPv6 site-local, above fe80::/10"],
    ["[fe7f::1]", "below fe80::/10"],
    ["[fbff::1]", "below fc00::/7"],
    ["[::1:0:0:1]", "outside ::/96"],
    ["[::1:2:3]", "outside ::/96, three groups"],
    ["[1::a00:1]", "outside ::/96, non-zero first group"],
    ["[64:ff9c::a00:1]", "next to 64:ff9b::/96"],
    ["[64:ff9b::1:a00:1]", "outside 64:ff9b::/96, three groups"],
    ["[64:ff9b:0:1::a00:1]", "outside 64:ff9b::/96, fourth group set"],
    ["[64:ff9b:2::a00:1]", "next to 64:ff9b:1::/48"],
    ["[64:ff9b:10::1]", "outside 64:ff9b:1::/48, longer third group"],
    ["[64:ff9b:1a::1]", "outside 64:ff9b:1::/48, longer third group"],
    ["[2002:a00:1::1]", "6to4"],
    ["[2001:0:4136:e378:8000:63bf:f5ff:fffe]", "Teredo"],
];

/**
 * [authority, what it is] for hosts the in-network check refuses: loopback, link-local and
 * unspecified addresses in every spelling, and localhost names. The outbound check refuses each too.
 */
const LOCAL_REFUSED: [string, string][] = [
    ["localhost", "localhost"],
    ["LOCALHOST.", "localhost, upper case and a trailing dot"],
    ["localhost..:8443", "localhost with two trailing dots and a port"],
    ["edh.localhost.", ".localhost name with a trailing dot"],
    ["localhost.localdomain", "loopback alias of a default hosts file"],
    ["localhost6.localdomain6.", "IPv6 loopback alias with a trailing dot"],
    ["localhost4", "single-label IPv4 loopback alias"],
    ["ip6-loopback", "single-label IPv6 loopback alias"],
    ["127.0.0.1", "loopback"],
    ["127.0.0.1.", "loopback with a trailing dot"],
    ["127.1", "loopback, short form"],
    ["2130706433", "loopback as a decimal number"],
    ["0x7f.1", "loopback in hex, short form"],
    ["169.254.169.254", "link-local, the instance metadata address"],
    ["169.254.169.254.", "link-local with a trailing dot"],
    ["0xa9.0xfe.0xa9.0xfe", "link-local in hex"],
    ["169.254.170.2", "link-local, another address"],
    ["0.0.0.0", "unspecified"],
    ["0", "0.0.0.0/8 as one number"],
    ["0.1.2.3", "0.0.0.0/8, not the all-zero address"],
    ["[::]", "IPv6 unspecified"],
    ["[::1]", "IPv6 loopback"],
    ["[0:0:0:0:0:0:0:1]", "IPv6 loopback, uncompressed"],
    ["[::ffff:127.0.0.1]", "IPv4-mapped loopback"],
    ["[::FFFF:A9FE:A9FE]", "IPv4-mapped link-local in hex"],
    ["[::ffff:0.0.0.0]", "IPv4-mapped unspecified"],
    ["[::ffff:0:7f00:1]", "IPv4-translated loopback"],
    ["[::127.0.0.1]", "IPv4-compatible loopback"],
    ["[::a9fe:a9fe]:443", "IPv4-compatible link-local and a port"],
    ["[::ffff]", "IPv4-compatible 0.0.255.255"],
    ["[64:ff9b::7f00:1]", "NAT64 loopback"],
    ["[64:ff9b::169.254.169.254]", "NAT64 link-local"],
    ["[64:ff9b::]", "NAT64 unspecified"],
    ["[64:ff9b:1::a9fe:a9fe]", "local-use NAT64 link-local"],
    ["[fe80::1]", "IPv6 link-local fe80::/10, low end"],
    ["[FEBF::1]:8443", "IPv6 link-local fe80::/10, high end, upper case and a port"],
];

/**
 * [authority, what it is] for hosts the in-network check accepts: private addresses and names, in
 * every spelling, and the nearest neighbours of each refused range.
 */
const LOCAL_ACCEPTED: [string, string][] = [
    ["internal-edh-123.us-east-1.elb.amazonaws.com", "an internal load balancer name"],
    ["edh-alb.internal.example.com", "a private name"],
    ["edh-alb.internal.example.com:8443", "a private name and a port"],
    ["edh.corp.internal", "an .internal name"],
    ["edh.corp.internal.", "an .internal name with a trailing dot"],
    ["edh.corp.local", "a .local name"],
    ["edh.localdomain", "a .localdomain name"],
    ["edh-alb", "a single-label name"],
    ["localhost.example.com", "localhost as the first label of a name"],
    ["10.0.0.5", "10.0.0.0/8"],
    ["192.168.20.7:8443", "192.168.0.0/16 and a port"],
    ["172.16.4.4", "172.16.0.0/12"],
    ["100.64.0.1", "100.64.0.0/10"],
    ["128.0.0.1", "next to 127.0.0.0/8"],
    ["126.255.255.254", "below 127.0.0.0/8"],
    ["1.0.0.1", "next to 0.0.0.0/8"],
    ["169.255.0.1", "next to 169.254.0.0/16"],
    ["169.253.255.254", "below 169.254.0.0/16"],
    ["[fd00::5]", "IPv6 unique-local"],
    ["[fec0::1]", "IPv6 site-local, above fe80::/10"],
    ["[fe7f::1]", "below fe80::/10"],
    ["[::ffff:10.0.0.5]", "IPv4-mapped private"],
    ["[::ffff:0:a00:5]", "IPv4-translated private"],
    ["[::10.0.0.5]", "IPv4-compatible private"],
    ["[64:ff9b::10.0.0.5]", "NAT64 private"],
    ["[::1:0:0:1]", "outside ::/96"],
    ["[::ffff:1:2:3]", "outside ::ffff:0:0/96"],
    ["[2600:1f18::1]", "public IPv6"],
];

const builderRules = (mutate: Mutate, prefix: string) =>
    evaluateRules(templateFor(mutate))
        .map((rule) => rule.id)
        .filter((id) => id.startsWith(prefix));

/** `URL.hostname` of `https://<authority>/`. */
const hostOf = (authority: string) => new URL(`https://${authority}/`).hostname;

describe("the shared helpers", () => {
    test.each(REFUSED)("both outbound copies refuse https://%s (%s)", (authority) => {
        const endpoint = `https://${authority}/`;
        expect(configIsInternalHostname(hostOf(authority))).toBe(true);
        expect(() => validateOutboundHttpsEndpoint(endpoint, "test.endpoint")).toThrow(
            "test.endpoint must name an external service"
        );
        expect(builderIsInternalHostname(hostOf(authority))).toBe(true);
    });

    test.each(ACCEPTED)("both outbound copies accept https://%s (%s)", (authority) => {
        const endpoint = `https://${authority}/`;
        expect(configIsInternalHostname(hostOf(authority))).toBe(false);
        expect(() => validateOutboundHttpsEndpoint(endpoint, "test.endpoint")).not.toThrow();
        expect(builderIsInternalHostname(hostOf(authority))).toBe(false);
    });

    test.each(LOCAL_REFUSED)("both in-network copies refuse https://%s (%s)", (authority) => {
        expect(configIsLocalHostname(hostOf(authority))).toBe(true);
        expect(builderIsLocalHostname(hostOf(authority))).toBe(true);
        expect(() =>
            validateInternalHttpsEndpoint(`https://${authority}/`, "test.endpoint")
        ).toThrow("test.endpoint must name the EDH management load balancer");
        // Every local host is also refused as an outbound endpoint.
        expect(configIsInternalHostname(hostOf(authority))).toBe(true);
        expect(builderIsInternalHostname(hostOf(authority))).toBe(true);
    });

    test.each(LOCAL_ACCEPTED)("both in-network copies accept https://%s (%s)", (authority) => {
        expect(configIsLocalHostname(hostOf(authority))).toBe(false);
        expect(builderIsLocalHostname(hostOf(authority))).toBe(false);
        expect(() =>
            validateInternalHttpsEndpoint(`https://${authority}/`, "test.endpoint")
        ).not.toThrow();
    });

    test("both copies of each helper take a host name, not a URL", () => {
        // A URL holds a colon and a slash, so it is no host: neither copy reads one as local.
        for (const isLocal of [configIsLocalHostname, builderIsLocalHostname]) {
            expect(isLocal("127.0.0.1")).toBe(true);
            expect(isLocal("https://example.com/")).toBe(false);
        }
        for (const isInternal of [configIsInternalHostname, builderIsInternalHostname]) {
            expect(isInternal("localhost")).toBe(true);
            expect(isInternal(hostOf("app.miris.com"))).toBe(false);
        }
    });

    test("plain http is refused before the host is read", () => {
        expect(() =>
            validateOutboundHttpsEndpoint("http://app.miris.com/", "test.endpoint")
        ).toThrow("test.endpoint must use https");
    });

    test("the message names the parsed host and the value as written, and reads the host only", () => {
        const endpoint = "https://LocalHost.:443/x";
        expect(() => validateOutboundHttpsEndpoint(endpoint, "test.endpoint")).toThrow(
            `Its host (localhost.) is a loopback, link-local, or private address, another reserved ` +
                `address, or a single-label, localhost, .local, .localdomain or .internal name. The ` +
                `check reads the host as written and does not resolve it. Got: ${endpoint}`
        );
        const local = "https://[::ffff:a9fe:a9fe]:8443";
        expect(() => validateInternalHttpsEndpoint(local, "test.endpoint")).toThrow(
            `Its host ([::ffff:a9fe:a9fe]) is a loopback, link-local or unspecified address or a ` +
                `localhost name. The check reads the host as written and does not resolve it. ` +
                `Got: ${local}`
        );
    });

    test("the ConfigBuilder reads no host from an unparseable URL", () => {
        // The parseability rule reports it; a second error on the same field would not help.
        expect(urlHostname("https://[fe80::1%25eth0]/")).toBeUndefined();
        expect(urlHostname("not a url")).toBeUndefined();
        expect(urlHostname("https://LocalHost.:443/x")).toBe("localhost.");
    });
});

describe.each(FIELDS)("$configPath", (field) => {
    test("the shipped configuration passes with the add-on enabled", () => {
        const mutate: Mutate = (c) =>
            field.set(
                c,
                field.configPath.endsWith("apiBaseEndpoint")
                    ? "https://app-api.physna.com/v3/"
                    : field.configPath.endsWith("authTokenEndpoint")
                    ? "https://physna-app.auth.us-east-2.amazoncognito.com/oauth2/token"
                    : "https://app.miris.com"
            );
        expect(resolve(mutate)).not.toThrow();
        expect(builderRules(mutate, field.rulePrefix)).toEqual([]);
    });

    test.each(REFUSED)("refuses https://%s (%s)", (authority) => {
        const mutate: Mutate = (c) => field.set(c, field.url(authority));
        expect(resolve(mutate)).toThrow(`${field.configPath} must name an external service`);
        expect(builderRules(mutate, field.rulePrefix)).toEqual([field.rule]);
    });

    test.each(ACCEPTED)("accepts https://%s (%s)", (authority) => {
        const mutate: Mutate = (c) => field.set(c, field.url(authority));
        expect(resolve(mutate)).not.toThrow();
        expect(builderRules(mutate, field.rulePrefix)).toEqual([]);
    });
});

/** Enables EDH Workstations with every other field valid and sets its API endpoint. */
function setEdhEndpoint(c: any, endpoint: string): void {
    c.app.useGlobalVpc.enabled = true;
    const edh = c.app.addons.useEdhWorkstations;
    edh.enabled = true;
    edh.edhApiEndpoint = endpoint;
    edh.edhAdminApiKeySecretArn =
        "arn:aws:secretsmanager:us-east-1:123456789012:secret:vams/edh/root-key-AbCdEf"; // pragma: allowlist secret - test placeholder ARN in the example account
    edh.edhClusterId = "edh-dev";
    edh.vdi.virtualDesktopProfileId = 1;
}

describe("useEdhWorkstations.edhApiEndpoint", () => {
    test("an in-VPC load balancer endpoint passes with the add-on enabled", () => {
        const mutate: Mutate = (c) =>
            setEdhEndpoint(c, "https://internal-edh-123.us-east-1.elb.amazonaws.com");
        expect(resolve(mutate)).not.toThrow();
        expect(builderRules(mutate, "edh-apiendpoint-")).toEqual([]);
    });

    test.each(LOCAL_REFUSED)("refuses https://%s (%s)", (authority) => {
        const mutate: Mutate = (c) => setEdhEndpoint(c, `https://${authority}/`);
        expect(resolve(mutate)).toThrow(
            "addons.useEdhWorkstations.edhApiEndpoint must name the EDH management load balancer"
        );
        expect(builderRules(mutate, "edh-apiendpoint-")).toEqual(["edh-apiendpoint-loopback"]);
    });

    test.each(LOCAL_ACCEPTED)("accepts https://%s (%s)", (authority) => {
        const mutate: Mutate = (c) => setEdhEndpoint(c, `https://${authority}/`);
        expect(resolve(mutate)).not.toThrow();
        expect(builderRules(mutate, "edh-apiendpoint-")).toEqual([]);
    });
});
