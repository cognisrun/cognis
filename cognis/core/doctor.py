"""Doctor: real checks that the person's Cognis works, each failure a system notice.

A run calls every check once (bounded concurrency, no DB session across I/O), stores the
content-free outcome as the person's latest report and opens or resolves one
``doctor.check_failed`` notice per check, so every failure gets Fix it. Checks that do not
apply (an optional service that is not installed, a disabled browser) are ``skipped``; an
executor too old for the self-test is ``needs_update``, never a failure. An inference-only
executor runs no commands or browsers, so a connected one passes without a self-test. The executor's
browser check says whether its browser is installed, not that it opens pages; the first
browser tool call proves that.

Every run takes the next generation of the person's report row before it probes; only the
newest run writes its report and notices, so an older run that ends later changes nothing.
A check that can no longer apply (the executor was removed, its browser was turned off,
Mnemory is no longer configured) resolves its notice; a temporary one (offline) keeps it.
Executor replies are validated against the closed self-test contract; anything else is
the fixed code ``self_test_malformed``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.executor_policy import executor_is_inference_only
from cognis.core.inbox import (
    InboxService,
    NoticeSubject,
    SystemNotice,
    recipient_is_admin,
    resolve_system_notice,
    stage_system_notice,
    visible_now,
)
from cognis.models.agent import AgentCapabilities
from cognis.models.intaris_policy import DEFAULT_GUARDRAILS_PRESET
from cognis.models.tool import (
    SELF_TEST_MAX_LATENCY_MS,
    BrowserDriver,
    SelfTestCheck,
    SelfTestCode,
    SelfTestResult,
    SelfTestVersion,
)
from cognis.providers.executor.delivery import ExecutorDeliveryError
from cognis.providers.executor.websocket import ExecutorRPCError
from cognis.providers.guardrails.errors import IntarisAcknowledgementError, IntarisHTTPError
from cognis.providers.llm.model_plans import GRADES
from cognis.store.models import Agent, DoctorReportRow, InboxNotificationRow
from cognis.store.queries import list_executors

logger = logging.getLogger(__name__)

CheckStatus = Literal["passed", "failed", "skipped", "needs_update"]
CheckGroup = Literal["services", "executors", "models", "memory", "apps"]
# Every reason a check can report: the executor's closed self-test codes and Doctor's own.
DoctorCode = (
    SelfTestCode
    | Literal[
        "timeout",
        "service_degraded",
        "service_unhealthy",
        "service_unknown",
        "executor_offline",
        "never_connected",
        "guardrails_needs_update",
        "guardrails_settings_refused",
        "check_error",
        "executor_inference_only",
        "needs_update",
        "self_test_refused",
        "self_test_timeout",
        "self_test_malformed",
        "not_configured",
        "model_failed",
        "app_needs_attention",
    ]
)
_SERVICE_CODES: dict[str, DoctorCode] = {
    "degraded": "service_degraded",
    "unhealthy": "service_unhealthy",
    "unknown": "service_unknown",
}
# What a failed check's notice says; any other code reads as a failed check.
_NOTICE_BODIES: dict[str, str] = {
    "timeout": "It did not answer in time.",
    "model_failed": "The model did not answer.",
    "executor_offline": "The executor is offline.",
    "self_test_timeout": "The executor did not answer in time.",
    "browser_not_installed": "The browser is not installed.",
    "app_needs_attention": "The app needs attention.",
    "check_error": "Doctor could not run this check.",
    "guardrails_needs_update": (
        "The guardrails service does not accept the rules profile your assistant uses. "
        "Update Intaris."
    ),
    "guardrails_settings_refused": (
        "Guardrails service answered with settings Cognis does not accept. Sessions of "
        "assistants on the rules profile will not start."
    ),
}
# Skipped for good, not for now: such a check retires its notice.
_NO_LONGER_APPLIES: frozenset[str] = frozenset(
    {"browser_disabled", "not_configured", "never_connected"}
)
_CONCURRENCY = 3
_SERVICE_TIMEOUT_SECONDS = 10.0
# A harness provider (Claude Code) starts a process on the first call.
_MODEL_TIMEOUT_SECONDS = 120.0
_METHOD_NOT_FOUND = -32601
_KEY_PREFIX = "doctor:"


class DoctorCheck(BaseModel):
    """One check outcome; ``code`` is a stable reason, never provider or tool text."""

    check_id: str
    group: CheckGroup
    label: str
    status: CheckStatus
    code: DoctorCode | None = None
    latency_ms: int | None = Field(default=None, ge=0, le=SELF_TEST_MAX_LATENCY_MS)
    # The executor's browser driver and its installed version, for its browser check.
    driver: BrowserDriver | None = None
    driver_version: SelfTestVersion | None = None
    # The model that answered a grade's check, as the provider names it.
    model: str | None = Field(default=None, max_length=200)
    provider_id: str | None = Field(default=None, max_length=255)
    subject: NoticeSubject = Field(default_factory=NoticeSubject)
    # The open notice for a failed check, only in the stored report (GET /api/v1/doctor),
    # never in a run's own response; Fix it uses ``/api/v1/inbox/{id}/fix``.
    notification_id: str | None = None


class DoctorReport(BaseModel):
    """The latest Doctor run of one person."""

    run_id: str
    status: Literal["passed", "failed"]
    started_at: datetime
    finished_at: datetime | None = None
    checks: list[DoctorCheck] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class DoctorDependencies:
    """What Doctor reads; built by the transports from the application state."""

    session_factory: async_sessionmaker[AsyncSession]
    providers: Any
    inbox: InboxService
    mnemory_configured: bool
    # Late-bound: the package service exists after the application started.
    packages: Callable[[], Any | None] = lambda: None
    # The run in progress per person, on this replica.
    running: dict[str, asyncio.Task[DoctorReport]] = field(default_factory=dict)


Check = Callable[[], Awaitable[list[DoctorCheck]]]

_SELF_TEST_LABELS = {"command": "runs a command", "browser": "has its browser installed"}


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _service_check(check_id: str, label: str, provider: Any) -> Check:
    async def run() -> list[DoctorCheck]:
        started = time.monotonic()
        try:
            async with asyncio.timeout(_SERVICE_TIMEOUT_SECONDS):
                health = await provider.health()
        except TimeoutError:
            return [
                DoctorCheck(
                    check_id=check_id,
                    group="services",
                    label=label,
                    status="failed",
                    code="timeout",
                )
            ]
        healthy = health.status == "healthy"
        return [
            DoctorCheck(
                check_id=check_id,
                group="services",
                label=label,
                status="passed" if healthy else "failed",
                code=None if healthy else _SERVICE_CODES.get(health.status, "service_unhealthy"),
                latency_ms=min(_elapsed_ms(started), SELF_TEST_MAX_LATENCY_MS),
            )
        ]

    return run


async def _executor_self_test(
    providers: Any, executor_id: str, *, inference_only: bool
) -> SelfTestResult | DoctorCode:
    """The executor's self-test result, or why there is none (a stable code)."""
    handle = next(
        (h for h in await providers.executor.list_active() if h.executor_id == executor_id),
        None,
    )
    if handle is None:
        return "executor_offline"
    if inference_only:
        # The controller refuses every non-inference call to such an executor.
        return "executor_inference_only"
    if not handle.capabilities.self_test:
        return "needs_update"
    try:
        connection = await providers.executor.get_executor(handle)
        reply = await connection.self_test()
    except ExecutorRPCError as exc:
        if exc.code == _METHOD_NOT_FOUND:
            return "needs_update"
        logger.warning(
            "doctor: executor self-test refused executor=%s code=%s", executor_id, exc.code
        )
        return "self_test_refused"
    except ExecutorDeliveryError as exc:
        logger.warning(
            "doctor: executor self-test not delivered executor=%s state=%s",
            executor_id,
            exc.delivery_state,
        )
        return "executor_offline"
    except TimeoutError:
        return "self_test_timeout"
    try:
        return SelfTestResult.model_validate(reply)
    except ValidationError:
        # Never echo the reply: the executor is outside the controller's trust.
        logger.warning("doctor: executor self-test reply malformed executor=%s", executor_id)
        return "self_test_malformed"


