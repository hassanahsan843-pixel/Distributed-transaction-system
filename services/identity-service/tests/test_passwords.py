"""Password checks under pressure. In a load of an hour, a queue without end filled the memory of Identity."""

import asyncio
import threading

import pytest
from dtps_kit.errors import ApiError
from identity_service.crypto import Passwords


async def test_a_long_queue_is_refused_and_a_cut_off_check_keeps_its_place() -> None:
    passwords = Passwords(parallel=2, waiting=3)
    release, together, most, lock = threading.Event(), 0, 0, threading.Lock()

    def slow(*_: str) -> str:
        nonlocal together, most
        with lock:
            together += 1
            most = max(most, together)
        release.wait(10)
        with lock:
            together -= 1
        return "hash"

    passwords._hasher = type("Slow", (), {"hash": staticmethod(slow)})()
    first = [asyncio.create_task(passwords.hash("x")) for _ in range(5)]
    await asyncio.sleep(0.1)
    with pytest.raises(ApiError) as refused:
        await passwords.hash("x")
    assert (refused.value.status, refused.value.retry_after) == (503, 2)

    for task in first:  # the people leave, but two calculations go on
        task.cancel()
    await asyncio.gather(*first, return_exceptions=True)
    later = [asyncio.create_task(passwords.hash("x")) for _ in range(5)]
    await asyncio.sleep(0.1)
    release.set()
    assert await asyncio.gather(*later) == ["hash"] * 5
    assert most == 2
