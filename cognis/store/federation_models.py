"""Federation metadata: other instances, their people, what is shared with them and by them.

Content-free (docs/specs/08-federation.md, section 14.4). Policy lives in settings;
nothing here decides whom this instance trusts.

Rows are locked in this order: account, federation settings, sign-in code, shared resource,
instance, home link, directory entry, person, grant or item, A2A task, outbox. A transaction may
leave steps out, but never goes back. The attempts and the challenge of a second factor come
before the account.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from cognis.store.models import Base


def _now() -> datetime:
    return datetime.now(UTC)


class FederationInstanceRow(Base):
    """What this instance observed about another one.

    The row exists only after that instance proved its identity, or answered a call.
    """

    __tablename__ = "federation_instances"

    instance_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Canonical (cognis.core.federation.identity).
    origin: Mapped[str] = mapped_column(String(300), unique=True, nullable=False)
    # The discovery document that last proved the instance, and its Unix time. Both
    # stay empty while only this side has called.
    discovery: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    discovery_fetched_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, default=_now
    )
    last_contact_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, default=_now
    )
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # Backoff of the two workers. They are separate, because an instance can accept
    # our events while it cannot answer our reads. ``failing_since`` starts again after
    # a pause, so it covers only time in which the instance was really tried.
    outbox_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    outbox_retry_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    outbox_failing_since: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    intake_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    intake_retry_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    intake_failing_since: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    # Shares that this instance sent while too many others waited for the same person.
    dropped_items: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # When the copy of the instance's directory was read. Null without a copy.
    directory_read_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )


class FederationDirectoryEntryRow(Base):
    """Somebody whom a trusted instance lists for the people search here.

    Part of a copy that is replaced with every read. Nothing refers to it: whoever is found
    through it becomes a :class:`FederatedPrincipalRow` first.
    """

    __tablename__ = "federation_directory_entries"

    instance_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("federation_instances.instance_id"), primary_key=True
    )
    username: Mapped[str] = mapped_column(String(32), primary_key=True)
    # Cleaned text of the other instance.
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    bio: Mapped[str | None] = mapped_column(String(280), nullable=True)


class FederationPackageCatalogRow(Base):
    """What a trusted instance offers, as it answered last (docs/specs/08-federation.md, 13.2).

    A copy that can be asked for again. Its key is an entry of the trust list, so other
    instances cannot add rows; the row goes when the trust ends.
    """

    __tablename__ = "federation_package_catalogs"

    # Canonical (cognis.core.federation.identity).
    origin: Mapped[str] = mapped_column(String(300), primary_key=True)
    # The offered packages, cleaned. Null while the instance never answered.
    packages: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON(none_as_null=True), nullable=True
    )
    # SHA-256 of ``packages``, so that a controller parses a copy only once.
    digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # When the instance failed to answer, if it has not answered since.
    failed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)


class FederationOutboxRow(Base):
    """The newest undelivered event of one resource for one instance."""

    __tablename__ = "federation_outbox"

    instance_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("federation_instances.instance_id"), primary_key=True
    )
    resource_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    resource_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    recipient: Mapped[str | None] = mapped_column(String(32), nullable=True)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Changes whenever the event is replaced, so a delivery settles only what it sent.
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    enqueued_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class FederationInboundSyncRow(Base):
    """A resource of another instance that still has to be read again, or applied here."""

    __tablename__ = "federation_inbound_sync"

    instance_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("federation_instances.instance_id"), primary_key=True
    )
    resource_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    resource_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # As the sender wrote it; nobody checked yet whether this person exists.
    recipient: Mapped[str | None] = mapped_column(String(32), nullable=True)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # New with every event that is stored here, so work on an older one can notice.
    generation: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default=""
    )
    # What the owner answered about it. Null until it was read.
    resource: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    received_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    # Backoff of this resource alone, for problems the instance is not to blame for.
    failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    retry_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)

    __table_args__ = (Index("ix_federation_inbound_sync_received", "received_at"),)


class FederatedPrincipalRow(Base):
    """A person on another instance, as far as this one knows them.

    A cache for display that can be rebuilt. It grants nothing, is no account, and never
    signs in.
    """

    __tablename__ = "federated_principals"
    __table_args__ = (
        UniqueConstraint("instance_id", "username"),
        # Two people never appear under one short handle, whatever its domain says meanwhile.
        Index("uq_federated_principals_short_handle", "short_handle", unique=True),
    )

    principal_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    instance_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("federation_instances.instance_id"), nullable=False
    )
    username: Mapped[str] = mapped_column(String(32), nullable=False)
    # Cleaned text of the other instance.
    display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    bio: Mapped[str | None] = mapped_column(String(280), nullable=True)
    # Our own re-encoded copy in the ``avatars`` namespace.
    avatar_image_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    profile_version: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    # When the profile was asked for last. Null until somebody here decided something about the
    # person: before that, reading it would tell the other instance who exists here.
    fetched_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # Canonical ``@name@domain`` that the person claimed and that its domain confirmed at this
    # time. Shown only for a day, so read it through ``people.to_person``. A time without a
    # name says when the name was taken away, so that an older answer does not bring it back.
    short_handle: Mapped[str | None] = mapped_column(String(300), nullable=True)
    short_handle_checked_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    last_used_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class FederationGrantRow(Base):
    """What a local owner lets a person on another instance use. The only remote authority.

    Rows are never deleted: the other side learns from them that access ended.
    """

    __tablename__ = "federation_grants"
    __table_args__ = (
        Index(
            "uq_federation_grants_active",
            "resource_type",
            "resource_id",
            "principal_id",
            "origin",
            unique=True,
            sqlite_where=text("status = 'active'"),
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_federation_grants_owner", "owner_email"),
        Index("ix_federation_grants_principal", "principal_id"),
    )

    grant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Null once the owner's account is deleted.
    owner_email: Mapped[str | None] = mapped_column(
        String, ForeignKey("users.email"), nullable=True
    )
    # Fixed by the first share, so the other side still learns whose grant ended.
    owner_username: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(16), nullable=False)
    # Lineage ID, agent ID or project ID.
    resource_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # ``deliverable`` or ``artifact``; only for documents.
    document_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    principal_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("federated_principals.principal_id"), nullable=False
    )
    capabilities: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default="1")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class FederationInboundItemRow(Base):
    """Something that a person on another instance shared with, or started toward, a local one.

    Metadata only. The owning instance checks every use.
    """

    __tablename__ = "federation_inbound_items"
    __table_args__ = (
        UniqueConstraint("recipient_email", "instance_id", "resource_type", "remote_id"),
        Index("ix_federation_inbound_items_instance", "instance_id"),
        Index("ix_federation_inbound_items_owner", "owner_principal_id"),
    )

    item_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    recipient_email: Mapped[str] = mapped_column(String, ForeignKey("users.email"), nullable=False)
    instance_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("federation_instances.instance_id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(16), nullable=False)
    # The ID on the owning instance, which chose it.
    remote_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # What the owning instance calls the agent of an agent share, in the paths of its A2A API.
    remote_agent_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    owner_principal_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("federated_principals.principal_id"), nullable=False
    )
    capabilities: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    # The owner's version of what is stored here.
    version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # When the person first opened, accepted or declined it. Until then nothing may tell
    # the other instance that this person exists.
    answered_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # Set when the owner withdrew it while it waited unanswered: until then it still counts
    # as waiting for the limits.
    place_until: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    local_conversation_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("conversations.conversation_id", ondelete="SET NULL"), nullable=True
    )
    # What the person decided for themselves. Nothing of it reaches the owner.
    starred: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Whether custom views may start by themselves in browsers that cannot keep them from
    # contacting somebody.
    custom_views_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class FederationProjectMarkRow(Base):
    """What a person here noted for themselves about a part of a project of another instance.

    The project is an incoming item. Its chats and documents stay on the other instance, so
    only their IDs are here. Nothing of it reaches the owner.
    """

    __tablename__ = "federation_project_marks"

    item_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("federation_inbound_items.item_id", ondelete="CASCADE"),
        primary_key=True,
    )
    # The ID of a chat or document, which the other instance chose.
    remote_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    # The time of the last message that the person saw, by the other instance's clock.
    read_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # The same choices as for a document that was shared alone. The title is kept only while
    # the document is starred.
    starred: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    custom_views_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )


class FederationUserBlockRow(Base):
    """A remote person or a whole instance that a local person wants nothing from."""

    __tablename__ = "federation_user_blocks"
    __table_args__ = (
        CheckConstraint(
            "(principal_id IS NULL) <> (instance_id IS NULL)",
            name="ck_federation_user_blocks_one_target",
        ),
        UniqueConstraint("user_email", "principal_id"),
        UniqueConstraint("user_email", "instance_id"),
    )

    block_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_email: Mapped[str] = mapped_column(String, ForeignKey("users.email"), nullable=False)
    principal_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("federated_principals.principal_id"), nullable=True
    )
    instance_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("federation_instances.instance_id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class FederationHomeLinkRow(Base):
    """The home identity that a local account may sign in with instead of its password.

    Only the signed-in owner of the account creates it. The instance vouches for the person
    only while an administrator lists it as trusted.
    """

    __tablename__ = "federation_home_links"
    # One account per identity, and one identity per account.
    __table_args__ = (UniqueConstraint("instance_id", "username"),)

    # An older release that runs beside this one deletes accounts without knowing the table.
    user_email: Mapped[str] = mapped_column(
        String, ForeignKey("users.email", ondelete="CASCADE"), primary_key=True
    )
    instance_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("federation_instances.instance_id"), nullable=False
    )
    # The username there. It was fixed when the instance first named the person.
    username: Mapped[str] = mapped_column(String(32), nullable=False)
    linked_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class FederationLoginCodeRow(Base):
    """A person here agreed to sign in to another instance, which has not asked yet who it is.

    Deleted when it is used, whatever comes of that, or within an hour after it expired.
    """

    __tablename__ = "federation_login_codes"

    # SHA-256 of the code, which only the browser and the other instance get.
    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_email: Mapped[str] = mapped_column(
        String, ForeignKey("users.email", ondelete="CASCADE"), nullable=False
    )
    # Of the account at that moment: signing out everywhere ends the code too.
    auth_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # Canonical origin of the instance that may use it, and what it has to prove.
    client_origin: Mapped[str] = mapped_column(String(300), nullable=False)
    code_challenge: Mapped[str] = mapped_column(String(43), nullable=False)
    nonce: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class A2ATaskRow(Base):
    """One message of a remote person or program to a local agent, and how the work ended.

    Metadata only: the message and the answer are in the conversation's Intaris events.
    ``cognis/core/a2a/tasks.py`` owns every change of ``state``.
    """

    __tablename__ = "a2a_tasks"
    __table_args__ = (
        CheckConstraint(
            "(principal_id IS NULL) <> (access_key_id IS NULL)", name="ck_a2a_tasks_one_caller"
        ),
        # A repeated message finds its task here, on every replica.
        UniqueConstraint("principal_id", "message_id", name="uq_a2a_tasks_message"),
        Index("uq_a2a_tasks_key_message", "access_key_id", "message_id", unique=True),
        Index("ix_a2a_tasks_key_created", "access_key_id", "created_at"),
        # A context works on one message at a time.
        Index(
            "uq_a2a_tasks_open_context",
            "context_id",
            unique=True,
            sqlite_where=text("state IN ('submitted', 'working')"),
            postgresql_where=text("state IN ('submitted', 'working')"),
        ),
        Index("ix_a2a_tasks_context", "context_id"),
        Index("ix_a2a_tasks_conversation", "conversation_id"),
        Index("ix_a2a_tasks_agent_state", "agent_id", "state"),
        Index("ix_a2a_tasks_principal_created", "principal_id", "created_at"),
    )

    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # What the caller continues a conversation with. Never the conversation's own ID.
    context_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # Null once the owner deleted the conversation. The row stays, so that a repeated
    # message does not start the work again.
    conversation_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("conversations.conversation_id", ondelete="SET NULL"), nullable=True
    )
    # Whose task it is: a person's, or a program's with an access key.
    principal_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("federated_principals.principal_id"), nullable=True
    )
    access_key_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("agent_access_keys.access_key_id", name="fk_a2a_tasks_access_key"),
        nullable=True,
    )
    agent_id: Mapped[str] = mapped_column(
        String, ForeignKey("agents.agent_id", ondelete="CASCADE"), nullable=False
    )
    # The project through which the person has the agent. Null for an agent shared alone. A
    # conversation is continued only in the same way.
    project_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # The caller's ID of the message, and a hash of everything it asked for.
    message_id: Mapped[str] = mapped_column(String(255), nullable=False)
    message_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # Written in the transaction that admits the turn. The turns that continue it are found
    # through the durable handoff in ``direct_turn_requests``. Null if none was admitted.
    direct_turn_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    # Why it failed: a code that is safe to show.
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    # Whether the caller said that it can answer questions. Otherwise the agent asks none.
    takes_questions: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # The open question to the person (a notification), while the agent waits for the answer.
    question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Where the final answer is: ``{"parts": [[session ID, sequence], ...]}`` of the Intaris
    # events whose text makes it up, in order. Null unless the task completed.
    final_event_ref: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Artifact and deliverable IDs that the turn presented.
    artifact_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    # The age of the newest file that the conversation had before. None of those can be a
    # result of this task.
    files_after: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class A2APushRow(Base):
    """An address where a program wants to hear how one of its tasks is.

    ``cognis/core/a2a/pushes.py`` owns every change.
    """

    __tablename__ = "a2a_pushes"
    __table_args__ = (Index("ix_a2a_pushes_due", "access_key_id", "next_at"),)

    task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("a2a_tasks.task_id", ondelete="CASCADE"), primary_key=True
    )
    # The program's own ID for it, or one from here.
    config_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    # The key of the task, which never changes. Here for the index: every key has its own turn.
    access_key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # The path and query at the origin that is registered with the access key.
    target: Mapped[str] = mapped_column(String(2048), nullable=False)
    # What the program wants to get back with each push, encrypted.
    sealed: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # The version of the task that was told last.
    sent_version: Mapped[int] = mapped_column(BigInteger, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    next_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class A2ARemoteTaskRow(Base):
    """One message from here to an agent elsewhere, and how the work on it ended.

    The other side of :class:`A2ATaskRow`. Metadata only: the message and the answer are in
    the conversation's Intaris events. ``cognis/core/a2a/remote_tasks.py`` owns every change.
    """

    __tablename__ = "a2a_remote_tasks"
    __table_args__ = (
        CheckConstraint(
            "(item_id IS NULL) <> (external_agent_id IS NULL)", name="ck_a2a_remote_tasks_one_agent"
        ),
        Index("ix_a2a_remote_tasks_external", "external_agent_id"),
        # A turn that runs again after a crash finds its message here.
        UniqueConstraint("direct_turn_request_id", name="uq_a2a_remote_tasks_turn"),
        Index("ix_a2a_remote_tasks_conversation", "local_conversation_id", "created_at"),
        Index("ix_a2a_remote_tasks_item", "item_id", "remote_task_id"),
        Index("ix_a2a_remote_tasks_due", "next_check_at"),
    )

    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Null once the conversation is deleted. The row stays until the other instance knows
    # that nobody waits for its work any more.
    local_conversation_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("conversations.conversation_id", ondelete="SET NULL"), nullable=True
    )
    # What gives access, asked again before every request: the share of an agent of another
    # instance, or the external agent that the person added.
    item_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("federation_inbound_items.item_id"), nullable=True
    )
    external_agent_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("external_agents.external_agent_id", name="fk_a2a_remote_tasks_external_agent"),
        nullable=True,
    )
    # The agent on the other instance. For an external agent the same as ``external_agent_id``.
    remote_agent_id: Mapped[str] = mapped_column(String(255), nullable=False)
    # Set before a message leaves for an external agent, and taken back only when it certainly
    # did not arrive. Whoever finds it there must not send the message again.
    may_have_arrived_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    # The turn that waits. It decides whether a result is still wanted.
    direct_turn_request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    turn_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # Written before the first send, so that every repetition is the same message there.
    message_id: Mapped[str] = mapped_column(String(64), nullable=False)
    context_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Null until the other instance answered the message.
    remote_task_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    # Why there is no answer: a code of this instance.
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The open question of the other agent, as a notification of this instance.
    question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The question whose answer may have reached an external agent. Set before the answer leaves,
    # and taken back only when it certainly did not arrive. It must not be sent again.
    answered_question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Where the answer is: ``{"session_id", "seq"}`` of the Intaris event.
    result_ref: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # The task has to be stopped there, because nobody here waits for it.
    cancel_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # When the worker looks next, and how often it did since something changed. Null when
    # there is nothing to do.
    next_check_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    checks: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # When the other instance last said something about this message.
    contacted_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # Raised by every change, which applies only to the version that it saw.
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class ExternalAgentRow(Base):
    """An agent outside Cognis that a person here added by its Agent Card.

    It belongs to that person alone. ``cognis/core/a2a/external_agents.py`` owns every change.
    """

    __tablename__ = "external_agents"
    __table_args__ = (Index("ix_external_agents_owner", "owner_email", "removed_at"),)

    external_agent_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_email: Mapped[str] = mapped_column(String, ForeignKey("users.email"), nullable=False)
    # The person's own name for it, instead of the one in the card.
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Canonical (cognis.core.federation.identity). Every request goes there.
    origin: Mapped[str] = mapped_column(String(300), nullable=False)
    # The path and query of the card at the origin.
    card_target: Mapped[str] = mapped_column(String(2048), nullable=False)
    # The last card that could be used, cleaned, and when it was read.
    card: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    card_read_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    # Why the card that is there now cannot be used. Null when it can.
    card_problem: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # How this instance authenticates, as the person confirmed it: what the card asked for, and
    # the reference of a stored credential, never its value. Null without authentication.
    access: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # The person's latest chat with it.
    local_conversation_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("conversations.conversation_id", ondelete="SET NULL"), nullable=True
    )
    # The row stays while messages refer to it, and gives no access any more.
    removed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # Raised by every change of the person and of the card.
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class AgentAccessKeyRow(Base):
    """A key with which one program outside Cognis uses one agent. It is that program here.

    ``cognis/core/a2a/access_keys.py`` owns every change.
    """

    __tablename__ = "agent_access_keys"
    __table_args__ = (Index("ix_agent_access_keys_agent", "agent_id", "revoked_at"),)

    access_key_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    agent_id: Mapped[str] = mapped_column(
        String, ForeignKey("agents.agent_id", ondelete="CASCADE"), nullable=False
    )
    # On whose authority. Without effect once the agent belongs to somebody else.
    owner_email: Mapped[str] = mapped_column(String, ForeignKey("users.email"), nullable=False)
    # What the owner calls the program.
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # SHA-256 of the whole key. Null until its owner looked at it, and again once it is revoked.
    secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The same choices that an agent has for people elsewhere. Null means the default profile.
    step_profile_id: Mapped[str | None] = mapped_column(String, nullable=True)
    returns_documents: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Where the program runs, as its owner says. Push notifications go there and nowhere else.
    origin: Mapped[str | None] = mapped_column(String(300), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    # To about five minutes.
    last_used_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
