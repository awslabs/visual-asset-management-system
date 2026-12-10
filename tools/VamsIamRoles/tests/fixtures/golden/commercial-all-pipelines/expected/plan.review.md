# IAM role plan review

- Account: 111111111111, partition: aws, Region: us-east-1
- VAMS version: 2.7.0, aws-cdk-lib: 2.278.0, cloud assembly: 55.0.0
- Roles in this plan: 14
- Roles with customer-managed policies (over 10240 characters inline): 0
- Roles without any policy statement: 1
- Placeholders to replace after the first deploy: 0

## Resource * (REVIEW)

Statements whose actions support resource-level permissions but are scoped to `*`.

- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/CogConvertCodeBuild/CodeBuild-CogConvert/Role` statement 0: Resource * on: ecr:GetAuthorizationToken
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/CogConvertContainerExecutionRole` statement 0: Resource * on: ecr:GetAuthorizationToken
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/pipelineEnd/ServiceRole` statement 0: Resource * on: batch:ListJobs
- `vams-core-example-us-east-1/PipelineBuilder/PcPotreeViewerBuilderNestedStack/PcPotreeViewerPipeline/PcPotreeViewerProcessing-StateMachine/Role` statement 4: Resource * on: batch:DescribeJobs, logs:CreateLogDelivery, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxCodeBuild/CodeBuild-splat-toolbox/Role` statement 2: Resource * on: ec2:CreateNetworkInterface, ec2:DeleteNetworkInterface, ec2:DescribeDhcpOptions, ec2:DescribeNetworkInterfaces, ec2:DescribeSecurityGroups, ec2:DescribeSubnets, ec2:DescribeVpcs, ecr:GetAuthorizationToken
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxPipeline/SplatToolboxProcessing-StateMachine/Role` statement 3: Resource * on: batch:DescribeJobs, batch:TerminateJob, logs:CreateLogDelivery, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-us-east-1/PipelineBuilder/VideoSopBomBuilderNestedStack/VideoSopBomPipeline/VideoSopBomContainerJobRole` statement 0: Resource * on: transcribe:StartTranscriptionJob

## Patterns

Resources that end in a wildcard because the name is generated at deploy time. `finalize` narrows them.

- `arn:aws:batch:us-east-1:111111111111:job-definition/*`
- `arn:aws:batch:us-east-1:111111111111:job-queue/*`
- `arn:aws:batch:us-east-1:111111111111:job/*`
- `arn:aws:bedrock:*::foundation-model/anthropic.claude-sonnet-5-5`
- `arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1-*/*`
- `arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1/*`
- `arn:aws:codebuild:us-east-1:111111111111:project/*`
- `arn:aws:codebuild:us-east-1:111111111111:report-group/arn:aws:codebuild:us-east-1:111111111111:project/*-*`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/*`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/BucketIdGSI`
- `arn:aws:ec2:us-east-1:111111111111:network-interface/*`
- `arn:aws:ecr:us-east-1:111111111111:repository/*`
- `arn:aws:kms:us-east-1:111111111111:key/*`
- `arn:aws:lambda:us-east-1:111111111111:function:vams-core-example-us-east-1-*`
- `arn:aws:lambda:us-east-1:111111111111:function:vams-core-example-us-east-1-*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/codebuild/arn:aws:codebuild:us-east-1:111111111111:project/*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/codebuild/arn:aws:codebuild:us-east-1:111111111111:project/*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/Pipelines/CogConvert6045de516e:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSCloudWatchVPCLogsbec8e4d07e:*`
- `arn:aws:s3:::cdk-hnb659fds-assets-111111111111-us-east-1/*`
- `arn:aws:s3:::vams-core-example-us-east-1-*`
- `arn:aws:s3:::vams-core-example-us-east-1-*/*`
- `arn:aws:s3:::vams-core-example-us-east-1-*/pipelines/*`
- `arn:aws:ssm:us-east-1:111111111111:parameter/vams-example-us-east-1/resourceNames/*`
- `arn:aws:ssm:us-east-1:111111111111:parameter/vams-example-us-east-1/resourceNamesChunks/*`
- `arn:aws:states:us-east-1:111111111111:*`
- `arn:aws:transcribe:us-east-1:111111111111:transcription-job/vams-video-sop-bom-*`

## Placeholders

None.

## Other findings

- REVIEW `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole`: token-by-position: batch job-definition name is a CDK token: scoped to every job-definition of the account and Region
- REVIEW `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole`: token-by-position: batch job-queue name is a CDK token: scoped to every job-queue of the account and Region

## Sizes

Characters without white space. Inline limit 10240, customer-managed policy limit 6144.

| Role | Characters | Layout |
| --- | ---: | --- |
| `vams-pcr-a3f78c537713` | 1823 | inline |
| `vams-pcr-f0ab98e72f36` | 1712 | inline |
| `vams-pcr-a510b782a7d7` | 1647 | inline |
| `vams-pcr-aa3796fc4ee3` | 1522 | inline |
| `vams-pcr-4bfaa24f5031` | 1476 | inline |
| `vams-pcr-b6d0e195de9c` | 1436 | inline |
| `vams-pcr-9eba7ceb4f7e` | 1425 | inline |
| `vams-pcr-bc06ebd35cd7` | 1338 | inline |
| `vams-pcr-b5e12d219299` | 656 | inline |
| `vams-pcr-7c6f9baabcbf` | 464 | inline |
| `vams-pcr-9b534c09002c` | 414 | inline |
| `vams-pcr-f0d0fc299401` | 299 | inline |
| `vams-pcr-5944544c7e5d` | 246 | inline |
| `vams-pcr-f1b20fed935f` | 0 | none |

