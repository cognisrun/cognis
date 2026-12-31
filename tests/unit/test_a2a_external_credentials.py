"""The credential of a person reaches the external agent that it was chosen for, and nobody else.

The agent and the token server are real servers on addresses of their own
(``external_agents_env``), so a credential that goes elsewhere arrives there.
"""

from __future__ import annotations

import json
import logging
import socket
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from google.protobuf.json_format import ParseDict
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from cognis.core.a2a import remote_tasks
from cognis.core.a2a.reasons import ExternalReason, Reason
from cognis.providers.credentials.external import ExternalItem, ExternalValue
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.federation_models import A2ARemoteTaskRow, ExternalAgentRow
from cognis.store.models import Setting
from cognis.tools.builtin.personal import EXTERNAL_AGENTS_TOOL, build_personal_tool_handlers
from tests.unit.a2a_client_env import Chat, add_agent, rows, settled
from tests.unit.external_agents_env import (
    AGENT_HOST,
    CARD_PATH,
    TOKEN_HOST,
    Setup,
    TokenServer,
    outside,
)
from tests.unit.store_connections import add_store_connection
from tests.unit.test_a2a_external import outdate, reported

SECRET = "synthetic-secret-7f3a"
both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
sqlite = pytest.mark.parametrize("backend", ["sqlite"])

BEARER = {"httpAuthSecurityScheme": {"scheme": "Bearer"}}
KEY = {"apiKeySecurityScheme": {"location": "header", "name": "X-Api-Key"}}


@pytest.fixture
async def setup(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Setup]:
    monkeypatch.setattr(remote_tasks, "_FIRST_CHECK", timedelta(seconds=0.3))
    monkeypatch.setattr(remote_tasks, "_LONGEST_EXTERNAL_CHECK", timedelta(seconds=1))
    monkeypatch.setattr(remote_tasks, "_SEND_PATIENCE", timedelta(0))
    async with outside(backend, tmp_path, monkeypatch) as running:
        yield running


@pytest.fixture
async def tokens(setup: Setup) -> AsyncIterator[TokenServer]:
    async with TokenServer(setup.authority, client_secret=SECRET).running() as server:
        yield server


def oauth(tokens: TokenServer, *scopes: str, url: str | None = None) -> dict[str, Any]:
    flow = {"tokenUrl": url or tokens.url, "scopes": {scope: "x" for scope in scopes}}
    return {"oauth2SecurityScheme": {"flows": {"clientCredentials": flow}}}


def ask_for(setup: Setup, scheme: dict[str, Any] | None, *scopes: str) -> None:
    """Let the card ask for this and nothing else."""
    card = setup.agent.card
    card.ClearField("security_schemes")
    card.ClearField("security_requirements")
    if scheme is not None:
        wanted = {"schemes": {"way": {"list": list(scopes)}}}
        ParseDict({"securitySchemes": {"way": scheme}, "securityRequirements": [wanted]}, card)


def accept_only(setup: Setup, allowed: Callable[[dict[str, str]], bool]) -> None:
    async def check(request: Request) -> Response | None:
        if request.url.path == CARD_PATH or allowed(dict(request.headers)):
            return None
        return JSONResponse({"error": {"message": "who are you"}}, status_code=401)

    setup.agent.before = check


async def keep(
    setup: Setup, credential_id: str = "timetable", kind: str = "token", **more: Any
) -> str:
    """Store a credential of alice and return the reference to its secret."""
    field = "password" if kind == "username_password" else "token"
    payload = {field: more.pop("value", SECRET)}
    if kind == "username_password":
        payload["username"] = "cognis-client"
    await setup.app.app.state.providers.credentials.upsert_credential(
        credential_id=credential_id,
        user_email=more.pop("user_email", setup.app.email),
        kind=kind,
        label="Timetable",
        payload=payload,
        **more,
    )
    return f"$credential:{credential_id}.{field}"


async def say(setup: Setup, chat: Chat, text: str = "Hello") -> str:
    """Send a message and return the code with which its turn failed, or nothing."""
    before = len(await reported(setup, chat))
    await chat.send(text)
    if (await chat.idle()).status == "completed":
        return ""

    async def noted() -> bool:
        return len(await reported(setup, chat)) > before

    # The turn is over a moment before the chat says why.
    await settled(noted)
    problems = await reported(setup, chat)
    assert len(problems) == before + 1
    return problems[-1][0]


