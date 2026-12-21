"""Trashed content is unavailable on every read surface, and comes back on restore.

People who could see it get an honest ``in_trash`` answer with the restore
deadline; everyone else keeps the existing not-found answer.
"""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlsplit

import sqlalchemy as sa

from cognis.api.routes.artifacts import router as artifacts_router
from cognis.core.artifact_access import unavailable_content_message
from cognis.core.content_lifecycle import ContentLifecycleService, LifecycleActor
from cognis.core.packages.privacy import personal_setup, personal_setups
from cognis.core.rich_sources import resolve_sources
from cognis.models.deliverable import RichPayloadValidationError
from cognis.store.models import (
    ArtifactRecordRow,
    DeliverableRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackageVersionRow,
)
from cognis.store.queries import create_artifact_record
from tests.unit.test_content_liveness import (
    _activate_author,
    _artifact_surfaces,
    _deliverable_surfaces,
)
from tests.unit.test_library import OUTSIDER, OWNER, READER, library_app  # noqa: F401

HEADERS = {"x-library-user": OWNER}
OWNER_PERSON = LifecycleActor(kind="person", email=OWNER)


def _relative(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


def _service(app) -> ContentLifecycleService:
    return ContentLifecycleService(
        session_factory=app.state.session_factory, artifact_store=app.state.artifact_store
    )


async def _file(app, ref: str, *, lineage_id: str | None = None, revision: int = 1) -> None:
    app.state.artifact_store.save("artifacts", ref, "trash.txt", b"trash me", "text/plain", OWNER)
    async with app.state.session_factory() as session:
        await create_artifact_record(
            session,
            artifact_id=ref,
            namespace="artifacts",
            object_id=ref,
            filename="trash.txt",
            owner_email=OWNER,
            purpose="artifact_publish",
            kind="file",
            mime_type="text/plain",
            size_bytes=8,
            status="attached",
            lineage_id=lineage_id or ref,
            revision=revision,
            supersedes_artifact_id=lineage_id if revision > 1 else None,
            owner_agent_id="library-author",
            project_id="library-project",
        )
        await session.commit()


async def _error(client, url: str, user: str) -> tuple[int, str]:
    response = await client.get(url, headers={"x-library-user": user})
    body = response.json()
    return response.status_code, body.get("detail", body).get("code")


async def test_a_trashed_file_is_unavailable_everywhere_until_restored(library_app):  # noqa: F811
    app, client = library_app
    app.include_router(artifacts_router)
    await _activate_author(app)
    ref = "art_trash_surfaces"
    await _file(app, ref)
    before = await _artifact_surfaces(app, client, ref)
    signed = app.state.artifact_store.get_public_url("artifacts", ref, "trash.txt", ttl_seconds=600)

    entry = (await _service(app).trash(OWNER_PERSON, "artifact", ref)).entry

    assert await _artifact_surfaces(app, client, ref) == {
        "head": None,
        "revisions": [],
        "recent": False,
        "search": False,
        "readable": False,
        "project_reader": False,
        "library": False,
        "library_item": 404,
        "bytes": 404,
        "signed_url": 404,
        "signed_bytes": 404,
        "document_link": 404,
    }
    # A signed URL issued before the delete no longer redeems.
    assert (await client.get(_relative(signed))).status_code == 404
    # People who could see it learn it is in Trash; others learn nothing.
    for user in (OWNER, READER):
        assert await _error(client, f"/api/v1/library/items/artifact/{ref}", user) == (
            404,
            "in_trash",
        )
        assert await _error(client, f"/api/v1/artifacts/{ref}/bytes", user) == (404, "in_trash")
    assert await _error(client, f"/api/v1/library/items/artifact/{ref}", OUTSIDER) == (
        404,
        "not_found",
    )
    deadline = entry.purge_after.strftime("%Y-%m-%d %H:%M UTC")
    agent_message = await unavailable_content_message(
        app.state.session_factory,
        ref,
        user_email=OWNER,
        agent_id="library-author",
        conversation_id="library-shared",
    )
    assert agent_message == (
        f"Access denied: {ref} is in Trash, restorable until {deadline}. Its owner can restore it."
    )

    await _service(app).restore(OWNER_PERSON, entry.trash_id)
    assert await _artifact_surfaces(app, client, ref) == before


async def test_a_trashed_document_is_unavailable_everywhere_until_restored(library_app):  # noqa: F811
    app, client = library_app
    app.include_router(artifacts_router)
    await _activate_author(app)
    ref = app.state.ids["shared"]
    before = await _deliverable_surfaces(app, client, ref)
    # A document link issued for the mirror while the deliverable was readable.
    mirror_link = app.state.artifact_store.get_document_link_url(
        ref, ttl_seconds=600, mode="download"
    )
    redirect = await client.get(_relative(mirror_link))
    assert redirect.headers["location"].startswith(f"/api/v1/artifacts/latest/{ref}/download?")

    entry = (await _service(app).trash(OWNER_PERSON, "deliverable", ref)).entry

    assert await _deliverable_surfaces(app, client, ref) == {
        "head": None,
        "revisions": [],
        "readable_deliverables": False,
        "readable": False,
        "project_reader": False,
        "library": False,
        "library_item": 404,
        "library_content": 404,
        "document": 404,
        "revision_history": 404,
        "public_view": 404,
        "signed_url": 404,
        "mirror_readable": False,
        "mirror_agent": False,
    }
    assert (await client.get(_relative(mirror_link), follow_redirects=True)).status_code == 404
    for url in (
        f"/api/v1/deliverables/{ref}",
        f"/api/v1/library/deliverables/{ref}/content",
        f"/api/v1/deliverables/{ref}/media/media_{'0' * 24}",
    ):
        assert await _error(client, url, OWNER) == (404, "in_trash"), url
        assert await _error(client, url, OUTSIDER) == (404, "not_found"), url

    await _service(app).restore(OWNER_PERSON, entry.trash_id)
    assert await _deliverable_surfaces(app, client, ref) == before


async def test_a_raw_signed_mirror_url_needs_a_readable_document(library_app):  # noqa: F811
    app, client = library_app
    app.include_router(artifacts_router)
    ref = app.state.ids["shared"]
    async with app.state.session_factory() as session:
        mirror = await session.get(ArtifactRecordRow, ref)
        raw = app.state.artifact_store.get_public_url(
            "deliverables", ref, mirror.filename, ttl_seconds=600
        )
        # Only the deliverable leaves; its mirror row is still attached.
        await session.execute(
            sa.update(DeliverableRow)
            .where(DeliverableRow.deliverable_id == ref)
            .values(status="trashed")
        )
        await session.commit()
    assert (await client.get(_relative(raw))).status_code == 404


async def test_a_data_source_never_falls_back_to_an_older_revision(library_app):  # noqa: F811
    app, _client = library_app
    root, head = "art_" + "1" * 32, "art_" + "2" * 32
    await _file(app, root)
    await _file(app, head, lineage_id=root, revision=2)
    declarations = {"rows": {"artifact": root}}
    context = {"owner_email": OWNER, "agent_id": "library-author", "conversation_id": None}
    await _activate_author(app)
    async with app.state.session_factory() as session:
        resolved = await resolve_sources(session, declarations, **context)
    assert resolved["rows"].artifact_id == head
    # The root revision may go (nothing pins it); the source still reads the head.
    await _service(app).trash(OWNER_PERSON, "artifact", root, scope="revision")
    async with app.state.session_factory() as session:
        resolved = await resolve_sources(session, declarations, **context)
    assert resolved["rows"].artifact_id == head
    # A head in Trash makes the source unavailable instead of resurrecting the root.
    async with app.state.session_factory() as session:
        await session.execute(
            sa.update(ArtifactRecordRow)
            .where(ArtifactRecordRow.artifact_id.in_([root, head]))
            .values(status="attached")
        )
        await session.execute(
            sa.update(ArtifactRecordRow)
            .where(ArtifactRecordRow.artifact_id == head)
            .values(status="trashed")
        )
        await session.commit()
        try:
            await resolve_sources(session, declarations, **context)
        except RichPayloadValidationError as exc:
            assert exc.reason == "rich_source_unavailable"
        else:
            raise AssertionError("a trashed head must not resolve to an older revision")


async def _resolution(app, declarations: dict) -> tuple[object, list[str]]:
    """The outcome of ``resolve_sources`` and the SQL statements it ran."""
    statements: list[str] = []
    engine = app.state.session_factory.kw["bind"].sync_engine

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    context = {"owner_email": OWNER, "agent_id": "library-author", "conversation_id": None}
    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        async with app.state.session_factory() as session:
            try:
                outcome: object = await resolve_sources(session, declarations, **context)
                # What /data checks next, with the same per-document cost.
                await personal_setups(session, outcome.values())
            except RichPayloadValidationError as exc:
                outcome = exc
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)
    return outcome, statements


