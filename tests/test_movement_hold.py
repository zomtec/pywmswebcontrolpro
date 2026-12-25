"""Tests that no status is requested from any device while a drive moves."""

import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic

import pytest

from pywmswebcontrolpro.const import WMS_WebControl_pro_API_actionDescription
from pywmswebcontrolpro.cover import Cover
from pywmswebcontrolpro.refresh import RefreshOutcome, RefreshResult
from pywmswebcontrolpro.scene import Scene
from pywmswebcontrolpro.settings import TravelDirection
from pywmswebcontrolpro.travel import TravelSettings
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import DEST_ID, STATUS_BUSY, FakeGateway, status_ok
from .test_cover import CONFIG, ROTATION_ONLY_DEST_ID, SLAT_DEST_ID, slat_status

SCENE_ID = 5


@pytest.fixture
async def control(
    make_control: Callable[..., WebControlPro], gateway: FakeGateway
) -> WebControlPro:
    """Return a client with a slat drive, other destinations and a scene."""
    gateway.config = {**CONFIG, "scenes": [{"id": SCENE_ID, "names": ["Evening"]}]}
    control = make_control()
    await control.refresh()
    return control


@pytest.fixture
async def cover(control: WebControlPro) -> Cover:
    """Return the open slat drive, a full drive takes 0.2 seconds."""
    cover = control.dests[SLAT_DEST_ID].cover(
        WMS_WebControl_pro_API_actionDescription.SlatDrive
    )
    for direction in TravelDirection:
        await cover.drive.set_travel_time(direction, 0.2)
        await cover.rotation.set_turn_time(direction, 0)
    cover.model.settings = TravelSettings(settle_after_travel=0)
    await cover.apply_measurement(0, -75)
    return cover


async def start_refresh(
    control: WebControlPro, dest_id: int
) -> asyncio.Task[RefreshOutcome]:
    """Return a running refresh that had the time to send its request."""
    task = asyncio.create_task(control.dests[dest_id].refresh())
    await asyncio.sleep(0.05)
    return task


@pytest.mark.parametrize("dest_id", [DEST_ID, SLAT_DEST_ID])
async def test_status_waits_for_the_end_of_a_drive(
    cover: Cover, control: WebControlPro, gateway: FakeGateway, dest_id: int
) -> None:
    gateway.status_answers = [{"details": []}]
    started = monotonic()

    delay = await cover.move(100)
    await control.dests[dest_id].refresh()

    assert delay == pytest.approx(0.2)
    assert monotonic() - started >= delay
    assert gateway.status_requests == 1


async def test_status_waits_for_the_last_of_several_drives(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    """A drive that starts while the status waits holds it back longer."""
    gateway.status_answers = [{"details": []}]
    shutter = control.dests[DEST_ID].cover(
        WMS_WebControl_pro_API_actionDescription.RollerShutterBlindDrive
    )
    await shutter.drive.set_travel_time(TravelDirection.CLOSE, 0.4)
    shutter.model.settings = TravelSettings(settle_after_travel=0)
    await shutter.apply_measurement(0, None)
    await cover.move(100)
    refresh = await start_refresh(control, ROTATION_ONLY_DEST_ID)
    started = monotonic()

    delay = await shutter.move(100)
    await refresh

    assert monotonic() - started >= delay == pytest.approx(0.4)


async def test_stop_ends_the_wait(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    await cover.drive.set_travel_time(TravelDirection.CLOSE, 100)
    await cover.move(100)
    gateway.status_answers = [status_ok()]
    refresh = await start_refresh(control, DEST_ID)
    assert gateway.status_requests == 0

    await cover.stop()

    assert (await asyncio.wait_for(refresh, 1)).result is RefreshResult.OK


async def test_stop_of_one_drive_leaves_the_wait_for_another(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    shutter = control.dests[DEST_ID].cover(
        WMS_WebControl_pro_API_actionDescription.RollerShutterBlindDrive
    )
    await shutter.move(50)
    await cover.move(100)
    refresh = await start_refresh(control, DEST_ID)

    await cover.stop()
    await asyncio.sleep(0.05)

    assert not refresh.done()
    assert gateway.status_requests == 0
    refresh.cancel()


async def test_command_goes_out_while_a_status_waits(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    """A second command skips the waiting status of its destination at once."""
    await cover.drive.set_travel_time(TravelDirection.CLOSE, 100)
    await cover.move(100)
    refresh = await start_refresh(control, SLAT_DEST_ID)

    await asyncio.wait_for(cover.move(50), 1)

    assert (await asyncio.wait_for(refresh, 1)).result is RefreshResult.SKIPPED
    assert gateway.status_requests == 0


async def run_scene(control: WebControlPro) -> None:
    scene: Scene = control.scenes[SCENE_ID]
    await scene.execute()


async def turn_slats(control: WebControlPro) -> None:
    await control.dests[ROTATION_ONLY_DEST_ID].slat_rotation().set_rotation(10)


async def drive_without_travel_time(control: WebControlPro) -> None:
    shutter = control.dests[DEST_ID].cover(
        WMS_WebControl_pro_API_actionDescription.RollerShutterBlindDrive
    )
    await shutter.move(50)


@pytest.mark.parametrize("command", [run_scene, turn_slats, drive_without_travel_time])
async def test_movements_of_unknown_duration_hold_the_status_back(
    control: WebControlPro,
    gateway: FakeGateway,
    command: Callable[[WebControlPro], Awaitable[None]],
) -> None:
    """The status waits for the delay that the command returns."""
    await command(control)
    refresh = await start_refresh(control, SLAT_DEST_ID)

    assert not refresh.done()
    assert gateway.status_requests == 0
    refresh.cancel()


async def test_configuration_is_read_while_a_drive_moves(
    cover: Cover, control: WebControlPro
) -> None:
    """The hub answers it without the radio."""
    await cover.drive.set_travel_time(TravelDirection.CLOSE, 100)
    await cover.move(100)

    await asyncio.wait_for(control.refresh(), 1)


async def test_drive_during_a_busy_answer_holds_the_web_interface_back(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.status_answers = [STATUS_BUSY]
    gateway.status_gate = asyncio.Event()
    refresh = await start_refresh(control, SLAT_DEST_ID)
    move = asyncio.create_task(cover.move(100))
    await asyncio.sleep(0)

    gateway.status_gate.set()
    await move

    assert (await refresh).result is RefreshResult.BUSY
    assert gateway.web_status_requests == []


async def test_status_after_the_drive_is_taken_over(
    cover: Cover, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.status_answers = [slat_status(100, 75)]
    await cover.move(100)

    outcome = await control.dests[SLAT_DEST_ID].refresh()

    assert outcome.result is RefreshResult.OK
    assert outcome.follow_up is None
    assert cover.model.percentage == 100
