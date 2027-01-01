/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { RuntimeConfigContext } from "../../context/RuntimeConfigContext";
import { capabilityLabels } from "../../common/assetCapabilities";
import CapabilitiesCell from "./CapabilitiesCell";

const REGISTRY = [
    {
        id: "exampleCapability",
        kind: "optIn",
        label: "Example capability",
        description: "",
        available: true,
    },
    { id: "retiredCap", kind: "optIn", label: "Retired thing", description: "", available: false },
];

describe("the Capabilities results column shows labels (#3001)", () => {
    it("maps each id to the label the API reports, the raw id when it reports none", () => {
        expect(
            capabilityLabels(["exampleCapability", "unknownCap", "retiredCap"], REGISTRY as any)
        ).toEqual(["Example capability", "unknownCap", "Retired thing"]);
        expect(capabilityLabels("not a list", REGISTRY as any)).toEqual([]);
    });

    it("renders the label, not the stored id", () => {
        render(
            <RuntimeConfigContext.Provider value={{ assetCapabilities: REGISTRY }}>
                <CapabilitiesCell value={["exampleCapability"]} />
            </RuntimeConfigContext.Provider>
        );
        expect(screen.getByText("Example capability")).toBeTruthy();
        expect(screen.queryByText("exampleCapability")).toBeNull();
    });

    it("falls back to the id with no registry, and a dash with no capability", () => {
        const { container } = render(
            <RuntimeConfigContext.Provider value={{}}>
                <CapabilitiesCell value={["exampleCapability"]} />
                <CapabilitiesCell value={[]} />
            </RuntimeConfigContext.Provider>
        );
        expect(screen.getByText("exampleCapability")).toBeTruthy();
        expect(container.textContent).toContain("-");
    });
});
