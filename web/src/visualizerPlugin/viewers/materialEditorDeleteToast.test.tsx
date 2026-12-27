/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Deleting a material that objects still use is refused with the app's error toast, never a native
 * alert(), in both the Three.js and the Needle USD material editors (#2586, web/CLAUDE.md 6.5). The
 * refusal is also shown inline beside the delete button, because the toast stack is not on screen
 * while the asset page's viewer is in full-screen mode.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import MaterialEditor from "./ThreeJSViewerPlugin/components/MaterialEditor";
import NeedleUSDMaterialEditor from "./NeedleUSDViewerPlugin/NeedleUSDMaterialEditor";

const mockToastError = jest.fn();

jest.mock("../../features/orchestration/components/ToastProvider", () => ({
    ...jest.requireActual("../../features/orchestration/components/ToastProvider"),
    useToast: () => ({ error: mockToastError }),
}));

const item = (usedBy: string[]) => ({
    id: "mat-1",
    name: "Brushed Steel",
    material: {},
    usedBy: new Set(usedBy),
    isCustom: true,
});

describe.each([
    ["Three.js", MaterialEditor],
    ["Needle USD", NeedleUSDMaterialEditor],
])("%s material editor delete (#2586)", (_name, Editor: React.FC<any>) => {
    let alertSpy: jest.SpyInstance;

    beforeEach(() => {
        jest.clearAllMocks();
        alertSpy = jest.spyOn(window, "alert").mockImplementation(() => undefined);
    });

    afterEach(() => alertSpy.mockRestore());

    const confirmDelete = async (usedBy: string[], onDeleteMaterial: jest.Mock) => {
        const view = render(
            <Editor
                materialLibraryItem={item(usedBy)}
                onMaterialChange={jest.fn()}
                onResetMaterial={jest.fn()}
                onDuplicateMaterial={jest.fn()}
                onDeleteMaterial={onDeleteMaterial}
                scene={null}
            />
        );
        await userEvent.click(screen.getByRole("button", { name: /Delete Material/ }));
        await userEvent.click(screen.getByRole("button", { name: /Confirm/ }));
        return view;
    };

    it("refuses a material in use with an error toast naming it and the object count", async () => {
        const onDeleteMaterial = jest.fn();

        await confirmDelete(["a", "b"], onDeleteMaterial);

        expect(mockToastError).toHaveBeenCalledWith("Material not deleted", {
            description: expect.stringContaining('"Brushed Steel" is used by 2 object(s)'),
        });
        expect(alertSpy).not.toHaveBeenCalled();
        expect(onDeleteMaterial).not.toHaveBeenCalled();
        expect(screen.getByRole("button", { name: /Delete Material/ })).toBeInTheDocument();
        expect(screen.getByRole("alert")).toHaveTextContent(
            'Material not deleted: "Brushed Steel" is used by 2 object(s).'
        );
    });

    it("clears the inline refusal when the delete is started again or another material is selected", async () => {
        const view = await confirmDelete(["a"], jest.fn());
        expect(screen.getByRole("alert")).toBeInTheDocument();

        await userEvent.click(screen.getByRole("button", { name: /Delete Material/ }));
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();

        await userEvent.click(screen.getByRole("button", { name: /Confirm/ }));
        expect(screen.getByRole("alert")).toBeInTheDocument();

        view.rerender(
            <Editor
                materialLibraryItem={{ ...item(["a"]), id: "mat-2", name: "Oak" }}
                onMaterialChange={jest.fn()}
                onResetMaterial={jest.fn()}
                onDuplicateMaterial={jest.fn()}
                onDeleteMaterial={jest.fn()}
                scene={null}
            />
        );
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("deletes a material no object uses without a toast", async () => {
        const onDeleteMaterial = jest.fn();

        await confirmDelete([], onDeleteMaterial);

        expect(onDeleteMaterial).toHaveBeenCalledWith("mat-1");
        expect(mockToastError).not.toHaveBeenCalled();
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
        expect(alertSpy).not.toHaveBeenCalled();
    });
});
