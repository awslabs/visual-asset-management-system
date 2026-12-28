/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Bucket Management page's rules. An action is offered from the deployment's switch, the API's
 * route listing and the row's state as the API answered it; the per-row reader hides an action only
 * when the server's per-row decision says no. The history line, the delete outcome, the filters and
 * the register request body follow the API's fields.
 */

import {
    allowedBucketRegions,
    BucketRegistration,
    bucketNameError,
    bucketRowAllows,
    changedSettings,
    compareLocations,
    configurationNote,
    databaseIdError,
    deleteOutcome,
    detailsError,
    EMPTY_DETAILS,
    filterBucketRows,
    historyLine,
    kmsKeyArnError,
    prefixError,
    regionError,
    registerBody,
    RouteGate,
    rowActionStates,
    stepSegments,
    runFinished,
    runReplaced,
    settingsOf,
    sortBucketRows,
    sourceLabel,
    stateReason,
    statusDisplay,
} from "./bucketRegistrations";
import { PAGE_TEXT } from "./constants";

const CONFIGURATION_ROW_TEXT = PAGE_TEXT.configurationRow;

const ON = ["RUNTIMEBUCKETS"];
const allowAll: RouteGate = { loading: false, failed: false, can: () => true };

const ALL_ALLOWED = { update: true, validate: true, accessPolicy: true, delete: true };

/** A run-time row as GET /buckets answers it to a role that may take every action. */
const runtimeRow = (patch: Partial<BucketRegistration> = {}): BucketRegistration => ({
    bucketId: "11111111-2222-4333-8444-555555555555",
    bucketName: "scans",
    baseAssetsPrefix: "lidar/",
    source: "runtime",
    status: "pending",
    deleteAction: "remove",
    permissions: ALL_ALLOWED,
    ...patch,
});

const staticRow = (patch: Partial<BucketRegistration> = {}): BucketRegistration => ({
    bucketId: "aaaaaaaa-2222-4333-8444-555555555555",
    bucketName: "vams-assets",
    baseAssetsPrefix: "/",
    source: "static",
    status: "active",
    ...patch,
});

const listed = (row: BucketRegistration, features = ON, routes = allowAll) =>
    rowActionStates(row, features, routes).map((state) => state.action.id);

const reasonOf = (row: BucketRegistration, id: string, routes = allowAll) =>
    rowActionStates(row, ON, routes).find((state) => state.action.id === id)?.disabledReason;

describe("bucketRowAllows (the strict per-row reader)", () => {
    it("allows nothing when the API sent no per-row decision", () => {
        expect(bucketRowAllows(runtimeRow({ permissions: undefined }), "delete")).toBe(false);
        expect(bucketRowAllows({ permissions: null } as any, "update")).toBe(false);
    });

    it("allows only an explicit true in the API's per-row permissions", () => {
        const row = runtimeRow({ permissions: { update: true, delete: false } });
        expect(bucketRowAllows(row, "update")).toBe(true);
        expect(bucketRowAllows(row, "delete")).toBe(false);
        expect(bucketRowAllows(row, "validate")).toBe(false);
    });

    it("allows nothing for a malformed decision or a missing row", () => {
        expect(bucketRowAllows({ permissions: "all" } as any, "update")).toBe(false);
        expect(bucketRowAllows({ permissions: [true] } as any, "update")).toBe(false);
        expect(bucketRowAllows(null, "update")).toBe(false);
    });
});

