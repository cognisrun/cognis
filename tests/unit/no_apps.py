"""A package service stand-in for Library route tests: no document is an app's entry."""

from __future__ import annotations


class NoApps:
    """Answers the one question the Library routes ask the package service."""

    async def entry_configuration_id(self, user: str, lineage_id: str) -> str | None:
        return None
