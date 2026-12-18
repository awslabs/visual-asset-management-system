"""The continuation tokens of a schema sweep (POST /compliance/sweep/{schemaName}) and of Evaluate
All (POST /compliance/evaluate/{databaseId}) are sealed like the listings' (`common.pagingToken`).

The world is test_complianceDenialsAcrossDatabases': the production enforcer of the shipped Compliance
Admin template scoped to one database (OWN), a GLOBAL schema bound to OWN and 46 other databases, and
compliance records for one asset in OWN and one in each of five other databases. A sweep reads the
schema's records across every bound database, so its cursor can be a record of a database the caller
may not evaluate. The page size and the per-call cap are lowered so a handful of records gives
several calls; the token is built the same way with the shipped 200 / 200.
"""
import base64
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from backend.tests.handlers.compliance.test_complianceDenialsAcrossDatabases import (  # noqa: F401
    COMPLIANCE_ADMIN, OTHERS, OWN, PARENT, SCHEMA, USER_ID, _World, _real_permission_constants,
)
from backend.tests.handlers.compliance._harness import body_of, claims_for, request_binding, rest_event
from backend.tests.pagingTokenAssertions import (
    assert_token_reveals_nothing, bound_as, cursor_of, token_for,
)
from common import pagingToken
from handlers.compliance import complianceEvaluateService as evaluate_svc
from common.validators import validate_asset_id
from models.compliance import EvaluateDatabaseRequestModel, SweepSchemaRequestModel

SWEEP_PATH = f"/compliance/sweep/{SCHEMA}"
EVALUATE_PATH = f"/compliance/evaluate/{OWN}"
# Every id a token of this world could carry: the records of the five other databases, and the caller's.
IDS = [OWN, PARENT, SCHEMA] + OTHERS[:5] + [f"asset-{other}" for other in OTHERS[:5]]
INVALID = "Invalid pagination token"
# The purpose these tokens are sealed for (complianceEvaluateService.SWEEP_TOKEN_PURPOSE).
PURPOSE = "complianceSweep"


@pytest.fixture
def world():
    with _World(*COMPLIANCE_ADMIN) as active:
        records = active.doubles["complianceAssetStateStorage"]

        def evaluation(database_id, asset_id, *_):
            # An evaluation records its start on the row first, so a page read again skips it.
            records.update_item(Key={"databaseId": database_id, "assetId": asset_id},
                                UpdateExpression="SET lastEvaluatedAt = :at",
                                ExpressionAttributeValues={":at": datetime.now(timezone.utc).isoformat()})
            return {"evaluationId": f"e-{asset_id}", "verdict": "compliant"}

        with patch.object(evaluate_svc, "SWEEP_PAGE_SIZE", 4), \
                patch.object(evaluate_svc, "MAX_SWEEP_ASSETS", 1), \
                patch.object(evaluate_svc, "run_evaluation_for_asset", side_effect=evaluation):
            yield active


def _sweep(world, token=None, path=SWEEP_PATH, params=None):
    body = {"startingToken": token} if token else {}
    return world.call(evaluate_svc, "POST", path, params or {"schemaName": SCHEMA}, body=body)


def _evaluate_all(world, token=None, database_id=OWN):
    body = {"startingToken": token} if token else {}
    return world.call(evaluate_svc, "POST", f"/compliance/evaluate/{database_id}",
                      {"databaseId": database_id}, body=body)


def _walk(world, call, limit=30):
    """Follow NextToken until a call returns none: `(tokens, assets evaluated)`."""
    tokens, evaluated, token = [], [], None
    for _ in range(limit):
        response = call(world, token)
        assert response["statusCode"] == 200, response
        body = body_of(response)
        evaluated += [(entry["databaseId"], entry["assetId"]) for entry in body["assetsTriggered"]]
        token = body.get("NextToken")
        if not token:
            return tokens, evaluated
        tokens.append(token)
    raise AssertionError(f"the walk did not end in {limit} calls")


def _refused(response):
    assert response["statusCode"] == 400, response
    assert body_of(response)["message"] == INVALID


def _plain(value):
    """A token in the earlier, plain form: Base64 of the JSON walk position."""
    return base64.b64encode(json.dumps(value).encode("utf-8")).decode("utf-8")


