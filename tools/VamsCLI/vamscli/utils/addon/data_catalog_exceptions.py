"""Exceptions of the Asset Data Catalog add-on commands and ``APIClient`` methods.

Every class derives from ``DataCatalogAPIError``, a ``BusinessLogicError`` that the ``data-catalog``
commands catch and report. The class names are what ``--json-output`` and the MCP tools report as
``error_type``; ``error_code`` is the ``code`` of the API's error body.
"""

from typing import Optional

from ..exceptions import BusinessLogicError


class DataCatalogAPIError(BusinessLogicError):
    """An Asset Data Catalog refusal; `error_code` is the handler's `code`."""

    error_code = ""

    def __init__(self, message: str, retry_after_seconds: Optional[int] = None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds
        # Carried into --json-output beside the error, as the API's own error body carries it.
        self.json_fields = {"code": self.error_code}


class DataCatalogNotEnabledError(DataCatalogAPIError):
    """The asset is not set for Data Catalog."""

    error_code = "DATA_CATALOG_NOT_ENABLED_FOR_ASSET"


class DataCatalogConflictError(DataCatalogAPIError):
    """The asset has a .vams-catalog/ folder without a valid .vams-catalog/schema.json."""

    error_code = "DATA_CATALOG_CATALOG_FOLDER_CONFLICT"


class DataCatalogTablesNotRegisteredError(DataCatalogAPIError):
    """The asset keeps a record of the table but its tables are not registered in AWS Glue (an unarchive without
    files). Restore the asset's files."""

    error_code = "DATA_CATALOG_TABLES_NOT_REGISTERED"


class DataCatalogQueryError(DataCatalogAPIError):
    """The query body or its table or columns were refused."""

    error_code = "DATA_CATALOG_QUERY_INVALID"


class DataCatalogScopeTooLargeError(DataCatalogAPIError):
    """The query scope holds more assets than a query may read."""

    error_code = "DATA_CATALOG_SCOPE_TOO_LARGE"


class DataCatalogQueryNotFoundError(DataCatalogAPIError):
    """The query does not exist, or belongs to another user."""

    error_code = "DATA_CATALOG_QUERY_NOT_FOUND"


class DataCatalogConcurrencyLimitError(DataCatalogAPIError):
    """429: no free query slot. Retry after `retry_after_seconds`."""

    error_code = "DATA_CATALOG_CONCURRENCY_LIMIT"

    def __init__(self, message: str, retry_after_seconds: Optional[int] = None):
        super().__init__(message, retry_after_seconds)
        self.json_fields["retryAfterSeconds"] = retry_after_seconds


class DataCatalogBytesBudgetExceededError(DataCatalogAPIError):
    """429: the user's hourly scan budget is used up. Retry after `retry_after_seconds`."""

    error_code = "DATA_CATALOG_BYTES_BUDGET_EXCEEDED"

    def __init__(self, message: str, retry_after_seconds: Optional[int] = None):
        super().__init__(message, retry_after_seconds)
        self.json_fields["retryAfterSeconds"] = retry_after_seconds


class DataCatalogRos2KindNotEnabledError(DataCatalogAPIError):
    """The ROS 2 job kind's sub-switch is off in this deployment."""

    error_code = "ROS2_KIND_NOT_ENABLED"


class DataCatalogRos2ActiveJobLimitError(DataCatalogAPIError):
    """429: the asset has the most ROS 2 jobs that may run at once. Wait for one to end."""

    error_code = "ROS2_ACTIVE_JOB_LIMIT"


DATA_CATALOG_ERROR_CLASSES = {
    cls.error_code: cls
    for cls in (
        DataCatalogNotEnabledError,
        DataCatalogConflictError,
        DataCatalogTablesNotRegisteredError,
        DataCatalogQueryError,
        DataCatalogScopeTooLargeError,
        DataCatalogQueryNotFoundError,
        DataCatalogConcurrencyLimitError,
        DataCatalogBytesBudgetExceededError,
        DataCatalogRos2KindNotEnabledError,
        DataCatalogRos2ActiveJobLimitError,
    )
}
