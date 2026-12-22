/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 *
 * Controls after pages/Viewer.tsx of aws-samples/sample-point-cloud-object-detection-on-aws (MIT-0).
 */

import React from "react";
import { PANEL_BOTTOM, VIEWER_LAYER } from "../../core/viewerLayers";
import { classColorHex } from "./classColors";
import { LabelBox } from "./labelsContract";
import { COLOR_MODE_LABELS, ColorMode } from "./pointColors";

export const POINT_SIZE_MIN = 1;
export const POINT_SIZE_MAX = 8;

/** The most class rows the panel renders; a detections file can name any number of classes. */
export const MAX_CLASS_ROWS = 100;

interface PanelProps {
    panelRef?: React.Ref<HTMLDivElement>;
    /** every label in the file with its box count */
    labels: Array<{ label: string; count: number }>;
    hiddenLabels: ReadonlySet<string>;
    onToggleLabel: (label: string) => void;
    minConfidence: number;
    onMinConfidence: (value: number) => void;
    /** the boxes that pass the filters, in list order */
    boxes: LabelBox[];
    totalBoxes: number;
    selectedId: string | null;
    onSelectBox: (id: string) => void;
    colorModes: ColorMode[];
    colorMode: ColorMode;
    onColorMode: (mode: ColorMode) => void;
    pointSize: number;
    onPointSize: (size: number) => void;
    onResetView: () => void;
    onHide: () => void;
}

const sectionTitle: React.CSSProperties = {
    fontSize: "0.8em",
    textTransform: "uppercase",
    letterSpacing: "0.04em",
    opacity: 0.75,
    margin: "12px 0 6px",
};

