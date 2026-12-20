/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `Service(...).ViaServiceName` is the value of a `kms:ViaService` condition. AWS KMS names the
 * service with the `.amazonaws.com` suffix in every partition ("Use the `.amazonaws.com` suffix of the
 * AWS KMS ViaService name in all AWS partitions"), so it must not follow the partition's hostname
 * suffix the way `Endpoint` does, and must never be a FIPS hostname.
 */

import { Config } from "../../config/config";
import { SERVICE_LOOKUP } from "../../lib/helper/const";
import { Service, SetConfig } from "../../lib/helper/service-helper";

// One region per partition the Secrets Manager table defines.
const REGION_FOR_PARTITION: { [partition: string]: string } = {
    aws: "us-east-1",
    "aws-cn": "cn-north-1",
    "aws-us-gov": "us-gov-west-1",
    "aws-iso": "us-iso-east-1",
    "aws-iso-b": "us-isob-east-1",
    "aws-iso-e": "eu-isoe-west-1",
    "aws-iso-f": "us-isof-south-1",
    "aws-eusc": "eusc-de-east-1",
};

const useRegion = (region: string, useFips = false) =>
    SetConfig({ env: { region, account: "111111111111" }, app: { useFips } } as Config);

describe("Service().ViaServiceName", () => {
    test("the test covers every partition the Secrets Manager table defines", () => {
        expect(Object.keys(SERVICE_LOOKUP["secretsmanager"]).sort()).toEqual(
            Object.keys(REGION_FOR_PARTITION).sort()
        );
    });

    test.each(Object.entries(REGION_FOR_PARTITION))(
        "%s (%s): the services KMS conditions name end in .amazonaws.com",
        (_partition, region) => {
            useRegion(region);
            expect(Service("SECRETSMANAGER").ViaServiceName).toBe(
                `secretsmanager.${region}.amazonaws.com`
            );
            expect(Service("DYNAMODB").ViaServiceName).toBe(`dynamodb.${region}.amazonaws.com`);
            expect(Service("S3").ViaServiceName).toBe(`s3.${region}.amazonaws.com`);
        }
    );

    test("a partition with another DNS suffix gets a value unlike its endpoint", () => {
        useRegion("cn-north-1");
        expect(Service("SECRETSMANAGER", false).Endpoint).toBe(
            "secretsmanager.cn-north-1.amazonaws.com.cn"
        );
        expect(Service("SECRETSMANAGER").ViaServiceName).toBe(
            "secretsmanager.cn-north-1.amazonaws.com"
        );
    });

    test("FIPS does not change it", () => {
        useRegion("us-gov-west-1", true);
        expect(Service("SECRETSMANAGER").Endpoint).toBe(
            "secretsmanager-fips.us-gov-west-1.amazonaws.com"
        );
        expect(Service("SECRETSMANAGER").ViaServiceName).toBe(
            "secretsmanager.us-gov-west-1.amazonaws.com"
        );
    });
});
