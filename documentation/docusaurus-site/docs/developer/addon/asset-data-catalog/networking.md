---
sidebar_label: Networking
---

# Asset Data Catalog Add-on Networking

With the default configuration the add-on needs no VPC: its functions run outside it, and Amazon Athena, the AWS Glue Data Catalog and Amazon S3 are reached over their public AWS endpoints. One setting puts add-on resources in the VPC, `useForAllLambdas`. `useFargateExtractor` is listed too, but it is not available in this release:

-   `app.useGlobalVpc.useForAllLambdas`: the add-on's functions run in the isolated subnets, and the add-on adds the Amazon Athena and AWS Glue interface endpoints (unless `useGlobalVpc.addVpcEndpoints` is `false`).
-   `app.addons.useAssetDataCatalog.catalog.useFargateExtractor`: not available in 2.8.0 (configuration validation refuses `true`). It adds nothing to the VPC in this release, so this page gives no sizing for it.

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

Add these figures to the core figures when sizing the isolated subnets; `computeSubnetLayout()` in `infra/lib/helper/vpcSubnetLayout.ts` gives the subnet sizes.