async def test_source_access_checks_use_a_fixed_number_of_statements(library_app):  # noqa: F811
    app, _client = library_app
    await _activate_author(app)
    refs = [f"art_{index:032x}" for index in range(1, 6)]
    for ref in refs:
        await _file(app, ref)
    one = {"s0": {"artifact": refs[0]}}
    five = {f"s{index}": {"artifact": ref} for index, ref in enumerate(refs)}

    _resolved_one, statements_one = await _resolution(app, one)
    resolved_five, statements_five = await _resolution(app, five)

    assert [resolved_five[name].artifact_id for name in five] == refs
    assert len(statements_five) == len(statements_one)


async def test_a_missing_and_a_forbidden_source_fail_alike_naming_the_first(library_app):  # noqa: F811
    app, _client = library_app
    await _activate_author(app)
    allowed, forbidden = "art_" + "a" * 32, "art_" + "b" * 32
    await _file(app, allowed)
    await _file(app, forbidden)
    async with app.state.session_factory() as session:
        await session.execute(
            sa.update(ArtifactRecordRow)
            .where(ArtifactRecordRow.artifact_id == forbidden)
            .values(owner_email=OUTSIDER)
        )
        await session.commit()
    declarations = {
        "ok": {"artifact": allowed},
        "forbidden": {"artifact": forbidden},
        "missing": {"artifact": "art_" + "c" * 32},
    }

    forbidden_error, _statements = await _resolution(app, declarations)
    missing_error, _statements = await _resolution(app, {"missing": declarations["missing"]})

    assert isinstance(forbidden_error, RichPayloadValidationError)
    assert isinstance(missing_error, RichPayloadValidationError)
    assert forbidden_error.reason == missing_error.reason == "rich_source_unavailable"
    assert forbidden_error.path == "$.data_sources.forbidden"
    assert missing_error.path == "$.data_sources.missing"
    assert forbidden_error.expected == missing_error.expected


