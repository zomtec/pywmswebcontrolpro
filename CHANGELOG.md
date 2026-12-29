# Changelog

## Unreleased

Changed:

- `RefreshStats.recent_success_rate` goes on after a restart: with a `persist` directory
  the results within `stats_window` are stored in `stats.json` of each destination.
  All other values still start again: `ok`, `busy`, `empty`, `error`, `web_interface`,
  `causes`, `success_rate`, `last_ok`, `last_result` and `last_duration` of
  `RefreshStats`.
- `Cover.drive_stats` goes on after a restart as well and only counts the drives of the
  last 30 days (`DRIVE_STATS_WINDOW`): `reached`, `missed`, `other` and `missed_drives`.
  The counters can therefore fall. With a `persist` directory the drives are stored in
  `drives.json` of each destination.

## 1.3.0rc2

Added:

- A status request after a command of a `Cover` that brings no data asks for another one:
  `RefreshOutcome.follow_up` is then 60 seconds (`UNCONFIRMED_FOLLOW_UP_DELAY`), once for
  each command.
- `Cover.drive_stats` counts how many drives reached their target and after how many the
  status shows that nothing has moved, neither the percentage nor the slats. Such a
  drive is logged as a warning and listed in `diag()`. It is not sent again. It was part
  of 1.3.0rc1 but not of 1.2.0.

## 1.2.0

Added:

- With `WebControlPro(web_interface_fallback=True)` the rotation limits of slats are read
  from the web interface of the hub, which has the real ones instead of -127 and 127.
  They replace limits that were set or learned and are stored like these.
  `WebControlPro.prepare_web_interface()` reads them together with the key, now also for
  a hub that only has slats without a drive.

## 1.1.0

Added:

- `WebControlPro(web_interface_fallback=True)`, off by default: a slat drive whose
  status is answered with radio busy is asked once more over the
  interface of the web page of the hub (`/postMessage`), which gets an answer far more
  often. It only reads, commands stay on the API. The key of this interface is read
  from the web page of the hub and stored, and read again when a new firmware has
  changed it. `WebControlPro.prepare_web_interface()` reads it ahead.
- `WebControlPro.web_interface_problem` tells why this interface does not work any more,
  for example after a new firmware. `RefreshStats.web_interface` counts the refreshes
  that got their data over it, `diag()` contains its state.

Changed:

- No status is requested from any destination while a device moves. `refresh()` waits
  for the end of the calculated movement, or 120 seconds after a drive without a travel
  time and after a scene, so it can take longer than before. `Cover.stop()` ends the
  wait, commands do not wait.

## 1.0.0

First stable version. It contains all changes since 0.11.0, from now on the versions
follow semantic versioning.

Breaking changes:

- `Cover.move()` raises `ValueError` for a percentage outside 0 to 100. Up to 0.11.0
  the value was sent to the hub.
- A cancelled command, or the last cancelled `refresh()` of a request at the hub, ends
  only after the hub answered, up to 5 seconds later. A shorter `asyncio.timeout`
  around the call therefore takes effect later.

Added:

- `Destination.blocking`, `Destination.heartbeat_error` and `Destination.fault` show the
  faults of the last status. `Destination.available` is unchanged and stays `False` while
  a fault is reported, but commands are sent regardless: an application should keep the
  device operable and show `fault` instead.
- A reported fault is checked again sooner: `RefreshOutcome.follow_up` is 60, 300 and
  900 seconds (`FAULT_FOLLOW_UP_DELAYS`), also when such a check fails, for example
  with radio busy. After these three the regular requests go on alone.
- `RotationLimits.is_range()` tells whether reported limits are a range, and
  `RotationLimits.update_reported()` takes over new limits of the hub.
- The package metadata links to the repository and the changelog, so PyPI shows
  them as project links.

Changed:

- The documentation says that for an awning 0 % is retracted and 100 % extended:
  `Cover.open()` retracts it, `Cover.close()` extends it, and `TravelDirection.OPEN`
  is the direction of retracting. The behaviour is unchanged.
