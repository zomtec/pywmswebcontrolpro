"""Commands of slats that only turn, a destination without a slat drive."""

import asyncio
import logging
import math
from typing import TYPE_CHECKING

from .action import Action
from .const import WMS_WebControl_pro_API_responseType
from .travel import TravelSettings, valid_rotation

if TYPE_CHECKING:
    from .destination import Destination

__all__ = [
    "SETTLE_AFTER_ROTATION",
    "SlatRotation",
]

ROTATION = "rotation"
# Seconds until the status should be requested after a rotation.
SETTLE_AFTER_ROTATION = TravelSettings().settle_rotation

_LOGGER = logging.getLogger(__name__)


class SlatRotation:
    """The rotation action of a destination that has no slat drive.

    The rotation is in degrees. It is the measured one of the last status, or
    the one that an accepted command set, whichever came last, and None until
    either is known. A command returns the delay in seconds until the status
    should be requested to check the result. A command that the hub rejects
    raises a WebControlProError and leaves the rotation unchanged.
    """

    def __init__(self, dest: Destination, rotation: Action) -> None:
        """Create the commands, see Destination.slat_rotation."""
        self._dest = dest
        self._rotation = rotation
        self._lock: asyncio.Lock = dest._command_lock

    def __str__(self) -> str:
        """Return the destination and the action for logs."""
        return f"{self._dest} ({self._dest.id}) {self._rotation}"

    @property
    def action(self) -> Action:
        """Return the rotation action."""
        return self._rotation

    @property
    def rotation(self) -> int | None:
        """Return the rotation in degrees, None while it is unknown."""
        return valid_rotation(self._rotation.values.get(ROTATION))

    async def set_rotation(self, rotation: float) -> float:
        """Turn the slats to a rotation in degrees, rounded to whole degrees.

        A half degree rounds up, like a measured rotation. Raises ValueError
        for a rotation that is no finite number.
        """
        if not math.isfinite(rotation):
            raise ValueError(f"Rotation must be a finite number: {rotation}")
        value = math.floor(rotation + 0.5)
        async with self._lock:
            self._dest._start_command()
            await self._rotation.prep(**{ROTATION: value})(
                responseType=WMS_WebControl_pro_API_responseType.Detailed
            )
            self._rotation._assume({ROTATION: value})
            _LOGGER.debug(
                "%s: turn to %s, poll in %.1f s", self, value, SETTLE_AFTER_ROTATION
            )
            return SETTLE_AFTER_ROTATION
