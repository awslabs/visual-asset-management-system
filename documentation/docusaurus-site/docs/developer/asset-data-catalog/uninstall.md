---
sidebar_label: Uninstall
---

# Uninstall the Asset Data Catalog Add-on

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

Disabling the add-on leaves its data behind. The Amazon Athena query-results bucket is retained and auto-named, so each time the add-on is disabled one such bucket is left to delete, and enabling the add-on again creates another.

The add-on's two tables, `DatasetCatalogStateStorageTable` and `DatasetQueryStorageTable`, belong to the core storage stack and are retained and auto-named. They exist in every deployment, so disabling the add-on never deletes them. Back up and delete them with the other DynamoDB tables in [Uninstall VAMS](../../deployment/uninstall.md), Step 3.
