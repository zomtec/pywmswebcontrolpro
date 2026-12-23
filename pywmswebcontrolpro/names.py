"""Names of destinations, rooms and scenes."""

__all__ = [
    "first_name",
    "name_or_fallback",
]


def first_name(names: object) -> object:
    """Return the first entry of the names of the gateway, None if there is none."""
    return names[0] if isinstance(names, list) and names else None


def name_or_fallback(name: object, kind: str, id: int) -> str:
    """Return the name as text, or one made of kind and id if it is empty."""
    if name is not None and (text := str(name)).strip():
        return text
    return f"{kind} {id}"
