/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The reserved system identity. Internal Lambda cross-calls, system pipelines and seeded records act
 * as this user id, and the auth defaults seed a user-role row for it. Mirrored by SYSTEM_USER_ID in
 * backend/backend/common/constants.py -- keep the two identical (infra/test/platform/systemIdentity.test.ts).
 * The backend refuses this id, and spellings that read as it, as the identity of a person or API key.
 */
export const SYSTEM_USER_ID = "SYSTEM_USER";
