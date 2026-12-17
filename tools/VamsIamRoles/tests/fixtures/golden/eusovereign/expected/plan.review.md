# IAM role plan review

- Account: 111111111111, partition: aws-eusc, Region: eusc-de-east-1
- Stacks: `vams-core-example-eusc-de-east-1` (eusc-de-east-1), `vams-waf-example-eusc-de-east-1` (eusc-de-east-1)
- VAMS version: 2.7.0, aws-cdk-lib: 2.278.0, cloud assembly: 55.0.0
- Roles in this plan: 29
- Roles with customer-managed policies (over 10240 characters inline): 0
- Roles without any policy statement: 2
- Placeholders to replace after the first deploy: 1

## Broad scopes and guesses (REVIEW)

Every finding of severity review, by kind. `--fail-on-wildcard` exits 4 while any is left. After the first deploy `finalize` replaces a type-wide scope by the exact ARN only for a resource of the stacks it can read (KMS key, Cognito user pool, OpenSearch domain or collection, ECR repository, Bedrock guardrail, CloudFront distribution, WAF web ACL, CodeBuild project, Batch job queue, subnet, EFS file system). Until then, and for every other type-wide scope, `validate --approve --accept-type-wide` records that a person read each statement that gives a sensitive action such a scope.


### Resource that starts with a wildcard (matches other deployments in the account and Region) (11)

