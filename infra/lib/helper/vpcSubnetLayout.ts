/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { Config, ConfigPublic } from "../../config/config";
import { addonNeedsPrivateSubnets } from "../nestedStacks/addon/addonVpcEndpoints";

/**
 * Subnet sizing of a VPC that VAMS creates (`app.useGlobalVpc.*SubnetCidrMask`).
 *
 * Everything here is pure: the VPC builder (`vpcBuilder-nestedStack.ts`) and `getConfig()` both use it,
 * so the layout the builder asks CDK for and the layout the validation checks come from one place.
 */

/** Default subnet masks. A key left out of the config, or set to its default, keeps these. */
export const DEFAULT_ISOLATED_SUBNET_CIDR_MASK = 23; // 507 usable addresses
export const DEFAULT_PRIVATE_SUBNET_CIDR_MASK = 26; // 59 usable addresses
export const DEFAULT_PUBLIC_SUBNET_CIDR_MASK = 26; // 59 usable addresses

/** The accepted mask range. A VPC (and so a subnet) cannot be smaller than /28 on AWS. */
export const MIN_SUBNET_CIDR_MASK = 16;
export const MAX_SUBNET_CIDR_MASK = 28;

/** The longest public mask an internet-facing Application Load Balancer accepts for its subnets. */
export const MAX_ALB_PUBLIC_SUBNET_CIDR_MASK = 27;

export type SubnetGroupName = "isolated" | "private" | "public";

export interface SubnetMasks {
    isolated: number;
    private: number;
    public: number;
}

export const DEFAULT_SUBNET_MASKS: Readonly<SubnetMasks> = Object.freeze({
    isolated: DEFAULT_ISOLATED_SUBNET_CIDR_MASK,
    private: DEFAULT_PRIVATE_SUBNET_CIDR_MASK,
    public: DEFAULT_PUBLIC_SUBNET_CIDR_MASK,
});

/** The config keys that carry each group's mask, in `app.useGlobalVpc`. */
export const SUBNET_MASK_KEYS: Readonly<Record<SubnetGroupName, string>> = Object.freeze({
    isolated: "isolatedSubnetCidrMask",
    private: "privateSubnetCidrMask",
    public: "publicSubnetCidrMask",
});

type VpcSettings = ConfigPublic["app"]["useGlobalVpc"];

/** The masks a config asks for: each key that is absent (or null) falls back to its default. */
export function resolveSubnetMasks(
    useGlobalVpc: Partial<
        Pick<
            VpcSettings,
            "isolatedSubnetCidrMask" | "privateSubnetCidrMask" | "publicSubnetCidrMask"
        >
    >
): SubnetMasks {
    return {
        isolated: useGlobalVpc.isolatedSubnetCidrMask ?? DEFAULT_SUBNET_MASKS.isolated,
        private: useGlobalVpc.privateSubnetCidrMask ?? DEFAULT_SUBNET_MASKS.private,
        public: useGlobalVpc.publicSubnetCidrMask ?? DEFAULT_SUBNET_MASKS.public,
    };
}

/** True when any mask differs from its default. */
export function hasCustomSubnetMasks(masks: SubnetMasks): boolean {
    return (
        masks.isolated !== DEFAULT_SUBNET_MASKS.isolated ||
        masks.private !== DEFAULT_SUBNET_MASKS.private ||
        masks.public !== DEFAULT_SUBNET_MASKS.public
    );
}

/** True when the VPC that is not imported names an existing VPC, as the VPC builder reads it. */
export function usesExternalVpc(useGlobalVpc: Pick<VpcSettings, "optionalExternalVpcId">): boolean {
    const id = useGlobalVpc.optionalExternalVpcId;
    return !!id && id != "" && id != "UNDEFINED";
}

/**
 * Whether a VPC that VAMS creates also gets the private and public subnet groups (and one NAT gateway
 * per Availability Zone), beyond the isolated group that is always created.
 *
 * Only features whose compute is placed in PRIVATE subnets belong here: those pipelines, and an add-on
 * that asks for private subnets (`addonNeedsPrivateSubnets`). A pipeline running in isolated subnets
 * reaches AWS through the interface endpoints, so listing it would add public subnets and one NAT
 * gateway per Availability Zone that nothing routes through. The CAD STEP agent counts only on its
 * Fargate runtime: on AgentCore the agent container runs outside the VPC entirely.
 */
