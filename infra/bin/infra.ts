#!/usr/bin/env node

/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import "source-map-support/register";
import * as cdk from "aws-cdk-lib";
import { CoreVAMSStack } from "../lib/core-stack";
import { buildWafStacks } from "../lib/cf-waf-stack";
import { buildCrossRegionBucketNotificationStacks } from "../lib/crossRegionBucketNotifications-stack";
import { buildApiOriginVerifyStack } from "../lib/apiOriginVerify-stack";
import { AwsSolutionsChecks, NagSuppressions, NIST80053R5Checks } from "cdk-nag";
import { Aspects, Annotations } from "aws-cdk-lib";
import * as Config from "../config/config";
import { STACK_CORE_DESCRIPTION } from "../config/config";
import * as Service from "../lib/helper/service-helper";
import {
    buildBootstrapSynthesizer,
    applyVamsStackRoleCustomization,
} from "../lib/helper/iamRoleCustomization";
import { captureIamRoleBundle, writeIamRoleBundle } from "../lib/helper/iamRoleBundle";

const app = new cdk.App();

//Set stack configuration
const config = Config.getConfig(app);
Service.SetConfig(config);

console.log("DEPLOYMENT CONFIGURATION 👉", config);

//Optional IAM role customization for restricted environments (advanced).
//VAMS stack role customization is applied at the App level so the single
//iam-policy-report covers the WAF stack, the core stack, and all nested stacks.
applyVamsStackRoleCustomization(app, config);

if (config.enableCdkNag) {
    Aspects.of(app).add(new AwsSolutionsChecks({ verbose: true }));
}

//Core VAMS stack stackname
const vamsCoreStackName = `${config.name}-core-${config.app.baseStackName}`;
config.env.coreStackName = vamsCoreStackName;

// One notification stack per Region that holds an external asset bucket outside the deployment
// Region (Amazon S3 delivers bucket notifications only within the bucket's Region). None when every
// asset bucket is in the deployment Region. The core stack subscribes its queues to these topics.
const crossRegionBuckets = buildCrossRegionBucketNotificationStacks(
    app,
    config,
    buildBootstrapSynthesizer(config)
);

// The API origin verification secret (CloudFront deployments only; undefined otherwise). Its own
// stack, created before the regional WAF stack and the core stack, which both resolve it at deploy time.
const apiOriginVerifyStack = buildApiOriginVerifyStack(
    app,
    config,
    buildBootstrapSynthesizer(config)
);

// let ssmWafArn: string = "";

//Deploy with WAF?
// The regional web ACL of a CloudFront deployment takes the origin verification secret ARN, and its
// stack deploys after the origin verification stack (see buildWafStacks).
const wafStacks = buildWafStacks(app, config, apiOriginVerifyStack);
if (wafStacks) {
    //Core VAMS Stack
    const coreVamsStack = new CoreVAMSStack(app, vamsCoreStackName, {
        stackName: vamsCoreStackName,
        env: {
            account: config.env.account,
            region: config.env.region,
        },
        ssmWafArnRegional: wafStacks.regional.wafArn,
        ssmWafArnCloudfront: wafStacks.cloudfront ? wafStacks.cloudfront.wafArn : "",
        apiOriginVerifySecret: apiOriginVerifyStack?.secretRef,
        crossRegionBucketTopics: crossRegionBuckets.topics,
        config: config,
        description: STACK_CORE_DESCRIPTION,
        synthesizer: buildBootstrapSynthesizer(config),
    });

    coreVamsStack.addStackDependency(wafStacks.regional);
    if (wafStacks.cloudfront) {
        coreVamsStack.addStackDependency(wafStacks.cloudfront);
    }
    if (apiOriginVerifyStack) {
        coreVamsStack.addStackDependency(apiOriginVerifyStack);
    }
    for (const crossRegionStack of crossRegionBuckets.stacks) {
        coreVamsStack.addStackDependency(crossRegionStack);
    }

    //Stack level NAG supressions
    if (config.app.govCloud.enabled) {
        // Enable checks for NIST 800-53 R5
        // TODO: RE-ENABLE WHEN WORKING THROUGH ISSUES
        // Aspects.of(app).add(new NIST80053R5Checks({verbose: true}));
        // (The cross-Region bucket notification stacks already run this check pack: see
        // buildCrossRegionBucketNotificationStacks, which applies it under this same condition.)

        // Feature check suppression
        NagSuppressions.addStackSuppressions(
            coreVamsStack,
            [
                {
                    id: "AwsSolutions-COG3",
                    reason: "Cognito AdvancedSecurityMode feature does not exist in GovCloud",
                },
                {
                    // NOTE: cdk-nag >=2.36 removed AwsSolutions-COG3 (AdvancedSecurityMode) and
                    // replaced it with AwsSolutions-COG8 (user pool feature plan / Plus tier).
                    // Without this entry the COG3 suppression above is inert and synthesis fails
                    // with an error on every govCloud/EU Sovereign Cloud deployment.
                    id: "AwsSolutions-COG8",
                    reason: "Cognito Plus tier / advanced security feature plan does not exist in GovCloud or the EU Sovereign Cloud",
                },
            ],
            true
        );
    }
} //No Waf
else {
    const coreVamsStack = new CoreVAMSStack(app, vamsCoreStackName, {
        stackName: vamsCoreStackName,
        env: {
            account: config.env.account,
            region: config.env.region,
        },
        ssmWafArnRegional: "",
        ssmWafArnCloudfront: "",
        apiOriginVerifySecret: apiOriginVerifyStack?.secretRef,
        crossRegionBucketTopics: crossRegionBuckets.topics,
        config: config,
        description: STACK_CORE_DESCRIPTION,
        synthesizer: buildBootstrapSynthesizer(config),
    });

    for (const crossRegionStack of crossRegionBuckets.stacks) {
        coreVamsStack.addStackDependency(crossRegionStack);
    }
    if (apiOriginVerifyStack) {
        coreVamsStack.addStackDependency(apiOriginVerifyStack);
    }

    //Stack level NAG supressions
    if (config.app.govCloud.enabled) {
        // Enable checks for NIST 800-53 R5
        // TODO: RE-ENABLE WHEN WORKING THROUGH ISSUES
        // Aspects.of(app).add(new NIST80053R5Checks({verbose: true}));
        // (The cross-Region bucket notification stacks already run this check pack: see
        // buildCrossRegionBucketNotificationStacks, which applies it under this same condition.)

        // Feature check suppression
        NagSuppressions.addStackSuppressions(
            coreVamsStack,
            [
                {
                    id: "AwsSolutions-COG3",
                    reason: "Cognito AdvancedSecurityMode feature does not exist in GovCloud",
                },
                {
                    // NOTE: cdk-nag >=2.36 removed AwsSolutions-COG3 (AdvancedSecurityMode) and
                    // replaced it with AwsSolutions-COG8 (user pool feature plan / Plus tier).
                    // Without this entry the COG3 suppression above is inert and synthesis fails
                    // with an error on every govCloud/EU Sovereign Cloud deployment.
                    id: "AwsSolutions-COG8",
                    reason: "Cognito Plus tier / advanced security feature plan does not exist in GovCloud or the EU Sovereign Cloud",
                },
            ],
            true
        );
    }
}

// The IAM role bundle (vams-iam-role-bundle.json) is written only with VAMS stack role customization.
// It is built before synthesis, because AWS CDK rewrites the role statements while it renders the
// iam-policy-report, and written into the assembly after.
const iamRoleBundle = captureIamRoleBundle(app, config);
const assembly = app.synth();
writeIamRoleBundle(assembly, iamRoleBundle, app);