- `vams-core-example-eusc-de-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 0: arn:aws-eusc:events:eusc-de-east-1:111111111111:event-bus/*vams* on: events:PutEvents
- `vams-core-example-eusc-de-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 1: arn:aws-eusc:lambda:eusc-de-east-1:111111111111:function:*vams* on: lambda:InvokeFunction
- `vams-core-example-eusc-de-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 2: arn:aws-eusc:sqs:eusc-de-east-1:111111111111:*vams* on: sqs:SendMessage
- `vams-core-example-eusc-de-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 3: arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:*vams* on: logs:FilterLogEvents
- `vams-core-example-eusc-de-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 3: arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:*vams*:* on: logs:FilterLogEvents
- `vams-core-example-eusc-de-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 13: arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:*vams* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-eusc-de-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 13: arn:aws-eusc:states:eusc-de-east-1:111111111111:stateMachine:*vams* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-eusc-de-east-1/ApiBuilder2/pipelineService/ServiceRole` statement 7: arn:aws-eusc:lambda:eusc-de-east-1:111111111111:function:*vams* on: lambda:CreateFunction, lambda:TagResource
- `vams-core-example-eusc-de-east-1/ApiBuilder2/workflowService/ServiceRole` statement 7: arn:aws-eusc:states:eusc-de-east-1:111111111111:stateMachine:*vams* on: states:CreateStateMachine, states:DeleteStateMachineVersion, states:DescribeStateMachine, states:ListStateMachineVersions, states:PublishStateMachineVersion, states:UpdateStateMachine
- `vams-core-example-eusc-de-east-1/SearchBuilder/AOS/OpensearchProvisionedDeploySchema/ServiceRole` statement 0: arn:aws-eusc:es:eusc-de-east-1:111111111111:domain/*/* on: es:*
- `vams-core-example-eusc-de-east-1/SearchBuilder/assetIndexer/ServiceRole` statement 1: arn:aws-eusc:ssm:eusc-de-east-1:111111111111:parameter/*vams* on: ssm:GetParameter

### Statement that passes a role with no name yet (written by the plan made from the mapped report) (2)

- `vams-core-example-eusc-de-east-1/ApiBuilder2/pipelineService/ServiceRole`: 1 statement(s) pass a role that has no name yet; the plan made from the mapped report writes them
- `vams-core-example-eusc-de-east-1/ApiBuilder2/workflowService/ServiceRole`: 1 statement(s) pass a role that has no name yet; the plan made from the mapped report writes them

### SNS resource scoped by rule to the AssetTopic* topics (2)

- `vams-core-example-eusc-de-east-1/ApiBuilder/assetService/ServiceRole`: an sns resource that is a CDK token was scoped to the AssetTopic* topics of this account and Region: check that the role publishes to nothing else
- `vams-core-example-eusc-de-east-1/StorageResourcesBuilder/sqsBucketSync-created-0/ServiceRole`: an sns resource that is a CDK token was scoped to the AssetTopic* topics of this account and Region: check that the role publishes to nothing else

### Every resource of a type in the account and Region (25)

- `vams-core-example-eusc-de-east-1/ApiBuilder/MetadataSchemaDefaultCustomResourceRole` statement 2: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder/addComment/ServiceRole` statement 3: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder/assetExportService/ServiceRole` statement 5: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder/assetService/ServiceRole` statement 8: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder/cognitoUserService/ServiceRole` statement 1: arn:aws-eusc:cognito-idp:eusc-de-east-1:111111111111:userpool/eusc-de-east-1_* on: cognito-idp:AdminCreateUser, cognito-idp:AdminDeleteUser, cognito-idp:AdminGetUser, cognito-idp:AdminResetUserPassword, cognito-idp:AdminSetUserPassword, cognito-idp:AdminUpdateUserAttributes, cognito-idp:ListUsers
- `vams-core-example-eusc-de-east-1/ApiBuilder/cognitoUserService/ServiceRole` statement 4: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder/databaseService/ServiceRole` statement 5: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 4: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder2/complianceAuditService/ServiceRole` statement 5: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 9: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 11: arn:aws-eusc:sagemaker:eusc-de-east-1:111111111111:pipeline/*/execution/* on: sagemaker:DescribePipelineExecution, sagemaker:DescribeTrainingJob
- `vams-core-example-eusc-de-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 11: arn:aws-eusc:sagemaker:eusc-de-east-1:111111111111:training-job/* on: sagemaker:DescribePipelineExecution, sagemaker:DescribeTrainingJob
- `vams-core-example-eusc-de-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 13: arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-eusc-de-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 13: arn:aws-eusc:states:eusc-de-east-1:111111111111:stateMachine:* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-eusc-de-east-1/ApiBuilder2/pipelineService/ServiceRole` statement 6: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder2/workflowService/ServiceRole` statement 4: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/ApiBuilder2/zipDownloadService/ServiceRole` statement 6: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/SearchBuilder/AOS/OpensearchProvisionedDeploySchema/ServiceRole` statement 0: arn:aws-eusc:es:eusc-de-east-1:111111111111:domain/* on: es:*
- `vams-core-example-eusc-de-east-1/SearchBuilder/AOS/OpensearchProvisionedDeploySchema/ServiceRole` statement 1: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/SearchBuilder/VamsAwsCustomResourceRole` statement 0: arn:aws-eusc:es:eusc-de-east-1:111111111111:domain/* on: es:UpdateDomainConfig
- `vams-core-example-eusc-de-east-1/SearchBuilder/VamsAwsCustomResourceRole` statement 3: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Describe*, kms:List*
- `vams-core-example-eusc-de-east-1/SearchBuilder/assetIndexer/ServiceRole` statement 5: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/StorageResourcesBuilder/PopulateS3AssetBucketsTableLambda/ServiceRole` statement 4: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/StorageResourcesBuilder/assetIndexerSnsQueuing/ServiceRole` statement 6: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-eusc-de-east-1/StorageResourcesBuilder/sqsBucketSync-created-0/ServiceRole` statement 6: arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*

### Resource * on actions that support resource-level permissions (3)

- `vams-core-example-eusc-de-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 3: Resource * on: cloudwatch:PutMetricData, logs:CreateLogDelivery, logs:CreateLogGroup, logs:CreateLogStream, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeLogStreams, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutLogEvents, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-eusc-de-east-1/AuthBuilder/Cognito/UserPool/smsRole` statement 0: Resource * on: sns:Publish
- `vams-core-example-eusc-de-east-1/SearchBuilder/VamsAwsCustomResourceRole` statement 2: Resource * on: iam:CreateServiceLinkedRole, logs:DeleteResourcePolicy

## Patterns

Resources that end in a wildcard because the name is generated at deploy time. `finalize` makes a pattern exact only when the pattern carries the logical id of the resource it stands for (before its first wildcard) and `finalize` can read that resource's ARN from the stack; every other pattern, such as `<stack name>-*` and the CloudFormation stack patterns, stays as it is.

- `arn:aws-eusc:cloudformation:eusc-de-east-1:111111111111:stack/vams-core-example-eusc-de-east-1-*/*`
- `arn:aws-eusc:cloudformation:eusc-de-east-1:111111111111:stack/vams-core-example-eusc-de-east-1/*`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/*`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/AssetIndex`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/BucketIdGSI`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/PipelineExecByWorkflowExecGSI`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/UserAssetIndex`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/WorkflowExecutionIdIndex`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/WorkflowExecutionLocksByHolderGSI`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/stream/*`
- `arn:aws-eusc:lambda:eusc-de-east-1:111111111111:function:vams-*`
- `arn:aws-eusc:lambda:eusc-de-east-1:111111111111:function:vams-core-example-eusc-de*`
- `arn:aws-eusc:lambda:eusc-de-east-1:111111111111:function:vams-core-example-eusc-de*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditActions-5ad6d99cbe:*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthChanges-e5849987e3:*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthOther-de819cacde:*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthentication-71b28975e2:*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthorization-0a82e43900:*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditErrors-0992565739:*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownload-4779dbdc2f:*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownloadStreamed-95fb037eaf:*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileUpload-4b0d283dfc:*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSCloudTrailLogs0dd40c4377:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/VAMSCloudWatchVPCLogsd9b1300e6b:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/vamsPipelineWorkflowsb6fad71e24:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:/aws/vendedlogs/vamsPipelineWorkflowsb6fad71e24:*:*`
- `arn:aws-eusc:s3:::vams-core-example-eusc-de*`
- `arn:aws-eusc:s3:::vams-core-example-eusc-de*/*`
- `arn:aws-eusc:s3:::vams-core-example-eusc-de*/vams.assetExports/*`
- `arn:aws-eusc:s3:::vams-core-example-eusc-de*/vams.preparedDownloads/*`
- `arn:aws-eusc:secretsmanager:eusc-de-east-1:111111111111:secret:PagingTokenSecret*`
- `arn:aws-eusc:sns:eusc-de-east-1:111111111111:AssetTopic*`
- `arn:aws-eusc:sns:eusc-de-east-1:111111111111:vams-core-example-eusc-de-east-1-*`
- `arn:aws-eusc:sqs:eusc-de-east-1:111111111111:vams-core-example-eusc-de-east-1-*`
- `arn:aws-eusc:ssm:eusc-de-east-1:111111111111:parameter/vams-example-eusc-de-east-1/resourceNames/*`
- `arn:aws-eusc:ssm:eusc-de-east-1:111111111111:parameter/vams-example-eusc-de-east-1/resourceNamesChunks/*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:LargeObjectCopy-vams-core-example-eusc-de-east-1:*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:LargeObjectCopyParts-vams-core-example-eusc-de-east-1*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:vams-*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:stateMachine:vams-*`

## Placeholders

- `vams-core-example-eusc-de-east-1/AuthBuilder/Cognito/DefaultUnauthenticatedRole` (vams-pcr-ffe03001dcd8): cognito-identity-pool-id under StringEquals cognito-identity.amazonaws.com:aud (reference `CognitoIdentityPool2E2E339F`)

## Other findings

None.

## Sizes

Characters without white space. Inline limit 10240, customer-managed policy limit 6144.

| Role | Characters | Layout |
| --- | ---: | --- |
| `vams-pcr-d5847093d27c` | 4878 | inline |
| `vams-pcr-2873a814e315` | 4013 | inline |
| `vams-pcr-50f4949b61c1` | 3851 | inline |
| `vams-pcr-ddd69faa58f7` | 3768 | inline |
| `vams-pcr-79838fb40c30` | 3411 | inline |
| `vams-pcr-976d2fedb409` | 3215 | inline |
| `vams-pcr-f742c092f2d6` | 3206 | inline |
| `vams-pcr-522bcc704ba7` | 3119 | inline |
| `vams-pcr-af7f13806b6a` | 2923 | inline |
| `vams-pcr-6fdf5098fa1d` | 2921 | inline |
| `vams-pcr-f820269c4fbb` | 2890 | inline |
| `vams-pcr-2c5e1ac60991` | 2846 | inline |
| `vams-pcr-34f0e491ffe2` | 2590 | inline |
| `vams-pcr-04214bd4601e` | 1563 | inline |
| `vams-pcr-0d7ec552a119` | 1511 | inline |
| `vams-pcr-b1a0483cb306` | 1220 | inline |
| `vams-pcr-159e03525c6c` | 837 | inline |
| `vams-pcr-4cb9c6befcc5` | 684 | inline |
| `vams-pcr-5ba4f71b3cb2` | 681 | inline |
| `vams-pcr-6cefa7068597` | 660 | inline |
| `vams-pcr-052529c53479` | 627 | inline |
| `vams-pcr-8014f69803d3` | 374 | inline |
| `vams-pcr-8fea8ad9def7` | 299 | inline |
| `vams-pcr-91f6b78a7e06` | 277 | inline |
| `vams-pcr-ad9442e97cc2` | 256 | inline |

