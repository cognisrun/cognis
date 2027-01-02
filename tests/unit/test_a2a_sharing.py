"""The owner's side of opening an agent to people on other instances."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

from cognis.core.agent_management import (
    AgentManagementDependencies,
    AgentManagementError,
    handle_agent_management_action,
)
from cognis.core.federation.errors import FederationSharingError
from cognis.core.step_profile_management import find_step_profile_references
from cognis.core.user_deletion import delete_user_data
from cognis.store.federation_models import (
    A2ATaskRow,
    AgentAccessKeyRow,
    FederatedPrincipalRow,
    FederationGrantRow,
)
from cognis.store.models import Agent, StepProfileRow
from cognis.store.queries import create_user, disable_user, update_agent
from cognis.store.step_profiles import bump_step_profile_revision
from tests.unit.a2a_env import BOB, OWNER, Controller, Instance, instance, message, say


@pytest.fixture(scope="module", params=["sqlite", "postgres"])
def here(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Instance]:
    with (
        pytest.MonkeyPatch.context() as patch,
        instance(request.param, tmp_path_factory.mktemp("a2a"), patch) as running,
    ):
        yield running


async def manage(controller: Controller, action: str, agent: str, **arguments: Any) -> Any:
    """Use ``manage_agents`` as an agent of alice does."""
    state = controller.app.state
    deps = AgentManagementDependencies(
        session_factory=state.session_factory,
        remote_agents=state.tool_router.remote_agents,
        access_keys=state.tool_router.access_keys,
    )
    return await controller.do(
        handle_agent_management_action(
            deps=deps,
            actor_email=OWNER,
            current_agent_id="assistant",
            self_mutation_approved=True,  # a person approved the change
            arguments={"action": action, "agent_id": agent, **arguments},
        )
    )


async def person(controller: Controller) -> str:
    [row] = await controller.rows(FederatedPrincipalRow, FederatedPrincipalRow.username == "bob")
    return row.principal_id


async def test_an_agent_manages_everything_through_its_tool(here: Instance) -> None:
    await here.one.add_agent("tool", BOB)
    [first] = (await manage(here.one, "shares_list", "tool"))["shares"]
    assert (first["grantee_type"], first["grantee_handle"]) == (
        "remote_person",
        "@bob@b.example.org",
    )
    revoked = await manage(here.one, "share_revoke", "tool", grant_id=first["grant_id"])
    assert revoked["ok"] is True
    assert (await manage(here.one, "shares_list", "tool"))["shares"] == []
    again = await manage(here.one, "share_create", "tool", grantee_email=await person(here.one))
    assert again["share"]["grant_id"] != first["grant_id"]
    default = {"step_profile_id": "system:federation", "returns_documents": False}
    assert (await manage(here.one, "federation_get", "tool"))["federation"] == default
    changed = await manage(here.one, "federation_update", "tool", returns_documents=True)
    assert changed["federation"] == {**default, "returns_documents": True}
    with pytest.raises(AgentManagementError, match="no longer hard|not hard|hard"):
        await manage(here.one, "federation_update", "tool", step_profile_id="system:default")
    # A grant of one agent is not revoked through another one.
    await here.one.add_agent("tool-other")
    with pytest.raises(AgentManagementError, match="does not exist"):
        await manage(here.one, "share_revoke", "tool-other", grant_id=again["share"]["grant_id"])
    [kept] = await here.one.rows(
        FederationGrantRow, FederationGrantRow.grant_id == again["share"]["grant_id"]
    )
    assert kept.status == "active"


async def test_an_agent_issues_a_key_that_only_its_person_sees(here: Instance) -> None:
    await here.one.add_agent("keyed")
    issued = await manage(
        here.one,
        "access_key_issue",
        "keyed",
        name="Planner",
        expires_at="2099-01-01T00:00:00+00:00",
        returns_documents=True,
        origin="https://planner.example.net",
    )
    key = issued["access_key"]
    assert (key["name"], key["status"], key["returns_documents"], key["origin"]) == (
        "Planner",
        "not_shown",
        True,
        "https://planner.example.net",
    )
    # There is nothing to leak yet: the secret is made when alice looks at it.
    assert "cak_" not in str(issued) and "/agents/keyed" in issued["message"]
    [row] = await here.one.rows(AgentAccessKeyRow, AgentAccessKeyRow.agent_id == "keyed")
    assert row.secret_hash is None
    secret = await here.one.do(
        here.one.app.state.access_keys.show(OWNER, "keyed", key["access_key_id"])
    )
    listed = await manage(here.one, "access_keys_list", "keyed")
    assert [one["status"] for one in listed["access_keys"]] == ["active"]
    assert secret not in str(listed) and secret[-43:] not in str(listed)
    for wrong in ({"name": " "}, {"expires_at": "tomorrow"}, {"origin": "https://10.0.0.1"}):
        with pytest.raises(AgentManagementError):
            await manage(here.one, "access_key_issue", "keyed", **{"name": "x", **wrong})
    revoked = await manage(
        here.one, "access_key_revoke", "keyed", access_key_id=key["access_key_id"]
    )
    assert revoked == {"status": "revoked"}
    assert (await manage(here.one, "access_keys_list", "keyed"))["access_keys"] == []


async def test_what_cannot_be_shared(here: Instance) -> None:
    agents = here.one.app.state.remote_agents
    await here.one.add_agent("known", BOB)
    bob = await person(here.one)
    await here.one.change(lambda s: create_user(s, "dave@example.com", "Dave", "!", role="user"))

    async def refusal(owner: str, agent: str, who: str = bob, **options: Any) -> str:
        with pytest.raises(FederationSharingError) as problem:
            await here.one.do(agents.share(owner, agent, who, **options))
        return problem.value.code

    for name, fields in {
        "secondary": {"agent_type": "secondary"},
        "hidden": {"hidden": True},
        "suspended": {"status": "suspended"},
    }.items():
        await here.one.add_agent(name)
        await here.one.change(lambda s, n=name, f=fields: update_agent(s, n, updates=f))
        assert await refusal(OWNER, name) == "not_found"
    await here.one.add_agent("idle")
    await here.one.change(lambda s: update_agent(s, "idle", updates={"execution": {}}))
    assert await refusal(OWNER, "idle") == "executor_configuration_invalid"
    assert await refusal("dave@example.com", "known") == "not_found"
    assert await refusal(OWNER, "known", "fpr_" + "0" * 32) == "person_not_found"
    wrong = {"executor_scope": "grantee_executor"}, {"note": "For you"}
    for options in wrong:
        assert await refusal(OWNER, "known", **options) == "validation_error"
    incoming = here.one.app.state.federation_sharing.incoming
    await here.one.do(incoming.block(OWNER, "@bob@b.example.org"))
    try:
        assert await refusal(OWNER, "known") == "person_blocked"
    finally:
        [block] = await here.one.do(incoming.list_blocks(OWNER))
        await here.one.do(incoming.unblock(OWNER, block.block_id))


async def test_a_profile_in_use_by_a_shared_agent_is_protected(here: Instance) -> None:
    async def add(session: Any) -> None:
        config: dict[str, Any] = {"matrix": {}, "tool_overrides": {"include": [], "exclude": []}}
        session.add(StepProfileRow(profile_id="narrow", name="Narrow", mode="hard", config=config))
        await session.flush()
        await bump_step_profile_revision(session, updated_by=OWNER)

    await here.one.change(add)
    await here.one.add_agent("protected", profile="narrow")
    found = await here.one.change(find_step_profile_references)
    [reference] = found["narrow"]
    assert (reference.kind, reference.resource_id) == ("agent_federation", "protected")
    # The default is no reference to a stored profile.
    await manage(here.one, "federation_update", "protected", step_profile_id="system:federation")
    assert "narrow" not in await here.one.change(find_step_profile_references)


async def test_everything_ends_with_the_owners_account(here: Instance) -> None:
    agent = await here.one.add_agent("last", BOB)
    here.world.model.answer = lambda request: [say("Goodbye.")]
    sent = await here.one.send(agent, message("last-1"))
    await here.one.ended(agent, sent.task_id)
    store = here.one.app.state.artifact_store
    await here.one.change(lambda s: create_user(s, "admin@example.com", "Admin", "!", role="admin"))

    async def remove(session: Any) -> None:
        await disable_user(session, OWNER, "admin@example.com")
        await delete_user_data(
            session, OWNER, actor_email="admin@example.com", artifact_store=store
        )

    await here.one.change(remove)
    assert await here.one.rows(A2ATaskRow) == []
    assert await here.one.rows(Agent, Agent.agent_id == agent) == []
    grants = await here.one.rows(FederationGrantRow, FederationGrantRow.resource_id == agent)
    assert {grant.status for grant in grants} == {"revoked"}
    await asyncio.sleep(0)