export function vpcHasPrivateAndPublicSubnets(config: Config): boolean {
    return !!(
        (config.app.useAlb.enabled && config.app.useAlb.usePublicSubnet) ||
        config.app.pipelines.useRapidPipeline.useEcs.enabled ||
        config.app.pipelines.useRapidPipeline.useEks.enabled ||
        config.app.pipelines.useModelOps.enabled ||
        config.app.pipelines.useSplatToolbox.enabled ||
        config.app.pipelines.useIsaacLabTraining.enabled ||
        config.app.pipelines.useNvidiaCosmos.enabled ||
        config.app.pipelines.useNvidiaCosmos3?.enabled ||
        config.app.pipelines.useNvidiaGr00t.enabled ||
        config.app.pipelines.useNvidiaFoundationFlow?.enabled ||
        (config.app.pipelines.useGenAiCadStepAgent?.enabled &&
            config.app.pipelines.useGenAiCadStepAgent.runtime === "fargate") ||
        config.app.pipelines.useImageTo3d?.enabled ||
        addonNeedsPrivateSubnets(config)
    );
}

/**
 * How many Availability Zones each subnet group of a VPC that VAMS creates spans.
 *
 * Baseline: 2, for any subnet type, so the synthesized subnet set stays stable across feature toggles
 * (no subnet add/remove churn). Provisioned OpenSearch follows its configured zone count (2 or 3).
 * OpenSearch Serverless (non-public) needs 2 for the VPC endpoint of the collection.
 */
export function vpcAvailabilityZoneCount(config: Config): number {
    return config.app.openSearch.useProvisioned.enabled
        ? config.app.openSearch.useProvisioned.availabilityZoneCount
        : 2;
}

/**
 * The subnet groups of a VAMS-created VPC in the order the VPC builder hands them to CDK, which
 * allocates them one after another: isolated, then public, then private. The isolated group stays
 * first so enabling a pipeline later never moves its CIDRs.
 */
export function vpcSubnetGroups(withPrivateAndPublic: boolean): SubnetGroupName[] {
    return withPrivateAndPublic ? ["isolated", "public", "private"] : ["isolated"];
}

export interface SubnetAllocation {
    group: SubnetGroupName;
    /** 1-based zone index of the subnet, as in the CDK construct id (`...Subnet1`). */
    zone: number;
    mask: number;
    cidr: string;
}

export interface SubnetLayout {
    allocations: SubnetAllocation[];
    /** The address space the allocation spans from the first address of the range, in addresses. */
    addressesUsed: number;
    /** Whether every subnet lies inside the range. */
    fits: boolean;
    /** The longest prefix (smallest range) whose address space holds the allocation. */
    smallestFittingPrefix: number;
}

/** Parses `a.b.c.d/p`. Returns undefined for anything else (CDK reports its own error for those). */
export function parseIpv4Cidr(cidr: string): { base: number; prefix: number } | undefined {
    const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/.exec((cidr ?? "").trim());
    if (!m) return undefined;
    const octets = [m[1], m[2], m[3], m[4]].map(Number);
    const prefix = Number(m[5]);
    if (octets.some((o) => o > 255) || prefix > 32) return undefined;
    const ip = octets.reduce((acc, o) => acc * 256 + o, 0);
    const size = 2 ** (32 - prefix);
    return { base: Math.floor(ip / size) * size, prefix };
}

function ipv4ToString(ip: number): string {
    return [
        Math.floor(ip / 2 ** 24) % 256,
        Math.floor(ip / 2 ** 16) % 256,
        Math.floor(ip / 256) % 256,
        ip % 256,
    ].join(".");
}

/**
 * The CIDR allocation CDK's `ec2.Vpc` makes for a range, a zone count, a group set and masks: each
 * subnet is placed after the previous one, aligned to its own size, groups in `vpcSubnetGroups`
 * order and zones in order inside a group. Returns undefined when `vpcCidrRange` is not an IPv4 CIDR.
 */
export function computeSubnetLayout(
    vpcCidrRange: string,
    zoneCount: number,
    groups: SubnetGroupName[],
    masks: SubnetMasks
): SubnetLayout | undefined {
    const range = parseIpv4Cidr(vpcCidrRange);
    if (!range) return undefined;

    const rangeSize = 2 ** (32 - range.prefix);
    const allocations: SubnetAllocation[] = [];
    let cursor = 0; // offset from range.base
    for (const group of groups) {
        const mask = masks[group];
        const size = 2 ** (32 - mask);
        for (let zone = 1; zone <= zoneCount; zone++) {
            cursor = Math.ceil(cursor / size) * size;
            allocations.push({
                group,
                zone,
                mask,
                cidr: `${ipv4ToString(range.base + cursor)}/${mask}`,
            });
            cursor += size;
        }
    }

    // The longest prefix (smallest block) whose address space holds everything allocated.
    const smallest = 32 - Math.ceil(Math.log2(Math.max(cursor, 1)));

    return {
        allocations,
        addressesUsed: cursor,
        fits: cursor <= rangeSize,
        smallestFittingPrefix: Math.min(smallest, MAX_SUBNET_CIDR_MASK),
    };
}

