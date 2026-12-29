"""The work buttons of a document's item list, pressed by its chat for the document's owner.

Every operation runs the function behind the button, with the checks that function makes
for the person. The document chat decides who may ask and for which document.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request

from cognis.api.authentication import AuthenticatedUser
from cognis.api.common import forbid_mutation_for_viewer
from cognis.api.models import WorkItemActionRequest, WorkItemSendRequest
from cognis.api.routes.work_items import WorkItemActionName, work_item_action, work_item_send
from cognis.core.feedback.primitives import Actor, FeedbackError
from cognis.core.work_items import WorkItem
from cognis.models.document_chat import DocumentWorkArguments
from cognis.models.task import STARTED_BY_CHAT
from cognis.store.queries import get_user

_ACTIONS: dict[str, WorkItemActionName] = {"answer": "answer", "retry": "retry", "stop": "cancel"}


class DocumentChatWork:
    """Starts and steers the work of a document's owner."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app

    async def start(
        self,
        owner_email: str,
        deliverable_id: str,
        work: DocumentWorkArguments,
        *,
        idempotency_key: str,
        params: dict[str, Any],
    ) -> tuple[WorkItem, bool]:
        """Press a verb on a row; the chat hears when work it started ends."""
        assert work.list_id is not None and work.key is not None and work.verb is not None
        try:
            await self._request(owner_email)
            started: tuple[WorkItem, bool] = await self.app.state.rich_work.start(
                Actor.user(owner_email),
                deliverable_id,
                block_id=work.list_id,
                key=work.key,
                verb_id=work.verb,
                text=work.text,
                agent_id=None,
                idempotency_key=idempotency_key,
                params=params,
                started_by=STARTED_BY_CHAT,
            )
        except HTTPException as exc:
            raise _refused(exc) from exc
        return started

    async def act(self, owner_email: str, work: DocumentWorkArguments) -> WorkItem:
        """Write to, answer, retry or stop one work item."""
        assert work.work_id is not None
        try:
            request = await self._request(owner_email)
            if work.operation == "send":
                return await work_item_send(
                    request, work.work_id, WorkItemSendRequest(text=work.text or "")
                )
            return await work_item_action(
                request,
                work.work_id,
                _ACTIONS[work.operation],
                WorkItemActionRequest(option=work.option, note=work.text)
                if work.operation == "answer"
                else WorkItemActionRequest(),
            )
        except HTTPException as exc:
            raise _refused(exc) from exc

    async def _request(self, owner_email: str) -> Request:
        """The person's request as the routes read it, from the account as it is now."""
        async with self.app.state.session_factory() as db:
            user = await get_user(db, owner_email)
        if user is None or not user.is_active:
            raise FeedbackError(403, "forbidden", "This account cannot act")
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/",
                "headers": [],
                "query_string": b"",
                "app": self.app,
                "state": {
                    "user": AuthenticatedUser(email=user.email, role=user.role, name=user.name)
                },
            }
        )
        forbid_mutation_for_viewer(request)
        return request


def _refused(exc: HTTPException) -> FeedbackError:
    detail: Any = exc.detail
    if not isinstance(detail, dict):
        return FeedbackError(exc.status_code, "refused", str(detail))
    return FeedbackError(exc.status_code, str(detail["code"]), str(detail["message"]))