describe("rowActionStates", () => {
    it("lists no action with the RUNTIMEBUCKETS switch off", () => {
        expect(listed(runtimeRow(), [])).toEqual([]);
    });

    it("lists every action the API allows on the row with the switch on", () => {
        expect(listed(runtimeRow())).toEqual([
            "edit",
            "validate",
            "policy",
            "enable",
            "disable",
            "delete",
        ]);
    });

    it("offers the access policy only on the server's accessPolicy decision, from its own route", () => {
        expect(
            listed(runtimeRow({ permissions: { ...ALL_ALLOWED, accessPolicy: false } }))
        ).toEqual(["edit", "validate", "enable", "disable", "delete"]);
        // [control] `update` alone does not stand in for it: the client derives no permission.
        expect(listed(runtimeRow({ permissions: { update: true } }))).toEqual([
            "edit",
            "enable",
            "disable",
        ]);
        expect(listed(runtimeRow({ permissions: { accessPolicy: true } }))).toEqual(["policy"]);
        const policyRouteDenied: RouteGate = {
            loading: false,
            failed: false,
            can: (method, path) =>
                !(method === "GET" && path === "/buckets/{bucketId}/accessPolicy"),
        };
        expect(reasonOf(runtimeRow(), "policy", policyRouteDenied)).toBe(
            "Your role does not allow reading a bucket's access policy."
        );
        expect(reasonOf(runtimeRow({ status: "active" }), "policy")).toBeUndefined();
        expect(reasonOf(runtimeRow({ status: "disabled" }), "policy")).toBeUndefined();
    });

    it("lists no action on a row the API answered without per-row permissions", () => {
        expect(listed(runtimeRow({ permissions: undefined }))).toEqual([]);
    });

    it("lists only what a restricted role may do: a read-only role gets no action", () => {
        expect(
            listed(runtimeRow({ permissions: { update: false, validate: false, delete: false } }))
        ).toEqual([]);
        expect(
            listed(runtimeRow({ permissions: { update: false, validate: false, delete: true } }))
        ).toEqual(["delete"]);
    });

    it("drops an action only on the server's per-row decision", () => {
        const row = runtimeRow({
            permissions: { update: true, validate: true, accessPolicy: true, delete: false },
        });
        expect(listed(row)).toEqual(["edit", "validate", "policy", "enable", "disable"]);
    });

    it("greys each action with the route listing's reason", () => {
        const putDenied: RouteGate = {
            loading: false,
            failed: false,
            can: (method) => method !== "PUT",
        };
        expect(reasonOf(runtimeRow(), "edit", putDenied)).toBe(
            "Your role does not allow changing buckets."
        );
        expect(reasonOf(runtimeRow(), "delete", putDenied)).toBeUndefined();
        const loading: RouteGate = { loading: true, failed: false, can: () => false };
        expect(reasonOf(runtimeRow(), "validate", loading)).toBe("Checking your permissions.");
    });

    it("greys the actions the row's state does not take, as the API would refuse them", () => {
        expect(reasonOf(runtimeRow({ status: "active" }), "delete")).toBe(
            "Disable the bucket before you delete it."
        );
        expect(reasonOf(runtimeRow({ status: "active" }), "enable")).toBe(
            "The bucket is already enabled."
        );
        expect(reasonOf(runtimeRow({ status: "pending" }), "disable")).toBe(
            "Only an enabled bucket can be disabled."
        );
        expect(reasonOf(runtimeRow({ status: "disconnected" }), "validate")).toMatch(/was deleted/);
        expect(reasonOf(runtimeRow({ status: "disabled" }), "delete")).toBeUndefined();
    });

    it("keeps a configuration row read-only", () => {
        // The API answers a configuration row with no action allowed.
        expect(
            listed(staticRow({ permissions: { update: false, validate: false, delete: false } }))
        ).toEqual([]);
        // A row that claimed otherwise is still greyed with the API's refusal.
        expect(reasonOf(staticRow({ permissions: ALL_ALLOWED }), "edit")).toBe(
            CONFIGURATION_ROW_TEXT
        );
    });
});

