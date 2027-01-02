# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Kind create routes: a lane may give a job kind its own create route beside ``POST /jobs``.

The core jobs service serves each route with the same code path as ``POST /jobs``: Tier 1 on the route itself, then
``JobService.create_job`` (the kind's params model, the scope check, the kind's ``authorize``, the open-job cap, the
row written before the launch) and the same ``jobCreate`` audit record. A create route only changes where the
request arrives and how its params are put together from the path and the body; it decides nothing.

Use one when the request must reach the API on a path of its own, for example a kind whose body carries text that a
web ACL rule would read as an attack and that the operator exempts on that path only (for example a query kind
whose body carries typed search literals). The route is declared in the kind's lane (``common/addonJobKinds.py``
``ADDON_JOB_CREATE_ROUTES``), and the lane's deploy side attaches it to the jobs service
(``infra/common/jobKinds.ts`` ``JobKindDeployment.createRoutes``).
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, Tuple


@dataclass(frozen=True)
class JobCreateRoute:
    # An ``ApiRoute`` with ``POST`` (``common/apiRouteTypes.py``).
    route: Any
    kind_id: str
    # ``(path parameters, parsed JSON body) -> params`` for ``create_job``; the kind's params model validates them.
    params: Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]


def job_create_routes() -> Tuple[JobCreateRoute, ...]:
    """Every lane's create routes (core and custom declare none today)."""
    from common.addonJobKinds import ADDON_JOB_CREATE_ROUTES

    return tuple(ADDON_JOB_CREATE_ROUTES)
