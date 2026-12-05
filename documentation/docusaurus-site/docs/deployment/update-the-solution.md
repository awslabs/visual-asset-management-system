# Update the solution

This page describes how to apply updates to an existing VAMS deployment, including standard in-place updates, A/B deployment strategies for major changes, and version-specific migration steps.

## Update methods

VAMS supports two update methods depending on the scope of changes being applied.

| Method              | Use case                                                                                                          | Downtime                                                 |
| ------------------- | ----------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| **In-place update** | Minor updates, bug fixes, feature additions within the same major version.                                        | Minimal (during AWS CloudFormation changeset execution). |
| **A/B deployment**  | Major version upgrades, KMS key changes, distribution type changes (Amazon CloudFront to ALB), region migrations. | Moderate (during data migration and DNS switchover).     |

## Pre-update checklist

Complete the following steps before applying any update.

:::danger[Always back up your data before updating]
VAMS uses `RemovalPolicy.RETAIN` on Amazon DynamoDB tables. An update that replaces a table therefore does **not** delete its data — AWS CloudFormation creates a new, empty table and orphans the old one, which keeps its original auto-generated name and continues to accrue storage charges. The application comes up with no data while the data still exists in the retained table, so the symptom looks like data loss even though nothing was deleted.

Back up before updating, and if an update replaces a table, locate the orphaned table (it is not listed in the updated stack's resources) and either migrate its contents into the new table or delete it once you no longer need it. See [Uninstall the solution](uninstall.md#step-3-delete-dynamodb-tables) for how VAMS tables are named and listed.
:::

1. **Review the changelog.** Read the [CHANGELOG.md](https://github.com/awslabs/visual-asset-management-system/blob/main/CHANGELOG.md) for breaking changes, required migration scripts, and known issues for the target version.

2. **Back up DynamoDB tables.** Export critical tables using AWS Backup or on-demand exports:

    ```bash
    # Export a table to Amazon S3 using point-in-time export
    aws dynamodb export-table-to-point-in-time \
        --table-arn arn:<PARTITION>:dynamodb:<REGION>:<ACCOUNT_ID>:table/<TABLE_NAME> \
        --s3-bucket <BACKUP_BUCKET> \
        --s3-prefix vams-backup/$(date +%Y%m%d) \
        --export-format DYNAMODB_JSON
    ```

    Substitute `<PARTITION>` with the partition the deployment runs in: `aws` for commercial Regions,
    `aws-us-gov` for AWS GovCloud (US), or `aws-eusc` for the AWS European Sovereign Cloud.

3. **Back up S3 buckets.** Sync asset buckets to a backup location:

    ```bash
    aws s3 sync s3://<ASSET_BUCKET> s3://<BACKUP_BUCKET>/asset-backup/ \
        --profile <PROFILE>
    ```

4. **Record current stack outputs.** Save existing CloudFormation outputs for reference and potential rollback:

    ```bash
    aws cloudformation describe-stacks \
        --stack-name <VAMS_STACK_NAME> \
        --query 'Stacks[0].Outputs' \
        --output json > stack-outputs-backup.json
    ```

5. **Test in a non-production environment.** Deploy the update to a test stack first and validate functionality before applying to production.

## In-place update

Use this method for minor updates and configuration changes within the same major version.

### Step 1: Pull the latest code

```bash
git fetch --all --tags
git checkout tags/<TARGET_VERSION>
```

### Step 2: Install dependencies

```bash
cd web && npm install && npm run build && cd ..
cd infra && npm install && cd ..
```

### Step 3: Update configuration

Review and update `infra/config/config.json` (or the file the deployment selects with `-c configFile=<name>`) with any new configuration fields introduced in the target version. New configuration fields are typically backward-compatible and receive defaults, but review the changelog for required changes.

### Step 4: Deploy the update

```bash
cd infra
npx cdk deploy --all --require-approval never
```

If the deployment was made with `-c configFile=<name>`, pass the same parameter to this command and to `npx cdk diff`; without it they target the stacks named in `config.json`.

AWS CDK creates a CloudFormation changeset and applies only the modified resources. Resources that have not changed are left untouched.

:::info[Changeset behavior]
CloudFormation changesets update, replace, or delete resources based on the type of change. Property updates that require replacement (such as changing a DynamoDB table's partition key) result in the old resource being deleted and a new one created. Review the `cdk diff` output before deploying to understand which resources will be affected.

```bash
npx cdk diff
```

:::

:::warning[Default roles and constraints are overwritten on every deployment]
The seeded authorization defaults are an exception to the "unchanged resources are left untouched" rule
above. Every deployment — in-place or A/B — writes them back to Amazon DynamoDB, replacing each record in
full and re-creating any that were deleted. This is intentional: read-only role constraints are added and
adjusted between releases, and re-seeding is how an existing deployment receives those changes without a
migration step.

The records rewritten on every deployment are:

-   The `admin` and `basicReadOnly` role definitions, including their `mfaRequired` setting.
-   The `admin` role assignments for `app.adminUserId` and the reserved `SYSTEM_USER` identity.
-   Every default constraint — those with an id beginning `initial_admin_` or `initial_basicro_`.
-   The user records for `app.adminUserId` (with `app.adminEmailAddress`) and `SYSTEM_USER`.

Because each record is replaced in full, **any hand-edit to a default role, one of its constraints, or a
seeded user record is lost on the next deployment**, including attributes added to it and an
`mfaRequired` value changed through the web interface. Customize permissions in a separate role carrying
its own constraints rather than by editing a default one; roles, user-role assignments, and constraints
created through the web interface, the API, or the CLI are not touched by a deployment. See
[Permissions model](../concepts/permissions-model.md) for the constraint structure.
:::

:::info[Default metadata schemas are refreshed only while unedited]
The default metadata schemas (`app.metadataSchema.autoLoadDefault*`) are not rewritten unconditionally. A deployment refreshes a default schema only while no user has edited it; a default edited or disabled through the web interface, the API, or the CLI keeps its changes. Setting a flag to `false` leaves its schema in place, and a deleted default stays deleted until its seed resource is created again (after a deployment with its flag `false` and the next with it `true`, or after a change to an earlier `autoLoadDefault*` flag, because the seed resources are numbered by position). A replaced metadata schema table starts with no defaults. When a release adds a field to a default schema, its release notes name the schema ID and the field; if you edited that schema, add the field in the **Metadata Schema** page or with `vamscli metadata-schema update`, sending the full field list.
:::

:::danger[With Amazon Cognito, do not change `app.adminUserId` or `app.adminEmailAddress` after the first deployment]
The seeded Amazon Cognito administrator is an `AWS::Cognito::UserPoolUser` whose `Username`,
`UserPoolId`, `UserAttributes` and `DesiredDeliveryMediums` are all **Update-requires-Replacement**.
Editing either value therefore does not rename the account — AWS CloudFormation creates a new user and
deletes the old one. Which of two outcomes you get depends only on whether the new username already
exists in the pool:

-   **The new username does not exist.** The deployment **succeeds** and the new administrator is created.
    The previous identity is **retained** rather than deleted — the user carries a `Retain` replacement
    policy — so you can still sign in as it, but it is no longer managed by AWS CloudFormation and will
    not be removed when the stack is deleted. Review it and delete it by hand once the new administrator
    is working. Any `userRoles` rows keyed to the old username continue to apply to it and not to the new
    one.
-   **The new username already exists** (created by hand, or equal to another operator's account). The
    replacement's create step fails with `AlreadyExists`, the nested authorization stack fails, and the
    **whole core stack rolls back** — roughly 15 minutes, across every nested stack.

Synthesis cannot detect that either value has _changed_, because it has no view of what is deployed. It
does reject a username Amazon Cognito itself would refuse (whitespace, or over 128 characters), so that
failure arrives as a configuration message rather than as a rolled-back deployment.

Treat both values as fixed for the life of the deployment. To change who administers VAMS, leave the
seeded account alone and grant the `admin` role to another user through the web interface, the API, or
the CLI — those assignments are not overwritten by a deployment.

If the values in your configuration file have already drifted from the deployed stack (for example a
configuration copied between environments), read the deployed value back before deploying and restore
it:

```bash
aws cognito-idp list-users --user-pool-id <pool-id> \
  --query "Users[].Username" --output text
```

This behaviour is not specific to any one release; it has always been how the resource is declared.
:::

:::warning[Built-in pipelines and workflows are re-registered from the CDK schema]
Each built-in pipeline ships a `vamsSchema` bundle — a pipeline definition, an optional workflow with its
triggers, and its templates — that the deployment uploads and registers through an AWS CloudFormation
custom resource. A hash of the bundle's files and of the deploy-time values injected into it is a property of that
resource, so the registration re-runs whenever a release revises the built-in or the resources it points
at change. The definitions are owned by the schema, not by the deployment's database, and a re-registration
replaces them.

A re-registration rewrites, for the ids the bundle names:

-   **The pipeline** — name, category, description, execution configuration and `systemConfig`, and it is
    written back as **enabled and unarchived**.
-   **The workflow** — name, category, description, referenced pipelines, sub-dashboard URL and
    `systemConfig`, also **enabled and unarchived**. Its AWS Step Functions state machine is regenerated.
-   **Each template the bundle ships** — name, description, configuration format and body, web form,
    custom-edit flag, input instructions, `systemConfig` overrides, the `isDefault` flag, and the tag
    schema when the bundle declares one. A shipped template that is the bundle's default reclaims that
    designation from whichever template held it.
-   **Each trigger the bundle declares**, matched by trigger type — its input-file filters, default
    templates, and `enabled` flag, which comes from `autoRegisterAutoTriggerOnFileUpload` when the
    deployment sets it.

A re-registration does **not** touch execution history or the outputs of past runs, pipelines and workflows
you created, templates and additional triggers you added under identifiers of your own, or the
`dateCreated` and `createdBy` provenance of the built-in's records; the rewritten records are attributed to
`SYSTEM_USER` as their modifier.

The consequence to plan around is that **a built-in disabled or archived in the web interface returns
enabled**, and that no line in the deployment output flags a replaced change — the custom resource reports
only what it registered. Turn a built-in off through the deployment configuration instead: setting its
`autoRegisterWithVAMS` to `false` removes the registration and archives the pipeline and workflow, and
`autoRegisterAutoTriggerOnFileUpload` controls whether its file-upload trigger fires. See
[Pipelines and workflows](../concepts/pipelines-and-workflows.md#global-pipelines-versus-database-specific-pipelines).
:::

### Step 5: Post-update verification

1. Confirm the stack deployed successfully in the AWS CloudFormation console.
2. Navigate to the VAMS web interface and verify login and basic operations.
3. Check Amazon CloudWatch Logs for Lambda function errors.
4. If Amazon OpenSearch Service is enabled and the update requires reindexing, set `app.openSearch.reindexOnCdkDeploy` to `true` in `config.json` and redeploy, or run the reindex utility manually.

## A/B deployment

Use A/B deployment when the update involves changes that cannot be safely applied through a CloudFormation changeset. This method deploys a parallel VAMS stack, migrates data, and then decommissions the original stack.

### When to use A/B deployment

-   Major version upgrades with breaking DynamoDB schema changes.
-   Changing the KMS CMK encryption key.
-   Switching distribution type between Amazon CloudFront and Application Load Balancer (ALB).
-   Migrating the deployment to a different AWS Region within the same account.

### A/B deployment steps

1. **Deploy Stack B.** Use a different `baseStackName` for the new deployment. Keeping it in its own file (for example `infra/config/config.stackb.json`) leaves Stack A's `config.json` unchanged; see [Selecting the configuration file](configuration-reference.md#selecting-the-configuration-file).

2. **Redirect traffic.** Update DNS records to point to a temporary maintenance page.

3. **Deploy the new stack.**

    ```bash
    cd infra
    npx cdk deploy --all --require-approval never -c configFile=config.stackb.json
    ```

4. **Migrate DynamoDB data.** VAMS does not ship a Stack A to Stack B table copy script. Copy each Amazon DynamoDB table from Stack A into the matching table in Stack B with the tooling of your choice -- an AWS Glue job, an AWS Database Migration Service task, or a scan-and-batch-write script built on the AWS SDK. Both stacks publish their table names as AWS Systems Manager Parameter Store parameters under the prefix in the `ResourceNamesSSMParamPrefixOutput` CloudFormation output, so the source and destination names can be read from there instead of the console:

    ```bash
    aws ssm get-parameters-by-path --recursive \
      --path "<ResourceNamesSSMParamPrefixOutput>/dynamoTables" \
      --query 'Parameters[].[Name,Value]' --output table
    ```

    Copy the tables with Stack B's data tier idle. Most Stack B tables are empty until the copy writes them, so no key collides there. Six are not: Stack B's own deployment writes them before any copy and rewrites those rows on every deploy. Do not copy `appFeatureEnabledStorage` -- it holds Stack B's feature switches, derived from Stack B's configuration, and a copy would replace them with Stack A's until the next deploy. `rolesStorage` (the `admin` and `basicReadOnly` roles), `constraintsStorage` (the `initial_admin_*` and `initial_basicro_*` constraints), `userStorage` and `userRolesStorage` (the `SYSTEM_USER` and `app.adminUserId` records and their `admin` role assignments) carry the deployment's bootstrap rows, and `metadataSchemaStorageV2` carries the default schemas when an `app.metadataSchema.autoLoad*` flag is on; copy those five with a writer that overwrites or skips an existing key rather than one that requires an empty destination.

    If Stack B is a newer VAMS version than Stack A, copy the tables first and then run the same-stack upgrade scripts for each version step against Stack B (see [Version-specific migration instructions](#version-specific-migration-instructions)); the per-version `run_migration.sh` / `run_migration.ps1` scripts under `infra/deploymentDataMigration/` transform the schema in place and do not copy between stacks.

    **Stack B's own deploy marks its asset location index ready** (v2.7 and later). Its asset table was new and empty, so the deploy wrote the index completion marker before any row was copied in. Rows copied from a stack that never ran the index backfill carry no `locationBucket` or `locationKey`, and with the marker set no index read finds them: the reindex walks enumerate their files for no asset, and a file written into one of their locations is not attributed to it. After copying the asset table, run the v2.6 to v2.7 migration's `assetLocationIndex` step against Stack B, whatever the two versions, before step 5 and before any reindex. Use a migration config whose `resource_names_ssm_param_prefix` is Stack B's `ResourceNamesSSMParamPrefixOutput`. The step writes the attributes on every copied row that lacks them or carries different ones, then rewrites the marker with its real counts:

    ```bash
    cd infra/deploymentDataMigration/v2.6_to_v2.7/upgrade
    python v2.6_to_v2.7_migration.py --config stackb_migration_config.json --steps assetLocationIndex
    python v2.6_to_v2.7_migration.py --config stackb_migration_config.json --execute --steps assetLocationIndex
    ```

    The first command is a dry run. Set `dry_run` to `false` in the config before the second.

5. **Migrate S3 data.** Sync asset buckets from Stack A to Stack B:

    ```bash
    aws s3 sync s3://<STACK_A_ASSET_BUCKET> s3://<STACK_B_ASSET_BUCKET>
    aws s3 sync s3://<STACK_A_AUXILIARY_BUCKET> s3://<STACK_B_AUXILIARY_BUCKET>
    ```

6. **Migrate users.** If using Amazon Cognito, manually recreate users in the new user pool. Password resets may be required.

7. **Validate Stack B.** Test all VAMS functionality with the migrated data.

8. **Switch DNS.** Update DNS records to point to Stack B endpoints.

9. **Decommission Stack A.** After confirming Stack B is stable, destroy Stack A following the [uninstall procedure](uninstall.md).

:::warning[ALB deployment consideration]
When using the ALB configuration, the web application S3 bucket is named after the domain. This creates a naming conflict during A/B deployment. You must delete the web app bucket from Stack A before deploying Stack B with the same domain, then restore the bucket contents after deployment.
:::

## Version-specific migration instructions

Each major version upgrade may require data migration scripts to transform DynamoDB schemas or reindex Amazon OpenSearch Service. The following sections document required migrations for each version path.

### v2.2 to v2.3

**Breaking changes:**

-   API Gateway authorizers replaced with custom Lambda authorizers.
-   AWS Batch Fargate CDK construct naming changed for pipeline stacks.
-   Amazon OpenSearch Service indexes replaced with new dual-index schema (assets and files).

**Required migration steps:**

1. Deploy the v2.3 CDK stack.
2. Run the OpenSearch reindex script to populate the new indexes:

    ```bash
    cd infra/deploymentDataMigration/v2.2_to_v2.3/upgrade
    ```

3. Optionally disable and re-enable batch pipelines if experiencing CDK deployment errors with Amazon Elastic Container Service (Amazon ECS) Fargate constructs.

:::note
If Lambda functions behind a VPC were broken in v2.2, this version restores VPC support. However, MFA for roles is not supported when all Lambda functions are behind a VPC with Amazon Cognito enabled.
:::

### v2.3 to v2.4

**Breaking changes:**

-   Permission constraints migrated to a dedicated DynamoDB table (no longer shared with auth entities).
-   Metadata and metadata schema DynamoDB tables replaced with new tables supporting multi-entity types.
-   Amazon OpenSearch Service index schemas changed for `MD_` and `AB_` fields (now flat objects).

**Required migration steps:**

1.  Deploy the v2.4 CDK stack. Default admin and read-only constraints are re-created automatically.

2.  Navigate to the migration scripts directory:

    ```bash
    cd infra/deploymentDataMigration/v2.3_to_v2.4/upgrade
    ```

3.  Copy and configure the migration configuration file:

    ```bash
    cp v2.3_to_v2.4_migration_config.json my_migration_config.json
    ```

4.  Update the configuration file with your DynamoDB table names. Retrieve table names from CloudFormation outputs:

    ```bash
    aws cloudformation describe-stacks --stack-name <VAMS_STACK_NAME> \
        --query 'Stacks[0].Outputs[?contains(OutputKey, `Table`)].{Key:OutputKey,Value:OutputValue}' \
        --output table
    ```

5.  Run the migration:

    **Linux / macOS**

    ```bash
    chmod +x run_migration.sh
    ./run_migration.sh my_migration_config.json
    ```

    **Windows**

    ```powershell
    .\run_migration.ps1 my_migration_config.json
    ```

6.  The migration performs the following operations:
    -   Migrates metadata from the old table to the new multi-entity metadata tables.
    -   Migrates metadata schemas to the new schema table with support for multiple entity types.
    -   Migrates permission constraints from the auth entities table to the dedicated constraints table.
    -   Reindexes Amazon OpenSearch Service with the new field schemas.

### v2.4 to v2.5

**Breaking changes:**

-   Asset version DynamoDB tables restructured with `databaseId`-prefixed composite keys to prevent cross-database collisions.
-   Website overhauled with Vite build framework, AWS Amplify v6, and dark/light theme support (may cause merge conflicts for forked repositories).

**Required migration steps:**

1.  Deploy the v2.5 CDK stack. The new V2 tables are created alongside the existing V1 tables.

2.  Navigate to the migration scripts directory:

    ```bash
    cd infra/deploymentDataMigration/v2.4_to_v2.5/upgrade
    ```

3.  Copy and configure the migration configuration file:

    ```bash
    cp v2.4_to_v2.5_migration_config.json my_migration_config.json
    ```

4.  Update the configuration file with your DynamoDB table names. The migration requires these tables:

    | Table                                   | Purpose                                               |
    | --------------------------------------- | ----------------------------------------------------- |
    | `AssetStorageTable`                     | Lookup source for `assetId` to `databaseId` mapping.  |
    | `AssetVersionsStorageTable`             | V1 source for asset versions.                         |
    | `AssetVersionsStorageTableV2`           | V2 destination for asset versions.                    |
    | `AssetFileVersionsStorageTable`         | V1 source for asset file versions.                    |
    | `AssetFileVersionsStorageTableV2`       | V2 destination for asset file versions.               |
    | `AssetFileMetadataVersionsStorageTable` | In-place backfill for new `databaseId:assetId` field. |

5.  Run the migration:

    **Linux / macOS**

    ```bash
    chmod +x run_migration.sh
    ./run_migration.sh my_migration_config.json
    ```

    **Windows**

    ```powershell
    .\run_migration.ps1 my_migration_config.json
    ```

6.  The migration performs five phases:
    -   **Phase 1:** Builds a lookup cache by scanning the asset storage table for `assetId` to `databaseId` mappings.
    -   **Phase 2:** Migrates asset versions from V1 to V2 with transformed key schema (`assetId` becomes `databaseId:assetId`).
    -   **Phase 3:** Migrates asset file versions from V1 to V2 with transformed key schema.
    -   **Phase 4:** Backfills the `databaseId:assetId` field on existing asset file metadata version records for the new Global Secondary Index (GSI).
    -   **Phase 5:** Verifies record counts and key structure integrity between V1 and V2 tables.

:::tip[IAM permissions for migration]
The migration requires `dynamodb:Scan` on source tables, `dynamodb:BatchWriteItem` on V2 destination tables, and `dynamodb:UpdateItem` on the metadata versions table. See the [v2.4 to v2.5 migration README](https://github.com/awslabs/visual-asset-management-system/blob/main/infra/deploymentDataMigration/v2.4_to_v2.5/upgrade/v2.4_to_v2.5_migration_README.md) for the full IAM policy.
:::

### v2.5 to v2.6

:::info[Custom pipelines need code changes as well]
The migration steps below move stored pipeline and workflow **definitions** onto the new data model. They
cannot update the **code** of a pipeline you wrote yourself: v2.6 delivers inputs through a manifest
rather than on the payload, expects asynchronous pipelines to return a task token, and expects a pipeline
to register its sub-processes and logs so aborts and log retrieval work. See
[Migrating custom pipelines from v2.5 to v2.6](../pipelines/migrating-pipelines-v25-to-v26.md) for the
porting order and checklist. Deployments that run only VAMS built-in pipelines need nothing beyond the
steps here.
:::

**Breaking changes:**

-   The backend API moves from API Gateway HTTP API (v2) to REST API (v1), served under a stage path (default `/api`). The API Gateway identifier and invoke URL change on deployment. **Any client registered directly against the old API Gateway endpoint URL must be re-setup against the new endpoint** — re-run `vamscli setup` for the CLI, and update any external integrations or scripts that stored the API base URL. The web application reads the API base URL at runtime and keeps working. Every VAMS CLI profile stores the API Gateway URL it was set up against, including a profile set up through the CloudFront or ALB URL, so re-run `vamscli setup <BASE_URL> --force` for each profile. See [API Gateway REST API endpoint change](#api-gateway-rest-api-endpoint-change).
-   **Externally registered pipelines do not run unchanged.** The workflow, pipeline, and execution overhaul changes three things a pipeline depends on: it reads its inputs from a resolved manifest rather than from the invocation payload, an asynchronous pipeline returns a Step Functions task token for the workflow to advance past it, and it registers its sub-processes and log locations so abort and log retrieval reach them. Registration itself also moves — a definition is declared in a file-based `vamsSchema` bundle imported through the schema importer, and a pipeline is referenced by composite `pipelineDatabaseId:pipelineId`. The migration steps below reshape stored **definitions**; they cannot change a pipeline's **code**. Port every externally maintained pipeline with [Migrating custom pipelines from v2.5 to v2.6](../pipelines/migrating-pipelines-v25-to-v26.md). Deployments running only VAMS built-in pipelines need nothing beyond the steps here.
    -   **Three API routes are removed, and any direct API client must be repointed.** `PUT /pipelines` (create a pipeline) is replaced by `POST /database/{databaseId}/pipelines`; `PUT /workflows` (create a workflow) by `POST /database/{databaseId}/workflows`; and `POST /database/{databaseId}/assets/{assetId}/workflows/{workflowId}` (run a workflow against one asset) by `POST /workflows/{workflowDatabaseId}/{workflowId}/execute`, which is asset-less and takes an input-file array plus an output-target asset instead of a path-bound asset. The bare `/pipelines` and `/workflows` paths serve `GET` only. A removed route is absent from the API's OpenAPI spec, so a call to it is rejected by the authorizer with a **`403`** rather than a `404` — this affects scripts, CI jobs, and home-built clients even when the deployment runs no custom pipeline code.
-   **Role constraints that reference the `pipeline` criteria field `pipelineType` are no longer enforced as written.** `pipelineType` is not part of the `pipeline` constraint field set in v2.6, and a criterion naming a field VAMS does not recognize is dropped when the permission policy is compiled. For an already-stored constraint the drop is silent: stored constraints are not re-validated, so no error and no warning reaches the administrator. Because a constraint's criteria are combined with AND, dropping the criterion from an **allow** rule removes a restriction and **widens** the pipelines the role can reach. Every stored constraint must be audited and re-authored against `category` before upgrading; no migration step rewrites constraints. See [Permission constraint audit for `pipelineType`](#permission-constraint-audit-for-pipelinetype).
-   **External asset buckets now require an explicit default, and a `createNewBucket: false` configuration that was valid in v2.5 fails `cdk synth`.** One bucket across the deployment holds all pipeline template bodies and execution run I/O, and `app.assetBuckets.externalAssetBuckets[].isDefault` is what names it. When `app.assetBuckets.createNewBucket` is `false`, exactly one external entry must set `isDefault: true`; at most one may set it in any configuration. v2.5 only required that `externalAssetBuckets` be non-empty when no bucket was created, so an external-bucket-only configuration carries no `isDefault` key and now throws at configuration validation. The error names the field, so recovery is a one-line edit. See the [external asset bucket object](configuration-reference.md#external-asset-bucket-object).
-   `app.pipelines.usePreviewPcPotreeViewer.sqsAutoRunOnAssetModified` is removed, along with the identically named key under `app.pipelines.useSplatToolbox`. Configuration validation ignores an unrecognized key rather than rejecting it, so a stale entry left in `config.json` raises no error at synth or deploy, and the automatic re-run of the Potree point cloud conversion on asset modification simply stops. There is no replacement under the v2.6 trigger model: `fileUpload` is the only trigger type, so a workflow fires when a matching file is uploaded and not when an existing asset is edited.
-   New OpenSearch index names: `vams-assets-v3` and `vams-files-v3`. The new mapping adds a `geo_MD_location` field of type `geo_shape` that powers the new geospatial search filter and map view. The previous v2 indexes are abandoned and remain in OpenSearch until you delete them manually.
-   Provisioned OpenSearch domains are upgraded from engine version 2.7 to 3.5. Serverless collections are reworked separately (see below).
-   OpenSearch Serverless collections are reshaped onto a next-generation collection group with new `app.openSearch.useServerless` settings (`nextGen`, `allowPublic`, `enableStandbyReplicas`, and configurable OCU capacity). The collection cannot be updated in place — it must be removed and re-created, then reindexed. See [OpenSearch Serverless next-gen upgrade](#opensearch-serverless-next-gen-upgrade).
-   **`app.openSearch.useServerless.allowPublic` is new and defaults to `true`, which fails configuration validation on a fully VPC-isolated deployment.** A `config.json` carrying no `allowPublic` key resolves to a public collection, and a deployment with both `app.useGlobalVpc.enabled` and `app.useGlobalVpc.useForAllLambdas` set to `true` then throws at `cdk synth`, because an all-Lambdas-in-VPC deployment cannot reach a public collection. Set `allowPublic` to `false` — that is the setting which reproduces the v2.5 private-collection behavior for this topology, where the collection was placed behind a VPC endpoint automatically.
-   The VPC is no longer enabled automatically. If a feature that requires a VPC (ALB, OpenSearch Provisioned, or any container-based pipeline) is enabled while `app.useGlobalVpc.enabled` is `false`, the deployment now fails configuration validation with an error that lists the offending features, rather than silently turning the VPC on. See [VPC is now required for certain features](#vpc-is-now-required-for-certain-features).
-   Provisioned OpenSearch `availabilityZoneCount` now defaults to `2`, and the VPC is built with exactly that many Availability Zones. Earlier releases always built the VPC across 3 Availability Zones for provisioned OpenSearch even though the domain only used 2, so on upgrade the previously-unused third AZ subnet is removed (a VPC downgrade). See [OpenSearch Provisioned Availability Zone count downgrade](#opensearch-provisioned-availability-zone-count-downgrade).
-   **AWS WAF changes from count-only monitoring to enforcement on a deployment with `app.useWaf` enabled.** v2.5 ran the AWS Common Rule Set in `count` mode, recording matches without rejecting them. The three rule groups now declared in `infra/config/policy/wafPolicyConfig.json` — Common Rule Set, Known Bad Inputs, and Amazon IP Reputation List — are in block mode. A request that previously only incremented a counter is answered **`403` by AWS WAF before it reaches the authorizer or any Lambda function**, so it produces no VAMS log entry to correlate with the upgrade. Two Common Rule Set rules are already overridden back to `count` because VAMS traffic trips them: `SizeRestrictions_BODY` for multi-part upload bodies, and `SizeRestrictions_QUERYSTRING` for the presigned URL the SuperSplat viewer passes in its `?load=` parameter. Review the AWS WAF blocked-request metrics after upgrading; set `"block": false` on a group in that file to return it to monitor mode, or remove the file to restore count-only behavior.
-   GPU pipeline AWS Batch compute environments move to the Amazon Linux 2023 NVIDIA-accelerated AMI (`ECS_AL2023_NVIDIA`). AWS Batch blocks creation of new Amazon ECS compute environments that use Batch-provided Amazon Linux 2 AMIs, so earlier image types fail on a new deployment. This affects the Gaussian Splat Toolbox, NVIDIA Cosmos (Predict, Reason, Transfer), Cosmos 3, GR00T, and Isaac Lab pipelines. **Each affected GPU compute environment is replaced on upgrade**, so drain or wait for in-flight GPU pipeline jobs before deploying. All supported GPU instance families (G5, G6, G6E, P4DE, P5, P5E) work with this AMI; the `P3` and `G3` families are not supported by it.

**Required migration steps:**

1.  Deploy the v2.6 CDK stack. The schema-deploy custom resource creates the empty v3 indexes; the v2 indexes are left in place but unreferenced.

2.  Navigate to the migration scripts directory:

    ```bash
    cd infra/deploymentDataMigration/v2.5_to_v2.6/upgrade
    ```

3.  Copy and configure the migration configuration file:

    ```bash
    cp v2.5_to_v2.6_migration_config.json my_migration_config.json
    ```

4.  Set `resource_names_ssm_param_prefix` in the config to the value of the CloudFormation output `ResourceNamesSSMParamPrefixOutput` from your stack, and set `aws_region` (and `aws_profile` if needed):

    ```bash
    aws cloudformation describe-stacks --stack-name your-vams-stack \
      --query 'Stacks[0].Outputs[?OutputKey==`ResourceNamesSSMParamPrefixOutput`].OutputValue' \
      --output text
    ```

    The reindexer Lambda function name is then resolved automatically from the deployment's SSM Parameter Store resource-name parameters (requires `ssm:GetParametersByPath` on the prefix). To skip or override the lookup, set `reindexer_function_name` explicitly to the value of the CloudFormation output `OpenSearchReindexerFunctionNameOutput` instead.

5.  Do a dry run first. Each step reports the rows it would write without writing them.

    **Linux / macOS**

    ```bash
    chmod +x run_migration.sh
    ./run_migration.sh my_migration_config.json --dry-run
    ```

    **Windows**

    ```powershell
    .\run_migration.ps1 -ConfigFile my_migration_config.json -DryRun
    ```

    A dry run reports zero rows for any step whose source rows are absent or already migrated, so a zero-row result on its own is not evidence that the step is configured correctly. Read the per-step counts against what the deployment actually holds.

6.  Run the migration:

    **Linux / macOS**

    ```bash
    ./run_migration.sh my_migration_config.json
    ```

    **Windows**

    ```powershell
    .\run_migration.ps1 -ConfigFile my_migration_config.json
    ```

7.  The migration runs seven independent steps in the order below. `--steps` selects a single step; the default (`all`) runs every one.

    | Step                            | `--steps` value               | What it does                                                                                                                                                                                                                                                                                          |
    | ------------------------------- | ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
    | OpenSearch reindex              | `reindex`                     | Invokes the deployed reindexer Lambda, which re-publishes every asset record so the asset indexer writes into `vams-assets-v3` (including the new `geo_MD_location` field), lists every asset bucket and re-publishes file events into `vams-files-v3`, and returns aggregate success/failure counts. |
    | Asset history backfill          | `assetHistory`                | Backfills the new asset history table from existing asset and version records — a `create` record from each asset's v0 version, plus `archive`/`unarchive` records inferred from the asset's archive fields.                                                                                          |
    | Workflow executions overhaul    | `workflowExecutions`          | Reshapes legacy workflow execution rows into the V2 workflow-keyed tables (main record, workflow inputs, per-pipeline execution records, and input files). The V1 table is never modified.                                                                                                            |
    | Auxiliary preview relocation    | `auxPreviewRelocation`        | Moves auxiliary-bucket preview and viewer objects to the database-scoped per-file layout by copying each object to its new key and then deleting the old one. Previews are unavailable between the deploy and this step.                                                                              |
    | Pipeline + workflow definitions | `pipelineWorkflowDefinitions` | Migrates user-database pipeline and workflow definitions from the V1 tables to the V2 tables, preserving each pipeline's parameters as a `migrated-default` template. Shipped `GLOBAL` built-ins are skipped.                                                                                         |
    | Global-list partition backfill  | `globalListBackfill`          | Stamps the `allListPartition` attribute on V2 pipeline, workflow, and execution rows that predate it, so the cross-database "all pipelines / workflows / executions" lists return them.                                                                                                               |
    | Tags namespacing                | `tagsNamespacing`             | Copies every legacy tag and tag type into the V2 composite-key tables under the `GLOBAL` partition. Asset tag lists are unchanged.                                                                                                                                                                    |

:::danger[Run the pipeline and workflow definition step once per upgrade]
`pipelineWorkflowDefinitions` is the one step that is not safe to repeat. Its V2 rows are keyed by the same `(databaseId, pipelineId/workflowId)` as the V1 source, and the overwrite is **unconditional**: a second run replaces each migrated pipeline, workflow, and `migrated-default` template with the V1-derived record, discarding every edit made since the first run — renames, archive flags, and template bodies included. Nothing reports the loss.

Run it once as part of the upgrade. If a later run is needed to pick up definitions added afterwards, restrict it to the specific rows you intend to reset, and expect to re-apply any edits to rows it touches. The other six steps are safe to repeat: `reindex` rewrites documents from the live source records, `assetHistory` and `workflowExecutions` use deterministic record IDs and overwrite with the same values, `auxPreviewRelocation` skips objects already in the new layout, and `globalListBackfill` and `tagsNamespacing` write under a condition expression that skips rows already present.
:::

:::note[`--clear-indexes` defaults to false]
The v3 indexes are empty after the v2.6 CDK deploy, so the first migration run never needs to clear them. Pass `--clear-indexes` only if a previous run partially populated v3 and you want to start clean.
:::

:::warning[The reindex is what backfills the record-type discriminator — do not skip it]
v2.6 renames the OpenSearch record-type discriminator to `str_rectype` and sets it on every document
write. Because it is set on WRITE, a document indexed before the upgrade does not acquire it just by
deploying: `app.openSearch.reindexOnCdkDeploy` is `false` by default and a deployment does not replay
indexing. Any search that filters on the discriminator therefore returns nothing for pre-upgrade
content until the reindex has run.

The `reindex` step above is the backfill. It repopulates both v3 indexes from DynamoDB and Amazon S3
through the current indexers, so every live asset and file document is rewritten with the field. No
separate command is needed — it is part of the default run, and can be run alone:

```bash
python v2.5_to_v2.6_migration.py --config my_migration_config.json --steps reindex
```

Two things to expect afterwards:

-   **The first search immediately after a large reindex can return a 500.** OpenSearch Serverless is
    still settling; retry after about 30 seconds. It is not a failed migration.
-   **Documents whose source no longer exists are not rewritten.** A reindex repopulates from live
    DynamoDB and S3 records, so a stale document left by an asset or file deleted earlier keeps its
    pre-upgrade shape indefinitely. Those documents are unreachable through any live-entity read. To
    clear them out as well, re-run the step with `--clear-indexes`, which empties v3 before
    repopulating.
    :::

:::note[Tag namespacing migration]
v2.6 adds per-database tag namespacing, backed by the new composite-key `TagStorageTableV2` and `TagTypeStorageTableV2` DynamoDB tables (the former single-key `TagStorageTable`/`TagTypeStorageTable` are retained as legacy migration sources). The default migration run above includes the `tagsNamespacing` step, which copies every existing tag and tag type into the new tables under the `GLOBAL` partition, so all previously existing tags become GLOBAL tags. Asset tag lists are unchanged. The step is idempotent (already-copied rows are skipped on re-run) and can be run on its own:

```bash
python v2.5_to_v2.6_migration.py --config my_migration_config.json --steps tagsNamespacing
```

:::

:::warning[Provisioned OpenSearch 3.5 upgrade]
The v2.6 CDK switches `OPENSEARCH_VERSION` to `OPENSEARCH_3_5`. This applies only to provisioned deployments (`app.openSearch.useProvisioned.enabled = true`); serverless collections are unaffected. Amazon OpenSearch Service supports in-place version upgrades, but a major-version jump on a long-running domain can occasionally fail or exceed the CloudFormation custom-resource timeout.

If `cdk deploy` fails on the OpenSearch domain version upgrade, recover by deploying first with OpenSearch disabled and then re-enabling it:

1. Set `app.openSearch.useProvisioned.enabled = false` (and `useServerless.enabled = false`) in `infra/config/config.json`.
2. Run `npx cdk deploy --all --require-approval never` from `infra/` to delete the existing 2.7 domain.
3. Restore the original `useProvisioned` configuration in `config.json`.
4. Run `npx cdk deploy --all --require-approval never` to create a fresh 3.5 domain with the empty v3 indexes.
5. Run this migration to repopulate the v3 indexes from source data.

This recovery path discards only the OpenSearch indexes; all source data lives in DynamoDB and S3, and the reindex restores the full search corpus. For details and other troubleshooting steps, see the [v2.5 to v2.6 migration README](https://github.com/awslabs/visual-asset-management-system/blob/main/infra/deploymentDataMigration/v2.5_to_v2.6/upgrade/v2.5_to_v2.6_migration_README.md).
:::

#### OpenSearch Serverless next-gen upgrade

v2.6 reworks the OpenSearch Serverless collection and adds new `app.openSearch.useServerless` settings:

| Setting                                                               | Default                                        | Behavior                                                                                                                                                                                                                                                                                              |
| --------------------------------------------------------------------- | ---------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `nextGen`                                                             | `true` (commercial), `false` (GovCloud and EU) | Sets the collection group generation to `NEXTGEN` (`true`) or `CLASSIC` (`false`). The collection is placed in a collection group either way; `NEXTGEN` adds scale-to-zero support.                                                                                                                   |
| `allowPublic`                                                         | `true`                                         | When `false`, the collection is reachable only through a VPC endpoint and requires `app.useGlobalVpc.enabled` to be `true` (built across 2 Availability Zones). Only the OpenSearch-facing Lambda functions are placed in the VPC, so `app.useGlobalVpc.useForAllLambdas` does not need to be `true`. |
| `enableStandbyReplicas`                                               | tracks `nextGen`                               | Enables Serverless standby replicas. Required for `NEXTGEN` (must be `true` when `nextGen` is `true`); optional for `CLASSIC`. Defaults to the value of `nextGen`.                                                                                                                                    |
| `minIndexingOcu` / `maxIndexingOcu` / `minSearchOcu` / `maxSearchOcu` | `2` / `16` / `2` / `16`                        | OpenSearch Compute Unit (OCU) capacity bounds. Each must be one of `0`, `2`, `4`, `8`, `16`, or any multiple of `16`. A minimum of `0` (scale-to-zero) requires `nextGen = true`.                                                                                                                     |

:::warning[Serverless collections cannot be updated in place]
Previously, a Serverless collection was updated by the CDK changeset like any other resource. In v2.6 the collection is placed in a collection group, the `allowPublic` network-policy change is applied, and the group generation is set, all of which reshape the collection, so an existing Serverless deployment **cannot** be updated in place. Remove the collection and re-create it, then reindex:

1. Set `app.openSearch.useServerless.enabled = false` in `infra/config/config.json` and deploy. This removes the existing collection.

    ```bash
    npx cdk deploy --all --require-approval never
    ```

2. Set `app.openSearch.useServerless.enabled = true` again with the desired settings (`nextGen`, `allowPublic`, and OCU values) and deploy. This creates the new collection group and collection.

    ```bash
    npx cdk deploy --all --require-approval never
    ```

3. Reindex to repopulate the new collection — run the reindex utility (`infra/deploymentDataMigration/v2.5_to_v2.6/upgrade` or `tools/reindex_utility.py`), or set `app.openSearch.reindexOnCdkDeploy = true` for one deployment and then set it back to `false`.

Tearing down the collection deletes the indexes, but all source data lives in Amazon DynamoDB and Amazon S3, so the reindex restores the full search corpus. **GovCloud and EU Sovereign Cloud deployments must keep `nextGen = false`.**
:::

:::note[Reindexing a private collection]
A private collection (`allowPublic = false`) is reachable only from inside the VPC and not from a local machine, so the reindex utility's `direct` mode cannot reach it. For a private collection, reindex through the deployed Lambda (`lambda` mode) or set `app.openSearch.reindexOnCdkDeploy = true`.
:::

#### VPC is now required for certain features

In earlier releases, enabling a feature that needs a VPC while `app.useGlobalVpc.enabled` was `false` silently turned the VPC on. In v2.6 this is a configuration error instead: the deployment fails and lists the features that require a VPC. The VPC-requiring features are ALB (`useAlb`), OpenSearch Provisioned (`openSearch.useProvisioned`), and the container-based pipelines (Potree viewer, 3D preview thumbnail, GenAI labeling, Gaussian splatting, RapidPipeline ECS/EKS, ModelOps, Isaac Lab, NVIDIA Cosmos, NVIDIA Gr00t).

If your existing `config.json` relied on the old implicit behavior, update it before deploying v2.6: set `app.useGlobalVpc.enabled` to `true` (the value the deployment was effectively using all along), or disable the listed features. No infrastructure changes result from setting the flag to the value that was already in effect — this is a configuration-file correction only.

#### OpenSearch Provisioned Availability Zone count downgrade

In v2.6, provisioned OpenSearch adds `app.openSearch.useProvisioned.availabilityZoneCount` (default `2`), and the VPC is built with exactly that many Availability Zones. Earlier releases always built the VPC across **3** Availability Zones for provisioned OpenSearch, even though the OpenSearch domain itself only ever used **2** of them — the third AZ's subnet was created but unused. v2.6 now provisions 2 Availability Zones by default (or 3 only when you set `availabilityZoneCount` to `3`) and uses them consistently.

On upgrade, this is a **VPC downgrade**: the previously-unused third Availability Zone's subnet is removed. Removing a subnet can fail in AWS CloudFormation when the subnet still holds elastic network interfaces — in this case the shared interface VPC endpoints placed across the isolated subnets, and the VPC-attached Lambda (Hyperplane) ENIs created when `app.useGlobalVpc.useForAllLambdas` is `true`. The OpenSearch domain itself does not change AZ count (it was already on 2), so the failure is specifically about deleting the orphaned third-AZ subnet.

You have two options:

-   **Keep the existing 3-AZ VPC layout (no change):** set `app.openSearch.useProvisioned.availabilityZoneCount` to `3` in `config.json` before deploying v2.6. The VPC is unchanged and the upgrade proceeds normally.
-   **Move to the 2-AZ layout (default):** because the third AZ's subnet must be deleted, follow the staged drain-and-redeploy procedure so the elastic network interfaces release first. Turn off the VPC and all VPC-associated components, deploy to release the ENIs, manually clear any orphaned ENIs / subnets / VPC resources that still fail to delete, then redeploy with the 2-AZ settings and reindex. The full step-by-step is documented in [Subnet or VPC Resource Deletion Failures](../troubleshooting/common-issues.md) — set `availabilityZoneCount` to `2` when you re-enable OpenSearch in that procedure. No asset data is lost: search data is rebuilt from the authoritative DynamoDB tables and S3 buckets by the reindex.

:::warning[Plan the Availability Zone choice before first v2.6 deploy]
Decide on `availabilityZoneCount` (`2` or `3`) before upgrading. Setting it to `3` preserves the existing VPC with no teardown. Accepting the default of `2` removes a subnet and may require the manual VPC teardown above if elastic network interfaces have not finished detaching.
:::

#### API Gateway REST API endpoint change

In v2.6 the backend API is an API Gateway REST API (v1) served under the fixed stage path `/api`, replacing the previous HTTP API (v2). On deployment the API Gateway identifier and invoke URL change.

The `app.api` configuration block is also restructured in v2.6: the per-implementation settings move under a new `app.api.apiGatewayRest` sub-block, and a new `app.api.apiType` field (fixed to `"APIGATEWAY_REST"`) selects the API implementation. Configuration validation (`getConfig()`) applies that restructuring automatically — `app.api.apiType` is defaulted, and any flat `globalRateLimit`, `globalBurstLimit`, `endpointType`, `apiGatewayTimeoutTime`, and `externalRegionalAPIGatewayVPCEId` values are carried into `app.api.apiGatewayRest`, the last of them as `optionalExternalPrivateApigVPCEId`, which applies only to a `PRIVATE` endpoint. An existing `config.json` therefore deploys unedited (see the [API configuration reference](configuration-reference.md#api-configuration-appapi)). Custom APIs added in a fork outside this project are the exception: those settings are unknown to the configuration loader, so move them under the new `app.api` shape by hand. Declaring `app.api.apiGatewayRest` yourself replaces the carry-over, so a hand-written block must list every field it needs. The REST API stage name is not a configuration option — it is the fixed value `api`.

The web application is unaffected: it reads the API base URL at runtime from `/api/amplify-config`, which returns the new stage-inclusive invoke URL, and sends its API requests there. A VAMS CLI profile, which the VAMS MCP server also reads, stores the invoke URL `/api/amplify-config` returned when `vamscli setup` ran, so every profile, including one set up through the CloudFront or ALB URL, re-runs `vamscli setup <BASE_URL> --force` when the invoke URL changes.

The change affects any client that stored the **old** API Gateway endpoint URL:

-   **VAMS CLI:** re-run `vamscli setup <BASE_URL> --force` for every profile. When pointing the CLI at the deployment's front (CloudFront/ALB) the base URL is unchanged; when pointing it directly at the execute-api endpoint, pass the bare endpoint URL (`https://{rest-api-id}.execute-api.{region}.amazonaws.com`) — the CLI appends the `/api` stage path automatically.
-   **External integrations and scripts:** update any stored API base URL to the new endpoint.

The deployment exposes the new endpoint as the CloudFormation output `APIGatewayEndpointOutput`. IP allow-list enforcement continues to work for both fronted and direct callers — the authorizer resolves the true client IP from the front's forwarded headers when present, and from the direct connection otherwise — so existing direct integrations keep working once re-pointed at the new URL.

#### Execution visibility

In v2.6 every execution read path applies one permission rule: `GET` on the execution's workflow, plus the operation's action on **every** asset the run read — each input file's asset and each asset named as a metadata source. Earlier releases accepted access to any one of a run's assets for the listing while requiring all of them elsewhere, so a listing could offer a row whose details then returned `403`. One rule across the list, the details, the logs, the abort, and the re-run removes that inconsistency.

The narrower side of this is worth checking against existing roles before upgrading. A role scoped to a subset of databases loses list visibility of runs that span databases outside its scope, and loses the ability to re-run them, even when it can read some of the assets involved. Runs whose assets all sit inside the role's scope behave as before. To restore the earlier breadth for a role, widen its `asset` and `database` GET constraints to cover the databases those runs span.

An execution has assets only when it read or wrote one, and both sides carry the check: a run is authorized on every asset it read **and** on the asset it wrote to. A results-only run writes no files and has no asset at all, leaving workflow `GET` as its whole gate.

The output-asset half narrows access for a deployment that already ran workflows writing into a database outside the reader's scope. A role that could previously list, open, re-run, and abort such a run because it held `GET` on the run's input assets now needs `GET` on the destination asset as well (and `POST` on it to abort or permanently delete, matching the `POST` the launch already required). Review roles that read one database and write to another, and widen their `asset` and `database` constraints to cover the destination where the earlier breadth is still wanted.

Deleting an asset does not delete the executions that ran against it. An asset that has been **permanently deleted** is authorized on the database it lived in, under the same action — a database is never removed, since deleting one archives the record — so the history of runs against a deleted asset stays reachable by whoever can read that database.

**Archiving** an asset is not a deletion. An archived asset's record is retained, and its executions are authorized on that record's own attributes (name, type, tags) and its stored database id, `<databaseId>#deleted`. The record must pass on both that id and `<databaseId>`, so a role whose constraints name only `databaseId equals <databaseId>` does not see the runs of an archived asset, and a constraint that also names `<databaseId>#deleted` does (see [Permissions model: Archived records](../concepts/permissions-model.md#archived-records)).

#### Permission constraint audit for `pipelineType`

In v2.6 the `pipeline` objectType offers the criteria fields `databaseId`, `pipelineId`, `pipelineExecutionType`, `category`, and `name`. `pipelineType` is not among them: the value it held moves to `category`, and the migration copies each migrated pipeline's `pipelineType` value into that field. Built-in pipelines carry descriptive category labels instead, such as `Conversion` and `GenAI`.

When the permission policy is compiled, a criterion whose field is not a recognized constraint field is dropped. For a constraint that is already stored the drop is **silent**: stored constraints are not re-validated, the skip is recorded at informational log level only, and no authorization response reports it. The constraint therefore continues to read as authored while enforcing something different from what it states:

-   Criteria within a rule are combined with AND. Dropping one from an **allow** rule removes a restriction, so the role reaches pipelines the constraint was written to exclude. **This widens access.**
-   A rule whose only criterion was `pipelineType` compiles to no criteria at all and is not emitted, so an allow rule of that shape grants nothing and a deny rule of that shape blocks nothing.

Creating or updating a constraint through the API rejects an unrecognized field, naming it and listing the fields allowed for the objectType, so re-saving one of these constraints fails until the criterion is re-authored. That error is the only signal VAMS gives, and it appears only when someone edits the constraint.

Audit every role constraint that uses the `pipeline` objectType before upgrading, and re-author each `pipelineType` criterion against `category`, using the category value the target pipelines actually carry. Stored constraints are left exactly as authored — no migration step rewrites them — so this audit is the only thing that restores the intended scope. See [Permissions model](../concepts/permissions-model.md) for the constraint criteria structure.

#### Bucket listing route scoped to administrators

`GET /buckets` returns the whole asset-bucket registry — every bucket's name and prefix — and there is
no `bucket` object type, so the listing cannot be filtered per role at Tier 2. The route grant is the
only control available, and in v2.6 it is an administrator grant: the `database-admin` template and the
seeded default administrator role carry it, while the `database-user`, `database-readonly`, and
`global-readonly` templates and the seeded `basicReadOnly` role do not.

The seeded default constraints are rewritten on every deployment, so the `basicReadOnly` role loses the
grant when the update runs. **Constraints already stored in the deployment are not reconciled**: a role
authored by hand or from an earlier copy of a template keeps its `/buckets` grant until that constraint
is re-authored or the updated template is re-imported. Nothing reports the difference, so review the
`api` constraints of any non-administrator role that was built from a template and remove the
`/buckets` criterion to match the shipped scope.

For a role that keeps the route withheld, the only affected surface is the default-bucket selector on
the database create and edit form, which loads no options. Every other database operation continues to
work, and a default bucket can still be set by supplying a known `defaultBucketId` on
`POST /database` or `PUT /database/{databaseId}`.

From v2.7 the listing and the bucket choice of a database are also authorized per bucket through the
`bucket` object type ([v2.6 to v2.7](#v26-to-v27)).

#### Switching `endpointType` between `PRIVATE` and `REGIONAL`

Changing `app.api.apiGatewayRest.endpointType` on an existing deployment is supported and requires no manual steps. A `PRIVATE` endpoint carries an API Gateway resource policy that only permits invocation through the execute-api VPC interface endpoint (an `aws:SourceVpce` condition); a `REGIONAL` endpoint uses a public allow-all resource policy. VAMS writes the correct resource policy for the configured endpoint type on every deployment, so a `PRIVATE` → `REGIONAL` switch overwrites the VPC-restricted policy with the public one, and a `REGIONAL` → `PRIVATE` switch re-applies the restriction.

This explicit-policy behavior exists because Amazon API Gateway does not clear a previously-set resource policy when an update stops supplying one. If a stale `PRIVATE` resource policy is ever left on a now-`REGIONAL` API (for example, after an out-of-band change to the API), every public request — including the browser CORS preflight — is denied at the resource-policy layer with `403 AccessDeniedException` ("no resource-based policy allows the execute-api:Invoke action"). Because that denial happens before any CORS headers are applied, the browser surfaces it as a missing `Access-Control-Allow-Origin` / failed-preflight error rather than an authorization failure. Re-running the VAMS deployment re-asserts the correct policy for the configured `endpointType` and resolves it.

#### Encryption at rest for log groups and the Isaac Lab file system

When `app.useKmsCmkEncryption.enabled` is `true`, CloudWatch log groups and the Isaac Lab training Amazon
EFS file system are encrypted with the shared VAMS customer-managed key. With the setting `false` nothing
changes: each resource keeps its service's AWS-managed key. The two resource types update differently, and
only one of them loses data.

**Log groups update in place.** Attaching a key to a log group is an `AssociateKmsKey` call, so the group
and the events it already holds survive the deployment. CloudWatch applies a key to new events only, so a
group that carries history ends up holding both unencrypted and encrypted events. The groups newly covered
are the REST API access log, the shared workflow log group, and each pipeline's state-machine and
container log groups. The nine audit log groups and the orchestration-bus
audit log group were already encrypted and are unchanged.

Three log groups are deliberately left on their AWS-managed key: the VPC flow log group, because the VPC
nested stack is created before the storage nested stack that owns the key; the AWS CloudTrail log group,
because it lives in the root stack and consuming the key from a nested stack makes the two circular; and
the provisioned OpenSearch domain's slow-search, slow-index, and application log groups, which Amazon
OpenSearch Service creates rather than VAMS.

**The Isaac Lab training file system is replaced.** `KmsKeyId` cannot be changed in place on an Amazon EFS
file system, so AWS CloudFormation creates a new, empty file system and deletes the existing one. The file
system is declared for deletion on stack teardown, so the old copy is not retained and **any training
checkpoints it holds are lost**. Copy anything you need off the file system before updating. The NVIDIA
Cosmos and GR00T model caches were created with the shared key and are not replaced.

##### If a resource fails to update

Disable the owning pipeline, deploy, then re-enable it. This removes the resource and recreates it cleanly
instead of leaving the stack in a failed update.

1. Set the pipeline's `enabled` flag to `false` in `infra/config/config.json`.
2. Run `npx cdk deploy --all --require-approval never`.
3. Set the flag back to `true`.
4. Deploy again.

The same procedure applies to the CloudTrail log group through `app.addStackCloudTrailLogs`.

:::warning Disabling a feature deletes its log group and the data in it
Every pipeline log group and the CloudTrail log group are configured for deletion on stack teardown, so
disabling the owning feature discards the events the group holds — audit and diagnostic history included.

To keep any of that data, **rename the log group in the Amazon CloudWatch console before the disabling
deployment**, or export its events. AWS CloudFormation deletes the group by name, so a renamed copy is left
in place while the VAMS-named group is removed. The data cannot be preserved in place, because the name is
what ties the group to the stack resource.
:::

#### Switching between CloudFront and ALB distribution

Changing `app.useCloudFront.enabled` on an existing deployment renames the regional AWS WAF stack, because
the two distributions need differently-scoped web ACLs and a CloudFront-scoped ACL must live in us-east-1.
`<region>` is the deployment Region in every name, including the CloudFront stack's:

| `useCloudFront.enabled` | Regional WAF stack                    | CloudFront WAF stack (us-east-1) |
| ----------------------- | ------------------------------------- | -------------------------------- |
| `false`                 | `<name>-waf-<base>-<region>`          | not created                      |
| `true`                  | `<name>-waf-regional-<base>-<region>` | `<name>-waf-<base>-<region>`     |

The naming keeps an in-place update for a deployment that never changes distribution. Switching does not
migrate, and the two directions fail differently:

-   **ALB → CloudFront.** `<name>-waf-<base>-<region>` is redefined as the CloudFront stack in us-east-1 while the
    existing stack of that name holds the regional ACL in the deployment Region. A stack cannot change
    Region, so the deployment attempts a new us-east-1 stack under a name already in use elsewhere and the
    old regional stack is left unmanaged.
-   **CloudFront → ALB.** `<name>-waf-regional-<base>-<region>` is no longer referenced and is left in place,
    and so is `<name>-origin-verify-<base>-<region>`, the stack of the API origin verification secret.

##### Release the DNS record first

When both fronts are configured with the same `domainHost` and a hosted zone, each one creates a Route 53
alias record for that name — as separate CloudFormation resources with different logical ids. AWS
CloudFormation creates the new record before deleting the old one, and Amazon Route 53 rejects a create for
a name that already exists, so the stack update fails and rolls back.

Delete the existing alias record before deploying:

```bash
aws route53 list-resource-record-sets --hosted-zone-id <ZONE_ID>   --query "ResourceRecordSets[?starts_with(Name, '<HOST>')]"
# save that output, then delete the record with a DELETE change batch
```

The deployment recreates it pointing at the new front, so the hostname is unresolvable only for the length
of the deploy. Keep the saved record: restoring it is the fastest rollback if the deployment fails.

An alternative that needs no manual DNS change is to deploy twice — first with
`useCloudFront.customDomain.enabled` (or `useAlb.domainHost`) cleared, which lets CloudFormation remove the
old record as part of removing the old front, then again with the custom domain restored. That trades a
second deployment for not touching live DNS by hand.

Before switching, delete the WAF stack that the new configuration does not use, and confirm no web ACL is
still associated with a distribution or load balancer first — AWS WAF refuses to delete an associated ACL.
Then deploy. The web ACL carries no data, so nothing is lost.

### v2.6.6 and later: Amazon Cognito user pool attribute

v2.6.6 adds `app.authProvider.useCognito.retainLegacyGroupsAttribute`, which decides whether the user pool declares the `custom:groups` attribute. Every user pool created by an earlier version declares it. Amazon Cognito keeps a custom attribute for the life of a user pool and AWS CloudFormation refuses to change it, and Amazon Cognito rejects the attribute name when it creates a new user pool. This applies to an update from any earlier version to v2.6.6 or later with `app.authProvider.useCognito.enabled` set to `true`.

-   **An existing deployment needs no action.** Leave the field unset, which resolves to `true` and prints a configuration warning during synthesis, or set it to `true`.
-   **If you replaced `config.json` with the v2.6.6 or later shipped file or a configuration template, set the field to `true` before deploying.** The shipped `config.json` and the templates set `false` for new deployments. With `false`, the update fails on the user pool with `Existing schema attributes cannot be modified or deleted` and AWS CloudFormation rolls the stack back; set `true` and deploy again.
-   **A new deployment sets `false`**, as the templates do. With `true`, creating the user pool fails with `Attribute names MUST conform to the following rules`.

### v2.6.7 and later: scoped AWS CloudFormation execution role

v2.6.7 creates the first Amazon CloudWatch alarms in a VAMS deployment, attaches a resource policy to the orchestration bus audit log group, sets the recursive loop setting of one Lambda function and, when configured, a permissions boundary on every role. A deployment whose AWS CloudFormation execution role is scoped, through a CDK bootstrap with `--cloudformation-execution-policies` or roles supplied through `app.iamRoleConfig.useCustomBootstrapRoles`, adds these actions to that role before updating. The default bootstrap role (`AdministratorAccess`) needs no change.

| Actions                                                                                                                                                                     | Used for                                                                                                                                                                                                                                                                                                   | Partitions                                            |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- |
| `cloudwatch:PutMetricAlarm`, `cloudwatch:DescribeAlarms`, `cloudwatch:DeleteAlarms`, `cloudwatch:TagResource`, `cloudwatch:ListTagsForResource`, `cloudwatch:UntagResource` | The alarms on the bucket-sync created and deleted dead-letter queues and on the file and asset indexer dead-letter queues. The stack's tags are applied to each alarm, which calls `cloudwatch:TagResource` and `cloudwatch:ListTagsForResource`; a later tag change also calls `cloudwatch:UntagResource` | All                                                   |
| `logs:PutResourcePolicy`, `logs:DescribeResourcePolicies`, `logs:DeleteResourcePolicy`                                                                                      | The resource policy on the orchestration bus audit log group, and removing the deployment's account-level policy                                                                                                                                                                                           | All                                                   |
| `lambda:PutFunctionRecursionConfig`, `lambda:GetFunctionRecursionConfig`                                                                                                    | The recursive loop setting of the created-events bucket-sync Lambda                                                                                                                                                                                                                                        | Commercial partition and AWS European Sovereign Cloud |
| `iam:PutRolePermissionsBoundary`                                                                                                                                            | Adding the boundary to each existing VAMS role, only when `environments.aws.PermissionBoundaryArn` is set in `infra/cdk.json`                                                                                                                                                                              | All                                                   |

-   **The table lists the actions v2.6.7 adds.** The role keeps the permissions it already needs for each resource type VAMS deploys; the log group update handler, for example, needs `logs:ListTagsForResource` and `logs:UntagResource`, which a role that already updates VAMS log groups holds.
-   **In AWS GovCloud (US), adding the two `lambda:` actions is harmless.** VAMS does not set the recursive loop setting there.
-   **Without an action the update fails at the resource that needs it.** Without the two `lambda:` actions the rollback calls them again on that function and fails too, so the core stack and its storage nested stack stop in `UPDATE_ROLLBACK_FAILED`.
-   **If the core stack is in `UPDATE_ROLLBACK_FAILED` because an action was missing, add it to the execution role and continue the rollback** with `aws cloudformation continue-update-rollback --stack-name <CORE_STACK_NAME> --region <REGION>`, skipping no resources. Run it on the core stack: AWS CloudFormation does not accept a nested stack's name. When the core stack reaches `UPDATE_ROLLBACK_COMPLETE`, it is back on the version it ran before the update; deploy the update again.

### v2.6.7 and later: replay the bucket-sync dead-letter queue

Before v2.6.7, AWS Lambda recursive loop detection could stop the bucket-sync Lambda during sustained parallel uploads in the commercial partition and the AWS European Sovereign Cloud. The file events of those invocations moved to the bucket-sync created dead-letter queue, so the files are in Amazon S3 and in the asset's file list but have no search entry or version history row, and their file-upload workflow triggers did not fire. v2.6.7 allows recursive loops for that one function and adds an alarm on each bucket-sync created and deleted dead-letter queue and on the file indexer and asset indexer dead-letter queues.

-   **Before updating with a scoped AWS CloudFormation execution role, add the actions in [v2.6.7 and later: scoped AWS CloudFormation execution role](#v267-and-later-scoped-aws-cloudformation-execution-role).** The update changes the recursive loop setting in place and adds the alarms; no resource is replaced. AWS GovCloud (US) deployments do not set the recursive loop setting.
-   **After updating, check the new alarms.** Each asset bucket has a `<configuration name>-<app.baseStackName>-<region>-bucketSyncCreatedDLQ--<n>` and a `-bucketSyncDeletedDLQ--<m>` alarm, whose numbers differ (the first bucket's are `--0` and `--1`), and the deployment has one `-fileIndexerDLQ` and one `-assetIndexerDLQ` alarm. An alarm in the `ALARM` state right after the update holds events from before it. Replay them as described in [Indexing dead-letter queue holds messages](../troubleshooting/common-issues.md#indexing-dead-letter-queue-holds-messages).
-   **The dead-letter queue keeps messages for 14 days.** For files that went missing from search earlier than that, run the [Reindex utility](../developer/utilities/reindex.md).

### v2.6.7 and later: IAM permissions boundary

v2.6.7 applies `environments.aws.PermissionBoundaryArn` from `infra/cdk.json` to every IAM role VAMS creates, including the roles of custom resources and of the WAF and API origin-verification stacks. Earlier versions read the value without applying it.

-   **A deployment that leaves `PermissionBoundaryArn` empty needs no action.** Synthesis lists every role as modified, and the deploy changes nothing on them.
-   **A deployment that sets `PermissionBoundaryArn` must check the boundary before updating.** Every VAMS role is bounded by that policy after the update, so an action the boundary does not allow fails at run time. Compare the boundary with the actions in the synthesized templates (`npx cdk synth`) first.
-   **Synthesis rejects a value that is not an IAM managed policy ARN in the deployment's partition**, for example an `arn:aws:` ARN on an AWS GovCloud (US) deployment.
-   **A scoped AWS CloudFormation execution role needs `iam:PutRolePermissionsBoundary`** to add the boundary to the existing roles; see [v2.6.7 and later: scoped AWS CloudFormation execution role](#v267-and-later-scoped-aws-cloudformation-execution-role).

### v2.6.7 and later: renaming the IAM roles

Setting, changing or removing `environments.aws.IamRoleNamePrefix` in `infra/cdk.json` renames, and so replaces, the IAM roles VAMS creates. From v2.6.7 the REST API keeps answering after such an update. Each workflow's AWS Step Functions state machine, though, is created when the workflow is saved and keeps the workflow role it was saved with, so after the rename every workflow saved before it fails: its tasks report that `states.amazonaws.com` is not authorized to assume the role. Upload-triggered workflows, such as the built-in Point Cloud Potree Viewer and CAD/Mesh Metadata Extraction, fail the same way.

-   **After the update, save each workflow again with its pipeline list.** Saving the pipeline list rebuilds the state machine with the current role; an edit that leaves the pipeline list out, such as a new description or name, does not rebuild it.

    ```bash
    vamscli workflow list --auto-paginate
    vamscli workflow get -d GLOBAL -w <WORKFLOW_ID>
    vamscli workflow update -d GLOBAL -w <WORKFLOW_ID> --pipeline GLOBAL:<PIPELINE_ID>
    ```

    Repeat the update for every workflow: the built-in ones in `GLOBAL` and each workflow in a database (`-d <DATABASE_ID>`). Pass one `--pipeline` for each pipeline the workflow already runs, in the order `workflow get` lists them, as `<PIPELINE_DATABASE_ID>:<PIPELINE_ID>`, and append `:<DEFAULT_TEMPLATE_ID>` and `:<JOB_NAME>` when the workflow sets them (`<PIPELINE_DATABASE_ID>:<PIPELINE_ID>::<JOB_NAME>` sets only a job name). The built-in workflows each run one pipeline with no template or job name, so `--pipeline GLOBAL:<PIPELINE_ID>` with the pipeline `workflow get` shows is enough for them.

-   **The old API Gateway account CloudWatch role stays in the account.** See the `IamRoleNamePrefix` entry in [IAM role customization](configuration-reference.md#iam-role-customization-environmentsaws).

### v2.6.7 and later: orchestration bus audit log group policy

Earlier releases, from v2.6.0, added an account-level Amazon CloudWatch Logs resource policy per deployment (its name contains `EventsLogGroupPolicy`) so Amazon EventBridge could write to the `/aws/vendedlogs/VAMSOrchestrationBusAudit-<hash>` log group. An account holds at most 10 such policies per Region, so a Region could hold at most 10 deployments. The update attaches the grant to the log group itself, then deletes the deployment's old account-level policy. Audit events keep arriving during the update, and other deployments' policies are untouched. No action is needed with the default CDK bootstrap role; a scoped AWS CloudFormation execution role needs the three `logs:` actions in [v2.6.7 and later: scoped AWS CloudFormation execution role](#v267-and-later-scoped-aws-cloudformation-execution-role). A deployment with a provisioned Amazon OpenSearch Service domain added one more for the domain's logs (its name contains `ESLogGroupPolicy`); see the next section.

### v2.7.0 and later: provisioned OpenSearch log publishing

A deployment with a provisioned Amazon OpenSearch Service domain no longer adds an account-level CloudWatch Logs resource policy for the domain's slow search, slow index and application logs. The update creates three new log groups (`/aws/OpenSearchService/domains/<hash>/search-logs`, `.../<hash>/index-logs` and `.../<hash>/application-logs`, each with its own hash) with a resource policy on each, switches the domain's log publishing to them (an in-place change, the domain is not replaced), and deletes the old account-level policy (its name starts with `ESLogPolicy`). The stack's custom resource role holds `logs:DeleteResourcePolicy` for this, which has no resource level scoping; a scoped AWS CloudFormation execution role needs no extra permission for it. The three log groups that earlier releases created for the domain are no longer used. They keep their old logs and stay in your account until you delete them (their names start with the stack name and contain `OpenSearchDomain`). The new groups hold only logs written after the update. No action is needed with the default CDK bootstrap role. If an earlier update from a build that predates this release left the policy behind (the delete was skipped), list the policies with `aws logs describe-resource-policies --query 'resourcePolicies[].policyName' --output text` and delete the leftover one whose name starts with `ESLogPolicy` with `aws logs delete-resource-policy --policy-name <name>`. Check first that the name belongs to a deployment you have removed or updated, because the policy of a deployment still on an earlier release is in use.

### v2.6.7 and later: let read-only roles open files in the viewers

From v2.6.7 the `database-readonly` and `global-readonly` permission templates and the seeded `basicReadOnly` role grant `POST` on `/database/{databaseId}/assets/{assetId}/download`, the request the file viewers and the download action make. Without it, a read-only user can open only the streaming Three.js viewer, and every other viewer reports that the file failed to download.

-   **`basicReadOnly` needs no action.** The update rewrites the default constraints and adds the grant.
-   **A role imported from `database-readonly.json` or `global-readonly.json` before v2.6.7 keeps the constraints it was imported with**, so it does not get the grant. The same applies to a role you built by hand whose users should view files. Add the one constraint by importing a template that holds only it. Save the following as `download-grant.json`, set `ROLE_NAME` to the role's name, and import it:

    ```json
    {
        "variableValues": { "ROLE_NAME": "<role name>" },
        "constraints": [
            {
                "name": "{{ROLE_NAME}}-api-routes-download",
                "description": "Allow requesting a file download, which the file viewers and the download action use; the request is a POST because its body names the file and version",
                "objectType": "api",
                "criteriaAnd": [
                    {
                        "field": "route__path",
                        "operator": "equals",
                        "value": "/database/[^/]+/assets/[^/]+/download"
                    }
                ],
                "criteriaOr": [],
                "groupPermissions": [{ "action": "POST", "type": "allow" }]
            }
        ]
    }
    ```

    ```bash
    vamscli role constraint template import -j download-grant.json
    ```

    Repeat for each role, changing `ROLE_NAME`. The constraint grants only the download route. Which files a user can download still follows the role's asset constraints: a `database-readonly` role downloads only from its own database.

-   **Do not re-import the whole template into an existing role.** Each import creates new constraint identifiers, so every constraint the role already holds would be added a second time.

### v2.6.7 and later: GenAI 3D Metadata Labeling model and built-in pipelines

The `infra/config/config.json` that v2.6.6 shipped sets `app.pipelines.useGenAiMetadata3dLabeling.bedrockModelId` to `global.anthropic.claude-sonnet-4-5-20250929-v1:0`. Amazon Bedrock refuses that model as Legacy on an account that has not called it in the last 30 days, so every labeling run fails there.

-   **A deployment that still uses that id sets an active model before updating.** The update keeps the configured `bedrockModelId`. The v2.6.7 `config.json` and commercial template use `global.anthropic.claude-sonnet-5-5`; [Choosing an Amazon Bedrock model](configuration-reference.md#choosing-an-amazon-bedrock-model) covers each partition.
-   **The pipeline and its upload trigger no longer accept `.usd` or `.dae` files**, which its Blender image cannot import.
-   **The update registers the GenAI 3D Metadata Labeling pipeline and workflow and the Isaac Lab evaluation pipeline again**, because their bundled definitions changed. Registration writes the bundled definition over the stored one: a rename, a changed setting or an archive of these built-ins is undone, and their upload triggers follow `autoRegisterAutoTriggerOnFileUpload` again. Note such changes before updating and make them again afterwards.

### v2.6.7 and later: external OAuth IdP user identifier

From v2.6.7 the API authorizer derives each caller's user identifier only from the token's username claim and ignores every claim a token carries under the reserved `vams:` prefix. The username claim is the first present of `cognito:username`, `username` and `sub`, in that order, so a token that carries `username` is identified by `username` even when its `sub` holds another value. This applies to a deployment with `app.authProvider.useExternalOAuthIdp.enabled` set to `true`.

**Before updating, check a token.** Decode an access token your identity provider issues to a VAMS user (the token the web application sends), and any token your scripts send. Note which of `cognito:username`, `username` and `sub` it carries, and whether it carries `vams:tokens`. The first of the three that is present is the value VAMS identifies the user by from v2.6.7. Confirm that it is the value your VAMS user role assignments are keyed by. A script or connector that signs in with `vamscli auth login --user-id <user-id> --token-override-stdin` (or `--token-override`) must pass the username claim's value as `--user-id`; with any other value the login is refused and VamsCLI clears the stored token.

-   **An identity provider that does not issue a `vams:tokens` claim, and whose tokens carry one of the three claims, needs no action.** Its users keep the identifier they had.
-   **An identity provider configured to issue `vams:tokens` with a value other than the username claim must map users by the username claim instead.** Check which value your VAMS user role assignments, user-level constraints and per-user records (API keys, subscriptions) are keyed by. If they are keyed by the `vams:tokens` value, assign the roles again to the username claim's value, or configure the identity provider to issue that value in the first of `cognito:username`, `username` and `sub` that its tokens carry. Until then those users have only the default role, if one is configured.
-   **An identity provider whose access tokens carry none of `cognito:username`, `username` and `sub` has every request refused after the update.** Earlier versions accepted such a token and identified the caller by `upn` or `email`. OpenID Connect requires `sub` in an ID token, but an access token need not carry it. Configure the identity provider to include one of the three claims in its access tokens before updating.
-   **An administrator whose role assignment is keyed by the old value loses access too.** Set `app.adminUserId` to the administrator's username claim value, in the update or in a later deployment. Every deployment writes the `admin` role assignment for `app.adminUserId` (see [Step 4: Deploy the update](#step-4-deploy-the-update)), so the administrator then holds the `admin` role and can assign the other users' roles again. An external OAuth IdP deployment has no Amazon Cognito administrator user, so the warning against changing `app.adminUserId` after the first deployment does not apply to it.
-   **A customized claims check that read another `vams:` claim from the token sees the authorizer's value.** A deployment whose `customAuthClaimsCheckOverride` read a `vams:` claim the identity provider issued, such as `vams:externalAttributes`, now receives the authorizer's value (an empty list). Issue such values under a claim name without the `vams:` prefix and read that name in the customized check.
-   **Amazon Cognito deployments (including Amazon Cognito federation) and API keys are unchanged.**

**After updating, check the authorizer log.** In Amazon CloudWatch Logs, the API authorizer Lambda function logs `Verified token carries no username claim` each time it refuses a token that carries none of the three claims.

### v2.6.8 and later: files left archived by an earlier single-file asset archive

A single-file asset is an asset created with a `bucketExistingKey` that names one object rather than a folder. Before v2.6.8, archiving such an asset could also mark files outside it as archived. From v2.6.8, asset archive and unarchive act only on the files the asset holds: its file, its previews and its companion folder `{key}/`. When such an asset is unarchived with `unarchiveFiles` set to `true` after the update, a file outside it that its earlier archive marked keeps its delete marker and stays archived.

-   **A file in another asset's folder** (a folder asset, or the companion folder of another single-file asset): restore it with [Unarchive File](../api/files.md#unarchive-file) on that asset.
-   **The file or a preview of another single-file asset:** restore it with [Unarchive File](../api/files.md#unarchive-file) on that asset at `/{file name}`. When that asset's companion folder holds a file of the same name (`{key}/{file name}`), no file route except download by the location key reaches the asset's own file until v2.7.0; remove its delete marker in Amazon S3 as in the next item.
-   **Any other file:** the VAMS file routes do not reach it, so remove its delete marker in Amazon S3. Removing the marker removes only the marker: the file's latest version is current again, as after an asset unarchive, and its search entry is updated the same way. In the Amazon S3 console, open the bucket, turn on the **List versions** switch, select the check box next to the file's **Delete marker**, choose **Delete** and confirm. For the AWS CLI and SDKs, see [Removing delete markers to make an older version current](https://docs.aws.amazon.com/AmazonS3/latest/userguide/ManagingDelMarkers.html#RemDelMarker) in the Amazon S3 User Guide.
-   **A file that an earlier permanent delete of such an asset removed has no version left and cannot be restored.**
-   **Folder assets (a location that ends in `/`) are unchanged.**

### v2.6.8 and later: Isaac Lab run configuration files

From v2.6.8, the Isaac Lab training and evaluation pipeline saves only the run's settings in the `train-config.json` and `evaluate-config.json` files it writes beside a run's outputs. Versions from v2.4.0 to v2.6.7 saved the whole job definition the pipeline passed to its container, which also carried workflow and pipeline fields that are not run settings.

-   **New runs need no action.** A run started after the update writes the shorter file.
-   **Files from earlier runs keep their content.** The update does not change files already in your asset buckets. To bring them in line, delete the `train-config.json` and `evaluate-config.json` files of runs made before the update, or replace each with a copy that keeps only the run's settings. VAMS does not need these files to run or evaluate a policy: from v2.7.0 an evaluation reads a training run's `train-config.json` only to add a note when the two runs used different physics engines, and a missing file only leaves that note out.

### v2.6.8 and later: Isaac Lab compute environment instance types

From v2.6.8, the Isaac Lab training compute environment launches only the instance types in `app.pipelines.useIsaacLabTraining.instanceTypes`, and adds no CPU-only instance class. A deployment that does not set the option gets 11 single-GPU G5, G6, GR6 and G6E types. Each listed type must have one GPU with RT cores, at least 8 vCPUs and more registered memory than the 32 GiB the job asks for, and `cdk synth` fails for a type VAMS knows cannot run the job; a type it does not know is accepted with a warning, so confirm such a type yourself. See [NVIDIA Isaac Lab](../pipelines/nvidia-isaac-lab.md) and the `instanceTypes` row of the [configuration reference](configuration-reference.md).

-   **Let Isaac Lab training and evaluation jobs finish before you deploy.** On a deployment with Isaac Lab training enabled, the first deploy of v2.6.8 changes the compute environment's instance types in place. AWS Batch then replaces the environment's instances, and stops a job still running 30 minutes after the update starts.
-   **AWS GovCloud (US) and AWS European Sovereign Cloud: set `instanceTypes` before updating.** The GovCloud and EU Sovereign templates ship the same 11 types, and a deployment that does not set the option takes them with the update. Those Regions do not offer every type on the list. Before you update a deployment there that has Isaac Lab training enabled, set `instanceTypes` to types the Region offers in the Availability Zones of your subnets, which you can check with `aws ec2 describe-instance-type-offerings --location-type availability-zone --filters Name=instance-type,Values=<type> --region <region>`.
-   **A deployment with Isaac Lab training disabled needs no action.**

### v2.6.8 and later: GR00T default instance types

From v2.6.8, the default `instanceTypes` of the GR00T fine-tuning pipeline are `g6e.4xlarge` and `g6e.12xlarge`, without `g5.12xlarge`. A fine-tune job reserves one GPU, and on the 24 GB A10G of a `g5.12xlarge` the default fine-tune runs out of GPU memory at step 0.

-   **A `config.json` that copied the earlier default keeps `g5.12xlarge`** in `app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B.instanceTypes`, and `cdk synth` prints a warning that names it. The deployment still succeeds. Remove the type to stop jobs landing there. See [NVIDIA Gr00t Fine-Tuning](../pipelines/nvidia-gr00t-finetune.md).
-   **A deployment that copies the new shipped `config.json` or a template gets the two `g6e` types.** Its AWS Batch compute environment changes its instance types on the next deploy. With the GR00T fine-tune enabled and no `instanceTypes`, configuration validation stops `cdk synth`.
-   **Deploy when no GR00T fine-tune is running.** When the update changes the compute environment's instance types, AWS Batch replaces the environment's instances and stops a fine-tune still running 30 minutes after the update starts.

### v2.6 to v2.7

:::info[What this release changes for an existing deployment]
v2.7 retires two built-in metadata pipelines in favour of one system pipeline, adds an optional
DynamoDB-backed natural-language search over files, and formalises system-owned pipelines and workflows
(`isSystem`). A `config.json` with neither new section deploys with both features off. An absent
`app.vectorSearch` follows the system pipeline: it resolves to enabled only when
`app.pipelines.useSystemGenAiMetadata` is enabled, its upload trigger is armed and its registration is
not turned off, outside AWS GovCloud (US) and the AWS European Sovereign Cloud. Enabling the system
pipeline and vector search is the configuration edit in step 2 below. The features themselves are described in [Vector search](../concepts/vector-search.md),
[System pipelines](../pipelines/system-pipelines.md), and
[SYSTEM GenAI metadata pipeline](../pipelines/system-genai-metadata.md).
:::

A v2.5 deployment can deploy v2.7 directly. Follow the [v2.5 to v2.6](#v25-to-v26) section as well, and after the deploy run its migration first and this section's migration second. Its auxiliary preview relocation (`auxPreviewRelocation`) skips `vams.preparedDownloads/`, so a Download as Zip archive created after the deploy is never moved.

A deployment on v2.6.7 or earlier also takes the v2.6.8 changes, which this section does not repeat. Read the v2.6.8 and later sections above, starting at [v2.6.8 and later: files left archived by an earlier single-file asset archive](#v268-and-later-files-left-archived-by-an-earlier-single-file-asset-archive), and the changes listed under 2.6.8 in the [revision history](../additional/revisions.md#268).

**Breaking changes:**

-   **The GenAI 3D Metadata Labeling and CAD/Mesh Metadata Extraction pipelines are retired.** `app.pipelines.useGenAiMetadata3dLabeling` and `app.pipelines.useConversionCadMeshMetadataExtraction` are removed from the configuration schema. A block that is disabled, as every 2.6.x template ships them, may stay in `config.json` and is ignored. A block with `enabled: true` fails `cdk synth` with an error naming the replacement key (`app.pipelines.useSystemGenAiMetadata`) and this section; set its `enabled` to `false` or remove it. The deploy removes the two nested stacks and archives their `GLOBAL` pipeline and workflow rows (`genai-metadata-3d-labeling-obj-glb-fbx-ply-stl-usd`, `metadata-extraction-cad-mesh`). Their historical executions, the `autoGeneratedKeywords` asset metadata, and the `AB_*` / CAD attribute rows they wrote are left in place as deprecated data; the new pipeline writes its own `sys_*` attribute and `genai_*` metadata vocabulary. A workflow of your own that references a retired pipeline id fails at execute because the pipeline is archived — the `systemPipelineRetirement` migration step lists them; re-pointing a step to `GLOBAL:system-genai-metadata` is a manual edit.
-   **Archived workflows left orphaned `fileUpload` trigger rows.** Before v2.7 nothing deleted a trigger when its workflow was archived, so the upload dispatcher kept matching the row and every matching upload paid one `executeWorkflow` invocation that ended `400 Workflow is archived and cannot be executed.` — no execution row and no alarm. v2.7 skips archived and disabled workflows in the dispatcher and deletes a workflow's trigger rows when it is archived, so the deploy deletes the retired built-ins' trigger rows as it archives their workflows; the rows orphaned before the upgrade are removed by the `orphanedTriggers` migration step.
-   **Built-in categories are renamed to `SYSTEM - Preview` (3D Preview Thumbnail, formerly `Preview`; the new Media Preview Thumbnail uses it too) and `SYSTEM - GenAI` (the new pipeline; the retired GenAI pipeline used `GenAI`).** `category` is a constraint field for the `pipeline` and `workflow` object types, so a role constraint whose criterion matches `Preview` or `GenAI` no longer matches the shipped built-ins — an **allow** rule scoped that way silently stops granting access to them. Re-author those criteria against the new values before upgrading; no migration step rewrites constraints. See [Object types and constraint fields](../concepts/permissions-model.md#object-types-and-constraint-fields).
-   **System pipelines and workflows are read-only through the API and web interface.** Records shipped from a `vamsSchema` bundle carry `isSystem: true`; an update, archive, restore, template create or delete, or trigger create or delete against one answers `400` with a message naming the rule. The permitted edits are the `enabled` toggle on the pipeline, the workflow, and its triggers, and a template's `configBody`, `tagSchema`, and `webFormJson`. A toggle is a pause switch: the next registration run (any redeploy that changes a bundle hash) re-asserts the shipped `enabled` values, exactly as the re-registration warning under [Step 4](#step-4-deploy-the-update) describes. While `app.vectorSearch.enabled` is `true`, the only durable way to stop the system GenAI trigger is `app.vectorSearch.enabled: false` together with `app.pipelines.useSystemGenAiMetadata.autoRegisterAutoTriggerOnFileUpload: false`.
-   **`execution.status.json` is a reserved results file name for every pipeline, including custom ones.** When the end-state processor finds an object of that name under an execution's results prefix with `{"status": "FAILED", "error": ..., "cause": ...}`, it records the execution and its end-state pipeline row as `FAILED` after writing back the outputs. A custom pipeline that already writes a results object under that name must rename it; see [Custom pipelines](../pipelines/custom-pipelines.md).
-   **The Lambda base layer moves to boto3/botocore 1.43.89.** The layer is rebuilt in Docker during `cdk deploy` (Docker Desktop must be running and signed in), together with three new Lambda container images for the system pipeline. Custom Lambda code that shares the layer receives the newer SDK.
-   **The Amazon Rekognition VPC interface endpoint is removed.** A Bedrock Runtime interface endpoint is created instead when `app.useGlobalVpc.useForAllLambdas` is `true` and either new feature calls Amazon Bedrock (the SYSTEM GenAI metadata pipeline with its `useGenAiAnalysis` layer on, or vector search), or when vector search is enabled and the search Lambdas are placed in the VPC. A deployment that supplies its own endpoints (`app.useGlobalVpc.addVpcEndpoints: false`) must add a `bedrock-runtime` interface endpoint and allow the DynamoDB service hostnames for the search Lambdas. See [Configuration reference](configuration-reference.md).
-   **Two new DynamoDB tables and two new auto-named Amazon SQS queue pairs.** `VectorEmbeddingsStorageTable` (created on every deployment; its vector index only when `app.vectorSearch.enabled`) and `WorkflowExecutionLocksStorageTable` are added with `RETAIN`; the vector indexer and system-workflow launch queues, each with a dead-letter queue, exist only when vector search is enabled. Back up the new tables like every other table before later updates.
-   **The system workflow uses `concurrencyRestriction: perInputFileVersion`.** Executing it twice for the same file version answers `400 A conflicting execution of this workflow is already running for this file version.`; a newer version of the same file runs concurrently. The value is available to your own workflows as well.
-   **Comments and subscriptions are addressed by database and asset ID.** The same asset ID can exist in more than one database, so v2.7 stores comments and subscriptions in new tables keyed by both IDs (`CommentStorageTableV2`, `SubscriptionsStorageTableV2`) and reads only those. The comment routes are `/comments/database/{databaseId}/assets/{assetId}` (list, with an optional `assetVersionId` query parameter, and create) and `/comments/database/{databaseId}/assets/{assetId}/{commentId}` (get, edit, delete). Create takes the asset version in the body as `assetVersionId` and returns the `commentId` the API generates. The `/comments/assets/{assetId}...` routes are removed and answer `403`. `POST /subscriptions`, `DELETE /unsubscribe` and `POST /check-subscription` require `databaseId` in the body. VamsCLI requires `-d/--database-id` on every `comment` command and on `subscription create`, `unsubscribe` and `check`, and on `subscription update` and `delete`, which the API refuses (see the next item); `comment add` no longer takes `-c` and `comment get`, `update` and `delete` no longer take `-v`. The VAMS MCP server's comment and subscription tools take `database_id` first, and `add_comment` no longer takes `comment_id`. Update direct API clients, scripts and agent prompts before upgrading. Match the VamsCLI release to the deployed version: VamsCLI 2.7 requires a v2.7 or newer API and stops with a message naming the API version it found, and a v2.6 VamsCLI against a v2.7 API cannot call the removed comment routes (the API Gateway answers `403`). Comments and subscriptions created before the update are not shown until the `commentSubscriptionKeys` migration step has copied them; run it right after the deploy (step 7). It runs first under `--steps all`. Until it has run, no asset change or compliance notification e-mail is sent: before each one VAMS checks the asset's subscribers in the new table, and an asset whose subscription the step has not copied yet has none there, so the notification is not sent. Notifications resume for each asset once the step has copied its subscription. An asset none of whose v2.6 subscribers the step could place sends no notification until someone subscribes to it again. The v2.6 tables are kept, unchanged, as the step's source. **Until the step has run, do not permanently delete assets and do not subscribe, unsubscribe or delete subscriptions:** the v2.6 tables do not record those changes, so the step cannot apply them. It counts a database whose asset with the ID was permanently deleted as a candidate for that ID's v2.6 rows, so those rows are not copied onto another database's asset with the same ID, and reports the ones it cannot place. It finds such a delete only through the `permanentDelete` record the asset's history keeps, which the delete writes last and best-effort; without it the step places the ID's comments as if the asset had never existed. It reports a v2.6 subscriber who is not on the asset's notification topic (`notOnTopic`) instead of listing them again. Most `notOnTopic` subscribers come from v2.6 itself: an e-mail subscription never confirmed or cancelled from the e-mail's unsubscribe link, or a user whose e-mail address changed since they subscribed. They read as not subscribed in v2.7 and can subscribe again.
-   **Subscriptions are self-service.** Each user subscribes, lists, checks and unsubscribes only their own entry, administrators included. `POST /subscriptions` and `DELETE /unsubscribe` take exactly one subscriber, the caller's own user ID (`400` for more than one, `403` for anyone else), and need GET on the asset; `GET /subscriptions` returns only the caller's entries, each listing the caller alone; `POST /check-subscription` answers `403` for any user ID but the caller's; `PUT` and `DELETE /subscriptions` answer `403` for every caller. The Subscription Management page is removed: users subscribe and unsubscribe on the asset page. Unsubscribing removes only your own entry; an address another entry on the subscription still resolves to stays on the topic until that entry is removed or its owner uses the unsubscribe link in a notification e-mail. VamsCLI `subscription update` and `delete` and the matching VAMS MCP tools are refused the same way. The read-only templates (`database-readonly.json`, `global-readonly.json`) and the seeded `basicReadOnly` role can unsubscribe themselves (`DELETE /unsubscribe`, an `equals` constraint); `basicReadOnly` gets the grant on the deploy, and a role imported earlier from either template needs its `api-routes-unsubscribe` constraint added by hand (step 9). Existing entries that name other users stay: a user listed under their own user ID can unsubscribe on the asset page when their role allows it, and the unsubscribe link in a notification e-mail stops that address's mail but leaves the entry listed. An entry that is no user's ID, such as a shared mailbox address, cannot be removed through the subscription routes; a confirmed address on such an entry keeps receiving notifications until its owner uses the unsubscribe link in a notification e-mail. Update scripts and agent prompts that subscribe or remove other users before upgrading.
-   **Isaac Lab training and evaluation move to Isaac Lab 3.0.0 on Isaac Sim 6.2, and a run that names no physics engine runs on Newton.** v2.6.x ran every Isaac Lab job on PhysX. Earlier results, `rsl_rl` checkpoints, custom environment packages and the two built-in Isaac Lab bundles are affected; see [Isaac Lab 3.0 training and evaluation](#isaac-lab-30-training-and-evaluation).
-   **Uninstalling a deployment keeps the web app's access-log bucket, with its logs.** With the Application Load Balancer front end the bucket is named `<app.useAlb.domainHost>-webappaccesslogs`: before redeploying with the same `app.useAlb.domainHost`, empty it (every version and delete marker) and delete it, or the deployment fails with `AlreadyExists`. With CloudFront the kept bucket is auto-named and blocks nothing. See [The web app access-log bucket is kept](uninstall.md#the-web-app-access-log-bucket-is-kept), and the update's own messages under Behaviour changes below.

**Behaviour changes:**

-   **Each workflow's state machine is rebuilt at its first launch, pipeline change or edit after the update.** VAMS regenerates the workflow's AWS Step Functions definition at that point, so its steps get the v2.7 behaviour, the new retries included. A run already in progress when the update completes finishes on the definition it started with, without them.
-   **Pipeline and workflow contract changes.** A custom or fork pipeline, or a script that drives executions, sees these differences from v2.6.7. [Migrating custom pipelines from v2.6 to v2.7](../pipelines/migrating-pipelines-v26-to-v27.md) explains each.
    -   `jobName` and `{{jobName}}` are `<stepJobName>-<pipelineExecutionId>` (at most 80 characters), a new value on every run; they were the step's stored name.
    -   A synchronous Lambda pipeline's function error is not retried; pipeline task states retry only transient delivery errors.
    -   A chain whose step 2 or later fails validation starts and ends `FAILED` at that step, where v2.6.7 refused it at launch with `400`.
    -   Validation messages write allowed values as `must be one of: a, b`, not as a Python tuple.
    -   Execution lists and details can show a terminal status `SKIPPED` and the fields `isSystem`, `skip` and `outputTypes`. A client or connector that polls until it sees a known final status must treat `SKIPPED` as final.
    -   `executingRequestContext` in the Step Functions execution input holds only the request's `authorizer` and its method and path, where v2.6.7 sent the whole API Gateway request context. The payload a pipeline's Lambda function receives is unchanged.
-   **Abort or wait out concurrency-restricted runs before the update.** A run started on v2.6.7 and still running when the update completes holds no execution lock, so a workflow with `concurrencyRestriction` `perAsset`, `perInputFile` or `perInputFileVersion` accepts a launch beside it. Runs started after the update take locks as usual.
-   **A metadata schema name is unique within its database and entity type.** `POST /metadataschema` (`vamscli metadata-schema create`) and a rename through `PUT /metadataschema` answer `400` `A metadata schema with this name already exists for this database and entity type` when another schema of the same database and entity type has that name, after trimming surrounding spaces from the name. A rename is also authorized on the new name, so a role whose constraint limits it to some schema names gets `403` for a rename to a name outside them. Schemas that already share a name stay as they are.
-   **Creating an asset in the `vams.preparedDownloads` folder is refused.** v2.7 adds `vams.preparedDownloads` to the VAMS system folders that asset creation refuses from v2.6.8. A `bucketExistingKey` with `vams.preparedDownloads` as any path segment under the bucket's base prefix answers `400` with a `message` that contains `The specified bucketExistingKey is inside a folder VAMS reserves for system use. Choose another location.` An `assetId` of `vams.preparedDownloads`, whose location `{prefix}{assetId}/` would be that folder, answers `400` with a `message` that contains `The specified assetId is the name of a folder VAMS reserves for system use. Choose another asset ID.` Generated asset IDs are unaffected.
-   **Bucket sync no longer creates an asset for a `vams.preparedDownloads/` folder in an asset bucket.** It already skipped the other VAMS system folders.
-   **An asset ID that an archived asset of the same database holds is not reused.** Creating an asset with an `assetId` that an archived asset of the same database holds answers `400` `Asset with specified ID already exists`, so a new asset never inherits the archived one's comments, subscription, versions or metadata. Unarchiving an asset while the database holds a live asset with the same ID answers `400` `The database already holds a live asset with this ID. Archive or permanently delete that asset before unarchiving this one.` An asset with the same ID in another database does not stop either, and bucket sync creates an asset for a new top-level folder whose name is the ID of an asset in another database.
-   **`/{file name}` names a single-file asset's own file in every such asset.** From v2.6.8 an upload at `/{file name}` writes a new version of the asset's file, except in an asset whose companion folder holds a file of the same name (`{key}/{file name}`), where `/{file name}` names that companion file. From v2.7 that companion file is listed at `/{name}/{name}` (the `assetLocationFolderKeys` migration step moves its records there), so an upload at `/{file name}` writes the asset's own file in every single-file asset, and a workflow whose output is named like the file ends `FAILED`; rename such outputs.
-   **An asset stored at a location that starts with `/` lists the keys without it.** For an asset whose stored location key starts with `/` (such as `/scans/`), uploads and the file routes use the location without its leading `/`, so the file `/x.txt` is the key `scans/x.txt`. From v2.7 the file list, asset version create and read, asset export, asset unarchive and a workflow run on the whole asset read those keys too. Objects under keys that themselves start with `/` (`/scans/x.txt`, written by v2.6.7 or earlier or by another tool) are out of the asset's reach: from v2.6.8 no file route reaches them (download, the viewers, move, delete), and from v2.7 the file list, asset versions, the export and a workflow run on the whole asset leave them out too. In an asset that holds only such keys, a workflow run on the whole asset is refused as a missing input (`404` `One or more selected input files do not exist.`) until they are copied. Nothing changes or deletes them. To find them, list the keys of the asset bucket that start with `/` (`aws s3api list-objects-v2 --bucket <bucket> --prefix "/" --query "Contents[].Key"`). To keep such a file in its asset, copy it to the key without the leading `/` only when no object exists at that key:
    -   Check the key first: `aws s3api list-object-versions --bucket <bucket> --prefix "scans/x.txt"`. Copy only when the answer lists no version and no delete marker whose `Key` is exactly `scans/x.txt` (the prefix also matches longer keys, such as the preview file `scans/x.txt.previewFile.png`). A delete marker with `IsLatest` `true` means the file is archived in VAMS: unarchive it in VAMS instead, since a copy would make the archived file live again with the old content. `head-object` cannot tell the two apart: it answers `404` (`Not Found`) both when no object exists and when the file is archived.
    -   Then copy: `aws s3api copy-object --bucket <bucket> --copy-source "<bucket>//scans/x.txt" --key "scans/x.txt"`. For an object over 5 GB, which `copy-object` cannot copy, use `aws s3 cp "s3://<bucket>//scans/x.txt" "s3://<bucket>/scans/x.txt"`.
    -   When both keys hold an object, the key without the `/` holds a file uploaded on v2.6.8 or later, and a copy would replace it. Compare the two (`head-object` on each key shows the size and the date) before you replace it.
    -   The copy is listed in the asset with a history of its own: the object's earlier versions, and the asset versions made before the copy, stay with the old key, so such an asset version reads the file as permanently deleted.
-   **A permanent delete that Amazon S3 does not complete fails and keeps the asset.** A permanent delete of an asset, or of the files under a prefix, fails with `400` and keeps the asset when Amazon S3 does not delete every object version. Before v2.7 it reported success, removed the asset's records and left its files in the bucket. This affects deployments that permanently delete assets or files in a bucket that refuses some deletes: Object Lock retention or a legal hold on the objects, or a bucket policy or key policy that denies the delete. The asset and the files Amazon S3 kept keep their records, and the delete can be retried once the cause is removed. Files that an earlier delete left behind stay in the bucket. `vamscli assets delete` and `vamscli file delete` report the refusal with `error_type` `InvalidAssetDataError`.
-   **Lambda functions read their resource names from chunk parameters.** The deployment also publishes the resource names as a few JSON chunk parameters under `resourceNamesChunks/`, and a cold start loads them with one Parameter Store call per 10 chunk parameters instead of one call per 10 names. Every VAMS Lambda role gains `ssm:GetParameters` on `/<name>-<baseStackName>-<region>/resourceNamesChunks/*`. The deployment creates or updates the chunk parameters at its end, so during this update functions that start before then read the names one call per 10 names, as before. A deployment that sets `app.iamRoleConfig.useCustomVamsStackRoles`, or a permissions boundary (`environments.aws.PermissionBoundaryArn`) that allows only the `resourceNames/*` path, adds the statement to the pre-created roles or the boundary; until then functions keep reading the names one call per 10 names, and nothing fails. See [IAM role customization](configuration-reference.md#iam-role-customization-environmentsaws).
-   **The first deployment updates the stored asset bucket registrations.** The S3 Asset Buckets table keeps every row, and three kinds of row change:

    -   A registration whose entry was removed from `app.assetBuckets` before the update is **retired**: it is no longer the default bucket, bucket sync no longer matches it, a new database cannot use it, and the files of its assets are not served, because the deployment no longer grants access to its bucket ([#1907](https://github.com/awslabs/visual-asset-management-system/issues/1907)). Adding the entry back restores it under the same `bucketId`.
    -   Two or more rows for one registration (one bucket and prefix, for example a prefix stored with and without its trailing `/`) are all kept. One answers lookups by bucket name and prefix: the one an earlier deployment chose, else the one row assets reference. Otherwise the rows are ranked with those whose prefix is spelled as the configuration spells it first, then by lowest `bucketId`, and the first in that ranking answers, taken from the rows assets reference when they reference several. Several rows can share the configured spelling (IDs that an earlier release created again for one registration), and then the lowest `bucketId` among them answers. The others name it in `duplicateOfBucketId`, and assets that name any of them keep resolving.
    -   When no earlier deployment chose a row and assets reference more than one of them, or the references cannot be read, the deployment logs an error that names the rows that do not answer. Review the assets of the rows it names.

    Every row the configuration still holds also gains `source` (`static`), its `defaultSyncDatabaseId` and, when the entry declares one, its `bucketKmsKeyArn`; no `bucketId` changes. From v2.7 the deployment updates only these and the other fields it owns, and leaves any other attribute of a row in place.

    The Lambda function behind the storage stack's `PopulateS3AssetBucketsTable` custom resource logs each retired and duplicate registration in its Amazon CloudWatch log group.

-   **Default roles and constraints are written only when the shipped defaults change.** The seeds of the default roles, constraints and system users carry a fixed time, so `cdk diff` shows no change for them and a deploy no longer writes them over a role or constraint an administrator edited. The first deployment of this version writes them once; after that they change only in a version whose shipped defaults change.
-   **Asset requests carry count limits.** A create, update or ingest request accepts at most 50 `tags` and an asset version request lists at most 10,000 `files`; one more returns `400`. An asset that already holds more tags still reads and exports, and an update that does not send `tags` leaves them as they are; to reduce the list send at most 50. The web app sends the tag list only when you change it.
-   **Turn OpenSearch off in a later deploy than the upgrade.** Turning Amazon OpenSearch off removes its `aos/endPoint`, `aos/assetIndexName` and `aos/fileIndexName` parameters only when the deployment doing it already runs 2.7.0, because the earlier schema-deploy function ignored the delete. Deploy 2.7.0 first, then turn OpenSearch off in a second deploy. Going straight from an earlier build to "off" in one deploy leaves the three parameters; delete them by hand (see [Uninstall the solution](uninstall.md#step-6-delete-aws-systems-manager-parameters)).
-   **No state machine logs execution data.** VAMS state machines write every state transition to Amazon CloudWatch Logs and no longer the state input and output, which carry the workflow task token. CloudFormation updates the pipeline state machines. Run the `workflowStateMachineLogging` migration step for the workflows that v2.6 created or last saved. Log events written earlier keep their content until the log group's retention (one year) removes them; shorten the retention or delete the log streams to remove them sooner. See [Workflow state machine logging](../architecture/security.md#workflow-state-machine-logging).
-   **The web app access-logs bucket is kept when the stack is deleted.** It no longer empties itself, so its logs and its fixed ALB name outlive an uninstall; delete the bucket yourself when you no longer need it (see [Uninstall the solution](uninstall.md)). The update that makes this change removes the bucket's old auto-delete resource, and the stack grants that resource's role one read of the bucket's tags so the removal finishes without a failed delete event.
-   **Each asset bucket registration stores the folder layout of its new assets.** `assetLayout` is `{assetId}` (an asset's folder is `{baseAssetsPrefix}{assetId}/`, as before) or `{databaseId}/{assetId}`; see [Asset layouts](configuration-reference.md#asset-layouts). Every registration from an earlier version keeps `{assetId}`: the deployment records it on the rows of the registrations the configuration lists, readers treat a row without it (a retired or run-time registration) as `{assetId}`, and a configuration that never sets `assetLayout` changes nothing. A registration added from 2.7.0 on gets `{databaseId}/{assetId}` unless its entry sets `assetLayout`. On a `{databaseId}/{assetId}` registration, `bucketExistingKey` (CLI `--bucket-key`) names a folder inside the database's own folder, `{baseAssetsPrefix}{databaseId}/`; any other key answers `400`. Writing `assetLayout: "{assetId}"` on an existing entry documents the stored value; a different value is not applied and the deployment prints the `AssetBucketLayoutWarnings` stack output, naming the registration and both layouts. The `bucketRegistrationLayouts` migration step reports each registration's layout.
-   **The Physna viewer route reads `relativePath` as the file's path in the asset.** `GET /addon/physna/viewer` accepts the key form `/{assetId}/{path}` only for an asset record with no stored location. Reload web pages opened before the update.
-   **A new bucket entry on a prefix that already holds objects needs an explicit `assetLayout`.** The deployment lists one object version under the prefix of each registration it would create with the default layout; when it finds any object, archived files and delete markers included, it fails with `Asset bucket registration <bucket> prefix <prefix> already holds objects, and no assetLayout is set for it. ...`, writes no registration in that run, and the core stack rolls back to `UPDATE_ROLLBACK_COMPLETE` with every registration row, asset and database as it was. Set `assetLayout` on the entry (`{assetId}` keeps the existing top folders as asset folders) and deploy again. A first install refused this way leaves the core stack in `ROLLBACK_COMPLETE`, which must be deleted before the next deployment, and can leave empty nested-stack stubs in `REVIEW_IN_PROGRESS`, which do not block the retry and can be deleted afterwards; see [Registering a bucket that already holds data](external-s3-setup.md#registering-a-bucket-that-already-holds-data).
-   **The deployment's custom resource role lists object versions on the configured buckets.** It gains `s3:ListBucketVersions` on the configured asset bucket ARNs only, limited to the configured prefixes. An external bucket whose bucket policy is scoped below `s3:*` must allow `s3:ListBucketVersions` for that role, or adding a registration on it fails the deployment with a message that names the permission.
-   **A new bucket prefix that overlaps a stored registration fails the deployment.** A bucket and prefix the configuration adds may not equal or nest with the prefix of a retired, removed or run-time registration of the same bucket. The deployment stops before it writes any row and rolls back. See [Overlapping bucket registrations](external-s3-setup.md#overlapping-bucket-registrations).
-   **Bucket listing and the bucket choice of a database are authorized per bucket.** The new `bucket` permission object type (fields `bucketId`, `bucketName`, `bucketRegion`, `source`) decides which buckets `GET /buckets` lists and which bucket a database can be created on or moved to. The seeded `admin` and read-only roles and every shipped role template read every bucket, so they keep what they had; the `deny-tagged-assets.json` overlay adds no `bucket` constraint, so a role it is applied to keeps its own. A role stored before 2.7.0 holds the `/buckets` and database routes but no `bucket` constraint; the migration's `bucketReadConstraints` step gives each role allowed `GET /buckets`, `POST /database` or `PUT /database/{databaseId}` that has none the shipped templates' bucket read, and if you skip it, re-import the templates. A role without a `bucket` constraint lists no bucket, and its database create, or a move to another bucket, answers `400` `Bucket ID not found or not available` (step 8).
-   **Keyword search ignores letter case in metadata and attribute values, after a re-index.** The deploy adds two fields to each existing search index (`txt_md_values`, and `txt_ab_values` on the file index) and the indexers fill them with the lower-cased values; no existing field changes and nothing is replaced. Documents written before the update carry them only after the `searchValueCopies` migration step (or any reindex) has re-sent them. Until then, keyword search matches metadata and attribute values in the case they were written, exactly as in v2.6, and a value that differs only in case is found in the documents already re-sent. The step overwrites documents in place, so search keeps answering; use `--async` for a large index. Fresh deployments need nothing. A search text is limited to 40 distinct words or phrases.
-   **Asset change and compliance notifications go only to subscribers who can still open the asset.** Before each notification, VAMS removes from the asset's Amazon SNS topic every subscriber whose roles no longer allow `GET` on the asset's API route and on the asset itself; the subscription still lists them. Once they can open the asset again, a subscriber whose role can subscribe gets notifications back by unsubscribing and subscribing again. For a user whose role cannot subscribe, such as the read-only roles, subscribe their address to the asset's topic again yourself and ask them not to unsubscribe; they are still listed, so the check keeps them once the address is confirmed. See [Subscription permissions](../concepts/subscriptions.md#subscription-permissions).
-   **External OAuth: set the user ID claim to `sub` if your roles are keyed by `sub`.** With `app.authProvider.useExternalOAuthIdp`, the API identifies the user as before, by `cognito:username`, then `username`, then `sub`, and the web application now does the same; earlier web applications used `sub`. The new optional `lambdaAuthorizorJWTUserIdClaim` sets the claim for both. A deployment whose tokens carry a username that differs from `sub`, and whose VAMS role assignments are keyed by `sub`, sets `useExternalOAuthIdp.lambdaAuthorizorJWTUserIdClaim` to `"sub"`. See [External OAuth IdP](configuration-reference.md#external-oauth-idp-appauthprovideruseexternaloauthidp).
-   **The web app access-log bucket is kept on uninstall.** The update sets `WebAppAccessLogsBucket…` to retain and removes the step that emptied it on delete, with the ALB and with CloudFront. Its logs, versioning and 30-day lifecycle rule stay as they are. In the update's cleanup phase the StaticWeb nested stack reports `DELETE_FAILED` for `WebAppAccessLogsBucketAutoDeleteObjectsCustomResource…`, with `AccessDenied` on `s3:GetBucketTagging`, three times about three minutes apart, which adds about six minutes, and then `UPDATE_COMPLETE` with `Update successful. One or more resources could not be deleted.` The root stack ends `UPDATE_COMPLETE`. The AWS CDK CLI shows these events as `DELETE_FAILED (skipped)` and ends with `Some resources failed to delete but were skipped. These resources may still exist and could incur charges. Clean them up manually.` Nothing needs cleaning up. The step has no resource of its own in the account, and the same update has already withdrawn its access to the bucket, so it read and deleted nothing; the bucket and its objects are untouched. Keep the `CustomS3AutoDeleteObjects…` function, its role and its log group: the web app bucket's delete step still uses them, and deleting them would break that bucket's uninstall. From then on an uninstall keeps the bucket. With the ALB its name, `<domainHost>-webappaccesslogs`, then blocks a redeploy with the same domain host until the bucket is deleted; see [the web app access-log bucket](uninstall.md#the-web-app-access-log-bucket-is-kept). Switch between CloudFront and the ALB, or change `app.useAlb.domainHost`, in a later deployment than this update: made in the same deployment, either change replaces the bucket, and the step being removed then empties the old bucket. The new bucket is not affected.
-   **A registration removed from the configuration earlier is now reported as disconnected, and its assets answer a clear 409.** Before v2.7 an asset on such a registration reached Amazon S3 and failed with a generic error, and archive, unarchive and permanent delete reported success with nothing done in the bucket. The first v2.7 deploy marks any registration whose bucket and prefix are no longer configured as disconnected (its row and `bucketId` are kept), and its assets, files and workflow launches answer `409` until the bucket is added back with the same bucket and prefix. Records (asset get and list, metadata, tags, links, comments) keep working. The migration step `bucketsAndAssetLifecycleReport` lists these registrations. See [Disconnected bucket registrations](external-s3-setup.md#disconnected-bucket-registrations).
-   **Asset create no longer creates an Amazon SNS topic.** The email-notification topic of an asset is created on its first subscription, so asset creation no longer counts against the SNS topic quota. Existing topics and subscriptions stay as they are.
-   **A subscriber with no VAMS user profile is subscribed with the email of their Amazon Cognito user.** With Amazon Cognito and Lambda functions outside the VPC, the subscription function holds `cognito-idp:AdminGetUser` on the user pool. With every Lambda function in the VPC it does not, and a user is subscribed after their first sign-in.
-   **Bucket sync does not create an asset for a file placed directly under a bucket's base prefix, and refuses a folder name with control characters.** A file at the root of a registration belongs to no asset, because an asset's location is a folder. The migration step `bucketsAndAssetLifecycleReport` lists the empty assets an earlier release created this way and the asset IDs with control characters.
-   **Lambda functions VAMS creates for pipelines are tagged.** The pipeline service role gains `lambda:TagResource` on VAMS-named functions, and a new function carries `VAMS:pipelineId`, `VAMS:databaseId`, `VAMS:createdBy` and `VAMS:stack`. Existing functions stay untagged; `bucketsAndAssetLifecycleReport` lists them. See [Uninstall](uninstall.md#pre-uninstall-lambda-functions-created-for-pipelines).
-   **Downloading a folder key with `downloadType` `assetFile` answers `400`.** It answered "File not found", or a link to the folder's empty marker object. List the folder and download each file, or use Download as Zip.

**Defaults that turn on with no configuration key:** an unchanged v2.6.7 `config.json` takes the v2.7 default for each of these keys it does not set. Set the key to `false` before the deploy to keep the v2.6.7 behaviour.

| Feature (key)                                                                                               | Default                                              | What it costs or changes                                                                                                                                                                                                                                                                                                                                                                                                                                               | Turn it off |
| ----------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------- |
| Audit log search (`app.auditLogging.search.enabled`)                                                        | On; off in the AWS European Sovereign Cloud template | Adds a nested stack, a DynamoDB table and the `/audit` routes. Each search runs an Amazon CloudWatch Logs Insights query, billed by the data it scans. Nobody but the seeded `admin` role can search until you grant the `auditLog` permission.                                                                                                                                                                                                                        | `false`     |
| Read audit records (`app.auditLogging.recordReads`)                                                         | On                                                   | Writes an audit record for every successful read, get, list and search, so audit log volume and its storage and query cost grow.                                                                                                                                                                                                                                                                                                                                       | `false`     |
| Object tags on synced files (`app.assetBuckets.tagSyncedObjects`, and the same key on each external bucket) | On                                                   | Bucket sync writes the `VAMS:databaseId` and `VAMS:assetId` tags on every file version it syncs. A policy on an external bucket that lists actions instead of `s3:*` must allow the four S3 tagging actions, or the tags are skipped.                                                                                                                                                                                                                                  | `false`     |
| Cross-Region S3 endpoints (`app.useGlobalVpc.addCrossRegionS3Endpoints`)                                    | On; commercial partition only                        | With a VPC and an external asset bucket in another Region, VAMS creates one Amazon S3 interface endpoint per such Region, which adds an hourly endpoint charge. In AWS GovCloud (US) and the AWS European Sovereign Cloud, a configuration with a cross-Region external bucket and this key unset or `true` fails synthesis with a configuration error; those templates ship `false`, so provide your own network path from the VPC to Amazon S3 in the bucket Region. | `false`     |

A configuration copied from the v2.7 template (not an unchanged v2.6.7 one) also turns on, for a fresh commercial install, the SYSTEM GenAI metadata pipeline with its upload trigger, vector search and GenAI analysis. Every uploaded file then goes to Amazon Bedrock and is billed. A v2.6.7 configuration that has none of those blocks keeps them off. If you run the migration with `--steps all` and vector search is on, the `vectorBackfill` step embeds the existing files and is billed too. See [costs](../overview/costs.md) and [Configuration reference](configuration-reference.md).

**Required migration steps:**

1.  Abort or drain in-flight executions of the two retired workflows **before** deploying. The deploy deletes the retired pipelines' inner state machines and log groups; an execution caught mid-flight stays `RUNNING` until its workflow task times out (18,000 s for GenAI 3D Metadata Labeling, 900 s for CAD/Mesh Metadata Extraction), then turns `FAILED`, and its full-mode sub-process logs are gone. List and abort them:

    ```bash
    vamscli execution list --workflow-database-id GLOBAL --workflow-id genai-metadata-3d-labeling-obj-glb-fbx-ply-stl-usd --status RUNNING
    vamscli execution list --workflow-database-id GLOBAL --workflow-id metadata-extraction-cad-mesh --status RUNNING
    vamscli execution abort <executionId>
    ```

    The `systemPipelineRetirement` step in step 7 repeats this check after the deploy for anything that slipped through.

2.  Edit `infra/config/config.json`: if the `app.pipelines.useGenAiMetadata3dLabeling` or `app.pipelines.useConversionCadMeshMetadataExtraction` block is enabled, set its `enabled` to `false` or delete the block (a disabled block is ignored), and add the `app.vectorSearch` and `app.pipelines.useSystemGenAiMetadata` sections. An absent `app.pipelines.useSystemGenAiMetadata` resolves disabled. An absent `app.vectorSearch`, or one without `enabled`, resolves to enabled only when the system pipeline is enabled with `autoRegisterAutoTriggerOnFileUpload: true` and `autoRegisterWithVAMS` not `false`, outside AWS GovCloud (US) and the AWS European Sovereign Cloud; otherwise it resolves disabled, with a `cdk synth` warning in the commercial partition. Adding only the pipeline block with its upload trigger armed therefore turns vector search on (a vector index, its queues, and an embedding call for every uploaded file); to run the pipeline without vector search, add `"vectorSearch": {"enabled": false}`. Set `enabled: true` on both sections to turn both features on. Vector search requires the system pipeline with `autoRegisterWithVAMS` and `autoRegisterAutoTriggerOnFileUpload` both `true`, and a pipeline that calls Amazon Bedrock requires a guardrail (`bedrockGuardrail.create.enabled`, or an operator-owned `guardrailIdentifier`). In AWS GovCloud (US), request Amazon Bedrock access to the analysis and embedding models first; outside the commercial and AWS GovCloud (US) partitions configuration validation refuses vector search. See [Configuration reference](configuration-reference.md). Turning the system pipeline on does not analyze the files the deployment already holds; with vector search on, the `vectorBackfill` step in step 7 runs it on each live file, and with vector search off you run the workflow on each file you want analyzed. See [Files already in the deployment](../pipelines/system-genai-metadata.md#files-already-in-the-deployment).

3.  Deploy the v2.7 CDK stack:

    ```bash
    cd infra
    npx cdk deploy --all --require-approval never
    ```

    The deploy rebuilds the Lambda base layer and builds the system pipeline's Lambda container images, creates the vector table and (when enabled) its index, registers the system pipeline and its trigger, and archives the retired built-ins.

4.  Navigate to the migration scripts directory and copy the configuration file:

    ```bash
    cd infra/deploymentDataMigration/v2.6_to_v2.7/upgrade
    cp v2.6_to_v2.7_migration_config.json my_migration_config.json
    ```

5.  Set `resource_names_ssm_param_prefix` in the config to the value of the CloudFormation output `ResourceNamesSSMParamPrefixOutput` from your stack, and set `aws_region` (and `aws_profile` if needed):

    ```bash
    aws cloudformation describe-stacks --stack-name your-vams-stack \
      --query 'Stacks[0].Outputs[?OutputKey==`ResourceNamesSSMParamPrefixOutput`].OutputValue' \
      --output text
    ```

    Every table name and the `vectorReindexer` function name are then resolved from the deployment's SSM resource-name parameters (requires `ssm:GetParametersByPath` on the prefix).

6.  Do a dry run first. Every run is a dry run until you pass `--execute`, so the bare invocation changes nothing: `assetLocationFolderKeys` writes every asset location key it would change to its report; `assetLocationFileToFolder` writes the class of every asset whose location names a file to its report, with the versions and bytes a `move` would copy; `fileVersionHistoryBackfill` counts the history rows it would write; `orphanedTriggers` names every row it would delete; `bucketRegistrationLayouts` reports every asset bucket registration with its stored layout and the rows it would stamp `{assetId}`; `bucketReadConstraints` lists every role it would give the bucket read and the routes that qualify it; `vectorBackfill` passes `dryRun: true` to the reindexer, which counts instead of enqueuing; `systemPipelineRetirement` only reads.

    **Linux / macOS**

    ```bash
    chmod +x run_migration.sh
    ./run_migration.sh my_migration_config.json
    ```

    **Windows**

    ```powershell
    .\run_migration.ps1 -ConfigFile my_migration_config.json
    ```

    A dry run reports zero rows when there is nothing to do, so a zero-row result on its own is not evidence that the step is configured correctly — read the counts against what the deployment holds. The deploy in step 3 has already handled the retired built-ins: their `GLOBAL` pipeline and workflow rows are archived, their `fileUpload` trigger rows are deleted, and their past executions are kept. After that deploy, `orphanedTriggers` therefore usually reports 0 rows to delete. A row it does name belongs to a workflow archived before the upgrade, a workflow that no longer exists, or a retired built-in whose trigger delete did not complete during the deploy; the summary counts each reason separately. `Trigger rows examined` stays above 0 while the system pipeline's own trigger is registered. `systemPipelineRetirement` reports each retired pipeline and workflow as `archived (expected after the v2.7 deploy)`, and lists any of their executions still in flight and any workflow of yours that still references them.

7.  Set `"dry_run": false` in your copy of the config (the shipped template pins `true`, and `--execute` alone does not override it), then run the migration with `--execute`. `assetLocationFolderKeys` changes asset rows, `assetLocationFileToFolder` changes asset rows and moves records (a `move` copies files), `fileVersionHistoryBackfill` writes file version history rows, `orphanedTriggers` deletes rows, `bucketRegistrationLayouts` writes bucket registration rows, `bucketReadConstraints` writes constraints and `vectorBackfill` launches one Amazon Bedrock-billed execution per file, so the script echoes the resolved account, Region, and caller and asks you to type the account id. In automation, where stdin is not a terminal, pass `--confirm-account <12-digit id>`; the resolved account must equal it. No flag skips the check, and a run whose caller identity cannot be resolved is refused.

    **Linux / macOS**

    ```bash
    ./run_migration.sh my_migration_config.json --execute
    ```

    **Windows**

    ```powershell
    .\run_migration.ps1 -ConfigFile my_migration_config.json -Execute
    ```

    The migration runs thirteen steps in the order below. `--steps` selects a single step; the default (`all`) runs every one. In a real run, `assetLocationFileToFolder`, `fileVersionHistoryBackfill`, `vectorBackfill`, `metadataBackfill` and `assetLocationIndex` are skipped when `assetLocationFolderKeys` did not finish, because they read every asset's location after it; `fileVersionHistoryBackfill` is also skipped when `assetLocationFileToFolder` did not finish.

    | Step                              | `--steps` value               | What it does                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
    | --------------------------------- | ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
    | Comment and subscription keys     | `commentSubscriptionKeys`     | Required when the deployment has comments or subscriptions. Copies every v2.6 comment and subscription into the v2.7 tables keyed by database and asset id; an asset id several databases hold is placed by evidence (each subscriber by the asset topic it is on) or by `comment_subscription_resolution_file`, and the comments and subscribers it cannot place are reported. A database whose asset with the id was permanently deleted (an asset history `permanentDelete` record) counts as a candidate, and a row the evidence or the mapping gives to it is reported `noAsset`; a subscriber of a single candidate is copied only when it is on that asset's topic (else `notOnTopic`). Records each copy, so a repeat copies only what earlier runs left. Never changes a v2.6 row. Runs first.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
    | Asset location folder keys        | `assetLocationFolderKeys`     | Runs first of the location steps, before any step that walks every asset's location. Finds asset rows whose `assetLocation.Key` has no trailing `/`, no object at the key and objects under `{key}/`, writes them to its run's report `assetLocationFolderKeys-<mode>-report-<UTC time>.jsonl`, and on a real run appends the `/`. Per such key, one `HeadObject` and, when there is no current object, one `ListObjectVersions` on the key, at most one `ListObjectsV2` under `{key}/` and, when that lists nothing, one `ListObjectVersions` under `{key}/` (an archived folder), each `MaxKeys=1`; part (b) lists the versions of a single-file asset's copy `{key}/{name}`, one version of `{key}/{name}/{name}` and, when the copy exists, the versions of the key itself; paced, saves its scan position after every page (`--resume` continues a stopped run). Idempotent; **changes asset rows**. Keys with no objects, and keys it cannot read, are reported only. For a single-file asset whose companion folder holds a copy named like its file (`{key}/{name}`), it also moves that copy's file metadata, attributes, version entries, metadata versions and file version history from `/{name}` to `/{name}/{name}`, never over a record already there and never one edited during the move. A copy of the copy (`{key}/{name}/{name}`), whether or not the copy is still there, is reported for a move by hand. A record edited during the move, or a copy of the copy, keeps the step non-zero on a real run, which then skips `vectorBackfill`, `metadataBackfill` and `assetLocationIndex` until a re-run finishes it; a key it can never read keeps it non-zero too, so once its report is checked, run `--steps vectorBackfill` (or `metadataBackfill`) and `--steps assetLocationIndex` on their own. Run `vectorBackfill` after it. |
    | Asset location file to folder     | `assetLocationFileToFolder`   | Runs right after `assetLocationFolderKeys`. From v2.7 `POST /assets` refuses a `bucketExistingKey` that names a file, and this step converts the assets earlier releases created on a file. In place, without an Amazon S3 write, when the file's folder holds only the asset's keys: the location becomes that folder, and the records, vector items and search entries of the companion paths that change (`/{path}` becomes `/{file name}/{path}`) follow them. A key with nothing at it gets its `/`. Every other layout (other files in the folder, two file assets in one folder, a file at the base prefix root, another asset on the folder) is reported in `assetLocationFileToFolder-<mode>-report-<time>.jsonl` and left unchanged; for each such asset you can choose, in the resolutions file `asset_location_file_to_folder_resolutions`, to move the file into its companion folder (its S3 key changes) or to let the other files join the asset. Resumable; a converted asset is never converted twice; **changes asset rows**. See the migration README's Step 0b.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
    | File version history backfill     | `fileVersionHistoryBackfill`  | Runs right after `assetLocationFileToFolder`. Writes the file version history row each existing version of an asset file and each delete marker lacks (a version written before the history table existed, while no asset held its key, or when bucket sync's write failed), so every version shows a change source in File Versions, `vamscli file info --include-versions` and the MCP tools: from the version's own metadata after one `HeadObject` of it, and `direct` for a version without VAMS metadata and for a delete marker. A version without VAMS metadata is one written straight to Amazon S3 or one VAMS wrote before v2.6.0, which stamped no change source; both read `direct` after the upgrade, and the step records them as `direct` (`resolvedBy: upgradeBackfill`). A delete marker a VAMS move or rename left before v2.7 is recorded with that change source and user when the moved copy names its source version; other row-less markers are `direct`. One conditional `PutItem` per missing row, never over a row; no S3 object changes; resumable; a second run writes nothing. Run it soon after the upgrade: until then, file info of heavily versioned files written before the upgrade is slower. See the migration README's Step 0c.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
    | Orphaned trigger cleanup          | `orphanedTriggers`            | Enumerates every `fileUpload` trigger row through `TriggersByBaseTypeGSI`, joins it to the workflow table, and deletes rows whose workflow is archived or missing — including the retired built-ins' triggers. Idempotent; **deletes rows**.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
    | Bucket registration layouts       | `bucketRegistrationLayouts`   | Reads the S3 asset buckets table (one `Scan`) and reports every registration with its stored folder layout (`assetLayout`); a real run writes `{assetId}`, the layout of every registration before 2.7.0, on each row that stores none, conditional on it still being absent, and writes one report line per registration to `bucketRegistrationLayouts-<mode>-report-<UTC time>.jsonl`. The deployment stamps the same layout only on the rows of the registrations its configuration lists; a retired or run-time row stays without it, which readers treat as `{assetId}`, and this step reports and stamps it. So this is a check, not a required action; a repeat stamps nothing; **writes bucket registration rows**. Skipping it changes nothing.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
    | Bucket read constraints           | `bucketReadConstraints`       | For each role whose constraints allow `GET /buckets`, `POST /database` or `PUT /database/{databaseId}` (the update route decided for every database the deployment holds) and that has no `bucket` constraint, writes the bucket constraint the shipped role templates carry (`<role>-buckets`: `GET`, `bucketId` `contains` `.*`), so a role stored before 2.7.0 keeps its bucket listing and bucket choice. Reads the `api` and `bucket` constraints through the constraints table's `ObjectTypeIndex` and the database ids (one `Scan` of the database table) and decides each route as the authorizer does; changes no other constraint, reports users granted a route directly and roles whose constraints cannot be read without changing them, and writes one report line per role to `bucketReadConstraints-<mode>-report-<UTC time>.jsonl`. A repeat writes nothing for a role that still has a `bucket` constraint, but gives the bucket read again to a role whose `bucket` constraint was removed after the first run, so run it during the upgrade only; **writes constraints**. Skipping it: re-import the templates (step 8).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
    | Workflow state machine logging    | `workflowStateMachineLogging` | Turns execution data (state input and output) off on every workflow state machine VAMS built at run time and on the published version its executions start on, and points the workflow record at that version; a workflow saved by v2.6 otherwise keeps logging it until saved again. Changes only the logging setting (no definition, role or tracing change); a repeat changes nothing.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
    | Search value copies               | `searchValueCopies`           | Required on a deployment with OpenSearch and existing data, so keyword search ignores letter case in metadata and attribute values (#1302). The v2.7 deploy adds the `txt_md_values` and `txt_ab_values` fields to the existing indexes; this step invokes the deployed OpenSearch reindexer (`crOsReindexer`) so every asset and file document is written again with the lower-cased copy, in place (no index is cleared, search keeps answering). Until it has run, metadata and attribute values still match in the case they were written, as in v2.6. Skipped when OpenSearch is not enabled. Use `--async` for a large index.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
    | Vector index backfill             | `vectorBackfill`              | Invokes the deployed `vectorReindexer` with `{"operation": "enqueue", "skipIndexed": true}` (or `"both"` with `--clear-vectors`, or without `skipIndexed` with `--reanalyze-all`), which enumerates the latest live version of every file and enqueues one system-workflow execution per file that has no vector from the current embedding model yet. Skipped when vector search is not enabled on the deployment.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
    | Metadata backfill (opt-in)        | `metadataBackfill`            | With vector search off and the system pipeline on, and only with `generate_metadata_for_existing_files` or `--generate-metadata-for-existing-files`, invokes the `vectorReindexer` with `{"operation": "enqueue"}` so the system workflow analyzes every existing file (GenAI metadata, no vectors).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
    | System-pipeline retirement report | `systemPipelineRetirement`    | Lists retired-workflow executions still in flight, your workflows that reference a retired pipeline id, and role and user constraints whose criteria name a retired id, with guidance. Writes and repoints nothing.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
    | Asset location index (required)   | `assetLocationIndex`          | Writes `locationBucket` and `locationKey` on every asset row for the new `AssetLocationGSI`, verifies them, writes a report of the assets it could not index, and writes the completion marker last. No S3 call; resumable; a second run writes no row. A new deployment writes the marker at deploy and needs no run.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |

8.  Read the `bucketReadConstraints` report. The step has given a `bucket` constraint to every role allowed `GET /buckets`, `POST /database` or `PUT /database/{databaseId}` that had none, so those roles need nothing more. Add a `bucket` constraint by hand, after the deploy (a constraint on the new type is refused before it), only to each role it reports `unreadable` that lists buckets or creates or moves databases, to each user it lists that needs one, and to roles you create later. The shipped role templates use `bucketId` `contains` `.*` with `GET` (the deny overlay carries none); narrow it, for example to `bucketName` `starts_with` `team-a-`, to limit a team to its own buckets. If you skipped the step, re-import the templates for every role built from one, or add the constraint by hand; until then those roles list no bucket.

    ```bash
    vamscli role constraint permission-objects --json-output   # the bucket type and its four fields
    ```

9.  Give each role imported from the `database-readonly.json` or `global-readonly.json` template before v2.7 the template's `<role>-api-routes-unsubscribe` constraint, so its users can unsubscribe themselves. The seeded `basicReadOnly` role gets it on the deploy and needs nothing. Until a role has it, a user of the role who is subscribed to an asset sees **Subscribed** disabled on the asset page with the reason "Your role cannot unsubscribe from notifications.", and `DELETE /unsubscribe` answers `403`. Add the constraint with `<role>` replaced by the role name:

    ```bash
    vamscli role constraint create -c <role>-api-routes-unsubscribe --json-input '{"name":"<role>-api-routes-unsubscribe","description":"Allow users to unsubscribe themselves from asset notifications","objectType":"api","criteriaAnd":[{"field":"route__path","operator":"equals","value":"/unsubscribe"}],"criteriaOr":[],"groupPermissions":[{"groupId":"<role>","permission":"DELETE","permissionType":"allow"}]}'
    ```

    The **Constraints** page creates the same constraint. The grant takes effect within about a minute, when the role's cached policy expires. See [Permissions](../developer/permissions.md#database-read-only).

:::note[Every step is safe to repeat]
`assetLocationFolderKeys` appends the `/` only while the key is still the one it read, never overwrites a record it moves, and skips every single-file asset row it marked done (`assetLocationCopyRecordsMovedAt`), so a second run finds nothing. File metadata and attribute records carry no time: run the step before users edit metadata on single-file assets, because it moves every such record at `/{name}` of an asset whose copy exists. `assetLocationFileToFolder` never reads a row it completed again and leaves a refused row unchanged; a row it left `pending` is resumed, moving only the records still at their old paths and copying only the versions not yet copied, so a second run converts no asset twice. `fileVersionHistoryBackfill` writes a row only where none is, so a second run writes nothing. `orphanedTriggers` deletes only rows whose workflow is archived or missing, so a second run finds nothing. `bucketRegistrationLayouts` records `{assetId}` only on a registration row that stores no layout, so a second run stamps nothing. `vectorBackfill` re-embeds files in place — each vector item is keyed on the file path and S3 version, so a repeat overwrites the same items — and the system workflow's `perInputFileVersion` lock drops a duplicate launch for a version that is still running. The opt-in `metadataBackfill` step can be repeated, but each repeat analyzes every file in scope again, at one analysis run per file. `systemPipelineRetirement` only reads. `commentSubscriptionKeys` records each comment and subscriber it copies, and a later run (for example after you add entries to `comment_subscription_resolution_file`) copies only the ones earlier runs left, so it never brings back a comment deleted, a subscriber unsubscribed or a subscription deleted on v2.7 since. `bucketReadConstraints` writes nothing for a role that already has a `bucket` constraint, its own included, so a second run writes nothing for the roles the first one changed; it cannot tell a role whose `bucket` constraint an administrator removed after the first run from one that never had one, and gives that role the bucket read again, so run it during the upgrade only. `assetLocationIndex` writes only rows whose two attributes are missing or differ from the row's location, so a second run writes nothing.
:::

:::note[Assets created on a file are converted by `assetLocationFileToFolder`]
v2.7 creates an asset on a folder only. Assets that earlier releases created on a file through `bucketExistingKey` keep working in v2.7 as single-file assets, and the `assetLocationFileToFolder` step converts each one into a folder asset. Read its dry-run report before the real run: an asset it refuses stays single-file until you resolve it, by a `move` or `include-siblings` line in the resolutions file or by hand. A `move` is refused when the file lies inside another asset's location (an ancestor folder asset, or a file asset whose companion folder holds it), and `include-siblings` when the folder's other files do: such an asset stays single-file, which v2.7 keeps serving; see [#2111](https://github.com/awslabs/visual-asset-management-system/issues/2111). A move puts the file at `{key}/{file name}` (its old key keeps the old versions behind a delete marker until the asset or the moved file is permanently deleted), so update any tool outside VAMS that reads the old key. The step moves each changed companion path's vector items with it, so nothing is analysed again, and re-indexes the changed files for search; a search document left at an old path is listed in the report, and one run of the reindex utility with `--clear-indexes` removes them. Under `--steps all` a real run that leaves a conversion unfinished skips `vectorBackfill` and `metadataBackfill`. Run the step in a quiet window after backing up the asset and file tables, and wait a minute before writing to converted assets.
:::

:::note[`assetLocationIndex` is required, and nothing changes until it completes]
`assetLocationFolderKeys` runs first of the location steps (after `commentSubscriptionKeys`) and `assetLocationIndex` last: the index is built from the location keys the folder-keys step fixes, so under `--steps all` the index step runs after it and, in a real run, is skipped when it did not finish (`assetLocationIndex: skipped: assetLocationFolderKeys did not finish; re-run it until it exits 0, or check its report and run this step on its own`). Run them one at a time in the same order. A key the folder-keys step can never read (an unregistered bucket) keeps it non-zero on every run: once you have checked its report, run `--steps assetLocationIndex` on its own. A key the folder-keys step fixes after the index step ran keeps its `locationKey` in step. v2.7 adds an index of every asset's bucket and stored location (`AssetLocationGSI`). The deploy creates it empty and new assets are written with its attributes; the step fills it for the assets that existed before. Until the step has written its completion marker, an asset's file list, file info, downloads and Download as Zip still show the files of another asset stored inside its folder, as in v2.6; archiving, unarchiving and permanently deleting an asset, and deleting, archiving or moving a file or folder, already leave those files, and the files of another asset on the same location, alone. VAMS makes no decision from the index until the step has written its completion marker, the SSM parameter `<resource_names_ssm_param_prefix>/dataMigrations/assetLocationIndex`, so behaviour is unchanged until then. Run it once after an upgrade (a new deployment's deploy writes the marker, and running the step there anyway is harmless; an A/B Stack B runs it after its asset table is copied, see step 4 of the [A/B deployment steps](#ab-deployment-steps)), and read its report (`asset_location_index_report.json`): assets it could not index (for example a bucket removed from the configuration) and locations held by two assets or nested inside another asset's folder, which you resolve by archiving one of the assets and running the step again (the shared or nested files stay in place: they belong to the asset that keeps the location; see the troubleshooting guide's "Bucket Sync Rejected-Record Queue Holds Messages"). An asset whose location is its bucket's own asset prefix, which VAMS refuses to create since v2.6.1, is indexed and listed for review. Each row it writes is one asset-table change for the search index and, where enabled, compliance, Garnet and Physna; `asset_location_writes_per_second` (default 25) sets the pace. The stack removes the marker when you remove VAMS or deploy v2.6 over this release: the custom resource that writes it on a new deployment deletes it, whichever step wrote it, and a failed delete is logged without failing the stack operation (then delete it with `aws ssm delete-parameter --name <resource_names_ssm_param_prefix>/dataMigrations/assetLocationIndex`). The assets created under v2.6 are not indexed, so after you upgrade to v2.7 again, run the step again.
:::

:::note[Objects synced before the upgrade keep their metadata; tagging them is optional]
From v2.7 bucket sync no longer copies a directly written object onto itself to add `databaseid`, `assetid` and `vams-changesource` metadata; it writes the object tags `VAMS:databaseId` and `VAMS:assetId` on each file version it syncs. Objects synced by earlier releases keep their metadata and have no tags. To tag them, run the reindex utility with `--tag-synced` after `assetLocationIndex` has completed: `python reindex_utility.py --tag-synced --dry-run --resource-names-ssm-param-prefix <prefix>`, then the same command without `--dry-run`. It is never run automatically. See [Tag objects that carry VAMS metadata](../developer/utilities/reindex.md#tag-objects-that-carry-vams-metadata---tag-synced). An external bucket whose policy grants a list of actions instead of `s3:*` needs `s3:GetObjectTagging`, `s3:GetObjectVersionTagging`, `s3:PutObjectTagging` and `s3:PutObjectVersionTagging` added for the tags; without them its files are still synced and indexed, untagged. See [VAMS object tags](external-s3-setup.md#vams-object-tags).
:::

:::note[`vectorBackfill` follows the deployment's vector search switch]
The step reads the deployment's `VECTORSEARCH` feature switch before it does anything. Without it, vector search is off: the step logs `Vector search is not enabled on this deployment, so there is nothing to re-index; vectorBackfill skipped.`, the closing summary prints `vectorBackfill: skipped: vector search is not enabled`, and the run exits `0`, under `--steps all` and `--steps vectorBackfill` alike. The switch set with no reindexer to invoke, or a state the script cannot read, fails the step instead; it is never skipped on an error.

-   **Upgrading with vector search on:** run the migration after the deploy, and `vectorBackfill` embeds the files that existed before the upgrade.
-   **Upgrading with vector search off:** the migration skips `vectorBackfill`, and nothing else is needed.
-   **Turning vector search on later on a 2.7 deployment:** deploy with `app.vectorSearch.enabled: true`, then run the migration again with `--steps vectorBackfill` (or set `app.vectorSearch.reindexOnCdkDeploy` to `true` for one deploy, or invoke the reindexer directly; see [Reindexing](../concepts/vector-search.md#reindexing) and [Reindexing on deploy](../concepts/vector-search.md#reindexing-on-deploy)). The run launches one execution per file in scope and bills one analysis and one embedding for each, as on an upgrade; `--limit 25` shows the per-file cost first, and [Backfilling an existing library](../overview/costs.md#backfilling-an-existing-library) gives the cost per file.
-   **Turning vector search off and on again:** the vectors written before survive and are searchable again once the re-created index is active, and the same `--steps vectorBackfill` run embeds the files whose pipeline runs completed while it was off (see [Reindexing](../concepts/vector-search.md#reindexing)).
-   **With or without Amazon OpenSearch Service:** natural-language search works in both; with OpenSearch it also accepts the keyword search's metadata, tag, and location filters, and with a provisioned domain or a private Serverless collection its functions run in the VPC. See [Filters with and without Amazon OpenSearch](../concepts/vector-search.md#filters-with-and-without-amazon-opensearch).
-   **Upgrading with vector search off and the system pipeline on:** `vectorBackfill` is skipped. To analyze the files that existed before the upgrade (GenAI metadata, no vectors), set `generate_metadata_for_existing_files` to `true` in the config or pass `--generate-metadata-for-existing-files`, and the `metadataBackfill` step runs the reindexer's `enqueue`; without it the step is skipped. With vector search on, `metadataBackfill` is skipped because `vectorBackfill` already analyzes every file, and with the pipeline off both are skipped.
-   **Turning the pipeline on later with vector search off:** deploy, then run the migration with `--steps metadataBackfill --generate-metadata-for-existing-files`. It costs one analysis run per file in scope; `--limit 25` shows the per-file cost first.

The reindexer's operations are described under [Reindexing](../concepts/vector-search.md#reindexing).
:::

:::warning[`vectorBackfill` launches one execution per file and bills Amazon Bedrock for each]
The step returns when the reindexer has **enqueued** the work; the executions run on afterwards, and at most `app.vectorSearch.indexingConcurrency` of them run at once: each holds one of the workflow's reindex slots from its launch until it ends, and a launch that finds every slot in use waits in the launch queue (a wait is not a failure and never moves the file to the launch queue's dead-letter queue). A waiting file checks for a free slot again after a delay that grows from 30 seconds to 15 minutes, held to 3 seconds per file in the launch queue (at least 30 seconds), so with fewer than 300 files waiting the last files of a run start within that shorter delay of a slot freeing, and with more a file can start up to 15 minutes after one frees. Uploads and manual runs of the workflow are not held back and do not count against the cap. Each one renders or extracts the file, calls the analysis model, and calls the embedding model. Because those executions are the cost, a real `vectorBackfill` run — with or without `--clear-vectors` — passes through the same account-id confirmation as the row-deleting step. The step prints the reindexer's response (`reindexRunId`, `phase`, `deleted`, `enqueued`, `chunks`, `continued`, `invocations`, and `tableEmpty` once a clear has finished) and the reindex run id as the executions-list filter value: the run's executions carry an execution group id of the form `vec-<runId>-<chunk>` (chunks numbered from 0, one per 1,000 files).

```bash
vamscli execution list --group-id vec-<runId>-0 --auto-paginate
vamscli execution list --workflow-database-id GLOBAL --workflow-id system-genai-metadata --trigger-type System-Reindex --status RUNNING
```

Reindex executions are stored with trigger type `System-Reindex`, so a chunk can be aborted with `vamscli execution abort <executionId> --group-id vec-<runId>-<chunk> --yes`. They stay in the executions list like any other run; removing them afterwards is an operator task (`vamscli execution permanent-delete`). Pass `--limit N` on a first run to enqueue only `N` files, and `--async` on very large deployments so the invoke returns immediately. A dry run starts nothing, so its summary labels the counts `Would delete` and `Would enqueue` and prints no watch commands.

The backfill embeds live files only. The files of an archived asset and a file behind a delete marker are not embedded, so `--include-archived` does not find a file archived before the upgrade. Unarchiving such a file (`vamscli assets unarchive <assetId> --unarchive-files`, or a file unarchive) queues its embedding through the same launch queue, and the file is searchable once that execution finishes.

A repeat run skips the files whose current version already has a vector from the current embedding model, so it analyzes only what an earlier run did not finish; the summary prints the skipped count. Wait for an earlier run's executions to finish before repeating the step, since a file still queued or running has no vector yet and is enqueued again. `--reanalyze-all` analyzes every file again.

`--clear-vectors` (reindexer operation `both`) deletes **every** stored vector before re-embedding, so natural-language search returns nothing until the executions complete. It is off by default and needed only for a rebuild from scratch or a model change.
:::

:::note[Changing the embedding model later]
The vector index is created for one embedding model and dimension count (index name `vec-<model slug>-<dimensions>`), and an item whose model differs from the configured index is never written. Changing `embeddingDimensions` on a populated index is not supported. To change the model:

1. While vector search is still enabled, invoke the `vectorReindexer` Lambda directly with `{"operation": "clear"}` and wait for it to report the table empty. Clearing first avoids write rejections on old-model items during the swap.
2. Set `app.vectorSearch.enabled: false` and deploy; wait until `aws dynamodb describe-table` shows no vector index on the table (CloudFormation returns while the index is still deleting, and a create during that window fails with `LimitExceededException`).
3. Set the new `app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId` (and `embeddingDimensions`), set `app.vectorSearch.enabled: true`, and deploy. The new index is created on the empty table.
4. Run the `vectorBackfill` step with `--execute` and **without** `--clear-vectors`. `POST /search/nlp` answers `503` until the index is `ACTIVE`.

:::

:::warning[Executions of the retired workflows]
An execution of a retired workflow that was `RUNNING` during the deploy cannot finish: its inner state machine was deleted with the retired nested stack, so no task token arrives and the workflow records it `FAILED` when the task times out (5 hours for GenAI 3D Metadata Labeling, 15 minutes for CAD/Mesh Metadata Extraction). Abort them beforehand (step 1) or afterwards from the `systemPipelineRetirement` report; abort and permanent delete tolerate the missing sub-resources. Full-mode log retrieval for those executions lists the deleted log group under `warnings`; the truncated log stored on the execution row is what remains.
:::

For the IAM policy, the rollback table, and per-step details, see the [v2.6 to v2.7 migration README](https://github.com/awslabs/visual-asset-management-system/blob/main/infra/deploymentDataMigration/v2.6_to_v2.7/upgrade/v2.6_to_v2.7_migration_README.md).

v2.7 moves add-on code out of the core list files into add-on files beside them, and adds fork extension points ([Extending VAMS in a Fork](../developer/customizing-vams.md)). No data migration is needed. A default deployment needs no action. The changes below affect a deployment that enabled a licensed viewer, a GPU pipeline, a pipeline with `useCodeBuild: true`, or set `app.compliance.autoLoadDefaultSchema` to `true` with `app.metadataSchema.autoLoadDefaultAssetSchema` set to `false`, roles that need compliance access, a fork that references the moved names, scripts that call the API or VamsCLI directly, custom pipelines, and parsers that read the audit logs.

-   **Licensed viewers are configured in the add-on viewer file.** The `vntana-viewer` and `veerum-viewer` entries move, unchanged and still disabled, from `web/src/visualizerPlugin/config/viewerConfig.json` to `web/src/visualizerPlugin/config/addonViewerConfig.json`. A deployment that enabled one by setting `"enabled": true` in `viewerConfig.json` sets it on the same entry in `addonViewerConfig.json` instead. If a merge leaves a copy of the entry in `viewerConfig.json`, delete that copy and keep only the add-on entry. The install scripts in `web/customInstalls/vntana/` and `web/customInstalls/veerum/` and their `postinstall` entries are unchanged, and they now read the add-on file to decide whether to fetch the vendor package.
-   **`PHYSNA_ADDON` is an add-on feature switch.** It moves from `VAMS_APP_FEATURES` (`infra/common/vamsAppFeatures.ts`) to `ADDON_APP_FEATURES` (`infra/common/addonAppFeatures.ts`). The published value is unchanged, so `/api/secure-config` and the web interface see the same `featuresEnabled` list. CDK code that referenced `VAMS_APP_FEATURES.PHYSNA_ADDON` imports `ADDON_APP_FEATURES` instead. In the CLI, `FEATURE_PHYSNA_ADDON` moves to `vamscli/addon_constants.py` and is re-exported from `vamscli.constants`, so existing imports keep working.
-   **The Physna viewer request model moves.** `backend/backend/models/physnaViewer.py` is now `backend/backend/models/addon/physnaViewer.py`, with no re-export at the old path. Code that imports `models.physnaViewer` imports `models.addon.physnaViewer`.
-   **An expired or invalid credential answers `401`.** The API's authorizer answers an expired, invalid or missing token, and an unknown, disabled or expired API key, with `401` `{"message": "Unauthorized"}`; earlier releases answered `403`. A `403` from the authorizer now means it accepted the credential and refused the request (an IP restriction, or an API key whose user has no roles). The web app and VamsCLI handle both codes. A direct API client or script that refreshes its token only on `403` must also refresh on `401`. See [When a Credential Is Not Accepted](../api/authentication.md#when-a-credential-is-not-accepted-401-and-403).
-   **External OAuth tokens need `exp` and `iss`.** With `app.authProvider.useExternalOAuthIdp`, the authorizer refuses a token that has no `exp` or no `iss` claim; earlier releases accepted a signed token without `exp`. Check that the identity provider's access tokens carry both claims before updating. See [External OAuth IdP](configuration-reference.md#external-oauth-idp-appauthprovideruseexternaloauthidp).
-   **`vamscli execution details-metadata` is renamed to `vamscli execution details metadata`.** `execution details` is now a group: `execution details <id>` still returns the whole detail view unchanged, and `execution details metadata|files|results <id>` page one part of it. A script or integration that runs the flat `details-metadata` form fails with "No such command" after the CLI update; change it to the nested form. See [execution details metadata](../cli/commands/executions.md#execution-details-metadata).
-   **`execution.status.json` is a reserved results file name.** The process-output step reads an object of that name directly under a pipeline's results prefix (`outputS3AssetResultsPath`) as a status report: `"status": "FAILED"` records the execution `FAILED`, and so does a file that is not a JSON object whose `status` is `SUCCEEDED` or `FAILED`. A custom pipeline that writes a file of that name for another purpose renames it before the update, or its executions are recorded `FAILED`. See [Writing outputs](../pipelines/custom-pipelines.md#writing-outputs).
-   **Built-in pipeline outputs are written beside their input, and manifest entries carry `assetRootBucket`.** Built-in pipelines take an input's place in its asset from the workflow manifest, so a run over an asset created with `bucketExistingKey`, in a bucket with a base prefix, or in a chained workflow step writes its outputs beside the input file; v2.6 wrote them to the asset's top folder. Outputs already in the top folder stay there. Each manifest input file entry also carries `assetRootBucket`, the bucket its `assetRootS3Key` is in, which is not the entry's `bucket` for an input an earlier step wrote. A custom pipeline that joins `bucket` with `assetRootS3Key` joins `assetRootBucket` instead. See [Reading the manifest](../pipelines/custom-pipelines.md#reading-the-manifest).
-   **A manifest's `assetRootS3Key` has no leading `/`.** For an asset whose stored location key starts with `/` (such as `/scans/`), each workflow manifest input entry's `assetRootS3Key` and the `{{firstAssetFileAssetRootS3Key}}` template tag name the location without it (`scans/`), the start of the entry's `key`, at every step; v2.6 named the stored `/scans/`. Built-in pipelines read the new form. A custom pipeline that removed the leading `/` itself is unaffected; one that compared the value with the asset's stored location compares it with the location without its leading `/`. The workflow execution input records keep the stored location. See [Reading the manifest](../pipelines/custom-pipelines.md#reading-the-manifest).
-   **Workflow concurrency restrictions are locks.** `perAsset` locks each selected input asset, `perInputFile` each selected input file, and the new `perInputFileVersion` each selected file version, in the new `WorkflowExecutionLocksStorageTable`. A launch on a scope that a running execution of the workflow holds answers `400` with a message naming the scope, and the `limit could not be fully confirmed` warning is no longer returned; a script that launched on a held scope and read the warning handles the `400` instead. Executions already running when the update is deployed hold no lock, so a second launch on the same scope is not refused until they end. Where two runs on one scope must never overlap, let running executions finish, or abort them, before updating. See [Concurrency restriction](../api/workflows.md#concurrency-restriction).
-   **Audit records echo a short request, and the authorization record's `action` is the route's action.** Authorization, error, auth change and auth other records, and the API authorizer's own authorization record, echo a short request (request ID and time, method, path, route, path parameters and connection address) instead of the whole masked request; the authorizer's record no longer carries the request headers or `methodArn`. The authorization record's `action` is the route's action (for example `assetUpdate`), and the checked HTTP method moves to `legacy.action`. A SIEM parser that read request body or header fields from those echoes reads the [action record](../developer/audit-logging.md#action-records) of the same `request.requestId` instead, and one that read the method from `action` reads `legacy.action` or `request.method`. See [Authorization Events](../developer/audit-logging.md#authorization-events).
-   **Permission object types are listed by the API, not fixed.** `objectType` in the constraint APIs and in `documentation/VAMS_API.yaml` is no longer a closed list of the core types, because a deployment can register more. A client that validated it against the old list reads the accepted types from `GET /auth/constraints/permissionObjects`.
-   **Compliance deploys with every stack.** The update adds five Amazon DynamoDB tables, ten AWS Lambda functions and the `/compliance/*` API routes. No compliance behavior applies until a schema is bound to a database or asset. The seeded `admin` role receives allow-all constraints on the four compliance object types (`complianceSchema`, `complianceEvaluation`, `complianceCascade`, `complianceBinding`). The seeded `basicReadOnly` role and roles built from the other shipped templates receive none, so their users see no Compliance section in the navigation and are refused by the compliance API; apply `compliance-admin.json`, `compliance-readonly.json` or `compliance-global-admin.json` to the roles that need it (see [Compliance: Permissions](../user-guide/compliance.md#permissions)). With no `app.compliance` block or no `autoLoadDefaultSchema` key, `app.compliance.autoLoadDefaultSchema` follows `app.metadataSchema.autoLoadDefaultAssetSchema`, so a v2.6 configuration that turned the default asset schema off upgrades unchanged. When it is on, the update seeds the GLOBAL `default-compliance-schema`, whose rule reads the GLOBAL `defaultAsset` metadata schema. Only an explicit `autoLoadDefaultSchema: true` with `autoLoadDefaultAssetSchema` set to `false` fails validation; set one of them the other way before deploying.
-   **Writes made while the storage stack updates may need a reindex.** The update changes the stream of the asset-link, asset-link-metadata, asset-file-metadata and file-attribute tables to carry both item images, so that a delete record carries the deleted row. Amazon DynamoDB cannot change a stream's view in place: AWS CloudFormation disables each of the four streams and enables a new one about 10 seconds later. Until the new stream carries records, about 10 to 20 seconds in all, those tables have no stream. A metadata write (asset or file), a file-attribute write or an asset-link create or delete made in that window produces no stream record, so it never reaches the search index or the compliance trigger. Writes before and after the window are delivered, including the ones the indexer relays read up to a minute late while they move to the new streams. The asset table and file uploads are not affected.

    The window is the four `UPDATE_IN_PROGRESS` to `UPDATE_COMPLETE` events of the tables in the storage nested stack's AWS CloudFormation events (its name contains `StorageResourcesBuilder`). Nothing is needed when nothing was written then, for example when the update ran in a maintenance window. Otherwise, after the update:

    1. Bring search up to date with the [reindex utility](../developer/utilities/reindex.md): `python reindex_utility.py --function-name <reindexer-function> --operation both`. A deployment without OpenSearch skips this step.
    2. For compliance, evaluate each database that has a compliance schema bound with automatic evaluation: `vamscli compliance sweep -d <databaseId>`, or `vamscli compliance sweep -n <schemaName>` per bound schema. Each command calls the API until every asset has been evaluated once. On an update from v2.6 compliance is new, nothing can be bound during the update, and this step does not apply.

    An item written in the window and not reindexed stays stale in search until it is written again. The compliance trigger's queue and its subscriptions to the indexer topics are created with the storage stack, before the API stacks, so no change is lost between the storage update and the moment the trigger starts reading its queue: such changes wait in the queue and are recorded, with their own time, once it does.

-   **CodeBuild image repositories are encrypted with the VAMS KMS key.** With `app.useKmsCmkEncryption.enabled` set to `true`, the Amazon ECR repository of each pipeline configured with `useCodeBuild: true` (coordinate transform, Gaussian splat toolbox, NVIDIA Cosmos, NVIDIA GR00T and Isaac Lab training) is encrypted with the VAMS key; earlier releases left these repositories on AES-256. Amazon ECR cannot change a repository's encryption, so the update replaces each repository: AWS CloudFormation creates the new one (the coordinate transform repository as `<name>-<baseStackName>-<region>-coordtransform-kms`), points the AWS Batch job definitions at it, starts a build of the image into it, and deletes the old repository with its images. The deployment does not wait for the builds, so a job submitted before its pipeline's build finishes fails to pull the image. Wait for the build to succeed before running the pipeline. The project name is an output of the pipeline's nested stack, not of the root stack: in the AWS CloudFormation console, open the pipeline's nested stack (its name contains `CoordinateTransformBuilderNestedStack`, `SplatToolboxBuilderNestedStack`, `CosmosBuilderNestedStack`, `Gr00tBuilderNestedStack` or `IsaacLabTrainingNestedStack`) and read the output whose key contains `CodeBuildProject` (the NVIDIA Cosmos stack has one per model family). This command prints the status of the project's newest build, `IN_PROGRESS` while it runs; run the pipeline once it prints `SUCCEEDED`:

    ```bash
    aws codebuild batch-get-builds \
        --ids "$(aws codebuild list-builds-for-project --project-name <PROJECT_NAME> \
            --no-paginate --query 'ids[0]' --output text)" \
        --query 'builds[0].buildStatus' --output text
    ```

    The AWS CloudFormation execution role needs `kms:CreateGrant`, `kms:DescribeKey` and `kms:RetireGrant` on the key, which the default CDK bootstrap role has; see [Amazon Elastic Container Registry](../architecture/aws-resources.md#amazon-elastic-container-registry). With the setting `false`, the repositories are unchanged, and each image is rebuilt once into its existing repository because the build trigger now carries the repository URI.

-   **Media previews are off unless the configuration turns them on.** v2.7 adds `app.pipelines.useMediaPreviews` (Media Preview Thumbnail: previews for images, TGA/TIFF and video). A configuration that has no `useMediaPreviews` block keeps media previews off, and the shipped `config.json` and templates leave them off too, because the pipeline needs the Global VPC. To enable them set `app.pipelines.useMediaPreviews.enabled` to `true` with `app.useGlobalVpc.enabled` set to `true`; the update then deploys the shared 3D Preview Thumbnail container with the media paths. A deployment that already runs the 3D Preview Thumbnail pipeline gets a new container image (the image gains `av`, `tifffile` and `imagecodecs`) and new openPipeline environment variables, and registers no media workflow until the block is enabled. Once enabled, the deploy registers the Media Preview Thumbnail pipeline and workflow `GLOBAL/preview-media-thumbnail` as [system records](../pipelines/system-pipelines.md) in `SYSTEM - Preview`, with their file-upload trigger set from `useMediaPreviews.autoRegisterAutoTriggerOnFileUpload`; setting `enabled` back to `false` archives them on the next deploy. No migration step reads or writes them. See [3D and Media Preview Thumbnail Pipelines](../pipelines/3d-thumbnail.md).
-   **The execution routes run on four Lambda functions.** The execution service handler now runs as four functions, each on a role that holds only what its routes use and none of them on a customer managed policy: `executionService` keeps the execution lists, abort and re-run; `executionDetails` serves `GET /workflows/executions/{executionId}/details` and its `metadata`, `files` and `results` pages; `executionLogs` serves `GET /workflows/executions/{executionId}/logs`; and `executionPermanentDelete` serves `DELETE /workflows/executions/{executionId}/permanent` and is the only role that can delete execution records. While the update deploys, the execution service stops serving the moved routes, and loses their permissions, before the API is re-pointed to the new functions, so for a few minutes a details, logs or permanent delete request may fail with `500` or `404`; nothing is partly deleted or changed, and the requests succeed once the deployment finishes. This window (about two and a half minutes of `500` or `404` on details and logs in a measured upgrade) is expected. The lists, abort and re-run keep working throughout on an upgrade from a released v2.6 stack. A deployment that sets `app.iamRoleConfig.useCustomVamsStackRoles` without `generateReportOnly` adds pre-created roles for the new functions' `executionDetails/ServiceRole`, `executionLogs/ServiceRole` and `executionPermanentDelete/ServiceRole` construct paths to `precreatedRoles` before the update (the IAM policy report lists their statements), and updates the execution service's and the execute handler's pre-created roles to the statements the report lists for them.
-   **Pre-created roles need the v2.7 report.** A deployment that sets `app.iamRoleConfig.useCustomVamsStackRoles` without `generateReportOnly` regenerates the IAM policy report on the v2.7 code before the update (see [VAMS stack role customization](configuration-reference.md#vams-stack-role-customization-vamsstacks)). v2.7 adds roles that every deployment builds, among them the compliance functions, the Download as Zip service and its sweep state machine, and on an Amazon CloudFront deployment the origin verification secret's rotation function, besides the execution and copy engine roles named below. Synthesis fails while a new role has no entry in `precreatedRoles`, so add one for each new construct path in the report. It also adds statements to existing roles, for example the asset buckets table read that the download and stream functions need for buckets in another Region. Synthesis does not check those: update every existing pre-created role to the statements the report now lists for it before deploying, or calls that need a new statement fail at run time.
-   **Large workflow outputs and large API uploads use a copy engine.** Workflow outputs over 1 GiB, and API uploads over 5 GiB, are copied into the asset by a new AWS Step Functions state machine whose Lambda function (`largeObjectCopy`) has its own role, with one job row per copy in the new `LargeObjectCopyJobsStorageTable` table. No data migration is needed. Five things change for an existing deployment:
    -   **External bucket policies that name VAMS roles.** An external or cross-account asset bucket whose policy lists VAMS role ARNs, rather than the VAMS account as [External Amazon S3 bucket setup](external-s3-setup.md#step-1-configure-the-s3-bucket-policy) recommends, must add the service role of the `largeObjectCopy` function (and its KMS key policy the same, when the bucket uses its own key). Otherwise large outputs and large uploads to that bucket fail after the update. A deployment that sets `app.iamRoleConfig.useCustomVamsStackRoles` adds a pre-created role for that function's construct path.
    -   **Longer runs.** A run with large outputs stays `RUNNING` while they are copied (at most 48 hours) and holds its concurrency locks for that time. Each workflow uses the wait the next time it is launched.
    -   **Permissions boundary.** The workflow output step, the error handler, the execution service and the execution details function now call the copy engine through resource-based permissions on its function. A deployment that sets `environments.aws.PermissionBoundaryArn` must allow `lambda:InvokeFunction` in the boundary; these grants are not in the role policies, so the IAM policy report does not list them (see [IAM role customization](configuration-reference.md#iam-role-customization-environmentsaws)).
    -   **No configuration.** The copy engine's sizes, batching and wait are fixed (see [Large Output Limits](../additional/quotas.md#large-output-limits)).
    -   **Rollback while copies run.** Rolling back to an earlier release while copies are running leaves their multipart uploads open. On the VAMS-created asset bucket, its existing lifecycle rule aborts incomplete multipart uploads after 7 days. On an external bucket, list them with `aws s3api list-multipart-uploads --bucket <BUCKET>` and abort them with `aws s3api abort-multipart-upload`, or add an abort-incomplete-multipart-upload lifecycle rule.
-   **Download as Zip deploys its storage on every stack and keeps a zip download for 7 days.** The update adds the `ZipDownloadRequestsStorageTable` table and two `vams.preparedDownloads/` lifecycle rules on the auxiliary bucket (archives expire after 7 days; an incomplete upload is aborted after a day) whatever `app.pipelines.useZipDownloads.enabled` says. With it enabled (it requires `app.useGlobalVpc.enabled`), the deployment registers the Zip Archive system pipeline and workflow `GLOBAL/utility-zip-archive` and, with `app.useGlobalVpc.addVpcEndpoints`, the AWS Batch, Amazon ECR API and Amazon ECR Docker interface endpoints, one of each per VPC, shared with the other AWS Fargate pipelines. No migration step reads or writes any of them. The retention is fixed, not configuration.
-   **A later key change needs one extra deployment for the explicitly named repositories.** Changing to a different key while the CMK stays on (for example, setting `optionalExternalCmkArn` on a deployment that uses the VAMS-generated key) replaces the repositories again, but the coordinate transform, COG conversion, Video SOP/BOM Extraction and GenAI CAD STEP agent repositories keep their names, so that update fails. Deploy once with `useCodeBuild` set to `false` on `app.pipelines.useConversionCoordinateTransform`, `app.pipelines.useCogConversion` and `app.pipelines.useGenAiVideoSopBom` (whichever is enabled), which builds the image with local Docker for that deployment and removes the repository, then set it back to `true` and deploy again. Do the same with `app.pipelines.useGenAiCadStepAgent.useCodeBuild` on the CAD STEP agent's `fargate` runtime; its `agentcore` runtime requires CodeBuild, so deploy once with `useGenAiCadStepAgent.enabled` set to `false` instead.

-   **The route listings follow the enabled add-ons.** `GET /auth/routes/api` and `GET /auth/routes/api/allowed` leave out the routes of an add-on the deployment has not enabled, for example the Physna viewer route without Physna Sync, and `POST /search/nlp` while natural-language search (`app.vectorSearch.enabled`) is off, so the constraint editor no longer offers them and no denial is recorded for them. The listing functions read the enabled add-on switches from a new `ADDON_FEATURES_ENABLED` environment variable the stack sets; no action is needed. A constraint that names such a route is kept and applies again once the add-on is enabled.
-   **API key names that start with `temporary-session-` are reserved for temporary session keys.** Creating an API key whose name carries the prefix is refused (`400`), and a call authenticated with such a key cannot create or update API keys (`403`). A deployment with no key named with the prefix needs no action; an existing key named with it keeps authenticating, so replace it with a key under another name if its holder creates or updates API keys.
-   **A call authenticated with an API key cannot create API keys or change an API key's expiration.** `POST /auth/api-keys` and `POST /auth/user/api-keys` answer `403`, and so does a `PUT` on either key route that sets `expiresAt` (a clear with `""` on the administrative route included), whatever the key's roles grant. Listing, reading, deleting, description changes, deactivating and reactivating still work with a key; a reactivated key still stops working at its stored `expiresAt`. Automation that creates, rotates or extends keys with an API key must sign in through the deployment's identity provider (Amazon Cognito or the external OAuth identity provider) instead; users signed in that way are unaffected.
-   **Read-only roles can export assets.** `POST /database/{databaseId}/assets/{assetId}/export` (`vamscli assets export`) is a read, and the update grants it to the seeded `basicReadOnly` role, whose default constraints are rewritten on every deployment, so no action is needed for that role. A role imported from the `database-readonly` or `global-readonly` template before this release keeps its stored constraints and still receives `403` on export. To grant it, add the template's `<role>-api-routes-export` constraint to the role, with `<role>` replaced by the role name in both places:

    ```bash
    vamscli role constraint create -c <role>-api-routes-export --json-input '{"name":"<role>-api-routes-export","description":"Allow requesting an asset export","objectType":"api","criteriaAnd":[{"field":"route__path","operator":"equals","value":"/database/[^/]+/assets/[^/]+/export"}],"criteriaOr":[],"groupPermissions":[{"groupId":"<role>","permission":"POST","permissionType":"allow"}]}'
    ```

    The API takes the permission as `groupId`, `permission` and `permissionType`, not the template's `action` and `type`. The **Constraints** page creates the same constraint. The grant takes effect within about a minute, when the role's cached policy expires. Re-importing the whole template instead adds a second copy of every constraint. A role imported before the template carried `<role>-api-routes-download` is fixed the same way, with `download` in place of `export` in the command; a role imported from the v2.6.7 template already holds it and needs only the export constraint. See [Permissions](../developer/permissions.md#database-read-only).

-   **Staged asset export payloads move to `vams.assetExports/` and expire.** An export response over 100KB is staged in the auxiliary bucket under `vams.assetExports/`, where a lifecycle rule deletes it after 8 days (see [Staged asset exports](../architecture/aws-resources.md#staged-asset-exports-vamsassetexports)). Earlier releases staged these payloads under `assetExports/` and never deleted them. The update adds no rule for that old prefix, because a database can be named `assetExports` and its preview and viewer data would sit under the same prefix. The old payloads are not used after the update. Removing them is optional and only frees storage. To remove them, use credentials for the deployment's account and Region, and take the auxiliary bucket name from the core stack output `AssetAuxiliaryS3BucketNameOutput`:

    ```bash
    AUX=<AUXILIARY_BUCKET>

    # 1. Check that no database is named assetExports, live or deleted. Run these as a user whose
    #    role can read every database (for example the admin role), because the list shows only the
    #    databases the caller may read. Both must print 0. If either prints anything else, stop:
    #    that database's preview data is under the same prefix.
    #    Live databases (the list leaves deleted ones out):
    vamscli database list --auto-paginate --json-output \
        | grep -cF '"databaseId": "assetExports"'
    #    Deleted databases (--show-deleted lists only those, with the ID stored as <id>#deleted):
    vamscli database list --show-deleted --auto-paginate --json-output \
        | grep -cF '"databaseId": "assetExports#deleted"'

    # 2. List every version of the old staged payloads (read-only). Only keys shaped
    #    assetExports/<databaseId>/<assetId>/<32 hex characters>.json are kept.
    aws s3api list-object-versions --bucket "$AUX" --prefix assetExports/ \
        --query 'Versions[].[Key,VersionId]' --output text \
        | grep -E '^assetExports/[^/]+/[^/]+/[0-9a-f]{32}\.json[[:space:]]' > old-staged-exports.txt
    wc -l old-staged-exports.txt

    # 3. Review old-staged-exports.txt. Once it lists only staged payloads, delete each version
    #    permanently. The bucket is versioned, so deleting by version ID frees the storage.
    while read -r key version; do
        aws s3api delete-object --bucket "$AUX" --key "$key" --version-id "$version"
    done < old-staged-exports.txt
    ```

#### GPU compute environments are replaced

Every AWS Batch compute environment behind a GPU pipeline — the four NVIDIA Cosmos pipelines, GR00T
Finetune, and Gaussian Splat — is **replaced** by this update rather than modified in
place. CloudFormation creates the new environment, re-points the pipeline's job queue at it, and deletes
the old one. No configuration change is required and the queues keep their names, so nothing downstream
needs re-pointing.

The replacement exists because these environments previously named their own Batch service role, and
Batch does not permit an environment that names a service role to have its launch template, instance
types, subnets or security groups updated in place. That blocked a fix to the instance start-up script
from ever reaching a running fleet: the shared model-weight cache was never mounted, so every GPU run
restored its weights from Amazon S3 and uploaded them again — up to eight minutes of billed GPU time per
run, with nothing in the logs to say so. The new environments use the Batch service-linked role
(`AWSServiceRoleForBatch`), which is what makes future changes to the start-up script deliverable, and
which AWS keeps current as Batch gains features. It is also what the Fargate, Coordinate Transform and
Isaac Lab environments have always used.

This is a single `cdk deploy`. There is no flag to set before or after it, and no second pass: the
compute environments are replaced once, on this update, and every deploy after it updates them **in
place** — Batch re-merges the launch template and rolls the instances, with no new environment and no
queue re-point. That is why the replacement happens now rather than being deferred; an environment that
names a service role can be neither updated in place nor migrated, so the one replacement buys every
later update a gentler path.

**Let running GPU jobs finish first.** Replacing a compute environment deletes it and terminates its
instances, so a job still executing on a GPU pipeline is lost and must be re-run. Check for in-flight
executions and wait for them, or plan the update for a quiet window. This is worth knowing beyond this
release: an in-place instance roll also terminates running jobs by default, so any later update that
changes a GPU pipeline's instance types or start-up script has the same consideration. Set
`updatePolicy.terminateJobsOnUpdate` on the compute environment if you would rather a deploy waited for
jobs to drain.

No new permissions are required. The service-linked role is created by Batch itself when the first
environment that does not name a service role is created, and VAMS has always deployed such environments
for its Fargate pipelines — the Blender, PDAL, Potree, 3D preview thumbnail, Coordinate Transform and
Isaac Lab compute environments all run on `AWSServiceRoleForBatch` today. Any account that has deployed
VAMS therefore already has the role, and the CDK CloudFormation execution role created by
`cdk bootstrap` already holds the permission that created it.

After the update, each Cosmos pipeline's weight cache starts empty at a new path, because the four Cosmos
pipelines previously shared one cache directory while each backed it up to a different Amazon S3 prefix —
which meant the first pipeline to run made every other one skip its own restore and download its weights
during inference instead. Each pipeline now has its own directory, so the first run of each pays one
restore from its S3 backup and every run after that finds the cache warm. Nothing is lost; the S3 backups
are unchanged.

#### Isaac Lab 3.0 training and evaluation

This section applies when `app.pipelines.useIsaacLabTraining.enabled` is `true`. v2.6.x ran Isaac Lab 2.x,
and every Isaac Lab job ran on PhysX. v2.7 runs Isaac Lab 3.0.0 on Isaac Sim 6.2 (Python 3.12) and adds a
physics engine setting, `trainingConfig.physics`: `newton_mjwarp` (Newton, the default) or `isaacsim_physx`
(PhysX on Isaac Sim). The update builds the new training image; its base image is about 34 GB, so the first
build and the first run on each GPU instance take longer. A job already running keeps the image it started
with.

1. **Set `physics: isaacsim_physx` to reproduce v2.6.x results.** A run that names no engine runs on
   Newton: saved configurations, the built-in templates, template bodies edited without the field, JSON
   input files and Isaac Sim connector launches all do. Results differ from the PhysX runs of v2.6.x, and a
   checkpoint trained on v2.6.x was trained on PhysX. An evaluation of such a checkpoint on Newton runs and
   records a `physicsNote` in `evaluate-config.json`.
2. **Retrain `rsl_rl` policies.** `rsl_rl` is the default `rlLibrary`, and the checkpoints it wrote on
   Isaac Lab 2.x do not load on 3.0. An evaluation of one stops before Isaac Sim starts, with a message that
   the checkpoint was written by Isaac Lab 2.x. Retrain those policies on v2.7. `rl_games` and `skrl`
   checkpoints load.
3. **Rebuild custom environment packages for Python 3.12.** A custom environment wheel built for another
   Python, such as a `cp311` wheel, is refused at the start of the run; rebuild it for `cp312` or supply a
   source package. A custom environment that offers physics presets but not Newton fails at the start with
   a message naming its options until `physics` is `isaacsim_physx`. One that lists no presets runs on the
   physics it registers.
4. **Check saved task ids.** Isaac Lab 3.0 task ids carry no `-v0` suffix. The pipeline maps
   `Isaac-Cartpole-v0`, `Isaac-Cartpole-Direct-v0`, `Isaac-Lift-Cube-Franka-v0` and
   `Isaac-Velocity-Rough-Anymal-D-v0` to their 3.0 ids and passes any other id through as written, so
   change other saved 2.x ids to their 3.0 ids. The mapping table is in the
   [Isaac Lab CLI reference](https://github.com/awslabs/visual-asset-management-system/blob/main/backendPipelines/simulation/isaacLabTraining/ISAACLAB_CLI_REFERENCE.md).
5. **Expect both built-in Isaac Lab bundles to re-register.** With
   `app.pipelines.useIsaacLabTraining.autoRegisterWithVAMS` on (the default), the first v2.7 deployment
   re-registers the built-in Isaac Lab RL Training and Isaac Lab RL Evaluation pipelines, their templates
   and their workflows from the shipped bundles, because both bundles changed. The templates carry the
   `PHYSICS` tag and the 3.0 task ids, and the evaluation pipeline's `taskTimeout` is 32400 seconds (9
   hours; it was 2 hours). The shipped records replace edits made to them on v2.6.x, including a template
   body an operator edited. Note those edits before you update and apply them again afterwards, with the
   `physics` field added. A pipeline you registered yourself keeps the task timeout it was registered with;
   set its `taskTimeout` to `32400` to give an evaluation 9 hours.

See [NVIDIA Isaac Lab](../pipelines/nvidia-isaac-lab.md#physics-engine) for the physics setting and the
checkpoint rules.

#### Updating a stack that runs a pre-release v2.7 build

The notes in this section apply only to a stack deployed from a `development` build made before the v2.7.0 release, such as an evaluation stack. An update from a released v2.6 stack does not meet them: there, the compliance tables and their indexes are new and are built together, and the configuration keys below never existed.

-   **The compliance name sort waits for its index.** The stack gains the `DatabaseAssetNameIndex` global secondary index on its asset-state table in place: AWS CloudFormation completes the update while Amazon DynamoDB still builds the index, for a few minutes or longer on a large table. Until the index is active, a database compliance overview sorted by name is shown in asset ID order, with the notice "Sort by name is available once indexing finishes" in the web interface and `nameSortUnavailable: true` in the API response; the other filters and sorts are unaffected. Compliance records written by the earlier build carry no asset name, so they are missing from the name sort and the text search matches them by ID only. An evaluation writes the asset's current name onto its record: run `vamscli compliance sweep -d <databaseId>` for each database with compliance records (the command continues until every record is evaluated), or let their next evaluation or asset change name them.
-   **Waiting pipeline rules and database deletes wait for the wait index.** The stack gains the `PipelineRuleWaitIndex` global secondary index on its compliance evaluation table in place. AWS CloudFormation marks the table, and then the whole update, complete while Amazon DynamoDB still builds the index (minutes, longer on a large table), and the new compliance code is already running in that window. Until the index is active, a workflow execution's end settles no pipeline rule waiting for that workflow (the callback logs that the index is not active yet); a rule that waits in that window is settled by a later end of the workflow, or by the next evaluation of its asset (Evaluate Now, a sweep or a change to the asset). A database delete in that window answers `503` `The database cannot be deleted while compliance finishes building an index after an update. Try again in a few minutes.` and changes nothing. To see whether the index is active: `aws dynamodb describe-table --table-name <ComplianceEvaluationStorageTable> --query "Table.GlobalSecondaryIndexes[?IndexName=='PipelineRuleWaitIndex'].IndexStatus"` (`ACTIVE` when done).
-   **The Audit Log's database listing waits for its index.** The stack gains the `DatabaseIndex` global secondary index on its compliance audit table in place. AWS CloudFormation completes the update while Amazon DynamoDB still builds the index (about 8 minutes for about 14,000 audit entries on test deployments, longer on a large table). Until the index is active, an Audit Log page filtered by database, and the page of a role that may read only some databases when no database filter is set, is read from the date-ordered trail of every database (of the chosen event type, when one is set) instead of from the database's own entries. Such a page can be short or empty while more pages exist: the web interface says to open the next page, and the API response carries `NextToken`. Follow it; no entry is left out. A page token issued in that window keeps working once the index is active. A database filter the caller may not read is decided before anything is read, as after the build: it answers one empty page without a token. To see whether the index is active: `aws dynamodb describe-table --table-name <ComplianceAuditStorageTable> --query "Table.GlobalSecondaryIndexes[?IndexName=='DatabaseIndex'].IndexStatus"` (`ACTIVE` when done).
-   **The compliance schema listing pages once its index is built.** The stack gains the `LatestVersionIndex` global secondary index on its compliance schema table in place, and AWS CloudFormation completes the update while Amazon DynamoDB still builds it. Until the index is active, `GET /compliance/schemas` answers every schema in one response with no `NextToken`, as the earlier build did. Schemas saved by the earlier build carry no latest-version marker: the first schema listing after the update marks the latest version of each, once (conditional writes on the rows missing the marker, at most about 10 seconds per listing; a listing that runs out of time leaves the rest to the next), and records that it ran. If the stack ran a build with this index, then an earlier pre-release build, then this one again, the schemas the earlier build saved are left out of the listing or listed at an older version (evaluations still use their latest version) until each is saved again, for example with `vamscli compliance schema update -n <name> -d <its database, or GLOBAL>`, which writes a new version and supersedes an exception granted against the previous one. To see whether the index is active: `aws dynamodb describe-table --table-name <ComplianceSchemaStorageTable> --query "Table.GlobalSecondaryIndexes[?IndexName=='LatestVersionIndex'].IndexStatus"` (`ACTIVE` when done).
-   **The execution list can answer `500` for a few seconds.** A stack whose execution service already had the managed table-read policy may see the execution list answer `500` for several seconds while the update replaces that policy.
-   **Configuration keys of earlier builds.** An `app.largeFileIngestion` block and an `app.pipelines.useZipDownloads.retentionDays` key deploy unchanged and are ignored; remove them. A block under `app.zipDownloads` is refused at deploy with a message naming `app.pipelines.useZipDownloads`: move it, with the same keys, under `app.pipelines`. `app.pipelines.usePreview3dThumbnail.mediaPreviews` is refused with a message naming `app.pipelines.useMediaPreviews`: move it there.

## Breaking changes checklist

Use this checklist to determine if additional actions are needed after updating.

| Change type                                                     | Versions affected                                                                                                   | Action required                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| DynamoDB table schema change                                    | v2.3 to v2.4, v2.4 to v2.5                                                                                          | Run version-specific migration scripts.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| Amazon OpenSearch Service reindex                               | v2.2 to v2.3, v2.3 to v2.4, v2.5 to v2.6                                                                            | Run reindex script or set `reindexOnCdkDeploy: true`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| OpenSearch engine version upgrade                               | v2.5 to v2.6 (provisioned only, 2.7 → 3.5)                                                                          | Redeploy with OpenSearch disabled then re-enabled if the in-place upgrade fails.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| OpenSearch Serverless next-gen reshape                          | v2.5 to v2.6 (serverless only)                                                                                      | Disable Serverless, deploy, re-enable with new settings, deploy, then reindex. Keep `nextGen: false` on GovCloud/EU.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Switch between OpenSearch Serverless and provisioned            | Any version                                                                                                         | Deploy with both OpenSearch options off, then with the other option on (provisioned needs `app.useGlobalVpc.enabled: true`), then reindex. See [Switching between Serverless and provisioned](../developer/opensearch.md#switching-between-serverless-and-provisioned).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| VPC no longer auto-enabled                                      | v2.5 to v2.6                                                                                                        | Set `app.useGlobalVpc.enabled: true` (or disable VPC-requiring features) if validation fails.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| OpenSearch AZ count VPC downgrade                               | v2.5 to v2.6 (provisioned only)                                                                                     | Set `availabilityZoneCount: 3` to keep the existing VPC, or follow the drain-and-redeploy teardown to move to 2 AZs.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Externally registered pipelines                                 | v2.5 to v2.6                                                                                                        | Port each pipeline's input reads, task-token return, and sub-process registration, and declare its definition in a `vamsSchema` bundle.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| Three API routes removed                                        | v2.5 to v2.6                                                                                                        | Repoint direct API clients: `PUT /pipelines` → `POST /database/{databaseId}/pipelines`, `PUT /workflows` → `POST /database/{databaseId}/workflows`, `POST /database/{databaseId}/assets/{assetId}/workflows/{workflowId}` → `POST /workflows/{workflowDatabaseId}/{workflowId}/execute`. A removed route answers `403`, not `404`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| AWS WAF count mode → block mode                                 | v2.5 to v2.6 (`app.useWaf` enabled)                                                                                 | Review AWS WAF blocked-request metrics after upgrading. Set `"block": false` on a rule group in `infra/config/policy/wafPolicyConfig.json` to return it to monitor mode. Blocked requests produce no VAMS log entry.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| OpenSearch Serverless `allowPublic`                             | v2.5 to v2.6 (serverless only)                                                                                      | Set `app.openSearch.useServerless.allowPublic: false` when `app.useGlobalVpc.useForAllLambdas` is `true`; the new default of `true` fails `cdk synth` on that topology.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| API Gateway REST API endpoint change                            | v2.5 to v2.6                                                                                                        | Re-run `vamscli setup`; update any client or script that stored the API Gateway invoke URL.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| External asset bucket default                                   | v2.5 to v2.6 (`createNewBucket: false`)                                                                             | Set `isDefault: true` on exactly one `app.assetBuckets.externalAssetBuckets` entry; configuration validation otherwise fails `cdk synth`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Pipeline constraint field audit                                 | v2.5 to v2.6                                                                                                        | Re-author any role constraint criterion that uses `pipelineType` against `category`; no script rewrites constraints.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Bucket listing route scoped to admins                           | v2.5 to v2.6                                                                                                        | Remove the `/buckets` `api` criterion from non-administrator roles built from an earlier template; stored constraints are not reconciled.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Licensed viewer enable location                                 | v2.6 to v2.7 (VNTANA or VEERUM enabled)                                                                             | Set `"enabled": true` on the viewer's entry in `addonViewerConfig.json`; delete any copy of the entry a merge leaves in `viewerConfig.json`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Add-on names moved                                              | v2.6 to v2.7 (forks that reference them)                                                                            | Import `ADDON_APP_FEATURES.PHYSNA_ADDON` from `infra/common/addonAppFeatures.ts` and `models.addon.physnaViewer`; the CLI's `FEATURE_PHYSNA_ADDON` is still importable from `vamscli.constants`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| Reserved API key name prefix                                    | v2.6 to v2.7 (an API key named `temporary-session-...`)                                                             | Replace the key with one under another name if its holder creates or updates API keys.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| CodeBuild image repositories replaced                           | v2.6 to v2.7 (CMK and `useCodeBuild` on)                                                                            | Wait for each pipeline's AWS CodeBuild build to finish before running it. A custom AWS CloudFormation execution role needs `kms:CreateGrant`, `kms:DescribeKey` and `kms:RetireGrant` on the key.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Large object copy engine role                                   | v2.6 to v2.7 (external buckets whose policy names roles)                                                            | Add the `largeObjectCopy` function's service role to the bucket policy (and key policy). A rollback during copies leaves open multipart uploads on external buckets: abort them.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| Authorizer answers `401` for a rejected credential              | v2.6 to v2.7 (direct API clients and scripts)                                                                       | Refresh the token, or sign in again, on `401` as well as `403`; treat `403` as denied.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| CLI `execution details-metadata` renamed                        | v2.6 to v2.7 (scripts and integrations that call VamsCLI)                                                           | Change `vamscli execution details-metadata <id>` to `vamscli execution details metadata <id>`. See [execution details metadata](../cli/commands/executions.md#execution-details-metadata).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Reserved `execution.status.json` results file                   | v2.6 to v2.7 (custom pipelines)                                                                                     | Rename any results file a custom pipeline writes as `execution.status.json` for another purpose, or adopt the status-file contract; VAMS reads it as the run's status report. See [Writing outputs](../pipelines/custom-pipelines.md#writing-outputs).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Workflow execution locks                                        | v2.6 to v2.7 (workflows with a concurrency restriction)                                                             | Handle the `400` a launch on a held scope answers. Executions running at the update hold no lock: let them finish, or abort them, first where two runs on one scope must not overlap. See [Concurrency restriction](../api/workflows.md#concurrency-restriction).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Audit records echo a short request                              | v2.6 to v2.7 (SIEM parsers of the audit logs)                                                                       | Read request fields from the action record of the same `request.requestId`, and the checked HTTP method from `legacy.action` or `request.method`. See [Authorization Events](../developer/audit-logging.md#authorization-events).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| GPU Batch compute environments replaced                         | v2.6 to v2.7 (GPU pipelines only)                                                                                   | Let in-flight GPU jobs finish first — the old environments are deleted and their instances terminated. No configuration change and no flags: one `cdk deploy` replaces them, queues are re-pointed automatically, and later deploys update them in place.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Isaac Lab 3.0 and the Newton default                            | v2.6 to v2.7 (`app.pipelines.useIsaacLabTraining` enabled)                                                          | Set `physics: isaacsim_physx` to reproduce v2.6.x results, retrain `rsl_rl` policies, rebuild custom environment packages for Python 3.12 (`cp312`), and re-apply any edits to the two built-in Isaac Lab bundles, which re-register. See [Isaac Lab 3.0 training and evaluation](#isaac-lab-30-training-and-evaluation).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Compliance access for non-admin roles                           | v2.6 to v2.7                                                                                                        | Apply `compliance-admin.json`, `compliance-readonly.json` or `compliance-global-admin.json` to roles that need compliance access, or re-import `database-admin.json` / `database-user.json`, which now include compliance for their database; only the seeded `admin` role receives it. Saving a pipeline rule also needs the right to run its workflow: `compliance-admin.json` 2.1 and `compliance-global-admin.json` 1.1 include it. For a role built from an earlier copy, add only the new constraints (5 and 3) with the commands in [Adding the pipeline-rule run rights to an existing role](../user-guide/compliance.md#adding-the-pipeline-rule-run-rights-to-an-existing-role); importing the template again duplicates the role's existing constraints.                                                        |
| Comment and subscription routes keyed by database               | v2.6 to v2.7 (direct API clients, scripts, VamsCLI and MCP callers)                                                 | Call the comment routes under `/comments/database/{databaseId}/assets/{assetId}` and send `databaseId` in every subscription request; pass `-d/--database-id` to the VamsCLI `comment` and `subscription` commands. Upgrade VamsCLI and the VAMS MCP server with the stack: against v2.7 an older VamsCLI reports the removed comment routes as `No deployed API route matches GET .../comments/assets/... (HTTP 403). The deployment may be older than this CLI` (a pre-release 2.7 build) or as an access or authentication error (v2.6), although the deployment is the newer side. Run the `commentSubscriptionKeys` migration step right after the deploy; until it has run, comments and subscriptions made before the update are not shown, and users should not permanently delete assets or change subscriptions. |
| API 403 log level                                               | v2.6 to v2.7                                                                                                        | A 403 refusal from the shared `authorization_error()` helper logs at WARNING instead of ERROR, as the other 4xx helpers do. Adjust log queries, metric filters and alarms that count ERROR lines.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Replace-all metadata update that removes keys                   | v2.6 to v2.7                                                                                                        | A `replace_all` metadata update that removes stored keys also requires the `DELETE` method on the same route; without it the request answers `403` and nothing is written. A `replace_all` that only adds or updates keys is unchanged. Roles built from `database-user.json` lack `DELETE` on the asset and file metadata routes; grant it on those routes to roles that should remove keys this way.                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Amazon Cognito user pool attribute                              | to v2.6.6 or later (`app.authProvider.useCognito.enabled`)                                                          | Leave `app.authProvider.useCognito.retainLegacyGroupsAttribute` unset or `true`. Set it to `true` if `config.json` was replaced by the v2.6.6 or later shipped `config.json` or a template, which set `false`; with `false` the update rolls back. See [v2.6.6 and later: Amazon Cognito user pool attribute](#v266-and-later-amazon-cognito-user-pool-attribute).                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| IAM permissions boundary applied                                | to v2.6.7 or later (`PermissionBoundaryArn` set in `infra/cdk.json`)                                                | Check that the boundary allows what the VAMS roles need before updating. See [v2.6.7 and later: IAM permissions boundary](#v267-and-later-iam-permissions-boundary).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| IAM role rename                                                 | to v2.6.7 or later (`IamRoleNamePrefix` set, changed or removed in `infra/cdk.json`)                                | Save every workflow again with its pipeline list (`vamscli workflow update -d <DATABASE_ID> -w <WORKFLOW_ID> --pipeline <PIPELINE_DATABASE_ID>:<PIPELINE_ID>`); until then its runs fail on the deleted role. See [v2.6.7 and later: renaming the IAM roles](#v267-and-later-renaming-the-iam-roles).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| Asset file and version routes answer 403 / 404                  | to v2.6.7 or later                                                                                                  | Update clients or scripts that match `400` on the asset file and version routes: a refused caller gets `403`, and the read routes answer `404` for a missing asset.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Scoped AWS CloudFormation execution role                        | to v2.6.7 or later (`--cloudformation-execution-policies` bootstrap or `app.iamRoleConfig.useCustomBootstrapRoles`) | Add the CloudWatch alarm, CloudWatch Logs resource policy and (commercial partition and AWS European Sovereign Cloud) Lambda recursion actions, and `iam:PutRolePermissionsBoundary` when a boundary is set, before updating; without the Lambda pair the update and its rollback fail (`UPDATE_ROLLBACK_FAILED`). See [v2.6.7 and later: scoped AWS CloudFormation execution role](#v267-and-later-scoped-aws-cloudformation-execution-role).                                                                                                                                                                                                                                                                                                                                                                             |
| GenAI 3D Metadata Labeling model and built-in pipelines         | to v2.6.7 or later (`app.pipelines.useGenAiMetadata3dLabeling` enabled, or Isaac Lab training)                      | Set `bedrockModelId` to an active model if it is still `global.anthropic.claude-sonnet-4-5-20250929-v1:0`, and make again any change to the built-in labeling or Isaac Lab evaluation pipeline that the update undoes. See [v2.6.7 and later: GenAI 3D Metadata Labeling model and built-in pipelines](#v267-and-later-genai-3d-metadata-labeling-model-and-built-in-pipelines).                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| API 4xx log level                                               | to v2.6.7 or later                                                                                                  | A 4xx response from the shared `general_error()` helper logs at WARNING instead of ERROR. Adjust log queries, metric filters and alarms that count ERROR lines.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| External OAuth IdP user identifier                              | to v2.6.7 or later (external OAuth IdP)                                                                             | Before updating, decode an access token: the first present of `cognito:username`, `username` and `sub` identifies the user, and a token with none is refused. If the IdP issued a different `vams:tokens` value, assign roles to the identifying claim's value instead. See [v2.6.7 and later: external OAuth IdP user identifier](#v267-and-later-external-oauth-idp-user-identifier).                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| Single-file asset archive leftovers                             | to v2.6.8 or later (assets created from a single Amazon S3 object)                                                  | A file outside such an asset that an earlier archive marked stays archived after an asset unarchive. Restore it with the file unarchive of the asset that holds it, or remove its delete marker in Amazon S3. See [v2.6.8 and later: files left archived by an earlier single-file asset archive](#v268-and-later-files-left-archived-by-an-earlier-single-file-asset-archive).                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| File version rows left by an earlier file delete                | to v2.6.8 or later                                                                                                  | None for file deletes after the update. A row a file delete left in an asset version before the update stays: the version listings keep showing the file as permanently deleted, and deleting the file again answers `400` `File not found.` without removing the row. See [Revision History: 2.6.8](../additional/revisions.md#268).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| Isaac Lab run configuration files                               | to v2.6.8 or later (`app.pipelines.useIsaacLabTraining` enabled)                                                    | None for new runs. Files from earlier runs keep their content; delete or trim them if you want them in line. See [v2.6.8 and later: Isaac Lab run configuration files](#v268-and-later-isaac-lab-run-configuration-files).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Isaac Lab compute environment instance types                    | to v2.6.8 or later (`app.pipelines.useIsaacLabTraining` enabled)                                                    | Let Isaac Lab jobs finish before deploying. In GovCloud and the EU Sovereign Cloud, set `instanceTypes` to types the Region offers before updating. See [v2.6.8 and later: Isaac Lab compute environment instance types](#v268-and-later-isaac-lab-compute-environment-instance-types).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| GR00T default instance types                                    | to v2.6.8 or later (GR00T fine-tune enabled)                                                                        | Deploy when no fine-tune is running. Remove `g5.12xlarge` from a `config.json` that copied the earlier default. See [v2.6.8 and later: GR00T default instance types](#v268-and-later-gr00t-default-instance-types).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Permission constraint migration                                 | v2.3 to v2.4, v2.4 to v2.5                                                                                          | Run constraint migration script if custom constraints exist.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| API Gateway authorizer change                                   | v2.2 to v2.3                                                                                                        | Reset authorizer cache after deployment.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| Pipeline CDK construct rename                                   | v2.2 to v2.3                                                                                                        | Deploy without pipelines, then redeploy with pipelines enabled.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| Website framework change                                        | v2.4 to v2.5                                                                                                        | Clear `node_modules` and reinstall: `cd web && rm -rf node_modules && npm install`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Distribution switch renames the WAF stack and collides on DNS   | any version (`app.useCloudFront.enabled` changed)                                                                   | Delete the existing Route 53 alias record for the shared `domainHost` before deploying — both fronts create one for the same name and Route 53 rejects the create, failing the update. Also delete the WAF stack the new configuration does not use, disassociating its web ACL first since AWS WAF refuses to delete an associated ACL.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| Encryption at rest for log groups and EFS                       | v2.5 to v2.6 (`app.useKmsCmkEncryption` enabled)                                                                    | Log groups update in place. The Isaac Lab training EFS is replaced and its checkpoints are lost — copy them off first. If a resource fails to update, disable the owning pipeline, deploy, and re-enable it; rename any log group whose data you need to keep before the disabling deploy, because the cycle deletes it.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| Retired metadata pipelines and their config keys                | v2.6 to v2.7                                                                                                        | Disable or remove `app.pipelines.useGenAiMetadata3dLabeling` and `app.pipelines.useConversionCadMeshMetadataExtraction` (an enabled block fails `cdk synth`); add `app.pipelines.useSystemGenAiMetadata` and `app.vectorSearch`; run the `orphanedTriggers` and `assetLocationIndex` migration steps; re-point the workflows and edit the role constraints the `systemPipelineRetirement` report lists.                                                                                                                                                                                                                                                                                                                                                                                                                    |
| Built-in category rename (`SYSTEM - Preview`, `SYSTEM - GenAI`) | v2.6 to v2.7                                                                                                        | Re-author role constraints whose `category` criterion matches `Preview` or `GenAI`; no script rewrites constraints.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Rekognition endpoint removed, Bedrock Runtime endpoint added    | v2.6 to v2.7 (`addVpcEndpoints: false`)                                                                             | Supply a `bedrock-runtime` interface endpoint and allow the DynamoDB service hostnames for the search Lambdas.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Vector index backfill                                           | v2.6 to v2.7 (`app.vectorSearch.enabled`)                                                                           | Run the `vectorBackfill` migration step after the deploy; files uploaded before the upgrade have no vector until then.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Existing-key assets are folders only                            | v2.6 to v2.7 (scripts that create assets with `bucketExistingKey`, and assets created on a file)                    | Pass a folder key (ending in `/`) to `bucketExistingKey` / `--bucket-key`; a file key answers `400`. On a `{databaseId}/{assetId}` registration, pass a folder inside the database's own folder, `{baseAssetsPrefix}{databaseId}/`; any other key answers `400`. Run the `assetLocationFileToFolder` step, read its report, and resolve the assets it refuses.                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Asset location index backfill (`assetLocationIndex`)            | v2.6 to v2.7 (every upgraded deployment, and an A/B Stack B)                                                        | Run the `assetLocationIndex` migration step after the deploy, after `assetLocationFolderKeys`; an A/B Stack B runs it after its asset table is copied in. Until it completes, `reindex_utility.py --tag-synced` refuses to run and VAMS keeps the rules it had before the index: a nested asset's files still show in the containing asset, and a write into a location two assets share is not refused. A new deployment writes the marker at deploy and needs no run.                                                                                                                                                                                                                                                                                                                                                    |
| Objects no longer get VAMS metadata (tags instead)              | v2.6 to v2.7 (tools that read the metadata, and external bucket policies that list actions)                         | Read the `VAMS:databaseId` and `VAMS:assetId` object tags, or use the VAMS API, instead of the `databaseid`, `assetid` and `vams-changesource` metadata on directly written objects. Add `s3:GetObjectTagging`, `s3:GetObjectVersionTagging`, `s3:PutObjectTagging` and `s3:PutObjectVersionTagging` to an external bucket policy scoped below `s3:*`. Set `tagSyncedObjects` to `false` per bucket to write no tags. Objects stamped by earlier releases keep their metadata; `reindex_utility.py --tag-synced` tags them. See [VAMS object tags](external-s3-setup.md#vams-object-tags).                                                                                                                                                                                                                                 |
| Lambda base layer boto3 bump                                    | v2.6 to v2.7                                                                                                        | None beyond a running Docker daemon at deploy; the layer is rebuilt.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `bucket` permission object type on the bucket routes            | v2.6 to v2.7                                                                                                        | Run the migration's `bucketReadConstraints` step, which gives roles allowed `GET /buckets`, `POST /database` or `PUT /database/{databaseId}` the bucket read (skipping it: re-import the templates); add a `bucket` constraint by hand to the roles it reports `unreadable` ([v2.6 to v2.7](#v26-to-v27), step 8); shipped role templates and seeded roles already read every bucket, and the deny overlay adds none.                                                                                                                                                                                                                                                                                                                                                                                                      |
| New asset bucket entry on a prefix that already holds objects   | v2.6 to v2.7                                                                                                        | Set `assetLayout` on the entry (`{assetId}` keeps existing top folders as asset folders) before deploying; existing entries need nothing. An external bucket policy scoped below `s3:*` must allow `s3:ListBucketVersions` for the deployment's custom resource role. See [v2.6 to v2.7](#v26-to-v27).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |

## Rollback guidance

If an update causes issues, the rollback approach depends on the update method used.

### In-place update rollback

1. Check out the previous version tag:

    ```bash
    git checkout tags/<PREVIOUS_VERSION>
    cd web && npm install && npm run build && cd ..
    cd infra && npm install
    npx cdk deploy --all --require-approval never
    ```

2. If DynamoDB tables were replaced during the update, look for the orphaned tables first. Because the tables use a `RETAIN` removal policy, a replacement leaves the original table (and its data) in the account under its old name, outside the stack. Migrate from the orphaned table where the data is still current, and restore from the backups taken in the pre-update checklist only where it is not.

3. If Amazon OpenSearch Service indexes were modified, trigger a reindex from DynamoDB data.

:::warning[Redeployment alone does not restore a replaced table]
A rollback deployment creates its own tables; it does not reattach the ones a replacement orphaned. Reconnecting the data is a manual step in every case, so maintain backups before updating and record the stack's table names as part of the pre-update checklist.
:::

### A/B deployment rollback

1. Switch DNS records back to Stack A endpoints.
2. Destroy Stack B using `npx cdk destroy --all` from `infra/` with the `-c configFile=<name>` used to deploy it.
3. Verify Stack A is functioning correctly.

## Related resources

-   [Deploy the solution](deploy-the-solution.md)
-   [Uninstall the solution](uninstall.md)
-   [Configuration reference](configuration-reference.md)