def _executor_check(executor_id: str, name: str, inference_only: bool, providers: Any) -> Check:
    """One self-test call, reported as the ``command`` and ``browser`` checks.

    A connected inference-only executor is one ``models`` check instead.
    """

    async def run() -> list[DoctorCheck]:
        outcome = await _executor_self_test(providers, executor_id, inference_only=inference_only)
        if outcome == "executor_inference_only":
            return [
                DoctorCheck(
                    check_id=f"executor.{executor_id}.models",
                    group="executors",
                    label=f"{name} serves models only",
                    status="passed",
                    code=outcome,
                    subject=NoticeSubject(executor_id=executor_id),
                )
            ]
        checks = []
        for kind in ("command", "browser"):
            check = DoctorCheck(
                check_id=f"executor.{executor_id}.{kind}",
                group="executors",
                label=f"{name} {_SELF_TEST_LABELS[kind]}",
                status="failed",
                subject=NoticeSubject(executor_id=executor_id),
            )
            if outcome == "needs_update":
                check = check.model_copy(update={"status": "needs_update", "code": outcome})
            elif isinstance(outcome, str):
                # The command check carries why nothing could be checked.
                status = "failed" if kind == "command" else "skipped"
                check = check.model_copy(update={"status": status, "code": outcome})
            else:
                measured: SelfTestCheck = getattr(outcome, kind)
                check = check.model_copy(
                    update={
                        "status": measured.status,
                        "code": measured.code,
                        "latency_ms": measured.latency_ms,
                        "driver": measured.driver,
                        "driver_version": measured.driver_version,
                    }
                )
            checks.append(check)
        return checks

    return run


