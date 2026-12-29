# IAM role plan review

- Account: 111111111111, partition: aws-us-gov, Region: us-gov-west-1
- Stacks: `vams-core-example-us-gov-west-1` (us-gov-west-1), `vams-waf-example-us-gov-west-1` (us-gov-west-1)
- VAMS version: 2.7.0, aws-cdk-lib: 2.278.0, cloud assembly: 55.0.0
- Roles in this plan: 30
- Roles with customer-managed policies (over 10240 characters inline): 0
- Roles without any policy statement: 2
- Placeholders to replace after the first deploy: 1

## Broad scopes and guesses (REVIEW)

Every finding of severity review, by kind. `--fail-on-wildcard` exits 4 while any is left. After the first deploy `finalize` replaces a type-wide scope by the exact ARN only for a resource of the stacks it can read (KMS key, Cognito user pool, OpenSearch domain or collection, ECR repository, Bedrock guardrail, CloudFront distribution, WAF web ACL, CodeBuild project, Batch job queue, subnet, EFS file system). Until then, and for every other type-wide scope, `validate --approve --accept-type-wide` records that a person read each statement that gives a sensitive action such a scope.


### Resource that starts with a wildcard (matches other deployments in the account and Region) (11)

- `vams-core-example-us-gov-west-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 0: arn:aws-us-gov:events:us-gov-west-1:111111111111:event-bus/*vams* on: events:PutEvents
- `vams-core-example-us-gov-west-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 1: arn:aws-us-gov:lambda:us-gov-west-1:111111111111:function:*vams* on: lambda:InvokeFunction
- `vams-core-example-us-gov-west-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 2: arn:aws-us-gov:sqs:us-gov-west-1:111111111111:*vams* on: sqs:SendMessage
- `vams-core-example-us-gov-west-1/ApiBuilder2/executionDetails/ServiceRole` statement 3: arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:*vams* on: logs:FilterLogEvents
- `vams-core-example-us-gov-west-1/ApiBuilder2/executionDetails/ServiceRole` statement 3: arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:*vams*:* on: logs:FilterLogEvents
- `vams-core-example-us-gov-west-1/ApiBuilder2/executionDetails/ServiceRole` statement 13: arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:*vams* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-us-gov-west-1/ApiBuilder2/executionDetails/ServiceRole` statement 13: arn:aws-us-gov:states:us-gov-west-1:111111111111:stateMachine:*vams* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-us-gov-west-1/ApiBuilder2/pipelineService/ServiceRole` statement 7: arn:aws-us-gov:lambda:us-gov-west-1:111111111111:function:*vams* on: lambda:CreateFunction, lambda:TagResource
- `vams-core-example-us-gov-west-1/ApiBuilder2/workflowService/ServiceRole` statement 7: arn:aws-us-gov:states:us-gov-west-1:111111111111:stateMachine:*vams* on: states:CreateStateMachine, states:DeleteStateMachineVersion, states:DescribeStateMachine, states:ListStateMachineVersions, states:PublishStateMachineVersion, states:UpdateStateMachine
- `vams-core-example-us-gov-west-1/SearchBuilder/AOS/OpensearchProvisionedDeploySchema/ServiceRole` statement 0: arn:aws-us-gov:es:us-gov-west-1:111111111111:domain/*/* on: es:*
- `vams-core-example-us-gov-west-1/SearchBuilder/assetIndexer/ServiceRole` statement 1: arn:aws-us-gov:ssm:us-gov-west-1:111111111111:parameter/*vams* on: ssm:GetParameter

### Statement that passes a role with no name yet (written by the plan made from the mapped report) (2)

- `vams-core-example-us-gov-west-1/ApiBuilder2/pipelineService/ServiceRole`: 1 statement(s) pass a role that has no name yet; the plan made from the mapped report writes them
- `vams-core-example-us-gov-west-1/ApiBuilder2/workflowService/ServiceRole`: 1 statement(s) pass a role that has no name yet; the plan made from the mapped report writes them

### SNS resource scoped by rule to the AssetTopic* topics (2)

- `vams-core-example-us-gov-west-1/ApiBuilder/assetService/ServiceRole`: an sns resource that is a CDK token was scoped to the AssetTopic* topics of this account and Region: check that the role publishes to nothing else
- `vams-core-example-us-gov-west-1/StorageResourcesBuilder/sqsBucketSync-created-0/ServiceRole`: an sns resource that is a CDK token was scoped to the AssetTopic* topics of this account and Region: check that the role publishes to nothing else

### Every resource of a type in the account and Region (26)

- `vams-core-example-us-gov-west-1/ApiBuilder/MetadataSchemaDefaultCustomResourceRole` statement 2: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder/addComment/ServiceRole` statement 3: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder/assetExportService/ServiceRole` statement 5: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder/assetService/ServiceRole` statement 8: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder/cognitoUserService/ServiceRole` statement 1: arn:aws-us-gov:cognito-idp:us-gov-west-1:111111111111:userpool/us-gov-west-1_* on: cognito-idp:AdminCreateUser, cognito-idp:AdminDeleteUser, cognito-idp:AdminGetUser, cognito-idp:AdminResetUserPassword, cognito-idp:AdminSetUserPassword, cognito-idp:AdminUpdateUserAttributes, cognito-idp:ListUsers
- `vams-core-example-us-gov-west-1/ApiBuilder/cognitoUserService/ServiceRole` statement 4: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder/databaseService/ServiceRole` statement 5: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 4: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder2/complianceAuditService/ServiceRole` statement 5: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder2/executionDetails/ServiceRole` statement 9: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder2/executionDetails/ServiceRole` statement 11: arn:aws-us-gov:sagemaker:us-gov-west-1:111111111111:pipeline/*/execution/* on: sagemaker:DescribePipelineExecution, sagemaker:DescribeTrainingJob
- `vams-core-example-us-gov-west-1/ApiBuilder2/executionDetails/ServiceRole` statement 11: arn:aws-us-gov:sagemaker:us-gov-west-1:111111111111:training-job/* on: sagemaker:DescribePipelineExecution, sagemaker:DescribeTrainingJob
- `vams-core-example-us-gov-west-1/ApiBuilder2/executionDetails/ServiceRole` statement 13: arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-us-gov-west-1/ApiBuilder2/executionDetails/ServiceRole` statement 13: arn:aws-us-gov:states:us-gov-west-1:111111111111:stateMachine:* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-us-gov-west-1/ApiBuilder2/pipelineService/ServiceRole` statement 6: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder2/workflowService/ServiceRole` statement 4: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder2/zipDownloadService/ServiceRole` statement 6: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/ApiBuilder3/auditLogService/ServiceRole` statement 5: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/SearchBuilder/AOS/OpensearchProvisionedDeploySchema/ServiceRole` statement 0: arn:aws-us-gov:es:us-gov-west-1:111111111111:domain/* on: es:*
- `vams-core-example-us-gov-west-1/SearchBuilder/AOS/OpensearchProvisionedDeploySchema/ServiceRole` statement 1: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/SearchBuilder/VamsAwsCustomResourceRole` statement 0: arn:aws-us-gov:es:us-gov-west-1:111111111111:domain/* on: es:UpdateDomainConfig
- `vams-core-example-us-gov-west-1/SearchBuilder/VamsAwsCustomResourceRole` statement 3: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Describe*, kms:List*
- `vams-core-example-us-gov-west-1/SearchBuilder/assetIndexer/ServiceRole` statement 5: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/StorageResourcesBuilder/PopulateS3AssetBucketsTableLambda/ServiceRole` statement 4: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/StorageResourcesBuilder/assetIndexerSnsQueuing/ServiceRole` statement 6: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-gov-west-1/StorageResourcesBuilder/sqsBucketSync-created-0/ServiceRole` statement 6: arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*

### Resource * on actions that support resource-level permissions (3)

- `vams-core-example-us-gov-west-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 3: Resource * on: cloudwatch:PutMetricData, logs:CreateLogDelivery, logs:CreateLogGroup, logs:CreateLogStream, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeLogStreams, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutLogEvents, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-us-gov-west-1/AuthBuilder/Cognito/UserPool/smsRole` statement 0: Resource * on: sns:Publish
- `vams-core-example-us-gov-west-1/SearchBuilder/VamsAwsCustomResourceRole` statement 2: Resource * on: iam:CreateServiceLinkedRole, logs:DeleteResourcePolicy

## Patterns

Resources that end in a wildcard because the name is generated at deploy time. `finalize` makes a pattern exact only when the pattern carries the logical id of the resource it stands for (before its first wildcard) and `finalize` can read that resource's ARN from the stack; every other pattern, such as `<stack name>-*` and the CloudFormation stack patterns, stays as it is.

- `arn:aws-us-gov:cloudformation:us-gov-west-1:111111111111:stack/vams-core-example-us-gov-west-1-*/*`
- `arn:aws-us-gov:cloudformation:us-gov-west-1:111111111111:stack/vams-core-example-us-gov-west-1/*`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*/index/*`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*/index/AssetIndex`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*/index/BucketIdGSI`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*/index/OpenQueriesIndex`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*/index/PipelineExecByWorkflowExecGSI`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*/index/UserAssetIndex`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*/index/WorkflowExecutionIdIndex`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*/index/WorkflowExecutionLocksByHolderGSI`
- `arn:aws-us-gov:dynamodb:us-gov-west-1:111111111111:table/vams-core-example-us-gov-west-1-*/stream/*`
- `arn:aws-us-gov:lambda:us-gov-west-1:111111111111:function:vams-*`
- `arn:aws-us-gov:lambda:us-gov-west-1:111111111111:function:vams-core-example-us-gov-*`
- `arn:aws-us-gov:lambda:us-gov-west-1:111111111111:function:vams-core-example-us-gov-*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditActions-bb1afd15db:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditActions-bb1afd15db:*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthChanges-fc74ac1579:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthChanges-fc74ac1579:*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthOther-b76bb4f6ff:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthOther-b76bb4f6ff:*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthentication-c3459edd1a:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthentication-c3459edd1a:*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthorization-51af5b9d6d:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthorization-51af5b9d6d:*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditErrors-e62d580f27:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditErrors-e62d580f27:*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownload-33594fa5cc:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownload-33594fa5cc:*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownloadStreamed-56207e1a90:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownloadStreamed-56207e1a90:*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileUpload-b35d917b1c:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileUpload-b35d917b1c:*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSCloudTrailLogs99f7615308:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/VAMSCloudWatchVPCLogsb4e4f1d37e:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/vamsPipelineWorkflows118768b7b6:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:/aws/vendedlogs/vamsPipelineWorkflows118768b7b6:*:*`
- `arn:aws-us-gov:s3:::vams-core-example-us-gov-*`
- `arn:aws-us-gov:s3:::vams-core-example-us-gov-*/*`
- `arn:aws-us-gov:s3:::vams-core-example-us-gov-*/vams.assetExports/*`
- `arn:aws-us-gov:s3:::vams-core-example-us-gov-*/vams.preparedDownloads/*`
- `arn:aws-us-gov:secretsmanager:us-gov-west-1:111111111111:secret:PagingTokenSecret*`
- `arn:aws-us-gov:sns:us-gov-west-1:111111111111:AssetTopic*`
- `arn:aws-us-gov:sns:us-gov-west-1:111111111111:vams-core-example-us-gov-west-1-*`
- `arn:aws-us-gov:sqs:us-gov-west-1:111111111111:vams-core-example-us-gov-west-1-*`
- `arn:aws-us-gov:ssm:us-gov-west-1:111111111111:parameter/vams-example-us-gov-west-1/resourceNames/*`
- `arn:aws-us-gov:ssm:us-gov-west-1:111111111111:parameter/vams-example-us-gov-west-1/resourceNamesChunks/*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:LargeObjectCopy-vams-core-example-us-gov-west-1:*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:LargeObjectCopyParts-vams-core-example-us-gov-west-1*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:vams-*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:stateMachine:vams-*`

## Placeholders

- `vams-core-example-us-gov-west-1/AuthBuilder/Cognito/DefaultUnauthenticatedRole` (vams-pcr-a0098c6f996b): cognito-identity-pool-id under StringEquals cognito-identity-us-gov.amazonaws.com:aud (reference `CognitoIdentityPool2E2E339F`)

## Other findings

None.

## Sizes

Characters without white space. Inline limit 10240, customer-managed policy limit 6144.

| Role | Characters | Layout |
| --- | ---: | --- |
| `vams-pcr-4b7a3ec9f40c` | 4900 | inline |
| `vams-pcr-5fbfcb04bc4c` | 4027 | inline |
| `vams-pcr-0ec9faede072` | 3991 | inline |
| `vams-pcr-f662edb5457c` | 3871 | inline |
| `vams-pcr-15f708b0971f` | 3786 | inline |
| `vams-pcr-0e9f127f88aa` | 3429 | inline |
| `vams-pcr-186fe7dd2567` | 3234 | inline |
| `vams-pcr-476fa9f8c31e` | 3217 | inline |
| `vams-pcr-ed710f34863a` | 3132 | inline |
| `vams-pcr-70d61d0babf7` | 2934 | inline |
| `vams-pcr-0c873fa2b177` | 2931 | inline |
| `vams-pcr-9049f6776333` | 2901 | inline |
| `vams-pcr-a4e47def4a8a` | 2856 | inline |
| `vams-pcr-1e6cd35daf1c` | 2600 | inline |
| `vams-pcr-ab90848dd774` | 1566 | inline |
| `vams-pcr-6e9a854d5b0c` | 1522 | inline |
| `vams-pcr-9cb84689c304` | 1223 | inline |
| `vams-pcr-44b8fdab0271` | 840 | inline |
| `vams-pcr-984f85264727` | 687 | inline |
| `vams-pcr-b32b8da8f851` | 682 | inline |
| `vams-pcr-55ea62654c36` | 662 | inline |
| `vams-pcr-e0f34029d1d0` | 629 | inline |
| `vams-pcr-3f2cbc51c226` | 374 | inline |
| `vams-pcr-7d3d185e1b0b` | 299 | inline |
| `vams-pcr-7f3a3450434a` | 279 | inline |

