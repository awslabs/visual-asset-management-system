# Uninstall the solution

This page describes how to completely remove VAMS from your AWS account, including the CDK stack destruction and manual cleanup of retained resources.

:::danger[Permanent data loss]
Uninstalling VAMS removes the AWS Lambda functions, Amazon API Gateway endpoints, and other managed resources for the deployment. The Amazon DynamoDB tables and the asset, auxiliary, artefacts, and access logs Amazon Simple Storage Service (Amazon S3) buckets are retained by design and are deleted only by the manual cleanup steps below, which permanently destroy their contents. This action cannot be undone. Ensure you have backed up all data you intend to keep before proceeding.

When the deployment uses AWS Key Management Service (AWS KMS) customer-managed key encryption (`app.useKmsCmkEncryption.enabled: true`), the VAMS-generated key is retained with the same design, which is what keeps the retained tables and buckets readable after the stack is gone. Scheduling that key for deletion makes their contents permanently undecryptable, so delete the key last — see [Step 8](#step-8-delete-the-aws-kms-key).
:::

## Pre-uninstall backup

Complete the following backup steps before beginning the uninstall process.

### Back up DynamoDB tables

Export critical DynamoDB tables to Amazon S3 for archival purposes. VAMS creates DynamoDB tables. At minimum, back up the tables containing your asset, database, and metadata records.

The tables are in the storage nested stacks (`StorageResourcesBuilder` and `StorageResourcesBuilder2`); the function below covers every nested stack.

The table that holds the files of resumable upload sessions (`UploadSessionFilesStorageTable`) is retained like the others. It holds only short-lived session records (they expire 7 days after the session does), so back it up only when you need the record of an unfinished upload. Staged files and incomplete multipart uploads under `temp-uploads/` in the asset buckets are removed by the bucket lifecycle rules; on an external asset bucket, remove them yourself.

Select the tables from the stack's AWS CloudFormation resources, not by name. AWS CloudFormation generates each table name from the stack name, so a name match also selects the tables of every other deployment whose stack name begins with this one (a stack named `prod1` matches the tables of `prod10`). The `vams_stack_resources` function below prints the physical ID of every resource of one type in a stack and in all of its nested stacks, leaving out a resource that AWS CloudFormation deleted itself (`DELETE_COMPLETE`): it no longer exists, and another deployment can since have taken its name. Later steps use it as well, so define it in the shell you uninstall from:

```bash
# Print the physical IDs of one resource type in a stack and all of its nested stacks,
# except the resources AWS CloudFormation deleted itself
vams_stack_resources() {
    STACKS="$1"
    while [ -n "${STACKS}" ]; do
        NEXT=""
        for STACK in $(echo "${STACKS}"); do
            LEVEL=$(aws cloudformation list-stack-resources \
                --stack-name "${STACK}" \
                --query 'StackResourceSummaries[].[ResourceType,PhysicalResourceId,ResourceStatus]' \
                --output text) || return 1
            printf '%s\n' "${LEVEL}" \
                | awk -F '\t' -v type="$2" \
                    '$1 == type && $2 != "None" && $3 != "DELETE_COMPLETE" { print $2 }'
            NEXT="${NEXT} $(printf '%s\n' "${LEVEL}" \
                | awk -F '\t' '$1 == "AWS::CloudFormation::Stack" && $2 != "None" { print $2 }')"
        done
        STACKS=$(echo ${NEXT})
    done
}

# List the deployment's DynamoDB tables
vams_stack_resources "<VAMS_STACK_NAME>" AWS::DynamoDB::Table

# Export a table to S3 using on-demand export
aws dynamodb export-table-to-point-in-time \
    --table-arn arn:aws:dynamodb:<REGION>:<ACCOUNT_ID>:table/<TABLE_NAME> \
    --s3-bucket <BACKUP_BUCKET> \
    --s3-prefix vams-backup/dynamodb/$(date +%Y%m%d)/<TABLE_NAME> \
    --export-format DYNAMODB_JSON
```

:::tip[Bulk table export]
To export all VAMS tables at once, use the following script, in the shell where `vams_stack_resources` is defined:

```bash
STACK_NAME="<VAMS_STACK_NAME>"
BACKUP_BUCKET="<YOUR_BACKUP_BUCKET>"
REGION="<YOUR_REGION>"
ACCOUNT_ID="<YOUR_ACCOUNT_ID>"
DATE=$(date +%Y%m%d)

if vams_stack_resources "${STACK_NAME}" AWS::DynamoDB::Table > vams-tables-to-back-up.txt; then
    for TABLE in $(cat vams-tables-to-back-up.txt); do
        echo "Exporting ${TABLE}..."
        aws dynamodb export-table-to-point-in-time \
            --table-arn "arn:aws:dynamodb:${REGION}:${ACCOUNT_ID}:table/${TABLE}" \
            --s3-bucket "${BACKUP_BUCKET}" \
            --s3-prefix "vams-backup/dynamodb/${DATE}/${TABLE}" \
            --export-format DYNAMODB_JSON
    done
else
    echo "The table list is incomplete: fix the error above, then run this script again."
fi
```

:::

### Back up S3 buckets

Sync the contents of VAMS-managed S3 buckets to a backup location. This preserves your uploaded assets, auxiliary files, and generated previews. List the buckets from the stack's AWS CloudFormation resources with `vams_stack_resources` from [Back up DynamoDB tables](#back-up-dynamodb-tables), not by name: AWS CloudFormation generates each bucket name from the stack name, so a name match also lists the buckets of every other deployment whose stack name contains this one.

```bash
# List the deployment's S3 buckets
vams_stack_resources "<VAMS_STACK_NAME>" AWS::S3::Bucket

# Sync each bucket to a backup location
aws s3 sync s3://<ASSET_BUCKET> s3://<BACKUP_BUCKET>/vams-backup/asset-bucket/
aws s3 sync s3://<AUXILIARY_BUCKET> s3://<BACKUP_BUCKET>/vams-backup/auxiliary-bucket/
```

:::note[External S3 buckets]
External S3 buckets configured via `externalAssetBuckets` in `config.json` are not deleted by VAMS uninstall. Only the VAMS-managed bucket policies and event notifications are removed. Your data in external buckets remains intact. Deleting the stack does not read the external buckets, so a revoked bucket grant or an unreadable versioning setting does not block the deletion.
:::

:::note[Transfer Acceleration on retained buckets]
If `app.assetBuckets.useS3TransferAcceleration` was `true`, the retained asset and auxiliary buckets keep Amazon S3 Transfer Acceleration enabled after the stack is gone, because the setting belongs to the bucket. Nothing uses the accelerate host once VAMS is removed, so the setting costs nothing by itself. To suspend it before you reuse or share a bucket, run `aws s3api put-bucket-accelerate-configuration --bucket <BUCKET_NAME> --accelerate-configuration Status=Suspended`, or use **Properties > Transfer acceleration** in the console. VAMS never changes the setting on an external bucket, so an external bucket keeps whatever its owner configured. See [Amazon S3 Transfer Acceleration](s3-transfer-acceleration.md).
:::

### Record stack resource identifiers

Save the CloudFormation stack outputs and resource identifiers for reference during manual cleanup. Most VAMS resources live in nested stacks, so record those as well — this is where the physical identifier of the retained AWS KMS key is captured for [Step 8](#step-8-delete-the-aws-kms-key):

```bash
aws cloudformation describe-stacks \
    --stack-name <VAMS_STACK_NAME> \
    --query 'Stacks[0].Outputs' \
    --output json > vams-stack-outputs.json

aws cloudformation describe-stack-resources \
    --stack-name <VAMS_STACK_NAME> \
    --output json > vams-stack-resources.json

# Record the resources of each nested stack, including the retained KMS key
for STACK in $(aws cloudformation list-stack-resources \
    --stack-name <VAMS_STACK_NAME> \
    --query "StackResourceSummaries[?ResourceType=='AWS::CloudFormation::Stack'].PhysicalResourceId" \
    --output text); do
    aws cloudformation list-stack-resources \
        --stack-name "${STACK}" \
        --query 'StackResourceSummaries[].[ResourceType,LogicalResourceId,PhysicalResourceId]' \
        --output text >> vams-nested-stack-resources.txt
done

# GenAI CAD STEP agent on its agentcore runtime: record the runtime names and ids, which
# identify a runtime that a failed teardown leaves behind, as Step 1 describes
aws bedrock-agentcore-control list-agent-runtimes \
    --query "agentRuntimes[?starts_with(agentRuntimeName, 'vams_cad_step_agent_')].[agentRuntimeName,agentRuntimeId]" \
    --output text > vams-cad-agent-runtimes.txt
```

## Pre-uninstall: add-ons

An add-on can create objects outside the VAMS stack, in an external system or at run time, that `cdk destroy` does not remove. When the deployment enables an add-on whose pages describe removal steps, complete them while the deployment is still running, before [Step 1](#step-1-destroy-the-cdk-stack). The [Add-ons Overview](../developer/addons-overview.md) lists each add-on with a link to its pages; for the Miris Spatial Streaming add-on, see [Uninstall the Miris Add-on](../developer/addon/miris-spatial-streaming/uninstall.md).

## Pre-uninstall: Lambda functions created for pipelines

A Lambda-type pipeline created through the API or the web interface without naming an existing function gets an AWS Lambda function that VAMS creates at that moment, named `vams-` followed by the pipeline ID's letters and digits and eight random characters, and run with the deployment's pipeline Lambda role. These functions are not stack resources, so `cdk destroy` leaves them, and deleting or archiving the pipeline leaves its function too. On a deployment with a VPC they are attached to the VAMS subnets and pipeline security group, and their network interfaces can keep AWS CloudFormation from deleting those. Delete them while the stack still exists, before [Step 1](#step-1-destroy-the-cdk-stack), using the `vams-nested-stack-resources.txt` file from [Record stack resource identifiers](#record-stack-resource-identifiers):

```bash
# The deployment's pipeline Lambda role (its logical ID begins with lambdaPipelineRole)
ROLE_NAME=$(awk -F'\t' '$1 == "AWS::IAM::Role" && $2 ~ /^lambdaPipelineRole/ { print $3 }' \
    vams-nested-stack-resources.txt)
ROLE_ARN=$(aws iam get-role --role-name "${ROLE_NAME}" --query Role.Arn --output text)

# The functions that run with that role; review the list before deleting anything
aws lambda list-functions \
    --query "Functions[?Role=='${ROLE_ARN}'].FunctionName" \
    --output text | tr '\t' '\n' > vams-pipeline-functions.txt
cat vams-pipeline-functions.txt

# Delete each function and its log group (a function that never ran has no log group)
while read -r FN; do
    [ -n "${FN}" ] || continue
    aws lambda delete-function --function-name "${FN}"
    aws logs delete-log-group --log-group-name "/aws/lambda/${FN}" || true
done < vams-pipeline-functions.txt
```

Functions VAMS creates from v2.7.0 also carry the tags `VAMS:pipelineId`, `VAMS:databaseId`, `VAMS:createdBy` (`VAMS pipeline`) and `VAMS:stack` (the core stack name), so they can be found by tag after the stack is gone, for example with `aws resourcegroupstaggingapi get-resources --resource-type-filters lambda:function --tag-filters Key=VAMS:createdBy,Values="VAMS pipeline"`. Functions that predate the tags have none; the `bucketsAndAssetLifecycleReport` step of the migration lists every function VAMS created for a pipeline, archived pipelines included, and whether it still exists. VAMS never deletes such a function itself: archiving a pipeline keeps it, so a pipeline created again with the same ID reuses it.

## Pre-uninstall: workflow state machines and asset subscription topics

VAMS creates two more kinds of resources at run time. They are not stack resources, so `cdk destroy` leaves them:

-   **An AWS Step Functions state machine for each workflow**, created when the workflow is saved, named `vams-` followed by the workflow ID and eight random characters. It runs with the deployment's workflow role. VAMS never deletes a workflow's state machine, so the state machines of deleted workflows are still there too.
-   **An Amazon SNS topic for each asset that has had a subscriber**, created on the asset's first subscription and named `AssetTopic` followed by the database ID, the asset ID and a hash. VAMS deletes it with its asset, or when the asset's last subscription is removed, and records it on the asset in the asset table.

The name prefixes `vams-` and `AssetTopic` are the same for every VAMS deployment in the account and Region, so do not select these resources by name. The commands below select the state machines by the deployment's workflow role and its own workflow tables, and the topics by the deployment's asset table, and they select only resources in the deployment's own Region and account. They then leave in place every state machine and topic that another workflow or asset table in the account and Region records, because another deployment may use it:

-   **A/B deployment.** Stack B's tables are copies of Stack A's ([A/B deployment steps](update-the-solution.md#ab-deployment-steps)), so Stack B keeps using Stack A's topics and its copied workflows keep using Stack A's state machines. Saving such a workflow in Stack B updates that state machine in place with Stack B's role; it is still the same state machine. In a cross-Region A/B deployment the check below reads only the tables of the current Region, so it does not see Stack B's tables in the other Region: before you delete shared state machines or topics, check the other Region's stack for tables that record them, and remove their lines from the lists.
-   **Topics named before v2.7.0.** Their names carry no deployment marker, so two deployments with the same database and asset IDs share one topic.

Run them while the stack still exists, and while any such other deployment is still deployed, before [Step 1](#step-1-destroy-the-cdk-stack), in the directory that holds `vams-nested-stack-resources.txt` from [Record stack resource identifiers](#record-stack-resource-identifiers). They read every other VAMS workflow and asset table in the Region, which needs `dynamodb:ListTables`, `dynamodb:Scan` on those tables, and `kms:Decrypt` on a table with a customer-managed key; when one of those reads fails, the block leaves both delete lists empty. The retained tables of a deployment that is already removed count as another deployment's too, so the resources it records are left in place until its tables are deleted ([Step 3](#step-3-delete-dynamodb-tables) of its own uninstall) and you run the block again.

:::warning[Subscribers and execution history]
Deleting a topic deletes its subscriptions. The subscribers are not told, and they stop receiving the asset's change emails.

Deleting a state machine stops its running executions at their next state transition. Let running workflows finish first, and export the Step Functions execution history you need to keep before you delete the state machine. VAMS's own execution records are in its DynamoDB tables, which [Step 3](#step-3-delete-dynamodb-tables) covers.
:::

First list them. These commands change nothing:

```bash
# The deployment's Region: only resources there, and in the account of the AWS CLI credentials, are selected. A table copied from a deployment in
# another Region (a cross-Region A/B deployment) names that deployment's resources, which are left in
# place. It must be the Region the AWS CLI uses for every call below; otherwise nothing is selected.
REGION="<REGION>"
CLI_REGION=${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region)}}
REGION_OK=1
if [ -z "${REGION}" ] || [ "${REGION}" = "<REGION>" ]; then
    echo "STOP: set REGION at the top of this block to the deployment's Region, then run it again. Nothing is selected." >&2
    REGION_OK=
elif [ "${REGION}" != "${CLI_REGION}" ]; then
    echo "STOP: REGION is ${REGION} but the AWS CLI uses ${CLI_REGION:-no Region}. Run export AWS_REGION=${REGION} or correct REGION, then run this block again. Nothing is selected." >&2
    REGION_OK=
fi
# The account the AWS CLI uses: only resources of this account are selected
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
if [ -z "${ACCOUNT_ID}" ]; then
    echo "STOP: could not read the account of the AWS CLI credentials. Nothing is selected." >&2
    REGION_OK=
fi

# The deployment's workflow role (its logical ID begins with VAMSWorkflowIAMRole). A state machine
# keeps naming this ARN after the role is deleted, so keep the file. With pre-created roles
# (app.iamRoleConfig.useCustomVamsStackRoles) the role is not a stack resource: before running this
# block, run WORKFLOW_ROLE_NAME=<role name> (export it when you run the block as a script), the name
# infra/config/policy/iamRoleConfig.json maps to the construct path ending in
# /ApiBuilder2/VAMSWorkflowIAMRole, and unset it before running the block for another deployment. If
# another deployment uses the same role, do not select by role.
STACK_ROLE_NAME=$(awk -F'\t' '$1 == "AWS::IAM::Role" && $2 ~ /^VAMSWorkflowIAMRole/ { print $3 }' \
    vams-nested-stack-resources.txt)
SELECT_ROLE_NAME=${STACK_ROLE_NAME:-${WORKFLOW_ROLE_NAME:-}}
if [ -n "${SELECT_ROLE_NAME}" ]; then
    aws iam get-role --role-name "${SELECT_ROLE_NAME}" --query Role.Arn --output text > vams-workflow-role-arn.txt
else
    : > vams-workflow-role-arn.txt
fi
WORKFLOW_ROLE_ARN=$(cat vams-workflow-role-arn.txt)

# The state machines that run with that role
if [ -n "${WORKFLOW_ROLE_ARN}" ]; then
    aws stepfunctions list-state-machines \
        --query "stateMachines[?starts_with(name, 'vams-')].stateMachineArn" \
        --output text | tr '\t' '\n' > vams-candidate-state-machines.txt
    while read -r SM; do
        [ -n "${SM}" ] || continue
        if [ "$(aws stepfunctions describe-state-machine --state-machine-arn "${SM}" \
            --query roleArn --output text)" = "${WORKFLOW_ROLE_ARN}" ]; then
            echo "${SM}"
        fi
    done < vams-candidate-state-machines.txt > vams-workflow-state-machines.txt
else
    echo "No workflow role found: set WORKFLOW_ROLE_NAME as the comment above says, then run this block again." >&2
    : > vams-workflow-state-machines.txt
fi

# Plus the state machines the deployment's own workflow tables record: its workflow table (logical ID
# beginning with WorkflowStorageTableV2), which also names state machines it took over in an A/B copy,
# and, for a deployment first installed before v2.6, the retained legacy table (WorkflowStorageTable
# followed by eight hex characters), whose v2.5 state machines name a role v2.6 replaced
for WF_TABLE in $(awk -F'\t' '$1 == "AWS::DynamoDB::Table" && ($2 ~ /^WorkflowStorageTableV2/ ||
    $2 ~ /^WorkflowStorageTable[0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F]$/) { print $3 }' \
    vams-nested-stack-resources.txt); do
    aws dynamodb scan --table-name "${WF_TABLE}" \
        --projection-expression workflow_arn \
        --filter-expression "attribute_exists(workflow_arn)" \
        --query "Items[].workflow_arn.S" \
        --output text | tr '\t' '\n' | grep ':stateMachine:vams-' >> vams-workflow-state-machines.txt
done
LC_ALL=C sort -u -o vams-workflow-state-machines.txt vams-workflow-state-machines.txt

# The topics the deployment's assets record (its asset table's logical ID begins with AssetStorageTable)
ASSET_TABLE=$(awk -F'\t' '$1 == "AWS::DynamoDB::Table" && $2 ~ /^AssetStorageTable/ { print $3 }' \
    vams-nested-stack-resources.txt)
aws dynamodb scan --table-name "${ASSET_TABLE}" \
    --projection-expression snsTopic \
    --filter-expression "attribute_exists(snsTopic)" \
    --query "Items[].snsTopic.S" \
    --output text | tr '\t' '\n' | grep -v '^$' | LC_ALL=C sort -u > vams-asset-topics.txt

# What every other VAMS workflow and asset table in this account and Region records: those state
# machines and topics are left in place
READ_FAILED=
OWN_TABLES=$(awk -F'\t' '$1 == "AWS::DynamoDB::Table" { print $3 }' vams-nested-stack-resources.txt)
aws dynamodb list-tables --output text \
    --query "TableNames[?contains(@, '-WorkflowStorageTable') || contains(@, '-AssetStorageTable')]" \
    > vams-vams-tables.txt || READ_FAILED=1
tr '\t' '\n' < vams-vams-tables.txt | grep -v '^$' | grep -v -x -F "${OWN_TABLES}" > vams-other-tables.txt
: > vams-other-state-machines.txt
: > vams-other-asset-topics.txt
while read -r TABLE; do
    [ -n "${TABLE}" ] || continue
    case "${TABLE}" in
        *-AssetStorageTable*)
            aws dynamodb scan --table-name "${TABLE}" --projection-expression snsTopic \
                --filter-expression "attribute_exists(snsTopic)" \
                --query "Items[].snsTopic.S" --output text >> vams-other-asset-topics.txt || READ_FAILED=1 ;;
        *)
            aws dynamodb scan --table-name "${TABLE}" --projection-expression workflow_arn \
                --filter-expression "attribute_exists(workflow_arn)" \
                --query "Items[].workflow_arn.S" --output text >> vams-other-state-machines.txt || READ_FAILED=1 ;;
    esac
done < vams-other-tables.txt
for LIST in vams-other-state-machines.txt vams-other-asset-topics.txt; do
    tr '\t' '\n' < "${LIST}" | grep -v '^$' | LC_ALL=C sort -u > "${LIST}.sorted" && mv "${LIST}.sorted" "${LIST}"
done

# The lists to delete, and the number of subscriptions of each topic
grep ":states:${REGION}:${ACCOUNT_ID}:" vams-workflow-state-machines.txt > vams-workflow-state-machines.region.txt
mv vams-workflow-state-machines.region.txt vams-workflow-state-machines.txt
grep ":sns:${REGION}:${ACCOUNT_ID}:" vams-asset-topics.txt > vams-asset-topics.region.txt
mv vams-asset-topics.region.txt vams-asset-topics.txt
LC_ALL=C comm -23 vams-workflow-state-machines.txt vams-other-state-machines.txt > vams-state-machines-to-delete.txt
LC_ALL=C comm -23 vams-asset-topics.txt vams-other-asset-topics.txt > vams-asset-topics-to-delete.txt
echo "Left in place, recorded by another table: $(LC_ALL=C comm -12 vams-workflow-state-machines.txt vams-other-state-machines.txt | wc -l) state machines, $(LC_ALL=C comm -12 vams-asset-topics.txt vams-other-asset-topics.txt | wc -l) topics"
if [ -n "${READ_FAILED}" ]; then
    # The delete lists and the vams-other-* lists are incomplete: none of them may be used
    echo "Could not read every other VAMS table: fix the error above and run this block again." >&2
    : > vams-state-machines-to-delete.txt
    : > vams-asset-topics-to-delete.txt
    rm -f vams-other-state-machines.txt vams-other-asset-topics.txt
fi
if [ -z "${REGION_OK}" ]; then
    # The Region check at the top failed: the lists may not be used
    echo "STOP: the Region or account check at the top failed (see the first message). Nothing is selected." >&2
    : > vams-state-machines-to-delete.txt
    : > vams-asset-topics-to-delete.txt
    rm -f vams-other-state-machines.txt vams-other-asset-topics.txt
fi
cat vams-state-machines-to-delete.txt
while read -r TOPIC; do
    printf '%s\t%s\n' "${TOPIC}" "$(aws sns list-subscriptions-by-topic --topic-arn "${TOPIC}" \
        --query 'length(Subscriptions)' --output json)"
done < vams-asset-topics-to-delete.txt
```

Review `vams-state-machines-to-delete.txt` and `vams-asset-topics-to-delete.txt`, and remove the line of any resource you want to leave in place. Then delete:

```bash
# Delete each state machine; Step Functions completes the deletion once its executions have stopped
while read -r SM; do
    [ -n "${SM}" ] || continue
    aws stepfunctions delete-state-machine --state-machine-arn "${SM}"
done < vams-state-machines-to-delete.txt

# Delete each topic, and with it its subscriptions
while read -r TOPIC; do
    [ -n "${TOPIC}" ] || continue
    aws sns delete-topic --topic-arn "${TOPIC}"
done < vams-asset-topics-to-delete.txt
```

State machines and topics that VAMS creates from v2.8.0 also carry the tags `VAMS:createdBy` (`VAMS workflow` or `VAMS asset subscription`) and `VAMS:stack` (the core stack name), for example `aws resourcegroupstaggingapi get-resources --resource-type-filters states:stateMachine sns --tag-filters Key=VAMS:stack,Values=<VAMS_CORE_STACK_NAME> --query 'ResourceTagMappingList[].ResourceARN' --output text`. The tag names the deployment that created a resource, not the one that uses it: after an A/B deployment, Stack B uses Stack A's topics, and a copied workflow Stack B saves updates Stack A's state machine in place with Stack B's role, and the state machine still carries Stack A's tag. So use the tags only to find resources, never as the list to delete. Before deleting one that you found by tag, check that no running deployment uses it: its `roleArn` names a role that no longer exists (`aws iam get-role` fails), no other workflow or asset table records it (the `vams-other-state-machines.txt` and `vams-other-asset-topics.txt` lists above, which exist only after a run that read every table), and no stack with the same name runs in the account and Region (a later deployment of that name writes the same `VAMS:stack` value). Resources created before v2.8.0 have no tags; select them with the commands above before you delete the tables in [Step 3](#step-3-delete-dynamodb-tables).

## Step 1: Destroy the CDK stack

Run the CDK destroy command from the `infra` directory. This removes all CloudFormation-managed resources.

```bash
cd infra
npx cdk destroy --all
```

If the deployment was made with a configuration file other than `config.json`, add the same `-c configFile=<name>` parameter used to deploy it (see [Selecting the configuration file](configuration-reference.md#selecting-the-configuration-file)). Without it, the command targets the stacks named in `config.json`, which may belong to a different deployment.

:::info[Confirmation prompt]
The `cdk destroy` command prompts for confirmation before proceeding. Type `y` to confirm. To skip the prompt, append `--force` to the command.
:::

The destroy operation typically takes 15-30 minutes depending on the number of resources and enabled features. Monitor progress in the AWS CloudFormation console.

`--all` also destroys the WAF stacks and, for every external asset bucket registered in another Region, the per-Region notification stack `<name>-xregion-<baseStackName>-<region>-<bucketRegion>` in that Region. Destroying it removes the bucket's VAMS notification entries and leaves any other consumer's entries in place; the bucket itself is never touched. With `useKmsCmkEncryption.enabled`, the VAMS-generated key in that stack is retained like the deployment-Region key ([Step 8](#step-8-delete-the-aws-kms-key)).

With run-time bucket registration on (`app.assetBuckets.runtimeRegistration.enabled`), `--all` also destroys the per-Region stack of each Region in `app.assetBuckets.runtimeRegistration.regions`, which holds that Region's run-time ingest rules and their forwarding role. A per-Region stack that an earlier deployment created and the configuration no longer defines (run-time registration turned off, or its Region removed from `regions`) is not part of the app, so `--all` leaves it in place: delete it with `aws cloudformation delete-stack --region <listed Region> --stack-name <name>-xregion-<baseStackName>-<region>-<listed Region>` (see [Moving a registration between run time and the configuration](external-s3-setup.md#moving-a-registration-between-run-time-and-the-configuration)). The core stack takes its own run-time ingest resources with it: the run-time created and deleted queues and their dead-letter queues, the rules in the deployment Region, the shared bucket sync functions, the rules reconcile function and its `lambdaFunctions/runtimeBucketRules` parameter. What stays is what VAMS never wrote: the buckets registered at run time and their objects, the bucket policy statements, KMS key policy statements, Amazon EventBridge setting and CORS rule an administrator applied to each of them. They admit any role of the account that carries this deployment's `vams:stackname` tag value and an access tag, so a later deployment with the same name in the same account reaches these buckets again without registering them. Before Step 1, read each registration's access policy (`vamscli bucket access-policy -b <bucketId>`, or `GET /buckets/{bucketId}/accessPolicy`), which names its statements; after the destroy, remove from each bucket policy the statements whose `Sid` starts with `Vams` and whose conditions carry this deployment's `vams:stackname` value, and from each key policy the `VamsKeyRead*` and `VamsKeyWrite*` statements that carry it, and turn the bucket's EventBridge setting off only if nothing else reads its events. The rule names are fixed (`<name>-<baseStackName>-<region>-rtBucketsCreated-<n>` and `-rtBucketsDeleted-<n>`; a name past 64 characters keeps the first characters of `<name>-<baseStackName>-<region>` and a hash of it, `-<8 hex characters>`, in its place, so list the rules with `aws events list-rules --name-prefix <first 20 characters of the name>`), so a rule a failed teardown leaves in a Region blocks a redeploy with the same configuration name; remove its targets (`aws events remove-targets --rule <name> --ids Target0`) and delete it (`aws events delete-rule --name <name>`) in that Region.

On a CloudFront deployment `--all` also destroys the `<name>-origin-verify-<baseStackName>-<region>` stack, after the core and regional WAF stacks that import its secret. The API origin verification secret is destroyed with it. The secret is auto-named, so a copy still in its Secrets Manager recovery window does not block a redeploy. With `useKmsCmkEncryption.enabled` and no `optionalExternalCmkArn`, the key that stack generated for the secret is retained ([Step 8](#step-8-delete-the-aws-kms-key)). A deployment that switched from CloudFront to an ALB no longer defines the stack, so `--all` leaves it in place: delete it with `aws cloudformation delete-stack --stack-name <name>-origin-verify-<baseStackName>-<region>` once no stack imports its export.

### Common destroy failures

If the stack destroy fails, check for the following common causes:

| Failure reason                                                  | Resolution                                                                                       |
| --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| S3 bucket not empty                                             | Empty the bucket first (see [Step 2](#step-2-delete-s3-buckets)).                                |
| DynamoDB table deletion protection                              | Disable deletion protection in the DynamoDB console, then retry.                                 |
| Resource in use by another stack                                | Identify and remove the dependent stack first.                                                   |
| Nested stack deletion failed                                    | Delete the failed nested stack manually in CloudFormation, then retry the parent stack deletion. |
| Web app access-log bucket not empty (`WebAppAccessLogsBucket…`) | See [the web app access-log bucket](#the-web-app-access-log-bucket-is-kept).                     |

If the deletion fails on the VPC's subnets, check for orphaned Lambda network interfaces first, as described in [Orphaned Lambda network interfaces](../troubleshooting/common-issues.md#orphaned-lambda-network-interfaces).

If the stack is stuck in `DELETE_FAILED` state, you can force-delete it with specific resources excluded:

```bash
aws cloudformation delete-stack \
    --stack-name <VAMS_STACK_NAME> \
    --retain-resources <RESOURCE_LOGICAL_ID_1> <RESOURCE_LOGICAL_ID_2>
```

Then manually delete the retained resources using the steps in Step 2 through Step 11.

### The web app access-log bucket is kept

The web app's access-log bucket (logical ID `WebAppAccessLogsBucket…` in the StaticWeb nested stack) holds the Application Load Balancer or Amazon CloudFront access logs and the web app bucket's server access logs. The destroy keeps it, with its logs, like the other retained buckets. It is not emptied during the destroy, because those writers can still deliver logs after the stack starts deleting.

-   With the Application Load Balancer front end (`app.useAlb.enabled: true`) the bucket is named `<app.useAlb.domainHost>-webappaccesslogs`. A later deployment with the same `app.useAlb.domainHost` fails with `AlreadyExists` on that name until you delete the bucket.
-   With Amazon CloudFront the bucket is auto-named, so it does not block a redeploy, but each uninstall leaves one more bucket in the account.

Its lifecycle rule expires a log object 30 days after it is written and the noncurrent version 30 days after that, and Amazon S3 then removes the leftover delete markers, so once nothing writes to the bucket it is empty after about 60 days. The bucket itself stays until you delete it.

If the StaticWeb nested stack still lists a resource whose logical ID starts with `WebAppAccessLogsBucketAutoDeleteObjectsCustomResource`, the stack empties and deletes this bucket on destroy, and the destroy can stop on it with `The bucket you tried to delete is not empty`. Deploying the current templates over the stack removes that resource and keeps the bucket. If such a destroy stops on the bucket, confirm the load balancer or distribution is already gone so nothing writes new logs, empty and delete the bucket with the commands below, and run the destroy again.

To delete the bucket once you no longer need its logs (and before a redeploy with the same `app.useAlb.domainHost`), empty it including all versions and delete markers, then delete it:

```bash
BUCKET="<DOMAIN_HOST>-webappaccesslogs"   # or the auto-named bucket of a CloudFront deployment

# Delete every object version and delete marker of a bucket, 1,000 per call (the
# delete-objects limit), until the bucket is empty. --no-paginate makes one listing call,
# which returns at most 1,000 versions and delete markers together.
empty_bucket_versions() {
    local bucket="$1" batch="$1-versions.json" errors
    while true; do
        aws s3api list-object-versions --bucket "${bucket}" --no-paginate --output json \
            --query '{Objects: [Versions[].{Key:Key,VersionId:VersionId}, DeleteMarkers[].{Key:Key,VersionId:VersionId}][]}' \
            >| "${batch}" || break
        grep -q '"Key"' "${batch}" || break
        errors=$(aws s3api delete-objects --bucket "${bucket}" --delete "file://${batch}" \
            --query 'length(Errors || `[]`)' --output text) || break
        if [ "${errors}" != "0" ]; then
            echo "${errors} versions of s3://${bucket} could not be deleted; stopping"
            break
        fi
    done
    rm -f "${batch}"
}

empty_bucket_versions "${BUCKET}"
aws s3 rb "s3://${BUCKET}"
```

:::note[The SYSTEM GenAI guardrail is deleted with the stack, and an orphan blocks a redeploy]
When `app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled` is `true`, the pipeline's nested stack owns an Amazon Bedrock guardrail named `VAMS-SystemGenAiMetadata-<deployment hash>` and its published version, both deleted with the stack. Amazon Bedrock rejects a second guardrail with the same name in an account and Region, so a guardrail left behind by a failed teardown fails the next deployment of the same configuration name and `app.baseStackName` at the guardrail resource. List and delete it before redeploying:

```bash
aws bedrock list-guardrails --query "guardrails[?starts_with(name, 'VAMS-SystemGenAiMetadata-')].[id,name,status]" --output table
aws bedrock delete-guardrail --guardrail-identifier <GUARDRAIL_ID>
```

Deleting the guardrail deletes every version of it. An operator-owned guardrail referenced through `guardrailIdentifier` is not a stack resource and is never touched by a teardown.
:::

:::note[Amazon SQS queues are deleted with the stack]
Every VAMS Amazon SQS queue uses a `DESTROY` removal policy, so none of the steps below covers one. That includes every source queue — the file and asset indexer queues, the vector indexer queue when vector search is enabled, the system-workflow launch queue whenever the SYSTEM GenAI metadata pipeline is enabled, both bucket-sync queues per registered bucket, the large file processing queue, the workflow trigger dispatch queue, the compliance trigger queue, the compliance job queue, the upload session finaliser queue when `app.uploadSessions.enabled` is on, the Garnet queues, and the two Physna sync queues when Physna sync is enabled — the dead-letter queue each one redrives to, and the dead-letter queue of the `vector.embedding.ready` rule target. The dead-letter queues, the workflow trigger dispatch queue, both vector search queues and both compliance queues are auto-named by AWS CloudFormation and never conflict with a redeploy; the bucket sync, indexer, Physna sync, and Garnet queues carry explicit names of the form `<configuration name>-<app.baseStackName>-<region>-<purpose>`, and the large file processing queue one of the form `<configuration name>-<env.coreStackName>-sqsUploadLargeFile-queue`, and the upload session finaliser queue the name `<configuration name>-<app.baseStackName>-<region>-uploadSessionFinaliser`. If a teardown fails partway, delete any queue left behind before redeploying with the same configuration name and the same `app.baseStackName` into the same account and Region.

Check the indexer dead-letter queues before deleting them. They hold the asset and file records the indexer could not add to the search index, and a redeploy does not replay them — run a reindex to rebuild the index for the affected assets and files.

Check the Physna sync dead-letter queues the same way when Physna sync is enabled. They hold the file and asset sync events that never reached Physna, and a redeploy does not replay them — anything left in them is a file or asset the Physna tenant does not have.

Check the vector indexer dead-letter queue and the `vector.embedding.ready` rule dead-letter queue before deleting them when vector search is enabled. They hold embedding documents and file lifecycle records the vector indexer could not apply, and a redeploy does not replay them — invoke the vector reindexer (see [Reindex Utility](../developer/utilities/reindex.md)) to rebuild the vector index for the affected files.
:::

:::note[GenAI CAD STEP agent runtime and guardrail]
The GenAI CAD STEP agent's Amazon Bedrock AgentCore Runtime (`vams_cad_step_agent_<hash>`, on the `agentcore` runtime) and the Amazon Bedrock guardrail the deployment creates when `bedrockGuardrail.guardrailId` is empty (`vams-cad-step-agent-<hash>`) are deleted with the stack. Deleting the runtime takes several minutes longer than the rest of the pipeline stack. Both names are deterministic, so if a teardown fails and leaves either behind, delete it before redeploying with the same configuration name and account:

```bash
aws bedrock-agentcore-control delete-agent-runtime --agent-runtime-id <RUNTIME_ID>

aws bedrock list-guardrails \
    --query "guardrails[?starts_with(name, 'vams-cad-step-agent-')].[name,id]" --output text
aws bedrock delete-guardrail --guardrail-identifier <GUARDRAIL_ID>
```

:::

## Step 2: Delete S3 buckets

Amazon S3 buckets with objects cannot be deleted by CloudFormation. Empty and delete each VAMS-managed bucket.

Select the buckets from the AWS CloudFormation record of the deleted stack, never by a name match. The commands below delete every object version and delete marker, so S3 Versioning cannot bring the data back, and a name match also selects the buckets of every other deployment whose stack name contains this one (a stack named `vams-core-prod1` matches the buckets of `vams-core-prod10`). A deleted stack is addressed by its stack ID: use the stack ID of the `DELETE_COMPLETE` row whose creation time is that of the deployment you are removing, as [Step 4](#step-4-delete-amazon-cloudwatch-log-groups) describes, or of its `DELETE_FAILED` row when the destroy stopped. A row with any other status is a stack that exists now, such as a redeploy with the same stack name, and the commands refuse its stack ID. The list holds the buckets the stack kept or could not delete, and leaves out the buckets AWS CloudFormation deleted itself. External buckets configured through `externalAssetBuckets` are not stack resources, so they are never in it.

With the Application Load Balancer front end, two of those buckets have fixed names: `<app.useAlb.domainHost>-webappaccesslogs`, which the destroy keeps, and `<app.useAlb.domainHost>`, when the destroy stopped on it. A later deployment with the same `app.useAlb.domainHost` creates buckets of the same names, and the deleted stack's record still names them. So the commands also read each bucket's `aws:cloudformation:stack-id` tag, which AWS CloudFormation sets to the stack that created the bucket, and leave out, with a message, every bucket that another stack created or whose tag cannot be read. Add a left-out bucket to the file by hand only once you know it is this deployment's.

The first commands write the list to `vams-buckets-to-delete.txt` and delete nothing. They remove any earlier list first, and write the new one only when every AWS CLI call succeeded, so a failed lookup leaves no file:

```bash
# Resolve the stack ID (list-stacks includes stacks deleted within the last 90 days)
aws cloudformation list-stacks \
    --query "StackSummaries[?StackName=='<VAMS_STACK_NAME>'].[StackId,StackStatus,CreationTime]" \
    --output text

# Print each bucket of a stack and its nested stacks that AWS CloudFormation did not delete
# itself, with the ID of the stack that holds it
vams_stack_buckets() {
    STACKS="$1"
    while [ -n "${STACKS}" ]; do
        NEXT=""
        for STACK in $(echo "${STACKS}"); do
            LEVEL=$(aws cloudformation list-stack-resources \
                --stack-name "${STACK}" \
                --query 'StackResourceSummaries[].[ResourceType,PhysicalResourceId,ResourceStatus]' \
                --output text) || return 1
            printf '%s\n' "${LEVEL}" \
                | awk -F '\t' -v stack="${STACK}" \
                    '$1 == "AWS::S3::Bucket" && $2 != "None" && $3 != "DELETE_COMPLETE" { print $2 "\t" stack }'
            NEXT="${NEXT} $(printf '%s\n' "${LEVEL}" \
                | awk -F '\t' '$1 == "AWS::CloudFormation::Stack" && $2 != "None" { print $2 }')"
        done
        STACKS=$(echo ${NEXT})
    done
}

# Write the buckets that the deleted stack, given by its stack ID, created and still names
# to vams-buckets-to-delete.txt (>| writes even under set -o noclobber)
vams_find_buckets() {
    rm -f vams-buckets-to-delete.txt vams-buckets-to-delete.tmp
    STATUS=$(aws cloudformation list-stacks \
        --query "StackSummaries[?StackId=='$1'].StackStatus" --output text) || return 1
    case "${STATUS}" in
        DELETE_COMPLETE | DELETE_FAILED) ;;
        *)
            echo "Stack $1 is ${STATUS:-not found}, not DELETE_COMPLETE or DELETE_FAILED." >&2
            return 1
            ;;
    esac
    vams_stack_buckets "$1" >| vams-bucket-candidates.txt || return 1
    : >| vams-buckets-to-delete.tmp
    for BUCKET in $(cut -f1 vams-bucket-candidates.txt); do
        OWNER=$(awk -F '\t' -v b="${BUCKET}" '$1 == b { print $2; exit }' vams-bucket-candidates.txt)
        if ! CREATOR=$(aws s3api get-bucket-tagging --bucket "${BUCKET}" \
            --query "TagSet[?Key=='aws:cloudformation:stack-id'].Value" --output text 2>/dev/null); then
            echo "Leaving out ${BUCKET}: it does not exist, has no tags, or its tags cannot be read." >&2
        elif [ "${CREATOR}" != "${OWNER}" ]; then
            echo "Leaving out ${BUCKET}: it was created by ${CREATOR:-no stack}, not by ${OWNER}." >&2
        else
            echo "${BUCKET}" >> vams-buckets-to-delete.tmp
        fi
    done
    mv vams-buckets-to-delete.tmp vams-buckets-to-delete.txt
}

vams_find_buckets "<VAMS_STACK_ID>" \
    && cat vams-buckets-to-delete.txt \
    || echo "No list was written: fix the error above, then run these commands again."
```

Read `vams-buckets-to-delete.txt` before you delete anything, and remove the line of any bucket you want to keep. If a deployment with the same `app.useAlb.domainHost` exists now, check that neither `<app.useAlb.domainHost>` nor `<app.useAlb.domainHost>-webappaccesslogs` is in the file, and remove the line if it is. Then empty and delete the buckets that the file lists, and no others, in the same folder:

```bash
# Delete every object version and delete marker of a bucket, 1,000 per call (the
# delete-objects limit), until the bucket is empty. --no-paginate makes one listing call,
# which returns at most 1,000 versions and delete markers together.
empty_bucket_versions() {
    local bucket="$1" batch="$1-versions.json" errors
    while true; do
        aws s3api list-object-versions --bucket "${bucket}" --no-paginate --output json \
            --query '{Objects: [Versions[].{Key:Key,VersionId:VersionId}, DeleteMarkers[].{Key:Key,VersionId:VersionId}][]}' \
            >| "${batch}" || break
        grep -q '"Key"' "${batch}" || break
        errors=$(aws s3api delete-objects --bucket "${bucket}" --delete "file://${batch}" \
            --query 'length(Errors || `[]`)' --output text) || break
        if [ "${errors}" != "0" ]; then
            echo "${errors} versions of s3://${bucket} could not be deleted; stopping"
            break
        fi
    done
    rm -f "${batch}"
}

# Empty and delete each bucket in the list (including versioned objects)
if [ ! -f vams-buckets-to-delete.txt ]; then
    echo "vams-buckets-to-delete.txt is not in this folder: run the commands above first."
else
    for BUCKET in $(cat vams-buckets-to-delete.txt); do
        if ! aws s3api head-bucket --bucket "${BUCKET}" 2>/dev/null; then
            echo "s3://${BUCKET} no longer exists or is not readable; skipping"
            continue
        fi
        echo "Emptying s3://${BUCKET}, all versions and delete markers..."
        empty_bucket_versions "${BUCKET}"

        # Delete the bucket
        echo "Deleting s3://${BUCKET}..."
        aws s3 rb "s3://${BUCKET}"
    done
fi
```

VAMS creates the following S3 buckets. The asset, auxiliary, artefacts, access logs, web app access logs, and GPU model cache buckets use a `RETAIN` removal policy and require manual deletion. The web app bucket is emptied and deleted automatically during stack teardown, so it normally requires manual deletion only if the stack deletion fails partway.

| Bucket                     | Removal on teardown     | Blocks redeploy if left behind?     | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| -------------------------- | ----------------------- | ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Asset bucket(s)            | Retained (manual)       | No — auto-named                     | Stores uploaded asset files. One bucket per configuration (new bucket and/or external).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| Auxiliary bucket           | Retained (manual)       | No — auto-named                     | Stores auto-generated previews, pipeline working files, staged asset export payloads, and viewer data. Staged export payloads under the `vams.assetExports/` prefix expire 8 days after creation, with their noncurrent versions and delete markers. Download as Zip archives under the `vams.preparedDownloads/` prefix expire 7 days after creation and need no backup. When the Video SOP/BOM Extraction pipeline is enabled, objects under the `pipelines/genai-video-sop-bom/` prefix (that pipeline's working files) expire 30 days after creation, their noncurrent versions one day after deletion, and their delete markers with them; the bucket itself, and everything outside those prefixes, is retained. |
| Artefacts bucket           | Retained (manual)       | No — auto-named                     | Stores CDK deployment artefacts and pipeline registration bundles.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Access logs bucket         | Retained (manual)       | No — auto-named                     | Stores S3 server access logs.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Model cache bucket(s)      | Retained (manual)       | No — auto-named                     | Caches downloaded model weights for the NVIDIA Cosmos, NVIDIA FoundationFlow, NVIDIA GR00T and Image to 3D pipelines. Present only when `useNvidiaCosmos`, `useNvidiaCosmos3`, `useNvidiaFoundationFlow`, `useNvidiaGr00t`, or `useImageTo3d` was enabled.                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Web app bucket             | Deleted (emptied first) | ALB only — fixed name (domain host) | Stores the built frontend static files (for both CloudFront and ALB deployments).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| Web app access logs bucket | Retained (manual)       | ALB only — fixed name (domain host) | Stores the ALB or CloudFront access logs and the web app bucket's server access logs. Kept on teardown with its logs; see [the web app access-log bucket](#the-web-app-access-log-bucket-is-kept).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |

:::note[Retained does not mean it blocks a redeploy]
The retained asset, auxiliary, artefacts, access logs, and model cache buckets are **auto-named** by AWS CloudFormation, so they can be left in place when redeploying with the same configuration name — they will not cause a name collision. So is the web app access logs bucket of a CloudFront deployment. Delete them only when you intend to permanently remove the stored data. By contrast, under ALB deployments the web app bucket and its access logs bucket carry fixed names derived from the configured domain host. The access logs bucket is always kept, and the web app bucket is left behind only when a teardown fails; delete whichever remains before redeploying with the same domain host to avoid a bucket-name collision.
:::

:::warning[Check for orphaned ALB web buckets before redeploying into ALB mode]
The two domain-host-named buckets, `{domainHost}` and `{domainHost}-webappaccesslogs`, are the only VAMS buckets whose names can collide. A teardown and a switch of the web distribution mode from ALB to Amazon CloudFront both keep `{domainHost}-webappaccesslogs`, and either can leave `{domainHost}` behind when its delete does not complete. List both names before deploying into ALB mode again and delete any that remain, with the commands in [the web app access-log bucket](#the-web-app-access-log-bucket-is-kept):

```bash
DOMAIN_HOST="vams.example.com"   # app.useAlb.domainHost

for BUCKET in "${DOMAIN_HOST}" "${DOMAIN_HOST}-webappaccesslogs"; do
    aws s3api head-bucket --bucket "${BUCKET}" 2>/dev/null && echo "${BUCKET} still exists"
done
```

Both hold only the built frontend files and its access logs, so removing them destroys no asset data; keep a copy of the access logs first if you still need them. A deployment that hits the collision fails with `AlreadyExists` on the bucket name and rolls the nested stack back — see [Switching between CloudFront and ALB](deploy-the-solution.md#switching-between-cloudfront-and-alb).
:::

:::warning[Model cache buckets can hold hundreds of gigabytes]
A model cache bucket holds the model weights the GPU pipelines download on first use — a single Cosmos 3 Super checkpoint is roughly 133 GB — so it is often the largest retained bucket in a deployment and the one whose ongoing Amazon S3 charges are most noticeable. The bucket list above includes it; it is an expected bucket, not a stray. The Amazon EFS filesystem that the same pipelines use as their working model cache is deleted with the stack and needs no manual step.
:::

## Step 3: Delete DynamoDB tables

VAMS DynamoDB tables use a `RETAIN` removal policy, so they and their contents survive stack teardown and require manual deletion. This protects against accidental data loss. Every table is auto-named by AWS CloudFormation, so a retained table never blocks a redeploy with the same configuration name — delete the tables only when you intend to permanently remove the stored data. This includes the five compliance tables (`Compliance{Schema,AssetState,Evaluation,Cascade,Audit}StorageTable`), which follow the same retained, auto-named pattern. The listing includes the vector embeddings table, which is created in every deployment and holds items only after vector search has been enabled (it is kept while the feature is off so that the embeddings survive an off-on cycle); its vector index is part of the table and is deleted with it. The listing also includes the workflow execution locks table (`WorkflowExecutionLocksStorageTable` in the generated name), which holds only short-lived concurrency locks of running executions: nothing in it needs a backup, and a redeploy creates a new, empty one. The workflow execution queue table (`WorkflowExecutionQueueStorageTable`, deployed whatever `app.workflows.executionQueue.enabled` says, and empty while the queue is off unless runs were still queued when it was turned off) is the same: it holds queued and running slots of workflow runs, and a redeploy creates a new, empty one. The large object copy jobs table (`LargeObjectCopyJobsStorageTable`) is the same: it holds the progress of copies into assets, which expire 30 days after they finish, and needs no backup. The zip download requests table (`ZipDownloadRequestsStorageTable`) holds only Download as Zip jobs, which expire after 7 days, and needs no backup either. This includes `AuditLogQueriesStorageTable` (audit search handles, auto-named, seven-day TTL); it holds no audit records and can be deleted by hand. It is created whether or not `app.auditLogging.search.enabled` is `true`.

Select the tables from the AWS CloudFormation record of the deleted stack, as in [Back up DynamoDB tables](#back-up-dynamodb-tables), never by a name match. The record keeps every retained table with its name for 90 days. A deleted stack is addressed by its stack ID: use the stack ID of the `DELETE_COMPLETE` row whose creation time is that of the deployment you are removing, as [Step 4](#step-4-delete-amazon-cloudwatch-log-groups) describes. A redeploy with the same stack name has its own stack ID and its own tables, so they are not in the list:

```bash
# Resolve the stack ID (list-stacks includes stacks deleted within the last 90 days)
aws cloudformation list-stacks \
    --query "StackSummaries[?StackName=='<VAMS_STACK_NAME>'].[StackId,StackStatus,CreationTime]" \
    --output text

# List the tables of the deleted stack
vams_stack_resources "<VAMS_STACK_ID>" AWS::DynamoDB::Table > vams-tables-to-delete.txt \
    && cat vams-tables-to-delete.txt \
    || echo "The list is incomplete: fix the error above, then run this command again."

# Delete each table in the list
for TABLE in $(cat vams-tables-to-delete.txt); do
    echo "Deleting table ${TABLE}..."
    aws dynamodb delete-table --table-name "${TABLE}"
done
```

If the stack was deleted more than 90 days ago, find the tables by their `vams:stackname` tag, which VAMS sets to the stack name. The tag is the same on every deployment of that stack name, so compare the list with the tables of any current stack of the same name (`vams_stack_resources "<VAMS_STACK_NAME>" AWS::DynamoDB::Table`) and delete only the tables that are not among them:

```bash
aws resourcegroupstaggingapi get-resources \
    --resource-type-filters dynamodb:table \
    --tag-filters Key=vams:stackname,Values=<VAMS_STACK_NAME> \
    --query 'ResourceTagMappingList[].ResourceARN' --output text
```

## Step 4: Delete Amazon CloudWatch log groups

VAMS creates Lambda function log groups and explicitly named log groups under `/aws/vendedlogs/` that may persist after stack deletion. The named log groups (audit, workflow, orchestration bus, VPC flow logs, AWS CloudTrail, and per-pipeline state machine and container groups) use deterministic names derived from the stack name and account ID. If any are left behind, they will conflict with the same-named groups on a subsequent redeploy using the same configuration name and account, so delete them before redeploying.

The Lambda function log groups are not stack resources: AWS Lambda creates each one, under `/aws/lambda/<function name>`, when the function first runs, and no removal policy applies to it, so it stays after the stack is deleted. That includes the log groups of the compliance trigger and the compliance job Lambda, whose function names CloudFormation generates from the stack name; the commands below find them with the other Lambda log groups.

The key named log groups are:

-   `/aws/vendedlogs/VAMSAudit*-{hash}` — Audit log groups (authentication, authorization, file upload/download, actions, errors)
-   `/aws/vendedlogs/vamsPipelineWorkflows-{hash}` — Step Functions workflow execution logs
-   `/aws/vendedlogs/VAMSStateMachine-LargeObjectCopy{hash}` — Large object copy state machine logs
-   `/aws/vendedlogs/VAMSOrchestrationBusAudit-{hash}` — EventBridge orchestration bus audit
-   `/aws/vendedlogs/VAMSCloudWatchVPCLogs-{hash}` — VPC flow logs (conditional on `useGlobalVpc`)
-   `/aws/vendedlogs/VAMSCloudTrailLogs-{hash}` — AWS CloudTrail logs (conditional on `addStackCloudTrailLogs`)
-   `aws-waf-logs-vams-{hash}` — AWS WAF request logs, one per web ACL (conditional on `useWaf`). Outside the `/aws/vendedlogs/` namespace because AWS WAF requires the `aws-waf-logs-` prefix, and the CloudFront ACL's group is in us-east-1 rather than the deployment Region
-   `/aws/vendedlogs/VAMSstateMachine-*{hash}` and `/aws/vendedlogs/VAMSStateMachine-*{hash}` — Per-pipeline state machine logs. Both spellings are in use: the CoordTransform, SystemGenAiMetadata, ModelOps, RapidPipeline, CadStepAgent and VideoSopBom pipelines (and, with the SYSTEM GenAI metadata pipeline's `useGenAiAnalysis` on, the asset summary's `SystemGenAiAssetSummary`) use the upper-case `VAMSStateMachine-`, and the remaining pipelines use `VAMSstateMachine-`. The commands below read each group's name from the stack, so they cover both
-   `/aws/vendedlogs/Pipelines/*` — Per-pipeline container logs. The AWS Fargate job groups are `CoordTransform{hash}`, `SystemGenAiMetadataRender{hash}`, `Preview3dThumbnail{hash}`, `PcPotreeViewerPDAL{hash}`, `PcPotreeViewerPotree{hash}`, `VideoSopBom{hash}` and `CadStepAgent{hash}` (conditional on the matching pipeline flag; `CadStepAgent{hash}` on the GenAI CAD STEP agent's `fargate` runtime only); the RapidPipeline and ModelOps groups are named for their container

A pipeline configured with `useCodeBuild: true` also leaves one build log group per AWS CodeBuild project, `/aws/codebuild/<project name>`. AWS CodeBuild creates these groups on a project's first build, so AWS CloudFormation does not delete them with the stack, and they keep the CloudWatch Logs default retention of never expire. AWS CloudFormation generates the project names, so a leftover group does not block a redeploy, and the names do not carry the stack name.

The REST API stage's execution logging writes to `API-Gateway-Execution-Logs_<REST_API_ID>/api`, a log group that Amazon API Gateway creates and no stack owns, so it also stays after the stack is deleted. A redeploy creates a new REST API ID, so a leftover group does not block it.

The GenAI CAD STEP agent on its `agentcore` runtime leaves log groups that the stack never owned as well: Amazon Bedrock AgentCore creates `/aws/bedrock-agentcore/runtimes/<runtime id>-DEFAULT` for each runtime the deployment had, so stack deletion does not remove them. The runtime ID begins with the runtime name, `vams_cad_step_agent_<hash>`, which a redeploy with the same configuration reuses under a new runtime ID.

The orchestration bus audit log group's resource policy belongs to the log group and is deleted with it, so deleting one deployment does not affect another deployment's audit logging. The log groups of a provisioned Amazon OpenSearch Service domain carry their own policies the same way. An older deployment with a provisioned domain has one account-level CloudWatch Logs resource policy for the domain's logs (its name starts with `ESLogPolicy`) until it is updated to v2.7.0 or later, which removes it, and deleting that stack removes it too. If an update left it behind, delete it with `aws logs delete-resource-policy --policy-name <name>` after checking that no deployment still on an earlier release uses it. To confirm that none is left behind, list the account-level policies in the Region:

```bash
aws logs describe-resource-policies --query 'resourcePolicies[].policyName' --output text
```

The prefixes of the named log groups, such as `/aws/vendedlogs/VAMS`, `/aws/vendedlogs/vamsPipelineWorkflows` and `/aws/vendedlogs/Pipelines/`, are the same for every VAMS deployment; only the hash at the end tells one deployment's groups from another's. A deletion by prefix therefore also removes the log groups of every other VAMS deployment in the same account and Region, and of any other application that names its groups under `/aws/vendedlogs/Pipelines/`. Select the groups from the AWS CloudFormation record of the deleted stack instead. AWS CloudFormation keeps that record for 90 days and addresses a deleted stack by its stack ID, so list the stacks of the deployment's stack name first, as in [Identify the key](#identify-the-key):

```bash
# List the stacks of that name, including those deleted within the last 90 days
aws cloudformation list-stacks \
    --query "StackSummaries[?StackName=='<VAMS_STACK_NAME>'].[StackId,StackStatus,CreationTime]" \
    --output text
```

Use the stack ID of the `DELETE_COMPLETE` row whose creation time is that of the deployment you are removing. A row with any other status is a stack of the same name that exists now, such as a redeploy with the same configuration. The hash in a named log group's name comes from the stack name and the account ID, so that stack's named log groups have the same names as the deleted deployment's.

The commands below read the resources of the deleted stack and of every nested stack, derive the log group name of each log group, Lambda function, AWS CodeBuild project, REST API, Amazon ECS cluster, Amazon EKS cluster and Amazon Bedrock AgentCore runtime among them, and leave out every name that a current stack of the same name derives the same way. They write the names that still exist in the account and Region to `vams-log-groups-to-delete.txt`, and they delete nothing. Any AWS CLI error stops them with an empty file, so a throttled or failed call never leaves a partial list:

```bash
# Retry throttled AWS CLI calls, so that only an error that remains stops the commands below
export AWS_RETRY_MODE=adaptive AWS_MAX_ATTEMPTS=10

# Print the log group names that a stack and its nested stacks derive from their resources
vams_stack_log_groups() {
    echo "$1" > vams-stacks.txt
    : > vams-stack-resources.txt
    while [ -s vams-stacks.txt ]; do
        : > vams-stack-level.txt
        for STACK in $(cat vams-stacks.txt); do
            aws cloudformation list-stack-resources \
                --stack-name "${STACK}" \
                --query 'StackResourceSummaries[].[ResourceType,PhysicalResourceId]' \
                --output text >> vams-stack-level.txt || return 1
        done
        cat vams-stack-level.txt >> vams-stack-resources.txt
        awk -F '\t' '$1 == "AWS::CloudFormation::Stack" && $2 != "None" { print $2 }' \
            vams-stack-level.txt > vams-stacks.txt
    done
    awk -F '\t' '
        $1 == "AWS::Logs::LogGroup"         { print $2 }
        $1 == "AWS::Lambda::Function"       { print "/aws/lambda/" $2 }
        $1 == "AWS::CodeBuild::Project"     { print "/aws/codebuild/" $2 }
        $1 == "AWS::ApiGateway::RestApi"    { print "API-Gateway-Execution-Logs_" $2 "/api" }
        $1 == "AWS::ECS::Cluster"           { print "/aws/ecs/containerinsights/" $2 "/performance" }
        $1 == "Custom::AWSCDK-EKS-Cluster"  { print "/aws/eks/" $2 "/cluster"
                                              print "/aws/containerinsights/" $2 "/performance" }
        $1 == "AWS::BedrockAgentCore::Runtime" { print "/aws/bedrock-agentcore/runtimes/" $2 "-DEFAULT" }
    ' vams-stack-resources.txt
}

# Write the log groups of the deleted stack that exist and that no current stack of the
# same name derives to vams-log-groups-to-delete.txt, given the stack name and stack ID
vams_find_log_groups() {
    : > vams-log-groups-to-delete.txt
    STATUS=$(aws cloudformation list-stacks \
        --query "StackSummaries[?StackId=='$2'].StackStatus" --output text) || return 1
    if [ "${STATUS}" != "DELETE_COMPLETE" ]; then
        echo "Stack $2 is ${STATUS:-not found}, not DELETE_COMPLETE." >&2
        return 1
    fi
    vams_stack_log_groups "$2" > vams-log-group-candidates.txt || return 1
    aws cloudformation list-stacks \
        --query "StackSummaries[?StackName=='$1' && StackStatus!='DELETE_COMPLETE'].StackId" \
        --output text > vams-current-stacks.txt || return 1
    : > vams-log-groups-current.txt
    for CURRENT in $(cat vams-current-stacks.txt); do
        vams_stack_log_groups "${CURRENT}" >> vams-log-groups-current.txt || return 1
    done
    aws logs describe-log-groups \
        --query 'logGroups[].logGroupName' \
        --output text > vams-account-log-groups.txt || return 1
    tr '\t' '\n' < vams-account-log-groups.txt > vams-account-log-group-names.txt
    awk '
        FILENAME == ARGV[1] { current[$0] = 1; next }
        FILENAME == ARGV[2] { candidate[$0] = 1; next }
        ($0 in candidate) && !($0 in current)
    ' vams-log-groups-current.txt vams-log-group-candidates.txt vams-account-log-group-names.txt \
        > vams-log-groups-to-delete.txt
}

vams_find_log_groups "<VAMS_STACK_NAME>" "<VAMS_STACK_ID>" \
    && cat vams-log-groups-to-delete.txt \
    || echo "The list is incomplete: fix the error above, then run these commands again."
```

Read `vams-log-groups-to-delete.txt` before you delete anything. Each line names a log group of a resource in the deleted deployment's stacks that no current stack of the same name has. Remove the line of any group you want to keep, such as an audit log group that your records retention requires. An empty file with no error means that no log group of the deployment is left. Then delete the groups that the file lists, and no others:

```bash
# Delete the log groups listed in vams-log-groups-to-delete.txt
for LG in $(cat vams-log-groups-to-delete.txt); do
    echo "Deleting log group ${LG}..."
    aws logs delete-log-group --log-group-name "${LG}"
done
```

The stack record holds the resources the stack had when it was deleted. A Lambda function that an earlier update replaced, or that an earlier deployment of the same stack name created, left its log group under a function name that the record does not hold. AWS CloudFormation generates these function names from the stack name, which it shortens to as few as its first 25 characters, so the commands below list the Lambda log groups whose names begin with those characters and whose function no longer exists. A group whose function still exists belongs to a current deployment, and the commands leave it out. The list can still include the groups of another removed deployment whose stack name begins with the same 25 characters, so delete a group from it only by its full name, once you know it is this deployment's:

```bash
# List the Lambda log groups whose name begins with the first 25 characters of the
# stack name and whose function no longer exists
PREFIX=$(printf '%s' "<VAMS_STACK_NAME>" | cut -c1-25)
for LG in $(aws logs describe-log-groups \
    --log-group-name-prefix "/aws/lambda/${PREFIX}" \
    --query 'logGroups[].logGroupName' --output text); do
    aws lambda get-function --function-name "${LG#/aws/lambda/}" \
        --query Configuration.FunctionArn --output text 2>&1 \
        | grep -q ResourceNotFoundException && echo "${LG}"
done

aws logs delete-log-group --log-group-name "<LOG_GROUP_NAME>"
```

A GenAI CAD STEP agent runtime that an earlier update replaced left its log group under a runtime ID that the record no longer holds. Every runtime ID of a deployment begins with the same runtime name, `vams_cad_step_agent_<hash>`: the text between `/aws/bedrock-agentcore/runtimes/` and the first `-` in `vams-log-group-candidates.txt`. The commands below list the log groups of that runtime name whose runtime no longer exists. A redeploy with the same configuration reuses the runtime name, and the commands leave out the group of its current runtime. Delete a group from the list by its full name:

```bash
# List the AgentCore runtime log groups of that runtime name whose runtime no longer exists
for LG in $(aws logs describe-log-groups \
    --log-group-name-prefix "/aws/bedrock-agentcore/runtimes/<CAD_RUNTIME_NAME>-" \
    --query 'logGroups[].logGroupName' --output text); do
    RUNTIME_ID=${LG#/aws/bedrock-agentcore/runtimes/}
    aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id "${RUNTIME_ID%-DEFAULT}" \
        --query agentRuntimeId --output text 2>&1 \
        | grep -q ResourceNotFoundException && echo "${LG}"
done
```

The other stacks that `cdk destroy --all` deletes in [Step 1](#step-1-destroy-the-cdk-stack), the AWS WAF stacks and the per-Region notification stacks among them, also leave the log groups of their Lambda functions behind, for example that of the `CustomCrossRegionExportWriter` function of the CloudFront web ACL's stack, `<name>-waf-<baseStackName>-<region>`, which is in us-east-1 whatever the deployment Region. To remove them, run the first command and `vams_find_log_groups` again with that stack's name and the stack ID of its `DELETE_COMPLETE` row, and then the delete commands, in the stack's Region: for a stack outside the deployment Region, run `export AWS_REGION=<region> AWS_DEFAULT_REGION=<region>` first, which AWS CLI version 2 and version 1 both read, and set both back to the deployment Region afterwards.

:::note[Log groups the stack record does not name]

-   The AWS Batch compute environment of the Isaac Lab pipeline, and that of the 3D Basic Conversion native CAD converter on GPU instances (`nvidiaCadConverter.enabled` without `cpuOnlyWithLicense`; this part is unverified until the GPU smoke test), each run on an Amazon ECS cluster that AWS Batch creates, so the stack record does not hold that cluster's Container Insights group, `/aws/ecs/containerinsights/AWSBatch-<compute environment>-<id>/performance`. `<compute environment>` is the name at the end of the ARN of the pipeline's `AWS::Batch::ComputeEnvironment` resource in the deleted stack's record. Delete the group by its full name.
-   `/aws/batch/job` is the default log group of every AWS Batch job in the account and Region that sets no log configuration, so it is shared with other workloads. Leave it in place.
-   When the deleted stack's record is older than 90 days, `vams_find_log_groups` reports the stack as not found. The Lambda log group list is then the only way to find the deployment's groups by name; the AWS CodeBuild and API Gateway execution log groups carry no name of the deployment, so they cannot be told apart from another deployment's.

:::

:::warning[Redeploying with the same configuration]
VAMS log group names are deterministic (a hash of the stack name plus account ID). If you intend to redeploy VAMS with the same configuration name into the same account, you **must** delete any orphaned `/aws/vendedlogs/...` groups first. A pre-existing log group with the same name causes the deployment's log group creation to fail. This most commonly affects the conditional `VAMSCloudTrailLogs` (when `addStackCloudTrailLogs` is enabled) and `VAMSCloudWatchVPCLogs` (when `useGlobalVpc` is enabled) groups.
:::

## Step 5: Delete orphaned Amazon ECR repositories

A pipeline configured with `useCodeBuild: true` (for Zip Archive, `app.pipelines.useZipDownloads.useCodeBuild`) creates a private Amazon ECR repository for its container image. All of them use the `DESTROY` removal policy with `emptyOnDelete`, so a clean teardown removes both the repository and its images.

Most are auto-named by AWS CloudFormation and cannot collide on a redeploy. Four carry an explicit, lower-cased name — the Coordinate Transform repository, `<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>-coordtransform`, the Video SOP/BOM Extraction repository, `<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>-videosopbom`, the GenAI CAD STEP agent repository, `<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>-cadstepagent`, and the Zip Archive repository, `<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>-ziparchive`, each with `-kms` appended when `app.useKmsCmkEncryption.enabled` is `true`, where `<CONFIG_NAME>` and `<BASE_STACK_NAME>` are the `name` and `app.baseStackName` values of `config.json` and `<REGION>` is the VAMS Region — so if a teardown fails and leaves any of them behind, delete it before redeploying with the same configuration name and account. The commands below show the names without the key; add `-kms` to each name for a deployment with the CMK enabled. With the CMK enabled, the repositories are encrypted with the VAMS KMS key, and deleting one retires the grants Amazon ECR holds on the key, so the caller needs `kms:RetireGrant` on the key:

```bash
# Check for the explicitly named repositories, one name per call
aws ecr describe-repositories \
    --repository-names "<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>-coordtransform" \
    --query 'repositories[].repositoryName' --output text 2>/dev/null
aws ecr describe-repositories \
    --repository-names "<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>-videosopbom" \
    --query 'repositories[].repositoryName' --output text 2>/dev/null
aws ecr describe-repositories \
    --repository-names "<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>-cadstepagent" \
    --query 'repositories[].repositoryName' --output text 2>/dev/null
aws ecr describe-repositories \
    --repository-names "<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>-ziparchive" \
    --query 'repositories[].repositoryName' --output text 2>/dev/null

# Delete each one that exists, including any images it still holds
aws ecr delete-repository \
    --repository-name "<REPOSITORY_NAME>" \
    --force
```

List and remove the auto-named repositories a failed teardown left behind as well. They hold only built container images, so removing them destroys no asset data — the next deployment rebuilds each image from source. Their names carry the stack name, so a name match also selects the repositories of other deployments whose stack name contains this one; read them from the stack's AWS CloudFormation record instead, with `vams_stack_resources` from [Back up DynamoDB tables](#back-up-dynamodb-tables). The stack ID of the deployment's `DELETE_FAILED` row, or of its `DELETE_COMPLETE` row after a retry, addresses the record (see [Step 3](#step-3-delete-dynamodb-tables)). The record also names the four explicitly named repositories:

```bash
# List the stack's repositories that still exist
for REPO in $(vams_stack_resources "<VAMS_STACK_ID>" AWS::ECR::Repository); do
    aws ecr describe-repositories \
        --repository-names "${REPO}" \
        --query 'repositories[].repositoryName' --output text 2>/dev/null
done
```

## Step 6: Delete AWS Systems Manager parameters

VAMS creates explicitly named SSM parameters under the deployment prefix `/<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>/` (resource-name parameters under `.../resourceNames/`, plus OpenSearch, web URL, and Location Service parameters). They are deleted with the stack, but if a stack deletion fails partway, orphaned parameters conflict with the same-named parameters on a subsequent redeploy using the same configuration name, so delete any remaining ones before redeploying. One parameter is never part of the stack: `.../resourceNames/dataMigrations/assetLocationIndex`, the completion marker the migration's `assetLocationIndex` step writes. It always remains after the stack is deleted; the loop below removes it with the rest.

```bash
# List remaining VAMS parameters for the deployment
aws ssm get-parameters-by-path \
    --path "/<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>" \
    --recursive \
    --query 'Parameters[].Name' --output text

# Delete them (deleteParameters accepts up to 10 names per call)
for P in $(aws ssm get-parameters-by-path \
    --path "/<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>" \
    --recursive \
    --query 'Parameters[].Name' --output text); do
    echo "Deleting parameter ${P}..."
    aws ssm delete-parameter --name "${P}"
done
```

:::note[Turning OpenSearch off removes its parameters]
When you turn Amazon OpenSearch Service off (`app.openSearch.useServerless.enabled` and `app.openSearch.useProvisioned.enabled` both `false`) and redeploy, VAMS deletes the OpenSearch endpoint and index-name parameters (`.../aos/endPoint`, `.../aos/assetIndexName` and `.../aos/fileIndexName`) as part of removing the schema-deploy resource. Parameters left by an earlier version that did not delete them stay until you delete them with the commands above, and so do the three parameters when you go from a pre-2.7.0 build straight to OpenSearch off in one deploy: deploy 2.7.0 first, then turn OpenSearch off in a later deploy.
:::

:::note[A leftover Amazon Location Service API key]
When Amazon Location Service is enabled, VAMS creates an API key named
`vams-location-api-key-<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>` and deletes it with the stack. A key that a stack did
not delete when it was removed or rolled back can remain in the account. It costs nothing while unused, but its name is deterministic, so it conflicts with a
redeploy that uses the same configuration name, stack name, and Region. List and remove any that remain:

```bash
aws location list-keys --query "Entries[].KeyName" --output text
aws location delete-key --key-name "vams-location-api-key-<CONFIG_NAME>-<BASE_STACK_NAME>-<REGION>"
```

A key created with no expiry deletes immediately. `--force-delete` is available if a key was given an
expiry in the past and is therefore subject to the deprecation waiting period.
:::

## Step 7: Delete the API Gateway account CloudWatch role

VAMS provisions the account-level API Gateway CloudWatch role that stage execution and access logging
requires. Both the `AWS::ApiGateway::Account` resource and the IAM role it points at use a `RETAIN`
removal policy, so they survive stack teardown.

That retention is deliberate. `AWS::ApiGateway::Account` holds **one** CloudWatch role ARN per AWS
account and Region, and every REST API in that account and Region delivers its stage logs through it.
Deleting the role while the account setting still references it leaves API Gateway configured with a
role ARN that no longer exists, which stops log delivery for **every** REST API there — including other
VAMS deployments and unrelated workloads that share the account and Region.

The role is explicitly named. A CDK aspect names every IAM role in the stack, producing a fixed name of
the form `<unique>CloudWatchRole<suffix>-<region>`, so the name embeds the configuration and base stack
name and two co-resident VAMS deployments do not collide on it.

**This step is optional when you redeploy the same configuration.** A new deployment checks, while
CloudFormation creates its core stack, whether a role with its CloudWatch role name already exists. If
it does, the deployment points the account setting at that role and does not create one, so a redeploy
after an uninstall, or after a first deployment that failed and rolled back, succeeds with the role in
place. The reused role then stays outside that deployment's stack, is still retained when the deployment
is removed, and is reused again by the next redeploy. A deployment that already exists keeps its own
role when you update it.

Before VAMS 2.7.0, a redeploy of the same configuration into the same account and Region failed on the
retained role, and this step was required first.

Delete the role only when no deployment of this configuration will run in that account and Region again:

```bash
# Find the retained role for this deployment
aws iam list-roles \
    --query "Roles[?contains(RoleName, 'CloudWatchRole')].RoleName" --output text

# Confirm what the account-level setting currently points at, in this Region
aws apigateway get-account --query 'cloudwatchRoleArn' --output text

# Delete only when the ARN above does NOT name this role, or no other REST API
# in this account and Region needs log delivery
aws iam delete-role --role-name "<ROLE_NAME>"
```

:::warning[Check the account setting before deleting]
Delete this role only after confirming that `aws apigateway get-account` does not point at it, or that
no other REST API in that account and Region relies on log delivery. A redeployed VAMS stack that reused
the role depends on it as long as it runs. If the setting still names the role you delete, re-point it
by redeploying VAMS or by setting `cloudwatchRoleArn` to a valid role.
:::

### How a name conflict surfaces on the next deployment

CloudFormation runs pre-deployment validation before it provisions anything, and an explicitly named
resource that already exists is reported as a name conflict. A redeploy that finds a retained resource of
this kind (another resource this page lists as explicitly named, or this role on a VAMS release before
2.7.0) therefore fails while the change set is still being created. No resource is created and nothing
is rolled back:

```
Failed to create change set cdk-deploy-change-set:
  ...RestApiNestedStackRestApiNestedStackResource... was not successfully created: Currently in FAILED.
```

Inspecting that change set reports the validation rather than the resource:

```
The following hook(s)/validation failed: [AWS::EarlyValidation::ResourceExistenceCheck].
```

The message names no resource, and the `DescribeEvents` API it suggests is not available in older AWS
CLI versions. Identify the conflict from the template instead — list the explicit names the deployment
declares and check which already exist:

```bash
# Every explicitly named IAM role in the synthesized assembly
npx cdk synth --all -o /tmp/vams-synth
grep -rho '"RoleName": "[^"]*"' /tmp/vams-synth/*.template.json | sort -u

# Which of them already exist in the account
aws iam list-roles --query "Roles[?contains(RoleName, '<deployment>')].RoleName" --output text
```

The same check applies to any resource this page lists as explicitly named, not only to this role.

## Step 8: Delete the AWS KMS key

When VAMS is deployed with KMS CMK encryption (`app.useKmsCmkEncryption.enabled: true`) and the key is created by VAMS rather than imported, the key uses a `RETAIN` removal policy and survives stack teardown. The retained DynamoDB tables and S3 buckets are encrypted under it, so the key must outlive them: a key in the pending-deletion state is disabled, and every read of a table or object encrypted under it fails, including point-in-time recovery restores.

Delete the key only after the other cleanup steps have removed the data encrypted under it: the retained buckets and tables in [Step 2](#step-2-delete-s3-buckets) and [Step 3](#step-3-delete-dynamodb-tables), and any Amazon OpenSearch Service collection or domain left behind by a failed teardown ([Step 10](#step-10-delete-amazon-opensearch-service-resources)), which is encrypted under the same key. Deleting the key is a deliberate final action, not part of the teardown.

### Identify the key

Every VAMS-generated key carries the same description, `VAMS Generated KMS Encryption key`, and VAMS creates no KMS alias, so the description does not distinguish the key of one deployment from the key of another. A deployment with an external asset bucket in another Region also retains, in that Region, the key its per-Region notification stack generated for the bucket's notification topics (description `VAMS Generated KMS Encryption key for asset bucket notification topics in <bucketRegion>`, logical ID `CrossRegionTopicsKmsKey`, tagged `vams:stackname` with that stack's name); nothing retained is encrypted under it, so it can be scheduled for deletion with `--region <bucketRegion>` as soon as that stack is gone. An imported multi-Region key's replica is yours and is not deleted here. A CloudFront deployment with no `optionalExternalCmkArn` likewise retains the key its `<name>-origin-verify-<baseStackName>-<region>` stack generated for the API origin verification secret (description `VAMS Generated KMS Encryption key for the API origin verification secret`, logical ID beginning with `ApiOriginVerifySecretKey`); the secret is destroyed with that stack, so the key can be scheduled for deletion once the stack is gone. Resolve the key from the AWS CloudFormation record of the stack that created it: it is the single `AWS::KMS::Key` resource in the deployment's storage nested stack, and its logical ID begins with `VAMSEncryptionKMSKey`. If you completed [Record stack resource identifiers](#record-stack-resource-identifiers) before teardown, the key id is already in `vams-nested-stack-resources.txt`.

AWS CloudFormation keeps the resource records of a deleted stack for 90 days, but a deleted stack is addressed by its unique stack ID rather than its name, so resolve the stack ID first. Successive deployments of the same stack name each have their own stack ID and creation time, which is what tells their keys apart:

```bash
# Resolve the stack ID (list-stacks includes stacks deleted within the last 90 days)
aws cloudformation list-stacks \
    --query "StackSummaries[?StackName=='<VAMS_STACK_NAME>'].[StackId,StackStatus,CreationTime]" \
    --output text

STACK_ID="<VAMS_STACK_ID>"

# Read the key id from the root stack and its nested stacks
for STACK in "${STACK_ID}" $(aws cloudformation list-stack-resources \
    --stack-name "${STACK_ID}" \
    --query "StackResourceSummaries[?ResourceType=='AWS::CloudFormation::Stack'].PhysicalResourceId" \
    --output text); do
    aws cloudformation list-stack-resources \
        --stack-name "${STACK}" \
        --query "StackResourceSummaries[?ResourceType=='AWS::KMS::Key'].[LogicalResourceId,PhysicalResourceId]" \
        --output text
done
```

If the stack was deleted more than 90 days ago, match the key on its tags instead. VAMS tags the key with `vams:stackname` set to the deployment's stack name, and `describe-key` reports the creation date, which distinguishes keys left behind by successive deployments of that same stack name:

```bash
for KEY in $(aws kms list-keys --query 'Keys[].KeyId' --output text); do
    STACK_TAG=$(aws kms list-resource-tags --key-id "${KEY}" \
        --query "Tags[?TagKey=='vams:stackname'].TagValue" --output text 2>/dev/null)
    if [ "${STACK_TAG}" = "<VAMS_STACK_NAME>" ]; then
        aws kms describe-key --key-id "${KEY}" \
            --query 'KeyMetadata.[KeyId,KeyState,CreationDate,Description]' --output text
    fi
done
```

### Schedule the key for deletion

```bash
# Schedule key deletion (minimum 7-day waiting period)
aws kms schedule-key-deletion \
    --key-id <KEY_ID> \
    --pending-window-in-days 30
```

:::danger[Confirm the key belongs to the deployment you are removing]
Never select the key by description alone. All VAMS-generated keys share the same description, so in an account that holds more than one VAMS deployment — or that has redeployed the same stack name — a key chosen that way can belong to a live deployment, and scheduling it for deletion makes that deployment's retained tables and buckets unreadable. Confirm the key id against the CloudFormation record or the `vams:stackname` tag of the deployment you are removing before running `schedule-key-deletion`.
:::

:::warning[KMS key waiting period]
AWS KMS enforces a minimum 7-day and maximum 30-day waiting period before a key is permanently deleted. During this period, the key is disabled but can be canceled. Use a 30-day window to allow time for discovering any remaining encrypted resources.
:::

:::note[A retained key does not block a redeploy]
The VAMS-generated key has no KMS alias and is addressed only by its generated key id and ARN, so leaving it in place does not cause a name collision when redeploying with the same configuration name and account. A redeploy creates its own key; the retained key remains available for decrypting data left behind by the previous deployment. Keys that remain enabled continue to incur a monthly charge.
:::

:::danger[External KMS keys]
If you provided an external KMS key via `app.useKmsCmkEncryption.optionalExternalCmkArn`, do **not** delete that key. It may be in use by other applications. Only remove the VAMS-specific key policy statements.
:::

## Step 9: Delete the Amazon Cognito user pool

If VAMS was deployed with Amazon Cognito authentication, the user pool is retained after stack deletion, because VAMS leaves it at the AWS CDK default removal policy for a user pool, `RETAIN`. Its ID stays in the AWS CloudFormation record of the deleted stack, so read it from there with `vams_stack_resources` and the stack ID from [Step 3](#step-3-delete-dynamodb-tables), rather than selecting user pools by name.

```bash
# Read the user pool ID from the deleted stack's record
vams_stack_resources "<VAMS_STACK_ID>" AWS::Cognito::UserPool

# Read the user pool's domain prefix, if it has one
aws cognito-idp describe-user-pool \
    --user-pool-id <USER_POOL_ID> \
    --query 'UserPool.Domain' --output text

# Delete the domain first (required before pool deletion)
aws cognito-idp delete-user-pool-domain \
    --domain <COGNITO_DOMAIN> \
    --user-pool-id <USER_POOL_ID>

# Delete the user pool
aws cognito-idp delete-user-pool \
    --user-pool-id <USER_POOL_ID>
```

## Step 10: Delete Amazon OpenSearch Service resources

If Amazon OpenSearch Service was enabled, delete the collection (Serverless) or domain (Provisioned).

### OpenSearch Serverless

The collection, collection group and security policy names do not contain the stack name. Each is a fixed prefix followed by the start of a SHA-1 hash of the stack name, the account ID and a resource label (`generateUniqueNameHash` in `infra/lib/helper/security.ts`), so compute the exact names of the deployment. A redeploy with the same stack name in the same account uses the same names, so run these commands only when no other deployment of that stack name exists. On macOS, use `shasum -a 1` in place of `sha1sum`:

```bash
# Compute the deployment's resource names
vams_name_hash() {
    printf '%s' "<VAMS_STACK_NAME><ACCOUNT_ID>$1" | sha1sum | cut -c1-"$2"
}
COLLECTION="collection$(vams_name_hash AOSSCollection 10)"
COLLECTION_GROUP="cg$(vams_name_hash AOSSCollectionGroup 24)"
ENCRYPTION_POLICY="ep$(vams_name_hash OSEncryptionPolicy 20)"
NETWORK_POLICY="np$(vams_name_hash OSNetworkPolicy 20)"

# Delete the collection, if it remains
COLLECTION_ID=$(aws opensearchserverless batch-get-collection \
    --names "${COLLECTION}" \
    --query 'collectionDetails[].id' --output text)
aws opensearchserverless delete-collection \
    --id "${COLLECTION_ID}"

# Delete the collection group once batch-get-collection no longer returns the collection
aws opensearchserverless delete-collection-group \
    --name "${COLLECTION_GROUP}"

# Delete the security policies
aws opensearchserverless delete-security-policy \
    --name "${ENCRYPTION_POLICY}" --type encryption

aws opensearchserverless delete-security-policy \
    --name "${NETWORK_POLICY}" --type network
```

:::note
A collection group is created for every Serverless deployment (its generation is `CLASSIC` or `NEXTGEN`, set by `openSearch.useServerless.nextGen`). Delete the collection before the collection group. All of these resources use a `DESTROY` removal policy, so AWS CloudFormation deletes them automatically on stack teardown; the commands above are a fallback for resources orphaned by a failed delete.
:::

### OpenSearch Provisioned

A domain remains only after a failed teardown. Read its name from the stack's AWS CloudFormation record with `vams_stack_resources` and the stack ID from [Step 3](#step-3-delete-dynamodb-tables), rather than selecting domains by name:

```bash
# Read the domain name from the stack's record
vams_stack_resources "<VAMS_STACK_ID>" AWS::OpenSearchService::Domain

# Delete the domain
aws opensearch delete-domain \
    --domain-name <DOMAIN_NAME>
```

## Step 11: Delete the AWS CodeArtifact domain

The Image to 3D pipeline creates a CodeArtifact domain and a `pypi-store` repository so that its
container builds pull Python packages through a cache rather than depending on the public package CDN,
in the Regions that offer AWS CodeArtifact; elsewhere there is nothing to delete in this step.
Both are removed with the stack. The domain carries an **explicit name**
(`<CONFIG_NAME>-<BASE_STACK_NAME>-imageto3d`, lower-cased, with each character other than a letter, digit or `-` replaced by `-`, and cut to 50 characters; with the CMK on, cut to 46 characters and followed by `-kms`), so an orphan left by a failed teardown blocks a redeploy
using the same configuration name.

```bash
# List VAMS CodeArtifact domains
aws codeartifact list-domains     --query "domains[?contains(name, '<CONFIG_NAME>')].name" --output table

# A domain must be empty of repositories before it can be deleted
aws codeartifact delete-repository     --domain <DOMAIN_NAME> --repository pypi-store

aws codeartifact delete-domain --domain <DOMAIN_NAME>
```

:::note[Cached packages are not customer data]
The repository holds copies of public PyPI packages only. Deleting it loses nothing but build speed --
the next build repopulates the cache from upstream.
:::

## Step 12: Clean up VPC resources

If VAMS was deployed with a VPC (`app.useGlobalVpc.enabled: true`) and the VPC was created by VAMS (not imported), verify VPC endpoints and the VPC itself are deleted.

```bash
# List VPC endpoints associated with VAMS
aws ec2 describe-vpc-endpoints \
    --filters "Name=vpc-id,Values=<VPC_ID>" \
    --query 'VpcEndpoints[].VpcEndpointId' --output text

# Delete remaining VPC endpoints
for EP in $(aws ec2 describe-vpc-endpoints \
    --filters "Name=vpc-id,Values=<VPC_ID>" \
    --query 'VpcEndpoints[].VpcEndpointId' --output text); do
    echo "Deleting VPC endpoint ${EP}..."
    aws ec2 delete-vpc-endpoints --vpc-endpoint-ids "${EP}"
done
```

:::note[Imported VPCs]
If you imported an external VPC via `app.useGlobalVpc.optionalExternalVpcId`, do **not** delete the VPC or its subnets. Only remove VAMS-created VPC endpoints and security groups.
:::

## Verification

After completing all cleanup steps, verify that no VAMS resources remain.

```bash
# Check for remaining CloudFormation stacks
aws cloudformation list-stacks \
    --stack-status-filter CREATE_COMPLETE UPDATE_COMPLETE \
    --query "StackSummaries[?contains(StackName, '<VAMS_STACK_NAME>')]"

# Check for remaining S3 buckets: each bucket listed in Step 2 that still exists. Run this
# in the folder where Step 2 wrote vams-buckets-to-delete.txt
if [ -f vams-buckets-to-delete.txt ]; then
    for BUCKET in $(cat vams-buckets-to-delete.txt); do
        aws s3api head-bucket --bucket "${BUCKET}" 2>/dev/null && echo "${BUCKET} still exists"
    done
else
    echo "vams-buckets-to-delete.txt is not in this folder: run this check where Step 2 wrote it."
fi

# Check for remaining DynamoDB tables
aws dynamodb list-tables \
    --query "TableNames[?contains(@, '<VAMS_STACK_NAME>')]"

# Check for remaining Lambda functions. A function name AWS CloudFormation generated holds only
# the first 25 characters of a longer stack name, so match on those; a function of another
# deployment whose stack name starts with the same 25 characters also matches
PREFIX=$(printf '%s' "<VAMS_STACK_NAME>" | cut -c1-25)
aws lambda list-functions \
    --query "Functions[?starts_with(FunctionName, '${PREFIX}')].[FunctionName]" \
    --output text

# Check for remaining log groups
aws logs describe-log-groups \
    --log-group-name-prefix "/aws/lambda/${PREFIX}" \
    --query 'logGroups[].logGroupName'
```

All of the above commands should return empty results when the uninstall is complete. An add-on can leave resources of its own that these checks do not cover; the pages of each add-on the deployment enabled list the checks for them.

## Cost impact after uninstall

The following table describes what stops incurring charges immediately after stack deletion versus resources that continue to incur charges until manually cleaned up.

| Resource                               | Charges stop after `cdk destroy` |                                             Charges continue until manual cleanup                                             |
| -------------------------------------- | :------------------------------: | :---------------------------------------------------------------------------------------------------------------------------: |
| AWS Lambda functions                   |               Yes                |                                                              --                                                               |
| Amazon API Gateway                     |               Yes                |                                                              --                                                               |
| Amazon CloudFront distribution         |               Yes                |                                                              --                                                               |
| Application Load Balancer              |               Yes                |                                                              --                                                               |
| Amazon DynamoDB tables (data storage)  |                --                |                                                Yes, until tables are deleted.                                                 |
| Amazon S3 buckets (data storage)       |                --                |                                          Yes, until buckets are emptied and deleted.                                          |
| Amazon S3 GPU model cache buckets      |                --                | Yes, until emptied and deleted. Often the largest retained storage cost — a single cached model checkpoint can exceed 100 GB. |
| Amazon CloudWatch log groups (storage) |                --                |                                              Yes, until log groups are deleted.                                               |
| AWS KMS keys                           |                --                |                                   Yes, until keys are scheduled for and complete deletion.                                    |
| Amazon OpenSearch Service              |                --                |                                        Yes, until collections or domains are deleted.                                         |
| Amazon Cognito user pool               |                --                |                                              Minimal, but remains until deleted.                                              |
| VPC endpoints                          |                --                |                                       Yes, hourly charges until endpoints are deleted.                                        |
| Elastic IP addresses (if ALB)          |                --                |                                              Yes, if allocated and not released.                                              |

:::tip[Cost verification]
After completing the uninstall, monitor your AWS billing dashboard for 24-48 hours to confirm that charges from VAMS resources have stopped. Use AWS Cost Explorer to filter costs by the VAMS CloudFormation stack tag if tags were applied during deployment.
:::

## Related resources

-   [Deploy the solution](deploy-the-solution.md)
-   [Update the solution](update-the-solution.md)
-   [External S3 setup](external-s3-setup.md)
