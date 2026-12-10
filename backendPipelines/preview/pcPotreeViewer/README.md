# Point Cloud Pipeline (PCP) Developer Guide

The Point Cloud Pipeline (PCP) provides functionality for converting a input pipeline into an octree LOD structure for streaming and real-time rendering of massive point clouds in a website visualizer. This primary component of this pipeline is in the [./container](./container) which is two Docker container application using the Point Data Abstraction (PDAL) and Potree Converter Libraries.

## Contents

-   [Architecture](#architecture)
-   [Docker Notes](#docker-notes)
    -   [Prerequisites](#prerequisites)
    -   [Building the Container Image](#building-the-container-image)
    -   [Running the Container Image](#running-the-container-image)
-   [PDAL Pipeline](#pdal-pipeline)
-   [Potree Converter](#potree-converter-pipeline)
-   [References](#references)

## Architecture

See the [Point Cloud Potree Viewer pipeline](https://awslabs.github.io/visual-asset-management-system/pipelines/potree-viewer) documentation for the pipeline architecture diagram.

### Overview

0. Open Pipeline Lambda function is called from a SNS event on adding an object to the VAMS Assets S3 bucket. Open Pipeline starts the Pipeline State Machine and passes through S3 bucket and object information. For a LAS/LAZ input it also reads the point data record format from the first 105 bytes of the LAS header (`lambda/lasHeader.py`, a ranged GET of the run's input version) and passes it as `inputLasPointFormat`; an unreadable header leaves the field out. For a format 0-7 file that declares VLRs it reads the VLR block with a second ranged GET (up to the point data offset, at most 64 KiB) and passes `inputLasUnterminatedExtraBytes: true` when an Extra Bytes descriptor's name or description has no NUL (#783); a malformed or unreadable block leaves it out. For a PLY input it reads the header from the file's first 64 KiB (`lambda/plyHeader.py`, one ranged GET of the run's input version) and refuses a file whose header declares fewer than two vertices before the state machine starts, because PotreeConverter exits with code 123 on a point cloud with no extent (#2230); a header that cannot be read starts the run, and a mesh PLY with two or more vertices previews as the cloud of its vertices. When PotreeConverter exits with code 123, the Potree stage's failure names a point cloud with no extent as the usual cause and points to the container logs, because PotreeConverter uses that code for other input errors too.
1. Construct Pipeline Lambda function constructs the multi-stage JSON input definitions for the jobs based on the filetypes uploaded to the S3 bucket (e57/ply = PDAL + PotreeConveter, las/laz = PotreeConverter, las/laz in point format 8-10 = PDAL + PotreeConverter, because the pinned PotreeConverter reads point formats 0-7 only; las/laz with an Extra Bytes descriptor whose 32-byte name or description has no NUL = PDAL + PotreeConverter, because PotreeConverter reads past such a field, #783)
2. AWS Batch Job executes for batch processing point cloud data
3. AWS Fargate Task provisions Docker container compute resources and runs the specific PCP app container
4. If the first stage/type is PDAL, the PDAL PCP container runs to translate the file to a LAZ format. The e57/ply file is retrieved form origniating S3 bucket. The LAZ output is a temporary pipeline file in the VAMS AssetsAuxiliary S3 bucket, in a working folder of this run's own (`<file>/preview/PotreeViewerRuns/<jobName>/`), so two runs on one file never share it. The PDAL stage removes nothing.
5. If the first or last stage/type is POTREE, the POTREE PCP container runs to translate the original LAS/LAZ or previous stage LAZ file to a octree Potree 2.0 format. The LAS/LAZ inputs file are retrieved form origniating S3 bucket (Assets or AssetsAuxiliary (temp)). The octree format outputs are written to the viewer folder (`<file>/preview/PotreeViewer/`) in the VAMS AssetsAuxiliary S3 bucket; the previous octree is replaced only after every new file is uploaded, so a failed run keeps the previous preview. When several runs on one file finish, the last one to finish is the preview. The POTREE stage then removes the run's working folder, whether it succeeded or failed.
6. After the PDAL or PDAL + POTREE stages are done, the StateMachine ends in a success or fail state depending on errors. Errors in the container are written to Cloudwatch logs.

Note: All container logic and AWS SDK use is controlled with Python scripts that are added to the containers at the time of build

Note: Both Batch jobs are submitted by job definition name without a revision, so Batch runs the latest active revision: an E57/PLY run that spans a deploy which replaced the job definitions still submits its POTREE job.

## Docker Notes

### Prerequisites

Before getting started with the container, verify the following are installed.

-   Python >3.12: <https://www.python.org/downloads/>
-   Docker (CLI and/or Desktop): <https://www.docker.com/>

### Building the Container Image

When the `infra` package (AppStack) is deployed the PCP container images are built and uploaded for use with AWS Batch and Fargate. But, the following instructions can be for validating the PCP container images build successfully before deploying the stack.

The PCP docker build files are located at "./visual-asset-management-system-v1.2.0-a8994dd/backendVisualizerProcessor/pc_pipeline". The PDAL docker file is "Dockerfile_PDAL" while PotreeConverter is "Dockerfile_Potree".

PCP follows the multi-stage build strategy. First, the `build` image downloads, installs, and builds necessary project dependencies. Then, the `deploy` image adds built dependencies and the project files from `build`. This approach significantly reduces the total footprint of the container image.

Building the container image can range from a few minutes to 15 minutes depending on the machine you are building on. The PDAL container image is based on "condaforge/miniforge3" as the base docker image and POTREE is built on "python:3.11-alpine" as the base. This is based on the requirements and dependencies that each application needs.

The PDAL container (PDAL 2.10.2) size is about 2.5GB while the Potree Container size is about 600MB. Note: Further future enhancements could be made to bring these sizes down by choosing different base docker images and/or more splitting out with multi-stage docker container processing.

To build the container follow the below commands.

```
cd ./visual-asset-management-system-v1.2.0-a8994dd/backendVisualizerProcessor/pc_pipeline
docker build -t pcp-pdal -f Dockerfile_PDAL . --no-cache
docker build -t pcp-potree -f Dockerfile_Potree . --no-cache
```

The initial build can take a significant amount of time. To speed this up for future builds remove the `--no-cache` flag.

### Running the Container Image

> NOTE: The container is intended to be run in AWS and has dependencies on Amazon S3 and AWS Step Functions. To run the container locally, the application will need to be modified to allow for supplied AWS credentials. For this, refer to the AWS docs for assuming an IAM role with temporary credentials: <https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_temp.html>

To manually run the container, the input payload schema must be in the following form and quotes are required to be escaped.

```
PipelineExecutionBase {
    jobName: string;
    pipeline: {
                type: string; //note: (options: "PDAL", "POTREE")
                definition: {
                    jobName: string;
                    stages: [{
                        type: string; //note: (options: "PDAL", "POTREE")
                        input: {
                            bucketName: string;
                            objectKey: string;
                            fileExtension: string;
                        };
                        output: {
                            bucketName: string;
                            objectDir: string;
                        }
                    }];
                };

            };
    status: string; //note: (initial options: "STARTING")

}
```

As an example:

```
docker run pcp-pdal "{\"jobName\": \"testJob\",\n  \"pipeline\": {\"type\": \"PDAL\",\"definition\": {\"jobName\": \"testJob\",\"stages\": [{\"type\": \"PDAL\",\"input\": {\"bucketName\": \"assets\",\"objectKey\": \"\/test\/test.e57\",\"fileExtension\": \".e57\"},\"output\": {\"bucketName\":\"visualizerAssets\",\"objectDir\": \"\/test\/\"}}]}}, \"status\": \"STARTING\"}"


docker run -it -v C:/input:/data/input:rw pcp-potree:latest
```

## PDAL Pipeline

The PDAL library is used in this application to streamline transforming the point data to a LAZ format that Potree Conveter can accept.

### Base Pipeline

Ingests and unzips the non-LAZ/LAS files (i.e. E57, PLY), and LAS/LAZ files in point format 8-10 or with an Extra Bytes field PotreeConverter cannot read (an unterminated name or description, or a data type it has no handler for), and outputs a LAZ file (LAS 1.2, point format 3). For a LAS/LAZ input this drops NIR, waveform data, Extra Bytes dimensions, the overlap flag and the scanner channel, and maps a classification above 31 to 1.

## Potree Converter Pipeline

The PotreeConverter library is used in this application to convert LAZ/LAS files to a octree point cloud format for streaming to web browser frameworks

### Base Pipeline

Ingests and unzips LAZ/LAS files and outputs a Potree 2.0 octree files (multiple file ouput).
Note: Potree 2.0 octree output files are generally larger (1.1x - 8x) than the original input point cloud files

## References

-   PDAL - Point Data Abstraction Library, is a C++ library for translating and manipulating point cloud data. <https://pdal.io/>
-   Potree Converter - Converter of point cloud data to Potree 2.0 format: <https://github.com/potree/PotreeConverter>
-   Potree 2.0 - Point Cloud files in the Octree LOD format for streaming and real-time rendering of massive point clouds. Whitepaper: <https://www.cg.tuwien.ac.at/research/publications/2020/SCHUETZ-2020-MPC/>
