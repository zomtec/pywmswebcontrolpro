"""Movement model of a WMS cover, free of Home Assistant imports.

The model keeps the displayed percentage and rotation of one cover. Commands
set the state, a running drive is interpolated linearly, and a measured value
from a status poll replaces the calculated one while the cover stands still.

Units are those of the hub: the percentage of a drive is 0 open and 100
closed, the rotation of slats is in degrees, 0 is horizontal. All times are
seconds, "now" is a monotonic clock value.
"""

import math
from dataclasses import dataclass
from enum import StrEnum


class PositionSource(StrEnum):
    """Origin of the displayed percentage."""

    MEASURED = "measured"
    CALCULATED = "calculated"
    RESTORED = "restored"


@dataclass(frozen=True)
class TravelSettings:
    """Delays and tolerances of the model."""

    settle_after_travel: float = 2.0
    settle_after_stop: float = 2.0
    settle_rotation: float = 5.0
    settle_unknown_travel: float = 120.0
    percentage_tolerance: int = 3
    # The hub runs only the last command of a destination and aborts a running
    # one. Within these windows a drive counts as running, so a rotation is
    # sent together with it, and a drive repeats the last rotation.
    combine_window: float = 2.0
    # A drive without a calculated travel, for example without travel times,
    # counts as running only this long. Automations and scenes send their
    # commands right after each other.
    combine_window_untimed: float = 0.5


@dataclass(frozen=True)
class Measurement:
    """Result of handing a measured value to the model."""

    applied: bool
    deviation: bool


def clamp_percent(value: float) -> float:
    """Limit a value to the range 0..100."""
    return max(0.0, min(100.0, float(value)))


def valid_percentage(value: object) -> float | None:
    """Return a percentage of the hub, None if it is no number from 0 to 100."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value < 0 or value > 100:
        return None
    return float(value)


def valid_rotation(value: object) -> int | None:
    """Return a rotation of the hub as whole degrees, None if it is no number."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value):
        return None
    return math.floor(value + 0.5)


def open_rotation(minimum: float, maximum: float) -> int:
    """Return the rotation of open slats, the rotation closest to 0 within the limits.

    At rotation 0 the slats are horizontal and let the most light through.
    The hub takes whole numbers, so the result is rounded.
    """
    return math.floor(max(minimum, min(maximum, 0.0)) + 0.5)


def closed_rotations(minimum: float, maximum: float) -> list[int]:
    """Return the rotations of closed slats, the one to close to first.

    Closed is the end where the slats lie the flattest, the largest absolute
    rotation, so slats that turn evenly over the horizontal position close at
    both ends and a slat roof with uneven limits at one. The maximum comes
    first: the hub turns the slats there when it closes the cover. The end of
    the open rotation is never closed.
    """
    opened = open_rotation(minimum, maximum)
    flattest = max(abs(minimum), abs(maximum))
    ends = (math.floor(maximum + 0.5), math.floor(minimum + 0.5))
    closed = [
        rounded
        for rounded, limit in zip(ends, (maximum, minimum), strict=True)
        if abs(limit) == flattest and rounded != opened
    ]
    # A range without width has one rotation, it is open and closed.
    return closed or [ends[0]]


