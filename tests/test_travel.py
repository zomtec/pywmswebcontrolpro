"""Tests of the movement model of a cover."""

import pytest

from pywmswebcontrolpro import travel
from pywmswebcontrolpro.travel import CoverModel, PositionSource as Source


def known(position=100, tilt=100):
    model = CoverModel()
    model.apply_measurement(0.0, position, tilt)
    return model


def test_t01_conversion():
    conv = travel.wms_percentage_to_position
    assert conv(0) == 100
    assert conv(100) == 0
    assert conv(37.4) == 63
    assert conv(127.5) is None
    assert conv(-1) is None
    assert conv(None) is None
    assert conv(True) is None
    assert conv("50") is None


def test_t02_unknown_start_sets_target():
    model = CoverModel()
    delay = model.start_move(10.0, 0, 40, 50, tilt=0)
    assert delay == 120.0
    assert model.position_int == 0
    assert model.tilt == 0
    assert not model.is_travelling
    assert model.source is Source.CALCULATED


def test_t03_zero_time_sets_target():
    model = known()
    delay = model.start_move(10.0, 0, 0, 0, tilt=20)
    assert delay == 120.0
    assert model.position_int == 0
    assert model.tilt == 20
    assert not model.is_travelling


def test_t04_closing_interpolates():
    model = known(100, 100)
    delay = model.start_move(10.0, 0, 40, 50, tilt=0)
    assert delay == 52.0
    assert model.is_closing
    assert not model.is_opening
    assert model.position_int == 100
    assert model.tilt == 100
    assert model.advance(35.0) is False
    assert model.position_int == 50
    assert model.advance(59.9) is False
    assert model.position_int == 0
    assert model.is_travelling
    assert model.advance(60.0) is True
    assert model.position_int == 0
    assert model.tilt == 0
    assert not model.is_travelling
    assert model.advance(61.0) is False


def test_t05_opening_uses_open_time_and_partial_distance():
    model = known(50, 0)
    delay = model.start_move(0.0, 100, 40, 50)
    assert delay == 22.0
    assert model.is_opening
    model.advance(10.0)
    assert model.position_int == 75
    assert model.advance(20.0) is True
    assert model.position_int == 100
    assert model.tilt == 0


def test_t06_stop_freezes():
    model = known(100, 100)
    model.start_move(0.0, 0, 40, 50, tilt=0)
    delay = model.stop(12.5)
    assert delay == 2.0
    assert model.position_int == 75
    assert model.tilt == 100
    assert not model.is_travelling
    model.advance(100.0)
    assert model.position_int == 75


def test_t07_new_command_during_travel_reverses():
    model = known(100, 100)
    model.start_move(0.0, 0, 40, 50)
    delay = model.start_move(25.0, 100, 40, 50)
    assert model.is_opening
    assert delay == 22.0
    model.advance(35.0)
    assert model.position_int == 75
    assert model.advance(45.0) is True
    assert model.position_int == 100


def test_t08_same_target_no_travel():
    model = known(0, 0)
    delay = model.start_move(0.0, 0, 40, 50, tilt=30)
    assert delay == 5.0
    assert not model.is_travelling
    assert model.tilt == 30


def test_t09_tilt_command_ends_travel():
    model = known(100, 100)
    model.start_move(0.0, 0, 40, 50, tilt=0)
    delay = model.set_tilt(25.0, 40)
    assert delay == 5.0
    assert model.position_int == 50
    assert model.tilt == 40
    assert not model.is_travelling


def test_t10_measurement_ignored_during_travel():
    model = known(100, 100)
    model.start_move(0.0, 0, 40, 50)
    result = model.apply_measurement(10.0, 90, 50)
    assert result == travel.Measurement(False, False)
    assert model.position_int == 80
    assert model.source is Source.CALCULATED


def test_t11_measurement_after_travel_and_deviation():
    model = known(100, 100)
    model.start_move(0.0, 0, 40, 50, tilt=0)
    result = model.apply_measurement(52.0, 2, 5)
    assert result == travel.Measurement(True, False)
    assert model.position_int == 2
    assert model.tilt == 5
    assert model.source is Source.MEASURED
    result = model.apply_measurement(60.0, 40, 5)
    assert result == travel.Measurement(True, True)
    result = model.apply_measurement(70.0, 43, 5)
    assert result == travel.Measurement(True, False)


def test_t12_measurement_without_position():
    model = known(60, 10)
    source = model.source
    result = model.apply_measurement(5.0, None, 90)
    assert result == travel.Measurement(True, False)
    assert model.position_int == 60
    assert model.tilt == 90
    assert model.source == source


def test_t12_measurement_without_position_and_tilt():
    model = known(60, 10)
    result = model.apply_measurement(5.0, None, None)
    assert result == travel.Measurement(False, False)
    assert model.position_int == 60
    assert model.tilt == 10


def test_t12_tilt_measurement_during_a_drive_is_ignored():
    model = known(60, 10)
    model.start_move(0.0, 0, 20.0, 20.0)
    result = model.apply_measurement(5.0, None, 90)
    assert result == travel.Measurement(False, False)
    assert model.tilt == 10


def test_t13_first_measurement_is_no_deviation():
    model = CoverModel()
    assert model.apply_measurement(0.0, 0, 0) == travel.Measurement(True, False)


@pytest.mark.parametrize(
    ("known_position", "restore_args", "expected"),
    [
        (None, (40, 20, None, None), (40, 20, Source.RESTORED)),
        (None, (40, 20, 0, 5), (0, 5, Source.RESTORED)),
        (None, (40, 20, 0, None), (0, 20, Source.RESTORED)),
        (None, (None, None, None, None), (None, None, None)),
        (10, (40, 20, None, None), (10, 10, Source.MEASURED)),
    ],
)
def test_t14_restore(
    known_position: int | None,
    restore_args: tuple,
    expected: tuple,
) -> None:
    model = CoverModel() if known_position is None else known(known_position, 10)

    model.restore(*restore_args)

    assert (model.position_int, model.tilt, model.source) == expected