def _refuses_rules_profile(exc: Exception) -> bool:
    """Whether Intaris refused the ``rules`` profile itself.

    An Intaris from before the profile rejects the probe's request (422) as invalid:
    it names the profile's own ``preset`` among the hybrid policy fields it does not
    know (Intaris 0.15.5), or, asked without it, the ``profile`` value. Any other
    refusal, and an acknowledgement Cognis does not accept, says nothing about the
    profile.
    """
    if not isinstance(exc, IntarisHTTPError) or exc.status_code != 422:
        return False
    try:
        body = exc.response.json()
    except ValueError:
        return False
    detail = body.get("detail") if isinstance(body, dict) else None
    for item in detail if isinstance(detail, list) else []:
        if not isinstance(item, dict):
            continue
        loc, message = item.get("loc"), item.get("msg")
        if isinstance(loc, list) and loc[-1:] == ["profile"]:
            return True
        if (
            isinstance(message, str)
            and "Unknown hybrid policy fields" in message
            and "'preset'" in message
        ):
            return True
    return False


def _rules_check(guardrails: Any, user_email: str, agent_id: str) -> Check:
    """Whether Intaris accepts a session on the ``rules`` profile, as an assistant needs.

    One stable probe session per person and agent: a repeat verifies the stored one.
    The probe names a preset and Judge mode like every rules session does; Cognis
    refuses a rules session whose acknowledgement lacks them.
    """

    async def run() -> list[DoctorCheck]:
        check = DoctorCheck(
            check_id="service.guardrails_rules",
            group="services",
            label="Guardrails service",
            status="passed",
        )
        digest = hashlib.sha256(f"{user_email}\0{agent_id}".encode()).hexdigest()[:24]
        try:
            async with asyncio.timeout(_SERVICE_TIMEOUT_SECONDS):
                await guardrails.create_session(
                    f"doctor-rules-{digest}",
                    "Doctor checks that the rules profile is available",
                    agent_id,
                    user_id=user_email,
                    policy={
                        "evaluation_policy_version": "hybrid_v1",
                        "profile": "rules",
                        "preset": DEFAULT_GUARDRAILS_PRESET,
                        "judge": {"mode": "off"},
                    },
                    analytics_enabled=False,
                )
        except Exception as exc:
            if _refuses_rules_profile(exc):
                logger.warning("doctor: rules profile refused")
                return [
                    check.model_copy(update={"status": "failed", "code": "guardrails_needs_update"})
                ]
            if isinstance(exc, IntarisAcknowledgementError):
                # Intaris took the profile but answered with settings Cognis refuses:
                # sessions of agents on the rules profile fail the same way.
                logger.warning("doctor: rules acknowledgement refused")
                return [
                    check.model_copy(
                        update={"status": "failed", "code": "guardrails_settings_refused"}
                    )
                ]
            # Unreachable (the health check's finding) or another refusal: nothing
            # about the profile itself.
            logger.warning(
                "doctor: rules profile unchecked error=%s status=%s",
                type(exc).__name__,
                getattr(exc, "status_code", None),
            )
            return [check.model_copy(update={"status": "skipped", "code": "service_unknown"})]
        return [check]

    return run