class CoverModel:
    """Displayed state of one cover in the units of the hub."""

    def __init__(self, settings: TravelSettings | None = None) -> None:
        """Initialize an unknown cover state."""
        self.settings = settings or TravelSettings()
        self.percentage: float | None = None
        self.rotation: int | None = None
        self.source: PositionSource | None = None
        self._start: float | None = None
        self._target: float | None = None
        self._started_at: float | None = None
        self._duration: float | None = None
        self._pending_rotation: int | None = None
        self._drive_target: float | None = None
        self._drive_accepted_at: float | None = None
        self._drive_end: float | None = None
        self._last_rotation: tuple[int, float] | None = None

    # --- State ---

    @property
    def is_travelling(self) -> bool:
        """Return True while a drive is interpolated."""
        return self._target is not None

    @property
    def is_opening(self) -> bool:
        """Return True while an interpolated drive moves towards open (0 %)."""
        return (
            self._target is not None
            and self._start is not None
            and self._target < self._start
        )

    @property
    def is_closing(self) -> bool:
        """Return True while an interpolated drive moves towards closed (100 %)."""
        return (
            self._target is not None
            and self._start is not None
            and self._target > self._start
        )

    @property
    def percentage_int(self) -> int | None:
        """Return the displayed percentage as integer."""
        if self.percentage is None:
            return None
        return int(self.percentage + 0.5)

    @property
    def pending_rotation(self) -> int | None:
        """Return the rotation sent with the running drive, if any."""
        if self._target is None:
            return None
        return self._pending_rotation

    @property
    def drive_target(self) -> float | None:
        """Return the target of the last accepted drive, None after a stop."""
        return self._drive_target

    def _clear_travel(self) -> None:
        self._start = None
        self._target = None
        self._started_at = None
        self._duration = None
        self._pending_rotation = None

    def _forget_commands(self) -> None:
        self._drive_target = None
        self._drive_accepted_at = None
        self._drive_end = None
        self._last_rotation = None

    def drive_running(self, now: float) -> bool:
        """Return True while a new rotation has to be sent with the last drive.

        That is during a calculated drive, up to combine_window after its
        calculated end and up to combine_window_untimed after the drive was
        accepted.
        """
        self.advance(now)
        if self._drive_target is None:
            return False
        if self.is_travelling:
            return True
        if (
            self._drive_end is not None
            and now - self._drive_end <= self.settings.combine_window
        ):
            return True
        return (
            self._drive_accepted_at is not None
            and now - self._drive_accepted_at <= self.settings.combine_window_untimed
        )

    def remember_rotation(self, now: float, rotation: int) -> None:
        """Keep a rotation that the user sent, a drive soon after repeats it."""
        self._last_rotation = (rotation, now)

    def recent_rotation(self, now: float) -> int | None:
        """Return the rotation sent within combine_window, if any."""
        if self._last_rotation is None:
            return None
        rotation, at = self._last_rotation
        if now - at > self.settings.combine_window:
            return None
        return rotation

    # --- Time ---

    def advance(self, now: float) -> bool:
        """Move the displayed percentage to the given time.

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
            self.percentage = self._target
            if self._pending_rotation is not None:
                self.rotation = self._pending_rotation
            self._clear_travel()
            return True
        self.percentage = self._start + (self._target - self._start) * (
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
        rotation: int | None = None,
        *,
        rotation_range: tuple[float, float] | None = None,
    ) -> float:
        """Handle an accepted drive command to a percentage.

        rotation is the rotation sent for the end of the drive. With the
        rotation range of slats, the slats show the limit of the direction
        while the cover moves, the minimum up and the maximum down, and stay
        there without a rotation for the end.

        Returns the delay in seconds until the settle poll.
        """
        self.advance(now)
        target = clamp_percent(target)
        start = self.percentage
        self._clear_travel()
        self.source = PositionSource.CALCULATED
        self._drive_target = target
        self._drive_accepted_at = now
        self._drive_end = None

        if start is None:
            self.percentage = target
            if rotation is not None:
                self.rotation = rotation
            return self.settings.settle_unknown_travel

        distance = abs(target - start)
        if distance < 0.5:
            self.percentage = target
            if rotation is not None:
                self.rotation = rotation
            return self.settings.settle_rotation

        opening = target < start
        if rotation_range is not None:
            limit = rotation_range[0] if opening else rotation_range[1]
            self.rotation = math.floor(limit + 0.5)
        full_time = time_open if opening else time_close
        if full_time <= 0:
            self.percentage = target
            if rotation is not None:
                self.rotation = rotation
            return self.settings.settle_unknown_travel

        self._start = start
        self._target = target
        self._started_at = now
        self._duration = full_time * distance / 100
        self._drive_end = now + self._duration
        self._pending_rotation = rotation
        return self._duration + self.settings.settle_after_travel

    def set_rotation(self, now: float, rotation: int) -> float:
        """Handle an accepted rotation-only command, it ends a running drive."""
        self.advance(now)
        self._clear_travel()
        self._forget_commands()
        self.rotation = rotation
        self.source = PositionSource.CALCULATED
        return self.settings.settle_rotation

    def stop(self, now: float) -> float:
        """Handle an accepted stop command, percentage and rotation freeze."""
        self.advance(now)
        self._clear_travel()
        self._forget_commands()
        if self.percentage is not None:
            self.source = PositionSource.CALCULATED
        return self.settings.settle_after_stop

    # --- Measurement and restore ---

    def apply_measurement(
        self, now: float, percentage: float | None, rotation: int | None
    ) -> Measurement:
        """Take over a measured value unless a drive is running.

        A rotation without a percentage is taken over as well, the percentage
        and its source stay as they are.
        """
        self.advance(now)
        if self.is_travelling:
            return Measurement(applied=False, deviation=False)
        if percentage is None:
            if rotation is None:
                return Measurement(applied=False, deviation=False)
            self.rotation = rotation
            return Measurement(applied=True, deviation=False)
        old = self.percentage
        self.percentage = clamp_percent(percentage)
        if rotation is not None:
            self.rotation = rotation
        self.source = PositionSource.MEASURED
        deviation = (
            old is not None
            and abs(self.percentage - old) > self.settings.percentage_tolerance
        )
        return Measurement(applied=True, deviation=deviation)

    def restore(
        self,
        percentage: float | None,
        rotation: int | None,
        target_percentage: float | None,
        target_rotation: int | None,
    ) -> None:
        """Take over the state stored before a restart.

        A value that is already known (measured at setup) wins.
        """
        if self.percentage is not None:
            return
        if target_percentage is not None:
            self.percentage = clamp_percent(target_percentage)
            self.rotation = target_rotation if target_rotation is not None else rotation
        elif percentage is not None:
            self.percentage = clamp_percent(percentage)
            self.rotation = rotation
        else:
            return
        self.source = PositionSource.RESTORED

    def snapshot(self) -> dict[str, int | None]:
        """Return the state to store for a restart."""
        return {
            "percentage": self.percentage_int,
            "rotation": self.rotation,
            "target_percentage": (
                int(self._target + 0.5) if self._target is not None else None
            ),
            "target_rotation": self._pending_rotation if self.is_travelling else None,
        }
