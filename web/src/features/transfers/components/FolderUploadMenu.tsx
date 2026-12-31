/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import * as ContextMenu from "@radix-ui/react-context-menu";
import { Z } from "../../orchestration/components/zLayers";

/**
 * The File Manager row's context menu (right click, or Shift+F10 and the Menu key on a focused row) with
 * "Upload to this folder", the keyboard and pointer equivalent of dropping files on the folder (#1528,
 * owner UAT). It opens the same Add Files form with the folder preset. Rendered only where the API allows
 * uploads to the asset; the children are the row unchanged otherwise.
 */
const FolderUploadMenu: React.FC<{
    enabled: boolean;
    label: string;
    onUpload: () => void;
    children: React.ReactElement;
}> = ({ enabled, label, onUpload, children }) => {
    if (!enabled) return children;
    return (
        <ContextMenu.Root>
            <ContextMenu.Trigger asChild>{children}</ContextMenu.Trigger>
            <ContextMenu.Portal>
                <ContextMenu.Content
                    style={{ zIndex: Z.tooltip }}
                    className="orchestration-root orch-outline min-w-[200px] rounded-md border border-border-default bg-surface-secondary p-1 shadow-lg"
                    data-testid="folder-upload-menu"
                >
                    <ContextMenu.Item
                        onSelect={onUpload}
                        className="cursor-pointer rounded px-3 py-2 text-sm text-text-primary outline-none hover:bg-surface-overlay-hover data-[highlighted]:bg-surface-overlay-hover"
                    >
                        {label}
                    </ContextMenu.Item>
                </ContextMenu.Content>
            </ContextMenu.Portal>
        </ContextMenu.Root>
    );
};

export default FolderUploadMenu;
