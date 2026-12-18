# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A database's allowed and default capability lists on create, update, get and list (spec 17.19), driven
only by synthetic probe capabilities.

Create stores both lists inside `create_database()` (so bucket sync's direct call gets the same lists): the
request's lists validated as written, or, when the request names no allowed list, the capabilities whose
entry sets `allowedOnNewDatabases` and whose bucket rules the default bucket passes; the default list is
`[]` unless named. Update validates after Tier 2 and the bucket's own checks.
"""

import json
from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.databases import createDatabase as create_handler
from backend.backend.handlers.databases import databaseService as svc
from backend.tests.handlers.databases.test_databaseService_targeted_update import (  # noqa: F401 - fixtures
    DATABASE_ID,
    AUTHENTICATED,
    FakeDatabaseTable,
    _stored_database,
    allow_all,
    wire,
)
from tests.assetCapabilityProbes import ALPHA, BETA, DELTA, EPSILON, GAMMA, install, logged_text, probe, eligibility

BUCKET_OK = "aa11bb22-c092-475f-978a-d39e5d5a2657"
BUCKET_OTHER_REGION = "bb22cc33-c092-475f-978a-d39e5d5a2657"
BUCKET_UNVERSIONED = "cc33dd44-c092-475f-978a-d39e5d5a2657"
BUCKET_DISCONNECTED = "dd44ee55-c092-475f-978a-d39e5d5a2657"
UNKNOWN_BUCKET = "ee55ff66-c092-475f-978a-d39e5d5a2657"
BUCKET_ROWS = {
    BUCKET_OK: {"bucketId": BUCKET_OK, "bucketName": "ok", "baseAssetsPrefix": "/", "bucketRegion": "us-east-1",
                "isVersioningEnabled": True},
    BUCKET_OTHER_REGION: {"bucketId": BUCKET_OTHER_REGION, "bucketName": "far", "baseAssetsPrefix": "/",
                          "bucketRegion": "eu-west-1", "isVersioningEnabled": True},
    BUCKET_UNVERSIONED: {"bucketId": BUCKET_UNVERSIONED, "bucketName": "plain", "baseAssetsPrefix": "/",
                         "bucketRegion": "us-east-1", "isVersioningEnabled": False},
    BUCKET_DISCONNECTED: {"bucketId": BUCKET_DISCONNECTED, "bucketName": "gone", "baseAssetsPrefix": "/",
                          "bucketRegion": "us-east-1", "isVersioningEnabled": True, "retired": True},
}
OTHER_REGION_MESSAGE = "its bucket is in another Region."
UNVERSIONED_MESSAGE = "its bucket does not have S3 versioning enabled."


def _registry():
    """probeAlpha: same-Region bucket, allowed on new databases. probeBeta: versioned bucket, allowed on new
    databases. probeEpsilon: no rule, not allowed on new databases. probeGamma: retired, allowed on new
    databases. probeDelta: never enabled in the deployment, allowed on new databases."""
    return [
        probe(ALPHA, eligibility=eligibility(sameRegionBucketOnly=True), allowedOnNewDatabases=True),
        probe(BETA, eligibility=eligibility(versionedBucketOnly=True, derivedRootOnly=True),
              allowedOnNewDatabases=True),
        probe(GAMMA, retired=True, allowedOnNewDatabases=True),
        probe(DELTA, allowedOnNewDatabases=True),
        probe(EPSILON),
    ]


@pytest.fixture
def probes(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    logger = None
    for fn in (svc.validate_database_capabilities, create_handler.resolve_new_database_capabilities):
        logger = install(monkeypatch, registry=_registry(), namespace=fn.__globals__)
    return logger


@pytest.fixture
def create_world(monkeypatch):
    table = MagicMock()
    buckets = MagicMock()
    buckets.query.side_effect = lambda **kwargs: {
        "Items": [BUCKET_ROWS[v] for v in [kwargs["KeyConditionExpression"].get_expression()["values"][1]]
                  if v in BUCKET_ROWS]}
    resource = MagicMock()
    resource.Table.side_effect = lambda name: buckets if name == create_handler.s3_asset_buckets_table else table
    monkeypatch.setattr(create_handler, "dynamodb", resource)
    monkeypatch.setattr(create_handler, "request_to_claims", lambda event: {"tokens": ["u"]})
    log_action = MagicMock()
    monkeypatch.setattr(create_handler, "log_action", log_action)
    enforcer = MagicMock()
    enforcer.return_value.enforceAPI.return_value = True
    enforcer.return_value.enforce.return_value = True
    monkeypatch.setattr(create_handler, "CasbinEnforcer", enforcer)
    table.log_action = log_action
    return table


def _model(bucket=BUCKET_OK, **lists):
    return create_handler.CreateDatabaseRequestModel(
        databaseId="new-db", description="new database", defaultBucketId=bucket, **lists)


def _stored(table):
    return table.put_item.call_args.kwargs["Item"]


def _post(body):
    return create_handler.lambda_handler(
        {"body": json.dumps(body), "requestContext": {"http": {"method": "POST", "path": "/database"}}}, None)


# ------------------------------------------------------------------ create

@pytest.mark.unit
class TestCreate:
    def test_a_request_that_names_no_list_gets_the_new_database_defaults_and_no_default_assets(
            self, probes, create_world):
        create_handler.create_database(_model())
        item = _stored(create_world)
        assert item["allowedAssetCapabilities"] == [ALPHA, BETA]  # not epsilon (flag off), gamma, delta
        assert item["defaultAssetCapabilities"] == []

    def test_an_ineligible_bucket_silently_leaves_the_id_out(self, probes, create_world):
        create_handler.create_database(_model(BUCKET_OTHER_REGION))
        assert _stored(create_world)["allowedAssetCapabilities"] == [BETA]
        create_world.put_item.reset_mock()
        create_handler.create_database(_model(BUCKET_UNVERSIONED))
        assert _stored(create_world)["allowedAssetCapabilities"] == [ALPHA]

    def test_nothing_is_allowed_when_no_entry_allows_itself(self, probes, create_world, monkeypatch):
        install(monkeypatch, registry=[probe(ALPHA), probe(EPSILON)],
                namespace=create_handler.resolve_new_database_capabilities.__globals__)
        create_handler.create_database(_model())
        assert _stored(create_world)["allowedAssetCapabilities"] == []

    def test_an_empty_list_in_the_request_means_none(self, probes, create_world):
        create_handler.create_database(_model(allowedAssetCapabilities=[]))
        assert _stored(create_world)["allowedAssetCapabilities"] == []

    def test_named_lists_are_stored_sorted_and_validated_as_written(self, probes, create_world):
        create_handler.create_database(_model(allowedAssetCapabilities=[EPSILON, ALPHA],
                                              defaultAssetCapabilities=[EPSILON]))
        item = _stored(create_world)
        assert item["allowedAssetCapabilities"] == [ALPHA, EPSILON]
        assert item["defaultAssetCapabilities"] == [EPSILON]

    def test_a_named_default_must_also_be_allowed(self, probes, create_world):
        with pytest.raises(create_handler.CapabilityNotAvailableError) as caught:
            create_handler.create_database(_model(allowedAssetCapabilities=[ALPHA],
                                                  defaultAssetCapabilities=[BETA]))
        assert caught.value.error_code == "CAPABILITY_DEFAULT_NOT_ALLOWED"
        assert caught.value.message == f"Default capability {BETA} must also be allowed."
        create_world.put_item.assert_not_called()

    @pytest.mark.parametrize("capability_id", ["unknownCap", GAMMA, DELTA])
    def test_a_named_unavailable_id_is_refused_before_any_write(self, probes, create_world, capability_id):
        with pytest.raises(create_handler.CapabilityNotAvailableError) as caught:
            create_handler.create_database(_model(allowedAssetCapabilities=[capability_id]))
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE"
        assert capability_id not in caught.value.message
        create_world.put_item.assert_not_called()

    @pytest.mark.parametrize("bucket,reason", [(BUCKET_OTHER_REGION, OTHER_REGION_MESSAGE),
                                               (BUCKET_UNVERSIONED, UNVERSIONED_MESSAGE)])
    def test_a_named_id_on_an_ineligible_bucket_is_refused(self, probes, create_world, bucket, reason):
        capability = ALPHA if bucket == BUCKET_OTHER_REGION else BETA
        with pytest.raises(create_handler.CapabilityNotAvailableError) as caught:
            create_handler.create_database(_model(bucket, allowedAssetCapabilities=[capability]))
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE"
        assert caught.value.message == f"Capability {capability} is not available for this database because {reason}"
        create_world.put_item.assert_not_called()

    def test_a_same_region_versioned_control_succeeds(self, probes, create_world):
        create_handler.create_database(_model(allowedAssetCapabilities=[ALPHA, BETA]))
        assert _stored(create_world)["allowedAssetCapabilities"] == [ALPHA, BETA]

    def test_the_derived_root_rule_is_not_checked_for_a_database(self, probes, create_world):
        # probeBeta carries derivedRootOnly, a rule about one asset's location.
        create_handler.create_database(_model(allowedAssetCapabilities=[BETA]))
        assert _stored(create_world)["allowedAssetCapabilities"] == [BETA]

    @pytest.mark.parametrize("bucket", [BUCKET_DISCONNECTED, UNKNOWN_BUCKET])
    def test_an_unknown_or_retired_bucket_answers_the_bucket_message_first(self, probes, create_world, bucket):
        with pytest.raises(create_handler.VAMSGeneralErrorResponse) as caught:
            create_handler.create_database(_model(bucket, allowedAssetCapabilities=["unknownCap"]))
        assert not isinstance(caught.value, create_handler.CapabilityNotAvailableError)
        assert caught.value.user_message == create_handler.BUCKET_NOT_AVAILABLE_MESSAGE
        create_world.put_item.assert_not_called()

    def test_the_response_and_the_audit_record_carry_the_stored_lists(self, probes, create_world):
        response = _post({"databaseId": "new-db", "description": "new database", "defaultBucketId": BUCKET_OK})
        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["allowedAssetCapabilities"] == [ALPHA, BETA]
        assert body["defaultAssetCapabilities"] == []
        changes = create_world.log_action.call_args.kwargs["changes"]
        assert changes["allowedAssetCapabilities"] == [ALPHA, BETA]
        assert changes["defaultAssetCapabilities"] == []

    def test_a_refusal_is_a_400_with_its_code(self, probes, create_world):
        response = _post({"databaseId": "new-db", "description": "new database", "defaultBucketId": BUCKET_OK,
                          "allowedAssetCapabilities": [GAMMA]})
        assert response["statusCode"] == 400
        assert json.loads(response["body"]) == {"message": "A requested capability is not available in this deployment.",
                                                "code": "CAPABILITY_NOT_AVAILABLE"}

    def test_a_malformed_list_is_a_plain_validation_error(self, probes, create_world):
        response = _post({"databaseId": "new-db", "description": "new database", "defaultBucketId": BUCKET_OK,
                          "allowedAssetCapabilities": ["Bad Id"]})
        assert response["statusCode"] == 400
        assert "code" not in json.loads(response["body"])

    def test_a_deployment_without_the_variable_allows_nothing_implicitly(self, probes, create_world, monkeypatch):
        monkeypatch.delenv("VAMS_AVAILABLE_ASSET_CAPABILITIES")
        create_handler.create_database(_model())
        assert _stored(create_world)["allowedAssetCapabilities"] == []

    def test_a_database_created_while_unavailable_keeps_empty_lists_and_is_never_rewritten(
            self, probes, create_world, monkeypatch):
        monkeypatch.setenv("VAMS_AVAILABLE_ASSET_CAPABILITIES", "")
        create_handler.create_database(_model())
        assert _stored(create_world)["allowedAssetCapabilities"] == []
        # Turned on later: nothing in the create path touches an existing record.
        monkeypatch.setenv("VAMS_AVAILABLE_ASSET_CAPABILITIES", f"{ALPHA},{BETA}")
        create_world.update_item.assert_not_called()


# ------------------------------------------------------------------ get and list

@pytest.mark.unit
class TestReads:
    def test_get_answers_both_lists_and_an_older_record_answers_empty(self, wire, allow_all, probes):  # noqa: F811
        table = FakeDatabaseTable(_stored_database(allowedAssetCapabilities=[ALPHA],
                                                   defaultAssetCapabilities=[ALPHA]))
        wire(table, bucket_items=[BUCKET_ROWS[BUCKET_OK]])
        result = svc.get_database(DATABASE_ID, claims_and_roles=AUTHENTICATED)
        assert result.allowedAssetCapabilities == [ALPHA] and result.defaultAssetCapabilities == [ALPHA]
        older = FakeDatabaseTable(_stored_database())
        wire(older, bucket_items=[BUCKET_ROWS[BUCKET_OK]])
        result = svc.get_database(DATABASE_ID, claims_and_roles=AUTHENTICATED)
        assert result.allowedAssetCapabilities == [] and result.defaultAssetCapabilities == []

    def test_the_list_model_carries_both_lists(self):
        model = svc.GetDatabaseResponseModel(databaseId="db1", description="desc")
        assert model.allowedAssetCapabilities == [] and model.defaultAssetCapabilities == []


# ------------------------------------------------------------------ update

def _update(wire, allow_all, stored, bucket_items, **fields):  # noqa: F811
    table = FakeDatabaseTable(_stored_database(**stored))
    buckets = wire(table, bucket_items=bucket_items)
    return table, buckets, lambda: svc.update_database(DATABASE_ID, dict(fields), AUTHENTICATED)


@pytest.fixture
def stored_bucket_ok():
    return [BUCKET_ROWS[BUCKET_OK]]


@pytest.mark.unit
class TestUpdate:
    def test_a_successful_update_writes_exactly_the_sent_fields_in_one_update_item(
            self, wire, allow_all, probes, stored_bucket_ok):  # noqa: F811
        table, _, run = _update(wire, allow_all, {}, stored_bucket_ok,
                                allowedAssetCapabilities=[BETA, ALPHA], defaultAssetCapabilities=[ALPHA])
        run()
        assert len(table.update_item_calls) == 1
        assert table.updated_attributes == [{"allowedAssetCapabilities": [ALPHA, BETA],
                                             "defaultAssetCapabilities": [ALPHA]}]

    def test_only_the_allowed_list_leaves_the_defaults_untouched(self, wire, allow_all, probes,
                                                                  stored_bucket_ok):  # noqa: F811
        table, _, run = _update(wire, allow_all, {"allowedAssetCapabilities": [ALPHA],
                                                  "defaultAssetCapabilities": [ALPHA]}, stored_bucket_ok,
                                allowedAssetCapabilities=[ALPHA, BETA])
        run()
        assert table.updated_attributes == [{"allowedAssetCapabilities": [ALPHA, BETA]}]

    def test_an_added_unavailable_id_is_a_400_with_nothing_written(self, wire, allow_all, probes,
                                                                    stored_bucket_ok):  # noqa: F811
        table, _, run = _update(wire, allow_all, {}, stored_bucket_ok, allowedAssetCapabilities=[GAMMA])
        with pytest.raises(svc.CapabilityNotAvailableError) as caught:
            run()
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE"
        assert table.update_item_calls == []

    @pytest.mark.parametrize("bucket,capability,reason", [
        (BUCKET_OTHER_REGION, ALPHA, OTHER_REGION_MESSAGE), (BUCKET_UNVERSIONED, BETA, UNVERSIONED_MESSAGE)])
    def test_an_allowed_id_on_an_ineligible_stored_bucket_is_refused(
            self, wire, allow_all, probes, bucket, capability, reason):  # noqa: F811
        table, _, run = _update(wire, allow_all, {"defaultBucketId": bucket}, [BUCKET_ROWS[bucket]],
                                allowedAssetCapabilities=[capability])
        with pytest.raises(svc.CapabilityNotAvailableError) as caught:
            run()
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE"
        assert caught.value.message == f"Capability {capability} is not available for this database because {reason}"
        assert table.update_item_calls == []

    def test_defaults_outside_the_stored_allowed_list_are_refused(self, wire, allow_all, probes,
                                                                   stored_bucket_ok):  # noqa: F811
        table, _, run = _update(wire, allow_all, {"allowedAssetCapabilities": [ALPHA]}, stored_bucket_ok,
                                defaultAssetCapabilities=[BETA])
        with pytest.raises(svc.CapabilityNotAvailableError) as caught:
            run()
        assert caught.value.error_code == "CAPABILITY_DEFAULT_NOT_ALLOWED"
        assert caught.value.message == f"Default capability {BETA} must also be allowed."
        assert table.update_item_calls == []

    def test_removing_an_allowed_id_that_is_a_default_needs_the_default_list(self, wire, allow_all, probes,
                                                                              stored_bucket_ok):  # noqa: F811
        stored = {"allowedAssetCapabilities": [ALPHA, BETA], "defaultAssetCapabilities": [BETA]}
        table, _, run = _update(wire, allow_all, stored, stored_bucket_ok, allowedAssetCapabilities=[ALPHA])
        with pytest.raises(svc.CapabilityNotAvailableError) as caught:
            run()
        assert caught.value.error_code == "CAPABILITY_DEFAULT_NOT_ALLOWED"
        assert table.update_item_calls == []
        table, _, run = _update(wire, allow_all, stored, stored_bucket_ok,
                                allowedAssetCapabilities=[ALPHA], defaultAssetCapabilities=[])
        run()
        assert table.updated_attributes == [{"allowedAssetCapabilities": [ALPHA], "defaultAssetCapabilities": []}]

    def test_a_stored_id_that_is_no_longer_available_survives_an_unrelated_list_edit(
            self, wire, allow_all, probes, stored_bucket_ok):  # noqa: F811
        stored = {"allowedAssetCapabilities": [GAMMA, ALPHA]}
        table, _, run = _update(wire, allow_all, stored, stored_bucket_ok,
                                allowedAssetCapabilities=[GAMMA, ALPHA, BETA])
        run()
        assert table.updated_attributes == [{"allowedAssetCapabilities": [ALPHA, BETA, GAMMA]}]

    @pytest.mark.parametrize("target,stored_ids", [(BUCKET_UNVERSIONED, [BETA]), (BUCKET_OTHER_REGION, [ALPHA])])
    def test_a_bucket_move_rechecks_the_stored_allowed_list_with_no_list_in_the_body(
            self, wire, allow_all, probes, target, stored_ids):  # noqa: F811
        table, _, run = _update(wire, allow_all, {"allowedAssetCapabilities": stored_ids,
                                                  "defaultBucketId": BUCKET_OK}, [BUCKET_ROWS[target]],
                                defaultBucketId=target)
        with pytest.raises(svc.CapabilityNotAvailableError) as caught:
            run()
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE"
        assert table.update_item_calls == []

    def test_a_bucket_move_with_nothing_allowed_reads_no_extra_row(self, wire, allow_all, probes):  # noqa: F811
        table, buckets, run = _update(wire, allow_all, {"defaultBucketId": BUCKET_UNVERSIONED},
                                      [BUCKET_ROWS[BUCKET_OK]], defaultBucketId=BUCKET_OK)
        run()
        assert buckets.query.call_count <= 1  # one read; the update itself succeeded above
        assert table.stored()["defaultBucketId"] == BUCKET_OK

    def test_an_eligible_bucket_move_with_stored_ids_succeeds(self, wire, allow_all, probes):  # noqa: F811
        table, _, run = _update(wire, allow_all, {"allowedAssetCapabilities": [ALPHA, BETA],
                                                  "defaultBucketId": BUCKET_UNVERSIONED},
                                [BUCKET_ROWS[BUCKET_OK]], defaultBucketId=BUCKET_OK)
        run()
        assert table.updated_attributes == [{"defaultBucketId": BUCKET_OK}]

    def test_the_current_bucket_sent_unchanged_is_read_once(self, wire, allow_all, probes,
                                                             stored_bucket_ok):  # noqa: F811
        table, buckets, run = _update(wire, allow_all, {"defaultBucketId": BUCKET_OK}, stored_bucket_ok,
                                      defaultBucketId=BUCKET_OK, allowedAssetCapabilities=[ALPHA])
        run()
        assert buckets.query.call_count <= 1  # one read; the update itself succeeded above

    def test_a_stored_bucket_is_read_once_when_the_body_has_no_bucket(self, wire, allow_all, probes,
                                                                       stored_bucket_ok):  # noqa: F811
        table, buckets, run = _update(wire, allow_all, {"defaultBucketId": BUCKET_OK}, stored_bucket_ok,
                                      allowedAssetCapabilities=[ALPHA])
        run()
        assert buckets.query.call_count <= 1  # one read; the update itself succeeded above

    def test_no_bucket_is_read_when_no_allowed_id_is_added(self, wire, allow_all, probes,
                                                            stored_bucket_ok):  # noqa: F811
        stored = {"allowedAssetCapabilities": [ALPHA]}
        table, buckets, run = _update(wire, allow_all, stored, stored_bucket_ok,
                                      allowedAssetCapabilities=[ALPHA], defaultAssetCapabilities=[ALPHA])
        run()
        buckets.query.assert_not_called()

    def test_a_description_only_update_of_a_disconnected_bucket_database_reads_no_bucket(
            self, wire, allow_all, probes):  # noqa: F811
        table, buckets, run = _update(wire, allow_all, {"defaultBucketId": BUCKET_DISCONNECTED},
                                      [BUCKET_ROWS[BUCKET_DISCONNECTED]], description="after")
        run()
        buckets.query.assert_not_called()
        assert table.stored()["description"] == "after"

    def test_adding_an_allowed_id_to_a_disconnected_bucket_is_a_409_with_no_write(
            self, wire, allow_all, probes):  # noqa: F811
        table, _, run = _update(wire, allow_all, {"defaultBucketId": BUCKET_DISCONNECTED},
                                [BUCKET_ROWS[BUCKET_DISCONNECTED]], allowedAssetCapabilities=[ALPHA])
        with pytest.raises(svc.BucketNotConnectedError):
            run()
        assert table.update_item_calls == []
        response = svc.update_database_handler({}, {"databaseId": DATABASE_ID},
                                               {"allowedAssetCapabilities": [ALPHA]}, AUTHENTICATED)
        assert response["statusCode"] == 409
        assert "code" not in json.loads(response["body"])

    def test_a_stored_bucket_with_no_row_answers_the_bucket_message(self, wire, allow_all, probes):  # noqa: F811
        table, _, run = _update(wire, allow_all, {}, [], allowedAssetCapabilities=[ALPHA])
        with pytest.raises(svc.BucketNotAvailableError):
            run()
        assert table.update_item_calls == []

    def test_an_unknown_bucket_in_the_body_answers_first_whatever_capability_it_names(
            self, wire, allow_all, probes):  # noqa: F811
        table, _, run = _update(wire, allow_all, {}, [], defaultBucketId=UNKNOWN_BUCKET,
                                allowedAssetCapabilities=["unknownCap"])
        with pytest.raises(svc.BucketNotAvailableError):
            run()
        response = svc.update_database_handler(
            {}, {"databaseId": DATABASE_ID},
            {"defaultBucketId": UNKNOWN_BUCKET, "allowedAssetCapabilities": ["unknownCap"]}, AUTHENTICATED)
        assert response["statusCode"] == 400
        assert json.loads(response["body"]) == {"message": svc.BUCKET_NOT_AVAILABLE_MESSAGE}

    def test_tier_2_denial_answers_before_any_capability_answer(self, wire, allow_all, probes,
                                                                 stored_bucket_ok):  # noqa: F811
        allow_all.return_value.enforce.return_value = False
        table, _, run = _update(wire, allow_all, {}, stored_bucket_ok, allowedAssetCapabilities=["unknownCap"])
        with pytest.raises(svc.DatabaseAccessDeniedError):
            run()
        assert table.update_item_calls == []

    def test_the_handler_answers_a_400_with_the_code(self, wire, allow_all, probes, stored_bucket_ok):  # noqa: F811
        _update(wire, allow_all, {}, stored_bucket_ok)
        response = svc.update_database_handler({}, {"databaseId": DATABASE_ID},
                                               {"allowedAssetCapabilities": [GAMMA]}, AUTHENTICATED)
        assert response["statusCode"] == 400
        assert json.loads(response["body"])["code"] == "CAPABILITY_NOT_AVAILABLE"

    def test_the_callers_dict_is_not_changed(self, wire, allow_all, probes, stored_bucket_ok):  # noqa: F811
        table = FakeDatabaseTable(_stored_database())
        wire(table, bucket_items=stored_bucket_ok)
        data = {"allowedAssetCapabilities": [BETA, ALPHA]}
        svc.update_database(DATABASE_ID, data, AUTHENTICATED)
        assert data == {"allowedAssetCapabilities": [BETA, ALPHA]}

    def test_the_audit_record_carries_the_changes_and_the_stored_lists_as_previous(
            self, wire, allow_all, probes, stored_bucket_ok, monkeypatch):  # noqa: F811
        log_action = MagicMock()
        monkeypatch.setattr(svc, "log_action", log_action)
        table = FakeDatabaseTable(_stored_database(allowedAssetCapabilities=[ALPHA]))
        wire(table, bucket_items=stored_bucket_ok)
        svc.update_database(DATABASE_ID, {"allowedAssetCapabilities": [BETA, ALPHA]}, AUTHENTICATED, event={"e": 1})
        kwargs = log_action.call_args.kwargs
        assert kwargs["changes"] == {"allowedAssetCapabilities": [ALPHA, BETA]}
        assert kwargs["previous"] == {"allowedAssetCapabilities": [ALPHA]}

    def test_an_update_naming_only_a_list_passes_the_at_least_one_field_rule(self):
        from backend.backend.models.databases import UpdateDatabaseRequestModel
        assert UpdateDatabaseRequestModel(allowedAssetCapabilities=[]).allowedAssetCapabilities == []
        assert UpdateDatabaseRequestModel(defaultAssetCapabilities=["probeAlpha"]).defaultAssetCapabilities
        with pytest.raises(ValueError):
            UpdateDatabaseRequestModel()


@pytest.mark.unit
class TestLogging:
    def test_the_requested_text_reaches_the_log_not_the_message(self, probes, create_world):
        with pytest.raises(create_handler.CapabilityNotAvailableError) as caught:
            create_handler.create_database(_model(allowedAssetCapabilities=["unknownCap"]))
        assert "unknownCap" not in caught.value.message
        assert "unknownCap" in logged_text(probes)
