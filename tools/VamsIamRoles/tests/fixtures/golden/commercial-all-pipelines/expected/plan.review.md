# IAM role plan review

- Account: 111111111111, partition: aws, Region: us-east-1
- Stacks: `vams-core-example-us-east-1` (us-east-1), `vams-origin-verify-example-us-east-1` (us-east-1), `vams-waf-example-us-east-1` (us-east-1), `vams-waf-regional-example-us-east-1` (us-east-1)
- VAMS version: 2.7.0, aws-cdk-lib: 2.278.0, cloud assembly: 55.0.0
- Roles in this plan: 14
- Roles with customer-managed policies (over 10240 characters inline): 0
- Roles without any policy statement: 1
- Placeholders to replace after the first deploy: 0

## Broad scopes and guesses (REVIEW)

Every finding of severity review, by kind. `--fail-on-wildcard` exits 4 while any is left. After the first deploy `finalize` replaces a type-wide scope by the exact ARN only for a resource of the stacks it can read (KMS key, Cognito user pool, OpenSearch domain or collection, ECR repository, Bedrock guardrail, CloudFront distribution, WAF web ACL, CodeBuild project, Batch job queue, subnet). Until then, and for every other type-wide scope, `validate --approve --accept-type-wide` records that a person read each statement that gives a sensitive action such a scope.


### Resource that starts with a wildcard (matches other deployments in the account and Region) (1)

- `vams-core-example-us-east-1/PipelineBuilder/VideoSopBomBuilderNestedStack/VideoSopBomPipeline/VideoSopBomContainerJobRole` statement 1: arn:aws:bedrock:*::foundation-model/anthropic.claude-sonnet-5-5 on: bedrock:InvokeModel, bedrock:InvokeModelWithResponseStream

### CDK token replaced by a wildcard name (Batch queue or definition) (2)

- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole`: batch job-definition name is a CDK token: scoped to every job-definition of the account and Region
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole`: batch job-queue name is a CDK token: scoped to every job-queue of the account and Region

### Every resource of a type in the account and Region (31)

