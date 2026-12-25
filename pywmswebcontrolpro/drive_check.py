"""Check with the next status whether an accepted drive was executed.

The hub accepts a command without knowing whether the drive received it. In
live tests commands were lost while another request used the radio.
"""

from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from .const import WMS_WebControl_pro_API_drivingCause

__all__ = [
    "MIN_CHECKED_DISTANCE",
    "DriveStats",
    "MissedDrive",
]

# A shorter drive is hard to tell from the tolerance of a measurement.
MIN_CHECKED_DISTANCE = 10.0
# Later the cover can have been moved back in another way.
_MAX_AGE = 5 * 60.0
_MAX_MISSED = 20
# The hub reports half percents over the web interface, the API may round them.
_ROUNDING = 0.5


@dataclass(frozen=True)
class MissedDrive:
    """A drive after which neither the cover nor its slats had moved.

    A wind alarm that blocks the drive or a wall transmitter that moves the
    cover back look the same. driving_cause is None if the status did not
    contain it, as over the web interface. later is the next measured
    percentage without a command between: near the target, the drive was only
    late.
    """

    sent_at: datetime
    start: float
    target: float
    measured: float
    rotation: int | None
    driving_cause: WMS_WebControl_pro_API_drivingCause | None
    later: float | None = None


@dataclass
class DriveStats:
    """Results of the checked drives of one cover since the start.

    Only a drive of MIN_CHECKED_DISTANCE or more from a measured position is
    checked, and only if a status follows within five minutes without another
    command between. reached counts the drives that ended at the target and
    missed those after which nothing had moved: neither the percentage nor
    the slats, which turn first when a drive starts. other counts the rest,
    for example a drive stopped with a wall transmitter or slats without a
    measured rotation. missed_drives holds the last 20 missed ones.
    """

    reached: int = 0
    missed: int = 0
    other: int = 0
    missed_drives: tuple[MissedDrive, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """Return the counters for diagnostics."""
        return {
            "reached": self.reached,
            "missed": self.missed,
            "other": self.other,
            "missed_drives": [
                {
                    **asdict(drive),
                    "sent_at": drive.sent_at.isoformat(),
                    "driving_cause": drive.driving_cause.name
                    if drive.driving_cause is not None
                    else None,
                }
                for drive in self.missed_drives
            ],
        }


@dataclass(frozen=True)
class PendingDrive:
    """An accepted drive whose result is not measured yet, sent_at is monotonic."""

    start: float
    start_rotation: int | None
    target: float
    sent_at: float


@dataclass
class DriveCheck:
    """Compare the drives of one cover with the measurements after them."""

    has_slats: bool
    stats: DriveStats = field(default_factory=DriveStats)
    _pending: PendingDrive | None = None
    # The last missed drive waits for the next measurement.
    _await_later: bool = False

    def drop(self) -> PendingDrive | None:
        """Forget the last drive, a new command makes its result unknown."""
        pending, self._pending = self._pending, None
        self._await_later = False
        return pending

    def start(self, drive: PendingDrive) -> None:
        """Check a drive that the hub accepted."""
        if abs(drive.target - drive.start) >= MIN_CHECKED_DISTANCE:
            self._pending = drive

    def measured(
        self,
        percentage: float,
        rotation: int | None,
        tolerance: float,
        driving_cause: WMS_WebControl_pro_API_drivingCause | None,
        now: float,
    ) -> MissedDrive | None:
        """Count the result of the last drive, return it if it was missed."""
        if self._await_later:
            self._await_later = False
            *others, last = self.stats.missed_drives
            self.stats.missed_drives = (*others, replace(last, later=percentage))
        pending, self._pending = self._pending, None
        if pending is None or now - pending.sent_at > _MAX_AGE:
            return None
        if abs(percentage - pending.target) <= tolerance:
            self.stats.reached += 1
            return None
        if abs(percentage - pending.start) > _ROUNDING or self._slats_turned(
            pending.start_rotation, rotation
        ):
            self.stats.other += 1
            return None
        missed = MissedDrive(
            sent_at=datetime.now(UTC) - timedelta(seconds=now - pending.sent_at),
            start=pending.start,
            target=pending.target,
            measured=percentage,
            rotation=rotation,
            driving_cause=driving_cause,
        )
        self.stats.missed += 1
        self.stats.missed_drives = (*self.stats.missed_drives, missed)[-_MAX_MISSED:]
        self._await_later = True
        return missed

    def _slats_turned(self, before: int | None, after: int | None) -> bool:
        """Return True unless both rotations are known and the same."""
        return self.has_slats and (before is None or before != after)
