"""Tests of the status over the web interface after a radio busy answer."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientError

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_drivingCause,
)
from pywmswebcontrolpro.destination import Destination
from pywmswebcontrolpro.refresh import RefreshResult
from pywmswebcontrolpro.store import WEB_INTERFACE_FILE
from pywmswebcontrolpro.web_interface import MAX_FAILURES
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import (
    CONFIG as SHUTTER_CONFIG,
    DEST_ID,
    STATUS_BUSY,
    FakeGateway,
    WebBody,
    mask_script,
    stored_settings,
)
from .test_cover import (
    CONFIG,
    DRIVE_ID,
    ROTATE_ID,
    ROTATION_ONLY_DEST_ID,
    SLAT_DEST_ID,
    slat_status,
)

SLAT_ROTATE = WMS_WebControl_pro_API_actionDescription.SlatRotate
FIRST_SERIAL = 1000
CHANNEL_SIZE = 188
DEVICE_SIZE = 64
ROTATION_MIN_AT = 19
ROTATION_MAX_AT = 20
# The drive stands at 42.5 % with a rotation of -20.
HALF_CLOSED = bytes([85, 107, 255, 255, 0, 0, 0])
CLOSED = bytes([200, 202, 255, 255, 0, 0, 0])
OPEN = bytes([0, 52, 255, 255, 0, 0, 0])
NO_VALUES = bytes([255] * 4 + [0] * 3)
SILENT_DRIVE = 65544
RADIO_BUSY = 65545


def device_table(rotation_ranges: dict[int, tuple[int, int]] | None = None) -> bytes:
    """Return the device list with ascending serial numbers.

    rotation_ranges has the raw rotation limits of single devices.
    """
    table = bytearray()
    for number in range(200):
        device = bytearray((FIRST_SERIAL + number).to_bytes(4, "little"))
        device += bytes(DEVICE_SIZE - len(device))
        raw = (rotation_ranges or {}).get(number, (255, 255))
        device[ROTATION_MIN_AT], device[ROTATION_MAX_AT] = raw
        table += device
    return bytes(table)


def channel_table(channels: dict[int, tuple[str, set[int]]]) -> bytes:
    """Return the channel list with the names and the devices by channel number."""
    table = bytearray(300 * CHANNEL_SIZE)
    for number, (name, devices) in channels.items():
        members = sum(1 << device for device in devices).to_bytes(25, "little")
        entry = members + bytes(3) + name.encode("latin-1").ljust(160, b"\0")
        table[number * CHANNEL_SIZE : (number + 1) * CHANNEL_SIZE] = entry
    return bytes(table)


CHANNELS = {
    0: ("Blind", {9, 12}),
    2: ("Shutter", {3}),
    3: ("Roof", {4}),
    250: ("Awning", {199}),
}


@pytest.fixture
async def control(
    make_control: Callable[..., WebControlPro], gateway: FakeGateway
) -> WebControlPro:
    """Return a client of a hub with a web interface, every status is radio busy."""
    gateway.config = CONFIG
    gateway.web_tables = {42: device_table(), 50: channel_table(CHANNELS)}
    gateway.status_answers = [STATUS_BUSY] * 20
    control = make_control()
    await control.refresh()
    return control


@pytest.fixture
def blind(control: WebControlPro) -> Destination:
    """Return the slat drive."""
    return control.dests[SLAT_DEST_ID]


async def test_busy_status_comes_over_the_web_interface(
    blind: Destination, gateway: FakeGateway
) -> None:
    gateway.web_answers = [HALF_CLOSED]
    cover = blind.cover(WMS_WebControl_pro_API_actionDescription.SlatDrive)

    outcome = await blind.refresh()

    assert outcome.result is RefreshResult.OK
    assert outcome.values == {
        DRIVE_ID: {"percentage": 42.5},
        ROTATE_ID: {"rotation": -20},
    }
    assert (cover.model.percentage, cover.model.rotation) == (42.5, -20)
    # The first of the two drives of the destination, only read.
    assert gateway.web_status_requests == [FIRST_SERIAL + 9]
    assert {message["action"] for message in gateway.web_requests} == {"mb8Read"}
    assert (blind.stats.ok, blind.stats.busy) == (1, 0)
    assert blind.stats.web_interface == 1
    assert blind.stats.last_duration is not None


async def test_web_interface_keeps_what_it_does_not_know(
    blind: Destination, gateway: FakeGateway
) -> None:
    """The driving cause and the faults only come from the API."""
    known = slat_status(40, 0)
    known["details"][0]["data"] |= {"drivingCause": 1, "blocking": True}
    gateway.status_answers = [known, STATUS_BUSY]
    gateway.web_answers = [CLOSED]

    await blind.refresh()
    await blind.refresh()

    assert blind.stats.web_interface == 1
    assert blind.drivingCause is WMS_WebControl_pro_API_drivingCause(1)
    assert blind.blocking is True
    assert blind.status == known


async def test_answered_status_does_not_use_the_web_interface(
    blind: Destination, gateway: FakeGateway
) -> None:
    gateway.status_answers = [slat_status(40, 0)]

    await blind.refresh()

    assert gateway.web_requests == []
    assert blind.stats.web_interface == 0


async def test_drives_are_only_looked_up_once(
    blind: Destination, gateway: FakeGateway
) -> None:
    gateway.web_answers = [OPEN, CLOSED]

    await blind.refresh()
    looked_up = len(gateway.web_requests)
    outcome = await blind.refresh()

    assert outcome.values[DRIVE_ID] == {"percentage": 100}
    assert len(gateway.web_requests) == looked_up + 1


async def test_changed_destinations_are_looked_up_again(
    blind: Destination, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.web_answers = [OPEN, OPEN]
    await blind.refresh()
    gateway.config = {**CONFIG, "destinations": CONFIG["destinations"][:1]}
    gateway.web_tables[50] = channel_table({0: ("Blind", {20})})
    await control.refresh()

    await blind.refresh()

    assert gateway.web_status_requests == [FIRST_SERIAL + 9, FIRST_SERIAL + 20]


async def test_replaced_drive_is_found_after_it_was_silent(
    blind: Destination, gateway: FakeGateway
) -> None:
    gateway.web_answers = [OPEN, SILENT_DRIVE, OPEN]
    await blind.refresh()
    gateway.web_tables[50] = channel_table({**CHANNELS, 0: ("Blind", {20})})

    results = [(await blind.refresh()).result for _ in range(2)]

    assert results == [RefreshResult.BUSY, RefreshResult.OK]
    assert gateway.web_status_requests[-1] == FIRST_SERIAL + 20


async def test_only_slat_drives_use_the_web_interface(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    outcome = await control.dests[DEST_ID].refresh()

    assert outcome.result is RefreshResult.BUSY
    assert gateway.web_requests == []


async def test_web_interface_is_off_by_default(gateway: FakeGateway) -> None:
    gateway.config = CONFIG
    gateway.status_answers = [STATUS_BUSY]
    control = WebControlPro("gateway", gateway)  # type: ignore[arg-type]  # fake session
    await control.refresh()

    outcome = await control.dests[SLAT_DEST_ID].refresh()

    assert outcome.result is RefreshResult.BUSY
    assert gateway.web_requests == []
    assert control.web_interface_problem is None
    assert control.diag()["web_interface"] is None


async def test_retries_come_before_the_web_interface(
    blind: Destination, gateway: FakeGateway
) -> None:
    gateway.web_answers = [OPEN]

    outcome = await blind.refresh(retries=2)

    assert outcome.result is RefreshResult.OK
    assert gateway.status_requests == 3
    assert len(gateway.web_status_requests) == 1


async def test_drive_without_values_stays_busy(
    blind: Destination, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.web_answers = [NO_VALUES]

    outcome = await blind.refresh()

    assert outcome.result is RefreshResult.BUSY
    assert blind.stats.web_interface == 0
    assert control.web_interface_problem is None


@pytest.mark.parametrize("code", [SILENT_DRIVE, RADIO_BUSY])
async def test_silent_drive_is_no_problem_of_the_web_interface(
    blind: Destination, control: WebControlPro, gateway: FakeGateway, code: int
) -> None:
    gateway.web_answers = [code] * (MAX_FAILURES + 1)

    results = {(await blind.refresh()).result for _ in range(MAX_FAILURES + 1)}

    assert results == {RefreshResult.BUSY}
    assert control.web_interface_problem is None


@pytest.mark.parametrize(
    "answer",
    [
        4,
        65559,
        ClientError("400"),
        TimeoutError(),
        WebBody(b"<html></html>"),
        WebBody(b"[]"),
        WebBody(b'{"status": null}'),
        WebBody(b'{"status": 0}'),
        WebBody(b'{"status": 0, "response": {"data": "?"}}'),
        WebBody(b'{"status": 0, "response": {"eui": 1, "block": 1, "data": ""}}'),
        b"short",
    ],
    ids=str,
)
async def test_repeated_rejection_is_a_problem_until_it_works_again(
    blind: Destination,
    control: WebControlPro,
    gateway: FakeGateway,
    caplog: pytest.LogCaptureFixture,
    answer: Any,
) -> None:
    caplog.set_level(logging.WARNING)
    gateway.web_answers = [answer] * MAX_FAILURES + [OPEN]

    problems = []
    for _ in range(MAX_FAILURES):
        assert (await blind.refresh()).result is RefreshResult.BUSY
        problems.append(control.web_interface_problem)

    assert problems[:-1] == [None] * (MAX_FAILURES - 1)
    assert problems[-1]
    assert control.diag()["web_interface"]["problem"] == problems[-1]
    assert "does not work any more" in caplog.text

    assert (await blind.refresh()).result is RefreshResult.OK
    assert control.web_interface_problem is None
    assert "works again" in caplog.text


@pytest.mark.parametrize(
    "tables",
    [
        {50: channel_table({**CHANNELS, 0: ("Other", {9})})},
        {50: channel_table({0: ("Blind", {9})})},
        {42: b"", 50: b""},
    ],
)
async def test_tables_that_do_not_match_are_never_used(
    blind: Destination,
    control: WebControlPro,
    gateway: FakeGateway,
    tables: dict[int, bytes],
) -> None:
    """A status of the wrong drive would be worse than none."""
    gateway.web_tables |= tables

    for _ in range(MAX_FAILURES):
        assert (await blind.refresh()).result is RefreshResult.BUSY

    assert gateway.web_status_requests == []
    assert control.web_interface_problem


async def test_unknown_serial_number_of_the_hub_is_a_problem(
    blind: Destination, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.web_info = {"response": {}}

    for _ in range(MAX_FAILURES):
        await blind.refresh()

    assert "info" in str(control.web_interface_problem)


@pytest.mark.parametrize("config", [{}, {"destinations": []}])
async def test_unreadable_configuration_is_no_problem_of_the_web_interface(
    blind: Destination,
    control: WebControlPro,
    gateway: FakeGateway,
    config: dict[str, Any],
) -> None:
    gateway.config = config
    gateway.web_tables[50] = channel_table({})

    results = {(await blind.refresh()).result for _ in range(MAX_FAILURES)}

    assert results == {RefreshResult.BUSY}
    assert control.web_interface_problem is None


async def test_cancelled_refresh_does_not_ask_the_web_interface(
    blind: Destination, gateway: FakeGateway
) -> None:
    gateway.status_gate = asyncio.Event()
    refresh = asyncio.create_task(blind.refresh())
    await asyncio.sleep(0)
    refresh.cancel()
    await asyncio.sleep(0)

    gateway.status_gate.set()

    with pytest.raises(asyncio.CancelledError):
        await refresh
    assert gateway.web_requests == []


async def test_requests_to_both_interfaces_take_turns(
    blind: Destination, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.status_delay = 0.01
    gateway.web_answers = [OPEN]

    await asyncio.gather(blind.refresh(), control.dests[DEST_ID].refresh())

    assert gateway.most_in_flight == 1


@pytest.mark.parametrize("spacing", [0.01, 0.2])
async def test_web_interface_comes_before_waiting_requests(
    control: WebControlPro,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
    spacing: float,
) -> None:
    """The next blind does not hold back the values of the one before."""
    monkeypatch.setattr("pywmswebcontrolpro.web_interface.WEB_INTERFACE_SPACING", 0.05)
    control.request_spacing = spacing
    gateway.status_delay = 0.01
    gateway.web_answers = [OPEN, OPEN]
    gateway.status_answers = [STATUS_BUSY] * 3
    blind = control.dests[SLAT_DEST_ID]
    await blind.refresh()
    sent_before = gateway.status_requests

    first = asyncio.create_task(blind.refresh())
    second = asyncio.create_task(control.dests[DEST_ID].refresh())
    outcome = await first

    assert outcome.result is RefreshResult.OK
    assert gateway.status_requests == sent_before + 1
    assert (await second).result is RefreshResult.BUSY
    assert gateway.most_in_flight == 1


NEW_MASK = bytes(range(250, 3, -3)) * 4


async def test_mask_is_read_once_from_the_web_page(
    blind: Destination, gateway: FakeGateway
) -> None:
    gateway.web_answers = [OPEN, OPEN]

    results = [(await blind.refresh()).result for _ in range(2)]

    assert results == [RefreshResult.OK] * 2
    assert gateway.web_downloads == ["", "a.js", "b.js"]


async def test_mask_across_two_parts_of_a_script_is_found(
    blind: Destination, gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pywmswebcontrolpro.web_interface._SCAN_SIZE", 300)
    gateway.web_answers = [OPEN]

    assert (await blind.refresh()).result is RefreshResult.OK


async def test_changed_mask_is_read_again(
    blind: Destination, control: WebControlPro, gateway: FakeGateway
) -> None:
    """A new firmware with another mask costs no status and is no problem."""
    gateway.web_answers = [OPEN, CLOSED]
    await blind.refresh()
    gateway.web_mask = NEW_MASK
    gateway.web_files["b.js"] = mask_script(NEW_MASK)

    outcome = await blind.refresh()

    assert outcome.values[DRIVE_ID] == {"percentage": 100}
    assert blind.stats.web_interface == 2
    assert gateway.web_downloads == ["", "a.js", "b.js"] * 2
    assert control.diag()["web_interface"]["failures"] == 0


async def test_rejection_with_a_fitting_mask_does_not_read_it_again(
    blind: Destination, gateway: FakeGateway
) -> None:
    gateway.web_answers = [4, 4]

    for _ in range(2):
        assert (await blind.refresh()).result is RefreshResult.BUSY

    assert gateway.web_downloads == ["", "a.js", "b.js"]
    assert len(gateway.web_status_requests) == 2


@pytest.mark.parametrize("known", [True, False])
async def test_mask_that_is_not_found_is_a_problem(
    blind: Destination, control: WebControlPro, gateway: FakeGateway, known: bool
) -> None:
    """The scripts of the same web page are searched only once."""
    gateway.web_answers = [OPEN] * 2
    gateway.web_mask = {True: gateway.web_mask, False: NEW_MASK}[known]
    await blind.refresh()
    gateway.web_mask = NEW_MASK
    gateway.web_downloads.clear()

    for _ in range(MAX_FAILURES):
        assert (await blind.refresh()).result is RefreshResult.BUSY

    assert "key" in str(control.web_interface_problem)
    assert gateway.web_downloads.count("b.js") == known

    gateway.web_files[""] = b'<script src="/new.js"></script>'
    gateway.web_files["new.js"] = mask_script(NEW_MASK)
    assert (await blind.refresh()).result is RefreshResult.OK
    assert control.web_interface_problem is None


async def test_failed_download_is_repeated(
    blind: Destination, gateway: FakeGateway
) -> None:
    script = gateway.web_files["b.js"]
    gateway.web_files["b.js"] = TimeoutError()
    assert (await blind.refresh()).result is RefreshResult.BUSY
    gateway.web_files["b.js"] = script
    gateway.web_answers = [OPEN]

    assert (await blind.refresh()).result is RefreshResult.OK


async def test_destinations_share_the_reading_of_the_mask(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    interface = control._web_interface
    assert interface is not None

    await asyncio.gather(interface._update_mask(), interface._update_mask())

    assert gateway.web_downloads == ["", "a.js", "b.js"]


@pytest.fixture
async def restart(
    make_control: Callable[..., WebControlPro],
    control: WebControlPro,
    gateway: FakeGateway,
    tmp_path: Path,
) -> Callable[[], Awaitable[WebControlPro]]:
    """Return a factory for clients that share the stored data."""

    async def factory() -> WebControlPro:
        restarted = make_control(persist=str(tmp_path))
        await restarted.refresh()
        gateway.web_downloads.clear()
        return restarted

    return factory


async def test_mask_is_stored_for_the_next_start(
    restart: Callable[[], Awaitable[WebControlPro]], gateway: FakeGateway
) -> None:
    gateway.web_answers = [OPEN]
    assert await (await restart()).prepare_web_interface()
    assert gateway.web_downloads == ["", "a.js", "b.js"]

    restarted = await restart()

    assert await restarted.prepare_web_interface()
    assert (await restarted.dests[SLAT_DEST_ID].refresh()).result is RefreshResult.OK
    assert gateway.web_downloads == []


async def test_stored_mask_is_replaced_when_it_does_not_fit(
    restart: Callable[[], Awaitable[WebControlPro]], gateway: FakeGateway
) -> None:
    await (await restart()).prepare_web_interface()
    gateway.web_mask = NEW_MASK
    gateway.web_files["b.js"] = mask_script(NEW_MASK)

    assert await (await restart()).prepare_web_interface()
    assert gateway.web_downloads == ["", "a.js", "b.js"]
    assert await (await restart()).prepare_web_interface()
    assert gateway.web_downloads == []


@pytest.mark.parametrize("content", ["", "[]", "{}", '{"key": 1}', '{"key": "?"}'])
async def test_unreadable_stored_mask_is_read_again(
    restart: Callable[[], Awaitable[WebControlPro]],
    gateway: FakeGateway,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    content: str,
) -> None:
    (tmp_path / WEB_INTERFACE_FILE).write_text(content)

    assert await (await restart()).prepare_web_interface()

    assert gateway.web_downloads == ["", "a.js", "b.js"]
    assert "Ignoring" in caplog.text


async def test_mask_that_cannot_be_stored_is_still_used(
    make_control: Callable[..., WebControlPro],
    control: WebControlPro,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (tmp_path / "file").write_text("")
    restarted = make_control(persist=str(tmp_path / "file"))
    await restarted.refresh()

    assert await restarted.prepare_web_interface()

    assert "Could not write" in caplog.text


async def test_failed_preparation_is_not_counted(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.web_mask = NEW_MASK

    results = [await control.prepare_web_interface() for _ in range(MAX_FAILURES)]

    assert results == [False] * MAX_FAILURES
    assert control.web_interface_problem is None


@pytest.mark.parametrize(
    ("config", "enabled"), [(CONFIG, False), (SHUTTER_CONFIG, True)]
)
async def test_mask_is_not_read_without_use(
    make_control: Callable[..., WebControlPro],
    gateway: FakeGateway,
    config: dict[str, Any],
    enabled: bool,
) -> None:
    gateway.config = config
    control = make_control(web_interface_fallback=enabled)
    await control.refresh()

    assert not await control.prepare_web_interface()

    assert gateway.web_downloads == []


async def test_mask_is_not_in_the_diagnostics(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    await control.prepare_web_interface()

    assert "mask" not in control.diag()["web_interface"]
    assert "key" not in control.diag()["web_interface"]


async def test_missed_drive_seen_over_the_web_interface_has_no_driving_cause(
    blind: Destination, gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last known cause belongs to an older status."""
    monkeypatch.setattr(blind._control, "_start_movement", lambda *_: None)
    cover = blind.cover(WMS_WebControl_pro_API_actionDescription.SlatDrive)
    known = slat_status(100, 75)
    known["details"][0]["data"]["drivingCause"] = 1
    gateway.status_answers = [known, STATUS_BUSY]
    gateway.web_answers = [CLOSED]
    await blind.refresh()

    await cover.move(0)
    await blind.refresh()

    (missed,) = cover.drive_stats.missed_drives
    assert missed.driving_cause is None


