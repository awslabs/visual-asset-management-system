# External Amazon S3 bucket setup

VAMS supports connecting to existing Amazon Simple Storage Service (Amazon S3) buckets for asset storage. This enables you to use pre-existing data lakes, shared buckets, or buckets in separate AWS accounts without migrating data into VAMS-managed buckets.

## When to use external S3 buckets

Consider using external S3 buckets in the following scenarios:

-   **Existing data** -- You have assets already organized in S3 buckets and want to register them in VAMS without copying data.
-   **Shared buckets** -- Multiple applications or teams share the same S3 bucket and you need VAMS to access a specific prefix.
-   **Cross-account access** -- Assets reside in a different AWS account and must remain there for organizational or billing reasons.
-   **Compliance requirements** -- Data residency or governance policies require assets to stay in specific buckets or accounts.
-   **Cross-Region data** -- Assets reside in a bucket in another AWS Region of the same partition and are managed from one VAMS deployment.

## Architecture overview

The following diagram illustrates how VAMS interacts with external S3 buckets.

```mermaid
graph LR
    subgraph "Account A - VAMS deployment Region"
        VAMS_Lambdas["VAMS Lambda Functions<br/>(S3 client per bucket Region)"]
        API["API Gateway"]
        DDB["DynamoDB<br/>S3 Asset Buckets Table<br/>(bucketRegion per row)"]
        SQS["SQS queues<br/>bucket sync, indexers, triggers"]
        SNS_A["SNS Topics<br/>same-Region buckets"]
    end

    subgraph "Bucket Region (same or another Region)"
        subgraph "Account B - External (or same account)"
            ExtBucket["External S3 Bucket"]
            KMS_B["KMS Key<br/>(optional)"]
        end
        SNS_B["SNS Topics<br/>cross-Region notification stack<br/>regional CMK (optional)"]
    end

    API --> VAMS_Lambdas
    VAMS_Lambdas -->|"Read/Write assets<br/>Generate presigned URLs<br/>signed for the bucket Region"| ExtBucket
    ExtBucket -->|"S3 Event Notifications<br/>(bucket in the deployment Region)"| SNS_A
    ExtBucket -->|"S3 Event Notifications<br/>(bucket in another Region)"| SNS_B
    SNS_A --> SQS
    SNS_B -->|"cross-Region subscription"| SQS
    SQS --> VAMS_Lambdas
    VAMS_Lambdas --> DDB
    ExtBucket -.->|"Encrypted with"| KMS_B
```

