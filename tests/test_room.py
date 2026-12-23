"""Tests of rooms that name destinations or scenes the gateway does not deliver."""

from collections.abc import Callable
from typing import Any

import pytest

from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import CONFIG, DEST_ID, FakeGateway

type ControlFactory = Callable[..., WebControlPro]

ROOM_ID = 3
SCENE_ID = 4
UNKNOWN_ID = 99


@pytest.mark.parametrize(
    ("destination_ids", "scene_ids", "destinations", "scenes"),
    [
        pytest.param(
            [DEST_ID], [SCENE_ID], {DEST_ID: "Shutter"}, {SCENE_ID: "Evening"}, id="all"
        ),
        pytest.param(
            [UNKNOWN_ID, DEST_ID],
            [SCENE_ID],
            {UNKNOWN_ID: None, DEST_ID: "Shutter"},
            {SCENE_ID: "Evening"},
            id="unknown_destination",
        ),
        pytest.param(
            [DEST_ID],
            [UNKNOWN_ID, SCENE_ID],
            {DEST_ID: "Shutter"},
            {UNKNOWN_ID: None, SCENE_ID: "Evening"},
            id="unknown_scene",
        ),
    ],
)
async def test_room_with_unknown_ids(
    make_control: ControlFactory,
    gateway: FakeGateway,
    destination_ids: list[int],
    scene_ids: list[int],
    destinations: dict[int, str | None],
    scenes: dict[int, str | None],
) -> None:
    """Unknown ids are no members of the room, the diagnostics show them."""
    room_config: dict[str, Any] = {
        "id": ROOM_ID,
        "name": "Terrace",
        "destinations": destination_ids,
        "scenes": scene_ids,
    }
    gateway.config = {
        **CONFIG,
        "rooms": [room_config],
        "scenes": [{"id": SCENE_ID, "names": ["Evening"]}],
    }
    control = make_control()
    await control.refresh()
    room = control.rooms[ROOM_ID]

    assert room.destinations == {DEST_ID: control.dests[DEST_ID]}
    assert room.scenes == {SCENE_ID: control.scenes[SCENE_ID]}
    assert control.diag()["rooms"][ROOM_ID] == {
        "id": ROOM_ID,
        "name": "Terrace",
        "destinations": destinations,
        "scenes": scenes,
    }
