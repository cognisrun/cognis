"""Three places where somebody would try to be faster than the end of their access.

Each test stops a request after its last check and before its commit, and ends the access in this
moment. Either the end waits for the commit, or the request must not be carried out. What was
allowed when it was committed may stay.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from cognis.core import rich_actions
from cognis.core.a2a.agents import RemoteAgents
from cognis.core.federation import incoming
from cognis.store.federation_models import FederationGrantRow
from cognis.store.models import NotificationRow, Task
from tests.unit.a2a_client_env import Chat
from tests.unit.federation_documents_env import PROMPT, Person
from tests.unit.federation_projects_env import Garden
from tests.unit.scripted_services import Services, call, say
from tests.unit.test_a2a_live import QUESTIONS, one_question
from tests.unit.test_a2a_live import reply as choose
from tests.unit.test_federation_documents import no_execution  # noqa: F401 - fixture
from tests.unit.test_federation_project_agents import agent_of
from tests.unit.test_federation_projects import join, people, services  # noqa: F401 - fixtures
from tests.unit.test_federation_two_instances import (
    authority,  # noqa: F401 - fixture
    clock,  # noqa: F401 - fixture
    eventually,
)

# SQLite has one writer, so there is nothing to win.
on_postgres = pytest.mark.parametrize("backend", ["postgres"])


class Meanwhile:
    """Something that somebody does while a request stands between its check and its commit."""

    def __init__(self, act: Callable[[], Awaitable[Any]]) -> None:
        self._act = act
        self._acting: asyncio.Task[Any] | None = None
        # Whether it was over before the request went on, so that nothing had to wait.
        self.came_first: bool | None = None

    async def happens(self) -> None:
        """Begin it once, and give it much more time than it needs."""
        if self._acting is not None:
            return
        self._acting = asyncio.ensure_future(self._act())
        done, _ = await asyncio.wait({self._acting}, timeout=4)
        self.came_first = bool(done)

    async def is_over(self) -> None:
        assert self._acting is not None, "the request never came to the place"
        async with asyncio.timeout(30):
            await self._acting


@on_postgres
async def test_a_removal_waits_for_the_action_that_is_being_admitted(
    people: tuple[Garden, Person, Person],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bob starts work with the rights of the project's owner, who removes him right now."""
    garden, bob, _ = people
    step = {"name": "record", "type": "run", "prompt": PROMPT}
    app = {
        "title": "Harvest",
        "actions": {"harvest": {"label": "Record", "workflow": {"steps": [step]}}},
        "blocks": [{"type": "action", "title": "Harvest", "run": "harvest"}],
    }
    ref = await garden.alice.publish(app, project_id=garden.project_id)
    member = await join(garden, bob, "viewer")
    [item] = [
        document["item_id"]
        for document in (await member.ask("/documents"))["items"]
        if document["title"] == "Harvest"
    ]
    removal = Meanwhile(lambda: garden.remove(member.grant_id))
    lock, head, locked = (
        rich_actions.lock_act_authority,
        rich_actions.get_deliverable_lineage_head,
        False,
    )

    async def taking(*arguments: Any) -> None:
        nonlocal locked
        await lock(*arguments)
        locked = True

    async def after_the_check(*arguments: Any) -> Any:
        # The admission asks for the current revision right after it checked the access.
        if locked:
            await removal.happens()
        return await head(*arguments)

    monkeypatch.setattr(rich_actions, "lock_act_authority", taking)
    monkeypatch.setattr(rich_actions, "get_deliverable_lineage_head", after_the_check)

    async def run() -> int:
        wanted = {"idempotency_key": uuid4().hex, "inputs": {}}
        path = bob.document(item, "actions/harvest/runs")
        answer = await bob.call("POST", path, params={"deliverable_id": ref}, json=wanted)
        return answer.status_code

    async def works() -> int:
        async with garden.app.state.session_factory() as session:
            count = select(func.count()).where(Task.created_by == garden.alice.email)
            return await session.scalar(count) or 0

    before = await works()
    first = await run()
    await removal.is_over()
    # The removal had to wait for the work that was admitted before it. Whether he still reads the
    # answer about it depends on who is faster after that.
    assert (removal.came_first, await works() - before) == (False, 1)
    assert first in {200, 404, 410}
    # Nothing starts after the owner heard that he is out.
    assert await run() in {404, 410}
    assert await works() - before == 1


