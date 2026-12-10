# IAM role plan review

- Account: 111111111111, partition: aws-eusc, Region: eusc-de-east-1
- VAMS version: 2.7.0, aws-cdk-lib: 2.278.0, cloud assembly: 55.0.0
- Roles in this plan: 29
- Roles with customer-managed policies (over 10240 characters inline): 0
- Roles without any policy statement: 2
- Placeholders to replace after the first deploy: 1

## Resource * (REVIEW)

Statements whose actions support resource-level permissions but are scoped to `*`.

- `vams-core-example-eusc-de-east-1/ApiBuilder2/LargeObjectCopyPartsStateMachine/Role` statement 1: Resource * on: logs:CreateLogDelivery, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-eusc-de-east-1/ApiBuilder2/LargeObjectCopyStateMachine/Role` statement 3: Resource * on: logs:CreateLogDelivery, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-eusc-de-east-1/ApiBuilder2/VAMSWorkflowIAMRole` statement 3: Resource * on: cloudwatch:PutMetricData, logs:CreateLogDelivery, logs:CreateLogGroup, logs:CreateLogStream, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeLogStreams, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutLogEvents, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-eusc-de-east-1/AuthBuilder/Cognito/UserPool/smsRole` statement 0: Resource * on: sns:Publish

## Patterns

Resources that end in a wildcard because the name is generated at deploy time. `finalize` narrows them.

- `arn:aws-eusc:cloudformation:eusc-de-east-1:111111111111:stack/vams-core-example-eusc-de-east-1-*/*`
- `arn:aws-eusc:cloudformation:eusc-de-east-1:111111111111:stack/vams-core-example-eusc-de-east-1/*`
- `arn:aws-eusc:cognito-idp:eusc-de-east-1:111111111111:userpool/eusc-de-east-1_*`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/*`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/AssetIndex`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/BucketIdGSI`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/PipelineExecByWorkflowExecGSI`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/UserAssetIndex`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/WorkflowExecutionIdIndex`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/index/WorkflowExecutionLocksByHolderGSI`
- `arn:aws-eusc:dynamodb:eusc-de-east-1:111111111111:table/vams-core-example-eusc-de-east-1-*/stream/*`
- `arn:aws-eusc:es:eusc-de-east-1:111111111111:domain/*`
- `arn:aws-eusc:es:eusc-de-east-1:111111111111:domain/*/*`
- `arn:aws-eusc:events:eusc-de-east-1:111111111111:event-bus/*vams*`
- `arn:aws-eusc:kms:eusc-de-east-1:111111111111:key/*`
- `arn:aws-eusc:lambda:eusc-de-east-1:111111111111:function:*vams*`
- `arn:aws-eusc:lambda:eusc-de-east-1:111111111111:function:vams-*`
- `arn:aws-eusc:lambda:eusc-de-east-1:111111111111:function:vams-core-example-eusc-de-east-1-*`
- `arn:aws-eusc:lambda:eusc-de-east-1:111111111111:function:vams-core-example-eusc-de-east-1-*:*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:*vams*`
- `arn:aws-eusc:logs:eusc-de-east-1:111111111111:log-group:*vams*:*`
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
- `arn:aws-eusc:s3:::vams-core-example-eusc-de-east-1-*`
- `arn:aws-eusc:s3:::vams-core-example-eusc-de-east-1-*/*`
- `arn:aws-eusc:s3:::vams-core-example-eusc-de-east-1-*/vams.assetExports/*`
- `arn:aws-eusc:s3:::vams-core-example-eusc-de-east-1-*/vams.preparedDownloads/*`
- `arn:aws-eusc:sagemaker:eusc-de-east-1:111111111111:pipeline/*/execution/*`
- `arn:aws-eusc:sagemaker:eusc-de-east-1:111111111111:training-job/*`
- `arn:aws-eusc:secretsmanager:eusc-de-east-1:111111111111:secret:PagingTokenSecret*`
- `arn:aws-eusc:sns:eusc-de-east-1:111111111111:AssetTopic*`
- `arn:aws-eusc:sns:eusc-de-east-1:111111111111:vams-core-example-eusc-de-east-1-*`
- `arn:aws-eusc:sqs:eusc-de-east-1:111111111111:*vams*`
- `arn:aws-eusc:sqs:eusc-de-east-1:111111111111:vams-core-example-eusc-de-east-1-*`
- `arn:aws-eusc:ssm:eusc-de-east-1:111111111111:parameter/*vams*`
- `arn:aws-eusc:ssm:eusc-de-east-1:111111111111:parameter/vams-example-eusc-de-east-1/resourceNames/*`
- `arn:aws-eusc:ssm:eusc-de-east-1:111111111111:parameter/vams-example-eusc-de-east-1/resourceNamesChunks/*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:*vams*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:LargeObjectCopy-vams-core-example-eusc-de-east-1:*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:LargeObjectCopyParts-vams-core-example-eusc-de-east-1*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:execution:vams-*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:stateMachine:*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:stateMachine:*vams*`
- `arn:aws-eusc:states:eusc-de-east-1:111111111111:stateMachine:vams-*`

## Placeholders

- `vams-core-example-eusc-de-east-1/AuthBuilder/Cognito/DefaultUnauthenticatedRole` (vams-pcr-ffe03001dcd8): cognito-identity-pool-id under StringEquals cognito-identity.amazonaws.com:aud (reference `CognitoIdentityPool2E2E339F`)

## Other findings

- REVIEW `vams-core-example-eusc-de-east-1/ApiBuilder2/pipelineService/ServiceRole`: nameless-role-arn: role ARN without a role name (discovery report)
- REVIEW `vams-core-example-eusc-de-east-1/ApiBuilder2/workflowService/ServiceRole`: nameless-role-arn: role ARN without a role name (discovery report)

## Sizes

Characters without white space. Inline limit 10240, customer-managed policy limit 6144.

| Role | Characters | Layout |
| --- | ---: | --- |
| `vams-pcr-d5847093d27c` | 4878 | inline |
| `vams-pcr-2873a814e315` | 4029 | inline |
| `vams-pcr-50f4949b61c1` | 3891 | inline |
| `vams-pcr-ddd69faa58f7` | 3800 | inline |
| `vams-pcr-79838fb40c30` | 3527 | inline |
| `vams-pcr-522bcc704ba7` | 3287 | inline |
| `vams-pcr-976d2fedb409` | 3255 | inline |
| `vams-pcr-f742c092f2d6` | 3206 | inline |
| `vams-pcr-af7f13806b6a` | 2923 | inline |
| `vams-pcr-6fdf5098fa1d` | 2921 | inline |
| `vams-pcr-f820269c4fbb` | 2890 | inline |
| `vams-pcr-2c5e1ac60991` | 2846 | inline |
| `vams-pcr-34f0e491ffe2` | 2590 | inline |
| `vams-pcr-04214bd4601e` | 1571 | inline |
| `vams-pcr-0d7ec552a119` | 1535 | inline |
| `vams-pcr-b1a0483cb306` | 1236 | inline |
| `vams-pcr-159e03525c6c` | 837 | inline |
| `vams-pcr-4cb9c6befcc5` | 708 | inline |
| `vams-pcr-5ba4f71b3cb2` | 681 | inline |
| `vams-pcr-6cefa7068597` | 660 | inline |
| `vams-pcr-052529c53479` | 643 | inline |
| `vams-pcr-8014f69803d3` | 374 | inline |
| `vams-pcr-8fea8ad9def7` | 299 | inline |
| `vams-pcr-91f6b78a7e06` | 293 | inline |
| `vams-pcr-ad9442e97cc2` | 256 | inline |