def waiting_for_first_connection(row: Any, user_email: str) -> bool:
    """The person's own executor that never connected is being set up, not broken."""
    return (
        row.owner_email == user_email
        and row.executor_type == "websocket"
        and row.last_observed_at is None
    )


def _waiting_check(executor_id: str, name: str) -> Check:
    """An executor the person added that never connected: nothing is broken yet."""

    async def run() -> list[DoctorCheck]:
        return [
            DoctorCheck(
                check_id=f"executor.{executor_id}.command",
                group="executors",
                label=name,
                status="skipped",
                code="never_connected",
                subject=NoticeSubject(executor_id=executor_id),
            )
        ]

    return run


def _grade_check(grade: str, llm: Any, user_email: str) -> Check:
    """One real call to the model that ``cognis/<grade>`` gives this person."""

    async def run() -> list[DoctorCheck]:
        route = f"cognis/{grade}"
        check = DoctorCheck(
            check_id=f"model.{grade}",
            group="models",
            label=grade.capitalize(),
            status="failed",
            code="model_failed",
            subject=NoticeSubject(route=route),
        )
        try:
            model, _provider = await llm.resolve_model_target(route, acting_user_email=user_email)
        except ValueError:
            return [check.model_copy(update={"status": "skipped", "code": "not_configured"})]
        check = check.model_copy(update={"model": str(model)[:200]})
        started = time.monotonic()
        try:
            async with asyncio.timeout(_MODEL_TIMEOUT_SECONDS):
                # One concrete target: a route would fall back and pass on another model.
                plan = await llm.inference_plan(
                    model=route, task_type="doctor", acting_user_email=user_email
                )
                target = min(plan.candidates, key=lambda c: c.target.priority).target
                check = check.model_copy(
                    update={"model": target.model[:200], "provider_id": target.provider_id}
                )
                await llm.generate(
                    [{"role": "user", "content": "Reply with OK."}],
                    model=target.model,
                    provider_id=target.provider_id,
                    task_type="doctor",
                    max_tokens=16,
                    max_retries=0,
                    acting_user_email=plan.owner,
                    cognis_single_attempt=True,
                )
        except TimeoutError:
            return [check.model_copy(update={"code": "timeout"})]
        except Exception as exc:  # whatever the provider raises is the check's result
            logger.warning(
                "doctor: model check failed route=%s error=%s", route, type(exc).__name__
            )
            return [check]
        elapsed = min(_elapsed_ms(started), SELF_TEST_MAX_LATENCY_MS)
        return [check.model_copy(update={"status": "passed", "code": None, "latency_ms": elapsed})]

    return run