def _sealed_for(path, value, user=USER_ID, purpose=PURPOSE):
    """A token this deployment would seal for `user`'s POST on `path` carrying `value`."""
    return token_for(value, **request_binding(rest_event("POST", path, {}), user), purpose=purpose)


def _first_sweep_token(world):
    token = body_of(_sweep(world)).get("NextToken")
    assert token, "the first call of the walk leaves records to read"
    return token


@pytest.mark.unit
class TestTheSweepTokenNamesNothing:

    def test_every_sweep_token_is_sealed_and_the_walk_evaluates_only_the_callers_database(self, world):
        tokens, evaluated = _walk(world, _sweep)
        assert tokens, "the walk takes more than one call"
        for token in tokens:
            assert token.startswith(pagingToken.TOKEN_VERSION_PREFIX)
            assert_token_reveals_nothing(token, *IDS)
        # Control: the walk's position does reach the other databases' records; only sealed.
        binding = request_binding(rest_event("POST", SWEEP_PATH, {}), USER_ID)
        inside = [cursor_of(token, **binding, purpose=PURPOSE) for token in tokens]
        assert {(position.get("cursor") or {}).get("databaseId") for position in inside} & set(OTHERS)
        assert evaluated and {database_id for database_id, _ in evaluated} == {OWN}
        assert len(evaluated) == len(set(evaluated))

    def test_every_evaluate_all_token_is_sealed_and_the_walk_ends(self, world):
        tokens, evaluated = _walk(world, _evaluate_all)
        assert tokens, "the walk takes more than one call"
        for token in tokens:
            assert token.startswith(pagingToken.TOKEN_VERSION_PREFIX)
            assert_token_reveals_nothing(token, *IDS)
        assert {database_id for database_id, _ in evaluated} == {OWN}


@pytest.mark.unit
class TestAHandMadeOrOtherTokenIsRefused:

    def test_a_hand_made_token_naming_another_databases_record_is_refused(self, world):
        forged = _plain({"sweepStartedAt": datetime.now(timezone.utc).isoformat(), "phase": "evaluate",
                         "cursor": {"schemaName": SCHEMA, "complianceState": "compliant",
                                    "databaseId": OTHERS[2], "assetId": f"asset-{OTHERS[2]}"}})
        _refused(_sweep(world, forged))

    def test_a_token_of_the_earlier_form_is_refused_on_both_routes(self, world):
        earlier = _plain({"sweepStartedAt": datetime.now(timezone.utc).isoformat()})
        _refused(_sweep(world, earlier))
        _refused(_evaluate_all(world, earlier))

    def test_a_plain_token_with_a_well_formed_position_is_refused_on_evaluate_all(self, world):
        # Every field the walk checks is valid: only the token's form is wrong.
        plain = _plain({"sweepStartedAt": datetime.now(timezone.utc).isoformat(), "phase": "evaluate",
                        "cursor": {"databaseId": OWN, "assetId": PARENT}})
        _refused(_evaluate_all(world, plain))
        # Control: the same position sealed for this route goes on.
        sealed = _sealed_for(EVALUATE_PATH, json.loads(base64.b64decode(plain)))
        assert _evaluate_all(world, sealed)["statusCode"] == 200

    def test_the_token_resumes_only_its_own_walk(self, world):
        token = _first_sweep_token(world)
        # Control: the token goes on with its own walk.
        assert _sweep(world, token)["statusCode"] == 200
        # Another user.
        with patch.object(evaluate_svc, "request_to_claims", claims_for("another-user")):
            _refused(_sweep(world, token))
        # Another route of the same service, and another schema's sweep.
        _refused(_evaluate_all(world, token))
        _refused(_sweep(world, token, path="/compliance/sweep/another-schema",
                        params={"schemaName": "another-schema"}))
        # One character changed.
        middle = len(token) // 2
        tampered = token[:middle] + ("A" if token[middle] != "A" else "B") + token[middle + 1:]
        _refused(_sweep(world, tampered))

    def test_an_evaluate_all_token_is_refused_on_another_database(self, world):
        token = body_of(_evaluate_all(world)).get("NextToken")
        assert token
        assert _evaluate_all(world, token)["statusCode"] == 200
        _refused(_evaluate_all(world, token, database_id=OTHERS[0]))
        _refused(_sweep(world, token))

    def test_a_listing_token_for_the_same_request_is_refused(self, world):
        position = {"sweepStartedAt": datetime.now(timezone.utc).isoformat(), "phase": "evaluate"}
        _refused(_sweep(world, _sealed_for(SWEEP_PATH, position, purpose="list")))
        # Control: the same position sealed for the sweep goes on.
        assert _sweep(world, _sealed_for(SWEEP_PATH, position))["statusCode"] == 200

    def test_an_expired_token_is_refused(self, world):
        token = _first_sweep_token(world)
        later = pagingToken.time.time() + pagingToken.TOKEN_TTL_SECONDS + 5
        with patch.object(pagingToken.time, "time", return_value=later):
            _refused(_sweep(world, token))


