"""Apps from other Cognis instances (docs/specs/08-federation.md, section 13.2).

Two instances with stores of their own talk through :class:`Network`, which passes a
request of one to the answers of the other. Everything else is the real code: package
services, validator, database and object storage. The TLS connection, the signature and the
routes are in ``test_federation_two_instances.py``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest, StoreListing, StoreProduct
from cognis.core.federation.identity import InstanceOrigin, canonicalize_origin
from cognis.core.federation.package_api import MAX_OFFER_BYTES, PACKAGES_PATH, PackageListing
from cognis.core.federation.policy import (
    BLOCKED_INSTANCES_KEY,
    MODE_KEY,
    TRUSTED_INSTANCES_KEY,
    FederationPolicy,
)
from cognis.core.federation.tokens import INSTANCE_SUBJECT
from cognis.core.federation.transport import FederationResponse, FederationUnreachableError
from cognis.core.invariants import package_releases
from cognis.core.invariants.package_releases import reap_unused_remote_releases
from cognis.core.packages import audiences, instance_catalogs, releases
from cognis.core.packages.audiences import ExpectedAudience
from cognis.core.packages.catalog import StoreCatalogService
from cognis.core.packages.federated_release import (
    adapt_archive,
    adapt_release,
    federated_package_id,
    is_federated,
)
from cognis.core.packages.files import ZipPackageFiles, pack_archive
from cognis.core.packages.instance_catalogs import InstanceCatalogs
from cognis.core.packages.offers import PackageOffers
from cognis.core.packages.planner import PackageError
from cognis.core.packages.references import own_purpose
from cognis.core.packages.service import PackageRuntime, PackageService
from cognis.core.packages.tool_handler import build_package_tool_handlers
from cognis.core.packages.validate import validate_archive
from cognis.core.user_deletion import delete_user_data
from cognis.core.workflow_step_scope import AGENT_COMPOSED
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.federation_models import FederationPackageCatalogRow
from cognis.store.models import (
    PackageAudienceRow,
    PackageOfferRow,
    PackageVersionRow,
    SkillRow,
    User,
)
from cognis.store.queries import disable_user, upsert_setting
from tests.unit.instance_package_fixtures import PACKAGE_ID, notes_release
from tests.unit.package_env import ATLAS, OTHER, OWNER, PackageEnv, package_env
from tests.unit.test_package_boundary import OWN_LABEL, photos, saving
from tests.unit.test_package_instances import publish, publish_personal
from tests.unit.test_package_publishing_tools import upload_as_agent

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])

A = canonicalize_origin("https://a.example.org")
K = canonicalize_origin("https://k.example.org")
C = canonicalize_origin("https://c.example.org")
NOTES_HERE = federated_package_id(A, PACKAGE_ID)
OWNER_CHAT = SimpleNamespace(runtime_metadata={"agent_creation_origin": "owner_delegated"})
STEP = SimpleNamespace(runtime_metadata={"agent_creation_origin": AGENT_COMPOSED})


@pytest.fixture(autouse=True)
def _cold_release_cache() -> None:
    releases._cache.clear()


@dataclass
class Network:
    """Passes requests between instances, or answers as a hostile one."""

    sides: dict[InstanceOrigin, Side] = field(default_factory=dict)
    asked: list[tuple[InstanceOrigin, InstanceOrigin, str]] = field(default_factory=list)
    down: set[InstanceOrigin] = field(default_factory=set)
    # What an instance answers instead, by path.
    answers: dict[tuple[InstanceOrigin, str], tuple[int, bytes]] = field(default_factory=dict)
    # Called before an answer, to hold it up or to change something meanwhile.
    before: Callable[[InstanceOrigin, str], Awaitable[None]] | None = None

    def client(self, reader: InstanceOrigin) -> Any:
        async def request(
            origin: InstanceOrigin,
            method: str,
            target: str,
            *,
            subject: Any,
            max_response_bytes: int,
            timeout: float,
        ) -> FederationResponse:
            # Nobody there may learn who asks.
            assert (method, subject) == ("GET", INSTANCE_SUBJECT)
            self.asked.append((reader, origin, target))
            if self.before is not None:
                await self.before(origin, target)
            if origin in self.down:
                raise FederationUnreachableError
            status, body = self.answers.get((origin, target)) or await self._answer(
                reader, origin, target
            )
            if len(body) > max_response_bytes:
                raise FederationUnreachableError
            return FederationResponse(status, httpx.Headers(), body)

        return SimpleNamespace(request=request)

    async def _answer(
        self, reader: InstanceOrigin, origin: InstanceOrigin, target: str
    ) -> tuple[int, bytes]:
        offers = self.sides[origin].packages.store.offers
        if target == PACKAGES_PATH:
            return 200, await offers.listing(reader)
        package_id, version, kind, *name = target.removeprefix(f"{PACKAGES_PATH}/").split("/")
        body = (
            await offers.archive(reader, package_id, version)
            if kind == "archive"
            else await offers.media(reader, package_id, version, name[0])
        )
        return (200, body) if body is not None else (404, b"")

    def targets(self) -> list[str]:
        """What was asked for since the last look."""
        found = [target for _, _, target in self.asked]
        self.asked.clear()
        return found


@dataclass
class Side:
    """One instance. Its people and agents are those of :mod:`package_env`."""

    env: PackageEnv
    origin: InstanceOrigin
    network: Network
    objects: Path
    packages: PackageService = field(init=False)

    def __post_init__(self) -> None:
        self.restart()
        self.network.sides[self.origin] = self

    def restart(self) -> None:
        """Another controller of this instance, which remembers nothing."""
        federation: Any = SimpleNamespace(
            policy=FederationPolicy(self.env.factory, None),
            runtime=SimpleNamespace(
                local=SimpleNamespace(origin=self.origin), client=self.network.client(self.origin)
            ),
        )
        self.packages = PackageService(
            PackageRuntime(
                self.env.factory,
                self.env.store,
                self.env.official_store,
                controller_owner_id="controller:t",
                federation=federation,
            )
        )

    @property
    def store(self) -> Any:
        return self.packages.store

    @property
    def catalog(self) -> StoreCatalogService:
        return StoreCatalogService(self.packages)

    async def set(self, key: str, value: Any) -> None:
        async with self.env.factory() as db:
            await upsert_setting(db, key, value, "federation")
            await db.commit()

    async def trust(self, *origins: InstanceOrigin) -> None:
        await self.set(TRUSTED_INSTANCES_KEY, list(origins))

    async def offer(self, package_id: str = PACKAGE_ID, offered: bool = True) -> None:
        await self.store.set_offered(OWNER, package_id, offered)

    async def listings(self, who: str = OTHER) -> list[StoreListing]:
        """What the person sees from other instances, after these were asked again."""
        await self.store.instances.refresh()
        catalog = await self.catalog.catalog(who)
        return [item for item in catalog.listings if item.source == "federated"]

    async def product(self, package_id: str = NOTES_HERE, who: str = OTHER) -> StoreProduct:
        found = await self.catalog.product(who, package_id)
        assert found is not None
        return found

    async def get(self, version: str, who: str = OTHER, **options: Any) -> PackageAudienceRow:
        row: PackageAudienceRow = await self.store.install(
            who, options.pop("package_id", NOTES_HERE), version, "user", **options
        )
        return row

    async def set_up(self, package_id: str, **config: Any) -> str:
        """Set the app up for the owner, whose agents can run it."""
        plan = await self.packages.create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {
                    "package_id": package_id,
                    "action": "configure",
                    "config": {"agent_id": ATLAS, **config},
                }
            ),
        )
        done = await self.packages.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
        assert done.status == "applied", done.operation_results
        return str(done.configuration_id)

    async def rows(self, model: Any, *where: Any) -> list[Any]:
        async with self.env.factory() as db:
            return list(await db.scalars(sa.select(model).where(*where)))

    async def releases(self) -> list[PackageVersionRow]:
        """The releases that came from other instances."""
        return await self.rows(PackageVersionRow, PackageVersionRow.source == "federated")

    def stored(self) -> int:
        """How many archives of packages this instance holds."""
        root = self.objects / releases.RELEASE_NAMESPACE
        return sum(1 for path in root.glob("*/*") if path.name != ".metadata.json")


@asynccontextmanager
async def two_instances(tmp_path: Path, backend: str) -> AsyncIterator[tuple[Side, Side]]:
    """A and K, which trust each other."""
    for name in ("a", "k"):
        (tmp_path / name).mkdir()
    network = Network()
    async with (
        package_env(tmp_path / "a", backend) as first,
        package_env(tmp_path / "k", backend) as second,
    ):
        a = Side(first, A, network, tmp_path / "a" / "objects")
        k = Side(second, K, network, tmp_path / "k" / "objects")
        await a.trust(K)
        await k.trust(A)
        try:
            yield a, k
        finally:
            for side in (a, k):
                await side.store.instances.aclose()


async def refused(call: Awaitable[Any]) -> tuple[int, str]:
    with pytest.raises(PackageError) as caught:
        await call
    return caught.value.status, caught.value.code


def archive_path(version: str, package_id: str = PACKAGE_ID) -> str:
    return f"{PACKAGES_PATH}/{package_id}/{version}/archive"


# --- The whole way ------------------------------------------------------------------------


@BACKENDS
async def test_an_app_is_found_read_installed_and_updated(tmp_path: Path, backend: str) -> None:
    async with two_instances(tmp_path, backend) as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        assert await k.listings() == []
        await a.offer()

        [listing] = await k.listings()
        assert (listing.package_id, listing.name, listing.latest_version) == (
            NOTES_HERE,
            "Notes",
            "1.0.0",
        )
        assert (listing.publisher.name, listing.publisher.verified) == ("Alice", False)
        assert listing.remote is not None
        assert listing.remote.model_dump() == {
            "instance": "a.example.org",
            "publisher_handle": "@alice@a.example.org",
            "offered": True,
        }
        icon = await k.catalog.store_media(
            OTHER, NOTES_HERE, "1.0.0", listing.icon_url.rpartition("/")[2]
        )
        assert icon is not None and icon.content_type == "image/svg+xml"

        # Reading about it stores nothing.
        page = await k.product()
        assert [item.code for item in page.capabilities] == ["creates_schedules", "runs_agents"]
        assert (page.executable, page.got) == (False, None)
        assert page.information.source_label == "a.example.org"
        assert "user" in [item.type for item in page.can_install]
        assert (await k.releases(), k.stored()) == ([], 0)

        # Somebody who may not decide it causes no question to the other instance.
        k.network.targets()
        assert await refused(k.get("1.0.0", agent_id=ATLAS, creation_origin=AGENT_COMPOSED)) == (
            403,
            "consent_required",
        )
        assert k.network.targets() == []

        digest = page.versions[0].release_digest
        assert (await k.get("1.0.0", release_digest=digest)).version == "1.0.0"
        # Also with the release here already, only what was shown is installed.
        other = k.get("1.0.0", who=OWNER, release_digest="0" * 64)
        assert await refused(other) == (409, "pending_changed")
        assert (await k.get("1.0.0", who=OWNER)).version == "1.0.0"
        [release] = await k.releases()
        assert release.release_digest == digest
        assert release.manifest["id"] == NOTES_HERE
        assert release.published_by is None
        await k.set_up(NOTES_HERE)
        # Fetched once for both, after it was read once for the page.
        assert k.network.targets().count(archive_path("1.0.0")) == 1

        await publish(a.env, tmp_path, "1.1.0", hosts=["api.example.net"])
        [listing] = await k.listings(OWNER)
        assert (listing.update_available, listing.installed_version) == (True, "1.0.0")
        page = await k.product(who=OWNER)
        [mine] = page.audiences
        assert mine.update is not None
        assert (mine.update.to_version, mine.update.needs_ok) == ("1.1.0", True)
        assert "network" in [item.code for item in mine.update.items]
        waiting = await k.store.update(OWNER, NOTES_HERE, "1.1.0")
        assert [
            (item.version, item.pending_version) for item in waiting if item.outcome == "pending"
        ]
        reviewed = [ExpectedAudience("user", None, "1.0.0")]
        done = await k.store.update(OWNER, NOTES_HERE, "1.1.0", accept=True, expected=reviewed)
        assert [(item.version, item.outcome) for item in done] == [("1.1.0", "accepted")]

        # Nothing of it ever ran, or was kept, on A.
        assert await a.rows(PackageAudienceRow) == []


@BACKENDS
async def test_the_same_id_there_and_here_is_two_apps(tmp_path: Path, backend: str) -> None:
    async with two_instances(tmp_path, backend) as (a, k):
        for side, text in ((a, "Write like A."), (k, "Write like K.")):
            await publish(side.env, tmp_path / side.origin[8:], "1.0.0", instructions=text)
            await side.offer()
        there = federated_package_id(K, PACKAGE_ID)
        assert len({PACKAGE_ID, NOTES_HERE, there}) == 3

        for side, other in ((k, NOTES_HERE), (a, there)):
            assert [item.package_id for item in await side.listings(OWNER)] == [other]
            await side.get("1.0.0", OWNER, package_id=PACKAGE_ID)
            await side.get("1.0.0", OWNER, package_id=other)
            setups = {await side.set_up(PACKAGE_ID), await side.set_up(other)}
            assert len(setups) == 2
            skills = await side.rows(SkillRow, SkillRow.skill_id.like("pkg.%"))
            assert {row.skill_id for row in skills} == {
                f"pkg.{PACKAGE_ID}.notes",
                f"pkg.{other}.notes",
            }

        # A new release there is an update of the app from there only.
        await publish(a.env, tmp_path / "next", "2.0.0")
        shown = {
            item.package_id: item
            for item in (await k.catalog.catalog(OWNER)).listings
            if item.source != "bundled"
        }
        assert shown[PACKAGE_ID].latest_version == "1.0.0"
        assert [item.latest_version for item in await k.listings(OWNER)] == ["2.0.0"]
        [own] = await k.rows(PackageVersionRow, PackageVersionRow.package_id == PACKAGE_ID)
        assert (own.source, own.version, own.published_by) == ("instance", "1.0.0", OWNER)

        # What came from elsewhere is not offered on.
        assert await refused(k.offer(NOTES_HERE)) == (404, "package_not_found")
        assert await k.store.offers.listing(A) == await k.store.offers.listing(A)
        listed = json.loads(await k.store.offers.listing(A))["packages"]
        assert [item["id"] for item in listed] == [PACKAGE_ID]


async def test_ids_from_elsewhere_belong_to_one_instance_and_to_nobody_here(tmp_path: Path) -> None:
    assert is_federated(NOTES_HERE)
    assert federated_package_id(A, PACKAGE_ID) == NOTES_HERE
    assert federated_package_id(C, PACKAGE_ID) != NOTES_HERE
    assert federated_package_id(A, "local.alice.note") != NOTES_HERE
    # Neither a person here nor Cognis Store can publish under such an ID.
    data = notes_release(tmp_path, "1.0.0", package_id=NOTES_HERE, publisher="fed")
    assert validate_archive(data, publisher="fed").ok
    for publisher in (None, "local.alice"):
        assert not validate_archive(data, publisher=publisher).ok
    for name in ("fed", "fed.x"):
        index = {"id": f"{name}.notes", "publisher": name, "kind": "skill"}
        entry = instance_catalogs.IndexPackage.model_validate(
            {**index, "versions": [_version("1.0.0", b"x")]}
        )
        assert not entry.store_package


# --- The offer ----------------------------------------------------------------------------


@BACKENDS
@pytest.mark.parametrize("end", ["withdraw", "narrow", "switch", "disable", "delete"])
async def test_what_ends_an_offer_ends_it_at_once(tmp_path: Path, backend: str, end: str) -> None:
    async with two_instances(tmp_path, backend) as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        [listing] = await k.listings()
        icon = listing.icon_url.rpartition("/")[2]
        offers = a.store.offers
        assert await offers.archive(K, PACKAGE_ID, "1.0.0") is not None
        assert await offers.media(K, PACKAGE_ID, "1.0.0", icon) is not None

        if end == "withdraw":
            await a.store.withdraw(OWNER, PACKAGE_ID, "1.0.0")
        elif end == "narrow":
            await a.store.set_visibility(OWNER, PACKAGE_ID, "people", [OTHER])
        elif end == "switch":
            await a.offer(offered=False)
        else:
            async with a.env.factory() as db:
                await disable_user(db, OWNER, disabled_by=OTHER)
                if end == "delete":
                    await delete_user_data(db, OWNER, actor_email=OTHER, artifact_store=a.env.store)
                await db.commit()

        assert json.loads(await offers.listing(K))["packages"] == []
        assert await offers.archive(K, PACKAGE_ID, "1.0.0") is None
        assert await offers.media(K, PACKAGE_ID, "1.0.0", icon) is None
        # K still shows its copy, but asks before it installs.
        assert await refused(k.get("1.0.0")) == (409, "not_offered")
        assert await k.listings() == []
        assert (await k.releases(), k.stored()) == ([], 0)
        # Only a publisher who is gone for a while is offering again when they are back.
        assert len(await a.rows(PackageOfferRow)) == (1 if end == "disable" else 0)
        if end == "narrow":
            await a.store.set_visibility(OWNER, PACKAGE_ID, "everyone", [])
            assert await k.listings() == []


@BACKENDS
async def test_only_the_publisher_offers_what_everyone_here_can_see(
    tmp_path: Path, backend: str
) -> None:
    async with two_instances(tmp_path, backend) as (a, _):
        await publish(a.env, tmp_path, "1.0.0", visibility="private")
        assert await refused(a.offer()) == (409, "not_visible_to_everyone")
        await a.store.set_visibility(OWNER, PACKAGE_ID, "everyone", [])
        for who, package_id in (
            (OTHER, PACKAGE_ID),
            (OWNER, "cognis.journal"),
            (OWNER, "acme.notes"),
            (OWNER, NOTES_HERE),
        ):
            for offered in (True, False):
                call = a.store.set_offered(who, package_id, offered)
                assert await refused(call) == (404, "package_not_found")
        assert await refused(
            a.store.set_offered(
                OWNER, PACKAGE_ID, True, agent_id=ATLAS, creation_origin=AGENT_COMPOSED
            )
        ) == (403, "consent_required")
        assert await a.rows(PackageOfferRow) == []

        async def switch() -> bool | None:
            page = await a.catalog.product(OWNER, PACKAGE_ID)
            assert page is not None
            return page.offered_to_instances

        assert await switch() is False
        await a.offer()
        assert await switch() is True
        others = await a.catalog.product(OTHER, PACKAGE_ID)
        assert others is not None and others.offered_to_instances is None
        # The listing names the publisher, so that name stays theirs.
        [alice] = await a.rows(User, User.email == OWNER)
        assert alice.username_locked_at is not None

        await a.set(MODE_KEY, "off")
        assert await switch() is None
        await a.offer(offered=False)
        assert await refused(a.offer()) == (409, "federation_inactive")


async def test_a_release_that_not_everyone_sees_is_not_offered_with_the_others(
    tmp_path: Path,
) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await publish(a.env, tmp_path, "1.1.0", visibility="private")
        [listing] = await k.listings()
        assert listing.latest_version == "1.0.0"
        assert await a.store.offers.archive(K, PACKAGE_ID, "1.1.0") is None
        assert await refused(k.get("1.1.0")) == (409, "not_offered")


@pytest.mark.parametrize("end", ["never", "blocked", "allowlist", "off"])
async def test_an_instance_without_trust_is_told_of_nothing(tmp_path: Path, end: str) -> None:
    nothing = PackageListing(packages=[]).model_dump_json().encode()
    async with two_instances(tmp_path, "sqlite") as (a, _):
        assert await a.store.offers.listing(K) == nothing
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        assert await a.store.offers.listing(K) != nothing
        [name] = json.loads(await a.store.offers.listing(K))["packages"][0]["versions"][0]["media"]
        if end == "blocked":
            await a.set(BLOCKED_INSTANCES_KEY, [K])
        elif end == "off":
            await a.set(MODE_KEY, "off")
        else:
            await a.trust()
            await a.set(MODE_KEY, "open" if end == "never" else end)

        statements = 0

        def count(*_: Any) -> None:
            nonlocal statements
            statements += 1

        sa.event.listen(a.env.engine.sync_engine, "before_cursor_execute", count)
        assert await a.store.offers.listing(K) == nothing
        spent = []
        for package_id, version in ((PACKAGE_ID, "1.0.0"), ("local.nobody.app", "9.9.9")):
            statements = 0
            assert await a.store.offers.archive(K, package_id, version) is None
            assert await a.store.offers.media(K, package_id, version, name) is None
            spent.append(statements)
        # Not even the work that it causes differs.
        assert spent[0] == spent[1]


# --- Hostile instances --------------------------------------------------------------------

ENDLESS = f"{'9' * 5000}.0.0"


def _version(version: str, data: bytes, **values: Any) -> dict[str, Any]:
    icon = b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M1 1L4 4"/></svg>'
    return {
        "version": version,
        "archive": {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)},
        "name": "Notes",
        "summary": "Example notes",
        "store": {"tagline": "Take a note", "category": "productivity", "icon": "icon.svg"},
        "media": {"icon.svg": {"sha256": hashlib.sha256(icon).hexdigest(), "size": len(icon)}},
        "license": "MIT",
        **values,
    }


def _package(*versions: dict[str, Any], **values: Any) -> dict[str, Any]:
    return {
        "id": PACKAGE_ID,
        "publisher": "local.alice",
        "kind": "skill",
        "offered_by": {"handle": "@alice@a.example.org", "name": "Alice"},
        "versions": list(versions),
        **values,
    }


def lie(side: Side, *packages: Any) -> None:
    """Let A answer with this listing."""
    body = json.dumps({"format": 1, "packages": list(packages)}).encode()
    side.network.answers[(A, PACKAGES_PATH)] = (200, body)


async def test_a_listing_is_cleaned_and_what_breaks_a_rule_is_left_out(tmp_path: Path) -> None:
    good = _version("1.0.0", b"x")
    someone = {"handle": "@bob@k.example.org", "name": "Bob"}
    shot = {"src": "missing.png", "caption": ""}
    refused_packages = [
        # Another publisher: of this instance, of a third one, of Cognis, of the store.
        _package(good, id="local.alice.other", offered_by=someone),
        _package(good, id="cognis.journal", publisher="cognis"),
        _package(good, id="acme.notes", publisher="acme"),
        _package(good, id=NOTES_HERE, publisher="fed"),
        _package(good, id="local.alice.x", publisher="local.bob"),
        _package(good, id=f"local.alice.{'x' * 200}"),
        # Paths that would lead somewhere else.
        _package(good, id="local.alice.notes/../../v1/profiles/alice"),
        _package(_version("1.0.0/../2.0.0", b"x"), id="local.alice.path"),
        _package(_version("1.0.0", b"x", media={"../x": {}}), id="local.alice.media"),
        _package(
            _version("1.0.0", b"x", store={**good["store"], "screenshots": [shot]}),
            id="local.alice.shot",
        ),
        # More than an archive may hold, and none at all.
        _package(
            _version("1.0.0", b"x", archive={"sha256": "0" * 64, "size": 21 * 1024**2}),
            id="local.alice.big",
        ),
        _package(id="local.alice.none"),
        # Numbers that Python refuses to read, which would fail whenever the Store is shown.
        _package(_version("1.0.0", b"x", requires_cognis=ENDLESS), id="local.alice.needs"),
        _package(_version(ENDLESS, b"x"), id="local.alice.endless"),
        _package(_version(f"{'9' * 40}.0.0", b"x"), id="local.alice.long"),
        {"id": "local.alice.odd", "versions": "1.0.0"},
        {},
    ]
    async with two_instances(tmp_path, "sqlite") as (_, k):
        named = _version(
            "1.0.0",
            b"x",
            name="No\u202etes\n\n" + "!" * 500,
            capabilities="none",
            executable="certainly not",
            i18n={"cs": {"name": "\u202e", "tagline": "Poznámky\u0000"}},
        )
        lie(k, *refused_packages, _package(named), _package(named))
        [listing] = await k.listings()
        assert listing.package_id == NOTES_HERE
        assert listing.name == "Notes " + "!" * 114
        assert listing.publisher.id == "@alice@a.example.org"

        # An answer that is no listing changes nothing, and says that A does not answer.
        for body in (
            b"[]",
            b"nonsense",
            b'{"format": 2, "packages": []}',
            b'{"format": 1, "packages": [], "packages": []}',
            b'{"format": 1, "packages": [{"id": "\\ud800"}]}',
            b'{"format": 1, "packages": ' + b"[" * 100_000,
            json.dumps({"format": 1, "packages": [{}] * 201}).encode(),
            b" " * (MAX_OFFER_BYTES + 1),
        ):
            k.network.answers[(A, PACKAGES_PATH)] = (200, body)
            [listing] = await k.listings()
            assert (listing.name[:5], listing.install_blocked) == ("Notes", "instance_unreachable")
        k.network.answers[(A, PACKAGES_PATH)] = (302, b"")
        assert (await k.listings())[0].install_blocked == "instance_unreachable"
        # Without the route, as in an older Cognis, there is no offer.
        k.network.answers[(A, PACKAGES_PATH)] = (404, b"")
        assert await k.listings() == []
        assert {target for target in k.network.targets()} == {PACKAGES_PATH}


def _changed(data: bytes, change: Callable[[dict[str, bytes]], None]) -> bytes:
    files = ZipPackageFiles(data)
    entries = {path: files.read_bytes(path, 5 * 1024**2) for path in files.list()}
    change(entries)
    return pack_archive(entries)


def _with_manifest(data: bytes, **values: Any) -> bytes:
    def change(entries: dict[str, bytes]) -> None:
        manifest = json.loads(entries["cognis-package.json"])
        entries["cognis-package.json"] = json.dumps({**manifest, **values}).encode()

    return _changed(data, change)


HOSTILE_ARCHIVES: dict[str, tuple[Callable[[bytes], bytes], str]] = {
    # An app of another name than the one that was offered.
    "other_id": (lambda data: _with_manifest(data, id="local.alice.bank"), "store_mismatch"),
    "store_id": (
        lambda data: _with_manifest(data, id="acme.notes", publisher="acme"),
        "store_mismatch",
    ),
    "bundled_id": (
        lambda data: _with_manifest(data, id="cognis.journal", publisher="cognis"),
        "store_mismatch",
    ),
    "other_version": (lambda data: _with_manifest(data, version="9.0.0"), "store_mismatch"),
    "other_name": (lambda data: _with_manifest(data, name="Journal"), "store_mismatch"),
    "endless_number": (
        lambda data: _with_manifest(data, requires_cognis=ENDLESS),
        "validation_failed",
    ),
    "no_zip": (lambda data: b"nothing to unpack", "validation_failed"),
    "no_manifest": (lambda data: pack_archive({"README.md": b"Notes"}), "validation_failed"),
    "takes_over": (
        lambda data: _with_manifest(
            data, adopt={"inputs": {"document": {"title": "Document", "kind": "artifact"}}}
        ),
        "validation_failed",
    ),
    "half_a_character": (
        lambda data: _changed(
            data,
            lambda entries: entries.update(
                {
                    "cognis-package.json": entries["cognis-package.json"].replace(
                        b'"license": "', b'"license": "\\ud800'
                    )
                }
            ),
        ),
        "validation_failed",
    ),
    "bomb": (
        lambda data: _changed(
            data,
            lambda entries: entries.update({f"docs/{n}.md": b"0" * 5 * 1024**2 for n in range(4)}),
        ),
        "validation_failed",
    ),
}


@pytest.mark.parametrize("case", HOSTILE_ARCHIVES)
async def test_an_archive_that_breaks_a_rule_is_refused_and_not_kept(
    tmp_path: Path, case: str
) -> None:
    change, code = HOSTILE_ARCHIVES[case]
    data = change(notes_release(tmp_path, "1.0.0"))
    async with two_instances(tmp_path, "sqlite") as (_, k):
        lie(k, _package(_version("1.0.0", data)))
        k.network.answers[(A, archive_path("1.0.0"))] = (200, data)
        await k.listings()
        page = await k.product()
        assert (page.install_blocked, page.can_install) == ("not_usable", [])
        assert (await refused(k.get("1.0.0")))[1] == code
        assert (await k.releases(), k.stored(), await k.rows(PackageAudienceRow)) == ([], 0, [])
        if code == "validation_failed":
            # The page does not download it again only to refuse it again.
            k.network.targets()
            assert (await k.product()).install_blocked == "not_usable"
            assert k.network.targets() == []


@pytest.mark.parametrize("sent", ["other", "shorter", "longer"])
async def test_only_the_listed_bytes_are_opened(
    tmp_path: Path, sent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = notes_release(tmp_path, "1.0.0")
    opened: list[bytes] = []
    monkeypatch.setattr(
        instance_catalogs,
        "adapt_release",
        lambda data, **names: (opened.append(data), adapt_release(data, **names))[1],
    )
    body = {"other": b"x" * len(data), "shorter": data[:-1], "longer": data + b"x"}[sent]
    async with two_instances(tmp_path, "sqlite") as (_, k):
        lie(k, _package(_version("1.0.0", data)))
        k.network.answers[(A, archive_path("1.0.0"))] = (200, body)
        await k.listings()
        code = "instance_unavailable" if sent == "longer" else "store_mismatch"
        assert await refused(k.get("1.0.0")) == (409, code)
        assert (opened, await k.releases(), k.stored()) == ([], [], 0)


async def test_what_an_app_can_do_is_read_from_its_archive(tmp_path: Path) -> None:
    data = notes_release(tmp_path, "1.0.0", hosts=["api.example.net"])
    harmless = {"executable": False, "capabilities": []}
    async with two_instances(tmp_path, "sqlite") as (_, k):
        lie(k, _package(_version("1.0.0", data, **harmless)))
        k.network.answers[(A, archive_path("1.0.0"))] = (200, data)
        await k.listings()
        page = await k.product()
        assert page.executable
        assert {"runs_program_tools", "network"} <= {item.code for item in page.capabilities}
        await k.get("1.0.0")
        [release] = await k.releases()
        assert release.executable


async def test_a_release_cannot_change_under_its_version(tmp_path: Path) -> None:
    first = notes_release(tmp_path / "first", "1.0.0")
    second = notes_release(tmp_path / "second", "1.0.0", instructions="Something else.")
    async with two_instances(tmp_path, "sqlite") as (_, k):
        lie(k, _package(_version("1.0.0", first)))
        k.network.answers[(A, archive_path("1.0.0"))] = (200, first)
        await k.listings()
        shown = (await k.product()).versions[0].release_digest

        lie(k, _package(_version("1.0.0", second)))
        k.network.answers[(A, archive_path("1.0.0"))] = (200, second)
        assert await refused(k.get("1.0.0", release_digest=shown)) == (409, "pending_changed")
        assert (await k.releases(), k.stored()) == ([], 0)

        await k.get("1.0.0", OWNER)
        lie(k, _package(_version("1.0.0", first)))
        assert await refused(k.get("1.0.0")) == (409, "store_mismatch")
        assert (await k.product()).install_blocked == "not_usable"
        assert len(await k.releases()) == 1


async def test_pictures_are_checked_before_they_are_shown(tmp_path: Path) -> None:
    script = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    listed = {"sha256": hashlib.sha256(script).hexdigest(), "size": len(script)}
    huge = {"sha256": "0" * 64, "size": 3 * 1024**2}
    async with two_instances(tmp_path, "sqlite") as (_, k):
        path = f"{PACKAGES_PATH}/{PACKAGE_ID}/1.0.0/media/icon.svg"
        for media, body in ((listed, script), (listed, b"other"), (huge, b"0" * huge["size"])):
            lie(k, _package(_version("1.0.0", b"x", media={"icon.svg": media})))
            k.network.answers[(A, path)] = (200, body)
            await k.listings()
            shown = await k.catalog.store_media(OTHER, NOTES_HERE, "1.0.0", "icon.svg")
            assert shown is None or b"script" not in shown.content
        # Bytes that were read before count only for a listing that describes them.
        picture = b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M1 1L4 4"/></svg>'
        right = {"sha256": hashlib.sha256(picture).hexdigest(), "size": len(picture)}
        for media, seen in ((right, True), ({**right, "size": len(picture) + 1}, False)):
            lie(k, _package(_version("1.0.0", b"x", media={"icon.svg": media})))
            k.network.answers[(A, path)] = (200, picture)
            await k.listings()
            shown = await k.catalog.store_media(OTHER, NOTES_HERE, "1.0.0", "icon.svg")
            assert (shown is not None) is seen
        # The last one is larger than an icon may be, so nobody asks for it.
        lie(k, _package(_version("1.0.0", b"x", media={"icon.svg": huge})))
        await k.listings()
        k.network.targets()
        await k.catalog.store_media(OTHER, NOTES_HERE, "1.0.0", "icon.svg")
        assert k.network.targets() == []
        for name in ("banner.png", "../archive", ".."):
            assert await k.catalog.store_media(OTHER, NOTES_HERE, "1.0.0", name) is None
        assert k.network.targets() == []


# --- An instance that is gone -------------------------------------------------------------


@BACKENDS
@pytest.mark.parametrize("end", ["down", "untrusted", "blocked", "off"])
async def test_an_app_outlives_its_instance(tmp_path: Path, backend: str, end: str) -> None:
    async with two_instances(tmp_path, backend) as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await k.listings()
        await k.get("1.0.0", OWNER)
        setup = await k.set_up(NOTES_HERE)
        await publish(a.env, tmp_path, "1.1.0")
        assert (await k.listings(OWNER))[0].update_available

        if end == "down":
            k.network.down.add(A)
        elif end == "untrusted":
            await k.trust()
        elif end == "blocked":
            await k.set(BLOCKED_INSTANCES_KEY, [A])
        else:
            await k.set(MODE_KEY, "off")
        releases._cache.clear()
        k.restart()
        k.network.targets()

        # Whoever has it sees it and can use it, but there is no update.
        [mine] = await k.listings(OWNER)
        assert (mine.installed_version, mine.update_available) == ("1.0.0", False)
        page = await k.product(who=OWNER)
        assert (page.got is not None, page.can_install) == (True, [])
        assert [item.update for item in page.audiences] == [None]
        assert (await k.packages.get_configuration(OWNER, setup)).package_version == "1.0.0"
        icon = page.icon_url.rpartition("/")[2]
        assert await k.catalog.store_media(OWNER, NOTES_HERE, "1.0.0", icon) is not None
        await k.set_up(NOTES_HERE)
        code = "instance_unavailable" if end == "down" else "not_offered"
        assert await refused(k.store.update(OWNER, NOTES_HERE, "1.1.0")) == (409, code)

        # Nobody else gets it, although this instance has the release.
        assert await refused(k.get("1.0.0")) == (409, code)
        instances = (await k.catalog.catalog(OTHER)).instances
        if end == "down":
            assert [item.model_dump() for item in instances] == [
                {"instance": "a.example.org", "status": "unreachable", "asking": False}
            ]
            other = await k.product()
            assert (other.install_blocked, other.can_install) == ("instance_unreachable", [])
        else:
            assert instances == []
            assert await k.listings() == []
            assert await k.catalog.product(OTHER, NOTES_HERE) is None
            # Not one question was sent.
            assert k.network.targets() == []
            assert await k.rows(FederationPackageCatalogRow) == []

        for item in await k.packages.read_configurations(OWNER):
            plan = await k.packages.create_plan(
                OWNER,
                PackagePlanRequest(
                    package_id=NOTES_HERE, action="remove", configuration_id=item.id
                ),
            )
            done = await k.packages.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
            assert done.status == "applied"
        await k.store.lifecycle.remove(OWNER, NOTES_HERE, "user", None)
        assert await k.catalog.product(OWNER, NOTES_HERE) is None or end == "down"


async def test_an_archive_that_is_here_is_no_offer(tmp_path: Path) -> None:
    """Its copy of the listing is fresh and the archive is here. A still decides."""
    async with two_instances(tmp_path, "sqlite") as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await k.listings()
        await k.get("1.0.0", OWNER)
        await a.offer(offered=False)
        assert await refused(k.get("1.0.0")) == (409, "not_offered")
        assert len(await k.rows(PackageAudienceRow)) == 1


async def test_a_waiting_update_needs_the_offer(tmp_path: Path) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await k.listings()
        await k.get("1.0.0", OWNER)
        await publish(a.env, tmp_path, "1.1.0", hosts=["api.example.net"])
        await k.listings()
        await k.store.update(OWNER, NOTES_HERE, "1.1.0")
        [mine] = (await k.product(who=OWNER)).audiences
        assert mine.pending_version == "1.1.0"

        await a.store.withdraw(OWNER, PACKAGE_ID, "1.1.0")
        reviewed = [ExpectedAudience("user", None, "1.0.0")]
        accept = k.store.update(OWNER, NOTES_HERE, "1.1.0", accept=True, expected=reviewed)
        assert await refused(accept) == (409, "not_offered")
        [mine] = (await k.product(who=OWNER)).audiences
        assert (mine.version, mine.update) == ("1.0.0", None)


async def test_an_instance_that_hangs_holds_up_nobody(tmp_path: Path) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await k.trust(A, C)
        never = asyncio.Event()

        async def hang(origin: InstanceOrigin, target: str) -> None:
            if origin == C:
                await never.wait()

        k.network.before = hang
        refreshing = asyncio.create_task(k.store.instances.refresh())
        async with asyncio.timeout(20):
            while True:
                catalog = await k.catalog.catalog(OTHER)
                state = {item.instance: item.status for item in catalog.instances}
                if state["a.example.org"] == "ok":
                    break
                await asyncio.sleep(0.01)
            assert state["c.example.org"] == "loading"
            assert "federated" in [item.source for item in catalog.listings]
            await k.get("1.0.0")
        refreshing.cancel()


async def test_the_store_asks_again_in_the_background(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()

        async def look() -> list[tuple[str, bool]]:
            """Open the Store, and wait for what that asked in the background."""
            shown = (await k.catalog.catalog(OTHER)).instances
            for task in list(k.store.instances._asking.values()):
                await task
            return [(item.status, item.asking) for item in shown]

        assert await look() == [("loading", True)]
        assert await look() == [("ok", False)]
        # A fresh copy is not asked for again, whoever looks.
        assert k.network.targets() == [PACKAGES_PATH]
        now = instance_catalogs.utc_now()
        monkeypatch.setattr(
            instance_catalogs, "utc_now", lambda: now + timedelta(minutes=5, seconds=1)
        )
        k.network.down.add(A)
        # The page can tell that it should look again, or it would show A as well for long.
        assert await look() == [("ok", True)]
        assert await look() == [("unreachable", False)]
        assert k.network.targets() == [PACKAGES_PATH]
        # What it offered is shown for a week without an answer.
        monkeypatch.setattr(instance_catalogs, "utc_now", lambda: now + timedelta(days=6))
        assert len(await k.listings()) == 1
        monkeypatch.setattr(instance_catalogs, "utc_now", lambda: now + timedelta(days=8))
        # Also before the hourly work clears it.
        assert (await k.catalog.catalog(OTHER)).listings == []
        assert await k.listings() == []
        assert [item.status for item in (await k.catalog.catalog(OTHER)).instances] == [
            "unreachable"
        ]


async def test_a_late_answer_does_not_replace_a_newer_one(tmp_path: Path) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        slow = k.store.instances
        asked, answer = asyncio.Event(), asyncio.Event()

        async def hold(origin: InstanceOrigin, target: str) -> None:
            k.network.before = None
            stale = await a.store.offers.listing(K)
            asked.set()
            await answer.wait()
            k.network.answers[(A, PACKAGES_PATH)] = (200, stale)

        k.network.before = hold
        late = slow.ask(A)
        await asked.wait()
        await a.offer(offered=False)
        k.restart()
        assert await k.listings() == []
        answer.set()
        await late
        assert (await k.catalog.catalog(OTHER)).listings == []
        await slow.aclose()


async def test_a_late_answer_does_not_hide_a_newer_silence(tmp_path: Path) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await k.listings()
        slow = k.store.instances
        asked, answer = asyncio.Event(), asyncio.Event()

        async def hold(origin: InstanceOrigin, target: str) -> None:
            k.network.before = None
            asked.set()
            await answer.wait()
            k.network.down.clear()

        k.network.before = hold
        late = slow.ask(A)
        await asked.wait()
        k.network.down.add(A)
        k.restart()
        assert (await k.listings())[0].install_blocked == "instance_unreachable"
        answer.set()
        await late
        [state] = (await k.catalog.catalog(OTHER)).instances
        assert state.status == "unreachable"
        await slow.aclose()


async def test_a_kept_package_that_cannot_be_read_costs_nobody_the_store(tmp_path: Path) -> None:
    """While controllers of two versions run, one may keep what the other does not know."""
    async with two_instances(tmp_path, "sqlite") as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await k.listings()
        async with k.env.factory() as db:
            copy = await db.get(FederationPackageCatalogRow, A)
            assert copy is not None and copy.packages is not None
            newer = json.loads(json.dumps(copy.packages[0]))
            newer["kind"] = "something new"
            copy.packages, copy.digest = [newer, *copy.packages], "0" * 64
            await db.commit()
        catalog = await k.catalog.catalog(OTHER)
        assert [item.package_id for item in catalog.listings] == [NOTES_HERE]


# --- Storage ------------------------------------------------------------------------------


async def let_a_day_pass(side: Side) -> None:
    """Nobody asked for any release since yesterday."""
    async with side.env.factory() as db:
        await db.execute(
            sa.update(PackageVersionRow).values(
                created_at=instance_catalogs.utc_now() - timedelta(days=2)
            )
        )
        await db.commit()


async def reap(side: Side) -> int:
    return await reap_unused_remote_releases(side.env.factory, side.env.store)


async def a_day_later(side: Side) -> int:
    await let_a_day_pass(side)
    return await reap(side)


@BACKENDS
async def test_only_releases_that_somebody_uses_stay_in_storage(
    tmp_path: Path, backend: str
) -> None:
    async with two_instances(tmp_path, backend) as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await k.listings()
        await k.get("1.0.0", OWNER)
        setup = await k.set_up(NOTES_HERE)
        for version in ("1.1.0", "1.2.0"):
            await publish(a.env, tmp_path, version)
            await k.listings()
            # Whoever has it already causes no download with another version.
            k.network.targets()
            assert await refused(k.get(version, OWNER)) == (409, "already_installed")
            assert k.network.targets() == []
        assert k.stored() == 1
        for version in ("1.1.0", "1.2.0"):
            await k.store.update(OWNER, NOTES_HERE, version)
        assert k.stored() == 3
        # Nothing goes away under somebody who just fetched it.
        assert await reap(k) == 0

        # The setup still runs 1.0.0, and its owner has 1.2.0.
        assert await a_day_later(k) == 1
        assert k.stored() == 2
        assert {
            row.version: (row.withdrawn_at is None, row.storage_ref is not None)
            for row in await k.releases()
        } == {"1.0.0": (True, True), "1.1.0": (False, False), "1.2.0": (True, True)}
        assert (await k.packages.get_configuration(OWNER, setup)).package_version == "1.0.0"
        # An older version moves nobody, so nobody downloads it.
        k.network.targets()
        still = await k.store.update(OWNER, NOTES_HERE, "1.1.0")
        assert [(item.version, item.outcome) for item in still] == [("1.2.0", "unchanged")]
        assert (k.network.targets(), k.stored()) == ([], 2)

        plan = await k.packages.create_plan(
            OWNER,
            PackagePlanRequest(package_id=NOTES_HERE, action="remove", configuration_id=setup),
        )
        await k.packages.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
        await k.store.lifecycle.remove(OWNER, NOTES_HERE, "user", None)
        assert await a_day_later(k) == 2
        assert (k.stored(), len(await k.releases())) == (0, 3)
        assert await k.packages.read_configurations(OWNER) == []

        # It can be read and installed again as before.
        page = await k.product(who=OWNER)
        assert (page.latest_version, page.install_blocked, page.got) == ("1.2.0", None, None)
        assert [item.type for item in page.can_install][0] == "user"
        digest = page.versions[0].release_digest
        await k.get("1.2.0", OWNER, release_digest=digest)
        assert k.stored() == 1
        await k.set_up(NOTES_HERE)


async def test_an_archive_that_was_dropped_pins_its_version(tmp_path: Path) -> None:
    first = notes_release(tmp_path / "first", "1.0.0")
    second = notes_release(tmp_path / "second", "1.0.0", instructions="Something else.")
    async with two_instances(tmp_path, "sqlite") as (_, k):
        lie(k, _package(_version("1.0.0", first)))
        k.network.answers[(A, archive_path("1.0.0"))] = (200, first)
        await k.listings()
        await k.get("1.0.0")
        await k.store.lifecycle.remove(OTHER, NOTES_HERE, "user", None)
        assert await a_day_later(k) == 1
        lie(k, _package(_version("1.0.0", second)))
        k.network.answers[(A, archive_path("1.0.0"))] = (200, second)
        await k.listings()
        assert (await k.product()).install_blocked == "not_usable"
        assert await refused(k.get("1.0.0")) == (409, "store_mismatch")
        assert k.stored() == 0


@asynccontextmanager
async def unused_app(tmp_path: Path, backend: str) -> AsyncIterator[Side]:
    """K has the archive of an app, for which nobody asked since yesterday."""
    async with two_instances(tmp_path, backend) as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await k.listings()
        await k.get("1.0.0")
        await k.store.lifecycle.remove(OTHER, NOTES_HERE, "user", None)
        await let_a_day_pass(k)
        assert k.stored() == 1
        yield k


@BACKENDS
async def test_an_archive_stays_for_whoever_installs_it_now(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with unused_app(tmp_path, backend) as k:
        prepare = audiences.ensure_release_skills

        async def after_a_sweep(*arguments: Any) -> None:
            assert await reap(k) == 0
            await prepare(*arguments)

        monkeypatch.setattr(audiences, "ensure_release_skills", after_a_sweep)
        assert (await k.get("1.0.0", OWNER)).version == "1.0.0"
        assert k.stored() == 1
        await k.set_up(NOTES_HERE)


@BACKENDS
async def test_a_slow_sweep_leaves_what_was_fetched_again(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another controller drops the release that this sweep chose, and somebody fetches it."""
    async with unused_app(tmp_path, backend) as k:
        lock = package_releases.lock_package

        async def after_the_others(db: Any, package_id: str) -> None:
            monkeypatch.setattr(package_releases, "lock_package", lock)
            await db.rollback()
            assert await reap(k) == 1
            offer = await k.store.instances.offer(NOTES_HERE, "1.0.0")
            await releases.import_remote_release(
                k.env.factory, k.env.store, k.store.instances, offer
            )
            await lock(db, package_id)

        monkeypatch.setattr(package_releases, "lock_package", after_the_others)
        assert await reap(k) == 0
        [release] = await k.releases()
        assert (release.withdrawn_at, k.stored()) == (None, 1)


