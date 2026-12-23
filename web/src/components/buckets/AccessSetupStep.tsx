/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Container from "@cloudscape-design/components/container";
import CopyToClipboard from "@cloudscape-design/components/copy-to-clipboard";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
import SpaceBetween from "@cloudscape-design/components/space-between";
import { BucketRegistration, REVIVE_MESSAGE } from "./bucketRegistrations";

/** The setup guide the step points to: External Amazon S3 bucket setup in the VAMS docs. */
export const EXTERNAL_BUCKET_SETUP_DOCS =
    "https://awslabs.github.io/visual-asset-management-system/deployment/external-s3-setup";

/**
 * The command that turns on Amazon EventBridge notifications for the bucket (the docs' `events`
 * fix). It replaces the bucket&apos;s notification configuration, which the step says.
 */
export const eventBridgeCommand = (bucketName: string): string =>
    `aws s3api put-bucket-notification-configuration --bucket ${bucketName} --notification-configuration '{"EventBridgeConfiguration": {}}'`;

/**
 * The CORS rule of the docs' Step 2 with this web app's origin, which the `cors` check looks for
 * (GET, PUT and HEAD from the origin, `ETag` exposed).
 */
export const corsRule = (origin: string): string =>
    JSON.stringify(
        {
            CORSRules: [
                {
                    AllowedHeaders: ["*"],
                    AllowedMethods: ["GET", "PUT", "POST", "HEAD"],
                    AllowedOrigins: [origin],
                    ExposeHeaders: [
                        "ETag",
                        "Accept-Ranges",
                        "Content-Range",
                        "Content-Length",
                        "Content-Encoding",
                        "x-amz-server-side-encryption",
                        "x-amz-request-id",
                        "x-amz-id-2",
                    ],
                    MaxAgeSeconds: 3600,
                },
            ],
        },
        null,
        4
    );

const codeStyle: React.CSSProperties = {
    whiteSpace: "pre-wrap",
    overflowWrap: "anywhere",
    margin: 0,
    fontFamily: "monospace",
};

const CodeBlock: React.FC<{ text: string; copyLabel: string; testId: string }> = ({
    text,
    copyLabel,
    testId,
}) => (
    <SpaceBetween size="xs">
        <Box variant="code" data-testid={testId}>
            <pre style={codeStyle}>{text}</pre>
        </Box>
        <CopyToClipboard
            variant="button"
            textToCopy={text}
            copyButtonText={copyLabel}
            copySuccessText="Copied"
            copyErrorText="Could not copy; select the text and copy it"
        />
    </SpaceBetween>
);

/**
 * The bucket policy and key-policy statement panel. The generated statements come from
 * `GET /buckets/{bucketId}/accessPolicy`, which is not built yet: until then the
 * panel points to the setup guide and shows no policy text of its own. This is the seam that route
 * fills; it takes the registration so the fetch can be added here without changing the step.
 */
export const AccessPolicyPanel: React.FC<{ bucket: BucketRegistration }> = ({ bucket }) => (
    <Container
        data-testid="access-policy-panel"
        header={
            <Header
                variant="h3"
                description="Lets this deployment's roles read and write the prefix, and nothing else."
            >
                Bucket policy and key policy
            </Header>
        }
    >
        <Box variant="p">
            {`Add a bucket policy statement for ${bucket.bucketName} that admits this deployment's tagged roles on the registered prefix, and, when the bucket encrypts with a customer managed key, the matching key-policy statement. `}
            <Link
                external
                href={`${EXTERNAL_BUCKET_SETUP_DOCS}#step-1-configure-the-s3-bucket-policy`}
            >
                External Amazon S3 bucket setup
            </Link>{" "}
            describes the statements. The validation run checks them.
        </Box>
    </Container>
);

export interface AccessSetupStepProps {
    bucket: BucketRegistration;
    /** The registration came back with its ID, layout and assets. */
    revived: boolean;
    /** The web app's origin, for the CORS rule. */
    origin: string;
}

/**
 * The register wizard's access-setup step: what the bucket owner sets on the bucket before the
 * validation run: the bucket and key policy, EventBridge notifications and the CORS rule.
 */
const AccessSetupStep: React.FC<AccessSetupStepProps> = ({ bucket, revived, origin }) => (
    <SpaceBetween size="l">
        {revived && (
            <Alert type="info" statusIconAriaLabel="Info" data-testid="bucket-revived">
                {REVIVE_MESSAGE}
            </Alert>
        )}
        <AccessPolicyPanel bucket={bucket} />
        <Container
            header={
                <Header
                    variant="h3"
                    description="VAMS learns about files written to the bucket from its Amazon EventBridge events."
                >
                    Amazon EventBridge notifications
                </Header>
            }
        >
            <SpaceBetween size="s">
                <Box variant="p">
                    Turn on Amazon EventBridge for the bucket in the Amazon S3 console (the
                    bucket&apos;s Properties tab, Amazon EventBridge section), or with this command.
                    The command replaces the bucket&apos;s notification configuration; when the
                    bucket already sends other notifications, add{" "}
                    <code>EventBridgeConfiguration</code> to them instead.
                </Box>
                <CodeBlock
                    text={eventBridgeCommand(bucket.bucketName)}
                    copyLabel="Copy command"
                    testId="eventbridge-command"
                />
            </SpaceBetween>
        </Container>
        <Container
            header={
                <Header
                    variant="h3"
                    description="The browser uploads and downloads files straight from the bucket."
                >
                    CORS rule
                </Header>
            }
        >
            <SpaceBetween size="s">
                <Box variant="p">
                    Apply this CORS configuration to the bucket (Permissions, Cross-origin resource
                    sharing). It allows this web app&apos;s origin and exposes the headers VAMS
                    reads.
                </Box>
                <CodeBlock text={corsRule(origin)} copyLabel="Copy CORS rule" testId="cors-rule" />
            </SpaceBetween>
        </Container>
    </SpaceBetween>
);

export default AccessSetupStep;
