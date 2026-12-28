/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import { HANDLE_COPY, RELOAD_COPY } from "../../../transfers/copy";
import {
    allowAccessAndContinue,
    dismissReloadPrompt,
    useReloadPrompt,
} from "../../../transfers/reloadResume";
import type { TransferItem } from "../../../transfers/types";
import { BusyButton } from "../../orchestration/components/BusyControls";
import NoticeBanner from "./NoticeBanner";

const PRIMARY =
    "inline-flex items-center rounded-md bg-blue-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-blue-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 focus-visible:ring-offset-2";

/**
 * The non-blocking prompt after a reload stopped uploads: one "Allow access and continue" for every upload
 * whose saved files need the browser's permission (the click is the gesture the browser asks for), and a
 * line telling the user to choose files on the rows that have none saved. It lists only uploads that still
 * need files, so it goes away by itself once they continue.
 */
const ReloadResumeBanner: React.FC<{ items: TransferItem[] }> = ({ items }) => {
    const prompt = useReloadPrompt();
    const [busy, setBusy] = useState(false);
    const waiting = new Set(
        items.filter((item) => item.state === "needsFiles").map((item) => item.id)
    );
    const access = prompt.needsAccess.filter((id) => waiting.has(id));
    const choose = prompt.needsFiles.filter((id) => waiting.has(id));
    if (prompt.dismissed || access.length + choose.length === 0) return null;

    const allow = async () => {
        setBusy(true);
        try {
            await allowAccessAndContinue();
        } finally {
            setBusy(false);
        }
    };

    return (
        <NoticeBanner
            tone="warning"
            title={RELOAD_COPY.title(access.length + choose.length)}
            onDismiss={dismissReloadPrompt}
            dismissLabel={RELOAD_COPY.close}
            className="mx-4 mt-3"
        >
            <div className="flex flex-col gap-2" data-testid="reload-resume-banner">
                {prompt.continued.length > 0 && (
                    <p className="m-0">{RELOAD_COPY.continued(prompt.continued.length)}</p>
                )}
                {access.length > 0 && <p className="m-0">{RELOAD_COPY.access}</p>}
                {choose.length > 0 && <p className="m-0">{RELOAD_COPY.choose}</p>}
                {prompt.note && (
                    <p className="m-0" role="status">
                        {prompt.note === "denied" ? HANDLE_COPY.denied : HANDLE_COPY.stale}
                    </p>
                )}
                {access.length > 0 && (
                    <div>
                        <BusyButton
                            busy={busy}
                            busyLabel="Opening files..."
                            onClick={() => void allow()}
                            className={PRIMARY}
                            data-testid="reload-allow-access"
                        >
                            {HANDLE_COPY.action}
                        </BusyButton>
                    </div>
                )}
            </div>
        </NoticeBanner>
    );
};

export default ReloadResumeBanner;
