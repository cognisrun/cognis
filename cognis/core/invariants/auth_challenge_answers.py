"""The answer to a sign-in challenge is deleted once it expired.

An answer is a one-time code that lives for minutes. No agent and no person manages it, so only
this pass removes it, together with every grant that names it. Runs at startup and every
``INTERVAL_SECONDS`` under the shared maintenance lease; two passes at once delete the same rows.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from cognis.logging import get_logger
from cognis.models.credential import AUTH_CHALLENGE_CREDENTIAL_PREFIX, is_auth_challenge_answer
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.store.models import CredentialRow

logger = get_logger(__name__)

INTERVAL_SECONDS = 300.0
RESOURCE_KEY = "expired-auth-challenge-answers"


class ExpiredAuthChallengeAnswers:
    """Deletes expired answers; owned by the controller's periodic maintenance loop."""

    def __init__(self, session_factory: Any, credentials: EncryptedDBCredentialsProvider) -> None:
        self._session_factory = session_factory
        self._credentials = credentials

    async def reconcile(self) -> int:
        """One pass; returns how many answers it deleted."""

        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(
                        CredentialRow.user_email,
                        CredentialRow.credential_id,
                        CredentialRow.metadata_json,
                    ).where(
                        CredentialRow.credential_id.startswith(
                            AUTH_CHALLENGE_CREDENTIAL_PREFIX, autoescape=True
                        ),
                        CredentialRow.expires_at < datetime.now(UTC),
                    )
                )
            ).all()
        deleted = 0
        for user_email, credential_id, metadata in rows:
            if is_auth_challenge_answer(credential_id, metadata):
                deleted += await self._credentials.delete_credential(credential_id, user_email)
        if deleted:
            logger.info(
                "auth challenge: expired answers deleted", extra={"extra_data": {"count": deleted}}
            )
        return deleted
