"""Persistent settings and last known state of the actions of one hub."""

import asyncio
import base64
import contextlib
import copy
import json
import logging
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import aiofiles
from aiofiles.os import path as aio_path

__all__ = [
    "DRIVES_FILE",
    "SETTINGS_FILE",
    "STATE_FILE",
    "STATS_FILE",
    "STORE_VERSION",
    "WEB_INTERFACE_FILE",
    "HubStore",
]

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1
SETTINGS_FILE = "settings.json"
STATE_FILE = "state.json"
STATS_FILE = "stats.json"
DRIVES_FILE = "drives.json"
WEB_INTERFACE_FILE = "web_interface.json"

type _Entries = dict[str, dict[str, Any]]


def _valid_entries(path: Path, data: Any) -> _Entries:
    """Return the entries of a file, without everything that has no content."""
    if not isinstance(data, dict) or data.get("version") != STORE_VERSION:
        _LOGGER.warning("Ignoring file %s with an unknown format", path)
        return {}
    actions = data.get("actions")
    if not isinstance(actions, dict):
        return {}
    return {
        action_id: entry
        for action_id, entry in actions.items()
        if isinstance(entry, dict) and entry
    }


async def _read_json(path: Path) -> Any:
    """Return the content of a file, None without a readable file."""
    if not await aio_path.exists(path):
        return None
    try:
        async with aiofiles.open(path, encoding="utf-8") as file:
            content = await file.read()
        return json.loads(content)
    except (OSError, ValueError) as err:
        _LOGGER.warning("Ignoring unreadable file %s: %r", path, err)
        return None


