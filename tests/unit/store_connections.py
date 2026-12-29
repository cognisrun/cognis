"""Test helper: give a user a vault connection row with its account credential."""

from __future__ import annotations

from typing import Any

from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.store.models import CredentialStoreConnectionRow
from tests.unit.vaultwarden_fake import ACCOUNT_PAYLOAD, BASE_URL


async def add_store_connection(
    provider: EncryptedDBCredentialsProvider,
    session_factory: Any,
    owner: str,
    connection_id: str,
    *,
    enabled: bool = True,
    base_url: str = BASE_URL,
) -> None:
    """Give ``owner`` a vault connection row (with its account credential) to link against.

    The account signs in to the fake server of ``tests.unit.vaultwarden_fake``.
    """

    await provider.upsert_credential(
        credential_id=f"account-{connection_id}",
        user_email=owner,
        kind="bitwarden_account",
        label="Vault account",
        payload=dict(ACCOUNT_PAYLOAD),
        user_managed=True,
    )
    async with session_factory() as session:
        session.add(
            CredentialStoreConnectionRow(
                connection_id=connection_id,
                user_email=owner,
                name=connection_id,
                provider="bitwarden",
                server="custom",
                base_url=base_url,
                credential_id=f"account-{connection_id}",
                enabled=enabled,
            )
        )
        await session.commit()
