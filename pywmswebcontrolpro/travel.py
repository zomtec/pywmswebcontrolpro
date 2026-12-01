"""Movement model of a WMS cover, free of Home Assistant imports.

The model keeps the displayed position and tilt of one cover. Commands set
the state, a running drive is interpolated linearly, and a measured value
from a status poll replaces the calculated one while the cover stands still.

Scale: position and tilt use the Home Assistant scale, 0 is closed and 100
is open. All times are seconds, "now" is a monotonic clock value.
"""

import math
from dataclasses import dataclass
from enum import StrEnum


class PositionSource(StrEnum):
    """Origin of the displayed position."""

    MEASURED = "measured"
    CALCULATED = "calculated"
    RESTORED = "restored"


@dataclass(frozen=True)
class TravelSettings:
    """Delays and tolerances of the model."""

    settle_after_travel: float = 2.0
    settle_after_stop: float = 2.0
    settle_tilt: float = 5.0
    settle_unknown_travel: float = 120.0
    position_tolerance: int = 3


@dataclass(frozen=True)
class Measurement:
    """Result of handing a measured value to the model."""

    applied: bool
    deviation: bool


def clamp_percent(value: float) -> float:
    """Limit a value to the range 0..100."""
    return max(0.0, min(100.0, float(value)))


def wms_percentage_to_position(percentage: object) -> int | None:
    """Convert a WMS percentage (0 open, 100 closed) to a position.

    Returns None if the value is missing or outside 0..100.
    """
    if isinstance(percentage, bool) or not isinstance(percentage, (int, float)):
        return None
    if percentage < 0 or percentage > 100:
        return None
    return int(100 - percentage + 0.5)


def rotation_to_tilt(rotation: float, minimum: float, maximum: float) -> int:
    """Convert a WMS rotation to a tilt, the minimum rotation is tilt 100.

    The result is limited to 0..100, so a rotation beyond the limits maps to
    the nearest end.
    """
    span = maximum - minimum
    if span <= 0:
        return 0
    return int(clamp_percent(100 * (maximum - rotation) / span) + 0.5)


def tilt_to_rotation(tilt: float, minimum: float, maximum: float) -> int:
    """Convert a tilt to a WMS rotation, tilt 100 is the minimum rotation.

    The hub reports rotations as whole numbers, so a whole number is returned.
    """
    rotation = maximum - clamp_percent(tilt) / 100 * (maximum - minimum)
    return math.floor(rotation + 0.5)


# Degrees by which an end may lie steeper than the flattest one and still count
# as closed.
CLOSED_TOLERANCE = 5


def open_rotation(minimum: float, maximum: float) -> int:
    """Return the rotation of open slats, the rotation closest to 0 within the limits.

    At rotation 0 the slats are horizontal and let the most light through.
    The hub takes whole numbers, so the result is rounded.
    """
    return math.floor(max(minimum, min(maximum, 0.0)) + 0.5)


def open_tilt(minimum: float, maximum: float) -> int:
    """Return the tilt of open slats, see open_rotation."""
    return rotation_to_tilt(open_rotation(minimum, maximum), minimum, maximum)


def closed_tilts(minimum: float, maximum: float) -> list[int]:
    """Return the tilts of closed slats, the one to close to first.

    Closed is the end where the slats lie the flattest, the largest absolute
    rotation. Slats that turn over the horizontal position close at both ends,
    so an end within CLOSED_TOLERANCE degrees of the flattest one counts too,
    which keeps nearly even limits like -75 and 78 closed at both ends. Tilt 0,
    the maximum rotation, comes first: the hub turns the slats there when it
    closes the cover. The end of the open tilt is never closed.
    """
    opened = open_tilt(minimum, maximum)
    flattest = max(abs(minimum), abs(maximum))
    return [
        tilt
        for tilt, rotation in ((0, maximum), (100, minimum))
        if flattest - abs(rotation) <= CLOSED_TOLERANCE and tilt != opened
    ]


def rotation_to_angle(rotation: float) -> int:
    """Convert a rotation to a slat angle in whole degrees from -90 to 90.

    The rotation of the hub is in degrees, 0 is horizontal.
    """
    return max(-90, min(90, math.floor(rotation + 0.5)))


def tilt_angles(minimum: float, maximum: float) -> tuple[int, int] | None:
    """Return the slat angles at tilt 0 and at tilt 100.

    Returns None if the limits do not give two different angles.
    """
    if maximum <= minimum:
        return None
    start, end = rotation_to_angle(maximum), rotation_to_angle(minimum)
    if start == end:
        return None
    return start, end


