"""Tests of the cover commands that keep a drive and its rotation together."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_actionType,
)
from pywmswebcontrolpro.cover import Cover
from pywmswebcontrolpro.exceptions import WebControlProCommandError
from pywmswebcontrolpro.refresh import ERROR_RADIO_BUSY
from pywmswebcontrolpro.store import TravelDirection
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import DEST_ID, FakeGateway, stored_state

type ControlFactory = Callable[..., WebControlPro]

SLAT_DEST_ID = 9
ROTATION_ONLY_DEST_ID = 10
DRIVE_ID = 0
ROTATE_ID = 6
STOP_ID = 8
START = 1000.0
# Full drive in either direction, 60 % take 24 s.
TRAVEL_TIME = 40.0


def _action(action_id: int, action_type: int, description: int, **kwargs: Any) -> Any:
    return {
        "id": action_id,
        "actionType": action_type,
        "actionDescription": description,
        **kwargs,
    }


ROTATE = _action(
    ROTATE_ID,
    WMS_WebControl_pro_API_actionType.Rotation,
    ACTION_DESC.SlatRotate,
    minValue=-127,
    maxValue=127,
)
CONFIG = {
    "destinations": [
        {
            "id": SLAT_DEST_ID,
            "names": ["Blind"],
            "animationType": 0,
            "actions": [
                _action(
                    DRIVE_ID,
                    WMS_WebControl_pro_API_actionType.Percentage,
                    ACTION_DESC.SlatDrive,
                ),
                ROTATE,
                _action(
                    STOP_ID,
                    WMS_WebControl_pro_API_actionType.Stop,
                    ACTION_DESC.ManualCommand,
                ),
            ],
        },
        {
            "id": DEST_ID,
            "names": ["Shutter"],
            "animationType": 2,
            "actions": [
                _action(
                    1,
                    WMS_WebControl_pro_API_actionType.Percentage,
                    ACTION_DESC.RollerShutterBlindDrive,
                )
            ],
        },
        {
            "id": ROTATION_ONLY_DEST_ID,
            "names": ["Roof"],
            "animationType": 3,
            "actions": [ROTATE],
        },
    ],
    "rooms": [],
    "scenes": [],
}


class Clock:
    """Monotonic clock of the cover commands that the test moves on."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now

    def at(self, seconds: float) -> None:
        """Set the clock to the given seconds after the start."""
        self.now = START + seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Replace the clock of the cover commands."""
    fake = Clock()
    monkeypatch.setattr("pywmswebcontrolpro.cover.monotonic", fake)
    return fake


@pytest.fixture
async def control(
    make_control: ControlFactory, gateway: FakeGateway, tmp_path: Path
) -> WebControlPro:
    """Return a client with a slat drive, a roller shutter and a slat roof."""
    gateway.config = CONFIG
    control = make_control(persist=str(tmp_path))
    await control.refresh()
    return control


@pytest.fixture
async def cover(control: WebControlPro, clock: Clock) -> Cover:
    """Return the slat drive, closed with closed slats and known travel times."""
    cover = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)
    for direction in TravelDirection:
        await cover.drive.set_travel_time(direction, TRAVEL_TIME)
    cover.drive.apply_measurement(clock(), 0, 0)
    return cover


def drive(percentage: int) -> dict[str, Any]:
    """Return the action that drives the slat drive to a WMS percentage."""
    return {
        "destinationId": SLAT_DEST_ID,
        "actionId": DRIVE_ID,
        "parameters": {"percentage": percentage},
    }


def rotate(rotation: int) -> dict[str, Any]:
    """Return the action that turns the slats."""
    return {
        "destinationId": SLAT_DEST_ID,
        "actionId": ROTATE_ID,
        "parameters": {"rotation": rotation},
    }


def commands(gateway: FakeGateway) -> list[list[dict[str, Any]]]:
    """Return the actions of the commands sent so far."""
    return [r["actions"] for r in gateway.requests if r["command"] == "action"]


async def test_rotation_during_a_drive_is_sent_with_the_drive(
    cover: Cover, gateway: FakeGateway, clock: Clock, tmp_path: Path
) -> None:
    await cover.move(60)
    clock.at(10)

    delay = await cover.set_tilt(50)

    assert commands(gateway) == [[drive(40)], [drive(40), rotate(0)]]
    assert cover.model.is_opening
    assert cover.model.tilt == 100
    assert delay == pytest.approx(14 + 2)
    assert stored_state(tmp_path, SLAT_DEST_ID)[str(DRIVE_ID)]["target_tilt"] == 50
    clock.at(24)
    assert cover.advance() is True
    assert cover.model.tilt == 50


async def test_rotation_after_the_drive_is_sent_alone(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(60)
    clock.at(30)

    delay = await cover.set_tilt(50)

    assert commands(gateway)[-1] == [rotate(0)]
    assert cover.model.tilt == 50
    assert delay == 5.0


@pytest.mark.parametrize(
    ("travel_time", "later", "expected"),
    [
        (TRAVEL_TIME, 24 + 1.9, [drive(40), rotate(0)]),
        (TRAVEL_TIME, 24 + 2.1, [rotate(0)]),
        (0, 0.4, [drive(40), rotate(0)]),
        (0, 0.6, [rotate(0)]),
    ],
)
async def test_rotation_soon_after_the_drive_is_sent_with_the_drive(
    cover: Cover,
    gateway: FakeGateway,
    clock: Clock,
    travel_time: float,
    later: float,
    expected: list[dict[str, Any]],
) -> None:
    for direction in TravelDirection:
        await cover.drive.set_travel_time(direction, travel_time)
    await cover.move(60)
    clock.at(later)

    await cover.set_tilt(50)

    assert commands(gateway)[-1] == expected
    assert cover.model.tilt == 50


@pytest.mark.parametrize(
    ("later", "expected"),
    [(1.9, [drive(40), rotate(45)]), (2.1, [drive(40)])],
)
async def test_drive_soon_after_a_rotation_repeats_the_rotation(
    cover: Cover,
    gateway: FakeGateway,
    clock: Clock,
    later: float,
    expected: list[dict[str, Any]],
) -> None:
    await cover.set_tilt(20)
    # The rotation that was sent is repeated, not the tilt with new limits.
    await cover.rotation.set_rotation_range(minimum=-60, maximum=60)
    clock.at(later)

    await cover.move(60)

    assert commands(gateway) == [[rotate(45)], expected]


@pytest.mark.parametrize(
    ("command", "position", "rotation"),
    [("open", 0, -75), ("close", 100, 75)],
)
async def test_open_and_close_turn_the_slats_like_the_hub(
    cover: Cover, gateway: FakeGateway, command: str, position: int, rotation: int
) -> None:
    cover.drive.apply_measurement(START, 50, 50)

    await getattr(cover, command)()

    assert commands(gateway) == [[drive(position), rotate(rotation)]]


@pytest.mark.parametrize("command", ["open", "close"])
async def test_open_and_close_soon_after_a_rotation_keep_the_rotation(
    cover: Cover, gateway: FakeGateway, clock: Clock, command: str
) -> None:
    cover.drive.apply_measurement(START, 50, 50)
    await cover.set_tilt(20)
    clock.at(1)

    await getattr(cover, command)()

    assert commands(gateway)[-1][1] == rotate(45)
    clock.at(100)
    cover.advance()
    assert cover.model.tilt == 20


async def test_new_drive_during_a_drive_keeps_its_rotation(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(30, tilt=50)
    clock.at(5)

    await cover.move(60)

    assert commands(gateway) == [
        [drive(70), rotate(0)],
        [drive(40), rotate(0)],
    ]


async def test_stop_keeps_the_tilt_and_forgets_drive_and_rotation(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(60, tilt=50)
    clock.at(10)

    await cover.stop()
    assert cover.model.tilt == 100
    await cover.move(80)

    stop_request = gateway.requests[-2]
    assert stop_request["responseType"] == 1
    assert stop_request["actions"][0]["actionId"] == STOP_ID
    assert commands(gateway)[-1] == [drive(20)]


async def test_rotation_after_a_stop_is_sent_alone(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(60)
    clock.at(0.2)
    await cover.stop()

    await cover.set_tilt(50)

    assert commands(gateway)[-1] == [rotate(0)]


async def test_rejected_combined_command_keeps_the_running_drive(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(60)
    clock.at(10)
    gateway.command_answer = {"errors": [ERROR_RADIO_BUSY]}

    with pytest.raises(WebControlProCommandError):
        await cover.set_tilt(50)

    assert cover.model.is_opening
    assert cover.model.pending_rotation is None
    assert cover.model.recent_rotation(clock()) is None


async def test_rejected_rotation_is_not_repeated(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    gateway.command_answer = {"errors": [ERROR_RADIO_BUSY]}
    with pytest.raises(WebControlProCommandError):
        await cover.set_tilt(50)
    gateway.command_answer = {"status": 0}
    clock.at(1)

    await cover.move(60)

    assert commands(gateway)[-1] == [drive(40)]


async def test_rejected_drive_does_not_take_a_rotation_along(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    gateway.command_answer = {"errors": [ERROR_RADIO_BUSY]}
    with pytest.raises(WebControlProCommandError):
        await cover.move(60)
    gateway.command_answer = {"status": 0}
    clock.at(0.1)

    await cover.set_tilt(50)

    assert commands(gateway)[-1] == [rotate(0)]
    assert not cover.model.is_travelling


async def test_commands_of_one_destination_wait_for_each_other(
    cover: Cover, gateway: FakeGateway
) -> None:
    gateway.command_delay = 0.01

    await asyncio.gather(cover.move(60), cover.set_tilt(50))

    assert commands(gateway) == [[drive(40)], [drive(40), rotate(0)]]


async def test_position_and_tilt_in_one_call_send_one_command(
    cover: Cover, gateway: FakeGateway
) -> None:
    await cover.move(30, tilt=50)

    assert commands(gateway) == [[drive(70), rotate(0)]]
    assert cover.model.pending_rotation == (0, 50)


@pytest.mark.parametrize(
    ("command", "expected", "tilt"),
    [
        ("open_tilt", rotate(0), 50),
        ("close_tilt", rotate(75), 0),
    ],
)
async def test_open_and_close_tilt_use_the_tilt_model(
    cover: Cover, gateway: FakeGateway, command: str, expected: Any, tilt: int
) -> None:
    await getattr(cover, command)()

    assert commands(gateway) == [[expected]]
    assert cover.model.tilt == tilt


async def test_raw_rotation_during_a_drive_is_sent_with_the_drive(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(60)
    clock.at(10)

    await cover.set_rotation(-100)

    assert commands(gateway)[-1] == [drive(40), rotate(-100)]
    clock.at(24)
    cover.advance()
    assert cover.model.tilt == 100


async def test_cover_without_rotation_drives_only(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    shutter = control.dests[DEST_ID].cover(ACTION_DESC.RollerShutterBlindDrive)

    await shutter.close()

    assert shutter.rotation is None
    assert commands(gateway) == [
        [{"destinationId": DEST_ID, "actionId": 1, "parameters": {"percentage": 100}}]
    ]
    with pytest.raises(NotImplementedError):
        await shutter.set_tilt(50)


async def test_destination_without_drive_has_no_cover(control: WebControlPro) -> None:
    with pytest.raises(NotImplementedError):
        control.dests[ROTATION_ONLY_DEST_ID].cover(ACTION_DESC.SlatDrive)


async def test_cover_is_created_once(control: WebControlPro) -> None:
    dest = control.dests[SLAT_DEST_ID]

    assert dest.cover(ACTION_DESC.SlatDrive) is dest.cover(ACTION_DESC.SlatDrive)


async def test_tilt_for_a_cover_without_rotation_is_refused(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    shutter = control.dests[DEST_ID].cover(ACTION_DESC.RollerShutterBlindDrive)

    with pytest.raises(NotImplementedError):
        await shutter.move(50, tilt=50)

    assert commands(gateway) == []


async def test_measurement_is_taken_over_only_while_the_cover_stands_still(
    cover: Cover, clock: Clock
) -> None:
    await cover.move(60)
    clock.at(10)

    assert cover.apply_measurement(20, 0).applied is False
    clock.at(30)
    assert cover.apply_measurement(58, 40).applied is True
    assert (cover.model.position_int, cover.model.tilt) == (58, 40)
