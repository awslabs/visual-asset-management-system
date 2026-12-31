/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Harness for the upload step of the Create Asset and Add Files pages while the transfer queue holds
 * the upload (S3-10, #1528). It mounts the real `QueuedTransferStep` over the real transfer engine and
 * the in-memory session server of `setup.ts`; `__harness.enqueue` starts an upload and `__harness.
 * showStep(id, fileCount)` renders the step for it. Not app code.
 */
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import { applyMode, Mode } from "@cloudscape-design/global-styles";
import "../../src/styles/index.scss";
import "../../src/styles/theme.css";
import "../../src/styles/tailwind.css";
import QueuedTransferStep from "../../src/pages/AssetUpload/QueuedTransferStep";
import "./setup";

function Harness() {
    const [dark, setDark] = useState(false);
    const [step, setStep] = useState<{ id: string; fileCount: number } | null>(null);
    useEffect(() => {
        applyMode(dark ? Mode.Dark : Mode.Light);
        for (const el of [document.documentElement, document.body]) {
            el.classList.toggle("awsui-dark-mode", dark);
            el.style.backgroundColor = dark ? "#0f1b2a" : "";
            el.style.colorScheme = dark ? "dark" : "";
        }
    }, [dark]);
    useEffect(() => {
        (window as any).__harness.setDark = setDark;
        (window as any).__harness.showStep = (id: string, fileCount: number) =>
            setStep({ id, fileCount });
    }, []);
    return (
        <div style={{ padding: 16 }}>
            <Container header={<Header variant="h2">Asset Upload</Header>}>
                {step && <QueuedTransferStep transferId={step.id} fileCount={step.fileCount} />}
            </Container>
        </div>
    );
}

createRoot(document.getElementById("root")!).render(<Harness />);
