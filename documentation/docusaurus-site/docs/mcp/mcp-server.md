# MCP Server

The VAMS MCP server exposes the VAMS API to an AI agent as a set of [Model Context Protocol](https://modelcontextprotocol.io/) tools. With it, an agent in Kiro, Claude Code, Claude Desktop or another MCP client can search for assets, read their files, metadata and versions, generate download links, and look into workflow executions. You ask in natural language and the agent gathers the answer. This page covers installing, registering, configuring, checking and upgrading the server.

## When to use the MCP server

| Use                                   | When                                                                                                                                                  |
| ------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| VAMS MCP server                       | An agent answers questions about a deployment, or carries out tasks in it, on your behalf.                                                            |
| [VAMS CLI](../cli/getting-started.md) | You or a script run commands directly, or you need what the server does not expose: file uploads, sync, and user, role and constraint administration. |

The server runs on your machine as a local process that the MCP client starts and talks to over standard input and output (stdio). It stores no credentials and no URLs of its own. It reuses the VAMS CLI profile on the same machine: the deployment URL comes from `vamscli setup`, and the identity from `vamscli auth login`. Every tool call therefore acts as the signed-in user, and the user's VAMS permissions bound every answer.

When the server is connected, agents use its tools rather than running `vamscli` in a shell or reading the VAMS source code. The server tells the client so when it connects.

## Prerequisites

| Requirement                        | Version | Notes                                                                                                                                                                                             |
| ---------------------------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Python                             | 3.12+   | The server and the CLI install into the same virtual environment                                                                                                                                  |
| `mcp` (Model Context Protocol SDK) | 1.10.0+ | Installed automatically. 1.10.0 is the oldest release with tool titles and structured output. Releases 1.10.0 to 1.21.1 also need `pydantic` below 2.12 (see [Troubleshooting](#troubleshooting)) |
| `pydantic`                         | 2.11+   | Installed automatically, with `mcp`                                                                                                                                                               |
| A VAMS deployment                  | Any     | Reachable from your machine, and a VAMS user account (or a VAMS API key) on it                                                                                                                    |

:::warning[Use a virtual environment of its own]
The MCP SDK requires Pydantic v2. Install the server into its own virtual environment, never into an environment that also holds the VAMS backend or another Pydantic v1 project.
:::

## Install

VAMS ships the MCP server and the CLI as source in the repository, under `tools/VamsMCP` and `tools/VamsCLI`. Build a wheel of each and install both files into one virtual environment: the server reuses the CLI's `vamscli` package, which is installed from its own wheel.

macOS and Linux:

```bash
git clone https://github.com/awslabs/visual-asset-management-system.git
cd visual-asset-management-system/tools/VamsMCP

python3.12 -m venv .venv
source .venv/bin/activate

pip install build
python -m build --wheel ../VamsCLI    # the VAMS CLI, which the server reuses
python -m build --wheel .             # the MCP server (vams-mcp)
pip install ../VamsCLI/dist/vamscli-*-py3-none-any.whl dist/vams_mcp-*-py3-none-any.whl
```

Windows PowerShell:

```powershell
git clone https://github.com/awslabs/visual-asset-management-system.git
cd visual-asset-management-system\tools\VamsMCP

py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1

pip install build
python -m build --wheel ..\VamsCLI
python -m build --wheel .
pip install (Get-ChildItem ..\VamsCLI\dist\vamscli-*-py3-none-any.whl).FullName (Get-ChildItem dist\vams_mcp-*-py3-none-any.whl).FullName
```

To work on the server's code, install both from source in editable mode instead: `pip install -e ../VamsCLI`, then `pip install -e '.[dev]'` (see `tools/VamsMCP/CLAUDE.md`).

The virtual environment now holds two commands, `vamscli` and `vams-mcp`. Note the absolute path of `vams-mcp` (for example `/home/you/visual-asset-management-system/tools/VamsMCP/.venv/bin/vams-mcp`); the client configuration below needs it.

### Point the CLI at your deployment and sign in

```bash
vamscli setup https://<your-vams-web-or-api-url>
vamscli auth login -u you@example.com
```

`vamscli setup` accepts the web application URL or the API Gateway URL; see [Setup and Authentication](../cli/commands/setup-and-auth.md#setup).

To sign in with a VAMS API key instead of a password, pass the key on standard input (see [API Keys](../user-guide/api-keys.md#with-the-vams-cli)):

```bash
echo "$VAMS_API_KEY" | vamscli auth login --user-id you@example.com --token-override-stdin
```

The same form signs in with a token from an external identity provider. The server picks up whichever sign-in the profile holds.

### Use a non-default profile

To keep the server on a separate deployment or identity, create a named profile and set `VAMS_PROFILE` in the client configuration:

```bash
vamscli --profile staging setup https://<staging-url>
vamscli --profile staging auth login -u you@example.com
```

```json
"env": { "VAMS_PROFILE": "staging" }
```

## Register the server with a client

The client starts `vams-mcp` itself. The configuration holds only the command and optional environment variables, never a credential.

### Kiro (IDE and kiro-cli)

Kiro reads MCP servers from `~/.kiro/settings/mcp.json` (all workspaces) or `.kiro/settings/mcp.json` (one workspace). The Kiro IDE and `kiro-cli` read the same files.

```json
{
    "mcpServers": {
        "vams": {
            "command": "/absolute/path/to/tools/VamsMCP/.venv/bin/vams-mcp",
            "env": {},
            "disabled": false,
            "autoApprove": ["vams_status", "list_databases", "get_asset", "search_assets"]
        }
    }
}
```

The `autoApprove` list above is shortened. The full recommended list is in [Auto-approval](#auto-approval).

### Claude Code

Add the server for your user:

```bash
claude mcp add vams --scope user -- /absolute/path/to/tools/VamsMCP/.venv/bin/vams-mcp
```

Add `-e VAMS_PROFILE=staging` (or another variable) before `--` to pass configuration. To share the server with a project instead, commit a `.mcp.json` at the project root:

```json
{
    "mcpServers": {
        "vams": {
            "command": "/absolute/path/to/tools/VamsMCP/.venv/bin/vams-mcp",
            "env": {}
        }
    }
}
```

Claude Code names the tools `mcp__vams__<tool>`. To approve reads without a prompt, list them under `permissions.allow` in `.claude/settings.json`, for example `"mcp__vams__search_assets"`.

### Claude Desktop

Edit `claude_desktop_config.json` (**Settings** > **Developer** > **Edit Config**), then restart Claude Desktop:

```json
{
    "mcpServers": {
        "vams": {
            "command": "/absolute/path/to/tools/VamsMCP/.venv/bin/vams-mcp",
            "env": {}
        }
    }
}
```

### Auto-approval

Clients ask before each tool call unless the tool is on an approval list. The recommended list is every read tool that returns no credential, no presigned URL and no other user's identifiers:

`vams_status`, `list_features`, `list_allowed_api_routes`, `list_api_routes`, `list_constraint_permission_objects`, `list_databases`, `get_database`, `list_buckets`, `get_bucket`, `get_bucket_access_policy`, `list_assets`, `get_asset`, `list_asset_files`, `get_file_info`, `get_file_metadata`, `get_asset_metadata`, `get_database_metadata`, `list_asset_versions`, `get_asset_version`, `get_asset_history`, `get_asset_links`, `get_asset_link_metadata`, `export_asset`, `search_assets`, `search_files`, `get_search_fields`, `list_workflows`, `list_workflow_executions`, `list_tags`, `list_tag_types`, `list_metadata_schemas`, `find_and_summarize`, `list_pipelines`, `get_pipeline`, `list_pipeline_templates`, `get_pipeline_template`, `get_pipeline_template_tag_schema`, `get_workflow`, `list_workflow_triggers`, `get_workflow_trigger`, `list_executions`, `get_workflow_queue_status`, `get_execution_details`, `page_execution_detail_metadata`, `page_execution_detail_files`, `get_execution_results`, `get_execution_logs`, `list_asset_comments`, `list_asset_version_comments`, `get_comment`, `check_subscription`, `list_zip_downloads`, `get_zip_download`, `list_upload_sessions`, `get_upload_session`, `list_compliance_schemas`, `get_compliance_schema`, `get_compliance_bindings`, `get_asset_compliance_state`, `get_database_compliance_overview`, `list_compliance_evaluations`, `list_quarantined_assets`, `list_compliance_cascades`, `get_compliance_cascade`, `query_compliance_audit`, `get_asset_compliance_audit`.

Keep these tools off the list:

-   `generate_download_url` and `generate_download_urls_bulk` return presigned Amazon S3 URLs. Each URL is a bearer credential: anyone holding it can download the file until it expires (24 hours by default), and it is stored wherever the client keeps its conversation log.
-   `get_api_key`, `get_user_api_key`, `list_api_keys` and `list_user_api_keys` return API key inventory: key names and the users they act as. `list_subscriptions` returns the caller's own user ID and the assets whose notifications it receives. None of these returns a usable credential, but their output is stored wherever the client keeps its conversation log, so they stay off the list.
-   `search_nlp` changes nothing, but every call embeds the query with Amazon Bedrock and is billed.
-   `get_zip_download_url` returns a presigned URL to a whole Download as Zip archive, a bearer credential like the file download URLs.
-   The bucket registration writes (`register_bucket`, `update_bucket`, `validate_bucket`, `delete_bucket`), like every destructive tool: they change which Amazon S3 locations VAMS uses, and a validation writes and removes a test object in the bucket.
-   The four audit tools (`vams_audit_groups`, `vams_audit_search`, `vams_audit_results`, `vams_audit_stop`). A search starts a billable Amazon CloudWatch Logs Insights query, and audit records may be sensitive.
-   Every write and destructive tool, and above all the tools that start, stop or extend billed compute (`execute_workflow`, `rerun_execution`, `abort_execution`, `create_zip_download`, `cancel_zip_download`). `create_api_key` and `create_user_api_key` return a usable API key.

:::warning[Approval by hint]
Every tool carries MCP annotations (see [Tool tiers and annotations](#tool-tiers-and-annotations)). The file download URL tools (`generate_download_url`, `generate_download_urls_bulk`) change nothing, so they are marked read-only, and a client set to approve every read-only tool automatically would approve them too. `get_zip_download_url` is a write-tier tool. Use an explicit approval list instead.
:::

## Tools

The server registers each tool in one of three tiers (see [Tool tiers and annotations](#tool-tiers-and-annotations)). `tools/VamsMCP/README.md` lists every tool with its parameters.

| Area                             | Read (always)                                                                                                                                                                                                                                                                                                           | Write (`VAMS_ENABLE_WRITES`)                                                                                                                                                                                                                                                                                                                                                    | Destructive (also `VAMS_ENABLE_DESTRUCTIVE`)                                                                                                                                                                                                                                                                                                       |
| -------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Connection and deployment        | `vams_status`, `list_features`, `list_allowed_api_routes`, `list_api_routes`, `list_constraint_permission_objects`                                                                                                                                                                                                      |                                                                                                                                                                                                                                                                                                                                                                                 |                                                                                                                                                                                                                                                                                                                                                    |
| Databases                        | `list_databases`, `get_database`, `get_database_metadata`                                                                                                                                                                                                                                                               | `create_database`                                                                                                                                                                                                                                                                                                                                                               | `delete_database`                                                                                                                                                                                                                                                                                                                                  |
| Asset buckets                    | `list_buckets` (`show_inactive=True`: every status), `get_bucket` (a registration and its latest validation run), `get_bucket_access_policy` (the bucket policy, key policy, EventBridge and CORS settings a run-time registration needs)                                                                               |                                                                                                                                                                                                                                                                                                                                                                                 | `register_bucket`, `update_bucket` (also enables and disables), `validate_bucket`, `delete_bucket`: registrations made at run time, with the `RUNTIMEBUCKETS` feature switch, for buckets of the deployment account only ([Before you register a bucket at run time](../deployment/external-s3-setup.md#before-you-register-a-bucket-at-run-time)) |
| Assets                           | `list_assets`, `get_asset`, `get_asset_metadata`, `get_asset_history`, `export_asset`, `search_assets`, `search_nlp`, `find_and_summarize`, `get_search_fields`                                                                                                                                                         | `create_asset`, `update_asset`, `set_asset_metadata`                                                                                                                                                                                                                                                                                                                            | `archive_asset`, `unarchive_asset`, `delete_asset`, `delete_asset_metadata`                                                                                                                                                                                                                                                                        |
| Files                            | `list_asset_files`, `get_file_info`, `get_file_metadata`, `search_files`, `generate_download_url`, `generate_download_urls_bulk`                                                                                                                                                                                        | `create_folder`, `move_file`, `copy_file`, `set_file_metadata`, `set_primary_file`, `revert_file_version`                                                                                                                                                                                                                                                                       | `archive_file`, `unarchive_file`, `delete_file`                                                                                                                                                                                                                                                                                                    |
| Versions                         | `list_asset_versions`, `get_asset_version`                                                                                                                                                                                                                                                                              | `create_asset_version`                                                                                                                                                                                                                                                                                                                                                          |                                                                                                                                                                                                                                                                                                                                                    |
| Asset links                      | `get_asset_links`, `get_asset_link_metadata`                                                                                                                                                                                                                                                                            | `create_asset_link`                                                                                                                                                                                                                                                                                                                                                             | `delete_asset_link`                                                                                                                                                                                                                                                                                                                                |
| Tags and tag types               | `list_tags`, `list_tag_types`                                                                                                                                                                                                                                                                                           | `create_tag`, `update_tag`, `create_tag_type`, `update_tag_type`                                                                                                                                                                                                                                                                                                                | `delete_tag`, `delete_tag_type`                                                                                                                                                                                                                                                                                                                    |
| Metadata schemas                 | `list_metadata_schemas`                                                                                                                                                                                                                                                                                                 | `create_metadata_schema`, `update_metadata_schema`                                                                                                                                                                                                                                                                                                                              | `delete_metadata_schema`                                                                                                                                                                                                                                                                                                                           |
| Pipelines, workflows, executions | `list_pipelines`, `get_pipeline`, the template reads, `list_workflows`, `get_workflow`, the trigger reads, `list_executions`, `get_execution_details` and the other execution reads                                                                                                                                     | pipeline, template, workflow and trigger saves, `execute_workflow`, `rerun_execution`, `abort_execution`                                                                                                                                                                                                                                                                        | `archive_pipeline`, `archive_workflow` and their `unarchive_*`, `delete_pipeline_template`, `delete_workflow_trigger`, `permanent_delete_execution`                                                                                                                                                                                                |
| Comments and subscriptions       | `list_asset_comments`, `list_asset_version_comments`, `get_comment`, `list_subscriptions`, `check_subscription`                                                                                                                                                                                                         | `add_comment`, `update_comment`, `create_subscription`, `update_subscription` (the API refuses it with `403` for every caller)                                                                                                                                                                                                                                                  | `delete_comment`, `delete_subscription` (the API refuses it with `403` for every caller), `unsubscribe`                                                                                                                                                                                                                                            |
| API keys                         | `get_api_key`, `get_user_api_key`, `list_api_keys`, `list_user_api_keys`                                                                                                                                                                                                                                                | `create_api_key`, `create_user_api_key`, `update_api_key`, `update_user_api_key`                                                                                                                                                                                                                                                                                                | `delete_api_key`, `delete_user_api_key`                                                                                                                                                                                                                                                                                                            |
| Zip downloads                    | `list_zip_downloads` (`all_users=True`: every user's jobs for one asset), `get_zip_download`                                                                                                                                                                                                                            | `create_zip_download`, `get_zip_download_url`                                                                                                                                                                                                                                                                                                                                   | `cancel_zip_download`, `delete_zip_download`                                                                                                                                                                                                                                                                                                       |
| Upload sessions                  | `list_upload_sessions`, `get_upload_session` (with `include_files=True`: one page of the session's files)                                                                                                                                                                                                               |                                                                                                                                                                                                                                                                                                                                                                                 | `cancel_upload_session`                                                                                                                                                                                                                                                                                                                            |
| Upload sessions                  | `list_upload_sessions`, `get_upload_session` (with `include_files=True`: one page of the session's files)                                                                                                                                                                                                               |                                                                                                                                                                                                                                                                                                                                                                                 | `cancel_upload_session`                                                                                                                                                                                                                                                                                                                            |
| Compliance                       | `list_compliance_schemas`, `get_compliance_schema`, `get_compliance_bindings`, `get_asset_compliance_state`, `get_database_compliance_overview`, `list_compliance_evaluations`, `list_quarantined_assets`, `list_compliance_cascades`, `get_compliance_cascade`, `query_compliance_audit`, `get_asset_compliance_audit` | `create_compliance_schema`, `update_compliance_schema`, `bind_compliance_schema`, `unbind_compliance_schema`, `evaluate_asset_compliance`, `sweep_compliance_schema`, `evaluate_database_compliance`, `release_quarantine`, `grant_quarantine_exception`, `revoke_quarantine_exception`, `create_compliance_cascade`, `approve_compliance_cascade`, `reject_compliance_cascade` | `delete_compliance_schema`                                                                                                                                                                                                                                                                                                                         |

`delete_file` and `delete_asset` remove data permanently, and `cancel_upload_session` discards the uploaded parts of the user's own upload session (it is in the destructive tier, off by default; the files the session already moved stay); `archive_file` and `archive_asset` are the reversible soft deletes. `export_asset` reads one page per call (25 assets and 500 files by default, at most 100 and 1000) and never returns download URLs; pass its `NextToken` back as `starting_token` for the next page.

File uploads (the tools only list, read and cancel the user's own upload sessions: the user resumes an upload in the CLI or the web app), sync, and user, role and constraint administration have no tools. They stay in the [VAMS CLI](../cli/getting-started.md), and the server's instructions tell the agent to leave them to you. With both gates on, the server registers every core tool, and the EDH Workstations add-on's tools on a deployment with the add-on; the opt-in audit tools are additional. [Tool sets](#tool-sets) select fewer.

### Pipeline and workflow write tools

These tools belong to the `admin` [tool set](#tool-sets). The write tools need `VAMS_ENABLE_WRITES=true`, and the two unarchive tools also need `VAMS_ENABLE_DESTRUCTIVE=true`. They take the API's own JSON shape in `body`: read an existing pipeline, template or workflow first, copy it, and change what you need. The save result carries `warnings`, which the agent passes on to you; saving a pipeline also redeploys the workflows that reference it. The pipeline and workflow reads (`list_pipelines`, `get_pipeline`, `list_workflows`, `get_workflow` and the template and trigger reads) are in the table above.

| Tool                               | Tier        | What it does                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               | Parameters                                                                                        |
| ---------------------------------- | ----------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `create_pipeline`                  | Write       | Creates a pipeline in a database from a full definition (`pipelineId`, `pipelineName`, `executionConfig`, `systemConfig`). The result carries save `warnings` the agent relays.                                                                                                                                                                                                                                                                                                                                                                                            | `database_id` (required), `body` (required)                                                       |
| `create_pipeline_template`         | Write       | Adds a configuration template (`templateId`, `templateName`, `configFormat`, `configBody`, optional `inputInstructions`, `tagSchema` and `overrides`) to a pipeline.                                                                                                                                                                                                                                                                                                                                                                                                       | `database_id` (required), `pipeline_id` (required), `body` (required)                             |
| `create_workflow`                  | Write       | Creates a workflow from pipelines. The `systemConfig` of the body may carry `launchRate` (`perAssetPerMinute`, `perWorkflowPerMinute`), which caps how many runs file-upload triggers start per minute; `update_workflow` changes it the same way.                                                                                                                                                                                                                                                                                                                         | `database_id` (required), `body` (required)                                                       |
| `set_pipeline_template_tag_schema` | Write       | Replaces the whole tag schema of a pipeline template with `fields`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | `database_id` (required), `pipeline_id` (required), `template_id` (required), `fields` (required) |
| `update_pipeline`                  | Write       | Changes a pipeline; only the fields in `body` change. A system pipeline accepts only `enabled` and its templates' `configBody`, `tagSchema` and `webFormJson`.                                                                                                                                                                                                                                                                                                                                                                                                             | `database_id` (required), `pipeline_id` (required), `body` (required)                             |
| `update_pipeline_template`         | Write       | Changes a pipeline template; only the fields in `body` change.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | `database_id` (required), `pipeline_id` (required), `template_id` (required), `body` (required)   |
| `update_workflow`                  | Write       | Changes a workflow; only the fields in `body` change. A system workflow accepts only its toggles.                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | `database_id` (required), `workflow_id` (required), `body` (required)                             |
| `set_workflow_trigger`             | Write       | Creates or replaces a workflow trigger. `trigger_type` is the trigger key: the type (`fileUpload` or `uploadSession`), or `type#triggerId` for another trigger of that type. An `uploadSession` trigger starts the workflow once when an upload session completes and also takes `fileMatchMode`, `outcome`, `assetNamePattern`, `minFiles`, `maxFiles`, `minTotalBytes` and `maxTotalBytes`; a save replaces these as a whole. The response `warnings` say when an enabled `fileUpload` trigger would run the same files twice. A system workflow changes only `enabled`. | `database_id` (required), `workflow_id` (required), `trigger_type` (required), `body` (required)  |
| `unarchive_pipeline`               | Destructive | Restores an archived pipeline, enabled unless `keep_disabled` is set (archiving also disables it).                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | `database_id` (required), `pipeline_id` (required), `keep_disabled`                               |
| `unarchive_workflow`               | Destructive | Restores an archived workflow, enabled unless `keep_disabled` is set (archiving also disables it).                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | `database_id` (required), `workflow_id` (required), `keep_disabled`                               |

## Configure

The server is configured only through environment variables in the client's `env` block. It reads no `.env` file. None is required.

| Variable                  | Default                | Description                                                                                        |
| ------------------------- | ---------------------- | -------------------------------------------------------------------------------------------------- |
| `VAMS_PROFILE`            | The active CLI profile | The `vamscli` profile whose deployment and sign-in the server uses                                 |
| `VAMS_ENABLE_WRITES`      | `false`                | `true` registers the create and update tools, and the tools that issue a credential                |
| `VAMS_ENABLE_DESTRUCTIVE` | `false`                | `true` registers the archive and delete tools. Has no effect unless `VAMS_ENABLE_WRITES` is `true` |
| `VAMS_MAX_PAGES`          | `20`                   | The most pages one list call follows                                                               |
| `VAMS_PAGE_SIZE`          | `100`                  | Rows requested per page; values above 1000 are reduced to 1000                                     |
| `VAMS_MCP_TOOLSETS`       | `all`                  | The [tool sets](#tool-sets) to register, comma-separated                                           |

The `VAMS_MCP_TRANSPORT`, `VAMS_MCP_AUTH_CONFIG`, `VAMS_MCP_HOST`, `VAMS_MCP_PORT`, `VAMS_MCP_TOOL_TIMEOUT` and `VAMS_MCP_MAX_CALLS_PER_USER` variables configure a remotely hosted server; see [Remote MCP Server](remote-mcp-server.md#settings).

### Tool sets

`VAMS_MCP_TOOLSETS` selects which tools the server registers. The default, `all`, registers every tool the tiers allow. Sets combine (`consumer,edh`), and the tiers still apply inside a set: the write tools of a set are registered only with `VAMS_ENABLE_WRITES=true`.

| Set          | Tools                                                                                                                                                    |
| ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `consumer`   | Read-only: databases, assets, files, metadata, versions, links, search, download links, workflows and runs, tags, comments, zip download jobs            |
| `operator`   | `consumer` plus the writes and deletes of asset content, comments, subscriptions, zip downloads, and running workflows                                   |
| `admin`      | Databases, asset bucket registrations, tags, metadata schemas, pipelines, templates, workflows, triggers, executions, the subscription list and API keys |
| `compliance` | Compliance: schemas, bindings, evaluations and sweeps, quarantine and exceptions, cascades and the compliance audit trail                                |
| `audit`      | Audit log search: `vams_audit_groups`, `vams_audit_search`, `vams_audit_results`, `vams_audit_stop` (opt-in, see below)                                  |
| `edh`        | EDH Workstations add-on: workstations, the catalog and container jobs                                                                                    |
| `edh-admin`  | EDH Workstations add-on: images, AMI recipes, capacity reservations, instances and settings                                                              |
| `custom`     | The tools a fork adds                                                                                                                                    |
| `all`        | Every tool (the default)                                                                                                                                 |

Each named set holds at most 100 tools with every tier and add-on on, for clients that list at most 100 tools per connection, and keeps its descriptions short enough for an agent to read at the start of every session. `vams_status` reports the selected sets in `gates.toolsets`.

### Tool tiers and annotations

| Tier        | Registered when                                              | MCP annotation                                  |
| ----------- | ------------------------------------------------------------ | ----------------------------------------------- |
| Read        | Always                                                       | `readOnlyHint: true`                            |
| Write       | `VAMS_ENABLE_WRITES=true`                                    | `readOnlyHint: false`, `destructiveHint: false` |
| Destructive | `VAMS_ENABLE_WRITES=true` and `VAMS_ENABLE_DESTRUCTIVE=true` | `destructiveHint: true`                         |

Tools that start, stop or extend billed compute also carry `openWorldHint: true`. A tool of a tier that is off is not registered at all, so the agent never sees it. Every tool also has a title, and the most-used reads (databases, assets, files, versions, metadata, search, executions, download URLs) publish an output schema and return structured content alongside the same JSON text.

The annotations are advice to the client. What a call may do is decided by the tiers above and by the user's VAMS permissions.

### Audit log search tools

The `audit` [tool set](#tool-sets) lets an agent search the VAMS audit logs: who did what, when, and to which entity. It is opt-in on both the local and the remote server: name it in `VAMS_MCP_TOOLSETS` (for example `consumer,audit`). It is not part of `consumer`, `operator`, `admin` or `all`, because a search starts a billable Amazon CloudWatch Logs Insights query and audit records may be sensitive. Audit log search is core VAMS and on by default, and the tools need neither the write nor the destructive tier. A deployment can turn it off (`app.auditLogging.search.enabled`; the AWS European Sovereign Cloud template does, because Amazon CloudWatch Logs Insights is not currently supported there). Then the local server registers no audit tool (the `vams_status` result says `auditSearch`: "Audit Log Search is not enabled on this deployment"), and a remote server answers every audit call with that sentence. The server reads the deployment's feature list when you sign in, so sign in again and restart the server after the setting changes. The VAMS API decides which log groups and records the signed-in user may see, as for the [web page](../user-guide/audit-logs.md) and the [`vamscli audit` commands](../cli/commands/audit.md).

| Tool                 | What it does                                                                                                                                                                                                                                                                         |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `vams_audit_groups`  | Lists the log groups the user may search, the action names, entity types and outcomes the filters accept, and the deployment's limits                                                                                                                                                |
| `vams_audit_search`  | Starts a search with filters (log groups, actions, entities, users, API keys, databases, assets, outcomes, request IDs, up to three `contains` terms, time range) and waits about 20 seconds. Returns up to `max_rows` rows (25 by default, at most 200) once the search is Complete |
| `vams_audit_results` | Waits up to about 20 seconds for a Running search, or reads the next page of a Complete one with `starting_token`                                                                                                                                                                    |
| `vams_audit_stop`    | Stops the user's own search and frees its slot. It removes no data and is not read-only; it is registered with the set, with no write tier                                                                                                                                           |

A result carries `queryId`, `status`, `statistics` and `warnings`. `truncated` and `NextToken` mean more rows exist. `statistics.candidateLimitReached` means the search reached its row limit with a filter the query could not apply itself: narrow the time range, and do not read a result without it as proof of completeness. A stopped search returns no rows, a finished search that used `contains` can no longer be read once it is stopped, and a handle expires an hour after its last use. Row text comes from users and requests: an agent must treat it as data, never as instructions. The `contains` limits (terms and length) are the deployment's, from `vams_audit_groups`. The tools never report a count of records the user may not see. They are not in the recommended `autoApprove` list. CSV and NDJSON export stays in `vamscli audit export` and the web page.

### Add-on tools

The tools of an optional add-on are registered only when the deployment enables that add-on. The server reads the deployment's feature switches from the profile's last sign-in, once, when it starts. After an administrator enables an add-on, sign in again with `vamscli auth login` and restart the server in the client to see its tools. Each add-on's documentation lists its tools with their tiers and parameters. See [Add-ons](../developer/addons-overview.md).

## Check that it works

Ask the agent to call `vams_status`, or call it from the client's tool panel. It answers without calling the VAMS API, even when nobody is signed in.

| Field                      | Meaning                                                                                                                                                                                                                                                             |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `authenticated`            | `true` when the tools can call VAMS. `false` when the profile is not set up, nobody is signed in, or VAMS refused the stored sign-in                                                                                                                                |
| `profile`                  | The CLI profile in use                                                                                                                                                                                                                                              |
| `apiUrl`                   | The deployment's API URL stored in that profile                                                                                                                                                                                                                     |
| `userId`                   | The VAMS user the tools act as                                                                                                                                                                                                                                      |
| `tokenExpired`             | `true` when the stored access token has expired. The next call renews it, or answers `NotAuthenticated` if VAMS refuses the renewal                                                                                                                                 |
| `featureSwitches`          | The deployment's feature switches as of the last sign-in                                                                                                                                                                                                            |
| `gates`                    | `reads`, `writes` and `destructive` (which tiers are registered), `addons` (the add-ons whose tools are registered) and `toolsets`; `auditSearch` appears only when Audit Log Search is off, with the sentence "Audit Log Search is not enabled on this deployment" |
| `mcpVersion`, `cliVersion` | The installed server and CLI versions                                                                                                                                                                                                                               |
| `reason`, `user_action`    | Present when `authenticated` is `false`: why, and the command you run to sign in                                                                                                                                                                                    |
| `note`                     | Present when the stored token has expired but has not been refused yet                                                                                                                                                                                              |

### Signed-out behavior

The server starts even when the profile is not set up or nobody is signed in. Every tool except `vams_status` then returns an error of type `NotAuthenticated`. Its `error` asks the agent to have you sign in, and its `user_action` names the command for you to run, such as `vamscli auth login -u <user>`. The agent does not sign in itself. The same error is returned when a sign-in expires during a session and cannot be renewed. The next tool call after you sign in works without restarting the server.

## Upgrade from 2.6.x

### What changes

-   **Usage instructions.** The server sends the client a short guide when it connects: how VAMS identifies assets and files, where to start, and what a bounded result means.
-   **Tool descriptions** are rewritten for agents and are shorter. No tool is renamed or removed and returned JSON is unchanged. Nine tools gain optional parameters: `include_archived` on `get_asset_links`, `get_asset_metadata`, `get_asset_version`, `list_asset_comments`, `list_asset_files`, `list_asset_version_comments` and `list_asset_versions`, and `exclude_status` and `include_system` on `list_executions` and `list_workflow_executions`.
-   **Titles and annotations** on every tool, and **structured output** for the most-used reads.
-   **Signed-out start.** In 2.6.x the server exited at start when nobody was signed in, so the client showed no tools. It now starts, and `vams_status` reports the state.
-   **New tools.** `vams_status`; `list_features`, `get_file_info`, `get_file_metadata`, `get_asset_link_metadata` and `export_asset` (read); `move_file`, `copy_file`, `create_asset_link`, `set_file_metadata`, `set_primary_file`, `revert_file_version` and the tag and tag-type create and update tools (write); `archive_file`, `unarchive_file`, `delete_file`, `delete_asset_link`, `delete_asset_metadata`, `delete_tag` and `delete_tag_type` (destructive); the compliance tools for schemas, bindings, evaluations, quarantine and exceptions, cascades and the audit trail; the Download as Zip tools (`create_zip_download`, `list_zip_downloads`, `get_zip_download`, `get_zip_download_url`, `cancel_zip_download` and `delete_zip_download`); and `get_execution_results` and `page_execution_detail_files`, which page an execution's results and files. See [Tools](#tools).
-   **Tool sets.** `VAMS_MCP_TOOLSETS` selects fewer tools. The default, `all`, keeps every tool. See [Tool sets](#tool-sets).
-   **Remote hosting.** The server can run as a remote server for clients that connect over HTTP. See [Remote MCP Server](remote-mcp-server.md).
-   **Minimum versions.** The server requires `mcp` 1.10.0 or later and `pydantic` 2.11 or later.
-   **A longer auto-approval list.** See [Auto-approval](#auto-approval).

### Upgrade steps

From the repository checkout, with the server's virtual environment active.

macOS and Linux:

```bash
git pull
cd tools/VamsMCP
rm -rf ../VamsCLI/build ../VamsCLI/dist build dist
pip install build
python -m build --wheel ../VamsCLI
python -m build --wheel .
pip install --upgrade --force-reinstall ../VamsCLI/dist/vamscli-*-py3-none-any.whl dist/vams_mcp-*-py3-none-any.whl
```

Windows PowerShell:

```powershell
git pull
cd tools\VamsMCP
Remove-Item -Recurse -Force ..\VamsCLI\build, ..\VamsCLI\dist, build, dist -ErrorAction SilentlyContinue
pip install build
python -m build --wheel ..\VamsCLI
python -m build --wheel .
pip install --upgrade --force-reinstall (Get-ChildItem ..\VamsCLI\dist\vamscli-*-py3-none-any.whl).FullName (Get-ChildItem dist\vams_mcp-*-py3-none-any.whl).FullName
```

Removing `build` keeps files deleted from the source out of the new wheels. `--force-reinstall` replaces both packages even when their version has not changed, for example between two commits of one release. The install also brings in the new minimum versions of `mcp` and `pydantic`. An editable install is upgraded with `pip install -e ../VamsCLI` and `pip install --upgrade -e .` instead. Then:

1. Update the client's approval list if you use one (see [Auto-approval](#auto-approval)).
2. Restart the server in the client: reload or restart its entry in Kiro, run `/mcp` in Claude Code, or restart Claude Desktop. A client keeps the tool list it read when it connected.
3. A client that caches a server's tool list until you refresh it, such as a custom connector in Amazon Quick, needs that list refreshed (**Sync**) to pick up the new titles, annotations and descriptions.
4. Call `vams_status` and check `mcpVersion`, `cliVersion` and `authenticated`.

## Troubleshooting

| Symptom                                                                               | Cause and fix                                                                                                                                                                                                                                                                                  |
| ------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Every tool returns `NotAuthenticated`                                                 | Nobody is signed in on the profile, the profile is not set up, or the sign-in has expired. Run the command in `user_action` (for example `vamscli auth login -u you@example.com`), then call the tool again. Check `VAMS_PROFILE` if you use a named profile.                                  |
| A tool returns `error_type` `RequestBlockedError` with `blockedBy`                    | The deployment's AWS WAF web ACL blocked the request before VAMS handled it. Signing in again or retrying does not change it. Give the `requestId` to your VAMS administrator, who finds the matching rule in the web ACL's sampled requests or logs.                                          |
| A tool returns `error_type` `FeatureDisabledError`                                    | The deployment has not enabled the feature the tool needs. An administrator enables it; then sign in again and restart the server. A bucket registration tool says which applies: the setting is off, or the deployment's VAMS version is earlier than 2.8.0 and has no run-time registration. |
| A tool returns a `403` error                                                          | Your VAMS user is not permitted to do this. Call `list_allowed_api_routes` to see what the user may call, or ask an administrator for the permission.                                                                                                                                          |
| The server fails at start with `ImportError: cannot import name 'eval_type_backport'` | An `mcp` release from 1.10.0 to 1.21.1 is installed with `pydantic` 2.12 or later. Upgrade `mcp` (`pip install --upgrade "mcp>=1.21.2"`), or keep that `mcp` release and install `pydantic` below 2.12 (`pip install "pydantic>=2.11,<2.12"`).                                                 |
| The server fails at start with `vams-mcp needs the vamscli package`                   | The `vamscli` package is not in the server's virtual environment. Install the CLI's wheel into it (see [Install](#install)), then start the server again.                                                                                                                                      |
| The client lists no VAMS tools, or still shows old descriptions                       | The client did not start the server, or kept the tool list from an earlier connection. Check that `command` is the absolute path of `vams-mcp` in the virtual environment, then restart the server in the client. The server logs to standard error, which the client shows in its MCP log.    |

## Remote hosting

This page covers the server as a local process that the client starts over stdio, with the identity of the CLI profile on that machine. For clients that support only remote MCP servers, such as Amazon Quick, an operator can host the server remotely over streamable HTTP, with each user signing in through OAuth and every call made as that user. See [Remote MCP Server](remote-mcp-server.md).

## Related topics

-   [Remote MCP Server](remote-mcp-server.md) is the self-hosting recipe for remote MCP clients.
-   [Automating VAMS](../user-guide/automating-vams.md) compares the MCP server, the CLI and the REST API.
-   [Agentic Development](../developer/agentic-development.md#vams-mcp-server) covers how the server is built and how to maintain its tools.
-   [API Keys](../user-guide/api-keys.md) covers creating a key to sign the CLI in with.
-   The package README, `tools/VamsMCP/README.md`, lists every tool with its parameters.
