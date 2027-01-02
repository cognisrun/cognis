"""Agent tools for packages: list, read, plan, apply, discard, publish, release, install
and update.

They act for the chat's user (the trusted runtime identity, never one taken
from tool arguments), with the same owner scoping as the REST API, like other
management tools. Plans and applies record the acting agent; an apply gives the
schedules it creates or changes the provenance the agent loop decided for the
turn (``agent_creation_origin`` in the call's runtime metadata), exactly as
``manage_schedules`` does. A missing provenance counts as ``agent_composed``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from cognis.api.package_models import (
    PackageMakeAppRequest,
    PackagePlan,
    PackagePlanRequest,
    PackagePlanResult,
    PackageReleaseRequest,
    PackageReleaseResult,
)
from cognis.core.packages.audiences import ExpectedAudience
from cognis.core.packages.catalog import StoreCatalogService
from cognis.core.packages.federated_release import is_federated
from cognis.core.packages.make_app import make_app, preview_app
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageService
from cognis.core.packages.sources import release_package
from cognis.core.tool_arguments import validate_tool_arguments
from cognis.store.models import User
from cognis.tools.builtin.workflow import (
    PACKAGE_APPLY_TOOL,
    PACKAGE_CHECK_TOOL,
    PACKAGE_DISCARD_TOOL,
    PACKAGE_EXPORT_TOOL,
    PACKAGE_GET_TOOL,
    PACKAGE_INSTALL_TOOL,
    PACKAGE_LIST_TOOL,
    PACKAGE_MAKE_APP_TOOL,
    PACKAGE_PLAN_TOOL,
    PACKAGE_PUBLISH_TOOL,
    PACKAGE_RELEASE_TOOL,
    PACKAGE_STATUS_TOOL,
    PACKAGE_UNINSTALL_TOOL,
    PACKAGE_UPDATE_TOOL,
)


def plan_summary(plan: PackagePlan) -> dict[str, Any]:
    """The plan as an agent reads it: every operation without its payload."""
    return {
        "plan_id": plan.plan_id,
        "package_id": plan.package_id,
        "package_version": plan.package_version,
        "configuration_id": plan.configuration_id,
        "project_id": plan.project_id,
        "action": plan.action,
        "status": plan.status,
        "plan_hash": plan.plan_hash,
        "config": plan.config,
        "warnings": plan.warnings,
        "expires_at": plan.expires_at.isoformat(),
        "operations": [
            {
                key: value
                for key, value in op.model_dump(mode="json", by_alias=True).items()
                if key not in {"payload", "expect"} and value is not None
            }
            for op in plan.operations
            if op.action != "noop"
        ],
        # Already tracked and as wanted (left out of operations).
        "unchanged": sum(1 for op in plan.operations if op.action == "noop"),
        # Existing objects that are already as wanted; applying only starts to manage
        # them. They stay in operations.
        "adopted": sum(1 for op in plan.operations if op.action == "adopt"),
        "review": plan_review_path(plan.plan_id),
        "next": (
            "Apply it with package_apply (plan_id, plan_hash) when the user asked for the "
            "change; otherwise show it. The user can also review and apply it in the app."
        ),
    }


def plan_review_path(plan_id: str) -> str:
    """Where the person reviews and applies a plan in Cognis."""
    return f"/apps/review/{plan_id}"


def release_summary(result: PackageReleaseResult) -> dict[str, Any]:
    """A release as an agent reads it: each setup's plan without operation payloads."""
    return {
        **result.model_dump(mode="json", exclude={"plans"}),
        "plans": [
            {
                "configuration_id": item.configuration_id,
                **({"plan": plan_summary(item.plan)} if item.plan is not None else {}),
                **({"error": item.error, "message": item.message} if item.error else {}),
            }
            for item in result.plans
        ],
        "next": (
            "Ask the user to accept the new version first (package_update accept)."
            if result.waiting_for_ok
            else "Nothing is applied. Show the user each plan and its review link; apply "
            "with package_apply only when they ask."
        ),
    }