@pytest.mark.unit
class TestASealedTokenStillHasToNameThisWalk:
    """The checks on the position inside the token still apply to a token the server sealed."""

    @pytest.mark.parametrize("position", [
        [],
        {"sweepStartedAt": "yesterday"},
        {"sweepStartedAt": "FUTURE", "phase": "evaluate"},
        {"sweepStartedAt": "2026-01-01T00:00:00+00:00"},
        {"sweepStartedAt": "2026-01-01T00:00:00+00:00", "phase": "elsewhere"},
        {"sweepStartedAt": "2026-01-01T00:00:00+00:00", "phase": "evaluate",
         "cursor": {"schemaName": "another-schema", "complianceState": "compliant",
                    "databaseId": OWN, "assetId": PARENT}},
        {"sweepStartedAt": "2026-01-01T00:00:00+00:00", "phase": "register", "databaseId": OWN,
         "cursor": {"databaseId": OTHERS[0], "assetId": "a"}},
    ], ids=["not-an-object", "not-a-date", "in-the-future", "no-phase", "unknown-phase",
            "another-schemas-cursor", "a-cursor-of-another-database"])
    def test_a_sealed_position_that_is_not_this_walks_is_refused(self, world, position):
        if isinstance(position, dict) and position.get("sweepStartedAt") == "FUTURE":
            position = dict(position, sweepStartedAt=(
                datetime.now(timezone.utc) + timedelta(days=1)).isoformat())
        _refused(_sweep(world, _sealed_for(SWEEP_PATH, position)))
        _refused(_evaluate_all(world, _sealed_for(EVALUATE_PATH, position)))


@pytest.mark.unit
@pytest.mark.parametrize("asset_id", ["a" * 256, "資" * 256], ids=["ascii", "non-ascii"])
def test_a_token_for_the_longest_ids_is_accepted_back_by_the_request_model(asset_id):
    """A record key of the longest ids a record can hold, as a sweep or Evaluate All page can end on
    (a deleted database's id, a 256-character asset id, 256 the asset id limit, of non-ASCII
    characters, each written as `\\uXXXX` in the sealed JSON), gives a token the next call's request
    model accepts."""
    # Control: one character fewer passes the asset id validation (whose pattern stops at 255).
    assert validate_asset_id("assetId", asset_id[:255])[0]
    database_id = "d" * 63 + "#deleted"
    cursors = [
        {"schemaName": "s" * 63, "complianceState": "pending_evaluation",
         "databaseId": database_id, "assetId": asset_id},
        {"databaseId": database_id, "assetId": asset_id},
    ]
    for phase, registering, cursor in ((evaluate_svc.SWEEP_PHASE_EVALUATE, None, cursors[0]),
                                       (evaluate_svc.SWEEP_PHASE_REGISTER, database_id, cursors[1])):
        with bound_as(USER_ID, "POST", SWEEP_PATH):
            started = datetime.now(timezone.utc)
            token = evaluate_svc._sweep_token(started, phase, registering, cursor)
            # A walk sent back to its first page after a binding change also carries the instant
            # it has seen binding changes up to.
            restarted = evaluate_svc._sweep_token(started, phase, registering, cursor,
                                                  bindings_seen_at=started + timedelta(minutes=1))
        for model in (SweepSchemaRequestModel, EvaluateDatabaseRequestModel):
            assert model(startingToken=token).startingToken == token
            assert model(startingToken=restarted).startingToken == restarted
