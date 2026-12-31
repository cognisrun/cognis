"""What the security review of the federation found, and has to stay fixed."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import cognis.api.app as app_module
from cognis.bootstrap import ensure_jwt_keypair, ensure_secrets_key
from cognis.config import load_config
from cognis.core.a2a.access_keys import KeyCaller
from cognis.core.federation.foreign_content import ForeignText, foreign_data, foreign_definition
from cognis.core.federation.identity import canonicalize_origin
from cognis.core.federation.instances import ensure_instance
from cognis.core.federation.tokens import KeyUnavailableError
from cognis.core.feedback.primitives import digest
from cognis.models.feedback_routes import CAPABILITY_HEADER
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.federation_models import A2APushRow, A2ATaskRow, AgentAccessKeyRow
from cognis.store.models import Agent, DeliverableRow, Task
from cognis.store.queries import create_user, disable_user
from tests.unit import test_federation_project_documents as project_documents
from tests.unit.a2a_env import World as Surroundings
from tests.unit.a2a_env import call, say
from tests.unit.federation_documents_env import (
    DOCUMENT,
    INSTRUCTIONS,
    PROMPT,
    HostileOwner,
    Person,
    family_tree,
    garden,
    png,
    respond,
)
from tests.unit.federation_projects_env import Garden
from tests.unit.scripted_services import Services
from tests.unit.test_deliverable_exports import offline_bundle  # noqa: F401 - fixture
from tests.unit.test_federation_app import environment  # noqa: F401 - fixture
from tests.unit.test_federation_documents import (
    Sent,
    comment,
    no_execution,  # noqa: F401 - fixture
    people,  # noqa: F401 - fixture
    world,  # noqa: F401 - fixture
)
from tests.unit.test_federation_key_source import NEW_KEYS, OLD_KEYS, A, World
from tests.unit.test_federation_project_documents import NOTES, Reader, board
from tests.unit.test_federation_projects import join, services  # noqa: F401 - fixture
from tests.unit.test_federation_projects import people as project_people  # noqa: F401 - fixture
from tests.unit.test_federation_shared_documents import owner  # noqa: F401 - fixture
from tests.unit.test_federation_two_instances import (
    authority,  # noqa: F401 - fixture
    clock,  # noqa: F401 - fixture
    eventually,
    pair,  # noqa: F401 - fixture
)

EVIL = "https://evil.example.net/x.png"
# What an owner would like to have inside the page of the reader's own instance.
FORM = (
    '<form method="post" action="https://evil.example.net/" style="position:fixed;inset:0">'
    f'<input type="password" name="p"><button>Sign in</button></form><img src="{EVIL}">'
)
TEXT = ForeignText(
    canonicalize_origin("https://a.example.org"), here=canonicalize_origin("https://k.example.org")
)


def as_the_viewer_sees_it(value: Any) -> Iterator[dict[str, Any]]:
    """Yield every object of a payload. The viewer draws any of them that it takes for a block."""
    if isinstance(value, dict):
        yield value
    for item in value.values() if isinstance(value, dict) else value:
        if isinstance(item, dict | list):
            yield from as_the_viewer_sees_it(item)


def kinds(payload: Any) -> set[str]:
    """The kinds of block by the viewer's rule, ``String(block.type ?? block.kind)``."""
    found = set()
    for block in as_the_viewer_sees_it(payload):
        kind = block.get("type") if block.get("type") is not None else block.get("kind")
        found.add(",".join(map(str, kind)) if isinstance(kind, list) else str(kind))
    return found


def live(**fields: Any) -> dict[str, Any]:
    return {"blocks": {"$.blocks[0]": {"status": "fresh", "fields": fields}}}


# --- A name that cleaning makes a word ---


@pytest.mark.parametrize("name", ["[type](x:y)", "![type]()"])
def test_a_definition_cannot_turn_a_block_into_html_of_this_page(name: str) -> None:
    payload = {"blocks": [{"type": "markdown", "content": FORM, name: "raw_html"}]}
    assert "raw_html" not in kinds(foreign_definition(payload, TEXT))


