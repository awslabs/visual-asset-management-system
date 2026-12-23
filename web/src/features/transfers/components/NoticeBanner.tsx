/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Callout, { CalloutTone } from "../../orchestration/components/Callout";

interface NoticeBannerProps {
    tone: CalloutTone;
    title?: string;
    children?: React.ReactNode;
    /** Warnings and errors that appear after the page loaded are announced. */
    announce?: boolean;
    onDismiss?: () => void;
    dismissLabel?: string;
    className?: string;
}

/**
 * An inline notice for the transfers surfaces (storage, other tab, hand-off). It is the orchestration
 * `Callout` (the lane's alert pattern) with an optional dismiss. Toasts for a finished transfer go
 * through the app's toast layer, never through this component.
 */
const NoticeBanner: React.FC<NoticeBannerProps> = ({
    tone,
    title,
    children,
    announce = false,
    onDismiss,
    dismissLabel = "Dismiss",
    className = "",
}) => (
    <div className={`relative ${className}`} data-testid="transfer-notice">
        <Callout
            tone={tone}
            title={title}
            role={announce && (tone === "error" || tone === "warning") ? "alert" : undefined}
            aria-live={announce ? undefined : "polite"}
            className={onDismiss ? "pr-10" : ""}
        >
            {children}
        </Callout>
        {onDismiss && (
            <button
                type="button"
                aria-label={dismissLabel}
                onClick={onDismiss}
                className="absolute top-2 right-2 px-2 text-lg leading-5 text-current rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
            >
                <span aria-hidden="true">×</span>
            </button>
        )}
    </div>
);

export default NoticeBanner;
