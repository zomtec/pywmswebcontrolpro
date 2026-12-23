"""Tests of commands whose caller is cancelled."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_actionType,
)
from pywmswebcontrolpro.destination import Destination
from pywmswebcontrolpro.exceptions import (
    WebControlProCommandError,
    WebControlProConnectionError,
)
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import FakeGateway, stored_state

type ControlFactory = Callable[..., WebControlPro]

COVER_ID = 30
LIGHT_ID = 31
LOAD_ID = 32
ROOF_ID = 33


def _destination(
    dest_id: int, *actions: tuple[int, ACTION_DESC, int]
) -> dict[str, Any]:
    return {
        "id": dest_id,
        "names": [str(dest_id)],
        "animationType": 0,
        "actions": [
            {"id": i, "actionDescription": description, "actionType": action_type}
            for i, description, action_type in actions
        ],
    }


CONFIG = {
    "destinations": [
        _destination(
            COVER_ID,
            (
                1,
                ACTION_DESC.RollerShutterBlindDrive,
                WMS_WebControl_pro_API_actionType.Percentage,
            ),
            (8, ACTION_DESC.ManualCommand, WMS_WebControl_pro_API_actionType.Stop),
            (9, ACTION_DESC.Identify, WMS_WebControl_pro_API_actionType.Identify),
        ),
        _destination(
            LIGHT_ID,
            (20, ACTION_DESC.LightSwitch, WMS_WebControl_pro_API_actionType.Switch),
        ),
        _destination(
            LOAD_ID,
            (20, ACTION_DESC.LoadSwitch, WMS_WebControl_pro_API_actionType.Switch),
        ),
        _destination(
            ROOF_ID,
            (6, ACTION_DESC.SlatRotate, WMS_WebControl_pro_API_actionType.Rotation),
        ),
    ],
    "rooms": [],
    "scenes": [],
}


@dataclass(frozen=True)
class Case:
    """A command of a facade and the state that shows its success."""

    dest_id: int
    send: Callable[[Destination], Awaitable[Any]]
    state: Callable[[Destination], Any]
    before: Any
    after: Any


def _cover(dest: Destination) -> Any:
    return dest.cover(ACTION_DESC.RollerShutterBlindDrive)


CASES = {
    "cover": Case(
        COVER_ID,
        lambda dest: _cover(dest).close(),
        lambda dest: _cover(dest).drive_target,
        None,
        100,
    ),
    "light": Case(
        LIGHT_ID,
        lambda dest: dest.light().turn_on(),
        lambda dest: dest.light().is_on,
        None,
        True,
    ),
    "load": Case(
        LOAD_ID,
        lambda dest: dest.load().turn_on(),
        lambda dest: dest.load().is_on,
        None,
        True,
    ),
    "rotation": Case(
        ROOF_ID,
        lambda dest: dest.slat_rotation().set_rotation(30),
        lambda dest: dest.slat_rotation().rotation,
        None,
        30,
    ),
}


@pytest.fixture(params=["lazy", "eager"])
async def task_factory(request: pytest.FixtureRequest) -> AsyncIterator[None]:
    """Run with both kinds of tasks, Home Assistant starts them eagerly."""
    loop = asyncio.get_running_loop()
    if request.param == "eager":
        loop.set_task_factory(asyncio.eager_task_factory)
    yield
    loop.set_task_factory(None)


@pytest.fixture
async def control(
    make_control: ControlFactory, gateway: FakeGateway, tmp_path: Path
) -> WebControlPro:
    """Return a client with a cover, a light, a load and a slat roof."""
    gateway.config = CONFIG
    control = make_control(persist=str(tmp_path))
    await control.refresh()
    return control


@pytest.fixture(params=CASES)
def case(request: pytest.FixtureRequest) -> Case:
    """Return the command of each facade."""
    return CASES[request.param]


def commands(gateway: FakeGateway) -> list[int]:
    """Return the destinations of the commands sent to the gateway."""
    return [
        r["actions"][0]["destinationId"]
        for r in gateway.requests
        if r["command"] == "action"
    ]


async def queued() -> None:
    """Let a started task run until it waits."""
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.usefixtures("task_factory")
async def test_cancel_while_sending(
    control: WebControlPro, gateway: FakeGateway, case: Case
) -> None:
    """The state takes a command over that the hub already has."""
    dest = control.dests[case.dest_id]
    gateway.command_delay = 0.01
    assert case.state(dest) == case.before

    task = asyncio.create_task(case.send(dest))
    await gateway.received.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert case.state(dest) == case.after
    assert commands(gateway) == [case.dest_id]
    assert asyncio.all_tasks() == {asyncio.current_task()}


@pytest.mark.usefixtures("task_factory")
async def test_cancel_twice_while_sending(
    control: WebControlPro, gateway: FakeGateway, case: Case
) -> None:
    """A second cancel does not leave the command behind."""
    dest = control.dests[case.dest_id]
    gateway.command_delay = 0.01

    task = asyncio.create_task(case.send(dest))
    await gateway.received.wait()
    task.cancel()
    await queued()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert case.state(dest) == case.after
    assert asyncio.all_tasks() == {asyncio.current_task()}


@pytest.mark.usefixtures("task_factory")
async def test_cancel_while_waiting_for_the_destination(
    control: WebControlPro, gateway: FakeGateway, case: Case
) -> None:
    """A command behind another one of its destination is not sent."""
    dest = control.dests[case.dest_id]
    gateway.command_delay = 0.01

    first = asyncio.create_task(case.send(dest))
    await gateway.received.wait()
    second = asyncio.create_task(case.send(dest))
    await queued()
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    await first

    assert commands(gateway) == [case.dest_id]


@pytest.mark.usefixtures("task_factory")
async def test_cancel_while_waiting_for_the_hub(
    control: WebControlPro, gateway: FakeGateway, case: Case
) -> None:
    """A command behind a request of another destination is not sent."""
    dest = control.dests[case.dest_id]
    other = LOAD_ID if case.dest_id != LOAD_ID else LIGHT_ID
    gate = gateway.status_gate = asyncio.Event()
    gateway.status_answers = [{}]

    status = asyncio.create_task(control.dests[other].refresh())
    await gateway.received.wait()
    task = asyncio.create_task(case.send(dest))
    await queued()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()
    await status

    assert commands(gateway) == []
    assert case.state(dest) == case.before
    await case.send(dest)
    assert case.state(dest) == case.after


@pytest.mark.usefixtures("task_factory")
async def test_rejected_command_of_a_cancelled_caller(
    control: WebControlPro,
    gateway: FakeGateway,
    case: Case,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The error is logged, the caller gets its cancellation."""
    dest = control.dests[case.dest_id]
    gateway.command_delay = 0.01
    gateway.command_answer = {"errors": [1]}

    task = asyncio.create_task(case.send(dest))
    await gateway.received.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert case.state(dest) == case.before
    assert "failed after its caller was cancelled" in caplog.text


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (TimeoutError(), WebControlProConnectionError),
        ({"errors": [1]}, WebControlProCommandError),
    ],
    ids=["timeout", "rejected"],
)
async def test_failed_command_raises(
    control: WebControlPro,
    gateway: FakeGateway,
    case: Case,
    answer: Any,
    error: type[Exception],
) -> None:
    """A caller that is not cancelled gets the error as before."""
    dest = control.dests[case.dest_id]
    gateway.command_answer = answer

    with pytest.raises(error):
        await case.send(dest)

    assert case.state(dest) == case.before


async def test_cancel_while_storing(
    control: WebControlPro, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A cancel during the save of the cover does not interrupt it."""
    dest = control.dests[COVER_ID]
    flush = control._store.flush
    storing = asyncio.Event()
    release = asyncio.Event()

    async def slow_flush() -> bool:
        storing.set()
        await release.wait()
        return await flush()

    monkeypatch.setattr(control._store, "flush", slow_flush)
    task = asyncio.create_task(_cover(dest).close())
    await storing.wait()
    task.cancel()
    await queued()
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert stored_state(tmp_path, COVER_ID)["1"]["percentage"] == 100


@pytest.mark.parametrize(
    "send",
    [lambda dest: _cover(dest).stop(), lambda dest: dest.identify()],
    ids=["stop", "identify"],
)
async def test_cancel_other_commands_while_sending(
    control: WebControlPro,
    gateway: FakeGateway,
    send: Callable[[Destination], Any],
) -> None:
    """Stop and identify run to the end as well."""
    dest = control.dests[COVER_ID]
    gateway.command_delay = 0.01

    task = asyncio.create_task(send(dest))
    await gateway.received.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert commands(gateway) == [COVER_ID]
    assert gateway.in_flight == 0
