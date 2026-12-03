"""Commands of a destination that is switched on and off, a light or a load."""

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from .action import Action
from .const import WMS_WebControl_pro_API_responseType

if TYPE_CHECKING:
    from .destination import Destination

__all__ = [
    "SETTLE_AFTER_SWITCH",
    "SwitchedDevice",
]

# Seconds until the status should be requested after a switch or dim command.
SETTLE_AFTER_SWITCH = 2.0
ON_OFF_STATE = "onOffState"

_LOGGER = logging.getLogger(__name__)


class SwitchedDevice:
    """The switch action of a destination with its last known state.

    The state is the measured one of the last status, or the one that an
    accepted command set, whichever came last. It is None until either is
    known. Every command returns the delay in seconds until the status should
    be requested to check the result. A command that the hub rejects raises a
    WebControlProError and leaves the state unchanged.
    """

    def __init__(self, dest: Destination, switch: Action) -> None:
        """Create the commands, see Destination.light and Destination.load."""
        self._dest = dest
        self._switch = switch
        self._lock: asyncio.Lock = dest._command_lock

    def __str__(self) -> str:
        """Return the destination and the switch for logs."""
        return f"{self._dest} ({self._dest.id}) {self._switch}"

    @property
    def switch(self) -> Action:
        """Return the switch action."""
        return self._switch

    @property
    def is_on(self) -> bool | None:
        """Return True if switched on, None while the state is unknown."""
        state = self._switch.values.get(ON_OFF_STATE)
        return None if state is None else bool(state)

    async def turn_on(self) -> float:
        """Switch on."""
        return await self._send(self._switch, {ON_OFF_STATE: True}, on=True)

    async def turn_off(self) -> float:
        """Switch off."""
        return await self._send(self._switch, {ON_OFF_STATE: False}, on=False)

    async def _send(self, action: Action, values: dict[str, Any], *, on: bool) -> float:
        """Send values to an action and take them and the switch state over."""
        async with self._lock:
            self._dest._start_command()
            await action.prep(**values)(
                responseType=WMS_WebControl_pro_API_responseType.Detailed
            )
            action._assume(values)
            self._switch._assume({ON_OFF_STATE: on})
            _LOGGER.debug(
                "%s: sent %s to %s, poll in %.1f s",
                self,
                values,
                action,
                SETTLE_AFTER_SWITCH,
            )
            return SETTLE_AFTER_SWITCH
