"""On which pages the stored values of one browser call may be entered.

The controller knows the sites of a credential but not the page the browser shows, so it sends
the sites along with the values and the executor checks the page while it writes
(``cognis.login_binding``). A value that belongs to a site therefore only goes to a tool and an
executor that make this check.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from cognis.login_binding import (
    CREDENTIAL_SITES_KEY,
    CredentialSites,
    LoginBinding,
    UnreadableSiteError,
    describe_sites,
    login_bindings,
)
from cognis.models.credential import CredentialAccessError

# The tools that enter a stored value into a page, each through the executor's site check.
_ENTERING_TOOLS = ("browser_fill", "browser_type", "browser_press", "browser_eval")
_SITE_FORMS = (
    "State it as domain 'example.com' (HTTPS, with its subdomains) or as origin "
    "'https://example.com' (exactly this address; use it for http, a port or a local name)."
)


def unreadable_site_error(credential_id: str) -> CredentialAccessError:
    """The refusal of a credential whose sites raised ``UnreadableSiteError``."""

    return CredentialAccessError(
        "credential_site_unreadable",
        f"Credential '{credential_id}' names a site Cognis cannot read, so the value was "
        f"not used. {_SITE_FORMS}",
        credential_id=credential_id,
    )


@dataclass
class CallCredentialSites:
    """Collects the sites of every stored value one call resolves from a ``value_ref``."""

    tool_name: str
    # Whether the executor of this call checks the page.
    enforced: bool
    entries: list[CredentialSites] = field(default_factory=list)

    def admit(self, credential_id: str, bindings: list[LoginBinding]) -> None:
        """Record a credential before its value is read, or refuse it for this call.

        One without ``bindings`` names no site. It is recorded too: nothing can be checked for
        it, and the executor says so in the result.
        """

        if bindings and self.tool_name not in _ENTERING_TOOLS:
            raise CredentialAccessError(
                "credential_site_unchecked",
                f"Credential '{credential_id}' belongs to {describe_sites(bindings)} and "
                f"{self.tool_name} cannot check where it goes, so the value was not used. Enter "
                f"it with {', '.join(_ENTERING_TOOLS)}.",
                credential_id=credential_id,
            )
        self.admit_login(credential_id, bindings)

    def admit_login(self, credential_id: str, bindings: list[LoginBinding]) -> None:
        """``admit`` for ``web_fetch``, which enters a login itself and by the same check."""

        if bindings and not self.enforced:
            raise CredentialAccessError(
                "credential_site_check_unavailable",
                f"Credential '{credential_id}' belongs to {describe_sites(bindings)}, but this "
                "executor is too old to check the page it types into, so the value was not "
                "sent. Update and restart the executor, or use another one.",
                credential_id=credential_id,
            )
        entry = CredentialSites(credential_id=credential_id, bindings=bindings)
        if entry not in self.entries:
            self.entries.append(entry)

    def admit_answer(self, name: str, payload: Mapping[str, Any]) -> None:
        """``admit`` the answer to the auth challenge ``payload``, for the site it names."""

        try:
            bindings = login_bindings(_challenge_metadata(payload))
        except UnreadableSiteError:
            raise unreadable_site_error(name) from None
        self.admit(name, bindings)

    def dispatch_metadata(self) -> dict[str, Any]:
        """Runtime metadata for the executor; always set, so a caller can never supply it."""

        return {CREDENTIAL_SITES_KEY: self.entries}


def _challenge_metadata(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """What the request of an auth challenge stated; it names the sites of its answer."""

    metadata = payload.get("metadata")
    return metadata if isinstance(metadata, Mapping) else {}


def _has_answer(payload: Mapping[str, Any]) -> bool:
    """Whether the person answers with a value (a push approval has none)."""

    return bool(payload.get("required_fields")) or payload.get("kind") == "otp_code"


def challenge_argument_errors(arguments: Mapping[str, Any]) -> list[str]:
    """Refuse a challenge whose answer could be entered nowhere, before anybody is asked."""

    if _has_answer(arguments):
        try:
            login_bindings(_challenge_metadata(arguments))
        except UnreadableSiteError:
            return [f"metadata names a site Cognis cannot read. {_SITE_FORMS}"]
    return []


def challenge_message(message: str, payload: Mapping[str, Any]) -> str:
    """``message`` plus the site the answer is limited to.

    An agent writes the message, so only this line tells the person where the answer can go.
    A challenge without an answer to enter (a push approval) stays as it is.
    """

    try:
        bindings = login_bindings(_challenge_metadata(payload))
    except UnreadableSiteError:
        return message  # No page can get this answer; a shell command still can.
    if not bindings or not _has_answer(payload):
        return message
    return (
        f"{message}\n\nIn the browser, Cognis enters this answer only on "
        f"{describe_sites(bindings)}."
    )
