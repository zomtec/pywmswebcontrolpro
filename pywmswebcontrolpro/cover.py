"""Commands of a cover that keep a running drive and its rotation together.

The hub runs only the last command of a destination and aborts a running one.
A rotation during a drive is therefore sent together with the drive to its
target, and a drive soon after a rotation repeats the rotation. Commands of
one destination are sent one after the other, so each one sees the result of
the one before.
"""

import asyncio
from time import monotonic
from typing import TYPE_CHECKING

from .action import Action, ActionList
from .const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_actionType,
    WMS_WebControl_pro_API_responseType,
)
from .travel import CoverModel, Measurement

if TYPE_CHECKING:
    from .destination import Destination


class Cover:
    """A drive action of a destination and, for a slat drive, its rotation.

    Every command returns the delay in seconds until the status should be
    requested to check the result. A command that the hub rejects raises a
    WebControlProError and leaves the model unchanged.
    """

    def __init__(
        self, dest: Destination, drive: Action, rotation: Action | None
    ) -> None:
        """Create the commands, see Destination.cover."""
        self._dest = dest
        self._drive = drive
        self._rotation = rotation
        self._lock: asyncio.Lock = dest._command_lock

    @property
    def drive(self) -> Action:
        """Return the drive action."""
        return self._drive

    @property
    def rotation(self) -> Action | None:
        """Return the rotation action of a slat drive, else None."""
        return self._rotation

    @property
    def model(self) -> CoverModel:
        """Return the movement model of the drive."""
        return self._drive.model

    def advance(self) -> bool:
        """Move the displayed position to now, True if a drive ended with it."""
        return self.model.advance(monotonic())

    def apply_measurement(self, position: int | None, tilt: int | None) -> Measurement:
        """Take over a measured position or tilt unless a drive is running."""
        return self._drive.apply_measurement(monotonic(), position, tilt)

    async def move(self, position: float, tilt: int | None = None) -> float:
        """Drive to a position (0 closed, 100 open) and, if given, turn to a tilt.

        Without a tilt, a slat drive sends the first of these rotations: the
        one sent within combine_window, tilt 0 when it closes and tilt 100
        when it opens like the hub does, the one of the running drive. A tilt
        for a cover without rotation raises NotImplementedError.
        """
        async with self._lock:
            rotation: int | None = None
            remember = False
            if tilt is not None or self._rotation is not None:
                rotation, tilt, remember = self._rotation_for_move(position, tilt)
            return await self._move(position, tilt, rotation, remember)

    async def open(self) -> float:
        """Open the cover."""
        return await self.move(100)

    async def close(self) -> float:
        """Close the cover."""
        return await self.move(0)

    async def set_tilt(self, tilt: int) -> float:
        """Turn the slats to a tilt (0 closed, 100 open)."""
        rotation = self._require_rotation()
        return await self._turn(rotation.tilt_to_rotation(tilt), tilt)

    async def set_rotation(self, rotation: float) -> float:
        """Turn the slats to a rotation of the hub in degrees."""
        action = self._require_rotation()
        value = round(rotation)
        return await self._turn(value, action.rotation_to_tilt(value))

    async def open_tilt(self) -> float:
        """Turn the slats to the open tilt of the rotation limits in use."""
        rotation = self._require_rotation()
        return await self._turn(rotation.open_rotation, rotation.open_tilt)

    async def close_tilt(self) -> float:
        """Turn the slats to the first closed tilt of the rotation limits in use."""
        rotation = self._require_rotation()
        tilt = rotation.closed_tilts[0]
        return await self._turn(rotation.tilt_to_rotation(tilt), tilt)

    async def stop(self) -> float:
        """Stop the drive and the rotation, the hub has one stop for both."""
        action = self._dest.action(
            WMS_WebControl_pro_API_actionDescription.ManualCommand,
            WMS_WebControl_pro_API_actionType.Stop,
        )
        async with self._lock:
            await action.prep()(
                responseType=WMS_WebControl_pro_API_responseType.Detailed
            )
            delay = self.model.stop(monotonic())
            await self._drive.sync()
            return delay

    def _require_rotation(self) -> Action:
        if self._rotation is None:
            raise NotImplementedError(f"{self._drive} of {self._dest} cannot rotate")
        return self._rotation

    def _rotation_for_move(
        self, position: float, tilt: int | None
    ) -> tuple[int | None, int | None, bool]:
        """Return the rotation and tilt to send with a drive, and if it is the user's."""
        rotation = self._require_rotation()
        if tilt is not None:
            return rotation.tilt_to_rotation(tilt), tilt, True
        if recent := self.model.recent_rotation(monotonic()):
            return *recent, False
        if position in (0, 100):
            end_tilt = int(position)
            return rotation.tilt_to_rotation(end_tilt), end_tilt, False
        if pending := self.model.pending_rotation:
            return *pending, False
        return None, None, False

    async def _move(
        self, position: float, tilt: int | None, rotation: int | None, remember: bool
    ) -> float:
        await self._send(position, rotation)
        now = monotonic()
        delay = self._drive.start_move(
            now,
            position,
            tilt,
            rotation=rotation,
            slats=self._rotation is not None,
        )
        if remember and rotation is not None and tilt is not None:
            self.model.remember_rotation(now, rotation, tilt)
        await self._drive.sync()
        return delay

    async def _turn(self, rotation: int, tilt: int) -> float:
        async with self._lock:
            target = self.model.drive_target
            if target is not None and self.model.drive_running(monotonic()):
                return await self._move(target, tilt, rotation, True)
            await self._send(None, rotation)
            now = monotonic()
            delay = self.model.set_tilt(now, tilt)
            self.model.remember_rotation(now, rotation, tilt)
            await self._drive.sync()
            return delay

    async def _send(self, position: float | None, rotation: int | None) -> None:
        actions = ActionList(self._dest._control)
        if position is not None:
            actions += self._drive.prep(percentage=round(100 - position))
        if rotation is not None:
            actions += self._require_rotation().prep(rotation=rotation)
        await actions()
