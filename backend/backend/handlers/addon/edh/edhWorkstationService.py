# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""EDH workstation and catalog routes for VAMS users.

Serves ``/addon/edh/workstations*`` and ``/addon/edh/catalog/*``. A workstation is an EDH DCV
desktop launched on the caller's behalf under the EDH root key, with the caller relayed as an
opaque ``edhUid``. A launch names an image of EDH's dcv catalog, whose OS family is the catalog's
(the body's value is checked against it, never trusted). Every launch is recorded in the session
table before the launch worker is handed the EDH calls: the row is the idempotency key for a repeated
create, the owner record every ``{sessionId}`` route is checked against, and the state the list route
overlays EDH's live view onto.
"""

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import ClientError
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.apiRoutes import (
    API_EDH_CATALOG_CAPACITY_RESERVATIONS,
    API_EDH_CATALOG_IMAGES,
    API_EDH_CATALOG_INSTANCE_TYPES,
    API_EDH_CATALOG_LEASE,
    API_EDH_WORKSTATION,
    API_EDH_WORKSTATION_CONNECT,
    API_EDH_WORKSTATION_RENEW,
    API_EDH_WORKSTATION_START,
    API_EDH_WORKSTATION_STOP,
    API_EDH_WORKSTATION_OS_SIGN_IN,
    API_EDH_WORKSTATIONS,
)
from common.addonResourceNames import AddonResourceKeys
from common.resourceNames import get_table_name
from common.validators import validate
from handlers.authz import CasbinEnforcer
from handlers.auth import AUTH_METHOD_API_KEY, request_to_claims
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler, log_actions, log_authorization
from .common.edhAudit import records_route_action
from models.common import (
    APIGatewayProxyResponseV2, internal_error, success,
    validation_error, general_error, authorization_error,
    VAMSGeneralErrorResponse, validation_error_message,
)
from models.addon.edh import (
    ARCHITECTURE_FAMILIES, EDH_OS_FAMILIES, edh_instance_type_pattern,
    CatalogCapacityReservationViewModel, CatalogInstanceTypeModel,
    CreateWorkstationRequestModel, WorkstationRecordModel, ConnectResponseModel,
    OsSignInResponseModel, OS_SIGN_IN_DESKTOP_PASSWORD, OS_SIGN_IN_DIRECTORY_PASSWORD, OS_SIGN_IN_NONE,
)
from .common.edhClient import (
    EDH_PROFILE_ROUTES,
    EDH_ROUTE_DESKTOPS_DELETE,
    EDH_ROUTE_DESKTOPS_LIST,
    EDH_ROUTE_DESKTOPS_SESSION_STATE,
    EDH_ROUTE_DESKTOPS_STOP,
    EDH_SESSION_ID_FIELD,
    EDH_SESSION_OWNER_FIELD,
    EDH_SOFTWARE_STACK_ID_FIELD,
    EDH_SOFTWARE_STACK_ROUTES,
    START_IN_PROGRESS_FIELD,
    EdhClient, EdhError, EdhNotFoundError, EdhOutcomeUnknownError,
    map_edh_error_to_response,
)
from .common.edhCatalogFields import (
    EDH_STACK_RECORD_FIELD_ARCHITECTURE, IMAGE_KIND_VDI, OS_FAMILY_WINDOWS, os_family_from_base_os,
    stack_architecture,
)
from .common.edhIdentity import SYSTEM_USER_ID, edh_uid_for
from .common import edhAmiRecipeStore as recipe_store
from .common.edhAmiRecipeStore import latest_available_versions
from .common import edhCapacityReservations as reservations
from .common import edhSessionBootstrap as bootstrap
from .common.edhLeasePolicy import (
    LeaseValidationError, compute_expiry, parse_iso, read_lease_policy, resolve_launch_lease,
)
from .common.edhSessionState import (
    CAPACITY_RESERVATION_FALLBACK_FULL,
    CAPACITY_RESERVATION_FALLBACK_REASON_FIELD,
    CREDENTIAL_CLAIM_SECONDS,
    EDH_CONNECTION_STRING_FIELD,
    EDH_SESSION_STATE_FIELD,
    EDH_SESSION_STATE_STOPPED,
    EXPIRES_AT_FIELD,
    ACTIVITY_FIELD,
    ACTIVITY_STARTING,
    CONNECTION_CHECKED_AT_FIELD, CONNECTION_UNAVAILABLE_DESKTOP_ERROR, CONNECTION_UNAVAILABLE_DISPLAY_SESSION_ENDED,
    CONNECTION_UNAVAILABLE_REASON_FIELD, DESKTOP_ERROR_MESSAGE,
    DISPLAY_SESSION_ENDED_MESSAGE,
    LAST_ERROR_LAUNCH_STALLED,
    LAST_ERROR_LEASE_EXPIRED,
    LAST_ERROR_RESERVATION_FULL,
    START_ACCEPTED_FIELD, START_IN_PROGRESS_SECONDS, STATE_ACTIVE, STATE_CREATING, STATE_DELETED, STATE_ORPHANED,
    STATE_STOPPED, STOP_REQUESTED_FIELD, WORKER_ACTION_START, WORKER_PAYLOAD_KEYS,
    capacity_reservation_fallback_reason, capacity_reservation_named, connection_check_applies,
    connection_checks_due, connection_unavailable_reason,
    credential_claim_stamp, deleted_row_expiry,
    edh_failure_attributes, edh_failure_read_due, instance_state_reason,
    launch_image_snapshot, observed_row_attributes, orphaned_last_error, session_row_live, start_accepted_cleared,
    start_in_progress, start_return_attributes, start_returned_to_stopped, start_stall_cleared, start_stamp,
    start_stamp_cleared, state_for_edh_session_state,
    workstation_activity, workstation_image,
)

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
lambda_client = boto3.client('lambda', config=retry_config)
# Amazon EC2 in the Lambda's own Region, where EDH launches the desktops: the instance-type facts the catalog shows,
# and why EC2 returned a started desktop's instance to stopped.
ec2 = boto3.client('ec2', config=retry_config)
logger = safeLogger(service_name="EdhWorkstationService")

claims_and_roles = {}
# The monotonic instant the current request's Lambda times out at; None when the runtime reports none.
request_deadline = None
# EC2's facts per instance type, read at most once per INSTANCE_TYPE_FACTS_CACHE_SECONDS in a container: instance type
# -> (the monotonic instant of the read, the facts, or None for a type EC2 does not offer in the Region).
_instance_type_facts_cache = {}

# Casbin object types enforced by this handler.
WORKSTATION_OBJECT_TYPE = "edhWorkstation"
IMAGE_OBJECT_TYPE = "edhImage"
CAPACITY_RESERVATION_OBJECT_TYPE = "edhCapacityReservation"

# The answers of a launch that names a capacity reservation, in the order its checks run.
RESERVATION_NOT_REGISTERED_MESSAGE = "capacityReservationId is not registered"
# A role that may see the reservation (Tier-2 GET) but not launch into it (POST) is told so; one that may not
# even see it gets the generic refusal, which does not disclose the reservation.
RESERVATION_NOT_PERMITTED_MESSAGE = "Your role may view this capacity reservation but not launch into it"
RESERVATION_NOT_PERMITTED_CODE = "RESERVATION_NOT_PERMITTED"
RESERVATION_READ_FAILED_MESSAGE = "The capacity reservation could not be read; try again"
RESERVATION_NOT_ACTIVE_MESSAGE = "The capacity reservation is not active"
RESERVATION_NO_SUBNET_MESSAGE = ("The capacity reservation's Availability Zone ({zone}) has no EDH private subnet; "
                                 "choose another reservation or On-demand")
RESERVATION_INSTANCE_TYPE_MESSAGE = "instanceType does not match the capacity reservation"
RESERVATION_PLATFORM_MESSAGE = "The capacity reservation's platform does not match the image"
RESERVATION_FULL_MESSAGE = "The capacity reservation has no free capacity"
INSTANCE_TYPE_QUERY_PATTERN = re.compile(edh_instance_type_pattern)

# Session table indexes.
SESSION_UUID_INDEX = "sessionUuidIndex"
USER_ID_INDEX = "userIdIndex"

# A CREATING row without a session whose last write is older than this is out of the launch
# worker's hands (its asynchronous retries have expired) and may be deleted without EDH.
CREATING_DELETE_GRACE_MINUTES = 15

# EDH response fields read from desktop, software-stack and profile records. The desktop fields are
# the client's and the shared session-state module's constants, and the stack architecture is the
# field edhCatalogFields' record reader reads, which the admin image listing shares; the other stack
# and the profile fields are read by this handler only.
EDH_FIELD_SESSION_UUID = EDH_SESSION_ID_FIELD
EDH_FIELD_SESSION_STATE = EDH_SESSION_STATE_FIELD
EDH_FIELD_SESSION_OWNER = EDH_SESSION_OWNER_FIELD
EDH_FIELD_CONNECTION_STRING = EDH_CONNECTION_STRING_FIELD
EDH_FIELD_STACK_ID = EDH_SOFTWARE_STACK_ID_FIELD
EDH_FIELD_STACK_NAME = "stack_name"
EDH_FIELD_STACK_BASE_OS = "ami_base_os"
EDH_FIELD_STACK_OS_FAMILY = "os_family"
EDH_FIELD_STACK_ROOT_SIZE = "ami_root_disk_size"
EDH_FIELD_STACK_DESCRIPTION = "description"
EDH_FIELD_STACK_ARCHITECTURE = EDH_STACK_RECORD_FIELD_ARCHITECTURE
EDH_FIELD_STACK_PROFILE = "profile"
EDH_FIELD_PROFILE_ID = "id"
EDH_FIELD_PROFILE_INSTANCE_TYPES = "allowed_instance_types"

# A catalog image an AVAILABLE AMI recipe build registered, and every other image, in list order.
CATEGORY_AMI_RECIPE = "amiRecipe"
CATEGORY_BASELINE = "baseline"
CATEGORY_ORDER = (CATEGORY_AMI_RECIPE, CATEGORY_BASELINE)
# The recipe field, and the catalog item field, naming the instance types a recipe image is offered on.
RECIPE_FIELD_LAUNCH_INSTANCE_TYPES = "launchInstanceTypes"
# The catalog image field naming the instance type a launch of the image starts with: the first of its recipe's
# launch instance types that a launch of the image accepts.
CATALOG_FIELD_DEFAULT_INSTANCE_TYPE = "defaultInstanceType"

# EC2's DescribeInstanceTypes: the most instance types one call names and one page answers, how long a container
# keeps what it read for a type, and MiB per GiB for the sizes EC2 states in MiB.
DESCRIBE_INSTANCE_TYPES_PER_CALL = 100
INSTANCE_TYPE_FACTS_CACHE_SECONDS = 3600
MIB_PER_GIB = 1024

# The Windows sign-in of a desktop as EDH lists it: the account's password, a credential this handler's desktop
# sign-in alone reads, and the query field of the connection string that names the account.
EDH_FIELD_LOCAL_ADMIN_PASSWORD = "session_local_admin_password"  # pragma: allowlist secret - field name, the EDH field the value goes in
WINDOWS_USERNAME_QUERY_FIELD = "username"

# The HTTP verb and EDH route behind each client wrapper this Lambda calls, recorded on the edhProxy
# audit trail. The routes are the client's constants; the verbs mirror the wrapper bodies. The
# launch's EDH calls are made and labelled by the launch worker.
EDH_AUDIT_ROUTES = {
    "get_desktop_states": ("GET", EDH_ROUTE_DESKTOPS_SESSION_STATE),
    "get_desktop_connection": ("GET", EDH_ROUTE_DESKTOPS_LIST),
    "get_desktop_failure": ("GET", EDH_ROUTE_DESKTOPS_LIST),
    "stop_desktop": ("PUT", EDH_ROUTE_DESKTOPS_STOP),
    "delete_desktop": ("DELETE", EDH_ROUTE_DESKTOPS_DELETE),
    "list_software_stacks": ("GET", EDH_SOFTWARE_STACK_ROUTES["dcv"]),
    "list_profiles": ("GET", EDH_PROFILE_ROUTES["dcv"]),
}
# The edhProxy operation of the read of the reason EDH recorded for a failed launch, which the list and get
# routes make for a row that is or becomes ORPHANED.
LAUNCH_FAILURE_OPERATION = "workstationLaunchFailure"
# Launch, start and renew response field naming the session-bootstrap outcome beside the record.
RESPONSE_FIELD_SESSION_BOOTSTRAP = "sessionBootstrap"

# What a mint-carrying route still does once the session mint returns, and so what the mint may not spend
# of the Lambda's remaining time: the launch hand-over, the row write and the response (create); the row
# write, the hand-over of the start to the launch worker and the response (start; EDH's start, the secret
# binding and the key cleanup run in the worker); the row settle, the secret write, the claim release and the
# response (renew).
MINT_RESERVE_SECONDS_CREATE = 3.0
MINT_RESERVE_SECONDS_START = 3.0
MINT_RESERVE_SECONDS_RENEW = 3.0


def _parse_allowed_instance_types(raw):
    """The deployment allow-list as a tuple of instance types; an empty array means unfiltered."""
    parsed = json.loads(raw)
    if not isinstance(parsed, list) or not all(isinstance(item, str) and item for item in parsed):
        raise ValueError("EDH_ALLOWED_INSTANCE_TYPES must be a JSON array of instance type strings")
    return tuple(parsed)


try:
    edh_session_table_name = get_table_name(AddonResourceKeys.EDH_SESSION_STORAGE_TABLE)
    allowed_instance_types = _parse_allowed_instance_types(os.environ["EDH_ALLOWED_INSTANCE_TYPES"])
    vdi_profile_id = int(os.environ["EDH_VDI_PROFILE_ID"])
    launch_worker_function_name = os.environ["EDH_LAUNCH_WORKER_FUNCTION_NAME"]
    ami_builds_enabled = os.environ["EDH_AMI_BUILDS_ENABLED"] == "true"
except Exception as e:
    logger.exception("Failed loading resource names and configuration")
    raise e

edh_session_table = dynamodb.Table(edh_session_table_name)


# ---------------------------------------------------------------------------
# Caller identity and authorization
# ---------------------------------------------------------------------------
def _requesting_user_id():
    """The authenticated user the request is acting as."""
    return claims_and_roles['tokens'][0] if claims_and_roles.get('tokens') else None


def _caller_edh_uid():
    """The EDH principal for the caller, derived from the token and never from the request."""
    return edh_uid_for(_requesting_user_id())


def _enforcer():
    return CasbinEnforcer(claims_and_roles)


def _workstation_auth_object(image_id, os_family, instance_type):
    """The edhWorkstation enforcement dict: exactly the matrix fields, as strings."""
    return {
        "object__type": WORKSTATION_OBJECT_TYPE,
        "edhImageId": str(image_id),
        "edhOsFamily": str(os_family),
        "edhInstanceType": str(instance_type),
    }


def _image_auth_object(image_id, stack_name, os_family):
    """The edhImage enforcement dict for a catalog image: exactly the matrix fields, as strings. The stack id
    and name are the image's own; ``edhRecipeId`` names an AMI recipe and is empty here."""
    return {
        "object__type": IMAGE_OBJECT_TYPE,
        "edhImageId": str(image_id),
        "edhStackName": str(stack_name if stack_name is not None else ""),
        "edhRecipeId": "",
        "edhOsFamily": str(os_family),
    }


def _reservation_auth_object(capacity_reservation_id):
    """The edhCapacityReservation enforcement dict: exactly the matrix field, as a string."""
    return {
        "object__type": CAPACITY_RESERVATION_OBJECT_TYPE,
        "edhCapacityReservationId": str(capacity_reservation_id),
    }


def _stack_os_family(stack):
    """The OS family of a dcv software stack: EDH's own classification when the record carries one,
    else the family its base OS implies, else None."""
    os_family = stack.get(EDH_FIELD_STACK_OS_FAMILY)
    if os_family:
        return str(os_family).lower()
    base_os = stack.get(EDH_FIELD_STACK_BASE_OS)
    return os_family_from_base_os(base_os) if base_os else None


def _stack_root_size(stack):
    """The root disk size, in GB, EDH registered for a dcv software stack when it is a positive whole number,
    else None: a launch is never held to a size the record does not state plainly."""
    size = stack.get(EDH_FIELD_STACK_ROOT_SIZE)
    if isinstance(size, bool):
        return None
    if isinstance(size, str):
        size = size.strip()
        size = int(size) if size.isdecimal() else None
    elif isinstance(size, float):
        size = int(size) if size.is_integer() else None
    elif not isinstance(size, int):
        return None
    return size if size is not None and size > 0 else None


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _request_deadline(context):
    """The monotonic instant the Lambda times out at, from the runtime context; None when it reports none."""
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    if not callable(remaining):
        return None
    try:
        millis = remaining()
    except Exception:
        return None
    if isinstance(millis, bool) or not isinstance(millis, (int, float)):
        return None
    return time.monotonic() + millis / 1000.0


def _bootstrap_deadline(reserve_seconds):
    """The instant a session-bootstrap step -- the mint, or the start's key cleanup -- must be done by on
    this request: the Lambda's deadline less what the route still does after the step. None hands the
    bootstrap module its own budget."""
    return None if request_deadline is None else request_deadline - reserve_seconds


# ---------------------------------------------------------------------------
# EDH calls
# ---------------------------------------------------------------------------
def _call_edh(event, client, wrapper, operation, edh_uid, *args):
    """One EDH call through a client wrapper, audited as edhProxy after it returns or raises.

    ``args`` are the wrapper's own arguments; ``edh_uid`` is the principal recorded on the audit
    record. Any exception the wrapper raises is recorded by its type name and re-raised: a typed EDH
    error for the caller to map, anything else for the handler's internal-error response.
    """
    edh_method, edh_route = EDH_AUDIT_ROUTES[wrapper]
    audit = {
        "operation": operation,
        "edhUid": edh_uid,
        "edhMethod": edh_method,
        "edhRoute": edh_route,
    }
    call = getattr(client, wrapper)
    try:
        result = call(*args)
    except Exception as err:
        log_actions(event, "edhProxy", {**audit, "edhStatus": type(err).__name__}, outcome="failed")
        raise
    log_actions(event, "edhProxy", {**audit, "edhStatus": "ok"})
    return result


# ---------------------------------------------------------------------------
# Session table access
# ---------------------------------------------------------------------------
def _query_to_exhaustion(**query_kwargs):
    """Every item of a session-table query, paging on key PRESENCE."""
    rows = []
    while True:
        response = edh_session_table.query(**query_kwargs)
        rows.extend(response.get('Items', []))
        if 'LastEvaluatedKey' not in response:
            break
        query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
    return rows


def _rows_for_user(user_id):
    return _query_to_exhaustion(
        IndexName=USER_ID_INDEX,
        KeyConditionExpression=Key('userId').eq(user_id),
    )


def _row_for_identifier(identifier):
    """The session row a {sessionId} route addresses: by EDH session id first, else by the bootstrap id,
    which addresses the row for its whole life -- before EDH assigns the session id and after it. A caller
    acts on the row's own session id once it has one (``_owned_and_authorized``), never on the bootstrap id
    it was addressed by. The row is read consistently from the table, since the index lags the writes a
    concurrent start or launch makes and a stop or delete takes back the credential the row holds."""
    rows = _query_to_exhaustion(
        IndexName=SESSION_UUID_INDEX,
        KeyConditionExpression=Key('sessionId').eq(identifier),
    )
    if rows:
        return edh_session_table.get_item(Key={'bootstrapId': rows[0]['bootstrapId']},
                                          ConsistentRead=True).get('Item')
    return edh_session_table.get_item(Key={'bootstrapId': identifier}, ConsistentRead=True).get('Item')


def _row_write(row, attributes, touch=True):
    """The update_item arguments that SET ``attributes`` (plus updatedAt, added to them unless ``touch`` is off)
    on the row."""
    if touch:
        attributes['updatedAt'] = _utc_now()
    keys = list(attributes)
    return {
        'Key': {'bootstrapId': row['bootstrapId']},
        'UpdateExpression': "SET " + ", ".join(f"#a{i} = :v{i}" for i in range(len(keys))),
        'ExpressionAttributeNames': {f"#a{i}": key for i, key in enumerate(keys)},
        'ExpressionAttributeValues': {f":v{i}": attributes[key] for i, key in enumerate(keys)},
    }


def _update_row(row, **attributes):
    """Persist ``attributes`` (plus updatedAt) onto the row and mirror them into ``row``."""
    edh_session_table.update_item(**_row_write(row, attributes))
    row.update(attributes)
    return row


def _update_row_from_image(row, **attributes):
    """Persist ``attributes`` as _update_row does and bring ``row`` to the item the write left, so what
    follows acts on the credential the row holds now rather than on the one it was read with."""
    response = edh_session_table.update_item(**_row_write(row, attributes), ReturnValues='ALL_NEW')
    row.update(attributes)
    row.update(response.get('Attributes') or {})
    return row


def _stored_row(row):
    """The row as the table holds it now, read consistently; None once it is gone."""
    return edh_session_table.get_item(Key={'bootstrapId': row['bootstrapId']}, ConsistentRead=True).get('Item')


def _update_live_row(row, *, touch=True, **attributes):
    """Persist ``attributes`` as _update_row does, provided the row still exists and is not DELETED, and
    answer whether they landed. A row deleted since it was read is terminal and is not written over. With
    ``touch`` off the row's updatedAt is left as it is."""
    write = _row_write(row, attributes, touch)
    names = write['ExpressionAttributeNames']
    # The state the write sets, if it sets one, is named once: the condition reads it under the same name.
    state = next((placeholder for placeholder, key in names.items() if key == 'state'), '#state')
    names[state] = 'state'
    write['ConditionExpression'] = f"attribute_exists(bootstrapId) AND {state} <> :deleted"
    write['ExpressionAttributeValues'][':deleted'] = STATE_DELETED
    try:
        edh_session_table.update_item(**write)
    except ClientError as err:
        if err.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
            raise
        return False
    row.update(attributes)
    return True


def _record(row, labels=None, images=None):
    """The API shape of a session row, with the registry label of the capacity reservation it names joined in
    (``capacity_reservation_named``: the one it was sent with, else the one a fallback asked for): from ``labels``
    (id -> label) when the caller read them, else read for the row's own reservation (a row without one reads
    nothing); ``activity`` derived from the row as it is now, never the stored mark; ``connectionUnavailableReason``
    only while the row is ACTIVE, running and not connectable (``connection_unavailable_reason``); and the
    image fields (``workstation_image``) from ``images`` -- the recipe builds by EDH stack id and each recipe's
    newest AVAILABLE version -- when the caller read them, else read for this row."""
    capacity_reservation_id = capacity_reservation_named(row)
    label = None
    if capacity_reservation_id:
        if labels is None:
            labels = reservations.labels_for([capacity_reservation_id])
        label = labels.get(capacity_reservation_id)
    if images is None:
        images = _registered_recipe_builds("workstation recorded with the image its row stored")
    builds_by_stack, latest_versions = images
    return WorkstationRecordModel(**{**row, 'capacityReservationLabel': label,
                                     CAPACITY_RESERVATION_FALLBACK_REASON_FIELD:
                                         capacity_reservation_fallback_reason(row),
                                     ACTIVITY_FIELD: workstation_activity(row),
                                     CONNECTION_UNAVAILABLE_REASON_FIELD: connection_unavailable_reason(row),
                                     **workstation_image(row, row.get('imageId'), builds_by_stack,
                                                         latest_versions)}).dict()


def _natural_key(text):
    """A sort key that ignores case and compares each run of digits as a number, so g5.2xlarge sorts
    before g5.12xlarge."""
    parts = re.split(r"(\d+)", str(text or ""))
    return [int(part) if index % 2 else part.lower() for index, part in enumerate(parts)]


# ---------------------------------------------------------------------------
# Catalog routes
# ---------------------------------------------------------------------------
def _profile_instance_types(profiles):
    """The instance types of the deployment's virtual desktop profile mapped to their architecture groups, or None."""
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        if str(profile.get(EDH_FIELD_PROFILE_ID)) != str(vdi_profile_id):
            continue
        return _instance_type_architectures(profile.get(EDH_FIELD_PROFILE_INSTANCE_TYPES))
    return None


def _instance_type_architectures(raw):
    """Each instance type in a profile's allowed-types value, in its order, mapped to the architecture
    groups that list it; a value not keyed by architecture maps each type to no group.

    EDH serialises a profile's allowed types as a JSON string keyed by architecture
    (``{"x86_64": [...], "arm64": [...], "i386": [...]}``); a list, a decoded mapping and a
    comma-separated string are read as well.
    """
    if isinstance(raw, str):
        try:
            decoded = json.loads(raw)
        except ValueError:
            decoded = raw
        raw = decoded.split(',') if isinstance(decoded, str) else decoded
    types = {}
    if isinstance(raw, dict):
        for architecture, arch_types in raw.items():
            if not isinstance(arch_types, list):
                continue
            for item in arch_types:
                if isinstance(item, str) and item.strip():
                    groups = types.setdefault(item.strip(), [])
                    if str(architecture) not in groups:
                        groups.append(str(architecture))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                types.setdefault(item.strip(), [])
    return types


def _monotonic():
    return time.monotonic()


def _gib(mib):
    """A size EC2 states in MiB, in GiB to two decimals; None for a value that is not a positive number."""
    if isinstance(mib, bool) or not isinstance(mib, (int, float)) or mib <= 0:
        return None
    return round(mib / MIB_PER_GIB, 2)


def _whole_number(value):
    """A positive whole number EC2 states, or None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _gpu_share(value):
    """The part of one GPU an instance type is given, as EC2 states it in ``GpuPartitionSize``: a number between 0
    and 1, or None for a whole GPU or a value that is not such a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 1:
        return None
    return value


def _instance_type_facts_of(record):
    """The facts the catalog shows for one DescribeInstanceTypes record: the default vCPUs, the memory and each kind
    of GPU the type carries (none for a type EC2 states no GPU for). A type given part of a GPU, which EC2 states as a
    ``Count`` of 0 with a ``GpuPartitionSize`` below 1, carries that GPU with ``count`` its ``LogicalGpuCount`` (1
    when EC2 states none) and ``share`` the part; ``memoryGiB`` is then the memory of that part."""
    gpus = []
    for gpu in (record.get('GpuInfo') or {}).get('Gpus') or []:
        if not isinstance(gpu, dict):
            continue
        share = _gpu_share(gpu.get('GpuPartitionSize'))
        count = _whole_number(gpu.get('Count'))
        if count is None and share is not None:
            count = _whole_number(gpu.get('LogicalGpuCount')) or 1
        if count is None:
            continue
        gpus.append({'count': count, 'manufacturer': gpu.get('Manufacturer') or None, 'name': gpu.get('Name') or None,
                     'memoryGiB': _gib((gpu.get('MemoryInfo') or {}).get('SizeInMiB')), 'share': share})
    return {'vcpus': _whole_number((record.get('VCpuInfo') or {}).get('DefaultVCpus')),
            'memoryGiB': _gib((record.get('MemoryInfo') or {}).get('SizeInMiB')),
            'gpus': gpus}


def _read_instance_type_facts(instance_types):
    """EC2's facts for each of ``instance_types`` that EC2 offers in the Lambda's Region, by type. The read filters
    on ``instance-type`` rather than naming the types, so a type EC2 does not offer here is left out of the answer
    instead of refusing the whole call; each call names at most DESCRIBE_INSTANCE_TYPES_PER_CALL types and follows
    NextToken. Raises what the read raises."""
    facts = {}
    for start in range(0, len(instance_types), DESCRIBE_INSTANCE_TYPES_PER_CALL):
        chunk = instance_types[start:start + DESCRIBE_INSTANCE_TYPES_PER_CALL]
        request = {'Filters': [{'Name': 'instance-type', 'Values': chunk}],
                   'MaxResults': DESCRIBE_INSTANCE_TYPES_PER_CALL}
        while True:
            response = ec2.describe_instance_types(**request)
            for record in response.get('InstanceTypes') or []:
                if isinstance(record, dict) and record.get('InstanceType') in chunk:
                    facts[record['InstanceType']] = _instance_type_facts_of(record)
            token = response.get('NextToken')
            if not token or token == request.get('NextToken'):
                break
            request['NextToken'] = token
    return facts


def instance_type_facts(instance_types):
    """EC2's facts for each of ``instance_types`` EC2 offers in the Region, by type. A type read within the last
    INSTANCE_TYPE_FACTS_CACHE_SECONDS in this container is answered from the cache, a type EC2 does not offer
    included; the others are read in one pass. A read that fails is logged as a warning and caches nothing, and
    the types it was to read have no facts on this answer: the catalog is served without them."""
    now = _monotonic()
    stale = [item for item in instance_types
             if item not in _instance_type_facts_cache
             or now - _instance_type_facts_cache[item][0] >= INSTANCE_TYPE_FACTS_CACHE_SECONDS]
    if stale:
        try:
            read = _read_instance_type_facts(stale)
        except Exception as err:
            code = err.response.get("Error", {}).get("Code") if isinstance(err, ClientError) else None
            logger.warning(f"Instance type facts not read; instance types listed without them "
                           f"({code or type(err).__name__})")
            read = None
        if read is not None:
            for item in stale:
                _instance_type_facts_cache[item] = (now, read.get(item))
    answered = {}
    for item in instance_types:
        cached = _instance_type_facts_cache.get(item)
        if cached is not None and now - cached[0] < INSTANCE_TYPE_FACTS_CACHE_SECONDS and cached[1] is not None:
            answered[item] = cached[1]
    return answered


def list_instance_types(event):
    client = EdhClient(profile="api")
    profiles = _call_edh(event, client, "list_profiles", "catalogInstanceTypes", _caller_edh_uid(), "dcv")
    types = _profile_instance_types(profiles)
    if types is None:
        return general_error(status_code=502,
                             body={'message': 'EDH virtual desktop profile is unavailable'}, event=event)
    if allowed_instance_types:
        types = {item: groups for item, groups in types.items() if item in allowed_instance_types}
    ordered = sorted(types, key=_natural_key)
    facts = instance_type_facts(ordered) if ordered else {}
    return success(body={'Items': [
        CatalogInstanceTypeModel(instanceType=item, architectures=types[item],
                                 **facts.get(item, {})).dict(exclude_none=True)
        for item in ordered]})


def _image_item(stack):
    """The catalog shape of one dcv software stack."""
    return {
        "imageId": str(stack.get(EDH_FIELD_STACK_ID)),
        "name": stack.get(EDH_FIELD_STACK_NAME),
        "baseOs": stack.get(EDH_FIELD_STACK_BASE_OS),
        "osFamily": _stack_os_family(stack),
        "architecture": stack_architecture(stack),
        "rootSize": stack.get(EDH_FIELD_STACK_ROOT_SIZE),
        "description": stack.get(EDH_FIELD_STACK_DESCRIPTION),
    }


def _recipe_builds_by_stack(consequence):
    """The AVAILABLE desktop AMI recipe builds keyed by the EDH dcv stack id they registered; none when
    the recipe table is absent or cannot be read, which is logged with ``consequence`` -- what the caller
    goes on to do without them -- so the catalog is still served, every image as a baseline, and a launch
    is not refused on a recipe it could not read. While AMI builds are off the Lambda holds no grant on the
    table, which is not read."""
    if not ami_builds_enabled:
        return {}
    try:
        return recipe_store.available_builds_by_stack_id(IMAGE_KIND_VDI)
    except Exception as err:
        code = err.response.get("Error", {}).get("Code") if isinstance(err, ClientError) else None
        logger.warning(f"AMI recipe builds not read; {consequence} ({code or type(err).__name__})")
        return {}


def _registered_recipe_builds(consequence):
    """(the AVAILABLE and RETIRED desktop AMI recipe builds keyed by the EDH dcv stack id they registered, each
    recipe's newest AVAILABLE build version), from one scan, which names the image of a workstation record;
    nothing when AMI builds are off, when the table is not read, or when the read fails, which is logged with
    ``consequence`` as ``_recipe_builds_by_stack`` logs it, and the records are served with what their rows
    stored."""
    if not ami_builds_enabled:
        return {}, {}
    try:
        return recipe_store.registered_builds_by_stack_id(IMAGE_KIND_VDI)
    except Exception as err:
        code = err.response.get("Error", {}).get("Code") if isinstance(err, ClientError) else None
        logger.warning(f"AMI recipe builds not read; {consequence} ({code or type(err).__name__})")
        return {}, {}


def _recipe_launch_types(recipe):
    """The instance types a recipe offers its desktops, in its order; None when it lists none."""
    launch_types = recipe.get(RECIPE_FIELD_LAUNCH_INSTANCE_TYPES)
    return list(launch_types) if isinstance(launch_types, list) and launch_types else None


def _default_instance_type(stack, launch_types):
    """The first of a recipe image's launch instance types that a launch of the image accepts: one the deployment
    allows, that the image's own EDH profile lists when the stack carries a readable one, and that runs the image's
    architecture (``_instance_type_runs_image``); None when none of them does."""
    profile = stack.get(EDH_FIELD_STACK_PROFILE)
    profile_types = (_instance_type_architectures(profile.get(EDH_FIELD_PROFILE_INSTANCE_TYPES))
                     if isinstance(profile, dict) else {})
    for item in launch_types:
        if allowed_instance_types and item not in allowed_instance_types:
            continue
        if profile_types and item not in profile_types:
            continue
        if _instance_type_runs_image(stack, item):
            return item
    return None


def _categorized(item, recipe_build, stack):
    """The catalog item with its category; a recipe image also names its recipe and build version, and, when the
    recipe lists launch instance types, those types and the one a launch starts with (``defaultInstanceType``, left
    out when none of them is accepted for the image)."""
    if recipe_build is None:
        return {**item, "category": CATEGORY_BASELINE}
    recipe, build = recipe_build
    categorized = {**item, "category": CATEGORY_AMI_RECIPE, "recipeId": recipe["recipeId"],
                   "recipeDisplayName": recipe.get("displayName"), "recipeVersion": int(build["version"])}
    launch_types = _recipe_launch_types(recipe)
    if launch_types is not None:
        categorized[RECIPE_FIELD_LAUNCH_INSTANCE_TYPES] = launch_types
        default_type = _default_instance_type(stack, launch_types)
        if default_type is not None:
            categorized[CATALOG_FIELD_DEFAULT_INSTANCE_TYPE] = default_type
    return categorized


def list_catalog_images(event):
    client = EdhClient(profile="api")
    stacks = _call_edh(event, client, "list_software_stacks", "catalogImages", _caller_edh_uid(), "dcv")
    enforcer = _enforcer() if len(claims_and_roles["tokens"]) > 0 else None
    items = []
    for stack in stacks:
        if not isinstance(stack, dict):
            continue
        item = _image_item(stack)
        if item["osFamily"] is None:
            # A stack whose family cannot be determined is not offered; it is never Linux by default.
            continue
        # Appends only on an allow, so an absent enforcer yields an empty catalog, never an open one.
        if enforcer and enforcer.enforce(_image_auth_object(item["imageId"], item["name"], item["osFamily"]), "GET"):
            items.append((item, stack))
    recipe_builds = _recipe_builds_by_stack("catalog images listed as baseline") if items else {}
    items = [_categorized(item, recipe_builds.get(item["imageId"]), stack) for item, stack in items]
    # Recipe images first, then the baseline images, each group by name.
    items.sort(key=lambda item: (CATEGORY_ORDER.index(item["category"]), _natural_key(item["name"])))
    return success(body={'Items': items})


def get_catalog_lease(event):
    """The lease policy as a launch sees it: whether leases apply, the longest (or forced) lease in
    hours, whether it is forced, and the grace window. The policy's audit fields are admin-only."""
    policy = read_lease_policy()
    return success(body={'lease': {key: policy[key] for key in ('enabled', 'leaseHours', 'forced', 'graceHours')}})


def list_catalog_capacity_reservations(event):
    """The registered capacity reservations the caller may see (Tier-2 ``GET``) that are offered and active, with
    their live view, by label, each saying whether the caller may also launch into it (``launchAllowed``, Tier-2
    ``POST``); one in an Availability Zone EDH has no private subnet in is left out (not known keeps it).
    ``instanceType`` and ``osFamily`` narrow them to the reservations a launch of that type and image family can
    use. EC2 is read only for the reservations the caller may see, in one call; a read that fails lists none, so
    the launch stays on-demand."""
    query = event.get('queryStringParameters') or {}
    instance_type, os_family = query.get('instanceType'), query.get('osFamily')
    if instance_type is not None and not INSTANCE_TYPE_QUERY_PATTERN.match(str(instance_type)):
        return validation_error(body={'message': 'instanceType is not an EC2 instance type'}, event=event)
    if os_family is not None and os_family not in EDH_OS_FAMILIES:
        return validation_error(body={'message': f"osFamily must be one of: {', '.join(EDH_OS_FAMILIES)}"},
                                event=event)
    enforcer = _enforcer() if len(claims_and_roles["tokens"]) > 0 else None
    # Kept only on an allow, so an absent enforcer lists nothing, never everything.
    registrations = [registration for registration in reservations.list_registrations()
                     if registration['enabled'] and enforcer
                     and enforcer.enforce(_reservation_auth_object(registration['capacityReservationId']), "GET")]
    if not registrations:
        return success(body={'Items': []})
    try:
        live = reservations.read_live([registration['capacityReservationId'] for registration in registrations])
    except reservations.CapacityReservationReadError as err:
        logger.warning(f"Capacity reservations not read from EC2 ({err}), so none is offered")
        return success(body={'Items': []})
    items = []
    zones = reservations.subnet_zones()
    for registration in registrations:
        facts = live.get(registration['capacityReservationId']) or {}
        if facts.get('state') != reservations.EC2_STATE_ACTIVE:
            continue
        if instance_type is not None and facts.get('instanceType') != instance_type:
            continue
        if os_family is not None and not reservations.platform_suits(facts.get('instancePlatform'), os_family):
            continue
        view = reservations.view(registration, facts, zones)
        if view[reservations.SUBNET_AVAILABLE_FIELD] is False:
            continue
        launch_allowed = enforcer.enforce(_reservation_auth_object(registration['capacityReservationId']), "POST")
        items.append(CatalogCapacityReservationViewModel(**view, launchAllowed=bool(launch_allowed)).dict())
    items.sort(key=lambda item: (_natural_key(item['label']), item['capacityReservationId']))
    return success(body={'Items': items})


# ---------------------------------------------------------------------------
# Workstation routes
# ---------------------------------------------------------------------------
def _desktop_for_row(row, desktops):
    """EDH's record for a session row, matched by session id; None for a row without one, which the
    launch worker or the session sweep completes."""
    session_id = row.get('sessionId')
    if not session_id:
        return None
    for desktop in desktops:
        if isinstance(desktop, dict) and str(desktop.get(EDH_FIELD_SESSION_UUID)) == str(session_id):
            return desktop
    return None


def _start_return(row, changed):
    """What a start EDH accepted that ended stopped records (``start_returned_to_stopped``): the code its instance's
    EC2 state reason implies, with a ``startFailure`` (``start_return_attributes``); nothing for a stop or hibernation
    a user or the instance initiated, or for any other change. A read of the instance that fails is logged by the error's type
    and records the start failed without an AWS error code."""
    if not start_returned_to_stopped(row, changed):
        return {}
    instance_id = changed.get('instanceId') or row.get('instanceId')
    code = zone = None
    if instance_id:
        try:
            code, zone = instance_state_reason(ec2.describe_instances(InstanceIds=[str(instance_id)]))
        except Exception as err:
            logger.warning(f"The instance of bootstrap {row['bootstrapId']} was not read ({type(err).__name__}); its "
                           "start is recorded failed without an AWS error code")
    attributes = start_return_attributes(row, code, zone, datetime.now(timezone.utc))
    if attributes:
        logger.warning(f"EC2 returned the started desktop of bootstrap {row['bootstrapId']} to stopped "
                       f"({code or 'reason not read'}); recorded as {attributes['lastError']}")
    return attributes


def _observe_desktop(row, desktop, **stamps):
    """Persist what EDH's desktop record changes on the row, with ``stamps`` (the read's own time stamps) in the
    same write, and, for a start EDH accepted that EC2 returned to stopped, why (``_start_return``), then bind the
    session secret to the instance the row now holds when it is not yet bound to it. A write of stamps alone leaves
    the row's updatedAt, which marks a change of the row. A failed binding is logged and left to the reconciler. A
    row deleted since it was read keeps what its deletion wrote, and nothing is bound for it."""
    changed = observed_row_attributes(row, desktop)
    changed.update(_start_return(row, changed))
    written = {**changed, **stamps}
    if written and not _update_live_row(row, touch=bool(changed), **written):
        logger.info(f"Bootstrap {row['bootstrapId']} was deleted since it was read; EDH's view is not merged")
        return
    if row.get('secretName') and row.get('instanceId') and row.get('secretBoundInstanceId') != row['instanceId']:
        _bind_session_credential(row)


def _merge_edh_state(rows, desktops):
    """Overlay EDH's live view onto session rows and persist what changed, binding the session
    secret to the instance a row is first observed on; a row EDH does not report keeps its stored
    attributes."""
    for row in rows:
        desktop = _desktop_for_row(row, desktops)
        if desktop is None:
            continue
        _observe_desktop(row, desktop)
    return rows


def _desktop_states(event, client, rows, edh_uid, operation, unanswered=None):
    """EDH's state records for the rows that hold a session id, from the token-free session-state read;
    [] without a call when none does. ``unanswered`` collects the session ids EDH's answer left out."""
    session_ids = [row['sessionId'] for row in rows if row.get('sessionId')]
    if not session_ids:
        return []
    return _call_edh(event, client, "get_desktop_states", operation, edh_uid, edh_uid, session_ids, unanswered)


def _record_failed_launches(event, rows, unanswered):
    """Record ORPHANED, with its launch-error code, each new launch -- a CREATING row without a start EDH accepted
    (``startAcceptedAt``) -- whose session id EDH's session-state read left out, and take its credential back. EDH
    answers only the desktops it holds active and deactivates a desktop whose placement failed within minutes; a
    launch that never ran cannot be held out by Save and Resume (a desktop EDH continued under another id is
    answered, so is not in ``unanswered``). A started desktop EDH no longer has has run, and is left to the session
    sweep, which records it DELETED once EDH confirms it gone, as it does an ACTIVE or STOPPED one. A stalled start's
    code goes with the move out of CREATING. A row deleted since it was read keeps what its deletion wrote; a revoke
    that fails is left to the session sweep."""
    for row in rows:
        if (row.get('state') != STATE_CREATING or row.get(START_ACCEPTED_FIELD) is not None
                or str(row.get('sessionId') or '') not in unanswered):
            continue
        failed = {**start_stall_cleared(row), 'state': STATE_ORPHANED, 'connectionAvailable': False,
                  'lastError': orphaned_last_error(row.get('lastError'))}
        if not _update_live_row(row, **failed):
            logger.info(f"Bootstrap {row['bootstrapId']} was deleted since it was read; it is not recorded failed")
            continue
        logger.warning(f"EDH no longer has the desktop of launch {row['bootstrapId']}; recorded as a failed launch")
        _revoke_session_credential(event, row, delete_secret=True)


def _capture_launch_failures(event, client, rows, edh_uid):
    """Record on each row due a read -- ORPHANED, with a session id, without a captured reason and not read
    within the interval -- the reason EDH recorded for its failed launch, from the caller's per-user listing
    narrowed to that session (a desktop that never ran has no DCV session, so EDH issues no connection token
    for it), together with the ``lastError`` the reason implies and the read's stamp. A read that fails is
    logged and writes the stamp alone; a row deleted since it was read keeps what its deletion wrote."""
    now = datetime.now(timezone.utc)
    for row in rows:
        if not edh_failure_read_due(row, now):
            continue
        try:
            failure = _call_edh(event, client, "get_desktop_failure", LAUNCH_FAILURE_OPERATION, edh_uid,
                                edh_uid, row['sessionId'])
        except (EdhError, ValueError) as err:
            logger.warning(f"EDH's reason for the failed launch of bootstrap {row['bootstrapId']} was not read "
                           f"({type(err).__name__}), and is read again later")
            failure = None
        if not _update_live_row(row, **edh_failure_attributes(row, failure, now)):
            logger.info(f"Bootstrap {row['bootstrapId']} was deleted since it was read, so its launch failure is "
                        "not recorded")


def _desktop_after_lost_answer(event, client, row, edh_uid, operation, lost):
    """EDH's record of the row's desktop, from the read of the desktop's state after ``lost`` -- a desktop
    call whose answer never came -- and merged onto the row; None when EDH no longer reports it. A read of
    the desktop's state that fails leaves the call's outcome unknown, and ``lost`` is raised in its place."""
    identity = {"operation": operation, "bootstrapId": row['bootstrapId'], "sessionId": row.get('sessionId')}
    try:
        desktops = _desktop_states(event, client, [row], edh_uid, operation)
    except EdhError as err:
        logger.warning("EDH did not answer a desktop call and the desktop's state could not be read after it",
                       extra={**identity, "error": type(err).__name__})
        raise lost
    _merge_edh_state([row], desktops)
    desktop = _desktop_for_row(row, desktops)
    logger.warning("EDH did not answer a desktop call; the desktop as EDH reports it after the call",
                   extra={**identity, "edhState": desktop.get(EDH_FIELD_SESSION_STATE) if desktop else None})
    return desktop


def _stamp_connection_check(row, operation):
    """Write ``connectionCheckedAt`` alone onto a row whose display-session check found nothing to merge (the read
    failed, or EDH's listing has no record of the desktop), leaving its updatedAt; a row deleted since it was read is
    not written."""
    if not _update_live_row(row, touch=False, **{CONNECTION_CHECKED_AT_FIELD: _utc_now()}):
        logger.info("A display-session check found the row deleted since it was read; its stamp is not written",
                    extra={"operation": operation, "bootstrapId": row['bootstrapId']})


def _check_display_session(event, client, row, edh_uid, operation):
    """Check, for a row stored ACTIVE with a session id whose merged ``edhState`` is running
    (``connection_check_applies``), whether its desktop's display session can still be connected to: the read
    Connect makes, EDH's per-user listing narrowed to the one session, merged onto the row as Connect merges it, so
    ``connection_verdict`` records or clears ``connectionUnavailableReason``, with ``connectionCheckedAt`` in the
    same write. The token-free state read carries no link and cannot see a DCV session that ended while the desktop
    kept running. EDH issues a connection token on this read; the link is never returned, logged or stored. Every
    attempt writes the stamp: a listing with no record of the desktop, or a read that fails (logged by the error's
    type), writes it alone and leaves the rest of the row as the state read left it (a vanished desktop is the
    sweep's), so a desktop whose check keeps failing waits out the interval like any other; the request goes on."""
    if not connection_check_applies(row):
        return
    try:
        desktop = _call_edh(event, client, "get_desktop_connection", operation, edh_uid, edh_uid, row['sessionId'])
    except (EdhError, ValueError) as err:
        logger.warning("EDH's listing of a running desktop's connection was not read; the state read's view stands",
                       extra={"operation": operation, "bootstrapId": row['bootstrapId'],
                              "sessionId": row.get('sessionId'), "error": type(err).__name__})
        _stamp_connection_check(row, operation)
        return
    desktop = _desktop_for_row(row, [desktop] if isinstance(desktop, dict) else [])
    if desktop is None:
        _stamp_connection_check(row, operation)
        return
    _observe_desktop(row, desktop, **{CONNECTION_CHECKED_AT_FIELD: _utc_now()})


def _check_display_sessions(event, client, rows, desktops, edh_uid):
    """Check the display session (``_check_display_session``) of the listed rows EDH's state read answered that
    are due a check (``connection_checks_due``): at most ``CONNECTION_CHECKS_PER_LIST``, the longest unchecked
    first, so the list's latency stays bounded while its refresh visits every running desktop in turn."""
    answered = [row for row in rows if _desktop_for_row(row, desktops) is not None]
    for row in connection_checks_due(answered):
        _check_display_session(event, client, row, edh_uid, "workstationList")


def _listed_state(desktop):
    """The VAMS state EDH's record of a desktop maps to; None without a record or for a state outside the
    shared mapping."""
    if desktop is None:
        return None
    return state_for_edh_session_state(desktop.get(EDH_FIELD_SESSION_STATE), None)


def list_workstations(event):
    user_id = _requesting_user_id()
    rows = [row for row in _rows_for_user(user_id)
            if row.get('userId') == user_id and row.get('state') != STATE_DELETED]
    if any(row.get('sessionId') for row in rows):
        edh_uid = _caller_edh_uid()
        client = EdhClient(profile="api")
        unanswered = set()
        desktops = _desktop_states(event, client, rows, edh_uid, "workstationList", unanswered)
        _merge_edh_state(rows, desktops)
        _check_display_sessions(event, client, rows, desktops, edh_uid)
        _record_failed_launches(event, rows, unanswered)
        _capture_launch_failures(event, client, rows, edh_uid)
    enforcer = _enforcer() if len(claims_and_roles["tokens"]) > 0 else None
    allowed = []
    for row in rows:
        auth_object = _workstation_auth_object(row.get('imageId'), row.get('osFamily'), row.get('instanceType'))
        # Appends only on an allow, so an absent enforcer yields an empty list, never an open one.
        if enforcer and enforcer.enforce(auth_object, "GET"):
            allowed.append(row)
    labels = reservations.labels_for(capacity_reservation_named(row) for row in allowed)
    # One scan of the recipe table names the image of every record, and none is made for an empty list.
    images = _registered_recipe_builds("workstations listed with the images their rows stored") if allowed else ({}, {})
    return success(body={'Items': [_record(row, labels, images) for row in allowed]})


def _worker_payload(row):
    """The launch worker's invocation payload: the row's identity."""
    return {key: row[key] for key in WORKER_PAYLOAD_KEYS}


def _dispatch_launch(row):
    """Hand the launch to the worker asynchronously; the row is the contract between the two."""
    lambda_client.invoke(
        FunctionName=launch_worker_function_name,
        InvocationType='Event',
        Payload=json.dumps(_worker_payload(row)).encode('utf-8'),
    )


def _revoke_session_credential(event, row, *, delete_secret, every_key=True):
    """Revoke the row's session credential; without ``every_key`` only the key the row names is deleted, not
    the other keys of its bootstrap. A failure is logged and left to the reconciler and to keyExpiresAt; it
    never changes the desktop operation's own result. A DELETED row whose container went with the key holds
    no credential any more and is given the expiry the table's TTL removes it by."""
    if not (row.get('apiKeyId') or row.get('secretName')):
        return
    try:
        cleared = bootstrap.revoke_session(
            event, row, delete_secret=delete_secret, actor=_requesting_user_id(), every_key=every_key)
    except Exception:
        logger.exception(f"Session credential revoke deferred for bootstrap {row['bootstrapId']}")
        return
    if delete_secret and row.get('state') == STATE_DELETED:
        cleared = {**cleared, EXPIRES_AT_FIELD: deleted_row_expiry()}
    _update_row(row, **cleared)


def _record_deleted(event, row, **attributes):
    """Write DELETED (plus ``attributes``) onto the row and take back the credential the write left it
    holding; the stamp of a start EDH accepted goes with the move out of CREATING. A row that holds no
    credential to begin with is given the expiry together with the state."""
    expiry = {} if (row.get('apiKeyId') or row.get('secretName')) else {EXPIRES_AT_FIELD: deleted_row_expiry()}
    _update_row_from_image(row, state=STATE_DELETED, **start_accepted_cleared(row), **attributes, **expiry)
    _revoke_session_credential(event, row, delete_secret=True)


def _bind_session_credential(row):
    """Bind the row's session secret to the desktop's instance as last observed; False only when a binding
    was due and failed. A failure is logged and left to the reconciler; it never changes the desktop
    operation's own result."""
    if not (row.get('secretName') and row.get('instanceId')):
        return True
    try:
        bound = bootstrap.bind_session_secret(row, row['instanceId'])
        _update_row(row, **bound)
    except Exception:
        logger.exception(f"Session secret binding deferred for bootstrap {row['bootstrapId']}")
        return False
    return True


def _release_row(bootstrap_id):
    """Drop a CREATING row whose launch could not be handed over, so the same bootstrapId may be retried."""
    edh_session_table.delete_item(Key={'bootstrapId': bootstrap_id})


def _parse_body(event):
    """(the JSON object of the request body, None), or (None, the 400) for a body that is not one."""
    try:
        body = json.loads(event.get('body') or '{}')
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return None, validation_error(body={'message': 'Request body is not valid JSON'}, event=event)
    return body, None


def _catalog_stack(event, edh_uid, image_id):
    """EDH's dcv software stack with id ``image_id``, or None when the catalog has none."""
    stacks = _call_edh(event, EdhClient(profile="api"), "list_software_stacks", "catalogImages", edh_uid, "dcv")
    return next((stack for stack in stacks
                 if isinstance(stack, dict) and str(stack.get(EDH_FIELD_STACK_ID)) == image_id), None)


def _instance_type_runs_image(stack, instance_type):
    """False only when the image's own EDH profile lists ``instance_type`` solely under architectures
    of another family than the image's; True whenever either side is unknown, leaving EDH's own check
    at create (which also admits a type a VDI pool grants) to decide."""
    image_architecture = stack_architecture(stack)
    profile = stack.get(EDH_FIELD_STACK_PROFILE)
    if image_architecture is None or not isinstance(profile, dict):
        return True
    groups = _instance_type_architectures(profile.get(EDH_FIELD_PROFILE_INSTANCE_TYPES)).get(instance_type)
    if not groups:
        return True
    family = ARCHITECTURE_FAMILIES.get(image_architecture, image_architecture)
    return any(ARCHITECTURE_FAMILIES.get(group, group) == family for group in groups)


def _instance_type_offered_for_image(recipe_build, instance_type):
    """False only when the AVAILABLE recipe build that registered the image (``recipe_build``, its recipe and
    build) belongs to a recipe whose launch instance types leave ``instance_type`` out. True for an image no
    recipe build registered, a recipe that lists none, and a recipe read that failed, which was logged: the
    catalog lists the image as a baseline on the same failure, and the deployment's own checks and EDH's still
    apply."""
    if recipe_build is None:
        return True
    launch_types = _recipe_launch_types(recipe_build[0])
    return launch_types is None or instance_type in launch_types


def _launch_reservation(event, request, os_family):
    """(the reservation fields the launch's row carries, None), or (None, the refusal), for a launch that may
    name a capacity reservation. None named is today's launch: no field, no read. A named one runs nine checks
    in order, before any row, mint, worker or further EDH call: Tier-2 on the id, which needs no read (a role with
    neither ``POST`` nor ``GET`` on it gets the generic refusal whether or not it is registered); registered and
    offered; Tier-2 ``POST`` (a role that may see it, Tier-2 ``GET``, is told it may not launch into it);
    EC2 read (a failure refuses, since a reservation not read is not known to be full); active; EDH has a private
    subnet in its Availability Zone (not known passes); the requested instance type; a platform that suits the
    image's family; a free slot, or, when it has none, its fallback, which launches on-demand and records the
    reservation asked for."""
    capacity_reservation_id = request.capacityReservationId
    if capacity_reservation_id is None:
        return {}, None
    enforcer = _enforcer()
    auth_object = _reservation_auth_object(capacity_reservation_id)
    may_launch = enforcer.enforce(auth_object, "POST")
    if not may_launch and not enforcer.enforce(auth_object, "GET"):
        return None, authorization_error(event=event)
    registration = reservations.get_registration(capacity_reservation_id)
    if registration is None or not registration['enabled']:
        return None, validation_error(body={'message': RESERVATION_NOT_REGISTERED_MESSAGE}, event=event)
    if not may_launch:
        return None, authorization_error(event=event, body={
            'message': RESERVATION_NOT_PERMITTED_MESSAGE, 'code': RESERVATION_NOT_PERMITTED_CODE})
    try:
        facts = reservations.read_live([capacity_reservation_id])[capacity_reservation_id]
    except reservations.CapacityReservationReadError as err:
        logger.warning(f"The capacity reservation of a launch was not read from EC2 ({err})")
        return None, general_error(status_code=503, body={'message': RESERVATION_READ_FAILED_MESSAGE}, event=event)
    if facts.get('state') != reservations.EC2_STATE_ACTIVE:
        return None, validation_error(body={'message': RESERVATION_NOT_ACTIVE_MESSAGE}, event=event)
    if reservations.subnet_available(facts, reservations.subnet_zones()) is False:
        return None, validation_error(
            body={'message': RESERVATION_NO_SUBNET_MESSAGE.format(zone=facts.get('availabilityZone'))}, event=event)
    if facts.get('instanceType') != request.instanceType:
        return None, validation_error(body={'message': RESERVATION_INSTANCE_TYPE_MESSAGE}, event=event)
    if not reservations.platform_suits(facts.get('instancePlatform'), os_family):
        return None, validation_error(body={'message': RESERVATION_PLATFORM_MESSAGE}, event=event)
    if not reservations.has_free_slot(facts):
        if registration['fallbackToOnDemand']:
            logger.info("The capacity reservation of a launch is full; launching on-demand")
            return {'capacityReservationFallback': True, 'capacityReservationRequested': capacity_reservation_id,
                    CAPACITY_RESERVATION_FALLBACK_REASON_FIELD: CAPACITY_RESERVATION_FALLBACK_FULL}, None
        return None, general_error(status_code=409, event=event,
                                   body={'message': RESERVATION_FULL_MESSAGE, 'code': LAST_ERROR_RESERVATION_FULL})
    return {'capacityReservationId': capacity_reservation_id}, None


def create_workstation(event):
    if claims_and_roles.get('authMethod') == AUTH_METHOD_API_KEY:
        return authorization_error(
            body={'message': 'Workstation launch is not available to API key sessions'}, event=event)

    body, error = _parse_body(event)
    if error is not None:
        return error
    request = parse(event=body, model=CreateWorkstationRequestModel)

    if allowed_instance_types and request.instanceType not in allowed_instance_types:
        return validation_error(body={'message': 'instanceType is not permitted in this deployment'}, event=event)

    if len(claims_and_roles["tokens"]) == 0:
        return authorization_error(event=event)
    # The image's OS family is read from EDH's catalog before anything is written; the body's value is
    # checked against it, so the Tier-2 object and the row carry a family the caller did not choose.
    edh_uid = _caller_edh_uid()
    stack = _catalog_stack(event, edh_uid, request.imageId)
    if stack is None:
        return validation_error(body={'message': 'imageId is not a registered VDI image'}, event=event)
    os_family = _stack_os_family(stack)
    if os_family is None:
        return validation_error(body={'message': "The image's OS family cannot be determined"}, event=event)
    if request.osFamily != os_family:
        return validation_error(body={'message': 'osFamily does not match the image'}, event=event)
    auth_object = _workstation_auth_object(request.imageId, os_family, request.instanceType)
    if not _enforcer().enforce(auth_object, "POST"):
        return authorization_error(event=event)
    if not _instance_type_runs_image(stack, request.instanceType):
        return validation_error(
            body={'message': "instanceType does not match the image's architecture"}, event=event)
    # An image a recipe build registered launches only on the types its recipe offers, when it lists any. The
    # same read names the recipe build the row stores as its image, and the record's newest build.
    recipe_builds = _recipe_builds_by_stack(
        "launch instance type not checked against the image's recipe, and the image stored without it")
    recipe_build = recipe_builds.get(request.imageId)
    if not _instance_type_offered_for_image(recipe_build, request.instanceType):
        return validation_error(body={'message': 'instanceType is not offered for this image'}, event=event)
    # EDH raises an image's registered root size to its AMI's root volume, and a smaller disk cannot launch it.
    root_floor = _stack_root_size(stack)
    if root_floor is not None and request.rootSizeGb < root_floor:
        return validation_error(
            body={'message': f'Root disk size must be at least {root_floor} GB for this image'}, event=event)
    reservation_fields, error = _launch_reservation(event, request, os_family)
    if error is not None:
        return error

    user_id = _requesting_user_id()
    now = _utc_now()
    try:
        lease_expires_at, lease_hours_at_launch = resolve_launch_lease(
            read_lease_policy(), request.leaseHours, datetime.fromisoformat(now))
    except LeaseValidationError as err:
        return validation_error(body={'message': str(err)}, event=event)
    row = {
        'bootstrapId': request.bootstrapId,
        'userId': user_id,
        'edhUid': edh_uid,
        'state': STATE_CREATING,
        'name': request.name,
        'imageId': request.imageId,
        'osFamily': os_family,
        'instanceType': request.instanceType,
        'rootSizeGb': request.rootSizeGb,
        'createdAt': now,
        'updatedAt': now,
        'connectionAvailable': False,
    }
    # The image the desktop runs, stored once: EDH's name for it and, for a recipe image, its recipe and build.
    row.update(launch_image_snapshot(stack.get(EDH_FIELD_STACK_NAME), recipe_build))
    # The record's newest build of the recipe comes from the same read: a launch scans the recipe table once.
    images = (recipe_builds, latest_available_versions(recipe_builds.values()))
    if lease_expires_at is not None:
        row['leaseExpiresAt'] = lease_expires_at
        row['leaseHoursAtLaunch'] = lease_hours_at_launch
    row.update(reservation_fields)
    try:
        # A copy is written: the Item DynamoDB received is the CREATING snapshot, independent of ``row``.
        edh_session_table.put_item(Item=dict(row), ConditionExpression='attribute_not_exists(bootstrapId)')
    except ClientError as err:
        if err.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
            raise
        # The conditional put proved the row exists; the read must see it, so the owner's own retry is
        # answered with the record rather than refused.
        existing = edh_session_table.get_item(Key={'bootstrapId': request.bootstrapId},
                                              ConsistentRead=True).get('Item')
        if not existing or existing.get('userId') != user_id:
            log_authorization(claims_and_roles, False, {
                "action": "POST",
                "obj": {"object__type": WORKSTATION_OBJECT_TYPE, "bootstrapId": request.bootstrapId},
            })
            return general_error(status_code=409, body={'message': 'bootstrapId is already in use'}, event=event)
        return success(body=_record(existing, images=images))

    # The credential is placed before the launch is handed over, so the secret exists before the
    # desktop's first boot. The worker payload is the row's identity and never carries it.
    outcome, credential = bootstrap.bootstrap_session(
        event, row, claims_and_roles.get('mfaEnabled', False),
        deadline=_bootstrap_deadline(MINT_RESERVE_SECONDS_CREATE))
    if credential:
        _update_row(row, **credential)
    try:
        _dispatch_launch(row)
    except Exception:
        # Nothing reached EDH: the credential minted for this launch goes with the row.
        logger.exception("Launch worker invocation failed; releasing the row")
        _revoke_session_credential(event, row, delete_secret=True)
        _release_row(request.bootstrapId)
        raise
    return success(status_code=202, body={**_record(row, images=images), RESPONSE_FIELD_SESSION_BOOTSTRAP: outcome})


def _session_id_from(event, path):
    """The {sessionId} path parameter, or the path segment after 'workstations' when absent."""
    session_id = (event.get('pathParameters') or {}).get('sessionId')
    if not session_id:
        segments = path.split('/')
        session_id = segments[4] if len(segments) > 4 else None
    return session_id


def _session_id_or_error(event, path):
    session_id = _session_id_from(event, path)
    (valid, message) = validate({'sessionId': {'value': session_id, 'validator': 'ID'}})
    if not valid:
        return None, validation_error(body={'message': message}, event=event)
    return session_id, None


def _owned_row_or_error(event, session_id, method):
    """The caller's row for ``session_id``, the path identifier (a session id or a bootstrap id), or the
    non-disclosing not-found response.

    A row owned by someone else is answered exactly like a missing one and is written to the
    authorization audit stream under the row's session id, as it is when addressed by it, or the path
    identifier for a row without one; a missing row is not a refusal and is not audited.
    """
    row = _row_for_identifier(session_id)
    if row is None:
        return None, general_error(status_code=404, body={'message': 'Workstation not found'}, event=event)
    if row.get('userId') != _requesting_user_id():
        log_authorization(claims_and_roles, False, {
            "action": method,
            "obj": {"object__type": WORKSTATION_OBJECT_TYPE, "sessionId": row.get('sessionId') or session_id},
        })
        return None, general_error(status_code=404, body={'message': 'Workstation not found'}, event=event)
    return row, None


def _row_authorized(row, method):
    if len(claims_and_roles["tokens"]) == 0:
        return False
    auth_object = _workstation_auth_object(row.get('imageId'), row.get('osFamily'), row.get('instanceType'))
    return _enforcer().enforce(auth_object, method)


def _owned_and_authorized(event, path, method):
    """(session_id, row, None) for the caller's own, authorized row; otherwise (None, None, response).

    ``session_id`` is the row's own EDH session id once it has one, whichever identifier the path named,
    so what reaches EDH, the response and the log never carries a bootstrap id where a session id belongs;
    for a row without one it is the path identifier, its bootstrap id, and such a row never reaches EDH.
    """
    session_id, error = _session_id_or_error(event, path)
    if error is not None:
        return None, None, error
    row, error = _owned_row_or_error(event, session_id, method)
    if error is not None:
        return None, None, error
    if not _row_authorized(row, method):
        return None, None, authorization_error(event=event)
    return row.get('sessionId') or session_id, row, None


def _no_session_response(event):
    return general_error(status_code=409, body={'message': 'Workstation has no EDH session'}, event=event)


def _not_stopped_response(event, state):
    """The 409 for a start of a desktop that is not stopped; a running one is named as such."""
    message = 'Workstation is already running' if state == STATE_ACTIVE else 'Workstation is not stopped'
    return general_error(status_code=409, body={'message': message}, event=event)


def _not_stopped_in_edh_response(event, edh_state):
    """The 409 for a start of a stopped desktop EDH reports in a state other than stopped -- stopping or
    interrupted, say -- which EDH refuses to start; EDH's state is named."""
    message = f"The workstation is still {edh_state} in EDH; start it again once it has stopped."
    return general_error(status_code=409, body={'message': message}, event=event)


def _deleted_start_response(event):
    """The 409 for a start of a DELETED row, which is terminal whatever EDH still reports for it."""
    return general_error(status_code=409, body={'message': 'A deleted workstation cannot be started'}, event=event)


def _launch_stalled(row):
    """Whether the row is a new launch the session sweep recorded LAUNCH_STALLED and that is still CREATING."""
    return row.get('state') == STATE_CREATING and row.get('lastError') == LAST_ERROR_LAUNCH_STALLED


def _launch_stalled_stop_response(event):
    """The 409 for a stop of a new launch EDH has not placed: the desktop never ran and EDH refuses to stop it,
    so the owner's way out is a delete."""
    return general_error(status_code=409, event=event, body={
        'message': 'EDH has not placed this new workstation, so it cannot be stopped; delete it instead'})


def _start_in_progress_response(event):
    """The 409 for a start of a desktop another start may yet start."""
    return general_error(status_code=409, event=event,
                         body={'message': 'A start of this workstation is already in progress',
                               START_IN_PROGRESS_FIELD: True})


def _creating_grace_elapsed(row):
    """True when a CREATING row's last write is older than the launch grace window; an unreadable
    timestamp keeps the row in the worker's hands."""
    try:
        updated_at = datetime.fromisoformat(str(row.get('updatedAt')))
    except ValueError:
        return False
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - updated_at > timedelta(minutes=CREATING_DELETE_GRACE_MINUTES)


def _claim_start(row):
    """Stamp the row with this start unless another start's stamp younger than the window, or a credential
    claim inside its own window, is on it, or the row is gone or DELETED; False when any holds. The write is
    conditional, so of two starts that read the row alike only one claims it, and a start and a re-issue of
    the key never run together; a stamp that holds nothing off -- one older than the window, or the one
    this request read and found holding nothing off -- is taken over. The row is brought to the item the
    claim left, so the start takes back the credential the row holds now."""
    now = datetime.now(timezone.utc)
    stamp = start_stamp(now)
    claim_window = timedelta(seconds=CREDENTIAL_CLAIM_SECONDS)
    values = {':v0': stamp, ':v1': _utc_now(), ':nullType': 'NULL', ':deleted': STATE_DELETED,
              ':cutoff': start_stamp(now - timedelta(seconds=START_IN_PROGRESS_SECONDS)),
              ':claimCutoff': credential_claim_stamp(now - claim_window),
              ':claimCeiling': credential_claim_stamp(now + claim_window)}
    # A cleared stamp is written as None, which DynamoDB stores as NULL.
    condition = "attribute_not_exists(#a0) OR attribute_type(#a0, :nullType) OR #a0 < :cutoff"
    if row.get('startRequestedAt') is not None:
        condition += " OR #a0 = :read"
        values[':read'] = row['startRequestedAt']
    # A released credential claim is removed; one dated further ahead than its window holds nothing.
    unclaimed = ("attribute_not_exists(#claim) OR attribute_type(#claim, :nullType) OR #claim < :claimCutoff"
                 " OR #claim > :claimCeiling")
    try:
        response = edh_session_table.update_item(
            Key={'bootstrapId': row['bootstrapId']},
            UpdateExpression="SET #a0 = :v0, #a1 = :v1",
            ConditionExpression=(f"attribute_exists(bootstrapId) AND #state <> :deleted AND ({condition})"
                                 f" AND ({unclaimed})"),
            ExpressionAttributeNames={'#a0': 'startRequestedAt', '#a1': 'updatedAt', '#state': 'state',
                                      '#claim': 'credentialClaimedAt'},
            ExpressionAttributeValues=values,
            ReturnValues='ALL_NEW',
        )
    except ClientError as err:
        if err.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
            raise
        return False
    row.update(startRequestedAt=stamp, updatedAt=values[':v1'])
    row.update(response.get('Attributes') or {})
    return True


def _deleted_since_read(row):
    """Whether the row, read consistently from the table, is gone or DELETED: which of the causes a claim
    refused on a row read live met."""
    stored = _stored_row(row)
    return not stored or stored.get('state') == STATE_DELETED


def _release_start_claim(row):
    """Clear the row's start stamp, and the start's mark, after a start that did not happen. A failure is logged
    and the stamp left to age out of the window; it never changes the start's own result."""
    try:
        _update_row(row, startRequestedAt=None, **({ACTIVITY_FIELD: None} if row.get(ACTIVITY_FIELD) else {}))
    except Exception:
        logger.exception(f"Start claim release deferred for bootstrap {row['bootstrapId']}")


def get_workstation(event, path):
    session_id, row, error = _owned_and_authorized(event, path, "GET")
    if error is not None:
        return error
    if not row.get('sessionId'):
        return success(body=_record(row))
    edh_uid = _caller_edh_uid()
    client = EdhClient(profile="api")
    unanswered = set()
    desktops = _desktop_states(event, client, [row], edh_uid, "workstationGet", unanswered)
    _merge_edh_state([row], desktops)
    if _desktop_for_row(row, desktops) is not None:
        _check_display_session(event, client, row, edh_uid, "workstationGet")
    _record_failed_launches(event, [row], unanswered)
    _capture_launch_failures(event, client, [row], edh_uid)
    return success(body=_record(row))


def stop_workstation(event, path):
    session_id, row, error = _owned_and_authorized(event, path, "POST")
    if error is not None:
        return error
    if not row.get('sessionId'):
        return _no_session_response(event)
    edh_uid = _caller_edh_uid()
    client = EdhClient(profile="api")
    # A stored stall is checked against EDH's view first, so a launch EDH has placed since the sweep is stopped
    # as any other; one EDH still has not placed is refused before the stop reaches EDH.
    if _launch_stalled(row):
        _merge_edh_state([row], _desktop_states(event, client, [row], edh_uid, "workstationStop"))
        if _launch_stalled(row):
            return _launch_stalled_stop_response(event)
    try:
        _call_edh(event, client, "stop_desktop", "workstationStop", edh_uid, edh_uid, session_id)
    except EdhOutcomeUnknownError as lost:
        desktop = _desktop_after_lost_answer(event, client, row, edh_uid, "workstationStop", lost)
        # A stop EDH carried out reports the desktop stopping or stopped.
        if _listed_state(desktop) != STATE_STOPPED:
            raise
    # The revoke follows the row as the write left it: a key a renew named since the read goes too. The stop's
    # stamp lets a read that still finds the desktop running report it stopping. A start that stalled, which a stop
    # is the owner's way out of, is over: its code, failure and stamp go, so the next start is not held by them.
    _update_row_from_image(row, state=STATE_STOPPED, connectionAvailable=False, **start_stamp_cleared(row),
                           **start_stall_cleared(row), **{STOP_REQUESTED_FIELD: _utc_now()},
                           **({ACTIVITY_FIELD: None} if row.get(ACTIVITY_FIELD) else {}))
    _revoke_session_credential(event, row, delete_secret=False)
    return success(body=_record(row))


def _lease_expired(row):
    """Whether the row's lease has run out under the current policy. A lease the policy does not enforce,
    or an expiry that cannot be read, counts as no lease: the same non-enforcement the sweep applies."""
    if not read_lease_policy()['enabled'] or not row.get('leaseExpiresAt'):
        return False
    try:
        expiry = parse_iso(row['leaseExpiresAt'])
    except (ValueError, TypeError, AttributeError):
        return False
    return expiry <= datetime.now(timezone.utc)


def _lease_cleared(row, **attributes):
    """The attributes of a write that leaves the row no longer lease-stopped: the stamp that ages a stopped
    desktop toward deletion goes, and so does the expiry code, which only holds while the desktop stays
    stopped for want of a lease. Any other code is the owner's to read and is left in place."""
    cleared = dict(attributes, leaseStoppedAt=None)
    if row.get('lastError') == LAST_ERROR_LEASE_EXPIRED:
        cleared['lastError'] = None
    return cleared


def _dispatch_start(row):
    """Hand the start of the stopped desktop to the launch worker asynchronously: the start's stamp is its
    identity, so the worker sends EDH the start of one stamp at most once."""
    payload = {'action': WORKER_ACTION_START, 'bootstrapId': row['bootstrapId'],
               'startRequestedAt': row['startRequestedAt']}
    lambda_client.invoke(
        FunctionName=launch_worker_function_name,
        InvocationType='Event',
        Payload=json.dumps(payload).encode('utf-8'),
    )


def start_workstation(event, path):
    if claims_and_roles.get('authMethod') == AUTH_METHOD_API_KEY:
        return authorization_error(
            body={'message': 'Workstation start is not available to API key sessions'}, event=event)
    session_id, row, error = _owned_and_authorized(event, path, "POST")
    if error is not None:
        return error
    if not row.get('sessionId'):
        return _no_session_response(event)
    # A DELETED row is terminal, whatever EDH still lists for it, and an expired lease is renewed before
    # its desktop is started again; neither refusal mints a credential or reaches EDH.
    if row.get('state') == STATE_DELETED:
        return _deleted_start_response(event)
    if _lease_expired(row):
        return general_error(
            status_code=409, event=event,
            body={'message': 'The lease on this workstation has expired; renew it before starting'})
    edh_uid = _caller_edh_uid()
    client = EdhClient(profile="api")
    # EDH starts a stopped desktop only. The row follows EDH's live view first, so a stale row of a
    # stopped desktop proceeds and a running desktop keeps the credential it is using.
    desktops = _desktop_states(event, client, [row], edh_uid, "workstationStart")
    _merge_edh_state([row], desktops)
    if row.get('state') != STATE_STOPPED:
        return _not_stopped_response(event, row.get('state'))
    # VAMS holds a desktop EDH reports stopping or interrupted STOPPED, and EDH does not start it yet. The
    # state is EDH's session-state read; a desktop reported without one is left to EDH, whatever the row
    # last stored.
    desktop = _desktop_for_row(row, desktops)
    edh_state = str(desktop.get(EDH_FIELD_SESSION_STATE) or '') if desktop else ''
    if edh_state and edh_state.lower() != EDH_SESSION_STATE_STOPPED:
        # A stopped row EDH reports in error is a desktop that runs with a failed Amazon DCV check: it is stopped
        # and started again through a stop first.
        if connection_unavailable_reason(row) == CONNECTION_UNAVAILABLE_DESKTOP_ERROR:
            return _desktop_error_response(event, row)
        return _not_stopped_in_edh_response(event, edh_state)
    if start_in_progress(row):
        # Another start of the desktop -- one the launch worker may still be running, or one whose outcome EDH
        # did not confirm -- may yet start it; nothing is minted or started.
        return _start_in_progress_response(event)
    if not _claim_start(row):
        # Another start claimed the row first, or a delete reached it after the read: a row now DELETED or
        # gone is refused as one read DELETED is. Nothing is minted or started either way.
        if _deleted_since_read(row):
            return _deleted_start_response(event)
        return _start_in_progress_response(event)
    credential = {}
    try:
        if row.get('apiKeyId'):
            # A key a stop could not revoke is replaced, never reused. Only that key goes ahead of the mint,
            # so no listing of the session keys spends the mint's time.
            _revoke_session_credential(event, row, delete_secret=False, every_key=False)
        outcome, credential = bootstrap.bootstrap_session(
            event, row, claims_and_roles.get('mfaEnabled', False),
            deadline=_bootstrap_deadline(MINT_RESERVE_SECONDS_START))
        # The credential and the start's mark are on the row before the worker is handed the start, which it
        # sends EDH only for a row that carries both the mark and this start's stamp. A stop's stamp goes with it:
        # the desktop is no longer stopping.
        _update_row(row, **credential, **{ACTIVITY_FIELD: ACTIVITY_STARTING},
                    **({STOP_REQUESTED_FIELD: None} if row.get(STOP_REQUESTED_FIELD) else {}))
        _dispatch_start(row)
    except Exception:
        # Nothing reached EDH: the key minted for this start is taken back, and only that key, and the start
        # gives its claim up, so a retry is not held off.
        logger.exception("The start could not be handed to the launch worker; releasing the claim")
        if credential:
            _revoke_session_credential(event, row, delete_secret=False, every_key=False)
        _release_start_claim(row)
        raise
    # EDH's start runs in the launch worker: the record reads STOPPED with ``activity`` starting until the worker
    # records EDH's answer, or a read observes the desktop past stopped.
    return success(status_code=202, body={**_record(row), RESPONSE_FIELD_SESSION_BOOTSTRAP: outcome})


def _claim_credential(row, claim):
    """Stamp the row with ``claim``, a credential claim for a re-issue of its key, provided the row exists,
    is stored ACTIVE, carries no claim inside its window and no start under way; whether the row now holds
    it. The write is conditional, so of two renews, or a renew and the sweep's revoke, only one holds the
    row at a time; a claim older than the window, or dated further ahead than one, is taken over. A refused
    write the table shows carrying ``claim`` is a resend of one that landed. The row is brought to the item
    the claim left."""
    now = datetime.fromisoformat(claim)
    window = timedelta(seconds=CREDENTIAL_CLAIM_SECONDS)
    values = {':v0': claim, ':v1': _utc_now(), ':nullType': 'NULL', ':active': STATE_ACTIVE,
              ':claimCutoff': credential_claim_stamp(now - window),
              ':claimCeiling': credential_claim_stamp(now + window),
              ':startCutoff': start_stamp(now - timedelta(seconds=START_IN_PROGRESS_SECONDS))}
    # A cleared claim or start stamp is removed or written as None, which DynamoDB stores as NULL.
    condition = ("attribute_exists(bootstrapId) AND #state = :active"
                 " AND (attribute_not_exists(#a0) OR attribute_type(#a0, :nullType) OR #a0 < :claimCutoff"
                 " OR #a0 > :claimCeiling)"
                 " AND (attribute_not_exists(#start) OR attribute_type(#start, :nullType) OR #start < :startCutoff)")
    try:
        response = edh_session_table.update_item(
            Key={'bootstrapId': row['bootstrapId']},
            UpdateExpression="SET #a0 = :v0, #a1 = :v1",
            ConditionExpression=condition,
            ExpressionAttributeNames={'#a0': 'credentialClaimedAt', '#a1': 'updatedAt', '#state': 'state',
                                      '#start': 'startRequestedAt'},
            ExpressionAttributeValues=values,
            ReturnValues='ALL_NEW',
        )
    except ClientError as err:
        if err.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
            raise
        current = _stored_row(row)
        if not current or current.get('credentialClaimedAt') != claim:
            return False
        row.update(current)
        return True
    row.update(credentialClaimedAt=claim, updatedAt=values[':v1'])
    row.update(response.get('Attributes') or {})
    return True


def _settle_reissued_key(row, minted, claim):
    """Name the re-issued key on the row, provided the row still carries ``claim``, is ACTIVE and names the
    key it was read with; whether the row now names it. A refused write the table shows naming the key is a
    resend of one that landed. The key it replaces is left valid, since the desktop may still sign in with
    it, until its own expiry."""
    replaced = row.get('apiKeyId')
    attributes = {'apiKeyId': minted['apiKeyId'], 'keyExpiresAt': minted['expiresAt']}
    write = _row_write(row, attributes)
    write['ExpressionAttributeNames'].update({'#claim': 'credentialClaimedAt', '#state': 'state'})
    values = write['ExpressionAttributeValues']
    values.update({':claim': claim, ':active': STATE_ACTIVE})
    if replaced:
        read_key = "#a0 = :read"
        values[':read'] = replaced
    else:
        read_key = "(attribute_not_exists(#a0) OR attribute_type(#a0, :nullType) OR #a0 = :blank)"
        values.update({':nullType': 'NULL', ':blank': ''})
    write['ConditionExpression'] = f"#claim = :claim AND #state = :active AND {read_key}"
    try:
        edh_session_table.update_item(**write)
    except ClientError as err:
        if err.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
            raise
        current = _stored_row(row)
        if not current or current.get('apiKeyId') != minted['apiKeyId']:
            return False
        row.update(current)
        return True
    row.update(attributes)
    return True


def _release_credential_claim(row, claim):
    """Remove the row's credential claim, provided the row still carries ``claim``. A failure is logged and
    the claim left to age out of the window; it never changes the renew's own result."""
    attributes = {}
    write = _row_write(row, attributes)
    write['UpdateExpression'] += " REMOVE #claim"
    write['ExpressionAttributeNames']['#claim'] = 'credentialClaimedAt'
    write['ExpressionAttributeValues'][':claim'] = claim
    write['ConditionExpression'] = "#claim = :claim"
    try:
        edh_session_table.update_item(**write)
    except Exception as err:
        if not (isinstance(err, ClientError)
                and err.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException'):
            logger.exception(f"Credential claim release deferred for bootstrap {row['bootstrapId']}")
        else:
            logger.warning(f"Credential claim on bootstrap {row['bootstrapId']} was overtaken before its release")
        return
    row.update(attributes)
    row.pop('credentialClaimedAt', None)


def _release_reissued_claim(row, claim, minted, attributes):
    """Persist the secret's ``attributes`` (plus updatedAt) and remove the row's credential claim, provided
    the row still carries ``claim``, is ACTIVE and names the re-issued key; (whether the write landed, the
    row as the table held it when a refused write did not). A refused write the table shows released with
    the key named is a resend of one that landed."""
    write = _row_write(row, attributes)
    write['UpdateExpression'] += " REMOVE #claim"
    write['ExpressionAttributeNames'].update({'#claim': 'credentialClaimedAt', '#state': 'state', '#key': 'apiKeyId'})
    write['ExpressionAttributeValues'].update({':claim': claim, ':active': STATE_ACTIVE, ':minted': minted['apiKeyId']})
    write['ConditionExpression'] = "#claim = :claim AND #state = :active AND #key = :minted"
    try:
        edh_session_table.update_item(**write)
    except ClientError as err:
        if err.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
            raise
        current = _stored_row(row)
        if not current or current.get('credentialClaimedAt') or current.get('apiKeyId') != minted['apiKeyId']:
            return False, current
        row.update(current)
    else:
        row.update(attributes)
    row.pop('credentialClaimedAt', None)
    return True, None


def _delete_reissued_key(event, row, minted):
    """Delete the re-issued key's record, and nothing else. A failure is logged and the key left to the
    reconciler's orphan sweep."""
    try:
        bootstrap.delete_session_key(event, minted['apiKeyId'], bootstrap_id=row['bootstrapId'],
                                     user_id=row['userId'], actor=_requesting_user_id())
    except Exception:
        logger.exception(f"Re-issued session key {minted['apiKeyId']} could not be deleted; the reconciler's orphan "
                         f"sweep deletes it once it has expired, or once its desktop is no longer live and it has "
                         f"aged past the orphan grace")


def _take_back_unreleased_key(event, row, minted, attributes, current, claim):
    """Settle what a re-issue whose release was overtaken leaves, ``current`` being the row the refused
    release found. While that row is live the re-issued key stays with the desktop, which may be signing in
    with it, until its own expiry. Otherwise the key is deleted and the secret's value revoked, the
    container going with it when this re-issue created it and the row does not name it. A failure is
    logged; it never changes the renew's own result."""
    if current is not None and session_row_live(current, own_claim=claim):
        return
    _delete_reissued_key(event, row, minted)
    created_unnamed = (attributes.get('secretBoundInstanceId') == ''
                       and (current or {}).get('secretName') != attributes.get('secretName'))
    try:
        bootstrap.neutralise_session_secret(row['bootstrapId'], delete_secret=created_unnamed)
    except Exception:
        logger.exception(f"Session secret of bootstrap {row['bootstrapId']} could not be revoked after its re-issue "
                         f"was overtaken")


def _reissue_session_key(event, row):
    """Re-issue the session key of a desktop stored running, once its lease is renewed; the outcome, or
    None when no re-issue is attempted: an API-key caller, a row not stored ACTIVE, or a start under way.
    The row is claimed first and taken as the claim left it. The fresh key is named on the row before any
    secret holds it, so the secret only ever holds a key the row names: a key the row could not be settled
    with is deleted, and a secret write that fails deletes nothing. The key it replaces stays valid until
    its own expiry, since the desktop may still sign in with it. The claim is released with the secret's
    attributes while the row is still ACTIVE and names the fresh key; a release a stop or a delete
    overtook takes the fresh key back and revokes the secret's value, and one overtaken on a row that is
    still live leaves both with the desktop. A container the write created is bound to the desktop's
    instance. A table or bootstrap failure answers ``unavailable``; none changes the renew's own result."""
    if claims_and_roles.get('authMethod') == AUTH_METHOD_API_KEY:
        # A desktop's own session key keeps its lease alive but never mints or extends a key.
        return None
    if row.get('state') != STATE_ACTIVE or start_in_progress(row):
        return None
    if not bootstrap.bootstrap_applies(row):
        return bootstrap.BOOTSTRAP_DISABLED
    bootstrap_id = row['bootstrapId']
    claim = credential_claim_stamp(datetime.now(timezone.utc))
    try:
        claimed = _claim_credential(row, claim)
    except Exception:
        logger.exception(f"Session key re-issue unavailable for bootstrap {bootstrap_id}: the row could not be claimed")
        _release_credential_claim(row, claim)
        return bootstrap.BOOTSTRAP_UNAVAILABLE
    if not claimed:
        logger.info(f"Session key re-issue skipped for bootstrap {bootstrap_id}: the row is held")
        return bootstrap.BOOTSTRAP_UNAVAILABLE
    try:
        outcome, minted = bootstrap.mint_reissue_key(
            event, row, claims_and_roles.get('mfaEnabled', False),
            deadline=_bootstrap_deadline(MINT_RESERVE_SECONDS_RENEW))
    except Exception:
        logger.exception(f"Session key re-issue unavailable for bootstrap {bootstrap_id}")
        _release_credential_claim(row, claim)
        return bootstrap.BOOTSTRAP_UNAVAILABLE
    if minted is None:
        _release_credential_claim(row, claim)
        return outcome
    try:
        settled = _settle_reissued_key(row, minted, claim)
    except Exception:
        logger.exception(f"Session key re-issue for bootstrap {bootstrap_id} could not settle the row")
        settled = False
    if not settled:
        # The row changed under the claim -- stopped, deleted, or given another key -- or could not be
        # written, so the fresh key is taken back before any secret sees it.
        logger.warning(f"Session key re-issue for bootstrap {bootstrap_id} could not name the re-issued key on "
                       f"the row; the key is taken back")
        _delete_reissued_key(event, row, minted)
        _release_credential_claim(row, claim)
        return bootstrap.BOOTSTRAP_UNAVAILABLE
    try:
        attributes = bootstrap.write_reissued_secret(row, minted)
    except Exception:
        # The row names the fresh key and the secret still holds the one replaced, which stays valid until
        # its own expiry.
        logger.exception(f"Session secret write deferred for bootstrap {bootstrap_id}; the replaced key stays valid")
        _release_credential_claim(row, claim)
        return bootstrap.BOOTSTRAP_UNAVAILABLE
    try:
        released, current = _release_reissued_claim(row, claim, minted, attributes)
    except Exception:
        # The row names the key the secret now holds; the claim alone is released, or ages out of its window.
        logger.exception(f"Credential claim release deferred for bootstrap {bootstrap_id}")
        _release_credential_claim(row, claim)
        return bootstrap.BOOTSTRAP_UNAVAILABLE
    if not released:
        logger.warning(f"Session key re-issue for bootstrap {bootstrap_id} was overtaken before its release")
        _take_back_unreleased_key(event, row, minted, attributes, current, claim)
        _release_credential_claim(row, claim)
        return bootstrap.BOOTSTRAP_UNAVAILABLE
    if attributes.get('secretBoundInstanceId') == '' and not _bind_session_credential(row):
        return bootstrap.BOOTSTRAP_UNAVAILABLE
    return bootstrap.BOOTSTRAP_PROVISIONED


def renew_workstation(event, path):
    """Reset the caller's workstation lease to a new future expiry, clearing any stopped timestamp and the
    expiry code the lease left, and then re-issue the session key of a desktop stored running. The
    response and the audit record name the re-issue's outcome whenever one was attempted; a re-issue that
    fails answers ``unavailable``, and the lease and the audit record stand all the same."""
    _session_id, row, error = _owned_and_authorized(event, path, "POST")
    if error is not None:
        return error
    policy = read_lease_policy()
    if not policy['enabled']:
        return general_error(status_code=409,
                             body={'message': 'Leases are disabled for this deployment'}, event=event)
    if not row.get('leaseExpiresAt'):
        return general_error(status_code=409,
                             body={'message': 'This workstation has no lease to renew'}, event=event)
    expires_at = compute_expiry(datetime.now(timezone.utc), int(policy['leaseHours']))
    # A row deleted after it was read -- by the sweep's lease delete, say -- is refused as one read deleted is,
    # and the lease is not written over the deletion.
    if row.get('state') == STATE_DELETED or not _update_live_row(
            row, **_lease_cleared(row, leaseExpiresAt=expires_at)):
        return general_error(status_code=409,
                             body={'message': 'A deleted workstation cannot be renewed'}, event=event)
    try:
        outcome = _reissue_session_key(event, row)
    except Exception:
        logger.exception(f"Session key re-issue unavailable for bootstrap {row['bootstrapId']}")
        outcome = bootstrap.BOOTSTRAP_UNAVAILABLE
    audit = {"sessionId": row.get("sessionId"), "bootstrapId": row["bootstrapId"],
             "leaseExpiresAt": expires_at, "leaseHours": int(policy["leaseHours"])}
    body = _record(row)
    if outcome is not None:
        audit[RESPONSE_FIELD_SESSION_BOOTSTRAP] = outcome
        body[RESPONSE_FIELD_SESSION_BOOTSTRAP] = outcome
    log_actions(event, "edhWorkstationRenew", audit)
    return success(body=body)


def delete_workstation(event, path):
    session_id, row, error = _owned_and_authorized(event, path, "DELETE")
    if error is not None:
        return error
    if not row.get('sessionId'):
        # Nothing in EDH to delete. The launch record is removed once the worker is done with it,
        # which a CREATING row is only after the grace window.
        if row.get('state') == STATE_CREATING and not _creating_grace_elapsed(row):
            return general_error(status_code=409,
                                 body={'message': 'Workstation is still being created'}, event=event)
        _record_deleted(event, row)
        return success(body=_record(row))
    edh_uid = _caller_edh_uid()
    client = EdhClient(profile="api")
    try:
        _call_edh(event, client, "delete_desktop", "workstationDelete", edh_uid, edh_uid, session_id)
    except EdhNotFoundError:
        logger.info("EDH desktop already absent on delete; recording the deletion")
    except EdhOutcomeUnknownError as lost:
        desktop = _desktop_after_lost_answer(event, client, row, edh_uid, "workstationDelete", lost)
        # EDH reports every desktop it has not deleted.
        if desktop is not None:
            raise
    _record_deleted(event, row, connectionAvailable=False)
    return success(body=_record(row))


def _not_ready_response(event):
    return general_error(status_code=409,
                         body={'message': 'Workstation is not ready for connection'}, event=event)


def _not_connectable_response(event, row):
    """The 409 a connect or a desktop sign-in answers for an ACTIVE row found not connectable:
    ``DISPLAY_SESSION_ENDED`` or ``DESKTOP_ERROR`` with what to do when the row now records either
    (``connection_unavailable_reason``), else the generic not-ready answer."""
    reason = connection_unavailable_reason(row)
    if reason == CONNECTION_UNAVAILABLE_DISPLAY_SESSION_ENDED:
        logger.warning(f"EDH listed the running desktop of session {row.get('sessionId')} without a DCV session")
        return general_error(status_code=409, body={'code': CONNECTION_UNAVAILABLE_DISPLAY_SESSION_ENDED,
                                                    'message': DISPLAY_SESSION_ENDED_MESSAGE}, event=event)
    if reason == CONNECTION_UNAVAILABLE_DESKTOP_ERROR:
        return _desktop_error_response(event, row)
    return _not_ready_response(event)


def _desktop_error_response(event, row):
    """The 409 for a workstation that has run and that EDH reports in its error state (its Amazon DCV health check
    failed): ``DESKTOP_ERROR`` with what to do. A connect, a desktop sign-in and a start of it answer it."""
    logger.warning(f"EDH reports the desktop of session {row.get('sessionId')} in its error state")
    return general_error(status_code=409, body={'code': CONNECTION_UNAVAILABLE_DESKTOP_ERROR,
                                                'message': DESKTOP_ERROR_MESSAGE}, event=event)


def connect_workstation(event, path):
    """The DCV connection URL of the caller's ACTIVE session: the ``connection_string`` EDH's per-user
    listing renders for that one desktop while it is running; EDH issues its connection token on this
    call. A row in any other stored state is not ready and EDH is not asked; a desktop EDH reports running with a
    link that signs no user in, the fallback EDH lists when the DCV broker holds no session for it, is refused
    ``DISPLAY_SESSION_ENDED`` and the row records it. The read stamps ``connectionCheckedAt``, as the list and get
    routes' check of the display session does (``_check_display_session``). The URL is a credential and
    appears in the response body only. A caller that authenticated with an API key, a desktop's own
    temporary session key included, is refused: the URL is a credential for the desktop."""
    if claims_and_roles.get('authMethod') == AUTH_METHOD_API_KEY:
        return authorization_error(
            body={'message': 'Workstation connect is not available to API key sessions'}, event=event)
    session_id, row, error = _owned_and_authorized(event, path, "GET")
    if error is not None:
        return error
    if not row.get('sessionId'):
        return _no_session_response(event)
    if row.get('state') != STATE_ACTIVE:
        return _not_ready_response(event)
    edh_uid = _caller_edh_uid()
    client = EdhClient(profile="api")
    desktop = _call_edh(event, client, "get_desktop_connection", "workstationConnect", edh_uid, edh_uid,
                        row['sessionId'])
    desktop = _desktop_for_row(row, [desktop] if isinstance(desktop, dict) else [])
    if desktop is None:
        if row.get('connectionAvailable'):
            _update_row(row, connectionAvailable=False)
        return _not_ready_response(event)
    _observe_desktop(row, desktop, **{CONNECTION_CHECKED_AT_FIELD: _utc_now()})
    # _update_row mirrors its writes onto the row, so the row's connectionAvailable is now
    # observed_row_attributes' verdict: EDH reports the desktop running with a link that signs a user in.
    connection_string = desktop.get(EDH_FIELD_CONNECTION_STRING)
    if not row.get('connectionAvailable') or not isinstance(connection_string, str) or not connection_string:
        return _not_connectable_response(event, row)
    return success(body=ConnectResponseModel(
        sessionId=session_id, connectionUrl=connection_string, osFamily=row['osFamily']).dict())


def _windows_username(desktop, edh_uid):
    """The Windows account a desktop signs in with: the ``username`` query value of its connection string,
    else its EDH session owner, else the caller's EDH uid."""
    try:
        query = parse_qs(urlsplit(str(desktop.get(EDH_FIELD_CONNECTION_STRING) or '')).query)
    except ValueError:
        query = {}
    for value in query.get(WINDOWS_USERNAME_QUERY_FIELD, []):
        if value.strip():
            return value.strip()
    owner = str(desktop.get(EDH_FIELD_SESSION_OWNER) or '').strip()
    return owner or edh_uid


def os_sign_in(event, path):
    """How the caller signs in to the operating system of their ACTIVE desktop.

    Windows: the account the desktop's connection string names, with the password EDH generated for it
    (``desktopPassword``), or no password for a directory (``DOMAIN\\user``) account, which signs in with the
    user's own directory password (``directoryPassword``). The route answers only what connect would connect to,
    reads EDH once and stamps ``connectionCheckedAt`` as connect does; 409 while EDH lists no password yet.

    Linux: Amazon DCV signs the session in, so the answer is ``none`` with no password, and EDH is not asked:
    nothing it holds would change the answer. The stored row stands in for EDH's record: a row without a session,
    in a state other than ACTIVE, or stored not connectable is refused as connect's menu entry would be, and
    ``connectionCheckedAt`` is not stamped, since nothing observed the desktop.

    The password is a credential and appears in the response body only. A caller that authenticated with an API
    key, a desktop's own temporary session key included, is refused, as connect refuses it."""
    if claims_and_roles.get('authMethod') == AUTH_METHOD_API_KEY:
        return authorization_error(
            body={'message': 'Workstation desktop sign-in is not available to API key sessions'}, event=event)
    session_id, row, error = _owned_and_authorized(event, path, "GET")
    if error is not None:
        return error
    if not row.get('sessionId'):
        return _no_session_response(event)
    if row.get('state') != STATE_ACTIVE:
        return _not_ready_response(event)
    edh_uid = _caller_edh_uid()
    if row.get('osFamily') != OS_FAMILY_WINDOWS:
        if not row.get('connectionAvailable'):
            return _not_connectable_response(event, row)
        logger.info(f"Desktop sign-in details returned for session {session_id} to {_requesting_user_id()}")
        return success(body=OsSignInResponseModel(
            sessionId=session_id, osFamily=row['osFamily'], username=str(row.get('edhUid') or '') or edh_uid,
            credential=OS_SIGN_IN_NONE).dict())
    client = EdhClient(profile="api")
    desktop = _call_edh(event, client, "get_desktop_connection", "workstationOsSignIn", edh_uid, edh_uid,
                        row['sessionId'])
    desktop = _desktop_for_row(row, [desktop] if isinstance(desktop, dict) else [])
    if desktop is None:
        if row.get('connectionAvailable'):
            _update_row(row, connectionAvailable=False)
        return _not_ready_response(event)
    _observe_desktop(row, desktop, **{CONNECTION_CHECKED_AT_FIELD: _utc_now()})
    connection_string = desktop.get(EDH_FIELD_CONNECTION_STRING)
    if not row.get('connectionAvailable') or not isinstance(connection_string, str) or not connection_string:
        return _not_connectable_response(event, row)
    username = _windows_username(desktop, edh_uid)
    credential = OS_SIGN_IN_DIRECTORY_PASSWORD if '\\' in username else OS_SIGN_IN_DESKTOP_PASSWORD
    password = None
    if credential == OS_SIGN_IN_DESKTOP_PASSWORD:
        password = desktop.get(EDH_FIELD_LOCAL_ADMIN_PASSWORD)
        if not isinstance(password, str) or not password.strip():
            return general_error(status_code=409, body={'message': 'Windows password is not available yet'},
                                 event=event)
    logger.info(f"Desktop sign-in details returned for session {session_id} to {_requesting_user_id()}")
    return success(body=OsSignInResponseModel(
        sessionId=session_id, osFamily=row['osFamily'], username=username, credential=credential,
        password=password).dict())


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
def handle_get(event, path):
    if API_EDH_CATALOG_INSTANCE_TYPES.matches(path):
        return list_instance_types(event)
    if API_EDH_CATALOG_IMAGES.matches(path):
        return list_catalog_images(event)
    if API_EDH_CATALOG_LEASE.matches(path):
        return get_catalog_lease(event)
    if API_EDH_CATALOG_CAPACITY_RESERVATIONS.matches(path):
        return list_catalog_capacity_reservations(event)
    if API_EDH_WORKSTATIONS.matches(path):
        return list_workstations(event)
    if API_EDH_WORKSTATION.matches(path):
        return get_workstation(event, path)
    if API_EDH_WORKSTATION_CONNECT.matches(path):
        return connect_workstation(event, path)
    if API_EDH_WORKSTATION_OS_SIGN_IN.matches(path):
        return os_sign_in(event, path)
    return validation_error(body={'message': 'Unsupported route'}, event=event)


def handle_post(event, path):
    if API_EDH_WORKSTATIONS.matches(path):
        return create_workstation(event)
    if API_EDH_WORKSTATION_STOP.matches(path):
        return stop_workstation(event, path)
    if API_EDH_WORKSTATION_START.matches(path):
        return start_workstation(event, path)
    if API_EDH_WORKSTATION_RENEW.matches(path):
        return renew_workstation(event, path)
    return validation_error(body={'message': 'Unsupported route'}, event=event)


def handle_delete(event, path):
    if API_EDH_WORKSTATION.matches(path):
        return delete_workstation(event, path)
    return validation_error(body={'message': 'Unsupported route'}, event=event)


@audited_handler
@records_route_action
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    global claims_and_roles, request_deadline
    claims_and_roles = request_to_claims(event)
    request_deadline = _request_deadline(context)

    try:
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']

        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error(event=event)

        # The system identity is never an EDH principal.
        if claims_and_roles["tokens"][0] == SYSTEM_USER_ID:
            return authorization_error(event=event)

        if method == 'GET':
            return handle_get(event, path)
        elif method == 'POST':
            return handle_post(event, path)
        elif method == 'DELETE':
            return handle_delete(event, path)
        else:
            return validation_error(body={'message': "Method not allowed"}, event=event)

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except EdhError as e:
        logger.exception(f"EDH error: {type(e).__name__}")
        return map_edh_error_to_response(e, event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
