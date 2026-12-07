---
sidebar_label: Uninstall
---

# Uninstall the Miris Add-on

Uninstalling VAMS, or disabling the add-on, leaves these behind. Remove them as needed.

-   **The viewer key table.** `MirisViewerKeyStorageTable` is retained like every VAMS table. Its cleanup function is deleted with the stack, so keys whose rows TTL had not yet removed stay in the Miris workspace; they have already expired or expire within `viewerKeyTtlMinutes`. Delete them in the Miris Portal or with `miris viewerkey delete` if the workspace should not keep them, then delete the table.
-   **Objects in the auxiliary bucket.** The upload pipeline's claims under `locks/miris-upload/`, its dependency manifests under `pipelines/miris-upload/manifests/` and its runs' nested locations under `pipelines/miris-upload/nested-locations/` stay in the auxiliary bucket until it is emptied.
-   **What is not a VAMS resource.** The Miris assets the upload pipeline created and the Integration Key secret named in `apiKeySecretArn` are not removed by uninstalling VAMS.
-   **The Miris stream metadata schema and the files' stream metadata.** Disabling the add-on does not delete the GLOBAL **Miris stream** file metadata schema (`miris-stream-file-schema`), which stays enabled, or the `miris_asset_uuid`, `miris_source_version_id`, `miris_uploaded_at`, `miris_display_name` and `miris_dependency_manifest` metadata recorded on streamed files. The viewer is no longer offered, so the metadata does nothing, but it stays visible and searchable. To remove the schema, disable or delete **Miris stream** on the **Metadata Schema** page. To remove the metadata, delete those keys from each file's metadata in the file manager, or with `vamscli metadata file delete`. Uninstalling VAMS removes both with the metadata schema and file metadata tables, when you delete them.

The upload pipeline's named log groups (`/aws/vendedlogs/VAMSStateMachine-MirisUpload<hash>` and `/aws/vendedlogs/Pipelines/MirisUpload<hash>`) are destroyed with the stack. The add-on's Lambda function log groups stay: AWS Lambda creates each one, under `/aws/lambda/<function name>`, when the function first runs, and they are not stack resources. Delete them with the other Lambda log groups, as [Uninstall: Delete Amazon CloudWatch log groups](../../../deployment/uninstall.md#step-4-delete-amazon-cloudwatch-log-groups) describes.
