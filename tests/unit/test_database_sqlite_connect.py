from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text

from cognis.store.database import create_engine


@pytest.mark.asyncio
async def test_a_locked_database_does_not_stall_connections_to_another(tmp_path: Path) -> None:
    locker = sqlite3.connect(tmp_path / "locked.db", isolation_level=None)
    locker.execute("CREATE TABLE item (id INTEGER)")
    locker.execute("BEGIN EXCLUSIVE")
    locked = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'locked.db'}")
    healthy = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'healthy.db'}")

    async def count_items() -> int | None:
        async with locked.connect() as connection:
            return await connection.scalar(text("SELECT count(*) FROM item"))

    waiting = asyncio.create_task(count_items())
    try:
        await asyncio.sleep(0.3)
        async with healthy.connect() as connection:
            assert await connection.scalar(text("SELECT 1")) == 1
            assert await connection.scalar(text("PRAGMA busy_timeout")) == 5000
        # The locked database still waits for its own lock, and then connects.
        assert not waiting.done()
        locker.execute("COMMIT")
        assert await waiting == 0
    finally:
        locker.close()
        await asyncio.gather(waiting, return_exceptions=True)
        await locked.dispose()
        await healthy.dispose()


@pytest.mark.asyncio
async def test_closing_a_connection_in_a_write_releases_the_database(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'write.db'}")
    try:
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE item (id INTEGER)"))
        abandoned = await engine.raw_connection()
        driver = abandoned.driver_connection
        assert driver is not None
        # A cancelled task can leave a cursor behind that still refers to its statement.
        cursor = await driver.execute("INSERT INTO item VALUES (1) RETURNING id")
        await driver.close()

        async with asyncio.timeout(3), engine.begin() as connection:
            await connection.execute(text("INSERT INTO item VALUES (2)"))
            stored = await connection.scalars(text("SELECT id FROM item"))
            assert stored.all() == [2]
        del cursor
        abandoned.invalidate()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_closes_of_a_connection_both_settle(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'close.db'}")
    try:
        connection = await engine.raw_connection()
        driver = connection.driver_connection
        assert driver is not None
        await asyncio.gather(driver.close(), driver.close())
        connection.invalidate()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_nested_sessions_beyond_the_kept_connections_do_not_wait(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'nested.db'}")
    connections = []
    try:
        async with asyncio.timeout(10):
            for _ in range(20):
                connections.append(await engine.connect())
                assert await connections[-1].scalar(text("SELECT 1")) == 1
    finally:
        for connection in connections:
            await connection.close()
        await engine.dispose()
