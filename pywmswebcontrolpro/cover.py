"""Commands of a cover that keep a running drive and its rotation together.

The hub runs only the last command of a destination and aborts a running one.
A rotation during a drive is therefore sent together with the drive to its
target, and a drive while a rotation runs repeats the rotation. Commands of
one destination are sent one after the other, so each one sees the result of
the one before.

An awning and its valance are two drives of one destination. Their behaviour
is assumed, not seen on a hub: a command to one drive aborts a running drive
of the other, so the running drive is sent again with it, and the stop of the
destination stops both.
"""

import logging
from dataclasses import replace
from time import monotonic
from typing import TYPE_CHECKING, Any

from .action import Action, ActionList
from .const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_actionType,
    WMS_WebControl_pro_API_drivingCause,
    WMS_WebControl_pro_API_responseType,
)
from .drive_check import DriveCheck, DriveStats, PendingDrive
from .settings import TravelDirection
from .travel import (
    CoverModel,
    Measurement,
    PositionSource,
    checked_rotation,
    clamp_percent,
    round_half_up,
    valid_percentage,
    valid_rotation,
)

if TYPE_CHECKING:
    from .destination import Destination

__all__ = [
    "COMBINE_WINDOW",
    "STOP_REPEAT_WINDOW",
    "Cover",
]

# A command counts as running while the model drives the cover or turns the
# slats and this long after, or this long after the hub accepted it when the
# model has no travel or turn time. Meanwhile a rotation is sent together with
# the drive and a drive repeats the rotation. Automations and scenes send
# their commands right after each other.
COMBINE_WINDOW = 0.5
# A second stop this soon after a stop, with no command between, is not sent
# again: the hub already stops, it would only add radio traffic.
STOP_REPEAT_WINDOW = 1.0

_LOGGER = logging.getLogger(__name__)


