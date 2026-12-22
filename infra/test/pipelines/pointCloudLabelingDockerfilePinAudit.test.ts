/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The pin audit applied to the Point Cloud Labeling Dockerfile. The real file is untracked (the sync
 * writes it), so these tests use a trimmed fixture that keeps each pattern the upstream Dockerfile
 * carries: digest-pinned bases, a commit-verified git fetch, and a checksummed download.
 */

import {
    assertRecordedPinPosture,
    auditDockerfilePins,
    RECORDED_UNPINNED_SOURCES,
} from "../../lib/nestedStacks/pipelines/3dRecon/splatToolbox/constructs/dockerfilePinAudit";
import { RECORDED_UNPINNED_SOURCES_POINT_CLOUD_LABELING } from "../../lib/nestedStacks/pipelines/analysis/pointCloudLabeling/constructs/upstreamSourceSync";

const PINNED_DOCKERFILE = `
FROM public.ecr.aws/example/base:12.9.1@sha256:${"a".repeat(64)} AS build
RUN git init -q /tmp/Engine \\
    && git -C /tmp/Engine fetch -q --depth 1 https://github.com/example/Engine.git "\${ENGINE_COMMIT}" \\
    && git -C /tmp/Engine checkout -q FETCH_HEAD \\
    && test "$(git -C /tmp/Engine rev-parse HEAD)" = "\${ENGINE_COMMIT}"
RUN curl -fsSL -o /tmp/pkg.tar.gz "\${PKG_SDIST}" && echo "\${PKG_SHA256}  /tmp/pkg.tar.gz" | sha256sum -c -
`;

const CLONE_DOCKERFILE = `${PINNED_DOCKERFILE}
RUN git clone https://github.com/example/Floating.git /tmp/Floating
`;

const LABEL = "Point Cloud Labeling";

describe("Point Cloud Labeling Dockerfile pin audit", () => {
    test("the recorded set is empty", () => {
        expect(RECORDED_UNPINNED_SOURCES_POINT_CLOUD_LABELING).toEqual([]);
    });

    test("a Dockerfile with no unpinned source passes against the empty set", () => {
        expect(auditDockerfilePins(PINNED_DOCKERFILE)).toEqual([]);
        expect(() =>
            assertRecordedPinPosture(
                PINNED_DOCKERFILE,
                RECORDED_UNPINNED_SOURCES_POINT_CLOUD_LABELING,
                LABEL
            )
        ).not.toThrow();
    });

    test("[control] an unpinned clone is found and fails, naming the pipeline", () => {
        expect(auditDockerfilePins(CLONE_DOCKERFILE).length).toBeGreaterThan(0);
        expect(() =>
            assertRecordedPinPosture(
                CLONE_DOCKERFILE,
                RECORDED_UNPINNED_SOURCES_POINT_CLOUD_LABELING,
                LABEL
            )
        ).toThrow(/Point Cloud Labeling Dockerfile pin posture changed/);
    });

    test("a recorded source that is now pinned fails, in the other direction", () => {
        expect(() =>
            assertRecordedPinPosture(
                PINNED_DOCKERFILE,
                ["git-clone https://github.com/x/y.git"],
                LABEL
            )
        ).toThrow(/no longer unpinned/);
    });

    test("the Splat defaults are unchanged", () => {
        expect(RECORDED_UNPINNED_SOURCES.length).toBeGreaterThan(0);
        expect(() => assertRecordedPinPosture(PINNED_DOCKERFILE)).toThrow(
            /Splat Toolbox Dockerfile/
        );
    });
});
