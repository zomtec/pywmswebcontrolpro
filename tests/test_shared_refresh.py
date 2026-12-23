"""Tests of cancelled and failing status requests that callers share."""

import asyncio
import gc
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from pywmswebcontrolpro.destination import Destination
from pywmswebcontrolpro.refresh import RefreshOutcome, RefreshResult
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import (
    ACTION_ID,
    DEST_ID,
    STATUS_BUSY,
    FakeGateway,
    status_ok,
    stored_state,
)

OTHER_DEST_ID = 8
VALUES = {ACTION_ID: {"percentage": 40}}


@pytest.fixture(params=["lazy", "eager"])
async def task_factory(request: pytest.FixtureRequest) -> AsyncIterator[None]:
    """Run with both kinds of tasks, Home Assistant starts them eagerly."""
    loop = asyncio.get_running_loop()
    if request.param == "eager":
        loop.set_task_factory(asyncio.eager_task_factory)
    yield
    loop.set_task_factory(None)


@pytest.fixture(autouse=True)
async def loop_errors() -> AsyncIterator[list[dict[str, Any]]]:
    """Fail on errors that only the event loop sees, like unretrieved ones."""
    errors: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _, context: errors.append(context))
    yield errors
    gc.collect()
    assert errors == []
    loop.set_exception_handler(None)


@pytest.fixture
async def dests(
    make_control: Callable[..., WebControlPro],
    gateway: FakeGateway,
    tmp_path: Path,
) -> tuple[Destination, Destination]:
    """Return two destinations of one client."""
    config = gateway.config
    other = config["destinations"][0] | {"id": OTHER_DEST_ID, "names": ["Other"]}
    gateway.config = config | {"destinations": [*config["destinations"], other]}
    control = make_control(persist=str(tmp_path))
    await control.refresh()
    return control.dests[DEST_ID], control.dests[OTHER_DEST_ID]


async def queued() -> None:
    """Let the started tasks run until they block."""
    for _ in range(10):
        await asyncio.sleep(0)


def release(gateway: FakeGateway) -> None:
    """Answer the status request at the hub, the next one waits again."""
    assert gateway.status_gate is not None
    gateway.status_gate.set()
    gateway.status_gate.clear()


async def waiting_callers(
    gateway: FakeGateway,
    dests: tuple[Destination, Destination],
    count: int,
) -> tuple[asyncio.Task[RefreshOutcome], list[asyncio.Task[RefreshOutcome]]]:
    """Start callers that share a request behind one of another destination."""
    dest, other = dests
    gateway.status_gate = asyncio.Event()
    blocker = asyncio.create_task(other.refresh())
    await gateway.received.wait()
    gateway.received.clear()
    callers = [asyncio.create_task(dest.refresh()) for _ in range(count)]
    await queued()
    return blocker, callers


async def cancel(*tasks: asyncio.Task[Any]) -> None:
    """Cancel the tasks and check that each one ends cancelled."""
    for task in tasks:
        task.cancel()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert [type(result) for result in results] == [asyncio.CancelledError] * len(tasks)


@pytest.mark.usefixtures("task_factory")
@pytest.mark.parametrize("cancelled", [0, 1], ids=["first", "joined"])
async def test_cancel_of_one_caller_while_waiting(
    dests: tuple[Destination, Destination],
    gateway: FakeGateway,
    cancelled: int,
) -> None:
    """The other callers still get the answer of the shared request."""
    gateway.status_answers = [{}, status_ok()]
    blocker, callers = await waiting_callers(gateway, dests, 3)

    await cancel(callers.pop(cancelled))
    release(gateway)
    await gateway.received.wait()
    release(gateway)
    first, second = await asyncio.gather(*callers)
    await blocker

    assert first is second
    assert first.values == VALUES
    assert gateway.status_requests == 2


@pytest.mark.usefixtures("task_factory")
@pytest.mark.parametrize("cancelled", [0, 1], ids=["first", "joined"])
async def test_cancel_of_one_caller_while_at_the_hub(
    dests: tuple[Destination, Destination],
    gateway: FakeGateway,
    cancelled: int,
) -> None:
    """The cancelled caller ends at once, the other one gets the answer."""
    gateway.status_answers = [{}, status_ok()]
    blocker, callers = await waiting_callers(gateway, dests, 2)
    release(gateway)
    await gateway.received.wait()

    await cancel(callers.pop(cancelled))
    assert not callers[0].done()
    release(gateway)
    outcome = await callers[0]
    await blocker

    assert outcome.values == VALUES


