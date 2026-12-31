"""Refusals of sharing between instances, for every transport."""

from __future__ import annotations


class FederationSharingError(Exception):
    """The operation was refused. ``status``, ``code`` and the message are safe to show."""

    def __init__(self, status: int, code: str, message: str) -> None:
        """``status`` is the HTTP status that a REST route answers with."""
        super().__init__(message)
        self.status = status
        self.code = code


class HomeLoginError(FederationSharingError):
    """A step of a sign-in with the home instance was refused, for a reason the person may know."""
