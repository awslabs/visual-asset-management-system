---
sidebar_label: Enable
---

# Enable the Asset Data Catalog Add-on

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

This page documents the configuration block and the bucket setup that turn the Asset Data Catalog add-on on.

Catalog access to external asset buckets: an external bucket is granted by name together with its customer managed key. A bucket in another Region from the deployment is not catalogued, because Athena and Glue read table locations in the deployment Region. An asset whose location is a single file, and a file whose path has an empty folder name (`//`), are not cataloged. For an external bucket this means the catalog role can write and delete versions at any key under the registration's base prefix that has a `catalog/` folder segment, for example a folder you named `catalog` for other data. Keep unrelated data out of a folder named `catalog` under a registered prefix, or do not register that prefix for cataloging.
