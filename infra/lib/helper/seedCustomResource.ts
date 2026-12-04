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
 */
export const AUTH_DEFAULTS_SEED_TIMESTAMP = "2026-12-03T00:00:00.000Z";
