"""The Cognis Store client end to end against a fixture store (C acceptance).

The fixture store is an ``httpx.MockTransport`` that serves a signed index,
archives packed with the B1 packer from a synthetic package, and media. It signs
with a key generated per test, patched in as the only pinned key. Index entries
carry what the store's CI computes: the validator's capabilities and
``executable``. Every test runs on SQLite and, with ``COGNIS_TEST_POSTGRES_URL``,
on PostgreSQL.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import io
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import FastAPI, Request, Response
from PIL import Image
from starlette.middleware.base import RequestResponseEndpoint

from cognis.api.authentication import AuthenticatedUser
from cognis.api.package_models import PackagePlanRequest
from cognis.api.routes.store import router
from cognis.core.packages import releases, store_client, store_keys
from cognis.core.packages import validate as validate_module
from cognis.core.packages.audiences import ExpectedAudience
from cognis.core.packages.catalog import StoreCatalogService
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageRuntime, PackageService, seed_bundled_packages
from cognis.core.packages.store_client import (
    INDEX_STATE_KEY,
    OfficialStoreClient,
    StoreTransport,
    StoreUnavailable,
)
from cognis.core.packages.tool_handler import build_package_tool_handlers
from cognis.core.packages.validate import validate_archive
from cognis.core.workflow_step_scope import AGENT_COMPOSED
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.models import (
    PackageAudienceRow,
    PackageVersionRow,
    Setting,
)
from cognis.store.queries import upsert_user_ui_state
from tests.unit.instance_package_fixtures import notes_release
from tests.unit.package_env import (
    ATLAS,
    OTHER,
    OWNER,
    VIEWER,
    PackageEnv,
    package_env,
    set_store_enabled,
)

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])

STORE = "/api/v1/store"
PACKAGE = "acme.notes"
SKILL = "pkg.acme.notes.notes"
ARCHIVE = f"/v1/packages/{PACKAGE}/" + "{}.cognispkg"
MEDIA = f"/v1/media/{PACKAGE}/" + "{}/icon.svg"
AVATAR_PATH = "/v1/publishers/acme/avatar.png"
ICON = b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M1 1L4 4"/></svg>'
T1 = datetime(2026, 12, 20, 10, tzinfo=UTC)
OWNER_CHAT = SimpleNamespace(runtime_metadata={"agent_creation_origin": "owner_delegated"})


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def png(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buffer, "PNG")
    return buffer.getvalue()


class HookedSessions:
    """A store client's database sessions; ``then`` runs once, after the next one closes."""

    def __init__(self, factory: Any) -> None:
        self._factory = factory
        self._then: Callable[[], Awaitable[None]] | None = None

    def then(self, action: Callable[[], Awaitable[None]]) -> None:
        self._then = action

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[Any]:
        async with self._factory() as db:
            yield db
        action, self._then = self._then, None
        if action is not None:
            await action()


class _WireStream(httpx.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self._body = body

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self._body), 64 * 1024):
            yield self._body[start : start + 64 * 1024]