def _apps_check(packages: Any, user_email: str) -> Check:
    """The health of each of the person's own app setups."""

    async def run() -> list[DoctorCheck]:
        return [
            DoctorCheck(
                check_id=f"app.{item.id}",
                group="apps",
                label=item.title,
                status="failed" if item.health_status == "error" else "passed",
                code="app_needs_attention" if item.health_status == "error" else None,
                subject=NoticeSubject(configuration_id=item.id, package_id=item.package_id),
            )
            for item in await packages.read_configurations(user_email)
            if item.owner_email == user_email
        ]

    return run


def _uses_rules(capabilities: dict[str, Any] | None) -> bool:
    stored = capabilities or {}
    fields = AgentCapabilities.model_fields
    backend = stored.get("guardrails_backend", fields["guardrails_backend"].default)
    evaluation = stored.get("intaris_evaluation", fields["intaris_evaluation"].default)
    return bool(backend == "intaris" and evaluation == "rules")


def _guarded(run: Check, fallback: DoctorCheck) -> Check:
    async def guarded() -> list[DoctorCheck]:
        try:
            return await run()
        except Exception as exc:  # the other checks and the report still stand
            logger.warning(
                "doctor: check failed to run check=%s error=%s",
                fallback.check_id,
                type(exc).__name__,
            )
            return [fallback]

    return guarded


def _broken(check_id: str, group: CheckGroup, label: str, **subject: str) -> DoctorCheck:
    return DoctorCheck(
        check_id=check_id,
        group=group,
        label=label,
        status="failed",
        code="check_error",
        subject=NoticeSubject(**subject),
    )


async def _checks(deps: DoctorDependencies, user_email: str) -> list[Check]:
    intaris_label = "Intaris (safety rules and history)"
    checks: list[Check] = [
        _guarded(
            _service_check("service.intaris", intaris_label, deps.providers.guardrails),
            _broken("service.intaris", "services", intaris_label),
        )
    ]
    if deps.mnemory_configured:
        label = "Mnemory (memory)"
        checks.append(
            _guarded(
                _service_check("service.mnemory", label, deps.providers.memory),
                _broken("service.mnemory", "services", label),
            )
        )
    async with deps.session_factory() as session:
        rules_agent = next(
            (
                agent_id
                for agent_id, capabilities in await session.execute(
                    select(Agent.agent_id, Agent.capabilities)
                    .where(Agent.owner_email == user_email, Agent.status == "active")
                    .order_by(Agent.agent_id)
                )
                if _uses_rules(capabilities)
            ),
            None,
        )
        rows = [
            row
            for row in await list_executors(
                session, owner_email=user_email, include_shared=True, defer_observed_tools=True
            )
            # The built-in in-process placeholder has no executor-side self-test.
            if row.status == "active" and row.executor_type != "in_process"
        ]
        waiting = {row.executor_id for row in rows if waiting_for_first_connection(row, user_email)}
        executors = [(row.executor_id, row.name, executor_is_inference_only(row)) for row in rows]
    if rules_agent is not None:
        checks.append(
            _guarded(
                _rules_check(deps.providers.guardrails, user_email, rules_agent),
                _broken("service.guardrails_rules", "services", "Guardrails service"),
            )
        )
    checks.extend(
        _guarded(
            _grade_check(grade, deps.providers.llm, user_email),
            _broken(f"model.{grade}", "models", grade.capitalize(), route=f"cognis/{grade}"),
        )
        for grade in GRADES
    )
    for executor_id, name, inference_only in executors:
        run = (
            _waiting_check(executor_id, name)
            if executor_id in waiting
            else _executor_check(executor_id, name, inference_only, deps.providers)
        )
        broken = _broken(
            f"executor.{executor_id}.command", "executors", name, executor_id=executor_id
        )
        checks.append(_guarded(run, broken))
    if (packages := deps.packages()) is not None:
        checks.append(_guarded(_apps_check(packages, user_email), _broken("apps", "apps", "Apps")))
    return checks