class CoverModel:
    """Displayed state of one cover."""

    def __init__(self, settings: TravelSettings | None = None) -> None:
        """Initialize an unknown cover state."""
        self.settings = settings or TravelSettings()
        self.position: float | None = None
        self.tilt: int | None = None
        self.source: PositionSource | None = None
        self._start: float | None = None
        self._target: float | None = None
        self._started_at: float | None = None
        self._duration: float | None = None
        self._pending_tilt: int | None = None

    # --- State ---

    @property
    def is_travelling(self) -> bool:
        """Return True while a drive is interpolated."""
        return self._target is not None

    @property
    def is_opening(self) -> bool:
        """Return True while an interpolated drive moves towards open."""
        return (
            self._target is not None
            and self._start is not None
            and self._target > self._start
        )

    @property
    def is_closing(self) -> bool:
        """Return True while an interpolated drive moves towards closed."""
        return (
            self._target is not None
            and self._start is not None
            and self._target < self._start
        )

    @property
    def position_int(self) -> int | None:
        """Return the displayed position as integer."""
        if self.position is None:
            return None
        return int(self.position + 0.5)

    def _clear_travel(self) -> None:
        self._start = None
        self._target = None
        self._started_at = None
        self._duration = None
        self._pending_tilt = None

    # --- Time ---

    def advance(self, now: float) -> bool:
        """Move the displayed position to the given time.

        Returns True if a drive reached its target with this call.
        """
        if (
            self._target is None
            or self._start is None
            or self._started_at is None
            or self._duration is None
        ):
            return False
        elapsed = max(0.0, now - self._started_at)
        if elapsed >= self._duration:
            self.position = self._target
            if self._pending_tilt is not None:
                self.tilt = self._pending_tilt
            self._clear_travel()
            return True
        self.position = self._start + (self._target - self._start) * (
            elapsed / self._duration
        )
        return False

    # --- Commands ---

    def start_move(
        self,
        now: float,
        target: float,
        time_open: float,
        time_close: float,
        tilt: int | None = None,
    ) -> float:
        """Handle an accepted drive command.

        Returns the delay in seconds until the settle poll.
        """
        self.advance(now)
        target = clamp_percent(target)
        start = self.position
        self._clear_travel()
        self.source = PositionSource.CALCULATED

        if start is None:
            self.position = target
            if tilt is not None:
                self.tilt = tilt
            return self.settings.settle_unknown_travel

        distance = abs(target - start)
        if distance < 0.5:
            self.position = target
            if tilt is not None:
                self.tilt = tilt
            return self.settings.settle_tilt

        full_time = time_open if target > start else time_close
        if full_time <= 0:
            self.position = target
            if tilt is not None:
                self.tilt = tilt
            return self.settings.settle_unknown_travel

        self._start = start
        self._target = target
        self._started_at = now
        self._duration = full_time * distance / 100
        self._pending_tilt = tilt
        return self._duration + self.settings.settle_after_travel

    def set_tilt(self, now: float, tilt: int) -> float:
        """Handle an accepted tilt-only command, it ends a running drive."""
        self.advance(now)
        self._clear_travel()
        self.tilt = int(clamp_percent(tilt) + 0.5)
        self.source = PositionSource.CALCULATED
        return self.settings.settle_tilt

    def stop(self, now: float) -> float:
        """Handle an accepted stop command, the displayed value freezes."""
        self.advance(now)
        self._clear_travel()
        if self.position is not None:
            self.source = PositionSource.CALCULATED
        return self.settings.settle_after_stop

    # --- Measurement and restore ---

    def apply_measurement(
        self, now: float, position: int | None, tilt: int | None
    ) -> Measurement:
        """Take over a measured value unless a drive is running.

        A tilt without a position is taken over as well, the position and its
        source stay as they are.
        """
        self.advance(now)
        if self.is_travelling:
            return Measurement(applied=False, deviation=False)
        if position is None:
            if tilt is None:
                return Measurement(applied=False, deviation=False)
            self.tilt = int(clamp_percent(tilt) + 0.5)
            return Measurement(applied=True, deviation=False)
        old = self.position
        self.position = clamp_percent(position)
        if tilt is not None:
            self.tilt = int(clamp_percent(tilt) + 0.5)
        self.source = PositionSource.MEASURED
        deviation = (
            old is not None
            and abs(self.position - old) > self.settings.position_tolerance
        )
        return Measurement(applied=True, deviation=deviation)

    def restore(
        self,
        position: float | None,
        tilt: int | None,
        target_position: float | None,
        target_tilt: int | None,
    ) -> None:
        """Take over the state stored before a restart.

        A value that is already known (measured at setup) wins.
        """
        if self.position is not None:
            return
        if target_position is not None:
            self.position = clamp_percent(target_position)
            self.tilt = target_tilt if target_tilt is not None else tilt
        elif position is not None:
            self.position = clamp_percent(position)
            self.tilt = tilt
        else:
            return
        self.source = PositionSource.RESTORED

    def snapshot(self) -> dict[str, int | None]:
        """Return the state to store for a restart."""
        return {
            "position": self.position_int,
            "tilt": self.tilt,
            "target_position": (
                int(self._target + 0.5) if self._target is not None else None
            ),
            "target_tilt": self._pending_tilt if self.is_travelling else None,
        }