describe("historyLine", () => {
    it("joins the timestamps the API answered, oldest first", () => {
        expect(
            historyLine(
                staticRow({
                    adoptedAt: "2027-02-01T10:00:00Z",
                    registeredAt: "2027-01-05T09:00:00Z",
                })
            )
        ).toBe("Added at run time on 2027-01-05, adopted by the deployment on 2027-02-01");
    });

    it("names a deleted run-time row and a configuration row that left the configuration", () => {
        expect(
            historyLine(
                runtimeRow({
                    registeredAt: "2027-01-05T09:00:00Z",
                    activatedAt: "2027-01-06T09:00:00Z",
                    retiredAt: "2027-03-01T09:00:00Z",
                })
            )
        ).toBe("Registered on 2027-01-05, enabled on 2027-01-06, deleted on 2027-03-01");
        expect(historyLine(staticRow({ retiredAt: "2027-03-01T09:00:00Z" }))).toBe(
            "Removed from the deployment configuration on 2027-03-01"
        );
    });

    it("does not repeat a run-time row's source, and says it of an adopted configuration row", () => {
        const registered = {
            registeredAt: "2027-01-05T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
        };
        const runtime = historyLine(runtimeRow(registered));
        expect(runtime).toBe("Registered on 2027-01-05, enabled on 2027-01-06");
        expect(runtime?.toLowerCase()).not.toContain(sourceLabel(runtimeRow()).toLowerCase());
        expect(historyLine(staticRow({ ...registered, adoptedAt: "2027-02-01T10:00:00Z" }))).toBe(
            "Added at run time on 2027-01-05, enabled on 2027-01-06, adopted by the deployment on 2027-02-01"
        );
        // A revived row names the revive, not the registration.
        expect(
            historyLine(
                runtimeRow({
                    registeredAt: "2027-03-02T09:00:00Z",
                    activatedAt: "2027-01-06T09:00:00Z",
                })
            )
        ).toBe("Enabled on 2027-01-06, brought back at run time on 2027-03-02");
    });

    it("is empty for a row that records no change", () => {
        expect(historyLine(staticRow())).toBeNull();
    });

    it("says when a revived row was brought back, after when it was enabled and deleted", () => {
        const revived = runtimeRow({
            status: "active",
            registeredAt: "2027-03-02T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
            transitions: [
                {
                    at: "2027-03-02T10:00:00Z",
                    from: "runtime:pending",
                    to: "runtime:active",
                    by: "admin",
                },
                {
                    at: "2027-03-02T09:00:00Z",
                    from: "runtime:disconnected",
                    to: "runtime:pending",
                    by: "admin",
                },
                {
                    at: "2027-03-01T09:00:00Z",
                    from: "runtime:disabled",
                    to: "runtime:disconnected",
                    by: "admin",
                },
            ],
        });
        // The enable after the revive is a step of its own (the first one keeps activatedAt).
        expect(historyLine(revived)).toBe(
            "Enabled on 2027-01-06, deleted on 2027-03-01, brought back at run time on 2027-03-02, enabled on 2027-03-02"
        );
    });

    it("names a row brought back from the configuration as having left it", () => {
        const revived = runtimeRow({
            registeredAt: "2027-03-02T09:00:00Z",
            transitions: [
                {
                    at: "2027-03-02T09:00:00Z",
                    from: "static:disconnected",
                    to: "runtime:pending",
                    by: "admin",
                },
                {
                    at: "2027-03-01T09:00:00Z",
                    from: "static:active",
                    to: "static:disconnected",
                    by: "deployment",
                },
            ],
        });
        expect(historyLine(revived)).toBe(
            "Removed from the deployment configuration on 2027-03-01, brought back at run time on 2027-03-02"
        );
    });

    it("keeps the removal of a configuration row a deployment recorded, through the revive", () => {
        // The answer of a configuration row removed by a deploy and brought back at run time: the revive
        // removed retiredAt and the adoption fields; the deployment's entry holds the removal.
        const revived = runtimeRow({
            status: "pending",
            registeredAt: "2027-03-02T09:00:00+00:00",
            activatedAt: null,
            adoptedAt: null,
            retiredAt: null,
            transitions: [
                {
                    at: "2027-03-02T09:00:00+00:00",
                    from: "static:disconnected",
                    to: "runtime:pending",
                    by: "admin",
                },
                {
                    at: "2027-03-01T09:00:00Z",
                    from: "static:active",
                    to: "static:disconnected",
                    by: "deployment",
                },
            ],
        });
        expect(historyLine(revived)).toBe(
            "Removed from the deployment configuration on 2027-03-01, brought back at run time on 2027-03-02"
        );
        // Enabled after the revive: the three steps in date order.
        expect(historyLine({ ...revived, activatedAt: "2027-03-03T09:00:00Z" })).toBe(
            "Removed from the deployment configuration on 2027-03-01, brought back at run time on 2027-03-02, enabled on 2027-03-03"
        );
    });

    it("says when a revived row was adopted, from the deployment's entry", () => {
        const revived = runtimeRow({
            status: "pending",
            registeredAt: "2027-03-02T09:00:00+00:00",
            activatedAt: "2027-01-06T09:00:00+00:00",
            adoptedAt: null,
            transitions: [
                {
                    at: "2027-03-02T09:00:00+00:00",
                    from: "static:disconnected",
                    to: "runtime:pending",
                    by: "admin",
                },
                {
                    at: "2027-03-01T09:00:00Z",
                    from: "static:active",
                    to: "static:disconnected",
                    by: "deployment",
                },
                {
                    at: "2027-02-01T09:00:00+00:00",
                    from: "runtime:active",
                    to: "static:active",
                    by: "deployment",
                },
                {
                    at: "2027-01-06T09:00:00+00:00",
                    from: "runtime:pending",
                    to: "runtime:active",
                    by: "admin",
                },
            ],
        });
        expect(historyLine(revived)).toBe(
            "Enabled on 2027-01-06, adopted by the deployment on 2027-02-01, removed from the deployment configuration on 2027-03-01, brought back at run time on 2027-03-02"
        );
        // A configuration row named again (static to static) is no adoption: it was added again.
        const returned = runtimeRow({
            ...revived,
            activatedAt: null,
            transitions: [
                revived.transitions![0],
                revived.transitions![1],
                {
                    at: "2027-02-01T09:00:00+00:00",
                    from: "static:disconnected",
                    to: "static:active",
                    by: "deployment",
                },
            ],
        });
        expect(historyLine(returned)).toBe(
            "Added again by the deployment on 2027-02-01, removed from the deployment configuration on 2027-03-01, brought back at run time on 2027-03-02"
        );
    });

    it("counts a row enabled before it was registered as brought back when its history is gone", () => {
        expect(
            historyLine(
                runtimeRow({
                    registeredAt: "2026-12-24T01:00:00Z",
                    activatedAt: "2026-12-23T09:00:00Z",
                })
            )
        ).toBe("Enabled on 2026-12-23, brought back at run time on 2026-12-24");
        // A row registered once reads as before.
        expect(
            historyLine(
                runtimeRow({
                    registeredAt: "2027-01-05T09:00:00Z",
                    activatedAt: "2027-01-06T09:00:00Z",
                    transitions: [
                        {
                            at: "2027-01-05T09:00:00Z",
                            from: "none",
                            to: "runtime:pending",
                            by: "admin",
                        },
                    ],
                })
            )
        ).toBe("Registered on 2027-01-05, enabled on 2027-01-06");
    });
});

