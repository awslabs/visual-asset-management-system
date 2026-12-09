/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A MultiPoint location gets one marker per point, and the fill and outline layers of every GeoJSON
 * result carry a geometry filter, so a list of points is never filled or outlined as a shape (#2324).
 * jsdom does not run MapLibre: these tests check what the view hands to the map, not the drawing.
 */
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import SearchPageMapView from "./SearchPageMapView";
import { INITIAL_STATE } from "./SearchPageTypes";

const markerProps: any[] = [];
const layerProps: any[] = [];
const popupProps: any[] = [];

jest.mock("react-map-gl/maplibre", () => {
    const ReactActual = jest.requireActual("react");
    return {
        __esModule: true,
        default: ReactActual.forwardRef((props: any, ref: any) => {
            ReactActual.useImperativeHandle(ref, () => ({ fitBounds: () => undefined }));
            return <div data-testid="map">{props.children}</div>;
        }),
        Marker: (props: any) => {
            markerProps.push(props);
            return (
                <button
                    type="button"
                    data-testid="marker"
                    onClick={() =>
                        props.onClick({ originalEvent: { stopPropagation: () => undefined } })
                    }
                />
            );
        },
        Popup: (props: any) => {
            popupProps.push(props);
            return <div data-testid="popup">{props.children}</div>;
        },
        NavigationControl: () => null,
        Source: (props: any) => <>{props.children}</>,
        Layer: (props: any) => {
            layerProps.push(props);
            return null;
        },
    };
});
jest.mock("../../common/utils/maplibreWorker", () => ({}));
jest.mock("../../services/appCache", () => ({
    appCache: { getItem: () => ({ locationServiceApiUrl: "https://maps.example.com/style" }) },
}));
jest.mock("./SearchPreviewThumbnail/PreviewThumbnailCell", () => ({
    __esModule: true,
    default: () => null,
}));

const assetHit = (name: string, geo: any) => ({
    _index: "asset",
    _id: `db#${name}`,
    _score: 1,
    _source: {
        str_rectype: "asset",
        str_databaseid: "db",
        str_assetid: name,
        str_assetname: name,
        geo_MD_location: geo,
    },
});

const POINTS = [
    [-122.4, 37.8],
    [-122.27, 37.8],
    [-122.33, 37.7],
];
const SQUARE = [
    [
        [0, 0],
        [1, 0],
        [1, 1],
        [0, 1],
        [0, 0],
    ],
];

const renderMap = (hits: any[]) =>
    render(
        <MemoryRouter>
            <SearchPageMapView
                state={
                    {
                        ...INITIAL_STATE,
                        filters: { _rectype: { label: "Assets", value: "asset" } },
                        tablePreferences: { pageSize: 25 },
                        useMapView: true,
                        result: {
                            hits: { total: { value: hits.length, relation: "eq" }, hits },
                            aggregations: {},
                        },
                    } as any
                }
                dispatch={jest.fn()}
            />
        </MemoryRouter>
    );

describe("Map view MultiPoint location", () => {
    beforeEach(() => {
        markerProps.length = 0;
        layerProps.length = 0;
        popupProps.length = 0;
        jest.spyOn(console, "log").mockImplementation(() => undefined);
    });
    afterEach(() => jest.restoreAllMocks());

    it("draws one marker per point of a MultiPoint", () => {
        renderMap([assetHit("sites", { type: "MultiPoint", coordinates: POINTS })]);
        expect(screen.getAllByTestId("marker")).toHaveLength(3);
        const last = markerProps.slice(-3);
        expect(last.map((m) => [m.longitude, m.latitude])).toEqual(POINTS);
    });

    it("keeps points out of the fill layer and the outline layer", () => {
        renderMap([assetHit("sites", { type: "MultiPoint", coordinates: POINTS })]);
        const fill = layerProps.filter((l) => l.type === "fill").pop();
        const line = layerProps.filter((l) => l.type === "line").pop();
        expect(fill.filter).toEqual(["==", "$type", "Polygon"]);
        expect(line.filter).toEqual(["in", "$type", "LineString", "Polygon"]);
    });

    it("opens the result's popup at the clicked point", () => {
        renderMap([assetHit("sites", { type: "MultiPoint", coordinates: POINTS })]);
        fireEvent.click(screen.getAllByTestId("marker")[1]);
        expect(screen.getByTestId("popup")).toBeInTheDocument();
        const popup = popupProps[popupProps.length - 1];
        expect(popup.longitude).toBeCloseTo(-122.27, 9);
        expect(popup.latitude).toBeCloseTo(37.8, 9);
    });

    it("marks the points of a GeometryCollection and adds no marker for a polygon", () => {
        renderMap([
            assetHit("mixed", {
                type: "GeometryCollection",
                geometries: [
                    { type: "Polygon", coordinates: SQUARE },
                    { type: "Point", coordinates: [5, 6] },
                ],
            }),
            assetHit("area", { type: "Polygon", coordinates: SQUARE }),
        ]);
        expect(screen.getAllByTestId("marker")).toHaveLength(1);
    });

    it("makes no marker for a position outside the longitude and latitude range", () => {
        renderMap([
            assetHit("sites", {
                type: "GeometryCollection",
                geometries: [
                    { type: "Polygon", coordinates: SQUARE },
                    {
                        type: "MultiPoint",
                        coordinates: [
                            [0, 95],
                            [200, 0],
                            [10, 20],
                        ],
                    },
                ],
            }),
        ]);
        expect(screen.getAllByTestId("marker")).toHaveLength(1);
        const marker = markerProps[markerProps.length - 1];
        expect([marker.longitude, marker.latitude]).toEqual([10, 20]);
    });

    it("draws 1,000 markers for a page whose locations hold more points", () => {
        const points = (count: number) => ({
            type: "GeometryCollection",
            geometries: [
                { type: "Polygon", coordinates: SQUARE },
                {
                    type: "MultiPoint",
                    coordinates: Array.from({ length: count }, (_, i) => [i / 1000, 0]),
                },
            ],
        });
        renderMap([assetHit("first", points(700)), assetHit("second", points(700))]);
        expect(screen.getAllByTestId("marker")).toHaveLength(1000);
    });
});
