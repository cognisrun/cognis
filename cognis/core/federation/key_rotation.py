"""Replacing this instance's signing key without losing contact (spec section 6.2).

A rotation takes three steps, and each one replaces the key file in one atomic write:

1. publish: the new key is added, and the old one still signs;
2. switch: the new key signs, once no copy of the discovery document without it is used;
3. retire: the old key is removed, once nothing signed with it can still be accepted.

The file holds the whole state: the keys, which one signs, and since when the rotation
waits. A crash therefore leaves the state before a step or after it, and any controller
that has the file can go on, however long nobody did. The time is written after the step,
in a second write: a step counts from a moment at which others could see it already.

Controllers can share the file. A lock next to it makes them take turns, and each step is
decided from what the file holds under that lock. They read the file whenever they sign or
publish (:meth:`LocalInstance.refresh`), so they need not tell each other about a step.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import stat
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel

from cognis.core.federation.discovery import DISCOVERY_LIFETIME_SECONDS
from cognis.core.federation.key_source import FetchLimits
from cognis.core.federation.keys import (
    FederationKeySet,
    InvalidKeySetError,
    load_key_set,
)
from cognis.core.federation.tokens import CLOCK_SKEW_SECONDS, TOKEN_LIFETIME_SECONDS, Clock
from cognis.logging import get_logger

logger = get_logger(__name__)

# What the spec does not count: the clocks of our own controllers differ, and a network file
# system shows a new file late.
_MARGIN_SECONDS: Final = 300
# The last copy without the new key was fetched just before the new key was published, and
# is used for its lifetime, by a clock that the other instance allows to be this far off.
PUBLISH_SECONDS: Final = int(
    DISCOVERY_LIFETIME_SECONDS + FetchLimits().clock_skew + _MARGIN_SECONDS
)
# The last request signed with the old key left just before the new key began to sign.
RETIRE_SECONDS: Final = TOKEN_LIFETIME_SECONDS + CLOCK_SKEW_SECONDS + _MARGIN_SECONDS

_PUBLISH_MINUTES: Final = ceil(PUBLISH_SECONDS / 60)
_RETIRE_MINUTES: Final = ceil(RETIRE_SECONDS / 60)

PLAN: Final = (
    f"Cognis publishes a new key at once, signs with it {_PUBLISH_MINUTES} minutes later, "
    f"and removes the old key {_RETIRE_MINUTES} minutes after that."
)
_MANUAL_STEPS: Final = (
    "Rotate a key that the deployment provides there, by hand: "
    "1. Create a key and add it at the end of the list `keys`; leave `active_kid` as it is. "
    f"2. When every controller has published it for {_PUBLISH_MINUTES} minutes, set "
    "`active_kid` to the new key. "
    f"3. When every controller has signed with it for {_RETIRE_MINUTES} minutes, remove the "
    "old key. The operation `status` shows which of these steps comes next. The deployment "
    "guide has the commands."
)


class KeyRotationRefusedError(Exception):
    """The key cannot be rotated here.

    The message is for administrators and holds no key material.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class KeyRotationStatus(BaseModel):
    """Where the replacement of the signing key stands."""

    # idle: one key. published: a newer key waits to sign. switched: an older key is left.
    stage: Literal["idle", "published", "switched"]
    # Whether Cognis takes the next step itself, or could start a rotation.
    automatic: bool
    next_step: str | None = None
    # Not before this time. None when the key set does not tell, or not yet.
    next_step_at: datetime | None = None


def _describe(key_set: FederationKeySet, *, changeable: bool) -> KeyRotationStatus:
    kids, active = key_set.kids, key_set.active_kid
    rotation = key_set.rotation
    if rotation is not None and changeable:
        published = active == rotation.old_kid
        since, wait = rotation.step_at, _wait_seconds(published=published)
        return KeyRotationStatus(
            stage="published" if published else "switched",
            automatic=True,
            next_step=(
                f"Cognis signs with the new key {rotation.new_kid}."
                if published
                else f"Cognis removes the old key {rotation.old_kid}."
            ),
            next_step_at=None if since is None else datetime.fromtimestamp(since + wait, UTC),
        )
    if len(kids) == 1:
        return KeyRotationStatus(stage="idle", automatic=changeable)
    # A rotation by hand. The file does not say since when each controller has it, but new
    # keys go to the end of the list.
    if active != kids[-1]:
        return KeyRotationStatus(
            stage="published",
            automatic=False,
            next_step=(
                f"Set active_kid to {kids[-1]}, when every controller has published that key "
                f"for {_PUBLISH_MINUTES} minutes."
            ),
        )
    return KeyRotationStatus(
        stage="switched",
        automatic=False,
        next_step=(
            f"Remove {', '.join(kids[:-1])}, when every controller has signed with {active} "
            f"for {_RETIRE_MINUTES} minutes."
        ),
    )


def _wait_seconds(*, published: bool) -> int:
    return PUBLISH_SECONDS if published else RETIRE_SECONDS


def _next_key_set(key_set: FederationKeySet, now: int) -> tuple[str, FederationKeySet] | None:
    """Return what to do now and the key set after it, or None when nothing is due."""
    rotation = key_set.rotation
    if rotation is None:
        return None
    # No time: a crash came between a step and its time. A time in the future: the clock was
    # set back, and nobody can tell how long ago the step was.
    if rotation.step_at is None or now < rotation.step_at - _MARGIN_SECONDS:
        return "start_wait", key_set.start_wait(now)
    published = key_set.active_kid == rotation.old_kid
    if now < rotation.step_at + _wait_seconds(published=published):
        return None
    if published:
        return "sign_with_new_key", key_set.sign_with_new_key()
    return "remove_old_key", key_set.remove_old_key()