export interface SubnetSizingInput {
    vpcCidrRange: string;
    zoneCount: number;
    withPrivateAndPublic: boolean;
    masks: SubnetMasks;
    /** True when an internet-facing ALB uses the public subnets. */
    albUsesPublicSubnets: boolean;
    /** True when an internal ALB (`usePublicSubnet` false) is placed in the isolated subnets. */
    albUsesIsolatedSubnets?: boolean;
    /** True when the VPC is imported rather than created. */
    externalVpc: boolean;
}

/**
 * The problems with the subnet sizing of a config, each as a full "Configuration Error" message.
 * Empty when the sizing is acceptable. `getConfig()` throws the first one.
 */
export function validateSubnetSizing(input: SubnetSizingInput): string[] {
    const problems: string[] = [];
    const prefix = "Configuration Error: app.useGlobalVpc";

    for (const group of ["isolated", "private", "public"] as SubnetGroupName[]) {
        const mask = input.masks[group];
        if (
            typeof mask !== "number" ||
            !Number.isInteger(mask) ||
            mask < MIN_SUBNET_CIDR_MASK ||
            mask > MAX_SUBNET_CIDR_MASK
        ) {
            problems.push(
                `${prefix}.${
                    SUBNET_MASK_KEYS[group]
                } must be a whole number from ${MIN_SUBNET_CIDR_MASK} to ${MAX_SUBNET_CIDR_MASK} (a /${MIN_SUBNET_CIDR_MASK} to /${MAX_SUBNET_CIDR_MASK} subnet), got ${JSON.stringify(
                    mask
                )}.`
            );
        }
    }
    if (problems.length > 0) return problems;

    if (input.externalVpc) {
        if (hasCustomSubnetMasks(input.masks)) {
            problems.push(
                `${prefix}.isolatedSubnetCidrMask, privateSubnetCidrMask and publicSubnetCidrMask size the subnets of a VPC that VAMS creates, and cannot be combined with optionalExternalVpcId (an imported VPC). Remove them, or set them back to their defaults (${DEFAULT_SUBNET_MASKS.isolated}, ${DEFAULT_SUBNET_MASKS.private} and ${DEFAULT_SUBNET_MASKS.public}), or size the subnets in the VPC you import.`
            );
        }
        return problems;
    }

    if (input.albUsesPublicSubnets && input.masks.public > MAX_ALB_PUBLIC_SUBNET_CIDR_MASK) {
        problems.push(
            `${prefix}.publicSubnetCidrMask is ${input.masks.public}, but an Application Load Balancer needs subnets of /${MAX_ALB_PUBLIC_SUBNET_CIDR_MASK} or larger and app.useAlb.usePublicSubnet places it in the public subnets. Use a mask of ${MAX_ALB_PUBLIC_SUBNET_CIDR_MASK} or lower.`
        );
    }

    if (input.albUsesIsolatedSubnets && input.masks.isolated > MAX_ALB_PUBLIC_SUBNET_CIDR_MASK) {
        problems.push(
            `${prefix}.isolatedSubnetCidrMask is ${input.masks.isolated}, but an Application Load Balancer needs subnets of /${MAX_ALB_PUBLIC_SUBNET_CIDR_MASK} or larger and an internal one (app.useAlb.usePublicSubnet false) is placed in the isolated subnets. Use a mask of ${MAX_ALB_PUBLIC_SUBNET_CIDR_MASK} or lower.`
        );
    }

    const layout = computeSubnetLayout(
        input.vpcCidrRange,
        input.zoneCount,
        vpcSubnetGroups(input.withPrivateAndPublic),
        input.masks
    );
    if (layout && !layout.fits) {
        const groups = vpcSubnetGroups(input.withPrivateAndPublic).join(", ");
        problems.push(
            `${prefix}.vpcCidrRange ${
                input.vpcCidrRange
            } is too small for the subnets VAMS creates (${groups} across ${
                input.zoneCount
            } Availability Zones with masks isolated /${input.masks.isolated}, private /${
                input.masks.private
            }, public /${input.masks.public}, which need ${layout.addressesUsed} addresses). ${
                layout.smallestFittingPrefix >= 16
                    ? `The smallest range that fits is a /${layout.smallestFittingPrefix}.`
                    : "No VPC range is large enough (the largest is a /16)."
            } Enlarge vpcCidrRange or use smaller subnets.`
        );
    }
    return problems;
}
