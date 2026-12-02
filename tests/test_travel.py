"""Tests of the movement model of a cover in the units of the hub."""

import pytest

from pywmswebcontrolpro import travel
from pywmswebcontrolpro.travel import CoverModel, PositionSource as Source

SLATS = (-75, 75)


def known(percentage: float = 0, rotation: int | None = -75) -> CoverModel:
    """Return a model with a measured percentage and rotation."""
    model = CoverModel()
    model.apply_measurement(0.0, percentage, rotation)
    return model


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, 0.0),
        (100, 100.0),
        (37.4, 37.4),
        (127.5, None),
        (-1, None),
        (None, None),
        (True, None),
        ("50", None),
    ],
)
def test_t01_valid_percentage(value: object, expected: float | None) -> None:
    assert travel.valid_percentage(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (45, 45),
        (-74.6, -75),
        (74.4, 74),
        (0.5, 1),
        (-0.5, 0),
        (float("nan"), None),
        (float("inf"), None),
        (None, None),
        (True, None),
        ("10", None),
    ],
)
def test_t01_valid_rotation(value: object, expected: int | None) -> None:
    assert travel.valid_rotation(value) == expected


def test_t02_unknown_start_sets_target() -> None:
    model = CoverModel()
    delay = model.start_move(10.0, 100, 40, 50, 75)
    assert delay == 120.0
    assert model.percentage_int == 100
    assert model.rotation == 75
    assert not model.is_travelling
    assert model.source is Source.CALCULATED


def test_t03_zero_time_sets_target() -> None:
    model = known()
    delay = model.start_move(10.0, 100, 0, 0, 45)
    assert delay == 120.0
    assert model.percentage_int == 100
    assert model.rotation == 45
    assert not model.is_travelling


def test_t04_closing_interpolates() -> None:
    model = known(0, -75)
    delay = model.start_move(10.0, 100, 40, 50, 75)
    assert delay == 52.0
    assert model.is_closing
    assert not model.is_opening
    assert model.percentage_int == 0
    assert model.rotation == -75
    assert model.advance(35.0) is False
    assert model.percentage_int == 50
    assert model.advance(59.9) is False
    assert model.percentage_int == 100
    assert model.is_travelling
    assert model.advance(60.0) is True
    assert model.percentage_int == 100
    assert model.rotation == 75
    assert not model.is_travelling
    assert model.advance(61.0) is False


def test_t05_opening_uses_open_time_and_partial_distance() -> None:
    model = known(50, 75)
    delay = model.start_move(0.0, 0, 40, 50)
    assert delay == 22.0
    assert model.is_opening
    model.advance(10.0)
    assert model.percentage_int == 25
    assert model.advance(20.0) is True
    assert model.percentage_int == 0
    assert model.rotation == 75


def test_t06_stop_freezes() -> None:
    model = known(0, -75)
    model.start_move(0.0, 100, 40, 50, 75)
    delay = model.stop(12.5)
    assert delay == 2.0
    assert model.percentage_int == 25
    assert model.rotation == -75
    assert not model.is_travelling
    model.advance(100.0)
    assert model.percentage_int == 25


def test_t07_new_command_during_travel_reverses() -> None:
    model = known(0, -75)
    model.start_move(0.0, 100, 40, 50)
    delay = model.start_move(25.0, 0, 40, 50)
    assert model.is_opening
    assert delay == 22.0
    model.advance(35.0)
    assert model.percentage_int == 25
    assert model.advance(45.0) is True
    assert model.percentage_int == 0


def test_t08_same_target_no_travel() -> None:
    model = known(100, 75)
    delay = model.start_move(0.0, 100, 40, 50, 30)
    assert delay == 5.0
    assert not model.is_travelling
    assert model.rotation == 30


def test_t09_rotation_command_ends_travel() -> None:
    model = known(0, -75)
    model.start_move(0.0, 100, 40, 50, 75)
    delay = model.set_rotation(25.0, 15)
    assert delay == 5.0
    assert model.percentage_int == 50
    assert model.rotation == 15
    assert not model.is_travelling


