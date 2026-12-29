"""Draft text shown by a workflow gate and the version a person approves.

A gate with ``draft`` renders its text once when it pauses and stores it on the
pause (``pending_pause_payload["draft"]``) and its notification. A response may
replace the text only through an option with ``edit: true``; the resolution then
carries ``draft_text`` together with the SHA-256 of the draft it replaced. The
workflow owner records the approved text as the gate's step outputs in the same
transaction that consumes the gate, so later steps read exactly that version.
"""

from __future__ import annotations

import hashlib
from typing import Any, Literal

from pydantic import BaseModel

from cognis.models.workflow import GateConfig, StepOutput


class GateDraftError(ValueError):
    """A gate response carries draft text the gate does not accept."""


class GateDraftConflict(GateDraftError):
    """A gate response was made for a different draft than the one now waiting."""


def draft_sha256(text: str) -> str:
    """Return the hex SHA-256 of a draft text's UTF-8 bytes."""

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def gate_draft_payload(gate: GateConfig, rendered_text: str) -> dict[str, Any]:
    """Return the pause payload for one rendered draft."""

    assert gate.draft is not None
    if len(rendered_text) > gate.draft.max_length:
        raise GateDraftError(
            f"Gate draft has {len(rendered_text)} characters; max_length is "
            f"{gate.draft.max_length}."
        )
    return {
        "text": rendered_text,
        "format": gate.draft.format,
        "max_length": gate.draft.max_length,
        "editable": any(option.edit for option in gate.options),
        "sha256": draft_sha256(rendered_text),
    }


def stored_gate_draft(pause_payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a pause's stored draft, or ``None`` when the gate shows none."""

    draft = (pause_payload or {}).get("draft")
    if not isinstance(draft, dict) or not isinstance(draft.get("text"), str):
        return None
    return draft


class GateDraftView(BaseModel):
    """Draft text a gate asks the owner to approve; ``editable`` allows an edited version."""

    text: str
    format: Literal["markdown", "plain"] = "markdown"
    editable: bool = False
    #: SHA-256 of ``text``; a response sends it back as ``draft_sha256`` so it
    #: cannot approve or edit a draft the person did not see.
    sha256: str


def gate_draft_view(pause_payload: dict[str, Any] | None) -> GateDraftView | None:
    """Return what a person sees of a pause's draft."""

    draft = stored_gate_draft(pause_payload)
    if draft is None:
        return None
    return GateDraftView(
        text=draft["text"],
        format="plain" if draft.get("format") == "plain" else "markdown",
        editable=draft.get("editable") is True,
        sha256=str(draft.get("sha256") or ""),
    )


def draft_resolution_data(
    pause_payload: dict[str, Any] | None,
    options: list[Any],
    action: str,
    draft_text: str | None,
    draft_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate a response's draft fields and return its resolution fields.

    ``draft_sha256`` names the draft the person saw; any other draft waiting
    now is a conflict, so a stale view never approves or edits a newer draft.
    """

    draft = stored_gate_draft(pause_payload)
    if draft_sha256 is not None and (draft is None or draft.get("sha256") != draft_sha256):
        raise GateDraftConflict("The draft changed; read it again.")
    if draft_text is None:
        return {}
    if draft is None:
        raise GateDraftError("This gate has no draft to edit.")
    if draft_sha256 is None:
        raise GateDraftError("An edited draft needs draft_sha256 of the draft it replaces.")
    editable = any(
        isinstance(option, dict) and option.get("action") == action and option.get("edit") is True
        for option in options
    )
    if not editable:
        raise GateDraftError(f"The gate option {action} does not accept an edited draft.")
    max_length = draft.get("max_length")
    if isinstance(max_length, int) and len(draft_text) > max_length:
        raise GateDraftError(f"The draft is longer than {max_length} characters.")
    return {"draft_text": draft_text, "draft_sha256": draft["sha256"]}


def approved_draft_output(
    draft: dict[str, Any], resolution_data: dict[str, Any] | None
) -> dict[str, Any]:
    """Return the gate's step output for an approved draft.

    The edited text applies only to the draft it was written against; any other
    digest means the response belongs to a different draft and is refused.
    """

    original = str(draft["text"])
    text = original
    edited = (resolution_data or {}).get("draft_text")
    if isinstance(edited, str):
        if (resolution_data or {}).get("draft_sha256") != draft.get("sha256"):
            raise GateDraftError("The edited draft was written for a different draft.")
        text = edited
    changed = text != original
    return StepOutput(
        summary="Edited draft approved." if changed else "Draft approved.",
        outputs={"draft_text": text, "draft_edited": changed},
        metadata={"step_type": "gate"},
    ).model_dump(mode="json")
