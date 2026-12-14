# Utilities Overview

VAMS includes a set of standalone utility scripts for administration, maintenance, and operational tasks. These scripts are located in `infra/deploymentDataMigration/tools/` and are designed to be run from a local machine with appropriate AWS credentials.

## Available Utilities

| Utility                                                         | Script                                  | Description                                                                                                                                  |
| :-------------------------------------------------------------- | :-------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------- |
| [Reindex](reindex.md)                                           | `reindex_utility.py`                    | Re-indexes Amazon OpenSearch and downstream indexers for assets and files                                                                    |
| [Asset topic separation](#asset-topic-separation)               | `asset_topic_separation_utility.py`     | Gives each asset whose notification topic name collides its own topic                                                                        |
| [IAM roles tool](../../deployment/precreated-iam-roles-tool.md) | `tools/VamsIamRoles` (`vams-iam-roles`) | Plans, creates and checks pre-created IAM roles from a `cdk.out` folder (a separate Python package, not in `deploymentDataMigration/tools/`) |

## Asset topic separation

`asset_topic_separation_utility.py` finds assets whose Amazon SNS topic name collides with another asset's and gives each of them its own topic, named from the deployment, the database ID and the asset ID. It is a dry run unless you pass `--execute`, never deletes a topic and never unsubscribes anyone. Amazon SNS sends each moved subscriber a new confirmation email, so announce a run to your users first. Run it after the `commentSubscriptionKeys` step of the v2.6 to v2.7 migration; an asset with no subscription row is left as it is and reported. [Subscriptions](../../concepts/subscriptions.md) describes the topics, and the script's section in `infra/deploymentDataMigration/tools/README.md` lists its options and its report.

Run it with a core stack output value and your AWS credentials:

```bash
python asset_topic_separation_utility.py --resource-param-prefix <ResourceNamesSSMParamPrefixOutput> --region <region>
```

The credentials need these permissions, with the partition and Region of your deployment in each ARN (`arn:<partition>:...`):

-   `dynamodb:Scan` and `dynamodb:UpdateItem` on the asset table
-   `dynamodb:GetItem` on the subscription and user tables
-   `ssm:GetParametersByPath` under the deployment's resource-name prefix
-   `sns:CreateTopic`, `sns:Subscribe` and `sns:ListSubscriptionsByTopic` on `arn:<partition>:sns:<region>:<account>:AssetTopic*`
-   With a customer-managed key on the tables (`app.useKmsCmkEncryption.enabled`): `kms:Decrypt`, `kms:Encrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*` and `kms:DescribeKey` on the tables' key, because the utility updates asset items; the AWS DynamoDB documentation scopes them with the `kms:ViaService` condition `dynamodb.*.amazonaws.com`, which is the same in every partition, the China Regions included
-   `cognito-idp:AdminGetUser` on the user pool, only with `--user-pool-id`

It needs no `sns:DeleteTopic` and no `sns:Unsubscribe`, and you should not grant them.

## General Prerequisites

All utility scripts require:

-   **Python 3.6+** installed locally
-   **boto3** (`pip install boto3`)
-   **AWS credentials** configured via AWS CLI profile, environment variables, or IAM role
-   **Appropriate IAM permissions** for the specific utility (documented per utility)

## Usage Context

Utility scripts can be used in two contexts:

1. **Standalone** -- Run directly from the command line for ad-hoc administration tasks
2. **Post-migration** -- Run as a follow-up step after data migration scripts (e.g., after upgrading from one VAMS version to another)

For data migration procedures, see the migration README at `infra/deploymentDataMigration/README.md`.