@on_postgres
async def test_no_answer_reaches_an_agent_whose_owner_withdrew_the_consent(
    people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dora's agent asked bob something in alice's project. Dora takes it back from people like him."""
    garden, bob, _ = people
    dora = garden.dora
    member = await join(garden, bob)
    await garden.assign(dora, remote=True)
    services.model.answer = lambda request: (
        [say("Then on Sunday.")]
        if request.tool_results
        else [call("request_user_input", questions=QUESTIONS)]
    )

    def went_on(about: str) -> bool:
        return any(request.tool_results for request in services.model.about(about))

    # With the consent the agent goes on, so the look for it below can see that.
    before = await Chat.start(bob.home, await agent_of(member, dora))
    await before.send("Plan a swim.")
    await choose(before, await one_question(before), "Sunday")

    async def swims() -> bool:
        return went_on("Plan a swim.")

    await eventually(swims)
    chat = await Chat.start(bob.home, await agent_of(member, dora))
    await chat.send("Plan a walk.")
    question = await one_question(chat)

    path = f"/agents/{dora.agent_id}/projects/{garden.project_id}"
    withdrawal = Meanwhile(
        lambda: dora.ask("PATCH", path, json={"shared_with_remote_members": False})
    )
    again, looks = RemoteAgents.authorize_again, 0

    async def after_the_check(*arguments: Any, lock: bool = False) -> Any:
        nonlocal looks
        access = await again(*arguments, lock=lock)
        if lock:
            looks += 1
        # The first look is for the claim, the second one in the transaction that takes it.
        if lock and looks == 2:
            assert access is not None
            await withdrawal.happens()
        return access

    monkeypatch.setattr(RemoteAgents, "authorize_again", after_the_check)
    await choose(chat, question, "Sunday")

    async def there() -> bool:
        return withdrawal.came_first is not None

    await eventually(there)
    await withdrawal.is_over()

    async def taken() -> bool:
        async with garden.app.state.session_factory() as session:
            rows = await session.scalars(
                select(NotificationRow).where(NotificationRow.user_email == dora.email)
            )
            return sum("answered_by" in (row.resolution or {}) for row in rows) == 2

    if withdrawal.came_first:
        # Whether the answer was written after the consent was gone, and the agent went on.
        await asyncio.sleep(2)
        assert (await taken(), went_on("Plan a walk.")) == (False, False)
    else:
        await eventually(taken)


@on_postgres
async def test_a_block_waits_for_the_share_that_is_being_accepted_and_ends_it(
    people: tuple[Garden, Person, Person],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bob accepts something of alice in one window and blocks her in another one."""
    garden, bob, _ = people
    alice = garden.alice
    rich = {"title": "Beans", "blocks": [{"type": "markdown", "content": "Beans"}]}
    page = await alice.share(await alice.publish(rich), bob.handle)
    grant_id = page["remote"][0]["grant_id"]
    item = await bob.receive(grant_id, accept=False)
    block = Meanwhile(lambda: bob.ask("POST", "/federation/blocks", json={"target": alice.handle}))
    touch = incoming._touch_owner

    async def after_the_check(*arguments: Any) -> None:
        await block.happens()
        await touch(*arguments)

    monkeypatch.setattr(incoming, "_touch_owner", after_the_check)
    accepted = await bob.call("POST", f"/federation/items/{item}/accept")
    assert accepted.is_success, accepted.text
    await block.is_over()
    assert block.came_first is False
    assert (await bob.ask("GET", f"/federation/items/{item}"))["status"] == "declined"
    assert (await bob.call("GET", bob.document(item, "source"))).status_code == 410

    async def alice_knows() -> bool:
        async with garden.app.state.session_factory() as session:
            grant = await session.get_one(FederationGrantRow, grant_id)
            return bool(grant.status == "declined")

    await eventually(alice_knows)