class Cover:
    """A drive action of a destination and, for a slat drive, its rotation.

    Units are those of the hub: the percentage of the drive is 0 open and 100
    closed, for an awning 0 retracted and 100 extended. The rotation is in
    degrees. Every command returns the delay in seconds until the status should
    be requested to check the result. A command that the hub rejects raises a
    WebControlProError and leaves the model unchanged.
    """

    def __init__(
        self, dest: Destination, drive: Action, rotation: Action | None
    ) -> None:
        """Create the commands, see Destination.cover."""
        self._dest = dest
        self._drive = drive
        self._rotation = rotation
        self._store = dest._control._store
        self._model = CoverModel()
        self._restore(self._store.state(dest.id, drive.id))
        # Target of the last drive and the end of its movement in the model.
        self._sent_drive: tuple[float, float] | None = None
        # The rotation the user sent and the end of its turn in the model.
        self._sent_rotation: tuple[int, float] | None = None
        self._check = DriveCheck(has_slats=rotation is not None)
        self._restore_drives()

    def __str__(self) -> str:
        """Return the destination and the drive for logs."""
        return f"{self._dest} ({self._dest.id}) {self._drive}"

    @property
    def drive(self) -> Action:
        """Return the drive action."""
        return self._drive

    @property
    def rotation(self) -> Action | None:
        """Return the rotation action of a slat drive, else None."""
        return self._rotation

    @property
    def can_stop(self) -> bool:
        """Return True if the destination has a stop command."""
        return self._dest.hasAction(
            WMS_WebControl_pro_API_actionDescription.ManualCommand,
            WMS_WebControl_pro_API_actionType.Stop,
        )

    @property
    def model(self) -> CoverModel:
        """Return the movement model of the cover, restored after a restart."""
        return self._model

    @property
    def drive_target(self) -> float | None:
        """Return the target of the last accepted drive.

        None after a stop or a rotation without a drive.
        """
        return None if self._sent_drive is None else self._sent_drive[0]

    @property
    def drive_stats(self) -> DriveStats:
        """Return how many of the recent drives reached their target.

        Drives within DRIVE_STATS_WINDOW count, also those before a restart.
        """
        return self._check.stats

    def advance(self) -> bool:
        """Move the displayed percentage to now, True if a drive ended with it."""
        ended = self.model.advance(monotonic())
        if ended:
            _LOGGER.debug("%s: movement ended, %r", self, self.model)
        return ended

    async def apply_measurement(
        self, percentage: float | None, rotation: int | None
    ) -> Measurement:
        """Take over a measured percentage or rotation unless a drive is running.

        Destination.refresh does this for every status, this is for values
        that come from elsewhere. A change is stored at once, so the state
        after a restart is the measured one even when no command or status
        request follows.
        """
        result = self._apply(percentage, rotation)
        await self.sync()
        return result

    def _take_over(
        self,
        values: dict[int, dict[str, Any]],
        driving_cause: WMS_WebControl_pro_API_drivingCause | None,
    ) -> Measurement | None:
        """Apply the values of a status by action id, None if it has none.

        driving_cause is that of the same status, None if it has none.
        """
        drive = values.get(self._drive.id)
        percentage = valid_percentage(drive.get("percentage")) if drive else None
        rotation = None
        if self._rotation is not None and (turn := values.get(self._rotation.id)):
            rotation = valid_rotation(turn.get("rotation"))
        if percentage is None and rotation is None:
            return None
        result = self._apply(percentage, rotation)
        if result.applied and percentage is not None:
            self._check_drive(percentage, rotation, driving_cause)
        return result

    def _check_drive(
        self,
        percentage: float,
        rotation: int | None,
        driving_cause: WMS_WebControl_pro_API_drivingCause | None,
    ) -> None:
        """Compare the last drive with the values measured after it."""
        missed = self._check.measured(
            percentage,
            rotation,
            self.model.settings.percentage_tolerance,
            driving_cause,
            monotonic(),
        )
        self._store.set_drives(self._dest.id, self._drive.id, self._check.stored())
        if missed is not None:
            _LOGGER.warning(
                "%s did not drive from %s to %s %%, measured %s %%, driving cause %s",
                self,
                missed.start,
                missed.target,
                percentage,
                "unknown" if driving_cause is None else driving_cause.name,
            )

    def _apply(self, percentage: float | None, rotation: int | None) -> Measurement:
        result = self.model.apply_measurement(monotonic(), percentage, rotation)
        _LOGGER.debug(
            "%s: measured percentage %s, rotation %s, %s, %r",
            self,
            percentage,
            rotation,
            "applied" if result.applied else "ignored",
            self.model,
        )
        return result

    async def move(self, percentage: float, rotation: float | None = None) -> float:
        """Drive to a percentage and, if given, turn the slats.

        0 is open and 100 closed, for an awning 0 is retracted and 100 extended.

        Without a rotation, a slat drive sends the first of these: the
        rotation of the running command, the minimum rotation when it
        opens fully and the maximum when it closes fully like the hub does,
        the rotation sent with the running drive. Otherwise it sends none and
        the motor turns the slats back to the rotation before the drive. A
        rotation for a drive without slats raises NotImplementedError. A
        percentage outside 0 to 100 or a rotation that is no finite number
        raises ValueError and nothing is sent.
        """
        if not 0 <= percentage <= 100:
            raise ValueError(f"Percentage must be from 0 to 100: {percentage}")
        value: int | None = None
        if rotation is not None:
            self._require_rotation()
            value = checked_rotation(rotation)

        async def command() -> float:
            turn = value
            if turn is None and self._rotation is not None:
                turn = self._rotation_for_move(percentage)
            return await self._move(percentage, turn, value is not None)

        return await self._dest._run_command(command)

    async def open(self) -> float:
        """Drive to 0 %: open the cover, retract an awning."""
        return await self.move(0)

    async def close(self) -> float:
        """Drive to 100 %: close the cover, extend an awning."""
        return await self.move(100)

    async def set_rotation(self, rotation: float) -> float:
        """Turn the slats to a rotation in degrees.

        Raises ValueError for a rotation that is no finite number.
        """
        self._require_rotation()
        return await self._turn(checked_rotation(rotation))

    async def open_slats(self) -> float:
        """Turn the slats to the open rotation of the limits in use."""
        return await self._turn(self._require_rotation().open_rotation)

    async def close_slats(self) -> float:
        """Turn the slats to the first closed rotation of the limits in use."""
        return await self._turn(self._require_rotation().closed_rotations[0])

    async def stop(self) -> float:
        """Stop the drive, the rotation and the other drive of the destination.

        The hub has one stop for all of them, the models of all covers freeze.
        Raises NotImplementedError if the destination has no stop command,
        see can_stop.
        """
        action = self._dest.action(
            WMS_WebControl_pro_API_actionDescription.ManualCommand,
            WMS_WebControl_pro_API_actionType.Stop,
        )

        async def command() -> float:
            stopped_at = self._dest._stopped_at
            if (
                stopped_at is not None
                and monotonic() - stopped_at <= STOP_REPEAT_WINDOW
            ):
                _LOGGER.debug("%s: stop just sent, not sent again", self)
                return self.model.settings.settle_after_stop
            for cover in self._dest._covers.values():
                cover._check.drop()
            self._dest._start_command(confirm=True)
            await action.prep()(
                responseType=WMS_WebControl_pro_API_responseType.Detailed
            )
            now = monotonic()
            self._dest._stopped_at = now
            for cover in self._dest._covers.values():
                cover._halt(now)
            self._dest._control._stop_movements(self._dest.id)
            await self._dest.sync()
            return self.model.settings.settle_after_stop

        return await self._dest._run_command(command)

    async def sync(self) -> None:
        """Store the state of the model.

        The commands and apply_measurement do it themselves, code that
        changes the model directly calls it afterwards.
        """
        self._publish()
        await self._store.flush()

    def diag(self) -> dict[str, Any]:
        """Return the model for the diagnostics."""
        return {
            **self.model.snapshot(),
            "source": self.model.source.value if self.model.source else None,
            "drives": self._check.stats.as_dict(),
        }

    def _restore(self, state: dict[str, Any]) -> None:
        self.model.restore(
            valid_percentage(state.get("percentage")),
            valid_rotation(state.get("rotation")),
            valid_percentage(state.get("target_percentage")),
            valid_rotation(state.get("target_rotation")),
        )

    def _restore_drives(self) -> None:
        if not (stored := self._store.drives(self._dest.id, self._drive.id)):
            return
        try:
            self._check.restore(stored)
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.warning("%s: ignoring unusable stored drives: %r", self, err)

    def _publish(self) -> None:
        """Hand the state of the model to the store."""
        self._store.set_state(
            self._dest.id,
            self._drive.id,
            {k: v for k, v in self.model.snapshot().items() if v is not None},
        )

    def _require_rotation(self) -> Action:
        if self._rotation is None:
            raise NotImplementedError(f"{self._drive} of {self._dest} cannot rotate")
        return self._rotation

    def _slats(self) -> dict[str, Any]:
        """Return the rotation range and the turn time of the slats for the model."""
        if self._rotation is None:
            return {}
        return {
            "rotation_range": self._rotation.rotation_range,
            "turn_times": (
                self._rotation.settings.turn_time(TravelDirection.OPEN),
                self._rotation.settings.turn_time(TravelDirection.CLOSE),
            ),
        }

    def _rotation_for_move(self, percentage: float) -> int | None:
        """Return the rotation to send with a drive that brings none."""
        now = monotonic()
        # A movement that has ended has no pending rotation any more.
        self.model.advance(now)
        if (recent := self._recent_rotation(now)) is not None:
            return recent
        minimum, maximum = self._require_rotation().rotation_range
        if percentage == 0:
            return round_half_up(minimum)
        if percentage == 100:
            return round_half_up(maximum)
        # The motor turns the slats back by itself, sending it is not needed.
        return None if self.model.turns_back else self.model.pending_rotation

    async def _move(
        self, percentage: float, rotation: int | None, remember: bool
    ) -> float:
        replaced = self._check.drop()
        start, start_rotation = self.model.percentage, self.model.rotation
        measured = self.model.source is PositionSource.MEASURED
        await self._send(percentage, rotation)
        now = monotonic()
        if measured and start is not None:
            self._check.start(PendingDrive(start, start_rotation, percentage, now))
        elif replaced is not None and replaced.target == percentage:
            # The same drive again, for example with a rotation.
            self._check.start(replace(replaced, sent_at=now))
        delay = self.model.start_move(
            now,
            percentage,
            self._drive.settings.travel_time(TravelDirection.OPEN),
            self._drive.settings.travel_time(TravelDirection.CLOSE),
            rotation,
            **self._slats(),
        )
        end = self._movement_end(now)
        self._sent_drive = (clamp_percent(percentage), end)
        self._dest._start_movement(self._drive, delay)
        if remember and rotation is not None:
            self._sent_rotation = (rotation, end)
        _LOGGER.debug(
            "%s: drive to %s with rotation %s, poll in %.1f s, %r",
            self,
            percentage,
            rotation,
            delay,
            self.model,
        )
        await self.sync()
        return delay

    async def _turn(self, rotation: int) -> float:

        async def command() -> float:
            target = self.drive_target
            if target is not None and self._drive_running(monotonic()):
                return await self._move(target, rotation, True)
            self._check.drop()
            await self._send(None, rotation)
            now = monotonic()
            delay = self.model.set_rotation(now, rotation, **self._slats())
            self._sent_drive = None
            self._sent_rotation = (rotation, self._movement_end(now))
            self._dest._start_movement(self._drive, delay)
            _LOGGER.debug(
                "%s: turn to %s, poll in %.1f s, %r", self, rotation, delay, self.model
            )
            await self.sync()
            return delay

        return await self._dest._run_command(command)

    async def _send(self, percentage: float | None, rotation: int | None) -> None:
        actions = ActionList(self._dest._control)
        if percentage is not None:
            actions += self._drive.prep(percentage=round_half_up(percentage))
        if rotation is not None:
            actions += self._require_rotation().prep(rotation=rotation)
        now = monotonic()
        self._dest._stopped_at = None
        for cover in self._dest._covers.values():
            if cover is not self and (target := cover._running_drive(now)) is not None:
                _LOGGER.debug("%s: running drive to %s sent again", cover, target)
                actions += cover.drive.prep(percentage=round_half_up(target))
        self._dest._start_command(confirm=True)
        await actions()

    def _running_drive(self, now: float) -> float | None:
        """Return the target of a drive that a command to another drive aborts."""
        target = self.drive_target
        if target is None or not self._drive_running(now):
            return None
        return target

    def _halt(self, now: float) -> None:
        """Freeze the model, the stop of the destination ends all commands."""
        self.model.stop(now)
        self._sent_drive = None
        self._sent_rotation = None
        _LOGGER.debug("%s: stopped, %r", self, self.model)

    def _movement_end(self, now: float) -> float:
        """Return the end of the movement that a command just started, now if none."""
        end = self.model.movement_end
        return now if end is None else max(now, end)

    def _drive_running(self, now: float) -> bool:
        """Return True while a new rotation has to be sent with the last drive.

        That is while the calculated drive runs and up to COMBINE_WINDOW after
        its calculated end, or after it was accepted.
        """
        self.model.advance(now)
        if self._sent_drive is None:
            return False
        return self.model.is_travelling or now - self._sent_drive[1] <= COMBINE_WINDOW

    def _recent_rotation(self, now: float) -> int | None:
        """Return the rotation of the running command, if it brought one.

        A command runs while the model turns the slats or drives the cover
        and up to COMBINE_WINDOW after, or after it was accepted.
        """
        if self._sent_rotation is None:
            return None
        rotation, end = self._sent_rotation
        return None if now - end > COMBINE_WINDOW else rotation