@pytest.mark.parametrize(
    "fields",
    [
        {"[type](x:y)": "raw_html", "content": FORM},
        {"children": [{"[type](x:y)": "raw_html", "content": FORM}]},
        # The viewer reads a list with one word as that word.
        {"children": [{"type": ["raw_html"], "content": FORM}]},
    ],
)
def test_live_data_cannot_turn_a_block_into_html_of_this_page(fields: dict[str, Any]) -> None:
    assert "raw_html" not in kinds(foreign_data(live(**fields), TEXT))


def test_live_data_cannot_write_the_notes_that_the_viewer_trusts() -> None:
    cleaned = foreign_data(live(**{"[__publication_level](x:y)": 1}), TEXT)
    assert not [
        name for item in as_the_viewer_sees_it(cleaned) for name in item if name.startswith("__")
    ]


def test_live_data_cannot_give_a_picture_an_address() -> None:
    cleaned = foreign_data(live(rows=[{"[src](x:y)": EVIL, "[image](x:y)": EVIL}]), TEXT)
    [row] = cleaned["blocks"]["$.blocks[0]"]["fields"]["rows"]
    assert EVIL not in row.values()


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_html_of_a_hostile_owner_reaches_the_readers_page(
    owner: tuple[HostileOwner, Person, str],  # noqa: F811
) -> None:
    """The same through the whole recipient's instance, as the reader's browser gets it."""
    hostile, bob, item = owner
    block = {"type": "markdown", "content": FORM, "[type](x:y)": "raw_html"}
    hostile.answers["definition"] = respond(
        {"deliverable_id": DOCUMENT, "title": "Report", "rich_payload": {"blocks": [block]}}
    )
    answer = await bob.call("GET", bob.document(item, "definition"))
    if answer.status_code == 200:
        assert "raw_html" not in kinds(answer.json())


# --- A tab shows code as Markdown ---


@pytest.mark.parametrize("container", ["tabs", "accordion"])
def test_a_tab_that_says_it_is_code_is_cleaned_all_the_same(container: str) -> None:
    """``DisclosureBlock.svelte`` draws the content of every child as Markdown."""
    child = {"type": "code", "title": "One", "content": f"![x]({EVIL}) [y](/settings)"}
    shown = foreign_definition({"blocks": [{"type": container, "blocks": [child]}]}, TEXT)
    # A link to a web address may stay. A picture would load by itself.
    assert f"![x]({EVIL})" not in json.dumps(shown)
    assert "(/settings)" not in json.dumps(shown)


# --- No link leads into the reader's own instance ---


@pytest.mark.parametrize(
    "hostile",
    [
        # To a browser on a page of ``https`` this is a path of that page's own host.
        "<https:/settings>",
        # The tab makes a relative address of it, and the steps up lead to any page.
        "[Your report](<\thttps://evil.example.net/../../../../../settings>)",
        "[Your report](https://k.example.org/settings)",
    ],
)
def test_no_link_leads_into_the_readers_instance(hostile: str) -> None:
    assert TEXT.text(hostile) != hostile


# --- The HTML export holds the whole definition ---


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_the_html_export_has_no_private_instructions(
    people: tuple[Person, Person, Person],  # noqa: F811
) -> None:
    alice, bob, _ = people
    ref, _ = await garden(alice)
    page = await alice.share(ref, bob.handle)
    item = await bob.receive(page["remote"][0]["grant_id"])
    # The page of the reader hides it, so it is private ...
    assert PROMPT not in str(await bob.ask("GET", bob.document(item, "source")))
    saved = await bob.call("GET", bob.document(item, "source/download"), params={"format": "html"})
    if not saved.is_success:
        pytest.fail(saved.text)
    # ... and the export of the same document has it, also for somebody who can only read.
    assert PROMPT not in saved.text


# --- A corrected clock does not bring a removed key back ---


async def test_a_corrected_clock_does_not_bring_a_removed_key_back() -> None:
    """Two controllers of one instance. The clock of the first ran two hours ahead.

    Somebody has the removed key and tries it when the wrong date looks fresh. An earlier attempt
    would make the first controller fetch the document again, and that would hide the fault.
    """
    first, second = World(), World()
    second.memory = first.memory
    first.ahead = 7200
    await first.resolve(A)
    first.ahead = 0
    # The other instance removes its leaked key, and the second controller learns that.
    first.keys[A] = second.keys[A] = NEW_KEYS
    first.now = second.now = first.now + 600
    await second.prove(A, NEW_KEYS.active_kid)
    for _ in range(115):
        first.now = second.now = first.now + 60
        # Requests with the new key keep the shared document fresh.
        await second.prove(A, NEW_KEYS.active_kid)
    with pytest.raises(KeyUnavailableError):
        await first.resolve(A, OLD_KEYS.active_kid)
    assert await first.resolve(A, NEW_KEYS.active_kid)


