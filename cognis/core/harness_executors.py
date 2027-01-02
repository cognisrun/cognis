"""Which executors may host harness sessions, and what they report about their harnesses.

The router, the provider form and ``harness.prepare`` ask :func:`harness_host_refusal`; no
other code decides it. See ``docs/specs/17-harness-providers.md``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ValidationError

from cognis.core.executor_resolution import labels_match
from cognis.models.executor_inference import (
    executor_local_inference_enabled,
    executor_local_inference_routable,
)
from cognis.models.tool import ExecutorCapabilities
from cognis.ownership import is_shared_owner_email
from cognis.providers.llm.harness_contracts import (
    HARNESS_RUNTIMES_KEY,
    HarnessKind,
    HarnessRuntimeState,
    HarnessRuntimeStatus,
)

HARNESS_NAMES = {HarnessKind.CLAUDE_CODE: "Claude Code", HarnessKind.CODEX: "Codex"}
_MAX_REPORTED_TEXT = 64


class HarnessHostRefusal(StrEnum):
    """Why an executor cannot host harness sessions."""

    INACTIVE = "executor_inactive"
    NOT_SHARED = "executor_not_shared"
    NOT_AVAILABLE = "executor_not_available"
    OFFLINE = "executor_offline"
    PROTOCOL_UNSUPPORTED = "protocol_unsupported"
    HARNESS_UNSUPPORTED = "harness_unsupported"
    LOCAL_INFERENCE_DISABLED = "local_inference_disabled"
    CONFIGURATION_FAILED = "configuration_failed"
    CONFIGURATION_PENDING = "configuration_pending"
    LOCAL_INFERENCE_UNAVAILABLE = "local_inference_unavailable"


def harness_needs_local_inference(executor: Any) -> bool:
    """Whether this executor hosts harness sessions only with local inference on.

    True for executors that did not announce otherwise at ``executor.ready``.
    """
    metadata = getattr(executor, "runtime_metadata", None) or {}
    capabilities = metadata.get("capabilities") or {}
    return capabilities.get("harness_without_local_inference") is not True


def harness_host_refusal(
    executor: Any,
    *,
    provider_owner: str | None,
    harness: HarnessKind | None = None,
    capabilities: ExecutorCapabilities | None = None,
) -> HarnessHostRefusal | None:
    """Return why ``executor`` may not host harness sessions, or ``None`` when it may.

    A shared executor may host any provider's sessions, a private one only those of its
    owner's providers: the credential of a session is available on its executor.

    ``executor`` is the persisted row. ``capabilities`` are those of the live connection;
    without them the persisted ones count, which every controller replica can read.
    """

    # Decided first, so that nothing else about the executor is told.
    if not is_shared_owner_email(executor.owner_email):
        if is_shared_owner_email(provider_owner):
            return HarnessHostRefusal.NOT_SHARED
        if executor.owner_email != provider_owner:
            return HarnessHostRefusal.NOT_AVAILABLE
    metadata = executor.runtime_metadata or {}
    if capabilities is None:
        capabilities = ExecutorCapabilities.model_validate(metadata.get("capabilities") or {})
    state = executor.runtime_state
    if executor.status != "active" or executor.executor_type != "websocket":
        return HarnessHostRefusal.INACTIVE
    if state in {"offline", "stale"}:
        return HarnessHostRefusal.OFFLINE
    if not capabilities.harness_v1:
        # Before the first configure result nothing is known yet.
        if state == "reconfiguring":
            return HarnessHostRefusal.CONFIGURATION_PENDING
        return HarnessHostRefusal.PROTOCOL_UNSUPPORTED
    needs_local_inference = harness_needs_local_inference(executor)
    if needs_local_inference and not executor_local_inference_enabled(executor):
        return HarnessHostRefusal.LOCAL_INFERENCE_DISABLED
    if state == "blocked":
        return HarnessHostRefusal.CONFIGURATION_FAILED
    if (
        state == "reconfiguring"
        or executor.desired_config_version != executor.applied_config_version
    ):
        return HarnessHostRefusal.CONFIGURATION_PENDING
    if needs_local_inference and not executor_local_inference_routable(
        executor, advertised=capabilities.local_inference
    ):
        return HarnessHostRefusal.LOCAL_INFERENCE_UNAVAILABLE
    if harness is not None and harness_status(metadata, harness) is None:
        return HarnessHostRefusal.HARNESS_UNSUPPORTED
    return None


def harness_host_returning(
    executor: Any, *, provider_owner: str | None, harness: HarnessKind
) -> bool:
    """Whether ``executor`` hosts ``harness`` again once it is back, as after a restart.

    It may host now, it is connected and still applying its settings, or it is offline
    and hosted this harness when it was last connected. Any other refusal stays final.
    """

    refusal = harness_host_refusal(executor, provider_owner=provider_owner, harness=harness)
    if refusal in {None, HarnessHostRefusal.CONFIGURATION_PENDING}:
        return True
    if refusal is not HarnessHostRefusal.OFFLINE:
        return False
    metadata = executor.runtime_metadata or {}
    capabilities = ExecutorCapabilities.model_validate(metadata.get("capabilities") or {})
    if harness_needs_local_inference(executor) and not executor_local_inference_enabled(executor):
        # Its settings turned off what it needs; a restart does not change that.
        return False
    return capabilities.harness_v1 and harness_status(metadata, harness) is not None


class HarnessHostState(StrEnum):
    """Whether a harness can run on an executor, as people and agents see it."""

    READY = "ready"
    INSTALLING = "installing"
    # It applies settings right now, so nothing needs to be done.
    CONFIGURING = "configuring"
    NOT_INSTALLED = "not_installed"
    INSTALL_FAILED = "install_failed"
    UNUSABLE = "unusable"


class HarnessHostReport(BaseModel):
    """One harness on one executor: its state and, unless it is ready, what to do."""

    harness: HarnessKind
    # The executor speaks the protocol and knows this harness.
    supported: bool
    state: HarnessHostState
    version: str | None = None
    # A ``HarnessHostRefusal``, or what the executor reported about the installation.
    code: str | None = None
    message: str
    # Whether asking the executor to install again can help.
    can_retry: bool = False
    # Set for a private executor: why a shared provider cannot use it.
    shared_provider_message: str | None = None


_REFUSAL_MESSAGES = {
    HarnessHostRefusal.INACTIVE: (
        "This executor is turned off or runs inside the controller. {name} needs an active "
        "WebSocket executor."
    ),
    HarnessHostRefusal.NOT_SHARED: (
        "This executor is private. Turn on sharing in its settings, or choose a shared executor."
    ),
    HarnessHostRefusal.NOT_AVAILABLE: "This executor is not available to this provider.",
    HarnessHostRefusal.OFFLINE: (
        "The executor is not connected. Start it and check its connection."
    ),
    HarnessHostRefusal.PROTOCOL_UNSUPPORTED: (
        "This executor's version cannot run {name}. Update the executor."
    ),
    HarnessHostRefusal.HARNESS_UNSUPPORTED: (
        "This executor's version cannot run {name}. Update the executor."
    ),
    HarnessHostRefusal.LOCAL_INFERENCE_DISABLED: (
        "Local inference is off. Turn it on in the executor's settings."
    ),
    HarnessHostRefusal.CONFIGURATION_FAILED: (
        "The executor could not apply its settings. Check them and apply them again."
    ),
    HarnessHostRefusal.CONFIGURATION_PENDING: "The executor is applying its settings.",
    HarnessHostRefusal.LOCAL_INFERENCE_UNAVAILABLE: (
        "The executor does not offer local inference although it is on. Apply the executor's "
        "settings again."
    ),
}
_INSTALL_MESSAGES = {
    "configured_path_unusable": (
        "The path in the executor's settings does not contain the {name} version it needs{version}. "
        "Correct the path, or clear it to install automatically."
    ),
    "unsupported_platform": (
        "{name} cannot run on this executor's operating system. Use another executor."
    ),
    "download_failed": (
        "The download failed. Check the executor's internet access and try again. Without "
        "internet access, set the path of an existing installation in its settings."
    ),
    "checksum_mismatch": ("The download was damaged and has been deleted. Try again."),
    "storage_failed": (
        "The executor could not save {name}. Check its free disk space and try again."
    ),
}
_NO_RETRY = {"configured_path_unusable", "unsupported_platform"}


def harness_host_report(
    executor: Any, harness: HarnessKind, *, provider_owner: str | None
) -> HarnessHostReport:
    """Describe what stands between this executor and a session of ``harness``."""

    metadata = executor.runtime_metadata or {}
    status = harness_status(metadata, harness)
    name = HARNESS_NAMES[harness]
    refusal = harness_host_refusal(executor, provider_owner=provider_owner, harness=harness)
    if refusal in {HarnessHostRefusal.NOT_SHARED, HarnessHostRefusal.NOT_AVAILABLE}:
        status = None
    supported = status is not None and bool((metadata.get("capabilities") or {}).get("harness_v1"))
    shared_provider_message = (
        None
        if is_shared_owner_email(executor.owner_email)
        else _REFUSAL_MESSAGES[HarnessHostRefusal.NOT_SHARED]
    )

    def report(
        state: HarnessHostState, message: str, *, code: str | None = None, can_retry: bool = False
    ) -> HarnessHostReport:
        version = status.version if status is not None else None
        return HarnessHostReport(
            harness=harness,
            supported=supported,
            state=state,
            version=version,
            code=code,
            message=message.format(name=name, version=f" ({version})" if version else ""),
            can_retry=can_retry,
            shared_provider_message=shared_provider_message,
        )

    if refusal is not None or status is None:
        refusal = refusal or HarnessHostRefusal.HARNESS_UNSUPPORTED
        return report(
            HarnessHostState.CONFIGURING
            if refusal is HarnessHostRefusal.CONFIGURATION_PENDING
            else HarnessHostState.UNUSABLE,
            _REFUSAL_MESSAGES[refusal],
            code=refusal,
        )
    if status.state is HarnessRuntimeState.READY:
        return report(HarnessHostState.READY, "{name}{version} is ready.")
    if status.state is HarnessRuntimeState.INSTALLING:
        return report(HarnessHostState.INSTALLING, "The executor is installing {name}.")
    if status.state is HarnessRuntimeState.DISABLED:
        return report(
            HarnessHostState.UNUSABLE,
            "{name} is not installed and automatic installation is off. Turn it on in the "
            "executor's settings, or set the path of an existing installation.",
            code="auto_install_disabled",
        )
    if status.state is HarnessRuntimeState.ABSENT:
        return report(
            HarnessHostState.NOT_INSTALLED,
            "{name} is not installed yet. The executor installs it for an enabled provider.",
            can_retry=True,
        )
    return report(
        HarnessHostState.INSTALL_FAILED,
        _INSTALL_MESSAGES.get(status.error_code or "", "The installation failed. Try again."),
        code=status.error_code,
        can_retry=status.error_code not in _NO_RETRY,
    )


def selector_matches(
    executor: Any, *, executor_id: str | None, executor_labels: dict[str, str] | None
) -> bool:
    """Whether a provider's executor selector names this executor row."""

    if executor_id and executor.executor_id != executor_id:
        return False
    return labels_match(executor.labels, executor_labels or {})


def harness_status(
    runtime_metadata: dict[str, Any] | None, harness: HarnessKind
) -> HarnessRuntimeStatus | None:
    """Return the last reported status of one harness; ``None`` means unsupported."""

    reported = normalize_harness_runtimes((runtime_metadata or {}).get(HARNESS_RUNTIMES_KEY))
    status = reported.get(harness.value)
    return HarnessRuntimeStatus.model_validate(status) if status is not None else None


def normalize_harness_runtimes(value: Any) -> dict[str, dict[str, Any]]:
    """Keep the known, bounded part of the statuses an executor reports."""

    if not isinstance(value, dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for kind in HarnessKind:
        raw = value.get(kind.value)
        if not isinstance(raw, dict):
            continue
        known = {
            key: item[:_MAX_REPORTED_TEXT] if isinstance(item, str) else item
            for key, item in raw.items()
            if key in HarnessRuntimeStatus.model_fields
        }
        try:
            status = HarnessRuntimeStatus.model_validate(known)
        except ValidationError:
            continue
        result[kind.value] = status.model_dump(mode="json")
    return result
