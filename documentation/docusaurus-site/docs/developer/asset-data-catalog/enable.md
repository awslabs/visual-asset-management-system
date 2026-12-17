---
sidebar_label: Enable
---

# Enable the Asset Data Catalog Add-on

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

This page documents the configuration block and the bucket setup that turn the Asset Data Catalog add-on on.

Catalog access to external asset buckets: an external bucket is granted by name together with its customer managed key. A bucket in another Region from the deployment is not catalogued, because Athena and Glue read table locations in the deployment Region. An asset whose location is a single file, and a file whose path has an empty folder name (`//`), are not cataloged. For an external bucket this means the catalog role can write and delete versions at any key under the registration's base prefix that has a `catalog/` folder segment, for example a folder you named `catalog` for other data. Keep unrelated data out of a folder named `catalog` under a registered prefix, or do not register that prefix for cataloging.

## Configuration

The add-on is on by default in the commercial templates (`config.template.commercial.json` and `config.json`) and off in the GovCloud and EU Sovereign templates. To change it, set `app.addons.useAssetDataCatalog.enabled` to `true` or `false` in your `config.json`, and adjust any other key of the block. The default configuration needs no VPC; `catalog.useFargateExtractor` is the one key that requires `app.useGlobalVpc.enabled`. Every key, default and range is in the [configuration reference](../../deployment/configuration-reference.md#asset-data-catalog-appaddonsuseassetdatacatalog). Enabling the add-on in the `aws-us-gov` partition prints a warning about export-controlled data.

## External asset buckets

-   An asset that bucket sync creates in an external bucket gets the database's default capability list, so a database whose default list holds the Data Catalog capability opts every such asset in. Keep the default list empty to opt assets in one by one.
-   An external bucket whose assets are catalogued needs S3 versioning `Enabled`, because the catalog pins each file to an object version. An asset in a bucket with versioning off or suspended cannot turn the capability on. A bucket in another Region from the deployment is not eligible either.
-   An external bucket under SSE-KMS whose assets are catalogued needs `bucketKmsKeyArn` in its `externalAssetBuckets` record, or the catalog gate refuses it with `DataCatalogBucketKeyNotConfigured`.
-   A bucket policy that denies requests from outside a network (`aws:SourceVpce`, `aws:SourceIp`) must exempt calls made on the role's behalf by an AWS service, through `aws:ViaAWSService` or `aws:CalledVia`, because Athena reads the objects through forward access sessions.
-   A bucket in another account is read only when its bucket policy, its key policy and the querying role's IAM policy each allow the request.
