/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Entry formats accepted by `validatePresignedUrlRestrictions` in
 * infra/config/config.ts, for `app.assetBuckets.presignedUrlNetworkRestrictions`.
 * Transcribed from that function so the builder marks exactly the entries a
 * `cdk synth` would reject. Pure TypeScript with no React import, so both the
 * field editor and `validation.ts` can use it.
 */

const IPV4_CIDR = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/;
const IPV6_CIDR = /^([0-9a-fA-F:]+)\/(\d{1,3})$/;
const VPCE_ID = /^vpce-[0-9a-f]{8,}$/;

/** True for an IPv4 or IPv6 CIDR — an address plus a prefix length in range. */
export function isCidr(entry: string): boolean {
    const v4 = entry.match(IPV4_CIDR);
    if (v4) {
        return v4.slice(1, 5).every((octet) => parseInt(octet) <= 255) && parseInt(v4[5]) <= 32;
    }
    const v6 = entry.match(IPV6_CIDR);
    return !!v6 && entry.includes(":") && parseInt(v6[2]) <= 128;
}

/*
 * Transcribed from `noEffectIpRangeClass` in infra/config/config.ts; the parity test
 * infra/test/config/presignedUrlNoEffectRanges.test.ts compares the two.
 */
/** The kinds of range `aws:SourceIp` never holds, so an allowedIpRanges entry inside one has no effect. */
export type NoEffectIpRangeClass = "private" | "loopback" | "link-local";

const NO_EFFECT_IPV4_BLOCKS: Array<[number, number, NoEffectIpRangeClass]> = [
    [0x0a000000, 8, "private"], // 10.0.0.0/8
    [0xac100000, 12, "private"], // 172.16.0.0/12
    [0xc0a80000, 16, "private"], // 192.168.0.0/16
    [0x7f000000, 8, "loopback"], // 127.0.0.0/8
    [0xa9fe0000, 16, "link-local"], // 169.254.0.0/16
];

/** The eight hextets of an IPv6 address (`::` and a dotted-quad tail expanded), or undefined. */
function ipv6Hextets(address: string): number[] | undefined {
    const halves = address.split("::");
    if (halves.length > 2) {
        return undefined;
    }
    const toHextets = (side: string): number[] | undefined => {
        if (side === "") {
            return [];
        }
        const out: number[] = [];
        const parts = side.split(":");
        for (let i = 0; i < parts.length; i++) {
            const part = parts[i];
            if (i === parts.length - 1 && part.includes(".")) {
                const octets = part
                    .split(".")
                    .map((o) => (/^\d{1,3}$/.test(o) ? parseInt(o) : NaN));
                if (octets.length !== 4 || octets.some((o) => !(o >= 0 && o <= 255))) {
                    return undefined;
                }
                out.push((octets[0] << 8) | octets[1], (octets[2] << 8) | octets[3]);
                continue;
            }
            if (!/^[0-9a-fA-F]{1,4}$/.test(part)) {
                return undefined;
            }
            out.push(parseInt(part, 16));
        }
        return out;
    };
    const left = toHextets(halves[0]);
    const right = halves.length === 2 ? toHextets(halves[1]) : [];
    if (!left || !right) {
        return undefined;
    }
    if (halves.length === 1) {
        return left.length === 8 ? left : undefined;
    }
    const missing = 8 - left.length - right.length;
    return missing >= 1 ? [...left, ...new Array(missing).fill(0), ...right] : undefined;
}

/**
 * The class of a CIDR that lies wholly inside a private (10/8, 172.16/12, 192.168/16, fc00::/7),
 * loopback (127/8, ::1/128) or link-local (169.254/16, fe80::/10) block, or undefined for any
 * other range (including one that only partly overlaps such a block, and an entry that is not a
 * CIDR). `aws:SourceIp` only ever holds a public address, so such an entry never matches.
 */
export function noEffectIpRangeClass(entry: string): NoEffectIpRangeClass | undefined {
    const slash = entry.lastIndexOf("/");
    if (slash < 0 || !/^\d{1,3}$/.test(entry.slice(slash + 1))) {
        return undefined;
    }
    const address = entry.slice(0, slash);
    const prefix = parseInt(entry.slice(slash + 1));

    const v4 = address.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
    if (v4) {
        const octets = v4.slice(1, 5).map((o) => parseInt(o));
        if (prefix > 32 || octets.some((o) => o > 255)) {
            return undefined;
        }
        const value = ((octets[0] << 24) | (octets[1] << 16) | (octets[2] << 8) | octets[3]) >>> 0;
        for (const [block, blockPrefix, cls] of NO_EFFECT_IPV4_BLOCKS) {
            if (
                prefix >= blockPrefix &&
                value >>> (32 - blockPrefix) === block >>> (32 - blockPrefix)
            ) {
                return cls;
            }
        }
        return undefined;
    }

    if (!address.includes(":") || prefix > 128) {
        return undefined;
    }
    const hextets = ipv6Hextets(address);
    if (!hextets) {
        return undefined;
    }
    if (prefix >= 7 && hextets[0] >>> 9 === 0xfc00 >>> 9) {
        return "private"; // fc00::/7, unique local addresses
    }
    if (prefix >= 10 && hextets[0] >>> 6 === 0xfe80 >>> 6) {
        return "link-local"; // fe80::/10
    }
    if (prefix === 128 && hextets.slice(0, 7).every((h) => h === 0) && hextets[7] === 1) {
        return "loopback"; // ::1/128
    }
    return undefined;
}

/** True for a VPC endpoint ID — `vpce-` followed by at least eight hex digits. */
export function isVpceId(entry: string): boolean {
    return VPCE_ID.test(entry);
}