def apply_summary(plan: PackagePlan, result: PackagePlanResult) -> str:
    """One line on what an apply changed, for the agent to report."""
    done = {item.index for item in result.operation_results if item.status == "done"}
    counts = Counter(op.action for op in plan.operations if op.index in done)
    counts.pop("noop", None)
    changed = ", ".join(f"{count} {action}" for action, count in sorted(counts.items()))
    if result.status == "applied":
        return f"Applied: {changed or 'nothing needed to change'}."
    failed = next((item for item in result.operation_results if item.status == "failed"), None)
    titles = {op.index: op.title for op in plan.operations}
    where = f" at {titles.get(failed.index, failed.index)}: {failed.error}" if failed else ""
    return (
        f"The plan is {result.status}{where}. Done before it stopped: "
        f"{changed or 'nothing'}. Setup {result.configuration_id} needs attention: read "
        "it with package_get and compute a new plan with that configuration_id (not a "
        "new setup)."
    )


def apply_result(plan: PackagePlan, result: PackagePlanResult) -> dict[str, Any]:
    """The apply outcome as an agent reads it: only operations that did something are listed.

    An operation the plan marked ``noop`` ran nothing; it counts in ``unchanged``, the same
    figure ``package_plan`` reports, instead of appearing as a finished result.
    """
    operations = {op.index: op for op in plan.operations}
    listed: list[dict[str, Any]] = []
    for item in result.operation_results:
        op = operations.get(item.index)
        if op is not None and op.action == "noop" and item.status == "done":
            continue
        listed.append(
            {
                **({"action": op.action, "title": op.title} if op is not None else {}),
                **item.model_dump(mode="json"),
            }
        )
    return {
        **result.model_dump(mode="json", exclude={"operation_results"}),
        "summary": apply_summary(plan, result),
        "operation_results": listed,
        "unchanged": sum(1 for op in plan.operations if op.action == "noop"),
    }


