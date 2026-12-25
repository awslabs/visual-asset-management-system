/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { NestedStack } from "aws-cdk-lib";
import * as cdk from "aws-cdk-lib";
import * as Config from "../../../config/config";
import { samlSettings } from "../../../config/saml-config";
import { oidcSettings } from "../../../config/oidc-config";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { storageResources } from "../storage/storageBuilder-nestedStack";
import { CloudFrontS3WebSiteConstruct } from "./constructs/cloudfront-s3-website-construct";
import { GatewayAlbDeployConstruct } from "./constructs/gateway-albDeploy-construct";
import { AlbS3WebsiteAlbDeployConstruct } from "./constructs/alb-s3-website-albDeploy-construct";
import { CustomCognitoConfigConstruct } from "./constructs/custom-cognito-config-construct";
import { addBehaviorToCloudFrontDistribution } from "./constructs/cloudfront-s3-website-construct";
import { generateContentSecurityPolicy } from "../../helper/security";
import { NagSuppressions } from "cdk-nag";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { requireTLSAndAdditionalPolicyAddToResourcePolicy } from "../../helper/security";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as iam from "aws-cdk-lib/aws-iam";
import { Service } from "../../helper/service-helper";
import { authResources } from "../auth/authBuilder-nestedStack";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import {
    ApiOriginVerifySecretRef,
    apiOriginVerifyCurrentValueReference,
} from "../../helper/apiOriginVerify";
import { buildApiOriginVerifyRotationFunction } from "../../lambdaBuilder/authFunctions";
import { RESOURCE_PARAM_KEYS } from "../../../common/resourceParamKeys";
import { publishLateCoreResourceName } from "../resourceNames/lateCoreResourceNames";

export interface StaticWebBuilderNestedStackProps extends cdk.StackProps {
    config: Config.Config;
    webAppBuildPath: string;
    apiUrl: string;
    storageResources: storageResources;
    // CloudFront-scoped WAF ACL ARN (us-east-1) for the CloudFront distribution.
    ssmWafArnCloudfront: string;
    // Regional-scoped WAF ACL ARN (core region) for the ALB.
    ssmWafArnRegional: string;
    authResources: authResources;
    vpc: ec2.IVpc;
    subnetsIsolated: ec2.ISubnet[];
    subnetsPublic: ec2.ISubnet[];
    // Layer of the origin verification rotation function (CloudFront deployments).
    lambdaCommonBaseLayer: LayerVersion;
    // The API origin verification secret; set on CloudFront deployments only.
    apiOriginVerifySecret?: ApiOriginVerifySecretRef;
}

/**
 * Default input properties
 */
const defaultProps: Partial<StaticWebBuilderNestedStackProps> = {
    //stackName: "",
    //env: {},
};

/** The port `web/vite.config.ts` serves the development front on. */
const LOCAL_DEV_WEB_ORIGIN = "http://localhost:3001";

/**
 * The localhost callback and logout URLs, when the deployment allows them.
 *
 * These let a developer running the web front locally finish a federated sign-in against a deployed
 * user pool. They are registered on the same user pool that serves real users, so the redirect target
 * is a destination on an end user's own machine that the deployment does not control — which is why
 * `app.webUi.allowLocalhostAuthCallbacks` defaults to false and this returns nothing.
 *
 * Both spellings are needed when enabled: `web/src/FedAuth/Auth.tsx` derives the redirect from
 * `window.location.origin`, and Cognito matches a registered URL exactly, trailing slash included.
 */
function localhostAuthCallbackUrls(config: Config.Config): string[] {
    return config.app.webUi.allowLocalhostAuthCallbacks
        ? [LOCAL_DEV_WEB_ORIGIN, `${LOCAL_DEV_WEB_ORIGIN}/`]
        : [];
}

export class StaticWebBuilderNestedStack extends NestedStack {
    public endpointURL: string;
    public albEndpoint: string;
    public webAppBucket: s3.IBucket;
    /**
     * Origins the web app is served from (scheme and host, no trailing slash), plus the local
     * development origin when `app.webUi.allowLocalhostAuthCallbacks` is on.
     */
    public webOrigins: string[] = [];

