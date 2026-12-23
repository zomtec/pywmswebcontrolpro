"""Commands of a light, switched and, with a dimming action, dimmed."""

from typing import TYPE_CHECKING

from .action import Action
from .switching import SwitchedDevice
from .travel import round_half_up, valid_percentage

if TYPE_CHECKING:
    from .destination import Destination

__all__ = [
    "Light",
]

PERCENTAGE = "percentage"


class Light(SwitchedDevice):
    """A light switch action and, for a dimmer, its dimming action.

    The brightness is the percentage of the hub, 0 to 100. Dimming to a
    brightness above 0 assumes the light on, to 0 off.
    """

    def __init__(
        self, dest: Destination, switch: Action, dimming: Action | None
    ) -> None:
        """Create the commands, see Destination.light."""
        super().__init__(dest, switch)
        self._dimming = dimming

    @property
    def dimming(self) -> Action | None:
        """Return the dimming action of a dimmer, else None."""
        return self._dimming

    @property
    def brightness(self) -> float | None:
        """Return the brightness in percent, None if unknown or not dimmable."""
        if self._dimming is None:
            return None
        return valid_percentage(self._dimming.values.get(PERCENTAGE))

    async def set_brightness(self, percentage: float) -> float:
        """Dim to a brightness in percent, rounded to whole numbers for the hub.

        Raises NotImplementedError for a light without a dimming action and
        ValueError for a brightness outside 0 to 100.
        """
        if self._dimming is None:
            raise NotImplementedError(f"{self} cannot dim")
        if not 0 <= percentage <= 100:
            raise ValueError(f"Brightness must be from 0 to 100: {percentage}")
        value = round_half_up(percentage)
        return await self._send(self._dimming, {PERCENTAGE: value}, on=value > 0)
