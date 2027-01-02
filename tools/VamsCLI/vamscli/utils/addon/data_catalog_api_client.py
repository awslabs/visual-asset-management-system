"""``APIClient`` methods for the Asset Data Catalog add-on routes (``/addon/data-catalog/*``).

``DataCatalogAPIClientMixin`` is one of the mixins ``utils/addon_api_client.AddonAPIClientMixin``
aggregates, so each method here is an ordinary ``APIClient`` method that the ``data-catalog`` commands
(``commands/addon/data_catalog.py``) and the MCP server call. Endpoint paths come from
``vamscli.addon_constants`` and the exceptions from ``utils/addon/data_catalog_exceptions.py``. The core
``_api_error_code`` and ``_api_error_message`` are imported where they are called: ``utils/api_client.py``
imports this module before it has finished loading.

Every method returns the parsed response body unchanged. Result cells keep every digit because nothing
here converts a number (the API sends integers beyond 2^53 as strings, and Python ints have no bound).
"""

from typing import Any, Dict, NoReturn, Optional

import requests

from ...addon_constants import (
    API_ADDON_DATA_CATALOG_ASSET_STATUS, API_ADDON_DATA_CATALOG_ASSET_SCHEMA,
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS, API_ADDON_DATA_CATALOG_ASSET_QUERIES,
    API_ADDON_DATA_CATALOG_DATABASE_SCHEMA, API_ADDON_DATA_CATALOG_DATABASE_QUERIES,
    API_ADDON_DATA_CATALOG_QUERY, API_ADDON_DATA_CATALOG_QUERY_RESULTS, API_ADDON_DATA_CATALOG_QUERY_RESOLVE,
    API_ADDON_DATA_CATALOG_ROS2_JOB, API_ADDON_DATA_CATALOG_ROS2_JOB_PROMOTE, API_ADDON_DATA_CATALOG_ROS2_JOBS,
)
from ..exceptions import APIError, GlobalInfrastructureError, RateLimitExceededError
from ..request_paths import route_path
from .data_catalog_exceptions import DATA_CATALOG_ERROR_CLASSES


def _retry_after_seconds(response) -> Optional[int]:
    """Seconds to wait: the body's `retryAfterSeconds` when it is an int, else the `Retry-After` header."""
    try:
        body = response.json() if getattr(response, "content", None) else None
    except Exception:
        body = None
    value = body.get("retryAfterSeconds") if isinstance(body, dict) else None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return int(response.headers.get("Retry-After"))
    except (TypeError, ValueError, AttributeError):
        return None


def _raise_data_catalog_error(error: requests.exceptions.HTTPError) -> NoReturn:
    """Raise the typed error for a non-2xx answer: by the body's `code`, else by status."""
    from ..api_client import _api_error_code, _api_error_message

    response = error.response
    status = getattr(response, "status_code", None)
    message = _api_error_message(response, f"HTTP {status}")
    code = _api_error_code(response)
    error_class = DATA_CATALOG_ERROR_CLASSES.get(code) if code else None
    if error_class is not None:
        raise error_class(message, _retry_after_seconds(response)) from error
    if status == 429:
        # A registered refusal text that came without its code.
        raise RateLimitExceededError(message) from error
    raise APIError(message) from error


