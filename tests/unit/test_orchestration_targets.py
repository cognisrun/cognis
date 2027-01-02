from __future__ import annotations

import pytest

from cognis.core.orchestration_targets import (
    OrchestrationTargetError,
    OrchestrationTargetMode,
    OrchestrationTargetService,
)
from cognis.models.agent import AgentDefinition, AgentPermissions


def _agent(
    agent_id: str,
    *,
    agent_type: str,
    is_system: bool = False,
    hidden: bool = False,
    disabled: bool = False,
    status: str = "active",
    owner_email: str = "user@example.com",
    description: str | None = None,
    permissions: AgentPermissions | None = None,
) -> AgentDefinition:
    return AgentDefinition(
        agent_id=agent_id,
        owner_email=owner_email,
        name=agent_id,
        description=description,
        agent_type=agent_type,
        is_system=is_system,
        hidden=hidden,
        disabled=disabled,
        status=status,
        permissions=permissions,
    )


class _Registry:
    def __init__(
        self,
        agents: list[AgentDefinition],
        *,
        bindings: set[str] | None = None,
    ) -> None:
        self.agents = {agent.agent_id: agent for agent in agents}
        self.bindings = bindings or set()

    async def list_all(self, **kwargs: object) -> list[AgentDefinition]:
        del kwargs
        return list(self.agents.values())

    async def list_secondary_bindings(self, primary_agent_id: str) -> list[str]:
        del primary_agent_id
        return sorted(self.bindings)

    async def get(
        self,
        agent_id: str,
        *,
        owner_email: str | None = None,
    ) -> AgentDefinition | None:
        del owner_email
        return self.agents.get(agent_id)


@pytest.mark.asyncio
async def test_target_snapshot_applies_typed_eligibility_matrix() -> None:
    controller = _agent("laforge", agent_type="primary")
    system_secondary = _agent(
        "system:code-review",
        agent_type="secondary",
        is_system=True,
        description="Findings-first review",
    )
    bound_secondary = _agent("custom-reviewer", agent_type="secondary")
    unbound_secondary = _agent("custom-implementer", agent_type="secondary")
    hidden_secondary = _agent(
        "system:hidden",
        agent_type="secondary",
        is_system=True,
        hidden=True,
    )
    disabled_secondary = _agent(
        "system:disabled",
        agent_type="secondary",
        is_system=True,
        disabled=True,
    )
    inactive_secondary = _agent(
        "inactive-reviewer",
        agent_type="secondary",
        status="suspended",
    )
    other_primary = _agent("mara", agent_type="primary")
    system_primary = _agent("system:primary", agent_type="primary", is_system=True)
    registry = _Registry(
        [
            controller,
            system_secondary,
            bound_secondary,
            unbound_secondary,
            hidden_secondary,
            disabled_secondary,
            inactive_secondary,
            other_primary,
            system_primary,
        ],
        bindings={"custom-reviewer"},
    )

    snapshot = await OrchestrationTargetService(registry).snapshot(
        controller_agent=controller,
        user_email="user@example.com",
    )

    assert [target.agent_id for target in snapshot.delegate] == ["system:code-review"]
    assert [target.agent_id for target in snapshot.managed] == ["laforge", "mara"]
    code_review = next(
        target for target in snapshot.delegate if target.agent_id == "system:code-review"
    )
    assert code_review.description == "Findings-first review"


@pytest.mark.asyncio
async def test_user_secondary_requires_binding() -> None:
    controller = _agent("laforge", agent_type="primary")
    secondary = _agent("custom-reviewer", agent_type="secondary")
    service = OrchestrationTargetService(_Registry([controller, secondary]))

    with pytest.raises(OrchestrationTargetError) as exc_info:
        await service.require(
            OrchestrationTargetMode.DELEGATE,
            target_agent_id=secondary.agent_id,
            controller_agent=controller,
            user_email="user@example.com",
        )

    assert exc_info.value.code == "delegate_target_not_eligible"


