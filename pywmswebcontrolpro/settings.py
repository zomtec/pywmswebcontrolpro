"""Settings of an action that the user sets or the library learns."""

import math
from collections.abc import Mapping
from dataclasses import dataclass, fields
from enum import StrEnum
from typing import Any

from .travel import closed_rotations, open_rotation

__all__ = [
    "DEFAULT_TURN_TIME",
    "MAX_VALUE",
    "MIN_VALUE",
    "ROTATION_LIMIT_DEFAULT",
    "ROTATION_LIMIT_REPORTED_BY_BUG",
    "ActionSettings",
    "RotationLimits",
    "TravelDirection",
]

DEFAULT_TURN_TIME = 1.6

# Firmware bug of the WMS WebControl pro: the hub reports the rotation limits
# of slat drives as -127 and 127, the drives turn from -75 to 75. Warema knows
# the bug and has not fixed it. While the hub reports exactly these limits,
# -75 and 75 are used instead. A rotation measured beyond them widens the
# range, and the user can overwrite it. The web interface has the right limits
# and overwrites it with them if it is switched on. The workaround ends by itself when a
# firmware reports other limits and can then be removed.
ROTATION_LIMIT_REPORTED_BY_BUG = 127
ROTATION_LIMIT_DEFAULT = 75

MIN_VALUE = "minValue"
MAX_VALUE = "maxValue"


class TravelDirection(StrEnum):
    """Direction of a full drive of a cover.

    OPEN is the drive towards 0 %, CLOSE the drive towards 100 %. For an awning
    OPEN retracts and CLOSE extends.
    """

    OPEN = "open"
    CLOSE = "close"


@dataclass(frozen=True)
class ActionSettings:
    """Settings of an action that the user can change.

    A drive action has the travel times of a full drive, 0 means unknown and
    the target of a drive is then taken over at once. A rotation action has
    the turn times of the slats over the whole rotation range, 0 turns them at
    once. Like the hub, a turn to the minimum rotation, the direction of
    opening, and a turn to the maximum have a time each.
    """

    travel_time_open: float = 0.0
    travel_time_close: float = 0.0
    turn_time_open: float = DEFAULT_TURN_TIME
    turn_time_close: float = DEFAULT_TURN_TIME

    def travel_time(self, direction: TravelDirection) -> float:
        """Return the travel time of a full drive in seconds."""
        if direction is TravelDirection.OPEN:
            return self.travel_time_open
        return self.travel_time_close

    def turn_time(self, direction: TravelDirection) -> float:
        """Return the time of a turn over the whole rotation range in seconds."""
        if direction is TravelDirection.OPEN:
            return self.turn_time_open
        return self.turn_time_close

    def changed(self) -> dict[str, float]:
        """Return the settings that differ from the defaults."""
        default = type(self)()
        return {
            f.name: getattr(self, f.name)
            for f in fields(self)
            if getattr(self, f.name) != getattr(default, f.name)
        }

    @classmethod
    def from_dict(cls, data: Any) -> ActionSettings:
        """Build settings from stored data, a missing or invalid value is the default."""
        default = cls()
        if not isinstance(data, dict):
            return default
        return cls(
            **{
                f.name: _valid_seconds(data.get(f.name), getattr(default, f.name))
                for f in fields(cls)
            }
        )


def _valid_seconds(value: Any, default: float) -> float:
    if not _is_number(value):
        return default
    return float(value) if 0 <= value < math.inf else default


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _is_limit(value: Any) -> bool:
    return _is_number(value) and math.isfinite(value)


class RotationLimits:
    """Rotation limits of an action, minimum and maximum in degrees.

    The limits in use are, by priority, an overwrite, the default of the
    workaround for the firmware bug and the limits that the hub reports. An
    overwrite is set by the user or learned from a measured rotation, the two
    cannot be told apart.
    """

    def __init__(
        self,
        reported: tuple[Any, Any],
        overwrites: Mapping[str, Any] | None = None,
        *,
        workaround: bool = True,
    ) -> None:
        """Create the limits from the values of the hub and stored overwrites.

        Without workaround, for example for a drive action, the limits of the
        hub are used as reported. An overwrite that is no finite number is
        left out.
        """
        self._workaround = workaround
        self.update_reported(reported)
        self._overwrites: dict[str, float] = {
            name: value
            for name, value in (overwrites or {}).items()
            if name in (MIN_VALUE, MAX_VALUE) and _is_limit(value)
        }

    @staticmethod
    def is_range(reported: tuple[Any, Any]) -> bool:
        """Return True for two finite numbers, the minimum below the maximum."""
        return all(map(_is_limit, reported)) and reported[0] < reported[1]

    def update_reported(self, reported: tuple[Any, Any]) -> None:
        """Take over the limits that the hub reports, overwrites keep priority."""
        self._reported = reported
        self._default: dict[str, float] = {}
        if self._workaround and reported == (
            -ROTATION_LIMIT_REPORTED_BY_BUG,
            ROTATION_LIMIT_REPORTED_BY_BUG,
        ):
            self._default = {
                MIN_VALUE: -ROTATION_LIMIT_DEFAULT,
                MAX_VALUE: ROTATION_LIMIT_DEFAULT,
            }

    @property
    def reported(self) -> tuple[Any, Any]:
        """Return the limits as the hub reports them."""
        return self._reported

    @property
    def default(self) -> Mapping[str, float]:
        """Return the limits of the workaround for the firmware bug, if it applies."""
        return dict(self._default)

    @property
    def overwrites(self) -> Mapping[str, float]:
        """Return the overwritten limits, by minValue and maxValue."""
        return dict(self._overwrites)

    @property
    def range(self) -> tuple[float, float]:
        """Return the limits in use, minimum and maximum."""
        return self._limit(MIN_VALUE, 0), self._limit(MAX_VALUE, 1)

    def _limit(self, name: str, index: int) -> Any:
        if name in self._overwrites:
            return self._overwrites[name]
        return self._default.get(name, self._reported[index])

    @property
    def open_rotation(self) -> int:
        """Return the rotation of open slats, closest to 0 within the limits."""
        return open_rotation(*self.range)

    @property
    def closed_rotations(self) -> list[int]:
        """Return the rotations of closed slats, see closed_rotations in travel.py."""
        return closed_rotations(*self.range)

    def learn(self, rotation: Any) -> None:
        """Widen the limits in use to a measured rotation beyond them.

        The reported limits themselves are no real position of a drive and
        are never learned.
        """
        reported_min, reported_max = self._reported
        if not (
            _is_number(rotation)
            and _is_number(reported_min)
            and _is_number(reported_max)
            and reported_min < rotation < reported_max
        ):
            return
        minimum, maximum = self.range
        if rotation < minimum:
            self._overwrites[MIN_VALUE] = rotation
        elif rotation > maximum:
            self._overwrites[MAX_VALUE] = rotation

    def set(
        self, *, minimum: float | None = None, maximum: float | None = None
    ) -> None:
        """Overwrite one or both limits.

        Raises ValueError for a limit that is no finite number.
        """
        for value in (minimum, maximum):
            if value is not None and not _is_limit(value):
                raise ValueError(f"Rotation limit must be a finite number: {value}")
        if minimum is not None:
            self._overwrites[MIN_VALUE] = minimum
        if maximum is not None:
            self._overwrites[MAX_VALUE] = maximum

    def reset(self) -> None:
        """Remove the overwritten limits."""
        self._overwrites.clear()