- The documentation of `Action.values` no longer says that every accepted command
  changes them: the commands of a `Cover` only change `Cover.model`.

Fixed:

- `Cover.move()` and `Cover.set_rotation()` raise `ValueError` for a rotation that is
  no finite number. The rotation limits are not checked, as before.
- `Cover` and `Light` round a half up, like `SlatRotation` and measured values, instead
  of to the even number: a rotation of 0.5 is sent as 1 instead of 0, a percentage of
  50.5 as 51 instead of 50. Whole numbers are not affected.
- The `NotImplementedError` of `Destination.action` names the description and type that
  were searched for. It showed `*` for `AwningDrive` and `Percentage`, which have the
  value 0.
- A room that names a destination or a scene which the gateway does not deliver no
  longer raises a `KeyError` in `Room.destinations`, `Room.scenes` and `Room.diag()`,
  so the diagnostics work. The two properties leave such an id out, `diag()` lists it
  with `None` as name.
- `WebControlPro.refresh()` takes over changed `minValue` and `maxValue` of the actions
  of known destinations. Limits of a corrected firmware apply without a new client. Only
  finite limits with the minimum below the maximum are taken over. Set and learned
  rotation limits keep priority. The workaround for -127 and 127 is
  unchanged.
- A destination, scene or room without a name no longer makes the configuration fail
  or raises an `IndexError` later. It is named after its kind and id, for example
  `Destination 7`. A known destination keeps its name when the configuration has
  none for it, and the rest of the configuration is taken over.
- Action ids that the gateway sends as text are read as numbers, in the configuration
  and in the status, so `Destination.actions` and the covers find them. A status with
  an id that is no number is counted as error. Stored data is not affected.
- A status request that waited for another request while a command was running now keeps
  `command_spacing`: it is sent 2 seconds after the command instead of right after it,
  when the hub answers radio busy. A command of the same destination during that wait
  skips it, and the wait is no longer part of the answer time in the statistics.
- A command whose caller is cancelled while it is sent, for example by a stopped Home
  Assistant script, is no longer lost for the movement model: sending, model and
  stored state run to the end before the caller gets its `CancelledError`. A command
  that still waits to be sent is dropped as before.
- Cancelling one `refresh()` no longer cancels the other callers that share its status
  request, and an error of the request now reaches all of them. When all callers are
  cancelled, a request that still waits is not sent, and one at the hub is taken over
  and stored before the last caller gets its `CancelledError`.

## 0.11.0

Breaking changes:

- The rule when a drive and a rotation are sent together moved from the movement model
  (`travel.py`) to `Cover` (`cover.py`), the model only calculates the movement.
  `TravelSettings.combine_window`, `combine_window_untimed` and `stop_repeat_window`
  are gone: `COMBINE_WINDOW` (0.5 seconds, for drives and rotations with and without a
  travel or turn time) and `STOP_REPEAT_WINDOW` (1 second) are constants in `cover.py`.
  `CoverModel.drive_running()`, `remember_rotation()` and `recent_rotation()` are gone,
  `CoverModel.drive_target` is `Cover.drive_target`. New `CoverModel.movement_end`: the
  time when the calculated movement ends.
- `Destination.refresh()` takes the measured percentage and rotation over into the
  movement models of all drives of the destination and stores them. An application
  that still hands `RefreshOutcome.values` to `Cover.apply_measurement` gets no
  deviation any more, it uses `RefreshOutcome.follow_up` instead.
- The movement model belongs to the cover, not to the drive action: `Action.model`,
  `Action.start_move()` and `Action.apply_measurement()` are gone. `Cover.model` is the
  model, `Cover.move()` and `Cover.apply_measurement()` drive and measure it, and
  `Cover.sync()` stores its state (`Action.sync()` stores the settings only). Every
  drive action has its cover from the start, `Destination.covers` returns them by drive
  action id. `Destination.cover()` raises `NotImplementedError` for an action that is no
  drive. In the diagnostics the model is under `covers` of the destination instead of
  `model` of the action.
