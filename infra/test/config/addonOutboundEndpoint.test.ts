/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The outbound HTTPS endpoint check the Physna Sync and Miris Spatial Streaming add-ons share: one
 * helper in each layer, `infra/config/outboundEndpoint.ts` for `getConfig()` and
 * `isInternalEndpointHost` in the ConfigBuilder's `ruleHelpers.ts`. Each host form below is checked
 * against both helpers directly and through every field that uses them (`usePhysnaSync.apiBaseEndpoint`,
 * `usePhysnaSync.authTokenEndpoint`, `useMirisStreaming.mirisApiBaseUrl`), in `getConfig()` and in the
 * ConfigBuilder rule for that field, so a change to one helper, or a field that stops using it, is
 * reported on its own.
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import {
    isInternalEndpointHost as configIsInternalEndpointHost,
    validateOutboundHttpsEndpoint,
} from "../../config/outboundEndpoint";
import { newTestApp } from "../support/testApp";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";
import { isInternalEndpointHost as builderIsInternalEndpointHost } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/ruleHelpers";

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

const builderRules = (mutate: Mutate, prefix: string) =>
    evaluateRules(templateFor(mutate))
        .map((rule) => rule.id)
        .filter((id) => id.startsWith(prefix));

describe("the shared helpers", () => {
    test.each(REFUSED)("both helpers refuse https://%s (%s)", (authority) => {
        const endpoint = `https://${authority}/`;
        expect(configIsInternalEndpointHost(new URL(endpoint).hostname)).toBe(true);
        expect(() => validateOutboundHttpsEndpoint(endpoint, "test.endpoint")).toThrow(
            "test.endpoint must name an external service"
        );
        expect(builderIsInternalEndpointHost(endpoint)).toBe(true);
    });

    test.each(ACCEPTED)("both helpers accept https://%s (%s)", (authority) => {
        const endpoint = `https://${authority}/`;
        expect(configIsInternalEndpointHost(new URL(endpoint).hostname)).toBe(false);
        expect(() => validateOutboundHttpsEndpoint(endpoint, "test.endpoint")).not.toThrow();
        expect(builderIsInternalEndpointHost(endpoint)).toBe(false);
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
                `address, or a single-label, localhost, .local or .internal name. The check reads the ` +
                `host as written and does not resolve it. Got: ${endpoint}`
        );
    });

    test("the ConfigBuilder helper reports false for an unparseable URL", () => {
        // The parseability rule reports it; a second error on the same field would not help.
        expect(builderIsInternalEndpointHost("https://[fe80::1%25eth0]/")).toBe(false);
        expect(builderIsInternalEndpointHost("not a url")).toBe(false);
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
