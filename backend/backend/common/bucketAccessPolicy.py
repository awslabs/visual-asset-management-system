# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The access a bucket registered at run time needs, generated from its registration (#1735).

VAMS writes no IAM policy at run time. A bucket registered at run time admits this deployment's roles
through its own bucket policy (and, for a customer managed key, the key policy), which the bucket's
administrator applies. VAMS tags every role that reaches asset buckets with `vams:stackname` (the core
stack), `vams:assetBucketsRead` and, for a writer, `vams:assetBucketsWrite`
(`infra/lib/helper/security.ts` `tagRuntimeBucketAccess`); the statements here admit those tags.

`generate_access_policy(row, deployment)` answers, for one registration:

* the bucket policy statements, each with a statement id of the stable prefix `Vams` so an administrator
  can merge them into an existing policy (and find them again):

  - `VamsDenyInsecureTransport`: refuse every request that is not TLS, on the whole bucket;
  - `VamsList<h>`: `s3:ListBucket` and `s3:ListBucketVersions` with `StringLike s3:prefix "<prefix>*"`
    (strict: S3 refuses a list without a prefix and a HeadBucket; a HeadObject on a missing key still
    answers 404). A registration of the bucket root has no prefix condition;
  - `VamsBucketRead<d>`: `s3:GetBucketLocation` and `s3:ListBucketMultipartUploads` with the tag
    conditions only (S3 does not support `s3:prefix` on ListBucketMultipartUploads, so the read-tagged
    roles of this deployment can list the key names of in-progress uploads bucket-wide, no content);
  - `VamsReadObjects<h>` / `VamsWriteObjects<h>`: the object actions on `<prefix>*`, for the read and the
    write tag (no `s3:PutObjectAcl`: an upload with `bucket-owner-full-control` needs none);
  - `VamsValidationInspect<d>`: the bucket settings the validation reads, for the validation function's
    role only (`aws:PrincipalArn` equal to its ARN, which keeps working when the role is replaced; a role
    ARN as the principal would not); `VamsRulesInspect<d>`: the notification setting the hourly rules
    reconcile reads, for its role only;
  - with `app.assetBuckets.presignedUrlNetworkRestrictions`: `VamsDenyPresignedUrlOutsideAllowedNetworks<h>`,
    the presigned-URL network deny VAMS puts on the buckets it owns, on the registration's prefix;
  - with `infra/config/policy/s3AdditionalBucketPolicyConfig.json`: that statement as `VamsAdditional<h>`,
    on the bucket and the registration's prefix.

  Every Allow carries `Principal "*"` with `StringEquals aws:PrincipalAccount` (the deployment account),
  `aws:PrincipalTag/vams:stackname` and the read or write tag, and `ArnLike aws:PrincipalArn
  arn:<partition>:iam::<account>:role/*` (only IAM roles, never an IAM user that tags itself), narrowed to
  `role/<IamRoleNamePrefix>*` when that prefix is set (never with pre-created roles, whose names the
  owner chooses). `<h>` is 8 hex characters of the deployment, bucket and prefix, `<d>` of the deployment
  and bucket, so two registrations of one bucket (or two deployments) merge without a clash. The `<h>`
  statements belong to one registration; `VamsDenyInsecureTransport`, the `<d>` statements and the CORS
  rule are shared by every registration of the bucket and are removed only with its last one (NOTE_REMOVE).

* the key-policy statements for a registration with `bucketKmsKeyArn`: `VamsKeyRead<k>` (`kms:Decrypt` for
  the read tag) and `VamsKeyWrite<k>` (`kms:GenerateDataKey*` for the write tag), each with
  `kms:CallerAccount`, `kms:ViaService s3.<region>.amazonaws.com` and the tags. No
  `kms:EncryptionContext:aws:s3:arn` condition: its value is the bucket ARN with S3 Bucket Keys and the
  object ARN without, which VAMS cannot tell; a wrong form refuses every read. So nothing in them names the
  bucket or the prefix, and `<k>` is 8 hex characters of the deployment (account and stack), the key and
  the Region: every registration of the deployment on one key gets the same two statements with the same
  Sids, and a key policy (32 KB at most) holds one pair per deployment however many registrations use the
  key. They are shared like the bucket statements, by every registration on the key (NOTE_REMOVE).
