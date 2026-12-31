"""Rotation of this instance's signing key: what other instances see of it, and its file.

The times come from the specification: other instances use a discovery document for an
hour (section 6.2), by clocks that may differ by a minute, and accept a request for 60
seconds and 30 seconds of skew after it was signed (section 6.3).
"""

from __future__ import annotations

import asyncio
import errno
import fcntl
import json
import os
import stat
import subprocess
import sys
import textwrap
import traceback
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from itertools import product
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from starlette.exceptions import HTTPException

import cognis.core.federation.service as service_module
import cognis.core.federation.transport as transport_module
from cognis.core.federation.discovery import (
    DISCOVERY_PATH,
    DiscoveryDocument,
    parse_discovery_document,
)
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.key_rotation import KeyRotationRefusedError, KeyRotator
from cognis.core.federation.key_source import InMemoryDiscoveryStore, RemoteKeySource
from cognis.core.federation.keys import FederationKeySet, InvalidKeySetError, load_key_set
from cognis.core.federation.local import LocalInstance
from cognis.core.federation.management import rotate_key
from cognis.core.federation.tokens import (
    FederationAuthError,
    InboundRequest,
    IssuerKey,
    KeyUnavailableError,
    RefusalReason,
    RequestSigner,
    RequestVerifier,
)
from cognis.core.federation.transport import FederationHttpClient, FederationUnreachableError
from tests.unit.federation_env import HERE, A, Cluster, Network, Replica, config, database

COPY_LIFETIME = 3600 + 60
REQUEST_LIFETIME = 60 + 30
START = 1_800_000_000
DAY = 24 * 3600


