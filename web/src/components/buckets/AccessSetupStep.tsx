/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Container from "@cloudscape-design/components/container";
import CopyToClipboard from "@cloudscape-design/components/copy-to-clipboard";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import { fetchBucketAccessPolicy } from "../../services/APIService";
import { BucketAccessPolicy, BucketRegistration, REVIVE_MESSAGE } from "./bucketRegistrations";

/** The setup guide the step points to: External Amazon S3 bucket setup in the VAMS docs. */
export const EXTERNAL_BUCKET_SETUP_DOCS =
    "https://awslabs.github.io/visual-asset-management-system/deployment/external-s3-setup";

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

const Steps: React.FC<{ steps?: string[]; testId: string }> = ({ steps, testId }) =>
    steps && steps.length > 0 ? (
        <ol data-testid={testId} style={{ margin: 0, paddingLeft: "20px" }}>
            {steps.map((step) => (
                <li key={step} style={{ overflowWrap: "anywhere" }}>
                    {step}
                </li>
            ))}
        </ol>
    ) : null;

const json = (value: unknown): string => JSON.stringify(value, null, 4);

/**
 * The API's notes on the generated access, as it words them: what the statements leave open by design, the
 * safety advice (reserve the vams: tag keys) and what the administrator must add or remove by hand. The page
 * adds no note of its own, so a note the API leaves out (HeadBucket for a bucket-root registration) is not shown.
 */
const AccessPolicyNotes: React.FC<{ notes?: string[] }> = ({ notes }) =>
    notes && notes.length > 0 ? (
        <Alert
            type="info"
            statusIconAriaLabel="Info"
            header="Notes"
            data-testid="access-policy-notes"
        >
            <ul style={{ margin: 0, paddingLeft: "20px" }}>
                {notes.map((note) => (
                    <li key={note} style={{ overflowWrap: "anywhere" }}>
                        {note}
                    </li>
                ))}
            </ul>
        </Alert>
    ) : null;

const bytes = (value: number): string => value.toLocaleString("en-US");

/**
 * The access a registration's bucket needs, as the API generated it (the register answer's `accessPolicy`, or
 * `GET /buckets/{bucketId}/accessPolicy`): the bucket policy, the key-policy statements, the Amazon
 * EventBridge step and the CORS rule, each with a copy button and the steps that apply it. The page builds no
 * policy text of its own.
 */
export const AccessPolicyDetails: React.FC<{ policy: BucketAccessPolicy }> = ({ policy }) => {
    const keyStatements = policy.keyPolicyStatements ?? [];
    const corsRule = policy.cors?.corsRule;
    return (
        <SpaceBetween size="l">
            <Container
                data-testid="access-policy-panel"
                header={
                    <Header
                        variant="h3"
                        description="Lets this deployment's roles reach the registered bucket and prefix."
                    >
                        Bucket policy
                    </Header>
                }
            >
                <SpaceBetween size="s">
                    <Box variant="p">
                        {`Add these statements to the bucket policy of ${policy.bucketName}. Their IDs start with ${policy.statementIdPrefix}, so you can merge them into an existing policy and find them again.`}
                    </Box>
                    {policy.bucketPolicyFits ? (
                        <Box variant="small" data-testid="bucket-policy-size">
                            {`${bytes(policy.bucketPolicySizeBytes)} of ${bytes(
                                policy.bucketPolicySizeLimitBytes
                            )} bytes. A bucket policy holds at most 20 KB, the bucket's other statements included.`}
                        </Box>
                    ) : (
                        <Alert
                            type="warning"
                            statusIconAriaLabel="Warning"
                            data-testid="bucket-policy-size"
                        >
                            {`These statements are ${bytes(
                                policy.bucketPolicySizeBytes
                            )} bytes, more than the bucket policy limit of ${bytes(
                                policy.bucketPolicySizeLimitBytes
                            )} bytes. Ask the deployment administrator to shorten the additional bucket policy statement.`}
                        </Alert>
                    )}
                    <CodeBlock
                        text={json(policy.bucketPolicy)}
                        copyLabel="Copy bucket policy"
                        testId="bucket-policy"
                    />
                    <Steps steps={policy.bucketPolicySteps} testId="bucket-policy-steps" />
                    <AccessPolicyNotes notes={policy.notes} />
                </SpaceBetween>
            </Container>
            {keyStatements.length > 0 && (
                <Container
                    header={
                        <Header
                            variant="h3"
                            description="The bucket encrypts with a customer managed key."
                        >
                            Key policy
                        </Header>
                    }
                >
                    <SpaceBetween size="s">
                        <Box variant="p">
                            Add these statements to the key policy. The key needs no IAM grant.
                        </Box>
                        <CodeBlock
                            text={json(keyStatements)}
                            copyLabel="Copy key policy statements"
                            testId="key-policy-statements"
                        />
                        <Steps steps={policy.keyPolicySteps} testId="key-policy-steps" />
                    </SpaceBetween>
                </Container>
            )}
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
                        Add this entry to the bucket&apos;s notification configuration, or turn on
                        Amazon EventBridge in the Amazon S3 console (the bucket&apos;s Properties
                        tab). Writing the configuration replaces all of it, so keep the entries it
                        already holds.
                    </Box>
                    <CodeBlock
                        text={json(
                            policy.eventBridge?.notificationConfigurationEntry ?? {
                                EventBridgeConfiguration: {},
                            }
                        )}
                        copyLabel="Copy EventBridge entry"
                        testId="eventbridge-entry"
                    />
                    <Steps steps={policy.eventBridge?.steps} testId="eventbridge-steps" />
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
                    {corsRule ? (
                        <>
                            <Box variant="p">
                                Add this rule to the bucket&apos;s CORS rules (Permissions,
                                Cross-origin resource sharing). It allows this web app&apos;s origin
                                only.
                            </Box>
                            <CodeBlock
                                text={json(corsRule)}
                                copyLabel="Copy CORS rule"
                                testId="cors-rule"
                            />
                        </>
                    ) : null}
                    <Steps steps={policy.cors?.steps} testId="cors-steps" />
                </SpaceBetween>
            </Container>
        </SpaceBetween>
    );
};