* the EventBridge step (`put-bucket-notification-configuration` replaces the whole configuration, so the
  current one is read first and `EventBridgeConfiguration` added to it).
* the CORS rule: the deployment's web origin (never `*`), GET, PUT and HEAD, and the response headers the
  web app reads.

Nothing here reads AWS: the deployment values come from the environment the CDK builder sets
(`RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT`), the row from the caller. ARNs and the `kms:ViaService` name are
built from the partition and Region, never typed.
"""

import hashlib
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import common.addonBucketAccess as addonBucketAccess
from common.assetLocations import normalize_base_prefix

ENV_ACCESS_POLICY_CONTEXT = "RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT"

STATEMENT_ID_PREFIX = "Vams"
# The S3 bucket policy size limit (Amazon S3 User Guide, "Bucket policy examples": 20 KB).
BUCKET_POLICY_SIZE_LIMIT_BYTES = 20 * 1024

STACK_TAG = "vams:stackname"
READ_TAG = "vams:assetBucketsRead"
WRITE_TAG = "vams:assetBucketsWrite"

LIST_ACTIONS = ("s3:ListBucket", "s3:ListBucketVersions")
BUCKET_READ_ACTIONS = ("s3:GetBucketLocation", "s3:ListBucketMultipartUploads")
OBJECT_READ_ACTIONS = ("s3:GetObject", "s3:GetObjectTagging", "s3:GetObjectVersion",
                       "s3:GetObjectVersionTagging")
OBJECT_WRITE_ACTIONS = ("s3:AbortMultipartUpload", "s3:DeleteObject", "s3:DeleteObjectVersion",
                        "s3:ListMultipartUploadParts", "s3:PutObject", "s3:PutObjectTagging",
                        "s3:PutObjectVersionTagging")
# What the validation function reads of the bucket: its Region, versioning, default encryption, policy and
# policy status, event notifications, CORS rules and access logging, and the Object Lock configuration it
# reads before the test object is written.
VALIDATION_INSPECT_ACTIONS = ("s3:GetBucketCORS", "s3:GetBucketLocation", "s3:GetBucketLogging",
                              "s3:GetBucketNotification", "s3:GetBucketObjectLockConfiguration", "s3:GetBucketPolicy",
                              "s3:GetBucketPolicyStatus", "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration")
# What the hourly rules reconcile reads: whether the bucket still sends events to EventBridge.
RULES_INSPECT_ACTIONS = ("s3:GetBucketNotification",)
KMS_READ_ACTIONS = ("kms:Decrypt",)
KMS_WRITE_ACTIONS = ("kms:GenerateDataKey*",)

CORS_METHODS = ("GET", "PUT", "HEAD")
# ETag completes a multipart upload; the others are what the VAMS-created asset bucket exposes for file
# streaming in the viewers.
CORS_EXPOSE_HEADERS = ("ETag", "Accept-Ranges", "Content-Range", "Content-Length", "Content-Encoding")
CORS_MAX_AGE_SECONDS = 3000

_ARN_PARTITION = re.compile(r"^aws(-[a-z]+)*$")
_ACCOUNT = re.compile(r"^\d{12}$")
_REGION = re.compile(r"^[a-z]{2,4}(-[a-z]+)+-\d{1,2}$")
_ROLE_NAME_PREFIX = re.compile(r"^[A-Za-z0-9+=,.@_-]{1,40}$")
_ROLE_ARN = re.compile(r"^arn:aws(-[a-z]+)*:iam::\d{12}:role/[A-Za-z0-9+=,.@_/-]{1,512}$")
# The characters a registration prefix may hold (models/buckets.py); '*', '?' and '$' never reach a policy.
_PREFIX = re.compile(r"^[A-Za-z0-9!_.'()/-]*$")
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
# The most bytes of the additional bucket policy statement the builder passes (Lambda's environment holds
# 4 KB in total); a larger one is left out and the answer says so.
ADDITIONAL_STATEMENT_MAX_CHARS = 1500

NOTE_NO_ROLE_PREFIX = ("This deployment sets no IAM role name prefix, so the statements admit any role of the "
                       "account that carries this deployment's tags. Reserve the vams: tag keys with a service "
                       "control policy so only VAMS can set them.")
NOTE_PRECREATED = ("This deployment uses pre-created roles, whose names are chosen outside VAMS, so the "
                   "statements carry no role name condition. Reserve the vams: tag keys with a service control "
                   "policy so only VAMS can set them.")
NOTE_UPLOADS = ("Listing in-progress multipart uploads cannot be limited to a prefix in a bucket policy, so this "
                "deployment's read-tagged roles can list the key names of uploads in progress anywhere in the "
                "bucket (no object content).")
NOTE_HEAD_BUCKET = ("Listing is limited to the registered prefix, so S3 refuses this deployment a HeadBucket on "
                    "the bucket; VAMS does not need it for a bucket registered at run time.")
NOTE_REMOVE = ("Disabling or deleting the registration stops VAMS from using the bucket; the bucket policy keeps "
               "its access until these statements are removed. The prefix statements (VamsList, "
               "VamsReadObjects, VamsWriteObjects, VamsDenyPresignedUrlOutsideAllowedNetworks, VamsAdditional) "
               "belong to this registration. The bucket statements (VamsDenyInsecureTransport, VamsBucketRead, "
               "VamsValidationInspect, VamsRulesInspect) and the CORS rule are shared by every registration of "
               "the bucket: remove them only with its last registration.")
# Only for a registration with a customer managed key (the answer carries key-policy statements).
NOTE_REMOVE_KEY = ("The key-policy statements (VamsKeyRead, VamsKeyWrite) are shared by every registration of this "
                   "deployment whose bucket uses this key: keep them while another registration on the key is "
                   "pending, active or disabled, and remove them with the last one.")
NOTE_ADDON_LANE = ("This deployment's add-ons need more access to the registration than the read and write "
                   "tags give: the statements whose Sid starts with Vams followed by the add-on's name grant it "
                   "to roles carrying that add-on's tag, on the folders the add-on writes only. Apply them with "
                   "the others; removing the add-on's statements stops the add-on on this bucket only.")
NOTE_NO_VALIDATION_ROLE = ("The validation function's role is not known to this API, so the bucket settings "
                           "statement is left out and validation cannot read them.")
NOTE_ADDITIONAL_OMITTED = ("This deployment's additional bucket policy statement "
                           "(infra/config/policy/s3AdditionalBucketPolicyConfig.json) is too large to include; "
                           "add it to the bucket policy yourself.")
NOTE_TOO_LARGE = ("The generated statements are larger than the bucket policy limit of 20 KB; ask the deployment "
                  "administrator to set a shorter additional bucket policy statement.")

EVENTBRIDGE_STEPS = (
    "Read the bucket's current notification configuration: aws s3api get-bucket-notification-configuration "
    "--bucket {bucket} --expected-bucket-owner {account} > notification.json",
    "Add \"EventBridgeConfiguration\": {{}} to the top level of notification.json and keep every entry it already "
    "holds (TopicConfigurations, QueueConfigurations, LambdaFunctionConfigurations).",
    "Write it back: aws s3api put-bucket-notification-configuration --bucket {bucket} --expected-bucket-owner "
    "{account} --notification-configuration file://notification.json. The call replaces the whole notification "
    "configuration, so a file without the existing entries removes them.",
)
# Each step that reads writes the file the step that writes back accepts: `get-bucket-cors` prints the CORS
# configuration itself, and `get-bucket-policy` and `get-key-policy` print {"Policy": "<the policy as a string>"},
# so `--query Policy --output text` writes the policy document. The policy, statements and rule are shown above
# the steps in the web panel and the CLI, so the steps name them by that place, not by an answer field.
CORS_STEPS = (
    "Save the bucket's CORS rules as cors.json: aws s3api get-bucket-cors --bucket {bucket} --expected-bucket-owner "
    "{account} > cors.json (NoSuchCORSConfiguration means there are none: save {{\"CORSRules\": [the rule shown "
    "above]}} as cors.json).",
    "Add the rule shown above to the CORSRules list of cors.json and keep the rules it already holds.",
    "Write them back: aws s3api put-bucket-cors --bucket {bucket} --expected-bucket-owner {account} "
    "--cors-configuration file://cors.json. The call replaces every CORS rule of the bucket.",
)
CORS_NO_WEB = "This deployment has no web app; the bucket needs no CORS rule for VAMS."
BUCKET_POLICY_STEPS = (
    "Save the bucket policy as policy.json: aws s3api get-bucket-policy --bucket {bucket} --expected-bucket-owner "
    "{account} --query Policy --output text > policy.json (NoSuchBucketPolicy means there is none).",
    "Merge every statement of the policy shown above into the Statement list of policy.json (no policy yet: save "
    "the policy shown above as policy.json). Statements whose Sid starts with Vams are VAMS's; replace an older "
    "copy of the same Sid.",
    "Write it back: aws s3api put-bucket-policy --bucket {bucket} --expected-bucket-owner {account} --policy "
    "file://policy.json",
)
KEY_POLICY_STEPS = (
    "Save the key policy as key-policy.json: aws kms get-key-policy --key-id {key} --policy-name default --region "
    "{region} --query Policy --output text > key-policy.json",
    "Merge the statements shown above into the Statement list of key-policy.json and keep the statements it holds. "
    "Every registration of this deployment on this key uses the same two statements with the same Sids, so when "
    "another registration on the key added them they are already in place and the policy is complete; replace an "
    "older copy of the same Sid.",
    "Write it back: aws kms put-key-policy --key-id {key} --policy-name default --region {region} --policy "
    "file://key-policy.json",
)


class AccessPolicyError(ValueError):
    """A value of the deployment or the row that cannot go into a policy (the route answers 500)."""


@dataclass(frozen=True)
class AccessPolicyDeployment:
    """The deployment values every generated statement uses (`RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT`)."""
    partition: str
    account_id: str
    stack_name: str
    validation_role_arn: str = ""
    rules_role_arn: str = ""
    role_name_prefix: str = ""
    precreated_roles: bool = False
    presigned_allowed_ip_ranges: Tuple[str, ...] = ()
    presigned_allowed_vpce_ids: Tuple[str, ...] = ()
    additional_statement: Optional[Dict[str, Any]] = None
    additional_statement_omitted: bool = False
    web_origin: Optional[str] = None
    # The add-on lane (common/addonBucketAccess.py): what the add-ons this deployment builds contribute.
    addon_contributions: Tuple[addonBucketAccess.Contribution, ...] = ()


def web_origin_of(url: Optional[str]) -> Optional[str]:
    """`scheme://host[:port]` of a deployed web URL (lower case; https when the URL names no scheme), or None."""
    text = str(url or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "https://" + text
    parsed = urlparse(text)
    if not parsed.netloc or any(c in parsed.netloc for c in "*?"):
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def deployment_web_origin() -> Optional[str]:
    """The deployment's web origin from the deployed web URL (a deploy-time value), or None when the deployment
    publishes none (no web app). Other lookup errors propagate."""
    from common.deployTimeValues import DeployTimeKeys, resolve
    try:
        return web_origin_of(resolve(DeployTimeKeys.WEB_DEPLOYED_URL))
    except KeyError:
        return None


def _strings(value: Any) -> Tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in value if isinstance(item, str) and item)


def deployment_from_environment(environ=None, web_origin: Optional[str] = None) -> AccessPolicyDeployment:
    """The deployment values from the builder's JSON environment value; `AccessPolicyError` when it is
    missing or names a value no policy may hold."""
    environ = os.environ if environ is None else environ
    try:
        context = json.loads(environ.get(ENV_ACCESS_POLICY_CONTEXT) or "")
    except ValueError:
        raise AccessPolicyError("the access policy context is missing")
    if not isinstance(context, dict):
        raise AccessPolicyError("the access policy context is not an object")
    additional = context.get("additionalStatement")
    try:
        contributions = addonBucketAccess.parse_contributions(context.get("addonContributions"))
    except addonBucketAccess.AddonLaneError as error:
        raise AccessPolicyError(f"the add-on contributions are not valid: {error}")
    deployment = AccessPolicyDeployment(
        partition=str(context.get("partition") or ""),
        account_id=str(context.get("accountId") or ""),
        stack_name=str(context.get("stackName") or ""),
        validation_role_arn=str(context.get("validationRoleArn") or ""),
        rules_role_arn=str(context.get("rulesRoleArn") or ""),
        role_name_prefix=str(context.get("roleNamePrefix") or ""),
        precreated_roles=context.get("precreatedRoles") is True,
        presigned_allowed_ip_ranges=_strings(context.get("presignedAllowedIpRanges")),
        presigned_allowed_vpce_ids=_strings(context.get("presignedAllowedVpceIds")),
        additional_statement=additional if isinstance(additional, dict) else None,
        additional_statement_omitted=context.get("additionalStatementOmitted") is True,
        web_origin=web_origin,
        addon_contributions=contributions,
    )
    check_deployment(deployment)
    return deployment


def check_deployment(deployment: AccessPolicyDeployment) -> None:
    if not _ARN_PARTITION.match(deployment.partition):
        raise AccessPolicyError("the deployment partition is not a partition name")
    if not _ACCOUNT.match(deployment.account_id):
        raise AccessPolicyError("the deployment account is not an account id")
    if not deployment.stack_name or len(deployment.stack_name) > 128 or any(c in deployment.stack_name for c in "*?$"):
        raise AccessPolicyError("the deployment stack name cannot be a tag value")
    for arn in (deployment.validation_role_arn, deployment.rules_role_arn):
        if arn and not _ROLE_ARN.match(arn):
            raise AccessPolicyError("a deployment role ARN is not a role ARN")
    if deployment.role_name_prefix and not _ROLE_NAME_PREFIX.match(deployment.role_name_prefix):
        raise AccessPolicyError("the IAM role name prefix is not a role name prefix")


def _short_hash(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:8]


def via_service_name(region: str) -> str:
    """The `kms:ViaService` value of Amazon S3 in a Region: `s3.<region>.amazonaws.com` in every partition
    (AWS KMS Developer Guide, kms:ViaService: the `.amazonaws.com` suffix is used in all partitions; the same
    rule as `infra/lib/helper/service-helper.ts` `ViaServiceName`)."""
    if not _REGION.match(region or ""):
        raise AccessPolicyError("the bucket Region is not a Region name")
    return f"s3.{region}.amazonaws.com"


@dataclass
class _Location:
    bucket: str
    prefix: str  # canonical: '' for the bucket root, else one trailing '/'
    region: str
    kms_key_arn: str
    bucket_arn: str
    objects_arn: str
    location_hash: str
    deployment_hash: str
    key_hash: str  # '' without a key


def _location(row: Dict[str, Any], deployment: AccessPolicyDeployment) -> _Location:
    bucket = str(row.get("bucketName") or "")
    if not _BUCKET.match(bucket):
        raise AccessPolicyError("the bucket name cannot go into a policy")
    prefix = normalize_base_prefix(row.get("baseAssetsPrefix"))
    if not _PREFIX.match(prefix):
        raise AccessPolicyError("the prefix cannot go into a policy")
    region = str(row.get("bucketRegion") or "")
    via_service_name(region)
    bucket_arn = f"arn:{deployment.partition}:s3:::{bucket}"
    kms_key_arn = str(row.get("bucketKmsKeyArn") or "")
    return _Location(bucket=bucket, prefix=prefix, region=region,
                     kms_key_arn=kms_key_arn, bucket_arn=bucket_arn,
                     objects_arn=f"{bucket_arn}/{prefix}*",
                     location_hash=_short_hash(deployment.stack_name, bucket, prefix),
                     deployment_hash=_short_hash(deployment.stack_name, bucket),
                     # Everything the key statements hold: the deployment's account and stack (the conditions)
                     # and the Region (kms:ViaService), with the key they go on. No bucket, no prefix.
                     key_hash=(_short_hash(deployment.account_id, deployment.stack_name, kms_key_arn, region)
                               if kms_key_arn else ""))


def _principal_conditions(deployment: AccessPolicyDeployment, tag: str) -> Dict[str, Dict[str, Any]]:
    conditions: Dict[str, Dict[str, Any]] = {
        "StringEquals": {
            "aws:PrincipalAccount": deployment.account_id,
            f"aws:PrincipalTag/{STACK_TAG}": deployment.stack_name,
            f"aws:PrincipalTag/{tag}": "true",
        }
    }
    # Every VAMS caller is an IAM role session (presigned URLs are signed by one too), so a tag grant admits
    # roles of the account only, never an IAM user that tags itself; with a role name prefix (and roles VAMS
    # names), only the roles of that prefix.
    name_pattern = (f"{deployment.role_name_prefix}*"
                    if deployment.role_name_prefix and not deployment.precreated_roles else "*")
    conditions["ArnLike"] = {
        "aws:PrincipalArn": f"arn:{deployment.partition}:iam::{deployment.account_id}:role/{name_pattern}"
    }
    return conditions


def _name_pattern(deployment: AccessPolicyDeployment) -> str:
    return (f"{deployment.role_name_prefix}*"
            if deployment.role_name_prefix and not deployment.precreated_roles else "*")


def _allow(sid: str, actions: Iterable[str], resource: Any, conditions: Dict[str, Any]) -> Dict[str, Any]:
    actions = sorted(actions)
    return {"Sid": sid, "Effect": "Allow", "Principal": "*",
            "Action": actions[0] if len(actions) == 1 else actions,
            "Resource": resource, "Condition": conditions}


def bucket_policy_statements(row: Dict[str, Any], deployment: AccessPolicyDeployment) -> List[Dict[str, Any]]:
    """The bucket policy statements of one registration, in a fixed order."""
    where = _location(row, deployment)
    h, d = where.location_hash, where.deployment_hash
    read = _principal_conditions(deployment, READ_TAG)
    write = _principal_conditions(deployment, WRITE_TAG)
    statements: List[Dict[str, Any]] = [{
        "Sid": f"{STATEMENT_ID_PREFIX}DenyInsecureTransport",
        "Effect": "Deny", "Principal": "*", "Action": "s3:*",
        "Resource": [where.bucket_arn, f"{where.bucket_arn}/*"],
        "Condition": {"Bool": {"aws:SecureTransport": "false"}},
    }]
    listing = {operator: dict(keys) for operator, keys in read.items()}
    if where.prefix:
        listing["StringLike"] = {"s3:prefix": f"{where.prefix}*"}
    statements.append(_allow(f"{STATEMENT_ID_PREFIX}List{h}", LIST_ACTIONS, where.bucket_arn, listing))
    statements.append(_allow(f"{STATEMENT_ID_PREFIX}BucketRead{d}", BUCKET_READ_ACTIONS, where.bucket_arn, read))
    statements.append(_allow(f"{STATEMENT_ID_PREFIX}ReadObjects{h}", OBJECT_READ_ACTIONS, where.objects_arn, read))
    statements.append(_allow(f"{STATEMENT_ID_PREFIX}WriteObjects{h}", OBJECT_WRITE_ACTIONS, where.objects_arn,
                             write))
    if deployment.validation_role_arn:
        statements.append(_allow(f"{STATEMENT_ID_PREFIX}ValidationInspect{d}", VALIDATION_INSPECT_ACTIONS,
                                 where.bucket_arn,
                                 {"StringEquals": {"aws:PrincipalAccount": deployment.account_id,
                                                   "aws:PrincipalArn": deployment.validation_role_arn}}))
    if deployment.rules_role_arn:
        statements.append(_allow(f"{STATEMENT_ID_PREFIX}RulesInspect{d}", RULES_INSPECT_ACTIONS, where.bucket_arn,
                                 {"StringEquals": {"aws:PrincipalAccount": deployment.account_id,
                                                   "aws:PrincipalArn": deployment.rules_role_arn}}))
    if deployment.presigned_allowed_ip_ranges or deployment.presigned_allowed_vpce_ids:
        # The statement `addPresignedUrlNetworkRestrictionsToBucketPolicy` (infra/lib/helper/security.ts) puts on
        # the buckets VAMS owns, on the registration's keys only.
        conditions: Dict[str, Dict[str, Any]] = {
            "StringEquals": {"s3:authType": "REST-QUERY-STRING"},
            "BoolIfExists": {"aws:ViaAWSService": "false"},
        }
        if deployment.presigned_allowed_ip_ranges:
            conditions["NotIpAddressIfExists"] = {"aws:SourceIp": list(deployment.presigned_allowed_ip_ranges)}
        if deployment.presigned_allowed_vpce_ids:
            conditions["StringNotEqualsIfExists"] = {"aws:SourceVpce": list(deployment.presigned_allowed_vpce_ids)}
        statements.append({"Sid": f"{STATEMENT_ID_PREFIX}DenyPresignedUrlOutsideAllowedNetworks{h}",
                           "Effect": "Deny", "Principal": "*", "Action": "s3:*", "Resource": where.objects_arn,
                           "Condition": conditions})
    statements += addonBucketAccess.bucket_statements(
        deployment.addon_contributions, partition=deployment.partition, account_id=deployment.account_id,
        stack_name=deployment.stack_name, name_pattern=_name_pattern(deployment), bucket_arn=where.bucket_arn,
        prefix=where.prefix, location_hash=h, deployment_hash=d)
    if deployment.additional_statement:
        # As `requireTLSAndAdditionalPolicyAddToResourcePolicy` applies it: the deployment's statement with the
        # bucket and its keys as resources (here the registration's keys).
        additional = {key: value for key, value in deployment.additional_statement.items()
                      if key not in ("Sid", "Resource", "NotResource")}
        additional["Sid"] = f"{STATEMENT_ID_PREFIX}Additional{h}"
        additional["Resource"] = [where.objects_arn, where.bucket_arn]
        statements.append(additional)
    return statements


def key_policy_statements(row: Dict[str, Any], deployment: AccessPolicyDeployment) -> List[Dict[str, Any]]:
    """The key-policy statements for a registration with `bucketKmsKeyArn` ([] without one): the same two, Sids
    included, for every registration of the deployment on the key."""
    where = _location(row, deployment)
    if not where.kms_key_arn:
        return []
    statements = []
    for name, actions, tag in (("KeyRead", KMS_READ_ACTIONS, READ_TAG), ("KeyWrite", KMS_WRITE_ACTIONS, WRITE_TAG)):
        conditions = _principal_conditions(deployment, tag)
        conditions["StringEquals"] = {"kms:CallerAccount": deployment.account_id,
                                      "kms:ViaService": via_service_name(where.region),
                                      **conditions["StringEquals"]}
        statement = _allow(f"{STATEMENT_ID_PREFIX}{name}{where.key_hash}", actions, "*", conditions)
        statement["Principal"] = {"AWS": "*"}
        statements.append(statement)
    statements += addonBucketAccess.key_statements(
        deployment.addon_contributions, partition=deployment.partition, account_id=deployment.account_id,
        stack_name=deployment.stack_name, name_pattern=_name_pattern(deployment),
        via_service=via_service_name(where.region), key_hash=where.key_hash)
    return statements


def cors_rule(row: Dict[str, Any], deployment: AccessPolicyDeployment) -> Optional[Dict[str, Any]]:
    """The CORS rule the web app needs, or None for a deployment with no web app."""
    if not deployment.web_origin:
        return None
    where = _location(row, deployment)
    return {"ID": f"{STATEMENT_ID_PREFIX}WebApp{where.deployment_hash}",
            "AllowedOrigins": [deployment.web_origin],
            "AllowedMethods": list(CORS_METHODS),
            "AllowedHeaders": ["*"],
            "ExposeHeaders": list(CORS_EXPOSE_HEADERS),
            "MaxAgeSeconds": CORS_MAX_AGE_SECONDS}


def compact_size(document: Any) -> int:
    return len(json.dumps(document, separators=(",", ":")).encode("utf-8"))


def generate_access_policy(row: Dict[str, Any], deployment: AccessPolicyDeployment) -> Dict[str, Any]:
    """The whole answer of `GET /buckets/{bucketId}/accessPolicy` for one registration (a dict in the shape of
    models.buckets.BucketAccessPolicyModel)."""
    check_deployment(deployment)
    where = _location(row, deployment)
    policy = {"Version": "2012-10-17", "Statement": bucket_policy_statements(row, deployment)}
    size = compact_size(policy)
    fits = size <= BUCKET_POLICY_SIZE_LIMIT_BYTES
    names = {"bucket": where.bucket, "account": deployment.account_id}
    notes: List[str] = [NOTE_PRECREATED if deployment.precreated_roles
                        else (NOTE_NO_ROLE_PREFIX if not deployment.role_name_prefix else "")]
    notes += [NOTE_UPLOADS]
    if where.prefix:
        notes.append(NOTE_HEAD_BUCKET)
    if not deployment.validation_role_arn:
        notes.append(NOTE_NO_VALIDATION_ROLE)
    if deployment.additional_statement_omitted:
        notes.append(NOTE_ADDITIONAL_OMITTED)
    if not fits:
        notes.append(NOTE_TOO_LARGE)
    notes.append(NOTE_REMOVE)
    rule = cors_rule(row, deployment)
    key_statements = key_policy_statements(row, deployment)
    if key_statements:
        notes.append(NOTE_REMOVE_KEY)
    if deployment.addon_contributions:
        notes.append(NOTE_ADDON_LANE)
    return {
        "bucketId": str(row.get("bucketId") or ""),
        "bucketName": where.bucket,
        "baseAssetsPrefix": where.prefix or "/",
        "bucketRegion": where.region,
        "statementIdPrefix": STATEMENT_ID_PREFIX,
        "bucketPolicy": policy,
        "bucketPolicyStatementIds": [statement["Sid"] for statement in policy["Statement"]],
        "bucketPolicySizeBytes": size,
        "bucketPolicySizeLimitBytes": BUCKET_POLICY_SIZE_LIMIT_BYTES,
        "bucketPolicyFits": fits,
        "bucketPolicySteps": [step.format(**names) for step in BUCKET_POLICY_STEPS],
        "keyPolicyStatements": key_statements,
        "keyPolicySteps": ([step.format(key=where.kms_key_arn, region=where.region) for step in KEY_POLICY_STEPS]
                           if key_statements else []),
        "eventBridge": {"notificationConfigurationEntry": {"EventBridgeConfiguration": {}},
                        "steps": [step.format(**names) for step in EVENTBRIDGE_STEPS]},
        "cors": {"corsRule": rule,
                 "steps": [step.format(**names) for step in CORS_STEPS] if rule else [CORS_NO_WEB]},
        "notes": [note for note in notes if note],
    }


#######################
# Comparing a bucket policy (validation check 12)
#######################

def _as_sorted(value: Any) -> Any:
    if isinstance(value, list):
        items = [_as_sorted(item) for item in value]
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
    if isinstance(value, dict):
        return {key: _as_sorted(item) for key, item in value.items()}
    return value


def _normalized(statement: Any) -> Optional[str]:
    """A statement in a form that ignores its Sid, list order and the single-value-or-list spelling S3 and
    the console use interchangeably; `Principal "*"` equals `{"AWS": "*"}`."""
    if not isinstance(statement, dict):
        return None

    def as_list(value):
        return value if isinstance(value, list) else ([] if value is None else [value])

    principal = statement.get("Principal")
    if principal == "*":
        principal = {"AWS": "*"}
    if isinstance(principal, dict):
        principal = {key: as_list(value) for key, value in principal.items()}
    conditions = {}
    for operator, keys in (statement.get("Condition") or {}).items():
        if isinstance(keys, dict):
            conditions[operator] = {key: as_list(value) for key, value in keys.items()}
    shape = {"Effect": statement.get("Effect"), "Principal": principal,
             "Action": as_list(statement.get("Action")), "NotAction": as_list(statement.get("NotAction")),
             "Resource": as_list(statement.get("Resource")), "NotResource": as_list(statement.get("NotResource")),
             "Condition": conditions}
    return json.dumps(_as_sorted(shape), sort_keys=True)


def missing_statements(policy_text: str, expected: List[Dict[str, Any]]) -> List[str]:
    """The Sids of the generated statements a bucket policy does not hold (any statement equal to one, its
    own Sid aside, holds it). Every Sid when the text is not a policy document."""
    try:
        document = json.loads(policy_text or "")
    except ValueError:
        return [statement["Sid"] for statement in expected]
    held = document.get("Statement") if isinstance(document, dict) else None
    if isinstance(held, dict):
        held = [held]
    present = {_normalized(statement) for statement in held or []}
    return [statement["Sid"] for statement in expected if _normalized(statement) not in present]
