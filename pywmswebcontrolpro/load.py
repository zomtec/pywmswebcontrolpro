"""Commands of a load that is switched on and off."""

from .switching import SwitchedDevice

__all__ = [
    "Load",
]


class Load(SwitchedDevice):
    """A load switch action, see SwitchedDevice."""
