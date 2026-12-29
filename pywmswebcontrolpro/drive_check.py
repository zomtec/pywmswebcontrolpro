"""Check with the next status whether an accepted drive was executed.

The hub accepts a command without knowing whether the drive received it. In
live tests commands were lost while another request used the radio.
"""

from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from time import time
from typing import Any

from .const import WMS_WebControl_pro_API_drivingCause

__all__ = [
    "DRIVE_STATS_WINDOW",
    "MIN_CHECKED_DISTANCE",
    "DriveStats",
    "MissedDrive",
]

# Older drives are not counted, so the numbers describe the present state of the
# radio path and do not grow for years.
DRIVE_STATS_WINDOW = timedelta(days=30)
# A shorter drive is hard to tell from the tolerance of a measurement.
MIN_CHECKED_DISTANCE = 10.0
# Later the cover can have been moved back in another way.
_MAX_AGE = 5 * 60.0
_MAX_MISSED = 20
# The hub reports half percents over the web interface, the API may round them.
_ROUNDING = 0.5


class _Result(StrEnum):
    """Result of a checked drive, named like its counter in DriveStats."""

    REACHED = "reached"
    MISSED = "missed"
    OTHER = "other"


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

    def as_dict(self) -> dict[str, Any]:
        """Return the drive for diagnostics and the store."""
        return {
            **asdict(self),
            "sent_at": self.sent_at.isoformat(),
            "driving_cause": self.driving_cause.name
            if self.driving_cause is not None
            else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MissedDrive:
        """Return the drive of as_dict."""
        cause = data["driving_cause"]
        return cls(
            sent_at=datetime.fromisoformat(data["sent_at"]),
            start=data["start"],
            target=data["target"],
            measured=data["measured"],
            rotation=data["rotation"],
            driving_cause=None
            if cause is None
            else WMS_WebControl_pro_API_drivingCause[cause],
            later=data["later"],
        )


@dataclass
class DriveStats:
    """Results of the checked drives of one cover within DRIVE_STATS_WINDOW.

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
            "missed_drives": [drive.as_dict() for drive in self.missed_drives],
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
    # The Unix time at which each drive was sent, and its result.
    _results: list[tuple[int, _Result]] = field(default_factory=list)
    _missed_drives: list[MissedDrive] = field(default_factory=list)
    _pending: PendingDrive | None = None
    # The last missed drive waits for the next measurement.
    _await_later: bool = False

    @property
    def stats(self) -> DriveStats:
        """Return the results of the drives within DRIVE_STATS_WINDOW.

        A time in the future is not counted either, it was stored with a
        wrong clock or the clock is not set yet after a boot.
        """
        now = time()
        start = now - DRIVE_STATS_WINDOW.total_seconds()
        counts = Counter(result for at, result in self._results if start <= at <= now)
        return DriveStats(
            reached=counts[_Result.REACHED],
            missed=counts[_Result.MISSED],
            other=counts[_Result.OTHER],
            missed_drives=tuple(
                drive
                for drive in self._missed_drives
                if start <= drive.sent_at.timestamp() <= now
            ),
        )

    def stored(self) -> dict[str, Any]:
        """Return the results for the store, empty without a checked drive."""
        if not self._results:
            return {}
        return {
            "results": [[at, result.value] for at, result in self._results],
            "missed_drives": [drive.as_dict() for drive in self._missed_drives],
        }

    def restore(self, data: dict[str, Any]) -> None:
        """Take over the results of stored.

        Raises KeyError, TypeError or ValueError for data of another format and
        leaves the results unchanged.
        """
        results = [(int(at), _Result(result)) for at, result in data["results"]]
        missed = [MissedDrive.from_dict(drive) for drive in data["missed_drives"]]
        self._results = results
        self._missed_drives = missed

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
            self._missed_drives[-1] = replace(self._missed_drives[-1], later=percentage)
        pending, self._pending = self._pending, None
        if pending is None or now - pending.sent_at > _MAX_AGE:
            return None
        sent_at = time() - (now - pending.sent_at)
        if abs(percentage - pending.target) <= tolerance:
            self._count(sent_at, _Result.REACHED)
            return None
        if abs(percentage - pending.start) > _ROUNDING or self._slats_turned(
            pending.start_rotation, rotation
        ):
            self._count(sent_at, _Result.OTHER)
            return None
        missed = MissedDrive(
            sent_at=datetime.fromtimestamp(sent_at, UTC),
            start=pending.start,
            target=pending.target,
            measured=percentage,
            rotation=rotation,
            driving_cause=driving_cause,
        )
        self._count(sent_at, _Result.MISSED)
        self._missed_drives = [*self._missed_drives, missed][-_MAX_MISSED:]
        self._await_later = True
        return missed

    def _count(self, sent_at: float, result: _Result) -> None:
        """Add a result and forget those that are too old to be counted again."""
        start = time() - DRIVE_STATS_WINDOW.total_seconds()
        self._results = [entry for entry in self._results if entry[0] >= start]
        self._results.append((int(sent_at), result))
        self._missed_drives = [
            drive for drive in self._missed_drives if drive.sent_at.timestamp() >= start
        ]

    def _slats_turned(self, before: int | None, after: int | None) -> bool:
        """Return True unless both rotations are known and the same."""
        return self.has_slats and (before is None or before != after)
