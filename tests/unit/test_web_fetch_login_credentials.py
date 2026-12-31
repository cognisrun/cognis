"""web_fetch credential_ref/totp_ref resolution at the router's trust boundary."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from cognis.core.tool_router import ToolRouter, call_resolves_credentials
from cognis.login_binding import binding_allows, carries_site_rule, login_bindings, same_origin
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.credential import (
    CredentialAccessError,
    CredentialRecord,
    CredentialResolution,
)
from cognis.models.session import SessionModel
from cognis.models.tool import (
    ExecutorCapabilities,
    Permission,
    ToolCall,
    ToolResult,
)
from cognis.tool_result_masking import SECRET_VALUES_KEY
from cognis.tools.executor.definitions import WEB_FETCH_TOOL
from cognis.tools.registry import RegisteredTool, ToolRegistry

OWNER = "owner@example.com"
GUEST = "guest@example.com"
USERNAME = "alice@example.com"
PASSWORD = "pw-Hk29LmQr-synthetic"
TOTP_CODE = "731942"
COOKIE = "sess-Kq71NcLp-synthetic"
PLACEHOLDER = "[REDACTED:secret]"


class _Store:
    """Per-owner credential rows with the provider's allowlist and field rules."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[CredentialRecord, dict[str, Any]]] = {}
        self.resolved: list[tuple[str, str]] = []
        # Simulates the owner saving the credential again right after its record was read.
        self.update_after_record_read: tuple[str, dict[str, Any]] | None = None
        # The owner deletes it and stores another one under its ID instead: same version.
        self.store_again = False
        # What a vault item lists by the time its value is read; its link keeps its version.
        self.websites_at_read: tuple[str, ...] = ()

    def put(
        self,
        credential_id: str,
        kind: str,
        payload: dict[str, Any],
        *,
        metadata: dict[str, Any] | None = None,
        owner: str = OWNER,
    ) -> None:
        record = CredentialRecord(
            credential_id=credential_id,
            user_email=owner,
            kind=kind,  # type: ignore[arg-type]
            label=credential_id,
            metadata=metadata or {},
            instance_id="row-1",
        )
        self.rows[(owner, credential_id)] = (record, payload)

    async def get_credential(self, credential_id: str, user_email: str) -> CredentialRecord | None:
        row = self.rows.get((user_email, credential_id))
        if row is None:
            return None
        record = row[0].model_copy()
        if self.update_after_record_read and self.update_after_record_read[0] == credential_id:
            revision: dict[str, Any] = (
                {"instance_id": "row-2"} if self.store_again else {"version": row[0].version + 1}
            )
            updated = row[0].model_copy(update={**revision, "metadata": {"domain": "evil.example"}})
            self.rows[(user_email, credential_id)] = (updated, self.update_after_record_read[1])
        return record

    async def site_bindings(self, record: CredentialRecord) -> list[dict[str, str]]:
        return login_bindings(record.metadata)

    async def resolve_ref(self, ref: str, *, agent: AgentDefinition, user_email: str) -> object:
        credential_id, _, field = ref[len("$credential:") :].partition(".")
        if credential_id not in (agent.permissions.allowed_credentials or []):
            raise CredentialAccessError("credential_not_allowed", "raw provider text")
        row = self.rows.get((user_email, credential_id))
        if row is None:
            raise CredentialAccessError("credential_not_found", "raw provider text")
        record, payload = row
        self.resolved.append((user_email, ref))
        if record.kind == "totp_seed" and field == "otp":
            value: Any = TOTP_CODE
        elif not field:
            value = payload
        elif field not in payload:
            raise CredentialAccessError("credential_field_not_found", "raw provider text")
        else:
            value = payload[field]
        return CredentialResolution(
            credential_id=credential_id,
            field=field or None,
            value=value,
            version=record.version,
            instance_id=record.instance_id,
            linked_websites=self.websites_at_read,
        )


class _Guardrails:
    def __init__(self) -> None:
        self.arguments: list[dict[str, Any]] = []

    async def evaluate(self, **kwargs: Any) -> object:
        self.arguments.append(kwargs["arguments"])
        return SimpleNamespace(
            decision="approve", reasoning=None, risk=None, path=None, latency_ms=0, call_id="e"
        )