**Account A** is the AWS account where VAMS is deployed. **Account B** is the AWS account containing the external S3 bucket. Account A and Account B can be the same account, and the bucket can be in the deployment Region or in another Region of the same partition. Amazon S3 delivers a bucket's event notifications only to a destination in the bucket's own Region, so the notification topics for a bucket in another Region live in a separate CloudFormation stack deployed into that Region, and the deployment-Region queues subscribe to them across Regions (see [Cross-Region buckets](#cross-region-buckets)).

:::warning[Cross-account responsibilities differ from same-account]
When the external bucket lives in a **different** AWS account, VAMS cannot configure the bucket on your behalf the way it does for buckets it owns. Because VAMS imports the bucket by Amazon Resource Name (ARN) only, several policies that VAMS applies automatically to its own buckets must instead be applied **by the bucket owner in Account B before deployment**:

-   **TLS enforcement** -- VAMS does **not** add the `aws:SecureTransport=false` deny statement to an external bucket. You must add it to the bucket policy yourself ([Step 1](#step-1-configure-the-s3-bucket-policy)).
-   **Additional bucket policy statements** -- Custom statements from `infra/config/policy/s3AdditionalBucketPolicyConfig.json` are **not** applied to external buckets. Replicate them in the bucket policy in Account B if required.
-   **Event notifications** -- VAMS configures Amazon S3 event notifications on the bucket during deployment. This requires the VAMS deployment to have bucket-owner permissions on the external bucket, including `s3:GetBucketNotification` so that existing notification entries can be read and preserved (see [Step 1](#step-1-configure-the-s3-bucket-policy) and the [limitations](#known-limitations-for-cross-account-buckets) below).
-   **Encryption key access** -- Both the VAMS-owned AWS KMS key (used by the notification topics) and the external bucket's KMS key (if any) require cross-account key policy grants ([Step 3](#step-3-configure-kms-key-policy-conditional)).

A bucket in another account is added through the deployment configuration and a deploy; it cannot be registered at run time (see [Before you register a bucket at run time](#before-you-register-a-bucket-at-run-time)). Review [Known limitations for cross-account buckets](#known-limitations-for-cross-account-buckets) before deploying.
:::

## Configuration

External buckets are defined in the VAMS CDK configuration file at `infra/config/config.json` under the `app.assetBuckets.externalAssetBuckets` array.

### Bucket entry format

Each entry in the `externalAssetBuckets` array supports the following fields:

| Field                   | Type    | Required                                        | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| ----------------------- | ------- | ----------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bucketArn`             | String  | Yes                                             | The full Amazon Resource Name (ARN) of the external S3 bucket, in the form `arn:<partition>:s3:::<bucket-name>`. It names one bucket, with a name of 3 to 63 letters, digits, `.`, `_` and `-` that the CDK bucket import accepts; any other value is rejected at configuration load with `Configuration Error: external bucket ARN "<arn>" is not valid.` A wildcard (`*` or `?`) never synthesized. A trailing slash or key path (`arn:aws:s3:::my-bucket/scans`) fails validation: list the bucket as `arn:<partition>:s3:::<bucket-name>` and set the key prefix in `baseAssetsPrefix`. |
| `baseAssetsPrefix`      | String  | Yes                                             | The S3 key prefix under which VAMS manages assets. Must end with `/` or be `/` for the bucket root.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `defaultSyncDatabaseId` | String  | Yes                                             | The VAMS database ID that assets discovered in this bucket are assigned to.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `bucketAccountId`       | String  | Recommended for cross-account                   | The 12-digit AWS account ID that owns the bucket. Enables VAMS to import the bucket as cross-account and to scope event-notification source policies.                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `bucketRegion`          | String  | Required for a cross-Region bucket              | The AWS Region the bucket is in; defaults to the deployment Region when omitted. A bucket in another Region of the deployment's partition is supported: its notification topics are created in that Region by a per-Region stack, and VAMS signs every request for that Region ([Cross-Region buckets](#cross-region-buckets)). The default asset bucket (`isDefault`) must be in the deployment Region; a malformed Region or one in another partition is rejected at synth.                                                                                                               |
| `bucketKmsKeyArn`       | String  | Required for a customer managed key             | The key ARN (not an alias ARN) of the customer managed AWS KMS key the bucket is encrypted with. VAMS grants this key to its Lambda and pipeline roles so they can read and write objects. Not needed for SSE-S3 or for the AWS managed key `aws/s3`, which works only when the bucket is in the VAMS account.                                                                                                                                                                                                                                                                              |
| `isDefault`             | Boolean | Required if no bucket is created                | Marks this bucket as the VAMS default asset bucket, which holds every pipeline template body and all workflow run I/O. At most one entry may set it to `true`. When `app.assetBuckets.createNewBucket` is `false`, exactly one entry must set it; when a bucket is created, an entry that sets it overrides the created bucket.                                                                                                                                                                                                                                                             |
| `assetLayout`           | String  | Required on a prefix that already holds objects | The folder layout of new assets under `baseAssetsPrefix`: `{assetId}` or `{databaseId}/{assetId}`. Read only when the deployment creates the registration; not set gives it `{databaseId}/{assetId}`. A registration that exists keeps its stored layout. See [Choosing a layout](#choosing-a-layout).                                                                                                                                                                                                                                                                                      |
| `autoCreateAssets`      | Boolean | No (default `true`)                             | Create assets for new folders. `true`: a file written straight to the bucket into a folder no asset owns creates an asset named after the folder (with `{databaseId}/{assetId}`, `survey/site-17/scan.e57` under the prefix creates `site-17` in the database `survey`; with `{assetId}`, `site-17/scan.e57` creates `site-17` in the registration's one database, or in the fallback database when it has none or several). `false`: such a file is not added to VAMS (logged and counted as not attributed); a file in an existing asset's folder is synced either way.                   |
| `autoCreateDatabases`   | Boolean | No (default `false`)                            | Only with `assetLayout` `{databaseId}/{assetId}`: create a database when a folder names one that does not exist. `true`: `survey/site-17/scan.e57` with no database `survey` creates `survey` on the registration, then `site-17` in it (the warning below says who can reach it). `false`: the new asset goes in the fallback database (`defaultSyncDatabaseId`) and keeps `survey/site-17/` as its location. Either way a folder that names a database on another registration, an archived database, or an ID that is not valid or is reserved is rejected and nothing is created.       |

:::note[Registering a bucket under multiple prefixes]
The same `bucketArn` may appear more than once in the `externalAssetBuckets` array — for example to map two databases to two different prefixes within one bucket — **provided the prefixes do not overlap**. Two prefixes overlap when one is a path-prefix of the other (for example, `data/` and `data/sub/`), and the bucket root (`/`) overlaps every other prefix. Overlapping prefixes are rejected because Amazon S3 permits only one notification configuration per bucket and cannot route an object event to an ambiguous prefix.

When a bucket ARN is repeated, its `bucketAccountId`, `bucketRegion`, and `bucketKmsKeyArn` values must be identical across every entry (they describe one physical bucket). The CDK deployment fails validation if it detects overlapping prefixes or inconsistent per-bucket attributes.
:::

### Example configuration

```json
{
    "app": {
        "assetBuckets": {
            "createNewBucket": true,
            "defaultNewBucketSyncDatabaseId": "default-database",
            "externalAssetBuckets": [
                {
                    "bucketArn": "arn:aws:s3:::my-external-assets",
                    "baseAssetsPrefix": "vams-assets/",
                    "defaultSyncDatabaseId": "external-db-001",
                    "assetLayout": "{assetId}",
                    "bucketAccountId": "222222222222",
                    "bucketRegion": "us-east-1",
                    "bucketKmsKeyArn": "arn:aws:kms:us-east-1:222222222222:key/abcd1234-..."
                },
                {
                    "bucketArn": "arn:aws:s3:::shared-scans",
                    "baseAssetsPrefix": "/",
                    "defaultSyncDatabaseId": "scans-db-001",
                    "assetLayout": "{assetId}"
                }
            ]
        }
    }
}
```

:::note[Partition-aware ARNs]
Use the correct ARN partition for your environment. Commercial AWS uses `arn:aws:s3:::`, AWS GovCloud (US) uses `arn:aws-us-gov:s3:::`, and the AWS European Sovereign Cloud uses `arn:aws-eusc:s3:::`. The external bucket ARN must use the same partition as the VAMS deployment. The example above is a commercial deployment; in an AWS GovCloud (US) deployment every `bucketArn` starts with `arn:aws-us-gov:s3:::` and every `bucketKmsKeyArn` with `arn:aws-us-gov:kms:`.
:::

:::warning[Prefix requirements]
The `baseAssetsPrefix` must end with a forward slash (`/`) unless it is set to `/` for the bucket root. The CDK deployment validates this requirement and fails with an error if violated.
:::

### Example: one bucket shared by two databases

To map two databases to two non-overlapping prefixes within the same bucket, repeat the `bucketArn` with different `baseAssetsPrefix` and `defaultSyncDatabaseId` values. Any cross-account or KMS attributes must match across the entries.

```json
{
    "app": {
        "assetBuckets": {
            "externalAssetBuckets": [
                {
                    "bucketArn": "arn:aws:s3:::shared-assets",
                    "baseAssetsPrefix": "teamA/",
                    "defaultSyncDatabaseId": "team-a-db",
                    "assetLayout": "{assetId}",
                    "bucketAccountId": "222222222222"
                },
                {
                    "bucketArn": "arn:aws:s3:::shared-assets",
                    "baseAssetsPrefix": "teamB/",
                    "defaultSyncDatabaseId": "team-b-db",
                    "assetLayout": "{assetId}",
                    "bucketAccountId": "222222222222"
                }
            ]
        }
    }
}
```

### Example: a bucket in another Region

A bucket in another Region of the same partition is registered the same way, with `bucketRegion` naming its Region. VAMS creates that bucket's notification topics in `us-east-1` and the deployment-Region queues subscribe to them.

```json
{
    "app": {
        "assetBuckets": {
            "createNewBucket": true,
            "defaultNewBucketSyncDatabaseId": "default-database",
            "externalAssetBuckets": [
                {
                    "bucketArn": "arn:aws:s3:::east-coast-scans",
                    "baseAssetsPrefix": "/",
                    "defaultSyncDatabaseId": "east-coast-db",
                    "assetLayout": "{assetId}",
                    "bucketRegion": "us-east-1"
                }
            ]
        },
        "useGlobalVpc": {
            "enabled": true,
            "useForAllLambdas": true,
            "addVpcEndpoints": true,
            "addCrossRegionS3Endpoints": true
        }
    }
}
```

### Choosing a layout

`assetLayout` decides where a new asset's folder goes under the registration's `baseAssetsPrefix`, and how a file written directly to the bucket into a folder no asset owns is attributed:

| Layout                   | Folder of asset `x` in database `db1` under `team1/` | A direct write into a new folder                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| ------------------------ | ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `{assetId}`              | `team1/x/`                                           | The first folder is the asset ID. The asset goes in the one database on the registration, otherwise in the registration's fallback database (below).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `{databaseId}/{assetId}` | `team1/db1/x/`                                       | The first folder names the database and the second the asset. A database on this registration gets the asset; a database on another registration is not attributed and the file goes to the rejected-record queue; a database that does not exist is created when `autoCreateDatabases` is `true`, otherwise the asset goes in the registration's fallback database (below) and keeps the real folder. A folder that is not a valid database ID (the rules of a database create: 4 to 63 letters, digits, `-` and `_`, and not `GLOBAL`), or a reserved folder name in another letter case (`Previews`), goes to the rejected-record queue; a reserved folder name in lowercase (`previews`, `pipelines`, ...) is VAMS system data and is skipped, as anywhere in the key (see the reserved folder names in [Step 1: Organize your data to match VAMS conventions](#step-1-organize-your-data-to-match-vams-conventions)). |

**The fallback database.** `defaultSyncDatabaseId` names it. Bucket sync uses that database only when it is on the registration (the registration is its default bucket); otherwise it creates the database `<defaultSyncDatabaseId>-<8 hex characters>` on the registration (the characters come from the bucket name and prefix), uses it from then on and never puts the registration's files in the named database. A registration added at run time has no database on it when it is registered, so its `defaultSyncDatabaseId` is the name of that new database: `POST /buckets/register` and `PUT /buckets/{bucketId}` refuse a database you may read that is on another bucket (`A fallback database must use this bucket registration. Bucket sync would create a new database <id>-<8 hex characters> on it instead. ...`), accept a database on the registration (when you change or bring back a registration), and take any other name as the base of the new database, which needs the right to create databases (see [Databases API](../api/databases.md#register-a-bucket-at-run-time)).

A file that is already inside an asset's stored location belongs to that asset whatever the layout. With `{databaseId}/{assetId}`, two databases on one registration may each hold an asset with the same ID, and a database whose ID is a reserved folder name (`pipeline`, `previews`, `temp-uploads`, `workspace` and their other spellings) cannot be on it: such an ID is refused when a database is created on any registration, and a database created with one before v2.6.1 cannot be moved to a `{databaseId}/{assetId}` registration.

The layout is fixed when the deployment creates the registration: a registration that exists keeps its stored layout, and a registration that predates the setting is `{assetId}`. When an entry sets a different `assetLayout`, the deployment keeps the stored one and prints the `AssetBucketLayoutWarnings` stack output. Changing a stored layout and moving existing files are done with a separate operator tool.

`autoCreateAssets: false` stops direct writes into new folders from creating assets: such a write is logged and counted, and files written into existing assets are still attributed.

:::warning[autoCreateDatabases]
With `autoCreateDatabases: true`, anyone who can write to the bucket can create a VAMS database by writing under a new folder. For a registration added at run time, turning it on (register, bring back or update) therefore needs `POST` on a `database` object that stands for any new database, a create grant that no database constraint narrows. Each database created this way is recorded in the audit log (`databaseSync`), gets no constraint of its own, and is reachable only by roles whose constraints already match its ID: a constraint that matches database IDs by pattern (`starts_with`, `contains`) also matches such a database.
:::

### Registering a bucket that already holds data

A new entry without `assetLayout` takes `{databaseId}/{assetId}`. Before it creates the registration, the deployment lists one object version under the prefix (`ListObjectVersions` with `MaxKeys` 1 and `ExpectedBucketOwner`). When the prefix holds any object, including a noncurrent version or a delete marker left by deleted files, the deployment fails with:

```
Asset bucket registration <bucket> prefix <prefix> already holds objects, and no assetLayout is set for it. The default layout for a new registration is {databaseId}/{assetId}. Set assetLayout to "{assetId}" or "{databaseId}/{assetId}" on this bucket's entry in app.assetBuckets.externalAssetBuckets and deploy again.
```

For the bucket VAMS creates the message ends `Set app.assetBuckets.assetLayout to "{assetId}" or "{databaseId}/{assetId}" and deploy again.`

No registration is written in that run. Set `assetLayout` on the entry:

-   `{assetId}` keeps each top folder under the prefix as an asset folder, as VAMS has always read them.
-   `{databaseId}/{assetId}` reads each top folder as a database ID and the folders below it as asset IDs. Choose it only when the existing data is organized that way.

Then recover the stack, which depends on whether the deployment was an update or the first install:

-   **Update of an existing deployment.** The core stack rolls back to `UPDATE_ROLLBACK_COMPLETE`. Every registration row, asset and database is as it was before the update. Deploy again with `assetLayout` set.
-   **First install.** The core stack rolls back to `ROLLBACK_COMPLETE`, and AWS CloudFormation cannot update a stack in that state. Delete it (`aws cloudformation delete-stack --stack-name <core stack name>`, or in the AWS CloudFormation console) and wait for the deletion to finish, then deploy again with `assetLayout` set. The other stacks of the deployment (the AWS WAF and origin verification stacks) completed and are reused. The rollback keeps the resources VAMS creates with a retain policy, such as the Amazon DynamoDB tables, the Amazon S3 buckets and the AWS KMS key. Their names carry a generated suffix, so the new deployment creates its own beside them and leaves them untouched; delete the ones you do not need as described in [Uninstall](uninstall.md#step-2-delete-s3-buckets). When the new deployment fails on a name that already exists, see [How a name conflict surfaces on the next deployment](uninstall.md#how-a-name-conflict-surfaces-on-the-next-deployment).

    The refused install can also leave nested stacks of the core stack in `REVIEW_IN_PROGRESS`, which remain after the core stack is deleted. They are empty stubs: CloudFormation never created their resources. They do not block the retry, which creates its nested stacks under new names, even with the same `baseStackName`. To remove them once the core stack is deleted, list them and delete each one by its stack ID, in the AWS CloudFormation console or with the AWS CLI:

    ```bash
    # Nested-stack stubs of the deleted core stack (their names start with the core stack name)
    aws cloudformation list-stacks --stack-status-filter REVIEW_IN_PROGRESS \
        --query "StackSummaries[?starts_with(StackName, '<core stack name>-')].[StackName,StackId]" --output text

    # Delete each stub by its stack ID
    aws cloudformation delete-stack --stack-name <stack id>
    ```

A registration that returns to the configuration after it was removed keeps its stored layout and is not checked.

## Cross-Region buckets

An external bucket may be in a Region other than the one VAMS is deployed in, as long as both are in the same AWS partition. Registering it needs nothing beyond `bucketRegion`; the sections below describe what VAMS deploys for such a bucket, what the bucket owner still grants, and which network path the deployment's Lambda functions and pipelines take to reach it.

### The per-Region notification stack

Amazon S3 delivers a bucket's event notifications only to a destination in the bucket's Region. For every Region that holds at least one external asset bucket outside the deployment Region, VAMS therefore deploys an additional CloudFormation stack into that Region, named `<name>-xregion-<baseStackName>-<region>-<bucketRegion>`, where `<baseStackName>` is the configured `app.baseStackName` and `<region>` the deployment Region, the same suffix the core stack name carries: a deployment with `name: vams`, `app.baseStackName: prod`, `region: us-west-2` and a bucket in `us-east-1` has the core stack `vams-core-prod-us-west-2` and the per-Region stack `vams-xregion-prod-us-west-2-us-east-1` (deployment Region first, bucket Region last). The stack owns, for each registered bucket entry in that Region:

-   the object-created and object-removed Amazon SNS topics, with TLS enforced;
-   the bucket's event notification configuration, merged with any entries another consumer owns exactly as for a same-Region bucket ([Event notifications on a shared bucket](#event-notifications-on-a-shared-bucket));
-   for a cross-account bucket, the topic policy statement that lets the Amazon S3 service publish on behalf of that bucket and account.

The core stack in the deployment Region receives the topic ARNs through CloudFormation cross-Region references and subscribes its existing Amazon SQS queues — bucket sync, the file and asset indexers, the add-on indexers and the workflow trigger queues — to those topics with an `AWS::SNS::Subscription` whose `Region` is the bucket Region. The notification envelope the queues receive is the same as for a same-Region bucket, so every consumer downstream is unchanged. The core stack depends on the per-Region stacks, so `cdk deploy --all` creates them first and deletes them last.

The S3 Asset Buckets table row for every bucket carries `bucketRegion` and, for a cross-account bucket, `bucketAccountId`; `GET /buckets`, the web create-database bucket picker, `vamscli database list-buckets` and the MCP `list_buckets` tool show both. `GET /buckets` also returns `isAccelerated` for each bucket, `true` when Transfer Acceleration is on (the `useS3TransferAcceleration` key of an external bucket entry, or `app.assetBuckets.useS3TransferAcceleration` for the VAMS-created bucket): the web picker marks such a bucket `(accelerated)`, `vamscli database list-buckets` prints `Accelerated: Yes` or `No`, and the MCP `list_buckets` tool returns the field.

### The regional encryption key

With `app.useKmsCmkEncryption.enabled`, the topics in a bucket Region are encrypted with a key **in that Region**, because an AWS KMS key is regional and the deployment Region's key cannot encrypt them. Which key depends on how the deployment's CMK is configured:

| `useKmsCmkEncryption` configuration                                               | Key used for the topics in the bucket Region                                                                                                                                                                                                                |
| --------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `enabled: true`, no `optionalExternalCmkArn` (VAMS generates its key)             | VAMS generates one key per bucket Region in the per-Region stack, with the same key policy as the deployment-Region key, annual rotation and `RemovalPolicy.RETAIN`. It carries no alias, so a retained key never collides with the one a redeploy creates. |
| `optionalExternalCmkArn` names a **multi-Region** key (key id begins with `mrk-`) | The replica of that key in the bucket Region (same key id, Region swapped). Replicate the key into every bucket Region before deploying; a missing replica fails the per-Region stack's deployment.                                                         |
| `optionalExternalCmkArn` names a **single-Region** key                            | A single-Region key cannot encrypt topics in another Region, so VAMS generates a key in the bucket Region for the topics only and prints a synth warning. The topic payload is the Amazon S3 event envelope (bucket, key, size, ETag), not object content.  |
| `enabled: false`                                                                  | The topics have no server-side encryption, as in the deployment Region.                                                                                                                                                                                     |

`bucketKmsKeyArn` is never used for the topics: it is the bucket owner's object key, usually in another account.

The deployment-Region queues keep their own CMK; a cross-Region topic delivers into a CMK-encrypted queue through the key policy's `sns.amazonaws.com` grant, which needs no `kms:ViaService` condition.

A generated regional key is retained when the stack is deleted ([Uninstall](./uninstall.md)) and is listed under the cross-Region stack in the [AWS resources](../architecture/aws-resources.md) reference.

### The browser needs no CSP change

The browser downloads and uploads through presigned Amazon S3 URLs, so the web application's Content Security Policy must admit the bucket's host. It does for a bucket in any Region: `connect-src`, `img-src`, `media-src` and `frame-src` carry the partition's AWS service-host wildcard (see [Content Security Policy](../architecture/security.md#content-security-policy-csp)). If you added a bucket Region's S3 host to `cspAdditionalConfig.json` to work around earlier blocking, you can remove it.

### What the bucket owner grants

The cross-account steps in this guide apply unchanged to a cross-Region bucket: the bucket policy ([Step 1](#step-1-configure-the-s3-bucket-policy)), CORS ([Step 2](#step-2-configure-cors)), the bucket key policy ([Step 3a](#3a-external-bucket-cmk-in-account-b-if-the-bucket-uses-sse-kms)) and the IAM policy ([Step 4](#step-4-configure-cross-account-iam-conditional)). Two details differ:

-   The notification handler that writes the bucket's notification configuration runs in the **per-Region stack**, so the `s3:GetBucketNotification` and `s3:PutBucketNotification` grant in the bucket policy must admit the VAMS account for that stack's role as well — the account-root grant in Step 1 already does.
-   With a VAMS-generated CMK, the key the Amazon S3 service needs for a cross-account bucket's notifications is the **regional** key in the per-Region stack, and VAMS adds the `aws:SourceAccount` statement for the bucket's account to that key. [Step 3b](#3b-vams-owned-cmk-in-account-a-if-usekmscmkencryption-is-enabled) applies to an imported key: replicate your multi-Region key into the bucket Region and add the statement to it there.

### The default asset bucket stays in the deployment Region

The default asset bucket (`isDefault`, or the bucket VAMS creates) holds every pipeline template body and all workflow run I/O, which the workflow Lambda functions and the pipeline compute read and write from the deployment Region. An entry that sets `isDefault: true` with a `bucketRegion` other than the deployment Region is rejected at synth with a message naming both Regions. A cross-Region bucket is registered as a non-default bucket whose databases hold assets; workflow runs on those assets read their inputs from the bucket Region and write their run I/O to the default bucket.

### How the deployment reaches the bucket Region

Every VAMS Lambda function and pipeline signs its Amazon S3 requests for the bucket's Region (the row's `bucketRegion`), builds no fixed endpoint hostname, and uses the regional endpoint for `us-east-1` rather than the global one. Where those requests travel depends on the deployment's network placement. Three variations cover it:

#### Variation A: every bucket in the deployment Region

The configuration most deployments run. With `app.useGlobalVpc.enabled`, the VPC's Amazon S3 **gateway** endpoint serves every bucket, because a gateway endpoint reaches Amazon S3 in its own Region only. Nothing else in this section applies.

#### Variation B: a cross-Region bucket with `addCrossRegionS3Endpoints` on (default, commercial partition)

With `app.useGlobalVpc.enabled`, `app.useGlobalVpc.addCrossRegionS3Endpoints: true` and at least one bucket in another Region, the VPC builder adds one Amazon S3 **interface** endpoint per distinct bucket Region in the isolated subnets — a cross-Region AWS PrivateLink endpoint whose service is `com.amazonaws.<bucketRegion>.s3` with `ServiceRegion` set to the bucket Region, private DNS on, one network interface per Availability Zone (two or more), and the shared VPC endpoint security group (HTTPS from the VPC CIDR). Private DNS resolves `s3.<bucketRegion>.amazonaws.com` and `*.s3.<bucketRegion>.amazonaws.com` to the endpoint from inside the VPC, so Lambda functions in the VPC (`useForAllLambdas`) and pipeline compute in the isolated or private subnets reach the bucket without internet egress. The flag is `true` in every shipped template and is inert until a cross-Region bucket is configured.

Three operating points to plan for:

-   **Permissions and Regions.** Creating a cross-Region endpoint requires the permission-only action `vpce:AllowMultiRegion` on the deploying principal and no service control policy that denies it; an opt-in Region must be opted in. The deployment fails at the VPC nested stack otherwise ([Prerequisites](./prerequisites.md)).
-   **Provisioning time and cost.** A cross-Region interface endpoint takes considerably longer to become available than a same-Region one (on the order of 10–15 minutes), which lengthens the first deployment. It is billed per endpoint hour per Availability Zone plus per gigabyte processed; data transfer between Regions is billed separately ([Networking](../architecture/networking.md)).
-   **Copies between Regions.** An Amazon S3 interface endpoint does not serve `CopyObject` or `UploadPartCopy` between buckets in different Regions. When the Lambda functions run in the VPC, a copy from the default bucket into a cross-Region asset bucket (for example a workflow writing its outputs back onto an asset, or a file copied between databases in different Regions) is streamed instead — read from the source Region, multipart upload to the destination Region, same metadata, content headers and ACL. The data crosses the Lambda function, so such copies take roughly twice the transfer time of a same-Region copy.

Cross-Region AWS PrivateLink to AWS services is offered in the **commercial partition only**. In AWS GovCloud (US), the AWS European Sovereign Cloud and the ISO partitions, a cross-Region bucket with the flag `true` is rejected at synth with a message naming the flag and both Regions; set the flag to `false` and provide the network path yourself (Variation C).

#### Variation C: a cross-Region bucket with the flag off, or a restricted partition

VAMS creates no endpoint for the bucket Region and the operator provides the path from the VPC to Amazon S3 in that Region: an interface endpoint created outside VAMS, a NAT gateway, or a proxy. Without one, every upload, download and index operation on that bucket fails from inside the VPC, and `getConfig()` prints a warning naming the bucket Regions whenever a Lambda function that reads asset objects runs in the VPC with the flag off: with `useForAllLambdas` on, and also with `useForAllLambdas: false` when the search and indexer Lambdas are placed in the VPC by a provisioned OpenSearch domain or a private OpenSearch Serverless collection. The warning then names the affected functions, what fails, the fix that works in the deployment's partition, and the dead-letter queue redrive.

`useForAllLambdas: false` on its own does not put the search and indexer Lambdas outside the VPC. With a provisioned domain or a private Serverless collection they run in the isolated subnets, so with the flag off they cannot read a cross-Region bucket: the file indexer's records time out on the endpoint URL, are retried, and end in the indexer's dead-letter queue, and the bucket's search indexing never completes. The API Lambdas still reach the bucket Region over the public Amazon S3 endpoints. A deployment whose Lambdas all run **outside** the VPC (a public Serverless collection, or no OpenSearch, with `useForAllLambdas: false`) needs nothing further for the API path; only the in-VPC consumers below are affected.

If the flag is turned on after records have already failed, the endpoint is added without replacing anything, but the records that used all their retries stay in the dead-letter queues. Redrive the file indexer and vector indexer dead-letter queues to their source queues after the path exists; they do not recover on their own.

### Pipelines and cross-Region inputs

Whether a pipeline can process an asset in a cross-Region bucket depends on where its compute runs and on who owns the code that reads and writes Amazon S3. Three dispositions cover every built-in pipeline:

-   **Supported through the manifest Region.** VAMS-owned code reads the input and writes the output, and it addresses each asset bucket in the Region the manifest names. In the VPC the traffic uses the cross-Region endpoint (Variation B) or the operator's path (Variation C); outside the VPC, the public Amazon S3 endpoints.
-   **Supported through the cross-Region endpoint.** As above, but the compute runs in the isolated subnets, which reach another Region only through the cross-Region interface endpoint the VPC builder creates there. With the endpoint flag off, or in a restricted partition, the pipeline rejects the input and the operator [moves it to private subnets](#moving-an-isolated-subnet-pipeline-to-private-subnets).
-   **Same-Region only.** A third-party container image reads the input and writes the output through its own AWS SDK, whose cross-Region behaviour VAMS neither controls nor verifies, or the container reads and writes Amazon S3 with a client for the deployment Region only, so the pipeline rejects an input or output bucket outside the deployment Region.

A rejection happens in the pipeline's `vamsExecute` function before the job is submitted and is reported through `SendTaskFailure`, so the execution fails fast with a message naming both Regions (and, for the isolated-subnet pipelines, both remedies) instead of after its compute is provisioned.

| Pipeline                                                                                       | Compute                                                                                  | Cross-Region asset bucket                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| ---------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 3D Basic Conversion                                                                            | Lambda container                                                                         | Supported through the manifest Region. The function reads the input with a client for the bucket's Region and writes outputs to the default bucket.                                                                                                                                                                                                                                                                                                                       |
| 3D Basic Conversion native CAD converter                                                       | AWS Batch GPU (EC2) or, with `cpuOnlyWithLicense`, Fargate, **isolated** subnets         | Supported through the cross-Region endpoint (`CROSS_REGION_S3_ENDPOINT_REGIONS` on the `vamsExecute` function); an input in a Region without one is rejected. Unverified for the GPU (EC2) mode until the smoke test.                                                                                                                                                                                                                                                     |
| Splat Toolbox, Isaac Lab Training, Image to 3D                                                 | AWS Batch GPU, private subnets                                                           | Supported through the manifest Region. The job definition carries each asset bucket's Region (`bucketRegions`); the container signs each bucket's requests for it.                                                                                                                                                                                                                                                                                                        |
| NVIDIA Cosmos Predict, Reason, Transfer, Cosmos 3; NVIDIA FoundationFlow; NVIDIA GR00T         | AWS Batch GPU, private subnets                                                           | Supported through the manifest Region. The job definition carries `bucketRegions`; every `aws s3` command the container issues against an asset bucket passes `--region`.                                                                                                                                                                                                                                                                                                 |
| GenAI CAD STEP Agent                                                                           | Amazon Bedrock AgentCore Runtime, outside the VPC; or AWS Batch Fargate, private subnets | Supported through the manifest Region. The definition carries `bucketRegions`; the agent container reads the input and writes every output with a client for the bucket's Region.                                                                                                                                                                                                                                                                                         |
| Potree viewer, 3D thumbnail and media previews, coordinate transform, Video SOP/BOM Extraction | AWS Batch Fargate, **isolated** subnets                                                  | Supported through the cross-Region endpoint (`CROSS_REGION_S3_ENDPOINT_REGIONS` on the `vamsExecute` function); an input in a Region without one is rejected.                                                                                                                                                                                                                                                                                                             |
| SYSTEM GenAI metadata                                                                          | Lambda containers; AWS Batch Fargate renderer in **isolated** subnets                    | Supported through the manifest Region while its Lambda functions run outside the VPC (the default); with `app.useGlobalVpc.useForAllLambdas`, through the cross-Region endpoint, as the row above. The Fargate renderer is used only for a Region the VPC reaches; elsewhere an over-limit file is described from its attributes. The state carries `bucketRegions` and every reader of the input file (classifier, extractors, renderers) signs for its bucket's Region. |
| ModelOps (VNTANA)                                                                              | Amazon ECS on AWS Fargate, private subnets                                               | **Same-Region only.** The VNTANA image reads and writes Amazon S3 itself; a cross-Region input or output bucket is rejected.                                                                                                                                                                                                                                                                                                                                              |
| RapidPipeline (Amazon ECS and Amazon EKS)                                                      | Amazon ECS / Amazon EKS, private subnets                                                 | **Same-Region only.** The RapidPipeline image reads and writes Amazon S3 itself; a cross-Region input or output bucket is rejected.                                                                                                                                                                                                                                                                                                                                       |

The workflow manifest names the Region of every input file (`inputFiles[].bucketRegion`) and of the output bucket (`outputs.bucketRegion`), and the vendored `manifestHelper` exposes them to a pipeline (`inputBucketRegion`, `outputBucketRegion`, `s3_client_for_region`). A Batch pipeline's `vamsExecute` function passes both Regions to `openPipeline` and on to `constructPipeline`, which writes the job definition's `bucketRegions` map (bucket name to Region, deployment-Region buckets left out). The Fargate and Splat Toolbox containers register that map before their first Amazon S3 call and sign each registered bucket's requests with a client for its Region; the NVIDIA containers, which run the AWS CLI, add `--region` to every `aws s3` command that addresses a registered bucket. The auxiliary and model-cache buckets are in the deployment Region and use the default client. A job definition from an older function carries no map, and the container then addresses every bucket in the deployment Region. The same-Region-only pipelines call `manifestHelper.enforce_same_region_io` in `vamsExecute`; every Amazon S3 call VAMS itself makes in those pipelines — reading the manifest and the input configuration, writing the `rp_config` object — addresses the default run bucket or the auxiliary bucket, both in the deployment Region.

#### Moving an isolated-subnet pipeline to private subnets

A deployment without the cross-Region endpoint (the flag off, or a restricted partition — Variation C) that needs one of the isolated-subnet pipelines to process cross-Region inputs moves its compute to the private subnets, which have egress to the bucket Region. The change is in the CDK code and is deployed like any other:

1. In `infra/lib/nestedStacks/vpc/vpcBuilder-nestedStack.ts`, add the pipeline's `app.pipelines.*.enabled` flag to the **subnet-creation condition** (the `if` block that pushes `subnetPublicConfig` and `subnetPrivateConfig`) and to the **`needsEcsPrivate`** condition. The first adds public subnets and one NAT gateway per Availability Zone when the pipeline is enabled; the second adds the Amazon ECS control-plane endpoint the private-subnet compute uses. The pipeline-only endpoint block already lists it.
2. In `infra/lib/nestedStacks/pipelines/pipelineBuilder-nestedStack.ts`, pass `pipelineNetwork.privateSubnets.pipeline` instead of `pipelineNetwork.isolatedSubnets.pipeline` as that pipeline's subnets.
3. In the pipeline's `vamsExecute` function, remove the `manifestHelper.enforce_inputs_in_region(resolved)` call: the gate describes isolated-subnet reachability, which no longer applies.
4. Confirm the egress to Amazon S3 in the bucket Region: an interface endpoint you create, or the NAT gateway created in step 1, which carries the traffic over the public endpoints.
5. Run the infra tests (`cd infra && npm test`), which include the VPC placement assertions for each pipeline, then `npx cdk deploy`.

The container itself needs no change: its job definition already carries the asset buckets' Regions (`bucketRegions`) and it signs each bucket's requests with a client for that bucket's Region. Expect NAT gateway hourly and data-processing charges for the pipeline's traffic ([Networking](../architecture/networking.md)).

### Latency and data transfer

Every read and write of an asset in a cross-Region bucket crosses a Region boundary, which adds latency and inter-Region data transfer cost to operations that routinely move multi-gigabyte 3D assets; a workflow's outputs are written to the default bucket in the deployment Region and then copied onto the asset in its own Region. Where a bucket's Region was chosen for data-residency reasons, note that pipeline compute processes its data in the deployment Region. For a workload that is mostly in one Region, deploy VAMS into that Region.

### Verifying a cross-Region bucket

After the deployment completes:

1. Confirm the per-Region stack exists in the bucket Region (`aws cloudformation describe-stacks --region <bucketRegion> --stack-name <name>-xregion-<baseStackName>-<region>-<bucketRegion>`) and that the bucket's notification configuration names its topics (`aws s3api get-bucket-notification-configuration --bucket <bucket>`).
2. Upload a file directly to the bucket under the registered prefix and confirm the asset appears in VAMS: the cross-Region subscription delivered the event into the deployment-Region queue.
3. Request a download or upload URL for a file in that bucket through the web interface, the API or `vamscli`; the URL's host is `s3.<bucketRegion>.amazonaws.com` (or the bucket's virtual-hosted name in that Region) and its `X-Amz-Credential` scope names the bucket Region.
4. With `useKmsCmkEncryption.enabled`, confirm the regional key in the per-Region stack's outputs and that the deployment-Region queue received the message (a topic whose deliveries are refused shows them in its `NumberOfNotificationsFailed` metric in the bucket Region).
5. In a VPC deployment with `addCrossRegionS3Endpoints`, confirm the endpoint is `available` (`aws ec2 describe-vpc-endpoints --filters Name=service-name,Values=com.amazonaws.<bucketRegion>.s3`) before testing uploads from in-VPC Lambda functions.

## Step-by-step setup

Follow these steps to connect an external S3 bucket to VAMS. Complete Steps 1-4 **before** deploying the VAMS CDK stack.

### Step 1: Configure the S3 bucket policy

Add a bucket policy to the external S3 bucket that grants the VAMS account access. This policy must be applied before the CDK deployment because VAMS attempts to configure event notifications during deployment, and because VAMS does not apply the TLS or additional bucket policies to buckets it does not own.

The policy below grants data access, the bucket-owner permissions required to configure event notifications, and enforces TLS (replicating the protection VAMS applies automatically to its own buckets).

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "AllowVAMSAccess",
            "Effect": "Allow",
            "Principal": {
                "AWS": "arn:aws:iam::<VAMS_ACCOUNT_ID>:root"
            },
            "Action": "s3:*",
            "Resource": ["arn:aws:s3:::<BUCKET_NAME>", "arn:aws:s3:::<BUCKET_NAME>/*"]
        },
        {
            "Sid": "DenyNonTLS",
            "Effect": "Deny",
            "Principal": "*",
            "Action": "s3:*",
            "Resource": ["arn:aws:s3:::<BUCKET_NAME>", "arn:aws:s3:::<BUCKET_NAME>/*"],
            "Condition": {
                "Bool": { "aws:SecureTransport": "false" }
            }
        }
    ]
}
```

Replace the following placeholder values:

-   `<VAMS_ACCOUNT_ID>` -- The 12-digit AWS account ID where VAMS is deployed.
-   `<BUCKET_NAME>` -- The name of the external S3 bucket.

The `s3:*` grant intentionally includes `s3:GetBucketNotification`, `s3:PutBucketNotification`, and `s3:GetBucketVersioning`. VAMS calls these during deployment from AWS CloudFormation custom resource Lambda functions in Account A to wire event notifications and detect versioning. If you scope the grant down from `s3:*`, you must include these actions explicitly or deployment will fail. Include `s3:GetObjectVersion` as well: file version downloads and every pipeline read the version selected or recorded at launch, and Amazon S3 authorizes such a read as `s3:GetObjectVersion`, not `s3:GetObject`.

Bucket sync reads and writes the [VAMS object tags](#vams-object-tags) on each synced file version. The `s3:*` grant includes the four actions it uses. If you replace `s3:*` with a list of actions, add `s3:GetObjectTagging`, `s3:GetObjectVersionTagging`, `s3:PutObjectTagging` and `s3:PutObjectVersionTagging`; without them files are still synced and indexed, but not tagged.

When the deployment adds a registration on the bucket, its custom resource role calls `s3:ListBucketVersions` on the prefix to check that it holds no objects ([Registering a bucket that already holds data](#registering-a-bucket-that-already-holds-data)). The `s3:*` grant includes it. If you replace `s3:*` with a list of actions, add `s3:ListBucketVersions` on the bucket ARN; without it the deployment fails closed with a message that names the permission.

When you use [S3 Transfer Acceleration](#step-5b-enable-s3-transfer-acceleration-optional) on the bucket, the deployment also calls `s3:GetAccelerateConfiguration`. The `s3:*` grant includes it. If you replace `s3:*` with a list of actions, add `s3:GetAccelerateConfiguration` to that list, the same as `s3:GetBucketVersioning`.

The grant also covers `s3:PutObject` and `s3:PutObjectAcl`. Every VAMS write into the bucket — uploads, folder markers, and the in-place object copies that back file move, rename, revert, unarchive, set-primary-type, and pipeline-output ingestion — sets the `bucket-owner-full-control` canned ACL so the object is owned by Account B rather than by the writing Account A role. `s3:PutObjectAcl` authorizes that canned ACL. If you scope the grant down from `s3:*` and the bucket has ACLs enabled (see [object ownership](#object-ownership-cross-account-writes) below), include both `s3:PutObject` and `s3:PutObjectAcl` or writes fail with `AccessDenied`.

:::danger[Do not restrict the bucket policy to an application-prefixed principal]
Avoid narrowing this grant with an `aws:PrincipalArn` condition that matches only `role/<APP_NAME>*`. The IAM roles that configure event notifications and check versioning are **CDK-generated custom resource roles** (for example `BucketNotificationsHandler...` and the S3 asset buckets table populator provider role). These roles are **not** named with your application prefix, so such a condition denies them and deployment fails with `AccessDenied`.

If you require principal scoping, grant the VAMS account root (as shown above) and rely on Account A's IAM policies to constrain which roles use the access, or enumerate the specific CDK-generated role ARNs after a first deployment and add them explicitly.

From v2.7 the large object copy engine writes workflow outputs over 1 GiB and API uploads over 5 GiB into the bucket, with its own role: the service role of the `largeObjectCopy` Lambda function. A policy that lists role ARNs must add that role, or those files fail to land after the update. A grant to the VAMS account root needs no change.
:::

#### Object ownership (cross-account writes)

When VAMS runs in Account A and writes objects into a bucket owned by Account B, the object's owner depends on the bucket's **Object Ownership** setting. VAMS sets the `bucket-owner-full-control` canned ACL on every object it writes so that Account B retains control regardless of which setting the bucket uses, but the recommended configuration removes the ambiguity entirely:

-   **Bucket owner enforced (recommended)** — ACLs are disabled and every object is automatically owned by the bucket owner (Account B). The canned ACL VAMS sends is accepted as a no-op, and `s3:PutObjectAcl` is not required. This is the default for buckets created after April 2023 and is the preferred setting for a VAMS external bucket.
-   **Bucket owner preferred / Object writer** — ACLs are enabled. Without the canned ACL, an object written by Account A is owned by Account A, and Account B (including its own VAMS instance, indexers, and presigned-URL access) may be unable to read or manage it. VAMS sends `bucket-owner-full-control` to grant the bucket owner control, which requires the `s3:PutObjectAcl` action in the bucket policy ([Step 1](#step-1-configure-the-s3-bucket-policy) `s3:*` grant covers it).

This applies to same-account buckets as well when the bucket is owned by a different account than the one VAMS runs in. For a bucket VAMS and its assets share within one account, object ownership is never in question.

### Step 2: Configure CORS

Apply a Cross-Origin Resource Sharing (CORS) configuration to the external bucket. This is required for browser-based operations including presigned URL uploads and downloads, and for viewers that read a file in byte ranges. The rule below allows every method and exposes every response header that VAMS configures on the asset bucket it creates. Save the following as `cors-config.json`:

```json
{
    "CORSRules": [
        {
            "AllowedHeaders": ["*"],
            "AllowedMethods": ["GET", "PUT", "POST", "HEAD"],
            "AllowedOrigins": ["https://your-vams-domain.example.com"],
            "ExposeHeaders": [
                "ETag",
                "Accept-Ranges",
                "Content-Range",
                "Content-Length",
                "Content-Encoding",
                "x-amz-server-side-encryption",
                "x-amz-request-id",
                "x-amz-id-2"
            ],
            "MaxAgeSeconds": 3600
        }
    ]
}
```

`AllowedMethods` accepts only `GET`, `PUT`, `POST`, `DELETE`, and `HEAD`. Amazon S3 answers the browser's `OPTIONS` preflight request from these rules, so `OPTIONS` is not listed. `ExposeHeaders` makes response headers readable by the VAMS web application: `ETag` for multipart uploads, which read each part's ETag from the upload response, and `Accept-Ranges`, `Content-Range`, `Content-Length`, and `Content-Encoding`, the range and streaming headers the VAMS-created asset bucket exposes, so a ranged read returns the same readable headers from either bucket. The Robotics Data Viewer reads `.mcap` and `.bag` files through these range headers.

A viewer that reads a file straight from the bucket through a presigned URL sends the VAMS web origin with each request, so the single origin listed in `AllowedOrigins` is all the rule needs for it. The Three.js, Needle USD, ThatOpen IFC and Cesium 3D Tileset viewers read this way. The GeoTIFF Map Viewer and the Search map's **Show raster** action also read this way: they read a GeoTIFF or Cloud Optimized GeoTIFF (COG) in byte ranges from a presigned URL, and take the file's size from the `Content-Range` header of the first ranged read. The Cesium viewer does so through a request hook it installs when it opens; if a viewer cannot install the hook, it reads through the streaming route as the VEERUM viewer does, and the bucket then needs `null` too. For a tileset the Cesium viewer asks the API for a presigned URL for each file the tileset names (the tileset JSON, nested tilesets, subtree files, tiles, and the buffers and textures a tile references), with no `Authorization` header on the request to Amazon S3.

#### Viewers that need `null` in AllowedOrigins

The VEERUM 3D Viewer (an [add-on](../developer/addons-overview.md) with a vendor library) is the one viewer that reads its files through the VAMS streaming route. The route answers each request with a redirect to a presigned Amazon S3 URL, and a browser follows a cross-origin redirect with `Origin: null`. A bucket whose rule lists only the web origin sends no `Access-Control-Allow-Origin` for `null`, so the read fails. If you use the VEERUM viewer with files in this bucket, add `null` to `AllowedOrigins` next to the web origin:

```json
"AllowedOrigins": ["https://your-vams-domain.example.com", "null"]
```

Prefer `null` over `*`: it admits only requests that carry a `null` origin (a redirected request, a sandboxed frame, a `file:` page) and keeps the rule closed to named sites. Both values mean a page the user has opened can read the response of a request for a URL it already holds. A presigned URL is a bearer capability that anyone holding it can already read with a command-line tool, and a browser attaches no credentials (cookies or `Authorization`) to a request to Amazon S3, so the rule adds no access that the URL does not already give. The exception is a bucket that also grants access by network location, such as an `aws:SourceIp` or VPC endpoint condition in its bucket policy, or objects that are publicly readable. There a hostile page could use a visitor's browser, which sits inside that network, to read objects without holding a URL. Do not add `null` or `*` to a bucket of that kind.

| Viewer                                                | Reads through             | `AllowedOrigins` needs         |
| ----------------------------------------------------- | ------------------------- | ------------------------------ |
| Three.js, Needle USD, ThatOpen IFC, Cesium 3D Tileset | A presigned URL, per file | The VAMS web origin only       |
| VEERUM 3D Viewer                                      | The streaming route (307) | The VAMS web origin and `null` |

Apply the CORS configuration using the AWS Command Line Interface (AWS CLI):

```bash
aws s3api put-bucket-cors \
    --bucket <BUCKET_NAME> \
    --cors-configuration file://cors-config.json
```

To configure CORS in the Amazon S3 console instead, paste only the array inside `CORSRules` into the bucket's CORS editor.

A new or changed CORS rule can take several minutes to take effect: presigned uploads and downloads from the web app can still fail with a CORS error for a few minutes after `put-bucket-cors` succeeds.

:::warning[Production origins]
Replace `https://your-vams-domain.example.com` with your actual VAMS Amazon CloudFront distribution domain or Application Load Balancer (ALB) domain. Avoid using `*` in production environments. If you need the VEERUM 3D Viewer on this bucket, add `null` as described above rather than `*`.
:::

### Step 3: Configure KMS key policy (conditional)

Cross-account encryption involves **two** AWS Key Management Service (AWS KMS) keys, each requiring its own configuration. Skip the parts that do not apply to your setup.

#### 3a. External bucket CMK in Account B (if the bucket uses SSE-KMS)

If the external bucket uses a customer managed key (CMK) for encryption, the key policy in **Account B** must grant the VAMS account permission to decrypt and generate data keys. Granting the account root is the simplest option; when the bucket entry sets `bucketKmsKeyArn`, the VAMS Lambda and pipeline roles in Account A then receive matching grants automatically (see [Step 4](#step-4-configure-cross-account-iam-conditional)).

```json
{
    "Sid": "AllowVAMSKMSAccess",
    "Effect": "Allow",
    "Principal": {
        "AWS": "arn:aws:iam::<VAMS_ACCOUNT_ID>:root"
    },
    "Action": ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"],
    "Resource": "*"
}
```

This step is not required if the bucket uses Amazon S3 managed keys (SSE-S3).

:::warning[VAMS Lambda and pipeline roles need the external key, not only the deploy identity]
Granting the external CMK to the VAMS account root is necessary but not sufficient on its own. Every VAMS Lambda execution role and every pipeline container/task role that reads or writes the external bucket must also carry `kms:Decrypt` and `kms:GenerateDataKey` on the **external** key.

Set the `bucketKmsKeyArn` field on the bucket entry in `config.json`. When this field is present, VAMS grants the external key to its Lambda and pipeline roles automatically during deployment. The key policy in Account B must still admit the VAMS account (the statement above). If you omit `bucketKmsKeyArn`, no grant is generated and download and pipeline operations on KMS-encrypted external objects fail with `KMS.AccessDeniedException`.
:::

#### 3b. VAMS-owned CMK in Account A (if `useKmsCmkEncryption` is enabled)

When VAMS is deployed with `app.useKmsCmkEncryption.enabled = true`, the per-bucket Amazon Simple Notification Service (Amazon SNS) topics that receive S3 event notifications are encrypted with the VAMS-owned CMK. For Amazon S3 in **Account B** to publish event notifications to those topics, the Amazon S3 service principal acting on behalf of the external bucket must be able to generate data keys with the VAMS key.

What the VAMS key policy needs depends on how VAMS obtained the key:

-   **Key generated by VAMS**: no action. The generated key policy already lets the `s3.amazonaws.com` service principal use the key, and when a bucket entry sets `bucketAccountId`, VAMS also adds the statement below, scoped to those accounts.
-   **Key imported with `app.useKmsCmkEncryption.optionalExternalCmkArn`**: VAMS cannot change the policy of a key it imports, so the key policy must let the `s3.amazonaws.com` service principal use the key. Either apply the grant that the **External CMK key policy** box in [KMS encryption](configuration-reference.md#kms-encryption-appusekmscmkencryption) lists, or, to scope Amazon S3 by source account, add the statement below with one `aws:SourceAccount` value for each account whose buckets publish to VAMS: each external bucket account and, when VAMS creates an asset bucket, the VAMS account.

If notifications from the external bucket do not arrive and you use a VAMS CMK, this key policy is the first place to check. The statement below admits the Amazon S3 service principal for requests from the listed bucket accounts:

```json
{
    "Sid": "AllowExternalBucketS3Notifications",
    "Effect": "Allow",
    "Principal": { "Service": "s3.amazonaws.com" },
    "Action": ["kms:GenerateDataKey*", "kms:Decrypt"],
    "Resource": "*",
    "Condition": {
        "StringEquals": { "aws:SourceAccount": "<BUCKET_ACCOUNT_ID>" }
    }
}
```

This is not required if VAMS is deployed without a CMK (SSE-managed SNS encryption), or if the external bucket is in the same account as VAMS.

#### 3c. Restricting presigned URLs by network (optional)

VAMS does not apply resource policies to externally imported buckets, so network restrictions on presigned URLs for an external bucket are configured by the bucket owner directly in the bucket policy. The following deny statement restricts presigned (query-string authenticated) requests to a set of allowed IP CIDR ranges and/or Amazon S3 VPC endpoint IDs. It is the same statement VAMS applies to its created asset and auxiliary buckets when `app.assetBuckets.presignedUrlNetworkRestrictions` is configured.

```json
{
    "Sid": "DenyPresignedUrlOutsideAllowedNetworks",
    "Effect": "Deny",
    "Principal": "*",
    "Action": "s3:*",
    "Resource": "arn:aws:s3:::<EXTERNAL_BUCKET_NAME>/*",
    "Condition": {
        "StringEquals": { "s3:authType": "REST-QUERY-STRING" },
        "BoolIfExists": { "aws:ViaAWSService": "false" },
        "NotIpAddressIfExists": { "aws:SourceIp": ["<ALLOWED_CIDR_1>", "<ALLOWED_CIDR_2>"] },
        "StringNotEqualsIfExists": { "aws:SourceVpce": ["<ALLOWED_VPCE_ID>"] }
    }
}
```

The `s3:authType` condition limits the statement to presigned requests only — SDK calls use header authentication, so VAMS backend Lambda functions, pipeline containers, and the bucket owner's own tooling are unaffected. `aws:SourceIp` accepts IPv4 and IPv6 CIDR blocks; `aws:SourceVpce` accepts both interface and gateway Amazon S3 VPC endpoint IDs. Restrict on one network dimension: include the `NotIpAddressIfExists` condition when restricting by IP range, or the `StringNotEqualsIfExists` condition when restricting by VPC endpoint, and omit the other. This matches the behavior VAMS enforces for its created buckets.

:::warning[Test before relying on the restriction]
A misconfigured CIDR list can block all presigned URL access to the bucket, including your own. After applying the statement, verify that a presigned URL generated by VAMS works from an allowed network and is denied from a disallowed one before treating the restriction as active.
:::

### Step 4: Configure cross-account IAM (conditional)

VAMS accesses external buckets using the **execution-role credentials of its own Lambda functions and pipeline tasks directly against the bucket** — it does **not** assume a role in Account B. Cross-account access therefore depends on the resource policies in Account B (the bucket policy from [Step 1](#step-1-configure-the-s3-bucket-policy) and the KMS key policy from [Step 3](#step-3-configure-kms-key-policy-conditional)) granting access to the VAMS account, combined with IAM policies in Account A on the VAMS roles.

:::note[No `sts:AssumeRole` role is required]
Do not create an assumable IAM role in Account B for this integration — VAMS does not assume a cross-account role. The integration works through cross-account resource policies plus the VAMS execution-role IAM policies described below.
:::

#### In Account B (bucket account)

No IAM role is required. Ensure the **bucket policy** ([Step 1](#step-1-configure-the-s3-bucket-policy)) and, if applicable, the **KMS key policy** ([Step 3a](#3a-external-bucket-cmk-in-account-b-if-the-bucket-uses-sse-kms)) grant the VAMS account access.

#### In Account A (VAMS account)

VAMS grants its Lambda and pipeline roles S3 access to every registered bucket ARN automatically during deployment, so S3 data access works once Account B's bucket policy allows the VAMS account.

If the external bucket uses an Account B CMK, set the `bucketKmsKeyArn` field on the bucket entry in `config.json` ([Bucket entry format](#bucket-entry-format)). VAMS then grants `kms:Decrypt`, `kms:GenerateDataKey*`, and `kms:DescribeKey` on that key to its Lambda and pipeline roles automatically during deployment.

The field takes one key, so if objects under the prefix are also encrypted with another customer managed key, attach the following policy for that key to the VAMS Lambda and pipeline roles. It grants the same actions that VAMS grants when the field is set, but VAMS does not maintain it, so a role that a later deployment adds does not receive it:

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
            "Resource": ["arn:aws:kms:<REGION>:<BUCKET_ACCOUNT_ID>:key/<EXTERNAL_KEY_ID>"]
        }
    ]
}
```

Also ensure the IAM identity used to deploy VAMS can access the external bucket so the deployment-time custom resources succeed:

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": ["s3:*"],
            "Resource": ["arn:aws:s3:::<BUCKET_NAME>", "arn:aws:s3:::<BUCKET_NAME>/*"]
        }
    ]
}
```

### Step 5: Update VAMS configuration and deploy

1. Edit `infra/config/config.json` and add your external bucket entries to the `externalAssetBuckets` array as shown in the [example configuration](#example-configuration). If you set `useS3TransferAcceleration` on an entry, complete [Step 5b](#step-5b-enable-s3-transfer-acceleration-optional) on that bucket first, because the deployment fails when acceleration is not enabled on it.

2. Deploy the VAMS stack:

    ```bash
    cd infra
    npx cdk deploy --all --require-approval never --profile <YOUR_AWS_PROFILE>
    ```

:::info[What happens during deployment]
For external buckets, the CDK deployment imports the bucket by ARN, creates Amazon Simple Notification Service (Amazon SNS) topics and configures S3 event notifications on the bucket, populates the S3 Asset Buckets DynamoDB table with bucket metadata, and grants the VAMS Lambda and pipeline IAM roles permission to access the bucket. When the bucket entry sets `bucketKmsKeyArn`, it also grants those roles `kms:Decrypt`, `kms:GenerateDataKey*`, and `kms:DescribeKey` on that key; without the field, no key grant is generated. It does **not** apply bucket-level policies (TLS enforcement, additional policies), the CORS configuration, or the external key's key policy — those are the bucket owner's responsibility in Account B (Steps 1, 2, and 3a).
:::

### Step 5b: Enable S3 Transfer Acceleration (optional)

Skip this step unless you set `useS3TransferAcceleration: true` on a bucket entry. Complete it **before** the deployment in [Step 5](#step-5-update-vams-configuration-and-deploy) (Step 5 points back here). VAMS does not enable acceleration on a bucket it does not own, so the bucket owner does. See [Amazon S3 Transfer Acceleration](s3-transfer-acceleration.md) for what the option does, its cost and when it helps. The commercial partition is the only one that offers it.

**Prerequisite checklist (bucket owner, Account B, before deploying):**

1. **Bucket name and Region.** The bucket is a general purpose bucket in a Region where S3 supports Transfer Acceleration (AWS keeps the list on the [requirements page](https://docs.aws.amazon.com/AmazonS3/latest/userguide/transfer-acceleration.html#transfer-acceleration-requirements); not every commercial Region is on it). The bucket name is 3 to 63 characters of lowercase letters, digits and hyphens, and has no period. This is an Amazon S3 requirement for acceleration; the VAMS configuration check rejects any other name.
2. **Enable acceleration on the bucket.** The bucket owner (the principal that holds `s3:PutAccelerateConfiguration` on the bucket; VAMS does not need and is not given this permission) runs:

    ```bash
    aws s3api put-bucket-accelerate-configuration \
        --bucket <BUCKET_NAME> \
        --accelerate-configuration Status=Enabled \
        --region <BUCKET_REGION> \
        --profile <ACCOUNT_B_PROFILE>
    ```

    In the console: **Amazon S3 > Buckets > `<BUCKET_NAME>` > Properties > Transfer acceleration > Edit > Enable > Save changes**.

3. **Allow VAMS to read the setting.** The deployment calls `s3:GetAccelerateConfiguration` on the bucket from Account A. The `s3:*` grant in the [Step 1](#step-1-configure-the-s3-bucket-policy) policy already includes it. If you narrowed that grant to a list of actions, add `s3:GetAccelerateConfiguration`, the same as `s3:GetBucketVersioning`. It is a bucket-level action, so the bucket ARN without `/*` is the resource.
4. **Check the status.** The deployment reads the status, so it must already be `Enabled` when you deploy. AWS says the transfer speed can take up to 20 minutes to improve after you enable acceleration ([Amazon S3 requirements for Transfer Acceleration](https://docs.aws.amazon.com/AmazonS3/latest/userguide/transfer-acceleration.html#transfer-acceleration-requirements)); you do not need to wait for that before deploying. Check the status:

    ```bash
    aws s3api get-bucket-accelerate-configuration --bucket <BUCKET_NAME> --region <BUCKET_REGION> --profile <ACCOUNT_B_PROFILE>
    ```

    The answer must be `{"Status": "Enabled"}`. An empty answer means it was never configured, and `Suspended` means it was turned off.

5. **CORS.** No new rule. The CORS configuration from [Step 2](#step-2-configure-cors) applies to the accelerate host too. Confirm that it exposes `ETag`, because the web application reads it from each multipart upload part.
6. **Set the flag.** In Step 5, set `"useS3TransferAcceleration": true` on that bucket entry. Every entry for the same bucket ARN must carry the same value.

**Cross-account and cross-Region buckets.** The accelerate endpoint (`<BUCKET_NAME>.s3-accelerate.amazonaws.com`) is global and the same for any Region. VAMS still signs the URL for the bucket's own Region, and the deployment check calls Amazon S3 in the bucket's Region, so for a bucket in another Region the deployment's Lambda function needs a [network path to that Region](#how-the-deployment-reaches-the-bucket-region). For a bucket in another account, the bucket policy in item 3 is what lets the check read the setting.

**What VAMS does at deployment.** For each flagged bucket, the deployment reads the acceleration status in the bucket's Region. If it is not `Enabled`, or the status cannot be read, the deployment fails and the message names the bucket and the fix. When it is `Enabled`, VAMS records the setting in its bucket table, and download, stream, preview and upload URLs for that bucket use the accelerate host. **VAMS never enables, suspends or otherwise changes acceleration on a bucket it does not own.**

:::warning[Do not enable acceleration on VAMS-created buckets by hand]
For the asset and auxiliary buckets VAMS creates, set `app.assetBuckets.useS3TransferAcceleration` and deploy. AWS CDK owns the setting, and a change made by hand drifts from the stack and is reverted or conflicts at the next deployment.
:::

**Turning it off.** Set the key to `false` (or remove it) and deploy. URLs return to the regional endpoint. VAMS does not suspend acceleration on your bucket, and leaving it `Enabled` is harmless (it only adds cost for requests that use the accelerate host).

### Step 6: Configure lifecycle rules for upload staging

VAMS adds no lifecycle rule to a bucket it does not own. The VAMS-created asset bucket aborts incomplete multipart uploads after 7 days and expires staged upload objects under `temp-uploads/` 30 days after creation. For a bucket without such rules, nothing removes what an abandoned upload leaves behind: VAMS stages each upload under `{baseAssetsPrefix}temp-uploads/` and deletes the staged objects only when the upload is completed. Without lifecycle rules, an external bucket keeps the parts of every multipart upload that is never completed, and the staged objects of every upload that is never completed, and bills for their storage. The large object copy engine removes the partial upload of a copy that is cancelled, stopped or fails itself, including parts that were still being copied when it stopped (it checks again about 5 and 16 minutes later), so these rules cover the uploads a client abandons. The copy engine lists the bucket's incomplete multipart uploads for that check (`s3:ListBucketMultipartUploads`), which the read and write access VAMS needs on an external bucket already includes.

Add two lifecycle rules to the external bucket, for each `baseAssetsPrefix` that VAMS uses in it:

-   **AbortIncompleteMultipartUpload** after 7 days, the same rule the VAMS-created asset bucket carries.
-   **Expiration** of the objects under `{baseAssetsPrefix}temp-uploads/`. On a versioned bucket, an expiration only adds a delete marker, so also add **NoncurrentVersionExpiration** for the same prefix.

```json
{
    "Rules": [
        {
            "ID": "vams-abort-incomplete-multipart-uploads",
            "Status": "Enabled",
            "Filter": { "Prefix": "<BASE_ASSETS_PREFIX>" },
            "AbortIncompleteMultipartUpload": { "DaysAfterInitiation": 7 }
        },
        {
            "ID": "vams-expire-upload-staging",
            "Status": "Enabled",
            "Filter": { "Prefix": "<BASE_ASSETS_PREFIX>temp-uploads/" },
            "Expiration": { "Days": 7 },
            "NoncurrentVersionExpiration": { "NoncurrentDays": 1 }
        }
    ]
}
```

Replace `<BASE_ASSETS_PREFIX>` with the bucket entry's `baseAssetsPrefix`, or with an empty string when the prefix is empty or `/`. Keep the staging expiration at least as long as the longest upload you expect, because it removes a staged object whether or not its upload is still in progress.

:::warning[Merge with existing rules]
Applying a lifecycle configuration replaces the bucket's whole lifecycle configuration. Read the bucket's current lifecycle configuration first, and add these rules to it.
:::

## Bucket owner check

When an entry sets `bucketAccountId`, VAMS sends that account as the expected bucket owner (`ExpectedBucketOwner`) on S3 requests for the bucket. If the bucket name is ever re-registered by a different account, the requests fail with Access Denied instead of reading or writing the other account's bucket.

Where the check applies today:

-   The VAMS API: every S3 request the API's asset-bucket clients send (file read, write, copy, list, delete, version, zip, export, bucket sync).
-   Pipeline code that uses the shared manifest helper's S3 client. That is five call sites (the compliance output writer, the Video SOP/BOM input reads, the 3D thumbnail compute tier, the Isaac Lab training open step and the SYSTEM GenAI metadata construct step). It covers the input files' buckets only, because the manifest carries no owner for the output bucket.

Where it does not apply yet: most pipeline Lambda functions (they build their own S3 clients), all pipeline containers, and presigned URLs handed to the browser or the CLI (the parameter would be a signed header they do not send). Entries without `bucketAccountId` behave as before (the default bucket, and any external bucket whose entry leaves the field unset).

Set `bucketAccountId` to the account that really owns the bucket: a wrong value makes every API request for that bucket fail (presigned downloads keep working). The API answers `403` with the message `Access to the asset's storage location was denied. Contact an administrator.` and VAMS logs a warning naming the bucket. The `403` is given only when the bucket is reachable without the expected owner; when it is not, the request keeps its own answer and the warning asks for the IAM, KMS and bucket policy grants to be checked.

## What deployment configures automatically

For a bucket VAMS owns, the deployment applies the full set of bucket policies and encryption settings directly. For an **external** bucket — which VAMS imports by ARN and does not own — the responsibilities split between what VAMS configures from Account A and what the bucket owner must configure in Account B.

VAMS configures automatically (from Account A) for each external bucket entry:

-   **Bucket import** -- Imports the Amazon S3 bucket reference using the provided ARN.
-   **Event notifications** -- Creates Amazon SNS topics and configures Amazon S3 event notifications on the bucket to enable automatic file synchronization. For a bucket in another Region the topics and the notification configuration live in the per-Region stack deployed into that Region ([Cross-Region buckets](#cross-region-buckets)). This requires bucket-owner permissions in Account B. Notification entries that VAMS does not own are preserved (see [Event notifications on a shared bucket](#event-notifications-on-a-shared-bucket)).
-   **DynamoDB registration** -- Populates the S3 Asset Buckets Amazon DynamoDB table with bucket metadata (bucket name, prefix, sync database ID, versioning status, Region, owning account, the declared KMS key and `source` `static`). The deployment updates only the attributes it owns on each row and never changes a row registered at run time. When you remove an entry from `externalAssetBuckets`, the next deployment keeps its registration as **retired**: it is no longer the default bucket, bucket sync no longer matches it, a new database cannot use it, and the deployment no longer grants access to the bucket, so the files of its assets are not served. Adding the entry back restores the registration under the same `bucketId`.
-   **Transfer Acceleration check** -- For an entry that sets `useS3TransferAcceleration`, reads the bucket's acceleration status in the bucket's Region, fails the deployment naming the bucket when it is not `Enabled`, and records the setting. VAMS never enables or disables acceleration on an external bucket ([Step 5b](#step-5b-enable-s3-transfer-acceleration-optional)).
-   **Cross-Region network path** -- With `app.useGlobalVpc.enabled` and `addCrossRegionS3Endpoints`, creates one Amazon S3 interface endpoint per bucket Region outside the deployment Region ([Variation B](#variation-b-a-cross-region-bucket-with-addcrossregions3endpoints-on-default-commercial-partition)).
-   **Lambda and pipeline permissions** -- Grants the VAMS Lambda and pipeline IAM roles permission to read from and write to the external bucket ARN.
-   **External KMS key grant** -- When the bucket entry sets `bucketKmsKeyArn`, grants the VAMS Lambda and pipeline IAM roles `kms:Decrypt`, `kms:GenerateDataKey*`, and `kms:DescribeKey` on that key. Without the field, no grant is generated.

The bucket owner must configure manually (in Account B), because VAMS cannot apply these to a bucket it does not own:

-   **TLS enforcement** -- The `aws:SecureTransport=false` deny statement on the bucket policy ([Step 1](#step-1-configure-the-s3-bucket-policy)).
-   **Additional bucket policies** -- Any statements equivalent to `infra/config/policy/s3AdditionalBucketPolicyConfig.json` that your organization requires.
-   **Bucket access grant** -- The bucket policy granting the VAMS account access ([Step 1](#step-1-configure-the-s3-bucket-policy)).
-   **KMS key access** -- The external bucket CMK key policy statement that admits the VAMS account ([Step 3a](#3a-external-bucket-cmk-in-account-b-if-the-bucket-uses-sse-kms)). The IAM grant made in Account A does not cross the account boundary without it.

:::note
Assets store which bucket and prefix they are assigned to upon creation. Changes made directly to Amazon S3 buckets (outside of VAMS) are synchronized back to Amazon DynamoDB tables and Amazon OpenSearch indexes through the event notification pipeline.
:::

## Event notifications on a shared bucket

Amazon S3 allows a single notification configuration per bucket, so a bucket that VAMS shares with another
consumer needs its entries combined rather than replaced. VAMS imports an external bucket by ARN, which
makes the notification configuration **unmanaged** — the deployment reads the bucket's current
configuration, keeps every entry it does not own, appends its own entries, and writes the combined result
back.

Three rules govern which entries survive:

-   **Entries VAMS does not own are preserved.** Ownership is determined by an identifier that the
    deployment stamps on the entries it creates. Topic, queue, and Lambda entries created by anything else —
    another application, a data lake ingestion pipeline, a manually configured notification — are carried
    through unchanged.
-   **On the first deployment against a bucket, every existing entry is treated as external** and is
    therefore preserved.
-   **An existing Amazon EventBridge configuration is always preserved**, because there is no identifier
    that distinguishes an EventBridge configuration created by VAMS from one created by another consumer.

Two consequences follow for the bucket policy and for planning:

-   The bucket policy must grant `s3:GetBucketNotification` in addition to `s3:PutBucketNotification`
    ([Step 1](#step-1-configure-the-s3-bucket-policy)). The read is what makes preservation possible; if it
    is denied, the deployment fails rather than writing a configuration that drops the other consumer's
    entries.
-   Removing VAMS from a bucket removes only the VAMS entries. The other consumer's notifications remain in
    place after the VAMS stack is deleted.

:::note[Prefix filters and overlapping registrations]
Each registered `baseAssetsPrefix` becomes its own prefix-filtered entry within the single notification
configuration. This is why the same bucket ARN may be registered under multiple prefixes but the prefixes
must not overlap — Amazon S3 cannot route an object event to an ambiguous prefix filter. The CDK deployment
rejects overlapping prefixes during configuration validation, before any notification is written.
:::

## Disconnected bucket registrations

When an entry leaves `app.assetBuckets.externalAssetBuckets` and the stack is deployed, VAMS keeps the registration's row (it is stored as **retired**) and reports the registration as **disconnected**. The assets and databases that name the registration keep their records, but nothing serves the bucket any more: there is no bucket sync, no event notification and no access grant for it.

| Action on an asset of a disconnected registration                                                                                                                                                              | Result                                                                                                                                                      |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Asset get and list, asset metadata, tags, links, comments, subscriptions, database get, list and update                                                                                                        | Work as before. The asset and database answers carry `bucketStatus: "disconnected"`.                                                                        |
| List files, file info, download, stream, upload, create folder, copy, move, archive or delete a file, file versions, set primary file, Download as Zip, export, asset create in a database on the registration | Answer `409` with the message "The storage bucket of this asset is not connected to this deployment."                                                       |
| Archive, unarchive and permanently delete an asset                                                                                                                                                             | Answer `409`. Nothing is changed in the bucket or in the asset record.                                                                                      |
| Execute a workflow on the asset, or write its outputs                                                                                                                                                          | Execute answers `409` before any execution row or lock is written. A run that started before the disconnect fails at its output step with the same message. |
| New database on the registration, or moving a database onto it                                                                                                                                                 | Refused with `Bucket ID not found or not available`.                                                                                                        |

The `409` comes after authorization: a caller who may not use the asset gets the usual `403` or `404` and learns nothing about the bucket. `GET /buckets` still lists active registrations only; add `showDisconnected=true` to list the disconnected ones too (each still under the per-row `bucket` permission check).

**Reconnect.** Add the bucket back to `app.assetBuckets.externalAssetBuckets` with the same bucket and the same prefix (any spelling that gives the same canonical prefix), then deploy. The registration keeps its `bucketId` and loses the flag, the notifications, sync queues and grants are created again, and the assets answer normally. A file written to the bucket while it was disconnected raised no event that VAMS received, so it is not in the search index and has no file version record until you run a reindex: set `app.openSearch.reindexOnCdkDeploy` to `true` for one deployment (see the [configuration reference](configuration-reference.md)), and run the `fileVersionHistoryBackfill` step of the [migration](update-the-solution.md) to record the versions written directly into the bucket. A registration that would overlap another stored registration of the same bucket is refused by the overlap check below.

**Way out.** To delete a database whose assets sit on a disconnected registration, reconnect the bucket, archive or permanently delete the assets, delete the database, and then remove the bucket from the configuration. There is no records-only retire action.

After an upgrade, the migration step `bucketsAndAssetLifecycleReport` lists the disconnected registrations with their databases and asset counts. See [Update the solution](update-the-solution.md).

**A registration added at run time.** The same `409` answers for an asset on a bucket registered at run time (Bucket Management, `vamscli bucket register` or `POST /buckets/register`) whose registration is not active. A **pending** or **disabled** registration is connected again by enabling it: **Enable** on the Bucket Management page, `vamscli bucket enable -b <bucketId>`, or `PUT /buckets/{bucketId}` with `status` `active`, after a validation of its current settings passed (see [Validating a bucket registered at run time](#validating-a-bucket-registered-at-run-time)). A **deleted** registration that held assets is kept as disconnected: register the same bucket and prefix again to bring it back with the same `bucketId`, then validate and enable it. The configuration is not involved in either case.

## Overlapping bucket registrations

A registration stays in the S3 Asset Buckets table after its entry leaves the configuration (it is **retired**, reported as **disconnected**), so the assets and databases that name its `bucketId` keep resolving. Their files stay under its prefix. A new registration whose prefix equals or nests with that prefix would cover the same objects, and a file would have two owners.

The deployment therefore checks every registration it makes active (a bucket and prefix with no stored row, or a retired registration configured again) against the stored rows of the same bucket that the configuration does not include: retired rows, rows the same deployment retires, and rows registered at run time. Prefixes are compared with one trailing `/`, and the bucket root (`/`) overlaps every prefix; a run-time registration is compared by the S3 keys it covers, so `/assets/` and `assets/` are one location. A run-time registration of exactly the configured bucket and prefix is not an overlap: the deployment adopts it (see [Moving a registration between run time and the configuration](#moving-a-registration-between-run-time-and-the-configuration)). On an overlap the deployment fails before it writes any row, with a message such as:

```text
Configuration Error: bucket my-bucket cannot be registered under the prefix assets/team1/: it overlaps the prefix assets/ of the stored registration 1a2b... (retired), and two registrations of one bucket cannot hold the same objects. Choose a prefix that does not overlap assets/, or configure assets/ again in place of this entry.
```

The stack update rolls back. A registration that already has an active row is not refused, and neither is a rollback to the previous configuration, so an overlap already stored (for example a prefix moved inside an earlier one while the earlier row stayed active) blocks neither the upgrade nor its rollback. The deployment tells a rollback from the CloudFormation status of the stack (an update rollback in progress), not from when the template was synthesized, so every forward deployment is checked, including one of an assembly synthesized before the stack's last deployment. If the status cannot be read, the check runs. If a rollback then ends in `UPDATE_ROLLBACK_FAILED` with the overlap message from `PopulateS3AssetBucketsTable` because that status read failed, run `aws cloudformation continue-update-rollback --stack-name <CORE_STACK_NAME> --region <REGION>` on the core stack (not the nested storage stack), skipping no resources: the rollback runs again and the status is read again. The deployment logs each such overlap as a warning in the `PopulateS3AssetBucketsTable` function's log group; review the assets of the stored registration it names.

To deploy:

-   **Choose a prefix that does not overlap** the stored one, for example `team1/` instead of `assets/team1/`.
-   **Register the stored prefix again** in place of the new entry. The registration keeps its `bucketId`, so its assets and databases are connected again.
-   **Remove the stored row** only when nothing uses it: no database names it as `defaultBucketId` (`vamscli database list --json-output`) and no asset row names its `bucketId` (query the asset table's `BucketIdGSI` index for it). Take an on-demand backup of the S3 Asset Buckets table first; removing the row cannot be undone, and an asset that still names it no longer resolves.

## Before you register a bucket at run time

A registration passes its first validation run when the bucket is ready for it. Prepare the bucket first; the check each item satisfies is in brackets, and [Validating a bucket registered at run time](#validating-a-bucket-registered-at-run-time) says what each check tests.

1.  The bucket is in the deployment account, and in the deployment Region or a Region of `app.assetBuckets.runtimeRegistration.regions` (`ownerAndRegion`).
2.  Versioning is enabled (`versioning`).
3.  Default encryption is SSE-S3, the AWS managed key `aws/s3`, or a customer managed key of the deployment account in the bucket's Region. For a customer managed key, name it as the registration's KMS key (`encryption`).
4.  The bucket policy does not make the bucket public (`notPublic`), and the bucket's Object Lock configuration sets no default retention (`probeReadWrite`).
5.  The prefix holds no object yet, or you know the layout of what it holds and set `assetLayout` when you register (`layout`; see [Registering a bucket that already holds data](#registering-a-bucket-that-already-holds-data)).
6.  The bucket and prefix overlap no other registration and are not in the deployment configuration (`location`).
7.  You may change the bucket policy, the key policy of a customer managed key, and the bucket's notification and CORS settings. After you register, you apply the generated access policy, turn on Amazon EventBridge notifications and add the CORS rule ([Access for buckets registered at run time](#access-for-buckets-registered-at-run-time); `probeReadWrite`, `prefixScope`, `canaryDenied`, `events`, `cors`, `bucketPolicy`).
8.  The upload staging lifecycle rules of [Step 6](#step-6-configure-lifecycle-rules-for-upload-staging) are on the prefix's `temp-uploads/` folder (no check), and server access logging is on (`accessLogging`, advisory).
9.  With pre-created roles (`app.iamRoleConfig.useCustomVamsStackRoles`), every role carries the tags the synthesis lists for it in `cdk.out/vams-iam-role-bundle.json` (`roles[].tags`; see rule 3 of [Rules for the IAM team](precreated-iam-roles.md#rules-for-the-iam-team) and **Pre-created roles** under [Access for buckets registered at run time](#access-for-buckets-registered-at-run-time)). A validation run tests only the validation function's own role, whose missing tags fail `probeReadWrite`; check the other roles with `vams-iam-roles audit` or `aws iam list-role-tags`.
10. A service control policy reserves the `vams:` tag keys for the principals that deploy VAMS (no check; see [The tagging risk and how to limit it](#the-tagging-risk-and-how-to-limit-it)).

A bucket of another AWS account cannot be registered at run time. Every call of a run-time registration names the deployment account as the bucket owner, so such a registration fails `ownerAndRegion` and cannot be enabled, and a bucket the deployment configuration names with another `bucketAccountId` is refused when you register it. Access across accounts also needs an identity grant on the deployment's roles, which only a deploy writes ([Access for buckets registered at run time](#access-for-buckets-registered-at-run-time)). Set up a bucket of another account by hand in that account ([Step 1](#step-1-configure-the-s3-bucket-policy) to [Step 4](#step-4-configure-cross-account-iam-conditional)), add it to `app.assetBuckets.externalAssetBuckets` with its `bucketAccountId`, and deploy ([Step 5](#step-5-update-vams-configuration-and-deploy)).

## How files of a bucket registered at run time reach VAMS

```mermaid
graph LR
    subgraph "Another Region of runtimeRegistration.regions"
        BucketB["Run-time bucket<br/>Amazon EventBridge on"]
        BusB["Default event bus"]
        Fwd["Per-Region stack:<br/>forwarding rules and role"]
    end

    subgraph "Deployment Region"
        BucketA["Run-time bucket<br/>Amazon EventBridge on"]
        BusA["Default event bus"]
        Rules["Run-time ingest rules<br/>Object Created, Object Deleted"]
        RulesFn["Rules function<br/>hourly and after each status change"]
        Queues["Bucket sync queues<br/>created, deleted"]
        Sync["Bucket sync functions<br/>access tags vams:assetBucketsRead/Write"]
        DDB["Amazon DynamoDB<br/>bucket registrations, databases, assets"]
        Indexers["File indexer topic<br/>asset.file.uploaded event"]
    end

    BucketA -->|"object events"| BusA
    BucketB -->|"object events"| BusB
    BusB --> Fwd
    Fwd -->|"PutEvents"| BusA
    BusA --> Rules
    Rules --> Queues
    Queues --> Sync
    Sync -->|"create and update assets"| DDB
    Sync -->|"forward each file"| Indexers
    Sync -.->|"read and tag files: bucket policy admits the access tags"| BucketA
    Sync -.->|"read and tag files: bucket policy admits the access tags"| BucketB
    RulesFn -.->|"read the registrations"| DDB
    RulesFn -.->|"write the bucket names"| Rules
    RulesFn -.->|"write the bucket names"| Fwd
```

1.  The bucket's administrator turns on Amazon EventBridge notifications for the bucket. Amazon S3 then sends every Object Created and Object Deleted event of the bucket to the default event bus of the bucket's Region. VAMS adds no notification configuration to a run-time bucket.
2.  For a bucket in another Region of `app.assetBuckets.runtimeRegistration.regions`, that Region's per-Region stack (see [The per-Region notification stack](#the-per-region-notification-stack)) holds forwarding rule pairs on its default event bus. They send the events through a role that only Amazon EventBridge acting for those rules of the account can use, and that may only put events on the deployment Region's default event bus.
3.  In the deployment Region, the run-time ingest rules, pairs of Object Created and Object Deleted rules, match the events of the registered buckets and send them to the two bucket sync queues. The rules function keeps every rule's bucket list, in every listed Region, in step with the registrations that are `pending` (so a validation's test object arrives), `active` or `disabled`; it runs every hour and after each status change, and a rule with no bucket lists a name no bucket can have. The rules belong to the deployment: the function never creates or deletes one.
4.  Bucket sync turns each event into the message a configured bucket's topic delivers. It drops the records of a registration that is not `active` (counted, with the reason), records a validation's test object on the registration, and for any other file applies the registration's direct-write settings (see [Bucket entry format](#bucket-entry-format)): it adds the file to the asset whose folder holds it, or creates the asset (and, with `autoCreateDatabases`, the database), tags the version, and forwards the file to the file indexer topic and the `asset.file.uploaded` event, as for a configured bucket.
5.  No VAMS role has an identity grant on a run-time bucket. The generated bucket policy (below) admits the deployment's roles by their access tags, `vams:stackname` with `vams:assetBucketsRead` or `vams:assetBucketsWrite`, in the deployment account, so bucket sync, the API functions and the pipelines reach the bucket only through it.

## Access for buckets registered at run time

Run-time registration is for buckets of the deployment account: a bucket whose configuration entry names another `bucketAccountId` is refused (`This bucket is configured as owned by another account; ...`), and calls to a bucket with both a configured prefix and a run-time prefix carry the owner the configuration names, or the deployment account when it names none. A bucket registered at run time gets no identity grant: VAMS writes no IAM at run time. The bucket's own policy admits the deployment's roles by their tags, together with the account (`aws:PrincipalAccount`). That is enough within one account only: a bucket of another account also needs an identity grant in the deployment account, so it goes in the deployment configuration ([Before you register a bucket at run time](#before-you-register-a-bucket-at-run-time)). With `app.assetBuckets.runtimeRegistration.enabled`, the deployment tags every role that reaches the asset buckets:

| Tag                      | Value                 | Carried by                                                                                                                                                                                                                                                                                                                                                                       |
| ------------------------ | --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `vams:stackname`         | the core stack's name | every resource of the core stack and its nested stacks (with or without the setting)                                                                                                                                                                                                                                                                                             |
| `vams:assetBucketsRead`  | `true`                | every role that reads asset files: the API functions, the indexers, compliance, the workflow functions and state machines, the run-time pipeline functions, every pipeline function and container role (AWS Batch and Amazon ECS task roles, the Amazon Bedrock AgentCore runtime role, the RapidPipeline EKS service account role) and every add-on role that reads asset files |
| `vams:assetBucketsWrite` | `true`                | the roles that write asset locations: uploads, the file operations (create, delete, move, copy, versions, ingest), the large object copy and the two functions that stop it, bucket sync, the step that copies pipeline outputs into the asset, and the validation function                                                                                                      |

A pipeline writes only its run area in the VAMS default bucket, which is never a run-time bucket, so pipeline roles carry the read tag only. No access tag is on the Amazon ECS execution roles (the ECS agent pulls images and writes logs with them), the deploy-time roles (the table populator, the AWS CDK notification handler), the roles that use only the default bucket's run area (such as the GenAI asset summary and an add-on pipeline's last step), the validation canary role and the rules reconcile function's role (its one Amazon S3 read, the bucket's notification setting, is allowed by the `VamsRulesInspect` statement, which names the role). Without the setting no role carries an access tag. Check a role with:

**Add-ons.** An add-on that needs more than read or write on the registered prefix, for example write access to one folder of each prefix, adds statements to the generated bucket policy (and the key policy, with a customer-managed key) whose Sids start with `Vams` and the add-on's name, and tags its roles with an `vams:assetBuckets<Name>` key of its own. The statements appear only while the add-on is enabled, name the registered prefix and the add-on's folder in every resource, and never grant `s3:DeleteObject`. After you enable such an add-on, apply the regenerated policies again: until you do, the bucket's validation reports the bucket policy as missing statements (a warning). A deployment with no such add-on generates the same policy as before. The service control policy advice below covers every `vams:` tag key, the add-on's included.

```bash
aws iam list-role-tags --role-name <role name>
```

**Pre-created roles** (`app.iamRoleConfig.useCustomVamsStackRoles`). AWS CDK creates no role, so its tags reach none. The synth lists the tags each role must carry in `cdk.out/vams-iam-role-bundle.json` (`roles[].tags`), `vams-iam-roles plan` copies them into the plan, and `apply` sets them on the roles it creates and adds them to roles that exist (see [IAM roles tool](precreated-iam-roles-tool.md)). `apply` never removes a tag: when a role loses an access tag in a new release, remove it with `aws iam untag-role`. Roles you create another way need the same tags. `getConfig()` warns when the setting is on with pre-created roles.

**Upload staging.** An upload into a registration added at run time stages under `<baseAssetsPrefix>temp-uploads/` in that bucket, as for a configured external bucket. VAMS adds no lifecycle rule to the bucket, and neither the generated access policy nor a validation run covers one, so add the two rules of [Step 6: Configure lifecycle rules for upload staging](#step-6-configure-lifecycle-rules-for-upload-staging) for that prefix. Without them the parts of an abandoned multipart upload and the staged objects of an upload that is never completed stay in the bucket.

**Roles outside the deployment.** VAMS grants nothing on a run-time bucket to an external pipeline that runs under its own role in the deployment account (an AWS Lambda function, an AWS Deadline Cloud queue role, a job registered as a sub-process). Give it access in one of two ways:

-   **Tag the role** with `vams:stackname` (the core stack's name) and `vams:assetBucketsRead`, and add `vams:assetBucketsWrite` only when the role itself writes into a run-time bucket (VAMS pipelines write their outputs to the run area of the VAMS default bucket, which needs no tag). The tags admit the role to every run-time bucket of the deployment, under every registered prefix, as they admit the deployment's own roles. The role's name must also match the `aws:PrincipalArn` pattern of the generated statements: with `IamRoleNamePrefix` set and roles that VAMS creates, the name starts with that prefix, and with a name condition of your own ([The tagging risk and how to limit it](#the-tagging-risk-and-how-to-limit-it)), the name matches it. When a service control policy reserves the `vams:` keys, the principal that tags the role must be one it allows. The synthesis does not list such a role, so `vams-iam-roles` does not tag it.
-   **Add a statement for the role** to the run-time bucket's policy, with the role's ARN as the principal and only the registration's prefix and the actions the role needs. It covers that one bucket, and it counts toward the bucket policy's size limit (see [The generated access policy](#the-generated-access-policy)). With a customer managed key, also add a key-policy statement for the role (`kms:Decrypt`, and `kms:GenerateDataKey*` when it writes, with `kms:ViaService` for Amazon S3 in the bucket's Region), as `VamsKeyRead` and `VamsKeyWrite` do for the tags.

### The generated access policy

VAMS generates what the bucket's administrator applies for each run-time registration. `GET /buckets/{bucketId}/accessPolicy` answers it (your role needs `PUT` on the registration's `bucket` object, as for the other setup routes), and the answer of `POST /buckets/register` carries it as `accessPolicy`. The answer holds four parts: the bucket policy, the key-policy statements, the Amazon EventBridge step and the CORS rule. Apply all four before you validate. See [Databases API](../api/databases.md#get-the-access-policy-of-a-registration) for the fields.

**Bucket policy.** Each statement's `Sid` starts with `Vams`. The prefix statements of a registration (`VamsList`, `VamsReadObjects`, `VamsWriteObjects`, `VamsDenyPresignedUrlOutsideAllowedNetworks` and `VamsAdditional`) end with a short hash of the deployment, bucket and prefix, and belong to that registration only. The bucket statements end with a short hash of the deployment and bucket (`VamsBucketRead`, `VamsValidationInspect`, `VamsRulesInspect`) or with none (`VamsDenyInsecureTransport`): every registration of the bucket shares them, as it shares the CORS rule. So the statements of two registrations of one bucket, or of two deployments, merge into one policy without a clash, and you can find them again to update or remove them.

| Statement                                     | Grants                                                                                                                                                                                                              | To                                                       |
| --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| `VamsDenyInsecureTransport`                   | Denies every request without TLS on the whole bucket                                                                                                                                                                | everyone                                                 |
| `VamsList<hash>`                              | `s3:ListBucket` and `s3:ListBucketVersions` with `StringLike` `s3:prefix` `"<prefix>*"` (no condition for a registration of the bucket root)                                                                        | the read tag                                             |
| `VamsBucketRead<bucket hash>`                 | `s3:GetBucketLocation` and `s3:ListBucketMultipartUploads` on the bucket                                                                                                                                            | the read tag                                             |
| `VamsReadObjects<hash>`                       | `s3:GetObject`, `s3:GetObjectVersion`, `s3:GetObjectTagging`, `s3:GetObjectVersionTagging` on `<prefix>*`                                                                                                           | the read tag                                             |
| `VamsWriteObjects<hash>`                      | `s3:PutObject`, `s3:PutObjectTagging`, `s3:PutObjectVersionTagging`, `s3:DeleteObject`, `s3:DeleteObjectVersion`, `s3:AbortMultipartUpload`, `s3:ListMultipartUploadParts` on `<prefix>*`                           | the write tag                                            |
| `VamsValidationInspect<bucket hash>`          | The bucket settings the validation reads (location, versioning, encryption, policy status, notifications, CORS, logging, Object Lock configuration, and the bucket policy)                                          | the validation function's role (`aws:PrincipalArn`)      |
| `VamsRulesInspect<bucket hash>`               | `s3:GetBucketNotification`: the hourly rules check reports a bucket that stopped sending events                                                                                                                     | the rules reconcile function's role (`aws:PrincipalArn`) |
| `VamsDenyPresignedUrlOutsideAllowedNetworks…` | With `app.assetBuckets.presignedUrlNetworkRestrictions`: the presigned-URL network deny VAMS puts on the buckets it owns (see [3c](#3c-restricting-presigned-urls-by-network-optional)), on the registration's keys | presigned requests from outside the allowed networks     |
| `VamsAdditional<hash>`                        | With `infra/config/policy/s3AdditionalBucketPolicyConfig.json`: that statement, on the bucket and the registration's keys (left out, and the answer says so, when it is longer than 1,500 characters)               | as the statement says                                    |

Every grant uses `Principal "*"` with `StringEquals` `aws:PrincipalAccount` (the deployment account) and `aws:PrincipalTag/vams:stackname` (the core stack's name). A tag grant adds the read or the write tag and `ArnLike` `aws:PrincipalArn` `arn:<partition>:iam::<account>:role/*`, so it admits the account's roles and their sessions (every VAMS caller, presigned URLs included, is one), never an IAM user that tags itself. When `IamRoleNamePrefix` is set in `infra/cdk.json`, the pattern is `role/<IamRoleNamePrefix>*`. With pre-created roles it stays `role/*`, because you choose those names; add your own condition if you name them by a pattern. The two bucket settings statements match each role's ARN as a condition rather than as the principal, so they keep working when a deployment replaces the role. No statement grants `s3:PutObjectAcl`: an upload with `bucket-owner-full-control` needs none.

To apply it, read the bucket policy, add the statements of `bucketPolicy.Statement` to its `Statement` list (replace an older copy with the same `Sid`), and write it back (`bucketPolicySteps` gives the commands; the read step saves the policy document itself with `--query Policy --output text`, because `get-bucket-policy` prints it as a string inside `{"Policy": ...}`, which `put-bucket-policy` refuses). A bucket policy holds at most 20 KB. The answer gives the generated statements' compact size (`bucketPolicySizeBytes`, about 3 KB) and whether it fits on its own (`bucketPolicyFits`). The statements of every registration and of your own policy must fit together.

**Key policy.** For a registration that names a customer managed key, `keyPolicyStatements` holds two statements for the key's policy: `kms:Decrypt` for the read tag and `kms:GenerateDataKey*` for the write tag. Each carries `kms:CallerAccount` (the deployment account), `kms:ViaService` `s3.<bucket Region>.amazonaws.com` (the name in every partition) and the same tag and role name conditions. A role that writes carries the read tag too, so it gets both actions. The statements carry no `kms:EncryptionContext:aws:s3:arn` condition. Its value is the bucket ARN with S3 Bucket Keys and the object ARN without them, and a wrong form refuses every read; the account, service and tag conditions keep the statements to this deployment's calls through Amazon S3. Nothing in them names the bucket or the prefix, so their `Sid`s (`VamsKeyRead<key hash>`, `VamsKeyWrite<key hash>`) end with a short hash of the deployment, the key and the Region: every registration of the deployment on the key gets the same two statements, and the key policy holds one pair however many registrations use the key (an AWS KMS key policy holds at most 32 KB). Add the statements to the key policy (`keyPolicySteps`); when another registration on the key added them, they are already in place. The key needs no IAM grant.

**Amazon EventBridge.** Turn on EventBridge notifications: add `"EventBridgeConfiguration": {}` to the bucket's notification configuration. `put-bucket-notification-configuration` replaces the whole configuration, so read the current one first (`get-bucket-notification-configuration`), add the entry and keep every entry it holds (topics, queues, Lambda functions), then write it back. `eventBridge.steps` gives the commands.

**CORS.** `cors.corsRule` allows the deployment's web origin only (never `*`) for `GET`, `PUT` and `HEAD`, and exposes `ETag` (multipart uploads need it) and the range headers the viewers read. `put-bucket-cors` also replaces every rule, so add the rule to the bucket's current rules. A deployment with no web app needs no rule. The validation's `cors` check reads the rule and passes as soon as it is applied, but the web app's presigned requests can fail with a CORS error for a few minutes until the rule takes effect.

**What the generated policy leaves open, by design:**

-   `s3:ListBucketMultipartUploads` cannot be limited to a prefix in a bucket policy (S3 refuses `s3:prefix` on that action). The deployment's read-tagged roles can therefore list the key names of uploads in progress anywhere in the bucket. They cannot read any content.
-   Listing is limited to the prefix, so S3 refuses the deployment a `HeadBucket` on the bucket (the request carries no prefix). VAMS does not need it for a run-time registration. The only effect is that, after an access error, VAMS logs that a grant may be missing rather than which owner the bucket has. A `HeadObject` on a missing key still answers 404.
-   Disabling or deleting a registration stops VAMS from using the bucket. The bucket policy keeps the access until you remove that registration's prefix statements. Keep the bucket statements and the CORS rule while another registration of the bucket remains: its validation and large copies need `VamsBucketRead`, and the bucket keeps its TLS deny. Remove them with the bucket's last registration. Keep the key-policy statements while another registration of the deployment on the same key is pending, active or disabled, and remove them with the last one.

Validation compares the bucket's policy with the generated statements (`bucketPolicy`, advisory), and checks that a role without the deployment's tags can neither read nor write under the prefix (`canaryDenied`).

### The tagging risk and how to limit it

The bucket policy trusts the tags. Any principal of the account that may tag a role (`iam:TagRole`) or pass session tags (`sts:TagSession`) with `vams:stackname` and an access tag gets the same access to run-time buckets as the deployment's roles; an untagged role that assumes a session with those session tags is admitted too. Limit who can set these tags:

-   **Reserve the `vams:` tag keys with a service control policy.** Deny `iam:CreateRole`, `iam:TagRole`, `iam:UntagRole` and `sts:TagSession` when `aws:TagKeys` contains a `vams:` key (`ForAnyValue:StringLike`), except for the principals that deploy VAMS (the AWS CDK deployment role, and the role that runs `vams-iam-roles apply` with pre-created roles). A role can get its tags when it is created: the IAM entry of the [Service Authorization Reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_awsidentityandaccessmanagementiam.html) lists `iam:CreateRole` and `iam:TagRole` as the actions the `CreateRole` operation authorizes, and `iam:CreateRole` takes the `aws:TagKeys` condition key, so naming `iam:CreateRole` in the same statement also refuses a role created with a `vams:` tag.
-   **Name the deployment's roles in the bucket policy.** Set `IamRoleNamePrefix` in `infra/cdk.json`: the generated statements then carry `ArnLike` `aws:PrincipalArn` `arn:<partition>:iam::<account>:role/<IamRoleNamePrefix>*`, so a tagged role of another name is refused. With pre-created roles the generated statements keep `role/*`, because VAMS does not choose those names; add the condition yourself. Give the roles of `iamRoleConfig.json` one name prefix (the roles `vams-iam-roles` creates are named `<name prefix>-<12 hex characters>`, plus `-<suffix>` with `--name-suffix`; the prefix comes from `--name-prefix`, `vams-pcr` by default), and before you apply the statements, change `role/*` to `role/<name prefix>-*` in each one that carries the tag conditions: the statements whose `Sid` starts with `VamsList`, `VamsBucketRead`, `VamsReadObjects` or `VamsWriteObjects` in the bucket policy, and with `VamsKeyRead` or `VamsKeyWrite` in the key policy. The generated steps replace an older copy of a statement with the same `Sid`, so every later apply (a new registration of the bucket or on the key, or the policy of a registration applied again) puts `role/*` back into the shared `VamsBucketRead` and key statements and into the registration's own statements: make the change again each time you apply generated statements. The advisory `bucketPolicy` check looks for the statements as VAMS generates them, so it warns while the condition is in place, also when no statement is missing, and a pass means the condition is gone. Check the six statements by hand instead. A name condition has two limits:
    -   **It admits every role of a matching name.** `aws:PrincipalArn` compares the role's ARN, not its unique ID, so a role that is deleted and created again with the same name, and any new role whose name matches the pattern, passes it ([IAM role principals](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_elements_principal.html#principal-roles)). Reserve the names too: in the same service control policy, deny `iam:CreateRole` on `role/<name prefix>-*` except for the principals that deploy VAMS.
    -   **A list of names does not fit.** Naming each role's ARN instead of one pattern puts the whole list into each of those statements, in the statements of every registration, and a bucket policy holds at most 20 KB for the statements of every registration and your own together (see [The generated access policy](#the-generated-access-policy)). Use one pattern.
-   **Alarm on tag changes.** An AWS CloudTrail trail with an Amazon CloudWatch metric filter on `TagRole`, `UntagRole` and `TagSession` events whose request names a `vams:` key shows any change.
-   **A permissions boundary limits this access only with an explicit deny.** The bucket policy grants the access to the role itself, so a boundary that only leaves Amazon S3 out does not cap it; a boundary that denies `s3:*` on the bucket does.

## Validating a bucket registered at run time

`POST /buckets/{bucketId}/validate` runs the checks below against the bucket and prefix of a run-time registration, and `GET /buckets/{bucketId}` shows the result. From the command line, `vamscli bucket validate -b <bucketId> --wait` starts a run, waits for it and prints each check, and `vamscli bucket enable -b <bucketId>` enables the registration (see [Bucket commands](../cli/commands/bucket.md)); the MCP server's `validate_bucket` and `get_bucket` tools do the same for an agent. A registration is enabled only after a run of its current settings passed in the last 24 hours. Every reason is a fixed text: no policy, CORS rule or object content is shown. The validation function holds no Amazon S3 permission of its own: it reaches the bucket through the bucket policy that admits the deployment's access tags and its own role, so most failures on a new bucket mean that policy is not in place yet.

The Validate dialog and the register wizard's Validate step put an information control beside each check's name with a short form of the table's **What it verifies** and **How to pass** columns, and `vamscli bucket validate --wait` and `vamscli bucket get` print the **How to pass** text (`To pass: ...`) under a failed or warned check.

### How a validation run works

```mermaid
sequenceDiagram
    participant Client as Web app or vamscli
    participant API as Bucket routes (API)
    participant DDB as Amazon DynamoDB<br/>S3 asset buckets table
    participant Fn as Validation function
    participant S3 as Run-time bucket
    participant Canary as Canary role
    participant EB as Amazon EventBridge<br/>run-time ingest
    participant Sync as Bucket sync

    Client->>API: POST /buckets/{bucketId}/validate
    API->>DDB: Store the run as running (runId, settings it checks)
    API->>Fn: Start the run (asynchronous invoke)
    API-->>Client: 202 with runId
    Fn->>S3: Read owner and Region, versioning, encryption, policy status, list the prefix (ExpectedBucketOwner)
    Fn->>S3: Read Object Lock, write the test object, read it back, list it
    Fn->>S3: List outside the prefix (refused)
    Fn->>Canary: Assume the canary role
    Canary->>S3: Read the test object, write a key beside it (both refused)
    S3->>EB: Object Created event of the test object
    EB->>Sync: Event through the bucket sync queue
    Sync->>DDB: Record the event on the registration (validation.probeCreated)
    loop Up to 90 seconds
        Fn->>DDB: Read the registration for the recorded event
    end
    Fn->>S3: Remove every version of the test object (and the canary key)
    Fn->>S3: Read CORS, server access logging and the bucket policy
    Fn->>DDB: Write the result (passed or failed, each check) if the run is still current
    Client->>API: GET /buckets/{bucketId} until the state is not running
    API->>DDB: Read the registration and its validation
```

1.  `POST /buckets/{bucketId}/validate` stores the run on every run-time row of the registration as `running`, with a new `runId` and the settings it checks, and starts the validation function with an asynchronous invoke. It answers `202` at once; a run that Lambda does not accept is stored as `failed` with the one check `start`.
2.  The validation function checks the bucket's owner and Region, versioning, encryption, policy status and, for a registration without an explicit layout, that the prefix is empty, and the overlap of the location (`location`, from the table only). Every Amazon S3 call sends `ExpectedBucketOwner` with the deployment account, so a bucket of another account is refused by Amazon S3 itself. The function has no Amazon S3 permission of its own: the registration's bucket policy admits it by its role ARN (`VamsValidationInspect`) and by the deployment's access tags on its role.
3.  When the owner, layout and location checks passed and the bucket sets no Object Lock default retention, the function writes the test object `<prefix>.vams-validation/<runId>`, reads it back and lists it, and lists a prefix outside the registration, which must be refused (`prefixScope`).
4.  It assumes the canary role, a role of the account with no permission policy and none of the access tags, and tries to read the test object and to write a second key beside it; both must be refused (`canaryDenied`).
5.  The test object's Object Created event travels the run-time ingest path below, like any file. Bucket sync sees that the key is the run's test object, records the event on the registration row (`validation.probeCreated`) and creates no asset. The function reads the row every few seconds for up to 90 seconds (`events`).
6.  It removes every version and delete marker of the test object and the canary key, also when a check failed, and reads the CORS rules, the server access logging setting and the bucket policy (`cors`, `accessLogging`, `bucketPolicy`).
7.  It writes the result, `passed` or `failed` with each check, on the registration's rows, only while the run is still the row's current one, so a newer run is never overwritten. The web app and `vamscli bucket validate --wait` read `GET /buckets/{bucketId}` until the state is no longer `running`.

### The checks

| Check (as the web and CLI name it)     | What it verifies                                                                                                                                                                                                                                                                           | A failure means                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | How to pass                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| -------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ownerAndRegion` (Owner and Region)    | Amazon S3 answers the bucket's location for the deployment account (every call of the run sends `ExpectedBucketOwner` with that account), and the location is the Region the registration names                                                                                            | The bucket does not exist, belongs to another account, is in another Region, or its policy does not admit the deployment                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           | Register a bucket of the deployment account with its own Region (delete the registration and register it again to change the Region), and apply the registration's access policy: its `VamsValidationInspect` statement lets the validation read the bucket's Region. A bucket of another account cannot be registered at run time; add it to the deployment configuration                                                                                                                                                                                                                                            |
| `versioning` (Versioning)              | The bucket's versioning status is `Enabled`                                                                                                                                                                                                                                                | Versioning is off or suspended                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | In the Amazon S3 console: the bucket's **Properties**, **Bucket Versioning**, **Enable**; or turn versioning on (`aws s3api put-bucket-versioning --versioning-configuration Status=Enabled`)                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `encryption` (Encryption)              | The bucket has a default encryption rule. When the registration names `bucketKmsKeyArn`, the default is SSE-KMS with that key; when it names none, the default is SSE-S3 or the AWS managed key `aws/s3`                                                                                   | No default encryption, SSE-KMS with another key than `bucketKmsKeyArn`, or a customer managed key while the registration names none (the reason names the key id)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | In the bucket's **Properties**, **Default encryption**: set default encryption; with a customer managed key, use the key the registration names or change `bucketKmsKeyArn`. A bucket that already encrypts with a customer managed key needs that key as the registration's KMS key (**Edit settings** in Bucket Management, or `vamscli bucket update`), so the access policy includes its key-policy statements                                                                                                                                                                                                    |
| `notPublic` (Not public)               | Amazon S3's policy status of the bucket says its bucket policy does not make it public (a bucket with no policy passes)                                                                                                                                                                    | The bucket policy makes the bucket public                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | In the bucket's **Permissions**: remove the statements that grant access to everyone, and keep S3 Block Public Access on                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `layout` (Layout)                      | For a registration made without an `assetLayout` that was never enabled or brought back, the prefix holds no object version and no delete marker (the `.vams-validation/` folder of an earlier run aside). Runs before any test object is written                                          | The prefix holds objects, older versions or delete markers, and the registration was made without an `assetLayout` and was never enabled (a registration that was enabled before, or brought back, keeps its stored layout and passes); or the bucket policy does not let the deployment list object versions under the prefix                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | Delete the registration and register it again with an explicit `assetLayout` that matches the data (see [Choosing a layout](#choosing-a-layout)). For a refused listing, apply the registration's access policy: its `VamsList` statement in the bucket policy                                                                                                                                                                                                                                                                                                                                                        |
| `probeReadWrite` (Read and write test) | The bucket's Object Lock configuration sets no default retention; then a test object `<prefix>.vams-validation/<runId>` is written with a SHA-256 checksum, read back and compared, listed, and at the end every version and delete marker of it is removed, also when a later check fails | The test object could not be written, read, listed or removed. The reason names the first step that failed and the statements of the registration's access policy it needs, and says when a test object was left behind. A bucket whose S3 Object Lock configuration sets a default retention fails here before anything is written (`Object Lock default retention is on; ...`): VAMS could not remove its test object, so such a bucket cannot be validated or registered at run time. When the configuration cannot be read, nothing is written either: a refused read fails with `The bucket policy does not let this deployment read the Object Lock configuration, so no test object was written; ...`, which names the `VamsValidationInspect` statement and `s3:GetBucketObjectLockConfiguration`, and a throttled or failed read with `The bucket's Object Lock configuration could not be read, so no test object was written; run the validation again` | Apply the registration's access policy: its `VamsWriteObjects`, `VamsReadObjects` and `VamsList` statements in the bucket policy and, with a customer managed key, its `VamsKeyWrite` and `VamsKeyRead` statements in the key policy. Delete a test object the run left under `<prefix>.vams-validation/`. For a refused Object Lock read, apply the access policy again: its `VamsValidationInspect` statement includes `s3:GetBucketObjectLockConfiguration`; for a throttled or failed read, run the validation again                                                                                              |
| `prefixScope` (Prefix scope)           | Listing a prefix outside the registration (`.vams-validation-outside/`) is refused. A registration of the whole bucket passes                                                                                                                                                              | The deployment's roles may list keys outside the registered prefix                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | Limit the bucket policy's list statement to the prefix (`s3:prefix`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `canaryDenied` (Untagged role refused) | Under the canary role (no permission policy, none of the deployment's access tags, trusted only by the validation function's role), reading the test object and writing a second key beside it are both refused                                                                            | A role of the account with no permissions and none of the deployment's access tags could read the test object, or write a second key beside it                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | A bucket or key policy statement admits every principal of the account; add the deployment's access-tag conditions to it, or remove it                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `events` (Events)                      | The bucket's notification configuration has Amazon EventBridge on, and bucket sync records the test object's Object Created event on the registration within 90 seconds                                                                                                                    | EventBridge notifications are off, or the test object's event did not reach VAMS within 90 seconds                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | In the bucket's **Properties**, **Event notifications**, set **Amazon EventBridge** to **On**; or turn on Amazon EventBridge for the bucket (`aws s3api put-bucket-notification-configuration` with `"EventBridgeConfiguration": {}`), keep the deployment's run-time ingest rules in place, and validate again. For a bucket in another Region, that Region must be listed in `app.assetBuckets.runtimeRegistration.regions`: its per-Region stack holds the rules that forward the events (see [How files of a bucket registered at run time reach VAMS](#how-files-of-a-bucket-registered-at-run-time-reach-vams)) |
| `cors` (CORS)                          | A CORS rule allows the deployment's web origin for `GET`, `PUT` and `HEAD` and exposes `ETag`. A deployment without a web app passes                                                                                                                                                       | No CORS rule allows the web app's origin for `GET`, `PUT` and `HEAD` with `ETag` exposed                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           | In the bucket's **Permissions**, **Cross-origin resource sharing (CORS)**: apply the CORS rule of [Step 2](#step-2-configure-cors) with the deployment's web origin. A rule that allows every origin (`*`) is reported `warn` ("A CORS rule allows every origin; list the VAMS web origin"): replace `*` with the web origin                                                                                                                                                                                                                                                                                          |
| `location` (Location)                  | No other registration of the bucket overlaps the prefix, the location is not an entry of the deployment configuration, and the bucket is not one VAMS keeps other data in. Evaluated before any object is written                                                                          | The prefix overlaps another registration of the bucket, is in the deployment configuration, or the bucket holds other VAMS data                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | Choose a prefix that does not overlap, change a configured entry through the configuration, and never register the VAMS auxiliary, artefacts, access-log or web buckets                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `accessLogging` (Access logging)       | Advisory: server access logging is on for the bucket                                                                                                                                                                                                                                       | Advisory: server access logging is off (`warn`, the run can still pass)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | In the bucket's **Properties**, **Server access logging**: turn on server access logging to keep a record of the requests the bucket serves                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `bucketPolicy` (Bucket policy)         | Advisory: the bucket policy holds every statement VAMS generates for the registration (a statement equal to one counts, whatever its `Sid`)                                                                                                                                                | Advisory (`warn`, the run can still pass): the bucket policy does not hold every statement VAMS generates for the registration, there is none, or it could not be read                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | Compare it with `GET /buckets/{bucketId}/accessPolicy` and add the missing statements; a statement equal to a generated one counts whatever its `Sid`                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |

When `ownerAndRegion` fails (the bucket does not exist, belongs to another account, is in another Region or refuses the deployment), every check that needs the bucket, all but `location`, is reported "Not run because an earlier check failed" (result `notRun`, which is not a failure), and the run calls the bucket no further; fix `ownerAndRegion` first. A check that needs the test object is reported `notRun` when the run could not write one. Only `fail` counts as a failed check. A check whose reason says "try again" could not be completed (for example a throttled call); request another run. Two more check ids appear alone: `start` (Run start), when the run could not be started, and `run` (Validation run), when it stopped on an unexpected error; request another run. `ownerAndRegion` reads the bucket's `LocationConstraint` as Amazon S3 answers it, an empty value as `us-east-1` and `EU` as `eu-west-1`.

When the bucket policy refuses one of the validation's calls, the check's reason says what was refused, then names the statements of the registration's access policy that allow the call and where to find that policy: **Access policy** in Bucket Management, or `vamscli bucket access-policy`. The bucket settings (`ownerAndRegion`, `versioning`, `encryption`, `notPublic`, the Object Lock read of `probeReadWrite`, `events`, `cors`, and the advisory `accessLogging` and `bucketPolicy`) need `VamsValidationInspect`, the `layout` listing needs `VamsList`, and each step of `probeReadWrite` names its own statements. For example, a registration without an `assetLayout` on a bucket whose policy holds none of the registration's statements fails `layout` with "The bucket policy does not let this deployment list object versions under the prefix; apply the registration's access policy (Access policy in Bucket Management, or vamscli bucket access-policy): its VamsList statement in the bucket policy". Apply the policy and validate again. The test object is `<prefix>.vams-validation/<runId>`, and the canary's write goes to `<prefix>.vams-validation/<runId>-canary`; the run removes both and every version and delete marker of them before it ends, and the run-time ingest never turns either into a file. When the bucket policy refuses the deployment the listing or the delete of a test object it wrote, `probeReadWrite` fails and its reason says a test object is left; a write that was refused is reported as a refused write, since nothing was written.

## Disabling a bucket registered at run time

`vamscli bucket disable -b <bucketId>`, **Disable** on the Bucket Management page, or `PUT /buckets/{bucketId}` with `status` `disabled` turns a run-time registration off: VAMS stops using the bucket, its databases and assets answer as disconnected, and nothing in Amazon S3 changes. Files written to the bucket while the registration is disabled are not added to VAMS and stay in the bucket. The same holds once a registration is deleted (`vamscli bucket delete`, `DELETE /buckets/{bucketId}`). A bucket sync function that is already running keeps a registration's state for at most 5 seconds before it reads it again, so a file written in the first seconds after a disable or delete, or one whose event bucket sync was already processing, can still be added. The ingest rules keep listing a disabled registration's bucket, so bucket sync receives each event, drops it and counts it in its `RecordsDropped` metric under the reason `disabled`, with one summary log line per invocation. Enabling the registration again does not add those files; upload them through VAMS, or write them again, once it is active. A file written into an existing asset's folder shows in that asset's file list once the registration is enabled again, because the file list reads the bucket, but it has no metadata and no search entry and starts no workflow.

## Monitoring buckets registered at run time

With run-time registration on, the deployment creates four Amazon CloudWatch alarms for these buckets (see [Alarms](../architecture/aws-resources.md#alarms)). None has an action; add an Amazon SNS action to be notified.

-   `<configuration name>-<app.baseStackName>-<region>-runtimeBucketSyncCreatedDLQ` and `...-runtimeBucketSyncDeletedDLQ`: a file event bucket sync could not process. Redrive the dead-letter queue after fixing the cause.
-   `...-runtimeBucketRulesProblems`: the rules function (hourly, and after each status change; the buckets' event settings on the hourly run only) found buckets whose events do not reach VAMS. Its log names the reason: `eventBridgeOff` (turn Amazon EventBridge notifications on again, see [The generated access policy](#the-generated-access-policy)), `notificationUnreadable` (the bucket policy no longer has the `VamsRulesInspect` statement: apply the access policy again), `regionNotServed` (a bucket in a Region that left `app.assetBuckets.runtimeRegistration.regions`), `overCapacity` (more buckets than `maxBuckets` provides rules for), or `ruleMissing` / `ruleWriteFailed` (an ingest rule was removed or could not be written; deploy again).
-   `...-unreadableIndexerMessages`: a reader of the bucket sync messages skipped a message it could not read. Its log names the reader and the message's shape.

Bucket sync also counts the records it drops in `RecordsDropped` (`VAMS/BucketSync`, by `Reason`), with no alarm: each reason (`pending`, `disabled`, `deleted`, `retired`, `noRegistration` for an object outside every registered prefix of the bucket, the move between the ingest paths, the validation's test object) is a designed outcome.

## Moving a registration between run time and the configuration

A bucket and prefix keep one `bucketId` whichever way they are registered, so the databases and assets on them stay connected when a registration moves.

**From run time into the configuration.** Add an entry to `app.assetBuckets.externalAssetBuckets` with the same bucket and prefix as the run-time registration and deploy. The deployment adopts the registration in any state (pending, active, disabled or deleted): it becomes a registration of the configuration with the same `bucketId`, keeps its stored layout, drops its run-time status and validation, and answers lookups again. The configuration's settings apply from then on (fallback database, KMS key, sync settings), and the deployment creates the grants, notifications and sync queues of the entry. The log of the `PopulateS3AssetBucketsTable` function names each adopted registration with its previous state and warns about any setting the configuration replaced (the custom resource returns the same list as its `AdoptedRegistrations` attribute; the custom resource's reports share CloudFormation's 4,096-byte response, so a long one is shortened, says how many entries it left out, and the log names each), and each adoption is recorded as the audit action `bucketAdoptedByDeployment` by the system user. The bucket policy you added for the run-time registration grants nothing the deployment's grants do not; you may remove it. A rollback adopts nothing, and when the deployment that adopted a registration fails and rolls back (on any resource), the rollback puts the registration back as it was at run time: the same `bucketId`, state, validation, fallback database and KMS key, so its databases and assets stay as they were before the deployment. The custom resource returns those registrations as its `RevertedAdoptions` attribute, and each is recorded as the audit action `bucketAdoptionRolledBack` by the system user. A registration changed after its adoption is left as it is.

**From the configuration to run time.** Remove the entry and deploy: the registration is retired (disconnected). Before you register the same bucket and prefix at run time, prepare the bucket as for any run-time registration (bucket policy, Amazon EventBridge notifications and CORS), because the deployment's grants, topics and queues left with the entry. `POST /buckets/register` on the exact bucket and prefix brings the registration back as a pending run-time registration with its `bucketId`, layout and every stored row of the location (the request may omit `assetLayout`, and may not name another layout or Region). Its assets stay disconnected until it passes validation and is enabled.

**Turning run-time registration off.** With `app.assetBuckets.runtimeRegistration.enabled` set to `false`, a deployment fails before it writes any row while a run-time registration the configuration does not name is active: `Configuration Error: <n> run-time bucket registrations are active and app.assetBuckets.runtimeRegistration.enabled is false.` Disable or delete those registrations first (with the setting still `true`), add their buckets to the configuration, or keep the setting `true`. A rollback and a stack delete are never refused.

The deployment that turns the setting off removes the run-time ingest resources of the core stack, but not the per-Region stack of each Region in `app.assetBuckets.runtimeRegistration.regions`, named `<name>-xregion-<baseStackName>-<region>-<listed Region>` (deployment Region first, as for [the per-Region notification stack](#the-per-region-notification-stack)). The app no longer defines that stack, and `cdk deploy --all` deletes no stack that has left the app, so it stays deployed in its Region with its forwarding rules and their IAM role, and keeps forwarding the events of the buckets its rules last listed to the deployment Region's default event bus. Once the deployment has finished, delete it in each listed Region:

```bash
aws cloudformation delete-stack --region <listed Region> \
    --stack-name <name>-xregion-<baseStackName>-<region>-<listed Region>
```

A listed Region that also holds a bucket of `app.assetBuckets.externalAssetBuckets` keeps its stack in the app: the deployment removes only the run-time rules and their role from it, and there is nothing to delete. Turning the setting on again deploys the stacks again, whether or not you deleted them.

**Removing a Region from `regions`.** A registration stays in the Region it was stored with, and a deployment whose `regions` no longer lists that Region stops serving it. From the next run of the rules reconcile function (every hour, and after each registration change), the deployment Region's rules no longer list the Region's run-time buckets, the function logs `<n> run-time bucket(s) in Region <Region> are in no rule group; their events are not received`, and files written to those buckets directly are no longer added to VAMS. Disable or delete the Region's registrations first, or keep the Region listed. The Region's per-Region stack has left the app as when the setting is turned off: delete it with the command above once the deployment has finished, unless the Region holds a bucket of `app.assetBuckets.externalAssetBuckets`.

## Verification

After deployment, use the following checklist to verify the external bucket integration end to end.

### Cross-account access checklist

1. **Check the S3 Asset Buckets table.** Confirm the external bucket appears in the Amazon DynamoDB S3 Asset Buckets table:

    ```bash
    aws dynamodb scan \
        --table-name <VAMS_STACK_NAME>-S3AssetBucketsStorageTable-<ID> \
        --query "Items[?contains(bucketName.S, '<BUCKET_NAME>')]"
    ```

2. **Test direct Amazon S3 operations.** Verify that VAMS Lambda functions can list, read, and write objects in the external bucket by creating an asset via the VAMS API and confirming the file is stored under the configured prefix.

3. **Test presigned URL generation.** Upload a test file through the VAMS web interface or API and confirm the presigned URL is generated for the external bucket, with the bucket's Region in its host and credential scope. Download the file using the generated URL and verify the content is correct.

4. **Test Amazon S3 event notifications.** Upload a file directly to the external bucket under the configured prefix (bypassing VAMS) and verify it appears in VAMS after the Amazon S3 event notification triggers the sync Lambda function.

5. **Test multipart upload operations.** Upload a file larger than 5 MB through the VAMS web interface to verify multipart upload operations work correctly with the external bucket.

6. **Verify Amazon SNS topic configuration.** Confirm that Amazon S3 event notifications on the external bucket are publishing to the correct VAMS Amazon SNS topic by checking the bucket notification configuration in the AWS Management Console.

## Known limitations for cross-account buckets

Because VAMS imports external buckets by ARN — which carries no account identifier — some behaviors that work transparently for same-account buckets require extra attention or have constraints when the bucket lives in another account:

-   **Configured, not registered at run time.** A bucket of another account is added through `app.assetBuckets.externalAssetBuckets` with `bucketAccountId` and a deploy; run-time registration takes buckets of the deployment account only ([Before you register a bucket at run time](#before-you-register-a-bucket-at-run-time)).
-   **Event notification entries are merged, and the merge depends on a bucket-owner read permission.** VAMS registers its notification entries alongside any that already exist on the bucket rather than replacing the configuration, so a bucket that already publishes events to another consumer — for example an existing data lake ingestion pipeline — keeps those entries. The merge is performed by reading the current configuration and writing it back with the VAMS entries added, which is why the bucket policy must grant `s3:GetBucketNotification` as well as `s3:PutBucketNotification` ([Step 1](#step-1-configure-the-s3-bucket-policy)). If only `s3:PutBucketNotification` is granted, the deployment fails rather than silently discarding the existing entries. See [Event notifications on a shared bucket](#event-notifications-on-a-shared-bucket) for the identity rules that govern which entries VAMS considers its own.
-   **Bucket-level policies are not applied by VAMS.** TLS enforcement and any additional bucket policy statements must be applied by the bucket owner in Account B ([Step 1](#step-1-configure-the-s3-bucket-policy)). VAMS applies these only to buckets it owns.
-   **External KMS access depends on the `bucketKmsKeyArn` field.** When the bucket entry sets `bucketKmsKeyArn`, VAMS grants `kms:Decrypt`, `kms:GenerateDataKey*`, and `kms:DescribeKey` on that key to its Lambda execution roles and pipeline task roles during deployment. The key policy in Account B must still admit the VAMS account ([Step 3a](#3a-external-bucket-cmk-in-account-b-if-the-bucket-uses-sse-kms)) — an IAM grant alone does not cross the account boundary. If you omit `bucketKmsKeyArn`, no grant is generated and KMS-encrypted objects fail with `KMS.AccessDeniedException`; the IAM policy in [Step 4](#step-4-configure-cross-account-iam-conditional) is only for an additional key that the field cannot name.
-   **SNS source-account scoping.** Event notifications from a cross-account bucket publish to VAMS-owned SNS topics. If VAMS uses a CMK, the VAMS key policy must admit the external bucket's account as an S3 notification source ([Step 3b](#3b-vams-owned-cmk-in-account-a-if-usekmscmkencryption-is-enabled)). Delivery failures here are silent — notifications simply do not arrive.
-   **Object ownership on writes.** VAMS writes objects using its Account A execution-role credentials and sets the `bucket-owner-full-control` canned ACL so the bucket owner (Account B) retains control. On a bucket with ACLs enabled, the bucket policy must allow `s3:PutObjectAcl` for this to succeed; on a bucket with Object Ownership set to _Bucket owner enforced_, ownership is automatic and the ACL is a no-op ([object ownership](#object-ownership-cross-account-writes)).
-   **A cross-Region bucket cannot be the default asset bucket; the isolated-subnet pipelines read it through the cross-Region endpoint only, and ModelOps and RapidPipeline do not process it.** Both constraints, the per-Region notification stack, the regional key, the network variations and the per-pipeline support table are described in [Cross-Region buckets](#cross-region-buckets). Cross-Region AWS PrivateLink is available in the commercial partition only, so a restricted-partition deployment sets `app.useGlobalVpc.addCrossRegionS3Endpoints` to `false` and supplies its own path to Amazon S3 in the bucket Region.
-   **Partition must match the deployment.** The external bucket ARN must use the same AWS partition as the VAMS deployment — for example both `arn:aws`, or both `arn:aws-us-gov`. This also keeps `kms:ViaService` conditions resolvable.
-   **Prefixes on a shared bucket must not overlap.** A bucket ARN may be registered under multiple prefixes, but Amazon S3 permits only one notification configuration per bucket, so the prefixes must be mutually non-overlapping (no prefix may be a path-prefix of another, and the bucket root cannot be combined with any other prefix). VAMS merges the registrations into a single notification configuration with one prefix-filtered entry per prefix. The CDK deployment fails validation if it detects overlapping prefixes or inconsistent per-bucket attributes (account, region, KMS key) across entries for the same ARN.

## Troubleshooting

| Issue                                                                                                                                                                                                                           | Possible cause                                                                                                                                                                                         | Resolution                                                                                                                                                                                                                                                     |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| CDK deployment fails with `Access Denied`                                                                                                                                                                                       | Bucket policy not applied before deployment, or scoped too narrowly to exclude CDK custom resource roles.                                                                                              | Apply the bucket policy from [Step 1](#step-1-configure-the-s3-bucket-policy), grant the VAMS account root, and remove any `aws:PrincipalArn` role-prefix condition, then redeploy.                                                                            |
| CDK deployment fails configuring bucket notifications                                                                                                                                                                           | The notification handler role lacks `s3:PutBucketNotification`/`s3:GetBucketNotification` in Account B.                                                                                                | Ensure the [Step 1](#step-1-configure-the-s3-bucket-policy) grant covers these actions (included in `s3:*`) and is not restricted by a principal condition.                                                                                                    |
| CDK deployment fails with `baseAssetsPrefix must end in a slash`                                                                                                                                                                | The prefix value does not end with `/`.                                                                                                                                                                | Update the prefix in `config.json` to end with `/`.                                                                                                                                                                                                            |
| CDK deployment fails with `overlapping baseAssetsPrefix`                                                                                                                                                                        | The same bucket is registered with prefixes where one contains the other (or the root with any prefix).                                                                                                | Choose non-overlapping prefixes for each registration of the bucket, or register the bucket once at the root.                                                                                                                                                  |
| CDK deployment fails with `S3 Transfer Acceleration is requested for bucket <name>`                                                                                                                                             | Acceleration is not enabled on the bucket, or the bucket policy does not allow `s3:GetAccelerateConfiguration`.                                                                                        | Complete [Step 5b](#step-5b-enable-s3-transfer-acceleration-optional), or set `useS3TransferAcceleration` to `false` for the entry.                                                                                                                            |
| CDK deployment fails with `cannot be registered under the prefix ... it overlaps the prefix ... of the stored registration`                                                                                                     | The new prefix overlaps a retired, removed or run-time registration of the same bucket                                                                                                                 | See [Overlapping bucket registrations](#overlapping-bucket-registrations)                                                                                                                                                                                      |
| CDK deployment fails with `inconsistent bucket...` attributes                                                                                                                                                                   | The same bucket ARN is registered with differing `bucketAccountId` / `bucketRegion` / `bucketKmsKeyArn`.                                                                                               | Make the cross-account and KMS attributes identical across every entry for that bucket ARN.                                                                                                                                                                    |
| Presigned URLs return CORS errors                                                                                                                                                                                               | CORS configuration missing or incorrect.                                                                                                                                                               | Verify the CORS policy from [Step 2](#step-2-configure-cors) is applied and `AllowedOrigins` matches your VAMS domain. A rule applied in the last few minutes may not be in effect yet; wait a few minutes and retry.                                          |
| Files uploaded to bucket do not appear in VAMS                                                                                                                                                                                  | SNS event notifications not configured, source-account mismatch, or topic KMS access denied.                                                                                                           | Confirm notifications are configured on the bucket and the VAMS CMK admits the external bucket account ([Step 3b](#3b-vams-owned-cmk-in-account-a-if-usekmscmkencryption-is-enabled)). Review AWS CloudTrail logs for access-denied errors.                    |
| `KMS.AccessDeniedException` in Lambda logs                                                                                                                                                                                      | `bucketKmsKeyArn` is not set, the object uses a key other than the one it names, or the key policy does not grant VAMS access.                                                                         | Set `bucketKmsKeyArn` and redeploy (for an additional key, attach the [Step 4](#step-4-configure-cross-account-iam-conditional) policy), and add the key policy statement from [Step 3a](#3a-external-bucket-cmk-in-account-b-if-the-bucket-uses-sse-kms).     |
| Uploads or file operations fail with `AccessDenied` on write                                                                                                                                                                    | The bucket has ACLs enabled but the bucket policy does not allow `s3:PutObjectAcl`, so the `bucket-owner-full-control` ACL VAMS sets is rejected.                                                      | Include `s3:PutObjectAcl` in the [Step 1](#step-1-configure-the-s3-bucket-policy) grant (covered by `s3:*`), or set the bucket's Object Ownership to _Bucket owner enforced_ to disable ACLs ([object ownership](#object-ownership-cross-account-writes)).     |
| API `403` "Access to the asset's storage location was denied" on every request for one bucket, and a Lambda log warning that S3 refused the expected bucket owner                                                               | The entry's `bucketAccountId` is not the account that owns the bucket, or the bucket changed hands                                                                                                     | Correct `bucketAccountId` in `app.assetBuckets.externalAssetBuckets` and redeploy.                                                                                                                                                                             |
| API `403` "The storage encryption key or bucket permission is not available" on upload initialization, copy, move or download of files in one bucket, and `AccessDenied` in the Lambda log                                      | The VAMS roles lack a bucket policy or AWS KMS key grant on that bucket. The bucket owner is correct, so this is not the owner check.                                                                  | Grant the VAMS roles the bucket permissions and the key permissions described in [Step 1](#step-1-configure-the-s3-bucket-policy) and [Step 3a](#3a-external-bucket-cmk-in-account-b-if-the-bucket-uses-sse-kms).                                              |
| Bucket owner cannot read objects VAMS wrote                                                                                                                                                                                     | The bucket has ACLs enabled (Object writer / Bucket owner preferred) and objects were written before the canned ACL was applied.                                                                       | Ensure the bucket policy allows `s3:PutObjectAcl`; for objects already written, the bucket owner can reset ownership, or set Object Ownership to _Bucket owner enforced_ ([object ownership](#object-ownership-cross-account-writes)).                         |
| CDK deployment fails with `is marked isDefault but is in '<Region>'`                                                                                                                                                            | The entry marked `isDefault: true` carries a `bucketRegion` other than the deployment Region.                                                                                                          | Keep the default asset bucket in the deployment Region; register the cross-Region bucket as a non-default bucket ([default bucket rule](#the-default-asset-bucket-stays-in-the-deployment-region)).                                                            |
| CDK deployment fails with `addCrossRegionS3Endpoints is true, but cross-Region AWS PrivateLink ... commercial partition only`                                                                                                   | A cross-Region bucket is configured in AWS GovCloud (US), the AWS European Sovereign Cloud or an ISO partition with the endpoint flag on.                                                              | Set `app.useGlobalVpc.addCrossRegionS3Endpoints` to `false` and provide your own path from the VPC to Amazon S3 in the bucket Region ([Variation C](#variation-c-a-cross-region-bucket-with-the-flag-off-or-a-restricted-partition)).                          |
| VPC nested stack fails creating `S3CrossRegionEndpoint-<Region>` with `UnauthorizedOperation` or `InvalidParameter`                                                                                                             | The deploying principal lacks `vpce:AllowMultiRegion`, a service control policy denies it, or the bucket Region is an opt-in Region that is not opted in.                                              | Grant `vpce:AllowMultiRegion` to the deployment role and check the SCPs; opt in to the Region ([Prerequisites](./prerequisites.md)). Alternatively set the flag to `false` and supply the path yourself.                                                       |
| Per-Region stack fails with `NotFoundException` on the KMS key                                                                                                                                                                  | `optionalExternalCmkArn` names a multi-Region key (`mrk-`) with no replica in the bucket Region.                                                                                                       | Replicate the key into the bucket Region (`aws kms replicate-key --replica-region <bucketRegion>`) and redeploy ([regional key](#the-regional-encryption-key)).                                                                                                |
| Files uploaded to a cross-Region bucket do not appear in VAMS                                                                                                                                                                   | The cross-Region subscription did not deliver: the queue policy or the queue's CMK key policy does not admit `sns.amazonaws.com`, or the subscription is `PendingConfirmation`.                        | Check the topic's `NumberOfNotificationsFailed` metric in the bucket Region and the subscription's status; confirm the queue's key policy grants `sns.amazonaws.com` (the VAMS-generated key does) ([regional key](#the-regional-encryption-key)).             |
| `AuthorizationHeaderMalformed` ... `the region 'X' is wrong; expecting 'Y'` in Lambda logs or on a presigned URL                                                                                                                | A request for a bucket in another Region was signed for the deployment Region: the bucket's row in the S3 Asset Buckets table carries no `bucketRegion`, or a custom integration built its own client. | Redeploy so the populate custom resource rewrites every row with its Region; build any custom client for the Region `GET /buckets` reports for the bucket.                                                                                                     |
| `PutBucketNotificationConfiguration` fails with `InvalidArgument: ... topic ... region`                                                                                                                                         | The bucket's `bucketRegion` in `config.json` does not match the Region the bucket is actually in, so its topics were created in the wrong Region.                                                      | Set `bucketRegion` to the bucket's real Region (`aws s3api get-bucket-location --bucket <bucket>`) and redeploy, so the topics are created there.                                                                                                              |
| A workflow output copy or file copy fails with a cross-Region `CopyObject` error from an in-VPC Lambda function                                                                                                                 | The copy went through an Amazon S3 interface endpoint, which does not serve it between Regions; the Lambda function did not receive `VAMS_LAMBDAS_IN_VPC`.                                             | Redeploy so every handler Lambda carries `VAMS_LAMBDAS_IN_VPC`; the handlers then stream such copies ([Variation B](#variation-b-a-cross-region-bucket-with-addcrossregions3endpoints-on-default-commercial-partition)).                                       |
| Potree, 3D thumbnail, media previews, SYSTEM GenAI metadata (with `useForAllLambdas`), coordinate transform or Video SOP/BOM execution fails with `runs in the VPC's isolated subnets and reads Amazon S3 in <Region> ... only` | The VPC has no cross-Region Amazon S3 endpoint for the input's Region: `addCrossRegionS3Endpoints` is off, the bucket is not registered, or the partition is restricted.                               | Enable `app.useGlobalVpc.addCrossRegionS3Endpoints` with the bucket registered (Variation B), move the pipeline to private subnets ([procedure](#moving-an-isolated-subnet-pipeline-to-private-subnets)), or run it on an asset in a deployment-Region bucket. |
| ModelOps or RapidPipeline execution fails with `runs a third-party container image that reads and writes Amazon S3 in <Region> only`                                                                                            | The input or output bucket is in another Region; the vendor image's S3 access is same-Region only.                                                                                                     | Run the pipeline on an asset in a deployment-Region bucket ([support table](#pipelines-and-cross-region-inputs)).                                                                                                                                              |

## S3 bucket structure and key conventions

Understanding how VAMS organizes data in Amazon S3 is essential for working with external buckets or importing existing data. This section describes the key prefixes, directory hierarchy, and naming conventions that VAMS uses.

### Base prefix

Every Amazon S3 bucket registered in VAMS has a `baseAssetsPrefix` value. This prefix is the root under which all VAMS-managed content is stored. For the default VAMS-created bucket, the prefix is typically `/` (the bucket root). For external buckets, you configure the prefix in `config.json`.

### Asset folder structure

When VAMS creates a new asset, it creates a folder at `{baseAssetsPrefix}{assetId}/` within the bucket, or at `{baseAssetsPrefix}{databaseId}/{assetId}/` when the registration's layout is `{databaseId}/{assetId}` ([Choosing a layout](#choosing-a-layout)). All files belonging to that asset are stored under this folder, preserving any relative directory structure from the upload.

```
s3://bucket-name/
  {baseAssetsPrefix}
    {assetId}/                          # Asset root folder
      model.gltf                        # Asset files
      model.bin
      textures/                         # Subdirectories are preserved
        diffuse.png
        normal.png
```

The `assetId` is a unique identifier generated by VAMS (or specified by the user at creation time). Each asset records its full S3 location in the `assetLocation.Key` field in Amazon DynamoDB.

### Special prefixes

VAMS reserves several prefixes within the `baseAssetsPrefix` for internal use:

| Prefix                                                                                                                  | Purpose                  | Description                                                                                                                                                                                                                        |
| ----------------------------------------------------------------------------------------------------------------------- | ------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `{baseAssetsPrefix}{assetId}/`                                                                                          | Asset files              | All files belonging to an asset, including subdirectories                                                                                                                                                                          |
| `{baseAssetsPrefix}previews/{assetId}/` (`previews/{databaseId}/{assetId}/` on a `{databaseId}/{assetId}` registration) | File previews            | Thumbnail and preview images generated by pipelines or uploaded manually                                                                                                                                                           |
| `{baseAssetsPrefix}temp-uploads/`                                                                                       | Upload staging           | Temporary storage for multipart uploads. VAMS deletes a staged object when its upload is completed; an upload that is never completed leaves its objects here (see [Step 6](#step-6-configure-lifecycle-rules-for-upload-staging)) |
| `{baseAssetsPrefix}pipelines/{pipelineName}/{jobName}/output/{executionId}/`                                            | Pipeline outputs         | Files, previews, metadata, and results a pipeline produced, in a per-execution folder holding `files/`, `previews/`, `metadata/`, and `results/`. Written only in the bucket registered as the default (`isDefault`)               |
| `{baseAssetsPrefix}pipelines/workflowExecutionInputs/{executionId}/`                                                    | Execution inputs         | Resolved manifest, per-step configuration body, and metadata envelope for one workflow execution. Written only in the bucket registered as the default (`isDefault`)                                                               |
| `{baseAssetsPrefix}pipelines/templates/{databaseId}/{pipelineId}/{templateId}/`                                         | Pipeline template bodies | Configuration body, web form, and tag schema of a pipeline template too large to store inline. Written only in the bucket registered as the default (`isDefault`)                                                                  |

Workflow run I/O — the execution input definitions and every pipeline output — is written inside the default bucket's `baseAssetsPrefix`, alongside asset files and template bodies. A bucket policy scoped to `{baseAssetsPrefix}*` therefore covers every object VAMS writes, including workflow executions; no additional statement for `pipelines/*` at the bucket root is needed. When the default bucket is registered with an empty prefix or `/`, the run area sits at the bucket root and `pipelines/*` is that same area.

The run area is shared across the deployment: one execution resolves a single default bucket for its run I/O no matter which buckets and prefixes its input assets came from. Where the same bucket is registered under several prefixes, the run area belongs to whichever of those registrations VAMS resolves as the default — the bucket-root registration when one exists, otherwise the first prefix in lexical order. That is the same registration the pipeline template bodies use, so both always share one prefix.

The auxiliary bucket (a separate bucket managed by VAMS) stores:

| Prefix                                      | Purpose                | Description                                                                                                                                                                     |
| ------------------------------------------- | ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `{databaseId}/{assetFileKey}/preview/`      | Viewer data            | Previews and viewer data derived from one asset file, where `assetFileKey` is the file's full asset-bucket key (for example, Potree octree files under `preview/PotreeViewer/`) |
| `pipelines/{pipelineName}/{executionId}/`   | Pipeline working files | Temporary working files for one workflow execution                                                                                                                              |
| `vams.assetExports/{databaseId}/{assetId}/` | Export staging         | Staged asset export payloads, delivered through a presigned URL and expired 8 days after creation                                                                               |

### How databases, buckets, and assets relate

The relationship between VAMS concepts and Amazon S3 storage is:

```mermaid
graph TD
    DB["Database"] -->|"has default bucket"| Bucket["S3 Bucket + baseAssetsPrefix"]
    Bucket -->|"contains"| Asset1["Asset A<br/>{baseAssetsPrefix}{assetIdA}/"]
    Bucket -->|"contains"| Asset2["Asset B<br/>{baseAssetsPrefix}{assetIdB}/"]
    Asset1 -->|"contains"| Files1["file1.gltf<br/>file2.bin<br/>textures/diffuse.png"]
    Asset2 -->|"contains"| Files2["model.usdz"]
    Bucket -->|"contains"| Previews["previews/<br/>{assetId}/thumbnail.png"]
```

-   A **database** is mapped to a default S3 bucket (and prefix) via the S3 Asset Buckets Amazon DynamoDB table.
-   A bucket can back multiple databases by registering its ARN once per database with a different, non-overlapping `baseAssetsPrefix` for each.
-   Each **asset** lives under `{baseAssetsPrefix}{assetId}/` in its database's bucket.
-   **Files** within an asset preserve their relative directory structure from upload.

### Example: full S3 key layout

For a VAMS deployment with `baseAssetsPrefix: "vams-data/"` and two assets:

```
s3://my-asset-bucket/
  vams-data/
    x8a3f2b1e-building/                 # Asset 1 folder
      architecture/floor-plan.ifc
      architecture/render.png
    y9c4d3e2f-vehicle/                  # Asset 2 folder
      vehicle.glb
      vehicle.bin
    previews/
      x8a3f2b1e-building/
        floor-plan.ifc.previewFile.png  # File preview for floor-plan.ifc
      y9c4d3e2f-vehicle/
        vehicle.glb.previewFile.gif     # File preview for vehicle.glb
    temp-uploads/                       # Upload staging (removed when an upload completes)
      ...
```

## Ingesting existing 3D models from an existing S3 bucket

This section explains how to register existing 3D models stored in an Amazon S3 bucket with VAMS, without duplicating data.

### Overview

VAMS includes a built-in bucket sync mechanism that automatically creates database and asset records when it detects new files in a registered Amazon S3 bucket. The sync is driven by Amazon S3 event notifications, which the CDK deployment configures automatically for each registered bucket.

The recommended approach for bulk-importing existing assets is to use **init files**. By placing a small marker file named `init` inside each asset folder, you trigger the sync Lambda function to create the corresponding asset record in VAMS. The `init` file is automatically deleted after processing.

:::info[No data duplication required]
You do not need to copy or move your 3D models into a separate VAMS bucket. By configuring your existing bucket as an external bucket, VAMS reads files directly from their original location. No data duplication occurs.
:::

:::note[Archived assets]
When a new file is placed directly in S3 under an archived asset's prefix, the bucket sync restores the asset record to active state (a record-only unarchive attributed to `SYSTEM_USER`). The asset's previously archived files keep their S3 delete markers — the files present under the prefix define the asset's contents, and older archived files can be restored individually through the file unarchive API. When the asset's database has been deleted, the bucket sync does not restore the asset: it stays archived, and the new file stays in S3. Once a database with the same ID is created again, unarchive the asset, or place another file under its prefix. The file that arrived while the database was deleted does not receive the `databaseid` and `assetid` object metadata, so it is not search-indexed; to have it processed, upload it again to the same key after the database is re-created (the upload also restores the asset if it is still archived).
:::

### Prerequisites

-   Your existing S3 bucket must be configured as an external bucket in VAMS (see [Step-by-step setup](#step-by-step-setup) above) and the CDK stack must be deployed so that Amazon S3 event notifications are active.
-   The `baseAssetsPrefix` in the external bucket configuration must be set to the common prefix under which your 3D models reside (or `/` for the bucket root).
-   A VAMS database must exist that maps to this external bucket (the `defaultSyncDatabaseId` value in config).

### Step 1: Organize your data to match VAMS conventions

Each 3D model (and its supporting files) must reside in its own folder directly under the `baseAssetsPrefix`. The folder name becomes the `assetId` in VAMS.

:::warning[Asset ID requirements]
The folder name used as the asset ID must match the VAMS asset ID rule: letters (in any script), digits, spaces, underscores, hyphens, periods, commas and apostrophes, 2 to 255 characters, not ending in a period or a space. Bucket sync creates no asset for a folder whose name breaks the rule, and a file written there belongs to no asset. The bucket sync function logs `Asset ID <folder> is not valid, skipping processing but forwarding to indexers` at INFO level for each such file, not as an error. The name is also limited to 255 bytes in UTF-8, since the asset ID is sent percent-encoded in every API path: a name of 2-, 3- or 4-byte characters (such as accented Latin letters or CJK characters) reaches that limit before 255 characters, for example at 85 CJK characters. For a longer name, bucket sync logs `Asset ID <folder> is longer than 255 bytes in UTF-8, skipping processing but forwarding to indexers` at WARNING level and creates no asset. To import the files, copy them to a folder whose name the rule accepts. The asset's name is the folder name with each character an asset name does not allow (anything other than ASCII letters, digits, spaces, hyphens, underscores and periods) replaced by `_`, so a folder `site,a` becomes the asset `site,a` named `site_a`.
:::

:::warning[Reserved folder names]
VAMS reserves the following folder names for internal use: `temp-upload`, `temp-uploads`, `preview`, `previews`, `pipeline`, `pipelines`, `workspace`, `workspaces`. An object is treated as VAMS system data when any folder in its key has one of these names — the asset folder directly under the `baseAssetsPrefix`, a subfolder inside an asset folder, or a folder in the `baseAssetsPrefix` itself. A file whose whole name is one of these names, with no extension, is treated the same way. Such objects are silently skipped by bucket sync, search indexing, workflow auto-triggers, and add-on syncs. Do **not** use these names for any folder in the path to an asset file. Matching is exact and case-sensitive, so a folder named `Preview` or `previews-2024`, or a file named `preview.jpg`, is not reserved.
:::

**Required structure:**

```
s3://my-3d-models/
  {baseAssetsPrefix}
    {assetId-1}/                        # Each folder = one asset
      model.ifc
      model.png
    {assetId-2}/
      car.glb
      car.bin
      textures/
        diffuse.png
```

For example, with `baseAssetsPrefix: "projects/"`:

```
s3://my-3d-models/
  projects/
    building-a/                         # Asset ID: "building-a"
      model.ifc
      model.png
    vehicle-b/                          # Asset ID: "vehicle-b"
      car.glb
      car.bin
```

### Step 2: Deploy VAMS with external bucket configuration

Add your bucket to `infra/config/config.json`:

```json
{
    "app": {
        "assetBuckets": {
            "externalAssetBuckets": [
                {
                    "bucketArn": "arn:aws:s3:::my-3d-models",
                    "baseAssetsPrefix": "projects/",
                    "defaultSyncDatabaseId": "my-3d-database",
                    "assetLayout": "{assetId}"
                }
            ]
        }
    }
}
```

Deploy the CDK stack. This configures Amazon S3 event notifications on your bucket so that any object creation or deletion event triggers the VAMS bucket sync Lambda function.

### Step 3: Trigger asset creation with init files (recommended)

After deployment, place a file named `init` inside each asset folder. This triggers the bucket sync Lambda to:

1. Detect the new file event for `{baseAssetsPrefix}{assetId}/init`.
2. Extract the `assetId` from the S3 key (the first path segment after the `baseAssetsPrefix`).
3. Look up or auto-create the VAMS database for this bucket and prefix.
4. Create a new asset record in Amazon DynamoDB with `assetLocation.Key` pointing to `{baseAssetsPrefix}{assetId}/`.
5. Determine the asset type from the other files in the folder (file extension for single files, `folder` for multiple files).
6. **Delete the `init` file** from Amazon S3 automatically.
7. Skip sending the `init` file to the file indexer (it is not a real asset file).

The `init` file can be empty (zero bytes). Its only purpose is to trigger the S3 event notification.

An object named exactly `init`, or a folder named `init/`, at any level inside an asset folder is an import marker. Bucket sync deletes it with all its versions, so do not store asset files named `init`. A file whose name only ends in `init`, such as `postinit` or `config.init`, is an ordinary asset file.

**Bulk-create init files using the AWS CLI:**

```bash
#!/bin/bash
# Bulk import existing 3D models into VAMS using init files

BUCKET="my-3d-models"
PREFIX="projects/"

# List all top-level folders under the prefix
aws s3 ls "s3://${BUCKET}/${PREFIX}" | grep PRE | awk '{print $2}' | while read folder; do
    asset_id="${folder%/}"  # Remove trailing slash

    # Skip folder names VAMS reserves for system data (matched case-sensitively)
    case "${asset_id}" in
        pipeline|pipelines|preview|previews|temp-upload|temp-uploads|workspace|workspaces)
            echo "Skipping reserved folder: ${asset_id}"
            continue
            ;;
    esac

    echo "Creating init file for asset: ${asset_id}"
    # Create an empty init file in each asset folder
    echo -n "" | aws s3 cp - "s3://${BUCKET}/${PREFIX}${asset_id}/init"

    # Optional: add a small delay to avoid throttling the sync Lambda
    sleep 0.5
done

echo "Done. VAMS creates an asset record for each folder it imports and deletes that folder's init file."
echo "A folder whose name is not a valid asset ID is not imported, and its init file remains in the bucket."
```

:::tip[PowerShell alternative]
On Windows, use the following PowerShell script:

```powershell
$BUCKET = "my-3d-models"
$PREFIX = "projects/"

# Folder names VAMS reserves for system data (matched case-sensitively)
$RESERVED = @("pipeline", "pipelines", "preview", "previews", "temp-upload", "temp-uploads", "workspace", "workspaces")

# List folders and create init files
$folders = aws s3 ls "s3://$BUCKET/$PREFIX" | Select-String "PRE" | ForEach-Object {
    ($_ -split '\s+')[-1].TrimEnd('/')
}

foreach ($assetId in $folders) {
    if ($RESERVED -ccontains $assetId) {
        Write-Host "Skipping reserved folder: $assetId"
        continue
    }

    Write-Host "Creating init file for asset: $assetId"
    $emptyFile = [System.IO.Path]::GetTempFileName()
    Set-Content -Path $emptyFile -Value "" -NoNewline
    aws s3 cp $emptyFile "s3://$BUCKET/$PREFIX$assetId/init"
    Remove-Item $emptyFile
    Start-Sleep -Milliseconds 500
}

Write-Host "Done. VAMS creates an asset record for each folder it imports and deletes that folder's init file."
Write-Host "A folder whose name is not a valid asset ID is not imported, and its init file remains in the bucket."
```

:::

### How the bucket sync process works

The following diagram illustrates the complete sync flow:

```mermaid
sequenceDiagram
    participant User as User/Script
    participant S3 as Amazon S3
    participant SNS as Amazon SNS
    participant SQS as Amazon SQS
    participant Sync as Bucket Sync Lambda
    participant DDB as Amazon DynamoDB

    User->>S3: PUT {prefix}/{assetId}/init
    S3->>SNS: S3 ObjectCreated event
    SNS->>SQS: Forward event
    SQS->>Sync: Trigger Lambda
    Sync->>Sync: Extract assetId from key
    Sync->>Sync: Skip reserved folders
    Sync->>Sync: Validate assetId format
    Sync->>DDB: Look up asset by bucketId + assetId
    alt Asset does not exist
        Sync->>DDB: Look up/create database
        Sync->>DDB: Create asset record
    end
    Sync->>S3: Detect "init" file → DELETE it
    Sync->>S3: Determine asset type from other files
    Sync->>DDB: Update asset type
    Sync->>SQS: Queue the files already in the folder for import
    Note over Sync: init file is NOT sent to file indexer
```

The files already in the folder raise no event of their own, so the sync Lambda lists the folder and queues them, a page per message, to its own queue. Each is then handled like a new file, as below, except that it starts no `fileUpload` workflow: it was already in the bucket. A file version VAMS has already synced is skipped, so writing an `init` file again into an imported folder only adds what is new. Files under another asset's location inside the folder stay that asset's files and are not imported. If the listing or a queue send fails, the `init` event is processed again and the import starts over without importing any file twice.

For non-init files (regular asset files already present or uploaded later), the sync Lambda also:

-   Writes the object tags `VAMS:databaseId` and `VAMS:assetId` on the file version (see [VAMS object tags](#vams-object-tags)). It does not copy or rewrite the object.
-   Publishes the event to the file indexer Amazon SNS topic for Amazon OpenSearch indexing.
-   Publishes an `asset.file.uploaded` event to the VAMS orchestration Amazon EventBridge event bus, which routes it through an Amazon SQS queue to the dispatcher that starts matching `fileUpload` workflow triggers.
-   Adds to each record it forwards, on the file indexer topic and on the `asset.file.uploaded` event, an optional `vamsBinding` object naming the asset the file belongs to: `databaseId`, `assetId`, `bucketId`, `relativePath` (the file's path in the asset, with a leading `/`) and `resolvedBy` (`fastPath` when the first folder under the prefix names the asset, `locationIndex` when the asset's stored location was found through the asset location index, `import` for a file of an imported folder). Every other field of the record is unchanged, and a record bucket sync could not attribute has no `vamsBinding`.

A bucket registered at run time reports its changes to Amazon EventBridge rather than to Amazon SNS topics. The sync Lambda turns each such event into the same message a configured bucket's topic delivers before it does anything else, so search, natural-language search, compliance, the add-ons (Garnet, Physna) and `fileUpload` workflow triggers handle a file of a run-time bucket exactly as a file of a configured bucket. Each of these functions logs a message it cannot read as a warning that names where in the message it was and its shape (its field names, never its content), and counts it in the `UnreadableIndexerMessages` metric (namespace `VAMS/Indexing`, dimensions `Deployment`, the deployment's `<name>-<app.baseStackName>`, and `Consumer`, the function that could not read it). A count above zero means a file was not indexed or synced by that function; the warning in its log says which part of the message it skipped.

### Alternative: Use the API with bucketExistingKey

For individual assets or when you need more control over asset metadata (name, description, tags), you can create assets directly via the VAMS API using the `bucketExistingKey` field:

```bash
curl -X POST "https://{VAMS_API}/database/my-3d-database/assets" \
  -H "Authorization: Bearer {TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "assetName": "Building A",
    "description": "Architectural model of Building A",
    "isDistributable": true,
    "tags": ["architecture", "imported"],
    "bucketExistingKey": "projects/building-a/"
  }'
```

VAMS validates that the specified key exists in the bucket, then creates an asset record pointing to that S3 location without copying data. The files already at that location are then imported by the sync Lambda (attributed, indexed and tagged, without starting `fileUpload` workflows), and the asset type is set from them. This approach gives you control over `assetName`, `description`, and `tags`, whereas the init-file approach auto-generates these fields from the folder name.

:::warning[Key format requirements]
The `bucketExistingKey` value must name an existing folder in the bucket. VAMS resolves the full path by combining the `baseAssetsPrefix` with the `bucketExistingKey`, intelligently avoiding duplication if the key already includes the prefix. End the key with `/` to name the folder explicitly. A key without the trailing `/` names the folder `{key}/` when nothing is stored at the key itself and at least one object is stored under it: a folder written with `aws s3 sync` or another tool needs no folder-marker object, and the location is recorded with a trailing `/`. A key that names a file (an object is stored at exactly that key) is refused with `400` `The specified bucketExistingKey names a file. It must name a folder (a key ending in /) that holds the asset's files.`, even when other objects are stored under `{key}/`. When nothing exists at or under the key, the create is refused. On a registration with the `{databaseId}/{assetId}` layout, the key names a folder inside the database's own folder, `{baseAssetsPrefix}{databaseId}/` (for database `projects-db`, `projects-db/building-a/`); a key in another database's folder, another database's folder, and `{baseAssetsPrefix}{databaseId}/` itself are refused with `400` `The specified bucketExistingKey must name a folder inside this database's own folder (the folder named after the database ID) in the database default S3 bucket location.` An asset created on a file is a single-file asset until the upgrade step `assetLocationFileToFolder` converts it to a folder asset (see [Update the solution](update-the-solution.md#v26-to-v27)). Until then it holds its object (at the path `/{file name}`), everything under `{key}/` (its companion folder, where uploads and pipeline outputs are written, except a path `/{file name}.previewFile.{ext}`, which writes the asset's own preview `{key}.previewFile.{ext}`) and its previews `{key}.previewFile.{ext}`. Its file list, downloads, file operations, archive and permanent delete act on those keys only, never on other keys that start with the same characters (such as `model.glb.bak` next to `model.glb`). An upload at `/{file name}` writes a new version of the object, a pipeline output at that path is refused, and such an asset cannot be downloaded as a zip.
:::

### What happens after import

After assets are created (via init files or API):

1. **Viewing in VAMS**: The assets appear in the VAMS web interface under the specified database. You can browse files, view metadata, and use any compatible viewer plugin.
2. **File listing**: VAMS lists files by querying Amazon S3 with the asset's `assetLocation.Key` prefix. All files under that folder appear in the file manager; an asset created from a single object key, and not yet converted by the upgrade, lists that object, its previews and the files under its companion folder `{key}/`.
3. **Asset type detection**: The sync Lambda automatically determines the asset type based on the files present (file extension for single-file assets, `folder` for multi-file assets), from the asset's stored location.
4. **Presigned URLs**: Downloads and viewer access use presigned URLs generated against the original bucket location.
5. **Pipelines**: You can run processing pipelines (for example, 3D preview generation) on imported assets. Pipeline outputs are written to the appropriate output paths within the same bucket.
6. **Ongoing sync**: Files added to or deleted from an asset's location directly in Amazon S3 are detected by the sync Lambda and reflected in VAMS (file indexing, semantic search, compliance, asset type, `fileUpload` workflow triggers and metadata cleanup), whatever the location. A file belongs to the asset whose stored location holds it. For a location that is not a top-level folder named after its asset ID (such as `projects/building-a/`), this works once the `assetLocationIndex` migration step has completed on an upgraded deployment (a new deployment needs no step). Files that were already at the location when an asset was created with `bucketExistingKey` raise no event of their own: VAMS asks the sync Lambda to import them, as for an `init` file, and the asset type is set from them once.
7. **No data movement**: Files remain at their original S3 location. VAMS does not copy, move, or reorganize the files, and does not rewrite them to mark them: it writes two object tags on each synced file version.

### Common questions

**Do I need a separate VAMS asset bucket if I use an external bucket?**

No. If you set `createNewBucket: false` in your configuration and only use external buckets, VAMS does not create its own asset bucket. However, you still need the auxiliary bucket that VAMS creates for viewer data, pipeline working files, and staged export payloads.

**Can I use the `assetBucketName` config field to point to my existing bucket?**

The `assetBucketName` field in `config.json` tells VAMS to use an existing bucket as the _default_ VAMS asset bucket. This works if you want VAMS to manage the bucket directly (including creating folders for new assets). For existing data that you want to import without modification, the `externalAssetBuckets` approach is recommended.

**What if my files are not organized in per-model folders?**

If your 3D models are individual files (not in folders), you need to reorganize them into one folder per model before importing. The folder name becomes the asset ID. The API's `bucketExistingKey` also names a folder, so a file needs a folder of its own there too.

**Can I add files to an imported asset after creation?**

Yes. After creating an asset from a folder key, you can upload additional files to the asset through the VAMS web interface or API. New files are placed under the same S3 prefix as the original files. An asset created from a single object key, and not yet converted by the upgrade, keeps its file at that key, and files you add are placed under its companion folder `{key}/`. You can also add files directly to the asset folder in Amazon S3 and the sync Lambda will detect them automatically; see **Ongoing sync** under [What happens after import](#what-happens-after-import).

**What if I have thousands of assets to import?**

The init-file approach scales well. Add a short delay (0.5-1 second) between creating init files to avoid overwhelming the sync Lambda. The Lambda processes events asynchronously via the Amazon SQS queue, so a burst of events will be processed over time rather than all at once.

**Will the init files remain in my bucket?**

Not in the folders VAMS imports. The sync Lambda deletes the `init` file of each folder it imports from Amazon S3 after processing. If bucket versioning is enabled, all versions of the `init` file (including delete markers) are also removed. Other files in the folder are kept, including files whose names start or end with `init`, such as `init.txt` or `postinit`. A folder whose name is reserved or is not a valid asset ID (see [Step 1](#step-1-organize-your-data-to-match-vams-conventions)) is not imported, so an `init` file written to it remains in the bucket until you delete it. The sample scripts above skip reserved folder names.

## VAMS object tags

When bucket sync attributes a file version to an asset, it writes two object tags on that version: `VAMS:databaseId` (the database ID) and `VAMS:assetId` (the asset ID). They tell your own tools which VAMS database and asset a file is synced to; S3 Lifecycle and Replication rules can select one database's files by tag. VAMS itself never reads them: attribution, triggers, indexing and authorization follow the asset's stored location. Anyone allowed `s3:PutObjectTagging` can change them.

-   **Your tags are kept.** VAMS reads the version's tag set and writes it back with only the two `VAMS:` keys added or corrected. An object that already has more than 8 tags of its own is not tagged (S3 allows 10); VAMS never removes a tag of yours to make room. A file copied in S3 from another asset's folder arrives with that asset's tags and gets the correct ones.
-   **Values.** A database ID is written as is. An asset ID with a character S3 tag values do not accept (such as `,` or `'`) is written as `b64:` followed by its base64url form. A value longer than 256 characters is left off.
-   **No new version.** A tag write creates no object version and changes no ETag, LastModified or content. VAMS subscribes to no tagging notification, so it raises no bucket-sync event. A bucket with Amazon EventBridge notifications on sends "Object Tags Added" events to your own rules, and replication rules may carry the tags to replicas.
-   **When a tag cannot be written** (the bucket policy denies tagging, or there is no room), the file is still attributed, indexed and triggered. The sync ledger records `vamsTags: skipped` with the reason, the `VamsTagsSkipped` metric (namespace `VAMS/BucketSync`, dimensions `Deployment`, the deployment's `<name>-<app.baseStackName>`, and `Reason`) counts it, and a denied bucket is logged as a warning once an hour.
-   **Turning it on and off.** With `tagSyncedObjects` on (the default), bucket sync writes `VAMS:databaseId` and `VAMS:assetId` on each file version it adds to an asset (for `survey/site-17/scan.e57`: `survey` and `site-17`); with it off, no tags are written and files are synced the same way. A registration added at run time sets it with **Tag each synced file version with its database and asset** in Bucket Management, or `--tag-synced-objects` / `--no-tag-synced-objects`. For a configured bucket, set `tagSyncedObjects` to `false` on the bucket's `externalAssetBuckets` entry (or `app.assetBuckets.tagSyncedObjects` for the bucket VAMS creates) and deploy.
-   **Files stamped with VAMS metadata.** Files synced before bucket sync wrote tags carry `databaseid` / `assetid` metadata, copied onto them, and no tags. `reindex_utility.py --tag-synced` tags them; see [Tag objects that carry VAMS metadata](../developer/utilities/reindex.md#tag-objects-that-carry-vams-metadata---tag-synced).
-   **Race.** S3 has no conditional tagging write, so a tag change you make in the milliseconds between VAMS reading and writing a new version's tags is lost.

A write into a location that two assets claim is attributed to neither: bucket sync sends it to the deployment's rejected-record queue and its alarm fires. So does a write into a top-level folder named by the ID of an asset stored somewhere else in the database bucket sync creates the bucket's assets in, which would otherwise become a second asset with that ID in that database; create the asset with `bucketExistingKey` on that folder instead. A folder whose name the asset ID rule refuses is skipped at INFO instead (see [Step 1](#step-1-organize-your-data-to-match-vams-conventions)), even when an existing asset holds that ID somewhere else. An asset with that ID in another database does not stop the folder from becoming a new asset, so two buckets whose databases differ can each hold a top-level folder with the same name. See the troubleshooting guide for how to resolve the overlap and redrive the queue.

## Related resources

-   [Plan your deployment](plan-your-deployment.md)
-   [Deploy the solution](deploy-the-solution.md)
-   [Configuration reference](configuration-reference.md)