    constructor(parent: Construct, name: string, props: StaticWebBuilderNestedStackProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };

        //Create S3 WebApp bucket.
        //Note: This is done outside of storageBuilder due to circular dependencies to update bucket policy
        ////
        //Note: (Cloudfront)
        // When using Distribution, do not set the s3 bucket website documents
        // if these are set then the distribution origin is configured for HTTP communication with the
        // s3 bucket and won't configure the cloudformation correctly.
        //Note: (ALB)
        //Setup S3 WebApp Distro bucket (public website contents) with the name that matches the deployed domain hostname (in order to work with the ALB/Endpoint)
        //Bucket name must match final domain name for the ALB/VPCEndpoint architecture to work as ALB does not support host/path rewriting
        //Bucket cannot have CMK encryption on it using ALB -> VPCEndpoint without using a NGINX reverse proxy
        const s3DefaultProps: Partial<s3.BucketProps> = {
            blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
            versioned: true,
            objectOwnership: s3.ObjectOwnership.OBJECT_WRITER,
        };

        const webAppAccessLogsBucket = new s3.Bucket(this, "WebAppAccessLogsBucket", {
            ...s3DefaultProps,
            bucketName: props.config.app.useAlb.enabled
                ? props.config.app.useAlb.domainHost + "-webappaccesslogs"
                : undefined,
            encryption:
                props.config.app.useKmsCmkEncryption.enabled && !props.config.app.useAlb.enabled //ALB doesn't support encryption logs bucket encrypted with KMS
                    ? s3.BucketEncryption.KMS
                    : s3.BucketEncryption.S3_MANAGED,
            encryptionKey:
                props.config.app.useKmsCmkEncryption.enabled && !props.config.app.useAlb.enabled //ALB doesn't support encryption logs bucket encrypted with KMS
                    ? props.storageResources.encryption.kmsKey
                    : undefined,
            bucketKeyEnabled:
                props.config.app.useKmsCmkEncryption.enabled && !props.config.app.useAlb.enabled //ALB doesn't support encryption logs bucket encrypted with KMS
                    ? true
                    : false,
            lifecycleRules: [
                {
                    enabled: true,
                    expiration: cdk.Duration.days(30),
                    noncurrentVersionExpiration: cdk.Duration.days(30),
                },
            ],
            // Kept on uninstall, with its logs. Emptying it on delete failed with "bucket not
            // empty" whenever a writer (the load balancer, CloudFront standard logs or the web
            // bucket's server access logs) delivered after the emptying. With the ALB the bucket has
            // a fixed name, so a redeploy with the same domainHost needs it deleted first.
            removalPolicy: cdk.RemovalPolicy.RETAIN,
        });
        requireTLSAndAdditionalPolicyAddToResourcePolicy(webAppAccessLogsBucket, props.config);

        const webAppBucket = new s3.Bucket(this, "WebAppBucket", {
            ...s3DefaultProps,
            bucketName: props.config.app.useAlb.enabled
                ? props.config.app.useAlb.domainHost
                : undefined,
            cors: [
                {
                    allowedOrigins: ["*"],
                    allowedHeaders: ["*"],
                    allowedMethods: [
                        s3.HttpMethods.GET,
                        s3.HttpMethods.PUT,
                        s3.HttpMethods.POST,
                        s3.HttpMethods.HEAD,
                    ],
                    exposedHeaders: ["ETag"],
                },
            ],
            // websiteIndexDocument: "index.html",
            // websiteErrorDocument: "index.html",
            encryption: s3.BucketEncryption.S3_MANAGED,
            //TODO: Figure out encryption for both ALB and Cloudfront OAC with KMS
            // encryption:
            //     props.config.app.useKmsCmkEncryption.enabled && !props.config.app.useAlb.enabled
            //         ? s3.BucketEncryption.KMS
            //         : s3.BucketEncryption.S3_MANAGED,
            // encryptionKey:
            //     props.config.app.useKmsCmkEncryption.enabled && !props.config.app.useAlb.enabled
            //         ? props.storageResources.encryption.kmsKey
            //         : undefined,
            // bucketKeyEnabled:
            //     props.config.app.useKmsCmkEncryption.enabled && !props.config.app.useAlb.enabled
            //         ? true
            //         : false,
            objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            autoDeleteObjects: true,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            serverAccessLogsBucket: webAppAccessLogsBucket,
            serverAccessLogsPrefix: "web-app-access-log-S3bucket-logs/",
        });
        requireTLSAndAdditionalPolicyAddToResourcePolicy(webAppBucket, props.config);

