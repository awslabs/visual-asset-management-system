/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import RenderSettings from "./RenderSettings";

const makeSplatEntity = () => {
    const scale = { x: 1, y: 1, z: 1 };
    return {
        enabled: true,
        gsplat: { instance: {} },
        setLocalPosition: jest.fn(),
        setLocalEulerAngles: jest.fn(),
        setLocalScale: jest.fn((x: number, y: number, z: number) =>
            Object.assign(scale, { x, y, z })
        ),
        getLocalScale: () => ({ ...scale }),
    };
};

describe("RenderSettings", () => {
    let originalPc: any;

    beforeEach(() => {
        originalPc = (window as any).pc;
        (window as any).pc = {};
    });

    afterEach(() => {
        (window as any).pc = originalPc;
    });

    it("resets the splat transform to the upright display", () => {
        const splatEntity = makeSplatEntity();
        render(
            <RenderSettings
                app={{ graphicsDevice: { maxPixelRatio: 1 } }}
                camera={{ camera: { fov: 75 } }}
                splatEntity={splatEntity}
            />
        );

        fireEvent.click(screen.getByText(/Reset Splat Transform/));

        expect(splatEntity.setLocalEulerAngles).toHaveBeenLastCalledWith(0, 0, 180);
        expect(splatEntity.setLocalPosition).toHaveBeenLastCalledWith(0, 0, 0);
        expect(splatEntity.setLocalScale).toHaveBeenLastCalledWith(1, 1, 1);
    });
});
