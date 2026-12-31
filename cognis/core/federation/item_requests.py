"""Requests to the owner of an accepted item, in the name of its recipient (spec 10.2).

The common part of features behind items, such as
:mod:`cognis.core.federation.shared_documents`. Every call asks the owner's instance and keeps
nothing, so whatever ends the access applies to the next call. Nothing is repeated here.
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import quote, urlencode

import msgspec
from pydantic import BaseModel, ValidationError

from cognis.core.federation.document_api import (
    FILE_LENGTH_HEADER,
    MAX_ANSWER_BYTES,
    MAX_EVENT_BYTES,
    MAX_STREAM_BYTES,
    MAX_TILE_BYTES,
)
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.foreign_content import (
    ForeignContentError,
    ForeignText,
    foreign_svg,
    picture_type,
)
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.incoming import (
    OPEN_STATUSES,
    IncomingItem,
    IncomingItems,
    ItemKind,
    ItemReference,
)
from cognis.core.federation.service import FederationService
from cognis.core.federation.streams import SILENCE_SECONDS, EventTooLargeError, read_events
from cognis.core.federation.text import clean_line
from cognis.core.federation.tokens import MAX_TARGET_LENGTH
from cognis.core.federation.transport import (
    FederationHttpClient,
    FederationResponse,
    FederationStream,
    FederationUnreachableError,
)
from cognis.core.federation.wire import MAX_CONTENT_VALUES, load_json_object
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.rich_custom import asset_type
from cognis.models.artifact import SHARED_CONTENT_ID_PATTERN

DOCUMENT_ID = re.compile(SHARED_CONTENT_ID_PATTERN)
# Making a PDF there can take a while.
FILE_TIMEOUT = 90.0

_NAME = re.compile(r"[A-Za-z0-9_.\-]{1,128}")
_CODE = re.compile(r"[a-z_]{1,64}")
_LENGTH = re.compile(r"[0-9]{1,12}")
# Answers that explain why a request was refused. Everything else is a failure.
_REFUSALS = frozenset({403, 409, 410, 413, 422, 429})
_TYPE_PROBE_BYTES = 4096
_MAX_REFUSAL_BYTES = 64 * 1024
_JSON_TIMEOUT = 30.0


@dataclass(frozen=True, slots=True)
class ForeignFile:
    """A file of another instance, passed on part by part. Close it."""

    # Decided here from the first bytes, never what the other instance said.
    mime_type: str
    filename: str
    # What the content must add up to. Announce it, so that a file that breaks off does not
    # look complete.
    length: int
    _head: bytes
    _stream: FederationStream | None

    async def parts(self) -> AsyncIterator[bytes]:
        """Yield the content. Raises :class:`FederationUnreachableError` if it breaks off."""
        left = self.length - len(self._head)
        if self._head:
            yield self._head
        while self._stream is not None and (part := await self._stream.read()):
            left -= len(part)
            if left < 0:
                break
            yield part
        if left:
            raise FederationUnreachableError

    async def aclose(self) -> None:
        """Give the connection back."""
        if self._stream is not None:
            await self._stream.aclose()


@dataclass(frozen=True, slots=True)
class ItemCall:
    """One request about one item, by its recipient."""

    client: FederationHttpClient
    item: ItemReference
    email: str
    # What the owner's instance offers for items of this kind is below this path.
    path: str

    @property
    def text(self) -> ForeignText:
        return ForeignText(self.item.origin, here=self.item.here)

    def line(self, value: str, limit: int) -> str:
        """Clean a short text. The viewer renders titles as Markdown, like everything else."""
        return self.text.text(clean_line(value, limit))

    def target(self, path: Sequence[str], query: Mapping[str, Any] | Sequence[Any] = ()) -> str:
        """Build the request path. Only plain names become a part of it."""
        for name in path:
            if _NAME.fullmatch(name) is None or set(name) == {"."}:
                raise not_available()
        encoded = "/".join(quote(name, safe="") for name in (self.item.remote_id, *path))
        search = urlencode(query)
        target = f"{self.path}/{encoded}" + (f"?{search}" if search else "")
        if len(target) > MAX_TARGET_LENGTH:
            raise FeedbackError(422, "request_too_long", "This is too much for another Cognis.")
        return target


def not_available() -> FeedbackError:
    """The refusal of a part of an item that the owner does not offer."""
    return FeedbackError(404, "not_found", "This is not available.")


def unavailable() -> FeedbackError:
    """The refusal while the owner's instance cannot be asked."""
    return FeedbackError(
        503,
        "temporarily_unavailable",
        "The owner's Cognis does not answer at the moment. Try again later.",
    )


def unusable() -> FeedbackError:
    """The refusal of an answer that breaks the contract between instances."""
    return FeedbackError(
        502,
        "unusable_answer",
        "The owner's Cognis sent something that this one cannot show. "
        "One of them may need an update.",
    )


