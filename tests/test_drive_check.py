"""Tests that a drive that was not executed is noticed and counted."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_drivingCause,
)
from pywmswebcontrolpro.cover import Cover
from pywmswebcontrolpro.drive_check import DriveCheck, PendingDrive
from pywmswebcontrolpro.exceptions import WebControlProError
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import DEST_ID, STATUS_BUSY, FakeGateway, status_ok
from .test_cover import CONFIG, SLAT_DEST_ID, Clock, commands, slat_status

SCENE_ID = 5


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Return the clock of the covers."""
    clock = Clock()
    monkeypatch.setattr("pywmswebcontrolpro.cover.monotonic", clock)
    return clock


@pytest.fixture
async def control(
    make_control: Callable[..., WebControlPro], gateway: FakeGateway
) -> WebControlPro:
    """Return a client whose status requests do not wait for a drive."""
    gateway.config = {**CONFIG, "scenes": [{"id": SCENE_ID, "names": ["Evening"]}]}
    control = make_control()
    await control.refresh()
    control._start_movement = lambda *_: None
    return control


@pytest.fixture
async def cover(control: WebControlPro, clock: Clock) -> Cover:
    """Return a slat drive without travel times, measured open at -75 degrees."""
    cover = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)
    await cover.apply_measurement(0, -75)
    return cover


async def measure(cover: Cover, gateway: FakeGateway, status: dict[str, Any]) -> None:
    """Answer the next status request of the cover."""
    gateway.status_answers = [status]
    await cover._dest.refresh()


def counts(cover: Cover) -> tuple[int, int, int]:
    """Return the reached, missed and other drives."""
    stats = cover.drive_stats
    return stats.reached, stats.missed, stats.other


@pytest.mark.parametrize(
    ("percentage", "rotation", "expected"),
    [
        pytest.param(100, 75, (1, 0, 0), id="target"),
        pytest.param(98, 75, (1, 0, 0), id="target within the tolerance"),
        pytest.param(0, -75, (0, 1, 0), id="not moved"),
        pytest.param(0.5, -75, (0, 1, 0), id="rounded"),
        pytest.param(1, -75, (0, 0, 1), id="moved a little"),
        pytest.param(0, -74, (0, 0, 1), id="only the slats turned"),
        pytest.param(50, 75, (0, 0, 1), id="stopped on the way"),
    ],
)
async def test_result_of_a_drive(
    cover: Cover,
    gateway: FakeGateway,
    percentage: float,
    rotation: int,
    expected: tuple[int, int, int],
) -> None:
    await cover.move(100)
    await measure(cover, gateway, slat_status(percentage, rotation))

    assert counts(cover) == expected


async def test_missed_drive_is_logged_and_listed_but_not_sent_again(
    cover: Cover, gateway: FakeGateway, caplog: pytest.LogCaptureFixture
) -> None:
    await cover.move(100)
    sent = len(commands(gateway))
    status = slat_status(0, -75)
    status["details"][0]["data"]["drivingCause"] = 3
    await measure(cover, gateway, status)

    (missed,) = cover.drive_stats.missed_drives
    assert (missed.start, missed.target, missed.measured) == (0, 100, 0)
    assert missed.driving_cause is WMS_WebControl_pro_API_drivingCause.Wind
    assert missed.later is None
    warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "did not drive from 0" in warnings[0]
    assert len(commands(gateway)) == sent
    drives = cover.diag()["drives"]
    assert drives["missed"] == 1
    assert drives["missed_drives"][0]["driving_cause"] == "Wind"


async def test_later_measurement_shows_a_late_drive(
    cover: Cover, gateway: FakeGateway
) -> None:
    await cover.move(100)
    await measure(cover, gateway, slat_status(0, -75))
    await measure(cover, gateway, slat_status(100, 75))
    await measure(cover, gateway, slat_status(40, 75))

    assert counts(cover) == (0, 1, 0)
    assert cover.drive_stats.missed_drives[0].later == 100


async def test_missing_confirmation_leaves_the_check_open(
    cover: Cover, gateway: FakeGateway
) -> None:
    await cover.move(100)
    await measure(cover, gateway, STATUS_BUSY)
    assert counts(cover) == (0, 0, 0)

    await measure(cover, gateway, slat_status(0, -75))
    assert counts(cover) == (0, 1, 0)


async def test_same_drive_with_a_rotation_stays_one_drive(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    """A Home Assistant scene sends the position and then the tilt."""
    await cover.move(100)
    await cover.set_rotation(10)
    clock.now += 10
    await measure(cover, gateway, slat_status(0, -75))

    assert counts(cover) == (0, 1, 0)


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(lambda cover: cover.stop(), id="stop"),
        pytest.param(lambda cover: cover.move(50), id="other target"),
        pytest.param(
            lambda cover: cover._dest._control.scenes[SCENE_ID].execute(), id="scene"
        ),
    ],
)
async def test_command_after_the_drive_ends_the_check(
    cover: Cover, gateway: FakeGateway, command: Callable[[Cover], Awaitable[float]]
) -> None:
    await cover.move(100)
    await command(cover)
    await measure(cover, gateway, slat_status(0, -75))

    assert counts(cover) == (0, 0, 0)


async def test_rejected_drive_is_not_checked(
    cover: Cover, gateway: FakeGateway
) -> None:
    gateway.command_answer = {"status": 1, "errors": [1]}
    with pytest.raises(WebControlProError):
        await cover.move(100)
    await measure(cover, gateway, slat_status(0, -75))

    assert counts(cover) == (0, 0, 0)


async def test_short_drive_is_not_checked(cover: Cover, gateway: FakeGateway) -> None:
    await cover.move(9)
    await measure(cover, gateway, slat_status(0, -75))

    assert counts(cover) == (0, 0, 0)


async def test_drive_from_a_calculated_position_is_not_checked(
    cover: Cover, gateway: FakeGateway
) -> None:
    await cover.move(100)
    await cover.move(0)
    await measure(cover, gateway, slat_status(100, 75))

    assert counts(cover) == (0, 0, 0)


async def test_late_status_is_not_compared(
    cover: Cover, gateway: FakeGateway, clock: Clock
) -> None:
    await cover.move(100)
    clock.now += 301
    await measure(cover, gateway, slat_status(0, -75))

    assert counts(cover) == (0, 0, 0)


async def test_unknown_rotation_is_not_counted_as_missed(
    cover: Cover, gateway: FakeGateway
) -> None:
    status = slat_status(0, -75)
    products = status["details"][0]["data"]["productData"]
    status["details"][0]["data"]["productData"] = products[:1]
    await cover.move(100)
    await measure(cover, gateway, status)

    assert counts(cover) == (0, 0, 1)


@pytest.mark.usefixtures("clock")
async def test_cover_without_slats(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    shutter = control.dests[DEST_ID].cover(ACTION_DESC.RollerShutterBlindDrive)
    await shutter.apply_measurement(0, None)
    await shutter.move(100)
    await measure(shutter, gateway, status_ok(0))

    assert counts(shutter) == (0, 1, 0)


def test_only_the_last_missed_drives_are_kept() -> None:
    check = DriveCheck(has_slats=False)
    for start in range(25):
        check.start(PendingDrive(start, None, 100, 0))
        check.measured(start, None, 3, None, 1)

    drives = check.stats.missed_drives
    assert check.stats.missed == 25
    assert [drive.start for drive in drives] == list(range(5, 25))