async def test_rotation_limits_are_read_and_stored(
    restart: Callable[[], Awaitable[WebControlPro]],
    make_control: Callable[..., WebControlPro],
    gateway: FakeGateway,
    tmp_path: Path,
) -> None:
    """The limits of the first drive count, also without the web interface later."""
    gateway.web_tables[42] = device_table({9: (57, 207), 12: (52, 202), 4: (67, 187)})
    control = await restart()

    assert await control.prepare_web_interface()

    ranges = {
        dest_id: control.dests[dest_id].action(SLAT_ROTATE).rotation_range
        for dest_id in (SLAT_DEST_ID, ROTATION_ONLY_DEST_ID)
    }
    assert ranges == {SLAT_DEST_ID: (-70, 80), ROTATION_ONLY_DEST_ID: (-60, 60)}
    assert stored_settings(tmp_path, SLAT_DEST_ID) == {
        str(ROTATE_ID): {"overwrites": {"minValue": -70, "maxValue": 80}}
    }
    assert gateway.web_status_requests == []

    later = make_control(persist=str(tmp_path), web_interface_fallback=False)
    await later.refresh()
    action = later.dests[SLAT_DEST_ID].action(SLAT_ROTATE)
    assert action.rotation_range == (-70, 80)


async def test_read_rotation_limits_replace_the_ones_that_were_set(
    blind: Destination, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.web_tables[42] = device_table({9: (52, 202)})
    action = blind.action(SLAT_ROTATE)
    await action.set_rotation_range(minimum=-50, maximum=90)

    await control.prepare_web_interface()

    assert action.rotation_range == (-75, 75)


@pytest.mark.parametrize(
    "raw", [(0, 0), (0, 254), (52, 255), (255, 255), (202, 52), (52, 52)]
)
async def test_implausible_rotation_limits_are_ignored(
    blind: Destination,
    control: WebControlPro,
    gateway: FakeGateway,
    raw: tuple[int, int],
) -> None:
    """The limits in use stay, here one that was set and one of the workaround."""
    gateway.web_tables[42] = device_table({9: raw})
    action = blind.action(SLAT_ROTATE)
    await action.set_rotation_range(minimum=-50)

    assert await control.prepare_web_interface()

    assert action.rotation_range == (-50, 75)


async def test_rotation_limits_are_read_with_the_next_status_after_a_failure(
    blind: Destination, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.web_tables[42] = device_table({9: (57, 207)})
    gateway.web_tables[50] = channel_table({})
    action = blind.action(SLAT_ROTATE)

    assert not await control.prepare_web_interface()
    assert action.rotation_range == (-75, 75)

    gateway.web_tables[50] = channel_table(CHANNELS)
    gateway.web_answers = [HALF_CLOSED]
    await blind.refresh()
    assert action.rotation_range == (-70, 80)


async def test_rotation_limits_are_not_read_without_an_answer_of_the_api(
    control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.config = ClientError()

    assert not await control.prepare_web_interface()
    assert control.web_interface_problem is None