class ItemRequests:
    """What people here ask the owners of their items of one kind."""

    KIND: ClassVar[ItemKind]
    PATH: ClassVar[str]

    def __init__(self, federation: FederationService, incoming: IncomingItems) -> None:
        """``incoming`` decides for every call whether the person has access."""
        self._federation = federation
        self._incoming = incoming

    async def _call(
        self, email: str, item_id: str, *, shared_as: ItemKind | None = None
    ) -> ItemCall:
        """Check that the person may use the item now. Nothing is asked elsewhere.

        ``shared_as`` is for something that an item of another kind gives access to.
        """
        runtime = self._federation.runtime
        reference = await self._incoming.resolve(email, item_id)
        if reference is not None and reference.kind != (shared_as or self.KIND):
            raise FeedbackError(404, "not_found", f"This is not a {self.KIND}.")
        if reference is None or runtime is None:
            raise refusal(await self._item(email, item_id))
        return ItemCall(runtime.client, reference, email, self.PATH)

    async def _item(self, email: str, item_id: str) -> IncomingItem:
        try:
            return await self._incoming.get(email, item_id)
        except FederationSharingError as exc:
            raise FeedbackError(exc.status, exc.code, str(exc)) from exc

    async def _read[T: BaseModel](
        self,
        call: ItemCall,
        model: type[T],
        path: Sequence[str],
        query: Mapping[str, Any] | Sequence[Any] = (),
        *,
        limit: int = MAX_ANSWER_BYTES,
        part: bool = False,
    ) -> T:
        answer = await self._send(call, "GET", call.target(path, query), limit=limit, part=part)
        return await checked(call, parse, model, answer)

    async def _write[T: BaseModel](
        self,
        call: ItemCall,
        model: type[T],
        path: Sequence[str],
        wanted: BaseModel,
        *,
        method: str = "POST",
        query: Mapping[str, Any] | Sequence[Any] = (),
    ) -> T:
        answer = await self._send(
            call,
            method,
            call.target(path, query),
            limit=MAX_ANSWER_BYTES,
            body=wanted.model_dump_json(exclude_none=True).encode(),
            headers={"Content-Type": "application/json"},
        )
        return await checked(call, parse, model, answer)

    async def _send(
        self,
        call: ItemCall,
        method: str,
        target: str,
        *,
        limit: int,
        body: bytes = b"",
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        part: bool = False,
    ) -> FederationResponse:
        timeout = timeout or _JSON_TIMEOUT
        try:
            answer = await call.client.request(
                call.item.origin,
                method,
                target,
                max_response_bytes=limit,
                subject=call.item.reader,
                body=body,
                headers=headers,
                timeout=timeout,
                read_timeout=timeout,
            )
        except FederationUnreachableError as exc:
            raise unavailable() from exc
        if answer.status != 200:
            raise await self._refused(call, answer.status, answer.body, part=part)
        return answer

    async def _open(
        self,
        call: ItemCall,
        path: Sequence[str],
        query: Mapping[str, Any] | Sequence[Any] = (),
        *,
        limit: int,
        whole: bool = False,
    ) -> tuple[FederationStream, bytes, int]:
        """Start to read a file. Returns its first bytes, which tell what it is, and its length."""
        try:
            stream = await call.client.open_stream(
                call.item.origin,
                call.target(path, query),
                max_response_bytes=limit,
                subject=call.item.reader,
                timeout=FILE_TIMEOUT,
            )
        except FederationUnreachableError as exc:
            raise unavailable() from exc
        head = bytearray()
        try:
            wanted = _TYPE_PROBE_BYTES if stream.status == 200 else MAX_TILE_BYTES
            while len(head) < wanted and (part := await stream.read()):
                head += part
            if stream.status != 200:
                raise await self._refused(call, stream.status, bytes(head), part=not whole)
            declared = stream.headers.get(FILE_LENGTH_HEADER, "")
            if _LENGTH.fullmatch(declared) is None or not len(head) <= int(declared) <= limit:
                raise unusable()
        except FederationUnreachableError as exc:
            await stream.aclose()
            raise unavailable() from exc
        except BaseException:
            await stream.aclose()
            raise
        return stream, bytes(head), int(declared)

    async def _picture(
        self, call: ItemCall, stream: FederationStream, head: bytes, length: int, name: str
    ) -> ForeignFile:
        """Pass a picture or PDF on, and refuse everything else that claims to be one."""
        kind = picture_type(head)
        if kind is None and head.startswith(b"%PDF-"):
            kind = "application/pdf"
        if kind is not None:
            return ForeignFile(kind, name, length, head, stream)
        try:
            # A vector picture is a document that can act, so it is read and rewritten.
            content = bytearray(head)
            while (
                asset_type(head) == "image/svg+xml"
                and len(content) <= MAX_TILE_BYTES
                and (part := await stream.read())
            ):
                content += part
        except FederationUnreachableError as exc:
            raise unavailable() from exc
        finally:
            await stream.aclose()
        # The rewritten picture gets a length of its own, which would hide a missing end.
        if asset_type(head) == "image/svg+xml" and len(content) != length:
            raise not_available()
        svg = await checked(call, foreign_svg, bytes(content))
        if svg is None:
            raise not_available()
        return ForeignFile("image/svg+xml", f"{name}.svg", len(svg), svg, None)

    async def _refused(
        self, call: ItemCall, status: int, body: bytes, *, part: bool
    ) -> FeedbackError:
        """Turn a refusal into one for the person here.

        A refused document can mean that access ended or changed a moment ago. Only the
        metadata tells, and reading it also brings the item up to date.
        """
        if status == 404 and part:
            return not_available()
        if status in {403, 404}:
            try:
                item = await self._incoming.open(call.email, call.item.item_id)
            except FederationSharingError as exc:
                return FeedbackError(exc.status, exc.code, str(exc))
            if item.status not in OPEN_STATUSES or status == 404:
                return refusal(item)
        if status not in _REFUSALS:
            return unavailable()
        code, message, details = _explanation(call, body)
        return FeedbackError(status, code, message, details=details)

    async def _refused_in_project(
        self, call: ItemCall, item_id: str, status: int, body: bytes
    ) -> FeedbackError:
        """Do the same for one part of a shared project, such as a chat or a document.

        Its owner says no more than that the part is not there. If the project is, only the
        part is gone, or was never for this person.
        """
        try:
            item = await self._incoming.open(call.email, item_id)
        except FederationSharingError as exc:
            return FeedbackError(exc.status, exc.code, str(exc))
        if item.status not in OPEN_STATUSES or not item.available:
            return refusal(item)
        if status == 404:
            return not_available()
        code, message, details = _explanation(call, body)
        return FeedbackError(status, code, message, details=details)

    async def _news(self, call: ItemCall) -> AsyncGenerator[bytes, None]:
        """Yield the data of every event of the item's stream, until the other side ends it."""
        try:
            stream = await call.client.open_events(
                call.item.origin,
                call.target(["events"]),
                max_response_bytes=MAX_STREAM_BYTES,
                subject=call.item.reader,
                silence=SILENCE_SECONDS,
            )
        except FederationUnreachableError as exc:
            raise unavailable() from exc
        try:
            if stream.status != 200:
                raise await self._refused(call, stream.status, b"", part=False)
            async with aclosing(read_events(stream, MAX_EVENT_BYTES)) as events:
                async for event in events:
                    yield event
        except FederationUnreachableError as exc:
            raise unavailable() from exc
        except EventTooLargeError as exc:
            raise unusable() from exc
        finally:
            await stream.aclose()

    async def _clean[T: BaseModel](self, call: ItemCall, value: T) -> T:
        return await checked(
            call, lambda: model_of(type(value), call.text.clean(value.model_dump(mode="json")))
        )


