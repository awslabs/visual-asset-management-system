/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useState } from "react";
import { fetchDatabaseWithStatus } from "../services/APIService";

/**
 * Whether the API refused the read of one database: `GET /database/{databaseId}` answered 403 or 404.
 * The page then says the database does not exist or the role cannot read it, without saying which.
 * Any other answer (the database read, a network failure, a WAF block) is false, so the page shows
 * its content as before. False while the answer is pending, and when no database is named.
 */
export function useDatabaseUnreadable(databaseId?: string): boolean {
    const [databaseUnreadable, setDatabaseUnreadable] = useState(false);
    useEffect(() => {
        setDatabaseUnreadable(false);
        if (!databaseId) return;
        let cancelled = false;
        fetchDatabaseWithStatus({ databaseId }).then(([ok, , status]) => {
            if (!cancelled && !ok && (status === 403 || status === 404)) {
                setDatabaseUnreadable(true);
            }
        });
        return () => {
            cancelled = true;
        };
    }, [databaseId]);
    return databaseUnreadable;
}
