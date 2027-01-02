"""Provider configuration operations shared by HTTP and controller tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, update
from starlette.exceptions import HTTPException

from cognis.api.common import api_exception, slugify
from cognis.api.models import LLMProviderRequest, LLMProviderUpdateRequest
from cognis.core.configuration_dependencies import assert_provider_unreferenced
from cognis.core.executor_resolution import labels_match
from cognis.core.harness_executors import harness_needs_local_inference
from cognis.core.management_access import ManagementActor, check_updated_at
from cognis.core.model_planner import StagedNotices
from cognis.models.executor_inference import executor_local_inference_configured
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.config_masking import keep_masked_values, mask_provider_config
from cognis.providers.llm.credential_policy import (
    ProviderCredentialError,
    require_environment_owner,
)
from cognis.providers.llm.harness_presets import (
    HARNESS_CREDENTIAL_KINDS,
    harness_kind_for_preset,
    uses_chatgpt_sign_in,
    with_default_harness_credential,
    with_default_harness_models,
)
from cognis.providers.llm.message_projection import VALID_MESSAGE_PROJECTION_POLICIES
from cognis.store.local_models import lock_local_model_dispatch_guard
from cognis.store.models import LLMProvider, LocalModelDeployment, LocalModelOperation, User
from cognis.store.queries import (
    create_llm_provider,
    delete_llm_provider,
    get_executor_row,
    get_llm_provider,
    get_visible_llm_provider,
    list_executors,
    update_llm_provider,
)

if TYPE_CHECKING:
    from cognis.core.harness_preparation import HarnessPreparation
    from cognis.core.model_setup import ModelSetup
    from cognis.core.usage.price_publisher import UsagePricePublisher


def credential_refusal(exc: ProviderCredentialError) -> HTTPException:
    """Report a refused or missing provider credential as a caller error."""
    return api_exception(400, exc.code, str(exc))


def require_allowed_credential(owner_email: str, config: dict[str, Any]) -> None:
    """Refuse controller environment credentials for a provider the instance does not own."""
    try:
        require_environment_owner(owner_email, config)
    except ProviderCredentialError as exc:
        raise credential_refusal(exc) from exc


def validate_provider(location: str | None, config: dict[str, Any] | None) -> None:
    """Validate supported protocols and executor selectors at one boundary."""
    if not isinstance(config, dict):
        return
    preset = str(config.get("preset") or "").strip().lower()
    for model in config.get("models", []) or []:
        if not isinstance(model, dict):
            continue
        for field in ("primary_cache_ttl", "auxiliary_cache_ttl"):
            if field in model and model[field] not in ("5m", "1h"):
                raise api_exception(400, "validation_error", f"{field} must be '5m' or '1h'")
    protocol = str(config.get("protocol", "auto")).strip().lower()
    if preset == "anthropic" and protocol not in {"auto", "anthropic_messages", "litellm"}:
        raise api_exception(
            400,
            "validation_error",
            "Anthropic protocol must be 'auto', 'anthropic_messages', or 'litellm'",
        )
    projection = config.get("message_projection_policy")
    if (
        projection is not None
        and str(projection).strip().lower() not in VALID_MESSAGE_PROJECTION_POLICIES
    ):
        raise api_exception(
            400,
            "validation_error",
            f"message_projection_policy must be one of: {', '.join(sorted(VALID_MESSAGE_PROJECTION_POLICIES))}",
        )
    transport = config.get("codex_transport")
    if transport is not None:
        value = str(transport).strip().lower()
        if value not in {"litellm", "direct"}:
            raise api_exception(
                400, "validation_error", "codex_transport must be either 'litellm' or 'direct'"
            )
        if value == "direct" and preset != "chatgpt":
            raise api_exception(
                400,
                "validation_error",
                "Direct Codex transport is only supported for ChatGPT providers",
            )
    if preset == "chatgpt" and location == "executor":
        raise api_exception(
            400,
            "validation_error",
            "ChatGPT OAuth providers must use controller execution location",
        )
    auth = config.get("auth_config")
    if (
        isinstance(auth, dict)
        and preset == "anthropic"
        and str(auth.get("mode", "")).lower() == "oauth"
    ):
        if (
            str(auth.get("provider", "")).lower()
            in {"anthropic", "anthropic_subscription", "claude_subscription"}
            and location == "executor"
        ):
            raise api_exception(
                400,
                "validation_error",
                "Claude subscription OAuth providers must use controller execution location",
            )
        if protocol == "litellm":
            raise api_exception(
                400,
                "validation_error",
                "Claude subscription OAuth requires the native Anthropic Messages protocol",
            )
    if harness_kind_for_preset(preset) is not None:
        _validate_harness_provider(location, config)
    if location != "executor":
        return
    executor_id = config.get("executor_id")
    has_id = isinstance(executor_id, str) and bool(executor_id.strip())
    labels = config.get("executor_labels")
    valid_labels = (
        isinstance(labels, dict)
        and bool(labels)
        and all(
            isinstance(k, str) and bool(k.strip()) and isinstance(v, str) and bool(v.strip())
            for k, v in labels.items()
        )
    )
    if isinstance(labels, dict) and labels and not valid_labels:
        raise api_exception(
            400,
            "validation_error",
            "Executor-routed provider executor_labels must contain only non-empty string keys and values",
        )
    if has_id and valid_labels:
        raise api_exception(
            400,
            "validation_error",
            "Executor-routed providers must choose either executor_id or executor_labels, not both",
        )
    if not has_id and not valid_labels:
        raise api_exception(
            400,
            "validation_error",
            "Executor-routed providers must specify executor_id or executor_labels",
        )


def _validate_harness_provider(location: str | None, config: dict[str, Any]) -> None:
    """A harness provider runs on an executor with a credential Cognis stores or reads."""

    if location != "executor":
        raise api_exception(
            400,
            "validation_error",
            "Claude Code and Codex providers must use executor execution location",
        )
    if config.get("credential_kind") not in HARNESS_CREDENTIAL_KINDS:
        raise api_exception(
            400,
            "validation_error",
            f"credential_kind must be one of: {', '.join(HARNESS_CREDENTIAL_KINDS)}",
        )
    auth = config.get("auth_config")
    if uses_chatgpt_sign_in(config):
        if (
            not isinstance(auth, dict)
            or auth.get("mode") != "oauth"
            or auth.get("provider") != "chatgpt"
        ):
            raise api_exception(
                400,
                "validation_error",
                "A Codex subscription needs auth_config with mode 'oauth' and provider 'chatgpt'",
            )
        return
    name_field = (
        {"secret": "secret_name", "env": "env_var"}.get(str(auth.get("mode")))
        if isinstance(auth, dict)
        else None
    )
    name = auth.get(name_field) if isinstance(auth, dict) and name_field else None
    if not isinstance(name, str) or not name.strip():
        raise api_exception(
            400,
            "validation_error",
            "Claude Code and Codex providers need auth_config with mode 'secret' and"
            " secret_name, or mode 'env' and env_var",
        )


async def validate_executor_eligibility(
    session: Any,
    *,
    location: str | None,
    config: dict[str, Any],
    owner_email: str,
) -> None:
    """Reject selectors that name no authorized executor able to serve the provider.

    Local inference must be on, except for a harness provider on an executor that
    hosts harness sessions without it.
    """
    if location != "executor":
        return
    harness = harness_kind_for_preset(config.get("preset")) is not None

    def usable(row: Any) -> bool:
        if executor_local_inference_configured(row):
            return True
        return (
            harness
            and row.status == "active"
            and row.executor_type == "websocket"
            and not harness_needs_local_inference(row)
        )

    executor_id = config.get("executor_id")
    if isinstance(executor_id, str) and executor_id.strip():
        row = await get_executor_row(
            session, executor_id.strip(), owner_email=owner_email, include_shared=True
        )
        if row is None or not usable(row):
            raise api_exception(
                400,
                "validation_error",
                "Selected executor is unavailable or has local inference disabled",
            )
        return
    selector = config.get("executor_labels")
    if not isinstance(selector, dict):
        return
    rows = await list_executors(session, owner_email=owner_email, include_shared=True)
    if not any(usable(row) and labels_match(row.labels or {}, selector) for row in rows):
        raise api_exception(
            400,
            "validation_error",
            "Executor labels match no active executor with local inference enabled",
        )


async def deployment_ids(session: Any, provider_id: str) -> list[str]:
    """Find declarative deployments that depend on a provider."""
    return list(
        await session.scalars(
            select(LocalModelDeployment.deployment_id).where(
                LocalModelDeployment.provider_id == provider_id
            )
        )
    )


async def guard_local_update(
    session: Any,
    existing: LLMProvider,
    *,
    next_owner_email: str,
    next_location: str,
    next_config: dict[str, Any],
    next_status: str,
) -> None:
    """Keep managed provider routing and referenced deployment targets valid."""
    config = existing.config if isinstance(existing.config, dict) else {}
    routing_changed = (
        next_owner_email != (existing.owner_email or SYSTEM_USER_EMAIL)
        or next_location != existing.location
        or next_status != existing.status
        or any(
            next_config.get(k) != config.get(k)
            for k in ("preset", "executor_id", "executor_labels")
        )
    )
    ids = await deployment_ids(session, existing.provider_id)
    if routing_changed and existing.managed_local_key is not None:
        raise api_exception(
            409,
            "local_model_dependencies",
            "Cognis-managed local provider routing is immutable",
            details={"deployment_ids": ids},
        )
    if not ids or not routing_changed:
        return
    active = await session.scalar(
        select(LocalModelOperation.operation_id)
        .where(
            LocalModelOperation.deployment_id.in_(ids),
            LocalModelOperation.state.in_(["queued", "running", "cancel_requested", "interrupted"]),
        )
        .limit(1)
    )
    if active is not None:
        raise api_exception(
            409,
            "local_model_dependencies",
            "cannot change provider routing while local-model operations are active",
            details={"deployment_ids": ids},
        )
    from cognis.core.local_model_providers import LocalModelProviderResolver
    from cognis.core.local_model_service import resolve_authorized_deployment_executors

    proposed = LLMProvider(
        provider_id=existing.provider_id,
        display_name=existing.display_name,
        location=next_location,
        backend=existing.backend,
        owner_email=next_owner_email,
        config=next_config,
        status=next_status,
    )
    deployments = await session.scalars(
        select(LocalModelDeployment).where(LocalModelDeployment.deployment_id.in_(ids))
    )
    for deployment in deployments:
        shared = deployment.owner_email == SYSTEM_USER_EMAIL
        owner = await session.get(User, deployment.owner_email)
        resolved = await LocalModelProviderResolver().resolve(
            session,
            proposed,
            actor_email=deployment.owner_email,
            actor_role=owner.role if owner else ("admin" if shared else "user"),
            shared=shared,
        )
        host_ids = {row.executor_id for row in resolved.hosts} if resolved else set()
        target_ids = {
            row.executor_id
            for row in await resolve_authorized_deployment_executors(session, deployment)
        }
        if not target_ids or not target_ids.issubset(host_ids):
            raise api_exception(
                409,
                "local_model_dependencies",
                "provider routing would exclude referenced deployment targets",
                details={"deployment_ids": ids},
            )


@dataclass(frozen=True)
class ProviderManagement:
    """Short configuration transactions and post-commit capability invalidation."""

    session_factory: Any
    llm: Any
    usage_price_publisher: UsagePricePublisher | None = None
    harness_preparation: HarnessPreparation | None = None
    model_setup: ModelSetup | None = None

    async def create(
        self, actor: ManagementActor, payload: LLMProviderRequest, *, preview: bool = False
    ) -> Any:
        """Create a provider without taking ownership of another user's resources."""
        actor.require_mutation()
        provider_id = payload.provider_id or slugify(payload.display_name)
        payload = payload.model_copy(
            update={"config": with_default_harness_credential(payload.config, provider_id)}
        )
        validate_provider(payload.location, payload.config)
        payload = payload.model_copy(update={"config": with_default_harness_models(payload.config)})
        if provider_id == "cognis":
            raise api_exception(
                422, "validation_error", "cognis is reserved for named inference routes"
            )
        scope = (
            str(payload.config.get("scope") or payload.config.get("owner_scope") or "")
            .strip()
            .lower()
        )
        if scope in {"shared", "system"}:
            actor.require_admin()
            owner = SYSTEM_USER_EMAIL
        else:
            owner = actor.email
        require_allowed_credential(owner, payload.config)
        async with self.session_factory() as session:
            await lock_local_model_dispatch_guard(session)
            if await get_llm_provider(session, provider_id) is not None:
                raise api_exception(409, "conflict", "LLM provider already exists")
            await validate_executor_eligibility(
                session, location=payload.location, config=payload.config, owner_email=owner
            )
            if preview:
                return {
                    "preview": True,
                    **payload.model_dump(mode="json"),
                    "config": mask_provider_config(payload.config)[0],
                    "provider_id": provider_id,
                }
            row = await create_llm_provider(
                session,
                provider_id=provider_id,
                display_name=payload.display_name,
                location=payload.location,
                backend=payload.backend,
                owner_email=owner,
                config=payload.config,
                status=payload.status,
            )
            if self.usage_price_publisher is not None:
                await self.usage_price_publisher.notify_configuration(session)
            await session.commit()
            await session.refresh(row)
        if self.usage_price_publisher is not None:
            self.usage_price_publisher.wake()
        if self.harness_preparation is not None:
            self.harness_preparation.provider_saved(provider_id)
        if self.model_setup is not None:
            self.model_setup.provider_changed(provider_id)
        return row

    async def update(
        self,
        actor: ManagementActor,
        provider_id: str,
        payload: LLMProviderUpdateRequest,
        *,
        expected_updated_at: str | None = None,
        preview: bool = False,
    ) -> Any:
        """Update an authorized provider under the local-model dispatch write guard."""
        async with self.session_factory() as session:
            await lock_local_model_dispatch_guard(session)
            existing = await get_visible_llm_provider(session, provider_id, actor.email)
            if existing is None:
                raise api_exception(404, "not_found", "LLM provider not found")
            owner = existing.owner_email or SYSTEM_USER_EMAIL
            actor.require_owner(owner)
            check_updated_at(existing, expected_updated_at)
            scope = str(payload.owner_scope or "").strip().lower()
            next_owner = owner
            if scope in {"system", "shared"}:
                actor.require_admin()
                next_owner = SYSTEM_USER_EMAIL
            elif scope == "user":
                next_owner = actor.email
            elif scope:
                raise api_exception(
                    422, "validation_error", f"Unsupported provider owner_scope {scope!r}"
                )
            config = dict(payload.config if payload.config is not None else existing.config or {})
            if payload.config is not None:
                try:
                    config = keep_masked_values(config, dict(existing.config or {}))
                except ValueError as exc:
                    raise api_exception(422, "validation_error", str(exc)) from exc
                config = with_default_harness_credential(config, provider_id)
            if payload.owner_scope is not None:
                config["scope"] = "system" if next_owner == SYSTEM_USER_EMAIL else "user"
            location = payload.location if payload.location is not None else existing.location
            validate_provider(location, config)
            # A stored provider that breaks the rule can still be renamed or disabled.
            if payload.config is not None or next_owner != owner:
                require_allowed_credential(next_owner, config)
            old = existing.config or {}
            # A harness executor may not be able to serve local models.
            left_harness = (
                harness_kind_for_preset(old.get("preset")) is not None
                and harness_kind_for_preset(config.get("preset")) is None
            )
            if (
                location != existing.location
                or left_harness
                or any(config.get(k) != old.get(k) for k in ("executor_id", "executor_labels"))
            ):
                await validate_executor_eligibility(
                    session, location=location, config=config, owner_email=next_owner
                )
            await guard_local_update(
                session,
                existing,
                next_owner_email=next_owner,
                next_location=location,
                next_config=config,
                next_status=payload.status if payload.status is not None else existing.status,
            )
            if preview:
                return {
                    "preview": True,
                    "provider_id": provider_id,
                    "changes": {
                        **payload.model_dump(exclude_unset=True),
                        **(
                            {"config": mask_provider_config(payload.config)[0]}
                            if payload.config is not None
                            else {}
                        ),
                    },
                    "config": mask_provider_config(config)[0],
                }
            await update_llm_provider(
                session,
                provider_id,
                display_name=payload.display_name,
                location=payload.location,
                backend=payload.backend,
                owner_email=next_owner,
                config=config,
                status=payload.status,
            )
            row = await get_llm_provider(session, provider_id)
            if self.usage_price_publisher is not None:
                await self.usage_price_publisher.notify_configuration(session)
            await session.commit()
        if self.usage_price_publisher is not None:
            self.usage_price_publisher.wake()
        invalidate = getattr(self.llm, "invalidate_runtime_capability_cache_for_provider", None)
        if not callable(invalidate):
            invalidate = getattr(self.llm, "invalidate_json_mode_cache_for_provider", None)
        if callable(invalidate):
            invalidate(provider_id)
        if self.harness_preparation is not None:
            self.harness_preparation.provider_saved(provider_id)
        if self.model_setup is not None:
            self.model_setup.provider_changed(provider_id)
        return row

    async def delete(
        self,
        actor: ManagementActor,
        provider_id: str,
        *,
        expected_updated_at: str | None = None,
        preview: bool = False,
    ) -> dict[str, Any]:
        """Delete only an unreferenced provider."""
        async with self.session_factory() as session:
            await lock_local_model_dispatch_guard(session)
            row = await get_visible_llm_provider(session, provider_id, actor.email)
            if row is None:
                raise api_exception(404, "not_found", "LLM provider not found")
            actor.require_owner(row.owner_email)
            check_updated_at(row, expected_updated_at)
            # Lock order: the provider row, then (through the delete's cascade) its
            # discovery state, the order model discovery uses too.
            await session.execute(
                select(LLMProvider.provider_id)
                .where(LLMProvider.provider_id == provider_id)
                .with_for_update()
            )
            ids = await deployment_ids(session, provider_id)
            if ids:
                raise api_exception(
                    409,
                    "local_model_dependencies",
                    "cannot delete a provider referenced by local-model deployments",
                    details={"deployment_ids": ids},
                )
            notices = StagedNotices()
            if self.model_setup is not None:
                # Grades and automatic roles move off the provider in the same
                # transaction; what a person pinned to it still blocks the delete.
                _, notices = await self.model_setup.planner.reconcile_in(
                    session, exclude_provider=provider_id
                )
            await assert_provider_unreferenced(session, provider_id)
            if preview:
                await session.rollback()
                return {"preview": True, "provider_id": provider_id, "deleted": False}
            ok = await delete_llm_provider(session, provider_id)
            if self.usage_price_publisher is not None:
                await self.usage_price_publisher.notify_configuration(session)
            await session.commit()
        if self.usage_price_publisher is not None:
            self.usage_price_publisher.wake()
        if self.model_setup is not None:
            await self.model_setup.planner.publish(notices)
        return {"ok": ok}

    async def set_default(
        self,
        actor: ManagementActor,
        provider_id: str,
        *,
        expected_updated_at: str | None = None,
        preview: bool = False,
    ) -> dict[str, Any]:
        """Atomically replace the default in the target owner's scope."""
        async with self.session_factory() as session:
            await lock_local_model_dispatch_guard(session)
            row = await get_visible_llm_provider(session, provider_id, actor.email)
            if row is None:
                raise api_exception(404, "not_found", "LLM provider not found")
            actor.require_owner(row.owner_email)
            check_updated_at(row, expected_updated_at)
            if preview:
                return {"preview": True, "provider_id": provider_id, "is_default": True}
            await session.execute(
                update(LLMProvider)
                .where(LLMProvider.owner_email == row.owner_email)
                .values(is_default=False)
            )
            row.is_default = True
            await session.commit()
        return {"ok": True, "provider_id": provider_id}