@dataclass
class FixtureStore:
    """A store.cognis.run stand-in; ``requests`` records every path asked for."""

    root: Path
    key: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    key_id: str = "test-2026"
    generated_at: datetime = T1
    packages: list[dict[str, Any]] = field(default_factory=list)
    files: dict[str, bytes] = field(default_factory=dict)
    override: dict[str, httpx.Response] = field(default_factory=dict)
    requests: list[str] = field(default_factory=list)
    summary: str = "Example notes"
    signing_key: Ed25519PrivateKey | None = None
    signing_key_id: str | None = None
    always_304: bool = False
    gzip_index: bool = False
    avatar: bytes = field(default_factory=lambda: png(256, 256))
    avatar_listed: bool = True
    featured: dict[str, Any] = field(default_factory=lambda: {"hero": PACKAGE})

    def __post_init__(self) -> None:
        self.files[AVATAR_PATH] = self.avatar

    def add(
        self,
        version: str,
        *,
        released_at: str = "2026-12-18",
        requires_cognis: str | None = None,
        **package: Any,
    ) -> dict[str, Any]:
        """Pack a release, list it first (newest) and serve its archive and icon."""
        data = notes_release(self.root, version, package_id=PACKAGE, publisher="acme", **package)
        report = validate_archive(data)
        assert report.ok, report.errors
        entry: dict[str, Any] = {
            "version": version,
            "released_at": released_at,
            "requires_cognis": requires_cognis,
            "archive": {"sha256": sha(data), "size": len(data)},
            "name": "Notes",
            "summary": self.summary,
            "store": {"tagline": "Take a note", "category": "productivity", "icon": "icon.svg"},
            "media": {
                "icon.svg": {"sha256": sha(ICON), "size": len(ICON), "mime": "image/svg+xml"}
            },
            "description_md": "Notes",
            "notes_md": f"Notes {version}.",
            "license": "MIT",
            "executable": report.executable,
            "capabilities": [item.model_dump(mode="json") for item in report.capabilities],
        }
        self.files[ARCHIVE.format(version)] = data
        self.files[MEDIA.format(version)] = ICON
        listed = next((item for item in self.packages if item["id"] == PACKAGE), None)
        if listed is None:
            listed = {"id": PACKAGE, "publisher": "acme", "kind": "skill", "versions": []}
            self.packages.append(listed)
        listed["versions"].insert(0, entry)
        return entry

    def entry(self, version: str) -> dict[str, Any]:
        listed = next(item for item in self.packages if item["id"] == PACKAGE)
        return next(item for item in listed["versions"] if item["version"] == version)

    def index_bytes(self) -> bytes:
        for listed in self.packages:
            for entry in listed.get("versions", []):
                entry["summary"] = self.summary
        return json.dumps(
            {
                "format": 1,
                "generated_at": self.generated_at.isoformat().replace("+00:00", "Z"),
                "publishers": {"acme": self.publisher()},
                "featured": self.featured,
                "packages": self.packages,
            }
        ).encode()

    def publisher(self) -> dict[str, Any]:
        entry: dict[str, Any] = {"name": "Acme", "verified": True}
        if self.avatar_listed:
            entry |= {
                "github": {"login": "acme-dev", "url": "https://github.com/acme-dev"},
                "bio": "Makes small, careful apps.",
                "avatar": {
                    "sha256": sha(self.avatar),
                    "size": len(self.avatar),
                    "mime": "image/png",
                },
            }
        return entry

    def signature(self, body: bytes) -> bytes:
        key = self.signing_key or self.key
        signature = base64.b64encode(key.sign(body)).decode()
        return json.dumps(
            {
                "format": 1,
                "signatures": [{"key_id": self.signing_key_id or self.key_id, "sig": signature}],
            }
        ).encode()

    def handler(self, request: httpx.Request) -> httpx.Response:
        response = self._respond(request)
        body, headers = response.content, dict(response.headers)
        if self.gzip_index and request.url.path == "/v1/index.json":
            body = gzip.compress(body)
            headers.update({"Content-Encoding": "gzip", "Content-Length": str(len(body))})
        # Served as a network body (not pre-read), as a real store connection would be.
        return httpx.Response(response.status_code, headers=headers, stream=_WireStream(body))

    def _respond(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(path)
        if path in self.override:
            return self.override[path]
        if path == "/v1/index.json":
            body = self.index_bytes()
            etag = f'"{sha(body)[:16]}"'
            if self.always_304 or request.headers.get("if-none-match") == etag:
                return httpx.Response(304)
            return httpx.Response(200, content=body, headers={"ETag": etag})
        if path == "/v1/index.json.sig":
            return httpx.Response(200, content=self.signature(self.index_bytes()))
        if path in self.files:
            return httpx.Response(200, content=self.files[path])
        return httpx.Response(404)

    def archive_requests(self) -> list[str]:
        return [path for path in self.requests if path.endswith(".cognispkg")]


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FixtureStore:
    fixture = FixtureStore(tmp_path / "store")
    public = fixture.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    monkeypatch.setattr(
        store_keys, "OFFICIAL_STORE_KEYS", {fixture.key_id: base64.b64encode(public).decode()}
    )
    releases._cache.clear()
    return fixture


@asynccontextmanager
async def replica(env: PackageEnv, fixture: FixtureStore) -> AsyncIterator[PackageService]:
    """One controller replica: its own store client and cache, the shared database."""
    client = OfficialStoreClient(
        env.factory, StoreTransport(env.factory, httpx.MockTransport(fixture.handler))
    )
    try:
        yield PackageService(
            PackageRuntime(env.factory, env.store, client, controller_owner_id="controller:t")
        )
    finally:
        await client.aclose()


@asynccontextmanager
async def rest(packages: PackageService, email: str, role: str = "user") -> AsyncIterator[Any]:
    app = FastAPI()
    app.include_router(router)
    app.state.package_service = packages
    app.state.store_catalog_service = StoreCatalogService(packages)

    @app.middleware("http")
    async def authenticate(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.user = AuthenticatedUser(email, role)
        return await call_next(request)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        yield client


@asynccontextmanager
async def store_on(tmp_path: Path, backend: str) -> AsyncIterator[PackageEnv]:
    async with package_env(tmp_path, backend) as env:
        await set_store_enabled(env, True)
        yield env


async def error(call: Any) -> tuple[int, str]:
    with pytest.raises(PackageError) as caught:
        await call
    return caught.value.status, caught.value.code


async def store_rows(env: PackageEnv) -> list[tuple[str, str]]:
    async with env.factory() as db:
        rows = await db.execute(
            sa.select(PackageVersionRow.package_id, PackageVersionRow.version).where(
                PackageVersionRow.source == "store"
            )
        )
        return sorted((str(a), str(b)) for a, b in rows.all())


async def audiences(env: PackageEnv) -> list[tuple[str, str, str | None]]:
    async with env.factory() as db:
        rows = await db.scalars(
            sa.select(PackageAudienceRow).where(PackageAudienceRow.removed_at.is_(None))
        )
        return sorted((row.audience_type, row.version, row.pending_version) for row in rows)


async def test_product_page_links_the_source_code_the_index_names(
    tmp_path: Path, store: FixtureStore
) -> None:
    async with store_on(tmp_path, "sqlite") as env:
        store.add("1.0.0")["store"]["source"] = "https://example.org/apps/notes"
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            product = (await client.get(f"{STORE}/packages/{PACKAGE}")).json()
    assert product["information"]["source_code"] == "https://example.org/apps/notes"
    assert product["information"]["homepage"] is None


async def get(packages: PackageService, version: str, **kwargs: Any) -> PackageAudienceRow:
    return await packages.store.install(OWNER, PACKAGE, version, "user", **kwargs)


@BACKENDS
async def test_list_show_install_set_up_and_accept_a_grown_update(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        first = store.add("1.0.0")
        digest = first["archive"]["sha256"]
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            catalog = (await client.get(f"{STORE}/catalog")).json()
            assert catalog["store_status"] == "ok"
            assert catalog["new_on_store"] == [PACKAGE]
            assert catalog["featured"]["package_id"] == PACKAGE
            (listing,) = [item for item in catalog["listings"] if item["source"] == "store"]
            assert listing["package_id"] == PACKAGE
            assert listing["kind"] == "skill"
            assert listing["publisher"] == {
                "id": "acme",
                "name": "Acme",
                "verified": True,
                "avatar_url": f"{STORE}/media/publisher/acme",
                "github_url": "https://github.com/acme-dev",
                "bio": "Makes small, careful apps.",
            }
            assert listing["icon_url"] == f"{STORE}/media/store/{PACKAGE}/1.0.0/icon.svg"
            assert listing["install_blocked"] is None

            product = (await client.get(f"{STORE}/packages/{PACKAGE}")).json()
            assert product["information"]["source_label"] == "Cognis Store"
            assert product["information"]["size_bytes"] == first["archive"]["size"]
            assert [(v["version"], v["release_digest"]) for v in product["versions"]] == [
                ("1.0.0", digest)
            ]
            assert {"type": "user", "id": None} in product["can_install"]

            media = await client.get(listing["icon_url"])
            assert media.status_code == 200
            assert media.headers["content-type"] == "image/svg+xml"
            assert media.headers["content-security-policy"] == "sandbox"
            assert media.headers["cache-control"] == "private, max-age=3600"
            # Browsing never downloads an archive.
            assert store.archive_requests() == []

            response = await client.post(
                f"{STORE}/packages/{PACKAGE}/install",
                json={"version": "1.0.0", "audience": {"type": "user"}, "release_digest": digest},
            )
            assert response.status_code == 200, response.text
            assert response.json()["got"] == {"version": "1.0.0", "pending_version": None}
            assert store.archive_requests() == [ARCHIVE.format("1.0.0")]
            async with env.factory() as db:
                row = await db.get(PackageVersionRow, (PACKAGE, "1.0.0"))
            assert row is not None
            assert (row.source, row.published_by, row.visibility, row.release_digest) == (
                "store",
                None,
                "everyone",
                digest,
            )

            plan = await packages.create_plan(
                OWNER,
                PackagePlanRequest.model_validate(
                    {"package_id": PACKAGE, "action": "configure", "config": {"agent_id": ATLAS}}
                ),
            )
            assert plan.package_version == "1.0.0"
            assert (await packages.apply_plan(OWNER, plan.plan_id, plan.plan_hash)).status == (
                "applied"
            )

        # A newer generation offers 1.1.0, which runs programs: the OK is needed.
        store.add("1.1.0", hosts=["api.example.org"])
        store.generated_at = T1 + timedelta(hours=1)
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            product = (await client.get(f"{STORE}/packages/{PACKAGE}")).json()
            assert product["update_available"] is True
            (mine,) = product["audiences"]
            assert mine["update"]["to_version"] == "1.1.0"
            assert mine["update"]["needs_ok"] is True
            response = await client.post(
                f"{STORE}/packages/{PACKAGE}/update", json={"version": "1.1.0"}
            )
            assert response.status_code == 200, response.text
            assert [c["outcome"] for c in response.json()["changes"]] == ["pending"]
            response = await client.post(
                f"{STORE}/packages/{PACKAGE}/update",
                json={
                    "version": "1.1.0",
                    "accept": True,
                    "expected": [{"audience": {"type": "user"}, "from_version": "1.0.0"}],
                },
            )
            assert response.status_code == 200, response.text
            assert [c["outcome"] for c in response.json()["changes"]] == ["accepted"]
        assert await audiences(env) == [("user", "1.1.0", None)]
        assert await store_rows(env) == [(PACKAGE, "1.0.0"), (PACKAGE, "1.1.0")]


@BACKENDS
async def test_a_refused_index_lists_nothing_from_the_store_and_writes_nothing(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    other_key = Ed25519PrivateKey.generate()
    cases: dict[str, Any] = {
        "bad_signature": lambda: setattr(store, "signing_key", other_key),
        "unknown_key": lambda: setattr(store, "signing_key_id", "retired-2025"),
        "redirect": lambda: store.override.__setitem__(
            "/v1/index.json",
            httpx.Response(302, headers={"Location": "https://store.example.org/v1/index.json"}),
        ),
        "oversize_index": lambda: store.override.__setitem__(
            "/v1/index.json", httpx.Response(200, content=b" " * (5 * 1024**2 + 1))
        ),
        "not_modified_without_cache": lambda: setattr(store, "always_304", True),
        "compressed": lambda: setattr(store, "gzip_index", True),
    }
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        for name, arrange in cases.items():
            store.signing_key, store.signing_key_id = None, None
            store.always_304, store.gzip_index = False, False
            store.override.clear()
            arrange()
            async with replica(env, store) as packages:
                catalog = await StoreCatalogService(packages).catalog(OWNER)
                assert catalog.store_status == "unreachable", name
                assert [item for item in catalog.listings if item.source == "store"] == [], name
                assert await error(get(packages, "1.0.0")) == (409, "store_unavailable"), name
        async with env.factory() as db:
            assert await db.get(Setting, INDEX_STATE_KEY) is None
        assert store.archive_requests() == []
        assert await store_rows(env) == []
        assert await audiences(env) == []


@BACKENDS
async def test_rollback_is_refused_after_a_restart_and_on_another_replica(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        store.generated_at = T1 + timedelta(hours=2)
        async with replica(env, store) as packages:
            await packages.store.official_store.index()

        # A fresh client on the same database: a restart, or another replica.
        store.generated_at = T1
        async with replica(env, store) as packages:
            with pytest.raises(StoreUnavailable) as caught:
                await packages.store.official_store.index()
            assert caught.value.reason == "rollback"

        # The same generation with other bytes.
        store.generated_at = T1 + timedelta(hours=2)
        store.summary = "Changed notes"
        async with replica(env, store) as packages:
            with pytest.raises(StoreUnavailable) as caught:
                await packages.store.official_store.index()
            assert caught.value.reason == "generation_reused"

        # A newer generation is accepted and becomes the floor.
        store.generated_at = T1 + timedelta(hours=3)
        async with replica(env, store) as packages:
            await packages.store.official_store.index()
        async with env.factory() as db:
            state = await db.get(Setting, INDEX_STATE_KEY)
        assert state is not None
        assert datetime.fromisoformat(state.value["generated_at"]) == T1 + timedelta(hours=3)
        assert store.archive_requests() == []


@BACKENDS
async def test_an_unchanged_index_is_revalidated_with_its_etag(
    tmp_path: Path, backend: str, store: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        monkeypatch.setattr(store_client, "INDEX_TTL_SECONDS", 0.0)
        async with replica(env, store) as packages:
            await packages.store.official_store.index()
            store.requests.clear()
            index = await packages.store.official_store.index()
        assert index.package(PACKAGE) is not None
        # A 304 reuses the verified body and signature: no new signature fetch.
        assert store.requests == ["/v1/index.json"]


@BACKENDS
async def test_a_warm_replica_follows_a_newer_generation_another_replica_accepted(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as first:
            await first.store.official_store.index()
            # Another replica accepts a generation that delists 1.0.0.
            store.add("1.1.0")
            listed = next(item for item in store.packages if item["id"] == PACKAGE)
            listed["versions"] = [store.entry("1.1.0")]
            store.generated_at = T1 + timedelta(hours=1)
            async with replica(env, store) as second:
                await second.store.official_store.index()
            assert await error(get(first, "1.0.0")) == (409, "not_offered")
        assert store.archive_requests() == []
        assert await store_rows(env) == []


@BACKENDS
async def test_a_request_that_waited_for_a_refresh_does_not_serve_a_superseded_index(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as first:
            await first.store.official_store.index()

        released = asyncio.Event()
        asked = asyncio.Event()

        async def held(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/index.json" and not released.is_set():
                asked.set()
                await released.wait()
            return store.handler(request)

        sessions = HookedSessions(env.factory)
        client = OfficialStoreClient(
            sessions, StoreTransport(env.factory, httpx.MockTransport(held))
        )
        try:
            # One request refreshes the index and holds the replica's refresh lock.
            refresh = asyncio.create_task(client.index())
            await asked.wait()
            # A second request reads the shared floor, then waits for that lock.
            floor_read = asyncio.Event()

            async def read() -> None:
                floor_read.set()

            sessions.then(read)
            waiting = asyncio.create_task(client.index())
            await floor_read.wait()

            async def advance() -> None:
                # Right after the refresh accepted its index, another replica accepts a
                # newer generation that delists 1.0.0.
                store.add("1.1.0")
                listed = next(item for item in store.packages if item["id"] == PACKAGE)
                listed["versions"] = [store.entry("1.1.0")]
                store.generated_at = T1 + timedelta(hours=1)
                async with replica(env, store) as second:
                    await second.store.official_store.index()

            sessions.then(advance)
            released.set()
            refreshed = await refresh
            index = await waiting
        finally:
            await client.aclose()
        assert refreshed.generated_at == T1
        assert index.generated_at == T1 + timedelta(hours=1)
        package = index.package(PACKAGE)
        assert package is not None and package.version("1.0.0") is None


@BACKENDS
async def test_a_signed_index_that_does_not_parse_leaves_the_floor_alone(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages:
            await packages.store.official_store.index()
        store.generated_at = T1 + timedelta(hours=1)
        store.entry("1.0.0")["version"] = "not-a-version"
        async with replica(env, store) as packages:
            with pytest.raises(StoreUnavailable) as caught:
                await packages.store.official_store.index()
            assert caught.value.reason == "invalid_index"
        # The corrected index of that generation is still accepted.
        store.entry("not-a-version")["version"] = "1.0.0"
        async with replica(env, store) as packages:
            await packages.store.official_store.index()
        async with env.factory() as db:
            state = await db.get(Setting, INDEX_STATE_KEY)
        assert state is not None
        assert datetime.fromisoformat(state.value["generated_at"]) == T1 + timedelta(hours=1)


@BACKENDS
async def test_a_fetched_release_is_reused_only_while_the_index_still_describes_it(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0", hosts=["api.example.org"])
        async with replica(env, store) as packages:
            await get(packages, "1.0.0")
        # Same archive, but the next generation lists fewer capabilities for it.
        store.entry("1.0.0")["capabilities"] = store.entry("1.0.0")["capabilities"][:1]
        store.generated_at = T1 + timedelta(hours=1)
        async with replica(env, store) as packages:
            assert await error(packages.store.install(OTHER, PACKAGE, "1.0.0", "user")) == (
                409,
                "store_mismatch",
            )
        assert store.archive_requests() == [ARCHIVE.format("1.0.0")]
        assert await audiences(env) == [("user", "1.0.0", None)]


@BACKENDS
async def test_a_store_release_this_cognis_no_longer_accepts_is_refused_plainly(
    tmp_path: Path, backend: str, store: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with store_on(tmp_path, backend) as env:
        # Listed by a store whose checks were older: it shows the person's files with a
        # label that is not the app's own.
        table = {
            "type": "data_table",
            "row_key": "name",
            "rows": [{"name": "Ann"}],
            "columns": [{"key": "photo", "format": "image", "image_purpose": "family_photo"}],
        }
        with monkeypatch.context() as older:
            older.setattr(validate_module, "_check_literal_ids", lambda *args: None)
            store.add("1.0.0", config_actions=True, blocks=[table])
        async with replica(env, store) as packages:
            with pytest.raises(PackageError) as refused:
                await get(packages, "1.0.0")
        assert (refused.value.status, refused.value.code) == (422, "validation_failed")
        assert refused.value.message == (
            "This version of the app can't be used with this Cognis. "
            "Ask its publisher for a newer version."
        )
        issues = [item["message"] for item in refused.value.details["report"]["errors"]]
        assert any("'family_photo'" in message for message in issues), issues
        assert await store_rows(env) == []


@BACKENDS
async def test_a_delisted_pending_version_offers_no_update(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages:
            await get(packages, "1.0.0")
        store.add("1.1.0", hosts=["api.example.org"])
        store.generated_at = T1 + timedelta(hours=1)
        async with replica(env, store) as packages:
            (change,) = await packages.store.update(OWNER, PACKAGE, "1.1.0")
            assert change.outcome == "pending"
        listed = next(item for item in store.packages if item["id"] == PACKAGE)
        listed["versions"] = [store.entry("1.0.0")]
        store.generated_at = T1 + timedelta(hours=2)
        async with replica(env, store) as packages:
            catalog = await StoreCatalogService(packages).catalog(OWNER)
            (listing,) = [item for item in catalog.listings if item.package_id == PACKAGE]
            assert listing.update_available is False
            store.requests.clear()
            assert await error(
                packages.store.update(
                    OWNER,
                    PACKAGE,
                    "1.2.0",
                    accept=True,
                    agent_id=None,
                )
            ) == (409, "pending_changed")
            # Nothing waits for 1.2.0 and it was never fetched: the store is not asked.
            assert store.requests == []
            # 1.1.0 waits and was fetched, but the store no longer offers it.
            assert await error(
                packages.store.update(
                    OWNER,
                    PACKAGE,
                    "1.1.0",
                    accept=True,
                    expected=[ExpectedAudience("user", None, "1.0.0")],
                )
            ) == (409, "not_offered")
        assert await audiences(env) == [("user", "1.0.0", "1.1.0")]


@BACKENDS
async def test_an_accept_that_matches_no_waiting_update_never_contacts_the_store(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages:
            await get(packages, "1.0.0")
        store.add("1.1.0", hosts=["api.example.org"])
        store.generated_at = T1 + timedelta(hours=1)
        reviewed = [ExpectedAudience("user", None, "1.0.0")]
        # Each replica starts cold: an offer check would have to fetch the index.
        async with replica(env, store) as packages:
            store.requests.clear()
            # Nothing waits yet; another person manages no audience of the app at all.
            for actor in (OWNER, OTHER):
                assert await error(
                    packages.store.update(actor, PACKAGE, "1.1.0", accept=True, expected=reviewed)
                ) == (409, "pending_changed"), actor
            assert store.requests == []
            (change,) = await packages.store.update(OWNER, PACKAGE, "1.1.0")
            assert change.outcome == "pending"
        async with replica(env, store) as packages:
            store.requests.clear()
            # The person reviewed an update from another version than the one waiting.
            assert await error(
                packages.store.update(
                    OWNER,
                    PACKAGE,
                    "1.1.0",
                    accept=True,
                    expected=[ExpectedAudience("user", None, "0.9.0")],
                )
            ) == (409, "pending_changed")
            assert store.requests == []
            (accepted,) = await packages.store.update(
                OWNER, PACKAGE, "1.1.0", accept=True, expected=reviewed
            )
            assert accepted.outcome == "accepted"
            assert store.requests == ["/v1/index.json", "/v1/index.json.sig"]
        assert await audiences(env) == [("user", "1.1.0", None)]


@BACKENDS
async def test_an_update_waiting_for_a_release_that_was_never_fetched_cannot_be_accepted(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages:
            await get(packages, "1.0.0")
        store.add("1.1.0")
        store.generated_at = T1 + timedelta(hours=1)
        # 1.1.0 waits for the OK, but this instance has no fetched release of it.
        async with env.factory() as db:
            mine = await db.scalar(
                sa.select(PackageAudienceRow).where(PackageAudienceRow.package_id == PACKAGE)
            )
            assert mine is not None
            mine.pending_version = "1.1.0"
            await db.commit()
        async with replica(env, store) as packages:
            assert await error(packages.store.update(OWNER, PACKAGE, "1.1.0", accept=True)) == (
                409,
                "pending_changed",
            )
        assert store.archive_requests() == [ARCHIVE.format("1.0.0")]
        assert await store_rows(env) == [(PACKAGE, "1.0.0")]
        assert await audiences(env) == [("user", "1.0.0", "1.1.0")]


@BACKENDS
async def test_refused_installs_write_nothing(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        good = store.add("1.0.0")
        # The archive differs from the index: same size, other bytes.
        store.add("1.1.0")
        tampered = bytearray(store.files[ARCHIVE.format("1.1.0")])
        tampered[-1] ^= 0xFF
        store.files[ARCHIVE.format("1.1.0")] = bytes(tampered)
        # Shorter than the index says, and longer.
        store.add("1.2.0")
        store.files[ARCHIVE.format("1.2.0")] = store.files[ARCHIVE.format("1.2.0")][:-1]
        store.add("1.3.0")
        store.files[ARCHIVE.format("1.3.0")] += b"\0"
        # Index capabilities that the archive does not declare.
        store.add("1.4.0")
        store.entry("1.4.0")["capabilities"] = []
        store.entry("1.4.0")["executable"] = False
        store.add("1.5.0", hosts=["api.example.org"])
        store.entry("1.5.0")["capabilities"] = store.entry("1.0.0")["capabilities"]
        store.entry("1.5.0")["executable"] = False
        # requires_cognis in the index but not in the manifest.
        store.add("1.6.0", requires_cognis="0.1.0")
        # Larger than any archive may be: refused before the download.
        store.add("1.7.0")
        store.entry("1.7.0")["archive"]["size"] = 20 * 1024**2 + 1
        # Needs a newer Cognis.
        store.add("1.8.0", requires_cognis="99.0.0")

        async with replica(env, store) as packages:
            for version, expected in {
                "1.1.0": (409, "store_mismatch"),
                "1.2.0": (409, "store_mismatch"),
                "1.3.0": (409, "store_mismatch"),
                "1.4.0": (409, "store_mismatch"),
                "1.5.0": (409, "store_mismatch"),
                "1.6.0": (409, "store_mismatch"),
                "1.7.0": (413, "archive_too_large"),
                "1.8.0": (409, "requires_newer_cognis"),
                # Not in the offer.
                "0.9.0": (409, "not_offered"),
            }.items():
                assert await error(get(packages, version)) == expected, version
            # The release shown was another one.
            assert await error(get(packages, "1.0.0", release_digest="0" * 64)) == (
                409,
                "pending_changed",
            )
            product = await StoreCatalogService(packages).product(OWNER, PACKAGE)
            assert product is not None
            # Get is blocked for a version this Cognis cannot run; 1.7.0 is shown instead.
            assert product.latest_version == "1.7.0"
            blocked = next(item for item in product.versions if item.version == "1.8.0")
            assert blocked.install_blocked == "requires_cognis"
        assert not {ARCHIVE.format(v) for v in ("1.0.0", "1.7.0", "1.8.0")} & set(
            store.archive_requests()
        )
        assert await store_rows(env) == []
        assert await audiences(env) == []
        assert good["archive"]["sha256"] == sha(store.files[ARCHIVE.format("1.0.0")])


@BACKENDS
async def test_a_delisted_version_keeps_working_but_nobody_new_can_get_it(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages:
            await get(packages, "1.0.0")
        # The next generation offers only 1.1.0: 1.0.0 is delisted, not withdrawn.
        store.add("1.1.0")
        listed = next(item for item in store.packages if item["id"] == PACKAGE)
        listed["versions"] = [store.entry("1.1.0")]
        store.generated_at = T1 + timedelta(hours=1)
        async with replica(env, store) as packages:
            assert await error(packages.store.install(OTHER, PACKAGE, "1.0.0", "user")) == (
                409,
                "not_offered",
            )
            assert (await packages.get_package(OWNER, PACKAGE)).version == "1.0.0"
            async with env.factory() as db:
                row = await db.get(PackageVersionRow, (PACKAGE, "1.0.0"))
            assert row is not None and row.withdrawn_at is None
            # Delisted entirely: only people who have it still see its page.
            store.packages.clear()
            store.generated_at = T1 + timedelta(hours=2)
            fresh = OfficialStoreClient(
                env.factory, StoreTransport(env.factory, httpx.MockTransport(store.handler))
            )
            try:
                catalog = StoreCatalogService(
                    PackageService(
                        PackageRuntime(
                            env.factory, env.store, fresh, controller_owner_id="controller:t"
                        )
                    )
                )
                mine = await catalog.product(OWNER, PACKAGE)
                assert mine is not None
                assert (mine.source, mine.can_install) == ("store", [])
                assert await catalog.product(OTHER, PACKAGE) is None
            finally:
                await fresh.aclose()
        assert await audiences(env) == [("user", "1.0.0", None)]


@BACKENDS
async def test_a_package_the_store_cannot_offer_is_never_fetched(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        reserved = [
            # IDs of a bundled package and of a reserved instance publisher.
            {"id": "cognis.journal", "publisher": "cognis", "kind": "app"},
            {"id": "local.alice.notes", "publisher": "local.alice", "kind": "skill"},
        ]
        for item in reserved:
            store.packages.append({**item, "versions": [dict(store.entry("1.0.0"))]})
        async with replica(env, store) as packages:
            listings = (await StoreCatalogService(packages).catalog(OWNER)).listings
            assert {item.package_id for item in listings if item.source == "store"} == {PACKAGE}
            assert await error(
                packages.store.official_store.offer("local.alice.notes", "1.0.0")
            ) == (409, "not_offered")
            assert await error(packages.store.official_store.offer("cognis.journal", "1.0.0")) == (
                409,
                "not_offered",
            )
            assert await error(
                packages.store.install(OWNER, "local.alice.notes", "1.0.0", "user")
            ) == (404, "package_not_found")
        assert store.archive_requests() == []
        assert await store_rows(env) == []


@BACKENDS
async def test_consent_and_authorization_come_before_any_request(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages:
            assert await error(
                packages.store.install(
                    OWNER,
                    PACKAGE,
                    "1.0.0",
                    "user",
                    agent_id=ATLAS,
                    creation_origin=AGENT_COMPOSED,
                )
            ) == (403, "consent_required")
            assert await error(packages.store.install(OWNER, PACKAGE, "1.0.0", "instance")) == (
                403,
                "forbidden",
            )
            assert await packages.store.update(OTHER, PACKAGE, "1.0.0") == []
            async with rest(packages, VIEWER, "viewer") as client:
                response = await client.post(
                    f"{STORE}/packages/{PACKAGE}/install",
                    json={"version": "1.0.0", "audience": {"type": "user"}},
                )
            assert response.status_code == 403
        assert store.requests == []
        assert await store_rows(env) == []


@BACKENDS
async def test_a_disabled_store_is_never_contacted_and_what_was_got_keeps_working(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages:
            await get(packages, "1.0.0")
            plan = await packages.create_plan(
                OWNER,
                PackagePlanRequest.model_validate(
                    {"package_id": PACKAGE, "action": "configure", "config": {"agent_id": ATLAS}}
                ),
            )
            await packages.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
            store.add("1.1.0")
            # The cache is warm; turning the store off still stops every request.
            await set_store_enabled(env, False)
            store.requests.clear()
            catalog_service = StoreCatalogService(packages)
            catalog = await catalog_service.catalog(OWNER)
            assert catalog.store_status == "disabled"
            assert [item for item in catalog.listings if item.source == "store"] == []

            product = await catalog_service.product(OWNER, PACKAGE)
            assert product is not None
            assert (product.source, product.can_install, product.update_available) == (
                "store",
                [],
                False,
            )
            assert [audience.update for audience in product.audiences] == [None]
            assert await catalog_service.product(OTHER, PACKAGE) is None

            media = await catalog_service.store_media(OWNER, PACKAGE, "1.0.0", "icon.svg")
            assert media is not None and media.content_type == "image/svg+xml"
            assert await catalog_service.store_media(OTHER, PACKAGE, "1.0.0", "icon.svg") is None

            assert (await packages.get_package(OWNER, PACKAGE)).version == "1.0.0"
            assert await error(packages.store.update(OWNER, PACKAGE, "1.1.0")) == (
                409,
                "store_unavailable",
            )
            async with rest(packages, OWNER) as client:
                response = await client.post(
                    f"{STORE}/packages/{PACKAGE}/install",
                    json={"version": "1.0.0", "audience": {"type": "instance"}},
                )
                assert response.status_code == 403  # alice is not an admin
                response = await client.get(f"{STORE}/catalog")
                assert response.json()["store_status"] == "disabled"
            assert store.requests == []
        assert await audiences(env) == [("user", "1.0.0", None)]


@BACKENDS
async def test_an_unreachable_store_keeps_the_rest_of_the_catalog(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        async with env.factory() as db:
            await seed_bundled_packages(db)
            await db.commit()
        store.override["/v1/index.json"] = httpx.Response(503)
        async with replica(env, store) as packages:
            catalog = await StoreCatalogService(packages).catalog(OWNER)
        assert catalog.store_status == "unreachable"
        assert {item.source for item in catalog.listings} == {"bundled"}
        assert catalog.featured is not None and catalog.featured.source == "bundled"


@BACKENDS
async def test_a_bundled_entry_shows_the_cognis_it_comes_with(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        async with env.factory() as db:
            await seed_bundled_packages(db)
            await db.commit()
        store.add("1.0.0")
        bundled = {
            **store.entry("1.0.0"),
            "version": "9.0.0",
            "requires_cognis": "99.0.0",
            "archive": None,
        }
        store.packages.append(
            {
                "id": "cognis.journal",
                "publisher": "cognis",
                "bundled": True,
                "kind": "app",
                "versions": [bundled],
            }
        )
        async with replica(env, store) as packages:
            catalog = await StoreCatalogService(packages).catalog(OWNER)
        journal = next(item for item in catalog.listings if item.package_id == "cognis.journal")
        assert journal.source == "bundled"
        assert journal.comes_with is not None
        assert journal.comes_with.model_dump() == {"version": "9.0.0", "requires_cognis": "99.0.0"}
        assert store.archive_requests() == []


@BACKENDS
@pytest.mark.parametrize(
    ("featured", "heroes"),
    [
        # The current index: an ordered list, `hero` repeating its first item.
        (
            {
                "hero": "acme.tasks",
                "heroes": ["acme.tasks", "cognis.journal", "acme.gone", "acme.tasks", PACKAGE],
            },
            ["acme.tasks", PACKAGE],
        ),
        # An index from before the list: `hero` alone.
        ({"hero": PACKAGE}, [PACKAGE]),
        ({"hero": "cognis.journal"}, []),
        ({}, []),
    ],
)
async def test_the_hero_rotates_the_store_apps_this_cognis_lists(
    tmp_path: Path,
    backend: str,
    store: FixtureStore,
    featured: dict[str, Any],
    heroes: list[str],
) -> None:
    async with store_on(tmp_path, backend) as env:
        async with env.factory() as db:
            await seed_bundled_packages(db)
            await db.commit()
        store.add("1.0.0")
        store.packages.append(
            {
                "id": "acme.tasks",
                "publisher": "acme",
                "kind": "app",
                "versions": [{**store.entry("1.0.0"), "name": "Tasks"}],
            }
        )
        store.packages.append(
            {
                "id": "cognis.journal",
                "publisher": "cognis",
                "bundled": True,
                "kind": "app",
                "versions": [{**store.entry("1.0.0"), "archive": None}],
            }
        )
        store.featured = featured
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            catalog = (await client.get(f"{STORE}/catalog")).json()
        assert catalog["heroes"] == heroes
        listed = {item["package_id"]: item for item in catalog["listings"]}
        assert listed["cognis.journal"]["source"] == "bundled"
        assert listed["cognis.journal"]["accent"] == "amber"
        # The store index carries no accent.
        assert listed[PACKAGE]["accent"] is None
        assert store.archive_requests() == []


@BACKENDS
async def test_store_media_only_serves_listed_verified_files(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        store.files[f"/v1/media/{PACKAGE}/1.0.0/other.svg"] = ICON
        store.add("1.1.0")
        store.files[MEDIA.format("1.1.0")] = ICON.replace(b"M1", b"M2")
        store.add("1.2.0")
        store.entry("1.2.0")["media"]["icon.svg"]["size"] = 64 * 1024 + 1
        async with replica(env, store) as packages:
            catalog = StoreCatalogService(packages)
            assert await catalog.store_media(OWNER, PACKAGE, "1.0.0", "icon.svg") is not None
            store.requests.clear()
            # Not listed in the index, or not a media name at all.
            assert await catalog.store_media(OWNER, PACKAGE, "1.0.0", "other.svg") is None
            assert await catalog.store_media(OWNER, PACKAGE, "1.0.0", "..") is None
            assert await catalog.store_media(OWNER, PACKAGE, "../1.0.0", "icon.svg") is None
            # Over the icon limit: refused before the request.
            assert await catalog.store_media(OWNER, PACKAGE, "1.2.0", "icon.svg") is None
            assert [path for path in store.requests if path.startswith("/v1/media/")] == []
            # Bytes that differ from the index digest.
            assert await catalog.store_media(OWNER, PACKAGE, "1.1.0", "icon.svg") is None
            # A redirect is never followed.
            store.override[MEDIA.format("1.0.0")] = httpx.Response(
                302, headers={"Location": "https://store.example.org/x.svg"}
            )
            assert await catalog.store_media(OWNER, PACKAGE, "1.0.0", "icon.svg") is None
        assert "https://store.example.org/x.svg" not in store.requests


@BACKENDS
async def test_publisher_avatar_route_serves_a_listed_verified_avatar(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            served = await client.get(f"{STORE}/media/publisher/acme")
            assert served.status_code == 200
            assert served.content == store.avatar
            assert served.headers["content-type"] == "image/png"
            assert served.headers["content-security-policy"] == "sandbox"
            assert served.headers["cache-control"] == "private, max-age=3600"


@BACKENDS
async def test_publisher_avatar_route_refuses_what_the_verified_index_does_not_list(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            # The first request reads the index; after that, refused IDs must cost no request.
            assert (await client.get(f"{STORE}/media/publisher/acme")).status_code == 200
            store.requests.clear()
            # Not in the index, not a publisher ID, or a publisher with no avatar.
            for refused in ("nobody", "Acme", "acme.notes", "cognis"):
                assert (await client.get(f"{STORE}/media/publisher/{refused}")).status_code == 404
            assert [path for path in store.requests if path.startswith("/v1/publishers/")] == []


@BACKENDS
async def test_publisher_avatar_route_refuses_bad_bytes_and_redirects(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            url = f"{STORE}/media/publisher/acme"
            # Bytes that differ from the index digest.
            store.files[AVATAR_PATH] = png(128, 128)
            assert (await client.get(url)).status_code == 404
            # A redirect is never followed.
            store.override[AVATAR_PATH] = httpx.Response(
                302, headers={"Location": "https://store.example.org/a.png"}
            )
            assert (await client.get(url)).status_code == 404
        assert "https://store.example.org/a.png" not in store.requests


@BACKENDS
async def test_publisher_avatar_route_refuses_a_listed_image_that_is_not_square(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    store.avatar = png(256, 128)
    store.files[AVATAR_PATH] = store.avatar
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            assert (await client.get(f"{STORE}/media/publisher/acme")).status_code == 404


@BACKENDS
async def test_publisher_avatar_makes_no_store_call_when_the_store_is_disabled(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            assert (await client.get(f"{STORE}/media/publisher/acme")).status_code == 200
            await set_store_enabled(env, False)
            store.requests.clear()
            assert (await client.get(f"{STORE}/media/publisher/acme")).status_code == 404
            assert store.requests == []


@BACKENDS
async def test_a_publisher_without_an_avatar_has_no_avatar_url(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    store.avatar_listed = False
    async with store_on(tmp_path, backend) as env:
        store.add("1.0.0")
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            catalog = (await client.get(f"{STORE}/catalog")).json()
            (listing,) = [item for item in catalog["listings"] if item["source"] == "store"]
            assert listing["publisher"]["avatar_url"] is None
            assert listing["publisher"]["github_url"] is None
            assert (await client.get(f"{STORE}/media/publisher/acme")).status_code == 404


@BACKENDS
async def test_a_media_name_with_several_roles_must_pass_the_checks_of_each(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    square, wide = png(512, 512), png(1600, 900)

    def listed(name: str, data: bytes) -> dict[str, Any]:
        return {name: {"sha256": sha(data), "size": len(data), "mime": "image/png"}}

    async with store_on(tmp_path, backend) as env:
        # A valid icon that the listing also names as its banner.
        first = store.add("1.0.0")
        first["store"] = {**first["store"], "icon": "icon.png", "banner": "icon.png"}
        first["media"] = listed("icon.png", square)
        store.files[f"/v1/media/{PACKAGE}/1.0.0/icon.png"] = square
        # The same icon alone, and one image that is both banner and screenshot.
        second = store.add("1.1.0")
        second["store"] = {
            **second["store"],
            "icon": "icon.png",
            "banner": "wide.png",
            "screenshots": [{"src": "wide.png", "caption": "Notes"}],
        }
        second["media"] = listed("icon.png", square) | listed("wide.png", wide)
        store.files[f"/v1/media/{PACKAGE}/1.1.0/icon.png"] = square
        store.files[f"/v1/media/{PACKAGE}/1.1.0/wide.png"] = wide
        async with replica(env, store) as packages:
            catalog = StoreCatalogService(packages)
            assert await catalog.store_media(OWNER, PACKAGE, "1.0.0", "icon.png") is None
            icon = await catalog.store_media(OWNER, PACKAGE, "1.1.0", "icon.png")
            assert icon is not None and (icon.content, icon.content_type) == (square, "image/png")
            shared = await catalog.store_media(OWNER, PACKAGE, "1.1.0", "wide.png")
            assert shared is not None
            assert (shared.content, shared.content_type) == (wide, "image/png")


@BACKENDS
async def test_package_tools_read_and_install_store_packages(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        entry = store.add("1.0.0")
        digest = entry["archive"]["sha256"]
        async with replica(env, store) as packages:
            access = RuntimeAccessContext(user_email=OWNER, agent_id=ATLAS, agent_owner_email=OWNER)
            tools = build_package_tool_handlers(lambda: packages, access)
            listed = await tools["package_list"]({}, OWNER_CHAT)
            assert listed["store_status"] == "ok"
            (offered,) = listed["store_packages"]
            assert offered["package_id"] == PACKAGE
            assert offered["versions"][0]["release_digest"] == digest

            detail = await tools["package_get"]({"package_id": PACKAGE}, OWNER_CHAT)
            assert detail["source"] == "store"
            assert "config_schema" not in detail
            assert store.archive_requests() == []

            refused = await tools["package_install"](
                {"package_id": PACKAGE, "version": "1.0.0", "release_digest": "f" * 64},
                OWNER_CHAT,
            )
            assert refused["error"] == "pending_changed"
            installed = await tools["package_install"](
                {"package_id": PACKAGE, "version": "1.0.0", "release_digest": digest},
                OWNER_CHAT,
            )
            assert installed["version"] == "1.0.0", installed
            detail = await tools["package_get"]({"package_id": PACKAGE}, OWNER_CHAT)
            assert detail["config_schema"]["required"] == ["agent_id"]
        assert await audiences(env) == [("user", "1.0.0", None)]


@BACKENDS
async def test_the_store_listing_shows_in_the_persons_language(
    tmp_path: Path, backend: str, store: FixtureStore
) -> None:
    async with store_on(tmp_path, backend) as env:
        entry = store.add(
            "1.0.0", languages={"en": {"heading": "Notes"}, "cs": {"heading": "Pozn"}}
        )
        entry["i18n"] = {
            "cs": {
                "name": "Poznámky",
                "tagline": "Zapište si poznámku",
                "description_md": "Poznámky česky",
                "future_field": "ignored by this client",
            },
        }
        # The store lists every language a version comes in, the default one first.
        entry["i18n"] = {"en": {}, **entry["i18n"]}
        async with replica(env, store) as packages, rest(packages, OWNER) as client:
            english = (await client.get(f"{STORE}/packages/{PACKAGE}")).json()
            assert (english["name"], english["tagline"], english["description_md"]) == (
                "Notes",
                "Take a note",
                "Notes",
            )
            await set_display_language(env, OWNER, "cs-CZ")
            czech = (await client.get(f"{STORE}/packages/{PACKAGE}")).json()
            card = next(
                item
                for item in (await client.get(f"{STORE}/catalog")).json()["listings"]
                if item["package_id"] == PACKAGE
            )
        assert (czech["name"], czech["tagline"], czech["description_md"]) == (
            "Poznámky",
            "Zapište si poznámku",
            "Poznámky česky",
        )
        assert czech["information"]["languages"] == ["en", "cs"]
        assert (card["name"], card["tagline"]) == ("Poznámky", "Zapište si poznámku")
        assert store.archive_requests() == []


async def test_an_index_version_with_a_bad_language_is_refused() -> None:
    from cognis.core.packages.store_client import IndexVersion

    version = {
        "version": "1.0.0",
        "released_at": "2026-12-18",
        "archive": {"sha256": "a" * 64, "size": 1},
        "name": "Notes",
        "summary": "Notes",
        "store": {"tagline": "Take a note", "category": "productivity", "icon": "icon.svg"},
        "media": {"icon.svg": {"sha256": "b" * 64, "size": 1, "mime": "image/svg+xml"}},
        "license": "MIT",
    }
    assert IndexVersion.model_validate(version).i18n == {}
    with pytest.raises(ValueError, match="invalid language tag"):
        IndexVersion.model_validate(version | {"i18n": {"Czech": {"name": "Poznámky"}}})
    with pytest.raises(ValueError, match="more captions than screenshots"):
        IndexVersion.model_validate(version | {"i18n": {"cs": {"captions": ["Seznam"]}}})


async def set_display_language(env: PackageEnv, owner: str, language: str) -> None:
    async with env.factory() as db:
        await upsert_user_ui_state(db, owner, "ui.preferences", {"display": {"language": language}})
        await db.commit()