describe("historyLine of a configuration row a deployment created", () => {
    // The entries the table populator records, newest first.
    const creation = {
        at: "2027-01-04T08:00:00Z",
        from: "none",
        to: "static:active",
        by: "deployment",
    };
    const removal = {
        at: "2027-03-01T09:00:00Z",
        from: "static:active",
        to: "static:disconnected",
        by: "deployment",
    };

    it("starts with the deployment that added it", () => {
        expect(historyLine(staticRow({ transitions: [creation] }))).toBe(
            "Added by the deployment on 2027-01-04"
        );
    });

    it("keeps the creation before the removal, and after a rollback that removed it again", () => {
        const removed = staticRow({
            status: "disconnected",
            retiredAt: removal.at,
            transitions: [removal, creation],
        });
        expect(historyLine(removed)).toBe(
            "Added by the deployment on 2027-01-04, removed from the deployment configuration on 2027-03-01"
        );
        // A rollback within the same second: the creation still reads first.
        const sameInstant = staticRow({
            status: "disconnected",
            retiredAt: creation.at,
            transitions: [{ ...removal, at: creation.at }, creation],
        });
        expect(historyLine(sameInstant)).toBe(
            "Added by the deployment on 2027-01-04, removed from the deployment configuration on 2027-01-04"
        );
    });

    it("reads the three steps in order once created, removed and brought back at run time", () => {
        const revived = runtimeRow({
            status: "pending",
            registeredAt: "2027-03-02T09:00:00+00:00",
            retiredAt: null,
            transitions: [
                {
                    at: "2027-03-02T09:00:00+00:00",
                    from: "static:disconnected",
                    to: "runtime:pending",
                    by: "admin",
                },
                removal,
                creation,
            ],
        });
        expect(historyLine(revived)).toBe(
            "Added by the deployment on 2027-01-04, removed from the deployment configuration on 2027-03-01, brought back at run time on 2027-03-02"
        );
    });

    it("counts only the deployment's creation of a configuration row", () => {
        // A run-time registration's own creation (by its caller) reads as its registration.
        expect(
            historyLine(
                runtimeRow({
                    registeredAt: "2027-01-05T09:00:00Z",
                    transitions: [
                        {
                            at: "2027-01-05T09:00:00Z",
                            from: "none",
                            to: "runtime:pending",
                            by: "admin",
                        },
                    ],
                })
            )
        ).toBe("Registered on 2027-01-05");
        expect(historyLine(staticRow({ transitions: [{ ...creation, by: "admin" }] }))).toBeNull();
        // A row an earlier version created records no date, and is not given one.
        expect(historyLine(staticRow({ transitions: [] }))).toBeNull();
    });
});

