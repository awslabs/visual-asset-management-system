---
sidebar_label: Enable
---

# Enable the Asset Data Catalog Add-on

This page documents the configuration block and the bucket setup that turn the Asset Data Catalog add-on on.

Catalog access to external asset buckets: an external bucket is granted by name together with its customer managed key. A bucket in another Region from the deployment is not catalogued, because Athena and Glue read table locations in the deployment Region. An asset whose location is a single file, and a file whose path has an empty folder name (`//`), are not cataloged. For an external bucket this means the catalog role can write and delete versions at any key under the registration's base prefix that has a `.vams-catalog/` folder segment, for example a folder you named `catalog` for other data. Keep unrelated data out of a folder named `catalog` under a registered prefix, or do not register that prefix for cataloging.

## Configuration

A configuration with no block for the add-on, or with no `enabled` key, deploys none of it. The shipped commercial templates (`config.template.commercial.json` and `config.json`) set it on for a new installation, so an existing deployment that copies the new shipped `config.json`, or merges its `app.addons` block, turns it on (keep your own configuration, or set `enabled` to `false`, to keep it off), and the GovCloud and EU Sovereign templates set it off. To change it, set `app.addons.useAssetDataCatalog.enabled` to `true` or `false` in your `config.json`, and adjust any other key of the block. The add-on needs no VPC. `catalog.useFargateExtractor` cannot be `true` in this release: the Fargate extractor is not supported yet, so a file above `catalog.maxLambdaExtractFileSizeMb` is skipped. Every key, default and range is in the [configuration reference](../../../deployment/configuration-reference.md#asset-data-catalog-appaddonsuseassetdatacatalog). Enabling the add-on in the `aws-us-gov` partition prints a warning about export-controlled data.

## External asset buckets

-   An asset that bucket sync creates in an external bucket gets the database's default capability list, so a database whose default list holds the Data Catalog capability opts every such asset in. Keep the default list empty to opt assets in one by one.
-   An external bucket whose assets are catalogued needs S3 versioning `Enabled`, because the catalog pins each file to an object version. An asset in a bucket with versioning off or suspended cannot turn the capability on. A bucket in another Region from the deployment is not eligible either.
-   An external bucket under SSE-KMS whose assets are catalogued needs `bucketKmsKeyArn` in its `externalAssetBuckets` record, or the catalog gate refuses it with `DataCatalogBucketKeyNotConfigured`.
-   A bucket policy that denies requests from outside a network (`aws:SourceVpce`, `aws:SourceIp`) must exempt calls made on the role's behalf by an AWS service, through `aws:ViaAWSService` or `aws:CalledVia`, because Athena reads the objects through forward access sessions.
-   A bucket in another account is read only when its bucket policy, its key policy and the querying role's IAM policy each allow the request.

## Buckets registered at run time

With `app.assetBuckets.runtimeRegistration.enabled`, a bucket an administrator registers at run time is catalogued like a configured one. Every catalog role reads it through the read tag of the run-time bucket access (see the external bucket setup guide). The roles that write also carry the `vams:assetBucketsCatalog` tag, and the bucket policy VAMS generates for the registration holds one statement per tier, so the catalog writes only inside the `.vams-catalog/` folders of the registered prefix:

-   The extract function and the Fargate extractor (tier `stage`) write under `.vams-catalog/tables/`.
-   The commit step and the prune function (tier `write`) write anywhere under `.vams-catalog/` and remove object versions there. Nothing in the catalog may delete an object (no delete markers).
-   The schema step (tier `schema`) writes `.vams-catalog/schema.json` only, and the ROS 2 job role (tier `ros2`) writes under `.vams-catalog/ros2/`.
-   The gate step (tier `gate`) and the writing roles may read the bucket's versioning and default encryption.
-   For a bucket with a customer managed key, the generated key policy also lets the writing tiers generate data keys through Amazon S3.

After you enable the add-on, apply the regenerated bucket policy (and key policy) of each registered bucket again: until you do, the bucket's validation warns that the bucket policy lacks statements, and a catalog run on an asset in that bucket fails when it first writes. A bucket outside the deployment Region is not catalogued; the gate refuses its assets.