@pytest.mark.asyncio
async def test_revalidation_rejects_target_disabled_after_discovery() -> None:
    controller = _agent("laforge", agent_type="primary")
    secondary = _agent("system:code-review", agent_type="secondary", is_system=True)
    registry = _Registry([controller, secondary])
    service = OrchestrationTargetService(registry)
    snapshot = await service.snapshot(
        controller_agent=controller,
        user_email="user@example.com",
    )
    assert [target.agent_id for target in snapshot.delegate] == [secondary.agent_id]

    registry.agents[secondary.agent_id] = secondary.model_copy(
        update={"disabled": True, "status": "disabled"}
    )

    with pytest.raises(OrchestrationTargetError) as exc_info:
        await service.require(
            OrchestrationTargetMode.DELEGATE,
            target_agent_id=secondary.agent_id,
            controller_agent=controller,
            user_email="user@example.com",
        )

    assert exc_info.value.code == "delegate_target_not_eligible"


@pytest.mark.asyncio
async def test_managed_target_preserves_top_level_self_and_rejects_secondary() -> None:
    controller = _agent("laforge", agent_type="primary")
    secondary = _agent("system:architect", agent_type="secondary", is_system=True)
    service = OrchestrationTargetService(_Registry([controller, secondary]))

    resolved = await service.require(
        OrchestrationTargetMode.MANAGED,
        target_agent_id=controller.agent_id,
        controller_agent=controller,
        user_email="user@example.com",
    )
    assert resolved.agent_id == controller.agent_id

    with pytest.raises(OrchestrationTargetError) as exc_info:
        await service.require(
            OrchestrationTargetMode.MANAGED,
            target_agent_id=secondary.agent_id,
            controller_agent=controller,
            user_email="user@example.com",
        )
    assert exc_info.value.code == "managed_target_not_eligible"


@pytest.mark.asyncio
async def test_target_policy_filters_both_domains_and_honors_inbound_primary_policy() -> None:
    controller = _agent(
        "laforge",
        agent_type="primary",
        permissions=AgentPermissions.model_validate(
            {
                "delegation": {
                    "allowed_agent_ids": ["mara", "system:code-review"],
                    "primary": {"max_managed_depth": 1},
                }
            }
        ),
    )
    accepted = _agent(
        "mara",
        agent_type="primary",
        permissions=AgentPermissions.model_validate(
            {"delegation": {"primary": {"allowed_controller_agent_ids": ["laforge"]}}}
        ),
    )
    denied = _agent(
        "riker",
        agent_type="primary",
        permissions=AgentPermissions.model_validate(
            {"delegation": {"primary": {"allowed_controller_agent_ids": []}}}
        ),
    )
    specialist = _agent("system:code-review", agent_type="secondary", is_system=True)
    other_specialist = _agent("system:explore", agent_type="secondary", is_system=True)

    snapshot = await OrchestrationTargetService(
        _Registry([controller, accepted, denied, specialist, other_specialist])
    ).snapshot(controller_agent=controller, user_email="user@example.com")

    assert [target.agent_id for target in snapshot.managed] == ["laforge", "mara"]
    assert [target.agent_id for target in snapshot.delegate] == ["system:code-review"]


@pytest.mark.asyncio
async def test_restricted_empty_lists_still_allow_primary_self_target() -> None:
    controller = _agent(
        "worker",
        agent_type="primary",
        permissions=AgentPermissions.model_validate(
            {
                "delegation": {
                    "allowed_agent_ids": [],
                    "primary": {
                        "max_managed_depth": 1,
                        "allowed_controller_agent_ids": [],
                    },
                }
            }
        ),
    )
    other = _agent("other", agent_type="primary")
    specialist = _agent("system:explore", agent_type="secondary", is_system=True)
    service = OrchestrationTargetService(_Registry([controller, other, specialist]))

    snapshot = await service.snapshot(
        controller_agent=controller,
        user_email="user@example.com",
    )

    assert [target.agent_id for target in snapshot.managed] == ["worker"]
    assert snapshot.delegate == ()
    resolved = await service.require(
        OrchestrationTargetMode.MANAGED,
        target_agent_id="worker",
        controller_agent=controller,
        user_email="user@example.com",
    )
    assert resolved.agent_id == "worker"


