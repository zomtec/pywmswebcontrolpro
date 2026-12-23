"""Tests of the commands of lights and loads."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_actionType,
)
from pywmswebcontrolpro.exceptions import WebControlProCommandError
from pywmswebcontrolpro.light import Light
from pywmswebcontrolpro.load import Load
from pywmswebcontrolpro.refresh import ERROR_RADIO_BUSY, RefreshResult
from pywmswebcontrolpro.switching import SETTLE_AFTER_SWITCH
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import DEST_ID, STATUS_BUSY, FakeGateway

type ControlFactory = Callable[..., WebControlPro]

LIGHT_DEST_ID = 20
DIMMER_DEST_ID = 21
LOAD_DEST_ID = 22
DIMMING_ID = 0
SWITCH_ID = 20


def _action(action_id: int, action_type: int, description: int) -> dict[str, Any]:
    return {
        "id": action_id,
        "actionType": action_type,
        "actionDescription": description,
    }


LIGHT_SWITCH = _action(
    SWITCH_ID, WMS_WebControl_pro_API_actionType.Switch, ACTION_DESC.LightSwitch
)
CONFIG = {
    "destinations": [
        {
            "id": LIGHT_DEST_ID,
            "names": ["Light"],
            "animationType": 6,
            "actions": [LIGHT_SWITCH],
        },
        {
            "id": DIMMER_DEST_ID,
            "names": ["Dimmer"],
            "animationType": 6,
            "actions": [
                _action(
                    DIMMING_ID,
                    WMS_WebControl_pro_API_actionType.Percentage,
                    ACTION_DESC.LightDimming,
                ),
                LIGHT_SWITCH,
            ],
        },
        {
            "id": LOAD_DEST_ID,
            "names": ["Load"],
            "animationType": 5,
            "actions": [
                _action(
                    SWITCH_ID,
                    WMS_WebControl_pro_API_actionType.Switch,
                    ACTION_DESC.LoadSwitch,
                )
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
    ],
    "rooms": [],
    "scenes": [],
}


def status(dest_id: int, *products: tuple[int, dict[str, Any]]) -> dict[str, Any]:
    """Return a status answer with values by action id."""
    return {
        "details": [
            {
                "destinationId": dest_id,
                "data": {
                    "productData": [
                        {"actionId": action_id, "value": value}
                        for action_id, value in products
                    ]
                },
            }
        ]
    }


def commands(gateway: FakeGateway) -> list[list[dict[str, Any]]]:
    """Return the actions of the commands sent so far."""
    return [r["actions"] for r in gateway.requests if r["command"] == "action"]


def command(dest_id: int, action_id: int, **parameters: Any) -> list[dict[str, Any]]:
    """Return the actions of one command."""
    return [{"destinationId": dest_id, "actionId": action_id, "parameters": parameters}]


@pytest.fixture
async def control(make_control: ControlFactory, gateway: FakeGateway) -> WebControlPro:
    """Return a client with a light, a dimmer, a load and a roller shutter."""
    gateway.config = CONFIG
    control = make_control()
    await control.refresh()
    return control


@pytest.fixture
def light(control: WebControlPro) -> Light:
    """Return the light without dimming."""
    return control.dests[LIGHT_DEST_ID].light()


@pytest.fixture
def dimmer(control: WebControlPro) -> Light:
    """Return the dimmable light."""
    return control.dests[DIMMER_DEST_ID].light()


@pytest.fixture
def load(control: WebControlPro) -> Load:
    """Return the load."""
    return control.dests[LOAD_DEST_ID].load()


@pytest.mark.parametrize(
    ("dest_id", "facade"), [(LIGHT_DEST_ID, "light"), (LOAD_DEST_ID, "load")]
)
@pytest.mark.parametrize(
    ("command_name", "on"), [("turn_on", True), ("turn_off", False)]
)
async def test_switch_after_a_busy_status_shows_the_sent_state(
    control: WebControlPro,
    gateway: FakeGateway,
    dest_id: int,
    facade: str,
    command_name: str,
    on: bool,
) -> None:
    """The state of an accepted command is known before any status came through."""
    dest = control.dests[dest_id]
    device = getattr(dest, facade)()
    gateway.status_answers.append(STATUS_BUSY)
    assert (await dest.refresh()).result is RefreshResult.BUSY
    assert device.is_on is None

    delay = await getattr(device, command_name)()

    assert device.is_on is on
    assert delay == SETTLE_AFTER_SWITCH
    assert commands(gateway) == [command(dest_id, SWITCH_ID, onOffState=on)]


@pytest.mark.parametrize("on", [True, False])
async def test_measured_state_replaces_the_assumed_one(
    light: Light, control: WebControlPro, gateway: FakeGateway, on: bool
) -> None:
    await light.turn_on()
    gateway.status_answers.append(
        status(LIGHT_DEST_ID, (SWITCH_ID, {"onOffState": on}))
    )

    await control.dests[LIGHT_DEST_ID].refresh()

    assert light.is_on is on


async def test_rejected_command_keeps_the_state(
    light: Light, gateway: FakeGateway
) -> None:
    gateway.command_answer = {"errors": [ERROR_RADIO_BUSY]}

    with pytest.raises(WebControlProCommandError):
        await light.turn_on()

    assert light.is_on is None


@pytest.mark.parametrize(
    ("brightness", "sent", "on"),
    [
        (50.4, 50, True),
        (50.5, 51, True),
        (99.5, 100, True),
        (100, 100, True),
        (0.5, 1, True),
        (0.4, 0, False),
        (0, 0, False),
    ],
)
async def test_dimming_sends_whole_percent_and_assumes_the_switch_state(
    dimmer: Light, gateway: FakeGateway, brightness: float, sent: int, on: bool
) -> None:
    delay = await dimmer.set_brightness(brightness)

    assert commands(gateway) == [command(DIMMER_DEST_ID, DIMMING_ID, percentage=sent)]
    assert dimmer.brightness == sent
    assert dimmer.is_on is on
    assert delay == SETTLE_AFTER_SWITCH


async def test_dimmer_shows_the_measured_brightness(
    dimmer: Light, control: WebControlPro, gateway: FakeGateway
) -> None:
    gateway.status_answers.append(
        status(
            DIMMER_DEST_ID,
            (DIMMING_ID, {"percentage": 30}),
            (SWITCH_ID, {"onOffState": True}),
        )
    )

    await control.dests[DIMMER_DEST_ID].refresh()

    assert dimmer.brightness == 30
    assert dimmer.is_on is True


@pytest.mark.parametrize("brightness", [-1, 100.1, float("nan"), float("inf")])
async def test_brightness_outside_the_range_is_refused(
    dimmer: Light, gateway: FakeGateway, brightness: float
) -> None:
    with pytest.raises(ValueError, match="Brightness must be from 0 to 100"):
        await dimmer.set_brightness(brightness)

    assert not commands(gateway)


async def test_light_without_dimming_has_no_brightness(
    light: Light, gateway: FakeGateway
) -> None:
    assert light.dimming is None
    assert light.brightness is None
    with pytest.raises(NotImplementedError):
        await light.set_brightness(50)
    assert not commands(gateway)


@pytest.mark.parametrize("name", ["light", "load"])
async def test_destination_without_the_switch_has_no_facade(
    control: WebControlPro, name: str
) -> None:
    with pytest.raises(NotImplementedError):
        getattr(control.dests[DEST_ID], name)()


async def test_facade_is_created_once(control: WebControlPro) -> None:
    dest = control.dests[DIMMER_DEST_ID]

    assert dest.light() is dest.light()
    assert dest.light().switch is dest.action(ACTION_DESC.LightSwitch)
    assert dest.light().dimming is dest.action(ACTION_DESC.LightDimming)


async def test_switch_waits_for_a_running_command_of_the_destination(
    light: Light, control: WebControlPro, gateway: FakeGateway
) -> None:
    lock = control.dests[LIGHT_DEST_ID]._command_lock
    await lock.acquire()
    task = asyncio.create_task(light.turn_on())
    await asyncio.sleep(0)
    assert not commands(gateway)

    lock.release()
    await task

    assert light.is_on is True


async def test_status_requested_during_a_switch_command_is_not_taken_over(
    light: Light, control: WebControlPro, gateway: FakeGateway
) -> None:
    """The light is on although the status that was asked before says off."""
    gateway.status_delay = gateway.command_delay = 0.01
    gateway.status_answers.append(
        status(LIGHT_DEST_ID, (SWITCH_ID, {"onOffState": False}))
    )

    outcome, _ = await asyncio.gather(
        control.dests[LIGHT_DEST_ID].refresh(), light.turn_on()
    )

    assert outcome.outdated
    assert light.is_on is True
