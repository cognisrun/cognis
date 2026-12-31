"""``trash_vault_item``: the one operation of an agent that removes an item from a vault."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from cognis.providers.credentials import vaultwarden
from cognis.store.models import AuditLog
from tests.unit.store_connections import add_store_connection
from tests.unit.test_credential_management import (  # noqa: F401
    BOTH,
    _grant,
    _server,
    _Tools,
    tools,
)
from tests.unit.test_linked_credentials import (  # noqa: F401
    OWNER,
    SECRET,
    _link,
    backend,
    env,
)
from tests.unit.test_vault_write_requests import _configure
from tests.unit.vaultwarden_fake import BASE_URL

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _quick_write_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vaultwarden, "_WRITE_CHECK_DELAYS", (0.0, 0.0))


async def _trash(tools: _Tools, tool: str = "change", **arguments: Any) -> dict[str, Any]:  # noqa: F811
    if tool == "manage":
        return await tools.manage("credentials_trash_vault_item", credential_id="mail", **arguments)
    return await tools.change("trash_vault_item", "mail", credential_id="mail", **arguments)


async def _value(tools: _Tools) -> str:  # noqa: F811
    resolved = await tools.vault.provider.resolve_owner_value("mail", "password", user_email=OWNER)
    return str(resolved.value)


async def _audited(tools: _Tools) -> list[Any]:  # noqa: F811
    async with tools.vault.session_factory() as session:
        rows = await session.scalars(
            select(AuditLog.details).where(AuditLog.event_type == "credential_management")
        )
        return [(row["operation"], row["credential_id"], row["outcome"]) for row in rows]


@BOTH
@pytest.mark.parametrize("tool", ["change", "manage"])
async def test_an_item_goes_to_the_trash_and_a_restored_one_works_again(
    tools: _Tools,  # noqa: F811
    tool: str,
) -> None:
    vault = tools.vault
    await _configure(vault, read_only=False)
    await _link(vault)
    # The owner connected the same vault twice; the item is one.
    await add_store_connection(vault.provider, vault.session_factory, OWNER, "second")
    await _link(
        vault, "mail-again", external_ref={"connection_id": "second", "item_id": vault.item_id}
    )
    # A use of the other credential of the same item stops working as well.
    await _server(vault, "env", env={"API_KEY": "$credential:mail-again.password"})
    # A restored copy of the vault on another server repeats the item ID; that item stays.
    await add_store_connection(
        vault.provider,
        vault.session_factory,
        OWNER,
        "copy",
        base_url="https://copy.example.org",
    )
    await _link(vault, "copied", external_ref={"connection_id": "copy", "item_id": vault.item_id})
    await _server(vault, "copied", env={"API_KEY": "$credential:copied.password"})

    refused = await _trash(tools, tool)
    assert refused["code"] == "stored_value_in_use"
    assert [use["id"] for use in refused["used_by"]] == ["env"]
    assert vault.server.writes == []

    done = await _trash(tools, tool, confirmation=refused["confirmation"])

    assert done["vault_item"] == "in_trash"
    assert done["linked_credentials_kept"] == ["mail", "mail-again"]
    assert vault.server.writes == [("PUT", f"{vault.item_id}/delete")]
    assert tools.changed == [OWNER]
    assert await _audited(tools) == [("trash_vault_item", "mail", "trashed")]
    with pytest.raises(Exception, match="item is missing"):
        await _value(tools)
    # A second call has nothing left to do and says so.
    assert (await _trash(tools, tool))["code"] == "credential_source_item_missing"

    vault.server.change(vault.item_id, deletedDate=None)
    vault.clock[0] += 31
    assert await _value(tools) == SECRET
    # The old confirmation does not cover the restored item.
    repeated = await _trash(tools, tool, confirmation=refused["confirmation"])
    assert repeated["code"] == "stored_value_changed"
    assert len(vault.server.writes) == 1


async def test_deleting_the_credential_never_touches_the_item(tools: _Tools) -> None:  # noqa: F811
    await _configure(tools.vault, read_only=False)
    await _link(tools.vault)

    deleted = await tools.change(
        "delete",
        "mail",
        credential_id="mail",
        confirmation=await tools.confirmation("mail"),
    )

    assert deleted["status"] == "deleted"
    assert tools.vault.server.writes == []
    assert tools.vault.server.cipher(tools.vault.item_id)["deletedDate"] is None


async def test_the_confirmation_of_get_does_not_cover_the_item(tools: _Tools) -> None:  # noqa: F811
    """Reading a credential to delete its link must never be enough to remove the item."""

    await _configure(tools.vault, read_only=False)
    await _link(tools.vault)

    refused = await _trash(tools, confirmation=await tools.confirmation("mail"))

    assert refused["code"] == "stored_value_changed"
    assert tools.vault.server.writes == []


@BOTH
async def test_an_item_or_its_uses_changed_since_are_not_covered(tools: _Tools) -> None:  # noqa: F811
    vault = tools.vault
    await _configure(vault, read_only=False)
    await _link(vault)
    first = await _trash(tools)
    vault.server.change(vault.item_id, notes=None)
    vault.clock[0] += 31

    second = await _trash(tools, confirmation=first["confirmation"])
    assert second["code"] == "stored_value_changed"
    # The same item ID and revision, in a copy of the vault on another server.
    await _configure(vault, base_url="https://copy.example.org", revision=2)
    copied = await _trash(tools, confirmation=second["confirmation"])
    assert copied["code"] == "stored_value_changed"
    await _configure(vault, base_url=BASE_URL, revision=3)
    await _grant(vault, "helper", "mail")
    third = await _trash(tools, confirmation=second["confirmation"])
    assert [use["id"] for use in third["used_by"]] == ["helper"]

    # Another client is faster between the check and the write.
    seen = vault.source.trash_item

    async def after_a_change(ref: Any, **kwargs: Any) -> None:
        vault.server.change(vault.item_id, notes=None)
        await seen(ref, **kwargs)

    vault.source.trash_item = after_a_change
    late = await _trash(tools, confirmation=third["confirmation"])
    assert late["code"] == "vault_item_changed"
    assert vault.server.writes == []
    assert await _audited(tools) == [("trash_vault_item", "mail", "vault_item_changed")]


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("read_only", "vault_read_only"),
        ("no_right", "vault_write_refused"),
        ("built_in", "credential_not_linked"),
        ("offline", "vault_write_uncertain"),
        ("not_granted", "credential_not_allowed"),
    ],
)
async def test_what_is_refused_or_unknown_is_said_as_such(
    tools: _Tools,  # noqa: F811
    case: str,
    code: str,
) -> None:
    vault = tools.vault
    if case == "built_in":
        await tools.builtin("mail")
    else:
        await _link(vault)
    if case != "read_only":
        await _configure(vault, read_only=False)
    if case == "no_right":
        vault.server.cipher(vault.item_id).update(permissions={"delete": False}, edit=False)
        vault.server.revision += 1
    if case == "offline":
        vault.server.write_queue = ["offline"]

    if case == "not_granted":
        answer = await tools.change("trash_vault_item", "other", credential_id="mail")
    else:
        answer = await _trash(tools)
        if answer["code"] == "confirmation_required":
            answer = await _trash(tools, confirmation=answer["confirmation"])

    assert answer["code"] == code
    if case == "offline":
        assert await _audited(tools) == [("trash_vault_item", "mail", "vault_write_uncertain")]
    else:
        assert vault.server.writes == []
        assert vault.server.cipher(vault.item_id)["deletedDate"] is None