describe("historyLine reads every step the transitions hold", () => {
    // Entries as the API answers them, newest first. `t(at, from, to, by)`.
    const t = (at: string, from: string, to: string, by = "admin") => ({ at, from, to, by });
    const created = t("2027-01-04T08:00:00Z", "none", "static:active", "deployment");
    const removed = t("2027-02-01T09:00:00Z", "static:active", "static:disconnected", "deployment");
    const addedAgain = t(
        "2027-03-01T10:00:00.123456+00:00",
        "static:disconnected",
        "static:active",
        "deployment"
    );

    it("says a configuration row removed by one deployment was added again by a later one", () => {
        expect(historyLine(staticRow({ transitions: [addedAgain, removed, created] }))).toBe(
            "Added by the deployment on 2027-01-04, removed from the deployment configuration on 2027-02-01, added again by the deployment on 2027-03-01"
        );
        // Removed once more: the removal at retiredAt is the entry's, not a second step.
        const removedAgain = t(
            "2027-04-01T09:00:00Z",
            "static:active",
            "static:disconnected",
            "deployment"
        );
        expect(
            historyLine(
                staticRow({
                    status: "disconnected",
                    retiredAt: removedAgain.at,
                    transitions: [removedAgain, addedAgain, removed, created],
                })
            )
        ).toBe(
            "Added by the deployment on 2027-01-04, removed from the deployment configuration on 2027-02-01, added again by the deployment on 2027-03-01, removed from the deployment configuration on 2027-04-01"
        );
        // A row an earlier version created and removed: the deployment records the removal from retiredAt
        // before the return.
        expect(historyLine(staticRow({ transitions: [addedAgain, removed] }))).toBe(
            "Removed from the deployment configuration on 2027-02-01, added again by the deployment on 2027-03-01"
        );
    });

    it("reads a run-time row deleted and brought back twice, each enable after it was brought back", () => {
        const revivedTwice = runtimeRow({
            status: "active",
            registeredAt: "2027-01-20T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
            deleteAction: "disconnect",
            transitions: [
                t("2027-01-21T09:00:00Z", "runtime:pending", "runtime:active"),
                t("2027-01-20T09:00:00Z", "runtime:disconnected", "runtime:pending"),
                t("2027-01-15T09:00:00Z", "runtime:pending", "runtime:disconnected"),
                t("2027-01-12T09:00:00Z", "runtime:disconnected", "runtime:pending"),
                t("2027-01-10T09:00:00Z", "runtime:disabled", "runtime:disconnected"),
                t("2027-01-08T09:00:00Z", "runtime:active", "runtime:disabled"),
                t("2027-01-06T09:00:00Z", "runtime:pending", "runtime:active"),
                t("2027-01-05T09:00:00Z", "none", "runtime:pending"),
            ],
        });
        expect(historyLine(revivedTwice)).toBe(
            "Registered on 2027-01-05, enabled on 2027-01-06, deleted on 2027-01-10, brought back at run time on 2027-01-12, deleted on 2027-01-15, brought back at run time on 2027-01-20, enabled on 2027-01-21"
        );
    });

    it("reads a revived row a deployment then adopted, its first registration said as added at run time", () => {
        const adopted = staticRow({
            registeredAt: "2027-01-12T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
            adoptedAt: "2027-01-20T09:00:00+00:00",
            transitions: [
                t("2027-01-20T09:00:00+00:00", "runtime:active", "static:active", "deployment"),
                t("2027-01-13T09:00:00Z", "runtime:pending", "runtime:active"),
                t("2027-01-12T09:00:00Z", "runtime:disconnected", "runtime:pending"),
                t("2027-01-10T09:00:00Z", "runtime:disabled", "runtime:disconnected"),
                t("2027-01-08T09:00:00Z", "runtime:active", "runtime:disabled"),
                t("2027-01-06T09:00:00Z", "runtime:pending", "runtime:active"),
                t("2027-01-05T09:00:00Z", "none", "runtime:pending"),
            ],
        });
        expect(historyLine(adopted)).toBe(
            "Added at run time on 2027-01-05, enabled on 2027-01-06, deleted on 2027-01-10, brought back at run time on 2027-01-12, enabled on 2027-01-13, adopted by the deployment on 2027-01-20"
        );
    });

    it("says when the rollback of the deployment that adopted a registration gave it back", () => {
        const givenBack = runtimeRow({
            status: "active",
            registeredAt: "2027-01-05T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
            adoptedAt: null,
            transitions: [
                t("2027-01-20T09:05:00Z", "static:active", "runtime:active", "deployment"),
                t("2027-01-20T09:00:00Z", "runtime:active", "static:active", "deployment"),
                t("2027-01-06T09:00:00Z", "runtime:pending", "runtime:active"),
                t("2027-01-05T09:00:00Z", "none", "runtime:pending"),
            ],
        });
        expect(historyLine(givenBack)).toBe(
            "Registered on 2027-01-05, enabled on 2027-01-06, adopted by the deployment on 2027-01-20, returned to run time by a rollback on 2027-01-20"
        );
    });

    it("names no disable, re-enable or enable after a key change, and fills a trimmed history from the timestamps", () => {
        // Ten entries (the most the API keeps): the registration and the first enable are gone.
        const toggles = Array.from({ length: 10 }, (_, i) =>
            i % 2 === 0
                ? t(
                      `2027-02-${String(20 - i).padStart(2, "0")}T09:00:00Z`,
                      "runtime:disabled",
                      "runtime:active"
                  )
                : t(
                      `2027-02-${String(20 - i).padStart(2, "0")}T09:00:00Z`,
                      "runtime:active",
                      "runtime:disabled"
                  )
        );
        const trimmed = runtimeRow({
            status: "active",
            registeredAt: "2027-01-05T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
            transitions: toggles,
        });
        expect(historyLine(trimmed)).toBe("Registered on 2027-01-05, enabled on 2027-01-06");
        // A key change sends an enabled row back to pending; enabling it again is not a new step.
        const keyChanged = runtimeRow({
            status: "active",
            registeredAt: "2027-01-05T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
            transitions: [
                t("2027-01-09T09:00:00Z", "runtime:pending", "runtime:active"),
                t("2027-01-08T09:00:00Z", "runtime:active", "runtime:pending"),
                t("2027-01-06T09:00:00Z", "runtime:pending", "runtime:active"),
                t("2027-01-05T09:00:00Z", "none", "runtime:pending"),
            ],
        });
        expect(historyLine(keyChanged)).toBe("Registered on 2027-01-05, enabled on 2027-01-06");
    });
});

