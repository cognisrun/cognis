"""An app's source: release, export and import.

The person's own app has one source, a file whose revisions are its versions. A release
validates it, writes the next revision, publishes the version and plans each setup's
update without applying it. Every test runs on SQLite and, with
``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest, PackageReleaseRequest
from cognis.core.content_lifecycle import ContentLifecycleService, LifecycleActor
from cognis.core.packages import releases, sources
from cognis.core.packages.files import pack_archive
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageService
from cognis.core.packages.sources import archive_files, release_package
from cognis.store.models import ArtifactRecordRow, PackageConfigurationRow, PackageVersionRow
from tests.unit.instance_package_fixtures import notes_release
from tests.unit.package_env import ATLAS, OTHER, OWNER, PackageEnv, package_env
from tests.unit.test_package_app_ownership import file_head
from tests.unit.test_package_instances import service, upload

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
APP = "local.alice.notes"
NOTES = {"ledger": True, "config_actions": True}


async def refused(call: Any) -> tuple[int, str]:
    with pytest.raises(PackageError) as caught:
        await call
    return caught.value.status, caught.value.code


async def own_app(env: PackageEnv, tmp_path: Path) -> tuple[PackageService, str, str]:
    """The owner publishes their own Notes from a file, gets it and sets it up: the
    service, the setup's ID and the app's source file."""
    packages = service(env)
    source = await upload(env, notes_release(tmp_path, "1.0.0", **NOTES), owner=OWNER)
    assert (await packages.store.publish(OWNER, source, "private", [])).published
    await packages.store.install(OWNER, APP, "1.0.0", "user")
    plan = await packages.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {"package_id": APP, "action": "configure", "config": {"agent_id": ATLAS, "actions": {}}}
        ),
    )
    result = await packages.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
    assert result.status == "applied", result
    return packages, str(result.configuration_id), source


async def release_row(env: PackageEnv, version: str) -> PackageVersionRow:
    async with env.factory() as db:
        row = await db.get(PackageVersionRow, (APP, version))
    assert row is not None
    return row


async def versions(env: PackageEnv) -> list[str]:
    async with env.factory() as db:
        return sorted(
            await db.scalars(
                sa.select(PackageVersionRow.version).where(PackageVersionRow.package_id == APP)
            )
        )


async def source_files(env: PackageEnv, artifact_id: str) -> dict[str, bytes]:
    async with env.factory() as db:
        record = await db.get(ArtifactRecordRow, artifact_id)
    assert record is not None and record.owner_email == OWNER
    data, _ = await env.store.async_load(record.namespace, record.object_id, record.filename)
    return archive_files(data)


async def lineage_of(env: PackageEnv, artifact_id: str) -> str:
    async with env.factory() as db:
        record = await db.get(ArtifactRecordRow, artifact_id)
    assert record is not None
    return str(record.lineage_id or record.artifact_id)


async def revisions_of(env: PackageEnv, lineage: str) -> list[str]:
    async with env.factory() as db:
        return sorted(
            await db.scalars(
                sa.select(ArtifactRecordRow.artifact_id).where(
                    sa.or_(
                        ArtifactRecordRow.lineage_id == lineage,
                        ArtifactRecordRow.artifact_id == lineage,
                    )
                )
            )
        )


def trash() -> Any:
    return LifecycleActor(kind="person", email=OWNER)


@BACKENDS
async def test_a_release_makes_the_next_version_from_the_source_and_applies_nothing(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        packages, configuration_id, source = await own_app(env, tmp_path)
        lineage = await lineage_of(env, source)

        # Export gives the app's source file itself.
        exported, version = await packages.store.export(OWNER, APP, None)
        assert (exported, version) == (source, "1.0.0")

        # Edited elsewhere and imported: the next patch version, from that archive.
        files = await source_files(env, exported)
        edited = {**files, "README.md": b"My own notes", "docs/extra.md": b"More"}
        imported = await upload(env, pack_archive(edited), owner=OWNER)
        released = await release_package(
            packages, OWNER, PackageReleaseRequest(package_id=APP, source_artifact_id=imported)
        )
        assert released.version == "1.0.1" and not released.waiting_for_ok
        assert await lineage_of(env, released.source_artifact_id) == lineage
        (planned,) = released.plans
        assert planned.configuration_id == configuration_id and planned.plan is not None
        assert planned.plan.status == "pending" and planned.plan.package_version == "1.0.1"
        row = await release_row(env, "1.0.1")
        assert row.source_artifact_id == released.source_artifact_id
        # Nothing applied: the setup stays on its version.
        async with env.factory() as db:
            configuration = await db.get(PackageConfigurationRow, configuration_id)
        assert configuration is not None and configuration.package_version == "1.0.0"

        # The round trip: exporting again gives the imported source, as released.
        again, version = await packages.store.export(OWNER, APP, None)
        assert (again, version) == (released.source_artifact_id, "1.0.1")
        files = await source_files(env, again)
        assert files["README.md"] == b"My own notes"
        assert json.loads(files["cognis-package.json"])["version"] == "1.0.1"
        assert b"## [1.0.1]" in files["CHANGELOG.md"]

        # In place: files over the current source, an explicit version.
        inline = await release_package(
            packages,
            OWNER,
            PackageReleaseRequest(
                package_id=APP,
                files={"README.md": "Notes, mine", "docs/extra.md": None},
                version="1.2.0",
            ),
        )
        assert inline.version == "1.2.0"
        files = await source_files(env, inline.source_artifact_id)
        assert files["README.md"] == b"Notes, mine" and "docs/extra.md" not in files
        assert await lineage_of(env, inline.source_artifact_id) == lineage

        # A version asked for that exists, and a source that does not validate, write nothing.
        heads = (await file_head(env, lineage)).artifact_id
        assert await refused(
            release_package(
                packages,
                OWNER,
                PackageReleaseRequest(package_id=APP, files={"README.md": "x"}, version="1.2.0"),
            )
        ) == (409, "version_exists")
        assert await refused(
            release_package(
                packages,
                OWNER,
                PackageReleaseRequest(package_id=APP, files={"cognis-package.json": "{"}),
            )
        ) == (422, "source_invalid")
        broken = {**json.loads(files["cognis-package.json"]), "resources": [{"kind": "nope"}]}
        assert await refused(
            release_package(
                packages,
                OWNER,
                PackageReleaseRequest(
                    package_id=APP, files={"cognis-package.json": json.dumps(broken)}
                ),
            )
        ) == (422, "validation_failed")
        assert await versions(env) == ["1.0.0", "1.0.1", "1.2.0"]
        assert (await file_head(env, lineage)).artifact_id == heads


@BACKENDS
async def test_only_the_owner_releases_their_app(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        packages, _configuration_id, _source = await own_app(env, tmp_path)
        change = PackageReleaseRequest(package_id=APP, files={"README.md": "x"})
        # An agent outside the owner's own chat does not release.
        assert await refused(
            release_package(
                packages, OWNER, change, agent_id=ATLAS, creation_origin="agent_composed"
            )
        ) == (403, "consent_required")
        # Another person's app, and an app that comes with Cognis, read as missing.
        assert await refused(release_package(packages, OTHER, change)) == (
            404,
            "package_not_found",
        )
        assert await refused(
            release_package(
                packages,
                OWNER,
                PackageReleaseRequest(package_id="cognis.journal", files={"README.md": "x"}),
            )
        ) == (404, "package_not_found")
        # Another person's file is not a source the owner can import.
        theirs = await upload(env, notes_release(tmp_path / "theirs", "1.1.0"), owner=OTHER)
        assert await refused(
            release_package(
                packages, OWNER, PackageReleaseRequest(package_id=APP, source_artifact_id=theirs)
            )
        ) == (404, "artifact_not_found")
        assert await versions(env) == ["1.0.0"]


@BACKENDS
async def test_a_release_made_from_a_source_that_moved_meanwhile_is_refused(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        packages, _configuration_id, _source = await own_app(env, tmp_path)
        publish = sources.publish_source
        once: list[bool] = []

        async def another_release_first(*args: Any, **kwargs: Any) -> Any:
            if not once:
                once.append(True)
                other = await release_package(
                    packages,
                    OWNER,
                    PackageReleaseRequest(package_id=APP, files={"README.md": "Theirs"}),
                )
                assert other.version == "1.0.1"
            return await publish(*args, **kwargs)

        monkeypatch.setattr(sources, "publish_source", another_release_first)
        # Both pick 1.0.1: the version the other release took is a lost race to retry,
        # not a fault of this valid source.
        assert await refused(
            release_package(
                packages,
                OWNER,
                PackageReleaseRequest(package_id=APP, files={"README.md": "Mine"}),
            )
        ) == (409, "release_changed")
        assert await versions(env) == ["1.0.0", "1.0.1"]
        exported, _version = await packages.store.export(OWNER, APP, None)
        assert (await source_files(env, exported))["README.md"] == b"Theirs"


@BACKENDS
async def test_a_personal_app_with_a_source_publishes_only_from_it(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        packages, _configuration_id, source = await own_app(env, tmp_path)
        files = await source_files(env, source)
        manifest = {**json.loads(files["cognis-package.json"]), "version": "1.0.1"}
        changelog = files["CHANGELOG.md"].decode() + "\n## [1.0.1] - 2026-12-18\n\n- Other.\n"
        unrelated = await upload(
            env,
            pack_archive(
                {
                    **files,
                    "cognis-package.json": json.dumps(manifest).encode(),
                    "CHANGELOG.md": changelog.encode(),
                }
            ),
            owner=OWNER,
        )
        lineage = await lineage_of(env, source)
        # Publishing a file from elsewhere is refused: it is imported with the owner's
        # OK, through package_release.
        assert await refused(packages.store.publish(OWNER, unrelated, "private", [])) == (
            409,
            "source_elsewhere",
        )
        assert await versions(env) == ["1.0.0"]
        assert len(await revisions_of(env, lineage)) == 1
        released = await release_package(
            packages, OWNER, PackageReleaseRequest(package_id=APP, source_artifact_id=unrelated)
        )
        assert released.version == "1.0.1"
        assert await lineage_of(env, released.source_artifact_id) == lineage
        exported, version = await packages.store.export(OWNER, APP, None)
        assert (exported, version) == (released.source_artifact_id, "1.0.1")


async def test_a_release_whose_base_is_no_longer_the_newest_leaves_nothing_on_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two writers: B reads the releases, A releases, B reads the source head. B's
    version would be made from the older release over A's head: refused under the
    package fence, and B's source revision goes with it."""
    async with package_env(tmp_path, "postgres") as env:
        packages, _configuration_id, source = await own_app(env, tmp_path)
        lineage = await lineage_of(env, source)
        head = sources.source_head
        theirs: list[Any] = []

        async def another_release_between(db: Any, owner: str, rows: Any) -> Any:
            if not theirs:
                theirs.append(None)
                theirs[0] = await release_package(
                    packages,
                    OWNER,
                    PackageReleaseRequest(package_id=APP, files={"README.md": "Theirs"}),
                )
            return await head(db, owner, rows)

        monkeypatch.setattr(sources, "source_head", another_release_between)
        assert await refused(
            release_package(
                packages,
                OWNER,
                PackageReleaseRequest(package_id=APP, files={"README.md": "Mine"}, version="1.1.0"),
            )
        ) == (409, "release_changed")
        assert theirs[0].version == "1.0.1"
        assert await versions(env) == ["1.0.0", "1.0.1"]
        assert await revisions_of(env, lineage) == sorted([source, theirs[0].source_artifact_id])
        exported, _version = await packages.store.export(OWNER, APP, None)
        assert exported == theirs[0].source_artifact_id
        assert (await source_files(env, exported))["README.md"] == b"Theirs"


