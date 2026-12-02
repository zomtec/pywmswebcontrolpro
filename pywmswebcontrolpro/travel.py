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
    # one. A command counts as running while the model moves the cover or the
    # slats and this long after, or this long after the hub accepted it when
    # the model has no travel or turn time. Meanwhile a rotation is sent
    # together with the drive and a drive repeats the rotation. Automations
    # and scenes send their commands right after each other.
    combine_window: float = 0.5
    # A second stop this soon after a stop, with no command between, is not
    # sent again: the hub already stops, it would only add radio traffic.
    stop_repeat_window: float = 1.0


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


@dataclass(frozen=True)
class _Motion:
    """A movement of the cover in two phases, each may take no time.

    One motor drives the cover and turns the slats: when the drive starts,
    the slats turn to the rotation of its direction while the cover drives.
    After the target, the slats turn to the rotation for the end.
    """

    started_at: float
    start: float
    target: float
    turn_from: int | None
    drive_rotation: int | None
    end_rotation: int | None
    first_turn: float
    drive: float
    last_turn: float

    @property
    def drive_phase(self) -> float:
        return max(self.first_turn, self.drive)

    @property
    def duration(self) -> float:
        return self.drive_phase + self.last_turn


def _between(start: int | None, end: int, share: float) -> int:
    """Return the rotation at a share of a turn, a turn from unknown ends at once."""
    if start is None:
        return end
    return math.floor(start + (end - start) * share + 0.5)


def turn_duration(
    start: int | None,
    end: int,
    rotation_range: tuple[float, float],
    turn_time: float,
) -> float:
    """Return the seconds the slats take from one rotation to another.

    turn_time is the time from the minimum to the maximum rotation. A turn
    from an unknown rotation takes the full turn time.
    """
    span = rotation_range[1] - rotation_range[0]
    if turn_time <= 0 or span <= 0:
        return 0.0
    if start is None:
        return turn_time
    return turn_time * min(1.0, abs(end - start) / span)


def _turn_time(start: int | None, end: int, turn_times: tuple[float, float]) -> float:
    """Return the turn time of the direction, the longer one from an unknown start.

    turn_times are the times to the minimum and to the maximum rotation.
    """
    if start is None:
        return max(turn_times)
    return turn_times[0] if end < start else turn_times[1]


