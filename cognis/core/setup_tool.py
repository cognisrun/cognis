"""The ``cognis_setup`` agent tool: Setup and Doctor for the person the agent works for."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.doctor import DoctorDependencies, latest_doctor_report, run_doctor
from cognis.core.setup import (
    SetupAction,
    SetupError,
    apply_setup_action,
    set_main_assistant,
    setup_view,
)
from cognis.core.tool_arguments import validate_tool_arguments
from cognis.models.tool import ToolMutationKind
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.models import User
from cognis.tools.builtin.workflow import SETUP_TOOL

if SETUP_TOOL.descriptor is None:
    raise RuntimeError("cognis_setup has no descriptor")
_SCHEMA = SETUP_TOOL.descriptor.input_schema
# The actions the tool's operations declare reads: anyone the runtime acts for may call them.
_READS = frozenset(
    operation.operation
    for operation in SETUP_TOOL.descriptor.operations
    if operation.mutation_kind is ToolMutationKind.READ
)


def build_setup_tool_handlers(
    session_factory: async_sessionmaker[AsyncSession],
    doctor: DoctorDependencies,
    runtime_access: RuntimeAccessContext | None,
) -> dict[str, Any]:
    """Act for the runtime's controller-verified user, never a value from the call."""

    async def handler(arguments: dict[str, Any], context: Any) -> Any:
        del context
        validation = validate_tool_arguments(SETUP_TOOL.name, arguments, schema=_SCHEMA)
        if validation:
            return validation.as_tool_result()
        if runtime_access is None or not runtime_access.user_email:
            return {"error": "forbidden", "message": "Acting user is unavailable"}
        user_email = runtime_access.user_email
        action = arguments["action"]
        if action not in _READS:
            async with session_factory() as session:
                user = await session.get(User, user_email)
            if user is None or not user.is_active or user.role == "viewer":
                return {"error": "forbidden", "message": "This account is read-only"}
            if not runtime_access.is_root_owner_primary_chat:
                return {
                    "error": "forbidden",
                    "message": "Only in the person's own chat with their agent",
                }
        try:
            if action == "get":
                view = await setup_view(session_factory, user_email=user_email)
                return view.model_dump(mode="json")
            if action == "update":
                if "change" not in arguments:
                    return {"error": "invalid_arguments", "message": "update needs change"}
                view = await apply_setup_action(
                    session_factory,
                    user_email=user_email,
                    action=SetupAction(
                        action=arguments["change"],
                        step=arguments.get("step"),
                        starters=arguments.get("starters"),
                        timezone=arguments.get("timezone"),
                        language=arguments.get("language"),
                    ),
                )
                return view.model_dump(mode="json")
            if action == "set_main_assistant":
                async with session_factory() as session:
                    agent = await set_main_assistant(
                        session, user_email, str(arguments.get("agent_id") or "")
                    )
                    name = agent.display_name or agent.name
                    agent_id = agent.agent_id
                    await session.commit()
                return {"main_assistant": {"agent_id": agent_id, "name": name}}
        except SetupError as exc:
            return {"error": exc.code, "message": str(exc)}
        except ValidationError as exc:
            problems = "; ".join(error["msg"] for error in exc.errors())
            return {"error": "invalid_arguments", "message": problems}
        if action == "doctor_run":
            report = await run_doctor(doctor, user_email=user_email)
            return report.model_dump(mode="json", exclude_none=True)
        if action == "doctor_report":
            latest = await latest_doctor_report(session_factory, user_email)
            if latest is None:
                return {"error": "not_run", "message": "Doctor has not run yet; use doctor_run"}
            return latest.model_dump(mode="json", exclude_none=True)
        page = await doctor.inbox.list_page(user_email, limit=100)
        return {
            "notices": [
                item.model_dump(mode="json", exclude_none=True)
                for item in page.items
                if item.severity is not None and item.resolved_at is None
            ]
        }

    return {SETUP_TOOL.name: handler}
