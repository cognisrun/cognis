"""Mask credential values resolved for a tool call out of that call's result.

The controller resolves ``$credential:`` and ``$auth_challenge:`` refs into the
arguments it dispatches. The values must not come back to the model, Intaris or
a client as plain text. Like :mod:`cognis.guardrails_redaction`, this is a leak
reducer for the known forms of a value, not a security boundary.

Structures are masked by walking them, never by replacing text inside their
serialized form, so masking cannot break the structure a consumer parses.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from cognis.guardrails_redaction import SECRET_VALUE_PLACEHOLDER, redact_secret_values
from cognis.models.tool import ToolResult

# ``ToolCall.runtime_metadata`` key under which the controller sends the values
# resolved for one call to the executor that runs it. It is dispatch-only: it is
# never stored in the Cognis DB, Intaris events, dispatch descriptors or
# receipts' identity.
SECRET_VALUES_KEY = "secret_values"
# Companion key: the structured (dict or list) values resolved for the call, so a
# result that returns one whole is recognized even when every leaf is short.
SECRET_STRUCTURES_KEY = "secret_structures"

# Marker on a reported result or receipt payload: the executor masked the call's
# secrets at the source, before the content left the process.
MASKED_AT_SOURCE_KEY = "credential_masked"

# A value shorter than this is not masked: replacing it would rewrite ordinary
# text ("1", "ok") and make output unreadable without protecting anything.
MIN_SECRET_CHARS = 4

# A string leaf of a structured value shorter than this is too generic ("user",
# "true") to mask on its own; the structure's whole string form is always masked.
MIN_STRUCTURE_LEAF_CHARS = 8

# Top-level result metadata that carries protocol or status, not content. A
# secret that happens to equal one of their values (for example "completed")
# must not change how the result is interpreted.
PROTOCOL_METADATA_KEYS = frozenset(
    {
        "code",
        "error_code",
        "status",
        "outcome_certainty",
        "execution_state",
        "delivery_state",
        "exit_code",
        "ok",
        "retryable",
        "uncertain",
        "execution_interrupted",
        "recovered_after_reconnect",
        "same_executor_only",
        "executor_id",
        "executor_instance_id",
        "owner_id",
        "epoch",
        "transport",
        "evaluation",
        "shell_id",
        "cursor",
        "wrapped",
        "content_trust",
        "truncated",
        "producer_truncated",
        "original_size",
        "result_withheld",
    }
)


def maskable_secrets(secrets: Iterable[str]) -> list[str]:
    """The values worth masking: strings of at least :data:`MIN_SECRET_CHARS`."""
    return sorted(
        {item for item in secrets if isinstance(item, str) and len(item) >= MIN_SECRET_CHARS}
    )


def sensitive_value_strings(value: Any) -> set[str]:
    """Return the strings to mask for a value resolved from a sensitive ref.

    A string is masked whole. A structure reaches the executor stringified, so
    its whole ``str`` and JSON forms are masked, and so is every string leaf of
    :data:`MIN_STRUCTURE_LEAF_CHARS` or more characters.
    """
    if isinstance(value, str):
        strings = {value}
    elif isinstance(value, dict | list | tuple):
        strings = {str(value), json.dumps(value, ensure_ascii=False, default=str)}
        strings |= {leaf for leaf in _string_leaves(value) if len(leaf) >= MIN_STRUCTURE_LEAF_CHARS}
    elif isinstance(value, int | float) and not isinstance(value, bool):
        strings = {str(value)}
    else:
        strings = set()
    return set(maskable_secrets(strings))


def _normalized_structure(value: Any) -> Any | None:
    """A resolved structure as the JSON value a result would carry, or ``None``."""
    if not isinstance(value, dict | list | tuple):
        return None
    try:
        normalized = json.loads(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError):
        return None
    # An empty or one-character structure would match unrelated results.
    return normalized if len(json.dumps(normalized)) >= MIN_SECRET_CHARS else None


class ResolvedSecrets:
    """The values resolved for one call: scalar strings and whole structures.

    Held in memory for the call; it reaches the executor only as dispatch-only
    runtime metadata and is never persisted.
    """

    def __init__(self, strings: Iterable[str] = (), structures: Iterable[Any] = ()) -> None:
        self.strings: set[str] = set(maskable_secrets(strings))
        self.structures: list[Any] = []
        for structure in structures:
            self.add_structure(structure)

    def add(self, value: Any) -> None:
        """Record a value resolved from a sensitive ref."""
        self.strings |= sensitive_value_strings(value)
        self.add_structure(value)

    def add_structure(self, value: Any) -> None:
        normalized = _normalized_structure(value)
        if normalized is not None and normalized not in self.structures:
            self.structures.append(normalized)

    def __bool__(self) -> bool:
        return bool(self.strings or self.structures)

    def copy(self) -> ResolvedSecrets:
        return ResolvedSecrets(self.strings, self.structures)

    def dispatch_metadata(self) -> dict[str, Any]:
        """The dispatch-only runtime metadata that tells an executor what to mask."""
        return {
            SECRET_VALUES_KEY: sorted(self.strings),
            **({SECRET_STRUCTURES_KEY: self.structures} if self.structures else {}),
        }

    @classmethod
    def from_dispatch(cls, runtime_metadata: dict[str, Any]) -> ResolvedSecrets:
        """Read what :meth:`dispatch_metadata` wrote; malformed parts are ignored."""
        strings = runtime_metadata.get(SECRET_VALUES_KEY)
        structures = runtime_metadata.get(SECRET_STRUCTURES_KEY)
        return cls(
            strings if isinstance(strings, list) else (),
            structures if isinstance(structures, list) else (),
        )


def _string_leaves(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _string_leaves(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _string_leaves(item)


def _mask_value(value: Any, secrets: ResolvedSecrets, *, numbers: bool) -> Any:
    """Mask a JSON-like value by walking it, never by editing its serialized text.

    An object or array equal to a resolved structure is replaced whole, then the
    walk continues into what remains. ``numbers`` also masks a number whose digits
    contain a secret (result content); metadata keeps its numbers (a pid).
    """
    strings = sorted(secrets.strings)
    if isinstance(value, dict | list) and value in secrets.structures:
        return SECRET_VALUE_PLACEHOLDER
    if isinstance(value, str):
        return redact_secret_values(value, strings)
    if isinstance(value, dict):
        return {
            _mask_value(key, secrets, numbers=numbers): _mask_value(item, secrets, numbers=numbers)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_mask_value(item, secrets, numbers=numbers) for item in value]
    if numbers and isinstance(value, int | float):
        return redact_secret_values(value, strings)
    return value


class _DuplicateKey(ValueError):
    """A JSON object repeated a key, so parsing would silently drop a member."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise _DuplicateKey
    return dict(pairs)