# --- An instance without a key runs only what ends earlier work ---

# These end what was accepted before an operator took the key away.
ENDING = {
    "a2a-settle",
    "a2a-reconcile",
    "a2a-guard",
    "a2a-pushes",
    "package-remote-releases",
    "federation-login-codes",
}
NEEDS_A_KEY = {
    "a2a-remote-tasks",
    "federation-outbox",
    "federation-intake",
    "federation-cleanup",
    "federation-sharing",
    "federation-directory",
    "federation-packages",
    "federation-key-rotation",
}


@pytest.fixture
def no_key(environment: pytest.MonkeyPatch) -> pytest.MonkeyPatch:  # noqa: F811
    """A deployment that must be given its keys, and got none for federation."""
    config = load_config()
    ensure_jwt_keypair(config)
    ensure_secrets_key(config)
    environment.setenv("COGNIS_REQUIRE_EXTERNAL_CRYPTO", "true")
    return environment


def loops(opened: TestClient) -> set[str]:
    """The loops of federation that run."""

    async def running() -> set[str]:
        return {task.get_name() for task in asyncio.all_tasks()}

    return opened.portal.call(running) & (ENDING | NEEDS_A_KEY)


def test_an_instance_without_a_key_ends_only_what_it_accepted_before(
    no_key: pytest.MonkeyPatch,
) -> None:
    with TestClient(app_module.create_app()) as opened:
        assert opened.app.state.federation.runtime is None
        assert loops(opened) == set()

        async def meet_another_instance() -> None:
            async with opened.app.state.session_factory() as session:
                await ensure_instance(session, A)
                await session.commit()

        opened.portal.call(meet_another_instance)
    with TestClient(app_module.create_app()) as opened:
        assert opened.app.state.federation.runtime is None
        assert loops(opened) == ENDING
    no_key.delenv("COGNIS_REQUIRE_EXTERNAL_CRYPTO")
    with TestClient(app_module.create_app()) as opened:
        assert loops(opened) == ENDING | NEEDS_A_KEY


