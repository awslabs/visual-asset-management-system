/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Duration } from "aws-cdk-lib";

/**
 * How long AWS CloudFormation waits for a response from a deploy-time seed `AwsCustomResource` (the
 * DynamoDB rows written at deploy time) before it fails the resource. Longer than the provider
 * function's own timeout (two minutes by default, five for the feature-switch rows), so a slow call
 * still answers in time, and far shorter than the CloudFormation default of one hour, so a lost
 * response fails the stack operation within minutes.
 */
export const SEED_CUSTOM_RESOURCE_SERVICE_TIMEOUT = Duration.minutes(10);

/**
 * The creation and modification time the deploy-time seeds of the default roles, constraints and system
 * users carry (`createdOn`, `dateCreated`, `dateModified`).
 *
 * A seed built with the synth time made the template differ on every synth, so every deploy re-ran every
 * seed and wrote the defaults over what an administrator had changed. With a fixed value the template
 * changes only when the shipped defaults change, and only then does CloudFormation run the seeds again.
 *
 * When you change a seeded default (a role, a constraint, a system user row), set this to the date of
 * the change. `infra/test/auth/authDefaultsSeedDeterministic.test.ts` pins a SHA-256 of the seeded content
 * together with this value and fails until both are updated, so a change to the defaults cannot ship
 * without a new timestamp that makes the deployment write it.
 *
 * The two user-role rows (the `admin` role of SYSTEM_USER and of `app.adminUserId`) are the exception: they
 * are written only where the row does not exist or carries no listing key yet, so a change to their content
 * does not reach a deployment that already has them, whatever this value is.
 */
export const AUTH_DEFAULTS_SEED_TIMESTAMP = "2026-12-11T00:00:00.000Z";

/**
 * The time part of the listing key (`userListKey`, `<time>#<userId>`) of the two seeded user-role rows.
 *
 * Never change it, and do not tie it to `AUTH_DEFAULTS_SEED_TIMESTAMP`. The seed writes its row without
 * reading the user's other rows, which carry the key the user already has; a seed row written under a new
 * time would list the user twice. The user-role listing finds the seeded users by this value and moves
 * their rows onto one key, so `SEED_USER_LIST_KEY_TIME` in `backend/backend/common/userRoleListing.py`
 * carries the same value. `infra/test/auth/seedUserListKey.test.ts` pins both.
 */
export const SEED_USER_LIST_KEY_TIME = "2026-12-03T00:00:00.000Z";
