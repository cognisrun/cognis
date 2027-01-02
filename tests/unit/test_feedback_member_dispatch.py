"""Project members send their own comments to their own agents, and nowhere else."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select, update

from cognis.core.feedback.primitives import Actor, FeedbackError
from cognis.core.feedback.submissions import ActionPreflightRequest, DispatchCommand
from cognis.core.project_management import ProjectManagementService
from cognis.core.rich_actions import RichActions
from cognis.models import feedback as dto
from cognis.models.deliverable import DeliverableStatus
from cognis.models.feedback_tools import CommentReplyArguments
from cognis.models.workflow import StepDefinition, Workflow, WorkflowState, pin_effective_workflow
from cognis.store import feedback_models as rows
from cognis.store.document_locks import lock_document_lineages
from cognis.store.models import (
    ArtifactRecordRow,
    Conversation,
    DeliverableRow,
    DirectTurnRequestRow,
    DocumentUserGrant,
    ProjectGrantRow,
    ProjectRow,
    Session,
)
from cognis.store.project_queries import upsert_project_agent
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_deliverable,
    create_project,
    create_project_grant,
    create_step_run,
    create_task,
    create_user,
    get_active_project_grant,
    update_deliverable_status,
    update_project,
)
from tests.unit.test_feedback_lineage_comments import RISKS, payload, resolve, revision
from tests.unit.test_feedback_runtime import OWNER, Harness
from tests.unit.test_feedback_runtime import harness as harness

MEMBER = "feedback-member@test.invalid"
VIEWER = "feedback-viewer@test.invalid"
member = Actor.user(MEMBER)
ALL = dict.fromkeys(dto.FeedbackCapabilities.model_fields, True)
READ_ONLY = dict.fromkeys(ALL, False) | {"read": True}
MEMBER_CAPS = ALL | {"moderate": False}


@dataclass
class Team:
    h: Harness
    project: str
    # The member may use this one too, so only the document's project tells them apart.
    other: str
    agent: str
    chat: str
    other_chat: str
    loose_chat: str
    owner_agent_chat: str
    document: DeliverableRow


@pytest_asyncio.fixture
async def team(harness: Harness) -> AsyncIterator[Team]:
    h = harness
    agent = uuid4().hex
    async with h.factory() as db:
        await create_user(db, MEMBER, "Project member", "!")
        await create_user(db, VIEWER, "Project viewer", "!")
        project = await create_project(db, owner_email=OWNER, name="Orchard")
        other = await create_project(db, owner_email=OWNER, name="Barn")
        for email, role, target in [
            (MEMBER, "member", project),
            (MEMBER, "member", other),
            (VIEWER, "viewer", project),
        ]:
            await create_project_grant(
                db,
                project_id=target.project_id,
                granted_by=OWNER,
                grantee_user_email=email,
                permission=role,
            )
        # The member may run the owner's agent in both projects; sending must still refuse it.
        for target in (project, other):
            await upsert_project_agent(
                db,
                project_id=target.project_id,
                agent_id=h.agent_id,
                added_by=OWNER,
                shared_with_members=True,
            )
        await create_agent(
            db, agent_id=agent, owner_email=MEMBER, name="Member helper", status="active"
        )
        chats = [
            await create_conversation(db, MEMBER, agent_id, "web", project_id=project_id)
            for agent_id, project_id in [
                (agent, project.project_id),
                (agent, other.project_id),
                (agent, None),
                (h.agent_id, project.project_id),
            ]
        ]
        await db.commit()
    document = await revision(h, payload(RISKS), project_id=project.project_id)
    yield Team(
        h,
        project.project_id,
        other.project_id,
        agent,
        *(chat.conversation_id for chat in chats),
        document,
    )


async def comment(
    t: Team, actor: Actor = member, body: str = "Add a second barrel", document: Any = None
) -> tuple[dto.ResolvedFeedbackSource, dto.FeedbackThread]:
    source = await resolve(t.h, document or t.document, actor)
    thread = await t.h.service.threads.create(
        actor,
        dto.ThreadCreateRequest(
            creation_key=uuid4().hex,
            context=source.context,
            anchor=dto.AnchorInput(
                source_token=source.source_token,
                content_digest=source.content_digest,
                locator=dto.WholeLocator(kind="whole"),
            ),
            body=body,
        ),
    )
    return source, thread


def new_chat(agent_id: str, project_id: str | None) -> dto.NewFollowupDestination:
    return dto.NewFollowupDestination(kind="new_followup", agent_id=agent_id, project_id=project_id)


def own_chat(conversation_id: str) -> dto.ConversationDestination:
    return dto.ConversationDestination(kind="existing_followup", conversation_id=conversation_id)


def selected(*entries: dto.EntryVersion) -> list[dto.SelectedVersion]:
    return [
        dto.SelectedVersion(
            entry_version_id=entry.entry_version_id, expected_entry_version=entry.version
        )
        for entry in entries
    ]


async def preflight(
    t: Team, destination: Any, *entries: dto.EntryVersion, actor: Actor = member
) -> dto.FeedbackPreflight:
    return await t.h.service.submissions.preflight(
        actor,
        dto.FeedbackPreflightRequest(
            context=dto.StandaloneFeedbackContext(kind="standalone"),
            destination=destination,
            selection=selected(*entries),
        ),
    )


async def prepare(
    t: Team, review: dto.FeedbackPreflight, actor: Actor = member
) -> rows.FeedbackSubmissionRow:
    return await t.h.service.submissions.prepare(
        actor,
        dto.IncludedFeedback(
            creation_key=uuid4().hex,
            preflight_id=review.preflight_id,
            manifest_hash=review.manifest_hash,
        ),
        DispatchCommand(),
        standalone=True,
    )


async def send(
    t: Team, destination: Any, *entries: dto.EntryVersion, actor: Actor = member
) -> dto.SubmissionReceipt:
    row = await prepare(t, await preflight(t, destination, *entries, actor=actor), actor)
    return await t.h.service.submissions.dispatch(actor, row.submission_id)


async def count(t: Team, model: Any) -> int:
    async with t.h.factory() as db:
        return int(await db.scalar(select(func.count()).select_from(model)) or 0)


async def write(t: Team, statement: Any) -> None:
    async with t.h.factory() as db:
        await db.execute(statement)
        await db.commit()


def downgrade(t: Team) -> Any:
    return (
        update(ProjectGrantRow)
        .where(
            ProjectGrantRow.project_id == t.project,
            ProjectGrantRow.grantee_user_email == MEMBER,
        )
        .values(permission="viewer")
    )


def move_document(document: DeliverableRow, project_id: str | None) -> Any:
    return (
        update(DeliverableRow)
        .where(DeliverableRow.lineage_id == document.lineage_id)
        .values(project_id=project_id)
    )


def archive(t: Team) -> Any:
    return update(ProjectRow).where(ProjectRow.project_id == t.project).values(status="archived")


async def set_grant(
    t: Team, subject_id: str, email: str, capabilities: dict[str, bool] = ALL, version: int = 0
) -> None:
    await t.h.service.public.grant(
        t.h.actor,
        subject_id,
        dto.GrantRequest(
            expected_version=version,
            principal_email=email,
            capabilities=dto.FeedbackCapabilities(**capabilities),
        ),
    )


async def refused(call: Any, status: int, code: str) -> FeedbackError:
    with pytest.raises(FeedbackError) as error:
        await call
    assert (error.value.status, error.value.code) == (status, code), str(error.value)
    return error.value


@pytest.mark.asyncio
async def test_member_sends_own_comment_to_a_new_chat_with_own_agent(team: Team) -> None:
    t = team
    source, thread = await comment(t)
    assert source.capabilities.model_dump() == MEMBER_CAPS
    standalone = {"kind": "standalone"}
    headers = {"x-test-user": MEMBER}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=t.h.app()), base_url="http://feedback.test"
    ) as client:
        offered = await client.post(
            "/api/v1/feedback/destinations",
            headers=headers,
            json={"subject_ids": [source.subject_id], "context": standalone},
        )
        assert offered.status_code == 200, offered.text
        [option] = offered.json()["options"]
        reviewed = await client.post(
            "/api/v1/feedback/preflights",
            headers=headers,
            json={
                "context": standalone,
                "destination": option["destination"],
                "selection": [s.model_dump(mode="json") for s in selected(thread.entries[0])],
            },
        )
        assert reviewed.status_code == 200, reviewed.text
        sent = await client.post(
            "/api/v1/feedback/submissions",
            headers=headers,
            json={
                "creation_key": uuid4().hex,
                "preflight_id": reviewed.json()["preflight_id"],
                "manifest_hash": reviewed.json()["manifest_hash"],
            },
        )
    assert sent.status_code == 202, sent.text
    assert sent.json()["delivery"] == "accepted"
    async with t.h.factory() as db:
        chat = await db.get(Conversation, sent.json()["admission"]["conversation_id"])
    assert chat is not None
    assert (chat.user_email, chat.agent_id, chat.project_id) == (MEMBER, t.agent, t.project)
    [call] = t.h.scheduler.calls
    assert call["user_email"] == MEMBER


@pytest.mark.asyncio
async def test_member_sends_into_own_chat_of_the_document_project(team: Team) -> None:
    t = team
    _, thread = await comment(t)
    receipt = await send(t, own_chat(t.chat), thread.entries[0])
    assert receipt.delivery == "accepted"
    assert isinstance(receipt.admission, dto.ConversationAdmissionLink)
    assert receipt.admission.conversation_id == t.chat


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat", "refusal"),
    [
        (lambda t: t.chat, None),
        (lambda t: t.other_chat, (409, "invalid_destination")),
        (lambda t: t.owner_agent_chat, (403, "feedback_forbidden")),
    ],
    ids=["own-agent-in-project", "other-project", "owner-agent"],
)
async def test_member_includes_comments_in_a_chat_message(
    team: Team, chat: Any, refusal: tuple[int, str] | None
) -> None:
    t = team
    conversation_id = chat(t)
    context = dto.ChatFeedbackContext(kind="chat", conversation_id=conversation_id)
    service = t.h.service
    source = await service.sources.resolve(
        member,
        dto.ResolveSourceRequest(
            source=dto.DocumentSourceRef(kind="document", content_ref=t.document.deliverable_id),
            context=context,
        ),
    )
    thread = await service.threads.create(
        member,
        dto.ThreadCreateRequest(
            creation_key=uuid4().hex,
            context=context,
            anchor=dto.AnchorInput(
                source_token=source.source_token,
                content_digest=source.content_digest,
                locator=dto.WholeLocator(kind="whole"),
            ),
            body="Add a second barrel",
        ),
    )
    entry = thread.entries[0]
    [prepared] = (await service.threads.staging(member, conversation_id)).items
    included = await service.threads.stage(
        member,
        conversation_id,
        entry.entry_id,
        dto.StagingUpdateRequest(
            expected_version=prepared.staging_version,
            entry_version_id=entry.entry_version_id,
            inclusion="included",
        ),
    )
    request = dto.FeedbackPreflightRequest(
        context=context,
        destination=dto.OriginChatDestination(kind="origin_chat", conversation_id=conversation_id),
        selection=[
            dto.SelectedVersion(
                entry_version_id=entry.entry_version_id,
                expected_entry_version=entry.version,
                staging_version=included.staging_version,
            )
        ],
    )
    if refusal is not None:
        await refused(service.submissions.preflight(member, request), *refusal)
        return
    review = await service.submissions.preflight(member, request)
    row = await service.submissions.prepare(
        member,
        dto.IncludedFeedback(
            creation_key=uuid4().hex,
            preflight_id=review.preflight_id,
            manifest_hash=review.manifest_hash,
        ),
        DispatchCommand(
            content="Please address this",
            client_txn_id=uuid4().hex,
            origin_conversation_id=conversation_id,
        ),
        standalone=False,
    )
    receipt = await service.submissions.dispatch(member, row.submission_id)
    assert receipt.delivery == "accepted"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("destination", "status", "code"),
    [
        (lambda t: new_chat(t.h.agent_id, t.project), 403, "feedback_forbidden"),
        (lambda t: new_chat(t.agent, t.other), 409, "invalid_destination"),
        (lambda t: new_chat(t.agent, None), 409, "invalid_destination"),
        (lambda t: own_chat(t.other_chat), 409, "invalid_destination"),
        (lambda t: own_chat(t.loose_chat), 409, "invalid_destination"),
        (lambda t: own_chat(t.owner_agent_chat), 403, "feedback_forbidden"),
        (lambda t: own_chat(t.h.conversation_id), 404, "not_found"),
    ],
    ids=[
        "owner-agent",
        "other-project",
        "no-project",
        "chat-other-project",
        "chat-without-project",
        "chat-with-owner-agent",
        "owner-chat",
    ],
)
async def test_member_cannot_send_elsewhere(
    team: Team, destination: Any, status: int, code: str
) -> None:
    t = team
    _, thread = await comment(t)
    chats = await count(t, Conversation)
    await refused(preflight(t, destination(t), thread.entries[0]), status, code)
    assert await count(t, Conversation) == chats
    assert not t.h.scheduler.calls


@pytest.mark.asyncio
async def test_member_cannot_revise_the_task_that_revised_the_owners_document(team: Team) -> None:
    t = team
    workflow = Workflow(
        workflow_id=uuid4().hex,
        name="Member revision",
        steps=[StepDefinition(name="revise", type="run")],
    )
    state = pin_effective_workflow(WorkflowState(status="completed"), workflow)
    # The member's own task writes the next revision; the document stays the owner's.
    async with t.h.factory() as db:
        task = await create_task(
            db,
            created_by=MEMBER,
            agent_id=t.agent,
            title="Revise the plan",
            status="completed",
            project_id=t.project,
            workflow_id=workflow.workflow_id,
            workflow_state=state.model_dump(mode="json"),
        )
        step = await create_step_run(
            db,
            task_id=task.task_id,
            step_name="revise",
            step_type="run",
            agent_id=t.agent,
            status="completed",
        )
        document = await create_deliverable(
            db,
            step_run_id=step.step_run_id,
            content="Revised watering plan",
            artifact_store=t.h.store,
            supersedes_deliverable_id=t.document.deliverable_id,
            project_id=t.project,
        )
        await update_deliverable_status(
            db, document.deliverable_id, status=DeliverableStatus.APPROVED
        )
        assert document.owner_email == OWNER
        await db.commit()
    source, thread = await comment(t, document=document)
    revise_task = dto.TaskRevisionDestination(
        kind="task_revision", task_id=task.task_id, expected_attempt=1, target_step="revise"
    )
    await refused(preflight(t, revise_task, thread.entries[0]), 409, "invalid_destination")
    options = (
        await t.h.service.submissions.destinations(
            member,
            dto.DestinationRequest(
                context=source.context, subject_ids=[source.subject_id], surface="task"
            ),
        )
    ).options
    assert [option.destination for option in options] == [new_chat(t.agent, t.project)]


@pytest.mark.asyncio
@pytest.mark.parametrize("granted", [False, True], ids=["membership", "explicit-moderator-grant"])
async def test_member_cannot_send_somebody_elses_comment(team: Team, granted: bool) -> None:
    t = team
    source, own = await comment(t)
    _, theirs = await comment(t, t.h.actor, "Private owner note")
    if granted:
        # An explicit grant overrides the capabilities, not the limits of a non-owner.
        await t.h.service.public.grant(
            t.h.actor,
            source.subject_id,
            dto.GrantRequest(
                expected_version=0,
                principal_email=MEMBER,
                capabilities=dto.FeedbackCapabilities(**ALL),
            ),
        )
        await refused(
            preflight(t, new_chat(t.h.agent_id, t.project), own.entries[0]),
            403,
            "feedback_forbidden",
        )
    for entries in ([theirs.entries[0]], [own.entries[0], theirs.entries[0]]):
        await refused(
            preflight(t, new_chat(t.agent, t.project), *entries), 403, "feedback_forbidden"
        )
    assert not t.h.scheduler.calls


@pytest.mark.asyncio
async def test_every_selected_document_must_be_in_the_destination_project(team: Team) -> None:
    t = team
    _, here = await comment(t)
    elsewhere = await revision(t.h, payload("The barn roof leaks."), project_id=t.other)
    _, there = await comment(t, document=elsewhere)
    await refused(
        preflight(t, new_chat(t.agent, t.project), here.entries[0], there.entries[0]),
        409,
        "invalid_destination",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("moment", ["before_prepare", "before_dispatch", "during_admission"])
@pytest.mark.parametrize("change", ["downgrade", "document_moved", "archived", "chat_moved"])
@pytest.mark.parametrize("target", ["new_chat", "existing_chat"])
async def test_admission_rechecks_what_preflight_allowed(
    team: Team, monkeypatch: pytest.MonkeyPatch, moment: str, change: str, target: str
) -> None:
    t = team
    if change == "chat_moved" and target == "new_chat" and moment == "before_prepare":
        pytest.skip("the chat does not exist before prepare")
    _, thread = await comment(t)
    destination = new_chat(t.agent, t.project) if target == "new_chat" else own_chat(t.chat)
    review = await preflight(t, destination, thread.entries[0])
    chats = await count(t, Conversation)
    pending: list[rows.FeedbackSubmissionRow] = []

    async def apply() -> None:
        if change == "downgrade":
            await write(t, downgrade(t))
        elif change == "document_moved":
            # The member may use the new project as well; only the destination is now wrong.
            await write(t, move_document(t.document, t.other))
        elif change == "archived":
            await write(t, archive(t))
        else:
            chat = pending[0].destination_conversation_id if pending else t.chat
            await write(
                t,
                update(Conversation)
                .where(Conversation.conversation_id == chat)
                .values(project_id=t.other),
            )

    if moment == "before_prepare":
        await apply()
        with pytest.raises(FeedbackError):
            await prepare(t, review)
        assert await count(t, Conversation) == chats
    else:
        pending.append(await prepare(t, review))
        if moment == "before_dispatch":
            await apply()
        else:
            submit = t.h.scheduler.submit_turn

            async def change_then_submit(*args: Any, **kwargs: Any) -> None:
                await apply()
                await submit(*args, **kwargs)

            monkeypatch.setattr(t.h.scheduler, "submit_turn", change_then_submit)
        with pytest.raises(FeedbackError):
            await t.h.service.submissions.dispatch(member, pending[0].submission_id)
        receipt = await t.h.service.submissions.receipt(member, pending[0].submission_id)
        assert receipt.delivery == "rejected"
    assert await count(t, DirectTurnRequestRow) == 0


@pytest.mark.asyncio
async def test_explicit_grant_does_not_open_an_archived_project(team: Team) -> None:
    t = team
    source, thread = await comment(t)
    await t.h.service.public.grant(
        t.h.actor,
        source.subject_id,
        dto.GrantRequest(
            expected_version=0,
            principal_email=MEMBER,
            capabilities=dto.FeedbackCapabilities(**MEMBER_CAPS),
        ),
    )
    await write(t, archive(t))
    for destination in (new_chat(t.agent, t.project), own_chat(t.chat)):
        await refused(preflight(t, destination, thread.entries[0]), 403, "feedback_forbidden")


@pytest.mark.asyncio
async def test_explicit_grant_does_not_let_a_viewer_send(team: Team) -> None:
    t = team
    viewer = Actor.user(VIEWER)
    source = await resolve(t.h, t.document, viewer)
    await set_grant(t, source.subject_id, VIEWER)
    granted = await resolve(t.h, t.document, viewer)
    assert granted.capabilities.model_dump() == ALL | {"dispatch": False, "disclose": False}
    _, thread = await comment(t, viewer)
    await refused(
        preflight(t, new_chat(t.agent, t.project), thread.entries[0], actor=viewer),
        403,
        "feedback_forbidden",
    )


@pytest.mark.asyncio
async def test_nobody_but_the_owner_sends_from_a_document_without_project(team: Team) -> None:
    t = team
    await write(t, move_document(t.document, None))
    async with t.h.factory() as db:
        db.add(
            DocumentUserGrant(
                kind="deliverable",
                lineage_id=t.document.lineage_id,
                owner_email=OWNER,
                principal_email=MEMBER,
                allow_comments=True,
            )
        )
        await db.commit()
    source, thread = await comment(t)
    await set_grant(t, source.subject_id, MEMBER)
    for destination in (own_chat(t.loose_chat), new_chat(t.agent, None)):
        await refused(preflight(t, destination, thread.entries[0]), 403, "feedback_forbidden")
    assert not t.h.scheduler.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "change"),
    [
        ("deliverable", "archived"),
        ("deliverable", "downgrade"),
        ("deliverable", "revised"),
        ("deliverable", "grant_withdrawn"),
        ("deliverable", "grant_added"),
        ("artifact", "revised"),
        ("artifact", "grant_withdrawn"),
    ],
)
async def test_changes_wait_for_an_admission_that_already_checked(
    team: Team, monkeypatch: pytest.MonkeyPatch, kind: str, change: str
) -> None:
    t = team
    if t.h.engine.dialect.name != "postgresql":
        pytest.skip("SQLite takes a database-wide writer lock instead of row locks")
    if kind == "deliverable":
        source, thread = await comment(t)
        model, lineage = DeliverableRow, str(t.document.lineage_id)
    else:
        owned = await t.h.source()
        assert isinstance(owned.source, dto.DocumentSourceRef)
        model, lineage = ArtifactRecordRow, owned.source.content_ref
        await write(
            t,
            update(ArtifactRecordRow)
            .where(ArtifactRecordRow.artifact_id == lineage)
            .values(project_id=t.project),
        )
        source = await t.h.service.sources.resolve(
            member,
            dto.ResolveSourceRequest(source=owned.source, context=owned.context),
        )
        thread = await t.h.service.threads.create(
            member,
            dto.ThreadCreateRequest(
                creation_key=uuid4().hex,
                context=source.context,
                anchor=dto.AnchorInput(
                    source_token=source.source_token,
                    content_digest=source.content_digest,
                    locator=dto.WholeLocator(kind="whole"),
                ),
                body="Add a second barrel",
            ),
        )
    if change == "grant_withdrawn":
        await set_grant(t, source.subject_id, MEMBER)
    row = await prepare(t, await preflight(t, own_chat(t.chat), thread.entries[0]))
    checked, release = asyncio.Event(), asyncio.Event()
    bind = t.h.service.submissions.bind

    async def pause_before_commit(*args: Any, **kwargs: Any) -> None:
        await bind(*args, **kwargs)
        checked.set()
        await release.wait()

    monkeypatch.setattr(t.h.service.submissions, "bind", pause_before_commit)

    async def compete() -> None:
        if change.startswith("grant_"):
            # Without an earlier grant, the first one takes the send away.
            await set_grant(
                t,
                source.subject_id,
                MEMBER,
                MEMBER_CAPS | {"dispatch": False, "disclose": False},
                version=1 if change == "grant_withdrawn" else 0,
            )
        elif change == "downgrade":
            async with t.h.factory() as db:
                grant = await get_active_project_grant(db, t.project, MEMBER)
            assert grant is not None
            await ProjectManagementService(t.h.factory).change_grant(
                t.project, OWNER, grant_id=grant.grant_id, permission="viewer"
            )
        elif change == "archived":
            async with t.h.factory() as db:
                await update_project(db, t.project, status="archived")
                await db.commit()
        elif kind == "deliverable":
            await revision(t.h, payload("Changed"), supersedes=t.document.deliverable_id)
        else:
            # The lock that every writer of a file revision takes first.
            async with t.h.factory() as db:
                await lock_document_lineages(db, model, [lineage])
                await db.commit()

    admission = asyncio.create_task(t.h.service.submissions.dispatch(member, row.submission_id))
    try:
        await asyncio.wait_for(checked.wait(), timeout=30)
        competitor = asyncio.create_task(compete())
        done, _ = await asyncio.wait({competitor}, timeout=1)
    finally:
        release.set()
    receipt = await asyncio.wait_for(admission, timeout=30)
    await asyncio.wait_for(competitor, timeout=30)
    assert not done, "the change committed between the checks and the admission commit"
    assert receipt.delivery == "accepted"


@pytest.mark.asyncio
async def test_archived_project_gives_members_read_only(team: Team) -> None:
    t = team
    source, _ = await comment(t)
    await write(t, archive(t))
    assert (await resolve(t.h, t.document, member)).capabilities.model_dump() == READ_ONLY
    await refused(
        t.h.service.submissions.destinations(
            member,
            dto.DestinationRequest(context=source.context, subject_ids=[source.subject_id]),
        ),
        403,
        "feedback_forbidden",
    )


@pytest.mark.asyncio
async def test_viewer_only_reads(team: Team) -> None:
    t = team
    viewer = Actor.user(VIEWER)
    source = await resolve(t.h, t.document, viewer)
    assert source.capabilities.model_dump() == READ_ONLY
    await refused(comment(t, viewer), 403, "feedback_forbidden")
    await refused(
        t.h.service.submissions.destinations(
            viewer,
            dto.DestinationRequest(context=source.context, subject_ids=[source.subject_id]),
        ),
        403,
        "feedback_forbidden",
    )
    async with t.h.factory() as db:
        db.add(
            DocumentUserGrant(
                kind="deliverable",
                lineage_id=t.document.lineage_id,
                owner_email=OWNER,
                principal_email=VIEWER,
                allow_comments=True,
            )
        )
        await db.commit()
    shared = await resolve(t.h, t.document, viewer)
    assert shared.capabilities.model_dump() == READ_ONLY | {"comment": True}


@pytest.mark.asyncio
async def test_role_follows_the_documents_current_project(team: Team) -> None:
    t = team
    # The subject is created while the document is in no project.
    await write(t, move_document(t.document, None))
    first = await resolve(t.h, t.document)
    await write(t, move_document(t.document, t.project))
    joined = await resolve(t.h, t.document, member)
    assert joined.subject_id == first.subject_id
    assert joined.capabilities.model_dump() == MEMBER_CAPS
    # The member stays a member of the first project but only views the next one.
    async with t.h.factory() as db:
        attic = await create_project(db, owner_email=OWNER, name="Attic")
        await create_project_grant(
            db,
            project_id=attic.project_id,
            granted_by=OWNER,
            grantee_user_email=MEMBER,
            permission="viewer",
        )
        await db.commit()
    await write(t, move_document(t.document, attic.project_id))
    assert (await resolve(t.h, t.document, member)).capabilities.model_dump() == READ_ONLY


@pytest.mark.asyncio
async def test_former_project_member_reads_actions_as_an_outsider(team: Team) -> None:
    t = team
    source = await resolve(t.h, t.document, member)
    async with t.h.factory() as db:
        db.add(
            DocumentUserGrant(
                kind="deliverable",
                lineage_id=t.document.lineage_id,
                owner_email=OWNER,
                principal_email=MEMBER,
                allow_actions=True,
            )
        )
        attic = await create_project(db, owner_email=OWNER, name="Attic")
        await db.commit()
    actions = RichActions(
        factory=t.h.factory,
        store=t.h.store,
        feedback=t.h.service,
        data=AsyncMock(),
        queue=AsyncMock(),
        registry=AsyncMock(),
        bus=AsyncMock(),
        cluster=AsyncMock(),
    )
    assert (await actions.read(member, source.subject_id))[2] == "project"
    # Only a member of the project that held it before: the direct grant is what is left.
    await write(t, move_document(t.document, attic.project_id))
    _, _, surface, caps = await actions.read(member, source.subject_id, act=True)
    assert (surface, caps.dispatch) == ("grant", False)


@pytest.mark.asyncio
async def test_member_destinations_are_new_chats_with_own_agents(team: Team) -> None:
    t = team
    second, retired, helper = uuid4().hex, uuid4().hex, uuid4().hex
    async with t.h.factory() as db:
        for agent_id, name, status, agent_type in [
            (second, "Second helper", "active", "primary"),
            (retired, "Retired helper", "inactive", "primary"),
            (helper, "Sub helper", "active", "secondary"),
        ]:
            await create_agent(
                db,
                agent_id=agent_id,
                owner_email=MEMBER,
                name=name,
                status=status,
                agent_type=agent_type,
            )
        await db.commit()
    # The chat that produced the document is the owner's and stays unnamed.
    private_title = "Owner planning notes"
    await write(
        t,
        update(Conversation)
        .where(Conversation.conversation_id == t.h.conversation_id)
        .values(title=private_title),
    )
    source, thread = await comment(t)
    request = dto.DestinationRequest(context=source.context, subject_ids=[source.subject_id])

    async def offered() -> list[dto.DestinationOption]:
        options = (await t.h.service.submissions.destinations(member, request)).options
        shown = " ".join(option.model_dump_json() for option in options)
        assert private_title not in shown
        assert t.h.conversation_id not in shown
        return options

    options = await offered()
    assert all(option.available for option in options)
    destinations = [option.destination for option in options]
    assert len(destinations) == 2
    assert new_chat(t.agent, t.project) in destinations
    assert new_chat(second, t.project) in destinations
    assert {option.label for option in options} == {
        "New conversation with Member helper",
        "New conversation with Second helper",
    }
    assert [option.recommended for option in options].count(True) == 1
    # An earlier follow-up chat comes first; the same agent's new chat stays a choice of its own.
    await send(t, own_chat(t.chat), thread.entries[0])
    options = await offered()
    assert [option.destination for option in options if option.recommended] == [own_chat(t.chat)]
    assert len(options) == 3
    assert new_chat(t.agent, t.project) in [option.destination for option in options]


@pytest.mark.asyncio
async def test_owner_is_not_limited(team: Team) -> None:
    t = team
    _, theirs = await comment(t)
    source = await resolve(t.h, t.document)
    assert source.capabilities.model_dump() == ALL
    options = (
        await t.h.service.submissions.destinations(
            t.h.actor,
            dto.DestinationRequest(context=source.context, subject_ids=[source.subject_id]),
        )
    ).options
    assert dto.NewFollowupDestination(kind="new_followup", agent_id=t.h.agent_id) in [
        option.destination for option in options
    ]
    # Somebody else's comment, sent to a chat outside the document's project.
    receipt = await send(t, new_chat(t.h.agent_id, None), theirs.entries[0], actor=t.h.actor)
    assert receipt.delivery == "accepted"


@pytest.mark.asyncio
async def test_action_preflight_keeps_the_destination_rule(team: Team) -> None:
    t = team

    def action(destination: Any) -> ActionPreflightRequest:
        return ActionPreflightRequest(
            source=dto.DocumentSourceRef(kind="document", content_ref=t.document.deliverable_id),
            destination=destination,
            overall_message="Run it",
            action_context={},
        )

    service = t.h.service.submissions
    await refused(
        service.preflight(member, action(new_chat(t.h.agent_id, t.project))),
        403,
        "feedback_forbidden",
    )
    await refused(
        service.preflight(member, action(own_chat(t.other_chat))), 409, "invalid_destination"
    )
    allowed = await service.preflight(member, action(new_chat(t.agent, t.project)))
    assert allowed.destination == new_chat(t.agent, t.project)


@pytest.mark.asyncio
async def test_member_agent_resolves_only_what_the_member_may(team: Team) -> None:
    t = team
    source, theirs = await comment(t, t.h.actor, "Owner note")
    current = await t.h.service.threads.thread(member, theirs.thread_id)
    reply = await t.h.service.threads.reply(
        member,
        theirs.thread_id,
        dto.EntryCreateRequest(
            creation_key=uuid4().hex,
            expected_thread_version=current.version,
            body="I can take this",
            context=source.context,
        ),
    )
    _, own = await comment(t)
    receipt = await send(t, own_chat(t.chat), reply, own.entries[0])
    assert isinstance(receipt.admission, dto.ConversationAdmissionLink)
    session_id = uuid4().hex
    async with t.h.factory() as db:
        db.add(
            Session(
                session_id=session_id,
                agent_id=t.agent,
                user_email=MEMBER,
                conversation_id=t.chat,
            )
        )
        await db.flush()
        await db.execute(
            update(DirectTurnRequestRow)
            .where(DirectTurnRequestRow.turn_id == receipt.admission.turn_id)
            .values(status="running", session_id=session_id)
        )
        await db.commit()
    agents = t.h.service.agents
    scope = await agents.scope(session_id, receipt.admission.turn_id)
    answers = {}
    for thread_id in (theirs.thread_id, own.thread_id):
        answers[thread_id] = await agents.comment_reply(
            scope,
            CommentReplyArguments(comment_id=thread_id, reply="Done"),
            creation_key=uuid4().hex,
        )
    assert (answers[theirs.thread_id]["state"], answers[theirs.thread_id]["replied"]) == (
        "open",
        True,
    )
    assert answers[own.thread_id]["state"] == "resolved"
