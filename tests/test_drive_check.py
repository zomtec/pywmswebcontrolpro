"""Tests that a drive that was not executed is noticed and counted."""

import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_drivingCause,
)
from pywmswebcontrolpro.cover import Cover
from pywmswebcontrolpro.drive_check import (
    DRIVE_STATS_WINDOW,
    DriveCheck,
    PendingDrive,
)
from pywmswebcontrolpro.exceptions import WebControlProError
from pywmswebcontrolpro.store import DRIVES_FILE
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import DEST_ID, STATUS_BUSY, FakeGateway, status_ok
from .test_cover import CONFIG, SLAT_DEST_ID, Clock, commands, slat_status

SCENE_ID = 5
WINDOW = DRIVE_STATS_WINDOW.total_seconds()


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


@pytest.fixture
def start_control(
    make_control: Callable[..., WebControlPro], gateway: FakeGateway, tmp_path: Path
) -> Callable[[], Awaitable[WebControlPro]]:
    """Return a function that starts a client with the same stored data."""
    gateway.config = CONFIG

    async def start() -> WebControlPro:
        control = make_control(persist=str(tmp_path))
        await control.refresh()
        control._start_movement = lambda *_: None
        return control

    return start


@pytest.fixture
def wall_clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Return the Unix time that the drives are counted with."""
    wall_clock = Clock()
    wall_clock.now = 1_800_000_000.0
    monkeypatch.setattr("pywmswebcontrolpro.drive_check.time", wall_clock)
    return wall_clock


async def drive(cover: Cover, gateway: FakeGateway, percentage: float) -> None:
    """Close the open cover and answer with the given percentage."""
    await cover.apply_measurement(0, -75)
    await cover.move(100)
    await measure(cover, gateway, slat_status(percentage, -75))


@pytest.mark.usefixtures("clock")
async def test_drives_are_counted_on_after_a_restart(
    start_control: Callable[[], Awaitable[WebControlPro]], gateway: FakeGateway
) -> None:
    control = await start_control()
    cover = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)
    for percentage in (100, 50, 0):
        await drive(cover, gateway, percentage)
    await measure(cover, gateway, slat_status(100, 75))

    control = await start_control()
    restarted = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)

    assert counts(restarted) == (1, 1, 1)
    assert restarted.drive_stats == cover.drive_stats
    assert restarted.drive_stats.missed_drives[0].later == 100

    await drive(restarted, gateway, 0)

    assert counts(restarted) == (1, 2, 1)
    assert len(restarted.drive_stats.missed_drives) == 2


@pytest.mark.usefixtures("clock")
async def test_only_a_checked_drive_writes_the_drives(
    start_control: Callable[[], Awaitable[WebControlPro]],
    gateway: FakeGateway,
    tmp_path: Path,
) -> None:
    control = await start_control()
    cover = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)
    path = tmp_path / str(SLAT_DEST_ID) / DRIVES_FILE

    await measure(cover, gateway, slat_status(0, -75))
    assert not path.exists()

    await drive(cover, gateway, 100)
    path.unlink()
    await measure(cover, gateway, slat_status(100, 75))
    assert not path.exists()


@pytest.mark.parametrize(
    ("later", "expected"),
    [
        pytest.param(WINDOW - 1, (0, 1, 0), id="within the window"),
        pytest.param(WINDOW + 1, (0, 0, 0), id="too old"),
        pytest.param(-1, (0, 0, 0), id="clock set back"),
    ],
)
@pytest.mark.usefixtures("clock")
async def test_only_drives_within_the_window_count(
    start_control: Callable[[], Awaitable[WebControlPro]],
    gateway: FakeGateway,
    wall_clock: Clock,
    later: float,
    expected: tuple[int, int, int],
) -> None:
    """They drop out without another drive, also during a downtime."""
    control = await start_control()
    cover = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)
    await drive(cover, gateway, 0)

    wall_clock.now += later
    control = await start_control()
    restarted = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)

    for counted in (cover, restarted):
        assert counts(counted) == expected
        assert len(counted.drive_stats.missed_drives) == expected[1]


@pytest.mark.usefixtures("clock")
async def test_old_drives_are_removed_from_the_file(
    start_control: Callable[[], Awaitable[WebControlPro]],
    gateway: FakeGateway,
    wall_clock: Clock,
    tmp_path: Path,
) -> None:
    control = await start_control()
    cover = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)
    await drive(cover, gateway, 0)
    wall_clock.now += WINDOW + 1
    await drive(cover, gateway, 100)

    data = json.loads((tmp_path / str(SLAT_DEST_ID) / DRIVES_FILE).read_text())
    assert data["actions"][str(cover.drive.id)] == {
        "results": [[int(wall_clock.now), "reached"]],
        "missed_drives": [],
    }


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({"results": []}, id="no missed drives"),
        pytest.param({"results": [1], "missed_drives": []}, id="no pair"),
        pytest.param(
            {"results": [[time.time(), "lost"]], "missed_drives": []},
            id="unknown result",
        ),
        pytest.param({"results": [], "missed_drives": [{}]}, id="empty drive"),
    ],
)
async def test_unusable_stored_drives_are_ignored(
    start_control: Callable[[], Awaitable[WebControlPro]],
    tmp_path: Path,
    entry: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    control = await start_control()
    drive_id = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive).drive.id
    path = tmp_path / str(SLAT_DEST_ID) / DRIVES_FILE
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"version": 1, "actions": {str(drive_id): entry}}))

    control = await start_control()

    cover = control.dests[SLAT_DEST_ID].cover(ACTION_DESC.SlatDrive)
    assert counts(cover) == (0, 0, 0)
    assert "ignoring unusable stored drives" in caplog.text
