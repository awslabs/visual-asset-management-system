/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Grid from "@cloudscape-design/components/grid";
import Spinner from "@cloudscape-design/components/spinner";
import TextContent from "@cloudscape-design/components/text-content";
import ZipDownloadsTable from "../components/zipDownloads/ZipDownloadsTable";
import {
    DOWNLOAD_QUEUE_PAGE_TITLE,
    isZipDownloadsEnabled,
    ZIP_DISABLED_MESSAGE,
} from "../components/zipDownloads/zipDownloads";
import {
    TRANSFERS_PAGE_PATH,
    TRANSFERS_VIEW_PARAM,
    TRANSFERS_VIEW_PROCESSED,
} from "../common/constants/transfers";
import { usePageTitle } from "../hooks/usePageTitle";
import { checkWebRoutesAllowed } from "../services/webRoutesCheck";
import { uploadSessionsEnabled } from "../transfers";

/** Where the old page sends its visitors: the Processed Download Queue on the Transfers page. */
export const PROCESSED_QUEUE_TARGET = `${TRANSFERS_PAGE_PATH}?${TRANSFERS_VIEW_PARAM}=${TRANSFERS_VIEW_PROCESSED}`;

/**
 * `#/zipdownloads` (owner 2026-12-31): the Processed Download Queue now lives on the Transfers page,
 * under Downloads. Old links and bookmarks keep working: this route stays registered and sends the
 * visitor there when the deployment has the Transfers page (upload sessions on) and Download as Zip
 * on, and the API's web-route answer (`POST /auth/routes`) allows `/transfers`. Otherwise (a role
 * with `/zipdownloads` and not `/transfers`, a deployment without upload sessions, or a check that did
 * not answer) it shows the queue itself, as before, so no role loses access. The web app derives
 * nothing from roles: the API's answer decides.
 */
const ZipDownloadsPage: React.FC = () => {
    usePageTitle(DOWNLOAD_QUEUE_PAGE_TITLE);
    const navigate = useNavigate();
    const enabled = isZipDownloadsEnabled();
    const canMove = enabled && uploadSessionsEnabled();
    const [decision, setDecision] = useState<"checking" | "move" | "stay">(
        canMove ? "checking" : "stay"
    );

    useEffect(() => {
        if (!canMove) return;
        let stale = false;
        checkWebRoutesAllowed([{ method: "GET", route__path: TRANSFERS_PAGE_PATH }])
            .then((routes) => {
                if (!stale) setDecision(routes.length > 0 ? "move" : "stay");
            })
            .catch(() => {
                if (!stale) setDecision("stay");
            });
        return () => {
            stale = true;
        };
    }, [canMove]);

    useEffect(() => {
        if (decision === "move") navigate(PROCESSED_QUEUE_TARGET, { replace: true });
    }, [decision, navigate]);

    if (decision !== "stay") {
        return (
            <Box padding={{ top: "m", horizontal: "l" }} textAlign="center">
                <Spinner size="large" />
            </Box>
        );
    }

    return (
        <Box padding={{ top: "m", horizontal: "l" }}>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                <div>
                    <TextContent>
                        <h1>{DOWNLOAD_QUEUE_PAGE_TITLE}</h1>
                    </TextContent>
                </div>
            </Grid>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                {enabled ? (
                    <ZipDownloadsTable />
                ) : (
                    <Alert
                        type="info"
                        statusIconAriaLabel="Info"
                        header={`The ${DOWNLOAD_QUEUE_PAGE_TITLE} is not available`}
                    >
                        {ZIP_DISABLED_MESSAGE}.
                    </Alert>
                )}
            </Grid>
            <div style={{ paddingBottom: "20px" }} />
        </Box>
    );
};

export default ZipDownloadsPage;