- `ActionSettings` and `TravelDirection` moved from `pywmswebcontrolpro.store` to the
  new module `pywmswebcontrolpro.settings`, the import from `store` is gone.
- `Action` has no untyped access any more: `action.<name>` for a field of the
  configuration (`__getattr__`, also with the prefix `wms__`) and `action["<name>"]`
  (`__getitem__`, `__setitem__`, `__delitem__`) are gone. `Action.config` returns the
  configuration of the hub and `Action.values` the values of the last status or of a
  later accepted command, both read-only. A state is set by the commands of the facades
  (`Cover`, `Light`, `Load`, `SlatRotation`), rotation limits with
  `Action.set_rotation_range()` and `Action.reset_rotation_range()`.

Added:

- The package exports its public API (`from pywmswebcontrolpro import WebControlPro,
  Cover, ...`), every module lists its public names in `__all__`, and the README has a
  section "Public API and stability": until 1.0 the API changes only with a minor
  version and every such change is listed under "Breaking changes".
- `RotationLimits` (`pywmswebcontrolpro.settings`) holds the rotation limits of an
  action: reported by the hub, the default of the workaround for the firmware bug, and
  the overwrites, set or learned. `Action` uses it for `rotation_range`,
  `set_rotation_range()`, `reset_rotation_range()`, `open_rotation` and
  `closed_rotations`. `pywmswebcontrolpro/store.py` only reads and writes the files.
- `RefreshOutcome.measurements` (by drive action id, how each cover took the status
  over), `RefreshOutcome.follow_up` (seconds until the status should be requested
  again after a deviation, at most 3 times in a row for each destination) and
  `RefreshOutcome.outdated` (a command of the destination was sent after the status
  request went to the hub, the status is not taken over). A request that waited for the
  spacing of the requests while a command of the destination was sent is not sent at
  all: `RefreshResult.SKIPPED`, not counted in the statistics, without waiting for the
  spacing after the command. Its answer would come while the command moves the cover
  and is ignored or radio busy; the command plans its own request, and a refresh after
  the command does not join the skipped one.
- `Destination.light()` and `Destination.load()` return the commands of a light (with
  dimming for a dimmer) and of a load: `turn_on()`, `turn_off()`, `set_brightness()`,
  `is_on` and `brightness`. A command keeps the state it set also when no status came
  through before, for example after a radio busy answer, waits for the other commands of
  the destination and returns the seconds until the status should be requested.
- `Destination.slat_rotation()` returns the commands of slats that turn without a slat
  drive: `set_rotation()` sends whole degrees, waits for the other commands of the
  destination, keeps the sent rotation in `rotation` until a status tells another one
  and returns the seconds until the status should be requested.
- `Destination.identify()` sends the identify command and waits for the other commands
  of the destination.
- `Scene.execute()` executes a scene and returns the seconds until the status of every
  destination should be requested (`SETTLE_AFTER_SCENE`, the delay of a drive of unknown
  duration).
- `Cover.can_stop` tells whether the destination has a stop command. Without one
  `Cover.stop()` raises `NotImplementedError`, so a user interface can leave the stop
  out.

Changed:

- A `Destination.refresh()` while a status request of the same destination waits for
  the request spacing gets the outcome of that request instead of sending its own. A
  series of commands no longer leaves one status request per command in the queue,
  each one more radio traffic.
- The example in `pywmswebcontrolpro/webcontrol.py` (`async_main_test()` and the main
  section) is gone, it used private attributes. The README has an example with the
  public API only.
- `Destination.actions` is a read-only mapping like the other collections of the
  library, the actions cannot be replaced or removed through it.
