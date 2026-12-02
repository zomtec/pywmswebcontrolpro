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

from .conftest import DEST_ID, STATUS_BUSY, FakeGateway, stored_state

type ControlFactory = Callable[..., WebControlPro]

SLAT_DEST_ID = 9
ROTATION_ONLY_DEST_ID = 10
AWNING_DEST_ID = 11
AWNING_ID = 0
VALANCE_ID = 2
AWNING_STOP_ID = 16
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
        {
            "id": AWNING_DEST_ID,
            "names": ["Awning"],
            "animationType": 1,
            "actions": [
                _action(
                    AWNING_ID,
                    WMS_WebControl_pro_API_actionType.Percentage,
                    ACTION_DESC.AwningDrive,
                ),
                _action(
                    VALANCE_ID,
                    WMS_WebControl_pro_API_actionType.Percentage,
                    ACTION_DESC.ValanceDrive,
                ),
                _action(
                    AWNING_STOP_ID,
                    WMS_WebControl_pro_API_actionType.Stop,
                    ACTION_DESC.ManualCommand,
                ),
            ],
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
    """Return the slat drive, closed with closed slats, known travel times, no turn."""
    cover = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)
    for direction in TravelDirection:
        await cover.drive.set_travel_time(direction, TRAVEL_TIME)
    # The tests of the turn time set it themselves.
    for direction in TravelDirection:
        await cover.rotation.set_turn_time(direction, 0)
    await cover.apply_measurement(100, 75)
    return cover


def drive(percentage: int) -> dict[str, Any]:
    """Return the action that drives the slat drive to a percentage."""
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


def awning_drive(action_id: int, percentage: int) -> dict[str, Any]:
    """Return the action that drives the awning or the valance to a percentage."""
    return {
        "destinationId": AWNING_DEST_ID,
        "actionId": action_id,
        "parameters": {"percentage": percentage},
    }


def commands(gateway: FakeGateway) -> list[list[dict[str, Any]]]:
    """Return the actions of the commands sent so far."""
    return [r["actions"] for r in gateway.requests if r["command"] == "action"]


async def test_rotation_during_a_drive_is_sent_with_the_drive(
    cover: Cover, gateway: FakeGateway, clock: Clock, tmp_path: Path
) -> None:
    await cover.move(40)
    clock.at(10)

    delay = await cover.set_rotation(0)

    assert commands(gateway) == [[drive(40)], [drive(40), rotate(0)]]
    assert cover.model.is_opening
    assert cover.model.rotation == -75
    assert delay == pytest.approx(14 + 2)
    assert stored_state(tmp_path, SLAT_DEST_ID)[str(DRIVE_ID)]["target_rotation"] == 0
    clock.at(24)
    assert cover.advance() is True
    assert cover.model.rotation == 0