const PointCloudLabelsPanel: React.FC<PanelProps> = (props) => {
    const hasPoints = props.colorModes.length > 0;
    return (
        <div
            ref={props.panelRef}
            data-testid="pcl-panel"
            style={{
                position: "fixed",
                top: "20px",
                left: "10px",
                bottom: PANEL_BOTTOM,
                backgroundColor: "rgba(0, 0, 0, 0.85)",
                color: "white",
                borderRadius: "8px",
                fontSize: "0.85em",
                zIndex: VIEWER_LAYER.panel,
                width: "300px",
                maxWidth: "calc(100% - 20px)",
                display: "flex",
                flexDirection: "column",
                overflow: "hidden",
            }}
        >
            <div
                style={{
                    display: "flex",
                    alignItems: "center",
                    borderBottom: "1px solid rgba(255, 255, 255, 0.1)",
                }}
            >
                <button
                    onClick={props.onHide}
                    aria-label="Hide panel"
                    title="Hide panel"
                    style={{
                        background: "none",
                        border: "none",
                        color: "white",
                        cursor: "pointer",
                        fontSize: "16px",
                        padding: "12px",
                    }}
                >
                    ×
                </button>
                <div style={{ fontWeight: "bold", flex: 1 }}>Labeled boxes</div>
                <button
                    onClick={props.onResetView}
                    style={{
                        background: "rgba(255,255,255,0.12)",
                        border: "none",
                        borderRadius: "4px",
                        color: "white",
                        cursor: "pointer",
                        margin: "0 10px",
                        padding: "4px 8px",
                    }}
                >
                    Reset view
                </button>
            </div>

            <div
                style={{
                    padding: "0 12px 8px",
                    overflowY: "auto",
                    flexShrink: 0,
                    maxHeight: "50%",
                }}
            >
                <div style={sectionTitle}>Classes</div>
                {props.labels.length === 0 && <div>No classes</div>}
                {props.labels.slice(0, MAX_CLASS_ROWS).map(({ label, count }) => (
                    <label
                        key={label}
                        style={{
                            display: "flex",
                            alignItems: "center",
                            gap: "6px",
                            padding: "2px 0",
                        }}
                    >
                        <input
                            type="checkbox"
                            checked={!props.hiddenLabels.has(label)}
                            onChange={() => props.onToggleLabel(label)}
                        />
                        <span
                            aria-hidden="true"
                            style={{
                                width: "10px",
                                height: "10px",
                                borderRadius: "2px",
                                background: classColorHex(label),
                                flexShrink: 0,
                            }}
                        />
                        <span style={{ flex: 1, overflowWrap: "anywhere" }}>{label}</span>
                        <span style={{ opacity: 0.7 }}>{count}</span>
                    </label>
                ))}
                {props.labels.length > MAX_CLASS_ROWS && (
                    <div style={{ opacity: 0.7 }}>
                        {props.labels.length - MAX_CLASS_ROWS} more classes are not listed.
                    </div>
                )}

                <div style={sectionTitle}>Minimum confidence</div>
                <label style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                    <input
                        type="range"
                        min={0}
                        max={1}
                        step={0.01}
                        value={props.minConfidence}
                        onChange={(event) => props.onMinConfidence(Number(event.target.value))}
                        aria-label="Minimum confidence"
                        style={{ flex: 1 }}
                    />
                    <span style={{ minWidth: "36px", textAlign: "right" }}>
                        {props.minConfidence.toFixed(2)}
                    </span>
                </label>

                {hasPoints && (
                    <>
                        <div style={sectionTitle}>Points</div>
                        <label style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                            <span>Colour by</span>
                            <select
                                value={props.colorMode}
                                onChange={(event) =>
                                    props.onColorMode(event.target.value as ColorMode)
                                }
                                aria-label="Colour points by"
                                style={{ flex: 1 }}
                            >
                                {props.colorModes.map((mode) => (
                                    <option key={mode} value={mode}>
                                        {COLOR_MODE_LABELS[mode]}
                                    </option>
                                ))}
                            </select>
                        </label>
                        <label
                            style={{
                                display: "flex",
                                alignItems: "center",
                                gap: "8px",
                                marginTop: "6px",
                            }}
                        >
                            <span>Size</span>
                            <input
                                type="range"
                                min={POINT_SIZE_MIN}
                                max={POINT_SIZE_MAX}
                                step={0.5}
                                value={props.pointSize}
                                onChange={(event) => props.onPointSize(Number(event.target.value))}
                                aria-label="Point size"
                                style={{ flex: 1 }}
                            />
                            <span style={{ minWidth: "24px", textAlign: "right" }}>
                                {props.pointSize}
                            </span>
                        </label>
                    </>
                )}
            </div>

            <div style={{ ...sectionTitle, margin: "4px 12px 6px" }}>
                Boxes ({props.boxes.length} of {props.totalBoxes})
            </div>
            <ul
                style={{
                    listStyle: "none",
                    margin: 0,
                    padding: "0 6px 8px",
                    overflowY: "auto",
                    flex: 1,
                }}
            >
                {props.boxes.length === 0 && (
                    <li style={{ padding: "6px" }}>
                        {props.totalBoxes === 0
                            ? "The run found no boxes."
                            : "No box passes the class and confidence filters."}
                    </li>
                )}
                {props.boxes.map((box) => {
                    const selected = box.id === props.selectedId;
                    return (
                        <li key={box.id}>
                            <button
                                onClick={() => props.onSelectBox(box.id)}
                                aria-pressed={selected}
                                title="Zoom to this box"
                                style={{
                                    display: "flex",
                                    width: "100%",
                                    alignItems: "center",
                                    gap: "8px",
                                    background: selected ? "rgba(255,176,0,0.25)" : "transparent",
                                    border: "none",
                                    borderRadius: "4px",
                                    color: "white",
                                    cursor: "pointer",
                                    padding: "5px 6px",
                                    textAlign: "left",
                                }}
                            >
                                <span
                                    aria-hidden="true"
                                    style={{
                                        width: "10px",
                                        height: "10px",
                                        borderRadius: "2px",
                                        background: classColorHex(box.label),
                                        flexShrink: 0,
                                    }}
                                />
                                <span style={{ flex: 1, overflowWrap: "anywhere" }}>
                                    {box.label}
                                </span>
                                <span style={{ opacity: 0.8 }}>
                                    {Math.round(box.confidence * 100)}%
                                </span>
                            </button>
                        </li>
                    );
                })}
            </ul>
        </div>
    );
};

export default PointCloudLabelsPanel;
