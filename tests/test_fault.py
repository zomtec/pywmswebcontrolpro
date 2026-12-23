"""Tests for the faults that the hub reports for a destination."""

from typing import Any

import aiohttp
import pytest

from pywmswebcontrolpro.const import WMS_WebControl_pro_API_actionDescription
from pywmswebcontrolpro.destination import (
    FAULT_FOLLOW_UP_DELAYS,
    FOLLOW_UP_DELAY,
    Destination,
)

from .conftest import (
    STATUS_BUSY,
    STATUS_EMPTY,
    FakeGateway,
    status_ok,
)


def status_with(**data: Any) -> dict[str, Any]:
    """Return a status answer with additional data of the destination."""
    status = status_ok()
    status["details"][0]["data"].update(data)
    return status


HEALTHY = status_with(heartbeatError=False, blocking=False)
BLOCKED = status_with(heartbeatError=False, blocking=True)


async def test_fault_is_unknown_before_a_status(dest: Destination) -> None:
    """Nothing is reported before the first status."""
    assert dest.blocking is None
    assert dest.heartbeat_error is None
    assert dest.fault is None
    assert dest.available


@pytest.mark.parametrize(
    ("answer", "blocking", "heartbeat_error", "fault"),
    [
        (HEALTHY, False, False, False),
        (BLOCKED, True, False, True),
        (status_with(heartbeatError=True, blocking=False), False, True, True),
        (status_with(blocking=False), False, None, False),
        (status_ok(), None, None, None),
    ],
)
async def test_fault_of_a_status(
    dest: Destination,
    gateway: FakeGateway,
    answer: dict[str, Any],
    blocking: bool | None,
    heartbeat_error: bool | None,
    fault: bool | None,
) -> None:
    """The properties show what the last status reported."""
    gateway.status_answers = [answer]

    await dest.refresh()

    assert dest.blocking is blocking
    assert dest.heartbeat_error is heartbeat_error
    assert dest.fault is fault
    assert dest.available is not fault


@pytest.mark.parametrize(
    "answer", [STATUS_BUSY, STATUS_EMPTY, aiohttp.ClientError(), status_ok()]
)
async def test_fault_stays_without_a_new_report(
    dest: Destination, gateway: FakeGateway, answer: dict[str, Any] | Exception
) -> None:
    """A failed request or a status without the field keeps the fault."""
    gateway.status_answers = [BLOCKED, answer]

    await dest.refresh()
    await dest.refresh()

    assert dest.fault


async def test_command_is_sent_and_keeps_the_fault(
    dest: Destination, gateway: FakeGateway
) -> None:
    """A fault does not block commands, only a status clears it."""
    gateway.status_answers = [BLOCKED]
    await dest.refresh()

    cover = dest.cover(WMS_WebControl_pro_API_actionDescription.RollerShutterBlindDrive)
    await cover.open()

    assert [r["command"] for r in gateway.requests][-1] == "action"

    assert dest.fault


@pytest.mark.parametrize("answer", [BLOCKED, STATUS_BUSY, aiohttp.ClientError()])
async def test_fault_is_checked_again_a_few_times(
    dest: Destination, gateway: FakeGateway, answer: dict[str, Any] | Exception
) -> None:
    """The delays grow and end, a failed check does not end the series."""
    gateway.status_answers = [BLOCKED, answer, answer, answer]

    delays = [(await dest.refresh()).follow_up for _ in range(4)]

    assert delays == [*FAULT_FOLLOW_UP_DELAYS, None]


async def test_cleared_fault_starts_a_new_series(
    dest: Destination, gateway: FakeGateway
) -> None:
    """A status without a fault ends the checks, the next fault gets them again."""
    gateway.status_answers = [BLOCKED, BLOCKED, HEALTHY, BLOCKED]

    delays = [(await dest.refresh()).follow_up for _ in range(4)]

    first, second, _ = FAULT_FOLLOW_UP_DELAYS
    assert delays == [first, second, None, first]


async def test_deviation_keeps_its_earlier_follow_up(
    dest: Destination, gateway: FakeGateway
) -> None:
    """With a deviating measurement and a fault the earlier request counts."""
    moved = status_with(blocking=True)
    moved["details"][0]["data"]["productData"][0]["value"]["percentage"] = 80
    gateway.status_answers = [HEALTHY, moved]

    await dest.refresh()

    assert (await dest.refresh()).follow_up == FOLLOW_UP_DELAY