def test_t10_measurement_ignored_during_travel() -> None:
    model = known(0, -75)
    model.start_move(0.0, 100, 40, 50)
    result = model.apply_measurement(10.0, 10, 0)
    assert result == travel.Measurement(False, False)
    assert model.percentage_int == 20
    assert model.source is Source.CALCULATED


def test_t11_measurement_after_travel_and_deviation() -> None:
    model = known(0, -75)
    model.start_move(0.0, 100, 40, 50, 75)
    result = model.apply_measurement(52.0, 98, 68)
    assert result == travel.Measurement(True, False)
    assert model.percentage_int == 98
    assert model.rotation == 68
    assert model.source is Source.MEASURED
    result = model.apply_measurement(60.0, 60, 68)
    assert result == travel.Measurement(True, True)
    result = model.apply_measurement(70.0, 57, 68)
    assert result == travel.Measurement(True, False)


def test_t12_measurement_without_percentage() -> None:
    model = known(40, 60)
    source = model.source
    result = model.apply_measurement(5.0, None, -60)
    assert result == travel.Measurement(True, False)
    assert model.percentage_int == 40
    assert model.rotation == -60
    assert model.source == source


def test_t12_measurement_without_percentage_and_rotation() -> None:
    model = known(40, 60)
    result = model.apply_measurement(5.0, None, None)
    assert result == travel.Measurement(False, False)
    assert model.percentage_int == 40
    assert model.rotation == 60


def test_t12_rotation_measurement_during_a_drive_is_ignored() -> None:
    model = known(40, 60)
    model.start_move(0.0, 100, 20.0, 20.0)
    result = model.apply_measurement(5.0, None, -60)
    assert result == travel.Measurement(False, False)
    assert model.rotation == 60


def test_t13_first_measurement_is_no_deviation() -> None:
    model = CoverModel()
    assert model.apply_measurement(0.0, 100, 75) == travel.Measurement(True, False)


@pytest.mark.parametrize(
    ("known_percentage", "restore_args", "expected"),
    [
        (None, (60, -20, None, None), (60, -20, Source.RESTORED)),
        (None, (60, -20, 100, 45), (100, 45, Source.RESTORED)),
        (None, (60, -20, 100, None), (100, -20, Source.RESTORED)),
        (None, (None, None, None, None), (None, None, None)),
        (90, (60, -20, None, None), (90, 10, Source.MEASURED)),
    ],
)
def test_t14_restore(
    known_percentage: int | None,
    restore_args: tuple[int | None, int | None, int | None, int | None],
    expected: tuple[int | None, int | None, Source | None],
) -> None:
    model = CoverModel() if known_percentage is None else known(known_percentage, 10)

    model.restore(*restore_args)

    assert (model.percentage_int, model.rotation, model.source) == expected


def test_t15_snapshot() -> None:
    model = known(0, -75)
    assert model.snapshot() == {
        "percentage": 0,
        "rotation": -75,
        "target_percentage": None,
        "target_rotation": None,
    }
    model.start_move(0.0, 100, 40, 50, 75)
    model.advance(25.0)
    assert model.snapshot() == {
        "percentage": 50,
        "rotation": -75,
        "target_percentage": 100,
        "target_rotation": 75,
    }


def test_t16_stop_without_percentage_keeps_source() -> None:
    model = CoverModel()
    assert model.stop(1.0) == 2.0
    assert model.source is None
    assert model.percentage is None


def test_t17_target_is_clamped() -> None:
    model = known(50, 0)
    model.start_move(0.0, -50, 40, 50)
    model.advance(1000.0)
    assert model.percentage_int == 0


@pytest.mark.parametrize(
    ("start", "target", "end_rotation", "while_moving", "at_end"),
    [
        (100, 40, 0, -75, 0),
        (0, 80, -30, 75, -30),
        (100, 40, None, -75, -75),
        (0, 80, None, 75, 75),
    ],
)
def test_t18_slats_follow_the_direction_while_moving(
    start: int,
    target: int,
    end_rotation: int | None,
    while_moving: int,
    at_end: int,
) -> None:
    model = known(start, 75 if start == 100 else -75)

    model.start_move(0.0, target, 40, 40, end_rotation, rotation_range=SLATS)

    assert model.rotation == while_moving
    model.advance(10.0)
    assert model.rotation == while_moving
    assert model.advance(100.0) is True
    assert model.rotation == at_end