AMBIGUOUS_JSON_WITHHELD = (
    "[REDACTED: tool output withheld because it is ambiguous JSON and the call used a "
    "structured credential]"
)


def _mask_text(text: str, secrets: ResolvedSecrets) -> tuple[str, bool]:
    """Mask the parsed structure of a JSON document, otherwise the text itself.

    Returns the masked text and whether it was withheld. A document with a repeated
    key cannot be parsed without losing a member (the last one wins). With scalar
    secrets only it is masked as plain text, which finds every scalar of
    :data:`MIN_SECRET_CHARS` or more. When the call resolved a structure, plain text
    cannot find one whose leaves are short or whose layout differs (pretty
    printing), so the whole output is withheld.
    """
    if text.lstrip()[:1] in {"{", "["}:
        try:
            parsed = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
        except _DuplicateKey:
            if secrets.structures:
                return AMBIGUOUS_JSON_WITHHELD, True
            parsed = None
        except ValueError:  # malformed JSON
            parsed = None
        if isinstance(parsed, dict | list):
            masked = _mask_value(parsed, secrets, numbers=True)
            return (text if masked == parsed else json.dumps(masked, ensure_ascii=False)), False
    return str(redact_secret_values(text, sorted(secrets.strings))), False


def mask_tool_result(result: ToolResult, secrets: ResolvedSecrets | Iterable[str]) -> ToolResult:
    """Return ``result`` with the resolved values masked in its content.

    Masks ``output``, ``structured_content`` and the strings and keys in
    metadata. Protocol and status metadata, numbers in metadata, ``is_error``
    and attachments are left untouched.
    """
    if not isinstance(secrets, ResolvedSecrets):
        secrets = ResolvedSecrets(secrets)
    if not secrets:
        return result
    output, withheld = _mask_text(result.output, secrets)
    update: dict[str, Any] = {"output": output}
    if result.metadata is not None:
        metadata: dict[str, Any] = {}
        for key, item in result.metadata.items():
            if key in PROTOCOL_METADATA_KEYS:
                metadata[key] = item
            else:
                metadata[_mask_value(key, secrets, numbers=False)] = _mask_value(
                    item, secrets, numbers=False
                )
        update["metadata"] = metadata
    if result.structured_content is not None:
        masked_content = _mask_value(result.structured_content, secrets, numbers=True)
        # A root that is itself a resolved structure has no valid masked form (the
        # field is an object); omit it. ``output`` still carries the masked text.
        update["structured_content"] = (
            masked_content if isinstance(masked_content, dict) and not withheld else None
        )
    return result.model_copy(update=update)


def masked_error_text(error: Exception, runtime_metadata: dict[str, Any], *, limit: int) -> str:
    """The start of an error's text without the values its call was dispatched with.

    It is masked before it is cut: the rest of a value that was cut in two is not recognised.
    """
    secrets = ResolvedSecrets.from_dispatch(runtime_metadata)
    return mask_tool_result(ToolResult(output=str(error)), secrets).output[:limit]


def withhold_result_content(result: ToolResult, message: str) -> ToolResult:
    """Replace a result's content, keeping the typed state its consumers read.

    Recovery and settlement read the error flag, ``code``, interruption and
    outcome-certainty metadata; they stay. Everything else is dropped.
    """
    kept = {
        key: item for key, item in (result.metadata or {}).items() if key in PROTOCOL_METADATA_KEYS
    }
    kept.setdefault("code", "recovered_result_withheld")
    kept["result_withheld"] = True
    return ToolResult(
        output=message,
        is_error=result.is_error,
        duration_ms=result.duration_ms,
        metadata=kept,
    )
