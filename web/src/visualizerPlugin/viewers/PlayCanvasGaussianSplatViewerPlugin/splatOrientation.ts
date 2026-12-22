/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * How the viewer orients a Gaussian splat.
 *
 * PLY, SOG and .splat files store their gaussians in "PLY space", where +Y points down. Splat tools
 * display that space rotated 180 degrees about Z (SuperSplat and the PlayCanvas viewer that
 * splat-transform writes rotate the splat entity, and splat-transform labels the space
 * `Transform.PLY`), so this viewer rotates its splat entity the same way.
 */

export type Vec3 = [number, number, number];

/** Euler angles (degrees) that display PLY-space data upright. */
export const PLY_SPACE_EULER_DEGREES: Vec3 = [0, 0, 180];
