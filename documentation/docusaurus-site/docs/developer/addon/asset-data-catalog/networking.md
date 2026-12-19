---
sidebar_label: Networking
---

# Asset Data Catalog Add-on Networking

With the default configuration the add-on needs no VPC: its functions run outside it, and Amazon Athena, the AWS Glue Data Catalog and Amazon S3 are reached over their public AWS endpoints. Two settings put add-on resources in the VPC:

-   `app.useGlobalVpc.useForAllLambdas`: the add-on's functions run in the isolated subnets, and the add-on adds the Amazon Athena and AWS Glue interface endpoints (unless `useGlobalVpc.addVpcEndpoints` is `false`).
-   `app.addons.useAssetDataCatalog.catalog.useFargateExtractor`: not available in this release (configuration validation refuses `true`, because the extractor is not supported in this release). The sizing below applies once it is supported: the extractor runs as an AWS Batch job on AWS Fargate in the isolated subnets. It requires `app.useGlobalVpc.enabled`, adds no private or public subnet and no NAT gateway, and reaches AWS through the VPC endpoints and the Amazon S3 gateway endpoint.

## IP addresses

Each Availability Zone's isolated subnet holds the addresses below (2 zones). The high-end figure is twice the low-end figure, as in [CIDR and IP Address Planning](../../../architecture/networking.md#cidr-and-ip-address-planning), which also gives the VPC range and the free addresses of an imported VPC.

| Resource                                                            | Needs                 | Low-end | High-end | Basis                                                                                                                                                                                                                                                                                                         |
| ------------------------------------------------------------------- | --------------------- | ------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Add-on Lambda functions                                             | `useForAllLambdas`    | 17      | 34       | 17 functions run in the VPC. Each has its own security group, and Lambda keeps one network interface for each distinct subnet and security group pairing ([AWS Lambda VPC networking](https://docs.aws.amazon.com/lambda/latest/dg/configuration-vpc.html)).                                                  |
| Amazon Athena and AWS Glue interface endpoints                      | `useForAllLambdas`    | 2       | 4        | One endpoint network interface for each endpoint in each subnet. `addVpcEndpoints = false` creates none; the operator-managed endpoints then take the addresses.                                                                                                                                              |
| AWS Batch, Amazon ECR API and Amazon ECR Docker interface endpoints | `useFargateExtractor` | 3       | 6        | One network interface each. An endpoint that another option already created is reused and adds nothing.                                                                                                                                                                                                       |
| Fargate extractor tasks (4 vCPU each)                               | `useFargateExtractor` | 32      | 64       | Each AWS Fargate task takes one network interface ([Fargate task networking](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-task-networking.html)). The compute environment sets no `maxvCpus`, so it holds the AWS CDK default of 256 vCPU, which is 64 tasks at once, 32 in each zone. |

The tasks line is the limit of the compute environment. A run starts at most `catalog.distributedMapMaxConcurrency` (default 10) extraction children at once, so one run uses at most 10 task addresses; the 64 tasks are reached only when several runs overlap. The 256 vCPU default comes from the AWS CDK library, which a CDK upgrade can change, so reassess this figure when the library is upgraded.

Totals for one Availability Zone, before the 5 addresses AWS reserves in each subnet:

| Setting                                              | Low-end | High-end |
| ---------------------------------------------------- | ------- | -------- |
| `useForAllLambdas` only                              | 19      | 38       |
| `useFargateExtractor` only (requires `useGlobalVpc`) | 35      | 70       |
| `useForAllLambdas` and `useFargateExtractor`         | 54      | 108      |

Add these figures to the core figures when sizing the isolated subnets; `computeSubnetLayout()` in `infra/lib/helper/vpcSubnetLayout.ts` gives the subnet sizes.