@pytest.mark.asyncio
async def test_managed_depth_removes_primary_targets_but_keeps_system_specialists() -> None:
    controller = _agent(
        "architect",
        agent_type="primary",
        permissions=AgentPermissions.model_validate(
            {"delegation": {"primary": {"max_managed_depth": 2}}}
        ),
    )
    worker = _agent("worker", agent_type="primary")
    specialist = _agent("system:explore", agent_type="secondary", is_system=True)
    service = OrchestrationTargetService(_Registry([controller, worker, specialist]))

    snapshot = await service.snapshot(
        controller_agent=controller,
        user_email="user@example.com",
        managed_depth=2,
        inherited_managed_depth_limit=2,
    )

    assert snapshot.managed == ()
    assert [target.agent_id for target in snapshot.delegate] == ["system:explore"]


def _directed(agent_id: str, directed_by: str, **policy: object) -> AgentDefinition:
    return _agent(
        agent_id,
        agent_type="primary",
        permissions=AgentPermissions.model_validate(
            {"delegation": {"primary": {"directed_by": directed_by, **policy}}}
        ),
    )


async def _may_manage(
    service: OrchestrationTargetService, controller: AgentDefinition, target_id: str
) -> bool:
    try:
        await service.require(
            OrchestrationTargetMode.MANAGED,
            target_agent_id=target_id,
            controller_agent=controller,
            user_email=controller.owner_email,
        )
    except OrchestrationTargetError as exc:
        assert exc.code == "managed_target_not_eligible"
        return False
    return True


@pytest.mark.asyncio
async def test_directed_by_decides_who_may_open_and_continue_managed_work() -> None:
    assistant = _agent("assistant", agent_type="primary")
    helper = _agent("helper", agent_type="primary")
    foreign = _agent("foreign", agent_type="primary", owner_email="other@example.com")
    by_main = _directed("by-main", "main")
    # directed_by wins over a controller list that would admit nobody here.
    by_own = _directed("by-own", "own", allowed_controller_agent_ids=["someone-else"])
    by_nobody = _directed("by-nobody", "nobody")
    registry = _Registry([assistant, helper, foreign, by_main, by_own, by_nobody])

    async def main_assistant(owner_email: str) -> str | None:
        return "assistant" if owner_email == "user@example.com" else None

    service = OrchestrationTargetService(registry, main_assistant=main_assistant)

    assert await _may_manage(service, assistant, "by-main")
    assert not await _may_manage(service, helper, "by-main")
    assert await _may_manage(service, helper, "by-own")
    assert not await _may_manage(service, foreign, "by-own")
    assert not await _may_manage(service, foreign, "by-main")
    assert not await _may_manage(service, assistant, "by-nobody")
    # An agent can always continue its own work.
    assert await _may_manage(service, by_nobody, "by-nobody")

    snapshot = await service.snapshot(controller_agent=helper, user_email="user@example.com")
    assert [target.agent_id for target in snapshot.managed] == [
        "assistant",
        "by-own",
        "foreign",
        "helper",
    ]

    # A change after discovery is enforced on the next call.
    registry.agents["by-own"] = _directed("by-own", "nobody")
    assert not await _may_manage(service, helper, "by-own")


class _ChangedAfterListing(_Registry):
    """The agent changes between the listing and the admission's own read of it."""

    def __init__(self, listed: list[AgentDefinition], fresh: AgentDefinition) -> None:
        super().__init__(listed)
        self.fresh = fresh

    async def get(
        self,
        agent_id: str,
        *,
        owner_email: str | None = None,
    ) -> AgentDefinition | None:
        if agent_id == self.fresh.agent_id:
            return self.fresh
        return await super().get(agent_id, owner_email=owner_email)


@pytest.mark.asyncio
async def test_admission_checks_the_definition_it_returns() -> None:
    helper = _agent("helper", agent_type="primary")
    registry = _ChangedAfterListing(
        [helper, _directed("worker", "own")], _directed("worker", "nobody")
    )

    assert not await _may_manage(OrchestrationTargetService(registry), helper, "worker")


@pytest.mark.asyncio
async def test_directed_by_main_admits_nobody_without_a_main_assistant() -> None:
    assistant = _agent("assistant", agent_type="primary")
    service = OrchestrationTargetService(_Registry([assistant, _directed("by-main", "main")]))

    assert not await _may_manage(service, assistant, "by-main")
