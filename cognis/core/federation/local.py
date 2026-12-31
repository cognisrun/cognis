"""This instance's own federation identity, or the reason it has none."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from cognis.config import CognisConfig
from cognis.core.federation.destinations import usable_federation_origin
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.keys import FederationKeySet, InvalidKeySetError, load_key_set
from cognis.logging import get_logger

logger = get_logger(__name__)


class FederationUnavailableReason(StrEnum):
    """Why federation is not active: first the settings, then the deployment."""

    DISABLED = "federation_disabled"
    NO_PUBLIC_HTTPS_ORIGIN = "no_public_https_origin"
    KEY_MISSING = "federation_key_missing"
    KEY_INVALID = "federation_key_invalid"
    CA_INVALID = "federation_ca_invalid"


class FederationUnavailableError(Exception):
    """Federation cannot be active with the current deployment configuration."""

    def __init__(self, reason: FederationUnavailableReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(slots=True)
class LocalInstance:
    """What this instance needs to sign requests and publish discovery."""

    origin: InstanceOrigin
    # As it was read last. Whoever signs or publishes calls ``refresh`` first.
    key_set: FederationKeySet
    # None for a key set that never changes.
    keys_path: Path | None = None
    _problem: str | None = field(default=None, init=False)

    async def refresh(self) -> FederationKeySet:
        """Read the key set again and return it.

        Another controller may have rotated a key, or the operator replaced the file. A
        controller that went on with what it knew would publish a document without the key
        that others sign with. Reading for every use leaves no time in which that happens.

        A file that is missing or broken by now changes nothing until the next start: this
        controller goes on with the last key set.
        """
        if self.keys_path is None:
            return self.key_set
        problem = None
        try:
            loaded = await asyncio.to_thread(load_key_set, self.keys_path)
        except InvalidKeySetError as exc:
            loaded, problem = None, str(exc)
        if loaded is not None:
            self.key_set = loaded
        elif problem is None:
            problem = "the file is missing"
        if problem is not None and problem != self._problem:
            logger.error(
                "The federation key set cannot be read again; the last one stays in use",
                extra={"extra_data": {"path": str(self.keys_path), "problem": problem}},
            )
        self._problem = problem
        return self.key_set


def load_local_instance(config: CognisConfig) -> LocalInstance:
    """Load the instance identity at startup, or raise :class:`FederationUnavailableError`.

    A broken key set does not stop the controller: federation is optional, and
    one bad secret must not take chats and tasks down with it. It has its own
    reason, so nobody mistakes it for a deployment that never had a key, and it is
    never replaced, because a new key would change the identity other instances see.
    """
    origin = usable_federation_origin(
        config.public_base_url, config.federation_private_destinations
    )
    if origin is None:
        raise FederationUnavailableError(FederationUnavailableReason.NO_PUBLIC_HTTPS_ORIGIN)
    try:
        key_set = load_key_set(config.federation_keys_path)
    except InvalidKeySetError as exc:
        logger.error(
            "The federation key set cannot be used; federation stays unavailable",
            extra={
                "extra_data": {"path": str(config.federation_keys_path), "problem": str(exc)},
            },
        )
        raise FederationUnavailableError(FederationUnavailableReason.KEY_INVALID) from exc
    if key_set is None:
        raise FederationUnavailableError(FederationUnavailableReason.KEY_MISSING)
    return LocalInstance(origin=origin, key_set=key_set, keys_path=config.federation_keys_path)
