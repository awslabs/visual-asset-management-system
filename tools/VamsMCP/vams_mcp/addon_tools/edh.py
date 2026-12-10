"""MCP tools for the EDH Workstations add-on routes (``/addon/edh/*``).

``register`` is one of the modules ``addon_tools.register_addon_tools`` calls, so ``server.py``
registers these tools after its own and before a fork's. The add-on's handlers return no ``message``
envelope, and its list routes return every row in one ``{"Items": [...]}`` page (EDH itself does not
paginate), so these tools hand the body back directly rather than through ``paginate()``. The tools
are registered only when the profile's feature-switch snapshot carries ``FEATURE``
(``addon_tools.register_addon_tools``), so a deployment without the add-on lists none of them. Each
tool still opens with ``client.require_feature``: a container-job or AMI recipe tool on a deployment
without that optional feature answers the CLI's "not enabled" message before any request is made, as
does any tool after the profile signs in to a deployment without the add-on while the server runs.
``get_edh_workstation_connect`` sits with the writes: it changes nothing, but it issues a desktop
credential. No tool reaches the desktop sign-in of a workstation.

The tool descriptions are written for the agent and held to a budget (Mandatory Rules 11 and 12 of
``tools/VamsMCP/CLAUDE.md``); the full field reference of the add-on's records is its guide,
``documentation/docusaurus-site/docs/developer/addon/edh-workstations/``.
"""

import uuid
from typing import Any, Callable, Dict, List, Optional

from vamscli.addon_constants import (
    EDH_AMI_RECIPES_DISABLED_MESSAGE,
    EDH_CONTAINERS_DISABLED_MESSAGE,
    EDH_WORKSTATIONS_DISABLED_MESSAGE,
    FEATURE_EDH_AMI_RECIPES,
    FEATURE_EDH_CONTAINERS,
    FEATURE_EDH_WORKSTATIONS,
)

# One annotation per gate tier (vams_mcp/annotations.py); the compute tools take the *_COMPUTE ones.
from ..annotations import COMPUTE, DESTRUCTIVE, DESTRUCTIVE_COMPUTE, READ, WRITE

# The switch whose presence in the profile's snapshot registers these tools.
FEATURE = FEATURE_EDH_WORKSTATIONS

# The read tool that shows whether a non-read call of these tools took effect, by the first fragment
# of the tool name that matches (addon_tools.addon_outcome_checks). Each read tool is in every tool
# set that holds the tools it checks (tests/test_toolsets.py).
OUTCOME_CHECKS = (
    ("edh_container", "list_edh_container_jobs"),
    ("edh_ami_recipe_build", "list_edh_ami_recipe_builds"),
    ("edh_ami_recipe", "list_edh_ami_recipes"),
    ("edh_capacity_reservation", "list_edh_admin_capacity_reservations"),
    ("edh_admin_instance", "list_edh_admin_instances"),
    ("edh_admin_settings", "get_edh_admin_settings"),
    ("edh_vdi_image", "list_edh_admin_images"),
    ("edh_simulation_image", "list_edh_admin_images"),
    ("edh_workstation", "list_edh_workstations"),
)