def test_t15_snapshot():
    model = known(100, 100)
    assert model.snapshot() == {
        "position": 100,
        "tilt": 100,
        "target_position": None,
        "target_tilt": None,
    }
    model.start_move(0.0, 0, 40, 50, tilt=0)
    model.advance(25.0)
    assert model.snapshot() == {
        "position": 50,
        "tilt": 100,
        "target_position": 0,
        "target_tilt": 0,
    }


def test_t16_stop_without_position_keeps_source():
    model = CoverModel()
    assert model.stop(1.0) == 2.0
    assert model.source is None
    assert model.position is None


def test_t17_target_is_clamped():
    model = known(50, 0)
    model.start_move(0.0, 150, 40, 50)
    model.advance(1000.0)
    assert model.position_int == 100


@pytest.mark.parametrize(
    ("start", "target", "end_tilt", "tilt_while_moving", "tilt_at_end"),
    [
        (0, 60, 50, 100, 50),
        (100, 20, 30, 0, 30),
        (0, 60, None, 100, 100),
        (100, 20, None, 0, 0),
    ],
)
def test_t18_slats_follow_the_direction_while_moving(
    start: int,
    target: int,
    end_tilt: int | None,
    tilt_while_moving: int,
    tilt_at_end: int,
) -> None:
    model = known(start, 0 if start == 0 else 100)

    model.start_move(0.0, target, 40, 40, end_tilt, rotation=0, slats=True)

    assert model.tilt == tilt_while_moving
    model.advance(10.0)
    assert model.tilt == tilt_while_moving
    assert model.advance(100.0) is True
    assert model.tilt == tilt_at_end


def test_t19_stop_keeps_the_tilt_of_the_direction() -> None:
    model = known(0, 0)
    model.start_move(0.0, 60, 40, 40, 50, rotation=0, slats=True)

    model.stop(10.0)
    model.advance(100.0)

    assert model.position_int == 25
    assert model.tilt == 100
    assert model.pending_rotation is None


def test_t20_reversal_turns_the_slats_to_the_new_direction() -> None:
    model = known(0, 0)
    model.start_move(0.0, 100, 40, 40, slats=True)

    model.start_move(10.0, 0, 40, 40, slats=True)

    assert model.tilt == 0
    assert model.is_closing


def test_t21_drive_without_travel_time_turns_the_slats_to_the_direction() -> None:
    model = known(100, 50)

    model.start_move(0.0, 0, 0, 0, slats=True)

    assert model.tilt == 0


@pytest.mark.parametrize(("pending_tilt", "restored_tilt"), [(50, 50), (None, 100)])
def test_t22_restore_during_a_drive_of_slats(
    pending_tilt: int | None, restored_tilt: int
) -> None:
    model = known(0, 0)
    model.start_move(0.0, 60, 40, 40, pending_tilt, slats=True)
    model.advance(10.0)
    restored = CoverModel()

    restored.restore(**_restore_args(model.snapshot()))

    assert (restored.position_int, restored.tilt) == (60, restored_tilt)


def _restore_args(snapshot: dict) -> dict:
    return {
        "position": snapshot["position"],
        "tilt": snapshot["tilt"],
        "target_position": snapshot["target_position"],
        "target_tilt": snapshot["target_tilt"],
    }


@pytest.mark.parametrize(
    ("travel_time", "later", "running"),
    [
        (40, 10.0, True),
        (40, 24.0 + 1.9, True),
        (40, 24.0 + 2.1, False),
        (0, 0.4, True),
        (0, 0.6, False),
    ],
)
def test_t23_drive_counts_as_running_within_the_windows(
    travel_time: float, later: float, running: bool
) -> None:
    model = known(0, 0)
    model.start_move(0.0, 60, travel_time, travel_time)

    assert model.drive_running(later) is running
    assert model.drive_target == 60


@pytest.mark.parametrize("command", ["stop", "set_tilt"])
def test_t24_stop_and_tilt_end_the_running_drive(command: str) -> None:
    model = known(0, 0)
    model.start_move(0.0, 60, 40, 40)
    model.remember_rotation(0.0, 0, 50)

    if command == "stop":
        model.stop(1.0)
    else:
        model.set_tilt(1.0, 20)

    assert model.drive_running(1.0) is False
    assert model.drive_target is None
    assert model.recent_rotation(1.0) is None


@pytest.mark.parametrize(("later", "expected"), [(1.9, (45, 20)), (2.1, None)])
def test_t25_rotation_is_recent_within_the_window(
    later: float, expected: tuple[int, int] | None
) -> None:
    model = known(0, 0)
    model.remember_rotation(0.0, 45, 20)

    assert model.recent_rotation(later) == expected


def test_t26_pending_rotation_belongs_to_the_running_drive() -> None:
    model = known(0, 0)
    model.start_move(0.0, 60, 40, 40, 50, rotation=0)

    assert model.pending_rotation == (0, 50)
    model.advance(100.0)
    assert model.pending_rotation is None


def test_t27_windows_are_settings() -> None:
    model = CoverModel(
        travel.TravelSettings(combine_window=5.0, combine_window_untimed=1.0)
    )
    model.apply_measurement(0.0, 0, 0)
    model.start_move(0.0, 60, 0, 0)
    model.remember_rotation(0.0, 45, 20)

    assert model.drive_running(0.9) is True
    assert model.recent_rotation(4.9) == (45, 20)
