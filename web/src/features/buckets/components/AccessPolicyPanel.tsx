/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useState } from "react";
import { fetchBucketAccessPolicy } from "../../../services/APIService";
import Callout from "../../orchestration/components/Callout";
import CollapsibleSection from "../../orchestration/components/CollapsibleSection";
import { btnSecondary } from "../../orchestration/components/controlStyles";
import {
    EXTERNAL_BUCKET_SETUP_DOCS,
    EXTERNAL_BUCKET_SETUP_POLICY_ANCHOR,
    POLICY_TEXT,
} from "../constants";
import { BucketAccessPolicy, BucketRegistration } from "../bucketRegistrations";
import { CodeBlock, StepList } from "./BucketParts";

const json = (value: unknown): string => JSON.stringify(value, null, 4);
const bytes = (value: number): string => value.toLocaleString("en-US");

/** How full the bucket policy is, as a bar; the numbers come from the API. */
const SizeMeter: React.FC<{ size: number; limit: number }> = ({ size, limit }) => {
    const share = limit > 0 ? Math.min(100, Math.round((size / limit) * 100)) : 0;
    return (
        <div
            role="meter"
            aria-label={POLICY_TEXT.sizeMeterLabel}
            aria-valuemin={0}
            aria-valuemax={limit}
            aria-valuenow={Math.min(size, limit)}
            className="h-1.5 w-full max-w-xs overflow-hidden rounded-full bg-surface-secondary"
        >
            <div className="h-full rounded-full bg-blue-600" style={{ width: `${share}%` }} />
        </div>
    );
};

/**
 * The API's notes on the generated access, as it words them: what the statements leave open by design, the
 * safety advice (reserve the vams: tag keys) and what the administrator must add or remove by hand. The page
 * adds no note of its own, so a note the API leaves out (HeadBucket for a bucket-root registration) is not shown.
 */
const AccessPolicyNotes: React.FC<{ notes?: string[] }> = ({ notes }) =>
    notes && notes.length > 0 ? (
        <div data-testid="access-policy-notes">
            <Callout tone="info" title={POLICY_TEXT.notesTitle}>
                <ul className="mt-1 list-disc space-y-1 pl-5 [overflow-wrap:anywhere]">
                    {notes.map((note) => (
                        <li key={note}>{note}</li>
                    ))}
                </ul>
            </Callout>
        </div>
    ) : null;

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
        <div className="space-y-4" data-testid="access-policy-details">
            <div data-testid="access-policy-panel">
                <CollapsibleSection
                    title={POLICY_TEXT.bucketPolicyTitle}
                    description={POLICY_TEXT.bucketPolicyDescription}
                >
                    <p className="text-sm [overflow-wrap:anywhere]">
                        {POLICY_TEXT.bucketPolicyIntro(policy.bucketName, policy.statementIdPrefix)}
                    </p>
                    {policy.bucketPolicyFits ? (
                        <div className="space-y-1.5">
                            <SizeMeter
                                size={policy.bucketPolicySizeBytes}
                                limit={policy.bucketPolicySizeLimitBytes}
                            />
                            <p
                                data-testid="bucket-policy-size"
                                className="text-xs text-text-secondary"
                            >
                                {POLICY_TEXT.sizeFits(
                                    bytes(policy.bucketPolicySizeBytes),
                                    bytes(policy.bucketPolicySizeLimitBytes)
                                )}
                            </p>
                        </div>
                    ) : (
                        <div data-testid="bucket-policy-size">
                            <Callout tone="warning">
                                {POLICY_TEXT.sizeTooLarge(
                                    bytes(policy.bucketPolicySizeBytes),
                                    bytes(policy.bucketPolicySizeLimitBytes)
                                )}
                            </Callout>
                        </div>
                    )}
                    <CodeBlock
                        text={json(policy.bucketPolicy)}
                        copyLabel={POLICY_TEXT.copyBucketPolicy}
                        regionLabel={POLICY_TEXT.bucketPolicyTitle}
                        testId="bucket-policy"
                    />
                    <StepList steps={policy.bucketPolicySteps} testId="bucket-policy-steps" />
                    <AccessPolicyNotes notes={policy.notes} />
                </CollapsibleSection>
            </div>
            {keyStatements.length > 0 && (
                <CollapsibleSection
                    title={POLICY_TEXT.keyPolicyTitle}
                    description={POLICY_TEXT.keyPolicyDescription}
                >
                    <p className="text-sm">{POLICY_TEXT.keyPolicyIntro}</p>
                    <CodeBlock
                        text={json(keyStatements)}
                        copyLabel={POLICY_TEXT.copyKeyPolicy}
                        regionLabel={POLICY_TEXT.keyPolicyTitle}
                        testId="key-policy-statements"
                    />
                    <StepList steps={policy.keyPolicySteps} testId="key-policy-steps" />
                </CollapsibleSection>
            )}
            <CollapsibleSection
                title={POLICY_TEXT.eventBridgeTitle}
                description={POLICY_TEXT.eventBridgeDescription}
            >
                <p className="text-sm">{POLICY_TEXT.eventBridgeIntro}</p>
                <CodeBlock
                    text={json(
                        policy.eventBridge?.notificationConfigurationEntry ?? {
                            EventBridgeConfiguration: {},
                        }
                    )}
                    copyLabel={POLICY_TEXT.copyEventBridge}
                    regionLabel={POLICY_TEXT.eventBridgeTitle}
                    testId="eventbridge-entry"
                />
                <StepList steps={policy.eventBridge?.steps} testId="eventbridge-steps" />
            </CollapsibleSection>
            <CollapsibleSection
                title={POLICY_TEXT.corsTitle}
                description={POLICY_TEXT.corsDescription}
            >
                {corsRule ? (
                    <>
                        <p className="text-sm">{POLICY_TEXT.corsIntro}</p>
                        <CodeBlock
                            text={json(corsRule)}
                            copyLabel={POLICY_TEXT.copyCors}
                            regionLabel={POLICY_TEXT.corsTitle}
                            testId="cors-rule"
                        />
                    </>
                ) : null}
                <StepList steps={policy.cors?.steps} testId="cors-steps" />
            </CollapsibleSection>
        </div>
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
            <div
                role="status"
                data-testid="access-policy-loading"
                className="flex items-center gap-2 py-6 text-sm text-text-secondary"
            >
                <span
                    aria-hidden="true"
                    className="orch-outline inline-block h-4 w-4 rounded-full border-2 border-current border-r-transparent animate-spin"
                />
                {POLICY_TEXT.loading}
            </div>
        );
    }
    if (error || !policy) {
        return (
            <div data-testid="access-policy-error">
                <Callout tone="error" role="alert">
                    <p className="[overflow-wrap:anywhere]">
                        {error ?? POLICY_TEXT.readFailed}{" "}
                        <a
                            href={`${EXTERNAL_BUCKET_SETUP_DOCS}${EXTERNAL_BUCKET_SETUP_POLICY_ANCHOR}`}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="underline"
                        >
                            {POLICY_TEXT.docsLink}
                        </a>{" "}
                        {POLICY_TEXT.docsSuffix}
                    </p>
                    <button
                        type="button"
                        onClick={() => void reload()}
                        className={`${btnSecondary} mt-3`}
                    >
                        {POLICY_TEXT.retry}
                    </button>
                </Callout>
            </div>
        );
    }
    return <AccessPolicyDetails policy={policy} />;
};

export default AccessPolicyPanel;
