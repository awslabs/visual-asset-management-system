/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Flashbar, { FlashbarProps } from "@cloudscape-design/components/flashbar";
import { ToastNotification } from "../types";
import { useToastFocusReturn } from "../../../hooks/useToastFocusReturn";

interface ToastManagerProps {
    toasts: ToastNotification[];
    onDismiss: (id: string) => void;
}

const ToastManager: React.FC<ToastManagerProps> = ({ toasts, onDismiss }) => {
    // An error toast takes focus (ariaRole "alert"); focus returns to the page when it hides itself.
    const { stackProps, onCloseButton } = useToastFocusReturn(toasts.map((toast) => toast.id));

    // Convert our toast format to CloudScape Flashbar format
    const flashbarItems: FlashbarProps.MessageDefinition[] = toasts.map((toast) => ({
        id: toast.id,
        type: toast.type,
        header: toast.title,
        content: toast.message,
        dismissible: toast.dismissible,
        dismissLabel: "Dismiss notification",
        statusIconAriaLabel: toast.type.charAt(0).toUpperCase() + toast.type.slice(1),
        onDismiss: () => {
            onCloseButton();
            onDismiss(toast.id);
        },
        // Announced to assistive technology: an error assertively, anything else politely, as the
        // orchestration ToastProvider does.
        ariaRole: toast.type === "error" ? "alert" : "status",
    }));

    if (flashbarItems.length === 0) {
        return null;
    }

    return (
        <div
            {...stackProps}
            style={{
                position: "fixed",
                top: "20px",
                right: "20px",
                // Above the sticky header (1002) and dialogs: the layer the orchestration
                // ToastProvider uses, so a toast at the top of the page is not painted under the header.
                zIndex: 4000,
                maxWidth: "400px",
            }}
        >
            <Flashbar items={flashbarItems} />
        </div>
    );
};

export default ToastManager;