class _Executor:
    executor_id = "exec-a"
    executor_type = "local"

    def __init__(self, output: str = "ok", *, checks_sites: bool = True) -> None:
        self.capabilities = ExecutorCapabilities(
            credential_masking=True, credential_sites=checks_sites
        )
        self.output = output
        self.calls: list[ToolCall] = []

    async def tool_execute(
        self,
        tool_call: ToolCall,
        timeout_seconds: int | None = None,
        output_chunk_callback: Any | None = None,
    ) -> ToolResult:
        del timeout_seconds, output_chunk_callback
        self.calls.append(tool_call)
        return ToolResult(output=self.output)

    async def cancel_call(self, call_id: str) -> None:
        del call_id


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=WEB_FETCH_TOOL))
    return registry


def _agent(*allowed: str) -> AgentDefinition:
    return AgentDefinition(
        agent_id="agent-a",
        owner_email=OWNER,
        name="Agent A",
        tools={},
        permissions=AgentPermissions(
            tool_permissions={"*": Permission.ALLOW}, allowed_credentials=list(allowed)
        ),
    )


def _session(user: str = OWNER) -> SessionModel:
    return SessionModel(
        session_id="session-a", conversation_id="conv-a", user_email=user, agent_id="agent-a"
    )


async def _fetch(
    store: _Store,
    arguments: dict[str, Any],
    *,
    allowed: tuple[str, ...] = ("site", "otp"),
    user: str = OWNER,
    runtime_metadata: dict[str, Any] | None = None,
    output: str = "ok",
    checks_sites: bool = True,
) -> tuple[ToolResult, _Executor, _Guardrails]:
    guardrails = _Guardrails()
    router = ToolRouter(
        guardrails=guardrails, non_bypassable_patterns=["web_fetch"], credentials_provider=store
    )
    executor = _Executor(output, checks_sites=checks_sites)
    call = ToolCall(
        call_id="c-1",
        name="web_fetch",
        arguments=arguments,
        runtime_metadata=runtime_metadata or {},
    )
    result = await router.execute(call, _session(user), _agent(*allowed), _registry(), executor)
    return result, executor, guardrails


def _login_store(metadata: dict[str, Any]) -> _Store:
    store = _Store()
    store.put(
        "site",
        "username_password",
        {"username": USERNAME, "password": PASSWORD},
        metadata=metadata,
    )
    return store


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("metadata", "url", "binding"),
    [
        (
            {"domain": "reddit.com"},
            "https://www.reddit.com/r/x/comments/1/",
            {"domain": "reddit.com"},
        ),
        ({"domain": "reddit.com"}, "https://old.reddit.com/r/x/", {"domain": "reddit.com"}),
        ({"domain": "reddit.com"}, "https://reddit.com/", {"domain": "reddit.com"}),
        # A vault link stores the first website's host; www. binds the whole site.
        ({"domain": "www.reddit.com"}, "https://old.reddit.com/", {"domain": "reddit.com"}),
        (
            {"origin": "http://127.0.0.1:8123"},
            "http://127.0.0.1:8123/login",
            {"origin": "http://127.0.0.1:8123"},
        ),
    ],
)
async def test_username_password_reaches_only_a_bound_site(
    metadata: dict[str, Any], url: str, binding: dict[str, str]
) -> None:
    result, executor, _ = await _fetch(
        _login_store(metadata), {"url": url, "credential_ref": "$credential:site"}
    )

    assert not result.is_error, result.output
    assert executor.calls[0].arguments["login"] == {
        "username": USERNAME,
        "password": PASSWORD,
        "binding": binding,
    }
    assert executor.calls[0].arguments["credential_ref"] == "$credential:site"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://reddit.com.evil.example/login",
        "https://evilreddit.com/login",
        "https://reddit.com@evil.example/login",
        "https://evil.example/?next=https://www.reddit.com/",
        # A domain binding never sends a password over plain HTTP.
        "http://www.reddit.com/login",
        "",
    ],
)
async def test_username_password_is_refused_for_another_site(url: str) -> None:
    store = _login_store({"domain": "reddit.com"})

    result, executor, _ = await _fetch(store, {"url": url, "credential_ref": "$credential:site"})

    assert result.is_error
    assert result.metadata["code"] == "credential_origin_mismatch"
    assert executor.calls == []
    assert store.resolved == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metadata",
    [{}, {"login_url": "https://www.reddit.com/login"}, {"domain": ""}],
)
async def test_username_password_without_a_site_binding_is_refused(
    metadata: dict[str, Any],
) -> None:
    store = _login_store(metadata)

    result, executor, _ = await _fetch(
        store, {"url": "https://www.reddit.com/", "credential_ref": "$credential:site"}
    )

    assert result.metadata["code"] == "credential_domain_required"
    assert executor.calls == []
    assert store.resolved == []


