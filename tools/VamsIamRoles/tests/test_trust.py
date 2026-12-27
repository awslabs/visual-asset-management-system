"""Trust guard: a wildcard Cognito audience, foreign principals and accounts, and the rest of the rules."""

import copy
import random
import unittest

from vams_iam_roles.errors import TrustGuardError
from vams_iam_roles.trust import check_trust, placeholder_audience, trust_problems

ACCOUNT = "111111111111"
PART = "aws"


def doc(*statements):
    return {"Version": "2012-10-17", "Statement": list(statements)}


def lambda_stmt():
    return {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "lambda.amazonaws.com"}}


def cognito_stmt(audience, operator="StringEquals", host="cognito-identity.amazonaws.com"):
    return {
        "Effect": "Allow",
        "Action": "sts:AssumeRoleWithWebIdentity",
        "Principal": {"Federated": host},
        "Condition": {operator: {f"{host}:aud": audience}, "ForAnyValue:StringLike": {f"{host}:amr": "unauthenticated"}},
    }


class TrustGuardTests(unittest.TestCase):
    def problems(self, *statements):
        return trust_problems(doc(*statements), ACCOUNT, PART)

    def test_service_principal_passes(self):
        self.assertEqual(self.problems(lambda_stmt()), [])

    def test_wildcard_audience_is_refused(self):
        found = self.problems(cognito_stmt("us-east-1:*"))
        self.assertTrue(any("wildcard condition value" in p for p in found), found)

    def test_wildcard_principal_is_refused(self):
        self.assertTrue(self.problems({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": "*"}))
        self.assertTrue(self.problems({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": "*"}}))

    def test_not_principal_is_refused(self):
        found = self.problems({"Effect": "Allow", "Action": "sts:AssumeRole", "NotPrincipal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"}})
        self.assertTrue(any("NotPrincipal" in p for p in found))

    def test_foreign_account_principal_is_refused(self):
        found = self.problems({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": "arn:aws:iam::222222222222:root"}})
        self.assertTrue(any("not an IAM role of account" in p for p in found))

    def test_own_account_role_principal_passes(self):
        self.assertEqual(self.problems({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:role/team/peer"}}), [])

    def test_a_role_name_that_contains_twelve_digits_is_not_mistaken_for_an_account(self):
        stmt = {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:role/peer-222222222222"}}
        self.assertEqual(self.problems(stmt), [])

    def test_principals_that_are_not_a_role_of_this_account_and_partition_are_refused(self):
        for principal in (
            f"arn:aws:iam::{ACCOUNT}:root",
            ACCOUNT,
            f"arn:aws:iam::{ACCOUNT}:user/alice",
            f"arn:aws:sts::{ACCOUNT}:assumed-role/peer/session",
            f"arn:aws-us-gov:iam::{ACCOUNT}:role/peer",
            f"arn:aws:iam::222222222222:role/peer",
            f"arn:aws:iam::{ACCOUNT}:role",
        ):
            stmt = {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": principal}}
            self.assertTrue(self.problems(stmt), principal)

    def test_a_trust_action_other_than_the_assume_family_is_refused(self):
        for action in ("sts:*", "*", "iam:PassRole", "sts:GetFederationToken", ["sts:AssumeRole", "sts:*"]):
            stmt = {"Effect": "Allow", "Action": action, "Principal": {"Service": "lambda.amazonaws.com"}}
            self.assertTrue(any("trust action" in p for p in self.problems(stmt)), action)
        for action in ("sts:AssumeRole", ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"]):
            self.assertEqual(self.problems({"Effect": "Allow", "Action": action, "Principal": {"Service": "lambda.amazonaws.com"}}), [])

    def test_a_trust_statement_without_effect_allow_is_refused(self):
        for effect in (None, "Deny"):
            stmt = {"Action": "sts:AssumeRole", "Principal": {"Service": "lambda.amazonaws.com"}}
            if effect:
                stmt["Effect"] = effect
            self.assertTrue(any("Effect" in p for p in self.problems(stmt)), effect)

    def test_a_not_like_operator_does_not_allow_a_wildcard_source_arn(self):
        for operator in ("ArnNotLike", "StringNotLike", "ArnLikeIfExists"):
            stmt = lambda_stmt()
            stmt["Condition"] = {operator: {"aws:SourceArn": f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:*"}, "StringEquals": {"aws:SourceAccount": ACCOUNT}}
            self.assertTrue(any("wildcard condition value" in p for p in self.problems(stmt)), operator)

    def test_foreign_source_account_is_refused(self):
        stmt = lambda_stmt()
        stmt["Condition"] = {"StringEquals": {"aws:SourceAccount": "222222222222"}}
        self.assertTrue(any("foreign account" in p for p in self.problems(stmt)))

    def test_foreign_principal_account_is_refused(self):
        stmt = lambda_stmt()
        stmt["Condition"] = {"StringEquals": {"aws:PrincipalAccount": "222222222222"}}
        self.assertTrue(any("foreign account" in p for p in self.problems(stmt)))

    def test_wildcard_in_source_arn_account_segment_is_refused(self):
        stmt = lambda_stmt()
        stmt["Condition"] = {"ArnLike": {"aws:SourceArn": "arn:aws:states:us-east-1:*:stateMachine:*"}}
        self.assertTrue(self.problems(stmt))
        stmt["Condition"] = {"ArnLike": {"aws:SourceArn": "arn:aws:states:*:111111111111:stateMachine:x"}}
        self.assertTrue(self.problems(stmt), "a wildcard Region is refused as well")

    def test_wildcard_in_own_account_source_arn_resource_is_allowed(self):
        stmt = lambda_stmt()
        stmt["Condition"] = {"ArnLike": {"aws:SourceArn": f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:*"}, "StringEquals": {"aws:SourceAccount": ACCOUNT}}
        self.assertEqual(self.problems(stmt), [])

    def test_the_own_account_pair_cdk_writes_for_step_functions_is_accepted_in_every_partition(self):
        for partition in ("aws", "aws-us-gov", "aws-eusc"):
            stmt = {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "states.amazonaws.com"}}
            stmt["Condition"] = {"ArnLike": {"aws:SourceArn": f"arn:{partition}:states:us-east-1:{ACCOUNT}:stateMachine:*"}, "StringEquals": {"aws:SourceAccount": ACCOUNT}}
            self.assertEqual(trust_problems({"Statement": [stmt]}, ACCOUNT, partition), [], partition)

    def test_a_wildcard_source_arn_without_a_matching_source_account_is_refused(self):
        arn = f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:*"
        cases = {
            "no source account": {"ArnLike": {"aws:SourceArn": arn}},
            "foreign source account": {"ArnLike": {"aws:SourceArn": arn}, "StringEquals": {"aws:SourceAccount": "222222222222"}},
            "source account under a like operator": {"ArnLike": {"aws:SourceArn": arn}, "StringLike": {"aws:SourceAccount": ACCOUNT}},
            "source account list with another account": {"ArnLike": {"aws:SourceArn": arn}, "StringEquals": {"aws:SourceAccount": [ACCOUNT, "222222222222"]}},
        }
        for name, condition in cases.items():
            with self.subTest(name):
                stmt = lambda_stmt()
                stmt["Condition"] = condition
                self.assertTrue(self.problems(stmt))

    def test_a_foreign_account_in_the_source_arn_is_refused_even_with_our_source_account(self):
        stmt = lambda_stmt()
        stmt["Condition"] = {"ArnLike": {"aws:SourceArn": "arn:aws:states:us-east-1:222222222222:stateMachine:*"}, "StringEquals": {"aws:SourceAccount": ACCOUNT}}
        self.assertTrue(any("outside account" in p for p in self.problems(stmt)))

    def test_source_arn_wildcard_under_an_exact_operator_is_refused(self):
        stmt = lambda_stmt()
        stmt["Condition"] = {"ArnEquals": {"aws:SourceArn": f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:*"}}
        self.assertTrue(self.problems(stmt))

    def test_source_arn_in_another_partition_is_refused(self):
        stmt = lambda_stmt()
        stmt["Condition"] = {"ArnLike": {"aws:SourceArn": f"arn:aws-us-gov:states:us-east-1:{ACCOUNT}:stateMachine:*"}}
        self.assertTrue(any("partition" in p for p in self.problems(stmt)))

    def test_non_cognito_federated_principal_is_refused(self):
        found = self.problems({"Effect": "Allow", "Action": "sts:AssumeRoleWithWebIdentity", "Principal": {"Federated": "accounts.example.test"}})
        self.assertTrue(any("federated principal" in p for p in found))

    def test_placeholder_is_accepted_only_under_string_equals(self):
        placeholder = placeholder_audience("us-east-1")
        self.assertEqual(self.problems(cognito_stmt(placeholder)), [])
        self.assertTrue(self.problems(cognito_stmt(placeholder, operator="StringLike")))
        self.assertTrue(self.problems(cognito_stmt(placeholder, operator="StringEqualsIfExists")))

    def test_cognito_principal_without_an_audience_is_refused(self):
        stmt = cognito_stmt("us-east-1:abc")
        del stmt["Condition"]["StringEquals"]
        self.assertTrue(any("audience" in p for p in self.problems(stmt)))

    def test_govcloud_cognito_host_is_accepted(self):
        stmt = cognito_stmt(placeholder_audience("us-gov-west-1"), host="cognito-identity-us-gov.amazonaws.com")
        self.assertEqual(trust_problems(doc(stmt), ACCOUNT, "aws-us-gov"), [])

    def test_non_literal_condition_value_is_refused(self):
        stmt = lambda_stmt()
        stmt["Condition"] = {"StringEquals": {"aws:SourceAccount": {"Ref": "AWS::AccountId"}}}
        self.assertTrue(any("non-literal" in p for p in self.problems(stmt)))

    def test_question_mark_wildcard_is_refused(self):
        stmt = lambda_stmt()
        stmt["Condition"] = {"StringEquals": {"sts:ExternalId": "abc?"}}
        self.assertTrue(self.problems(stmt))

    def test_token_text_in_a_principal_or_condition_is_refused(self):
        self.assertTrue(self.problems({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "${Token[TOKEN.1]}"}}))
        stmt = lambda_stmt()
        stmt["Condition"] = {"StringEquals": {"sts:ExternalId": "${Token[TOKEN.1]}"}}
        self.assertTrue(self.problems(stmt))

    def test_an_empty_trust_is_refused(self):
        self.assertTrue(trust_problems({"Statement": []}, ACCOUNT, PART))
        self.assertTrue(trust_problems({}, ACCOUNT, PART))
        self.assertTrue(trust_problems([], ACCOUNT, PART))

    def test_a_literal_foreign_cognito_audience_is_refused_unless_it_is_known(self):
        foreign = "us-east-1:aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        self.assertTrue(any("known identity pool" in p for p in self.problems(cognito_stmt(foreign))))
        self.assertEqual(trust_problems(doc(cognito_stmt(foreign)), ACCOUNT, PART, known_audiences=(foreign,)), [])

    def test_canonical_user_and_other_principal_kinds_are_refused(self):
        self.assertTrue(self.problems({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"CanonicalUser": "abc123"}}))

    def test_organisation_conditions_are_refused(self):
        for key in ("aws:PrincipalOrgID", "aws:PrincipalOrgPaths", "aws:SourceOrgID"):
            stmt = lambda_stmt()
            stmt["Condition"] = {"StringEquals": {key: "o-abcdefghij"}}
            self.assertTrue(any("organisation" in p for p in self.problems(stmt)), key)

    def test_every_spelling_of_the_audience_key_is_checked(self):
        placeholder = placeholder_audience("us-east-1")
        spelled = cognito_stmt(placeholder)
        spelled["Condition"]["StringEquals"]["Cognito-Identity.amazonaws.com:AUD"] = "us-east-1:7a1b2c3d-1111-4222-8333-444455556666"
        self.assertTrue(any("neither the placeholder nor a known identity pool" in p for p in self.problems(spelled)))
        # Only the spelling CDK writes is the audience condition the statement needs: another spelling alone stays refused.
        spelled["Condition"]["StringEquals"] = {"Cognito-Identity.amazonaws.com:AUD": placeholder}
        self.assertTrue(any("without an exact audience condition" in p for p in self.problems(spelled)))

    def test_a_wildcard_in_a_principal_is_named_as_a_wildcard(self):
        for kind, value in (("Service", "*.amazonaws.com"), ("AWS", f"arn:aws:iam::{ACCOUNT}:role/*"), ("Federated", "cognito-identity.amazonaws.co?")):
            with self.subTest(kind):
                found = self.problems({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {kind: value}})
                self.assertIn(f"wildcard {kind} principal", " ".join(found))

    def test_check_trust_raises_with_exit_5(self):
        with self.assertRaises(TrustGuardError) as raised:
            check_trust(doc({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": "*"}), ACCOUNT, PART)
        self.assertEqual(raised.exception.exit_code, 5)

    def test_no_random_mutation_widens_a_trust_unnoticed(self):
        """Property: every mutation that adds a wildcard or a foreign account to a passing document is refused."""
        rng = random.Random(2615)
        bases = [doc(lambda_stmt()), doc(cognito_stmt(placeholder_audience("us-east-1"))), doc({**lambda_stmt(), "Condition": {"StringEquals": {"aws:SourceAccount": ACCOUNT}}})]
        for base in bases:
            self.assertEqual(trust_problems(base, ACCOUNT, PART), [])

        def widen(document):
            statement = document["Statement"][rng.randrange(len(document["Statement"]))]
            choice = rng.randrange(5)
            if choice == 0:
                statement["Principal"] = "*"
            elif choice == 1:
                statement["Principal"] = {"AWS": rng.choice(["*", "222222222222", "arn:aws:iam::333333333333:role/x", "arn:aws:iam::*:root"])}
            elif choice == 2:
                statement.setdefault("Condition", {}).setdefault("StringEquals", {})["aws:SourceAccount"] = rng.choice(["*", "444444444444", "?"])
            elif choice == 3:
                statement.setdefault("Condition", {}).setdefault("StringLike", {})["sts:ExternalId"] = "x" + rng.choice(["*", "?"])
            else:
                statement["Principal"] = {"Federated": rng.choice(["*", "accounts.example.test"])}
            return document

        for _ in range(300):
            mutated = widen(copy.deepcopy(rng.choice(bases)))
            self.assertTrue(trust_problems(mutated, ACCOUNT, PART), mutated)


if __name__ == "__main__":
    unittest.main()
