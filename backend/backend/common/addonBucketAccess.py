# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The add-on lane of the generated access of a bucket registered at run time (#3315).

Core grants the roles of a deployment read and write on a run-time bucket through two principal tags
(``common/bucketAccessPolicy.py``). An add-on that needs a narrower grant of its own, for example write access
to one folder of each registered prefix, contributes it here instead of widening those tags. A contribution is
declarative data. The deployment lists the contributions of the add-ons it builds in the
``addonContributions`` member of the access policy context (``infra/common/addonRuntimeBucketAccess.ts``,
``RUNTIME_BUCKET_ADDON_CONTRIBUTIONS``), so core names no add-on, an add-on that is off contributes nothing, and a
deployment without one generates exactly the statements it generated before the lane existed.

Every statement a contribution produces is built here, never copied from the context:
- the principal conditions are core's (account, stack tag, a contribution tag with its values, the role ARN
  pattern), so a contribution cannot admit a principal core would not;
- the actions come from the allow lists below (no wildcard but ``kms:GenerateDataKey*``);
- the resource is the registration's own prefix followed by the contributed suffix, which must hold a literal
  path segment, so a suffix cannot widen a grant to the whole prefix;
- the ``s3:x-amz-acl`` condition (``bucket-owner-full-control``) goes only on statements whose actions all
  support it (``s3:PutObject``, ``s3:PutObjectAcl``), so ``s3:DeleteObjectVersion`` and
  ``s3:AbortMultipartUpload`` are separate statements without it.