@pytest.mark.usefixtures("task_factory")
async def test_cancel_of_all_callers_while_waiting(
    dests: tuple[Destination, Destination], gateway: FakeGateway
) -> None:
    """The request is not sent and a later refresh sends its own."""
    gateway.status_answers = [{}, status_ok()]
    blocker, callers = await waiting_callers(gateway, dests, 2)

    request = dests[0]._waiting
    assert request is not None

    await cancel(*callers)

    assert request.task.done()
    release(gateway)
    await blocker
    assert gateway.status_requests == 1
    gateway.status_gate = None
    assert (await dests[0].refresh()).values == VALUES


@pytest.mark.usefixtures("task_factory")
@pytest.mark.parametrize("count", [1, 2])
async def test_cancel_of_all_callers_while_at_the_hub(
    dests: tuple[Destination, Destination],
    gateway: FakeGateway,
    tmp_path: Path,
    count: int,
) -> None:
    """The answer is taken over and stored before the callers end."""
    dest = dests[0]
    gateway.status_answers = [{}, status_ok()]
    blocker, callers = await waiting_callers(gateway, dests, count)
    release(gateway)
    await gateway.received.wait()
    asyncio.get_running_loop().call_soon(release, gateway)

    await cancel(*callers)

    assert asyncio.all_tasks() == {asyncio.current_task()}
    assert dest.stats.last_result is RefreshResult.OK
    assert dest.covers[ACTION_ID].drive.values == {"percentage": 40}
    assert stored_state(tmp_path)[str(ACTION_ID)]
    await blocker


@pytest.mark.usefixtures("task_factory")
async def test_cancel_with_raise_on_error_while_at_the_hub(
    dests: tuple[Destination, Destination], gateway: FakeGateway
) -> None:
    """A request of its own is taken over like a shared one."""
    dest = dests[0]
    gate = gateway.status_gate = asyncio.Event()
    gateway.status_answers = [status_ok()]
    task = asyncio.create_task(dest.refresh(raise_on_error=True))
    await gateway.received.wait()
    asyncio.get_running_loop().call_soon(gate.set)

    await cancel(task)

    assert dest.stats.last_result is RefreshResult.OK


@pytest.mark.usefixtures("task_factory")
async def test_cancel_before_a_retry(
    dests: tuple[Destination, Destination], gateway: FakeGateway
) -> None:
    """A retry that still waits is not sent."""
    dest = dests[0]
    dest._control.retry_delay = 10
    gateway.status_answers = [STATUS_BUSY, status_ok()]
    task = asyncio.create_task(dest.refresh(retries=1))
    await gateway.received.wait()
    await queued()

    await cancel(task)

    assert gateway.status_requests == 1
    assert asyncio.all_tasks() == {asyncio.current_task()}


@pytest.mark.usefixtures("task_factory")
@pytest.mark.parametrize("error", [KeyError("boom"), RuntimeError("Session is closed")])
async def test_error_reaches_every_caller(
    dests: tuple[Destination, Destination],
    gateway: FakeGateway,
    error: Exception,
) -> None:
    """An error that is not counted is raised to all who share the request."""
    gateway.status_answers = [{}, error]
    blocker, callers = await waiting_callers(gateway, dests, 3)
    gate = gateway.status_gate
    assert gate is not None
    gate.set()

    results = await asyncio.gather(*callers, return_exceptions=True)
    await blocker

    assert results == [error] * 3


@pytest.mark.usefixtures("task_factory")
async def test_error_after_all_callers_were_cancelled_is_logged(
    dests: tuple[Destination, Destination],
    gateway: FakeGateway,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nobody gets the error any more, the log does."""
    gateway.status_answers = [{}, RuntimeError("Session is closed")]
    blocker, callers = await waiting_callers(gateway, dests, 2)
    release(gateway)
    await gateway.received.wait()
    asyncio.get_running_loop().call_soon(release, gateway)

    await cancel(*callers)
    await blocker

    assert "failed after its callers were cancelled" in caplog.text


@pytest.mark.usefixtures("task_factory")
@pytest.mark.parametrize("retries", [1, 2])
async def test_cancel_at_the_hub_stops_the_retries(
    dests: tuple[Destination, Destination], gateway: FakeGateway, retries: int
) -> None:
    """A busy answer is counted, but not asked again when nobody waits."""
    dest = dests[0]
    gate = gateway.status_gate = asyncio.Event()
    gateway.status_answers = [STATUS_BUSY] * (retries + 1)
    task = asyncio.create_task(dest.refresh(retries=retries))
    await gateway.received.wait()
    asyncio.get_running_loop().call_soon(gate.set)

    await cancel(task)

    assert gateway.status_requests == 1
    assert dest.stats.last_result is RefreshResult.BUSY