def test_t18_direction_uses_the_rounded_limits() -> None:
    model = known(100, 75)

    model.start_move(0.0, 40, 40, 40, rotation_range=(-74.6, 74.4))

    assert model.rotation == -75


def test_t19_stop_keeps_the_rotation_of_the_direction() -> None:
    model = known(100, 75)
    model.start_move(0.0, 40, 40, 40, 0, rotation_range=SLATS)

    model.stop(10.0)
    model.advance(100.0)

    assert model.percentage_int == 75
    assert model.rotation == -75
    assert model.pending_rotation is None


def test_t20_reversal_turns_the_slats_to_the_new_direction() -> None:
    model = known(100, 75)
    model.start_move(0.0, 0, 40, 40, rotation_range=SLATS)

    model.start_move(10.0, 100, 40, 40, rotation_range=SLATS)

    assert model.rotation == 75
    assert model.is_closing


def test_t21_drive_without_travel_time_turns_the_slats_to_the_direction() -> None:
    model = known(0, 0)

    model.start_move(0.0, 100, 0, 0, rotation_range=SLATS)

    assert model.rotation == 75


@pytest.mark.parametrize(
    ("pending_rotation", "restored_rotation"), [(0, 0), (None, -75)]
)
def test_t22_restore_during_a_drive_of_slats(
    pending_rotation: int | None, restored_rotation: int
) -> None:
    model = known(100, 75)
    model.start_move(0.0, 40, 40, 40, pending_rotation, rotation_range=SLATS)
    model.advance(10.0)
    restored = CoverModel()

    restored.restore(*model.snapshot().values())

    assert (restored.percentage_int, restored.rotation) == (40, restored_rotation)


@pytest.mark.parametrize(
    ("travel_time", "later", "running"),
    [
        (40, 10.0, True),
        (40, 16.0 + 0.4, True),
        (40, 16.0 + 0.6, False),
        (0, 0.4, True),
        (0, 0.6, False),
    ],
)
def test_t23_drive_counts_as_running_within_the_windows(
    travel_time: float, later: float, running: bool
) -> None:
    model = known(100, 75)
    model.start_move(0.0, 60, travel_time, travel_time)

    assert model.drive_running(later) is running
    assert model.drive_target == 60


@pytest.mark.parametrize("command", ["stop", "set_rotation"])
def test_t24_stop_and_rotation_end_the_running_drive(command: str) -> None:
    model = known(100, 75)
    model.start_move(0.0, 40, 40, 40)
    model.remember_rotation(0.0, 0)

    if command == "stop":
        model.stop(1.0)
    else:
        model.set_rotation(1.0, 45)

    assert model.drive_running(1.0) is False
    assert model.drive_target is None
    assert model.recent_rotation(1.0) is None


@pytest.mark.parametrize(("later", "expected"), [(0.4, 45), (0.6, None)])
def test_t25_rotation_is_recent_within_the_window(
    later: float, expected: int | None
) -> None:
    model = known(100, 75)
    model.remember_rotation(0.0, 45)

    assert model.recent_rotation(later) == expected


def test_t26_pending_rotation_belongs_to_the_running_drive() -> None:
    model = known(100, 75)
    model.start_move(0.0, 40, 40, 40, 0)

    assert model.pending_rotation == 0
    model.advance(100.0)
    assert model.pending_rotation is None


def test_t27_windows_are_settings() -> None:
    model = CoverModel(travel.TravelSettings(combine_window=1.0))
    model.apply_measurement(0.0, 100, 75)
    model.start_move(0.0, 40, 0, 0)
    model.remember_rotation(0.0, 45)

    assert model.drive_running(0.9) is True
    assert model.recent_rotation(0.9) == 45


def test_t28_slats_turn_as_the_drive_starts_and_after_it() -> None:
    model = known(0, -75)

    delay = model.start_move(
        0.0, 40, 40, 40, 0, rotation_range=SLATS, turn_times=(1.5, 1.5)
    )

    # One motor: the slats turn while the cover drives, then turn to the end.
    assert delay == pytest.approx(16 + 0.75 + 2)
    assert model.is_closing
    model.advance(0.75)
    assert model.rotation == 0
    assert model.percentage == pytest.approx(1.875)
    model.advance(8)
    assert (model.percentage_int, model.rotation) == (20, 75)
    assert model.advance(16 + 0.375) is False
    assert (model.percentage_int, model.rotation) == (40, 38)
    assert model.apply_measurement(16.4, 40, 75) == travel.Measurement(False, False)
    assert model.advance(16.75) is True
    assert model.rotation == 0
    assert not model.is_travelling