async def test_rotation_after_the_drive_is_sent_alone(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(40)
    clock.at(30)

    delay = await cover.set_rotation(0)

    assert commands(gateway)[-1] == [rotate(0)]
    assert cover.model.rotation == 0
    assert delay == 5.0


@pytest.mark.parametrize(
    ("travel_time", "later", "expected"),
    [
        (TRAVEL_TIME, 24 + 0.4, [drive(40), rotate(0)]),
        (TRAVEL_TIME, 24 + 0.6, [rotate(0)]),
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
    await cover.move(40)
    clock.at(later)

    await cover.set_rotation(0)

    assert commands(gateway)[-1] == expected
    assert cover.model.rotation == 0


@pytest.mark.parametrize(
    ("turn_time", "later", "expected"),
    [
        (0, 0.4, [drive(40), rotate(-75)]),
        (0, 0.6, [drive(40)]),
        (1.6, 1.6 + 0.4, [drive(40), rotate(-75)]),
        (1.6, 1.6 + 0.6, [drive(40)]),
    ],
)
async def test_drive_while_a_rotation_runs_repeats_the_rotation(
    cover: Cover,
    gateway: FakeGateway,
    clock: Clock,
    turn_time: float,
    later: float,
    expected: list[dict[str, Any]],
) -> None:
    for direction in TravelDirection:
        await cover.rotation.set_turn_time(direction, turn_time)
    await cover.set_rotation(-75)
    clock.at(later)

    await cover.move(40)

    assert commands(gateway) == [[rotate(-75)], expected]


@pytest.mark.parametrize(
    ("command", "percentage", "rotation"),
    [("open", 0, -75), ("close", 100, 75)],
)
async def test_open_and_close_turn_the_slats_like_the_hub(
    cover: Cover,
    gateway: FakeGateway,
    command: str,
    percentage: int,
    rotation: int,
) -> None:
    await cover.apply_measurement(50, 0)

    await getattr(cover, command)()

    assert commands(gateway) == [[drive(percentage), rotate(rotation)]]


@pytest.mark.parametrize("command", ["open", "close"])
async def test_open_and_close_soon_after_a_rotation_keep_the_rotation(
    cover: Cover, gateway: FakeGateway, clock: Clock, command: str
) -> None:
    await cover.apply_measurement(50, 0)
    await cover.set_rotation(45)
    clock.at(0.4)

    await getattr(cover, command)()

    assert commands(gateway)[-1][1] == rotate(45)
    clock.at(100)
    cover.advance()
    assert cover.model.rotation == 45


async def test_new_drive_during_a_drive_keeps_its_rotation(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(70, rotation=0)
    clock.at(5)

    await cover.move(40)

    assert commands(gateway) == [
        [drive(70), rotate(0)],
        [drive(40), rotate(0)],
    ]


async def test_stop_keeps_the_rotation_and_forgets_drive_and_rotation(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(40, rotation=0)
    clock.at(10)

    await cover.stop()
    assert cover.model.rotation == -75
    await cover.move(20)

    stop_request = gateway.requests[-2]
    assert stop_request["responseType"] == 1
    assert stop_request["actions"][0]["actionId"] == STOP_ID
    assert commands(gateway)[-1] == [drive(20)]


async def test_rotation_after_a_stop_is_sent_alone(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(40)
    clock.at(0.2)
    await cover.stop()

    await cover.set_rotation(0)

    assert commands(gateway)[-1] == [rotate(0)]


@pytest.mark.parametrize(
    ("dest_id", "description", "can_stop"),
    [
        (SLAT_DEST_ID, ACTION_DESC.SlatDrive, True),
        (DEST_ID, ACTION_DESC.RollerShutterBlindDrive, False),
    ],
)
async def test_cover_tells_whether_it_can_stop(
    control: WebControlPro, dest_id: int, description: ACTION_DESC, can_stop: bool
) -> None:
    assert control.dests[dest_id].cover(description).can_stop is can_stop


async def test_stop_without_a_stop_command_sends_nothing(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    cover = control.dests[DEST_ID].cover(ACTION_DESC.RollerShutterBlindDrive)

    with pytest.raises(NotImplementedError):
        await cover.stop()

    assert commands(gateway) == []


async def test_rejected_combined_command_keeps_the_running_drive(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(40)
    clock.at(10)
    gateway.command_answer = {"errors": [ERROR_RADIO_BUSY]}

    with pytest.raises(WebControlProCommandError):
        await cover.set_rotation(0)

    assert cover.model.is_opening
    assert cover.model.pending_rotation is None
    assert cover.model.recent_rotation(clock()) is None


async def test_rejected_rotation_is_not_repeated(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    gateway.command_answer = {"errors": [ERROR_RADIO_BUSY]}
    with pytest.raises(WebControlProCommandError):
        await cover.set_rotation(0)
    gateway.command_answer = {"status": 0}
    clock.at(1)

    await cover.move(40)

    assert commands(gateway)[-1] == [drive(40)]


async def test_rejected_drive_does_not_take_a_rotation_along(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    gateway.command_answer = {"errors": [ERROR_RADIO_BUSY]}
    with pytest.raises(WebControlProCommandError):
        await cover.move(40)
    gateway.command_answer = {"status": 0}
    clock.at(0.1)

    await cover.set_rotation(0)

    assert commands(gateway)[-1] == [rotate(0)]
    assert not cover.model.is_travelling


async def test_commands_of_one_destination_wait_for_each_other(
    cover: Cover, gateway: FakeGateway
) -> None:
    gateway.command_delay = 0.01

    await asyncio.gather(cover.move(40), cover.set_rotation(0))

    assert commands(gateway) == [[drive(40)], [drive(40), rotate(0)]]


async def test_percentage_and_rotation_in_one_call_send_one_command(
    cover: Cover, gateway: FakeGateway
) -> None:
    await cover.move(70, rotation=0)

    assert commands(gateway) == [[drive(70), rotate(0)]]
    assert cover.model.pending_rotation == 0


async def test_hub_gets_whole_numbers(cover: Cover, gateway: FakeGateway) -> None:
    await cover.move(40.4, rotation=12.6)

    assert commands(gateway) == [[drive(40), rotate(13)]]
    assert cover.model.pending_rotation == 13


@pytest.mark.parametrize(
    ("command", "rotation"),
    [("open_slats", 0), ("close_slats", 75)],
)
async def test_open_and_close_slats_use_the_limits_in_use(
    cover: Cover, gateway: FakeGateway, command: str, rotation: int
) -> None:
    await getattr(cover, command)()

    assert commands(gateway) == [[rotate(rotation)]]
    assert cover.model.rotation == rotation


async def test_rotation_beyond_the_limits_is_sent_unchanged(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(40)
    clock.at(10)

    await cover.set_rotation(-100)

    assert commands(gateway)[-1] == [drive(40), rotate(-100)]
    clock.at(24)
    cover.advance()
    assert cover.model.rotation == -100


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
        await shutter.set_rotation(0)


async def test_destination_without_drive_has_no_cover(control: WebControlPro) -> None:
    with pytest.raises(NotImplementedError):
        control.dests[ROTATION_ONLY_DEST_ID].cover(ACTION_DESC.SlatDrive)


async def test_cover_is_created_once(control: WebControlPro) -> None:
    dest = control.dests[SLAT_DEST_ID]

    assert dest.cover(ACTION_DESC.SlatDrive) is dest.cover(ACTION_DESC.SlatDrive)


async def test_rotation_for_a_cover_without_rotation_is_refused(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    shutter = control.dests[DEST_ID].cover(ACTION_DESC.RollerShutterBlindDrive)

    with pytest.raises(NotImplementedError):
        await shutter.move(50, rotation=0)

    assert commands(gateway) == []


async def test_measurement_is_taken_over_only_while_the_cover_stands_still(
    cover: Cover, clock: Clock
) -> None:
    await cover.move(40)
    clock.at(10)

    assert (await cover.apply_measurement(80, 0)).applied is False
    clock.at(30)
    assert (await cover.apply_measurement(42, 15)).applied is True
    assert (cover.model.percentage_int, cover.model.rotation) == (42, 15)


async def test_measurement_is_stored_at_once(
    cover: Cover, clock: Clock, tmp_path: Path
) -> None:
    clock.at(1)

    await cover.apply_measurement(42, 15)

    assert stored_state(tmp_path, SLAT_DEST_ID) == {
        str(DRIVE_ID): {"percentage": 42, "rotation": 15}
    }


async def test_drive_waits_for_the_turn_of_the_slats(
    cover: Cover, clock: Clock
) -> None:
    for direction in TravelDirection:
        await cover.rotation.set_turn_time(direction, 1.6)

    delay = await cover.move(40, rotation=0)

    # Drive 24 s while the slats turn up, then turn to 0 0.8 s, then the settle time.
    assert delay == pytest.approx(24 + 0.8 + 2)
    clock.at(0.8)
    cover.advance()
    assert (cover.model.percentage_int, cover.model.rotation) == (98, 0)
    clock.at(24.4)
    assert (await cover.apply_measurement(40, -30)).applied is False
    clock.at(24.9)
    assert cover.advance() is True
    assert (cover.model.percentage_int, cover.model.rotation) == (40, 0)


async def test_rotation_alone_waits_for_the_turn(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    for direction in TravelDirection:
        await cover.rotation.set_turn_time(direction, 1.6)

    delay = await cover.set_rotation(0)

    assert commands(gateway) == [[rotate(0)]]
    assert delay == pytest.approx(0.8 + 2)
    assert cover.model.is_travelling
    clock.at(0.9)
    assert cover.advance() is True
    assert cover.model.rotation == 0


async def test_commands_and_measurements_are_logged(
    cover: Cover, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG", logger="pywmswebcontrolpro")

    await cover.move(40)
    clock.at(30)
    await cover.apply_measurement(42, 15)

    messages = [record.getMessage() for record in caplog.records]
    assert any(m.startswith("Request to ") and "'action'" in m for m in messages)
    assert any("Blind (9) " in m and "drive to 40 with rotation" in m for m in messages)
    assert any("measured percentage 42, rotation 15, applied" in m for m in messages)
    assert any(m.startswith("Answer to action after ") for m in messages)


async def test_command_waits_for_a_running_status_request(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.status_delay = gateway.command_delay = 0.01
    gateway.status_answers = [STATUS_BUSY]

    await asyncio.gather(control.dests[DEST_ID].refresh(), cover.set_rotation(-37))

    assert gateway.most_in_flight == 1
    assert [r["command"] for r in gateway.requests[-2:]] == ["getStatus", "action"]


async def test_stop_soon_after_a_stop_is_not_sent_again(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(40)
    clock.at(5)
    await cover.stop()
    clock.at(5.1)

    assert await cover.stop() == pytest.approx(2)

    clock.at(7)
    await cover.stop()
    await cover.move(60)
    await cover.stop()
    stops = [c for c in commands(gateway) if c[0]["actionId"] == STOP_ID]
    assert len(stops) == 3


@pytest.fixture
async def awning(control: WebControlPro) -> tuple[Cover, Cover]:
    """Return the awning (60 s) and the valance (10 s), both open."""
    dest = control.dests[AWNING_DEST_ID]
    covers = dest.cover(ACTION_DESC.AwningDrive), dest.cover(ACTION_DESC.ValanceDrive)
    for cover, seconds in zip(covers, (60, 10), strict=True):
        for direction in TravelDirection:
            await cover.drive.set_travel_time(direction, seconds)
        await cover.apply_measurement(0, None)
    return covers


async def test_valance_command_sends_the_running_awning_drive_again(
    awning: tuple[Cover, Cover], gateway: FakeGateway, clock: Clock
) -> None:
    """Assumed: the hub runs only the last command of the destination."""
    awning_cover, valance = awning
    await awning_cover.close()
    clock.at(5)

    await valance.close()

    assert commands(gateway) == [
        [awning_drive(AWNING_ID, 100)],
        [awning_drive(VALANCE_ID, 100), awning_drive(AWNING_ID, 100)],
    ]
    assert awning_cover.model.is_closing
    assert awning_cover.model.percentage_int == 8


async def test_awning_command_after_the_valance_drive_is_sent_alone(
    awning: tuple[Cover, Cover], gateway: FakeGateway, clock: Clock
) -> None:
    awning_cover, valance = awning
    await valance.close()
    clock.at(11)

    await awning_cover.close()

    assert commands(gateway)[-1] == [awning_drive(AWNING_ID, 100)]


async def test_stop_of_the_valance_stops_the_awning(
    awning: tuple[Cover, Cover], clock: Clock, tmp_path: Path
) -> None:
    """Assumed: the stop of the destination stops both drives."""
    awning_cover, valance = awning
    await awning_cover.close()
    clock.at(3)
    await valance.close()
    clock.at(6)

    await valance.stop()
    clock.at(20)
    awning_cover.advance()

    assert not awning_cover.model.is_travelling
    assert awning_cover.model.drive_target is None
    assert stored_state(tmp_path, AWNING_DEST_ID) == {
        str(AWNING_ID): {"percentage": 10},
        str(VALANCE_ID): {"percentage": 30},
    }


async def test_stop_of_the_awning_soon_after_the_valance_stop_is_not_sent_again(
    awning: tuple[Cover, Cover], gateway: FakeGateway, clock: Clock
) -> None:
    """A command to either drive lets the next stop through."""
    awning_cover, valance = awning
    await awning_cover.close()
    clock.at(5)
    await valance.stop()
    clock.at(5.1)
    await awning_cover.stop()
    await valance.close()
    await awning_cover.stop()

    stop = {"destinationId": AWNING_DEST_ID, "actionId": AWNING_STOP_ID}
    assert commands(gateway) == [
        [awning_drive(AWNING_ID, 100)],
        [stop | {"parameters": {}}],
        [awning_drive(VALANCE_ID, 100)],
        [stop | {"parameters": {}}],
    ]
