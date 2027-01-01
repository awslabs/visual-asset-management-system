# Command Reference

This page provides an overview of all VamsCLI command groups with links to detailed documentation for each. All commands support the global options `--profile`, `--verbose`, and `--help`. `vamscli --help` lists an add-on's command group only when the feature switches the profile stored at its last `vamscli auth login` include the add-on's; on a deployment without the add-on, its commands still run and refuse, naming the add-on. Most commands that produce output also support `--json-output` for machine-readable JSON.

:::info[Common Options]
The following options appear on nearly every command and are not repeated in individual pages:

-   `--json-output` -- Output raw JSON response instead of formatted CLI display
-   `--json-input` -- Provide parameters as a JSON string or file path (where supported)
-   `--auto-paginate` -- Automatically fetch all pages of results
-   `--page-size` -- Number of items per API page
-   `--max-items` -- Maximum total items to fetch (used with `--auto-paginate`, default: 10,000)
-   `--starting-token` -- Pagination token for manual page navigation
    :::

---

## Command Groups

| Command Group                                                                                | Description                                                                                                         | Detailed Reference                                                          |
| -------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| -------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| `setup`, `auth`, `features`, `profile`                                                       | Initial configuration, authentication, feature switches, and profile management                                     | [Setup and Authentication](commands/setup-and-auth.md)                      |
| `database`                                                                                   | Create, update, delete, and list databases and bucket configurations                                                | [Database](commands/database.md)                                            |
| `bucket`                                                                                     | List bucket registrations; register, update, set up, validate, enable, disable and delete buckets added at run time | [Bucket](commands/bucket.md)                                                |
| `assets`, `asset-version`, `asset-links`, `assets export`, `assets download`                 | Asset CRUD, version management, relationship links, export, and download                                            | [Assets](commands/assets.md)                                                |
| `zip-download`                                                                               | Create, list, get, download, cancel, and delete background zip, tar, and tar.gz archives                            | [Zip Downloads](commands/zip-downloads.md)                                  |
| `file`                                                                                       | Upload, list, info, create-folder, move, copy, archive, unarchive, delete, revert, set-primary                      | [Files](commands/files.md)                                                  |
| `sync file`                                                                                  | Push/pull directory synchronization with an asset, transferring only changed files                                  | [Sync](commands/sync.md)                                                    |
| `tag`, `tag-type`                                                                            | Tag and tag type management for asset categorization                                                                | [Tags](commands/tags.md)                                                    |
| `metadata`, `metadata-schema`                                                                | Metadata CRUD for assets, files, links, and databases; schema inspection                                            | [Metadata](commands/metadata.md)                                            |
| `comment`, `subscription`                                                                    | Review comments on an asset version, and asset event subscriptions                                                  | [Comments and Subscriptions](commands/comments-and-subscriptions.md)        |
| `search`                                                                                     | Search assets and files using Amazon OpenSearch Service                                                             | [Search](commands/search.md)                                                |
| `pipeline`, `pipeline template`, `pipeline tag-schema`                                       | Pipeline definitions, configuration templates, and template tag schemas                                             | [Pipelines](commands/pipelines.md)                                          |
| `workflow`, `workflow trigger`, `workflow execute`                                           | Workflow CRUD, file-upload triggers, and asset-less multi-file execution                                            | [Workflows](commands/workflows.md)                                          |
| `execution`                                                                                  | Global execution list, details, paged detail metadata, logs, abort, re-run, and permanent delete                    | [Executions](commands/executions.md)                                        |
| `role`, `role constraint`, `role user`                                                       | Role management, permission constraints, user-role assignments, and template import                                 | [Permissions](commands/permissions.md)                                      |
| `user cognito`, `api-key`                                                                    | Amazon Cognito user management and API key management                                                               | [Users and API Keys](commands/users-and-keys.md)                            |
| `compliance`, `compliance schema`, `compliance quarantine`, `compliance cascade`             | Compliance schemas, bindings, evaluation, quarantine, cascades, and the audit trail                                 | [Compliance](commands/compliance.md)                                        |
| `audit`                                                                                      | Search the audit logs: groups, search, results, show, stop, and CSV or NDJSON export                                | [Audit Log Search](commands/audit.md)                                       |
| `job`                                                                                        | List job kinds, create, list, get, and cancel jobs of the core Jobs framework                                       | [Jobs](commands/jobs.md)                                                    |
| `industry engineering bom`, `industry engineering plm`, `industry spatial`                   | BOM assembly, PLM XML import, and spatial GLB combination                                                           | [Industry](commands/industry.md)                                            |
| `version`                                                                                    | Print the installed VamsCLI version (`vamscli version`, or `vamscli --version`); needs no setup or login            | This page                                                                   |
| `edh workstation`, `edh catalog`, `edh admin`, `edh container`                               | EDH Workstations add-on: workstations, images, administration, AMI recipes, and container jobs                      | [EDH Workstations](../developer/addon/edh-workstations/cli-commands.md)     |
| `data-catalog status`, `data-catalog schema`, `data-catalog reprocess`, `data-catalog query` | Asset Data Catalog add-on: catalog status and schemas, reprocessing, queries and results                            | [Asset Data Catalog](../developer/addon/asset-data-catalog/cli-commands.md) |

