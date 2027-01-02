/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Mermaid from "@theme-original/Mermaid";
import type MermaidType from "@theme/Mermaid";
import type { WrapperProps } from "@docusaurus/types";
import { useColorMode } from "@docusaurus/theme-common";

type Props = WrapperProps<typeof MermaidType>;

/**
 * Draws each Mermaid diagram anew when the color mode changes, which it does once as a page opens in
 * dark mode (the page is built in light mode). The theme's diagram keeps one element id and renders
 * again in place: Mermaid first removes the element that already has that id, the diagram on the
 * page, and when the new drawing is the same as the one before (a flowchart that was already drawn
 * dark), React leaves the container as it is, so it stays empty. A diagram mounted per color mode
 * gets a new id and its own container.
 */
export default function MermaidWrapper(props: Props): React.ReactElement {
    const { colorMode } = useColorMode();
    return <Mermaid key={colorMode} {...props} />;
}
