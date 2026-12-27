# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The access policy steps a person follows literally work (common/bucketAccessPolicy.py, #1735).

Each read step writes the file its write step accepts. `aws s3api get-bucket-policy` and `aws kms get-key-policy`
print `{"Policy": "<the policy document as a string>"}` (AWS CLI Command Reference, the Output sections), so the
read step must select the string with `--query Policy --output text`; `put-bucket-policy` and `put-key-policy`
refuse the wrapper. `aws s3api get-bucket-cors` prints `{"CORSRules": [...]}`, which is the CORS configuration
`put-bucket-cors` takes. The tests run each read step's own `--query` (JMESPath, as the CLI applies it) on that
documented output and check the file the write step reads holds a document of the right form.

The policy, the key statements and the CORS rule are shown above the steps in the web panel and in
`vamscli bucket access-policy`, so the steps name them by that place and never by an answer field path."""

import json
import re
import shlex

import jmespath
import pytest

from backend.backend.common import bucketAccessPolicy as bap

ACCOUNT = "111122223333"
KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab"


def _answer():
    deployment = bap.AccessPolicyDeployment(
        partition="aws", account_id=ACCOUNT, stack_name="vams-core-example-us-east-1",
        validation_role_arn=f"arn:aws:iam::{ACCOUNT}:role/vams-validation",
        rules_role_arn=f"arn:aws:iam::{ACCOUNT}:role/vams-rules", web_origin="https://web.example.com")
    row = {"bucketId": "22222222-2222-4222-8222-222222222222", "bucketName": "team-data",
           "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1", "bucketKmsKeyArn": KEY}
    return bap.generate_access_policy(row, deployment)


def _command(step):
    """The AWS CLI command of a step: from `aws` up to the first ` (` or the sentence's end."""
    found = re.search(r"(aws (?:s3api|kms) .+?)(?: \(|\. |$)", step)
    assert found, step
    return found.group(1)


def _run_read(command, cli_output):
    """What the shell writes to the file a read command redirects to, from the command's documented output:
    the CLI applies `--query` (JMESPath) and prints a string result as it is with `--output text`."""
    words = shlex.split(command.split(" > ", 1)[0])
    result = cli_output
    if "--query" in words:
        result = jmespath.search(words[words.index("--query") + 1], cli_output)
    if "--output" in words and words[words.index("--output") + 1] == "text":
        assert isinstance(result, str), result
        return command.split(" > ", 1)[1].strip(), result
    return command.split(" > ", 1)[1].strip(), json.dumps(result)


def _file_read_by(command):
    found = re.search(r"file://(\S+)", command)
    assert found, command
    return found.group(1)


EXISTING_POLICY = {"Version": "2012-10-17", "Statement": [
    {"Sid": "Existing", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
     "Resource": "arn:aws:s3:::team-data/*", "Condition": {"Bool": {"aws:SecureTransport": "false"}}}]}


@pytest.mark.unit
class TestEachReadStepWritesTheFileItsWriteStepAccepts:
    def test_the_bucket_policy_file_is_the_policy_document_not_the_cli_wrapper(self):
        steps = _answer()["bucketPolicySteps"]
        documented_output = {"Policy": json.dumps(EXISTING_POLICY)}
        file_name, content = _run_read(_command(steps[0]), documented_output)
        assert file_name == _file_read_by(_command(steps[-1])) == "policy.json"
        document = json.loads(content)
        assert document == EXISTING_POLICY and isinstance(document["Statement"], list)
        assert "policy.json" in steps[1]

    def test_the_key_policy_file_is_the_key_policy_document(self):
        steps = _answer()["keyPolicySteps"]
        documented_output = {"Policy": json.dumps(EXISTING_POLICY), "PolicyName": "default"}
        file_name, content = _run_read(_command(steps[0]), documented_output)
        assert file_name == _file_read_by(_command(steps[-1])) == "key-policy.json"
        assert json.loads(content)["Statement"] == EXISTING_POLICY["Statement"]
        assert "key-policy.json" in steps[1]

    def test_the_cors_file_is_the_cors_configuration(self):
        answer = _answer()
        steps = answer["cors"]["steps"]
        documented_output = {"CORSRules": [{"AllowedMethods": ["GET"], "AllowedOrigins": ["https://other.example"]}]}
        file_name, content = _run_read(_command(steps[0]), documented_output)
        assert file_name == _file_read_by(_command(steps[-1])) == "cors.json"
        configuration = json.loads(content)
        assert configuration == documented_output
        # The rule added by the next step goes into that list, and a bucket with no rules gets the same shape.
        configuration["CORSRules"].append(answer["cors"]["corsRule"])
        assert set(configuration) == {"CORSRules"}
        assert '{"CORSRules": [the rule shown above]}' in steps[0]
        assert "cors.json" in steps[1]

    def test_the_notification_steps_already_did_so(self):
        steps = _answer()["eventBridge"]["steps"]
        file_name, _content = _run_read(_command(steps[0]), {"EventBridgeConfiguration": {}})
        assert file_name == _file_read_by(_command(steps[-1])) == "notification.json"


@pytest.mark.unit
class TestTheStepsNameWhatIsShownAboveThem:
    def test_no_step_names_an_answer_field_or_says_below(self):
        answer = _answer()
        steps = (answer["bucketPolicySteps"] + answer["keyPolicySteps"] + answer["cors"]["steps"]
                 + answer["eventBridge"]["steps"])
        text = " ".join(steps)
        for field in ("bucketPolicy.Statement", "keyPolicyStatements", "corsRule", "cors.steps", " below"):
            assert field not in text, field

    def test_the_merge_steps_say_where_the_statements_come_from(self):
        answer = _answer()
        assert "the policy shown above" in answer["bucketPolicySteps"][1]
        assert "no policy yet: save the policy shown above as policy.json" in answer["bucketPolicySteps"][1]
        assert answer["keyPolicySteps"][1].startswith("Merge the statements shown above")
        assert answer["cors"]["steps"][1].startswith("Add the rule shown above")
