from __future__ import annotations

from cognis.providers.base import SecretsProvider

__all__ = ["SecretsProvider", "SystemSecretNotAvailable"]


class SystemSecretNotAvailable(KeyError):
    """A configuration names a secret that exists only as a system secret, which it may not use.

    System secrets belong to the instance. A user's configuration sends a value where the user
    chooses, so it reads only the user's own secrets. Holds the name, never a value.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.message = (
            f"The secret {name} exists only as a system secret, which only shared configuration "
            f"can use. Store your own secret named {name}."
        )
        super().__init__(self.message)

    def __str__(self) -> str:
        return self.message
