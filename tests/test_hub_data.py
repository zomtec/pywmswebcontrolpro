"""Tests of names and ids that the gateway delivers incomplete or as text."""

import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_actionType,
)
from pywmswebcontrolpro.exceptions import WebControlProResponseError
from pywmswebcontrolpro.refresh import RefreshResult
from pywmswebcontrolpro.settings import TravelDirection
from pywmswebcontrolpro.store import SETTINGS_FILE, STATE_FILE
from pywmswebcontrolpro.webcontrol import ConfigChanges, WebControlPro

from .conftest import (
    ACTION_ID,
    CONFIG,
    DEST_ID,
    FakeGateway,
    status_ok,
    stored_settings,
    stored_state,
)

type ControlFactory = Callable[..., WebControlPro]

ROOM_ID = 3
SCENE_ID = 4
ROTATION_ID = 2

NO_NAME = [
    pytest.param({}, id="missing"),
    pytest.param({"names": None}, id="null"),
    pytest.param({"names": []}, id="empty_list"),
    pytest.param({"names": ["", "", "", ""]}, id="empty_text"),
    pytest.param({"names": ["  "]}, id="blank"),
    pytest.param({"names": [None]}, id="null_entry"),
]


def _config(name: dict[str, Any]) -> dict[str, Any]:
    """Return a configuration whose destination and scene have the given names."""
    destination = deepcopy(CONFIG["destinations"][0])
    del destination["names"]
    return {
        "destinations": [destination | name],
        "rooms": [],
        "scenes": [{"id": SCENE_ID} | name],
    }


@pytest.mark.parametrize("name", NO_NAME)
async def test_new_without_name(
    make_control: ControlFactory, gateway: FakeGateway, name: dict[str, Any]
) -> None:
    """A new destination or scene without a name gets one from its id."""
    gateway.config = _config(name)
    control = make_control()

    await control.refresh()

    assert control.dests[DEST_ID].name == f"Destination {DEST_ID}"
    assert control.scenes[SCENE_ID].name == f"Scene {SCENE_ID}"


@pytest.mark.parametrize("name", NO_NAME)
async def test_known_keeps_its_name(
    make_control: ControlFactory, gateway: FakeGateway, name: dict[str, Any]
) -> None:
    """A known destination keeps its name, the configuration is taken over."""
    control = make_control()
    await control.refresh()
    gateway.config = _config(name)

    changes = await control.refresh()

    assert changes == ConfigChanges()
    assert control.dests[DEST_ID].name == "Shutter"
    assert control.config == gateway.config
    assert list(control.scenes) == [SCENE_ID]


@pytest.mark.parametrize(
    "name",
    [
        pytest.param({}, id="missing"),
        pytest.param({"name": None}, id="null"),
        pytest.param({"name": ""}, id="empty_text"),
    ],
)
async def test_room_without_name(
    make_control: ControlFactory, gateway: FakeGateway, name: dict[str, Any]
) -> None:
    """A room without a name gets one from its id."""
    room = {"id": ROOM_ID, "destinations": [DEST_ID], "scenes": []}
    gateway.config = {**CONFIG, "rooms": [room | name]}
    control = make_control()

    await control.refresh()

    assert control.rooms[ROOM_ID].name == f"Room {ROOM_ID}"


def _text_id_config() -> dict[str, Any]:
    """Return a configuration of a slat drive with all action ids as text."""
    config = deepcopy(CONFIG)
    config["destinations"][0]["actions"] = [
        {
            "id": str(ACTION_ID),
            "actionType": WMS_WebControl_pro_API_actionType.Percentage,
            "actionDescription": WMS_WebControl_pro_API_actionDescription.SlatDrive,
        },
        {
            "id": str(ROTATION_ID),
            "actionType": WMS_WebControl_pro_API_actionType.Rotation,
            "actionDescription": WMS_WebControl_pro_API_actionDescription.SlatRotate,
            "minValue": -127,
            "maxValue": 127,
        },
    ]
    return config


