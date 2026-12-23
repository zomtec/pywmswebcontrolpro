"""Tests of the rotation limits and the open and closed rotations of slats."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pywmswebcontrolpro.action import Action
from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_actionType,
)
from pywmswebcontrolpro.settings import RotationLimits
from pywmswebcontrolpro.travel import closed_rotations, open_rotation
from pywmswebcontrolpro.webcontrol import WebControlPro

from .conftest import FakeGateway, stored_settings

type ControlFactory = Callable[..., WebControlPro]

SLAT_DEST_ID = 9
ROTATE_ID = 6


def slat_config(minimum: int = -127, maximum: int = 127) -> dict[str, Any]:
    """Return a configuration with one slat drive that can rotate."""
    return {
        "destinations": [
            {
                "id": SLAT_DEST_ID,
                "names": ["Blind"],
                "animationType": 0,
                "actions": [
                    {
                        "id": 0,
                        "actionType": WMS_WebControl_pro_API_actionType.Percentage,
                        "actionDescription": (
                            WMS_WebControl_pro_API_actionDescription.SlatDrive
                        ),
                        "minValue": 0,
                        "maxValue": 100,
                    },
                    {
                        "id": ROTATE_ID,
                        "actionType": WMS_WebControl_pro_API_actionType.Rotation,
                        "actionDescription": (
                            WMS_WebControl_pro_API_actionDescription.SlatRotate
                        ),
                        "minValue": minimum,
                        "maxValue": maximum,
                    },
                ],
            }
        ],
        "rooms": [],
        "scenes": [],
    }


def status_rotation(rotation: Any) -> dict[str, Any]:
    """Return a status answer with a rotation of the slat drive."""
    return {
        "details": [
            {
                "destinationId": SLAT_DEST_ID,
                "data": {
                    "productData": [
                        {"actionId": 0, "value": {"percentage": 100}},
                        {"actionId": ROTATE_ID, "value": {"rotation": rotation}},
                    ]
                },
            }
        ]
    }


async def rotate_action(
    make_control: ControlFactory,
    gateway: FakeGateway,
    config: dict[str, Any],
    persist: Path | None = None,
) -> Action:
    """Return the rotation action of a fresh client."""
    gateway.config = config
    control = make_control(persist=str(persist) if persist else None)
    await control.refresh()
    return control.dests[SLAT_DEST_ID].actions[ROTATE_ID]


async def test_limits_of_the_firmware_bug_are_replaced(
    make_control: ControlFactory, gateway: FakeGateway
) -> None:
    """Limits of -127 and 127 are a firmware bug, -75 and 75 are used."""
    action = await rotate_action(make_control, gateway, slat_config())

    assert action.reported_rotation_range == (-127, 127)
    assert action.rotation_range == (-75, 75)


async def test_other_limits_of_the_hub_are_used_unchanged(
    make_control: ControlFactory, gateway: FakeGateway
) -> None:
    """A firmware that reports other limits needs no workaround."""
    action = await rotate_action(make_control, gateway, slat_config(-80, 80))

    assert action.rotation_range == (-80, 80)


async def test_drive_action_has_no_rotation_default(
    make_control: ControlFactory, gateway: FakeGateway
) -> None:
    """Only rotation actions get the default limits."""
    gateway.config = slat_config()
    control = make_control()
    await control.refresh()

    drive = control.dests[SLAT_DEST_ID].actions[0]

    assert drive.rotation_range == (0, 100)


@pytest.mark.parametrize(
    ("rotation", "expected"),
    [
        (-90, (-90, 75)),
        (100, (-75, 100)),
        (60, (-75, 75)),
        (127, (-75, 75)),
        (-127, (-75, 75)),
        (None, (-75, 75)),
        (True, (-75, 75)),
    ],
)
async def test_measured_rotation_beyond_the_range_widens_it(
    make_control: ControlFactory,
    gateway: FakeGateway,
    tmp_path: Path,
    rotation: Any,
    expected: tuple[int, int],
) -> None:
    """A real rotation outside the range in use becomes the new limit."""
    action = await rotate_action(make_control, gateway, slat_config(), tmp_path)
    gateway.status_answers = [status_rotation(rotation)]

    await action._dest.refresh()
    await action.sync()

    assert action.rotation_range == expected


async def test_learned_limit_survives_a_restart(
    make_control: ControlFactory, gateway: FakeGateway, tmp_path: Path
) -> None:
    """The widened range is stored with the status, without another sync."""
    action = await rotate_action(make_control, gateway, slat_config(), tmp_path)
    gateway.status_answers = [status_rotation(90)]
    await action._dest.refresh()

    restarted = await rotate_action(make_control, gateway, slat_config(), tmp_path)
    await restarted.sync()

    assert restarted.rotation_range == (-75, 90)


async def test_rotation_range_can_be_set_and_reset(
    make_control: ControlFactory, gateway: FakeGateway, tmp_path: Path
) -> None:
    """The user can overwrite the limits, a reset returns to the default."""
    action = await rotate_action(make_control, gateway, slat_config(), tmp_path)

    await action.set_rotation_range(minimum=-60)
    assert action.rotation_range == (-60, 75)
    assert stored_settings(tmp_path, SLAT_DEST_ID) == {
        str(ROTATE_ID): {"overwrites": {"minValue": -60}}
    }

    await action.set_rotation_range(maximum=70)
    assert action.rotation_range == (-60, 70)

    await action.reset_rotation_range()
    assert action.rotation_range == (-75, 75)
    assert not (tmp_path / str(SLAT_DEST_ID)).exists()


@pytest.mark.parametrize(
    "overwrites",
    [
        {"minValue": "x", "maxValue": True},
        {"minValue": None, "maxValue": float("nan")},
        {"rotation": 10},
    ],
)
def test_invalid_stored_overwrites_are_left_out(overwrites: dict[str, Any]) -> None:
    """Only numbers for minValue and maxValue are overwrites."""
    limits = RotationLimits((-127, 127), overwrites)

    assert limits.overwrites == {}
    assert limits.range == (-75, 75)


def test_limits_without_workaround_are_the_reported_ones() -> None:
    """A drive action has no default for the firmware bug and learns nothing."""
    limits = RotationLimits((-127, 127), workaround=False)

    assert limits.default == {}
    assert limits.range == (-127, 127)


@pytest.mark.parametrize("limit", [float("nan"), float("inf"), -float("inf")])
async def test_rotation_range_must_be_a_finite_number(
    make_control: ControlFactory, gateway: FakeGateway, limit: float
) -> None:
    """A limit that is no finite number is refused and nothing changes."""
    action = await rotate_action(make_control, gateway, slat_config())

    with pytest.raises(ValueError, match="finite"):
        await action.set_rotation_range(minimum=-60, maximum=limit)

    assert action.rotation_range == (-75, 75)


@pytest.mark.parametrize(
    ("minimum", "maximum", "rotation"),
    [
        (-75, 75, 0),
        (-90, 90, 0),
        (-75, 0, 0),
        (0, 75, 0),
        (10, 75, 10),
        (-75, -10, -10),
        (-74.6, 74.4, 0),
    ],
)
def test_open_position_is_the_rotation_closest_to_zero(
    minimum: float, maximum: float, rotation: int
) -> None:
    """Horizontal slats let the most light through, else the nearest limit."""
    assert open_rotation(minimum, maximum) == rotation


@pytest.mark.parametrize(
    ("minimum", "maximum", "closed"),
    [
        (-75, 75, [75, -75]),
        (-75, 78, [78]),
        (-74.6, 74.4, [-75]),
        (-90, 90, [90, -90]),
        (-60, 80, [80]),
        (-100, 50, [-100]),
        (-50, 100, [100]),
        (-75, 0, [-75]),
        (10, 75, [75]),
        (-75, -10, [-75]),
        (0, 0, [0]),
    ],
)
def test_closed_is_the_flattest_end(
    minimum: float, maximum: float, closed: list[int]
) -> None:
    """The flattest end closes, the maximum first, never the open end."""
    assert closed_rotations(minimum, maximum) == closed


async def test_slats_use_the_limits_of_the_workaround(
    make_control: ControlFactory, gateway: FakeGateway
) -> None:
    """With the limits -127 and 127 of the firmware bug, -75 and 75 are used."""
    action = await rotate_action(make_control, gateway, slat_config())

    assert action.open_rotation == 0
    assert action.closed_rotations == [75, -75]


async def test_slats_follow_learned_and_set_limits(
    make_control: ControlFactory, gateway: FakeGateway, tmp_path: Path
) -> None:
    """Learning, overwriting and resetting the limits change open and closed."""
    action = await rotate_action(make_control, gateway, slat_config(), tmp_path)
    gateway.status_answers = [status_rotation(78)]
    await action._dest.refresh()

    assert action.closed_rotations == [78]

    await action.set_rotation_range(minimum=-100, maximum=80)

    assert (action.open_rotation, action.closed_rotations) == (0, [-100])

    await action.set_rotation_range(minimum=-60, maximum=0)

    assert (action.open_rotation, action.closed_rotations) == (0, [-60])

    await action.reset_rotation_range()

    assert action.closed_rotations == [75, -75]


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ((-127, 127), (-80, 80), (-80, 80)),
        ((-127, 127), (-127, 127), (-75, 75)),
        ((-80, 80), (-127, 127), (-75, 75)),
    ],
)
async def test_a_new_configuration_updates_the_limits(
    make_control: ControlFactory,
    gateway: FakeGateway,
    before: tuple[int, int],
    after: tuple[int, int],
    expected: tuple[int, int],
) -> None:
    """A known action takes over the limits without a new client."""
    gateway.config = slat_config(*before)
    control = make_control()
    await control.refresh()
    action = control.dests[SLAT_DEST_ID].actions[ROTATE_ID]

    gateway.config = slat_config(*after)
    await control.refresh()

    assert action.reported_rotation_range == after
    assert action.rotation_range == expected
    assert (action.config["minValue"], action.config["maxValue"]) == after


async def test_set_and_learned_limits_stay_with_a_corrected_firmware(
    make_control: ControlFactory, gateway: FakeGateway
) -> None:
    """Overwritten limits have priority until they are reset."""
    gateway.config = slat_config()
    control = make_control()
    await control.refresh()
    dest = control.dests[SLAT_DEST_ID]
    action = dest.actions[ROTATE_ID]
    gateway.status_answers.append(status_rotation(-90))
    await dest.refresh()
    await action.set_rotation_range(maximum=60)

    gateway.config = slat_config(-80, 80)
    await control.refresh()

    assert action.rotation_range == (-90, 60)
    await action.reset_rotation_range()
    assert action.rotation_range == (-80, 80)


@pytest.mark.parametrize(
    "limits",
    [
        {},
        {"minValue": -80},
        {"minValue": None, "maxValue": 80},
        {"minValue": 80, "maxValue": -80},
        {"minValue": 0, "maxValue": 0},
        {"minValue": float("nan"), "maxValue": float("nan")},
        {"minValue": float("-inf"), "maxValue": float("inf")},
        {"minValue": False, "maxValue": True},
    ],
)
async def test_unusable_limits_keep_the_known_ones(
    make_control: ControlFactory, gateway: FakeGateway, limits: dict[str, Any]
) -> None:
    """Limits that are missing or no range do not replace the known ones."""
    gateway.config = slat_config(-80, 80)
    control = make_control()
    await control.refresh()
    action = control.dests[SLAT_DEST_ID].actions[ROTATE_ID]

    config = slat_config()
    rotate = config["destinations"][0]["actions"][1]
    del rotate["minValue"], rotate["maxValue"]
    rotate.update(limits)
    gateway.config = config
    await control.refresh()

    assert action.rotation_range == (-80, 80)
