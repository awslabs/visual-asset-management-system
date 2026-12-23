/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import BucketManagementPage from "../features/buckets/components/BucketManagementPage";
import { BUCKET_MANAGEMENT_TITLE } from "../features/buckets/constants";
import { usePageTitle } from "../hooks/usePageTitle";

/**
 * The route shell of Bucket Management (`#/buckets/`, #1735): the page title, then the page itself,
 * which is built on the Tailwind + Radix kit (`features/buckets/`), as the orchestration shells are.
 */
const BucketManagement: React.FC = () => {
    usePageTitle(BUCKET_MANAGEMENT_TITLE);
    return <BucketManagementPage />;
};

export default BucketManagement;
