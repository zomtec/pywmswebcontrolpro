"""Tests of slats that only turn and of the identify command."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_actionType,
)
from pywmswebcontrolpro.exceptions import WebControlProCommandError
from pywmswebcontrolpro.refresh import ERROR_RADIO_BUSY, RefreshResult
from pywmswebcontrolpro.slat_rotation import SlatRotation
from pywmswebcontrolpro.travel import TravelSettings
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import DEST_ID, STATUS_BUSY, FakeGateway

type ControlFactory = Callable[..., WebControlPro]

SLATS_DEST_ID = 30
SLAT_DRIVE_DEST_ID = 31
ROTATION_ID = 1
DRIVE_ID = 0
IDENTIFY_ID = 2


def _action(action_id: int, action_type: int, description: int) -> dict[str, Any]:
    return {
        "id": action_id,
        "actionType": action_type,
        "actionDescription": description,
    }


ROTATION = {
    **_action(
        ROTATION_ID, WMS_WebControl_pro_API_actionType.Rotation, ACTION_DESC.SlatRotate
    ),
    "minValue": -127,
    "maxValue": 127,
}
IDENTIFY = _action(
    IDENTIFY_ID, WMS_WebControl_pro_API_actionType.Identify, ACTION_DESC.Identify
)
CONFIG = {
    "destinations": [
        {
            "id": SLATS_DEST_ID,
            "names": ["Slats"],
            "animationType": 0,
            "actions": [ROTATION, IDENTIFY],
        },
        {
            "id": SLAT_DRIVE_DEST_ID,
            "names": ["Venetian blind"],
            "animationType": 0,
            "actions": [
                _action(
                    DRIVE_ID,
                    WMS_WebControl_pro_API_actionType.Percentage,
                    ACTION_DESC.SlatDrive,
                ),
                ROTATION,
            ],
        },
    ],
    "rooms": [],
    "scenes": [],
}
SETTLE_ROTATION = TravelSettings().settle_rotation


def commands(gateway: FakeGateway) -> list[list[dict[str, Any]]]:
    """Return the actions of the commands sent so far."""
    return [r["actions"] for r in gateway.requests if r["command"] == "action"]


def command(dest_id: int, action_id: int, **parameters: Any) -> list[dict[str, Any]]:
    """Return the actions of one command."""
    return [{"destinationId": dest_id, "actionId": action_id, "parameters": parameters}]


@pytest.fixture
async def control(make_control: ControlFactory, gateway: FakeGateway) -> WebControlPro:
    """Return a client with slats that only turn and a venetian blind."""
    gateway.config = CONFIG
    control = make_control()
    await control.refresh()
    return control


@pytest.fixture
def slats(control: WebControlPro) -> SlatRotation:
    """Return the slats without a slat drive."""
    return control.dests[SLATS_DEST_ID].slat_rotation()


@pytest.mark.parametrize(
    ("rotation", "sent"), [(30.4, 30), (30.5, 31), (-30.5, -30), (-75, -75)]
)
async def test_rotation_is_sent_in_whole_degrees(
    slats: SlatRotation, gateway: FakeGateway, rotation: float, sent: int
) -> None:
    """A rotation of the number entity is rounded before the hub gets it."""
    delay = await slats.set_rotation(rotation)

    assert commands(gateway) == [command(SLATS_DEST_ID, ROTATION_ID, rotation=sent)]
    assert slats.rotation == sent
    assert delay == SETTLE_ROTATION


async def test_rotation_after_a_busy_status_shows_the_sent_rotation(
    control: WebControlPro, slats: SlatRotation, gateway: FakeGateway
) -> None:
    gateway.status_answers.append(STATUS_BUSY)
    assert (await control.dests[SLATS_DEST_ID].refresh()).result is RefreshResult.BUSY
    assert slats.rotation is None

    await slats.set_rotation(20)

    assert slats.rotation == 20


async def test_measured_rotation_replaces_the_assumed_one(
    control: WebControlPro,
    slats: SlatRotation,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("pywmswebcontrolpro.slat_rotation.SETTLE_AFTER_ROTATION", 0)
    await slats.set_rotation(20)
    gateway.status_answers.append(
        {
            "details": [
                {
                    "destinationId": SLATS_DEST_ID,
                    "data": {
                        "productData": [
                            {"actionId": ROTATION_ID, "value": {"rotation": -40}}
                        ]
                    },
                }
            ]
        }
    )

    await control.dests[SLATS_DEST_ID].refresh()

    assert slats.rotation == -40


async def test_rejected_rotation_keeps_the_rotation(
    slats: SlatRotation, gateway: FakeGateway
) -> None:
    gateway.command_answer = {"errors": [ERROR_RADIO_BUSY]}

    with pytest.raises(WebControlProCommandError):
        await slats.set_rotation(20)

    assert slats.rotation is None


@pytest.mark.parametrize("rotation", [float("nan"), float("inf"), float("-inf")])
async def test_rotation_that_is_no_number_is_refused(
    slats: SlatRotation, gateway: FakeGateway, rotation: float
) -> None:
    with pytest.raises(ValueError, match="Rotation must be a finite number"):
        await slats.set_rotation(rotation)

    assert not commands(gateway)


async def test_slat_rotation_is_created_once(control: WebControlPro) -> None:
    dest = control.dests[SLATS_DEST_ID]

    assert dest.slat_rotation() is dest.slat_rotation()
    assert dest.slat_rotation().action is dest.action(ACTION_DESC.SlatRotate)


async def test_slats_of_a_slat_drive_turn_with_the_cover(
    control: WebControlPro,
) -> None:
    """A rotation must go through the cover, so a running drive goes on."""
    with pytest.raises(NotImplementedError, match="slat drive cover"):
        control.dests[SLAT_DRIVE_DEST_ID].slat_rotation()


async def test_destination_without_rotation_has_no_slat_rotation(
    make_control: ControlFactory,
) -> None:
    """The default test destination is a drive without slats."""
    control = make_control()
    await control.refresh()

    with pytest.raises(NotImplementedError):
        control.dests[DEST_ID].slat_rotation()


async def test_rotation_waits_for_a_running_command_of_the_destination(
    control: WebControlPro, slats: SlatRotation, gateway: FakeGateway
) -> None:
    lock = control.dests[SLATS_DEST_ID]._command_lock
    await lock.acquire()
    task = asyncio.create_task(slats.set_rotation(10))
    await asyncio.sleep(0)
    assert not commands(gateway)

    lock.release()
    await task

    assert commands(gateway) == [command(SLATS_DEST_ID, ROTATION_ID, rotation=10)]


async def test_identify_sends_the_identify_action(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    await control.dests[SLATS_DEST_ID].identify()

    assert commands(gateway) == [command(SLATS_DEST_ID, IDENTIFY_ID)]


async def test_identify_waits_for_a_running_command_of_the_destination(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    dest = control.dests[SLATS_DEST_ID]
    await dest._command_lock.acquire()
    task = asyncio.create_task(dest.identify())
    await asyncio.sleep(0)
    assert not commands(gateway)

    dest._command_lock.release()
    await task

    assert commands(gateway) == [command(SLATS_DEST_ID, IDENTIFY_ID)]


async def test_identify_without_the_action_is_refused(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    with pytest.raises(NotImplementedError):
        await control.dests[SLAT_DRIVE_DEST_ID].identify()

    assert not commands(gateway)


async def test_rejected_identify_raises(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.command_answer = {"errors": [1]}

    with pytest.raises(WebControlProCommandError):
        await control.dests[SLATS_DEST_ID].identify()


@pytest.mark.parametrize("command_name", ["set_rotation", "identify"])
async def test_status_requested_during_a_command_is_not_taken_over(
    control: WebControlPro, gateway: FakeGateway, command_name: str
) -> None:
    dest = control.dests[SLATS_DEST_ID]
    gateway.status_delay = gateway.command_delay = 0.01
    gateway.status_answers.append(
        {
            "details": [
                {
                    "destinationId": SLATS_DEST_ID,
                    "data": {
                        "productData": [
                            {"actionId": ROTATION_ID, "value": {"rotation": -40}}
                        ]
                    },
                }
            ]
        }
    )
    commands_of = {
        "set_rotation": lambda: dest.slat_rotation().set_rotation(20),
        "identify": dest.identify,
    }

    outcome, _ = await asyncio.gather(dest.refresh(), commands_of[command_name]())

    assert outcome.outdated
    assert dest.slat_rotation().rotation != -40
