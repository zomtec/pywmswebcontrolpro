"""Tests for reading the configuration of the gateway again."""

from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription as ACTION_DESC,
    WMS_WebControl_pro_API_actionType as ACTION_TYPE,
)
from pywmswebcontrolpro.exceptions import WebControlProResponseError
from pywmswebcontrolpro.webcontrol import ConfigChanges, WebControlPro

from .conftest import CONFIG, DEST_ID, FakeGateway

NEW_DEST_ID = 8


def _config_with(*dest_ids: int) -> dict[str, Any]:
    """Return a configuration with copies of the test destination."""
    config = deepcopy(CONFIG)
    template = config["destinations"][0]
    config["destinations"] = [{**template, "id": dest_id} for dest_id in dest_ids]
    return config


async def test_first_refresh_reports_all_destinations_as_added(
    make_control: Callable[..., WebControlPro],
) -> None:
    """The first read of the configuration finds the destinations."""
    changes = await make_control().refresh()

    assert changes == ConfigChanges(added=frozenset({DEST_ID}))


async def test_refresh_reports_added_and_removed_destinations(
    make_control: Callable[..., WebControlPro], gateway: FakeGateway
) -> None:
    """A destination that appears or disappears is named in the result."""
    control = make_control()
    await control.refresh()
    gateway.config = _config_with(NEW_DEST_ID)

    changes = await control.refresh()

    assert changes == ConfigChanges(
        added=frozenset({NEW_DEST_ID}), removed=frozenset({DEST_ID})
    )
    assert set(control.dests) == {NEW_DEST_ID}


async def test_refresh_keeps_the_known_destinations(
    make_control: Callable[..., WebControlPro], gateway: FakeGateway
) -> None:
    """A known destination stays the same object with its state."""
    control = make_control()
    await control.refresh()
    known = control.dests[DEST_ID]
    gateway.config = _config_with(DEST_ID, NEW_DEST_ID)

    changes = await control.refresh()

    assert changes == ConfigChanges(added=frozenset({NEW_DEST_ID}))
    assert control.dests[DEST_ID] is known


async def test_refresh_takes_over_a_new_name(
    make_control: Callable[..., WebControlPro], gateway: FakeGateway
) -> None:
    """A known destination gets the name of the configuration."""
    control = make_control()
    await control.refresh()
    known = control.dests[DEST_ID]
    gateway.config = deepcopy(CONFIG)
    gateway.config["destinations"][0]["names"] = ["Renamed", "", "", ""]

    changes = await control.refresh()

    assert changes == ConfigChanges(renamed=frozenset({DEST_ID}))
    assert control.dests[DEST_ID] is known
    assert known.name == "Renamed"
    assert (await control.refresh()) == ConfigChanges()


async def test_refresh_with_broken_names_keeps_the_name(
    make_control: Callable[..., WebControlPro], gateway: FakeGateway
) -> None:
    """Names that are not understood leave the destination unchanged."""
    control = make_control()
    await control.refresh()
    name = control.dests[DEST_ID].name
    gateway.config = deepcopy(CONFIG)
    gateway.config["destinations"][0]["names"] = []

    with pytest.raises(WebControlProResponseError):
        await control.refresh()

    assert control.dests[DEST_ID].name == name


async def test_refresh_without_actions_of_a_known_destination_fails(
    make_control: Callable[..., WebControlPro], gateway: FakeGateway
) -> None:
    """A configuration without the actions is not understood."""
    control = make_control()
    await control.refresh()
    config = control.config
    gateway.config = deepcopy(CONFIG)
    del gateway.config["destinations"][0]["actions"]

    with pytest.raises(WebControlProResponseError):
        await control.refresh()

    assert control.config == config


@pytest.mark.parametrize(
    ("action_type", "type_name"),
    [
        (ACTION_TYPE.Percentage, "Percentage"),
        (ACTION_TYPE.Rotation, "Rotation"),
        (None, "*"),
    ],
)
async def test_missing_action_error_names_what_was_searched_for(
    make_control: Callable[..., WebControlPro],
    action_type: ACTION_TYPE | None,
    type_name: str,
) -> None:
    """AwningDrive and Percentage have the value 0 and are named all the same."""
    control = make_control()
    await control.refresh()

    with pytest.raises(NotImplementedError) as error:
        control.dests[DEST_ID].action(ACTION_DESC.AwningDrive, action_type)

    assert f"with description AwningDrive and type {type_name} in " in str(error.value)