describe("historyLine keeps the first registration through a revive", () => {
    const t = (at: string, from: string, to: string, by = "admin") => ({ at, from, to, by });
    // A disable on 2027-01-07 and re-enables and disables to 2027-01-12, newest first (as the API answers).
    const toggles = Array.from({ length: 6 }, (_, i) =>
        i % 2 === 0
            ? t(
                  `2027-01-${String(12 - i).padStart(2, "0")}T09:00:00Z`,
                  "runtime:disabled",
                  "runtime:active"
              )
            : t(
                  `2027-01-${String(12 - i).padStart(2, "0")}T09:00:00Z`,
                  "runtime:active",
                  "runtime:disabled"
              )
    );
    const afterTheRevive = [
        t("2027-01-17T09:00:00Z", "runtime:pending", "runtime:active"),
        t("2027-01-16T09:00:00Z", "runtime:disconnected", "runtime:pending"),
        t("2027-01-15T09:00:00Z", "runtime:disabled", "runtime:disconnected"),
        t("2027-01-14T09:00:00Z", "runtime:active", "runtime:disabled"),
    ];
    const FULL_LINE =
        "Registered on 2027-01-05, enabled on 2027-01-06, deleted on 2027-01-15, brought back at run time on 2027-01-16, enabled on 2027-01-17";

    it("names the first registration of a row whose history the toggles filled (an earlier head kept the newest 10)", () => {
        const filled = runtimeRow({
            status: "active",
            createdAt: "2027-01-05T09:00:00Z",
            registeredAt: "2027-01-16T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
            transitions: [...afterTheRevive, ...toggles],
        });
        expect(filled.transitions).toHaveLength(10);
        expect(historyLine(filled)).toBe(FULL_LINE);
        // Without `createdAt` (an answer from before it was sent) the line starts at the first enable.
        expect(historyLine({ ...filled, createdAt: undefined })).toBe(
            "Enabled on 2027-01-06, deleted on 2027-01-15, brought back at run time on 2027-01-16, enabled on 2027-01-17"
        );
    });

    it("reads the history the API keeps now (the toggles dropped first) without a second registration", () => {
        const kept = runtimeRow({
            status: "active",
            createdAt: "2027-01-05T09:00:00Z",
            registeredAt: "2027-01-16T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
            transitions: [
                ...afterTheRevive,
                ...toggles.slice(0, 4),
                t("2027-01-06T09:00:00Z", "runtime:pending", "runtime:active"),
                t("2027-01-05T09:00:00Z", "none", "runtime:pending"),
            ],
        });
        expect(kept.transitions).toHaveLength(10);
        expect(historyLine(kept)).toBe(FULL_LINE);
        expect(historyLine({ ...kept, createdAt: undefined })).toBe(FULL_LINE);
    });

    it("says the first registration of a row the deployment adopted since as added at run time", () => {
        const adopted = staticRow({
            createdAt: "2027-01-05T09:00:00Z",
            registeredAt: "2027-01-16T09:00:00Z",
            activatedAt: "2027-01-06T09:00:00Z",
            adoptedAt: "2027-01-20T09:00:00Z",
            transitions: [
                t("2027-01-20T09:00:00Z", "runtime:active", "static:active", "deployment"),
                ...afterTheRevive,
                ...toggles.slice(0, 5),
            ],
        });
        expect(historyLine(adopted)).toBe(
            "Added at run time on 2027-01-05, enabled on 2027-01-06, deleted on 2027-01-15, brought back at run time on 2027-01-16, enabled on 2027-01-17, adopted by the deployment on 2027-01-20"
        );
    });

    it("adds nothing for a first registration its entry names, or for a row a deployment created", () => {
        const registered = runtimeRow({
            status: "pending",
            createdAt: "2027-01-05T09:00:00Z",
            registeredAt: "2027-01-05T09:00:00Z",
            transitions: [t("2027-01-05T09:00:00Z", "none", "runtime:pending")],
        });
        expect(historyLine(registered)).toBe("Registered on 2027-01-05");
        const created = staticRow({
            createdAt: null,
            transitions: [t("2027-01-04T08:00:00Z", "none", "static:active", "deployment")],
        });
        expect(historyLine(created)).toBe("Added by the deployment on 2027-01-04");
    });
});

describe("configurationNote", () => {
    it("says the configuration defines an active row, and how to bring back one it removed", () => {
        expect(configurationNote(staticRow())).toBe("Defined in the deployment configuration");
        expect(configurationNote({})).toBe("Defined in the deployment configuration");
        const removed = staticRow({ status: "disconnected", retiredAt: "2027-03-01T09:00:00Z" });
        expect(configurationNote(removed)).toBe(
            "To bring it back, register the same bucket and prefix at run time, or add it to the deployment configuration again."
        );
        // The history line says when it was removed; the note does not repeat it.
        expect(PAGE_TEXT.configurationRowRemoved).not.toMatch(/^Removed/);
        // The row's state reason is the same note.
        expect(stateReason("edit", removed)).toBe(PAGE_TEXT.configurationRowRemoved);
        expect(stateReason("edit", staticRow())).toBe(PAGE_TEXT.configurationRow);
    });
});