- One rule decides when a drive and a rotation are sent together: while the first
  command runs in the movement model and up to 0.5 seconds after, or, without a travel
  or turn time, up to 0.5 seconds after the hub accepted it. A drive repeats a rotation
  only while the rotation runs, not for 2 seconds after it was sent, and a rotation is
  sent with a drive only up to 0.5 seconds after its calculated end instead of 2
  seconds.
- An awning and its valance, two drives of one destination, are assumed to behave like
  a drive and its rotation (not tested on a hub): a command to one drive sends a
  running drive of the other to its target again in the same command, and the stop of
  either cover stops both models. Before, each model ran on after a command or a stop
  for the other drive.

Fixed:

- After a drive without a rotation the movement model turns the slats back to the
  rotation they had before the drive, like the hub does. Until now they stayed at the
  rotation of the direction (the minimum up, the maximum down) until the next status.
  The model keeps that rotation over drives changed while running; the library does
  not send it, since the motor turns the slats back by itself.
- `Action.set_rotation_range()` refuses a limit that is no finite number with
  `ValueError`. A stored overwrite that is no finite number, or of another value than
  `minValue` and `maxValue`, is left out when the settings are read.
- `Destination.refresh()` no longer stores before every status request. It stores
  after a status that it took over, so a rotation limit learned from the status is
  stored at once instead of with the next request or command. A request without values
  writes nothing.
- Ids of destinations, rooms and scenes are taken as numbers also when the hub sends
  them as text. `WebControlPro.dests`, `rooms` and `scenes` and the links of a room are
  keyed by `int` like the destinations and the store, so a known destination keeps its
  movement model over a refresh and finds its room.

## 0.10.1

Fixed:

- The slats of a slat drive turn to the rotation of the direction while the cover
  drives, not before it: one motor drives the cover and turns the slats, and the
  travel times include the turn. Only the turn to the rotation sent with a drive
  follows after the target. A drive ends and is polled that much earlier.

## 0.10.0

Changed:

- The slats have a turn time for each direction, like in the device settings of the
  hub: `Action.set_turn_time(direction, seconds)` with `TravelDirection.OPEN` for a
  turn to the minimum rotation and `TravelDirection.CLOSE` for a turn to the maximum.
  Both are 1.6 seconds by default. `ActionSettings.turn_time(direction)` returns one,
  `CoverModel.start_move` and `CoverModel.set_rotation` take `turn_times` (open,
  close). A turn from an unknown rotation takes the longer full turn time.
- A status request waits until 2 seconds after the last command to the hub
  (`command_spacing`, `DEFAULT_COMMAND_SPACING`). The hub accepts a command at once and
  sends it on the radio afterwards; a status request right after it was answered with
  radio busy in live tests.
- A stop within 1 second after a stop of the same cover, with no other command
  between, is not sent again (`TravelSettings.stop_repeat_window`).

## 0.9.2

Changed:

- The debug log shows a request when it is sent to the hub, not when it starts to wait
  for the request before it, and the answer with its time. Until now a command that
  waited for a running status request looked as if both went to the hub at once.
- A test checks that a command waits for a running status request: the library sends
  one request at a time to a hub.

## 0.9.1

Added:

- Debug logs of every request to the hub and its answer, of each status with its
  cause, and of the movement model after each command, measurement and end of a
  movement. Enable the logger `pywmswebcontrolpro` at level debug to follow what the
  hub reported and what the model made of it.

## 0.9.0

Added:

- Turn time of the slats: the rotation action keeps the time from the minimum to the
  maximum rotation, 1.6 seconds by default, `Action.set_turn_time` changes and stores
  it. `turn_duration` in `travel.py` calculates a turn in proportion to the angle.

Changed:

- The movement model of a slat drive turns the slats over time: before a drive to the
  rotation of the direction, after it to the rotation sent with it, and for a rotation
  alone. Measurements are ignored and the settle poll waits until the slats stand
  still. Until now the settle poll could catch slats that were still turning and show
  a rotation in between. `CoverModel.start_move` and `CoverModel.set_rotation` take the
  `rotation_range` and the `turn_time`.
