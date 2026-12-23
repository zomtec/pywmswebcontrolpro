"""A room of the gateway with its destinations and scenes."""

from typing import TYPE_CHECKING, Any

from .names import name_or_fallback

if TYPE_CHECKING:
    from .destination import Destination
    from .scene import Scene
    from .webcontrol import WebControlPro

__all__ = [
    "Room",
]


class Room:
    """A room that groups destinations and scenes."""

    def __init__(
        self,
        control: WebControlPro,
        id: int,
        destinations: list[int],
        scenes: list[int],
        name: object = None,
        **kwargs: Any,
    ) -> None:
        self._control = control
        self._id = int(id)
        self._name = name_or_fallback(name, "Room", self._id)
        self._destination_ids = [int(dest_id) for dest_id in destinations]
        self._scene_ids = [int(scene_id) for scene_id in scenes]

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<Room {self.id}: {self}>"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Room) and self.id == other.id

    def __hash__(self) -> int:
        return hash(self.id)

    # --- Properties ---

    @property
    def host(self) -> str:
        """Return the host of the gateway."""
        return self._control.host

    @property
    def id(self) -> int:
        """Return the id of the room."""
        return self._id

    @property
    def name(self) -> str:
        """Return the name of the room."""
        return self._name

    @property
    def destinations(self) -> dict[int, Destination]:
        """Return the destinations of the room that the gateway delivers, by id."""
        return {
            dest_id: self._control.dests[dest_id]
            for dest_id in self._destination_ids
            if dest_id in self._control.dests
        }

    @property
    def scenes(self) -> dict[int, Scene]:
        """Return the scenes of the room that the gateway delivers, by id."""
        return {
            scene_id: self._control.scenes[scene_id]
            for scene_id in self._scene_ids
            if scene_id in self._control.scenes
        }

    # --- Public methods ---

    def diag(self) -> dict[str, Any]:
        """Return the room for the diagnostics.

        An id that the gateway does not deliver has no name.
        """
        return {
            "id": self.id,
            "name": self.name,
            "destinations": dict.fromkeys(self._destination_ids)
            | {dest.id: dest.name for dest in self.destinations.values()},
            "scenes": dict.fromkeys(self._scene_ids)
            | {scene.id: scene.name for scene in self.scenes.values()},
        }