def test_t29_stop_while_the_slats_turn_keeps_their_rotation() -> None:
    model = known(0, -75)
    model.start_move(0.0, 40, 40, 40, 0, rotation_range=SLATS, turn_times=(1.5, 1.5))

    model.stop(0.75)
    model.advance(100.0)

    assert model.rotation == 0
    assert model.percentage == pytest.approx(1.875)


def test_t30_rotation_alone_turns_over_time() -> None:
    model = known(40, -75)

    delay = model.set_rotation(0.0, 75, rotation_range=SLATS, turn_times=(1.5, 1.5))

    assert delay == pytest.approx(1.5 + 2)
    assert model.is_travelling
    assert not model.is_opening
    assert not model.is_closing
    model.advance(0.75)
    assert (model.percentage_int, model.rotation) == (40, 0)
    assert model.snapshot()["target_rotation"] == 75
    assert model.advance(1.5) is True
    assert model.rotation == 75


@pytest.mark.parametrize(
    ("start", "end", "rotation_range", "turn_time", "seconds"),
    [
        (-75, 75, SLATS, 1.6, 1.6),
        (0, 75, SLATS, 1.6, 0.8),
        (None, 75, SLATS, 1.6, 1.6),
        (-100, 75, SLATS, 1.6, 1.6),
        (-75, 75, SLATS, 0, 0),
        (0, 0, (0, 0), 1.6, 0),
    ],
)
def test_t31_turn_duration_follows_the_angle(
    start: int | None,
    end: int,
    rotation_range: tuple[float, float],
    turn_time: float,
    seconds: float,
) -> None:
    assert travel.turn_duration(start, end, rotation_range, turn_time) == pytest.approx(
        seconds
    )


def test_t32_turn_from_an_unknown_rotation_takes_the_full_turn_time() -> None:
    model = known(0, None)

    delay = model.start_move(
        0.0, 2, 40, 40, rotation_range=SLATS, turn_times=(1.5, 1.5)
    )

    # The drive takes 0.8 s, the full turn longer.
    assert delay == pytest.approx(1.5 + 2)
    assert model.rotation == 75
    assert model.snapshot()["target_rotation"] == 75


def test_t33_same_target_with_rotation_turns_and_counts_as_drive() -> None:
    model = known(40, 75)

    delay = model.start_move(
        0.0, 40, 40, 40, 0, rotation_range=SLATS, turn_times=(1.5, 1.5)
    )

    assert delay == pytest.approx(0.75 + 2)
    assert model.drive_running(0.75 + 0.4) is True
    assert model.drive_running(0.75 + 0.6) is False


def test_t34_each_direction_of_the_turn_has_its_own_time() -> None:
    model = known(0, -75)

    delay = model.start_move(
        0.0, 2, 40, 40, 0, rotation_range=SLATS, turn_times=(1.0, 2.0)
    )

    # A short drive waits for the turn to the maximum with the closing time,
    # then the slats turn back to 0 with the opening time.
    assert delay == pytest.approx(2.0 + 0.5 + 2)


def test_t35_turn_from_an_unknown_rotation_takes_the_longer_time() -> None:
    model = known(0, None)

    delay = model.start_move(
        0.0, 2, 40, 40, rotation_range=SLATS, turn_times=(1.0, 2.0)
    )

    assert delay == pytest.approx(2.0 + 2)


@pytest.mark.parametrize(("later", "expected"), [(1.9, 75), (2.1, None)])
def test_t36_rotation_runs_while_the_slats_turn(
    later: float, expected: int | None
) -> None:
    model = known(40, -75)
    model.set_rotation(0.0, 75, rotation_range=SLATS, turn_times=(1.5, 1.5))
    model.remember_rotation(0.0, 75)

    assert model.recent_rotation(later) == expected
