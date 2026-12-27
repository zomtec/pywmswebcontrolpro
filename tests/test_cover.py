"""Tests of the cover commands that keep a drive and its rotation together."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientError

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_actionType,
)
from pywmswebcontrolpro.cover import Cover
from pywmswebcontrolpro.destination import FOLLOW_UP_DELAY, UNCONFIRMED_FOLLOW_UP_DELAY
from pywmswebcontrolpro.exceptions import WebControlProCommandError
from pywmswebcontrolpro.refresh import ERROR_RADIO_BUSY, RefreshResult
from pywmswebcontrolpro.settings import TravelDirection
from pywmswebcontrolpro.travel import Measurement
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


def status(dest_id: int, **values: dict[str, Any]) -> dict[str, Any]:
    """Return a status answer with values by action id, written as a_<id>."""
    return {
        "details": [
            {
                "destinationId": dest_id,
                "data": {
                    "productData": [
                        {"actionId": int(key.removeprefix("a_")), "value": value}
                        for key, value in values.items()
                    ]
                },
            }
        ]
    }


def slat_status(percentage: int, rotation: int) -> dict[str, Any]:
    """Return a status answer of the slat drive."""
    return status(
        SLAT_DEST_ID,
        **{
            f"a_{DRIVE_ID}": {"percentage": percentage},
            f"a_{ROTATE_ID}": {"rotation": rotation},
        },
    )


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
    # The drive turns the slats back to the rotation before it, not to 0.
    assert cover.model.pending_rotation == 75
    gateway.command_answer = {"status": 0}
    await cover.move(60)
    assert commands(gateway)[-1] == [drive(60)]


async def test_changed_drive_does_not_send_the_rotation_to_turn_back(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    """The motor turns the slats back by itself after drives without a rotation."""
    await cover.move(40)
    clock.at(10)

    await cover.move(60)

    assert commands(gateway)[-1] == [drive(60)]
    clock.at(100)
    cover.advance()
    assert cover.model.rotation == 75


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
    ("percentage", "sent"),
    [(0, 0), (0.5, 1), (2.5, 3), (50.5, 51), (99.5, 100), (100, 100)],
)
async def test_percentage_rounds_a_half_up(
    cover: Cover, gateway: FakeGateway, percentage: float, sent: int
) -> None:
    await cover.move(percentage, rotation=0)

    assert commands(gateway) == [[drive(sent), rotate(0)]]


@pytest.mark.parametrize(
    "percentage",
    [-1, -0.1, 100.1, 150, float("nan"), float("inf"), float("-inf")],
)
async def test_percentage_outside_the_range_is_refused(
    cover: Cover, gateway: FakeGateway, percentage: float
) -> None:
    before = cover.model.snapshot()

    with pytest.raises(ValueError, match="Percentage must be from 0 to 100"):
        await cover.move(percentage)

    assert not commands(gateway)
    assert cover.model.snapshot() == before
    assert cover.drive_target is None


ROUNDED_ROTATIONS = [
    (-127, -127),
    (-126.5, -126),
    (-3.5, -3),
    (-1.5, -1),
    (-0.5, 0),
    (0.5, 1),
    (2.5, 3),
    (126.5, 127),
    (127, 127),
    (200, 200),
]


@pytest.mark.parametrize(("rotation", "sent"), ROUNDED_ROTATIONS)
async def test_rotation_rounds_a_half_up(
    cover: Cover, gateway: FakeGateway, rotation: float, sent: int
) -> None:
    await cover.set_rotation(rotation)

    assert commands(gateway) == [[rotate(sent)]]


@pytest.mark.parametrize(("rotation", "sent"), ROUNDED_ROTATIONS)
async def test_rotation_of_a_move_rounds_a_half_up(
    cover: Cover, gateway: FakeGateway, rotation: float, sent: int
) -> None:
    await cover.move(70, rotation=rotation)

    assert commands(gateway) == [[drive(70), rotate(sent)]]


@pytest.mark.parametrize("rotation", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize(
    "command",
    [Cover.set_rotation, lambda cover, rotation: cover.move(70, rotation)],
    ids=["set_rotation", "move"],
)
async def test_rotation_that_is_no_number_is_refused(
    cover: Cover,
    gateway: FakeGateway,
    command: Callable[[Cover, float], Awaitable[float]],
    rotation: float,
) -> None:
    before = cover.model.snapshot()

    with pytest.raises(ValueError, match="Rotation must be a finite number"):
        await command(cover, rotation)

    assert not commands(gateway)
    assert cover.model.snapshot() == before
    assert cover.drive_target is None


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
    assert awning_cover.drive_target is None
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


async def test_refresh_takes_the_measurement_over(
    cover: Cover, control: WebControlPro, gateway: FakeGateway, tmp_path: Path
) -> None:
    gateway.status_answers.append(slat_status(42, 15))

    outcome = await control.dests[SLAT_DEST_ID].refresh()

    assert outcome.measurements == {DRIVE_ID: Measurement(True, True)}
    assert outcome.follow_up == FOLLOW_UP_DELAY
    assert (cover.model.percentage_int, cover.model.rotation) == (42, 15)
    assert stored_state(tmp_path, SLAT_DEST_ID) == {
        str(DRIVE_ID): {"percentage": 42, "rotation": 15}
    }


async def test_refresh_takes_the_measurement_over_without_a_cover(
    control: WebControlPro, gateway: FakeGateway, tmp_path: Path
) -> None:
    """The model and the file are current although no cover was asked for."""
    gateway.status_answers.append(status(DEST_ID, a_1={"percentage": 30}))

    outcome = await control.dests[DEST_ID].refresh()

    assert outcome.measurements == {1: Measurement(True, False)}
    assert outcome.follow_up is None
    assert stored_state(tmp_path, DEST_ID) == {"1": {"percentage": 30}}


@pytest.mark.parametrize(
    "values",
    [
        {f"a_{DRIVE_ID}": {"percentage": "unknown"}},
        {f"a_{DRIVE_ID}": {}},
        {f"a_{STOP_ID}": {}},
    ],
)
async def test_status_without_a_valid_value_has_no_measurement(
    cover: Cover,
    control: WebControlPro,
    gateway: FakeGateway,
    values: dict[str, Any],
) -> None:
    gateway.status_answers.append(status(SLAT_DEST_ID, **values))

    outcome = await control.dests[SLAT_DEST_ID].refresh()

    assert outcome.result is RefreshResult.OK
    assert outcome.measurements == {}
    assert outcome.follow_up is None
    assert cover.model.percentage_int == 100


async def test_measurement_during_a_drive_is_ignored(
    cover: Cover, clock: Clock
) -> None:
    await cover.move(40)
    clock.at(10)

    assert await cover.apply_measurement(80, 0) == Measurement(False, False)
    assert cover.drive_target == 40


async def test_deviation_is_asked_again_a_few_times(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    """A cover that keeps moving is asked again three times, then the series ends."""
    dest = control.dests[SLAT_DEST_ID]
    gateway.status_answers = [slat_status(p, 75) for p in (90, 80, 70, 60, 50, 50)]

    follow_ups = [(await dest.refresh()).follow_up for _ in range(6)]

    delay = FOLLOW_UP_DELAY
    assert follow_ups == [delay, delay, delay, None, delay, None]


@pytest.mark.parametrize("between", [STATUS_BUSY, slat_status(70, 75)])
async def test_failed_or_matching_status_ends_the_follow_ups(
    cover: Cover,
    control: WebControlPro,
    gateway: FakeGateway,
    between: dict[str, Any],
) -> None:
    """After three follow-ups the next deviation is asked again, the series restarted."""
    dest = control.dests[SLAT_DEST_ID]
    gateway.status_answers = [slat_status(p, 75) for p in (90, 80, 70)]
    gateway.status_answers += [between, slat_status(60, 75)]

    follow_ups = [(await dest.refresh()).follow_up for _ in range(5)]

    delay = FOLLOW_UP_DELAY
    assert follow_ups == [delay, delay, delay, None, delay]


async def test_command_starts_a_new_series_of_follow_ups(
    cover: Cover, control: WebControlPro, gateway: FakeGateway, clock: Clock
) -> None:
    dest = control.dests[SLAT_DEST_ID]
    gateway.status_answers = [slat_status(p, 75) for p in (90, 80, 70)]
    for _ in range(3):
        await dest.refresh()
    await cover.stop()
    gateway.status_answers.append(slat_status(60, 75))

    assert (await dest.refresh()).follow_up == FOLLOW_UP_DELAY


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(lambda cover: cover.stop(), id="stop"),
        pytest.param(lambda cover: cover.move(100), id="move"),
    ],
)
@pytest.mark.parametrize(
    "failure", [STATUS_BUSY, {}, ClientError()], ids=["busy", "empty", "error"]
)
async def test_missing_confirmation_is_asked_for_once_more(
    cover: Cover,
    control: WebControlPro,
    gateway: FakeGateway,
    command: Callable[[Cover], Awaitable[float]],
    clock: Clock,
    failure: dict[str, Any] | Exception,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(control, "_start_movement", lambda *_: None)
    dest = control.dests[SLAT_DEST_ID]
    gateway.status_answers = [failure] * 5

    before = (await dest.refresh()).follow_up
    await command(cover)
    first = [(await dest.refresh()).follow_up for _ in range(2)]
    clock.now += 5
    await command(cover)
    second = (await dest.refresh()).follow_up

    assert before is None
    assert first == [UNCONFIRMED_FOLLOW_UP_DELAY, None]
    assert second == UNCONFIRMED_FOLLOW_UP_DELAY


async def test_confirmed_command_is_not_asked_for_again(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    """A later failure belongs to a regular request."""
    dest = control.dests[SLAT_DEST_ID]
    await cover.stop()
    gateway.status_answers = [slat_status(100, 75), STATUS_BUSY]

    assert [(await dest.refresh()).follow_up for _ in range(2)] == [None, None]


async def test_status_requested_during_a_command_is_not_taken_over(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    """The answer can predate the command, the drive model keeps the command."""
    gateway.status_delay = gateway.command_delay = 0.01
    gateway.status_answers.append(slat_status(100, 75))

    outcome, _ = await asyncio.gather(
        control.dests[SLAT_DEST_ID].refresh(), cover.move(40)
    )

    assert outcome.outdated
    assert outcome.measurements == {}
    assert outcome.follow_up is None
    assert cover.drive_target == 40
    assert "percentage" not in cover.drive.values


async def test_status_waiting_while_a_command_is_sent_is_skipped(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    """The answer would come during the drive, the command plans its own request."""
    dest = control.dests[SLAT_DEST_ID]
    gateway.status_answers = [slat_status(100, 75), slat_status(100, 75)]
    await dest.refresh()
    control.request_spacing = 0.05

    first, joined, _ = await asyncio.gather(
        dest.refresh(), dest.refresh(), cover.move(40)
    )

    assert first.result is RefreshResult.SKIPPED
    assert joined is first
    assert gateway.status_requests == 1
    assert dest.stats.last_result is RefreshResult.OK
    assert cover.drive_target == 40


async def test_refresh_after_a_command_sends_its_own_request(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    """A refresh after the command does not join the request that is skipped."""
    dest = control.dests[SLAT_DEST_ID]
    gateway.status_answers = [slat_status(100, 75), slat_status(60, 75)]
    await dest.refresh()
    control.request_spacing = 0.05
    waiting = asyncio.create_task(dest.refresh())
    await asyncio.sleep(0)
    await cover.stop()

    outcome = await dest.refresh()

    assert (await waiting).result is RefreshResult.SKIPPED
    assert outcome.result is RefreshResult.OK
    assert not outcome.outdated
    assert gateway.status_requests == 2


async def test_awning_and_valance_share_the_follow_ups(
    awning: tuple[Cover, Cover], control: WebControlPro, gateway: FakeGateway
) -> None:
    """One status answers for both drives, they are asked again together."""
    values = {
        f"a_{AWNING_ID}": {"percentage": 50},
        f"a_{VALANCE_ID}": {"percentage": 20},
    }
    gateway.status_answers = [status(AWNING_DEST_ID, **values)] * 4

    outcomes = [await control.dests[AWNING_DEST_ID].refresh() for _ in range(2)]

    assert outcomes[0].measurements == {
        AWNING_ID: Measurement(True, True),
        VALANCE_ID: Measurement(True, True),
    }
    assert [o.follow_up for o in outcomes] == [FOLLOW_UP_DELAY, None]


async def set_turn_times(cover: Cover, seconds: float) -> None:
    """Set the turn time of the slats in both directions."""
    assert cover.rotation is not None
    for direction in TravelDirection:
        await cover.rotation.set_turn_time(direction, seconds)


@pytest.mark.parametrize(
    ("travel_time", "later", "expected"),
    [
        (TRAVEL_TIME, 10.0, [drive(60), rotate(0)]),
        (TRAVEL_TIME, 16.0 + 0.4, [drive(60), rotate(0)]),
        (TRAVEL_TIME, 16.0 + 0.6, [rotate(0)]),
        (0, 0.4, [drive(60), rotate(0)]),
        (0, 0.6, [rotate(0)]),
    ],
)
async def test_drive_counts_as_running_within_the_combine_window(
    cover: Cover,
    gateway: FakeGateway,
    clock: Clock,
    travel_time: float,
    later: float,
    expected: list[dict[str, Any]],
) -> None:
    """A rotation goes with a drive until COMBINE_WINDOW after its end."""
    for direction in TravelDirection:
        await cover.drive.set_travel_time(direction, travel_time)
    await cover.move(60)
    clock.at(later)

    await cover.set_rotation(0)

    assert commands(gateway)[-1] == expected


@pytest.mark.parametrize(
    "command",
    [Cover.stop, lambda cover: cover.set_rotation(45)],
    ids=["stop", "rotation"],
)
async def test_stop_and_rotation_end_the_running_drive(
    cover: Cover, clock: Clock, command: Callable[[Cover], Awaitable[float]]
) -> None:
    """After a stop or a rotation alone no drive is taken along any more."""
    await cover.move(40, rotation=0)
    clock.at(100)
    assert cover.drive_target == 40

    await command(cover)

    assert cover.drive_target is None


@pytest.mark.parametrize(
    ("turn_time", "later", "expected"),
    [
        (0, 0.4, [drive(40), rotate(45)]),
        (0, 0.6, [drive(40)]),
        (1.5, 0.3 + 0.4, [drive(40), rotate(45)]),
        (1.5, 0.3 + 0.6, [drive(40)]),
    ],
)
async def test_rotation_is_repeated_while_it_runs_and_within_the_window(
    cover: Cover,
    gateway: FakeGateway,
    clock: Clock,
    turn_time: float,
    later: float,
    expected: list[dict[str, Any]],
) -> None:
    """A drive repeats a rotation until COMBINE_WINDOW after the end of its turn."""
    await set_turn_times(cover, turn_time)
    # From 75 to 45 is a fifth of the range, the turn takes turn_time / 5.
    await cover.set_rotation(45)
    clock.at(later)

    await cover.move(40)

    assert commands(gateway)[-1] == expected


@pytest.mark.parametrize(
    ("later", "expected"),
    [(0.75 + 0.4, [drive(100), rotate(30)]), (0.75 + 0.6, [rotate(30)])],
)
async def test_turn_at_the_drive_target_counts_as_running_drive(
    cover: Cover,
    gateway: FakeGateway,
    clock: Clock,
    later: float,
    expected: list[dict[str, Any]],
) -> None:
    """A drive to the current percentage with a rotation runs while the slats turn."""
    await set_turn_times(cover, 1.5)
    await cover.move(100, rotation=0)
    clock.at(later)

    await cover.set_rotation(30)

    assert commands(gateway)[-1] == expected


async def test_every_drive_has_its_cover_from_the_start(
    control: WebControlPro,
) -> None:
    """The covers exist for all drives, read-only and by drive action id."""
    dest = control.dests[AWNING_DEST_ID]

    assert set(dest.covers) == {AWNING_ID, VALANCE_ID}
    assert dest.covers[VALANCE_ID] is dest.cover(ACTION_DESC.ValanceDrive)
    with pytest.raises(TypeError):
        dest.covers[AWNING_STOP_ID] = dest.covers[AWNING_ID]  # type: ignore[index]


async def test_action_that_is_no_drive_has_no_cover(control: WebControlPro) -> None:
    """A stop or a rotation action moves no cover of its own."""
    with pytest.raises(NotImplementedError, match="is no drive"):
        control.dests[AWNING_DEST_ID].cover(ACTION_DESC.ManualCommand)