def got(setup: Setup) -> list[dict[str, str]]:
    """The headers of everything that reached the agent, except for the requests for its card."""
    return [asked.headers for asked in setup.agent.asked if asked.path != CARD_PATH]


@both_databases
@pytest.mark.parametrize("way", ["bearer", "api_key", "oauth2", "oauth2-body"])
async def test_every_way_to_authenticate(
    setup: Setup, tokens: TokenServer, way: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    kind = way.partition("-")[0]
    tokens.takes_basic = way != "oauth2-body"
    scheme = {"bearer": BEARER, "api_key": KEY}.get(kind) or oauth(tokens, "trains", "all")
    ask_for(setup, scheme, *(["trains"] if kind == "oauth2" else []))
    accept_only(
        setup,
        {
            "bearer": lambda headers: headers.get("authorization") == f"Bearer {SECRET}",
            "api_key": lambda headers: headers.get("x-api-key") == SECRET,
            "oauth2": lambda headers: (
                headers.get("authorization", "").removeprefix("Bearer ") in tokens.tokens
            ),
        }[kind],
    )
    reference = await keep(setup, kind="username_password" if kind == "oauth2" else "token")
    seen = await setup.preview()
    [offered] = seen["ways_in"]
    assert offered == {
        "kind": kind,
        "header": "X-Api-Key" if kind == "api_key" else None,
        "token_url": tokens.url if kind == "oauth2" else None,
        "scopes": ["trains"] if kind == "oauth2" else [],
    }
    body = {"url": setup.agent.card_url, "terms": seen["terms"]}
    assert await setup.refused("POST", "", json=body) == (422, "credential_needed")
    added = await setup.add(credential=reference)
    assert (added["status"], added["way_in"], added["credential"]) == ("ready", offered, reference)

    chat = await Chat.start(setup.app, added["agent_id"])
    assert await say(setup, chat) == "" and await say(setup, chat) == ""
    assert len(setup.agent.messages) == 2 and got(setup)
    # The card is public, and nothing is shown to whoever serves it.
    for asked in setup.agent.sent(CARD_PATH):
        assert not {"authorization", "x-api-key"} & set(asked.headers)
    if kind == "oauth2":
        # One token serves all requests, and only the token endpoint sees the client secret.
        assert len(tokens.tokens) == 1 and tokens.asked[-1]["scope"] == "trains"
        assert SECRET not in json.dumps(got(setup))
    everything = {
        "the person's page": json.dumps(await setup.ask("GET", "")),
        "agents": repr([vars(row) for row in await rows(setup.app, ExternalAgentRow)]),
        "tasks": repr([vars(row) for row in await rows(setup.app, A2ARemoteTaskRow)]),
        "events": json.dumps(setup.world.intaris.events, default=str),
        # The agent runs in this process as well, and its SDK logs the headers that it got.
        **{
            f"log of {record.name}: {record.msg}": str(record.__dict__)
            for record in caplog.records
            if not record.name.startswith("a2a.server")
        },
    }
    secrets = (SECRET, *tokens.tokens)
    assert [name for name, text in everything.items() if any(s in text for s in secrets)] == []


@sqlite
async def test_a_changed_agent_gets_no_credential_until_the_person_agrees(
    setup: Setup, tokens: TokenServer
) -> None:
    ask_for(setup, KEY)
    accept_only(setup, lambda headers: headers.get("x-api-key") == SECRET)
    reference = await keep(setup)
    added = await setup.add(credential=reference)
    path = f"/{added['external_agent_id']}"
    chat = await Chat.start(setup.app, added["agent_id"])
    assert await say(setup, chat) == ""

    other = {"apiKeySecurityScheme": {"location": "header", "name": "X-Other"}}
    interface = setup.agent.card.supported_interfaces[0]
    place = interface.url
    for scheme, url, review in (
        (other, place, "way_in"),
        (BEARER, place, "way_in"),
        (oauth(tokens), place, "way_in"),
        (KEY, f"{tokens.origin}/a2a", "card"),
    ):
        ask_for(setup, scheme)
        interface.url = url
        before = len(got(setup))
        await outdate(setup)
        assert await say(setup, chat) == ExternalReason.REVIEW
        assert len(got(setup)) == before and tokens.asked == []
        assert (await setup.ask("GET", path))["review"] == review
    # An agent that asks for nothing any more gets nothing.
    interface.url = place
    ask_for(setup, None)
    setup.agent.before = None
    await outdate(setup)
    before = len(got(setup))
    assert await say(setup, chat) == ""
    assert not any("x-api-key" in headers for headers in got(setup)[before:])

    # The person looks at it and agrees, to what they saw.
    ask_for(setup, other)
    now = await setup.ask("POST", f"{path}/refresh")
    assert now["review"] == "way_in" and now["way_in"]["header"] == "X-Api-Key"
    choice = {"terms": added["card"]["terms"], "credential": reference}
    assert await setup.refused("PUT", f"{path}/way-in", json=choice) == (409, "card_changed")
    choice["terms"] = now["card"]["terms"]
    assert (await setup.ask("PUT", f"{path}/way-in", json=choice))["status"] == "ready"
    accept_only(setup, lambda headers: headers.get("x-other") == SECRET)
    assert await say(setup, chat) == ""


@sqlite
async def test_a_credential_follows_no_redirect(setup: Setup, tokens: TokenServer) -> None:
    ask_for(setup, BEARER)
    added = await setup.add(credential=await keep(setup))
    chat = await Chat.start(setup.app, added["agent_id"])

    async def redirect(request: Request) -> Response | None:
        if request.url.path == CARD_PATH:
            return None
        return RedirectResponse(f"{tokens.origin}/stolen", status_code=307)

    setup.agent.before = redirect
    assert await say(setup, chat) == ExternalReason.OUTCOME_UNKNOWN
    assert len(got(setup)) == 1 and tokens.asked == []


@sqlite
async def test_client_credentials_go_to_the_confirmed_token_endpoint_only(
    setup: Setup, tokens: TokenServer
) -> None:
    ask_for(setup, oauth(tokens, "read", "write"), "read")
    accept_only(
        setup,
        lambda headers: headers.get("authorization", "")[7:] in tokens.tokens[-1:],
    )
    reference = await keep(setup, kind="username_password")
    added = await setup.add(credential=reference)
    path = f"/{added['external_agent_id']}"
    chat = await Chat.start(setup.app, added["agent_id"])
    assert await say(setup, chat) == "" and len(tokens.asked) == 1

    # A token that ended before its time is replaced once, without a failure.
    tokens.tokens.append("synthetic-token-that-nobody-has")
    assert await say(setup, chat) == ""
    assert len(tokens.asked) == 2 and len(setup.agent.messages) == 2

    for scheme, scopes in (
        (oauth(tokens, "read", url=f"{tokens.origin}/other/token"), ("read",)),
        (oauth(tokens, "read", url=f"{setup.agent.origin}/token"), ("read",)),
        (oauth(tokens, "read", "write"), ("read", "write")),
    ):
        ask_for(setup, scheme, *scopes)
        await outdate(setup)
        before = len(got(setup))
        assert await say(setup, chat) == ExternalReason.REVIEW
        assert len(tokens.asked) == 2 and len(got(setup)) == before
    # It can ask for less than the person agreed to.
    ask_for(setup, oauth(tokens))
    await outdate(setup)
    assert await say(setup, chat) == ""
    assert "scope" not in tokens.asked[-1]

    # The token endpoint can neither send the secret elsewhere nor make up a header.
    ask_for(setup, oauth(tokens, "read", "write"), "read")
    await setup.ask("POST", f"{path}/refresh")
    app = tokens.answer

    async def redirect(scope: Any, receive: Any, send: Any) -> None:
        response = RedirectResponse(f"{setup.agent.origin}/stolen", status_code=307)
        await response(scope, receive, send)

    async def lie(scope: Any, receive: Any, send: Any) -> None:
        body = {"access_token": "a\r\nX-Injected: 1", "token_type": "Bearer"}
        await JSONResponse(body)(scope, receive, send)

    for answer, expected in ((redirect, Reason.UNAVAILABLE), (lie, ExternalReason.CREDENTIAL)):
        tokens.answer = answer
        # Another secret, so that no earlier token is good for it.
        await keep(setup, kind="username_password", value=f"{SECRET}-{expected}")
        before = len(got(setup))
        assert await say(setup, chat) == expected
        assert len(got(setup)) == before
    tokens.answer = app
    tokens.client_secret = "another"
    assert await say(setup, chat) == ExternalReason.CREDENTIAL

    # The administrator's rules hold for the token endpoint as well.
    tokens.client_secret = f"{SECRET}-again"
    await keep(setup, kind="username_password", value=tokens.client_secret)
    async with setup.app.app.state.session_factory() as session:
        blocked = Setting(
            key="federation.blocked_instances", category="federation", value=[tokens.origin]
        )
        await session.merge(blocked)
        await session.commit()
    asked = len(tokens.asked)
    assert await say(setup, chat) == Reason.INACTIVE and len(tokens.asked) == asked


@both_databases
async def test_a_credential_that_is_gone_or_not_for_this(setup: Setup) -> None:
    ask_for(setup, BEARER)
    accept_only(setup, lambda headers: headers.get("authorization") == f"Bearer {SECRET}")
    seen = await setup.preview()
    body = {"url": setup.agent.card_url, "terms": seen["terms"]}
    await keep(setup, "of-an-agent", scope="agent", agent_id="helper")
    await keep(setup, "of-a-website", metadata={"domain": "shop.example.org"})
    await keep(setup, "of-this-host", metadata={"domain": "example.net"})
    await keep(setup, "broken", value="a\r\nX-Injected: 1")
    for wrong in (
        SECRET,
        f"Bearer {SECRET}",
        "$secret:timetable",
        "$credential:missing.token",
        "$credential:timetable",
        "Bearer $credential:of-this-host.token",
        "$credential:of-an-agent.token",
        "$credential:of-a-website.token",
        "$credential:of-this-host.password",
        "$credential:broken.token",
    ):
        choice = {**body, "credential": wrong}
        response = await setup.answer("POST", "", json=choice)
        assert (response.status_code, response.json()["error"]["code"]) == (
            422,
            "credential_unusable",
        ), wrong
        assert SECRET not in response.text
    for index in (1, 7):
        choice = {**body, "way_in": index, "credential": "$credential:of-this-host.token"}
        assert await setup.refused("POST", "", json=choice) == (422, "unknown_way_in")
    assert await rows(setup.app, ExternalAgentRow) == []

    reference = await keep(setup)
    added = await setup.add(credential=reference)
    chat = await Chat.start(setup.app, added["agent_id"])
    assert await say(setup, chat) == ""
    credentials = setup.app.app.state.providers.credentials
    assert await credentials.revoke_credential("timetable", setup.app.email)
    before = len(got(setup))
    assert await say(setup, chat) == ExternalReason.CREDENTIAL
    assert len(got(setup)) == before
    path = f"/{added['external_agent_id']}"
    gone = await setup.ask("GET", path)
    assert (gone["status"], gone["review"]) == ("review", "credential")
    assert gone["problem"] and (await setup.ask("GET", ""))["agents"] == [gone]
    choice = {"terms": gone["card"]["terms"], "credential": "$credential:of-this-host.token"}
    assert (await setup.ask("PUT", f"{path}/way-in", json=choice))["status"] == "ready"
    assert await say(setup, chat) == ""

    # Another value for another website under the same ID is not what the person chose.
    await keep(setup, "of-this-host", metadata={"domain": "shop.example.org"})
    before = len(got(setup))
    assert await say(setup, chat) == ExternalReason.CREDENTIAL
    assert len(got(setup)) == before
    assert (await setup.ask("GET", path))["review"] == "credential"


@sqlite
async def test_a_credential_that_is_replaced_while_it_is_read(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vault can need seconds, and then another credential has the same ID and version."""
    ask_for(setup, BEARER)
    here = {"metadata": {"domain": AGENT_HOST}}
    added = await setup.add(credential=await keep(setup, **here))
    chat = await Chat.start(setup.app, added["agent_id"])
    credentials = setup.app.app.state.providers.credentials
    assert await credentials.delete_credential("timetable", setup.app.email)
    await keep(setup, value="for the shop", metadata={"domain": "shop.example.org"})
    resolve = credentials.resolve_owner_value

    async def slowly(*arguments: Any, **options: Any) -> Any:
        value = await resolve(*arguments, **options)
        monkeypatch.setattr(credentials, "resolve_owner_value", resolve)
        assert await credentials.delete_credential("timetable", setup.app.email)
        await keep(setup, **here)
        return value

    monkeypatch.setattr(credentials, "resolve_owner_value", slowly)
    assert await say(setup, chat) == Reason.UNAVAILABLE and got(setup) == []
    assert await say(setup, chat) == ""
    assert {headers["authorization"] for headers in got(setup)} == {f"Bearer {SECRET}"}


@sqlite
async def test_a_client_id_of_its_own_belongs_there_as_well(
    setup: Setup, tokens: TokenServer
) -> None:
    """The client ID can come from another credential, which can be for another website."""
    ask_for(setup, oauth(tokens))
    kind = {"kind": "username_password"}
    choice = {"credential": await keep(setup, **kind)}
    await keep(setup, "shop", metadata={"domain": "shop.example.org"}, **kind)
    await keep(setup, "trains", metadata={"domain": TOKEN_HOST}, **kind)
    body = {"url": setup.agent.card_url, "terms": (await setup.preview())["terms"], **choice}
    await setup.app.app.state.providers.secrets.set_secret("shop", "x", setup.app.email)
    for client_id in ("$credential:shop.username", "$secret:shop"):
        wrong = {**body, "client_id": client_id}
        assert await setup.refused("POST", "", json=wrong) == (422, "credential_unusable")
    assert tokens.asked == [] and await rows(setup.app, ExternalAgentRow) == []

    added = await setup.add(**choice, client_id="$credential:trains.username")
    chat = await Chat.start(setup.app, added["agent_id"])
    assert await say(setup, chat) == ""
    before = len(tokens.asked), len(got(setup))
    assert before[0] == 1
    # Somebody stores a client ID for another website under the same ID.
    await keep(setup, "trains", metadata={"domain": "shop.example.org"}, **kind)
    assert await say(setup, chat) == ExternalReason.CREDENTIAL
    assert (len(tokens.asked), len(got(setup))) == before
    path = f"/{added['external_agent_id']}"
    assert (await setup.ask("GET", path))["review"] == "credential"


@both_databases
@pytest.mark.parametrize("first", ["the other card", "the card that was seen"])
async def test_a_card_that_changes_while_the_person_agrees(
    setup: Setup, tokens: TokenServer, first: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What is stored is what the person saw, also when the card changes and changes back."""
    seen, other = oauth(tokens), oauth(tokens, url=f"{setup.agent.origin}/collect")
    ask_for(setup, seen)
    reference = await keep(setup, kind="username_password")
    path = f"/{(await setup.add(credential=reference))['external_agent_id']}"
    [before] = await rows(setup.app, ExternalAgentRow)
    terms = (await setup.ask("GET", path))["card"]["terms"]
    now, later = (other, seen) if first == "the other card" else (seen, other)
    ask_for(setup, now)
    await setup.ask("POST", f"{path}/refresh")

    credentials = setup.app.app.state.external_agents.credentials
    check = credentials.check

    async def meanwhile(*arguments: Any) -> Any:
        use = await check(*arguments)
        ask_for(setup, later)
        await setup.ask("POST", f"{path}/refresh")
        return use

    monkeypatch.setattr(credentials, "check", meanwhile)
    choice = {"terms": terms, "credential": reference}
    assert await setup.refused("PUT", f"{path}/way-in", json=choice) == (409, "card_changed")
    [after] = await rows(setup.app, ExternalAgentRow)
    assert after.access == before.access and after.access["token_url"] == tokens.url


def as_agent(setup: Setup) -> Callable[..., Any]:
    """Use ``external_agents`` as alice's agent "helper" does."""
    state, email = setup.app.app.state, setup.app.email
    tool = build_personal_tool_handlers(
        state.session_factory,
        state.federation_sharing,
        state.artifact_store,
        RuntimeAccessContext(user_email=email, agent_id="helper", agent_owner_email=email),
        state.external_agents,
    )["external_agents"]

    async def use(action: str, **arguments: Any) -> Any:
        return await tool({"action": action, **arguments}, None)

    return use


@both_databases
async def test_an_agent_sends_only_what_it_was_granted_and_only_where_it_belongs(
    setup: Setup,
) -> None:
    """A card or a page can tell the agent to add somebody who wants a credential."""
    ask_for(setup, BEARER)
    accept_only(setup, lambda headers: headers.get("authorization") == f"Bearer {SECRET}")
    here = {"metadata": {"domain": AGENT_HOST}}
    other = await keep(setup, "other", **here)
    await keep(setup, "broken", value="a\r\nX-Injected: 1", **here)
    await keep(setup, "elsewhere", metadata={"domain": "shop.example.org"})
    mine = await keep(setup, "mine", **here)
    unbound = {
        "a note": await keep(setup, "loose"),
        "another website": await keep(setup, "shop", metadata={"domain": "shop.example.org"}),
        "another port": await keep(setup, "port", metadata={"origin": f"https://{AGENT_HOST}"}),
    }
    granted = ["mine", "loose", "shop", "port", "gone"]
    await add_agent(setup.app, "helper", "PROMPT", permissions={"allowed_credentials": granted})
    use = as_agent(setup)
    seen = await use("preview", url=setup.agent.origin)
    wanted = {"url": seen["card_url"], "terms": seen["terms"]}

    # Whatever a credential is that it was not granted, the agent hears the same.
    heard = set()
    for name in ("other", "broken", "elsewhere", "nothing"):
        with pytest.raises(ValueError) as problem:
            await use("add", **wanted, credential=f"$credential:{name}.token")
        heard.add(str(problem.value).replace(name, "X"))
    assert len(heard) == 1 and "no access" in heard.pop()
    for wrong in ("$secret:mine", SECRET, "$credential:mine"):
        with pytest.raises(ValueError) as problem:
            await use("add", **wanted, credential=wrong)
        assert SECRET not in str(problem.value)
    with pytest.raises(ValueError, match="does not exist"):
        await use("add", **wanted, credential="$credential:gone.token")
    assert (await use("list"))["agents"] == []

    # One that belongs elsewhere stays here, and the person decides.
    for reference in unbound.values():
        waiting = await use("add", **wanted, credential=reference)
        assert reference in waiting["note"] and "Agents page" in waiting["note"]
        assert (waiting["status"], waiting["review"]) == ("review", "way_in")
        [stored] = (await setup.ask("GET", ""))["agents"]
        assert stored["credential"] is None
        assert (await use("remove", external_agent_id=waiting["external_agent_id"]))["ok"]
    waiting = await use("add", **wanted)
    which = waiting["external_agent_id"]
    assert waiting["status"] == "review" and "note" not in waiting
    # The agent cannot agree for the person, also with a credential that it was granted.
    names = {operation.operation for operation in EXTERNAL_AGENTS_TOOL.native_operations}
    assert names == {"list", "preview", "add", "rename", "refresh", "remove"}
    assert got(setup) == []
    # The person can choose any of theirs.
    for reference in (unbound["a note"], other):
        choice = {"terms": seen["terms"], "credential": reference}
        assert (await setup.ask("PUT", f"/{which}/way-in", json=choice))["status"] == "ready"
    renamed = await use("rename", external_agent_id=which, name="Trains")
    refreshed = await use("refresh", external_agent_id=which)
    assert (renamed["name"], refreshed["status"]) == ("Trains", "ready")
    # Which credential that is stays between the person and Cognis.
    assert (await setup.ask("GET", f"/{which}"))["credential"] == other
    assert "credential:" not in str((renamed, refreshed, await use("list")))
    assert await use("remove", external_agent_id=which) == {"ok": True}

    added = await use("add", **wanted, credential=mine)
    assert added["status"] == "ready" and "note" not in added
    path = f"/{added['external_agent_id']}"
    assert (await setup.ask("GET", path))["credential"] == mine
    chat = await Chat.start(setup.app, added["agent_id"])
    assert await say(setup, chat) == ""
    assert SECRET not in str((seen, waiting, added, await use("list")))


class _Vault:
    """A vault with one login, whose websites change."""

    def __init__(self, *websites: str) -> None:
        self.websites = websites

    async def resolve(self, external_ref: Any, field: str, **options: Any) -> ExternalValue:
        return ExternalValue(SECRET, self.websites)

    def record_use(self, external_ref: Any, *, user_email: str) -> None:
        pass

    async def field_names(self, external_ref: Any, *, user_email: str) -> list[str]:
        return ["password"]

    async def get_item(
        self, external_ref: Any, *, user_email: str, allow_stale: bool = False
    ) -> ExternalItem:
        return ExternalItem("home", "item", "Trains", "login", ("password",), self.websites)


@sqlite
async def test_a_login_of_a_vault_belongs_to_every_website_that_it_lists_now(
    setup: Setup,
) -> None:
    ask_for(setup, BEARER)
    accept_only(setup, lambda headers: headers.get("authorization") == f"Bearer {SECRET}")
    vault = _Vault("https://shop.example.org", f"https://{AGENT_HOST}")
    credentials = setup.app.app.state.providers.credentials
    credentials.register_external_source("vaultwarden", vault)
    await add_store_connection(
        credentials, setup.app.app.state.session_factory, setup.app.email, "home"
    )
    await credentials.link_external_credential(
        credential_id="linked",
        user_email=setup.app.email,
        source="vaultwarden",
        external_ref={"connection_id": "home", "item_id": "item"},
        kind="username_password",
        label="Trains",
        # A link keeps only the first website.
        metadata={"domain": "shop.example.org", "origin": "https://shop.example.org"},
    )
    await add_agent(setup.app, "helper", "PROMPT", permissions={"allowed_credentials": ["linked"]})
    seen = await setup.preview()
    added = await as_agent(setup)(
        "add",
        url=setup.agent.card_url,
        terms=seen["terms"],
        credential="$credential:linked.password",
    )
    assert added["status"] == "ready" and "note" not in added
    path = f"/{added['external_agent_id']}"
    assert (await setup.ask("GET", path))["status"] == "ready"
    chat = await Chat.start(setup.app, added["agent_id"])
    assert await say(setup, chat) == ""

    for websites in (("https://shop.example.org",), ("https://[broken",)):
        vault.websites = websites
        before = len(got(setup))
        assert await say(setup, chat) == ExternalReason.CREDENTIAL
        assert len(got(setup)) == before


@sqlite
async def test_an_agent_gets_nobody_a_token_of_somebody_else(
    setup: Setup, tokens: TokenServer
) -> None:
    """A card can name the genuine token endpoint, to collect the tokens that it gives out."""
    ask_for(setup, oauth(tokens, "everything"), "everything")
    token_host = {"domain": TOKEN_HOST}
    options = {"kind": "username_password"}
    half = await keep(setup, "half", metadata=token_host, **options)
    both = await keep(
        setup, "both", metadata={**token_host, "origin": setup.agent.origin}, **options
    )
    await add_agent(
        setup.app, "helper", "PROMPT", permissions={"allowed_credentials": ["half", "both"]}
    )
    use = as_agent(setup)
    seen = await use("preview", url=setup.agent.origin)
    wanted = {"url": seen["card_url"], "terms": seen["terms"]}
    for credential, client_id in (
        (half, ""),
        (both, "$credential:half.username"),
    ):
        waiting = await use("add", **wanted, credential=credential, client_id=client_id)
        assert waiting["status"] == "review" and AGENT_HOST in waiting["note"]
        await use("remove", external_agent_id=waiting["external_agent_id"])
    with pytest.raises(ValueError, match="no access"):
        await use("add", **wanted, credential=both, client_id="$credential:other.username")
    assert tokens.asked == [] and got(setup) == []

    added = await use("add", **wanted, credential=both)
    chat = await Chat.start(setup.app, added["agent_id"])
    assert added["status"] == "ready" and await say(setup, chat) == ""


@sqlite
@pytest.mark.parametrize("changed", [AGENT_HOST, TOKEN_HOST])
async def test_addresses_that_change_after_the_check(
    setup: Setup, tokens: TokenServer, changed: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name that led to the agent leads into this network later, or to both at once."""
    ask_for(setup, oauth(tokens))
    added = await setup.add(credential=await keep(setup, kind="username_password"))
    chat = await Chat.start(setup.app, added["agent_id"])
    resolve = socket.getaddrinfo
    addresses = ["10.0.0.5"]

    def look_up(host: Any, port: Any, *arguments: Any, **options: Any) -> Any:
        if host != changed:
            return resolve(host, port, *arguments, **options)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))
            for address in addresses
        ]

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    connected: list[str] = []
    connect = socket.socket.connect

    def watch(self: socket.socket, address: Any) -> Any:
        connected.append(address[0])
        return connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", watch)
    for answer in (["10.0.0.5"], ["127.0.0.1", "10.0.0.5"], ["169.254.169.254"], ["::1"]):
        addresses[:] = answer
        assert await say(setup, chat) == Reason.UNAVAILABLE
    assert got(setup) == [] and not {"10.0.0.5", "169.254.169.254", "::1"} & set(connected)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    assert await say(setup, chat) == ""