def build_package_tool_handlers(
    service_ref: Callable[[], PackageService | None], runtime_access: Any
) -> dict[str, Any]:
    """Handlers bound to the runtime user and agent of one tool runtime.

    ``service_ref`` returns the controller's configured package service (the one
    REST uses, with its scheduler, notifications and controller identity), or
    None while startup has not created it yet.
    """

    def acting() -> tuple[PackageService | None, dict[str, Any] | None]:
        """The configured service, or why this call cannot act."""
        if runtime_access is None or not runtime_access.user_email:
            return None, {"error": "package_access_denied", "message": "Acting user is unavailable"}
        service = service_ref()
        if service is None:
            return None, {
                "error": "package_unavailable",
                "message": "Packages are starting; retry.",
            }
        return service, None

    async def changing() -> tuple[PackageService | None, dict[str, Any] | None]:
        """Changes need an active user who may change configuration, acting via an agent."""
        service, problem = acting()
        if service is None:
            return None, problem
        if not runtime_access.agent_id:
            return None, {
                "error": "package_access_denied",
                "message": "Acting agent is unavailable",
            }
        async with service.factory() as db:
            user = await db.get(User, runtime_access.user_email)
        if user is None or not user.is_active:
            return None, {"error": "package_access_denied", "message": "Active user required"}
        if user.role == "viewer":
            return None, {"error": "forbidden", "message": "Viewer accounts are read-only"}
        return service, None

    def invalid(name: str, arguments: dict[str, Any], schema: dict[str, Any]) -> Any:
        validation = validate_tool_arguments(name, arguments, schema=schema)
        return validation.as_tool_result() if validation else None

    def failed(exc: PackageError) -> dict[str, Any]:
        return {
            "error": exc.code,
            "message": exc.message,
            **({"details": exc.details} if exc.details else {}),
        }

    def turn_origin(context: Any) -> str | None:
        """The provenance the agent loop decided for this call's turn."""
        metadata = getattr(context, "runtime_metadata", None) or {}
        origin = metadata.get("agent_creation_origin")
        return origin if isinstance(origin, str) else None

    def person_approved(context: Any) -> bool:
        """Whether a person approved this very call for the agent these handlers act
        as: the router names the agent it judged the call for (``PERSON_APPROVED``),
        and another agent, or none, is no approval."""
        from cognis.core.tool_router import PERSON_APPROVED

        metadata = getattr(context, "runtime_metadata", None) or {}
        approved_for = metadata.get(PERSON_APPROVED)
        return bool(runtime_access.agent_id) and approved_for == runtime_access.agent_id

    async def package_list(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_list", arguments, PACKAGE_LIST_TOOL.parameters)
        if problem:
            return problem
        service, problem = acting()
        if service is None:
            return problem
        owner = runtime_access.user_email
        store_status, store_packages = await service.store.store_listings()
        instances, instance_packages = await service.store.instance_listings()
        return {
            "packages": [
                item.model_dump(mode="json") for item in await service.list_packages(owner)
            ],
            "configurations": [
                item.model_dump(mode="json") for item in await service.list_configurations(owner)
            ],
            "store_status": store_status,
            "store_packages": store_packages,
            "instances": instances,
            "instance_packages": instance_packages,
            "offered_to_instances": await service.store.offers.offered_by(owner),
        }

    async def package_get(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_get", arguments, PACKAGE_GET_TOOL.parameters)
        if problem:
            return problem
        service, problem = acting()
        if service is None:
            return problem
        owner = runtime_access.user_email
        try:
            if arguments.get("configuration_id"):
                detail = await service.get_configuration(owner, arguments["configuration_id"])
                if detail.package_id != arguments["package_id"]:
                    raise PackageError(
                        404, "configuration_not_found", "This setup could not be found."
                    )
                offer = await StoreCatalogService(service).configuration_update(
                    owner, detail.package_id, detail.package_version
                )
                return {
                    **detail.model_dump(mode="json"),
                    "update": {
                        "installed_version": detail.package_version,
                        "available": offer.available,
                        "offered_version": offer.version,
                        "waiting_for_ok": offer.waiting_for_ok,
                    },
                }
            return (await service.get_package(owner, arguments["package_id"])).model_dump(
                mode="json"
            )
        except PackageError as exc:
            if exc.code not in {"package_not_installed", "package_not_found"}:
                return failed(exc)
            # Not got yet: a package from elsewhere reads as its listing metadata.
            listings: list[dict[str, Any]] = []
            if is_federated(arguments["package_id"]):
                try:
                    remote = await service.store.instance_listing(arguments["package_id"])
                except PackageError as refused:
                    return failed(refused)
                if remote is not None:
                    return {
                        **remote,
                        "next": (
                            "Show the user what it can do and who offers it. Install it with "
                            "package_install (package_id, and the version and release_digest "
                            "in inspected) when they asked for it."
                        ),
                    }
            if await service.store.from_store(arguments["package_id"]):
                _status, listings = await service.store.store_listings(arguments["package_id"])
            if not listings:
                return failed(exc)
            return {
                **listings[0],
                "next": (
                    "Install it with package_install (package_id, version, release_digest "
                    "of that version) when the user asked for it; its setup options show "
                    "here once it is installed."
                ),
            }

    async def package_plan(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_plan", arguments, PACKAGE_PLAN_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        try:
            request = PackagePlanRequest.model_validate(arguments)
        except ValidationError as exc:
            return {
                "error": "invalid_request",
                "message": "; ".join(
                    f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                    for error in exc.errors()
                ),
            }
        try:
            plan = await service.create_plan(
                runtime_access.user_email,
                request,
                created_by_agent_id=runtime_access.agent_id,
                creation_origin=turn_origin(context),
            )
        except PackageError as exc:
            return failed(exc)
        return plan_summary(plan)

    async def package_apply(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_apply", arguments, PACKAGE_APPLY_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        owner = runtime_access.user_email
        try:
            result = await service.apply_plan(
                owner,
                arguments["plan_id"],
                arguments["plan_hash"],
                agent_id=runtime_access.agent_id,
                creation_origin=turn_origin(context),
                person_approved=person_approved(context),
            )
            plan = await service.get_plan(owner, arguments["plan_id"])
        except PackageError as exc:
            return failed(exc)
        response = apply_result(plan, result)
        if result.configuration_id and plan.action != "remove":
            detail = await service.get_configuration(owner, result.configuration_id)
            if detail.needs_owner_approval:
                response["needs_owner_approval"] = {
                    "schedule_ids": sorted(
                        issue.schedule_id
                        for issue in detail.health.issues
                        if issue.code == "needs_owner_approval" and issue.schedule_id
                    ),
                    "instruction": "Ask the person to approve the app in Cognis",
                }
        return response

    async def package_discard(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_discard", arguments, PACKAGE_DISCARD_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        try:
            plan = await service.discard_plan(runtime_access.user_email, arguments["plan_id"])
        except PackageError as exc:
            return failed(exc)
        return {"plan_id": plan.plan_id, "status": plan.status}

    async def package_status(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_status", arguments, PACKAGE_STATUS_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        try:
            line = await service.set_status_line(
                runtime_access.user_email,
                arguments["configuration_id"],
                arguments["text"],
                arguments.get("tone", "neutral"),
            )
        except PackageError as exc:
            return failed(exc)
        return {"configuration_id": arguments["configuration_id"], **line.model_dump(mode="json")}

    async def package_check(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_check", arguments, PACKAGE_CHECK_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        try:
            results = await service.run_checks(
                runtime_access.user_email, arguments["configuration_id"]
            )
        except PackageError as exc:
            return failed(exc)
        return {
            "configuration_id": arguments["configuration_id"],
            "checks": [
                {
                    "key": item.key,
                    # None: the account runs on another controller, which checks it.
                    "status": item.status or "not_checked_here",
                    "error_code": item.error_code,
                }
                for item in results
            ],
        }

    async def package_publish(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_publish", arguments, PACKAGE_PUBLISH_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        owner, offered = runtime_access.user_email, arguments.get("offer_to_instances")
        archive_id, package_id = arguments.get("archive_artifact_id"), arguments.get("package_id")
        validate_only = bool(arguments.get("validate_only"))
        if (archive_id is None) == (package_id is None) or (
            offered is None if package_id is not None else validate_only and offered is not None
        ):
            return {
                "error": "invalid_request",
                "message": "Give archive_artifact_id to publish a release, or package_id with "
                "offer_to_instances to change only the offer of a published app.",
            }

        async def offer(package_id: str) -> None:
            await service.store.set_offered(
                owner,
                package_id,
                bool(offered),
                agent_id=runtime_access.agent_id,
                creation_origin=turn_origin(context),
            )

        if package_id is not None:
            try:
                await offer(package_id)
            except PackageError as exc:
                return failed(exc)
            return {"package_id": package_id, "offered_to_instances": offered}
        assert archive_id is not None  # Checked above.
        try:
            result = await service.store.publish(
                owner,
                archive_id,
                arguments.get("visibility", "private"),
                list(arguments.get("targets") or []),
                agent_id=runtime_access.agent_id,
                validate_only=validate_only,
            )
        except PackageError as exc:
            return failed(exc)
        report = result.report.model_dump(mode="json")
        if validate_only:
            return {"published": False, "report": report}
        outcome: dict[str, Any] = {}
        if offered is not None:
            try:
                await offer(report["package_id"])
                outcome = {"offered_to_instances": offered}
            except PackageError as exc:
                # The release is published either way.
                outcome = {"offer": failed(exc)}
        return {
            "published": True,
            "package_id": report["package_id"],
            "version": report["version"],
            "report": report,
            **outcome,
            "next": (
                "Install it with package_install (package_id, version) when the user "
                "asked to use it, then set it up with package_plan."
            ),
        }

    async def package_export(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_export", arguments, PACKAGE_EXPORT_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        try:
            artifact_id, version = await service.store.export(
                runtime_access.user_email,
                arguments["package_id"],
                arguments.get("version"),
                agent_id=runtime_access.agent_id,
            )
        except PackageError as exc:
            return failed(exc)
        return {
            "artifact_id": artifact_id,
            "version": version,
            "next": (
                "Edit the archive anywhere and import it again with package_release "
                "(source_artifact_id). artifact_get_url gives a download link."
            ),
        }

    def request_of[M: BaseModel](model: type[M], arguments: dict[str, Any]) -> M | dict[str, Any]:
        try:
            return model.model_validate(arguments)
        except ValidationError as exc:
            return {
                "error": "invalid_request",
                "message": "; ".join(
                    f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                    for error in exc.errors()
                ),
            }

    async def package_release(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_release", arguments, PACKAGE_RELEASE_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        request = request_of(PackageReleaseRequest, arguments)
        if isinstance(request, dict):
            return request
        try:
            result = await release_package(
                service,
                runtime_access.user_email,
                request,
                agent_id=runtime_access.agent_id,
                creation_origin=turn_origin(context),
            )
        except PackageError as exc:
            return failed(exc)
        return release_summary(result)

    async def package_make_app(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_make_app", arguments, PACKAGE_MAKE_APP_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        owner = runtime_access.user_email
        try:
            request = PackageMakeAppRequest.model_validate(
                {key: value for key, value in arguments.items() if key != "preview"}
            )
        except ValidationError as exc:
            return {
                "error": "invalid_request",
                "message": "; ".join(
                    f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                    for error in exc.errors()
                ),
            }
        try:
            if arguments.get("preview"):
                preview = await preview_app(
                    service, owner, request.document_id, agent_id=runtime_access.agent_id
                )
                return {
                    **preview.model_dump(mode="json"),
                    "next": (
                        "Show the user summary. Name optional workflows and schedules in "
                        "include only when their reason shows they keep the app's data "
                        "current; then call again without preview to make the app."
                    ),
                }
            made = await make_app(
                service,
                owner,
                request,
                agent_id=runtime_access.agent_id,
                creation_origin=turn_origin(context),
            )
        except PackageError as exc:
            return failed(exc)
        return {
            **made.model_dump(mode="json", exclude={"plan"}),
            "plan_id": made.plan.plan_id,
            "plan_hash": made.plan.plan_hash,
            "review": plan_review_path(made.plan.plan_id),
            "plan": plan_summary(made.plan),
            "next": (
                "Tell the user the summary and give them the review link. Apply it with "
                "package_apply (plan_id, plan_hash) when the user asked for it."
            ),
        }

    def audience_of(arguments: dict[str, Any]) -> tuple[str, str | None]:
        audience = arguments.get("audience", "user")
        return audience, arguments.get("project_id") if audience == "project" else None

    async def package_install(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_install", arguments, PACKAGE_INSTALL_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        audience, project_id = audience_of(arguments)
        try:
            row = await service.store.install(
                runtime_access.user_email,
                arguments["package_id"],
                arguments["version"],
                audience,
                project_id,
                release_digest=arguments.get("release_digest"),
                agent_id=runtime_access.agent_id,
                creation_origin=turn_origin(context),
            )
        except PackageError as exc:
            return failed(exc)
        return {
            "package_id": row.package_id,
            "version": row.version,
            "audience": audience,
            "project_id": project_id,
            "next": "Set it up with package_plan (action configure), then package_apply.",
        }

    async def package_update(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_update", arguments, PACKAGE_UPDATE_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        try:
            changes = await service.store.update(
                runtime_access.user_email,
                arguments["package_id"],
                arguments["version"],
                accept=bool(arguments.get("accept")),
                expected=[
                    ExpectedAudience(*audience_of(item), item["from_version"])
                    for item in arguments["expected"]
                ]
                if arguments.get("expected") is not None
                else None,
                agent_id=runtime_access.agent_id,
                creation_origin=turn_origin(context),
            )
        except PackageError as exc:
            return failed(exc)
        return {
            "package_id": arguments["package_id"],
            "version": arguments["version"],
            "changes": [
                {
                    "audience": change.audience_type,
                    "project_id": change.audience_ref
                    if change.audience_type == "project"
                    else None,
                    "version": change.version,
                    "pending_version": change.pending_version,
                    "outcome": change.outcome,
                }
                for change in changes
            ],
        }

    async def package_uninstall(arguments: dict[str, Any], context: Any) -> Any:
        problem = invalid("package_uninstall", arguments, PACKAGE_UNINSTALL_TOOL.parameters)
        if problem:
            return problem
        service, problem = await changing()
        if service is None:
            return problem
        audience, project_id = audience_of(arguments)
        try:
            await service.store.lifecycle.remove(
                runtime_access.user_email, arguments["package_id"], audience, project_id
            )
        except PackageError as exc:
            return failed(exc)
        return {"package_id": arguments["package_id"], "audience": audience, "removed": True}

    return {
        "package_list": package_list,
        "package_get": package_get,
        "package_plan": package_plan,
        "package_apply": package_apply,
        "package_discard": package_discard,
        "package_status": package_status,
        "package_check": package_check,
        "package_publish": package_publish,
        "package_export": package_export,
        "package_install": package_install,
        "package_update": package_update,
        "package_uninstall": package_uninstall,
        "package_make_app": package_make_app,
        "package_release": package_release,
    }