async def test_pins_and_aliases_resolve_exactly_in_one_batch(library_app):  # noqa: F811
    app, _client = library_app
    await _activate_author(app)
    root, head, other = "art_" + "d" * 32, "art_" + "e" * 32, "art_" + "f" * 32
    await _file(app, root)
    await _file(app, head, lineage_id=root, revision=2)
    await _file(app, other)
    declarations = {
        "head": {"artifact": root},
        "alias": {"artifact": head},
        "older": {"artifact": root, "pinned": root},
    }

    resolved, _statements = await _resolution(app, declarations)

    assert {name: row.artifact_id for name, row in resolved.items()} == {
        "head": head,
        "alias": head,
        "older": root,
    }
    # A pin to a revision of another lineage is as unavailable as a missing source.
    wrong, _statements = await _resolution(
        app, {"head": {"artifact": root}, "wrong": {"artifact": root, "pinned": other}}
    )
    assert isinstance(wrong, RichPayloadValidationError)
    assert wrong.path == "$.data_sources.wrong"


async def test_personal_setups_match_the_single_row_check(library_app):  # noqa: F811
    app, _client = library_app
    protected_a, protected_b, open_ref = (f"art_{c * 32}" for c in "123")
    revision_two = f"art_{'4' * 32}"
    for ref in (protected_a, protected_b, open_ref):
        await _file(app, ref)
    await _file(app, revision_two, lineage_id=protected_a, revision=2)
    now = datetime.now(UTC)
    async with app.state.session_factory() as session:
        session.add(
            PackageVersionRow(
                package_id="example.app",
                version="1.0.0",
                source="bundled",
                manifest={"app": {"personal_only": True}},
                content_hash="0" * 64,
                created_at=now,
            )
        )
        for configuration in ("cfg_a", "cfg_b"):
            session.add(
                PackageConfigurationRow(
                    configuration_id=configuration,
                    package_id="example.app",
                    package_version="1.0.0",
                    owner_email=OWNER,
                    title=configuration,
                    config={},
                    status="active",
                    created_at=now,
                    updated_at=now,
                )
            )
        await session.flush()
        for configuration, ref in (("cfg_a", protected_a), ("cfg_b", protected_b)):
            session.add(
                PackageLedgerRow(
                    configuration_id=configuration,
                    resource_key=f"key_{configuration}",
                    kind="duckdb_artifact",
                    resource_id=ref,
                    applied_at=now,
                )
            )
        await session.commit()

    async with app.state.session_factory() as session:
        rows = [
            await session.get(ArtifactRecordRow, ref)
            for ref in (protected_a, open_ref, protected_b, revision_two)
        ]
        batch = await personal_setups(session, rows)
        single = {
            row.lineage_id or row.artifact_id: await personal_setup(session, row) for row in rows
        }

    assert batch == single == {protected_a: "cfg_a", open_ref: None, protected_b: "cfg_b"}