def _notice(user_email: str, check: DoctorCheck) -> SystemNotice:
    service = check.group == "services"
    return SystemNotice(
        user_email=user_email,
        kind="doctor.check_failed",
        severity="critical" if service else "warning",
        dedupe_key=f"{_KEY_PREFIX}{check.check_id}",
        title=f"Check failed: {check.label}",
        body=_NOTICE_BODIES.get(check.code or "", "Doctor found a problem with this check."),
        href="/settings?tab=setup",
        subject=check.subject.model_copy(update={"check_id": check.check_id, "code": check.code}),
        audience="admins" if service else None,
    )


def _report_insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        return postgresql_insert(DoctorReportRow)
    return sqlite_insert(DoctorReportRow)


async def _begin_run(deps: DoctorDependencies, user_email: str, started_at: datetime) -> int:
    """Take the next report generation; the stored last report stays as it is."""
    async with deps.session_factory() as session:
        statement = _report_insert(session).values(
            user_email=user_email,
            generation=1,
            run_id="",
            status="pending",
            checks=[],
            started_at=started_at,
            finished_at=None,
        )
        generation = await session.scalar(
            statement.on_conflict_do_update(
                index_elements=["user_email"],
                set_={"generation": DoctorReportRow.generation + 1},
            ).returning(DoctorReportRow.generation)
        )
        await session.commit()
    assert generation is not None
    return int(generation)


async def run_doctor(deps: DoctorDependencies, *, user_email: str) -> DoctorReport:
    """Run Doctor, or wait for the run already in progress for this person.

    Checks cost model calls, so one person has one run at a time. A caller that goes
    away leaves the run to finish and store its report.
    """
    task = deps.running.get(user_email)
    if task is None:
        task = asyncio.create_task(_run_doctor(deps, user_email=user_email))
        deps.running[user_email] = task
        task.add_done_callback(lambda _: deps.running.pop(user_email, None))
    return await asyncio.shield(task)