describe("the list's default order", () => {
    const at = (
        bucketName: string,
        baseAssetsPrefix: string,
        id = `${bucketName}:${baseAssetsPrefix}`
    ) => runtimeRow({ bucketId: id, bucketName, baseAssetsPrefix });

    it("orders by bucket name, then prefix, the bucket root first, without changing its input", () => {
        const rows = [
            at("scans", "lidar/"),
            at("abc-d", "x/"),
            at("abc", "z/"),
            at("scans", "/"),
            at("abc", "a/"),
            at("scans", "Lidar/"),
            at("abc", ""),
        ];
        const before = rows.map((row) => row.bucketId);
        expect(
            sortBucketRows(rows).map((row) => `${row.bucketName}/${row.baseAssetsPrefix}`)
        ).toEqual([
            "abc/",
            "abc/a/",
            "abc/z/",
            "abc-d/x/",
            "scans//",
            "scans/Lidar/",
            "scans/lidar/",
        ]);
        expect(rows.map((row) => row.bucketId)).toEqual(before);
    });

    it("keeps rows of one location in their input order", () => {
        const first = at("scans", "lidar/", "first");
        const second = at("scans", "lidar/", "second");
        expect(sortBucketRows([first, second]).map((row) => row.bucketId)).toEqual([
            "first",
            "second",
        ]);
        expect(compareLocations(first, second)).toBe(0);
        expect(compareLocations(at("a", "/"), at("a", "b/"))).toBeLessThan(0);
    });
});

describe("allowedBucketRegions", () => {
    it("reads the secure config's runtimeBucketRegions as answered, in order", () => {
        expect(allowedBucketRegions({ runtimeBucketRegions: ["us-east-1", "eu-west-1"] })).toEqual([
            "us-east-1",
            "eu-west-1",
        ]);
    });

    it("is empty without the field, for a malformed one, and drops non-string entries", () => {
        expect(allowedBucketRegions({})).toEqual([]);
        expect(allowedBucketRegions(null)).toEqual([]);
        expect(allowedBucketRegions({ runtimeBucketRegions: "us-east-1" })).toEqual([]);
        expect(allowedBucketRegions({ runtimeBucketRegions: ["us-east-1", 3, ""] })).toEqual([
            "us-east-1",
        ]);
    });
});

describe("deleteOutcome", () => {
    it("follows the API's deleteAction", () => {
        expect(deleteOutcome(runtimeRow({ deleteAction: "remove" }))).toBe("removed");
        expect(deleteOutcome(runtimeRow({ deleteAction: "disconnect" }))).toBe("disconnected");
    });

    it("infers nothing from the row's history when the API sent no deleteAction", () => {
        // A revived configuration row whose `static:` transition dropped out of the list, and an
        // enabled-before row: the page no longer guesses from the timestamps or transitions.
        expect(deleteOutcome(runtimeRow({ deleteAction: undefined, transitions: [] }))).toBe(
            undefined
        );
        expect(
            deleteOutcome(
                runtimeRow({ deleteAction: undefined, activatedAt: "2027-01-06T00:00:00Z" })
            )
        ).toBe(undefined);
        expect(
            deleteOutcome(
                runtimeRow({ deleteAction: "remove", activatedAt: "2027-01-06T00:00:00Z" })
            )
        ).toBe("removed");
    });
});

describe("labels", () => {
    it("names the source and the status as the API answered them", () => {
        expect(sourceLabel(staticRow())).toBe("Deployment configuration");
        expect(sourceLabel({})).toBe("Deployment configuration");
        expect(sourceLabel(runtimeRow())).toBe("Added at run time");
        expect(statusDisplay("disabled")).toEqual({ label: "Disabled", tone: "stopped" });
        expect(statusDisplay(undefined)).toEqual({ label: "Active", tone: "success" });
    });
});

describe("filterBucketRows", () => {
    const rows = [staticRow(), runtimeRow(), runtimeRow({ bucketId: "x", status: "active" })];

    it("filters the page by source, status and text", () => {
        expect(filterBucketRows(rows, { text: "", source: "runtime", status: null })).toHaveLength(
            2
        );
        expect(filterBucketRows(rows, { text: "", source: "static", status: null })).toHaveLength(
            1
        );
        expect(filterBucketRows(rows, { text: "", source: null, status: "pending" })).toHaveLength(
            1
        );
        expect(filterBucketRows(rows, { text: "LIDAR", source: null, status: null })).toHaveLength(
            2
        );
    });
});

describe("validation run", () => {
    it("knows when the run it started finished or was replaced", () => {
        expect(runFinished({ runId: "a", state: "running" }, "a")).toBe(false);
        expect(runFinished({ runId: "a", state: "passed" }, "a")).toBe(true);
        expect(runReplaced({ runId: "b", state: "running" }, "a")).toBe(true);
        expect(runReplaced(null, "a")).toBe(false);
    });
});

