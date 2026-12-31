# OpenSearch

VAMS uses Amazon OpenSearch to power asset and file search. Search is optional: enable at most one of Amazon OpenSearch Serverless (`app.openSearch.useServerless`) or a provisioned Amazon OpenSearch Service domain (`app.openSearch.useProvisioned`), or disable both to deploy without search. Natural-language (vector) search is a separate capability that does not use OpenSearch; see [Relationship to vector search](#relationship-to-vector-search). This page describes what developers and operators need to know for each mode: setup, how indexes and reindexing work, network access, and limits.

For the full list of configuration options, see the [Configuration reference](../deployment/configuration-reference.md#amazon-opensearch-service-appopensearch). For network topology, see [Network architecture](../architecture/networking.md#opensearch-serverless-interface-endpoint).

## Dual-index architecture

Both modes use the same two indexes: an **asset index** and a **file index** (`vams-assets-v3` and `vams-files-v3`). The index mappings use `flat_object` for metadata (`MD_`) and file attribute (`AB_`) fields to prevent field explosion, and a derived `geo_MD_location` field of type `geo_shape` for geospatial search.

### How indexes are created

The index mappings are created by a CloudFormation custom resource (the **schema-deploy** function) that runs during deployment. It connects to the collection or domain endpoint and creates each index with the correct mappings, checking `indices.exists` first so it is **idempotent** — a redeploy never recreates or overwrites an existing index. On an existing index it only sends a put-mapping that adds the lower-cased value copy fields (`txt_md_values` on both indexes, `txt_ab_values` on the file index); no existing field changes. The indexers fill those fields with each document's metadata and attribute values in lower case, and keyword search matches them ignoring letter case, because a case-insensitive query on a `flat_object` `_value` field matches nothing on OpenSearch 3.x. Documents written before the upgrade carry the copy once the `searchValueCopies` step of the [migration](../deployment/update-the-solution.md#v26-to-v27) (or any reindex) has re-sent them.

:::important
The schema-deploy custom resource is the **only** component that creates the index mappings. The indexers and the reindex utility only write documents; they assume the index and its mappings already exist. If documents are written to a missing index, OpenSearch would auto-create it with incorrect dynamic mappings. Always let the schema-deploy resource create the indexes before reindexing.
:::

### How indexing and reindexing work

At runtime, asset and file changes flow through Amazon DynamoDB streams to the **asset indexer** and **file indexer** Lambda functions, which write documents into the indexes. The indexers read the endpoint and index names from AWS Systems Manager (SSM) parameters written at deploy time, and sign requests with SigV4.

Usage counters (`num_um_*` and `date_um_*`, see [Usage counters](../api/search.md#usage-counters)) take a second path. The usage metrics table has a `NEW_IMAGE` stream that only the **usage metrics index sync** function reads, with a 60-second batching window: it keeps the newest image per asset or file and sends one bulk request of partial `update` actions per index, so a burst of downloads is a few small requests, never a reindex. A document that does not exist yet is skipped; the asset and file indexers read the current counters each time they write a full document, so an edit or a reindex keeps them. The schema-deploy resource adds the usage fields to an existing index with the same put-mapping, on every deployment. Bulk `update` works on a provisioned domain and on a Serverless collection of type `SEARCH`, the type VAMS creates. Without OpenSearch, or with `app.usageMetrics.enabled` off, the sync is not deployed (the table's stream stays on, unread), and with the switch off the indexers write no usage fields. A batch that fails five retries, or is older than six hours, goes to the sync's dead-letter queue (`UsageMetricsIndexSyncDLQ`, with an alarm); it holds the stream position of the batch, not the counters. To recover, run the [Reindex utility](utilities/reindex.md) (the indexers write the current counters of every document), then purge the queue. Counter changes made while the sync was off or failing reach the index at the next reindex. Counters of a file whose path is too long for the table's sort key (rows keyed by a hash of the path) are not synced, because the row does not carry the path; they reach search at the next reindex. Search counts start from the first activity after the upgrade to v2.8.0, or when the asset is edited or reindexed; counts recorded earlier show on the asset and database pages but not in search.

A reindex also writes the current usage counters, because the indexers read each entity's counter row when they write its document; the v2.8.0 migration relies on this to put the counters held at the upgrade into search. The sync has a `usageMetricsIndexSyncIteratorAge` alarm (the oldest stream record read is over 10 minutes old, Maximum over 15 minutes) beside its dead-letter alarm.

To (re)populate the indexes from the source data in DynamoDB and Amazon S3 — for example after an index-name change, a schema change, or a fresh collection — use the [Reindex utility](utilities/reindex.md), or set `app.openSearch.reindexOnCdkDeploy = true` for a single deployment (then set it back to `false`). Reindexing requires the index mappings to already exist (see above).

### Indexed fields the web UI depends on

Two indexed fields change what the search page can do, and both are populated by the indexers, so a document only carries them once it has been indexed or reindexed:

-   **`geo_MD_location`** — the derived `geo_shape` the indexer builds from each asset's or file's location metadata. The geospatial filter queries this field only, so a document that does not carry it is not returned by the filter until it is reindexed. The map view is more forgiving: when `geo_MD_location` is absent it falls back to reading a `location` metadata field (GeoJSON, or a `{longitude, latitude, altitude}` object) and then to separate `latitude` and `longitude` metadata fields, so such documents still plot on the map while remaining invisible to the filter.
-   **`previewFileKey`** — the asset's preview image key. When the field is present in the index, the web UI renders the thumbnail straight from it and skips the per-asset preview API call, which is what makes thumbnails load quickly on a large result page. When it is absent, the UI falls back to resolving the asset-level preview image through the API.

## Serverless

Amazon OpenSearch Serverless auto-scales compute and removes cluster management. Enable it with `app.openSearch.useServerless.enabled = true`.

### Generations

A Serverless collection is created inside a collection group whose **generation** is set by `app.openSearch.useServerless.nextGen`:

-   **Next-generation (`nextGen = true`, default for commercial):** supports scale-to-zero (a minimum OCU of `0`), faster autoscaling, and per-collection-group OCU capacity limits. Requires standby replicas (`enableStandbyReplicas = true`). Not available in AWS GovCloud or the AWS European Sovereign Cloud.
-   **Classic (`nextGen = false`, required for GovCloud/EU):** the prior-generation Serverless behavior.

OCU capacity is set by `minIndexingOcu` / `maxIndexingOcu` / `minSearchOcu` / `maxSearchOcu` (each must be `0`, `2`, `4`, `8`, `16`, or any multiple of `16`). A minimum of `0` (scale-to-zero) requires `nextGen = true`.

### Collection endpoints and network access

The two generations expose different collection endpoint hostnames, which require different VPC endpoint types for private access:

| Generation                       | Collection endpoint hostname                  | Data-plane VPC endpoint                                                                                     |
| -------------------------------- | --------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| Next-generation (`nextGen=true`) | `{collection-id}.aoss.{region}.on.aws`        | Standard AWS PrivateLink interface endpoint (Amazon EC2 service `com.amazonaws.{region}.aoss-data`)         |
| Classic (`nextGen=false`)        | `{collection-id}.{region}.aoss.amazonaws.com` | Amazon OpenSearch Serverless-managed endpoint, which provisions its own Amazon Route 53 private hosted zone |

When `allowPublic = true`, the collection is reachable over the public internet (subject to data-access policies) and no VPC endpoint is needed. When `allowPublic = false` (recommended for production), the collection is reachable only through a VPC endpoint and requires:

1. **A VPC endpoint** into the data plane (type per the table above).
2. **A network access policy** with `AllowFromPublic = false` and the VPC endpoint id in `SourceVPCEs`.
3. **A data access policy** granting the consuming IAM principals access to the collection and indexes.

The OpenSearch-facing Lambda functions (search and the indexers) run inside the VPC and connect over private DNS on port 443, signing with SigV4 service name `aoss`. VAMS wires up the data access policy and the security-group access automatically. A private collection requires `app.useGlobalVpc.enabled = true` (only the OpenSearch-facing Lambdas are placed in the VPC; `useForAllLambdas` is not required).

### When VAMS creates the VPC endpoint

The next-generation data-plane endpoint is a standard Amazon EC2 interface endpoint, so it follows the global `app.useGlobalVpc.addVpcEndpoints` setting like every other interface endpoint VAMS creates:

| Generation | `allowPublic` | `addVpcEndpoints` | VAMS creates the endpoint + network policy?                                 |
| ---------- | ------------- | ----------------- | --------------------------------------------------------------------------- |
| NextGen    | `false`       | `true`            | Yes — standard `aoss-data` interface endpoint + network policy              |
| NextGen    | `false`       | `false`           | **No** — deferred to manual creation (see below)                            |
| Classic    | `false`       | `true` or `false` | Yes — managed endpoint + network policy (not governed by `addVpcEndpoints`) |
| Any        | `true`        | any               | No endpoint needed — collection is public                                   |

The classic managed endpoint is an Amazon OpenSearch Serverless resource (not an Amazon EC2 interface endpoint), so it is always created for a private classic collection regardless of `addVpcEndpoints`.

:::warning[Private next-gen with `addVpcEndpoints=false` is a deferred setup]
When you deploy a private next-generation collection (`allowPublic=false`, `nextGen=true`) with `app.useGlobalVpc.addVpcEndpoints=false`, VAMS **does not** create the `aoss-data` interface endpoint or the collection's VPC network access policy. The deployment still succeeds: the schema-deploy custom resource writes the OpenSearch SSM parameters and **skips index creation** (the collection is not reachable yet). You must create the endpoint and network policy manually, then run a follow-up deployment to create the index mappings, and finally reindex. Until then, search and indexing are non-functional. See [Deferred next-gen setup](#deferred-next-gen-setup-manual-vpc-endpoint).
:::

### Deferred next-gen setup (manual VPC endpoint)

Complete these steps after a deployment that deferred the VPC setup (private next-gen with `addVpcEndpoints=false`).

#### 1. Find the collection and VPC details

```bash
# Collection id and endpoint (NextGen endpoint is on *.aoss.<region>.on.aws)
aws opensearchserverless list-collections \
    --query "collectionSummaries[?contains(name, '<STACK_NAME>')]"

# The VPC and isolated subnets VAMS created (one subnet per Availability Zone)
aws ec2 describe-vpcs --query "Vpcs[?Tags[?Value=='<STACK_NAME>']].VpcId"
aws ec2 describe-subnets --filters "Name=vpc-id,Values=<VPC_ID>" \
    --query "Subnets[].{Id:SubnetId,AZ:AvailabilityZone}"
```

#### 2. Create a security group for the endpoint

Allow inbound HTTPS (port 443) from the VPC CIDR so the in-VPC Lambda functions can reach the endpoint.

```bash
aws ec2 create-security-group \
    --group-name vams-aoss-data-endpoint \
    --description "VAMS OpenSearch Serverless aoss-data endpoint" \
    --vpc-id <VPC_ID>

aws ec2 authorize-security-group-ingress \
    --group-id <SG_ID> \
    --protocol tcp --port 443 --cidr <VPC_CIDR>
```

#### 3. Create the standard PrivateLink interface endpoint

Use the next-generation data-plane service name `com.amazonaws.<region>.aoss-data`, place it in the isolated subnets across at least two Availability Zones, and enable private DNS so the `*.aoss.<region>.on.aws` hostnames resolve inside the VPC.

```bash
aws ec2 create-vpc-endpoint \
    --vpc-id <VPC_ID> \
    --vpc-endpoint-type Interface \
    --service-name com.amazonaws.<region>.aoss-data \
    --subnet-ids <SUBNET_ID_AZ1> <SUBNET_ID_AZ2> \
    --security-group-ids <SG_ID> \
    --private-dns-enabled
```

Note the returned endpoint id (format `vpce-...`).

#### 4. Create the network access policy tied to the endpoint

Create a `network` access policy that denies public access and allows the collection through the endpoint id from the previous step. Replace `<COLLECTION_NAME>` with the VAMS collection name and `<VPCE_ID>` with the endpoint id.

```bash
aws opensearchserverless create-security-policy \
    --name vams-aoss-network \
    --type network \
    --policy '[
        {
            "Rules": [
                { "ResourceType": "collection", "Resource": ["collection/<COLLECTION_NAME>"] },
                { "ResourceType": "dashboard", "Resource": ["collection/<COLLECTION_NAME>"] }
            ],
            "AllowFromPublic": false,
            "SourceVPCEs": ["<VPCE_ID>"]
        }
    ]'
```

The data access policy and the IAM permissions for the VAMS Lambda roles are already created by the deployment, so only the VPC endpoint and the network access policy need manual creation. The endpoint id in `SourceVPCEs` is the only link between the endpoint and the collection.

#### 5. Deploy the deferred index schema

The index mappings were not created during the initial deployment because the collection was unreachable. Now that the endpoint and network policy exist, set `app.openSearch.useServerless.deployDeferredIndexSchema = true` and deploy once. This runs the schema-deploy custom resource inside the VPC, against the operator-created endpoint, and creates the index mappings (it is idempotent and skips any index that already exists).

```bash
# In infra/config/config.json, set:
#   app.openSearch.useServerless.deployDeferredIndexSchema = true
npx cdk deploy --all --require-approval never
# (or pass it as CDK context: npx cdk deploy --all -c deployDeferredIndexSchema=true ...)
```

After the deployment succeeds, set `deployDeferredIndexSchema` back to `false`.

:::note
`deployDeferredIndexSchema` only controls whether the schema-deploy resource attempts index creation; it never causes VAMS to create the VPC endpoint or network policy (those remain manual). It is ignored when `app.useGlobalVpc.addVpcEndpoints = true`, because in that case the endpoint and schema are created normally and there is nothing deferred.
:::

#### 6. Reindex to populate the indexes

With the index mappings created, populate them from the source data — run the [Reindex utility](utilities/reindex.md) in `lambda` mode (the deployed reindexer runs inside the VPC), or set `app.openSearch.reindexOnCdkDeploy = true` for one deployment. After reindexing completes, search and indexing are fully functional.

To avoid the deferred flow entirely, set `app.useGlobalVpc.addVpcEndpoints = true` for a private next-generation deployment so VAMS creates the endpoint, network policy, and indexes for you. This is the recommended configuration unless your environment manages VPC endpoints centrally outside the VAMS stack.

### Serverless limits and considerations

-   **Scale-to-zero cold start:** on next-generation with a minimum OCU of `0`, the first search or indexing request after about 10 minutes of inactivity incurs roughly 10–30 seconds of added latency while capacity is restored.
-   **OCU values are constrained:** each OCU bound must be `0`, `2`, `4`, `8`, `16`, or a multiple of `16`.
-   **NextGen requires standby replicas** (`enableStandbyReplicas = true`) and is unavailable in GovCloud / EU Sovereign Cloud (use `nextGen = false` there).
-   **Reconfiguration is a re-deployment:** changing generation, `allowPublic`, or the collection group reshapes the collection. Disable Serverless and deploy, then re-enable with the new settings and deploy, then reindex.

### Switching between Serverless and provisioned

An existing deployment moves from OpenSearch Serverless to a provisioned domain, or from a provisioned domain to Serverless, in two deployments, never in one:

1. **Deploy with OpenSearch off.** Set both `app.openSearch.useServerless.enabled` and `app.openSearch.useProvisioned.enabled` to `false` and deploy. The deployment removes the collection or domain, the OpenSearch asset and file indexers, and the OpenSearch reindexer. The DynamoDB tables, the Amazon S3 buckets, the Amazon Cognito users, the vector index and the Amazon Location Service resources stay. Until the second deployment, keyword search is off (`NOOPENSEARCH`), and natural-language search keeps working without its OpenSearch-only filters, which it reports as ignored (`opensearch:fields_ignored`).
2. **Deploy with the other option on.** Set `useServerless.enabled` or `useProvisioned.enabled` to `true` and deploy. A provisioned domain needs the global VPC (`app.useGlobalVpc.enabled` set to `true`); `app.useGlobalVpc.useForAllLambdas` can stay `false`, in which case only the search and indexing functions join the VPC. Creating a provisioned domain adds about 15 minutes to the deployment.
3. **Fill the new indexes.** The new collection or domain starts empty, so keyword search finds nothing until it is filled. Run the [Reindex utility](utilities/reindex.md) in `lambda` mode with the function named by the `OpenSearchReindexerFunctionNameOutput` stack output and `--operation both`, after a `--dry-run` to see the counts, or set `app.openSearch.reindexOnCdkDeploy` to `true` for one later deployment. The reindex starts no Amazon Bedrock analysis, and the vector index is not changed.

The index parameters `/<name>-<baseStackName>/aos/endPoint`, `/aos/assetIndexName` and `/aos/fileIndexName` stay in AWS Systems Manager Parameter Store while OpenSearch is off, the endpoint still naming the removed collection or domain, and the second deployment overwrites them ([#1485](https://github.com/awslabs/visual-asset-management-system/issues/1485)).

## Provisioned

A provisioned Amazon OpenSearch Service domain offers dedicated capacity and custom instance sizing. Enable it with `app.openSearch.useProvisioned.enabled = true`. A provisioned domain always runs inside the VPC, so it requires `app.useGlobalVpc.enabled = true`.

### Setup and availability zones

The domain runs the engine version pinned in `config.ts`. The version is selected by partition: most partitions (commercial AWS, AWS GovCloud) use `OPENSEARCH_VERSION` (OpenSearch 3.x), while the **AWS European Sovereign Cloud** (partition `aws-eusc`, Region `eusc-de-east-1`) uses `OPENSEARCH_VERSION_EUSOVEREIGN` (OpenSearch 2.x) because OpenSearch 3.x is not yet supported there. The selection is automatic and requires no configuration.

The Availability Zone count is set by `app.openSearch.useProvisioned.availabilityZoneCount` (`2` or `3`, default `2`), with one data node per zone:

-   At **2 AZs**, the domain runs zone-aware **without** Standby (two data nodes, a single copy of each index).
-   At **3 AZs**, the domain runs as **Multi-AZ with Standby** (three data nodes, and the indexes are created with two replicas so each has three copies, which Standby requires).

Set `availabilityZoneCount` to `2` for Regions or partitions that expose only two Availability Zones (such as the AWS European Sovereign Cloud Region `eusc-de-east-1`).

The schema-deploy custom resource creates the index mappings against the domain endpoint (inside the VPC) during deployment, the same way as for Serverless.

### Indexes, shards, and reindexing

The primary shard count per index is set by `app.openSearch.useProvisioned.numberOfShards` (default `1`). As a sizing guideline, an index expected to exceed roughly 60 GB — about 3 million asset or file records — should use more than one shard.

The shard count and the replica count are **fixed at index creation**. Changing either requires re-creating the index: disable and re-enable OpenSearch (or otherwise recreate the domain), then reindex. Existing indexes are not re-sharded in place.

### Provisioned limits and considerations

-   **VPC required:** a provisioned domain runs in the VPC; `app.useGlobalVpc.enabled` must be `true`.
-   **3-AZ Standby must be created fresh:** switching an existing 2-AZ domain to `availabilityZoneCount: 3` in place is rejected by the service. To move to 3-AZ Standby, deploy with OpenSearch disabled to remove the domain, then re-enable with `availabilityZoneCount: 3`, then reindex.
-   **Fragile in-place updates:** domain configuration changes (instance type, EBS size, engine version) trigger blue/green updates that can take 30+ minutes and occasionally exceed the CloudFormation custom-resource timeout. A major engine-version upgrade may require deploying with OpenSearch disabled, then re-enabling.
-   **Service-linked role:** a provisioned domain in a VPC requires the `AWSServiceRoleForAmazonOpenSearchService` service-linked role. VAMS creates it idempotently during deployment (created if missing, left unchanged if present), so the _"you must enable a service-linked role"_ error needs no manual retry. The role is account-wide and is not removed on stack teardown.

## Relationship to vector search

Keyword search and natural-language search are independent engines behind one search page and one `/search` route family. Keyword search (`POST /search`, `POST /search/simple`) queries the OpenSearch asset and file indexes. Natural-language search (`POST /search/nlp`) embeds the query with Amazon Bedrock and queries a DynamoDB vector index; it does not need OpenSearch and is gated by the `VECTORSEARCH` feature switch rather than by `NOOPENSEARCH`. When both are enabled, the natural-language route sends the vector hits' document ids to the OpenSearch file index, or for an asset answer their assets' ids to the asset index, 100 per query to apply the keyword search's `filters`, `metadataQuery`, `geoSearch`, and `tags` there, merges each file hit's `_source` (`MD_`, `AB_`, preview key) into the response, and gives each asset hit its asset's location; an OpenSearch error during that step degrades to the `opensearch:enrichment_failed` warning when the request carries none of those constraints, and fails the request with `503` when it carries one. Without an OpenSearch mode the handler reads each page hit's location from the asset/file metadata table instead (`_metadata_location_step`, after the per-hit permission check, at most 100 reads, `common/indexing/metadataRecords.py` applying the indexers' record rules); a failed read adds the `location:unavailable` warning. The vector index has its own indexer and reindexer in the search stack and is not touched by the OpenSearch reindex utility. See [Vector search](../concepts/vector-search.md).

## Disabling OpenSearch

Set both `useServerless.enabled` and `useProvisioned.enabled` to `false` to deploy without keyword search. The `NOOPENSEARCH` feature flag is set, and keyword search, metadata filtering, and map view are unavailable in the UI; asset and file browsing and management remain functional, and natural-language search remains available when `app.vectorSearch.enabled` is `true`.