class KeyRotator:
    """Takes the steps on the key file. The methods block, so call them in a thread."""

    def __init__(self, path: Path, *, external: bool, clock: Clock = time.time) -> None:
        """``external`` says that the file belongs to the deployment, which keeps it as it is."""
        self.external = external
        self._path = path
        self._clock = clock

    def describe(self, key_set: FederationKeySet) -> KeyRotationStatus:
        """Say where a rotation stands and what comes next.

        ``key_set`` is what the controller uses, also when the file has broken since.
        """
        try:
            self._load()
        except KeyRotationRefusedError as problem:
            stands = _describe(key_set, changeable=False)
            repair = f"Restore or replace the key file first. {problem}"
            return stands.model_copy(update={"next_step": repair})
        try:
            self._check()
        except KeyRotationRefusedError:
            return _describe(key_set, changeable=False)
        return _describe(key_set, changeable=True)

    def start(self, *, preview: bool = False) -> bool:
        """Publish a new key, or only check that this is possible.

        Returns False when a rotation has started already; nothing changes then. Raises
        :class:`KeyRotationRefusedError`.
        """
        self._check()
        key_set = self._load()
        if preview:
            return len(key_set.kids) == 1
        try:
            with self._locked():
                key_set = self._load()
                if len(key_set.kids) > 1:
                    return False
                self._take("publish_new_key", key_set.publish_new_key())
        except BlockingIOError:
            raise KeyRotationRefusedError(
                "federation_key_busy",
                "Another controller is changing the key set at this moment. Nothing was "
                "changed here. Read the status before you try again.",
            ) from None
        except OSError as exc:
            raise KeyRotationRefusedError(
                "federation_key_not_changeable",
                f"The key file could not be replaced ({type(exc).__name__}). Read the status "
                f"before you try again. {_MANUAL_STEPS}",
            ) from exc
        return True

    def advance(self) -> None:
        """Take the step that is due, if one is.

        Call it periodically on any controller that has the file. When a call fails or
        never comes, the next one takes the step.
        """
        if self.external or not self._due():
            return
        self._check()
        # Whoever has the lock takes the step.
        with contextlib.suppress(BlockingIOError), self._locked():
            # Another controller may have taken it before this one got the lock.
            due = self._due()
            if due:
                self._take(*due)

    def _due(self) -> tuple[str, FederationKeySet] | None:
        key_set = load_key_set(self._path)
        return _next_key_set(key_set, int(self._clock())) if key_set is not None else None

    def _load(self) -> FederationKeySet:
        """Return the key set to rotate. A first one is made at startup only."""
        try:
            key_set = load_key_set(self._path)
        except InvalidKeySetError as exc:
            raise KeyRotationRefusedError(
                "federation_key_invalid", f"The key file cannot be used: {exc}"
            ) from None
        if key_set is None:
            raise _missing()
        return key_set

    def _check(self) -> None:
        """Refuse a file that Cognis did not create, for example a mounted secret."""
        if self.external:
            raise KeyRotationRefusedError(
                "federation_key_external",
                "The key set comes from the deployment (COGNIS_REQUIRE_EXTERNAL_CRYPTO=true), "
                f"and Cognis never changes it. {_MANUAL_STEPS}",
            )
        try:
            info = self._path.lstat()
        except FileNotFoundError:
            raise _missing() from None
        except OSError as exc:
            raise _not_changeable(type(exc).__name__) from exc
        if not (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and os.access(self._path.parent, os.W_OK)
        ):
            raise _not_changeable("it is a link, belongs to another user, or is read-only here")

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Keep other controllers from changing the key file, or raise ``BlockingIOError``.

        The lock has a file of its own, because a step replaces the key file. The system
        ends the lock with the process. The file stays: after a removal, two controllers
        could hold locks on different files of the same name.
        """
        descriptor = os.open(self._sibling("lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(descriptor)

    def _take(self, step: str, key_set: FederationKeySet) -> None:
        """Write the key set after a step. Only the holder of the lock may call this."""
        self._replace(key_set)
        if key_set.rotation is not None and key_set.rotation.step_at is None:
            # Until the first write was done, others published or signed without the step.
            try:
                self._replace(key_set.start_wait(int(self._clock())))
            except OSError as exc:
                # The step stands. Its time comes with the next pass, as after a crash.
                logger.warning(
                    "Could not write the time of a federation key rotation yet",
                    extra={"extra_data": {"step": step, "error": type(exc).__name__}},
                )
        logger.info(
            "Changed the federation key set",
            extra={
                "extra_data": {
                    "step": step,
                    "active_key_id": key_set.active_kid,
                    "key_ids": key_set.kids,
                }
            },
        )

    def _replace(self, key_set: FederationKeySet) -> None:
        """Put a complete file, which only its owner can read, in the place of the key file.

        On a journaling file system, a power failure can undo the last replacement, but not
        leave half of it. The state before is as good: it has every key that is in use, and
        the step is taken again.
        """
        # Only the holder of the lock uses this name, so what is there was left by a crash.
        temporary = self._sibling("new")
        temporary.unlink(missing_ok=True)
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as file:
                file.write(key_set.to_json())
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self._path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    def _sibling(self, suffix: str) -> Path:
        return self._path.with_name(f".{self._path.name}.{suffix}")


def _missing() -> KeyRotationRefusedError:
    return KeyRotationRefusedError(
        "federation_key_missing", "There is no key file, and a rotation never creates the first."
    )


def _not_changeable(problem: str) -> KeyRotationRefusedError:
    return KeyRotationRefusedError(
        "federation_key_not_changeable",
        f"Cognis cannot change the key file ({problem}). Nothing was changed. {_MANUAL_STEPS}",
    )
