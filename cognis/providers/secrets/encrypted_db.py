"""AES-256-GCM encrypted secrets provider."""

from __future__ import annotations

import base64
import os
import uuid
from typing import Any, cast

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from cognis.logging import get_logger
from cognis.models.agent import AgentDefinition
from cognis.models.config import ProviderHealth
from cognis.ownership import SYSTEM_USER_EMAIL, is_shared_owner_email
from cognis.providers.secrets.protocol import SystemSecretNotAvailable
from cognis.store.models import Secret

logger = get_logger(__name__)


class EncryptedDBSecretsProvider:
    """Secrets stored encrypted in Cognis DB."""

    def __init__(self, session_factory: async_sessionmaker[Any], key_path: str) -> None:
        self.session_factory = session_factory
        with open(key_path, "rb") as key_file:
            self.key = base64.urlsafe_b64decode(key_file.read())

    def _encrypt(self, plaintext: str) -> bytes:
        nonce = os.urandom(12)
        cipher = AESGCM(self.key)
        return nonce + cipher.encrypt(nonce, plaintext.encode(), None)

    def _decrypt(self, data: bytes) -> str:
        nonce, ciphertext = data[:12], data[12:]
        cipher = AESGCM(self.key)
        return cipher.decrypt(nonce, ciphertext, None).decode()

    async def get_secret(
        self,
        name: str,
        user_id: str,
        agent_id: str | None = None,
        *,
        include_system: bool = False,
    ) -> str:
        """Return the nearest secret of ``user_id``.

        System secrets belong to the instance. They are read for the instance itself (``user_id``
        is the system user) and, with ``include_system``, for configuration the instance owns.
        Configuration of a user that names one gets ``SystemSecretNotAvailable``.
        """
        reads_system = include_system or is_shared_owner_email(user_id)
        async with self.session_factory() as session:
            scopes: list[tuple[str, str, str | None]] = [
                (user_id, "agent", agent_id),
                (user_id, "user", None),
                *([(SYSTEM_USER_EMAIL, "system", None)] if reads_system else []),
                (user_id, "global", None),
            ]
            for scope_user_id, scope, scope_agent_id in scopes:
                stmt = select(Secret).where(
                    Secret.user_email == scope_user_id, Secret.name == name, Secret.scope == scope
                )
                if scope_agent_id is not None:
                    stmt = stmt.where(Secret.agent_id == scope_agent_id)
                else:
                    stmt = stmt.where(Secret.agent_id.is_(None))
                result = await session.execute(stmt)
                secret = result.scalar_one_or_none()
                if secret is not None:
                    # Never fall back to another scope: the caller would get a different value.
                    if secret.revoked:
                        raise KeyError(f"Secret is revoked: {name}")
                    return self._decrypt(secret.encrypted_value)
            if not reads_system and await self._system_secret_exists(session, name):
                raise SystemSecretNotAvailable(name)
        raise KeyError(f"Secret not found: {name}")

    @staticmethod
    async def _system_secret_exists(session: Any, name: str) -> bool:
        """Whether a usable system secret has ``name``; reads no value."""
        found = await session.execute(
            select(Secret.secret_id).where(
                Secret.user_email == SYSTEM_USER_EMAIL,
                Secret.name == name,
                Secret.scope == "system",
                Secret.agent_id.is_(None),
                # A revoked secret keeps its record without a value.
                func.length(Secret.encrypted_value) > 0,
            )
        )
        return found.first() is not None

    async def set_secret(
        self,
        name: str,
        value: str,
        user_id: str,
        scope: str = "user",
        agent_id: str | None = None,
        description: str | None = None,
    ) -> None:
        async with self.session_factory() as session, session.begin():
            await self.store_secret_in(
                session,
                name=name,
                value=value,
                user_id=user_id,
                scope=scope,
                agent_id=agent_id,
                description=description,
            )

    async def store_secret_in(
        self,
        session: Any,
        *,
        name: str,
        value: str,
        user_id: str,
        scope: str,
        agent_id: str | None,
        description: str | None,
    ) -> None:
        """``set_secret`` in the caller's transaction; the caller owns commit and rollback."""

        # Two first writes of one name must not both insert: the unique constraint does not see
        # them, because their agent_id is NULL, and there is no row to lock yet.
        if session.get_bind().dialect.name == "postgresql":
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": f"secret:{user_id}:{name}"},
            )
        else:
            # On SQLite any write statement takes the database write lock.
            await session.execute(
                update(Secret).where(Secret.name == name).values(updated_at=Secret.updated_at)
            )
        stmt = select(Secret).where(
            Secret.user_email == user_id, Secret.name == name, Secret.scope == scope
        )
        if agent_id is not None:
            stmt = stmt.where(Secret.agent_id == agent_id)
        else:
            stmt = stmt.where(Secret.agent_id.is_(None))
        existing = (await session.execute(stmt)).scalar_one_or_none()
        encrypted = self._encrypt(value)
        if existing is not None:
            existing.encrypted_value = encrypted
            existing.description = description
        else:
            session.add(
                Secret(
                    secret_id=f"secret_{uuid.uuid4().hex[:12]}",
                    user_email=user_id,
                    name=name,
                    scope=scope,
                    agent_id=agent_id,
                    encrypted_value=encrypted,
                    description=description,
                )
            )
        await session.flush()

    async def delete_secret(
        self, name: str, user_id: str, scope: str = "user", agent_id: str | None = None
    ) -> bool:
        async with self.session_factory() as session:
            stmt = delete(Secret).where(
                Secret.user_email == user_id, Secret.name == name, Secret.scope == scope
            )
            if agent_id is not None:
                stmt = stmt.where(Secret.agent_id == agent_id)
            else:
                stmt = stmt.where(Secret.agent_id.is_(None))
            result = await session.execute(stmt)
            await session.commit()
            return cast(int, result.rowcount or 0) > 0

    async def list_secrets(self, user_id: str) -> list[dict[str, Any]]:
        async with self.session_factory() as session:
            result = await session.execute(select(Secret).where(Secret.user_email == user_id))
            return [
                {
                    "name": item.name,
                    "scope": item.scope,
                    "agent_id": item.agent_id,
                    "description": item.description,
                    "revoked": item.revoked,
                }
                for item in result.scalars().all()
            ]

    async def resolve_for_execution(self, agent: AgentDefinition, user_id: str) -> dict[str, str]:
        """The values of ``allowed_secrets``, read from ``user_id``'s stores.

        Only an agent the instance owns may name system secrets. A shipped system agent has no
        ``allowed_secrets`` of its own: a list on it is a user's override, so it is the user's.
        """
        resolved: dict[str, str] = {}
        if agent.permissions is None:
            return resolved
        instance_owned = is_shared_owner_email(agent.owner_email) and not agent.is_system
        for name in agent.permissions.allowed_secrets:
            resolved[name] = await self.get_secret(
                name, user_id, agent.agent_id, include_system=instance_owned
            )
        return resolved

    async def health(self) -> ProviderHealth:
        return ProviderHealth(name="secrets", status="healthy")
