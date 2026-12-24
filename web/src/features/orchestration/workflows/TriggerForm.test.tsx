/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import TriggerForm from "./TriggerForm";
import { emptyDraft } from "./triggerDraft";

jest.mock("../api/queries", () => ({
    useTemplates: jest.fn(() => ({
        data: [{ templateId: "t1", templateName: "Template One" }],
        isLoading: false,
    })),
}));

const pipelineRefs = [{ pipelineId: "p1", pipelineDatabaseId: "db1" }];

const renderForm = (over: Partial<React.ComponentProps<typeof TriggerForm>> = {}) => {
    const props = {
        draft: emptyDraft("fileUpload"),
        onChange: jest.fn(),
        onSave: jest.fn(),
        onCancel: jest.fn(),
        isSaving: false,
        saveError: null,
        pipelineRefs,
        existingKeys: [] as string[],
        ...over,
    };
    render(<TriggerForm {...props} />);
    return props;
};

describe("TriggerForm", () => {
    it("shows a wildcard for uploads inside a folder", () => {
        renderForm();
        expect(screen.getByLabelText("Add trigger allow filter")).toHaveAttribute(
            "placeholder",
            expect.stringContaining("/models/*")
        );
    });

    it("reports every edit through onChange without mutating the draft it was given", () => {
        const { onChange, draft } = renderForm();

        fireEvent.change(screen.getByLabelText("Trigger name"), { target: { value: "nightly" } });

        expect(onChange).toHaveBeenCalledWith({ ...draft, triggerId: "nightly" });
        expect(draft.triggerId).toBe("");
    });

    it("selects a default template by name and stores its id under the pipeline composite", async () => {
        const { onChange, draft } = renderForm();

        await userEvent.selectOptions(screen.getByRole("combobox"), "t1");

        expect(onChange).toHaveBeenCalledWith({ ...draft, defaultTemplateIds: { "db1:p1": "t1" } });
    });

    it("refuses a taken key: message shown, Save disabled, onSave not called", async () => {
        const { onSave } = renderForm({
            draft: { ...emptyDraft("fileUpload"), triggerId: "nightly" },
            existingKeys: ["fileUpload#nightly"],
        });

        expect(screen.getByText(/already has a trigger with that name/i)).toBeInTheDocument();
        expect(screen.getByRole("button", { name: /^save$/i })).toBeDisabled();
        await userEvent.click(screen.getByRole("button", { name: /^save$/i }));
        expect(onSave).not.toHaveBeenCalled();
    });

    it("rejects a malformed name and shows the server's message inline", () => {
        renderForm({
            draft: { ...emptyDraft("fileUpload"), triggerId: "a b" },
            saveError: "Another trigger of this type already uses the same default templates",
        });

        expect(screen.getByText(/letters, numbers, hyphens and underscores/i)).toBeInTheDocument();
        expect(screen.getByRole("button", { name: /^save$/i })).toBeDisabled();
        expect(screen.getByText(/already uses the same default templates/)).toBeInTheDocument();
    });

    it("locks the name while editing, because it addresses the row", () => {
        renderForm({
            draft: {
                ...emptyDraft("fileUpload"),
                triggerId: "nightly",
                editingKey: "fileUpload#nightly",
            },
        });

        expect(screen.getByLabelText("Trigger name")).toBeDisabled();
        expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
            /^Edit file upload trigger$/
        );
    });
});

describe("TriggerForm stored default template the pipeline no longer has", () => {
    it("shows it as a visible 'Missing template' option instead of None", () => {
        renderForm({
            draft: { ...emptyDraft("fileUpload"), defaultTemplateIds: { "db1:p1": "gone-1" } },
        });

        const select = screen.getByRole("combobox") as HTMLSelectElement;
        expect(select.value).toBe("gone-1");
        expect(screen.getByRole("option", { name: "Missing template gone-1" })).toBeInTheDocument();
    });

    it("adds no such option when the stored template exists", () => {
        renderForm({
            draft: { ...emptyDraft("fileUpload"), defaultTemplateIds: { "db1:p1": "t1" } },
        });

        expect(screen.queryByText(/Missing template/)).not.toBeInTheDocument();
    });
});

describe("TriggerForm excluded asset capabilities", () => {
    it("adds an id to the draft's list", async () => {
        const { onChange, draft } = renderForm();

        const input = screen.getByLabelText("Add excluded asset capability");
        await userEvent.type(input, "testCapA{Enter}");

        expect(onChange).toHaveBeenCalledWith({ ...draft, excludeAssetCapabilities: ["testCapA"] });
    });

    it("shows a malformed id's problem beside the field", () => {
        renderForm({
            draft: { ...emptyDraft("fileUpload"), excludeAssetCapabilities: ["Bad-id"] },
        });

        expect(screen.getByText(/starts with a lower-case letter/)).toBeInTheDocument();
    });

    it("shows no problem for valid ids", () => {
        renderForm({
            draft: { ...emptyDraft("fileUpload"), excludeAssetCapabilities: ["testCapA"] },
        });

        expect(screen.queryByText(/lower-case letter/)).not.toBeInTheDocument();
    });

    it("renders the capability exclusion list read-only on a locked (system) trigger", () => {
        renderForm({
            locked: true,
            draft: { ...emptyDraft("fileUpload"), excludeAssetCapabilities: ["exampleCapability"] },
        });
        expect(screen.getByText("exampleCapability")).toBeInTheDocument();
        expect(screen.queryByLabelText("Remove exampleCapability")).not.toBeInTheDocument();
        expect(screen.getByLabelText("Add excluded asset capability")).toBeDisabled();
        screen.getAllByText("Add").forEach((b) => expect(b).toBeDisabled());
    });
});