---

## Quick Reference

### Setup and Authentication

```bash
vamscli setup https://your-vams-url.example.com
vamscli auth login -u admin@example.com
vamscli auth change-password -u admin@example.com
vamscli auth forgot-password -u admin@example.com
vamscli auth status
vamscli profile list
```

### Database and Asset Management

```bash
vamscli database list
vamscli database create -d my-database --description "Production assets"
vamscli bucket list --show-inactive
vamscli assets list -d my-database
vamscli assets create -d my-database --name "Bridge Model" --description "3D scan" --distributable
```

### File Operations

```bash
vamscli file upload model.gltf -d my-db -a my-asset
vamscli file list -d my-db -a my-asset --basic --auto-paginate
vamscli file info -d my-db -a my-asset -p "/model.gltf" --include-versions
```

### Zip Downloads

```bash
vamscli zip-download create -d my-db -a my-asset --whole-asset --wait --download-to ./downloads/
vamscli zip-download create -d my-db -a my-asset --folder /textures/ --format tar.gz
vamscli zip-download list
vamscli zip-download download -d my-db -a my-asset -r <requestId> --output ./asset.zip
```

### Directory Synchronization

```bash
vamscli sync file push ./models -d my-db -a my-asset --dryrun
vamscli sync file push ./models -d my-db -a my-asset --allow-modify
vamscli sync file pull ./models -d my-db -a my-asset --allow-modify
```

### Search and Metadata

```bash
vamscli search simple -q "training" --entity-types asset
vamscli search nlp -q "rusty pipe near the north tank"
vamscli metadata asset list -d my-db -a my-asset
vamscli metadata-schema list -d my-database -e assetMetadata
```

### Pipelines, Workflows, Executions, and Permissions

```bash
vamscli pipeline list -d my-database
vamscli pipeline list --auto-paginate --json-output
vamscli workflow list -d my-database
vamscli workflow execute --workflow-database-id GLOBAL -w workflow-123 --input-file my-db:asset1:/model.glb
vamscli execution list --status RUNNING
vamscli execution details metadata execution-123 --collection output --auto-paginate
vamscli role list
vamscli role constraint template import -j ./database-admin.json
```

### Users and API Keys

```bash
vamscli user cognito list
vamscli api-key create --name "CI Pipeline" --user-id bot@example.com --description "Build pipeline"
```

### Compliance

```bash
vamscli compliance schema create -n cad-quality --schema-file cad-quality.json
vamscli compliance bind -n cad-quality -d my-database
vamscli compliance evaluate -d my-database -a my-asset
vamscli compliance state -d my-database
vamscli compliance quarantine list
vamscli compliance audit --event-type quarantine_released --limit 100
```

### Audit Log Search

```bash
vamscli audit groups
vamscli audit search --action assetUpdate --from 7d
vamscli audit search --user carol --outcome denied --from 24h --json-output
vamscli audit results --handle <queryId> --all --max-rows 500
vamscli audit export --handle <queryId> --format csv -o audit.csv
vamscli audit stop --handle <queryId>
```

### Jobs

```bash
vamscli job kinds
vamscli job create --kind core.Example --param databaseId=my-db
vamscli job list --state RUNNING
vamscli job get -j <jobId>
vamscli job cancel -j <jobId> --confirm
vamscli job output-url <jobId> <outputId>
```

### Industry Commands

```bash
vamscli industry engineering bom bomassemble --json-file bom.json -d my-db
vamscli industry engineering plm plmxml import -d my-db --plmxml-dir /data/plm/export
vamscli industry spatial glbassetcombine -d my-db -a root-asset-id
```

---

## Additional Resources

-   [Getting Started](getting-started.md) -- First-time setup and authentication
-   [Installation and Profile Management](installation.md) -- Detailed installation and profiles
-   [Automation and Scripting](automation.md) -- JSON output, scripting patterns, and CI/CD integration
