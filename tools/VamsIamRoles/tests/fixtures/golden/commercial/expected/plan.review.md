# IAM role plan review

- Account: 111111111111, partition: aws, Region: us-east-1
- VAMS version: 2.7.0, aws-cdk-lib: 2.278.0, cloud assembly: 55.0.0
- Roles in this plan: 31
- Roles with customer-managed policies (over 10240 characters inline): 0
- Roles without any policy statement: 3
- Placeholders to replace after the first deploy: 1

## Broad scopes and guesses (REVIEW)

Every finding of severity review, by kind. `--fail-on-wildcard` exits 4 while any is left. After the first deploy `finalize` replaces a type-wide scope by the exact ARN only for a resource of the stacks it can read (KMS key, Cognito user pool, OpenSearch domain or collection, ECR repository, Bedrock guardrail, CloudFront distribution, WAF web ACL, CodeBuild project, Batch job queue, subnet). Until then, and for every other type-wide scope, `validate --approve --accept-type-wide` records that a person read each statement that gives a sensitive action such a scope.


### Resource that starts with a wildcard (matches other deployments in the account and Region) (11)

- `vams-core-example-us-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 0: arn:aws:events:us-east-1:111111111111:event-bus/*vams* on: events:PutEvents
- `vams-core-example-us-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 1: arn:aws:lambda:us-east-1:111111111111:function:*vams* on: lambda:InvokeFunction
- `vams-core-example-us-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 2: arn:aws:sqs:us-east-1:111111111111:*vams* on: sqs:SendMessage
- `vams-core-example-us-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 3: arn:aws:logs:us-east-1:111111111111:log-group:*vams* on: logs:FilterLogEvents
- `vams-core-example-us-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 3: arn:aws:logs:us-east-1:111111111111:log-group:*vams*:* on: logs:FilterLogEvents
- `vams-core-example-us-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 11: arn:aws:states:us-east-1:111111111111:execution:*vams* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-us-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 11: arn:aws:states:us-east-1:111111111111:stateMachine:*vams* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-us-east-1/ApiBuilder2/pipelineService/ServiceRole` statement 5: arn:aws:lambda:us-east-1:111111111111:function:*vams* on: lambda:CreateFunction, lambda:TagResource
- `vams-core-example-us-east-1/ApiBuilder2/workflowService/ServiceRole` statement 5: arn:aws:states:us-east-1:111111111111:stateMachine:*vams* on: states:CreateStateMachine, states:DeleteStateMachineVersion, states:DescribeStateMachine, states:ListStateMachineVersions, states:PublishStateMachineVersion, states:UpdateStateMachine
- `vams-core-example-us-east-1/PipelineBuilder/SystemGenAiMetadataNestedStack/SystemGenAiAssetSummary/SystemGenAiAssetSummarySummarizeAsset/ServiceRole` statement 1: arn:aws:bedrock:*::foundation-model/anthropic.claude-haiku-4-5-20251001-v1:0 on: bedrock:InvokeModel
- `vams-core-example-us-east-1/SearchBuilder/assetIndexer/ServiceRole` statement 2: arn:aws:ssm:us-east-1:111111111111:parameter/*vams* on: ssm:GetParameter

### Statement that passes a role with no name yet (written by the plan made from the mapped report) (2)

- `vams-core-example-us-east-1/ApiBuilder2/pipelineService/ServiceRole`: 1 statement(s) pass a role that has no name yet; the plan made from the mapped report writes them
- `vams-core-example-us-east-1/ApiBuilder2/workflowService/ServiceRole`: 1 statement(s) pass a role that has no name yet; the plan made from the mapped report writes them

### Value the report prints as an object (1)

- `vams-core-example-us-east-1/StorageResourcesBuilder/PopulateS3AssetBucketsTableLambda/ServiceRole`: a nested stack id that the report prints as an object was scoped to the stacks of this deployment

### SNS resource scoped by rule to the AssetTopic* topics (2)

- `vams-core-example-us-east-1/ApiBuilder/assetService/ServiceRole`: an sns resource that is a CDK token was scoped to the AssetTopic* topics of this account and Region: check that the role publishes to nothing else
- `vams-core-example-us-east-1/StorageResourcesBuilder/sqsBucketSync-created-0/ServiceRole`: an sns resource that is a CDK token was scoped to the AssetTopic* topics of this account and Region: check that the role publishes to nothing else

### Every resource of a type in the account and Region (11)

- `vams-core-example-us-east-1/ApiBuilder/cognitoUserService/ServiceRole` statement 1: arn:aws:cognito-idp:us-east-1:111111111111:userpool/us-east-1_* on: cognito-idp:AdminCreateUser, cognito-idp:AdminDeleteUser, cognito-idp:AdminGetUser, cognito-idp:AdminResetUserPassword, cognito-idp:AdminSetUserPassword, cognito-idp:AdminUpdateUserAttributes, cognito-idp:ListUsers
- `vams-core-example-us-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 9: arn:aws:sagemaker:us-east-1:111111111111:pipeline/*/execution/* on: sagemaker:DescribePipelineExecution, sagemaker:DescribeTrainingJob
- `vams-core-example-us-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 9: arn:aws:sagemaker:us-east-1:111111111111:training-job/* on: sagemaker:DescribePipelineExecution, sagemaker:DescribeTrainingJob
- `vams-core-example-us-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 11: arn:aws:states:us-east-1:111111111111:execution:* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-us-east-1/ApiBuilder2/executionDetails/ServiceRole` statement 11: arn:aws:states:us-east-1:111111111111:stateMachine:* on: states:DescribeExecution, states:DescribeStateMachine, states:GetExecutionHistory
- `vams-core-example-us-east-1/PipelineBuilder/SystemGenAiMetadataNestedStack/SystemGenAiAssetSummary/SystemGenAiAssetSummarySummarizeAsset/ServiceRole` statement 0: arn:aws:bedrock:us-east-1:111111111111:guardrail/* on: bedrock:ApplyGuardrail
- `vams-core-example-us-east-1/SearchBuilder/AOSS/OpensearchServerlessDeploySchema/ServiceRole` statement 0: arn:aws:aoss:us-east-1:111111111111:collection/* on: aoss:*
- `vams-core-example-us-east-1/SearchBuilder/assetIndexer/ServiceRole` statement 0: arn:aws:aoss:us-east-1:111111111111:collection/* on: aoss:*
- `vams-core-example-us-east-1/StaticWeb/Custom::CDKBucketDeployment8693BB64968944B69AAFB0CC9EB8756C5308MiB4096MiB/ServiceRole` statement 2: arn:aws:s3:::cdk-hnb659fds-assets-111111111111-us-east-1/* on: s3:GetBucket*, s3:GetObject*, s3:List*
- `vams-core-example-us-east-1/StaticWeb/apiOriginVerifyRotation/ServiceRole` statement 3: arn:aws:cloudfront::111111111111:distribution/* on: cloudfront:GetDistribution, cloudfront:GetDistributionConfig, cloudfront:UpdateDistribution
- `vams-core-example-us-east-1/StaticWeb/apiOriginVerifyRotation/ServiceRole` statement 8: arn:aws:wafv2:us-east-1:111111111111:*/webacl/* on: wafv2:GetWebACL, wafv2:UpdateWebACL

### Resource * on actions that support resource-level permissions (3)

- `vams-core-example-us-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 3: Resource * on: cloudwatch:PutMetricData, logs:CreateLogDelivery, logs:CreateLogGroup, logs:CreateLogStream, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeLogStreams, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutLogEvents, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-us-east-1/AuthBuilder/Cognito/UserPool/smsRole` statement 0: Resource * on: sns:Publish
- `vams-core-example-us-east-1/StaticWeb/Custom::CDKBucketDeployment8693BB64968944B69AAFB0CC9EB8756C5308MiB4096MiB/ServiceRole` statement 0: Resource * on: cloudfront:CreateInvalidation, cloudfront:GetInvalidation

## Patterns

Resources that end in a wildcard because the name is generated at deploy time. `finalize` narrows them.

- `arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1-*/*`
- `arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1/*`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/*`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/AssetIndex`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/BucketIdGSI`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/OpenQueriesIndex`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/PipelineExecByWorkflowExecGSI`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/UserAssetIndex`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/WorkflowExecutionIdIndex`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/WorkflowExecutionLocksByHolderGSI`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/stream/*`
- `arn:aws:lambda:us-east-1:111111111111:function:vams-*`
- `arn:aws:lambda:us-east-1:111111111111:function:vams-core-example-us-east*`
- `arn:aws:lambda:us-east-1:111111111111:function:vams-core-example-us-east*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditActions-13b98d4960:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditActions-13b98d4960:*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthChanges-727da50712:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthChanges-727da50712:*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthOther-a25258914e:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthOther-a25258914e:*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthentication-64e63c19d5:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthentication-64e63c19d5:*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthorization-552af739e9:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditAuthorization-552af739e9:*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditErrors-f7946e7b77:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditErrors-f7946e7b77:*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownload-33ac46e039:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownload-33ac46e039:*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownloadStreamed-fd55ad3dba:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileDownloadStreamed-fd55ad3dba:*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileUpload-1739289239:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSAuditFileUpload-1739289239:*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSCloudTrailLogs767d657f8c:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/vamsPipelineWorkflows9c5478359d:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/vamsPipelineWorkflows9c5478359d:*:*`
- `arn:aws:s3:::vams-core-example-us-east*`
- `arn:aws:s3:::vams-core-example-us-east*/*`
- `arn:aws:s3:::vams-core-example-us-east*/pipelines/*`
- `arn:aws:s3:::vams-core-example-us-east*/vams.assetExports/*`
- `arn:aws:s3:::vams-core-example-us-east*/vams.preparedDownloads/*`
- `arn:aws:secretsmanager:us-east-1:111111111111:secret:ApiOriginVerifySecret*`
- `arn:aws:secretsmanager:us-east-1:111111111111:secret:PagingTokenSecret*`
- `arn:aws:sns:us-east-1:111111111111:AssetTopic*`
- `arn:aws:sns:us-east-1:111111111111:vams-core-example-us-east-1-*`
- `arn:aws:sqs:us-east-1:111111111111:vams-core-example-us-east-1-*`
- `arn:aws:ssm:us-east-1:111111111111:parameter/vams-example-us-east-1/resourceNames/*`
- `arn:aws:ssm:us-east-1:111111111111:parameter/vams-example-us-east-1/resourceNamesChunks/*`
- `arn:aws:states:us-east-1:111111111111:execution:LargeObjectCopy-vams-core-example-us-east-1:*`
- `arn:aws:states:us-east-1:111111111111:execution:LargeObjectCopyParts-vams-core-example-us-east-1*`
- `arn:aws:states:us-east-1:111111111111:execution:vams-*`
- `arn:aws:states:us-east-1:111111111111:stateMachine:vams-*`
- `arn:aws:wafv2:us-east-1:111111111111:regional/managedruleset/*/*`

## Placeholders

- `vams-core-example-us-east-1/AuthBuilder/Cognito/DefaultUnauthenticatedRole` (vams-pcr-55ba57f4f8a9): cognito-identity-pool-id under StringEquals cognito-identity.amazonaws.com:aud (reference `CognitoIdentityPool2E2E339F`)

## Other findings

None.

## Sizes

Characters without white space. Inline limit 10240, customer-managed policy limit 6144.

| Role | Characters | Layout |
| --- | ---: | --- |
| `vams-pcr-71d78d60ba61` | 3996 | inline |
| `vams-pcr-1226ae752fb9` | 3256 | inline |
| `vams-pcr-eb30bb14cc0b` | 3195 | inline |
| `vams-pcr-9e865fcee1cb` | 3109 | inline |
| `vams-pcr-32dc7bb11894` | 3031 | inline |
| `vams-pcr-59f62b44707c` | 2704 | inline |
| `vams-pcr-535573bdabab` | 2623 | inline |
| `vams-pcr-ec91ec690ee1` | 2560 | inline |
| `vams-pcr-0551457535d9` | 2553 | inline |
| `vams-pcr-6732c2d556f3` | 2513 | inline |
| `vams-pcr-a87f60f5ab8e` | 2432 | inline |
| `vams-pcr-507a6db6f3b5` | 2241 | inline |
| `vams-pcr-1b2ac3bd1917` | 2234 | inline |
| `vams-pcr-1c5d7c65318f` | 2174 | inline |
| `vams-pcr-be5ab5c96972` | 1933 | inline |
| `vams-pcr-a63a7fb5b2c4` | 1236 | inline |
| `vams-pcr-4b9c09a31c0d` | 1210 | inline |
| `vams-pcr-0bff31595684` | 1160 | inline |
| `vams-pcr-4bfaa24f5031` | 1042 | inline |
| `vams-pcr-d4a5b6ddea2b` | 778 | inline |
| `vams-pcr-7e76c5bba160` | 667 | inline |
| `vams-pcr-b81ded098e34` | 607 | inline |
| `vams-pcr-37331249e40b` | 500 | inline |
| `vams-pcr-8b2a63a8478a` | 393 | inline |
| `vams-pcr-ccaedc168563` | 257 | inline |

