"""Who asks to read something of a project: a person here, or a member on another instance.

The rules are in :mod:`cognis.core.project_access` and in the project queries, and are the same
for both. This module has no imports from them, so that queries can use it too.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RemoteMember:
    """A person on another instance, with the role that their grant gives in one project.

    Only the check of the grant makes one (``cognis.core.federation.projects``), for one
    request. It holds what was true at that moment, so nobody may keep it.
    """

    # ``federated:<principal_id>``. Never an email address, so it is the author of nothing
    # that belongs to an account here.
    identity: str
    # The role holds here and nowhere else.
    project_id: str
    role: str

    @property
    def principal_id(self) -> str:
        """The person, as the federation knows them."""
        return self.identity.partition(":")[2]


# An account is named by its email address.
type ProjectReader = str | RemoteMember


def account_of(reader: ProjectReader | None) -> str | None:
    """Return the email address of a reader with an account here, and None for others."""
    return reader if isinstance(reader, str) else None
