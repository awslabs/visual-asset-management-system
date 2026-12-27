/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { AssetCapabilityBadges } from "./AssetCapabilityBadges";
import { SecureConfigAssetCapability } from "../../common/assetCapabilities";

const entry = (id: string, available = true): SecureConfigAssetCapability => ({
    id,
    kind: "optIn",
    label: `Label ${id}`,
    description: `About ${id}`,
    filesConsidered: [],
    produces: [],
    removalEffect: "",
    available,
});
const registry = [entry("a"), entry("b"), entry("c"), entry("d"), entry("gone", false)];

describe("AssetCapabilityBadges", () => {
    it("renders nothing for no capabilities", () => {
        const { container } = render(<AssetCapabilityBadges registry={registry} selected={[]} />);
        expect(container).toBeEmptyDOMElement();
    });

    it("shows one badge per capability up to three, with no +N", () => {
        render(<AssetCapabilityBadges registry={registry} selected={["a", "b", "c"]} />);
        for (const id of ["a", "b", "c"]) {
            expect(screen.getByTestId(`capability-readonly-${id}`)).toHaveTextContent(
                `Label ${id}`
            );
        }
        expect(screen.queryByTestId("capability-badges-more")).toBeNull();
    });

    it("folds the rest into a +N button whose popover lists every capability with its description", () => {
        render(<AssetCapabilityBadges registry={registry} selected={["a", "b", "c", "d"]} />);
        expect(screen.getByTestId("capability-readonly-a")).toBeInTheDocument();
        expect(screen.getByTestId("capability-readonly-b")).toBeInTheDocument();
        expect(screen.queryByTestId("capability-readonly-c")).toBeNull();
        const more = screen.getByRole("button", { name: "Show all 4 capabilities" });
        expect(more).toHaveTextContent("+2");
        fireEvent.click(more);
        expect(screen.getByTestId("capability-readonly-c-detail")).toHaveTextContent("About c");
        expect(screen.getByTestId("capability-readonly-d-detail")).toHaveTextContent("Label d");
    });

    it("marks an unavailable capability and shows an unregistered id as text", () => {
        render(<AssetCapabilityBadges registry={registry} selected={["gone", "mystery"]} />);
        expect(screen.getByTestId("capability-readonly-gone")).toHaveTextContent(
            "Label gone (unavailable)"
        );
        expect(screen.getByTestId("capability-readonly-mystery")).toHaveTextContent(
            "mystery (unavailable)"
        );
    });

    it("names each badge as a capability for assistive technology", () => {
        render(<AssetCapabilityBadges registry={registry} selected={["a"]} />);
        const badge = screen.getByTestId("capability-readonly-a");
        // The name is real text, so every screen reader reads it; no aria-label on a role-less span.
        expect(badge).toHaveTextContent("Capability: Label a");
        expect(badge.querySelector("[aria-label]")).toBeNull();
        expect(screen.getByText("Capability:", { exact: false })).toHaveStyle({
            position: "absolute",
        });
    });
});