def refusal(item: IncomingItem) -> FeedbackError:
    """Say why an item cannot be used now."""
    if item.status == "pending":
        return FeedbackError(409, "not_accepted", "Accept this before you open it.")
    if item.status in OPEN_STATUSES:
        return unavailable()
    return FeedbackError(410, "no_longer_shared", "This is no longer shared with you.")


async def checked[**P, T](
    call: ItemCall, work: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run work whose time the other instance decides outside of the event loop."""
    try:
        return await foreign_work(call.email, call.item.origin, work, *args, **kwargs)
    except (ForeignContentError, ValidationError) as exc:
        raise unusable() from exc


def parse[T: BaseModel](model: type[T], answer: FederationResponse) -> T:
    """Read an answer as this model."""
    try:
        return model_of(model, load_json_object(answer.body, max_values=MAX_CONTENT_VALUES))
    except ValueError as exc:
        raise unusable() from exc


def model_of[T: BaseModel](model: type[T], value: dict[str, Any]) -> T:
    """Make a model of JSON values."""
    # Some models are strict, and then take a date as text only from JSON.
    return model.model_validate_json(msgspec.json.encode(value))


def _explanation(call: ItemCall, body: bytes) -> tuple[str, str, dict[str, Any]]:
    """Take from an error what helps the person, as plain text."""
    code, message = "refused", "The owner refused this."
    details: dict[str, Any] = {}
    try:
        answer = load_json_object(body) if len(body) <= _MAX_REFUSAL_BYTES else {}
        detail = answer.get("detail") or answer.get("error")
    except ValueError:
        detail = None
    if isinstance(detail, dict):
        if isinstance(detail.get("code"), str) and _CODE.fullmatch(detail["code"]):
            code = detail["code"]
        if isinstance(detail.get("message"), str):
            message = call.line(detail["message"], 300) or message
        given = detail.get("details")
        if isinstance(given, dict):
            seconds, latest = given.get("retry_after"), given.get("latest_deliverable_id")
            if isinstance(seconds, int) and 0 < seconds <= 86400:
                details["retry_after"] = seconds
            if isinstance(latest, str) and DOCUMENT_ID.fullmatch(latest):
                details["latest_deliverable_id"] = latest
    return code, message, details


def download_type(head: bytes) -> str:
    """Decide the type of a file to save from its first bytes."""
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    return picture_type(head) or "application/octet-stream"
