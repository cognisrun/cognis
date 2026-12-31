"""Fast witness for the native registration boundary reached by real app startup."""

from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

from cognis.api.routes.auth import me, router
from cognis.store.models import Base, User
from cognis.tools.builtin.workflow import QUERY_USAGE_TOOL
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.e2e.usage_checkpoint.seed import MEMBER


def test_query_usage_registers_with_the_real_native_registry() -> None:
    """The usage tool must not prevent an ordinary in-process executor from starting."""
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=QUERY_USAGE_TOOL))
    assert registry.get("query_usage") is not None


@pytest.mark.asyncio
async def test_auth_me_producer_returns_flat_identity_for_the_browser_contract() -> None:
    """Exercise the actual producer; browser acceptance supplies real authentication."""
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        user = User(email=MEMBER, name="Usage browser member", role="user", is_active=True)
        session.add(user)
        await session.commit()
    app = SimpleNamespace(state=SimpleNamespace(session_factory=sessions))
    request = Request({"type": "http", "app": app, "state": {"user": user}})
    route = next(route for route in router.routes if route.path == "/api/auth/me")
    assert route.endpoint is me
    response = (await me(request)).model_dump()
    await engine.dispose()
    identity = {"email": MEMBER, "name": "Usage browser member", "role": "user", "avatar_url": None}
    assert {name: response[name] for name in identity} == identity
    assert "user" not in response
