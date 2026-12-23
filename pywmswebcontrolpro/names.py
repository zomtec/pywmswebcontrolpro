"""Names of destinations, rooms and scenes."""

__all__ = [
    "first_name",
    "usable_name",
]


def first_name(names: object) -> object:
    """Return the first entry of the names of the gateway, None if there is none."""
    return names[0] if isinstance(names, list) and names else None


def usable_name(name: object) -> str | None:
    """Return the name as text, None if it is missing or blank."""
    if name is None or not (text := str(name)).strip():
        return None
    return text