- While a drive without a rotation for the end runs, the stored target rotation is the
  rotation of the direction.
- `settings.json` stores only the settings that differ from the defaults.

## 0.8.0

Breaking changes:

- `Cover.apply_measurement` is a coroutine. It stores a changed state at once, until
  now a measured value reached `state.json` only with the next status request or
  command.

## 0.7.0

Breaking changes:

- The library uses the values of the hub only: the percentage of a drive (0 open, 100
  closed) and the rotation of slats in degrees. The position and tilt of Home
  Assistant (0 to 100) are converted by the application.
- `CoverModel` keeps `percentage` and `rotation` instead of `position` and `tilt`,
  `percentage_int` replaces `position_int`, `set_rotation` replaces `set_tilt`.
  `start_move` takes the rotation for the end of the drive and the `rotation_range` of
  slats instead of `tilt`, `rotation` and `slats`. `Action.start_move` and
  `apply_measurement` take a percentage and a rotation.
- `TravelSettings.settle_tilt` is now `settle_rotation`, `position_tolerance` is now
  `percentage_tolerance`.
- Removed: `wms_percentage_to_position`, `rotation_to_tilt`, `tilt_to_rotation`,
  `open_tilt`, `closed_tilts`, `rotation_to_angle` and `tilt_angles` in `travel.py`,
  and `Action.rotation_to_tilt`, `Action.tilt_to_rotation`, `Action.open_tilt`,
  `Action.closed_tilts` and `Action.tilt_angles`. `valid_percent` in `store.py` is now
  `valid_percentage` in `travel.py`.
- `state.json` stores `percentage`, `rotation`, `target_percentage` and
  `target_rotation`. The state stored by 0.6.0 is not read, the next status request
  measures it again. Settings and rotation limits stay.

Added:

- `Destination.cover()` returns a `Cover` with the commands of a drive and its rotation:
  `move`, `open`, `close`, `set_rotation`, `open_slats`, `close_slats` and `stop`, plus
  `advance` and `apply_measurement` with the same clock. They send the command, update
  and store the movement model and return the delay until the status should be
  checked, see the README.
- A rotation during a running drive is sent together with the drive to its target, and a
  drive within 2 seconds after a rotation repeats it. The hub runs only the last command
  of a destination, so until now the rotation stopped the drive.
- Commands of one destination are sent one after the other.
- `Action.closed_rotations` and `closed_rotations` in `travel.py`, the rotations of
  closed slats with the limits in use, and `valid_rotation`.
- `CoverModel.drive_running`, `CoverModel.drive_target`, `CoverModel.pending_rotation`,
  `CoverModel.remember_rotation`, `CoverModel.recent_rotation` and the settings
  `TravelSettings.combine_window` (2 seconds) and
  `TravelSettings.combine_window_untimed` (0.5 seconds).

Changed:

- With the `rotation_range` of slats (set by `Cover` for slat drives)
  `CoverModel.start_move` shows the rotation of the direction while the drive runs, the
  minimum up and the maximum down, and keeps it after a drive without a rotation and
  after a stop.

## 0.6.0

Added:

- Tilt model of slat drives for the cover tilt of Home Assistant 2026.12, see the
  README: `Action.open_rotation`, `Action.open_tilt`, `Action.closed_tilts` and
  `Action.tilt_angles`, calculated with the rotation limits in use. The functions
  `open_rotation`, `open_tilt`, `closed_tilts`, `rotation_to_angle` and `tilt_angles`
  in `travel.py` take the limits as arguments.

## 0.5.0

Added:

- `RefreshStats.last_duration`, the seconds the hub took to answer the last status
  request of a destination.
- `RefreshStats.recent_success_rate`, the share of refreshes with data within the last
  `stats_window` (new argument of `WebControlPro`, default 24 hours).
- `RefreshStats.causes` and the argument `cause` of `Destination.refresh()`: the
  results are counted separately for regular requests and requests after a command.
- The three values are part of `diag()`.

## 0.4.0

