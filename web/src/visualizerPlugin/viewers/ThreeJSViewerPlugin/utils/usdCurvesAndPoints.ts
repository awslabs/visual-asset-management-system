/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Draws USD `BasisCurves` and `Points` prims in the Three.js viewer (#2904).
 *
 * three.js's USDComposer (three 0.187) builds `Mesh` and the geometric primitives only. A
 * `BasisCurves` or `Points` prim falls through to its "transform node" branch: it becomes an empty
 * `Object3D` with the prim's name and transform, and its `points` are never read. A scene holding
 * only such prims (a 2D drawing converted with curve output, a point-only file) therefore opened to
 * "found nothing to display".
 *
 * The composer calls `applyTransform(obj, fields, attrs)` for that empty node with the prim's spec
 * fields (`fields.typeName`) and its resolved attributes, variants and connections included, and it
 * does so for the root layer and for every referenced layer it composes. `installUsdCurvesAndPoints`
 * wraps that method: after the transform is applied, a curves or points prim gets one child, a
 * `LineSegments` or a `Points`, built from those attributes. Nothing else the composer does changes.
 *
 * What is drawn:
 *   - `BasisCurves` of `type = "linear"` as their polylines, closed when `wrap = "periodic"`.
 *   - `BasisCurves` of `type = "cubic"` (the USD default) evaluated with their `basis` (`bezier`, the
 *     default, `bspline` or `catmullRom`) and `wrap` (`nonperiodic`, `periodic` or `pinned`), per the
 *     UsdGeomBasisCurves segment rules. A basis this viewer does not evaluate is drawn as its
 *     control polygon.
 *   - `Points` as points scaled with their `widths` (several widths are averaged into one size for
 *     the prim), or at a fixed two pixels when there are no widths. three.js attenuates the size
 *     with distance (`size * (viewport height / 2) / distance`), so a width is the drawn diameter in
 *     scene units only for a 90 degree field of view.
 *   - `primvars:displayColor` with one colour as the colour of the whole prim, and with one colour
 *     per point as vertex colours (interpolated along a cubic curve with the same basis). Any other
 *     count leaves the default grey.
 *
 * Curve widths are not drawn: WebGL draws lines one pixel wide.
 *
 * A prim this module cannot draw (an attribute shape it does not expect, an allocation that fails
 * for a very large prim) is logged once and left as the composer built it, so it never fails the
 * rest of the load.
 */

/** Samples drawn per cubic segment when the prim is small enough. */
export const SAMPLES_PER_CUBIC_SEGMENT = 16;

/** Upper bound on the vertices one cubic curves prim is sampled into; a prim with more segments
 *  gets fewer samples per segment (at least one, which draws its segment end points). */
export const MAX_SAMPLED_CURVE_VERTICES = 2_000_000;

/** Linear grey for a prim with no usable `primvars:displayColor`. */
const DEFAULT_COLOR = 0.5;

/** Point size, in pixels, for a `Points` prim with no `widths`. */
const DEFAULT_POINT_SIZE_PIXELS = 2;

const PATCHED = Symbol.for("vams.usdCurvesAndPoints");

let warnedNotInstalled = false;
let warnedBuildFailed = false;

/** Line segments as pairs of vertices: `positions` holds 6 numbers a segment, `colors` (when the
 *  prim has per-point colours) the same layout. */
export interface CurveSegments {
    positions: number[];
    colors?: number[];
}

type Weights = (t: number) => [number, number, number, number];

/** The cubic bases of UsdGeomBasisCurves, as the weights of a segment's four control points. */
const CUBIC_BASES: Record<string, { weights: Weights; vstep: number }> = {
    bezier: {
        vstep: 3,
        weights: (t) => {
            const s = 1 - t;
            return [s * s * s, 3 * t * s * s, 3 * t * t * s, t * t * t];
        },
    },
    bspline: {
        vstep: 1,
        weights: (t) => {
            const t2 = t * t;
            const t3 = t2 * t;
            const s = 1 - t;
            return [
                (s * s * s) / 6,
                (3 * t3 - 6 * t2 + 4) / 6,
                (-3 * t3 + 3 * t2 + 3 * t + 1) / 6,
                t3 / 6,
            ];
        },
    },
    catmullRom: {
        vstep: 1,
        weights: (t) => {
            const t2 = t * t;
            const t3 = t2 * t;
            return [
                0.5 * (-t3 + 2 * t2 - t),
                0.5 * (3 * t3 - 5 * t2 + 2),
                0.5 * (-3 * t3 + 4 * t2 + t),
                0.5 * (t3 - t2),
            ];
        },
    },
};

/** Numbers from an attribute value: a plain array or a typed array, otherwise none. */
function numbers(value: any): ArrayLike<number> | undefined {
    if (Array.isArray(value) || ArrayBuffer.isView(value)) {
        return value as unknown as ArrayLike<number>;
    }
    return undefined;
}

function token(value: any, fallback: string): string {
    return typeof value === "string" && value.length > 0 ? value : fallback;
}

/**
 * The per-point colours of a prim with `pointCount` points: its `primvars:displayColor` when it has
 * one colour per point, otherwise undefined.
 */
function vertexColors(
    attrs: Record<string, any>,
    pointCount: number
): ArrayLike<number> | undefined {
    const colors = numbers(attrs["primvars:displayColor"]);
    return colors && pointCount > 1 && colors.length === pointCount * 3 ? colors : undefined;
}

/** The one colour of a prim whose `primvars:displayColor` holds a single colour. */
export function constantColor(attrs: Record<string, any>): [number, number, number] | undefined {
    const colors = numbers(attrs["primvars:displayColor"]);
    if (colors && colors.length === 3) {
        return [colors[0], colors[1], colors[2]];
    }
    return undefined;
}

/**
 * The curves of a `BasisCurves` prim's `curveVertexCounts`, as [first point, point count] pairs.
 * Counting stops at the first count that is not a positive whole number or that runs past the
 * prim's points, so a malformed prim draws the curves before the fault and nothing after it.
 */
function curveRanges(counts: ArrayLike<number>, pointCount: number): [number, number][] {
    const ranges: [number, number][] = [];
    let start = 0;
    for (let i = 0; i < counts.length; i++) {
        const count = counts[i];
        if (!Number.isInteger(count) || count <= 0 || start + count > pointCount) {
            break;
        }
        ranges.push([start, count]);
        start += count;
    }
    return ranges;
}

function pushPoint(out: number[], source: ArrayLike<number>, index: number): void {
    out.push(source[index * 3], source[index * 3 + 1], source[index * 3 + 2]);
}

/** The control points one curve's segments are evaluated over, phantom end points included for a
 *  pinned `bspline` or `catmullRom`; each as an index into the prim's points or as coordinates. */
type Control = number | [number, number, number];

function resolve(control: Control, source: ArrayLike<number>): [number, number, number] {
    if (typeof control === "number") {
        return [source[control * 3], source[control * 3 + 1], source[control * 3 + 2]];
    }
    return control;
}

/** Phantom point 2 * a - b, used by pinned curves (UsdGeomBasisCurves "pinned" wrap). */
function phantom(source: ArrayLike<number>, a: number, b: number): [number, number, number] {
    const pa = resolve(a, source);
    const pb = resolve(b, source);
    return [2 * pa[0] - pb[0], 2 * pa[1] - pb[1], 2 * pa[2] - pb[2]];
}

/**
 * The four-point windows of one cubic curve's segments, for a basis with vertex step `vstep`.
 * Returns none for a curve too short for one segment.
 */
function cubicWindows(
    first: number,
    count: number,
    vstep: number,
    wrap: string,
    basis: string,
    source: ArrayLike<number>
): Control[][] {
    const windows: Control[][] = [];
    const index = (i: number) => first + (((i % count) + count) % count);

    if (wrap === "periodic") {
        const segments = Math.floor(count / vstep);
        if (count < 3 || segments < 1) {
            return windows;
        }
        for (let s = 0; s < segments; s++) {
            const base = s * vstep;
            windows.push([index(base), index(base + 1), index(base + 2), index(base + 3)]);
        }
        return windows;
    }

    let controls: Control[] = [];
    for (let i = 0; i < count; i++) {
        controls.push(first + i);
    }
    if (wrap === "pinned" && basis !== "bezier" && count >= 2) {
        controls = [
            phantom(source, first, first + 1),
            ...controls,
            phantom(source, first + count - 1, first + count - 2),
        ];
    }
    if (controls.length < 4) {
        return windows;
    }
    const segments = Math.floor((controls.length - 4) / vstep) + 1;
    for (let s = 0; s < segments; s++) {
        const base = s * vstep;
        windows.push(controls.slice(base, base + 4));
    }
    return windows;
}

/** One curve's control polygon as segments, closed when `closed`. */
function pushPolyline(
    out: CurveSegments,
    first: number,
    count: number,
    closed: boolean,
    points: ArrayLike<number>,
    colors: ArrayLike<number> | undefined
): void {
    const last = closed && count > 2 ? count : count - 1;
    for (let i = 0; i < last; i++) {
        const a = first + i;
        const b = first + ((i + 1) % count);
        pushPoint(out.positions, points, a);
        pushPoint(out.positions, points, b);
        if (colors && out.colors) {
            pushPoint(out.colors, colors, a);
            pushPoint(out.colors, colors, b);
        }
    }
}

function evaluate(
    window: Control[],
    source: ArrayLike<number>,
    w: [number, number, number, number]
): [number, number, number] {
    const p = window.map((control) => resolve(control, source));
    return [0, 1, 2].map(
        (axis) => w[0] * p[0][axis] + w[1] * p[1][axis] + w[2] * p[2][axis] + w[3] * p[3][axis]
    ) as [number, number, number];
}

/**
 * The line segments that draw a `BasisCurves` prim, from its resolved attributes (`points`,
 * `curveVertexCounts`, `type`, `basis`, `wrap`, `primvars:displayColor`). Undefined when it has
 * nothing to draw.
 */
export function basisCurvesSegments(attrs: Record<string, any>): CurveSegments | undefined {
    const points = numbers(attrs.points);
    if (!points || points.length < 6) {
        return undefined;
    }
    const pointCount = Math.floor(points.length / 3);
    const counts = numbers(attrs.curveVertexCounts) ?? [pointCount];
    const ranges = curveRanges(counts, pointCount);
    const colors = vertexColors(attrs, pointCount);
    const out: CurveSegments = { positions: [], colors: colors ? [] : undefined };

    const type = token(attrs.type, "cubic");
    const wrap = token(attrs.wrap, "nonperiodic");
    const basisName = token(attrs.basis, "bezier");
    const basis = CUBIC_BASES[basisName];

    if (type !== "cubic" || !basis) {
        // Linear curves, and a cubic basis this viewer does not evaluate, as polylines.
        for (const [first, count] of ranges) {
            pushPolyline(out, first, count, wrap === "periodic", points, colors);
        }
        return out.positions.length > 0 ? out : undefined;
    }

    const curves = ranges.map(([first, count]) => ({
        first,
        count,
        windows: cubicWindows(first, count, basis.vstep, wrap, basisName, points),
    }));
    const segmentTotal = curves.reduce((sum, curve) => sum + curve.windows.length, 0);
    const samples = Math.max(
        1,
        Math.min(
            SAMPLES_PER_CUBIC_SEGMENT,
            Math.floor(MAX_SAMPLED_CURVE_VERTICES / Math.max(1, segmentTotal))
        )
    );
    const weights: [number, number, number, number][] = [];
    for (let k = 0; k <= samples; k++) {
        weights.push(basis.weights(k / samples));
    }

    for (const curve of curves) {
        if (curve.windows.length === 0) {
            // Too few points for one cubic segment: draw what there is.
            pushPolyline(out, curve.first, curve.count, false, points, colors);
            continue;
        }
        for (const window of curve.windows) {
            const colorWindow = colors ? window : undefined;
            let previous = evaluate(window, points, weights[0]);
            let previousColor =
                colorWindow && colors ? evaluate(colorWindow, colors, weights[0]) : undefined;
            for (let k = 1; k <= samples; k++) {
                const next = evaluate(window, points, weights[k]);
                out.positions.push(...previous, ...next);
                previous = next;
                if (colorWindow && colors && out.colors && previousColor) {
                    const nextColor = evaluate(colorWindow, colors, weights[k]);
                    out.colors.push(...previousColor, ...nextColor);
                    previousColor = nextColor;
                }
            }
        }
    }
    return out.positions.length > 0 ? out : undefined;
}

/** The point size of a `Points` prim: the mean of its `widths`, or undefined when it has none. */
export function pointsWidth(attrs: Record<string, any>): number | undefined {
    const widths = numbers(attrs.widths);
    if (!widths || widths.length === 0) {
        return undefined;
    }
    let sum = 0;
    let used = 0;
    for (let i = 0; i < widths.length; i++) {
        if (Number.isFinite(widths[i]) && widths[i] > 0) {
            sum += widths[i];
            used += 1;
        }
    }
    return used > 0 ? sum / used : undefined;
}

function colorMaterialOptions(THREE: any, attrs: Record<string, any>, perVertex: boolean) {
    if (perVertex) {
        return { vertexColors: true };
    }
    const color = new THREE.Color();
    const [r, g, b] = constantColor(attrs) ?? [DEFAULT_COLOR, DEFAULT_COLOR, DEFAULT_COLOR];
    color.setRGB(r, g, b, THREE.LinearSRGBColorSpace);
    return { color };
}

/**
 * The three.js object that draws a `BasisCurves` or `Points` prim from its resolved attributes, or
 * undefined when the prim has nothing to draw.
 */
export function buildUsdCurvesOrPoints(
    THREE: any,
    typeName: string,
    attrs: Record<string, any>
): any | undefined {
    if (typeName === "BasisCurves") {
        const segments = basisCurvesSegments(attrs);
        if (!segments) {
            return undefined;
        }
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute("position", new THREE.Float32BufferAttribute(segments.positions, 3));
        if (segments.colors) {
            geometry.setAttribute("color", new THREE.Float32BufferAttribute(segments.colors, 3));
        }
        const material = new THREE.LineBasicMaterial(
            colorMaterialOptions(THREE, attrs, Boolean(segments.colors))
        );
        return new THREE.LineSegments(geometry, material);
    }

    if (typeName === "Points") {
        const points = numbers(attrs.points);
        if (!points || points.length < 3) {
            return undefined;
        }
        const pointCount = Math.floor(points.length / 3);
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute(
            "position",
            new THREE.Float32BufferAttribute(Array.from(points).slice(0, pointCount * 3), 3)
        );
        const colors = vertexColors(attrs, pointCount);
        if (colors) {
            geometry.setAttribute("color", new THREE.Float32BufferAttribute(Array.from(colors), 3));
        }
        const width = pointsWidth(attrs);
        const material = new THREE.PointsMaterial({
            ...colorMaterialOptions(THREE, attrs, Boolean(colors)),
            size: width ?? DEFAULT_POINT_SIZE_PIXELS,
            sizeAttenuation: width !== undefined,
        });
        return new THREE.Points(geometry, material);
    }

    return undefined;
}

/** Resets the one-time warnings; for tests. */
export function resetUsdCurvesAndPointsWarnings(): void {
    warnedNotInstalled = false;
    warnedBuildFailed = false;
}

/**
 * Makes three.js's USDComposer draw `BasisCurves` and `Points` prims (see the module comment).
 * Safe to call more than once. Returns false, and warns once, when the bundle has no composer
 * `applyTransform` to extend (a three.js upgrade that renamed it), so curves and points would
 * stay blank.
 */
export function installUsdCurvesAndPoints(USDComposer: any, THREE: any): boolean {
    const prototype = USDComposer?.prototype;
    if (!prototype || typeof prototype.applyTransform !== "function" || !THREE) {
        if (!warnedNotInstalled) {
            warnedNotInstalled = true;
            console.warn(
                "USD BasisCurves and Points prims will not be drawn: the three.js bundle has no USDComposer.prototype.applyTransform to extend."
            );
        }
        return false;
    }
    if (prototype[PATCHED]) {
        return true;
    }
    const applyTransform = prototype.applyTransform;
    prototype.applyTransform = function (obj: any, fields: any, attrs: any = {}) {
        const result = applyTransform.call(this, obj, fields, attrs);
        const typeName = fields?.typeName;
        // Only the composer's empty node for the prim; a mesh merged in from a reference keeps its
        // own geometry.
        if (
            (typeName === "BasisCurves" || typeName === "Points") &&
            obj &&
            obj.type === "Object3D" &&
            !obj.userData?.usdCurvesOrPoints
        ) {
            try {
                const drawn = buildUsdCurvesOrPoints(THREE, typeName, { ...fields, ...attrs });
                if (drawn) {
                    drawn.name = obj.name;
                    obj.add(drawn);
                    obj.userData.usdCurvesOrPoints = true;
                }
            } catch (error) {
                if (!warnedBuildFailed) {
                    warnedBuildFailed = true;
                    console.warn(
                        `A USD ${typeName} prim could not be drawn and is left empty: ${String(
                            error
                        )}`
                    );
                }
            }
        }
        return result;
    };
    prototype[PATCHED] = true;
    return true;
}