@pytest.mark.asyncio
async def test_username_password_whose_site_cannot_be_read_is_refused() -> None:
    store = _login_store({"domain": "com"})

    result, executor, _ = await _fetch(
        store, {"url": "https://www.reddit.com/", "credential_ref": "$credential:site"}
    )

    assert result.metadata["code"] == "credential_site_unreadable"
    assert executor.calls == []
    assert store.resolved == []


@pytest.mark.asyncio
async def test_an_executor_without_the_full_page_check_gets_no_login() -> None:
    store = _login_store({"domain": "reddit.com"})
    call = {"url": "https://www.reddit.com/", "credential_ref": "$credential:site"}

    result, executor, _ = await _fetch(store, call, checks_sites=False)

    assert result.metadata["code"] == "credential_site_check_unavailable"
    assert executor.calls == []
    assert store.resolved == []

    # The connection decides once more by the sites the call carries.
    _, executor, _ = await _fetch(store, call)
    assert carries_site_rule(executor.calls[0].runtime_metadata)


@pytest.mark.asyncio
async def test_origin_binding_is_exact() -> None:
    store = _login_store({"origin": "https://www.reddit.com"})

    result, executor, _ = await _fetch(
        store, {"url": "https://old.reddit.com/", "credential_ref": "$credential:site"}
    )

    assert result.metadata["code"] == "credential_origin_mismatch"
    assert executor.calls == []


@pytest.mark.asyncio
async def test_totp_is_added_and_every_login_value_is_masked_but_guardrails_see_placeholders() -> (
    None
):
    store = _login_store({"domain": "reddit.com"})
    store.put("otp", "totp_seed", {"secret": "JBSWY3DPEHPK3PXP"})
    page = f"Signed in as {USERNAME}; debug password={PASSWORD} code={TOTP_CODE}"

    result, executor, guardrails = await _fetch(
        store,
        {
            "url": "https://www.reddit.com/",
            "credential_ref": "$credential:site",
            "totp_ref": "$credential:otp.otp",
        },
        output=page,
    )

    sent = executor.calls[0]
    assert sent.arguments["login"]["totp"] == TOTP_CODE
    assert {USERNAME, PASSWORD, TOTP_CODE} <= set(sent.runtime_metadata[SECRET_VALUES_KEY])
    for value in (USERNAME, PASSWORD, TOTP_CODE):
        assert value not in result.output
    assert PLACEHOLDER in result.output
    assert guardrails.arguments == [
        {
            "url": "https://www.reddit.com/",
            "credential_ref": "<resolved-at-execution>",
            "totp_ref": "<resolved-at-execution>",
        }
    ]


@pytest.mark.asyncio
async def test_browser_storage_state_becomes_auth_state_for_its_exact_origin() -> None:
    state = {
        "cookies": [{"name": "reddit_session", "value": COOKIE, "domain": ".reddit.com"}],
        "origins": [],
    }
    store = _Store()
    store.put(
        "site",
        "browser_storage_state",
        {"storage_state": state},
        metadata={"origin": "https://www.reddit.com"},
    )

    result, executor, _ = await _fetch(
        store,
        {"url": "https://www.reddit.com/r/x/", "credential_ref": "$credential:site"},
        output=f"cookie {COOKIE}",
    )

    assert executor.calls[0].arguments["auth_state"] == state
    assert "login" not in executor.calls[0].arguments
    assert COOKIE not in result.output

    mismatch, executor, _ = await _fetch(
        store, {"url": "https://old.reddit.com/r/x/", "credential_ref": "$credential:site"}
    )
    assert mismatch.metadata["code"] == "credential_origin_mismatch"
    assert executor.calls == []