Breaking changes:

- The stored data is kept for each destination instead of for the whole hub:
  `<destination id>/settings.json` and `<destination id>/state.json` in the persist
  directory, with an entry for each action below `actions`. The files `settings.json`
  and `state.json` of 0.3.0 in the persist directory itself are not read and not
  removed, travel times and changed rotation limits have to be set again.

Changed:

- A change only writes the file of its destination.
- A file without entries is removed, and with the last file the directory of the
  destination.
- The files of a destination are read when `WebControlPro.refresh()` creates it.

## 0.3.0

Breaking changes:

- The stored data of all actions of a hub is kept in two files of the persist
  directory, `settings.json` (travel times and overwrites) and `state.json` (last known
  position and tilt), instead of one file for each action
  (`<destination id>/<action id>.json`). The old files are not read and not removed,
  travel times and changed rotation limits have to be set again.
- `JsonStore` is replaced by `HubStore`, the store of a client that reads the files
  once and is the only place that writes them.

Added:

- `RefreshStats.success_rate`, the share of refreshes with data in percent, and
  `WebControlPro.stats`, the counters of all destinations together.

Changed:

- Only data that differs from the defaults is stored, an action without travel times,
  overwrites or a known position has no entry.
- A drive writes only `state.json`, the settings are written when they change.
- Changes of several actions of a destination are stored with one write for each file.
- An action has its stored data as soon as `WebControlPro.refresh()` created it, no
  longer after the first `sync()`.

## 0.2.1

Changed:

- A measured tilt without a position is taken over by the movement model
  (`Measurement.applied` is true). Before, the whole measurement was dropped.
- `WebControlPro.refresh()` takes over changed names of known destinations and names
  them in `ConfigChanges.renamed`.
- Packages are only built and uploaded to TestPyPI and PyPI for a tag, no longer for
  every push.

## 0.2.0

Breaking changes:

- Requests raise the errors of the library (`WebControlProConnectionError`,
  `WebControlProResponseError`) instead of `aiohttp.ClientError` and `TimeoutError`.
- An action or a scene that the gateway rejects raises `WebControlProCommandError`
  instead of returning the answer with its `errors`.
- `Destination.refresh()` does not ask again by default when the radio is busy
  (`retries=0`, was 2).
- A rotation action whose limits the hub reports as -127 and 127 uses -75 and 75
  (`minValue`, `maxValue`, `rotation_range`). `wms__minValue`, `wms__maxValue` and
  `reported_rotation_range` return the limits of the hub.
- Actions of different destinations with the same id are no longer equal.

Added:

- Workaround for the firmware bug of the rotation limits in the library: default
  limits, learning from a larger measured rotation, `Action.set_rotation_range`,
  `Action.reset_rotation_range`, `Action.rotation_to_tilt` and
  `Action.tilt_to_rotation`. The conversion is linear and sends whole numbers within
  the limits.
- Unknown enumeration values of a newer firmware become `Unknown`, unknown fields of
  the configuration are ignored.

Fixed:

- The HTTP status of an answer is checked, an answer that is no JSON object is an
  error of the library.
- A configuration that is not understood leaves the known destinations unchanged.
- A status with an error other than radio busy counts as `error` instead of `empty`
  and does not replace the last status.
- A change during the first load of the stored file no longer replaces the file with
  defaults. A change during a write is stored with the next sync.
- The stored file is written through a temporary file of its own and synced to disk.
  A failed write is logged and tried again, a file with a broken encoding or an
  invalid stored position is ignored.
- Ids of destinations and actions must be numbers, they are part of a file path.

## 0.1.2

- Keep known destinations when the configuration is read again.

## 0.1.1

- Docstrings, type hints and `py.typed`.

## 0.1.0

- First release as `pywmswebcontrolpro`, forked from `pywmspro` by Marc Hoersken.
- Refresh outcome and counters per destination, settings, movement model and stored
  state per drive action.
- The spacing of status requests is a constructor argument.
