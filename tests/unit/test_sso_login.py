"""Single sign-on login state and account resolution."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.sso_login import (
    LOGIN_STATE_TTL_SECONDS,
    SsoLoginError,
    SsoLoginState,
    SsoLoginStateCodec,
    resolve_sso_account,
    safe_return_path,
    states_match,
)
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.auth.oidc import OidcIdentity
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base, User, UserSsoIdentity
from cognis.store.queries import create_user, disable_user, upsert_setting
from cognis.store.sso_identities import create_sso_identity, get_sso_identity

ISSUER = "https://idp.example.com/realms/main"
KEY = bytes(range(32))
STATE = SsoLoginState(
    state="state-1", nonce="nonce-1", code_verifier="verifier-1", return_to="/chat/c_1?tab=a"
)


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def test_login_state_round_trips_through_the_cookie_value() -> None:
    codec = SsoLoginStateCodec(KEY, issuer=ISSUER)

    sealed = codec.seal(STATE)

    assert codec.open(sealed) == STATE
    # Nothing of the state is readable in the cookie.
    assert "verifier" not in sealed and "state-1" not in sealed
    # Two sign-ins never share a value, even with equal state.
    assert codec.seal(STATE) != sealed


def test_login_state_expires() -> None:
    clock = Clock()
    codec = SsoLoginStateCodec(KEY, issuer=ISSUER, clock=clock)
    sealed = codec.seal(STATE)

    clock.now += LOGIN_STATE_TTL_SECONDS
    assert codec.open(sealed) == STATE
    clock.now += 1
    assert codec.open(sealed) is None


def test_login_state_from_the_future_is_rejected() -> None:
    clock = Clock()
    codec = SsoLoginStateCodec(KEY, issuer=ISSUER, clock=clock)
    sealed = codec.seal(STATE)

    # A small clock difference between replicas is fine, a large one is not.
    clock.now -= 30
    assert codec.open(sealed) == STATE
    clock.now -= 60
    assert codec.open(sealed) is None


@pytest.mark.parametrize(
    "value",
    [None, "", "not-base64!", "AAAA", "A" * 4000],
)
def test_login_state_rejects_values_it_did_not_seal(value: str | None) -> None:
    assert SsoLoginStateCodec(KEY, issuer=ISSUER).open(value) is None


def test_login_state_is_bound_to_key_and_provider() -> None:
    sealed = SsoLoginStateCodec(KEY, issuer=ISSUER).seal(STATE)

    assert SsoLoginStateCodec(bytes(32), issuer=ISSUER).open(sealed) is None
    assert SsoLoginStateCodec(KEY, issuer="https://other.example.com").open(sealed) is None
    # One changed character breaks the authentication tag.
    changed = sealed[:-2] + ("A" if sealed[-2] != "A" else "B") + sealed[-1]
    assert SsoLoginStateCodec(KEY, issuer=ISSUER).open(changed) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/", "/"),
        ("/chat/c_1?tab=a#top", "/chat/c_1?tab=a#top"),
        ("/settings/users", "/settings/users"),
        (None, "/"),
        ("", "/"),
        ("chat", "/"),
        ("https://evil.example.com/", "/"),
        ("//evil.example.com/", "/"),
        ("/\\evil.example.com/", "/"),
        ("/chat\\..\\x", "/"),
        ("/chat\nSet-Cookie: a=b", "/"),
        ("/chat\x7f", "/"),
        ("/" + "a" * 1024, "/"),
        ("/" + "a" * 1023, "/" + "a" * 1023),
    ],
)
def test_only_paths_of_this_site_are_returned_to(raw: str | None, expected: str) -> None:
    assert safe_return_path(raw) == expected


def test_states_are_compared_exactly() -> None:
    assert states_match("state-1", "state-1") is True
    assert states_match("state-1", "state-2") is False
    assert states_match("state-1", "") is False
    assert states_match("state-1", None) is False


@pytest_asyncio.fixture
async def factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/sso.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


def _identity(
    subject: str = "subject-1",
    *,
    email: str | None = "ada@example.com",
    email_verified: bool = True,
    name: str | None = "Ada Lovelace",
    issuer: str = ISSUER,
) -> OidcIdentity:
    return OidcIdentity(
        issuer=issuer, subject=subject, email=email, email_verified=email_verified, name=name
    )


async def _add_user(
    factory: async_sessionmaker[AsyncSession],
    email: str = "ada@example.com",
    *,
    role: str = "user",
    disabled: bool = False,
) -> None:
    async with factory() as session:
        await create_user(session, email=email, name="Ada", password_hash="hash", role=role)
        if disabled:
            await disable_user(session, email, disabled_by="admin@example.com")
        await session.commit()


async def _set(factory: async_sessionmaker[AsyncSession], key: str, value: object) -> None:
    async with factory() as session:
        await upsert_setting(session, key=key, value=value, category="security")
        await session.commit()


async def _resolve(
    factory: async_sessionmaker[AsyncSession],
    identity: OidcIdentity,
    *,
    trust_unverified_email: bool = False,
) -> tuple[str, str]:
    async with factory() as session:
        account = await resolve_sso_account(
            session, identity, trust_unverified_email=trust_unverified_email
        )
        await session.commit()
        return account.user.email, account.outcome


async def _rejected(
    factory: async_sessionmaker[AsyncSession],
    identity: OidcIdentity,
    *,
    trust_unverified_email: bool = False,
) -> tuple[str, str]:
    with pytest.raises(SsoLoginError) as failure:
        await _resolve(factory, identity, trust_unverified_email=trust_unverified_email)
    return failure.value.code, failure.value.reason


async def _count(factory: async_sessionmaker[AsyncSession], model: type) -> int:
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def test_first_sign_in_links_the_account_with_the_verified_email(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory, "Ada@example.com")

    # The provider reports another letter case than the account has.
    assert await _resolve(factory, _identity(email="ada@EXAMPLE.com")) == (
        "Ada@example.com",
        "linked",
    )
    async with factory() as session:
        linked = await get_sso_identity(session, issuer=ISSUER, subject="subject-1")
    assert linked is not None
    assert linked.user_email == "Ada@example.com"
    assert linked.last_login_at is not None


async def test_later_sign_ins_follow_the_subject_not_the_email(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory, "ada@example.com")
    await _add_user(factory, "grace@example.com")
    await _resolve(factory, _identity())

    # The provider now reports an email that belongs to another account, or none
    # at all: the person is still who the subject says.
    assert await _resolve(factory, _identity(email="grace@example.com")) == (
        "ada@example.com",
        "known",
    )
    assert await _resolve(factory, _identity(email=None, email_verified=False)) == (
        "ada@example.com",
        "known",
    )
    assert await _count(factory, UserSsoIdentity) == 1


async def test_an_unverified_email_never_links_an_account(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory)

    assert await _rejected(factory, _identity(email_verified=False)) == (
        "email_unverified",
        "email_not_verified",
    )
    assert await _count(factory, UserSsoIdentity) == 0
    # The operator may decide to trust a provider that sends no verification flag.
    assert await _resolve(
        factory, _identity(email_verified=False), trust_unverified_email=True
    ) == ("ada@example.com", "linked")


async def test_a_first_sign_in_without_email_is_rejected(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory)

    assert await _rejected(factory, _identity(email=None)) == (
        "email_missing",
        "email_claim_missing",
    )


async def test_disabled_accounts_cannot_sign_in(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory, "new@example.com", disabled=True)
    await _add_user(factory, "known@example.com")
    await _resolve(factory, _identity("subject-known", email="known@example.com"))
    async with factory() as session:
        await disable_user(session, "known@example.com", disabled_by="admin@example.com")
        await session.commit()

    assert await _rejected(factory, _identity("subject-new", email="new@example.com")) == (
        "account_disabled",
        "account_disabled",
    )
    assert await _rejected(factory, _identity("subject-known", email="known@example.com")) == (
        "account_disabled",
        "account_disabled",
    )
    # A disabled account is not linked either.
    assert await _count(factory, UserSsoIdentity) == 1


async def test_the_system_account_is_never_signed_in(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory, SYSTEM_USER_EMAIL, role="system")

    assert await _rejected(factory, _identity(email=SYSTEM_USER_EMAIL)) == (
        "not_provisioned",
        "system_account",
    )
    assert await _count(factory, UserSsoIdentity) == 0


async def test_an_account_linked_to_another_person_is_not_taken_over(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory)
    await _resolve(factory, _identity("subject-1"))

    # Another subject arrives with the same verified email: the provider reused
    # the address or recreated the person. An administrator decides.
    assert await _rejected(factory, _identity("subject-2")) == (
        "identity_conflict",
        "account_linked_to_other_subject",
    )
    assert await _count(factory, UserSsoIdentity) == 1


async def test_a_link_at_a_former_provider_does_not_block_the_new_one(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory)
    await _resolve(factory, _identity("subject-1", issuer="https://old.example.com"))

    assert await _resolve(factory, _identity("subject-9")) == ("ada@example.com", "linked")
    assert await _count(factory, UserSsoIdentity) == 2


async def test_an_email_that_names_several_accounts_needs_an_exact_match(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory, "ada@example.com")
    await _add_user(factory, "Ada@example.com")

    assert await _rejected(factory, _identity(email="ADA@example.com")) == (
        "identity_conflict",
        "email_matches_several_accounts",
    )
    assert await _resolve(factory, _identity(email="Ada@example.com")) == (
        "Ada@example.com",
        "linked",
    )


async def test_unknown_people_are_rejected_unless_accounts_are_created_automatically(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    assert await _rejected(factory, _identity()) == ("not_provisioned", "auto_provision_off")
    assert await _count(factory, User) == 0

    await _set(factory, "security.sso_auto_provision", True)

    assert await _resolve(factory, _identity(email="Ada.Lovelace@Example.com")) == (
        "ada.lovelace@example.com",
        "created",
    )
    async with factory() as session:
        user = await session.get(User, "ada.lovelace@example.com")
    assert user is not None
    assert (user.name, user.role, user.password_hash, user.is_active) == (
        "Ada Lovelace",
        "user",
        None,
        True,
    )
    # The next sign-in finds the account by its subject.
    assert await _resolve(factory, _identity(email="Ada.Lovelace@Example.com")) == (
        "ada.lovelace@example.com",
        "known",
    )
    assert await _count(factory, User) == 1


async def test_automatic_accounts_can_be_limited_to_email_domains(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _set(factory, "security.sso_auto_provision", True)
    await _set(factory, "security.sso_auto_provision_domains", ["Example.com", "example.org"])

    assert await _rejected(factory, _identity(email="eve@evil.example.net")) == (
        "not_provisioned",
        "email_domain_not_allowed",
    )
    # A subdomain is another domain, and so is a domain that only ends alike.
    assert await _rejected(factory, _identity(email="eve@mail.example.com")) == (
        "not_provisioned",
        "email_domain_not_allowed",
    )
    assert await _rejected(factory, _identity(email="eve@notexample.com")) == (
        "not_provisioned",
        "email_domain_not_allowed",
    )
    assert await _resolve(factory, _identity("subject-2", email="grace@EXAMPLE.org")) == (
        "grace@example.org",
        "created",
    )
    assert await _count(factory, User) == 1


async def test_an_unusable_email_creates_no_account(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _set(factory, "security.sso_auto_provision", True)

    assert await _rejected(factory, _identity(email="not an email")) == (
        "email_missing",
        "email_claim_invalid",
    )
    assert await _rejected(factory, _identity(email_verified=False)) == (
        "email_unverified",
        "email_not_verified",
    )
    assert await _count(factory, User) == 0


async def test_a_concurrent_first_sign_in_fails_on_the_constraint_and_is_found_on_retry(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """The route retries once after ``IntegrityError``; the retry must find the winner."""
    await _add_user(factory)

    async with factory() as loser:
        # The loser has read "no identity yet" when the winner commits its link.
        assert await get_sso_identity(loser, issuer=ISSUER, subject="subject-1") is None
        await loser.rollback()
        await _resolve(factory, _identity())
        with pytest.raises(IntegrityError):
            await create_sso_identity(
                loser, issuer=ISSUER, subject="subject-1", user_email="ada@example.com"
            )
        await loser.rollback()

    assert await _resolve(factory, _identity()) == ("ada@example.com", "known")
    assert await _count(factory, UserSsoIdentity) == 1