        // The access-logs bucket no longer empties itself on delete (#2121), so a stack that held the
        // earlier auto-delete resource for it removes that resource during the update's cleanup. The
        // resource's delete reads the bucket's tags before it empties anything, and the update has
        // already removed its bucket policy statement, so the read was denied and the delete failed
        // and waited about nine minutes. Allow that one read for the provider's role. It finds no
        // auto-delete tag, which this same update removed, and returns without touching an object.
        // The provider exists because WebAppBucket above still uses autoDeleteObjects.
        // TODO: remove this statement one release after #2121 ships (no deployment holds the
        // earlier resource by then).
        const autoDeleteProvider = cdk.Stack.of(this).node.tryFindChild(
            "Custom::S3AutoDeleteObjectsCustomResourceProvider"
        ) as cdk.CustomResourceProvider | undefined;
        if (autoDeleteProvider) {
            webAppAccessLogsBucket.addToResourcePolicy(
                new iam.PolicyStatement({
                    sid: "AllowAutoDeleteProviderReadTags",
                    effect: iam.Effect.ALLOW,
                    principals: [new iam.ArnPrincipal(autoDeleteProvider.roleArn)],
                    actions: ["s3:GetBucketTagging"],
                    resources: [webAppAccessLogsBucket.bucketArn],
                })
            );
        }

        //Set public variable to bucket
        this.webAppBucket = webAppBucket;

        // With run-time bucket registration on, the names of the web app's bucket and its access-log
        // bucket as deploy-time values: the bucket routes and the validation (ApiBuilder3, built before
        // this stack) refuse to register either as an asset bucket.
        if (Config.isRuntimeBucketsEnabled(props.config)) {
            publishLateCoreResourceName(
                this,
                props.config,
                RESOURCE_PARAM_KEYS.web.bucketName,
                webAppBucket.bucketName
            );
            publishLateCoreResourceName(
                this,
                props.config,
                RESOURCE_PARAM_KEYS.web.accessLogsBucketName,
                webAppAccessLogsBucket.bucketName
            );
        }

        //Generate CSP
        //Generate Auth Domain and Global CSP policy
        //Cognito hosted UI domain suffix (commercial-only; config validation rejects SAML and
        //OIDC elsewhere), read as the standard auth.{region} domain
        const cognitoHostedUiUrl = props.config.app.authProvider.useCognito.useSaml
            ? `https://${samlSettings.cognitoDomainPrefix}.${Service("COGNITO_HOSTED_UI").Endpoint}`
            : props.config.app.authProvider.useCognito.useOidc
            ? `https://${oidcSettings.cognitoDomainPrefix}.${Service("COGNITO_HOSTED_UI").Endpoint}`
            : "";
        let authDomain = "";

        if (props.config.app.authProvider.useCognito.useSaml) {
            authDomain = cognitoHostedUiUrl;
        } else if (props.config.app.authProvider.useCognito.useOidc) {
            authDomain = cognitoHostedUiUrl;
        } else if (props.config.app.authProvider.useExternalOAuthIdp.enabled) {
            authDomain = props.config.app.authProvider.useExternalOAuthIdp.idpAuthProviderUrl;
        }

        const cspPolicy = generateContentSecurityPolicy(
            props.storageResources,
            authDomain,
            props.apiUrl,
            props.config
        );