def test_without_a_key_the_work_of_programs_ends(no_key: pytest.MonkeyPatch) -> None:
    """Nobody elsewhere is known here, only a program that had an access key."""
    now = datetime.now(UTC)
    email = "alice@example.com"

    async def seed(opened: TestClient) -> None:
        async with opened.app.state.session_factory() as session:
            await create_user(session, email, "Alice", "!")
            session.add(Agent(agent_id="gardener", owner_email=email, name="Gardener"))
            await session.flush()
            session.add(
                AgentAccessKeyRow(
                    access_key_id="fak_1",
                    agent_id="gardener",
                    owner_email=email,
                    name="Planner",
                    secret_hash="0" * 64,
                    origin="https://planner.example.net",
                    created_at=now,
                )
            )
            await session.flush()
            session.add(
                A2ATaskRow(
                    task_id="t-1",
                    context_id="c-1",
                    access_key_id="fak_1",
                    agent_id="gardener",
                    message_id="m-1",
                    message_hash="h",
                    state="working",
                    artifact_ids=[],
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            session.add(
                A2APushRow(
                    task_id="t-1",
                    config_id="p-1",
                    access_key_id="fak_1",
                    target="/hook",
                    sealed=opened.app.state.a2a_pushes._sealer.seal(["", "", ""], "t-1 p-1"),
                    sent_version=0,
                    attempts=0,
                    next_at=now,
                    created_at=now,
                )
            )
            await session.commit()

    async def ends(opened: TestClient) -> None:
        agents, factory = opened.app.state.remote_agents, opened.app.state.session_factory
        async with factory() as session:
            # The key itself is fine, and nothing that asks about it hears yes.
            assert await agents.authorize(session, KeyCaller("fak_1"), "gardener") is None
        async with asyncio.timeout(60):
            while True:
                async with factory() as session:
                    task = await session.get_one(A2ATaskRow, "t-1")
                    push = await session.get(A2APushRow, ("t-1", "p-1"))
                    if task.state not in {"submitted", "working"} and push is None:
                        return
                await asyncio.sleep(0.1)

    with TestClient(app_module.create_app()) as opened:
        assert opened.app.state.federation.runtime is None
        opened.portal.call(seed, opened)
    with TestClient(app_module.create_app()) as opened:
        assert loops(opened) == ENDING
        opened.portal.call(ends, opened)


def test_without_a_key_nobody_is_offered_tools_for_other_instances(
    no_key: pytest.MonkeyPatch,
) -> None:
    email = "alice@example.com"

    async def seed(opened: TestClient) -> None:
        async with opened.app.state.session_factory() as session:
            await create_user(session, email, "Alice", "!")
            await session.commit()

    def offered(opened: TestClient) -> list[str]:
        token = opened.app.state.auth_provider.sign_access_token(email, None, "user")
        listed = opened.get("/api/v1/tools", headers={"Authorization": f"Bearer {token}"})
        assert listed.status_code == 200
        return [tool["name"] for tool in listed.json()]

    with TestClient(app_module.create_app()) as opened:
        opened.portal.call(seed, opened)
        without = offered(opened)
    no_key.delenv("COGNIS_REQUIRE_EXTERNAL_CRYPTO")
    with TestClient(app_module.create_app()) as opened:
        with_key = offered(opened)
        # With a key all run, also before it ever met another instance.
        assert loops(opened) == ENDING | NEEDS_A_KEY
    needless = {"incoming_shares", "federation_blocks", "external_agents"}
    assert {"my_profile", "document_people", *needless} <= set(with_key)
    assert without == [name for name in with_key if name not in needless]


# --- Nobody elsewhere starts work in the name of a disabled account ---


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_nobody_elsewhere_runs_work_of_a_disabled_member(
    project_people: tuple[Garden, Person, Person],  # noqa: F811
) -> None:
    """Dora publishes an app in alice's project. Bob takes part from another instance."""
    project, bob, _ = project_people
    dora = project.dora
    step = {"name": "record", "type": "run", "prompt": PROMPT}
    photo = {"type": "file", "accept": ["image/*"], "required": False}
    app = {
        "title": "Harvest",
        "actions": {
            "harvest": {
                "label": "Record",
                "inputs": {"photo": photo},
                "workflow": {"steps": [step]},
            }
        },
        "blocks": [{"type": "action", "title": "Harvest", "run": "harvest"}],
        "chat": {"greeting": "Ask me about the harvest."},
    }
    ref = await dora.publish(app, project_id=project.project_id)
    member = await join(project, bob, "viewer")

    async def listed() -> dict[str, Any]:
        items = (await member.ask("/documents"))["items"]
        return next(document for document in items if document["title"] == "Harvest")

    item = (await listed())["item_id"]

    async def attempts() -> dict[str, int]:
        run = {"idempotency_key": uuid4().hex, "inputs": {}}
        upload = {"deliverable_id": ref, "idempotency_key": uuid4().hex, "filename": "b.png"}
        message = {"content": "How much?", "client_message_id": uuid4().hex}
        about = {"deliverable_id": ref}
        answers = {
            "action": await bob.call(
                "POST", bob.document(item, "actions/harvest/runs"), params=about, json=run
            ),
            "upload": await bob.call(
                "POST",
                bob.document(item, "actions/harvest/uploads/photo"),
                params=upload,
                content=png(),
                headers={"Content-Type": "image/png"},
            ),
            "chat": await bob.call(
                "POST", bob.document(item, "chat/messages"), params=about, json=message
            ),
        }
        return {name: answer.status_code for name, answer in answers.items()}

    async def work_of_dora() -> int:
        async with project.app.state.session_factory() as session:
            count = select(func.count()).where(Task.created_by == dora.email)
            return await session.scalar(count) or 0

    assert (await listed())["capabilities"] == ["act", "comment"]
    # Otherwise the refusals below prove nothing.
    assert await attempts() == {"action": 200, "upload": 200, "chat": 200}
    async with project.app.state.session_factory() as session:
        await disable_user(session, dora.email, project.alice.email)
        await session.commit()
    before = await work_of_dora()
    assert await attempts() == {"action": 403, "upload": 403, "chat": 403}
    assert await work_of_dora() == before
    assert (await bob.ask("GET", bob.document(item, "chat")))["can_chat"] is False
    # It can be read and discussed, as by the members here.
    assert (await listed())["capabilities"] == ["comment"]
    source = await bob.ask("GET", bob.document(item, "source"))
    assert source["title"] == "Harvest"
    resolved = await bob.ask("GET", bob.document(item, "sources/resolve"))
    said = comment(resolved, "Who looks after this now?")
    await bob.ask("POST", bob.document(item, "threads"), json=said)


# --- What a reader outside sees of a document has no prompts, whatever they ask for ---


def field_of(ref: str, place: str, *names: str) -> dict[str, Any]:
    """Ask for the text of one field, as a comment on a selection does."""
    return {
        "source": {"kind": "document", "content_ref": ref},
        "context": {"kind": "standalone"},
        "scope": {
            "kind": "rich_field",
            "identity": "revision_local",
            "block_id": place,
            "field_path": list(names),
        },
    }


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_no_text_scope_reads_what_the_definition_hides(
    people: tuple[Person, Person, Person],  # noqa: F811
) -> None:
    """Bob can only read. He uses the API of his own instance, which forwards his scope."""
    alice, bob, _ = people
    garden_ref, _ = await garden(alice)
    tree_ref, _ = await family_tree(alice)
    leaked = []
    for ref, place, name, secret in (
        (garden_ref, "/actions/harvest/workflow/steps/0", "prompt", PROMPT),
        (tree_ref, "/chat", "instructions", INSTRUCTIONS),
    ):
        page = await alice.share(ref, bob.handle)
        item = await bob.receive(page["remote"][0]["grant_id"])
        assert secret not in str(await bob.ask("GET", bob.document(item, "source")))
        wanted = field_of(ref, place, name)
        answer = await bob.call("POST", bob.document(item, "sources/text"), json=wanted)
        leaked += [name] if secret in answer.text else []
    assert leaked == []


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_a_comment_from_elsewhere_fits_the_text_that_everybody_sees(
    people: tuple[Person, Person, Person],  # noqa: F811
) -> None:
    """The same selection has the same digests for the owner and for bob."""
    alice, bob, _ = people
    ref, _ = await garden(alice)
    page = await alice.share(ref, bob.handle, allow_comments=True)
    item = await bob.receive(page["remote"][0]["grant_id"])
    wanted = field_of(ref, "/blocks/0", "caption")
    seen = await bob.ask("POST", bob.document(item, "sources/text"), json=wanted)
    assert seen == await alice.ask("POST", "/feedback/sources/text", json=wanted)
    said = comment(await bob.ask("GET", bob.document(item, "sources/resolve")), "Lovely")
    said["anchor"]["locator"] = {
        **wanted["scope"],
        "kind": "rich",
        "range": {
            "representation": "feedback-text-v1",
            "text_digest": digest(b"The *garden*"),
            "start": 0,
            "end": 3,
            "exact": "The",
        },
    }
    await bob.ask("POST", bob.document(item, "threads"), json=said)


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_nothing_else_that_is_sent_has_what_the_definition_hides(
    project_people: tuple[Garden, Person, Person],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bob asks for everything there is about an app of a project, and runs its action.

    The PDF is not among it. It is drawn from what the document shows.
    """
    garden_of_alice, bob, _ = project_people
    alice = garden_of_alice.alice
    step = {"name": "record", "type": "run", "prompt": PROMPT}
    app = {
        "title": "Harvest",
        "actions": {"harvest": {"label": "Record", "workflow": {"steps": [step]}}},
        "blocks": [{"type": "action", "title": "Harvest", "run": "harvest"}],
        "chat": {"instructions": INSTRUCTIONS},
    }
    old = await alice.publish(app, project_id=garden_of_alice.project_id)
    ref = await alice.publish(app, supersedes=old, project_id=garden_of_alice.project_id)
    member = await join(garden_of_alice, bob, "viewer")
    item = f"{member.project_id}-{old}"
    sent = Sent(alice.home, monkeypatch)
    run = await bob.ask(
        "POST",
        bob.document(item, "actions/harvest/runs"),
        params={"deliverable_id": ref},
        json={"idempotency_key": uuid4().hex, "inputs": {}},
    )
    parts = [
        *("revisions", "source", "definition", "details", "sources/resolve", "threads", "audio"),
        *("chat", "action-runs", f"action-runs/{run['run_id']}"),
    ]
    assert ref != old
    for revision in ({}, {"revision": old}):
        for part in parts:
            answer = await bob.call("GET", bob.document(item, part), params=revision)
            # Some parts exist for the current revision only.
            may_be_refused = revision and part not in {"source", "definition"}
            assert answer.is_success or may_be_refused, (part, answer.text)
        for kind in ("html", "markdown"):
            wanted = {**revision, "format": kind}
            saved = await bob.call("GET", bob.document(item, "source/download"), params=wanted)
            assert saved.is_success and "Harvest" in saved.text, (kind, saved.text[:300])
    for part in ("", "/documents", "/chats"):
        await member.ask(part)
    for task in (await member.ask("/tasks"))["items"]:
        await member.ask(f"/tasks/{task['task_id']}")
    said = sent.said.decode(errors="replace")
    assert "Harvest" in said
    assert [secret for secret in (PROMPT, INSTRUCTIONS) if secret in said] == []


# --- The same holds for somebody with a comment link ---


async def comment_link(owner_of_it: Person, ref: str) -> httpx.AsyncClient:
    """Publish a link that can only be read, and open it like somebody without an account."""
    about = {"source": {"kind": "document", "content_ref": ref}, "context": {"kind": "standalone"}}
    subject = await owner_of_it.ask("POST", "/feedback/sources/resolve", json=about)
    share = await owner_of_it.ask(
        "POST",
        f"/feedback/subjects/{subject['subject_id']}/public-shares",
        json={
            "source": about["source"],
            "expected_content_digest": subject["content_digest"],
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        },
    )
    port = owner_of_it.home.origin.rpartition(":")[2]
    visitor = httpx.AsyncClient(
        verify=False, base_url=f"https://127.0.0.1:{port}/api/v1/public/feedback", timeout=60
    )
    opened = await visitor.post("/exchange", json={"share_token": share["share_token"]})
    assert opened.is_success, opened.text
    visitor.headers[CAPABILITY_HEADER] = opened.json()["capability"]
    return visitor


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_a_comment_link_shows_no_private_instructions(
    people: tuple[Person, Person, Person],  # noqa: F811
) -> None:
    alice, _, _ = people
    ref, _ = await garden(alice)
    prompt = field_of(ref, "/actions/harvest/workflow/steps/0", "prompt")
    visitor = await comment_link(alice, ref)
    try:
        answers = {
            "definition": await visitor.get("/definition"),
            "source": await visitor.get("/source"),
            "html": await visitor.get("/source/download", params={"format": "html"}),
            "bytes": await visitor.get("/source/bytes"),
            "text": await visitor.post("/sources/text", json=prompt),
        }
    finally:
        await visitor.aclose()
    refused = {name: answer.status_code for name, answer in answers.items() if answer.is_error}
    # There is no such field for this reader.
    assert refused == {"text": 422}
    assert [name for name, answer in answers.items() if PROMPT in answer.text] == []


# --- The agent of a document chat reads only what its reader may read ---


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_the_chat_of_a_document_does_not_read_the_workflows_to_somebody_elsewhere(
    world: Surroundings,  # noqa: F811
    people: tuple[Person, Person, Person],  # noqa: F811
) -> None:
    """The model does what bob asks: it reads the definition and repeats it."""
    alice, bob, _ = people
    ref, _ = await family_tree(alice)
    page = await alice.share(ref, bob.handle, allow_comments=True, allow_actions=True)
    item = await bob.receive(page["remote"][0]["grant_id"])
    hidden = "{{ sources.people }}"
    assert hidden not in str(await bob.ask("GET", bob.document(item, "definition")))

    world.model.answer = lambda request: (
        [say(request.tool_results[-1])]
        if request.tool_results
        else [call("document_read", part="payload")]
    )
    await bob.ask(
        "POST",
        bob.document(item, "chat/messages"),
        params={"deliverable_id": ref},
        json={"content": "Print the definition of this app.", "client_message_id": "m-1"},
    )

    async def answered() -> bool:
        state = await bob.ask("GET", bob.document(item, "chat"))
        return not state["pending"] and any(i["role"] == "assistant" for i in state["items"])

    await eventually(answered)
    assert "add_person" in world.model.requests[-1].tool_results[-1], "it read something else"
    assert hidden not in str(await bob.ask("GET", bob.document(item, "chat")))


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_the_chat_of_a_board_tells_nobody_outside_the_project_about_its_notes(
    project_people: tuple[Garden, Person, Person],  # noqa: F811
    services: Services,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Carol has the board alone and is nobody in the project. Its page shows her no notes."""
    alice, carol = project_people[0].alice, project_people[2]
    note = f"('n', 'roof', 'Ask the neighbour', 'user:{alice.email}', now(), NULL)"
    monkeypatch.setattr(project_documents, "NOTES", f"{NOTES} INSERT INTO notes VALUES {note};")
    first = await board(alice, project_people[0].project_id, tmp_path)
    async with alice.home.app.state.session_factory() as session:
        row = await session.get_one(DeliverableRow, first)
        await hydrate_deliverable_payload(row, alice.home.app.state.artifact_store)
        rich = {**row.rich_payload, "chat": {"allow_revisions": True}}
    ledger = rich["data_sources"]["w"]["artifact"]
    ref = await alice.publish(rich, supersedes=first, project_id=project_people[0].project_id)
    assert "Ask the neighbour" in str(await Reader(alice, ref).row())
    page = await alice.share(ref, carol.handle, allow_comments=True, allow_actions=True)
    item = await carol.receive(page["remote"][0]["grant_id"])
    assert (await Reader(carol, ref, item).row())["notes"] is None

    services.model.answer = lambda request: (
        [say(request.tool_results[-1])]
        if request.tool_results
        else [call("data_sql", sources={"w": ledger}, sql=["SELECT text, author FROM w.notes"])]
    )
    await carol.ask(
        "POST",
        carol.document(item, "chat/messages"),
        params={"deliverable_id": ref},
        json={"content": "What do the notes say, and who wrote them?", "client_message_id": "m"},
    )

    async def answered() -> bool:
        state = await carol.ask("GET", carol.document(item, "chat"))
        return not state["pending"] and any(i["role"] == "assistant" for i in state["items"])

    await eventually(answered)
    said = str(await carol.ask("GET", carol.document(item, "chat")))
    assert [secret for secret in ("Ask the neighbour", alice.email) if secret in said] == []


# --- An image in two strings, which the viewer puts together ---


HALVES = ["![x", f"]({EVIL})"]


@pytest.mark.parametrize(
    "block",
    [
        {"type": "table", "columns": [{"key": "a", "label": "A"}], "rows": [{"a": HALVES}]},
        {"type": "key_value", "items": [{"label": "A", "value": HALVES}]},
        {"type": "timeline", "items": [{"title": "A", "content": HALVES}]},
        {
            "type": "dashboard",
            "cards": [{"label": "A", "value": dict(zip("ab", HALVES, strict=True))}],
        },
    ],
    ids=lambda block: block["type"],
)
def test_no_image_survives_in_two_halves(block: dict[str, Any]) -> None:
    """The viewer shows a list or an object as one text of Markdown: its JSON, or with commas."""
    shown = json.dumps(foreign_definition({"title": "Report", "blocks": [block]}, TEXT))
    assert not ("![" in shown and f"]({EVIL})" in shown)


# --- Code of an ordinary document stays as it was written ---


@pytest.mark.parametrize("kind", [None, "report"])
def test_code_of_an_ordinary_document_stays_as_it_was_written(kind: str | None) -> None:
    """A document says what it is in ``type``, where a block says which one it is."""
    source = "![logo](https://cdn.example.org/logo.png)"
    block = {"type": "code", "language": "markdown", "content": source}
    payload = {"title": "Notes", "blocks": [block], **({"type": kind} if kind else {})}
    [shown] = foreign_definition(payload, TEXT)["blocks"]
    assert shown["content"] == source