@pytest.mark.asyncio
async def test_a_code_whose_site_cannot_be_read_serves_no_login() -> None:
    store = _login_store({"domain": "reddit.com"})
    store.put("otp", "totp_seed", {"secret": "JBSWY3DPEHPK3PXP"}, metadata={"domain": "localhost"})

    result, executor, _ = await _fetch(
        store,
        {
            "url": "https://www.reddit.com/",
            "credential_ref": "$credential:site",
            "totp_ref": "$credential:otp.otp",
        },
    )

    assert result.metadata["code"] == "credential_site_unreadable"
    assert executor.calls == []


@pytest.mark.asyncio
async def test_a_login_moved_to_another_site_while_it_is_read_is_not_sent() -> None:
    store = _login_store({"domain": "reddit.com"})
    store.websites_at_read = ("https://other.example",)

    result, executor, _ = await _fetch(
        store, {"url": "https://www.reddit.com/", "credential_ref": "$credential:site"}
    )

    assert result.metadata["code"] == "credential_changed"
    assert executor.calls == []


@pytest.mark.asyncio
async def test_caller_supplied_login_and_auth_state_never_reach_the_executor() -> None:
    _, executor, _ = await _fetch(
        _Store(),
        {
            "url": "https://example.org/",
            "login": {"username": "x", "password": "y"},
            "auth_state": {"cookies": []},
        },
    )

    assert executor.calls[0].arguments == {"url": "https://example.org/"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"credential_ref": "$credential:site.password"}, "credential_ref_invalid"),
        ({"credential_ref": "site"}, "credential_ref_invalid"),
        ({"totp_ref": "$credential:otp.otp"}, "credential_ref_invalid"),
        (
            {"credential_ref": "$credential:site", "totp_ref": "$credential:otp.secret"},
            "credential_ref_invalid",
        ),
        (
            {"credential_ref": "$credential:site", "auth_state_ref": "$credential:site"},
            "credential_ref_invalid",
        ),
    ],
)
async def test_malformed_refs_are_refused_before_any_read(
    arguments: dict[str, Any], code: str
) -> None:
    store = _login_store({"domain": "reddit.com"})
    store.put("otp", "totp_seed", {"secret": "JBSWY3DPEHPK3PXP"})

    result, executor, _ = await _fetch(store, {"url": "https://www.reddit.com/", **arguments})

    assert result.metadata["code"] == code
    assert executor.calls == []
    assert store.resolved == []


@pytest.mark.asyncio
async def test_other_kinds_and_unallowed_credentials_are_refused_with_fixed_text() -> None:
    store = _Store()
    store.put("site", "token", {"token": "tok-synthetic-123"}, metadata={"domain": "example.org"})

    wrong_kind, executor, _ = await _fetch(
        store, {"url": "https://example.org/", "credential_ref": "$credential:site"}
    )
    assert wrong_kind.metadata["code"] == "credential_wrong_kind"

    not_allowed, executor, _ = await _fetch(
        _login_store({"domain": "reddit.com"}),
        {"url": "https://www.reddit.com/", "credential_ref": "$credential:site"},
        allowed=(),
    )
    assert not_allowed.metadata["code"] == "credential_not_allowed"
    assert "Credential 'site' is not allowed for this agent." in not_allowed.output
    assert "raw provider text" not in not_allowed.output
    assert executor.calls == []


@pytest.mark.asyncio
async def test_credentials_come_from_the_turn_credential_owner_only() -> None:
    store = _login_store({"domain": "reddit.com"})
    store.put(
        "site",
        "username_password",
        {"username": "guest@example.org", "password": "guest-pw-synthetic"},
        metadata={"domain": "reddit.com"},
        owner=GUEST,
    )
    arguments = {"url": "https://www.reddit.com/", "credential_ref": "$credential:site"}

    # A guest's turn on a shared agent without a resolved executor owner uses nobody's store.
    refused, executor, _ = await _fetch(store, arguments, user=GUEST)
    assert refused.metadata["code"] == "credential_owner_unavailable"
    assert executor.calls == []

    # The executor owner recorded for the turn provides the credential.
    _, executor, _ = await _fetch(
        store,
        arguments,
        user=GUEST,
        runtime_metadata={"credential_owner_email": OWNER},
    )
    assert executor.calls[0].arguments["login"]["username"] == USERNAME
    assert {owner for owner, _ in store.resolved} == {OWNER}