@pytest.mark.parametrize(
    ("status_dest_id", "status_action_id"),
    [
        pytest.param(DEST_ID, ACTION_ID, id="number"),
        pytest.param(str(DEST_ID), str(ACTION_ID), id="text"),
    ],
)
async def test_action_ids_as_text(
    make_control: ControlFactory,
    gateway: FakeGateway,
    status_dest_id: int | str,
    status_action_id: int | str,
) -> None:
    """Actions and their values are found by the id as number."""
    gateway.config = _text_id_config()
    status = status_ok()
    status["details"][0]["destinationId"] = status_dest_id
    status["details"][0]["data"]["productData"][0]["actionId"] = status_action_id
    gateway.status_answers = [status]
    control = make_control()
    await control.refresh()
    dest = control.dests[DEST_ID]

    outcome = await dest.refresh()

    assert list(dest.actions) == [ACTION_ID, ROTATION_ID]
    assert dest.actions[ACTION_ID].id == ACTION_ID
    assert outcome.result is RefreshResult.OK
    assert dest.actions[ACTION_ID].values == {"percentage": 40}
    cover = dest.cover(WMS_WebControl_pro_API_actionDescription.SlatDrive)
    assert cover.model.percentage == 40


async def test_new_limits_with_text_ids(
    make_control: ControlFactory, gateway: FakeGateway
) -> None:
    """A known action with a text id takes over new limits."""
    gateway.config = _text_id_config()
    control = make_control()
    await control.refresh()
    gateway.config = _text_id_config()
    gateway.config["destinations"][0]["actions"][1] |= {
        "minValue": -60,
        "maxValue": 60,
    }

    await control.refresh()

    assert control.dests[DEST_ID].actions[ROTATION_ID].rotation_range == (-60, 60)


async def test_action_id_no_number_of_a_known_destination(
    make_control: ControlFactory, gateway: FakeGateway
) -> None:
    """A known destination with such an id leaves the configuration unchanged."""
    control = make_control()
    await control.refresh()
    config = control.config
    gateway.config = deepcopy(CONFIG)
    gateway.config["destinations"][0]["actions"][0]["id"] = "x"

    with pytest.raises(WebControlProResponseError):
        await control.refresh()

    assert control.config == config


async def test_action_id_no_number_in_config(
    make_control: ControlFactory, gateway: FakeGateway
) -> None:
    """An action id that is no number is an unexpected configuration."""
    gateway.config = deepcopy(CONFIG)
    gateway.config["destinations"][0]["actions"][0]["id"] = "x"

    with pytest.raises(WebControlProResponseError):
        await make_control().refresh()


async def test_action_id_no_number_in_status(
    make_control: ControlFactory, gateway: FakeGateway
) -> None:
    """An action id that is no number makes the status an error."""
    status = status_ok()
    status["details"][0]["data"]["productData"][0]["actionId"] = "x"
    gateway.status_answers = [status]
    control = make_control()
    await control.refresh()

    outcome = await control.dests[DEST_ID].refresh()

    assert outcome.result is RefreshResult.ERROR


async def test_store_of_0_11_0_stays_readable(
    make_control: ControlFactory, gateway: FakeGateway, tmp_path: Path
) -> None:
    """Data stored by 0.11.0 is read with text ids from the gateway and kept."""
    directory = tmp_path / str(DEST_ID)
    directory.mkdir()
    settings = {
        str(ACTION_ID): {
            "settings": {"travel_time_open": 21.0, "travel_time_close": 19.0}
        },
        str(ROTATION_ID): {"overwrites": {"minValue": -70.0, "maxValue": 80.0}},
    }
    state = {str(ACTION_ID): {"percentage": 40.0}}
    (directory / SETTINGS_FILE).write_text(
        json.dumps({"version": 1, "actions": settings})
    )
    (directory / STATE_FILE).write_text(json.dumps({"version": 1, "actions": state}))
    gateway.config = _text_id_config()
    control = make_control(persist=str(tmp_path))
    await control.refresh()
    dest = control.dests[DEST_ID]

    assert dest.actions[ACTION_ID].settings.travel_time_open == 21.0
    assert dest.actions[ROTATION_ID].rotation_range == (-70.0, 80.0)
    cover = dest.cover(WMS_WebControl_pro_API_actionDescription.SlatDrive)
    assert cover.model.percentage == 40.0

    await dest.actions[ACTION_ID].set_travel_time(TravelDirection.OPEN, 22)
    await dest.sync()

    assert stored_settings(tmp_path) == {
        str(ACTION_ID): {
            "settings": {"travel_time_open": 22.0, "travel_time_close": 19.0}
        },
        str(ROTATION_ID): settings[str(ROTATION_ID)],
    }
    assert stored_state(tmp_path)[str(ACTION_ID)]["percentage"] == 40.0
