/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import PipelineForm from "./PipelineForm";

jest.mock("../api/queries", () => ({
    useCreatePipeline: jest.fn(() => ({
        mutateAsync: jest.fn(),
    })),
    useUpdatePipeline: jest.fn(() => ({
        mutateAsync: jest.fn(),
    })),
}));

jest.mock("../../../services/appCache", () => ({
    appCache: {
        getItem: jest.fn(() => ({
            featuresEnabled: [],
        })),
    },
}));

const createWrapper = () => {
    const queryClient = new QueryClient({
        defaultOptions: {
            queries: { retry: false },
            mutations: { retry: false },
        },
    });
    const Wrapper = ({ children }: { children: React.ReactNode }) => (
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
    Wrapper.displayName = "TestQueryClientWrapper";
    return Wrapper;
};

describe("PipelineForm", () => {
    beforeEach(() => {
        jest.clearAllMocks();
    });

    it("renders create form with Lambda as default", () => {
        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        expect(screen.getByText("Create Pipeline")).toBeInTheDocument();
        expect(screen.getByLabelText(/Pipeline Name/)).toBeInTheDocument();
    });

    it("shows DeadlineCloud option when feature flag is enabled", async () => {
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({
            featuresEnabled: ["DEADLINECLOUD_PIPELINES"],
        });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        const select = screen.getByLabelText(/Execution Type/);
        expect(select).toBeInTheDocument();

        const options = Array.from((select as HTMLSelectElement).options).map((opt) => opt.value);
        expect(options).toContain("DeadlineCloud");
    });

    it("hides DeadlineCloud option when feature flag is absent", () => {
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({
            featuresEnabled: [],
        });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        const select = screen.getByLabelText(/Execution Type/);
        const options = Array.from((select as HTMLSelectElement).options).map((opt) => opt.value);
        expect(options).not.toContain("DeadlineCloud");
    });

    it("gates DeadlineCloud on its own feature flag alone, not on GOVCLOUD", () => {
        // The web layer deliberately does NOT re-check GOVCLOUD: getConfig() refuses to synthesize a
        // stack that enables Deadline Cloud in GovCloud or any non-'aws' partition, so the two flags
        // cannot legitimately co-exist. The flag's presence is therefore sufficient on its own.
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({
            featuresEnabled: ["DEADLINECLOUD_PIPELINES"],
        });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        const select = screen.getByLabelText(/Execution Type/);
        const options = Array.from((select as HTMLSelectElement).options).map((opt) => opt.value);
        expect(options).toContain("DeadlineCloud");
    });

    it("shows DeadlineCloud fields when selected and locks waitForCallback to Enabled", async () => {
        const user = userEvent.setup();
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({
            featuresEnabled: ["DEADLINECLOUD_PIPELINES"],
        });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        const select = screen.getByLabelText(/Execution Type/);
        await user.selectOptions(select, "DeadlineCloud");

        await waitFor(() => {
            expect(screen.getByLabelText(/Farm ID/)).toBeInTheDocument();
            expect(screen.getByLabelText(/Queue ID/)).toBeInTheDocument();
        });

        const waitForCallbackSelect = screen.getByLabelText(/Wait For Callback/);
        expect(waitForCallbackSelect).toHaveValue("Enabled");
        expect(waitForCallbackSelect).toBeDisabled();
    });

    it("shows Lambda resource ID field with disclosure text when Lambda is selected", () => {
        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        expect(screen.getByLabelText(/Lambda Resource ID/)).toBeInTheDocument();
        expect(screen.getByText(/Leave blank to auto-provision a new Lambda/)).toBeInTheDocument();
    });

    it("shows SQS queue URL field when SQS is selected", async () => {
        const user = userEvent.setup();

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        const select = screen.getByLabelText(/Execution Type/);
        await user.selectOptions(select, "SQS");

        await waitFor(() => {
            expect(screen.getByLabelText(/Queue URL/)).toBeInTheDocument();
        });
    });

    it("shows EventBridge fields when EventBridge is selected", async () => {
        const user = userEvent.setup();

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        const select = screen.getByLabelText(/Execution Type/);
        await user.selectOptions(select, "EventBridge");

        await waitFor(() => {
            expect(screen.getByLabelText(/Event Bus ARN/)).toBeInTheDocument();
            expect(screen.getByLabelText(/Source/)).toBeInTheDocument();
            expect(screen.getByLabelText(/Detail Type/)).toBeInTheDocument();
        });
    });

    it("shows DeadlineCloud option in edit mode even when flag is off, but makes form read-only", () => {
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({
            featuresEnabled: [],
        });

        const dcPipeline = {
            pipelineId: "dc1",
            pipelineName: "DC Pipeline",
            databaseId: "db1",
            executionConfig: {
                executionType: "DeadlineCloud" as const,
                waitForCallback: "Enabled" as const,
                deadlineCloud: {
                    farmId: "farm-123",
                    queueId: "queue-456",
                },
            },
            systemConfig: {
                inputFileArity: "one" as const,
                assetScope: {},
                metadataInputs: {},
                requireTemplate: false,
                allowCustomTemplateOverride: false,
                inputFileFilters: { allow: [], exclude: [] },
            },
        };

        render(
            <PipelineForm mode="edit" databaseId="db1" initial={dcPipeline} onDone={jest.fn()} />,
            {
                wrapper: createWrapper(),
            }
        );

        const select = screen.getByLabelText(/Execution Type/);
        const options = Array.from((select as HTMLSelectElement).options).map((opt) => opt.value);
        expect(options).toContain("DeadlineCloud");

        expect(select).toBeDisabled();

        expect(screen.getByText(/Read-only:/)).toBeInTheDocument();
        expect(screen.getByText(/DeadlineCloud feature is disabled/)).toBeInTheDocument();

        expect(screen.queryByText(/Update/i)).not.toBeInTheDocument();
    });

    it("allows editing a DeadlineCloud pipeline when flag is on", () => {
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({
            featuresEnabled: ["DEADLINECLOUD_PIPELINES"],
        });

        const dcPipeline = {
            pipelineId: "dc1",
            pipelineName: "DC Pipeline",
            databaseId: "db1",
            executionConfig: {
                executionType: "DeadlineCloud" as const,
                waitForCallback: "Enabled" as const,
                deadlineCloud: {
                    farmId: "farm-123",
                    queueId: "queue-456",
                },
            },
            systemConfig: {
                inputFileArity: "one" as const,
                assetScope: {},
                metadataInputs: {},
                requireTemplate: false,
                allowCustomTemplateOverride: false,
                inputFileFilters: { allow: [], exclude: [] },
            },
        };

        render(
            <PipelineForm mode="edit" databaseId="db1" initial={dcPipeline} onDone={jest.fn()} />,
            {
                wrapper: createWrapper(),
            }
        );

        const select = screen.getByLabelText(/Execution Type/);
        expect(select).not.toBeDisabled();

        expect(screen.queryByText(/Read-only:/)).not.toBeInTheDocument();

        expect(screen.getByText(/Update/)).toBeInTheDocument();
    });

    it("shows a non-blocking warning banner and holds navigation when a save returns warnings", async () => {
        const user = userEvent.setup();
        const warning =
            "pipeline 'New Pipe' requires a template and is part of auto-triggered workflow 'db1:wf1' (trigger 'fileUpload'), but that trigger has not chosen a default template for it.";
        const mutateAsync = jest
            .fn()
            .mockResolvedValue({ pipeline: { pipelineId: "p1" }, warnings: [warning] });
        const onDone = jest.fn();
        const { useCreatePipeline } = require("../api/queries");
        (useCreatePipeline as jest.Mock).mockReturnValue({ mutateAsync });

        render(<PipelineForm mode="create" databaseId="db1" onDone={onDone} />, {
            wrapper: createWrapper(),
        });

        await user.type(screen.getByLabelText(/Pipeline Name/), "New Pipe");
        // Both timeout inputs share the "1-604800" placeholder (Task Timeout, Task Heartbeat
        // Timeout).
        const timeouts = screen.getAllByPlaceholderText(/1-604800/);
        await user.type(timeouts[0], "3600");
        await user.type(timeouts[1], "60");
        // The submit button lives in the Dialog footer (associated via form=), which jsdom does not
        // fully honour — submit the form element directly.
        fireEvent.submit(document.getElementById("pipeline-form")!);

        // Warning banner shows; the form has NOT navigated away yet (save succeeded).
        await waitFor(() => {
            expect(screen.getByText(/Pipeline saved with warnings/)).toBeInTheDocument();
        });
        expect(screen.getByText(/requires a template/)).toBeInTheDocument();
        expect(onDone).not.toHaveBeenCalled();

        // Acknowledging closes the form.
        await user.click(screen.getByRole("button", { name: /Acknowledge/ }));
        expect(onDone).toHaveBeenCalled();
    });

    it("sends pipelineId as null in the create body when the user supplied none", async () => {
        const user = userEvent.setup();
        const mutateAsync = jest.fn().mockResolvedValue({ pipeline: { pipelineId: "gen" } });
        const { useCreatePipeline } = require("../api/queries");
        (useCreatePipeline as jest.Mock).mockReturnValue({ mutateAsync });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        await user.type(screen.getByLabelText(/Pipeline Name/), "New Pipe");
        const timeouts = screen.getAllByPlaceholderText(/1-604800/);
        await user.type(timeouts[0], "3600");
        await user.type(timeouts[1], "60");
        fireEvent.submit(document.getElementById("pipeline-form")!);

        await waitFor(() => expect(mutateAsync).toHaveBeenCalled());
        const body = mutateAsync.mock.calls[0][0];
        // The backend auto-generates an id for null, but rejects an empty string (min_length=1) —
        // sending "" makes every create fail with a 400.
        expect(body.pipelineId).toBeNull();
        expect(body.databaseId).toBe("db1");
        expect(body.pipelineName).toBe("New Pipe");
    });

    it("unchecks a metadata toggle on screen and in the create body together", async () => {
        const user = userEvent.setup();
        const mutateAsync = jest.fn().mockResolvedValue({ pipeline: { pipelineId: "gen" } });
        const { useCreatePipeline } = require("../api/queries");
        (useCreatePipeline as jest.Mock).mockReturnValue({ mutateAsync });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        await user.type(screen.getByLabelText(/Pipeline Name/), "New Pipe");
        const box = screen.getByRole("checkbox", { name: /^Database metadata/ });
        expect(box).toBeChecked();
        await user.click(box);
        // The toggle is controlled from the watched map, so the click must reach the screen as well
        // as the form value — a box that stays checked while the value flips saves false silently.
        expect(box).not.toBeChecked();
        expect(screen.getByRole("checkbox", { name: /^Asset metadata/ })).toBeChecked();
        fireEvent.submit(document.getElementById("pipeline-form")!);

        await waitFor(() => expect(mutateAsync).toHaveBeenCalled());
        const metadataInputs = mutateAsync.mock.calls[0][0].systemConfig.metadataInputs;
        expect(metadataInputs.databaseMetadata).toBe(false);
        // Untouched keys stay omitted (read as ON) rather than being declared by the click.
        expect(metadataInputs.assetMetadata).toBeUndefined();
    });

    it("submits with both timeout fields left blank", async () => {
        const user = userEvent.setup();
        const mutateAsync = jest.fn().mockResolvedValue({ pipeline: { pipelineId: "p1" } });
        const { useCreatePipeline } = require("../api/queries");
        (useCreatePipeline as jest.Mock).mockReturnValue({ mutateAsync });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        await user.type(screen.getByLabelText(/Pipeline Name/), "New Pipe");
        fireEvent.submit(document.getElementById("pipeline-form")!);

        await waitFor(() => expect(mutateAsync).toHaveBeenCalled());
        expect(screen.queryByText(/Must be an integer between/)).not.toBeInTheDocument();
    });

    it("submits a DeadlineCloud pipeline with the optional numeric fields left blank", async () => {
        const user = userEvent.setup();
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({ featuresEnabled: ["DEADLINECLOUD_PIPELINES"] });
        const mutateAsync = jest.fn().mockResolvedValue({ pipeline: { pipelineId: "p1" } });
        const { useCreatePipeline } = require("../api/queries");
        (useCreatePipeline as jest.Mock).mockReturnValue({ mutateAsync });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        await user.type(screen.getByLabelText(/Pipeline Name/), "New Pipe");
        await user.selectOptions(screen.getByLabelText(/Execution Type/), "DeadlineCloud");
        await user.type(screen.getByLabelText(/Farm ID/), "farm-1");
        await user.type(screen.getByLabelText(/Queue ID/), "queue-1");
        await user.type(screen.getByLabelText(/Job Template/), "specificationVersion: x");
        fireEvent.submit(document.getElementById("pipeline-form")!);

        await waitFor(() => expect(mutateAsync).toHaveBeenCalled());
        const dc = mutateAsync.mock.calls[0][0].executionConfig.deadlineCloud;
        expect(dc.priority).toBeUndefined();
        expect(dc.maxRetriesPerTask).toBeUndefined();
        expect(dc.maxFailedTasksCount).toBeUndefined();
    });

    it("does not submit again after a save that returned warnings", async () => {
        const user = userEvent.setup();
        const mutateAsync = jest
            .fn()
            .mockResolvedValue({ pipeline: { pipelineId: "p1" }, warnings: ["heads up"] });
        const { useCreatePipeline } = require("../api/queries");
        (useCreatePipeline as jest.Mock).mockReturnValue({ mutateAsync });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        await user.type(screen.getByLabelText(/Pipeline Name/), "New Pipe");
        fireEvent.submit(document.getElementById("pipeline-form")!);

        await waitFor(() => {
            expect(screen.getByText(/Pipeline saved with warnings/)).toBeInTheDocument();
        });
        // The entity already exists — the footer submit is withdrawn and a further submit is a no-op.
        expect(screen.queryByRole("button", { name: /^Create$/ })).not.toBeInTheDocument();
        fireEvent.submit(document.getElementById("pipeline-form")!);
        await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    });

    it("re-seeds every field when the edited pipeline changes without a remount", async () => {
        const mutateAsync = jest.fn().mockResolvedValue({ pipeline: { pipelineId: "b" } });
        const { useUpdatePipeline } = require("../api/queries");
        (useUpdatePipeline as jest.Mock).mockReturnValue({ mutateAsync });

        const pipelineA = {
            pipelineId: "aaa",
            pipelineName: "Alpha",
            databaseId: "db1",
            category: "catA",
            executionConfig: {
                executionType: "Lambda" as const,
                waitForCallback: "Disabled" as const,
            },
            systemConfig: { inputFileFilters: { allow: [".a"], exclude: [] } },
        };
        const pipelineB = {
            pipelineId: "bbb",
            pipelineName: "Beta",
            databaseId: "db1",
            category: "catB",
            executionConfig: {
                executionType: "Lambda" as const,
                waitForCallback: "Disabled" as const,
            },
            systemConfig: { inputFileFilters: { allow: [".b"], exclude: [] } },
        };

        const Wrapper = createWrapper();
        const { rerender } = render(
            <Wrapper>
                <PipelineForm mode="edit" databaseId="db1" initial={pipelineA} onDone={jest.fn()} />
            </Wrapper>
        );
        expect(screen.getByLabelText(/Pipeline Name/)).toHaveValue("Alpha");

        rerender(
            <Wrapper>
                <PipelineForm mode="edit" databaseId="db1" initial={pipelineB} onDone={jest.fn()} />
            </Wrapper>
        );

        await waitFor(() => {
            expect(screen.getByLabelText(/Pipeline Name/)).toHaveValue("Beta");
        });
        fireEvent.submit(document.getElementById("pipeline-form")!);

        await waitFor(() => expect(mutateAsync).toHaveBeenCalled());
        const call = mutateAsync.mock.calls[0][0];
        expect(call.pipelineId).toBe("bbb");
        expect(call.body.pipelineName).toBe("Beta");
        expect(call.body.category).toBe("catB");
        expect(call.body.systemConfig.inputFileFilters.allow).toEqual([".b"]);
    });

    it("starts on the first step when the page moves from editing a pipeline to creating one", async () => {
        const user = userEvent.setup();
        const pipeline = {
            pipelineId: "aaa",
            pipelineName: "Alpha",
            databaseId: "db1",
            executionConfig: {
                executionType: "Lambda" as const,
                waitForCallback: "Disabled" as const,
            },
        };
        const Wrapper = createWrapper();
        const { rerender } = render(
            <Wrapper>
                <MemoryRouter>
                    <PipelineForm
                        mode="edit"
                        variant="page"
                        databaseId="db1"
                        initial={pipeline}
                        onDone={jest.fn()}
                    />
                </MemoryRouter>
            </Wrapper>
        );
        // Move to the last step (its Save button is shown only there).
        await user.click(screen.getByRole("button", { name: "Next" }));
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(screen.queryByLabelText(/Pipeline Name/)).not.toBeInTheDocument();

        rerender(
            <Wrapper>
                <MemoryRouter>
                    <PipelineForm
                        mode="create"
                        variant="page"
                        databaseId="db1"
                        onDone={jest.fn()}
                    />
                </MemoryRouter>
            </Wrapper>
        );

        await waitFor(() => expect(screen.getByLabelText(/Pipeline Name/)).toBeInTheDocument());
        expect(screen.getByLabelText(/Pipeline Name/)).toHaveValue("");
    });

    it("closes immediately (no warning banner) when a save returns no warnings", async () => {
        const user = userEvent.setup();
        const mutateAsync = jest
            .fn()
            .mockResolvedValue({ pipeline: { pipelineId: "p1" }, warnings: [] });
        const onDone = jest.fn();
        const { useCreatePipeline } = require("../api/queries");
        (useCreatePipeline as jest.Mock).mockReturnValue({ mutateAsync });

        render(<PipelineForm mode="create" databaseId="db1" onDone={onDone} />, {
            wrapper: createWrapper(),
        });

        await user.type(screen.getByLabelText(/Pipeline Name/), "New Pipe");
        const timeouts = screen.getAllByPlaceholderText(/1-604800/);
        await user.type(timeouts[0], "3600");
        await user.type(timeouts[1], "60");
        fireEvent.submit(document.getElementById("pipeline-form")!);

        await waitFor(() => expect(onDone).toHaveBeenCalled());
        expect(screen.queryByText(/saved with warnings/)).not.toBeInTheDocument();
    });
});

/**
 * A pipeline's assetScope is a PARTIAL declaration by design: the execute-time check evaluates only
 * the keys a scope declares and defers the rest to the workflow gate, so an omitted key and an
 * explicit `false` mean different things. Registration bundles ship partial maps
 * (`{"wholeAsset": true}`), so a save that resolves all four turns an unrelated edit into three new
 * pipeline-level denials and breaks every multi-asset workflow using it.
 */
describe("PipelineForm assetScope fidelity", () => {
    const basePipeline = (assetScope: Record<string, any>) => ({
        // At least three characters: pipelineSchema enforces ^[-_a-zA-Z0-9]{3,63}$, so a shorter id
        // fails validation and onSubmit returns before the mutation — a fixture that never saves,
        // which reads as a broken assertion rather than an invalid id.
        pipelineId: "stored-pipe",
        pipelineName: "Existing Pipe",
        databaseId: "db1",
        executionConfig: { executionType: "Lambda" as const, waitForCallback: "Disabled" as const },
        systemConfig: {
            inputFileArity: "one" as const,
            assetScope,
            metadataInputs: {},
            requireTemplate: false,
            allowCustomTemplateOverride: false,
            inputFileFilters: { allow: [], exclude: [] },
        },
    });

    /** Renders the edit form and returns the update mutation the save goes through. */
    const renderEdit = (assetScope: Record<string, any>) => {
        const { useUpdatePipeline } = require("../api/queries");
        const mutateAsync = jest.fn().mockResolvedValue({});
        useUpdatePipeline.mockReturnValue({ mutateAsync });
        render(
            <PipelineForm
                mode="edit"
                databaseId="db1"
                initial={basePipeline(assetScope) as any}
                onDone={jest.fn()}
            />,
            { wrapper: createWrapper() }
        );
        return mutateAsync;
    };

    /**
     * Submit, and if the form refused the save say WHY.
     *
     * onSubmit returns silently when validatePipeline rejects, so a fixture with one invalid field
     * fails as a bare "expect(mutateAsync).toHaveBeenCalled() -> 0 calls" that reads like a broken
     * assertion. Surfacing the rendered message names the offending field instead.
     */
    const save = async (mutateAsync: jest.Mock) => {
        fireEvent.submit(document.getElementById("pipeline-form")!);
        await waitFor(
            () => {
                const refusal = screen.queryByText(
                    /must match pattern|is required|cannot exceed|Must be an integer between/
                );
                if (refusal) {
                    throw new Error(`the form refused the save: ${refusal.textContent}`);
                }
                expect(mutateAsync).toHaveBeenCalled();
            },
            { timeout: 2000 }
        );
    };

    const savedAssetScope = (mutateAsync: jest.Mock) =>
        mutateAsync.mock.calls[0][0].body.systemConfig.assetScope;

    beforeEach(() => {
        jest.clearAllMocks();
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({ featuresEnabled: [] });
    });

    it("leaves an undeclared rule undeclared when nothing about it was changed", async () => {
        // The `wholeAsset` shorthand is what the CDK registration bundles emit.
        const mutateAsync = renderEdit({ wholeAsset: true });

        await save(mutateAsync);

        const scope = savedAssetScope(mutateAsync);
        // The shorthand is folded to the canonical key, which IS declared...
        expect(scope.wholeAssetAllowed).toBe(true);
        // ...and nothing else is invented. An explicit false here denies at the pipeline.
        expect(scope).not.toHaveProperty("crossAssetAllowed");
        expect(scope).not.toHaveProperty("singleAssetOnly");
        expect(scope).not.toHaveProperty("folderAllowed");
    });

    it("still writes every rule a stored scope already declared", async () => {
        // Control: only UNDECLARED keys are withheld, so a fully declared scope round-trips whole.
        const mutateAsync = renderEdit({
            crossAssetAllowed: true,
            singleAssetOnly: false,
            wholeAssetAllowed: false,
            folderAllowed: true,
        });

        await save(mutateAsync);

        expect(savedAssetScope(mutateAsync)).toEqual({
            crossAssetAllowed: true,
            singleAssetOnly: false,
            wholeAssetAllowed: false,
            folderAllowed: true,
        });
    });

    it("declares a rule once the admin changes it", async () => {
        const user = userEvent.setup();
        const mutateAsync = renderEdit({ wholeAsset: true });

        await user.selectOptions(screen.getByLabelText("Asset span"), "multiple");
        await save(mutateAsync);

        const scope = savedAssetScope(mutateAsync);
        expect(scope.crossAssetAllowed).toBe(true);
        expect(scope.singleAssetOnly).toBe(false);
        // Untouched, so still undeclared.
        expect(scope).not.toHaveProperty("folderAllowed");
    });

    it("resolves all four rules for a pipeline being created", async () => {
        // A create declares every rule: the author is choosing them from nothing, and there is no
        // prior record whose silence could be narrowed.
        const { useCreatePipeline } = require("../api/queries");
        const mutateAsync = jest.fn().mockResolvedValue({});
        useCreatePipeline.mockReturnValue({ mutateAsync });

        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });
        await userEvent.type(screen.getByLabelText(/Pipeline Name/), "New Pipe");
        await save(mutateAsync);

        expect(mutateAsync.mock.calls[0][0].systemConfig.assetScope).toEqual({
            crossAssetAllowed: false,
            singleAssetOnly: true,
            wholeAssetAllowed: false,
            folderAllowed: false,
        });
    });

    it("names the rules the pipeline does not declare", () => {
        // The three controls have no third state, so they show the effective default. Which rules are
        // actually undeclared has to be said, or the screen reads as a set of rules the record holds.
        renderEdit({ wholeAsset: true });

        const note = screen.getByText(/Not declared on this pipeline/);
        expect(note).toHaveTextContent("cross-asset input");
        expect(note).toHaveTextContent("single-asset-only");
        expect(note).toHaveTextContent("folder selection");
        expect(note).not.toHaveTextContent("whole-asset selection");
    });

    it("says nothing when every rule is declared", () => {
        // Control: the note must not appear for a fully declared scope, or it says nothing at all.
        renderEdit({
            crossAssetAllowed: true,
            singleAssetOnly: false,
            wholeAssetAllowed: true,
            folderAllowed: true,
        });

        expect(screen.queryByText(/Not declared on this pipeline/)).not.toBeInTheDocument();
    });
});

