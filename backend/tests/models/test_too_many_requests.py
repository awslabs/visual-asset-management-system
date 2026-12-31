import inspect
import json
from unittest.mock import patch

import pytest

from backend.backend.models import common as response_models


@pytest.mark.unit
class TestTooManyRequests:
    def test_status_headers_and_body(self):
        response = response_models.too_many_requests(body={"message": "Slow down."}, retry_after_seconds=7)
        assert response["statusCode"] == 429
        assert response["isBase64Encoded"] is False
        assert response["headers"] == {**response_models.commonHeaders(), "Retry-After": "7"}
        assert json.loads(response["body"]) == {"message": "Slow down."}

    def test_retry_after_is_exposed_to_the_browser(self):
        assert "Retry-After" in response_models.commonHeaders()["Access-Control-Expose-Headers"]

    def test_it_logs_one_warning_without_the_body_and_writes_no_audit_record(self):
        with patch.object(response_models, "log_errors") as audit, \
                patch.object(response_models, "logger") as log:
            response_models.too_many_requests(body={"message": "Slow down."}, retry_after_seconds=60)
        audit.assert_not_called()
        assert log.warning.call_count == 1 and log.error.call_count == 0
        assert log.warning.call_args.kwargs["extra"] == {"statusCode": 429, "retryAfterSeconds": 60}
        assert "Slow down." not in str(log.warning.call_args)

    def test_it_takes_no_event(self):
        assert list(inspect.signature(response_models.too_many_requests).parameters) == [
            "body", "retry_after_seconds"]
