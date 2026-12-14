"""The recorded Store UI fixture must match the backend wire models exactly.

Regenerate it after an intended API change with
``COGNIS_UPDATE_STORE_FIXTURE=1 uv run pytest tests/unit/test_store_ui_fixtures.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx

from cognis.api.authentication import AuthenticatedUser
from cognis.api.package_models import StoreCatalog, StoreProduct
from cognis.core.packages.service import seed_bundled_packages
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_official_store import (
    PACKAGE,
    FixtureStore,
    replica,
    rest,
    store,  # noqa: F401  (pytest fixture)
    store_on,
)
from tests.unit.test_store_routes import (
    instance_payload,
    seed_instance_packages,
    seed_store_configurations,
    store_client,
    store_payload,
)

FIXTURE = Path(__file__).resolve().parents[2] / "ui" / "e2e" / "fixtures" / "store-api.json"


def test_recorded_store_responses_match_api_models() -> None:
    recorded = json.loads(FIXTURE.read_text())
    for key, model in (
        ("catalog", StoreCatalog),
        ("product", StoreProduct),
        ("instance_catalog", StoreCatalog),
        ("official_catalog", StoreCatalog),
        ("official_unreachable_catalog", StoreCatalog),
    ):
        assert model.model_validate(recorded[key]).model_dump(mode="json") == recorded[key]
    for product in (*recorded["instance_products"], *recorded["official_products"]):
        assert StoreProduct.model_validate(product).model_dump(mode="json") == product


BLOCKED = "acme.ledger"


async def official_payload(tmp_path: Path, fixture: FixtureStore) -> dict[str, Any]:
    """What Cognis Store adds: a skill to get, an app that needs a newer Cognis, a bundled
    app that comes with a later Cognis, and the same catalog when the store is unreachable."""
    async with store_on(tmp_path, "sqlite") as env:
        async with env.factory() as db:
            await seed_bundled_packages(db)
            await db.commit()
        released = fixture.add("1.0.0", released_at="2026-12-18")
        fixture.packages.append(
            {
                "id": BLOCKED,
                "publisher": "acme",
                "kind": "app",
                "versions": [
                    {
                        **released,
                        "version": "2.0.0",
                        "name": "Ledger",
                        "description_md": "Ledger",
                        "notes_md": "Ledger 2.0.0.",
                        "requires_cognis": "99.0.0",
                        "released_at": "2026-12-19",
                        "store": {**released["store"], "tagline": "Keep your accounts"},
                    }
                ],
            }
        )
        fixture.packages.append(
            {
                "id": "cognis.journal",
                "publisher": "cognis",
                "bundled": True,
                "kind": "app",
                "versions": [
                    {**released, "version": "9.0.0", "requires_cognis": "99.0.0", "archive": None}
                ],
            }
        )
        # The rotating hero: two store apps, and the bundled one the catalog leaves out.
        fixture.featured = {"hero": BLOCKED, "heroes": [BLOCKED, PACKAGE, "cognis.journal"]}
        async with replica(env, fixture) as packages, rest(packages, OWNER) as client:
            responses = {
                "official_catalog": await client.get("/api/v1/store/catalog"),
                "get": await client.get(f"/api/v1/store/packages/{PACKAGE}"),
                "blocked": await client.get(f"/api/v1/store/packages/{BLOCKED}"),
            }
        fixture.override["/v1/index.json"] = httpx.Response(503)
        async with replica(env, fixture) as packages, rest(packages, OWNER) as client:
            responses["official_unreachable_catalog"] = await client.get("/api/v1/store/catalog")
    for response in responses.values():
        response.raise_for_status()
    return {
        "official_catalog": responses["official_catalog"].json(),
        "official_products": [responses["get"].json(), responses["blocked"].json()],
        "official_unreachable_catalog": responses["official_unreachable_catalog"].json(),
    }


async def test_recorded_store_responses_match_live_routes(
    tmp_path: Path,
    store: FixtureStore,  # noqa: F811
) -> None:
    recorded = json.loads(FIXTURE.read_text())
    for name in ("bundled", "instance"):
        (tmp_path / name).mkdir()
    async with package_env(tmp_path / "bundled") as env:
        await seed_store_configurations(env)
        async with store_client(env, AuthenticatedUser(OWNER, "user")) as client:
            live = await store_payload(client)
    async with package_env(tmp_path / "instance") as env:
        await seed_instance_packages(env, tmp_path / "instance")
        async with store_client(env, AuthenticatedUser(OWNER, "user")) as client:
            live |= await instance_payload(client)
    (tmp_path / "official").mkdir()
    live |= await official_payload(tmp_path / "official", store)
    if os.environ.get("COGNIS_UPDATE_STORE_FIXTURE") == "1":
        FIXTURE.write_text(json.dumps(live, indent=2) + "\n")
    else:
        assert live == recorded
