"""Connection test of harness providers: everything short of asking the model."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from contextlib import aclosing
from typing import Any

from sqlalchemy import select

from cognis.core.harness_executors import (
    HARNESS_NAMES,
    HarnessHostReport,
    HarnessHostState,
    harness_host_report,
    selector_matches,
)
from cognis.ownership import is_shared_owner_email
from cognis.providers.llm.errors import MidStreamErrorCategory
from cognis.providers.llm.harness_contracts import (
    HARNESS_BACKEND,
    HARNESS_REQUEST_KEY,
    HarnessConfig,
    HarnessCredential,
    HarnessErrorCode,
    HarnessExchangeRequest,
    HarnessKind,
)
from cognis.providers.llm.harness_presets import harness_model_entries
from cognis.providers.llm.inference_router import InferenceRouter
from cognis.store.models import ExecutorRow, executor_observed_tools_deferred

# Nothing listens here, so not even a harness that tries can reach a model.
_NO_PROVIDER_URL = "http://127.0.0.1:1"


async def selected_executors(
    session_factory: Any,
    harness: HarnessKind,
    config: dict[str, Any],
    *,
    provider_owner: str | None,
) -> list[tuple[ExecutorRow, HarnessHostReport]]:
    """Return every executor a provider selects with its state, whether usable or not.

    Labels select among shared executors and the provider owner's own. A private executor
    that is named by its ID is reported with why the provider cannot use it.
    """

    executor_id, labels = config.get("executor_id"), config.get("executor_labels")
    async with session_factory() as session:
        rows = await session.scalars(
            select(ExecutorRow)
            .options(executor_observed_tools_deferred())
            .order_by(ExecutorRow.executor_id)
        )
        return [
            (row, harness_host_report(row, harness, provider_owner=provider_owner))
            for row in rows
            if selector_matches(row, executor_id=executor_id, executor_labels=labels)
            and (
                executor_id
                or is_shared_owner_email(row.owner_email)
                or row.owner_email == provider_owner
            )
        ]


async def harness_connectivity(
    session_factory: Any,
    harness: HarnessKind,
    config: dict[str, Any],
    *,
    provider_owner: str | None,
) -> dict[str, Any]:
    """Return the health of a provider from what its executors reported last."""

    selected = await selected_executors(
        session_factory, harness, config, provider_owner=provider_owner
    )
    reports = [report for _, report in selected]
    if any(report.state is HarnessHostState.READY for report in reports):
        return {"status": "healthy", "detail": "An executor is ready; no request was made"}
    return {"status": "warning", "detail": _why_not(harness, reports)}


async def harness_connection_test(
    router: InferenceRouter,
    session_factory: Any,
    harness: HarnessKind,
    config: dict[str, Any],
    *,
    provider_owner: str | None,
    api_key: str | None,
    timeout: float,
) -> dict[str, Any]:
    """Start a session on the executor a request would use and end it again.

    An empty session is asked to compact. The harness answers that itself: ``invalid_request``
    proves that the process started, took the prompt and tools, and followed a command. A
    process that does not start or dies fails with another category.
    """

    name = HARNESS_NAMES[harness]
    model = config.get("default_model") or harness_model_entries(harness)[0]["model_id"]
    result: dict[str, Any] = {
        "ok": False,
        "model_resolved": model,
        "model_sent": None,
        "model_called": False,
        "executor_routed": True,
        "executor_id": None,
        "executor_backend": HARNESS_BACKEND,
        "error_type": None,
        "error_detail": None,
    }
    if not api_key:
        return result | {
            "error_type": "authentication",
            "error_detail": "The credential is missing or its sign-in has expired. Set it again.",
        }
    selected = await selected_executors(
        session_factory, harness, config, provider_owner=provider_owner
    )
    ready = {row.executor_id for row, report in selected if report.state is HarnessHostState.READY}
    targets = await router.harness_targets(
        harness,
        executor_id=config.get("executor_id"),
        executor_labels=config.get("executor_labels"),
        provider_owner=provider_owner,
    )
    target = next((item for item in targets if item[1].executor_id in ready), None)
    if target is None:
        return result | {
            "error_type": "executor_unavailable",
            "error_detail": _why_not(harness, [report for _, report in selected]),
        }
    connection, handle = target
    result["executor_id"] = handle.executor_id
    failure = await _start_session(
        connection,
        HarnessExchangeRequest(
            harness=harness,
            harness_session_id=uuid.uuid4().hex,
            epoch=1,
            config=HarnessConfig(
                model=model, system_prompt="Connection test.", base_url=_NO_PROVIDER_URL
            ),
            credential=HarnessCredential(kind=config["credential_kind"], api_key=api_key),
            credential_fingerprint=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
            delta=[],
            ephemeral=True,
            compact=True,
        ),
        timeout,
    )
    if failure is not None:
        return result | {
            "error_type": "session_start_failed",
            "error_detail": failure.format(name=name),
        }
    return result | {
        "ok": True,
        "message": (
            f"The executor is connected, {name} is installed and a session starts. The model was "
            "not called, so the credential was not checked."
        ),
    }


async def _start_session(
    connection: Any, request: HarnessExchangeRequest, timeout: float
) -> str | None:
    """Return why the session did not start, or ``None`` when it did."""

    request_id = uuid.uuid4().hex
    last: dict[str, Any] = {}
    try:
        async with (
            asyncio.timeout(timeout),
            aclosing(
                connection.llm_complete_stream(
                    request_id=request_id,
                    messages=[],
                    model=request.config.model,
                    request_kwargs={HARNESS_REQUEST_KEY: request.model_dump(mode="json")},
                    backend=HARNESS_BACKEND,
                )
            ) as chunks,
        ):
            async for chunk in chunks:
                last = chunk
    except TimeoutError:
        await connection.cancel_inference(request_id)
        return "{name} did not start in time. Try again."
    error = last.get("response_error") or {}
    code, category = error.get("code"), error.get("category")
    if (
        code == HarnessErrorCode.PROVIDER
        and category == MidStreamErrorCategory.INVALID_REQUEST.value
    ):
        return None
    if code == HarnessErrorCode.CAPACITY:
        return "All {name} sessions of the executor are busy. Try again later."
    if last.get("error") and not error:
        return "The connection to the executor was lost. Try again."
    return "{name} is installed but did not start. The executor's log says why."


def _why_not(harness: HarnessKind, reports: list[HarnessHostReport]) -> str:
    if not reports:
        return "No executor matches the selection."
    # The one closest to working is the one to fix.
    order = list(HarnessHostState)
    return min(reports, key=lambda report: order.index(report.state)).message