async def _read(path: Path) -> _Entries:
    data = await _read_json(path)
    return {} if data is None else _valid_entries(path, data)


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A temporary file of its own and a sync to disk keep the old file
    # intact if the write is interrupted.
    descriptor, temp = tempfile.mkstemp(
        dir=path.parent, prefix=f"{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)
    # The directory of a destination only exists while it has a file.
    with contextlib.suppress(OSError):
        path.parent.rmdir()


class _Document:
    """Content of one file, an entry for each action that has data."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.entries: _Entries = {}
        self.dirty = False

    def get(self, action_id: int) -> dict[str, Any]:
        """Return a copy of the entry of an action, empty if there is none."""
        return copy.deepcopy(self.entries.get(str(action_id), {}))

    def put(self, action_id: int, entry: dict[str, Any]) -> None:
        """Take over the entry of an action, an empty entry removes it."""
        if entry == self.get(action_id):
            return
        self.dirty = True
        if entry:
            self.entries[str(action_id)] = copy.deepcopy(entry)
        else:
            del self.entries[str(action_id)]

    async def load(self) -> None:
        """Read the file."""
        if self.path is not None:
            self.entries = await _read(self.path)

    def store(self) -> None:
        """Write the file, a document without entries has no file."""
        if self.path is None:
            return
        if not self.entries:
            _remove(self.path)
            return
        content = json.dumps({"version": STORE_VERSION, "actions": self.entries})
        _write(self.path, content)


class _RecentResults:
    """Content of the file with the recent refresh results of a destination."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.results: list[tuple[float, bool]] = []
        self.dirty = False

    def put(self, results: list[tuple[float, bool]]) -> None:
        """Take over the results."""
        self.results = results
        self.dirty = True

    async def load(self) -> None:
        """Read the file."""
        if self.path is None or (data := await _read_json(self.path)) is None:
            return
        if not isinstance(data, dict) or data.get("version") != STORE_VERSION:
            _LOGGER.warning("Ignoring file %s with an unknown format", self.path)
            return
        try:
            self.results = [(float(at), bool(ok)) for at, ok in data["recent"]]
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.warning("Ignoring file %s without results: %r", self.path, err)

    def store(self) -> None:
        """Write the file."""
        if self.path is None:
            return
        content = {"version": STORE_VERSION, "recent": self.results}
        _write(self.path, json.dumps(content))


class _DestinationData:
    """The documents of one destination."""

    def __init__(self, directory: Path | None) -> None:
        self.settings = _Document(directory / SETTINGS_FILE if directory else None)
        self.state = _Document(directory / STATE_FILE if directory else None)
        self.recent = _RecentResults(directory / STATS_FILE if directory else None)
        self.drives = _Document(directory / DRIVES_FILE if directory else None)
        self.loaded = False

    @property
    def documents(self) -> tuple[_Document | _RecentResults, ...]:
        """Return the settings, the state and the results of refreshes and drives."""
        return (self.settings, self.state, self.recent, self.drives)


class HubStore:
    """Stored data of all actions of one hub and the only place that writes it.

    Each destination has a directory of its own, named by its id, in the given
    directory. The settings, which change rarely and cannot be measured again,
    and the last known state, which changes with every drive, are kept in two
    files of it, the recent refresh results, which change with every refresh, in
    a third and the results of the drives in a fourth. They are read once. An
    action hands its data over and reads what was stored, only data that
    differs from the defaults gets an entry and only a destination with entries
    has a file. Writes are serialized and replace a file atomically. A file
    that cannot be read or written is logged and does not raise. Without a
    directory nothing is stored.

    The key of the web interface belongs to the hub, it has a file of its own
    in the given directory.
    """

    def __init__(self, directory: Path | None) -> None:
        """Create the store for the files below the given directory."""
        self._directory = directory
        self._destinations: dict[int, _DestinationData] = {}
        self._lock = asyncio.Lock()

    def _destination(self, dest_id: int) -> _DestinationData:
        if dest_id not in self._destinations:
            directory = self._directory / str(dest_id) if self._directory else None
            self._destinations[dest_id] = _DestinationData(directory)
        return self._destinations[dest_id]

    async def load(self, dest_ids: Iterable[int]) -> None:
        """Read the files of the given destinations, those of each only once."""
        async with self._lock:
            for dest_id in dest_ids:
                destination = self._destination(dest_id)
                if destination.loaded:
                    continue
                for document in destination.documents:
                    await document.load()
                destination.loaded = True

    def settings(self, dest_id: int, action_id: int) -> dict[str, Any]:
        """Return the stored settings of an action, empty if there are none."""
        return self._destination(dest_id).settings.get(action_id)

    def state(self, dest_id: int, action_id: int) -> dict[str, Any]:
        """Return the stored state of an action, empty if there is none."""
        return self._destination(dest_id).state.get(action_id)

    def set_settings(
        self, dest_id: int, action_id: int, settings: dict[str, Any]
    ) -> None:
        """Take over the settings of an action for the next write."""
        self._destination(dest_id).settings.put(action_id, settings)

    def set_state(self, dest_id: int, action_id: int, state: dict[str, Any]) -> None:
        """Take over the state of an action for the next write."""
        self._destination(dest_id).state.put(action_id, state)

    def drives(self, dest_id: int, action_id: int) -> dict[str, Any]:
        """Return the stored drive results of an action, empty if there are none."""
        return self._destination(dest_id).drives.get(action_id)

    def set_drives(self, dest_id: int, action_id: int, drives: dict[str, Any]) -> None:
        """Take over the drive results of an action for the next write."""
        self._destination(dest_id).drives.put(action_id, drives)

    def recent_results(self, dest_id: int) -> list[tuple[float, bool]]:
        """Return the stored refresh results, by Unix timestamp."""
        return self._destination(dest_id).recent.results

    def set_recent_results(
        self, dest_id: int, results: list[tuple[float, bool]]
    ) -> None:
        """Take over the refresh results of a destination for the next write."""
        self._destination(dest_id).recent.put(results)

    async def load_web_key(self) -> bytes:
        """Return the stored key of the web interface, empty without one."""
        if self._directory is None:
            return b""
        path = self._directory / WEB_INTERFACE_FILE
        async with self._lock:
            data = await _read_json(path)
        if data is None:
            return b""
        try:
            return base64.b64decode(data["key"], validate=True)
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.warning("Ignoring file %s without a key: %r", path, err)
            return b""

    async def save_web_key(self, key: bytes) -> None:
        """Store the key of the web interface of the hub."""
        if self._directory is None:
            return
        path = self._directory / WEB_INTERFACE_FILE
        content = {"version": STORE_VERSION, "key": base64.b64encode(key).decode()}
        async with self._lock:
            try:
                await asyncio.to_thread(_write, path, json.dumps(content))
            except OSError as err:
                _LOGGER.warning("Could not write %s: %r", path, err)

    async def flush(self) -> bool:
        """Write the files that have changes, return False if a write failed.

        A failed write is tried again with the next call.
        """
        written = True
        async with self._lock:
            for destination in list(self._destinations.values()):
                for document in destination.documents:
                    if not document.dirty:
                        continue
                    # Cleared before the write, so a change made during it is
                    # written by the next call.
                    document.dirty = False
                    try:
                        await asyncio.to_thread(document.store)
                    except OSError as err:
                        _LOGGER.warning("Could not write %s: %r", document.path, err)
                        document.dirty = True
                        written = False
        return written
