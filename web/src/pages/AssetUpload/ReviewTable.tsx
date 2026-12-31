/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import Table from "@cloudscape-design/components/table";
import Pagination from "@cloudscape-design/components/pagination";
import { UPLOAD_FORM_COPY } from "../../transfers/copy";

/**
 * A read-only table of the Review and Upload step with paging (#1528, owner UAT 2026-12-31): a list of
 * hundreds of metadata fields or linked assets shows one page of rows, with the count above it. It only
 * displays rows the wizard already holds. Cloudscape table and pagination, as the file list uses.
 */
function ReviewTable<T extends object>({
    rows,
    columns,
    ariaLabel,
    testId,
    pageSize = UPLOAD_FORM_COPY.reviewPageSize,
}: {
    rows: T[];
    columns: { id: string; header: string; cell: (row: T) => React.ReactNode }[];
    ariaLabel: string;
    testId: string;
    pageSize?: number;
}) {
    const [page, setPage] = useState(1);
    const pages = Math.max(1, Math.ceil(rows.length / pageSize));
    const current = Math.min(page, pages);
    const visible = rows.slice((current - 1) * pageSize, current * pageSize);
    return (
        <div className="flex flex-col gap-2" data-testid={testId}>
            <p className="m-0 text-sm text-text-secondary" data-testid={`${testId}-count`}>
                {UPLOAD_FORM_COPY.reviewCount(rows.length)}
            </p>
            <Table
                variant="embedded"
                ariaLabels={{ tableLabel: ariaLabel }}
                items={visible}
                columnDefinitions={columns.map((c) => ({ ...c, isRowHeader: false }))}
                pagination={
                    pages > 1 ? (
                        <Pagination
                            currentPageIndex={current}
                            pagesCount={pages}
                            onChange={({ detail }) => setPage(detail.currentPageIndex)}
                        />
                    ) : undefined
                }
            />
        </div>
    );
}

export default ReviewTable;
