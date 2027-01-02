"""The application closes its memory clients on every exit, also a failed startup."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

import cognis.api.app as app_module
from cognis.config import load_config
from cognis.providers.memory.mnemory import MnemoryProvider


@pytest.mark.asyncio
async def test_startup_failure_after_provider_construction_closes_memory_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = replace(
        load_config(),
        data_dir=tmp_path,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
        jwt_private_key_path=tmp_path / "keys" / "private.pem",
        jwt_public_key_path=tmp_path / "keys" / "public.pem",
        secrets_key_path=tmp_path / "secrets.key",
        vapid_private_key_path=tmp_path / "keys" / "vapid.pem",
        artifact_path=tmp_path / "artifacts",
        redis_url="",
        mnemory_url="http://mnemory.invalid",
        serve_ui=False,
        require_external_crypto=False,
        runtime_mode="simple",
    )
    monkeypatch.setattr(app_module, "load_config", lambda: config)
    real_bootstrap = app_module.bootstrap_runtime
    real_factory = app_module.build_provider_registry
    constructed: dict[str, object] = {}

    class StartupInterrupted(RuntimeError):
        pass

    async def bootstrap(*args, **kwargs):
        result = await real_bootstrap(*args, **kwargs)
        constructed["engine"] = result[1]
        return result

    def factory(*args, **kwargs):
        providers = real_factory(*args, **kwargs)
        constructed["providers"] = providers

        async def interrupt(**_kwargs):
            raise StartupInterrupted

        monkeypatch.setattr(providers.executor.websocket, "configure_cluster", interrupt)
        return providers

    monkeypatch.setattr(app_module, "bootstrap_runtime", bootstrap)
    monkeypatch.setattr(app_module, "build_provider_registry", factory)
    application = app_module.create_app()
    try:
        with pytest.raises(StartupInterrupted):
            async with application.router.lifespan_context(application):
                pytest.fail("The startup interruption must propagate")
        mnemory = constructed["providers"].memory.provider("mnemory")  # type: ignore[attr-defined]
        assert isinstance(mnemory, MnemoryProvider)
        assert mnemory.client.is_closed
    finally:
        if "providers" in constructed:
            await constructed["providers"].llm.aclose()  # type: ignore[attr-defined]
        if "engine" in constructed:
            await constructed["engine"].dispose()  # type: ignore[attr-defined]