async def test_two_releases_from_one_source_publish_one_version_on_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, "postgres") as env:
        packages, _configuration_id, source = await own_app(env, tmp_path)
        lineage = await lineage_of(env, source)
        publish = sources.publish_source
        both_read = asyncio.Barrier(2)

        async def after_both_read(*args: Any, **kwargs: Any) -> Any:
            await both_read.wait()
            return await publish(*args, **kwargs)

        monkeypatch.setattr(sources, "publish_source", after_both_read)
        results = await asyncio.wait_for(
            asyncio.gather(
                *(
                    release_package(
                        packages,
                        OWNER,
                        PackageReleaseRequest(package_id=APP, files={"README.md": text}),
                    )
                    for text in ("One", "Two")
                ),
                return_exceptions=True,
            ),
            timeout=60,
        )
        won = [item for item in results if not isinstance(item, BaseException)]
        lost = [item for item in results if isinstance(item, BaseException)]
        assert len(won) == 1 and len(lost) == 1, results
        assert isinstance(lost[0], PackageError) and lost[0].code == "release_changed"
        assert await versions(env) == ["1.0.0", "1.0.1"]
        assert await revisions_of(env, lineage) == sorted([source, won[0].source_artifact_id])
        assert (await release_row(env, "1.0.1")).source_artifact_id == won[0].source_artifact_id