        //Deploy website distribution infrastructure and authentication tie-ins
        //Cloudfront deployment
        if (props.config.app.useCloudFront.enabled) {
            //Deploy through CloudFront (default)
            const website = new CloudFrontS3WebSiteConstruct(this, "WebApp", {
                ...props,
                config: props.config,
                storageResources: props.storageResources,
                webAppBucket,
                webAppAccessLogsBucket,
                webSiteBuildPath: props.webAppBuildPath,
                webAcl: props.ssmWafArnCloudfront,
                apiUrl: props.apiUrl,
                csp: cspPolicy,
                cognitoDomain: cognitoHostedUiUrl,
            });

            // Bind API Gateway to the /api/* routes of cloudfront. Both API origins add the origin
            // verification header, read by the regional web ACL and the REST authorizer.
            const originVerifySecret = props.apiOriginVerifySecret;
            addBehaviorToCloudFrontDistribution(
                this,
                website.cloudFrontDistribution,
                props.apiUrl,
                Config.API_GATEWAY_STAGE_NAME,
                props.config.app.api.apiGatewayRest.apiGatewayTimeoutTime,
                originVerifySecret
                    ? {
                          [Config.API_ORIGIN_VERIFY_HEADER_NAME]:
                              apiOriginVerifyCurrentValueReference(originVerifySecret.secretArn),
                      }
                    : undefined
            );

            // Automatic rotation of the origin verification secret. The schedule lives here, next to
            // the distribution and the regional web ACL the rotation function updates. The L1 schedule
            // lets the invoke permission name this account as its source; a deployment does not
            // rotate on its own (RotateImmediatelyOnUpdate false), the first rotation follows the
            // schedule or an operator's `rotate-secret`.
            if (originVerifySecret) {
                const rotationFunction = buildApiOriginVerifyRotationFunction(
                    this,
                    props.lambdaCommonBaseLayer,
                    props.storageResources,
                    props.config,
                    {
                        secret: originVerifySecret,
                        distribution: website.cloudFrontDistribution,
                        regionalWebAclArn:
                            props.config.app.useWaf && props.ssmWafArnRegional
                                ? props.ssmWafArnRegional
                                : undefined,
                        cloudFrontWebAclArn:
                            props.config.app.useWaf && props.ssmWafArnCloudfront
                                ? props.ssmWafArnCloudfront
                                : undefined,
                    }
                );
                rotationFunction.addPermission("SecretsManagerRotationInvoke", {
                    principal: Service("SECRETSMANAGER").Principal,
                    sourceAccount: cdk.Stack.of(this).account,
                });
                const rotationSchedule = new secretsmanager.CfnRotationSchedule(
                    this,
                    "ApiOriginVerifySecretRotationSchedule",
                    {
                        secretId: originVerifySecret.secretArn,
                        rotationLambdaArn: rotationFunction.functionArn,
                        rotationRules: {
                            scheduleExpression: `rate(${Config.API_ORIGIN_VERIFY_ROTATION_DAYS} days)`,
                        },
                        rotateImmediatelyOnUpdate: false,
                    }
                );
                // Secrets Manager invokes the function when the schedule is created, so its role
                // policy and invoke permission must exist first.
                rotationSchedule.node.addDependency(rotationFunction);
                rotationSchedule.node.addDependency(
                    rotationFunction.node.findChild("SecretsManagerRotationInvoke")
                );
            }

            // CloudFront's read access to the web bucket is granted by the origin itself. The
            // distribution is built with `S3BucketOrigin.withOriginAccessControl`, which adds the
            // bucket-policy statement for `cloudfront.amazonaws.com` scoped by
            // `AWS:SourceArn` to this deployment's own distribution.

            /**
             * When using federated identities, this list of callback urls must include
             * the set of names that web/src/FedAuth/Auth.tsx will resolve when it calls
             * window.location.origin for the redirectSignIn and redirectSignout callback urls.
             * With a custom domain enabled, users browse at the custom domain host, so it
             * must be registered alongside the raw distribution name.
             */
            const callbackUrls = [
                ...localhostAuthCallbackUrls(props.config),
                `https://${website.cloudFrontDistribution.domainName}/`,
                `https://${website.cloudFrontDistribution.domainName}`,
            ];
            if (props.config.app.useCloudFront.customDomain.enabled) {
                const customDomainHost = props.config.app.useCloudFront.customDomain.domainHost;
                callbackUrls.push(`https://${customDomainHost}`, `https://${customDomainHost}/`);
            }

            this.webOrigins.push(`https://${website.cloudFrontDistribution.domainName}`);
            if (props.config.app.useCloudFront.customDomain.enabled) {
                this.webOrigins.push(
                    `https://${props.config.app.useCloudFront.customDomain.domainHost}`
                );
            }

            /**
             * Propagate Base CloudFront URL to Cognito User Pool Callback and Logout URLs
             * when Cognito federation (SAML or OIDC) is enabled.
             */
            if (
                props.config.app.authProvider.useCognito.useSaml ||
                props.config.app.authProvider.useCognito.useOidc
            ) {
                const customCognitoWebClientConfig = new CustomCognitoConfigConstruct(
                    this,
                    "CustomCognitoWebClientConfig",
                    {
                        name: "Web",
                        config: props.config,
                        clientId: props.authResources.cognito.webClientId,
                        userPoolId: props.authResources.cognito.userPoolId,
                        callbackUrls: callbackUrls,
                        logoutUrls: callbackUrls,
                        identityProviders: [
                            "COGNITO",
                            props.config.app.authProvider.useCognito.useOidc
                                ? oidcSettings.name
                                : samlSettings.name,
                        ],
                    }
                );
                customCognitoWebClientConfig.node.addDependency(website);
            }

            this.endpointURL = website.endPointURL;

            // Store Web URL in SSM Parameter Store
            const webUrlSSMParameter = new ssm.StringParameter(this, "WebUrlDeploymentParamSSM", {
                parameterName: props.config.webUrlDeploymentSSMParam,
                stringValue: website.endPointURL,
                description: "Web URL for Cloudfront Deployment of VAMS",
                tier: ssm.ParameterTier.STANDARD,
            });

            // Add dependency to ensure website is created
            webUrlSSMParameter.node.addDependency(website);

            // The same URL as a core resource name, carried by the resource-name chunk parameters,
            // so the secure-config call reads it with no Parameter Store call of its own.
            // WebUrlDeploymentParamSSM stays published for the add-ons that read it.
            publishLateCoreResourceName(
                this,
                props.config,
                RESOURCE_PARAM_KEYS.web.deployedUrl,
                website.endPointURL,
                { dependsOn: [website] }
            );
        }