@BACKENDS
async def test_a_slow_delete_leaves_what_was_fetched_again(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sweep chose the old archive. Before it gets there, somebody has a new one."""
    async with unused_app(tmp_path, backend) as k:
        delete = package_releases.reap_withdrawn_payload
        found: list[bool] = []

        async def after_somebody_fetched_it(*arguments: Any) -> bool:
            monkeypatch.setattr(package_releases, "reap_withdrawn_payload", delete)
            # Finishes the delete, and installs the release with its new archive.
            await k.get("1.0.0", OWNER)
            await k.store.lifecycle.remove(OWNER, NOTES_HERE, "user", None)
            found.append(await delete(*arguments))
            return found[-1]

        monkeypatch.setattr(package_releases, "reap_withdrawn_payload", after_somebody_fetched_it)
        await reap(k)
        assert (found, k.stored()) == ([False], 1)
        [release] = await k.releases()
        assert (release.withdrawn_at, release.storage_ref is None) == (None, False)


@BACKENDS
async def test_one_instance_adds_only_so_much_in_a_day(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with two_instances(tmp_path, backend) as (a, k):
        await publish(a.env, tmp_path, "1.0.0")
        await a.offer()
        await k.listings()
        await k.get("1.0.0", OWNER)
        monkeypatch.setattr(releases, "MAX_DAILY_IMPORTS", 2)
        for version in ("1.1.0", "1.2.0"):
            await publish(a.env, tmp_path, version, hosts=[f"api{version}.example.net"])
            await k.listings()
        # An agent that stages one update after the other, which nobody looked at.
        agent = {"agent_id": ATLAS, "creation_origin": AGENT_COMPOSED}
        await k.store.update(OWNER, NOTES_HERE, "1.1.0", **agent)
        k.network.targets()
        call = k.store.update(OWNER, NOTES_HERE, "1.2.0", **agent)
        assert await refused(call) == (409, "import_limit")
        assert k.network.targets() == [PACKAGES_PATH]
        # What is here already can be used by everybody.
        await k.get("1.0.0")
        await let_a_day_pass(k)
        await k.store.update(OWNER, NOTES_HERE, "1.2.0", **agent)
        assert {row.version for row in await k.releases()} == {"1.0.0", "1.1.0", "1.2.0"}


async def test_installs_at_the_same_moment_keep_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):
        for number in range(3):
            data = notes_release(tmp_path, "1.0.0", package_id=f"local.alice.app{number}")
            await publish_personal(a.env, data)
            await a.offer(f"local.alice.app{number}")
        monkeypatch.setattr(releases, "MAX_DAILY_IMPORTS", 1)
        waiting = 0
        together = asyncio.Event()
        fetch = InstanceCatalogs.fetch

        async def all_at_once(self: InstanceCatalogs, offer: Any) -> Any:
            nonlocal waiting
            waiting += 1
            if waiting == 3:
                together.set()
            await together.wait()
            return await fetch(self, offer)

        monkeypatch.setattr(InstanceCatalogs, "fetch", all_at_once)
        found = await k.listings()
        done = await asyncio.wait_for(
            asyncio.gather(
                *(k.get("1.0.0", package_id=item.package_id) for item in found),
                return_exceptions=True,
            ),
            timeout=60,
        )
        refusals = [item.code for item in done if isinstance(item, PackageError)]
        assert refusals == ["import_limit"] * 2
        assert (len(await k.releases()), k.stored()) == (1, 1)


async def test_a_failed_delete_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with unused_app(tmp_path, "sqlite") as k:

        async def fail(namespace: str, object_id: str, filename: str) -> None:
            raise OSError("The storage does not answer")

        with monkeypatch.context() as broken:
            broken.setattr(k.env.store, "async_delete", fail)
            assert await reap(k) == 0
            # What is on its way out is given to nobody, and not forgotten either.
            k.network.targets()
            assert await refused(k.get("1.0.0")) == (409, "release_unavailable")
            assert (k.network.targets(), k.stored()) == ([PACKAGES_PATH], 1)
        assert (await k.get("1.0.0")).version == "1.0.0"
        [release] = await k.releases()
        assert (release.withdrawn_at, k.stored()) == (None, 1)
        await k.product()


# --- With federation off ------------------------------------------------------------------


async def test_nothing_changes_while_this_instance_does_not_federate(tmp_path: Path) -> None:
    async with two_instances(tmp_path, "sqlite") as (_, k):
        await k.set(MODE_KEY, "off")
        with_switch_off = await k.catalog.catalog(OTHER)
        plain = StoreCatalogService(
            PackageService(PackageRuntime(k.env.factory, k.env.store, k.env.official_store))
        )
        assert await plain.catalog(OTHER) == with_switch_off
        assert with_switch_off.instances == []
        await k.store.instances.refresh()
        assert await k.catalog.product(OTHER, NOTES_HERE) is None
        assert await refused(k.get("1.0.0")) == (409, "not_offered")
        assert k.network.asked == []


# --- The archive with its ID here ---------------------------------------------------------


async def test_the_app_names_itself_by_its_id_here(tmp_path: Path) -> None:
    data = notes_release(
        tmp_path,
        "1.0.0",
        config_actions=True,
        blocks=[photos(OWN_LABEL)],
        rich={"actions": {"save": saving(OWN_LABEL)}},
        hosts=["api.example.net"],
        instructions=f"Label {OWN_LABEL}, not local__alice__notes_old. Load pkg.{PACKAGE_ID}.notes, "
        f"not {PACKAGE_ID}-old.",
    )
    release = adapt_release(data, remote_id=PACKAGE_ID, local_id=NOTES_HERE, version="1.0.0")
    assert release.data == adapt_archive(
        ZipPackageFiles(data), remote_id=PACKAGE_ID, local_id=NOTES_HERE
    )
    files = ZipPackageFiles(release.data)
    [skill] = files.skill_archives.values()
    texts = [
        *(files.read_text(path) for path in files.list() if not path.endswith(".cognispkg")),
        *(content.decode() for content in skill.values()),
    ]
    whole = "\n".join(texts)
    own = OWN_LABEL.replace("local__alice__notes", NOTES_HERE.replace(".", "__"))
    assert own_purpose(NOTES_HERE, own) and not own_purpose(NOTES_HERE, OWN_LABEL)
    for kept in ("local__alice__notes_old", f"{PACKAGE_ID}-old", f"pkg.{NOTES_HERE}.notes", own):
        assert kept in whole
    rest = whole.replace("local__alice__notes_old", "").replace(f"{PACKAGE_ID}-old", "")
    assert "alice" not in rest
    # The program carries its label too.
    assert any(own in content.decode() for path, content in skill.items() if path.endswith(".py"))


async def test_an_app_cannot_use_the_labels_of_its_namesake_here(tmp_path: Path) -> None:
    data = notes_release(tmp_path, "1.0.0", config_actions=True, blocks=[photos(OWN_LABEL)])
    path = "documents/notes.json"
    escaped = _changed(
        data,
        lambda entries: entries.update(
            {path: entries[path].replace(b"local__alice", b"local\\u005f_alice")}
        ),
    )
    assert b"u005f" in ZipPackageFiles(escaped).read_bytes(path, 10_000)
    with pytest.raises(PackageError) as caught:
        adapt_release(escaped, remote_id=PACKAGE_ID, local_id=NOTES_HERE, version="1.0.0")
    assert caught.value.code == "validation_failed"


# --- Agents -------------------------------------------------------------------------------


async def test_agents_do_all_of_it_with_the_package_tools(tmp_path: Path) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):

        def tools(side: Side) -> dict[str, Any]:
            return build_package_tool_handlers(
                lambda: side.packages, RuntimeAccessContext(user_email=OWNER, agent_id=ATLAS)
            )

        there, here = tools(a), tools(k)
        await publish(a.env, tmp_path, "1.0.0")
        change = {"package_id": PACKAGE_ID, "offer_to_instances": True}
        assert (await there["package_publish"](change, STEP))["error"] == "consent_required"
        assert await there["package_publish"](change, OWNER_CHAT) == {
            "package_id": PACKAGE_ID,
            "offered_to_instances": True,
        }
        assert (await there["package_list"]({}, OWNER_CHAT))["offered_to_instances"] == [PACKAGE_ID]
        for odd in ({}, {"package_id": PACKAGE_ID}, {**change, "archive_artifact_id": "art_x"}):
            assert (await there["package_publish"](odd, OWNER_CHAT))["error"] == "invalid_request"

        await k.store.instances.refresh()
        listed = await here["package_list"]({}, OWNER_CHAT)
        assert listed["instances"] == [{"instance": "a.example.org", "status": "ok"}]
        [found] = listed["instance_packages"]
        assert found["publisher"]["handle"] == "@alice@a.example.org"
        assert (found["reviewed_by_cognis_store"], "capabilities" in str(found)) == (False, False)
        read = await here["package_get"]({"package_id": found["package_id"]}, OWNER_CHAT)
        assert [item["code"] for item in read["inspected"]["capabilities"]] == [
            "creates_schedules",
            "runs_agents",
        ]
        wanted = {
            "package_id": found["package_id"],
            "version": read["inspected"]["version"],
            "release_digest": read["inspected"]["release_digest"],
        }
        assert (await here["package_install"](wanted, STEP))["error"] == "consent_required"
        assert (await here["package_install"](wanted, OWNER_CHAT))["version"] == "1.0.0"
        await publish(a.env, tmp_path, "1.0.1")
        await k.store.instances.refresh()
        moved = await here["package_update"](
            {"package_id": found["package_id"], "version": "1.0.1"}, OWNER_CHAT
        )
        assert [item["outcome"] for item in moved["changes"]] == ["updated"]
        removed = await here["package_uninstall"]({"package_id": found["package_id"]}, OWNER_CHAT)
        assert removed["removed"]

        # Ending it needs no such consent.
        change["offer_to_instances"] = False
        assert await there["package_publish"](change, STEP) == {
            "package_id": PACKAGE_ID,
            "offered_to_instances": False,
        }
        k.network.down.add(A)
        read = await here["package_get"]({"package_id": found["package_id"]}, OWNER_CHAT)
        assert read["error"] in {
            "package_not_found",
            "package_not_installed",
            "instance_unavailable",
        }


async def test_publishing_and_offering_in_one_call(tmp_path: Path) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):
        handlers = build_package_tool_handlers(
            lambda: a.packages, RuntimeAccessContext(user_email=OWNER, agent_id=ATLAS)
        )
        archive = await upload_as_agent(a.env, notes_release(tmp_path, "1.0.0"))
        request = {"archive_artifact_id": archive, "offer_to_instances": True}
        dry = {**request, "validate_only": True}
        assert (await handlers["package_publish"](dry, OWNER_CHAT))["error"] == "invalid_request"
        done = await handlers["package_publish"](request, OWNER_CHAT)
        # Published for its owner only, so there is nothing to offer.
        assert (done["published"], done["offer"]["error"]) == (True, "not_visible_to_everyone")
        assert await k.listings() == []


async def test_a_long_offer_is_cut_and_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with two_instances(tmp_path, "sqlite") as (a, k):
        for number in range(3):
            package_id = f"local.alice.app{number}"
            await publish_personal(a.env, notes_release(tmp_path, "1.0.0", package_id=package_id))
            await a.offer(package_id)
        whole = await a.store.offers.listing(K)
        monkeypatch.setattr("cognis.core.packages.offers.MAX_OFFER_BYTES", len(whole) + 1000)
        listed = json.loads(await a.store.offers.listing(K))["packages"]
        assert [item["id"] for item in listed] == ["local.alice.app2", "local.alice.app1"]
        assert len(await k.listings()) == 2


async def test_offers_need_no_federation_service(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        offers = PackageOffers(env.factory, env.store, None)
        assert not await offers.available()
        assert json.loads(await offers.listing(K))["packages"] == []