Sids are ``Vams<Id><Name><hash>``, so the statement-id prefix of core holds.
"""

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Tuple

STATEMENT_ID_PREFIX = "Vams"
# Core's own principal tags and the stack tag: a contribution brings its own key.
CORE_TAG_KEYS = frozenset({"vams:stackname", "vams:assetBucketsRead", "vams:assetBucketsWrite"})

OBJECT_ACTIONS = frozenset({
    "s3:AbortMultipartUpload", "s3:DeleteObject", "s3:DeleteObjectVersion", "s3:GetObject", "s3:GetObjectVersion",
    "s3:ListMultipartUploadParts", "s3:PutObject", "s3:PutObjectAcl", "s3:PutObjectTagging",
})
BUCKET_ACTIONS = frozenset({
    "s3:GetBucketLocation", "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration",
})
KEY_ACTIONS = frozenset({"kms:Decrypt", "kms:GenerateDataKey*"})
# The actions the s3:x-amz-acl condition key applies to (Service Authorization Reference).
ACL_ACTIONS = frozenset({"s3:PutObject", "s3:PutObjectAcl"})
BUCKET_OWNER_FULL_CONTROL = "bucket-owner-full-control"

_ID = re.compile(r"^[A-Z][A-Za-z0-9]{1,23}$")
_NAME = re.compile(r"^[A-Z][A-Za-z0-9]{1,23}$")
_TAG_KEY = re.compile(r"^vams:[A-Za-z][A-Za-z0-9]{1,63}$")
_TAG_VALUE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_SUFFIX = re.compile(r"^[A-Za-z0-9*_.-]+(/[A-Za-z0-9*_.-]+)*/?\*?$")
_LITERAL_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")


class AddonLaneError(ValueError):
    """A contribution that no policy may hold (the caller turns it into an AccessPolicyError)."""


@dataclass(frozen=True)
class ObjectStatement:
    name: str
    tag_values: Tuple[str, ...]
    actions: Tuple[str, ...]
    resource_suffixes: Tuple[str, ...]
    require_bucket_owner_full_control: bool


@dataclass(frozen=True)
class BucketStatement:
    name: str
    tag_values: Tuple[str, ...]
    actions: Tuple[str, ...]


@dataclass(frozen=True)
class KeyStatement:
    name: str
    tag_values: Tuple[str, ...]
    actions: Tuple[str, ...]


@dataclass(frozen=True)
class Contribution:
    id: str
    tag_key: str
    object_statements: Tuple[ObjectStatement, ...] = ()
    bucket_statements: Tuple[BucketStatement, ...] = ()
    key_statements: Tuple[KeyStatement, ...] = ()


def _list(value: Any, what: str) -> List[Any]:
    if not isinstance(value, list) or not value:
        raise AddonLaneError(f"{what} is not a non-empty list")
    return value


def _strings(value: Any, what: str, pattern=None, allowed: Iterable[str] = None) -> Tuple[str, ...]:
    out = []
    for item in _list(value, what):
        if not isinstance(item, str) or (pattern and not pattern.match(item)) or \
                (allowed is not None and item not in allowed):
            raise AddonLaneError(f"{what} holds a value no policy may hold")
        out.append(item)
    return tuple(sorted(set(out)))


def _name(item: Dict[str, Any]) -> str:
    name = item.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise AddonLaneError("a statement name is not a Sid part")
    return name


def _suffix(value: Any) -> str:
    if not isinstance(value, str) or not _SUFFIX.match(value) or ".." in value:
        raise AddonLaneError("a resource suffix cannot go into a policy")
    # A suffix that is only wildcards would grant the whole registration prefix.
    segments = [segment for segment in value.split("/") if segment.rstrip("*")]
    if not any(_LITERAL_SEGMENT.match(segment.rstrip("*")) for segment in segments):
        raise AddonLaneError("a resource suffix names no literal folder")
    return value


def parse_contributions(raw: Any) -> Tuple[Contribution, ...]:
    """The contributions of the context's ``addonContributions`` (a missing or empty value is none); raises
    `AddonLaneError` for a value no policy may hold."""
    if raw is None or raw == []:
        return ()
    if not isinstance(raw, list):
        raise AddonLaneError("the add-on contributions are not a list")
    contributions: List[Contribution] = []
    sids = set()
    ids = set()
    for item in raw:
        if not isinstance(item, dict):
            raise AddonLaneError("a contribution is not an object")
        cid, tag_key = item.get("id"), item.get("tagKey")
        if not isinstance(cid, str) or not _ID.match(cid) or cid in ids:
            raise AddonLaneError("a contribution id is not a Sid part, or is repeated")
        ids.add(cid)
        if not isinstance(tag_key, str) or not _TAG_KEY.match(tag_key) or tag_key in CORE_TAG_KEYS:
            raise AddonLaneError("a contribution tag key is not an add-on vams: tag key")
        objects, buckets, keys = [], [], []
        for entry in item.get("objectStatements") or []:
            actions = _strings(entry.get("actions"), "object actions", allowed=OBJECT_ACTIONS)
            acl = entry.get("requireBucketOwnerFullControl") is True
            if acl and not set(actions) <= ACL_ACTIONS:
                raise AddonLaneError("the ACL condition is on an action that does not support it")
            objects.append(ObjectStatement(
                _name(entry), _strings(entry.get("tagValues"), "tag values", _TAG_VALUE), actions,
                tuple(sorted({_suffix(s) for s in _list(entry.get("resourceSuffixes"), "resource suffixes")})),
                acl))
        for entry in item.get("bucketStatements") or []:
            buckets.append(BucketStatement(
                _name(entry), _strings(entry.get("tagValues"), "tag values", _TAG_VALUE),
                _strings(entry.get("actions"), "bucket actions", allowed=BUCKET_ACTIONS)))
        for entry in item.get("keyStatements") or []:
            keys.append(KeyStatement(
                _name(entry), _strings(entry.get("tagValues"), "tag values", _TAG_VALUE),
                _strings(entry.get("actions"), "key actions", allowed=KEY_ACTIONS)))
        for kind, group in (("", (*objects, *buckets)), ("Key", keys)):
            for statement in group:
                sid = f"{kind}{cid}{statement.name}"
                if sid in sids:
                    raise AddonLaneError("a statement name is repeated")
                sids.add(sid)
        contributions.append(Contribution(cid, tag_key, tuple(objects), tuple(buckets), tuple(keys)))
    return tuple(contributions)


def _tag_condition(tag_key: str, values: Tuple[str, ...]) -> Any:
    return values[0] if len(values) == 1 else list(values)


def _conditions(account_id: str, stack_name: str, name_pattern: str, partition: str, tag_key: str,
                values: Tuple[str, ...]) -> Dict[str, Dict[str, Any]]:
    return {
        "StringEquals": {
            "aws:PrincipalAccount": account_id,
            "aws:PrincipalTag/vams:stackname": stack_name,
            f"aws:PrincipalTag/{tag_key}": _tag_condition(tag_key, values),
        },
        "ArnLike": {"aws:PrincipalArn": f"arn:{partition}:iam::{account_id}:role/{name_pattern}"},
    }


def _allow(sid: str, actions: Tuple[str, ...], resource: Any, conditions: Dict[str, Any]) -> Dict[str, Any]:
    return {"Sid": sid, "Effect": "Allow", "Principal": "*",
            "Action": actions[0] if len(actions) == 1 else list(actions),
            "Resource": resource, "Condition": conditions}


def bucket_statements(contributions: Tuple[Contribution, ...], *, partition: str, account_id: str,
                      stack_name: str, name_pattern: str, bucket_arn: str, prefix: str,
                      location_hash: str, deployment_hash: str) -> List[Dict[str, Any]]:
    """The bucket policy statements the contributions add for one registration (the object statements are
    per registration prefix, the bucket statements per bucket)."""
    out: List[Dict[str, Any]] = []
    for contribution in contributions:
        for entry in contribution.object_statements:
            conditions = _conditions(account_id, stack_name, name_pattern, partition, contribution.tag_key,
                                     entry.tag_values)
            if entry.require_bucket_owner_full_control:
                conditions["StringEquals"]["s3:x-amz-acl"] = BUCKET_OWNER_FULL_CONTROL
            resources = [f"{bucket_arn}/{prefix}{suffix}" for suffix in entry.resource_suffixes]
            out.append(_allow(f"{STATEMENT_ID_PREFIX}{contribution.id}{entry.name}{location_hash}", entry.actions,
                              resources[0] if len(resources) == 1 else resources, conditions))
        for entry in contribution.bucket_statements:
            out.append(_allow(f"{STATEMENT_ID_PREFIX}{contribution.id}{entry.name}{deployment_hash}",
                              entry.actions, bucket_arn,
                              _conditions(account_id, stack_name, name_pattern, partition, contribution.tag_key,
                                          entry.tag_values)))
    return out


def key_statements(contributions: Tuple[Contribution, ...], *, partition: str, account_id: str,
                   stack_name: str, name_pattern: str, via_service: str, key_hash: str) -> List[Dict[str, Any]]:
    """The key policy statements the contributions add for a registration with a key (shared, Sids included,
    by every registration of the deployment on the key, like core's pair)."""
    out: List[Dict[str, Any]] = []
    for contribution in contributions:
        for entry in contribution.key_statements:
            conditions = _conditions(account_id, stack_name, name_pattern, partition, contribution.tag_key,
                                     entry.tag_values)
            conditions["StringEquals"] = {"kms:CallerAccount": account_id, "kms:ViaService": via_service,
                                          **conditions["StringEquals"]}
            statement = _allow(f"{STATEMENT_ID_PREFIX}Key{contribution.id}{entry.name}{key_hash}", entry.actions,
                               "*", conditions)
            statement["Principal"] = {"AWS": "*"}
            out.append(statement)
    return out