@BACKENDS
async def test_two_first_publishes_of_a_personal_app_keep_one_source(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B checks out before A records the app's first source; B's own unrelated source is
    refused when it records, under the package fence."""
    async with package_env(tmp_path, backend) as env:
        first = await upload(env, notes_release(tmp_path / "a", "1.0.0"), owner=OWNER)
        second = await upload(env, notes_release(tmp_path / "b", "1.0.1"), owner=OWNER)
        store_payload = releases._store_release_payload
        order: list[str] = []

        async def publish(artifact_id: str) -> Any:
            return await releases.publish(env.factory, env.store, OWNER, artifact_id, "private", [])

        async def first_one_records_meanwhile(*args: Any) -> None:
            if args[3] == "1.0.1" and not order:
                order.append("first")
                assert (await publish(first)).published
            await store_payload(*args)

        monkeypatch.setattr(releases, "_store_release_payload", first_one_records_meanwhile)
        assert await refused(publish(second)) == (409, "source_elsewhere")
        assert order == ["first"]
        assert await versions(env) == ["1.0.0"]
        assert (await release_row(env, "1.0.0")).source_artifact_id == first


@BACKENDS
async def test_a_release_whose_source_file_is_gone_is_not_recorded(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The uploaded file disappears after it was read, before the release is recorded:
    no release may name a source that is gone."""
    async with package_env(tmp_path, backend) as env:
        artifact_id = await upload(env, notes_release(tmp_path, "1.0.0"), owner=OWNER)
        store_payload = releases._store_release_payload

        async def gone_meanwhile(*args: Any) -> None:
            async with env.factory() as db:
                await db.execute(
                    sa.delete(ArtifactRecordRow).where(ArtifactRecordRow.artifact_id == artifact_id)
                )
                await db.commit()
            await store_payload(*args)

        monkeypatch.setattr(releases, "_store_release_payload", gone_meanwhile)
        assert await refused(
            releases.publish(env.factory, env.store, OWNER, artifact_id, "private", [])
        ) == (409, "release_changed")
        assert await versions(env) == []


async def test_a_release_whose_source_goes_to_trash_meanwhile_is_not_recorded_on_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trash holds the uploaded file's locks while the release is being recorded: the
    release waits for it and then refuses, rather than naming a file in Trash."""
    async with package_env(tmp_path, "postgres") as env:
        artifact_id = await upload(env, notes_release(tmp_path, "1.0.0"), owner=OWNER)
        trash_locked, trash_may_commit, recording = (asyncio.Event() for _ in range(3))

        async def hold_the_trash(_session: Any) -> None:
            trash_locked.set()
            await trash_may_commit.wait()

        lock_rows = releases.lock_content_rows

        async def lock_after_signal(*args: Any, **kwargs: Any) -> None:
            recording.set()
            await lock_rows(*args, **kwargs)

        monkeypatch.setattr(releases, "lock_content_rows", lock_after_signal)
        trashing = asyncio.create_task(
            ContentLifecycleService(session_factory=env.factory, artifact_store=env.store).trash(
                trash(), "artifact", artifact_id, guard=hold_the_trash
            )
        )
        await asyncio.wait_for(trash_locked.wait(), 30)
        publishing = asyncio.create_task(
            releases.publish(env.factory, env.store, OWNER, artifact_id, "private", [])
        )
        signal = asyncio.create_task(recording.wait())
        await asyncio.wait({publishing, signal}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
        signal.cancel()
        trash_may_commit.set()
        await trashing
        assert await refused(publishing) == (409, "release_changed")
        assert await versions(env) == []


@BACKENDS
async def test_an_app_whose_source_is_in_trash_gets_no_second_source(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        packages = service(env)
        source = await upload(env, notes_release(tmp_path, "1.0.0"), owner=OWNER)
        assert (await packages.store.publish(OWNER, source, "private", [])).published
        await ContentLifecycleService(session_factory=env.factory, artifact_store=env.store).trash(
            trash(), "artifact", source
        )

        # Releasing from it and publishing a file from elsewhere both wait for a restore.
        with pytest.raises(PackageError) as caught:
            await release_package(
                packages, OWNER, PackageReleaseRequest(package_id=APP, files={"README.md": "Mine"})
            )
        assert (caught.value.status, caught.value.code, caught.value.details) == (
            409,
            "source_in_trash",
            {"source_artifact_id": source},
        )
        elsewhere = await upload(env, notes_release(tmp_path / "elsewhere", "1.1.0"), owner=OWNER)
        assert await refused(packages.store.publish(OWNER, elsewhere, "private", [])) == (
            409,
            "source_in_trash",
        )
        assert await versions(env) == ["1.0.0"]