- `vams-core-example-us-east-1/ApiBuilder/MetadataSchemaDefaultCustomResourceRole` statement 2: arn:aws:kms:us-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/CogConvertCodeBuild/BuildTrigger-CogConvert/ServiceRole` statement 0: arn:aws:codebuild:us-east-1:111111111111:project/* on: codebuild:StartBuild
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/CogConvertCodeBuild/CodeBuild-CogConvert/Role` statement 2: arn:aws:ecr:us-east-1:111111111111:repository/* on: ecr:BatchCheckLayerAvailability, ecr:BatchGetImage, ecr:CompleteLayerUpload, ecr:GetDownloadUrlForLayer, ecr:InitiateLayerUpload, ecr:PutImage, ecr:UploadLayerPart
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/CogConvertCodeBuild/CodeBuild-CogConvert/Role` statement 4: arn:aws:s3:::cdk-hnb659fds-assets-111111111111-us-east-1/* on: s3:GetBucket*, s3:GetObject*, s3:List*
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/CogConvertContainerExecutionRole` statement 1: arn:aws:ecr:us-east-1:111111111111:repository/* on: ecr:BatchCheckLayerAvailability, ecr:BatchGetImage, ecr:GetDownloadUrlForLayer
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole` statement 0: arn:aws:batch:us-east-1:111111111111:job-definition/* on: batch:TagResource
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole` statement 0: arn:aws:batch:us-east-1:111111111111:job-queue/* on: batch:TagResource
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole` statement 0: arn:aws:batch:us-east-1:111111111111:job/* on: batch:TagResource
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole` statement 3: arn:aws:batch:us-east-1:111111111111:job-definition/* on: batch:DescribeJobs, batch:SubmitJob
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole` statement 3: arn:aws:batch:us-east-1:111111111111:job-queue/* on: batch:DescribeJobs, batch:SubmitJob
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/executeBatchJob/ServiceRole` statement 5: arn:aws:kms:us-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/pipelineEnd/ServiceRole` statement 1: arn:aws:batch:us-east-1:111111111111:job/* on: batch:TerminateJob
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/pipelineEnd/ServiceRole` statement 4: arn:aws:kms:us-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/pipelineEnd/ServiceRole` statement 7: arn:aws:states:us-east-1:111111111111:* on: states:SendTaskFailure, states:SendTaskSuccess
- `vams-core-example-us-east-1/PipelineBuilder/PcPotreeViewerBuilderNestedStack/PcPotreeViewerPipeline/PcPotreeViewerProcessing-StateMachine/Role` statement 0: arn:aws:batch:us-east-1:111111111111:job-definition/* on: batch:SubmitJob
- `vams-core-example-us-east-1/PipelineBuilder/PcPotreeViewerBuilderNestedStack/PcPotreeViewerPipeline/PcPotreeViewerProcessing-StateMachine/Role` statement 0: arn:aws:batch:us-east-1:111111111111:job-queue/* on: batch:SubmitJob
- `vams-core-example-us-east-1/PipelineBuilder/PcPotreeViewerBuilderNestedStack/PcPotreeViewerPipeline/PcPotreeViewerProcessing-StateMachine/Role` statement 1: arn:aws:batch:us-east-1:111111111111:job-definition/* on: batch:TagResource
- `vams-core-example-us-east-1/PipelineBuilder/PcPotreeViewerBuilderNestedStack/PcPotreeViewerPipeline/PcPotreeViewerProcessing-StateMachine/Role` statement 1: arn:aws:batch:us-east-1:111111111111:job-queue/* on: batch:TagResource
- `vams-core-example-us-east-1/PipelineBuilder/PcPotreeViewerBuilderNestedStack/PcPotreeViewerPipeline/PcPotreeViewerProcessing-StateMachine/Role` statement 1: arn:aws:batch:us-east-1:111111111111:job/* on: batch:TagResource
- `vams-core-example-us-east-1/PipelineBuilder/PcPotreeViewerBuilderNestedStack/PcPotreeViewerPipeline/PcPotreeViewerProcessing-StateMachine/Role` statement 2: arn:aws:batch:us-east-1:111111111111:job/* on: batch:TerminateJob
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxCodeBuild/CodeBuild-splat-toolbox/Role` statement 0: arn:aws:ec2:us-east-1:111111111111:network-interface/* on: ec2:CreateNetworkInterfacePermission
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxCodeBuild/CodeBuild-splat-toolbox/Role` statement 3: arn:aws:ecr:us-east-1:111111111111:repository/* on: ecr:BatchCheckLayerAvailability, ecr:BatchGetImage, ecr:CompleteLayerUpload, ecr:GetDownloadUrlForLayer, ecr:InitiateLayerUpload, ecr:PutImage, ecr:UploadLayerPart
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxCodeBuild/CodeBuild-splat-toolbox/Role` statement 5: arn:aws:s3:::cdk-hnb659fds-assets-111111111111-us-east-1/* on: s3:GetBucket*, s3:GetObject*, s3:List*
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxPipeline/SplatToolboxProcessing-StateMachine/Role` statement 0: arn:aws:batch:us-east-1:111111111111:job-definition/* on: batch:SubmitJob
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxPipeline/SplatToolboxProcessing-StateMachine/Role` statement 0: arn:aws:batch:us-east-1:111111111111:job-queue/* on: batch:SubmitJob
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxPipeline/SplatToolboxProcessing-StateMachine/Role` statement 1: arn:aws:batch:us-east-1:111111111111:job-definition/* on: batch:TagResource
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxPipeline/SplatToolboxProcessing-StateMachine/Role` statement 1: arn:aws:batch:us-east-1:111111111111:job-queue/* on: batch:TagResource
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxPipeline/SplatToolboxProcessing-StateMachine/Role` statement 1: arn:aws:batch:us-east-1:111111111111:job/* on: batch:TagResource
- `vams-core-example-us-east-1/PipelineBuilder/VideoSopBomBuilderNestedStack/VideoSopBomPipeline/VideoSopBomContainerJobRole` statement 2: arn:aws:kms:us-east-1:111111111111:key/* on: kms:CreateGrant, kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ListAliases, kms:ListKeys, kms:ReEncrypt*
- `vams-core-example-us-east-1/PipelineBuilder/VideoSopBomBuilderNestedStack/VideoSopBomPipeline/VideoSopBomContainerJobRole` statement 6: arn:aws:states:us-east-1:111111111111:* on: states:SendTaskFailure, states:SendTaskSuccess
- `vams-core-example-us-east-1/StorageResourcesBuilder/PopulateS3AssetBucketsTableLambda/ServiceRole` statement 4: arn:aws:kms:us-east-1:111111111111:key/* on: kms:Decrypt, kms:DescribeKey, kms:Encrypt, kms:GenerateDataKey*, kms:ReEncrypt*

### Resource * on actions that support resource-level permissions (6)

- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/CogConvertCodeBuild/CodeBuild-CogConvert/Role` statement 0: Resource * on: ecr:GetAuthorizationToken
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/CogConvertContainerExecutionRole` statement 0: Resource * on: ecr:GetAuthorizationToken
- `vams-core-example-us-east-1/PipelineBuilder/CogConvertBuilderNestedStack/CogConvertPipeline/pipelineEnd/ServiceRole` statement 0: Resource * on: batch:ListJobs
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxCodeBuild/CodeBuild-splat-toolbox/Role` statement 2: Resource * on: ec2:CreateNetworkInterface, ec2:DeleteNetworkInterface, ec2:DescribeDhcpOptions, ec2:DescribeNetworkInterfaces, ec2:DescribeSecurityGroups, ec2:DescribeSubnets, ec2:DescribeVpcs, ecr:GetAuthorizationToken
- `vams-core-example-us-east-1/PipelineBuilder/SplatToolboxBuilderNestedStack/SplatToolboxPipeline/SplatToolboxProcessing-StateMachine/Role` statement 3: Resource * on: batch:DescribeJobs, batch:TerminateJob, logs:CreateLogDelivery, logs:DeleteLogDelivery, logs:DescribeLogGroups, logs:DescribeResourcePolicies, logs:GetLogDelivery, logs:ListLogDeliveries, logs:PutResourcePolicy, logs:UpdateLogDelivery, xray:GetSamplingRules, xray:GetSamplingTargets, xray:PutTelemetryRecords, xray:PutTraceSegments
- `vams-core-example-us-east-1/PipelineBuilder/VideoSopBomBuilderNestedStack/VideoSopBomPipeline/VideoSopBomContainerJobRole` statement 0: Resource * on: transcribe:StartTranscriptionJob

## Patterns

Resources that end in a wildcard because the name is generated at deploy time. `finalize` makes a pattern exact only when the pattern carries the logical id of the resource it stands for (before its first wildcard) and `finalize` can read that resource's ARN from the stack; every other pattern, such as `<stack name>-*` and the CloudFormation stack patterns, stays as it is.

- `arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1-*/*`
- `arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1/*`
- `arn:aws:codebuild:us-east-1:111111111111:report-group/CogConvertPipelineCo*-*`
- `arn:aws:codebuild:us-east-1:111111111111:report-group/SplatToolboxCodeBuil*-*`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/*`
- `arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/BucketIdGSI`
- `arn:aws:lambda:us-east-1:111111111111:function:vams-core-example-us-east*`
- `arn:aws:lambda:us-east-1:111111111111:function:vams-core-example-us-east*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/codebuild/CogConvertPipelineCo*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/codebuild/CogConvertPipelineCo*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/codebuild/SplatToolboxCodeBuil*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/codebuild/SplatToolboxCodeBuil*:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/Pipelines/CogConvert6045de516e:*`
- `arn:aws:logs:us-east-1:111111111111:log-group:/aws/vendedlogs/VAMSCloudWatchVPCLogsbec8e4d07e:*`
- `arn:aws:s3:::vams-core-example-us-east*`
- `arn:aws:s3:::vams-core-example-us-east*/*`
- `arn:aws:s3:::vams-core-example-us-east*/pipelines/*`
- `arn:aws:ssm:us-east-1:111111111111:parameter/vams-example-us-east-1/resourceNames/*`
- `arn:aws:ssm:us-east-1:111111111111:parameter/vams-example-us-east-1/resourceNamesChunks/*`
- `arn:aws:transcribe:us-east-1:111111111111:transcription-job/vams-video-sop-bom-*`

## Placeholders

None.

## Other findings

None.

## Sizes

Characters without white space. Inline limit 10240, customer-managed policy limit 6144.

| Role | Characters | Layout |
| --- | ---: | --- |
| `vams-pcr-a3f78c537713` | 1736 | inline |
| `vams-pcr-f0ab98e72f36` | 1712 | inline |
| `vams-pcr-a510b782a7d7` | 1632 | inline |
| `vams-pcr-aa3796fc4ee3` | 1516 | inline |
| `vams-pcr-4bfaa24f5031` | 1473 | inline |
| `vams-pcr-b6d0e195de9c` | 1430 | inline |
| `vams-pcr-9eba7ceb4f7e` | 1419 | inline |
| `vams-pcr-bc06ebd35cd7` | 1251 | inline |
| `vams-pcr-b5e12d219299` | 656 | inline |
| `vams-pcr-7c6f9baabcbf` | 464 | inline |
| `vams-pcr-9b534c09002c` | 414 | inline |
| `vams-pcr-f0d0fc299401` | 299 | inline |
| `vams-pcr-5944544c7e5d` | 246 | inline |
| `vams-pcr-f1b20fed935f` | 0 | none |

