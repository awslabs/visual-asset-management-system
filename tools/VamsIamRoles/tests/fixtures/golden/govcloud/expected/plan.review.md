# IAM role plan review

- Account: 111111111111, partition: aws-us-gov, Region: us-gov-west-1
- VAMS version: 2.7.0, aws-cdk-lib: 2.278.0, cloud assembly: 55.0.0
- Roles in this plan: 30
- Roles with customer-managed policies (over 10240 characters inline): 0
- Roles without any policy statement: 2
- Placeholders to replace after the first deploy: 1

## Resource * (REVIEW)

Statements whose actions support resource-level permissions but are scoped to `*`.

- `vams-core-example-us-gov-west-1/ApiBuilder2/LargeObjectCopyPartsStateMachine/Role` statement 1: Resource * on: logs:CreateLogDelivery, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-us-gov-west-1/ApiBuilder2/LargeObjectCopyStateMachine/Role` statement 3: Resource * on: logs:CreateLogDelivery, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-us-gov-west-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 3: Resource * on: cloudwatch:PutMetricData, logs:CreateLogDelivery, logs:CreateLogGroup, logs:CreateLogStream, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeLogStreams, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutLogEvents, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-us-gov-west-1/AuthBuilder/Cognito/UserPool/smsRole` statement 0: Resource * on: sns:Publish

## Patterns

Resources that end in a wildcard because the name is generated at deploy time. `finalize` narrows them.

- `arn:aws-us-gov:cloudformation:us-gov-west-1:111111111111:stack/vams-core-example-us-gov-west-1-*/*`
- `arn:aws-us-gov:cloudformation:us-gov-west-1:111111111111:stack/vams-core-example-us-gov-west-1/*`
- `arn:aws-us-gov:cognito-idp:us-gov-west-1:111111111111:userpool/us-gov-west-1_*`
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
- `arn:aws-us-gov:es:us-gov-west-1:111111111111:domain/*`
- `arn:aws-us-gov:es:us-gov-west-1:111111111111:domain/*/*`
- `arn:aws-us-gov:events:us-gov-west-1:111111111111:event-bus/*vams*`
- `arn:aws-us-gov:kms:us-gov-west-1:111111111111:key/*`
- `arn:aws-us-gov:lambda:us-gov-west-1:111111111111:function:*vams*`
- `arn:aws-us-gov:lambda:us-gov-west-1:111111111111:function:vams-*`
- `arn:aws-us-gov:lambda:us-gov-west-1:111111111111:function:vams-core-example-us-gov-west-1-*`
- `arn:aws-us-gov:lambda:us-gov-west-1:111111111111:function:vams-core-example-us-gov-west-1-*:*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:*vams*`
- `arn:aws-us-gov:logs:us-gov-west-1:111111111111:log-group:*vams*:*`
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
- `arn:aws-us-gov:s3:::vams-core-example-us-gov-west-1-*`
- `arn:aws-us-gov:s3:::vams-core-example-us-gov-west-1-*/*`
- `arn:aws-us-gov:s3:::vams-core-example-us-gov-west-1-*/vams.assetExports/*`
- `arn:aws-us-gov:s3:::vams-core-example-us-gov-west-1-*/vams.preparedDownloads/*`
- `arn:aws-us-gov:sagemaker:us-gov-west-1:111111111111:pipeline/*/execution/*`
- `arn:aws-us-gov:sagemaker:us-gov-west-1:111111111111:training-job/*`
- `arn:aws-us-gov:secretsmanager:us-gov-west-1:111111111111:secret:PagingTokenSecret*`
- `arn:aws-us-gov:sns:us-gov-west-1:111111111111:AssetTopic*`
- `arn:aws-us-gov:sns:us-gov-west-1:111111111111:vams-core-example-us-gov-west-1-*`
- `arn:aws-us-gov:sqs:us-gov-west-1:111111111111:*vams*`
- `arn:aws-us-gov:sqs:us-gov-west-1:111111111111:vams-core-example-us-gov-west-1-*`
- `arn:aws-us-gov:ssm:us-gov-west-1:111111111111:parameter/*vams*`
- `arn:aws-us-gov:ssm:us-gov-west-1:111111111111:parameter/vams-example-us-gov-west-1/resourceNames/*`
- `arn:aws-us-gov:ssm:us-gov-west-1:111111111111:parameter/vams-example-us-gov-west-1/resourceNamesChunks/*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:*vams*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:LargeObjectCopy-vams-core-example-us-gov-west-1:*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:LargeObjectCopyParts-vams-core-example-us-gov-west-1*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:execution:vams-*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:stateMachine:*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:stateMachine:*vams*`
- `arn:aws-us-gov:states:us-gov-west-1:111111111111:stateMachine:vams-*`

## Placeholders

- `vams-core-example-us-gov-west-1/AuthBuilder/Cognito/DefaultUnauthenticatedRole` (vams-pcr-a0098c6f996b): cognito-identity-pool-id under StringEquals cognito-identity-us-gov.amazonaws.com:aud (reference `CognitoIdentityPool2E2E339F`)

## Other findings

- REVIEW `vams-core-example-us-gov-west-1/ApiBuilder2/pipelineService/ServiceRole`: nameless-role-arn: role ARN without a role name (discovery report)
- REVIEW `vams-core-example-us-gov-west-1/ApiBuilder2/workflowService/ServiceRole`: nameless-role-arn: role ARN without a role name (discovery report)

## Sizes

Characters without white space. Inline limit 10240, customer-managed policy limit 6144.

| Role | Characters | Layout |
| --- | ---: | --- |
| `vams-pcr-4b7a3ec9f40c` | 4900 | inline |
| `vams-pcr-5fbfcb04bc4c` | 4041 | inline |
| `vams-pcr-0ec9faede072` | 3991 | inline |
| `vams-pcr-f662edb5457c` | 3906 | inline |
| `vams-pcr-15f708b0971f` | 3814 | inline |
| `vams-pcr-0e9f127f88aa` | 3544 | inline |
| `vams-pcr-ed710f34863a` | 3302 | inline |
| `vams-pcr-186fe7dd2567` | 3269 | inline |
| `vams-pcr-476fa9f8c31e` | 3217 | inline |
| `vams-pcr-70d61d0babf7` | 2934 | inline |
| `vams-pcr-0c873fa2b177` | 2931 | inline |
| `vams-pcr-9049f6776333` | 2901 | inline |
| `vams-pcr-a4e47def4a8a` | 2856 | inline |
| `vams-pcr-1e6cd35daf1c` | 2600 | inline |
| `vams-pcr-ab90848dd774` | 1573 | inline |
| `vams-pcr-6e9a854d5b0c` | 1543 | inline |
| `vams-pcr-9cb84689c304` | 1237 | inline |
| `vams-pcr-44b8fdab0271` | 840 | inline |
| `vams-pcr-984f85264727` | 708 | inline |
| `vams-pcr-b32b8da8f851` | 682 | inline |
| `vams-pcr-55ea62654c36` | 662 | inline |
| `vams-pcr-e0f34029d1d0` | 643 | inline |
| `vams-pcr-3f2cbc51c226` | 374 | inline |
| `vams-pcr-7d3d185e1b0b` | 299 | inline |
| `vams-pcr-7f3a3450434a` | 293 | inline |