describe("TriggerForm for an upload session trigger", () => {
    const sessionDraft = () => emptyDraft("uploadSession");

    it("shows the session fields only for that type", () => {
        renderForm({ draft: emptyDraft("fileUpload") });
        expect(screen.queryByLabelText("Session outcome")).not.toBeInTheDocument();
    });

    it("offers the session outcome, file match, name pattern and four limits", () => {
        renderForm({ draft: sessionDraft() });
        expect(
            screen.getByRole("heading", { name: /add upload session trigger/i })
        ).toBeInTheDocument();
        expect(screen.getByLabelText("Session outcome")).toHaveValue("any");
        expect(screen.getByLabelText("File match")).toHaveValue("any");
        for (const label of [
            /name pattern/i,
            "Minimum files",
            "Maximum files",
            "Minimum total size",
            "Maximum total size",
        ]) {
            expect(screen.getByLabelText(label)).toBeInTheDocument();
        }
    });

    it("reports each choice and typed value through onChange", async () => {
        const { onChange, draft } = renderForm({ draft: sessionDraft() });
        await userEvent.selectOptions(
            screen.getByLabelText("Session outcome"),
            "completedWithSkips"
        );
        expect(onChange).toHaveBeenLastCalledWith({ ...draft, outcome: "completedWithSkips" });
        await userEvent.selectOptions(screen.getByLabelText("File match"), "all");
        expect(onChange).toHaveBeenLastCalledWith({ ...draft, fileMatchMode: "all" });
        fireEvent.change(screen.getByLabelText("Minimum files"), { target: { value: "2" } });
        expect(onChange).toHaveBeenLastCalledWith({ ...draft, minFiles: "2" });
        fireEvent.change(screen.getByLabelText(/name pattern/i), { target: { value: "Chair*" } });
        expect(onChange).toHaveBeenLastCalledWith({ ...draft, assetNamePattern: "Chair*" });
    });

    it("says why a value is refused and disables Save", () => {
        renderForm({
            draft: { ...sessionDraft(), minFiles: "5", maxFiles: "2", assetNamePattern: "a/b" },
        });
        expect(screen.getByText(/must not be below the minimum/i)).toBeInTheDocument();
        expect(screen.getByText(/wildcards/i)).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    });

    it("ties each field error to its field with aria-describedby", () => {
        renderForm({
            draft: {
                ...sessionDraft(),
                minFiles: "5",
                maxFiles: "2",
                assetNamePattern: "a/b",
                triggerId: "a!",
            },
        });
        const described = (field: HTMLElement) => {
            const id = field.getAttribute("aria-describedby") || "";
            expect(id).not.toBe("");
            return id
                .split(" ")
                .map((part) => document.getElementById(part)?.textContent)
                .join(" ");
        };
        expect(described(screen.getByLabelText("Maximum files"))).toMatch(/not be below/i);
        expect(described(screen.getByLabelText(/name pattern/i))).toMatch(/wildcards/i);
        expect(described(screen.getByLabelText("Trigger name"))).toMatch(/hyphens/i);
        expect(screen.getByLabelText("Maximum files")).toHaveAttribute("aria-invalid", "true");
        // Both sides of a minimum above the maximum are marked, each with its own message.
        expect(described(screen.getByLabelText("Minimum files"))).toMatch(/not be above/i);
        expect(screen.getByLabelText("Minimum files")).toHaveAttribute("aria-invalid", "true");
        // A field with no problem points at nothing.
        expect(screen.getByLabelText("Minimum total size")).not.toHaveAttribute("aria-describedby");
    });

    it("describes a capability list problem on its input", () => {
        renderForm({ draft: { ...emptyDraft("fileUpload"), excludeAssetCapabilities: ["A"] } });
        const input = screen.getByLabelText("Add excluded asset capability");
        const target = document.getElementById(input.getAttribute("aria-describedby") || "");
        expect(target?.textContent).toMatch(/lower-case letter/i);
    });

    it("takes a size as a number and a unit and says the bytes it stores", async () => {
        const { onChange, draft } = renderForm({
            draft: { ...sessionDraft(), maxTotalBytes: "1.5", maxTotalUnit: "GB" },
        });
        expect(screen.getByLabelText("Maximum total size")).toHaveValue("1.5");
        expect(screen.getByLabelText("Maximum total size unit")).toHaveValue("GB");
        const hint = screen.getByText(/= 1,610,612,736 bytes/);
        expect(screen.getByLabelText("Maximum total size")).toHaveAttribute(
            "aria-describedby",
            hint.id
        );
        await userEvent.selectOptions(screen.getByLabelText("Minimum total size unit"), "TB");
        expect(onChange).toHaveBeenLastCalledWith({ ...draft, minTotalUnit: "TB" });
        expect(
            Array.from(
                (screen.getByLabelText("Minimum total size unit") as HTMLSelectElement).options
            ).map((o) => o.value)
        ).toEqual(["B", "KB", "MB", "GB", "TB"]);
    });

    it("warns when an enabled file upload trigger would run the same files twice", () => {
        renderForm({
            draft: sessionDraft(),
            siblingTriggers: [{ triggerType: "fileUpload", enabled: true }],
        });
        expect(screen.getByText(/runs on the same files twice/i)).toBeInTheDocument();
        expect(screen.getByText(/also has an enabled file upload trigger/i)).toBeInTheDocument();
    });

    it("shows no warning without such a trigger", () => {
        renderForm({ draft: sessionDraft(), siblingTriggers: [] });
        expect(screen.queryByText(/same files twice/i)).not.toBeInTheDocument();
    });
});
