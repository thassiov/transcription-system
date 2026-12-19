"""The broker waits for the database at startup instead of exiting on the first failed connection."""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest

from broker import database
from broker.config import Settings, configure


class FakeClock:
    """A clock that only moves when the code sleeps, so the tests take no real time."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    c = FakeClock()
    monkeypatch.setattr(database, "_now", c.time)
    monkeypatch.setattr(database, "_sleep", c.sleep)
    monkeypatch.setattr(database, "_pool", None)
    configure(Settings(database_url="postgresql://echo:x@db.test:5432/echo"))
    return c


def wait_seconds(seconds: int) -> None:
    configure(Settings(database_url="postgresql://echo:x@db.test:5432/echo", database_connect_wait_seconds=seconds))


def fake_create_pool(monkeypatch: pytest.MonkeyPatch, errors: list[BaseException]) -> list[int]:
    """create_pool raises the given errors in order, then returns a pool object."""
    calls: list[int] = []
    sentinel = object()

    async def create_pool(*_args: Any, **_kwargs: Any) -> object:
        calls.append(1)
        if errors:
            raise errors.pop(0)
        return sentinel

    monkeypatch.setattr(asyncpg, "create_pool", create_pool)
    return calls


async def test_connects_at_once_when_the_database_is_up(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    calls = fake_create_pool(monkeypatch, [])
    await database.init_pool()
    assert len(calls) == 1
    assert clock.sleeps == []


async def test_waits_while_postgres_is_starting_up(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    calls = fake_create_pool(
        monkeypatch,
        [asyncpg.CannotConnectNowError("the database system is starting up"), ConnectionRefusedError("refused")],
    )
    pool = await database.init_pool()
    assert pool is not None
    assert len(calls) == 3
    assert clock.sleeps == [1.0, 2.0]  # backs off


async def test_backoff_stops_growing_at_ten_seconds(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    fake_create_pool(monkeypatch, [OSError("down")] * 8)
    await database.init_pool()
    assert clock.sleeps == [1.0, 2.0, 4.0, 8.0, 10.0, 10.0, 10.0, 10.0]


async def test_gives_up_after_the_wait_time_and_raises_the_last_error(
    monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    wait_seconds(30)
    calls = fake_create_pool(monkeypatch, [ConnectionRefusedError("refused")] * 100)
    with pytest.raises(ConnectionRefusedError):
        await database.init_pool()
    assert sum(clock.sleeps) == pytest.approx(30)  # waited the whole time, not more
    assert len(calls) < 100
    assert database._pool is None


async def test_a_wrong_password_fails_at_once(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    calls = fake_create_pool(monkeypatch, [asyncpg.InvalidPasswordError("password authentication failed")])
    with pytest.raises(asyncpg.InvalidPasswordError):
        await database.init_pool()
    assert len(calls) == 1
    assert clock.sleeps == []


async def test_a_wait_time_of_zero_means_one_try(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    wait_seconds(0)
    calls = fake_create_pool(monkeypatch, [ConnectionRefusedError("refused")] * 5)
    with pytest.raises(ConnectionRefusedError):
        await database.init_pool()
    assert len(calls) == 1
