---
sidebar_label: Networking
---

# Asset Data Catalog Add-on Networking

With the default configuration the add-on needs no VPC: its functions run outside it, and Amazon Athena, the AWS Glue Data Catalog and Amazon S3 are reached over their public AWS endpoints. Two settings put add-on resources in the VPC: `useForAllLambdas`, and any ROS 2 compute sub-switch, which runs AWS Batch jobs on Fargate in the isolated subnets:

-   `app.useGlobalVpc.useForAllLambdas`: the add-on's functions run in the isolated subnets, and the add-on adds the Amazon Athena and AWS Glue interface endpoints (unless `useGlobalVpc.addVpcEndpoints` is `false`).
-   `app.addons.useAssetDataCatalog.ros2.cameraExtraction`, `pointCloudExtraction`, `conversion` or `rangeReads` (each off by default): they need `app.useGlobalVpc.enabled`, turn on the isolated batch compute (`catalog.useFargateExtractor` resolves to `true`), and add the AWS Batch, Amazon ECR API and ECR Docker interface endpoints (unless `useGlobalVpc.addVpcEndpoints` is `false`). The jobs run with no public address and no route to the internet; they reach Amazon S3 through the gateway endpoint and the other services through the interface endpoints. The compute environment runs at most 16 four-vCPU jobs at once, so up to 16 more network interfaces are in use while jobs run.

## IP addresses

Each Availability Zone's isolated subnet holds the addresses below (2 zones). The high-end figure is twice the low-end figure, as in [CIDR and IP Address Planning](../../../architecture/networking.md#cidr-and-ip-address-planning), which also gives the VPC range and the free addresses of an imported VPC.

| Resource                                       | Needs              | Low-end | High-end | Basis                                                                                                                                                                                                                                                        |
| ---------------------------------------------- | ------------------ | ------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Add-on Lambda functions                        | `useForAllLambdas` | 17      | 34       | 17 functions run in the VPC. Each has its own security group, and Lambda keeps one network interface for each distinct subnet and security group pairing ([AWS Lambda VPC networking](https://docs.aws.amazon.com/lambda/latest/dg/configuration-vpc.html)). |
| Amazon Athena and AWS Glue interface endpoints | `useForAllLambdas` | 2       | 4        | One endpoint network interface for each endpoint in each subnet. `addVpcEndpoints = false` creates none; the operator-managed endpoints then take the addresses.                                                                                             |

Totals for one Availability Zone, before the 5 addresses AWS reserves in each subnet:

| Setting                 | Low-end | High-end |
| ----------------------- | ------- | -------- |
| `useForAllLambdas` only | 19      | 38       |

| Batch, ECR API and ECR Docker interface endpoints | a ROS 2 compute sub-switch | 3 | 6 | One endpoint network interface for each endpoint in each subnet. `addVpcEndpoints = false` creates none. |
| ROS 2 batch job tasks | a ROS 2 compute sub-switch | 8 | 16 | One network interface for each running task; at most 16 tasks run at once (64 vCPUs of 4), spread over 2 zones at best (8 each) and in one zone at worst (16). Released when a job ends. |

Add these figures to the core figures when sizing the isolated subnets; `computeSubnetLayout()` in `infra/lib/helper/vpcSubnetLayout.ts` gives the subnet sizes.