class DataCatalogAPIClientMixin:
    """API client methods for the Asset Data Catalog add-on."""

    def _data_catalog_request(self, verb: str, endpoint: str, **kwargs) -> Dict[str, Any]:
        try:
            response = getattr(self, verb)(endpoint, include_auth=True, raise_http_errors=True, **kwargs)
            return response.json()
        except requests.exceptions.HTTPError as error:
            _raise_data_catalog_error(error)
        except GlobalInfrastructureError:
            raise
        except Exception as e:
            raise APIError(f"Asset Data Catalog request failed: {e}") from e

    def get_asset_data_catalog_status(self, database_id: str, asset_id: str) -> Dict[str, Any]:
        """Read an asset's catalog status (route A1, GET .../assets/{assetId}/status)."""
        return self._data_catalog_request(
            "get", route_path(API_ADDON_DATA_CATALOG_ASSET_STATUS, databaseId=database_id, assetId=asset_id))

    def get_asset_data_catalog_schema(self, database_id: str, asset_id: str) -> Dict[str, Any]:
        """Read an asset's catalog tables and columns (route A2, GET .../assets/{assetId}/schema)."""
        return self._data_catalog_request(
            "get", route_path(API_ADDON_DATA_CATALOG_ASSET_SCHEMA, databaseId=database_id, assetId=asset_id))

    def reprocess_asset_data_catalog(self, database_id: str, asset_id: str,
                                     relative_file_key: Optional[str] = None) -> Dict[str, Any]:
        """Queue a catalog rebuild for an asset, or for one file of it (route A3, POST .../reprocess)."""
        body: Dict[str, Any] = {}
        if relative_file_key is not None:
            body["relativeFileKey"] = relative_file_key
        return self._data_catalog_request(
            "post", route_path(API_ADDON_DATA_CATALOG_ASSET_REPROCESS, databaseId=database_id, assetId=asset_id),
            json=body)

    def query_asset_data_catalog(self, database_id: str, asset_id: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """Start a JSON-DSL query on one asset's tables (route A4, POST .../assets/{assetId}/queries).

        A query is billed for the data it scans."""
        return self._data_catalog_request(
            "post", route_path(API_ADDON_DATA_CATALOG_ASSET_QUERIES, databaseId=database_id, assetId=asset_id),
            json=query)

    def get_database_data_catalog_schema(self, database_id: str) -> Dict[str, Any]:
        """Read the combined catalog schema of a database (route A5, GET .../database/{databaseId}/schema)."""
        return self._data_catalog_request(
            "get", route_path(API_ADDON_DATA_CATALOG_DATABASE_SCHEMA, databaseId=database_id))

    def query_database_data_catalog(self, database_id: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """Start a JSON-DSL query across a database's cataloged assets (route A6, POST .../queries).

        A query is billed for the data it scans."""
        return self._data_catalog_request(
            "post", route_path(API_ADDON_DATA_CATALOG_DATABASE_QUERIES, databaseId=database_id), json=query)

    def get_data_catalog_query(self, query_id: str) -> Dict[str, Any]:
        """Read a query's status (route A7, GET /addon/data-catalog/queries/{queryId})."""
        return self._data_catalog_request("get", route_path(API_ADDON_DATA_CATALOG_QUERY, queryId=query_id))

    def cancel_data_catalog_query(self, query_id: str) -> Dict[str, Any]:
        """Cancel a query (route A7, DELETE /addon/data-catalog/queries/{queryId})."""
        return self._data_catalog_request("delete", route_path(API_ADDON_DATA_CATALOG_QUERY, queryId=query_id))

    def get_data_catalog_query_results(self, query_id: str, starting_token: Optional[str] = None,
                                       page_size: Optional[int] = None) -> Dict[str, Any]:
        """Read one page of a succeeded query's rows (route A8, GET .../queries/{queryId}/results)."""
        params: Dict[str, Any] = {}
        if starting_token is not None:
            params["startingToken"] = starting_token
        if page_size is not None:
            params["pageSize"] = page_size
        return self._data_catalog_request(
            "get", route_path(API_ADDON_DATA_CATALOG_QUERY_RESULTS, queryId=query_id), params=params)

    def resolve_data_catalog_query_files(self, query_id: str, starting_token: Optional[str] = None,
                                         page_size: Optional[int] = None) -> Dict[str, Any]:
        """Page the files a `files`-mode query matched (route A9, POST .../queries/{queryId}/resolve)."""
        body: Dict[str, Any] = {}
        if starting_token is not None:
            body["startingToken"] = starting_token
        if page_size is not None:
            body["pageSize"] = page_size
        return self._data_catalog_request(
            "post", route_path(API_ADDON_DATA_CATALOG_QUERY_RESOLVE, queryId=query_id), json=body)

    # ROS 2 jobs ------------------------------------------------------------------------------------------------

    def start_data_catalog_ros2_job(self, database_id: str, asset_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """Start a ROS 2 job on a bag of the asset (POST .../assets/{assetId}/ros2-jobs). Answers the job (202)."""
        return self._data_catalog_request(
            "post", route_path(API_ADDON_DATA_CATALOG_ROS2_JOBS, databaseId=database_id, assetId=asset_id), json=body)

    def list_data_catalog_ros2_jobs(self, database_id: str, asset_id: str) -> Dict[str, Any]:
        """The asset's ROS 2 jobs, newest first (GET .../assets/{assetId}/ros2-jobs)."""
        return self._data_catalog_request(
            "get", route_path(API_ADDON_DATA_CATALOG_ROS2_JOBS, databaseId=database_id, assetId=asset_id))

    def get_data_catalog_ros2_job(self, database_id: str, asset_id: str, job_id: str,
                                  outputs_start: Optional[int] = None,
                                  outputs_page_size: Optional[int] = None) -> Dict[str, Any]:
        """A ROS 2 job with one page of its outputs (GET .../ros2-jobs/{jobId})."""
        params: Dict[str, Any] = {}
        if outputs_start is not None:
            params["outputsStart"] = outputs_start
        if outputs_page_size is not None:
            params["outputsPageSize"] = outputs_page_size
        return self._data_catalog_request(
            "get", route_path(API_ADDON_DATA_CATALOG_ROS2_JOB, databaseId=database_id, assetId=asset_id, jobId=job_id),
            params=params)

    def cancel_data_catalog_ros2_job(self, database_id: str, asset_id: str, job_id: str) -> Dict[str, Any]:
        """Cancel an active ROS 2 job (DELETE .../ros2-jobs/{jobId})."""
        return self._data_catalog_request(
            "delete", route_path(API_ADDON_DATA_CATALOG_ROS2_JOB, databaseId=database_id, assetId=asset_id,
                                 jobId=job_id))

    def promote_data_catalog_ros2_job(self, database_id: str, asset_id: str, job_id: str,
                                      body: Dict[str, Any], start: Optional[int] = None) -> Dict[str, Any]:
        """Copy one batch of a job's outputs into a folder of the asset (POST .../ros2-jobs/{jobId}/promote)."""
        params: Dict[str, Any] = {} if start is None else {"start": start}
        return self._data_catalog_request(
            "post", route_path(API_ADDON_DATA_CATALOG_ROS2_JOB_PROMOTE, databaseId=database_id, assetId=asset_id,
                               jobId=job_id), json=body, params=params)