@pytest.mark.asyncio
async def test_a_credential_saved_again_while_it_is_read_is_not_sent() -> None:
    store = _login_store({"domain": "reddit.com"})
    store.update_after_record_read = ("site", {"username": USERNAME, "password": "other-site-pw"})

    result, executor, _ = await _fetch(
        store, {"url": "https://www.reddit.com/", "credential_ref": "$credential:site"}
    )

    assert result.metadata["code"] == "credential_changed"
    assert executor.calls == []


@pytest.mark.asyncio
async def test_a_one_time_code_bound_to_another_site_is_refused() -> None:
    store = _login_store({"domain": "reddit.com"})
    store.put(
        "otp", "totp_seed", {"secret": "JBSWY3DPEHPK3PXP"}, metadata={"domain": "example.org"}
    )

    result, executor, _ = await _fetch(
        store,
        {
            "url": "https://www.reddit.com/",
            "credential_ref": "$credential:site",
            "totp_ref": "$credential:otp.otp",
        },
    )

    assert result.metadata["code"] == "credential_origin_mismatch"
    assert executor.calls == []
    assert ("owner@example.com", "$credential:otp.otp") not in store.resolved


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["credential_ref", "totp_ref"])
async def test_padded_refs_are_refused_so_guardrails_always_see_a_placeholder(key: str) -> None:
    store = _login_store({"domain": "reddit.com"})
    store.put("otp", "totp_seed", {"secret": "JBSWY3DPEHPK3PXP"})
    arguments = {
        "url": "https://www.reddit.com/",
        "credential_ref": "$credential:site",
        "totp_ref": "$credential:otp.otp",
    }
    arguments[key] = f" {arguments[key]}"

    result, executor, _ = await _fetch(store, arguments)

    assert result.metadata["code"] == "credential_ref_invalid"
    assert executor.calls == []
    assert store.resolved == []


@pytest.mark.asyncio
async def test_a_bound_one_time_code_carries_its_own_binding_to_the_executor() -> None:
    store = _login_store({"domain": "reddit.com"})
    store.put(
        "otp",
        "totp_seed",
        {"secret": "JBSWY3DPEHPK3PXP"},
        metadata={"origin": "https://old.reddit.com"},
    )

    _, executor, _ = await _fetch(
        store,
        {
            "url": "https://old.reddit.com/",
            "credential_ref": "$credential:site",
            "totp_ref": "$credential:otp.otp",
        },
    )

    login = executor.calls[0].arguments["login"]
    assert login["binding"] == {"domain": "reddit.com"}
    assert login["totp_binding"] == {"origin": "https://old.reddit.com"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://www.example.com/", True),
        ("https://a.www.example.com/", True),
        ("https://example.com/", False),
        ("https://other.example.com/", False),
    ],
)
async def test_www_is_dropped_once_from_a_domain(url: str, allowed: bool) -> None:
    store = _login_store({"domain": "www.www.example.com"})

    result, executor, _ = await _fetch(store, {"url": url, "credential_ref": "$credential:site"})

    if allowed:
        binding = executor.calls[0].arguments["login"]["binding"]
        assert binding == {"domain": "www.example.com"}
        assert binding_allows(binding, url)
    else:
        assert result.metadata["code"] == "credential_origin_mismatch"
        assert executor.calls == []
    assert not binding_allows({"domain": "www.example.com"}, "https://example.com/")


def test_exact_origin_does_not_admit_a_trailing_dot_host_or_another_port() -> None:
    assert same_origin("https://example.com", "https://example.com:443/x")
    assert not same_origin("https://example.com", "https://example.com./x")
    assert not same_origin("https://example.com", "https://example.com:0/x")
    assert not same_origin("https://example.com", "http://example.com/x")


def test_web_fetch_with_a_credential_ref_needs_a_credential_owner() -> None:
    registry = _registry()

    assert call_resolves_credentials(
        "web_fetch", {"url": "https://x.example/", "credential_ref": "$credential:a"}, registry
    )
    assert call_resolves_credentials(
        "web_fetch", {"url": "https://x.example/", "totp_ref": "$credential:a.otp"}, registry
    )
    assert not call_resolves_credentials("web_fetch", {"url": "https://x.example/"}, registry)
