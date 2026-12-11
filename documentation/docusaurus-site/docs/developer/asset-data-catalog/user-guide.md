---
sidebar_label: User Guide
---

# Asset Data Catalog User Guide

:::note In development

This page is a stub for the Asset Data Catalog add-on, which is in development and ships with that add-on. Nothing it names (configuration keys, routes, commands, tools) is available in this release.

:::

This page documents the Data tab, the database data catalog page and querying.

## Permission templates

Two constraint templates for the add-on's routes ship in `documentation/permissionsTemplates/`. Each takes the single variable `ROLE_NAME`. Each is imported beside a core template, which supplies the Tier 2 database and asset constraints and the `web` rows; the add-on templates add only the API routes. Tier 2 still decides which databases and assets each route reaches.

| Template                     | File                               | Constraints | Grants                                                                                                                                                                                                                                                          |
| ---------------------------- | ---------------------------------- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Asset Data Catalog Read Only | `asset-data-catalog-readonly.json` | 3           | `GET` on every `/addon/data-catalog/` route; `POST` on the asset query, database query and query resolve routes; `GET` and `POST` on `/auth/loginProfile`; plus the core `bucket` read every shipped role template carries                                      |
| Asset Data Catalog User      | `asset-data-catalog-user.json`     | 4           | `GET` and `POST` on every `/addon/data-catalog/` route (queries, resolve and reprocess); `DELETE` on `/addon/data-catalog/queries/` (cancel a query); `GET` and `POST` on `/auth/loginProfile`; plus the core `bucket` read every shipped role template carries |

```bash
python tools/permissionsSetup/apply_template.py \
    --template documentation/permissionsTemplates/asset-data-catalog-user.json --role-name data-catalog-user
```

`apply_template.py` creates the role when it does not exist and then imports the constraints, so two templates applied to the same `--role-name` work in either order. `vamscli role constraint template import` imports constraints only and answers 400 `TemplateRoleNotFound` when the role does not exist, so create the role first. A role that holds a core template and an Asset Data Catalog template lists two `<role>-buckets` constraints of the same content, which changes nothing it can reach. A read-only role can run and resolve queries but cannot reprocess an asset or cancel a query. In a deployment with the add-on enabled, the seeded basic read-only role gets the same read routes.
