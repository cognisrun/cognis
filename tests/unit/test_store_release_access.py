"""What an update may touch and what a release's visibility still lets people read (B7)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.core.packages import audiences
from cognis.store.models import PackageAudienceRow, PackageReleaseSkillRow, SkillVersionRow
from tests.unit.instance_package_fixtures import PACKAGE_ID
from tests.unit.package_env import OTHER, OWNER, STRANGER, PackageEnv, package_env
from tests.unit.test_package_instances import seed_team
from tests.unit.test_store_publishing_routes import (
    BACKENDS,
    PRODUCT,
    STORE,
    USER,
    code_of,
    publish,
    store_as,
)

pytestmark = pytest.mark.asyncio


@BACKENDS
async def test_update_and_accept_only_touch_what_the_caller_was_shown(
    tmp_path: Path, backend: str
) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
    ):
        first = await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        assert first.status_code == 200, first.text
        install = {"version": "1.0.0", "audience": USER}
        assert (await bob.post(f"{PRODUCT}/install", json=install)).status_code == 200

        # A release the caller cannot see is as absent for update as for reading.
        second = await publish(alice, env, tmp_path, "1.1.0", hosts=["a.example.org"])
        assert second.status_code == 200, second.text
        assert code_of(await bob.post(f"{PRODUCT}/update", json={"version": "1.1.0"})) == (
            404,
            "package_not_found",
        )
        reviewed = [{"audience": USER, "from_version": "1.0.0"}]
        assert code_of(
            await bob.post(
                f"{PRODUCT}/update",
                json={"version": "1.1.0", "accept": True, "expected": reviewed},
            )
        ) == (409, "pending_changed")

        # Accepting never stages: with 1.1.0 pending, accepting 1.2.0 changes nothing.
        shown = await alice.patch(
            f"{PRODUCT}/visibility",
            json={"visibility": "everyone", "version": "1.1.0"},
        )
        assert shown.status_code == 200, shown.text
        staged = await bob.post(f"{PRODUCT}/update", json={"version": "1.1.0"})
        assert [change["outcome"] for change in staged.json()["changes"]] == ["pending"]
        third = await publish(
            alice, env, tmp_path, "1.2.0", visibility="everyone", hosts=["b.example.org"]
        )
        assert third.status_code == 200, third.text
        assert code_of(
            await bob.post(
                f"{PRODUCT}/update",
                json={"version": "1.2.0", "accept": True, "expected": reviewed},
            )
        ) == (409, "pending_changed")
        assert (await bob.get(PRODUCT)).json()["got"] == {
            "version": "1.0.0",
            "pending_version": "1.1.0",
        }


@BACKENDS
async def test_making_a_release_private_ends_store_access_but_keeps_the_got_copy(
    tmp_path: Path, backend: str
) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
    ):
        shared = await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        assert shared.status_code == 200, shared.text
        media = f"{PRODUCT}/versions/1.0.0/media/media/icon.svg"
        image = await bob.get(media)
        assert image.status_code == 200 and image.headers["cache-control"] == "no-store"
        install = {"version": "1.0.0", "audience": USER}
        assert (await bob.post(f"{PRODUCT}/install", json=install)).status_code == 200

        private = await alice.patch(f"{PRODUCT}/visibility", json={"visibility": "private"})
        assert private.status_code == 200, private.text
        assert (await bob.get(PRODUCT)).status_code == 404
        assert (await bob.get(media)).status_code == 404
        assert (await bob.get(f"{STORE}/catalog")).json()["listings"] == []
        async with env.factory() as db:
            got = await db.scalar(
                sa.select(PackageAudienceRow).where(PackageAudienceRow.audience_ref == OTHER)
            )
        assert got is not None and got.removed_at is None


async def skill_rows(env: PackageEnv, version: str) -> tuple[int, int]:
    """(release skill rows of one version, all skill versions)."""
    async with env.factory() as db:
        release = await db.scalar(
            sa.select(sa.func.count())
            .select_from(PackageReleaseSkillRow)
            .where(PackageReleaseSkillRow.version == version)
        )
        total = await db.scalar(sa.select(sa.func.count()).select_from(SkillVersionRow))
    return release or 0, total or 0


@BACKENDS
async def test_update_to_a_withdrawn_release_writes_nothing(tmp_path: Path, backend: str) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
    ):
        assert (
            await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        ).status_code == 200
        install = {"version": "1.0.0", "audience": USER}
        assert (await bob.post(f"{PRODUCT}/install", json=install)).status_code == 200
        assert (
            await publish(alice, env, tmp_path, "1.1.0", visibility="everyone")
        ).status_code == 200
        assert (await alice.post(f"{PRODUCT}/versions/1.1.0/withdraw")).status_code == 204
        before = await skill_rows(env, "1.1.0")

        response = await bob.post(f"{PRODUCT}/update", json={"version": "1.1.0"})

        assert code_of(response) == (404, "package_not_found")
        assert before[0] == 0
        assert await skill_rows(env, "1.1.0") == before


@BACKENDS
async def test_update_rechecks_visibility_under_the_fence_before_writing_skills(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
    ):
        assert (
            await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        ).status_code == 200
        install = {"version": "1.0.0", "audience": USER}
        assert (await bob.post(f"{PRODUCT}/install", json=install)).status_code == 200
        assert (
            await publish(alice, env, tmp_path, "1.1.0", visibility="everyone")
        ).status_code == 200
        before = await skill_rows(env, "1.1.0")

        prepare = audiences.prepare_release_skills

        async def narrowed_meanwhile(*args: Any) -> Any:
            prepared = await prepare(*args)
            private = await alice.patch(
                f"{PRODUCT}/visibility", json={"visibility": "private", "version": "1.1.0"}
            )
            assert private.status_code == 200, private.text
            return prepared

        monkeypatch.setattr(audiences, "prepare_release_skills", narrowed_meanwhile)
        response = await bob.post(f"{PRODUCT}/update", json={"version": "1.1.0"})

        assert code_of(response) == (404, "package_not_found")
        assert await skill_rows(env, "1.1.0") == before
        async with env.factory() as db:
            row = await db.scalar(
                sa.select(PackageAudienceRow).where(PackageAudienceRow.audience_ref == OTHER)
            )
        assert row is not None and (row.version, row.pending_version) == ("1.0.0", None)


@BACKENDS
async def test_accept_is_all_or_nothing_across_audiences(tmp_path: Path, backend: str) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
    ):
        team = await seed_team(env)
        project = {"type": "project", "id": team}
        assert (
            await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        ).status_code == 200
        for audience in (USER, project):
            installed = await bob.post(
                f"{PRODUCT}/install", json={"version": "1.0.0", "audience": audience}
            )
            assert installed.status_code == 200, installed.text
        second = await publish(
            alice, env, tmp_path, "1.1.0", visibility="everyone", hosts=["a.example.org"]
        )
        assert second.status_code == 200, second.text
        staged = await bob.post(f"{PRODUCT}/update", json={"version": "1.1.0"})
        assert sorted(change["outcome"] for change in staged.json()["changes"]) == [
            "pending",
            "pending",
        ]

        # Now only the person can still receive 1.1.0; the project can not.
        narrowed = await alice.patch(
            f"{PRODUCT}/visibility",
            json={"visibility": "people", "targets": [OTHER], "version": "1.1.0"},
        )
        assert narrowed.status_code == 200, narrowed.text
        reviewed = [
            {"audience": USER, "from_version": "1.0.0"},
            {"audience": project, "from_version": "1.0.0"},
        ]
        response = await bob.post(
            f"{PRODUCT}/update",
            json={"version": "1.1.0", "accept": True, "expected": reviewed},
        )

        assert code_of(response) == (404, "package_not_found")
        async with env.factory() as db:
            rows = await db.scalars(
                sa.select(PackageAudienceRow).where(PackageAudienceRow.removed_at.is_(None))
            )
            assert sorted(
                (row.audience_type, row.version, row.pending_version) for row in rows
            ) == [
                ("project", "1.0.0", "1.1.0"),
                ("user", "1.0.0", "1.1.0"),
            ]


@BACKENDS
async def test_media_of_a_withdrawn_release_is_gone_for_everyone(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env, store_as(env, OWNER) as alice:
        for version in ("1.0.0", "1.1.0"):
            assert (
                await publish(alice, env, tmp_path, version, visibility="everyone")
            ).status_code == 200
        assert (await alice.post(f"{PRODUCT}/versions/1.0.0/withdraw")).status_code == 204

        assert (
            await alice.get(f"{PRODUCT}/versions/1.0.0/media/media/icon.svg")
        ).status_code == 404
        assert (
            await alice.get(f"{PRODUCT}/versions/1.1.0/media/media/icon.svg")
        ).status_code == 200
        assert (await alice.get(PRODUCT)).status_code == 200


@BACKENDS
async def test_withdrawing_the_final_release_removes_the_listing(
    tmp_path: Path, backend: str
) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
    ):
        assert (
            await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        ).status_code == 200
        assert (await alice.post(f"{PRODUCT}/versions/1.0.0/withdraw")).status_code == 204

        for client in (alice, bob):
            assert (await client.get(PRODUCT)).status_code == 404
            assert (await client.get(f"{STORE}/catalog")).json()["listings"] == []
            assert (
                await client.get(f"{PRODUCT}/versions/1.0.0/media/media/icon.svg")
            ).status_code == 404


@BACKENDS
async def test_a_pinned_configuration_stays_usable_after_its_release_becomes_private(
    tmp_path: Path, backend: str
) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
    ):
        assert (
            await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        ).status_code == 200
        install = {"version": "1.0.0", "audience": USER}
        assert (await bob.post(f"{PRODUCT}/install", json=install)).status_code == 200
        service = bob._transport.app.state.package_service  # type: ignore[attr-defined]
        plan = await service.create_plan(
            OTHER,
            PackagePlanRequest.model_validate(
                {
                    "package_id": PACKAGE_ID,
                    "action": "configure",
                    "config": {"agent_id": STRANGER},
                }
            ),
        )
        applied = await service.apply_plan(OTHER, plan.plan_id, plan.plan_hash)
        assert applied.status == "applied"
        before = await service.get_configuration(OTHER, applied.configuration_id)

        private = await alice.patch(f"{PRODUCT}/visibility", json={"visibility": "private"})
        assert private.status_code == 200, private.text

        assert (await bob.get(PRODUCT)).status_code == 404
        after = await service.get_configuration(OTHER, applied.configuration_id)
        assert (after.package_version, after.status, after.health.status) == (
            before.package_version,
            before.status,
            before.health.status,
        )
        assert after.package_version == "1.0.0"
        assert [item.id for item in await service.list_configurations(OTHER)] == [
            applied.configuration_id
        ]