/**
 * Four controls on the admin form carried no programmatic label: the visible text sat in a plain div,
 * or in a label with no htmlFor against an input with no id, so the name was never announced and
 * clicking the text did not focus the field.
 */
describe("PipelineForm control labels", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({ featuresEnabled: [] });
    });

    it("labels the input-file-count select, both timeouts and the preview suffix", () => {
        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        expect(screen.getByLabelText("Input file count").tagName.toLowerCase()).toBe("select");
        expect(screen.getByLabelText("Task Timeout (seconds)").tagName.toLowerCase()).toBe("input");
        expect(
            screen.getByLabelText("Task Heartbeat Timeout (seconds)").tagName.toLowerCase()
        ).toBe("input");
        expect(screen.getByLabelText("Aux Preview Pipeline Suffix").tagName.toLowerCase()).toBe(
            "input"
        );
    });

    it("resolves each label to a DISTINCT control", () => {
        // Control: the two timeouts share a placeholder, so a label resolving to the same node for
        // both would satisfy the assertions above while naming only one field.
        render(<PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />, {
            wrapper: createWrapper(),
        });

        expect(screen.getByLabelText("Task Timeout (seconds)")).not.toBe(
            screen.getByLabelText("Task Heartbeat Timeout (seconds)")
        );
    });
});