/** The generated access of a registration: the answer given, or read from the route. */
export const useAccessPolicy = (bucketId: string, given?: BucketAccessPolicy | null) => {
    const [policy, setPolicy] = useState<BucketAccessPolicy | null>(given ?? null);
    const [loading, setLoading] = useState(!given);
    const [error, setError] = useState<string | null>(null);
    const load = useCallback(async () => {
        setLoading(true);
        setError(null);
        const result = await fetchBucketAccessPolicy({ bucketId });
        setLoading(false);
        if (result[0] !== true) {
            setError(result[1]);
            return;
        }
        setPolicy(result[1] as BucketAccessPolicy);
    }, [bucketId]);
    useEffect(() => {
        if (!given) void load();
    }, [given, load]);
    return { policy, loading, error, reload: load };
};

/**
 * The bucket policy, key policy, EventBridge and CORS panel of a registration, from the register answer or,
 * when it carries none, from `GET /buckets/{bucketId}/accessPolicy`. A refusal shows the API's message.
 */
export const AccessPolicyPanel: React.FC<{
    bucket: BucketRegistration;
    policy?: BucketAccessPolicy | null;
}> = ({ bucket, policy: given }) => {
    const { policy, loading, error, reload } = useAccessPolicy(bucket.bucketId, given);
    if (loading) {
        return (
            <Box data-testid="access-policy-loading">
                <Spinner /> Loading the access policy
            </Box>
        );
    }
    if (error || !policy) {
        return (
            <Alert
                type="error"
                statusIconAriaLabel="Error"
                data-testid="access-policy-error"
                action={<Button onClick={() => void reload()}>Retry</Button>}
            >
                {error ?? "The access policy could not be read."}{" "}
                <Link external href={`${EXTERNAL_BUCKET_SETUP_DOCS}#the-generated-access-policy`}>
                    External Amazon S3 bucket setup
                </Link>{" "}
                describes the statements.
            </Alert>
        );
    }
    return <AccessPolicyDetails policy={policy} />;
};

export interface AccessSetupStepProps {
    bucket: BucketRegistration;
    /** The registration came back with its ID, layout and assets. */
    revived: boolean;
    /** The register answer's `accessPolicy`; read from the route when absent. */
    accessPolicy?: BucketAccessPolicy | null;
}

/**
 * The register wizard's access-setup step: what the bucket owner sets on the bucket before the
 * validation run, as the API generated it: the bucket and key policy, EventBridge notifications and the
 * CORS rule.
 */
const AccessSetupStep: React.FC<AccessSetupStepProps> = ({ bucket, revived, accessPolicy }) => (
    <SpaceBetween size="l">
        {revived && (
            <Alert type="info" statusIconAriaLabel="Info" data-testid="bucket-revived">
                {REVIVE_MESSAGE}
            </Alert>
        )}
        <AccessPolicyPanel bucket={bucket} policy={accessPolicy} />
    </SpaceBetween>
);

export default AccessSetupStep;