def register(
    mcp: Any,
    client: Any,
    config: Any,
    tool_result: Callable[[Callable[..., Any]], Callable[..., Any]],
) -> None:
    """Register the EDH Workstations tools on ``mcp``: the reads always, the writes under
    ``config.enable_writes`` and the destructive tools under ``config.enable_destructive``."""

    # --- Read tools (always registered) -----------------------------------

    @mcp.tool(title="List my EDH workstations", annotations=READ)
    @tool_result
    def list_edh_workstations() -> Dict[str, Any]:
        """Use to see the signed-in user's EDH GPU workstations and follow a launch or start. Returns `Items`
        (complete, not paginated; only the user's own). Each row carries
        `bootstrapId` (always present; every session tool takes it, or `sessionId`, as `session_id`),
        `sessionId` (null until EDH assigns it), `name`, `state` (CREATING|ACTIVE|STOPPED|DELETED|ORPHANED),
        `activity` (`starting` from a start until the desktop is connectable, `stopping`, or null),
        `instanceType`, `osFamily`, `connectionAvailable`, `connectionUnavailableReason`
        (`DISPLAY_SESSION_ENDED`: stop, then start, to reconnect; `DESKTOP_ERROR`: in error in EDH, disk
        kept: wait, or stop, then start), the lease fields and the capacity
        reservation fields (`capacityReservationFallbackReason` `full` or `ended`).

        `lastError` says why a launch ended ORPHANED (e.g. CAPACITY_UNAVAILABLE, QUOTA_EXCEEDED) or why a
        STOPPED row's last start failed (CAPACITY_UNAVAILABLE, RESERVATION_FULL, RESERVATION_ENDED,
        START_FAILED), with `startFailure` (`errorCode`, `availabilityZone`, `observedAt`). START_STALLED
        on a CREATING row with `activity` null: EDH has not finished a start after 30 minutes; stop it with
        stop_edh_workstation, then start it again. LAUNCH_STALLED there: EDH has not placed a new launch
        after 3 hours; delete it with delete_edh_workstation, or wait. `edhFailure`, captured from
        EDH: `event` (`placement_failed` or `session-failed`), `errorCode`, `operation`,
        `checkpoint`, `observedAt`.

        Image fields: `imageName`, `recipeId`, `recipeDisplayName`,
        `recipeVersion`, `latestRecipeVersion` and `imageLatest` (`recipeId` null for a baseline image;
        `imageLatest`
        false only when a newer AVAILABLE build exists). To use the newest AVAILABLE build, launch a new
        workstation. Reading it makes EDH issue no connection token."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.list_edh_workstations()

    @mcp.tool(title="Get EDH workstation", annotations=READ)
    @tool_result
    def get_edh_workstation(session_id: str) -> Dict[str, Any]:
        """Use to read one of the user's EDH workstations by `session_id` (its `sessionId`, or its
        `bootstrapId`, which works at any time; follow a launch by it). Another user's workstation is not
        found. Carries the fields of a list_edh_workstations row: `activity`, `lastError` (START_STALLED
        and LAUNCH_STALLED among its codes; delete a LAUNCH_STALLED one with delete_edh_workstation, or
        wait; once EDH reports such a launch in error it reads ORPHANED with LAUNCH_ERROR, never
        `DESKTOP_ERROR`, and a row carrying both is the launch stall), `startFailure`, `edhFailure` (the AWS error code and operation, or the setup
        checkpoint, VAMS captured from EDH for a failed launch; null when none was captured),
        `connectionAvailable`,
        `connectionUnavailableReason` (`DISPLAY_SESSION_ENDED` when the display session ended,
        `DESKTOP_ERROR` when EDH reports the workstation in error), and
        the image fields `imageName`, `recipeId`, `recipeDisplayName`, `recipeVersion`,
        `latestRecipeVersion` and `imageLatest` as a list_edh_workstations row does. Reading it makes
        EDH issue no connection
        token."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.get_edh_workstation(session_id)

    @mcp.tool(title="List EDH launch images", annotations=READ)
    @tool_result
    def list_edh_catalog_images() -> Dict[str, Any]:
        """Use before create_edh_workstation to pick an image the user may launch. `Items` (not paginated)
        carry `imageId` (pass as `image_id`), `name`, `osFamily` (pass as `os_family`), `architecture` (the
        image's CPU architecture, e.g. `x86_64` or `arm64`, or null when EDH reports none), `rootSize`,
        `description` and `category`: `amiRecipe` (with `recipeId`, `recipeDisplayName`, `recipeVersion`)
        or `baseline`; recipe images are listed first. A recipe image may carry `launchInstanceTypes` (the
        instance types the image's recipe offers its desktops, in the recipe's order; absent for every
        other image) and `defaultInstanceType` (the first of those types a launch of the image accepts;
        absent when none is accepted). Choose the `instance_type` by `architecture` and
        `launchInstanceTypes` (see list_edh_catalog_instance_types)."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.list_edh_catalog_images()

    @mcp.tool(title="List EDH instance types", annotations=READ)
    @tool_result
    def list_edh_catalog_instance_types() -> Dict[str, Any]:
        """Use before create_edh_workstation to pick an `instance_type`. `Items` (not paginated, `g5.2xlarge`
        before `g5.12xlarge`) of `{instanceType, architectures}` plus EC2's `vcpus`, `memoryGiB` and `gpus`
        (`{count, manufacturer, name, memoryGiB, share}`, `share` only for a type given part of a GPU;
        `[]` for a type without GPUs), the three absent when EC2 could not be read or does not offer the
        type in the Region. A type runs an image when the image's `architecture` is null, the type's
        `architectures` is empty, or it contains the image's architecture, and an image that carries
        `launchInstanceTypes` is offered only the types it lists; pass only such a type to
        `create_edh_workstation`. A 502 means EDH lists no desktop profile with the configured id."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.list_edh_catalog_instance_types()

    @mcp.tool(title="Get EDH lease policy", annotations=READ)
    @tool_result
    def get_edh_catalog_lease() -> Dict[str, Any]:
        """The workstation lease policy as configured by the administrator, as
        `{"lease": {enabled, leaseHours, forced, graceHours}}` (no audit fields). When leases are
        disabled, `enabled` is false and the other fields are the stored policy values that would apply if
        leases were turned on. Not paginated."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.get_edh_catalog_lease()

    @mcp.tool(title="List EDH capacity reservations", annotations=READ)
    @tool_result
    def list_edh_catalog_capacity_reservations(
        instance_type: Optional[str] = None,
        os_family: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Use before create_edh_workstation to choose a capacity reservation (registered, enabled, granted
        to the user's role, active in EC2). `Items` (not paginated) carry `capacityReservationId` (pass as
        `capacity_reservation_id`), `label`, `fallbackToOnDemand`, `instanceType`, `availabilityZone`,
        `instancePlatform`, `availableInstanceCount`, `endDate`, `reservationType`, `edhSubnetAvailable`
        and `launchAllowed`: false means the role may see it but not launch into it (create answers 403,
        `error_type` `EdhReservationNotPermittedError`, `code` `RESERVATION_NOT_PERMITTED`), so do not
        pass it. `instance_type` and `os_family` (`linux` or `windows`) filter to reservations a launch can
        take. An empty list means every launch is on-demand."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.list_edh_catalog_capacity_reservations(
            instance_type=instance_type, os_family=os_family)

    @mcp.tool(title="List EDH capacity reservations (admin)", annotations=READ)
    @tool_result
    def list_edh_admin_capacity_reservations() -> Dict[str, Any]:
        """ADMIN: list every registered EC2 capacity reservation with EC2's live view of it, as
        `Items` shaped as list_edh_catalog_capacity_reservations items, without `launchAllowed`, and
        including a reservation whose `edhSubnetAvailable` is false: its Availability Zone has no EDH
        private subnet, so EDH cannot launch into it and the user catalog leaves it out. `state` is
        EC2's, or `notFound` when EC2 no longer knows the id, or `unknown` when the read failed (the
        EC2 fields are then null). Requires the EDH admin routes; a user without them gets a 403. Not
        paginated."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.list_edh_admin_capacity_reservations()

    @mcp.tool(title="List EDH images (admin)", annotations=READ)
    @tool_result
    def list_edh_admin_images() -> Dict[str, Any]:
        """ADMIN: list every EDH software-stack image registered on the cluster (desktop and
        simulation), as `Items`, filtered per image by the user's permissions. Each item carries `kind`
        (`vdi` or `simulation`), `imageId`, `stackName`, `amiId`, `baseOs`, `osFamily`, `architecture`
        (the CPU architecture EDH reports for the image, such as `x86_64` or `arm64`, or null),
        `rootSize`, `profileId` and `description`. Requires the EDH admin routes; a user without them
        gets a 403. Not paginated."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.list_edh_admin_images()

    @mcp.tool(title="List all EDH sessions (admin)", annotations=READ)
    @tool_result
    def list_edh_admin_instances() -> Dict[str, Any]:
        """ADMIN: list EVERY user's EDH workstation sessions on the cluster, as `Items`. Each item joins
        the EDH session with its VAMS row and carries `activity` (`starting`, `stopping` or null,
        derived as on a list_edh_workstations row) and that row's `lastError` (START_STALLED among
        its codes: a start EDH accepted and has not finished after 30 minutes), `startFailure` (why
        the last start left the desktop stopped, or when it stalled, shaped as on a
        list_edh_workstations row; null when neither) and `edhFailure` (the AWS
        error code and operation, or the setup checkpoint, VAMS captured from EDH for a failed launch,
        shaped as on a list_edh_workstations row; null for a session VAMS did not launch or captured
        no failure for). Each item also carries the image fields `imageName`, `recipeId`,
        `recipeDisplayName`, `recipeVersion`, `latestRecipeVersion` and `imageLatest`, shaped as on a
        list_edh_workstations row. Rows name the
        owning user, which is why this tool is not in the README's `autoApprove` sample. Not
        paginated."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.list_edh_admin_instances()

    @mcp.tool(title="List stale EDH sessions (admin)", annotations=READ)
    @tool_result
    def list_edh_stale_instances(idle_minutes: Optional[int] = None) -> Dict[str, Any]:
        """ADMIN: list the workstation sessions in state STOPPED or ORPHANED whose state last changed
        more than `idle_minutes` ago (server default 120; `staleReason` `stopped`), plus sessions VAMS
        knows but EDH no longer lists (`staleReason` `missingInEdh`), as `Items` (the body also echoes
        the `idleMinutes` applied; each item carries `stale` and `staleReason`, and `edhFailure` as
        list_edh_admin_instances does, null when none was captured) — the candidates for
        deactivate_edh_admin_instance. ACTIVE desktops are never listed here, however long unused; see
        list_edh_admin_instances for them. Rows name the owning user, so this tool is not in
        `autoApprove`. Not paginated."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.list_edh_stale_instances(idle_minutes=idle_minutes)

    @mcp.tool(title="Get EDH capacity (admin)", annotations=READ)
    @tool_result
    def get_edh_capacity() -> Dict[str, Any]:
        """ADMIN: the EDH cluster's current workstation capacity summary, as EDH reports it."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.get_edh_capacity()

    @mcp.tool(title="Check EDH health (admin)", annotations=READ)
    @tool_result
    def get_edh_health() -> Dict[str, Any]:
        """ADMIN: whether the VAMS proxy can reach the EDH API with its configured credentials. Call
        this first when other edh tools return errors saying the EDH cluster did not answer. An error
        whose `error_type` is `EdhOutcomeUnknownError` ("... not confirmed") is not a health problem:
        EDH may have carried the request out, so call the matching list tool (list_edh_workstations,
        list_edh_admin_instances, list_edh_admin_images or list_edh_container_jobs) before retrying."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.get_edh_health()

    @mcp.tool(title="Get EDH settings (admin)", annotations=READ)
    @tool_result
    def get_edh_admin_settings() -> Dict[str, Any]:
        """ADMIN: the workstation lease policy as configured by the administrator, as
        `{"lease": {enabled, leaseHours, forced, graceHours, updatedAt, updatedBy}}`. Includes
        `updatedBy` (the user who last changed it), which is why this tool is not in the README's
        `autoApprove` sample. `leaseHours` ranges 1-720; `graceHours` ranges 0-168. Not paginated."""
        client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
        return client.api.get_edh_admin_settings()

    @mcp.tool(title="List EDH container compute", annotations=READ)
    @tool_result
    def list_edh_container_catalog() -> Dict[str, Any]:
        """List the container compute registered on the EDH cluster as `Items` — each a curated Batch
        job definition (`jobDefinitionName`, `jobDefinitionArn`, `revision`, `status`, `image`,
        `platformCapabilities`, `vcpus`, `memory`, `gpu`), Batch job queue (`jobQueueName`,
        `jobQueueArn`, `state`, `status`) or EKS cluster (`name`), tagged with `kind` (`jobDefinition`,
        `jobQueue` or `eksCluster`) — plus `eksEnabled`, whether this deployment accepts the `eks`
        backend. Job definitions are listed by name, not ARN; that name is the
        `job_definition` submit_edh_container_job takes and the one the deployment's permissions
        evaluate. On a deployment that has not enabled the add-on's container jobs the tool answers
        that they are not enabled, before any request."""
        client.require_feature(FEATURE_EDH_CONTAINERS, EDH_CONTAINERS_DISABLED_MESSAGE)
        return client.api.list_edh_container_catalog()

    @mcp.tool(title="List my EDH container jobs", annotations=READ)
    @tool_result
    def list_edh_container_jobs(
        backend: Optional[str] = None,
        cluster: Optional[str] = None,
        namespace: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List the authenticated user's EDH container jobs on one `backend` (`batch`, the server
        default, or the experimental `eks`) as `Items`, each with `jobId` (the value
        kill_edh_container_job takes), `jobName`, `status`, `backend`, `edhJobDefinition` and
        `jobHandle` beside the fields EDH reports. The `eks` backend addresses one `cluster` (required)
        and `namespace` (server default `default`); both are ignored for `batch`. Another user's jobs
        are never included, and a job on the other backend is not listed — query both to see every
        job. Not paginated: the list is complete."""
        client.require_feature(FEATURE_EDH_CONTAINERS, EDH_CONTAINERS_DISABLED_MESSAGE)
        return client.api.list_edh_container_jobs(backend=backend, cluster=cluster, namespace=namespace)

    @mcp.tool(title="List EDH AMI recipes", annotations=READ)
    @tool_result
    def list_edh_ami_recipes() -> Dict[str, Any]:
        """List all EDH AMI recipes as `Items`, each with its stored definition, `source` (`config` for
        a recipe seeded from the configuration, `admin` for one created through the API), `createdBy`
        / `updatedBy`, and `latestBuild` (its newest build row, or null before the first build). Not
        paginated: the list is complete. On a deployment that has not enabled AMI recipe builds the
        tool answers that they are not enabled, before any request."""
        client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
        return client.api.list_edh_ami_recipes()

    @mcp.tool(title="Get EDH AMI recipe", annotations=READ)
    @tool_result
    def get_edh_ami_recipe(recipe_id: str) -> Dict[str, Any]:
        """Get one EDH AMI recipe by its `recipeId`: the stored definition (inline components, parent
        image, build settings), `source`, `keepVersions`, `contentHash`, `latestVersion`,
        `imageBuilder` (the Image Builder resource ARNs of the last build), `createdBy` / `updatedBy`,
        and `latestBuild` (the newest build row, or null). It carries no build history; that is
        list_edh_ami_recipe_builds. On a deployment that has not enabled AMI recipe builds the tool
        answers that they are not enabled, before any request."""
        client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
        return client.api.get_edh_ami_recipe(recipe_id)

    @mcp.tool(title="List EDH AMI recipe builds", annotations=READ)
    @tool_result
    def list_edh_ami_recipe_builds(recipe_id: str) -> Dict[str, Any]:
        """List every build of one EDH AMI recipe as `Items`, newest version first. Each build carries
        `version`, `status` (QUEUED, BUILDING, REGISTERING, AVAILABLE, REGISTER_FAILED, FAILED or
        RETIRED), `requestedBy`, `resolvedParentAmi`, `amiId`, `snapshotIds`, `edhStackName` (the
        recipe's `stackName` plus ` v<version>`), `edhStackId`, `error` where the build has one (an
        AVAILABLE build can carry one too), `registerAttempts` (automatic registration attempts that
        failed), `retireWarning` and `pruneWarning` where this build could not be deactivated or its AMI
        not deregistered, `amiInUseBy` (the instance list from the last successful in-use check: the
        ids, at most 20, of the Amazon EC2 instances that keep the AMI of a build outside `keepVersions`
        or of a retired build) and `amiRemovalPending` (true on a build an administrator retired whose
        AMI has not been deregistered yet), and the `requestedAt`, `startedAt`, `completedAt`,
        `registeredAt`, `retiredAt` and `amiDeregisteredAt` timestamps. Not paginated: the list is
        complete. On a deployment that has not enabled AMI recipe builds the tool answers that they are
        not enabled, before any request."""
        client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
        return client.api.list_edh_ami_recipe_builds(recipe_id)

    # --- Write tools (require VAMS_ENABLE_WRITES=true) ---------------------

    if config.enable_writes:

        @mcp.tool(title="Get EDH connection URL", annotations=WRITE)
        @tool_result
        def get_edh_workstation_connect(session_id: str) -> Dict[str, Any]:
            """Use when the user asks to connect to an ACTIVE EDH workstation: returns `{sessionId,
            connectionUrl, osFamily}`. A workstation that is not connectable is refused (409); one whose
            display session has ended with `error_type` `EdhDisplaySessionEndedError`, `code`
            `DISPLAY_SESSION_ENDED`: stop it, then start it again (stop_edh_workstation, then
            start_edh_workstation); one EDH reports in error with `error_type` `EdhDesktopErrorError`, `code`
            `DESKTOP_ERROR`: its disk is kept, so wait a few minutes or stop it, then start it again. Each call makes EDH issue at most one connection token per request EDH
            answers, for this desktop.

            `connectionUrl` is a CREDENTIAL (a DCV session auth token): anyone holding it can open the desktop
            until it expires, and it lands in the host's conversation log. That is why this tool requires
            VAMS_ENABLE_WRITES although it changes nothing, and it is never in `autoApprove`. Relay the URL
            once; prefer the VAMS web UI's Connect button."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            return client.api.get_edh_workstation_connection(session_id)

        @mcp.tool(title="Launch EDH workstation", annotations=COMPUTE)
        @tool_result
        def create_edh_workstation(
            image_id: str,
            instance_type: str,
            name: str,
            root_size_gb: int,
            os_family: str,
            bootstrap_id: Optional[str] = None,
            lease_hours: Optional[int] = None,
            capacity_reservation_id: Optional[str] = None,
        ) -> Dict[str, Any]:
            """Use to launch a new EDH GPU workstation for the signed-in user. This starts real GPU compute and
            incurs cost until it is stopped or deleted: confirm with the user before calling it, and keep it
            out of `autoApprove`.

            `image_id` and `os_family` come from list_edh_catalog_images, `instance_type` from
            list_edh_catalog_instance_types, `root_size_gb` is 10-2048. Refused (400) `instanceType does not
            match the image's architecture` when the image's profile lists the type only under architectures
            of another family than the image's (`x86_64` and `i386` are one family), and (400) `instanceType
            is not offered for this image` when the image's recipe lists `launchInstanceTypes` that leave the
            type out, and (403) for a session signed in with a VAMS API key. `bootstrap_id` is the
            idempotency key; an error carries the `bootstrapId` sent: after a lost answer, check
            get_edh_workstation, then re-send only that id (409 when another user's launch holds it). `lease_hours` (see get_edh_catalog_lease) applies only when leases
            are enabled and not forced. `capacity_reservation_id` launches into a reservation from
            list_edh_catalog_capacity_reservations: a full one without `fallbackToOnDemand` is refused (409,
            `error_type` `EdhReservationFullError`, `code` `RESERVATION_FULL`), one whose `launchAllowed` is
            false (403, `EdhReservationNotPermittedError`, `RESERVATION_NOT_PERMITTED`); 503 when EC2 could
            not be read.

            Returns the accepted record (HTTP 202): `state` CREATING, `sessionId` null, `sessionBootstrap`, and
            the image fields `imageName`, `recipeId`, `recipeDisplayName`, `recipeVersion`,
            `latestRecipeVersion` and `imageLatest` as a list_edh_workstations row does. Poll
            get_edh_workstation with the
            `bootstrapId` until ACTIVE. A refused launch ends ORPHANED with the reason in `lastError`."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            payload: Dict[str, Any] = {
                "bootstrapId": bootstrap_id or str(uuid.uuid4()),
                "imageId": image_id,
                "instanceType": instance_type,
                "name": name,
                "rootSizeGb": root_size_gb,
                "osFamily": os_family,
            }
            if lease_hours is not None:
                payload["leaseHours"] = lease_hours
            if capacity_reservation_id is not None:
                payload["capacityReservationId"] = capacity_reservation_id
            return client.api.create_edh_workstation(payload)

        @mcp.tool(title="Start EDH workstation", annotations=COMPUTE)
        @tool_result
        def start_edh_workstation(session_id: str) -> Dict[str, Any]:
            """Use to start one of the user's STOPPED EDH workstations. This resumes real GPU compute and cost:
            confirm with the user before calling it, and keep it out of `autoApprove`.

            Accepted with HTTP 202: returns the record at once, still STOPPED with `activity` `starting`, plus
            `sessionBootstrap` and the image fields `imageName`, `recipeId`, `recipeDisplayName`,
            `recipeVersion`, `latestRecipeVersion` and `imageLatest` as a list_edh_workstations row does (a
            start keeps the
            launch image). Follow it with list_edh_workstations until ACTIVE. A refused start leaves the row
            STOPPED with `lastError` CAPACITY_UNAVAILABLE (start again later), RESERVATION_FULL,
            RESERVATION_ENDED or START_FAILED and `startFailure`, as does one EC2 took and then stopped; the
            desktop is never deleted for a refused
            start. START_STALLED on a CREATING row: stop it with stop_edh_workstation, then start it again.
            `EdhDesktopErrorError` (409): EDH reports it in error; stop it, then start it.
            `EdhOutcomeUnknownError`: the start may still be under way; list before retrying.
            `EdhStartInProgressError` (409): another start is being processed; list again, and start again
            if it still shows stopped after 5 minutes."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            return client.api.start_edh_workstation(session_id)

        @mcp.tool(title="Renew EDH workstation lease", annotations=COMPUTE)
        @tool_result
        def renew_edh_workstation(session_id: str) -> Dict[str, Any]:
            """Renew one of the authenticated user's leased workstations: reset `leaseExpiresAt` to the
            full lease window from now and clear `leaseStoppedAt`. Returned record carries
            `leaseExpiresAt`, `leaseHoursAtLaunch`, `leaseStoppedAt` (null after a renewal), and
            `activity` and `startFailure` as a list_edh_workstations row does. It carries the image
            fields `imageName`, `recipeId`, `recipeDisplayName`, `recipeVersion`,
            `latestRecipeVersion` and `imageLatest` as that row does too. A renew
            of an ACTIVE workstation with no start in progress also tries to re-issue the desktop's
            session key and reports the outcome in `sessionBootstrap`
            (provisioned|skipped|unavailable|disabled, as for a start); the field is absent when no
            re-issue was attempted, as for a session authenticated with a VAMS API key, which renews
            the lease only. Refused (409) when leases are disabled, when the workstation has no lease,
            or when it is DELETED. This extends the workstation's lease and thereby its cost. Confirm
            with the user before calling it, and keep it out of `autoApprove`."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            return client.api.renew_edh_workstation(session_id)

        @mcp.tool(title="Stop EDH workstation", annotations=COMPUTE)
        @tool_result
        def stop_edh_workstation(session_id: str, confirm: bool = False) -> Dict[str, Any]:
            """Stop one of the authenticated user's ACTIVE EDH workstations, or a CREATING one whose
            `lastError` is START_STALLED (a start EDH accepted and has not finished after 30 minutes;
            start it again once it reads STOPPED). LAUNCH_STALLED (a new launch EDH has not placed after
            3 hours) never ran, so its stop is refused (`EdhOperationError`, HTTP 409, naming Delete):
            delete it with delete_edh_workstation, or wait. Stopping closes the
            desktop's open applications and interrupts its compute; the disk is kept, and
            start_edh_workstation starts it again.
            Confirm with the user first, then call with `confirm=True`: without it the tool returns
            an error and stops nothing. Keep it out of `autoApprove`. Returns the updated record,
            whose `activity` reads `stopping` while EDH still stops the desktop (and whose
            `startFailure` is null). The record carries the image fields `imageName`, `recipeId`,
            `recipeDisplayName`, `recipeVersion`, `latestRecipeVersion` and `imageLatest` as a
            list_edh_workstations row does. An `EdhOutcomeUnknownError` error means EDH did not
            confirm the stop; call list_edh_workstations before retrying."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            # A client-side interlock the owner chose for this tool (2026-11-18): the stop request
            # has no confirmation field, so the tool asks for one (tools/VamsMCP/CLAUDE.md, Add-on Tools).
            if not confirm:
                raise ValueError(
                    "Stopping a workstation closes its open applications. Confirm with the user, then "
                    "call stop_edh_workstation again with confirm=True.")
            return client.api.stop_edh_workstation(session_id)

        @mcp.tool(title="Register EDH desktop image", annotations=WRITE)
        @tool_result
        def register_edh_vdi_image(
            ami_id: str,
            stack_name: str,
            base_os: str,
            root_size: int,
            virtual_desktop_profile_id: int,
            launch_tenancy: Optional[str] = None,
            description: Optional[str] = None,
        ) -> Dict[str, Any]:
            """ADMIN: register an AMI as an EDH desktop (VDI) software stack so users can launch it.
            Returns `{kind, imageId, stackName, amiId, osFamily}` (HTTP 201); `imageId` is the new
            stack's id, read back from the catalog by stack name. A read-back that does not find the
            stack, or a project assignment that fails, is returned as the error with the stack left
            registered, and an `EdhOutcomeUnknownError` error means EDH did not confirm the
            registration: call list_edh_admin_images before registering again. Requires the EDH admin
            routes."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            payload: Dict[str, Any] = {
                "amiId": ami_id,
                "stackName": stack_name,
                "baseOs": base_os,
                "rootSize": root_size,
                "virtualDesktopProfileId": virtual_desktop_profile_id,
            }
            if launch_tenancy is not None:
                payload["launchTenancy"] = launch_tenancy
            if description is not None:
                payload["description"] = description
            return client.api.register_edh_vdi_image(payload)

        @mcp.tool(title="Create EDH AMI recipe", annotations=WRITE)
        @tool_result
        def create_edh_ami_recipe(recipe: Dict[str, Any]) -> Dict[str, Any]:
            """ADMIN: use to create an EDH AMI recipe (`source` admin) from `recipe`, shaped as the CLI's recipe
            file: `recipeId`, `displayName`, `kind`, `osFamily`, `baseOs`, `architecture`, `parentImage`,
            `buildInstanceType`, `rootSizeGb`, `stackName`, `profileId`, inline `components` (`{arn}` or
            `{name, data}`), and optional `launchInstanceTypes` (1-64 distinct instance types a desktop of the
            recipe's image may launch on; absent, null or empty offers every type the deployment allows;
            outside the content hash, so changing it starts no build), `parameters`, `keepVersions`,
            `description`, `enabled`. A recipe declaring `assets` or reusing a `recipeId` or `stackName` is
            refused (409). A `buildInstanceType` or `parentImage` running another architecture family than
            `architecture` is refused (400) with `buildInstanceType does not match the recipe's architecture` or
            `parentImage does not match the recipe's architecture`. No build starts
            (start_edh_ami_recipe_build); to copy a recipe
            use duplicate_edh_ami_recipe. Returns the recipe (HTTP 201). Requires the EDH admin routes."""
            client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
            return client.api.create_edh_ami_recipe(recipe)

        @mcp.tool(title="Update EDH AMI recipe", annotations=WRITE)
        @tool_result
        def update_edh_ami_recipe(recipe_id: str, recipe: Dict[str, Any]) -> Dict[str, Any]:
            """ADMIN: replace an `admin` EDH AMI recipe with `recipe`, the full definition, validated as
            for create_edh_ami_recipe; `recipe_id` overrides any `recipeId` in it. A `config`
            recipe, a `stackName` another recipe uses, `assets` other than the ones a duplicated recipe
            already carries, or a definition whose component documents create would refuse, is refused
            (409). A `buildInstanceType` or `parentImage` that EC2 reports as running another
            architecture family than `architecture` is refused (400) with `buildInstanceType does not
            match the recipe's architecture` or `parentImage does not match the recipe's architecture`,
            as on create. The recipe keeps its builds, its bundled files and `duplicatedFrom`, and no
            build starts. Returns the updated recipe. Requires the EDH admin routes."""
            client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
            return client.api.update_edh_ami_recipe(recipe_id, recipe)

        @mcp.tool(title="Duplicate EDH AMI recipe", annotations=WRITE)
        @tool_result
        def duplicate_edh_ami_recipe(
            source_recipe_id: str,
            recipe_id: str,
            display_name: Optional[str] = None,
            stack_name: Optional[str] = None,
            keep_versions: Optional[int] = None,
        ) -> Dict[str, Any]:
            """ADMIN: use to copy an EDH AMI recipe (`config` or `admin`) into a new `admin` recipe `recipe_id`
            that update_edh_ami_recipe can change. The copy keeps the definition, its `launchInstanceTypes`
            included, and the source's bundled files (`assets`, `assetPrefix`), and records `duplicateOf` /
            `duplicatedFrom`. `display_name` defaults to the source's plus ` (copy)`, `stack_name` to its plus
            ` Copy`, `keep_versions` (1-20) to its `keepVersions`. A `recipe_id` or stack name in use is refused
            (409); a missing source is not found (404). A copy running another architecture family than its
            `architecture` is refused (400) with `buildInstanceType does not match the recipe's architecture` or
            `parentImage does not match the recipe's architecture`. No build starts; call
            start_edh_ami_recipe_build. Returns the
            recipe (HTTP 201). Requires the EDH admin routes."""
            client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
            return client.api.duplicate_edh_ami_recipe(
                source_recipe_id, recipe_id, display_name=display_name, stack_name=stack_name,
                keep_versions=keep_versions)

        @mcp.tool(title="Start EDH AMI build", annotations=COMPUTE)
        @tool_result
        def start_edh_ami_recipe_build(recipe_id: str) -> Dict[str, Any]:
            """ADMIN: use to start an Image Builder build of an EDH AMI recipe. Launches an EC2 build instance
            billed until the image completes: confirm with the user before calling it, and keep it out of
            `autoApprove`. Answers 202 with `outcome` `started` (BUILDING) or `queued` (QUEUED, behind another
            build); 200 `in-progress` when this content is already QUEUED, BUILDING or REGISTERING. Follow it
            with list_edh_ami_recipe_builds. Refused (409) for a disabled recipe, a parent image that cannot be
            resolved or found (`the parent image could not be found`), a parent or `buildInstanceType` running
            another architecture family than the recipe's `architecture` (`the parent image's architecture does
            not match the recipe's architecture`, `buildInstanceType does not match the recipe's
            architecture`), or an undeclared component placeholder. Requires the EDH admin routes."""
            client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
            return client.api.start_edh_ami_recipe_build(recipe_id)

        @mcp.tool(title="Register EDH AMI build", annotations=WRITE)
        @tool_result
        def register_edh_ami_recipe_build(recipe_id: str, version: int) -> Dict[str, Any]:
            """ADMIN: retry the EDH registration of a build whose `status` is REGISTER_FAILED. A build
            registers automatically when its image completes, and the sweep retries a failed
            registration on its own until five automatic attempts have failed; this retry resets that
            count. The AMI is tagged again and registered as an EDH software stack; a build in any other
            status, or one whose AMI has been deregistered, answers a conflict, so read
            list_edh_ami_recipe_builds first. A successful retry makes the build AVAILABLE and retires
            the recipe's other AVAILABLE builds, a newer one included. Returns the updated build record
            with HTTP 200 whether the retry succeeded or failed again, so read its `status` (AVAILABLE,
            or REGISTER_FAILED with the reason in `error`). Requires the EDH admin routes."""
            client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
            return client.api.register_edh_ami_recipe_build(recipe_id, version)

        @mcp.tool(title="Register EDH simulation image", annotations=WRITE)
        @tool_result
        def register_edh_simulation_image(
            ami_id: str,
            stack_name: str,
            root_size: int,
            target_node_profile_id: int,
            target_node_user_data_id: Optional[int] = None,
            user_data_variables: Optional[str] = None,
            description: Optional[str] = None,
        ) -> Dict[str, Any]:
            """ADMIN: register an AMI as an EDH simulation (target node) software stack. Returns
            `{kind, imageId, stackName, amiId, osFamily}` (HTTP 201); `imageId` is the new stack's id,
            read back from the catalog by stack name. A read-back that does not find the stack, or a
            project assignment that fails, is returned as the error with the stack left registered, and
            an `EdhOutcomeUnknownError` error means EDH did not confirm the registration: call
            list_edh_admin_images before registering again. `target_node_user_data_id` names the
            EDH target-node user-data template (a positive integer) and is sent only when given; the
            server defaults to template 1. Requires the EDH admin routes."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            payload: Dict[str, Any] = {
                "amiId": ami_id,
                "stackName": stack_name,
                "rootSize": root_size,
                "targetNodeProfileId": target_node_profile_id,
            }
            if target_node_user_data_id is not None:
                payload["targetNodeUserDataId"] = target_node_user_data_id
            if user_data_variables is not None:
                payload["userDataVariables"] = user_data_variables
            if description is not None:
                payload["description"] = description
            return client.api.register_edh_simulation_image(payload)

        @mcp.tool(title="Stop an EDH session (admin)", annotations=COMPUTE)
        @tool_result
        def stop_edh_admin_instance(session_id: str) -> Dict[str, Any]:
            """ADMIN: stop ANY user's ACTIVE EDH workstation session by `session_id`, reclaiming its
            GPU; the owner can start it again. This acts on another user's running compute, so confirm
            with the user before calling it and keep it out of `autoApprove`. list_edh_admin_instances
            lists the candidates; a session EDH no longer lists is refused (409), and
            deactivate_edh_admin_instance reclaims its record. An `EdhOutcomeUnknownError` error means
            EDH did not confirm the stop; call list_edh_admin_instances before retrying."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            return client.api.stop_edh_admin_instance(session_id)

        @mcp.tool(title="Update EDH settings (admin)", annotations=WRITE)
        @tool_result
        def update_edh_admin_settings(
            enabled: Optional[bool] = None,
            lease_hours: Optional[int] = None,
            forced: Optional[bool] = None,
            grace_hours: Optional[int] = None,
        ) -> Dict[str, Any]:
            """ADMIN: update the workstation lease policy. Only the arguments you pass are changed.
            Returns `{"lease": {enabled, leaseHours, forced, graceHours, updatedAt, updatedBy}}`.
            `lease_hours` ranges 1-720 (hours, server default 8); `grace_hours` ranges 0-168 (hours,
            server default 24). Rejected (400) on a range violation. This is a partial patch: the backend
            re-stamps `updatedAt`/`updatedBy` for every accepted change, so an empty call is refused here
            before the API to avoid meaningless audit entries."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            data: Dict[str, Any] = {}
            if enabled is not None:
                data["enabled"] = enabled
            if lease_hours is not None:
                data["leaseHours"] = lease_hours
            if forced is not None:
                data["forced"] = forced
            if grace_hours is not None:
                data["graceHours"] = grace_hours
            if not data:
                raise ValueError("Pass at least one of enabled, lease_hours, forced, grace_hours")
            return client.api.update_edh_admin_settings(data)

        @mcp.tool(title="Register EDH capacity reservation", annotations=WRITE)
        @tool_result
        def register_edh_capacity_reservation(
            capacity_reservation_id: str,
            label: str,
            fallback_to_on_demand: Optional[bool] = None,
            enabled: Optional[bool] = None,
        ) -> Dict[str, Any]:
            """ADMIN: register an EC2 capacity reservation (`cr-` and 17 hex digits, in the deployment's
            account and Region) so users whose role grants it can launch EDH workstations into it.
            `label` (1-64 letters, digits, spaces, hyphens, periods or underscores) is what the launch
            wizard shows. `fallback_to_on_demand` (server default true) decides what a launch into the
            full reservation does: run on-demand, or be refused; `enabled` (server default true)
            whether it is offered at all. Returns the registered reservation as
            list_edh_admin_capacity_reservations shows it. Refused (400) when EC2 does not find the
            reservation, or 100 are already registered, and (409) when it is already registered. The
            registry is VAMS's own: this never changes the reservation in EC2."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            payload: Dict[str, Any] = {"capacityReservationId": capacity_reservation_id, "label": label}
            if fallback_to_on_demand is not None:
                payload["fallbackToOnDemand"] = fallback_to_on_demand
            if enabled is not None:
                payload["enabled"] = enabled
            return client.api.register_edh_capacity_reservation(payload)

        @mcp.tool(title="Update EDH capacity reservation", annotations=WRITE)
        @tool_result
        def update_edh_capacity_reservation(
            capacity_reservation_id: str,
            label: Optional[str] = None,
            fallback_to_on_demand: Optional[bool] = None,
            enabled: Optional[bool] = None,
        ) -> Dict[str, Any]:
            """ADMIN: change a registered capacity reservation's `label`, `fallback_to_on_demand` or
            `enabled`; only the arguments you pass are changed, and an empty call is refused here before
            the API. Returns the reservation as list_edh_admin_capacity_reservations shows it; an
            unregistered id answers not found (`EdhCapacityReservationNotFoundError`). Never changes
            the reservation in EC2."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            data: Dict[str, Any] = {}
            if label is not None:
                data["label"] = label
            if fallback_to_on_demand is not None:
                data["fallbackToOnDemand"] = fallback_to_on_demand
            if enabled is not None:
                data["enabled"] = enabled
            if not data:
                raise ValueError("Pass at least one of label, fallback_to_on_demand, enabled")
            return client.api.update_edh_capacity_reservation(capacity_reservation_id, data)

        @mcp.tool(title="Submit EDH container job", annotations=COMPUTE)
        @tool_result
        def submit_edh_container_job(
            job_definition: str,
            name: str,
            backend: str,
            job_queue: str,
            command: Optional[List[str]] = None,
            environment: Optional[Dict[str, str]] = None,
            vcpus: Optional[int] = None,
            memory: Optional[int] = None,
            gpu: Optional[int] = None,
        ) -> Dict[str, Any]:
            """Submit a container job to EDH on `backend` `batch` (AWS Batch) or `eks` (Amazon EKS,
            experimental; accepted only where list_edh_container_catalog reports `eksEnabled`).
            `job_definition` is a job definition's name from list_edh_container_catalog (for `eks`, the
            container image URI) and `job_queue` the Batch job queue (for `eks`, the EKS cluster name);
            `command` is the container command as a token list, `environment` a name→value map,
            `memory` in MiB (at least 512). Returns the job as EDH reports it (HTTP 202); its `jobId`,
            with the same `backend`, is what kill_edh_container_job takes. An `EdhOutcomeUnknownError`
            error means EDH did not confirm the submission and the job may be running: call
            list_edh_container_jobs before submitting again. An `EdhQuotaExceededError` means EDH's
            quota is used up; submitting again fails until a job ends.

            This starts real compute and incurs cost until the job finishes or is killed. Confirm with
            the user before calling it, and keep it out of `autoApprove`.
            """
            client.require_feature(FEATURE_EDH_CONTAINERS, EDH_CONTAINERS_DISABLED_MESSAGE)
            payload: Dict[str, Any] = {
                "jobDefinition": job_definition,
                "jobQueue": job_queue,
                "name": name,
                "backend": backend,
            }
            if command is not None:
                payload["command"] = command
            if environment is not None:
                payload["environment"] = environment
            if vcpus is not None:
                payload["vcpus"] = vcpus
            if memory is not None:
                payload["memory"] = memory
            if gpu is not None:
                payload["gpu"] = gpu
            return client.api.submit_edh_container_job(payload)

    # --- Destructive tools (require VAMS_ENABLE_DESTRUCTIVE=true AND writes enabled)

    if config.enable_destructive:

        @mcp.tool(title="Delete EDH workstation", annotations=DESTRUCTIVE)
        @tool_result
        def delete_edh_workstation(session_id: str) -> Dict[str, Any]:
            """PERMANENTLY delete one of the authenticated user's EDH workstations: the desktop and its
            session are removed. Irreversible. Consider stop_edh_workstation first — it releases the GPU
            and can be undone with start_edh_workstation. `session_id` may be the `bootstrapId` of a
            launch that never received a session id: an ORPHANED launch is deleted at once, a CREATING
            one only after 15 minutes without progress (younger → 409, returned as the error). A
            CREATING one whose `lastError` is LAUNCH_STALLED (EDH has not placed it after 3 hours) is
            deleted by its `sessionId`. The
            returned record carries `activity` and `startFailure` as a list_edh_workstations row does,
            and the image fields `imageName`, `recipeId`, `recipeDisplayName`, `recipeVersion`,
            `latestRecipeVersion` and `imageLatest` as that row does.
            An `EdhOutcomeUnknownError` error means EDH did not confirm the delete; call
            list_edh_workstations before retrying."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            return client.api.delete_edh_workstation(session_id)

        @mcp.tool(title="Delete EDH desktop image", annotations=DESTRUCTIVE)
        @tool_result
        def delete_edh_vdi_image(image_id: str) -> Dict[str, Any]:
            """ADMIN: PERMANENTLY unregister an EDH desktop (VDI) software stack by `image_id`, so users
            can no longer launch it. Irreversible; register_edh_vdi_image creates a new registration.
            An `EdhOutcomeUnknownError` error means EDH did not confirm the delete; call
            list_edh_admin_images before retrying."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            return client.api.delete_edh_vdi_image(image_id)

        @mcp.tool(title="Delete EDH simulation image", annotations=DESTRUCTIVE)
        @tool_result
        def delete_edh_simulation_image(image_id: str) -> Dict[str, Any]:
            """ADMIN: PERMANENTLY unregister an EDH simulation (target node) software stack by
            `image_id`. Irreversible; register_edh_simulation_image creates a new registration. An
            `EdhOutcomeUnknownError` error means EDH did not confirm the delete; call
            list_edh_admin_images before retrying."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            return client.api.delete_edh_simulation_image(image_id)

        @mcp.tool(title="Delete EDH AMI recipe", annotations=DESTRUCTIVE)
        @tool_result
        def delete_edh_ami_recipe(recipe_id: str) -> Dict[str, Any]:
            """ADMIN: PERMANENTLY delete an `admin` EDH AMI recipe, removing the Image Builder resources
            its last build recorded, the recipe and every build row; answers `recipeId`, `deleted` and
            `warnings` (resources that could not be removed). The AMIs, snapshots, Image Builder images
            and EDH stacks its builds still hold stay, and without the build rows they can no longer be
            retired or pruned, so first run retire_edh_ami_recipe_build on the AVAILABLE builds, and the
            REGISTER_FAILED builds whose EDH stack exists, that should go. A `config` recipe, one with a
            QUEUED, BUILDING or REGISTERING build, or one another delete is already removing, is refused
            (409), and so is a recipe while a build's AMI removal is pending: a RETIRED build with
            `amiRemovalPending`, or a RETIRED, REGISTER_FAILED or FAILED build outside the recipe's
            `keepVersions` newest AMIs that still holds its AMI, as while an Amazon EC2 instance uses
            the AMI (list_edh_ami_recipe_builds). Delete the recipe once the sweep has deregistered
            those AMIs (`amiDeregisteredAt`). Irreversible. Requires the EDH admin routes."""
            client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
            return client.api.delete_edh_ami_recipe(recipe_id)

        @mcp.tool(title="Retire EDH AMI build", annotations=DESTRUCTIVE)
        @tool_result
        def retire_edh_ami_recipe_build(recipe_id: str, version: int) -> Dict[str, Any]:
            """ADMIN: retire an AVAILABLE or REGISTER_FAILED AMI recipe build: deactivates its EDH stack,
            then deregisters its AMI and snapshots and deletes its Image Builder image once no Amazon EC2
            instance uses the AMI. While an instance uses it, the build stays RETIRED with
            `amiRemovalPending` and `amiInUseBy` (the instance ids), and VAMS removes the AMI after the
            last instance is terminated, so existing desktops can still be started. Earlier builds are
            retired and pruned automatically, so this is mainly for the current build, and retiring the
            AVAILABLE build leaves the recipe with no launchable image. Any other status, or a build
            whose stack cannot be found, is refused (409). Irreversible. Returns the build record with
            status RETIRED. Requires the EDH admin routes."""
            client.require_feature(FEATURE_EDH_AMI_RECIPES, EDH_AMI_RECIPES_DISABLED_MESSAGE)
            return client.api.retire_edh_ami_recipe_build(recipe_id, version)

        @mcp.tool(title="Terminate an EDH session (admin)", annotations=DESTRUCTIVE_COMPUTE)
        @tool_result
        def deactivate_edh_admin_instance(session_id: str) -> Dict[str, Any]:
            """ADMIN: force-deactivate ANY user's EDH workstation session — the desktop is terminated.
            Irreversible, and it acts on another user's compute; stop_edh_admin_instance is the
            reversible form. Confirm with the user before calling it. `session_id` may be the
            session's `bootstrapId`, before or after EDH assigned the session id, and is how a
            launch that never received one is addressed: a session EDH no longer lists
            (or an ORPHANED launch) is marked DELETED without an EDH call, and a CREATING launch
            younger than 15 minutes is refused (409, returned as the error). An `EdhOutcomeUnknownError`
            error means EDH did not confirm the deactivation; call list_edh_admin_instances before
            retrying."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            return client.api.deactivate_edh_admin_instance(session_id)

        @mcp.tool(title="Unregister EDH capacity reservation", annotations=DESTRUCTIVE)
        @tool_result
        def unregister_edh_capacity_reservation(capacity_reservation_id: str) -> Dict[str, Any]:
            """ADMIN: unregister a capacity reservation, so VAMS no longer offers it for launches. The
            EC2 reservation itself is not changed (it stays billed until it expires or is cancelled in
            EC2), and workstations launched into it keep running and keep their
            `capacityReservationId`. register_edh_capacity_reservation registers it again; an
            unregistered id answers not found (`EdhCapacityReservationNotFoundError`)."""
            client.require_feature(FEATURE_EDH_WORKSTATIONS, EDH_WORKSTATIONS_DISABLED_MESSAGE)
            return client.api.unregister_edh_capacity_reservation(capacity_reservation_id)

        @mcp.tool(title="Kill EDH container job", annotations=DESTRUCTIVE_COMPUTE)
        @tool_result
        def kill_edh_container_job(
            job_id: str,
            backend: Optional[str] = None,
            cluster: Optional[str] = None,
            namespace: Optional[str] = None,
        ) -> Dict[str, Any]:
            """Kill one of the authenticated user's running EDH container jobs by `job_id` — the `jobId`
            list_edh_container_jobs showed (a Batch job id, or an EKS job name) — on `backend` (`batch`,
            the server default, or `eks`, which also needs the `cluster` the job was listed under and
            its `namespace`, server default `default`). Irreversible: the job's compute stops and it
            cannot be resumed; submit_edh_container_job starts a new one. Another user's job, or a job
            on the other backend, is reported as not found. Returns `jobId`, `backend` and EDH's
            `message` (plus `cluster` and `namespace` for `eks`). An `EdhOutcomeUnknownError` error
            means EDH did not confirm the kill; call list_edh_container_jobs before retrying."""
            client.require_feature(FEATURE_EDH_CONTAINERS, EDH_CONTAINERS_DISABLED_MESSAGE)
            return client.api.kill_edh_container_job(
                job_id, backend=backend, cluster=cluster, namespace=namespace)