describe("inline checks", () => {
    it("mirror the API's input rules", () => {
        expect(bucketNameError("my.bucket")).toBeDefined();
        expect(bucketNameError("my-bucket-1")).toBeUndefined();
        expect(prefixError("a//b/")).toBeDefined();
        expect(prefixError("a/../b")).toBeDefined();
        expect(prefixError("scans/2027/")).toBeUndefined();
        expect(regionError("us-east-1")).toBeUndefined();
        expect(regionError("east")).toBeDefined();
        // With the deployment's Regions known, only one of them passes.
        expect(regionError("us-east-1", ["us-east-1", "eu-west-1"])).toBeUndefined();
        expect(regionError("ap-south-1", ["us-east-1", "eu-west-1"])).toBe(
            "Choose one of the Regions this deployment allows for run-time buckets."
        );
        expect(kmsKeyArnError("")).toBeUndefined();
        expect(kmsKeyArnError("arn:aws:kms:us-east-1:123456789012:alias/x")).toBeDefined();
        expect(databaseIdError("ab")).toBeDefined();
    });
});

describe("register request body", () => {
    const details = {
        ...EMPTY_DETAILS,
        bucketName: " scans ",
        bucketRegion: "us-east-1",
        settings: {
            ...EMPTY_DETAILS.settings,
            defaultSyncDatabaseId: "lidar",
            autoCreateDatabases: true,
        },
    };

    it("leaves the layout out by default, so a location registered before keeps its own", () => {
        expect(detailsError(details)).toBeUndefined();
        const body = registerBody(details);
        expect(body).not.toHaveProperty("assetLayout");
        expect(body).not.toHaveProperty("bucketKmsKeyArn");
        expect(body).toMatchObject({
            bucketName: "scans",
            baseAssetsPrefix: "/",
            autoCreateDatabases: true,
        });
    });

    it("sends no database auto-create with the {assetId} layout", () => {
        const body = registerBody({ ...details, layout: "{assetId}" });
        expect(body).toMatchObject({ assetLayout: "{assetId}", autoCreateDatabases: false });
    });
});

describe("edit request body", () => {
    it("sends only the fields that changed, and an empty key to remove the stored one", () => {
        const row = runtimeRow({
            defaultSyncDatabaseId: "lidar",
            bucketKmsKeyArn:
                "arn:aws:kms:us-east-1:123456789012:key/mrk-0123456789abcdef0123456789abcdef",
        });
        const before = settingsOf(row);
        expect(changedSettings(before, before)).toEqual({});
        expect(
            changedSettings(before, { ...before, bucketKmsKeyArn: "", tagSyncedObjects: false })
        ).toEqual({ bucketKmsKeyArn: "", tagSyncedObjects: false });
    });
});

describe("stepSegments", () => {
    const KEY = "arn:aws:kms:us-east-1:111122223333:key/0a1b2c3d-1111-4222-8333-444455556666";
    // The step texts the API words (backend common/bucketAccessPolicy.py), filled in.
    const STEPS: [string, string[]][] = [
        [
            "Read the bucket's current notification configuration: aws s3api get-bucket-notification-configuration --bucket team-data --expected-bucket-owner 111122223333 > notification.json",
            [
                "aws s3api get-bucket-notification-configuration --bucket team-data --expected-bucket-owner 111122223333 > notification.json",
            ],
        ],
        [
            "Write it back: aws s3api put-bucket-notification-configuration --bucket team-data --expected-bucket-owner 111122223333 --notification-configuration file://notification.json. The call replaces the whole notification configuration, so a file without the existing entries removes them.",
            [
                "aws s3api put-bucket-notification-configuration --bucket team-data --expected-bucket-owner 111122223333 --notification-configuration file://notification.json",
            ],
        ],
        [
            "Read the bucket's CORS rules: aws s3api get-bucket-cors --bucket team-data --expected-bucket-owner 111122223333 (NoSuchCORSConfiguration means there are none).",
            ["aws s3api get-bucket-cors --bucket team-data --expected-bucket-owner 111122223333"],
        ],
        [
            "Write it back: aws s3api put-bucket-policy --bucket team-data --expected-bucket-owner 111122223333 --policy file://policy.json",
            [
                "aws s3api put-bucket-policy --bucket team-data --expected-bucket-owner 111122223333 --policy file://policy.json",
            ],
        ],
        [
            `Read the key policy: aws kms get-key-policy --key-id ${KEY} --policy-name default --region us-east-1`,
            [`aws kms get-key-policy --key-id ${KEY} --policy-name default --region us-east-1`],
        ],
        ["Add the rule below to the CORSRules list and keep the rules it already holds.", []],
    ];

    it.each(STEPS)("sets the command of %s as code and keeps every word", (step, commands) => {
        const segments = stepSegments(step);
        expect(segments.map((segment) => segment.text).join("")).toBe(step);
        expect(
            segments.filter((segment) => segment.command).map((segment) => segment.text)
        ).toEqual(commands);
    });
});