class CoverModel:
    """Displayed state of one cover in the units of the hub."""

    def __init__(self, settings: TravelSettings | None = None) -> None:
        """Initialize an unknown cover state."""
        self.settings = settings or TravelSettings()
        self.percentage: float | None = None
        self.rotation: int | None = None
        self.source: PositionSource | None = None
        self._motion: _Motion | None = None
        self._drive_target: float | None = None
        self._drive_accepted_at: float | None = None
        self._drive_end: float | None = None
        # The rotation the user sent and the end of its turn in the model.
        self._last_rotation: tuple[int, float] | None = None

    def __repr__(self) -> str:
        """Return the state of the model for debug logs."""
        return (
            f"CoverModel(percentage={self.percentage!r}, rotation={self.rotation!r}, "
            f"source={self.source!r}, motion={self._motion!r}, "
            f"drive_target={self._drive_target!r}, drive_end={self._drive_end!r})"
        )

    # --- State ---

    @property
    def is_travelling(self) -> bool:
        """Return True while a drive or a turn of the slats is calculated."""
        return self._motion is not None

    @property
    def is_opening(self) -> bool:
        """Return True while a calculated drive moves towards open (0 %)."""
        return self._motion is not None and self._motion.target < self._motion.start

    @property
    def is_closing(self) -> bool:
        """Return True while a calculated drive moves towards closed (100 %)."""
        return self._motion is not None and self._motion.target > self._motion.start

    @property
    def percentage_int(self) -> int | None:
        """Return the displayed percentage as integer."""
        if self.percentage is None:
            return None
        return int(self.percentage + 0.5)

    @property
    def pending_rotation(self) -> int | None:
        """Return the rotation for the end of the running movement, if any."""
        if self._motion is None:
            return None
        return self._motion.end_rotation

    @property
    def drive_target(self) -> float | None:
        """Return the target of the last accepted drive, None after a stop."""
        return self._drive_target

    def _forget_commands(self) -> None:
        self._drive_target = None
        self._drive_accepted_at = None
        self._drive_end = None
        self._last_rotation = None

    def drive_running(self, now: float) -> bool:
        """Return True while a new rotation has to be sent with the last drive.

        That is while the calculated drive runs and up to combine_window after
        its calculated end, or after it was accepted.
        """
        self.advance(now)
        if self._drive_target is None:
            return False
        if self.is_travelling:
            return True
        end = (
            self._drive_end if self._drive_end is not None else self._drive_accepted_at
        )
        return end is not None and now - end <= self.settings.combine_window

    def remember_rotation(self, now: float, rotation: int) -> None:
        """Keep a rotation that the user sent, a drive while it runs repeats it.

        Call it right after the command that sent the rotation.
        """
        motion = self._motion
        end = now if motion is None else motion.started_at + motion.duration
        self._last_rotation = (rotation, max(now, end))

    def recent_rotation(self, now: float) -> int | None:
        """Return the rotation of the running command, if it brought one.

        A command runs while the model turns the slats or drives the cover
        and up to combine_window after, or after it was accepted.
        """
        if self._last_rotation is None:
            return None
        rotation, end = self._last_rotation
        if now - end > self.settings.combine_window:
            return None
        return rotation

    # --- Time ---

    def advance(self, now: float) -> bool:
        """Move the displayed percentage and rotation to the given time.

        Returns True if a movement ended with this call.
        """
        motion = self._motion
        if motion is None:
            return False
        elapsed = max(0.0, now - motion.started_at)
        if elapsed < motion.drive_phase:
            if motion.drive > 0:
                self.percentage = motion.start + (motion.target - motion.start) * min(
                    1.0, elapsed / motion.drive
                )
            if motion.drive_rotation is not None:
                self.rotation = (
                    _between(
                        motion.turn_from,
                        motion.drive_rotation,
                        min(1.0, elapsed / motion.first_turn),
                    )
                    if motion.first_turn > 0
                    else motion.drive_rotation
                )
            return False
        # A turn without a drive starts where the slats were.
        turn_start = (
            motion.turn_from if motion.drive_rotation is None else motion.drive_rotation
        )
        elapsed -= motion.drive_phase
        if motion.drive_rotation is not None:
            self.rotation = motion.drive_rotation
        self.percentage = motion.target
        if elapsed < motion.last_turn and motion.end_rotation is not None:
            self.rotation = _between(
                turn_start, motion.end_rotation, elapsed / motion.last_turn
            )
            return False
        if motion.end_rotation is not None:
            self.rotation = motion.end_rotation
        self._motion = None
        return True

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
        turn_times: tuple[float, float] = (0.0, 0.0),
    ) -> float:
        """Handle an accepted drive command to a percentage.

        rotation is the rotation sent for the end of the drive. With the
        rotation range of slats, the slats turn to the limit of the direction,
        the minimum up and the maximum down, as the drive starts, since the
        same motor turns them; the travel times include this turn. After the
        target the slats turn to the rotation for the end; without one they
        stay at the limit. turn_times are the times of the slats over the whole
        rotation range, to the minimum and to the maximum rotation.

        Returns the delay in seconds until the settle poll.
        """
        self.advance(now)
        target = clamp_percent(target)
        start = self.percentage
        self._motion = None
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
            if rotation is None:
                return self.settings.settle_rotation
            return self._turn(now, rotation, rotation_range, turn_times)

        opening = target < start
        drive_rotation: int | None = None
        first_turn = last_turn = 0.0
        if rotation_range is not None:
            limit = rotation_range[0] if opening else rotation_range[1]
            drive_rotation = math.floor(limit + 0.5)
            first_turn = turn_duration(
                self.rotation,
                drive_rotation,
                rotation_range,
                _turn_time(self.rotation, drive_rotation, turn_times),
            )
            if rotation is not None:
                last_turn = turn_duration(
                    drive_rotation,
                    rotation,
                    rotation_range,
                    _turn_time(drive_rotation, rotation, turn_times),
                )
        full_time = time_open if opening else time_close
        if full_time <= 0:
            self.percentage = target
            if rotation is not None:
                self.rotation = rotation
            elif drive_rotation is not None:
                self.rotation = drive_rotation
            return self.settings.settle_unknown_travel

        motion = _Motion(
            started_at=now,
            start=start,
            target=target,
            turn_from=self.rotation,
            drive_rotation=drive_rotation,
            end_rotation=rotation,
            first_turn=first_turn,
            drive=full_time * distance / 100,
            last_turn=last_turn,
        )
        self._motion = motion
        self._drive_end = now + motion.duration
        self.advance(now)
        return motion.duration + self.settings.settle_after_travel

    def set_rotation(
        self,
        now: float,
        rotation: int,
        *,
        rotation_range: tuple[float, float] | None = None,
        turn_times: tuple[float, float] = (0.0, 0.0),
    ) -> float:
        """Handle an accepted rotation-only command, it ends a running drive.

        With the rotation range and the turn times the slats turn over time.
        """
        self.advance(now)
        self._motion = None
        self._forget_commands()
        self.source = PositionSource.CALCULATED
        return self._turn(now, rotation, rotation_range, turn_times)

    def _turn(
        self,
        now: float,
        rotation: int,
        rotation_range: tuple[float, float] | None,
        turn_times: tuple[float, float],
    ) -> float:
        duration = (
            0.0
            if rotation_range is None or self.percentage is None
            else turn_duration(
                self.rotation,
                rotation,
                rotation_range,
                _turn_time(self.rotation, rotation, turn_times),
            )
        )
        if duration <= 0 or self.percentage is None:
            self.rotation = rotation
            return self.settings.settle_rotation
        self._motion = _Motion(
            started_at=now,
            start=self.percentage,
            target=self.percentage,
            turn_from=self.rotation,
            drive_rotation=None,
            end_rotation=rotation,
            first_turn=0.0,
            drive=0.0,
            last_turn=duration,
        )
        if self._drive_target is not None:
            self._drive_end = now + duration
        return duration + self.settings.settle_after_travel

    def stop(self, now: float) -> float:
        """Handle an accepted stop command, percentage and rotation freeze."""
        self.advance(now)
        self._motion = None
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

    def _target_rotation(self) -> int | None:
        """Return the rotation at the end of the running movement, if known."""
        if self._motion is None:
            return None
        if self._motion.end_rotation is not None:
            return self._motion.end_rotation
        return self._motion.drive_rotation

    def snapshot(self) -> dict[str, int | None]:
        """Return the state to store for a restart."""
        return {
            "percentage": self.percentage_int,
            "rotation": self.rotation,
            "target_percentage": (
                int(self._motion.target + 0.5) if self._motion is not None else None
            ),
            "target_rotation": self._target_rotation(),
        }
