/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Which tables of an asset hold a recorded position that can be drawn as a path, found from the
 * schema the API returned (never from a topic name).
 *
 * The extractor stores a ROS 2 message's nested fields as one struct column, so an odometry topic
 * (`nav_msgs/Odometry`) has `pose.pose.position.{x,y,z}` and a pose topic
 * (`geometry_msgs/PoseStamped`) has `pose.position.{x,y,z}`; the query takes both as a column
 * plus a field path (at most three fields deep). A struct that holds numeric x, y and z and is
 * named `position` (a pose) or `translation` (a transform) is a position source.
 *
 * `tf2_msgs/TFMessage` keeps its transforms as a list of structs in one column, and the catalog
 * query reads no element of a list, so it is not drawable: `listTransformTables` names those tables
 * so the view can say why.
 */

import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import { columnPaths, isNumericType, type ColumnRef, type ColumnType } from "./dslTypes";
import { defaultTimeAxisColumn, isTimestampColumn, timeAxisColumns } from "./timeSeriesColumns";

const POSITION_NAMES = ["position", "translation"];
const ORIENTATION_NAMES = ["orientation", "rotation"];

export interface PositionSource {
    table: string;
    /** The struct path of the position, for labels (`pose.pose.position`). */
    positionPath: string;
    x: ColumnRef;
    y: ColumnRef;
    z: ColumnRef;
    /** x, y, z, w of the orientation next to the position, when the table has one. */
    quaternion?: { x: ColumnRef; y: ColumnRef; z: ColumnRef; w: ColumnRef };
    /** The string column that names the frame the positions are in. */
    frame?: ColumnRef;
    timeRef: ColumnRef;
    timePath: string;
    timeIsTimestamp: boolean;
}

const fieldOf = (type: ColumnType, name: string): ColumnType | undefined =>
    type.kind === "struct" ? type.fields.find((field) => field.name === name)?.type : undefined;

const isNumericStruct = (type: ColumnType, names: string[]): boolean =>
    type.kind === "struct" &&
    names.every((name) => {
        const inner = fieldOf(type, name);
        return inner !== undefined && isNumericType(inner);
    });

const withField = (ref: ColumnRef, name: string): ColumnRef => ({
    column: ref.column,
    field: [...(ref.field ?? []), name],
});

/** Every position source of a table, the shallowest first; none when the table has no time column. */
export function findPositionSources(table: DataCatalogSchemaTable | undefined): PositionSource[] {
    if (!table || table.table === "file_index") return [];
    const times = timeAxisColumns(table);
    const timePath = defaultTimeAxisColumn(times);
    const timeColumn = times.find((entry) => entry.path === timePath);
    if (!timeColumn) return [];
    const entries = columnPaths(table);
    const frameEntry =
        entries.find(
            (entry) =>
                entry.path === "header.frame_id" &&
                entry.type.kind === "primitive" &&
                entry.type.name === "string"
        ) ??
        entries.find(
            (entry) =>
                entry.path === "frame_id" &&
                entry.type.kind === "primitive" &&
                entry.type.name === "string"
        );
    const found: PositionSource[] = [];
    for (const entry of entries) {
        const last = entry.path.split(".").pop() ?? "";
        if (!POSITION_NAMES.includes(last)) continue;
        // The x, y and z of the position are one field deeper than the struct itself.
        if ((entry.ref.field?.length ?? 0) + 1 > 3) continue;
        if (!isNumericStruct(entry.type, ["x", "y", "z"])) continue;
        const sibling = entries.find((other) => {
            const parent = other.path.split(".").slice(0, -1).join(".");
            const own = entry.path.split(".").slice(0, -1).join(".");
            return (
                parent === own &&
                ORIENTATION_NAMES.includes(other.path.split(".").pop() ?? "") &&
                isNumericStruct(other.type, ["x", "y", "z", "w"])
            );
        });
        found.push({
            table: table.table,
            positionPath: entry.path,
            x: withField(entry.ref, "x"),
            y: withField(entry.ref, "y"),
            z: withField(entry.ref, "z"),
            quaternion: sibling
                ? {
                      x: withField(sibling.ref, "x"),
                      y: withField(sibling.ref, "y"),
                      z: withField(sibling.ref, "z"),
                      w: withField(sibling.ref, "w"),
                  }
                : undefined,
            frame: frameEntry?.ref,
            timeRef: timeColumn.ref,
            timePath,
            timeIsTimestamp: isTimestampColumn(timeColumn),
        });
    }
    return found.sort(
        (a, b) =>
            a.positionPath.split(".").length - b.positionPath.split(".").length ||
            a.positionPath.localeCompare(b.positionPath)
    );
}

/** The tables that hold a drawable position, by table name. */
export function trajectoryTables(
    tables: DataCatalogSchemaTable[]
): { table: DataCatalogSchemaTable; source: PositionSource }[] {
    const out: { table: DataCatalogSchemaTable; source: PositionSource }[] = [];
    for (const table of tables) {
        const [first] = findPositionSources(table);
        if (first) out.push({ table, source: first });
    }
    return out;
}

/** True when a table has a column of a list of structs that name a child frame (a tf2 message). */
const isTransformList = (type: ColumnType): boolean =>
    type.kind === "array" &&
    type.element.kind === "struct" &&
    fieldOf(type.element, "child_frame_id") !== undefined &&
    fieldOf(type.element, "transform") !== undefined;

/** The tables whose transforms sit in a list the query cannot read into. */
export function listTransformTables(tables: DataCatalogSchemaTable[]): string[] {
    return tables
        .filter((table) =>
            columnPaths(table).some((entry) => !entry.ref.field && isTransformList(entry.type))
        )
        .map((table) => table.table);
}

export const TRANSFORM_LIST_TEXT =
    "Transform topics (tf2 messages) keep their transforms in a list inside each message, and the catalog query cannot read inside a list, so a path from them is not drawn. An odometry or pose topic is.";