async def _run_doctor(deps: DoctorDependencies, *, user_email: str) -> DoctorReport:
    """Run every check for ``user_email``, store the report and update the notices.

    The returned report holds check results only, never notice links: only the stored
    report links notices, and :func:`latest_doctor_report` checks each link against the
    reader's role when it is read. Whether the person gets the instance services'
    notices at all is decided by their role when the outcome is written. When a newer
    run started meanwhile, this one stores nothing.
    """
    started_at = datetime.now(UTC)
    generation = await _begin_run(deps, user_email, started_at)
    semaphore = asyncio.Semaphore(_CONCURRENCY)

    async def bounded(check: Check) -> list[DoctorCheck]:
        async with semaphore:
            return await check()

    groups = await asyncio.gather(*(bounded(c) for c in await _checks(deps, user_email)))
    results = [check for group in groups for check in group]
    report = DoctorReport(
        run_id=f"doctor_{uuid.uuid4().hex}",
        status="failed" if any(c.status == "failed" for c in results) else "passed",
        started_at=started_at,
        finished_at=datetime.now(UTC),
        checks=results,
    )
    published: list[InboxNotificationRow] = []
    linked = list(results)
    async with deps.session_factory() as session:
        is_admin = await recipient_is_admin(session, user_email)
        # The fence: this statement locks the row and holds while the notices are written.
        current = await session.scalar(
            update(DoctorReportRow)
            .where(
                DoctorReportRow.user_email == user_email,
                DoctorReportRow.generation == generation,
            )
            .values(generation=generation)
            .returning(DoctorReportRow.user_email)
            .execution_options(synchronize_session=False)
        )
        if current is None:
            await session.rollback()
            logger.info("doctor: run superseded user_generation=%s", generation)
            return report
        seen: set[str] = set()
        for index, check in enumerate(results):
            # Instance services are the administrators' to fix.
            if check.group == "services" and not is_admin:
                continue
            key = f"{_KEY_PREFIX}{check.check_id}"
            seen.add(key)
            if check.status == "failed":
                row = await stage_system_notice(session, _notice(user_email, check))
                if row is not None:
                    published.append(row)
                notification_id = await session.scalar(
                    select(InboxNotificationRow.notification_id).where(
                        InboxNotificationRow.user_email == user_email,
                        InboxNotificationRow.dedupe_key == key,
                    )
                )
                linked[index] = check.model_copy(update={"notification_id": notification_id})
            elif check.status == "passed" or check.code in _NO_LONGER_APPLIES:
                await resolve_system_notice(session, user_email=user_email, dedupe_key=key)
        # A check this run no longer has (a removed executor, Mnemory taken out).
        open_keys = await session.scalars(
            select(InboxNotificationRow.dedupe_key).where(
                InboxNotificationRow.user_email == user_email,
                InboxNotificationRow.kind == "doctor.check_failed",
                InboxNotificationRow.resolved_at.is_(None),
            )
        )
        unchecked = tuple(
            f"{_KEY_PREFIX}{'app.' if c.check_id == 'apps' else c.check_id.rsplit('.', 1)[0] + '.'}"
            for c in results
            if c.code == "check_error" and c.group in {"apps", "executors"}
        )
        for stale in set(open_keys.all()) - seen:
            if unchecked and stale is not None and stale.startswith(unchecked):
                continue
            if stale is None or (stale.startswith(f"{_KEY_PREFIX}service.") and not is_admin):
                continue
            await resolve_system_notice(session, user_email=user_email, dedupe_key=stale)
        await session.execute(
            update(DoctorReportRow)
            .where(DoctorReportRow.user_email == user_email)
            .values(
                run_id=report.run_id,
                status=report.status,
                checks=[c.model_dump(mode="json", exclude_none=True) for c in linked],
                started_at=report.started_at,
                finished_at=report.finished_at,
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    for row in published:
        await deps.inbox.publish(row)
    await deps.inbox.notify_changed(user_email)
    return report


async def latest_doctor_report(
    session_factory: async_sessionmaker[AsyncSession], user_email: str
) -> DoctorReport | None:
    """The person's last finished report, if Doctor ever finished for them.

    Links to notices the person can no longer see (an admin notice after a role change)
    or that are resolved are left out.
    """
    async with session_factory() as session:
        row = await session.get(DoctorReportRow, user_email)
        if row is None or row.finished_at is None:
            return None
        checks = await _visible_links(
            session, user_email, [DoctorCheck.model_validate(check) for check in row.checks]
        )
    started_at, finished_at = row.started_at, row.finished_at
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    if finished_at is not None and finished_at.tzinfo is None:
        finished_at = finished_at.replace(tzinfo=UTC)
    return DoctorReport(
        run_id=row.run_id,
        status="failed" if row.status == "failed" else "passed",
        started_at=started_at,
        finished_at=finished_at,
        checks=checks,
    )


async def _visible_links(
    session: AsyncSession, user_email: str, checks: list[DoctorCheck]
) -> list[DoctorCheck]:
    """``checks`` linking only notices that are open and visible to the person.

    One statement decides which, with the person's role as it is when it runs.
    """
    linked = [check.notification_id for check in checks if check.notification_id]
    open_ids = set(
        (
            await session.scalars(
                select(InboxNotificationRow.notification_id).where(
                    InboxNotificationRow.user_email == user_email,
                    InboxNotificationRow.notification_id.in_(linked),
                    InboxNotificationRow.resolved_at.is_(None),
                    visible_now(),
                )
            )
        ).all()
    )
    return [
        check
        if check.notification_id in open_ids
        else check.model_copy(update={"notification_id": None})
        for check in checks
    ]