        //ALB deploy
        if (props.config.app.useAlb.enabled) {
            //TBD: Implement third ALB option to use a middleware NGINX reverse proxy with a EC2. https://www.nginx.com/blog/using-nginx-as-object-storage-gateway/
            //Pro: Reduces need to name S3 bucket the same as the domain name for the ALB/VPCEndpoint architecture to work as ALB does not support host/path rewriting. Would also allow for VAMS A/B deployments with ALB again.
            //Pro: Supports S3 KMS CMK encryption as NGINX can do SigV4 signing
            //Con: Would not be entirely serverless and would require management of an EC2 instance. Avoid ECS/Fargate deployment due to all customers not being able to use those services in all partitions.

            //Deploy with ALB (aka, use ALB->VPCEndpoint->S3 as path for web deployment)
            const webAppDistroNetwork = new GatewayAlbDeployConstruct(this, "WebAppDistroNetwork", {
                ...props,
                vpc: props.vpc,
                subnetsIsolated: props.subnetsIsolated,
                subnetsPublic: props.subnetsPublic,
            });

            const website = new AlbS3WebsiteAlbDeployConstruct(this, "WebApp", {
                ...props,
                config: props.config,
                storageResources: props.storageResources,
                webAppBucket,
                webAppAccessLogsBucket,
                webSiteBuildPath: props.webAppBuildPath,
                webAcl: props.ssmWafArnRegional,
                apiUrl: props.apiUrl,
                apiStageName: Config.API_GATEWAY_STAGE_NAME,
                csp: cspPolicy,
                vpc: webAppDistroNetwork.vpc,
                albSubnets: webAppDistroNetwork.subnets.webApp,
                albSecurityGroup: webAppDistroNetwork.securityGroups.webAppALB,
                vpceSecurityGroup: webAppDistroNetwork.securityGroups.webAppVPCE,
            });

            //ALB Bucket Access
            //Object reads only (GET and HEAD of an object), for the same reason as the S3 interface
            //endpoint policy in alb-s3-website-albDeploy-construct.ts, which must stay in step with this.
            const webAppBucketPolicy = new iam.PolicyStatement({
                actions: ["s3:GetObject"],
                principals: [new iam.AnyPrincipal()],
                resources: [webAppBucket.arnForObjects("*")],
            });

            //Restrict to just the VPCe (if enabled)
            //Note: If not adding VPCe at deployment, add condition restriction to blank VPCe (that get's filled in afterwards as part of manual steps)
            let vpcEndpointId = "";
            if (props.config.app.useAlb.addAlbS3SpecialVpcEndpoint) {
                vpcEndpointId = website.s3VpcEndpoint.vpcEndpointId;
            }
            webAppBucketPolicy.addCondition("StringEquals", {
                "aws:SourceVpce": vpcEndpointId,
            });

            webAppBucket.addToResourcePolicy(webAppBucketPolicy);

            /**
             * When using federated identities, this list of callback urls must include
             * the set of names that web/src/FedAuth/Auth.tsx will resolve when it calls
             * window.location.origin for the redirectSignIn and redirectSignout callback urls.
             */
            const callbackUrls = [
                ...localhostAuthCallbackUrls(props.config),
                `${website.endPointURL}`,
                `${website.endPointURL}/`,
            ];

            this.webOrigins.push(website.endPointURL);

            /**
             * Propagate Base CloudFront URL to Cognito User Pool Callback and Logout URLs
             * when Cognito federation (SAML or OIDC) is enabled.
             */
            if (
                props.config.app.authProvider.useCognito.useSaml ||
                props.config.app.authProvider.useCognito.useOidc
            ) {
                const customCognitoWebClientConfig = new CustomCognitoConfigConstruct(
                    this,
                    "CustomCognitoWebClientConfig",
                    {
                        name: "Web",
                        config: props.config,
                        clientId: props.authResources.cognito.webClientId,
                        userPoolId: props.authResources.cognito.userPoolId,
                        callbackUrls: callbackUrls,
                        logoutUrls: callbackUrls,
                        identityProviders: [
                            "COGNITO",
                            props.config.app.authProvider.useCognito.useOidc
                                ? oidcSettings.name
                                : samlSettings.name,
                        ],
                    }
                );
                customCognitoWebClientConfig.node.addDependency(website);
            }

            // Store Web URL in SSM Parameter Store
            const webUrlSSMParameter = new ssm.StringParameter(this, "WebUrlDeploymentParamSSM", {
                parameterName: props.config.webUrlDeploymentSSMParam,
                stringValue: website.endPointURL,
                description: "Web URL for ALB Deployment of VAMS",
                tier: ssm.ParameterTier.STANDARD,
            });

            // Add dependency to ensure website is created
            webUrlSSMParameter.node.addDependency(website);

            // The same URL as a core resource name, carried by the resource-name chunk parameters,
            // so the secure-config call reads it with no Parameter Store call of its own.
            // WebUrlDeploymentParamSSM stays published for the add-ons that read it.
            publishLateCoreResourceName(
                this,
                props.config,
                RESOURCE_PARAM_KEYS.web.deployedUrl,
                website.endPointURL,
                { dependsOn: [website] }
            );

            this.endpointURL = website.endPointURL;
            this.albEndpoint = website.albEndpoint;
        }

        if (props.config.app.webUi.allowLocalhostAuthCallbacks) {
            this.webOrigins.push(LOCAL_DEV_WEB_ORIGIN);
        }

        //Nag supressions
        const reason =
            "The custom resource CDK bucket deployment needs full access to the bucket to deploy web static files";
        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            regex: "/Action::s3:.*/g",
                        },
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Object ARNs of the web app bucket: the bucket deployment writes every static file under it, and Amazon S3 expresses that only as the bucket ARN plus a key wildcard.",
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::<.*Bucket.*\\.Arn>\\/\\*$/g",
                        },
                    ],
                },
            ],
            true
        );
    }
}
