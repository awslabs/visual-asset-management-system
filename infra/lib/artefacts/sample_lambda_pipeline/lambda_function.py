#  Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
Purpose
Shows how to implement an AWS Lambda function that handles input from direct
invocation.
"""

# snippet-start:[python.example_code.lambda.handler.increment]

import json
import logging
import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)
s3_client = boto3.client('s3')
s3 = boto3.resource('s3')


def split_s3_uri(uri):
    if not uri.startswith("s3://"):
        raise ValueError("Expected an S3 URI")
    bucket, key = uri[len("s3://"):].split("/", 1)
    if not bucket or not key:
        raise ValueError("Expected an S3 bucket and key")
    return bucket, key


def write_input_output(input_bucket, input_key, output_bucket, output_key, version_id=None,
                       relative_path=None, exclude_locations=None):
    if not all((input_bucket, input_key, output_bucket, output_key)):
        raise ValueError("Missing input file or output location")
    if not output_key.endswith("/"):
        output_key += "/"

    relative_path = (relative_path or "").removeprefix("/")
    if input_key.endswith("/"):
        if relative_path and not relative_path.endswith("/"):
            relative_path += "/"
        for obj in s3.Bucket(input_bucket).objects.filter(Prefix=input_key):
            if obj.key.endswith("/") or ".previewFile." in obj.key:
                continue
            if any(obj.key == location or obj.key.startswith(location if location.endswith("/") else location + "/")
                   for location in exclude_locations or ()):
                continue
            relative_key = obj.key[len(input_key):]
            s3_client.copy({"Bucket": input_bucket, "Key": obj.key},
                           output_bucket, output_key + relative_path + relative_key)
    else:
        source = {"Bucket": input_bucket, "Key": input_key}
        if version_id:
            source["VersionId"] = version_id
        s3_client.copy(source, output_bucket, output_key + (relative_path or input_key.rsplit("/", 1)[-1]))


def lambda_handler(event, context):
    """
    Example of a NoOp pipeline
    Uploads input file to output
    """

    response = {
        'statusCode': 200,
        'body': '',
        'headers': {
            'Content-Type': 'application/json'
        }
    }

    # Parse request body
    if not event.get('body'):
        message = 'Request body is required'
        response['body'] = json.dumps({"message": message})
        response['statusCode'] = 400
        logger.error(response)
        return response

    if isinstance(event['body'], str):
        data = json.loads(event['body'])
    else:
        data = event['body']

    location = data.get("inputManifestS3Location")
    if location:
        bucket, key = split_s3_uri(location)
        manifest = json.load(s3_client.get_object(Bucket=bucket, Key=key)["Body"])
        if not manifest.get("inputFiles"):
            raise ValueError("The workflow manifest must contain at least one entry in inputFiles")
        # This sample copies just the first selection, at the version pinned by the workflow.
        first = manifest["inputFiles"][0]
        outputs = manifest["outputs"]
        write_input_output(first["bucket"], first["key"], outputs["bucket"], outputs["files"],
                           first.get("versionId"), relative_path=first.get("relativePath"),
                           exclude_locations=first.get("excludeLocations"))
    else:
        # Before v2.6 the task supplied both paths inline.
        write_input_output(*split_s3_uri(data["inputS3AssetFilePath"]),
                           *split_s3_uri(data["outputS3AssetFilesPath"]))
    return {"statusCode": 200, "body": "Success"}
