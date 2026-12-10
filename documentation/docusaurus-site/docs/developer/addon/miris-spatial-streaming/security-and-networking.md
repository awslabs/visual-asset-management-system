---
sidebar_label: Security and networking
---

# Miris Add-on Security and Networking

## Permissions

The status route needs Tier 1 `GET` on `/addon/miris/asset-status` and the viewer key route Tier 1 `POST` on `/addon/miris/viewer-key`. Both need Tier 2 `GET` on the asset. The Database Admin, Database User, Database Read-Only, and Global Read-Only permission templates grant both routes, and the seeded `basicReadOnly` role gains them when the add-on is enabled. A custom role, or one imported from an earlier copy of a template, needs constraints that allow both routes. See [Permissions Model](../../../concepts/permissions-model.md#add-on-routes).

The viewer key route returns a key only for an asset the core download and stream routes would serve, and the key streams only that asset's Miris asset; see [Which assets can be streamed and uploaded](./how-it-works.md#which-assets-can-be-streamed-and-uploaded).

The upload job's role may invoke one Lambda function, `MirisUploadFileReleaseFunction`, and no other. That function reads the asset table, the bucket registration table, the run's workflow execution and its inputs, and, while `app.compliance.quarantineBlocksDownload` is `true`, the compliance asset state table; it reads each file's object metadata in the asset bucket at the version the run read, and writes the file-download audit records. It reads no authorization table. See [Files released to Miris](./upload-pipeline.md#files-released-to-miris).

## Data sent to Miris

-   **Uploads.** The root USD file and the files it references, packaged as one `.usdz`, with its file name and size; the Miris asset name (the template's value, the VAMS asset name, or the file name); and the tags `vams`, `vams-asset-<assetId>` and `vams-database-<databaseId>`, plus any tags a user enters in the upload template.
-   **API calls with the Integration Key.** Reads of Miris assets, and the create and delete of each viewer key. A viewer key is created with the name `vams:<databaseId>:<assetId>:<epoch milliseconds>`, or `vams:<SHA-256 of databaseId:assetId>:<epoch milliseconds>` when that name is longer than 128 characters, scoped to the one Miris asset, and with its expiry.
-   **From the browser.** The viewer key and the Miris asset ID, to stream. The Miris web SDK also reports viewer interaction telemetry to Miris.

VAMS sends no other asset data, metadata or user identity to Miris.

## Credentials

The Integration Key stays server side, in a secret the operator creates (`apiKeySecretArn`). The functions and the upload container read it with `secretsmanager:GetSecretValue` on exactly that ARN, and never log it.

No viewer key is configured or stored. Each key is minted for one Miris asset and expires after `viewerKeyTtlMinutes`; it authorizes streaming only and reaches the browser.

## VAMS data the upload pipeline reads

The upload pipeline's launch, gate, open, construct and end functions and its container read no VAMS table or parameter and hold no DynamoDB permission. The VAMS file release function, which the upload stack also deploys, runs the core download checks and reads VAMS tables to do so. VAMS writes what the pipeline needs into each workflow step's manifest when the step starts: the asset's name, whether it is distributable and quarantined (`inputAssets`), and the locations of other assets stored inside it (`assetNestedLocations`). The pipeline reads the asset's files and the manifest from Amazon S3. Before anything is sent to Miris, the container has the VAMS file release function apply the core download checks to the files it holds (see [Files released to Miris](./upload-pipeline.md#files-released-to-miris)).

## Web origin and Content Security Policy

The Miris web SDK runs in the VAMS web application's own origin, with the same access to the page as VAMS code. The add-on requires `app.webUi.allowUnsafeEvalFeatures`, which adds `'unsafe-eval'` to `script-src` for the whole web application, not only the Miris viewer: the SDK's generated WebAssembly bindings compile code with `new Function`. Enabling the add-on also adds `blob:` to `script-src`, from which the SDK loads its engine, and `https://*.miris.com`, `wss://*.miris.com` and `https://*.miris-content.com` (asset content) to `connect-src` (see [Conditional CSP Sources](../../../architecture/security.md#conditional-csp-sources)).

## Network

The add-on's Lambda functions run outside the VPC and call the Miris API at `*.miris.com` over HTTPS. Configuration validation rejects the add-on with `app.useGlobalVpc.useForAllLambdas`, which would place them in the isolated subnets, where nothing reaches Miris. Browsers stream from Miris directly over HTTPS and WebSocket.

The upload pipeline needs `app.useGlobalVpc.enabled`. Its AWS Batch jobs run on AWS Fargate in the private subnets and reach Miris through the NAT gateway. Enabling it adds public and private subnets, a NAT gateway per Availability Zone, and the AWS Batch, Amazon ECR API and Amazon ECR Docker interface endpoints to a VPC that VAMS creates; an imported VPC needs `app.useGlobalVpc.optionalExternalPrivateSubnetIds` with a route to the internet. Input and output buckets must be in the deployment Region: the container reads the asset and writes the stream metadata with an Amazon S3 client for the deployment Region, so the pipeline's `vamsExecute` function refuses a run whose input or output bucket is in another Region, before anything is claimed or uploaded to Miris.

### IP addresses

The streaming viewer takes no address, because its functions run outside the VPC. The upload pipeline's AWS Batch compute environment holds 256 vCPU of 1 vCPU jobs, so up to 256 tasks run at once and each takes one address in a private subnet. For each Availability Zone (2 zones):

| Resource                                                                | Subnet group | Low-end | High-end |
| ----------------------------------------------------------------------- | ------------ | ------- | -------- |
| Upload tasks at the environment maximum                                 | Private      | 128     | 256      |
| NAT gateway                                                             | Public       | 1       | 2        |
| AWS Batch, Amazon ECR API and Amazon ECR Docker interface endpoints (3) | Isolated     | 3       | 6        |

The high-end figure is twice the low-end figure. A VAMS-created private subnet is a /26 with 59 usable addresses, so tasks beyond that limit do not start; an imported VPC can supply larger private subnets. See [CIDR and IP Address Planning](../../../architecture/networking.md#cidr-and-ip-address-planning) for the sizing rules and the VPC range.