class World:
    """The key file of one instance, the controllers that share it, and the time."""

    def __init__(self, cluster: Cluster, path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._cluster = cluster
        self._monkeypatch = monkeypatch
        self.path = path
        self.now = float(START)

    def time(self) -> float:
        return self.now

    async def controller(self, *, ahead: int = 0) -> Controller:
        """Start one more controller process, whose clock can be ahead of the others."""
        rotator = partial(KeyRotator, clock=lambda: self.now + ahead)
        self._monkeypatch.setattr(service_module, "KeyRotator", rotator)
        return Controller(self, await self._cluster.replica())

    def rotator(self) -> KeyRotator:
        return KeyRotator(self.path, external=False, clock=self.time)

    def content(self) -> Any:
        return json.loads(self.path.read_bytes())

    def state(self) -> tuple[str, list[str]]:
        """Which key signs, and all keys, as the file has them."""
        content = self.content()
        return content["active_kid"], [key["kid"] for key in content["keys"]]


class Controller:
    """What one controller process shows to other instances."""

    def __init__(self, world: World, replica: Replica) -> None:
        self.replica = replica
        self.runtime = replica.runtime
        self._signer = RequestSigner(self.runtime.local, clock=world.time)

    async def publish(self) -> DiscoveryDocument:
        body, _ = await self.runtime.discovery()
        return parse_discovery_document(body, fetched_from=HERE)

    async def sign(self) -> str:
        await self._signer.refresh()
        return self._signer.sign(
            audience=A, subject="instance", method="GET", target=DISCOVERY_PATH, body=b""
        )

    async def pass_by(self) -> None:
        """One pass of the periodic loop."""
        await self.runtime.advance_key_rotation()

    async def status(self) -> Any:
        return (await self.replica.service.status()).key_rotation


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[World]:
    loaded = config(monkeypatch, tmp_path)
    async with database("sqlite", tmp_path) as db:
        cluster = Cluster(db, loaded, Network(), monkeypatch)
        yield World(cluster, loaded.federation_keys_path, monkeypatch)
        await cluster.close()


class Copy:
    """The keys of another instance that fetched the document once and cannot do it again."""

    def __init__(self, document: DiscoveryDocument) -> None:
        self._document = document

    async def resolve(self, origin: InstanceOrigin, kid: str, *, client_ip: str) -> IssuerKey:
        async def confirm() -> None:
            pass

        key = self._document.verification_key(kid)
        if key is None:
            raise KeyUnavailableError(RefusalReason.UNKNOWN_KEY)
        return IssuerKey(key, confirm)


async def accepted(keys: Any, token: str, time: Callable[[], float]) -> bool:
    """Whether another instance with these keys accepts a request at this time."""

    async def always(origin: InstanceOrigin) -> bool:
        return True

    async def body() -> AsyncIterator[bytes]:
        yield b""

    request = InboundRequest(
        method="GET",
        raw_path=DISCOVERY_PATH.encode(),
        query_string=b"",
        headers=[(b"authorization", f"Bearer {token}".encode())],
        client_ip="192.0.2.1",
        body=body(),
    )
    verifier = RequestVerifier(origin=A, is_active_toward=always, keys=keys, clock=time)
    try:
        await verifier.verify(request, max_body_bytes=0, allow_instance_subject=True)
    except FederationAuthError:
        return False
    return True


# --- What other instances see ---


@pytest.mark.parametrize("ahead", [0, 240])
async def test_every_request_is_accepted_during_a_whole_rotation(world: World, ahead: int) -> None:
    controllers = [await world.controller(), await world.controller(ahead=ahead)]
    # The newest copy of every different document, and the newest request of every key.
    copies: dict[tuple[str, ...], tuple[float, DiscoveryDocument]] = {}
    requests: dict[str, tuple[float, str]] = {}
    states = [world.state()]
    changed_at = []

    async def fetch(controller: Controller) -> None:
        document = await controller.publish()
        copies[tuple(key.kid for key in document.keys)] = (world.now, document)

    for tick in range(0, 5400, 15):
        world.now = START + tick
        # Copies from just before a step, and requests from just before it.
        for controller in controllers:
            await fetch(controller)
            requests[world.state()[0]] = (world.now, await controller.sign())
        if tick == 60:
            assert await asyncio.to_thread(controllers[0].runtime.key_rotator.start)
        await controllers[tick // 15 % 2].pass_by()
        if world.state() != states[-1]:
            states.append(world.state())
            changed_at.append(world.now)

        for controller in controllers:
            await fetch(controller)
            token = await controller.sign()
            requests[world.state()[0]] = (world.now, token)
            for fetched_at, document in copies.values():
                if world.now - fetched_at < COPY_LIFETIME:
                    assert await accepted(Copy(document), token, world.time), world.now - START
        current = Copy(await controllers[tick // 15 % 2].publish())
        for signed_at, token in requests.values():
            if world.now - signed_at < REQUEST_LIFETIME:
                assert await accepted(current, token, world.time), world.now - START

    old = states[0][0]
    new = states[-1][0]
    assert old != new
    assert states == [(old, [old]), (old, [old, new]), (new, [old, new]), (new, [new])]
    published_at, switched_at, retired_at = changed_at
    assert switched_at - published_at >= COPY_LIFETIME
    assert retired_at - switched_at >= REQUEST_LIFETIME


@pytest.mark.parametrize("step", ["publish", "switch", "retire"])
async def test_a_copy_from_just_before_a_step_works_until_it_expires(
    world: World, step: str
) -> None:
    controller = await world.controller()
    unreachable = False

    async def fetch(origin: InstanceOrigin) -> DiscoveryDocument:
        if unreachable:
            raise FederationUnreachableError
        return await controller.publish()

    keys = RemoteKeySource(
        fetch=fetch, store=InMemoryDiscoveryStore(), clock=world.time, monotonic=world.time
    )

    async def until(active: str, kids: list[str]) -> None:
        while world.state() != (active, kids):
            world.now += 60
            await controller.pass_by()

    old = world.state()[0]
    rotator = controller.runtime.key_rotator
    if step == "publish":
        assert await accepted(keys, await controller.sign(), world.time)
        rotator.start()
    else:
        rotator.start()
        new = world.state()[1][-1]
        if step == "retire":
            await until(new, [old, new])
        moment = (await controller.status()).next_step_at.timestamp()
        world.now = moment - 1
        await controller.pass_by()
        assert await accepted(keys, await controller.sign(), world.time)
        world.now = moment
        before = world.state()
        await controller.pass_by()
        assert world.state() != before

    unreachable = True
    fetched_at = world.now if step == "publish" else world.now - 1
    while world.now < fetched_at + 3600 - 60:
        assert await accepted(keys, await controller.sign(), world.time), world.now - START
        world.now += 60
        await controller.pass_by()
    await keys.aclose()


async def test_the_status_shows_each_step_and_its_time(world: World) -> None:
    controller = await world.controller()
    old = world.state()[0]
    status = await controller.status()
    assert (status.stage, status.automatic, status.next_step) == ("idle", True, None)

    controller.runtime.key_rotator.start()
    new = world.state()[1][-1]
    published = await controller.status()
    assert (published.stage, published.automatic) == ("published", True)
    assert new in published.next_step
    # The lifetime of a copy or a request, and 5 minutes for this side (section 6.2).
    assert published.next_step_at == datetime.fromtimestamp(START + COPY_LIFETIME + 300, UTC)

    world.now = published.next_step_at.timestamp() - 1
    await controller.pass_by()
    assert await controller.status() == published
    world.now += 1
    await controller.pass_by()
    switched = await controller.status()
    assert switched.stage == "switched"
    assert old in switched.next_step
    assert switched.next_step_at.timestamp() == world.now + REQUEST_LIFETIME + 300

    world.now = switched.next_step_at.timestamp() - 1
    await controller.pass_by()
    assert await controller.status() == switched
    world.now += 1
    await controller.pass_by()
    assert await controller.status() == status
    assert (await controller.replica.service.status()).key_ids == [new]
    # As before the first rotation, so an older release can read the file again.
    assert set(world.content()) == {"active_kid", "keys"}


async def test_a_rotation_goes_on_after_days_without_a_controller(world: World) -> None:
    world.rotator().start()
    old, new = world.state()[1]

    world.now += 5 * DAY
    controller = await world.controller()
    # Copies from before the outage have expired. This one was fetched just now.
    copy = Copy(await controller.publish())
    await controller.pass_by()
    await controller.pass_by()
    # One step at a time: a request that the old key signed just now is still under way.
    assert world.state() == (new, [old, new])
    assert await accepted(copy, await controller.sign(), world.time)

    world.now += 5 * DAY
    await (await world.controller()).pass_by()
    assert world.state() == (new, [new])


async def test_a_second_start_changes_nothing(world: World) -> None:
    rotator = world.rotator()
    assert rotator.start(preview=True)
    assert len(world.state()[1]) == 1
    assert rotator.start()
    for _ in ("published", "switched"):
        content = world.path.read_bytes()
        assert not rotator.start()
        assert not rotator.start(preview=True)
        assert world.path.read_bytes() == content
        world.now += DAY
        rotator.advance()
        assert world.path.read_bytes() != content
    assert rotator.start()


async def test_a_clock_that_was_set_back_restarts_the_wait(world: World) -> None:
    correct = world.now
    world.now += 400 * DAY
    rotator = world.rotator()
    rotator.start()
    published = world.state()

    world.now = correct
    rotator.advance()
    world.now += COPY_LIFETIME - 1
    rotator.advance()
    assert world.state() == published
    world.now += 3600
    rotator.advance()
    assert world.state()[0] == published[1][-1]


async def test_private_keys_appear_in_no_answer_log_or_error(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    controller = await world.controller()
    service = controller.replica.service
    private: set[str] = set()
    shown: list[str] = []

    async def look() -> None:
        private.update(key["d"] for key in world.content()["keys"])
        shown.append((await service.status()).model_dump_json())
        shown.append(repr(controller.runtime.local))
        shown.append((await controller.runtime.discovery())[0].decode())

    await look()
    for _ in range(3):
        for preview in (True, False):
            shown.append((await rotate_key(service, preview=preview)).model_dump_json())
        await look()
        world.now += DAY
        await controller.pass_by()
        await look()
    assert len(private) == 3

    # The errors of a file that holds the keys and something wrong.
    content = world.content()
    content["keys"][0][content["keys"][0]["d"]] = 1
    world.path.write_text(json.dumps(content))
    with pytest.raises(HTTPException) as refused:
        await rotate_key(service, preview=False)
    shown.append(str(refused.value.detail))
    with pytest.raises(InvalidKeySetError) as failed:
        await controller.pass_by()
    shown.extend(traceback.format_exception(failed.value))
    await controller.publish()

    logged = [str(vars(record)) for record in caplog.records]
    assert [text for text in logged if "sign_with_new_key" in text]
    assert [text for text in logged if "cannot be read again" in text]
    for secret in private:
        assert not [text for text in (*shown, *logged) if secret in text]


# --- Several controllers ---


async def test_controllers_see_each_others_steps_without_a_restart(world: World) -> None:
    first, second = await world.controller(), await world.controller()
    await second.publish()
    first.runtime.key_rotator.start()
    _, etag = await first.runtime.discovery()
    for step in range(3):
        kids = world.state()[1]
        assert [key.kid for key in (await second.publish()).keys] == kids
        assert await accepted(Copy(await second.publish()), await first.sign(), world.time)
        assert (await second.status()) == (await first.status())
        world.now += 2 * 3600
        await (first if step else second).pass_by()
    assert (await second.runtime.discovery())[1] == (await first.runtime.discovery())[1] != etag


async def test_a_controller_that_only_sends_uses_the_key_that_signs_now(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    def receive(request: httpx.Request) -> httpx.Response:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        sent.append(jwt.get_unverified_header(token)["kid"])
        return httpx.Response(404, stream=httpx.ByteStream(b""))

    monkeypatch.setattr(
        transport_module,
        "PinnedDestinationTransport",
        lambda *_, **__: httpx.MockTransport(receive),
    )
    key_set = load_key_set(world.path)
    assert key_set is not None
    # Nothing but its requests makes this controller read the key file.
    client = FederationHttpClient(
        private_destinations={}, signer=RequestSigner(LocalInstance(HERE, key_set, world.path))
    )
    other = world.rotator()
    signs = []
    for _ in range(3):
        await client.request(A, "GET", "/x", subject="instance", max_response_bytes=10)
        signs.append(world.state()[0])
        other.start()
        world.now += DAY
        other.advance()
    assert sent == signs
    assert len(set(sent)) == 2
    await client.aclose()


async def test_a_controller_that_was_overtaken_changes_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow, fast = world.rotator(), world.rotator()
    slow.start()
    world.now += DAY
    lock = KeyRotator._locked

    @contextmanager
    def late(self: KeyRotator) -> Iterator[None]:
        # It has seen that a step is due, and stands still until everything is over.
        if self is slow:
            for _ in range(2):
                fast.advance()
                world.now += DAY
            assert fast.start()
        with lock(self):
            yield

    monkeypatch.setattr(KeyRotator, "_locked", late)
    slow.advance()
    old, new = world.state()[1]
    assert world.state()[0] == old
    assert world.content()["rotation"] == {"old_kid": old, "new_kid": new, "step_at": world.now}


async def test_only_one_controller_changes_the_file_at_a_time(world: World) -> None:
    rotator = world.rotator()
    rotator.start()
    rotator.advance()
    world.now += DAY
    content = world.path.read_bytes()
    [lock] = [entry for entry in world.path.parent.iterdir() if entry.suffix == ".lock"]
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        rotator.advance()
        with pytest.raises(KeyRotationRefusedError, match="Another controller"):
            rotator.start()
        assert world.path.read_bytes() == content
    rotator.advance()
    assert world.path.read_bytes() != content


def process(script: str, *arguments: Any) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", script, *map(str, arguments)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )


RACE = """
import json, sys
from pathlib import Path
from cognis.core.federation.key_rotation import KeyRotationRefusedError, KeyRotator

path, now, action = Path(sys.argv[1]), float(sys.argv[2]), sys.argv[3]
rotator = KeyRotator(path, external=False, clock=lambda: now)
print("ready", flush=True)
sys.stdin.readline()
started = 0
for _ in range(100):
    try:
        started += getattr(rotator, action)() is True
    except KeyRotationRefusedError as exc:
        assert exc.code == "federation_key_busy", exc
    json.loads(path.read_bytes())
print(started)
"""


def race(path: Path, now: float, action: str) -> list[int]:
    """Let four processes do the same at the same moment, and return what each reports."""
    processes = [process(RACE, path, now, action) for _ in range(4)]
    for each in processes:
        assert each.stdout is not None and each.stdout.readline() == "ready\n"
    for each in processes:
        assert each.stdin is not None
        each.stdin.write("go\n")
        each.stdin.flush()
    results = [each.communicate(timeout=60)[0] for each in processes]
    assert [each.returncode for each in processes] == [0] * 4
    return [int(result) for result in results]


async def test_processes_that_act_together_take_each_step_once(world: World) -> None:
    [old] = world.state()[1]
    assert sorted(race(world.path, world.now, "start")) == [0, 0, 0, 1]
    active, [first, new] = world.state()
    assert (active, first) == (old, old)

    world.now += DAY
    race(world.path, world.now, "advance")
    assert world.state() == (new, [old, new])
    world.now += DAY
    race(world.path, world.now, "advance")
    assert world.state() == (new, [new])
    assert stat.S_IMODE(world.path.stat().st_mode) == 0o600


@pytest.mark.parametrize("step", ["publish", "switch"])
async def test_the_wait_starts_when_a_slow_write_is_done(
    world: World, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    controller = await world.controller()
    rotator, wait = controller.runtime.key_rotator, COPY_LIFETIME
    if step == "switch":
        rotator.start()
        world.now += DAY
        wait = REQUEST_LIFETIME
    before = world.state()
    write = os.fsync

    def slow(descriptor: int) -> None:
        # Until the end of the write, others go on with the state before the step.
        assert world.state() == before
        monkeypatch.setattr(os, "fsync", write)
        world.now += 7 * 60

    monkeypatch.setattr(os, "fsync", slow)
    rotator.start() if step == "publish" else rotator.advance()
    after = world.state()
    assert after != before
    world.now += wait
    await controller.pass_by()
    assert world.state() == after
    world.now += 300
    await controller.pass_by()
    assert world.state() != after


async def test_a_step_without_its_time_gets_it_with_the_next_pass(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = await world.controller()
    write, writes = os.fsync, 0

    def full_disk(descriptor: int) -> None:
        nonlocal writes
        writes += 1
        if writes == 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        write(descriptor)

    monkeypatch.setattr(os, "fsync", full_disk)
    answer = await rotate_key(controller.replica.service, preview=False)
    assert (answer.started, len(answer.key_ids)) == (True, 2)
    assert answer.key_rotation is not None
    assert (answer.key_rotation.automatic, answer.key_rotation.next_step_at) == (True, None)
    world.now += DAY
    await controller.pass_by()
    status = await controller.status()
    assert status.stage == "published"
    assert status.next_step_at.timestamp() == world.now + COPY_LIFETIME + 300


# --- Crashes ---


CRASH = """
import os, signal, sys
from pathlib import Path
from cognis.core.federation.key_rotation import KeyRotator

path, now, action, moment = Path(sys.argv[1]), float(sys.argv[2]), sys.argv[3], sys.argv[4]
replace = os.replace

def die(*_):
    os.kill(os.getpid(), signal.SIGKILL)

def half_written(descriptor):
    os.ftruncate(descriptor, 100)
    die()

def replaced(*names):
    replace(*names)
    die()

def then_half_written(*names):
    replace(*names)
    os.fsync = half_written

if moment == "half written":
    os.fsync = half_written
elif moment == "written":
    os.replace = die
elif moment == "replaced":
    os.replace = replaced
else:
    os.replace = then_half_written
getattr(KeyRotator(path, external=False, clock=lambda: now), action)()
"""


@pytest.mark.parametrize(
    ("step", "moment"),
    [
        *product(("publish", "switch", "retire"), ("half written", "written", "replaced")),
        # The time of a step follows in a second write.
        *product(("publish", "switch"), ("time half written",)),
    ],
)
async def test_a_crash_leaves_a_usable_key_set_and_the_rotation_goes_on(
    world: World, step: str, moment: str
) -> None:
    rotator = world.rotator()
    world.path.chmod(0o600)
    if step != "publish":
        rotator.start()
        world.now += DAY
    if step == "retire":
        rotator.advance()
        world.now += DAY
    before, content = world.state(), world.path.read_bytes()

    action = "start" if step == "publish" else "advance"
    crashed = process(CRASH, world.path, world.now, action, moment)
    crashed.communicate(timeout=60)
    assert crashed.returncode == -9

    key_set = load_key_set(world.path)
    assert key_set is not None
    if moment in ("half written", "written"):
        assert world.path.read_bytes() == content
        getattr(rotator, action)()
    elif step != "retire":
        # The write took long. Until its end, others published or signed as before.
        after_crash = world.state()
        assert after_crash != before
        world.now += 2 * 3600
        for _ in range(2):
            rotator.advance()
            assert world.state() == after_crash
            world.now += REQUEST_LIFETIME if step == "switch" else COPY_LIFETIME
    old, new = before[1] if len(before[1]) == 2 else (before[0], world.state()[1][-1])
    after = {
        "publish": (old, [old, new]),
        "switch": (new, [old, new]),
        "retire": (new, [new]),
    }
    assert world.state() == after[step]
    assert stat.S_IMODE(world.path.stat().st_mode) == 0o600

    # The rest of the rotation, by a controller that starts now.
    controller = await world.controller()
    for _ in range(3):
        world.now += DAY
        await controller.pass_by()
    assert world.state() == (new, [new])
    names = {entry.name for entry in world.path.parent.iterdir()}
    assert not [name for name in names if name.endswith(".new")]


# --- Key files that Cognis does not change ---


def put(path: Path, active: int, count: int, **extra: Any) -> list[str]:
    """Write a key set with this many keys as a person would, and return their IDs."""
    keys = [json.loads(FederationKeySet.generate().to_json())["keys"][0] for _ in range(count)]
    kids = [key["kid"] for key in keys]
    path.write_text(json.dumps({"active_kid": kids[active], "keys": keys, **extra}, indent=2))
    return kids


async def test_a_key_from_the_deployment_is_never_changed(world: World) -> None:
    rotator = KeyRotator(world.path, external=True, clock=world.time)
    # Even with the record of a rotation whose next step is due.
    world.rotator().start()
    world.now += DAY
    names = {entry.name for entry in world.path.parent.iterdir()}
    content, before = world.path.read_bytes(), world.path.stat()
    rotator.advance()
    for preview in (True, False):
        with pytest.raises(KeyRotationRefusedError) as refused:
            rotator.start(preview=preview)
        assert refused.value.code == "federation_key_external"
        for step in ("add it at the end", "`active_kid` to the new key", "remove the old key"):
            assert step in str(refused.value)
    assert world.path.read_bytes() == content
    assert world.path.stat() == before
    assert {entry.name for entry in world.path.parent.iterdir()} == names


async def test_the_status_of_a_rotation_by_hand_says_what_comes_next(world: World) -> None:
    controller = await world.controller()
    controller.runtime.key_rotator.external = True

    async def status() -> tuple[str, bool, str | None, Any]:
        found = await controller.status()
        return found.stage, found.automatic, found.next_step, found.next_step_at

    assert await status() == ("idle", False, None, None)
    old, new = put(world.path, active=0, count=2)
    assert await status() == (
        "published",
        False,
        f"Set active_kid to {new}, when every controller has published that key for 66 minutes.",
        None,
    )
    old, new = put(world.path, active=1, count=2)
    assert await status() == (
        "switched",
        False,
        f"Remove {old}, when every controller has signed with {new} for 7 minutes.",
        None,
    )
    # A record that was copied with the file says nothing about this deployment.
    record = {"old_kid": old, "new_kid": new, "step_at": START}
    put(world.path, active=1, count=2, rotation=record)
    assert (await status())[:2] == ("switched", False)


async def test_a_rotation_by_hand_has_to_end_first(world: World) -> None:
    put(world.path, active=0, count=2)
    content = world.path.read_bytes()
    controller = await world.controller()
    assert not controller.runtime.key_rotator.start()
    world.now += DAY
    await controller.pass_by()
    assert world.path.read_bytes() == content
    assert (await controller.status()).automatic is False


async def test_keys_changed_by_hand_end_the_rotation_and_stay_usable(world: World) -> None:
    rotator = world.rotator()
    rotator.start()
    content = world.content()
    content["keys"] = [key for key in content["keys"] if key["kid"] == content["active_kid"]]
    world.path.write_text(json.dumps(content))
    controller = await world.controller()
    assert (await controller.status()).stage == "idle"
    world.now += DAY
    await controller.pass_by()
    assert world.content() == content
    assert rotator.start()


@pytest.mark.parametrize("problem", ["missing", "broken", "link", "read-only"])
async def test_a_file_that_cannot_be_rotated_is_left_alone(
    world: World, tmp_path: Path, problem: str
) -> None:
    if problem == "read-only" and os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    controller = await world.controller()
    rotator, directory = controller.runtime.key_rotator, world.path.parent
    if problem == "missing":
        world.path.unlink()
    elif problem == "broken":
        world.path.write_text("{")
    elif problem == "link":
        world.path.rename(tmp_path / "secret.json")
        world.path.symlink_to(tmp_path / "secret.json")
    else:
        directory.chmod(0o500)
    names = {entry.name: entry.lstat().st_mtime_ns for entry in directory.iterdir()}
    code = {"missing": "federation_key_missing", "broken": "federation_key_invalid"}
    try:
        for preview in (True, False):
            with pytest.raises(KeyRotationRefusedError) as refused:
                rotator.start(preview=preview)
            assert refused.value.code == code.get(problem, "federation_key_not_changeable")
        after = {entry.name: entry.lstat().st_mtime_ns for entry in directory.iterdir()}
        assert after == names
        if problem in ("link", "read-only"):
            assert "remove the old key" in str(refused.value)
            assert (await controller.status()).automatic is False
    finally:
        directory.chmod(0o700)
    # A running controller goes on with the keys that it has.
    assert (await controller.publish()).keys


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
async def test_a_rotation_that_cannot_go_on_is_visible(world: World) -> None:
    controller = await world.controller()
    controller.runtime.key_rotator.start()
    content = world.path.read_bytes()
    world.now += DAY
    world.path.parent.chmod(0o500)
    try:
        with pytest.raises(KeyRotationRefusedError, match="read-only"):
            await controller.pass_by()
        status = await controller.status()
        assert (status.stage, status.automatic) == ("published", False)
        assert "Set active_kid" in status.next_step
    finally:
        world.path.parent.chmod(0o700)
    assert world.path.read_bytes() == content
    await controller.pass_by()
    assert (await controller.status()).stage == "switched"


async def test_the_status_of_a_rotation_with_a_broken_file_says_so(world: World) -> None:
    controller = await world.controller()
    controller.runtime.key_rotator.start()
    content = world.path.read_bytes()
    running = await controller.status()
    world.path.write_text("{")
    status = await controller.status()
    assert (status.stage, status.automatic, status.next_step_at) == ("published", False, None)
    assert "Restore or replace the key file" in status.next_step
    world.path.write_bytes(content)
    assert await controller.status() == running


def guide_commands(heading: str) -> str:
    """The first shell command below a heading of the operator guide."""
    guide = Path("docs/guide/deployment.md").read_text()
    _, _, section = guide.partition(f"\n#### {heading}\n")
    return textwrap.dedent(section.partition("```bash\n")[2].partition("```")[0])


def run_in(directory: Path, commands: str, **extra: str) -> subprocess.Popen[str]:
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"
    data = str(directory.parent)
    environment = {**os.environ, "PATH": path, "COGNIS_DATA_DIR": data, **extra}
    return subprocess.Popen(
        ["bash", "-euc", commands],
        cwd=directory,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


# Tells when a process begins to wait for a lock.
WATCH_LOCK = """
import fcntl, pathlib
lock = fcntl.flock
def watched(*arguments):
    pathlib.Path({marker!r}).touch()
    lock(*arguments)
fcntl.flock = watched
"""


async def test_the_guide_replaces_a_leaked_key_also_during_a_rotation(
    world: World, tmp_path: Path
) -> None:
    controller = await world.controller()
    rotator = controller.runtime.key_rotator
    rotator.start()
    leaked = world.state()[1]
    commands = guide_commands("Replacing a leaked key")
    waits = tmp_path / "waits"
    (tmp_path / "sitecustomize.py").write_text(WATCH_LOCK.format(marker=str(waits)))
    [lock] = [entry for entry in world.path.parent.iterdir() if entry.suffix == ".lock"]
    with lock.open("r+") as held:
        # A step that has begun must end first. Otherwise it could bring the old key back.
        fcntl.flock(held, fcntl.LOCK_EX)
        operator = run_in(world.path.parent, commands, PYTHONPATH=str(tmp_path))
        while operator.poll() is None and not waits.exists():
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        assert (waits.exists(), operator.poll()) == (True, None)
        assert world.state()[1] == leaked
    output, _ = operator.communicate(timeout=60)
    assert operator.returncode == 0, output

    [new] = world.state()[1]
    assert new not in leaked
    assert stat.S_IMODE(world.path.stat().st_mode) == 0o600
    assert [key.kid for key in (await controller.publish()).keys] == [new]
    assert (await controller.status()).stage == "idle"
    assert rotator.start()

    # A file that others can read must not take the new key.
    scratch = world.path.with_name(".federation.json.replacement")
    scratch.write_text("mine")
    state = world.state()
    operator = run_in(world.path.parent, commands)
    operator.communicate(timeout=60)
    assert operator.returncode != 0
    assert (scratch.read_text(), world.state()) == ("mine", state)

    # The key file can be somewhere else.
    elsewhere = tmp_path / "elsewhere.json"
    [other] = put(elsewhere, active=0, count=1)
    operator = run_in(tmp_path, commands, COGNIS_FEDERATION_KEYS_PATH=str(elsewhere))
    output, _ = operator.communicate(timeout=60)
    key_set = load_key_set(elsewhere)
    assert key_set is not None
    assert output.split() == [str(elsewhere), key_set.active_kid]
    assert (len(key_set.kids), key_set.active_kid == other) == (1, False)
    assert world.state() == state


async def test_the_guide_adds_a_key_to_a_key_set_from_the_deployment(world: World) -> None:
    [old] = world.state()[1]
    operator = run_in(world.path.parent, guide_commands("Rotating a key from deployment secrets"))
    output, _ = operator.communicate(timeout=60)
    assert operator.returncode == 0, output
    key_set = load_key_set(world.path.with_name("federation-new.json"))
    assert key_set is not None
    assert (key_set.active_kid, len(key_set.kids), key_set.kids[0]) == (old, 2, old)
    assert world.state() == (old, [old])


async def test_a_running_controller_takes_over_a_replaced_file(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    controller = await world.controller()
    old = world.state()[0]
    content = world.path.read_text()
    world.path.write_text(content[:-20])
    for _ in range(3):
        assert [key.kid for key in (await controller.publish()).keys] == [old]
    [record] = [record for record in caplog.records if record.levelname == "ERROR"]
    assert json.loads(content)["keys"][0]["d"] not in repr(vars(record))

    [new] = put(world.path, active=0, count=1)
    assert [key.kid for key in (await controller.publish()).keys] == [new]
    assert await accepted(Copy(await controller.publish()), await controller.sign(), world.time)
