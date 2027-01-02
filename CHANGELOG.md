# Changelog

All notable changes to boneIO Black are documented in this file.

---

## Unreleased

### Changed

- **Panel.** Every list in Settings saves at once, as the inputs do: Save in an entry's
  dialog, a deletion, an import, a new Modbus device. It needed a second Save at the
  bottom of the page, and leaving the page without it lost every edit. A deletion always
  asks first, as there is no Restore after it.
- **Panel.** Leaving Settings with unsaved changes asks first: by a link, by Back, or by
  closing the browser's tab. The pages that are one form, such as MQTT, keep their Save.
- **The outputs of a Ropam NeoGSM-IP-64 alarm panel can be switched.** The import adds
  them as remote outputs, where it offered their state as an input. All are ticked to
  begin with but sirens and sounders, known by their name.
  They work in actions, groups and templates, show what the panel says, and get no
  command while it is offline. Inputs imported before stay as they are; importing the
  file again adds the outputs beside them.
- **A remote output over MQTT can have topics of its own**, for a device that is neither
  a boneIO Black nor ESPHome: `command_topic`, `topic`, `payload_on`, `payload_off` and
  `availability_topic`, in the panel as well. A command the device does not confirm
  within 5 seconds is taken back on screen. An API key reaches no alarm's output by
  such a topic.

### Fixed

- **Panel.** The Home Assistant page no longer warns that every entity will show
  twice while MQTT itself is turned off.
- **Panel.** Outputs of other devices show the name of their area, not its ID.
- **Panel.** The charts on the Sensors page keep their history when the page is
  refreshed.
- **Panel.** When a save fails, the panel says why, and the dialog it was made in stays
  open with what was typed.
- **Covers.** Saving any output no longer stops a cover that is moving. Its relay was
  turned off while the controller went on counting the position.
- **Remote inputs over MQTT.** Saving them, or importing a Ropam file, no longer leaves
  a false `Wrong topic` error in the log.

## v1.7.0 (2026-12-27)

The first stable release of the 1.7 line. It gathers what the ten development
builds below brought, each described in full under its own heading, and two fixes
of its own. See RELEASE_NOTES.md for what to do before and after the update.

**One way only:** the configuration is converted on the first start (schema 8 to
12) and 1.6 may not read it. Download a backup before updating; going back means
installing 1.6 and restoring that backup.

### 🛠️ New since 1.7.0.dev10

Both were already in 1.6.6 and were missing from the development builds of 1.7.

- **"Apply pending migrations" in the panel works.** It answered that the migration
  helper is not installed on every controller that has only the current one.
- **A controller that once ran 1.6.0.dev2 no longer stops at migration 1.6.11.** Its
  old helper is replaced before the migrations that need a newer one.

### ✨ Since 1.6.7, in short

- **Home Assistant over a native, encrypted API**, without an MQTT broker, paired
  with a one-time code (dev1). `mqtt.publish_own: false` then keeps the controller's
  own entities off the broker (dev8).
- **Permissions for every API key**, and an MCP server for AI agents with proposals,
  learning mode and diagnostics (dev1, dev3, dev8). What an alarm turns on is closed
  to API keys (dev9).
- **Another boneIO Black** over CAN (dev1), over MQTT (dev4, dev9) and over the native
  API (dev8). Zigbee2MQTT and one Remote devices screen (dev1).
- **Outputs, covers and inputs of other devices** in actions (dev4), in templates and
  energy sensors (dev6) and in groups (dev7). Inputs from a Ropam alarm panel (dev3).
- **Cover groups** (dev3), slat steps, schedules by the sun at a window, thresholds
  (dev1), delayed actions (dev5), buzzer melodies (dev9).
- **Several Modbus buses**, heat pumps, Deye inverters and more register types (dev1).
- **Alarms for a low supply voltage** (dev6) **and for overheating** (dev9).
- **The controller says why it does not start** (dev9), starts on whatever 1.6 started
  with, and names what it could not use (dev8).
- **A faster start** (dev3, dev8), documentation next to the settings (dev6), Node-RED
  started from the panel (dev10).
- **System migrations 1.6.47, 1.7.0–1.7.4, 1.7.9 and 1.7.10**, signed. Config migrations
  v8–v12.

## v1.7.0.dev10 (2026-12-27) — 1.7 development line

Tenth build of the 1.7 line, cut from `dev-1.7`: the Node-RED tab opens again, and
a stopped Node-RED can be started from the panel. Everything else is as in dev9.
Still a beta. See RELEASE_NOTES.md before installing anything.

### 🔴 Node-RED

- **The Node-RED tab opens the editor again.** Since 1.7.0.dev6 the browser refused
  the frame: the panel's security policy allowed only pages of boneio.eu in it. Until
  the update, the button that opens Node-RED in a new tab works.
- **A stopped Node-RED can be started from the panel**, in Settings → Services on
  this controller → Node-RED. One that does not start says why: Docker does not
  work, `docker-compose.yaml` no longer belongs to root, or what Docker answered.
- **The card tells starting, ending right after the start and an unreadable state
  from stopped**, and shows the end of Node-RED's log. Until now everything but a
  running container was "Stopped".

## v1.7.0.dev9 (2026-12-26) — 1.7 development line

Ninth build of the 1.7 line, cut from `dev-1.7`: the controller says why it did
not start and warns when it overheats, covers of other controllers work over MQTT
and in the panel, a buzzer can play melodies, and what an alarm turns on is
closed to API keys. Still a beta. See RELEASE_NOTES.md before installing anything.

### ⚠️ After the update

- **A command to a cover of another controller over MQTT is refused without a
  connection to the broker.** It used to wait, and moved the cover when the broker
  was back.
- **An action under `remote_inputs` with `action_output: on` or `off` without quotes
  starts to work.** Until now it did nothing, so check that you want what it does.
- **API keys can no longer change or use an output that an alarm uses**, also when it
  is a lamp. You still can in the panel, and Home Assistant switches it as before.
- **A remote cover that has not told its position is "unknown", no longer closed**,
  also for Home Assistant where a cover group has only such covers.
- **There is a new overheating alarm**, with the diagnostic sensor "Overheating" in
  Home Assistant.

### 🛟 When boneIO does not start

- **The panel's address says why**, and so does the display: an error in the configuration
  with its file and line, a crash, a damaged installation, or a start that hangs. The page
  needs no account and never shows the full message; for that, sign in to recovery or read
  the log.
- **A panel that fails no longer takes the outputs down.** boneIO used to restart over and
  over when only the panel did not work, for example with its port taken. Now the panel
  alone is started again. A browser that connected during a start and sent nothing can no
  longer keep the panel from opening.
- **An error in the panel itself shows a message** and a Reload button instead of an empty
  page, and the other pages keep working. An address the panel does not know leads to its
  first page.
- **A controller without inputs and without a working display starts.**

### 🌡️ Temperature and supply

- **The controller warns when it overheats**: after an hour above 74 °C, until it is
  back at 72 °C. It is in the log, in Settings → Maintenance → Hardware errors, in
  what an agent finds with `boneio_diagnose`, and in Home Assistant as the diagnostic
  sensor "Overheating". Only the controller's own temperature sensor counts.
- **A red banner on every page of the panel** while the controller overheats or its
  supply is too low, with the value and what to do. It folds, and goes by itself. The
  controller's temperature is red on the Sensors page.
- **Both alarms are on the display (OLED)**, with the value, for as long as they last.
  The button still shows the other screens. Only the notice of an update goes first.

### 📡 Remote devices

- **Covers of another boneIO Black over MQTT are no longer unavailable for good.** Their
  position and movement are shown as that controller tells them, also when they are
  moved there, and they are unavailable only while it is offline. Nothing changes on
  the other controller; 1.4 to 1.6 work too. The same goes for covers of ESPHome over
  MQTT, which now take a position too; of any other MQTT device the position stays
  unknown.
- **The buttons and sliders of a remote cover work in the panel**, whatever connects its
  device: each press ended in an error. One with slats has the slat controls too. Stop
  can always be pressed, as not every device tells that its cover moves; from a cover
  group it goes to every cover, reachable or not. When the device does not take a
  command, the panel says so.
- **Covers of a boneIO Black on CAN that is not added in Settings can be used as remote
  covers**. They, and its outputs, also stay usable after a save of the remote devices.
  A cover's position is known once the controller is added.
- **A remote cover that has not told its position yet is "unknown", not closed.**
  The panel says so too, without a percent, and so does Home Assistant of a cover group
  that has only such covers. A group with others leaves it out of its position but still
  sends it the commands. In a condition it still counts as closed; the log says so once.
- **A save of the remote devices keeps what is known of their covers**: position and
  slats. A new command to a remote cover also cancels the slats still to be put back.
- **Remote covers are no longer offered to other controllers**, which could not use them.
- **The form of a remote input says whose actions it sets**: those of this controller, in
  addition to what the input does on the other one.

### 🤖 AI agents (MCP)

- **What an alarm turns on, such as its siren, is yours alone.** An API key can no
  longer change, remove or switch an output that an alarm uses, or give it to a
  button, schedule, group, cover, thermostat or anything else; not as a proposal
  either. A button, schedule or threshold that switches it already keeps the input,
  time or value you set, and no key can make an action send a command to an alarm.
  You change all of it in the panel as before, and Home Assistant switches the
  output as before. While an alarm uses an output of an ESPHome or WLED device, a key
  cannot add another device of that kind; you add it in the panel. The same goes for a
  boneIO Black that may be the same one by its other link.

### 🔔 Buzzer

- **A button, sensor or schedule can play a melody on the buzzer of a boneIO Black
  1.1.** In an action that turns on the buzzer choose one of eight: Click,
  Confirmation, Error, Doorbell, Entry, Warning, Fanfare or SOS; "Play" next to it lets
  you hear it. In config.yaml it is `melody: doorbell` beside `action_output: "ON"`. The
  melody plays once, the output stays off, and it never disturbs the buzzer when that
  is on, for example as an alarm siren.

### 🖥️ Panel

- **The map on the Location page zooms again**: with its + and − buttons, which did
  nothing, and now with the mouse wheel too.
- **The "Quick Action" window fits its texts again** and no longer scrolls sideways.
- **Covers on other devices have a panel of their own**, "Remote covers", as remote
  outputs do. Grouped by area, one that has an area stays in it.
- **The buttons of a cover with slats stay inside its card.**
- **A group shows its members that no longer exist**, marked, so that they can be taken
  out: covers, outputs of a device that was removed, sensors of a thermostat.

### 🐛 Fixes

- **`action_output: on` or `off` without quotes in config.yaml no longer stops the
  start.** YAML reads it as true or false; it now means ON or OFF, in the actions of
  outputs and of virtual switches.
- **With MQTT off, automations that fail to start are tried again**, as with a broker.
  A template that does not start no longer keeps the others, or irrigation, from
  starting.

### 🔌 Modbus

- **A changed or damaged Modbus definition file is named**, with what helps: installing
  this version of the application again.

## v1.7.0.dev8 (2026-12-26) — 1.7 development line

Eighth build of the 1.7 line, cut from `dev-1.7`: another boneIO Black can be
paired and used over the native API, the controller starts faster, and there
are many fixes to updating, saving, alarms and watering. Still a beta. See
RELEASE_NOTES.md before installing anything.

### ⚠️ After the update

Worth a look on every controller; the rest needs nothing from you.

- **Alarm: "Allow control from the panel" now holds after a restart.** It was lost at
  each restart. An alarm where it was ever switched on can be armed and disarmed in
  the panel again, by every account, and without a code if the alarm has none.
- **A triggered alarm sounds again after a restart or a power cut**, for its full
  time, until you disarm it.
- **`probability` on an action works.** Until now the action always ran. Remove it
  from an action that should run every time.
- **The shortest and longest hold of a long press hold after a restart.** Until now
  they worked only until the next restart, and then the action ran on every long press.
- **Actions that nobody can run are taken out of config.yaml**: those without a target
  or with a misspelt key, such as `acton: output`. They never did anything. Settings →
  Maintenance → Hardware errors lists each until the next restart, and the original is
  in the `backups` folder, for example in `backups/config.yaml.pre-v8`.
- **Watering times such as `18:00:00` or `18` are read as they are meant.** Schedules
  written so did not water at that time before. A time that does not read, such as
  `noon`, waters no more at 06:00: that run is left out and listed.
- **At every start the valves and pumps of irrigation that is not running are turned
  off**, and so is the relay of a gate.
- **A remote input's action with `repeat` and no `repeat_interval` repeats every 0.8 s**,
  as everywhere else. It was 1 s.
- **If you ran a development build of 1.7:**
  - Look under `remote_inputs` in config.yaml for a `delay` or `transition` that is a
    bare number, and give it its unit. 1.6 took `delay: 120` there for two minutes,
    1.7 for 0.12 s. An update from 1.6 writes `120s`; a development build has already
    passed that step.
  - Actions that named their output or cover by `pin`, as configurations from before
    1.0 do, were removed. They are in the `.pre-v8` copy in `backups`. An update from
    1.6 keeps them, as `boneio_output` or `boneio_cover`.

### 🛠️ The update

- **Whatever configuration 1.6 started with, the update starts with.** A delay below 0,
  two groups with one ID, a schedule whose only action is on a device that is gone and
  the like ended in recovery mode. The controller now starts without the part that does
  not read, leaves it in config.yaml and lists the place under Settings → Maintenance →
  Hardware errors. The same goes for a misspelt key you write into config.yaml after the
  update. A save still refuses it. An empty field, such as `min_duration:`, is nothing
  written. The one exception: a file with keys or passwords may not be included, see
  Security.
- **An upgrade never leaves a config.yaml that does not load**, nor half of one after a
  power cut or with a full disk. Going back to an older 1.7 warns you when that version
  would not start on the files.

### 🚨 Alarm, heating, gates and irrigation

- **Saving one template leaves the others running.** A save of a thermostat used to
  silence a sounding siren, break off an entry or exit delay and stop watering. An alarm
  that is itself changed still starts from its last armed or disarmed state.
- **An alarm goes on when one of its outputs is deleted or comes back.** The missing
  output is named. One that is there again joins at once, and sounds if the alarm is
  triggered; once the alarm has ended it stays off.
- **After a power cut or a restart nothing is left on without an end.** A triggered
  alarm goes on and then is as before, an entry delay starts anew, and a heater stays on
  until its thermostat knows the temperature, at most 5 minutes. An interrupted watering
  cycle does not go on. A siren on another device sounds once that device is connected,
  except over MQTT, which does not tell whether the command arrived.
- **No siren, heater, gate relay, valve or pump stays on after a change** made just as it
  was being switched. A pause of the watering turns off the pump too, and so does a next
  valve that may not open.
- **Two thermostats can share one heater, and two alarms one siren.** It stays on until
  the last one is done with it.
- **Disarming leaves alone what the alarm did not turn on.** A triggered alarm cannot be
  armed before it is disarmed.
- **A PIN typed into config.yaml is hashed where it stands**, and the comments of the
  section stay, unless the PINs are in a file of their own or use YAML anchors. One
  without quotes is hidden from read-only accounts and API keys too.

### 💾 Saving

- **The panel says when not everything saved works, and why.** One wrong entry no longer
  costs the others: each that does not work is named at the top of the panel and under
  Hardware errors until it is put right. So is what did not come up at a start, and a
  remote output or input whose device is not in the remote devices.
- **A save applies the same settings as a restart.** Conditions such as "30 minutes after
  sunset", offsets of schedules, and durations without a unit were read differently after
  a save: a cover could keep its relay on for hours. The click sequences a remote input
  sends over MQTT hold after a restart now.
- **ADC and 1-Wire sensors take a save at once.** Saving 1-Wire sensors could end the
  application. A sensor whose reading fails shows no value and is read again a minute
  later.
- **config.yaml stays as you wrote it.** Comments at the left margin inside a section are
  kept, above it, and a number kept in secrets.yaml keeps its `!secret`.
- **Settings → Backups loads a whole configuration from one YAML text**, for example from
  the demo. The panel shows what would change and saves the sections you tick, after a
  backup. Board, broker, panel and access settings stay as they are.

### 🤖 AI agents (MCP)

- **An agent adds, changes and removes single entries**, and the rest of the file stays as
  it is. It is told what still uses a removed entry and which fields the controller does
  not know. Two proposals for one section can both be approved. Over HTTP:
  `POST /api/config/{section}/entries`.
- **An agent sets thermostats, gates and irrigation.** An alarm and its codes stay yours:
  no key and no proposal changes one, or gives its outputs to a thermostat, a gate or
  irrigation. A key that may save can still use or change such an output elsewhere: in a
  button action, a schedule, a group or the output's own settings.
- **An agent finds out what is wrong**: `boneio_diagnose` names what does not work now
  and what to do about it. `boneio_recent_problems` gives a key that may propose or save
  the recent warnings, without names and values.
- **A save answers whether it is applied**, and if not, why. What an unexpected error or
  a broken configuration quotes, only an administrator reads.

### 🔌 Inputs and outputs

- **Outputs on a PCF8575 come back as they were saved.** They used to be the other way
  round. The relays of a cover always start released, and of two interlocked outputs
  saved as on only the first comes on.
- **An output that fails to be set up works on as before the save.** One deleted while an
  alarm, watering, heating or a timer had it on is turned off when that ends, and stays
  off when it is added back. If its terminal has another output by then, the watering,
  thermostat or gate that still names the old one does not switch it. A LED on a PCA9685
  works without `percentage_default_brightness`.
- **Limits of a long press:** after a double or single click the hold that follows counts,
  and 0 is no limit. For a button on a CAN module or on another boneIO Black over CAN the
  time of a hold is not known, and the panel says so.
- **A remote button held while something is saved is not held for another half a minute**
  after it is released.
- **The input editor's AI assistant keeps the whole action**: conditions, delays,
  `probability` and the target of a virtual switch.
- **An output that drives a cover has a button that opens the cover.**
- **The map on the Location page shows the map again.** OpenStreetMap blocked its tiles.
  They now send the address the panel is opened at, and nothing else.

### 🔗 Another boneIO Black over the native API

- **Controllers can be paired, without a broker.** "Add a boneIO Black controller" on
  the Remote devices screen finds controllers on the network or takes an address, and
  asks for the pairing code that the other one shows under Settings → API access. The
  native API has to be on there.
- **Its outputs, covers and inputs are used like any other remote ones.** Outputs and
  covers are picked by name in actions and show their state. A button of the other
  controller runs actions here.
- **Nothing late runs.** After a link that stalled, an old press does not open a gate
  and an old command does not start anything. Stopping and turning off are carried out
  however late, and a momentary output whose answer comes late still turns off. An armed
  alarm and a gate still hear of a door that opened meanwhile.
- **A controller that changes its address is found again** by its serial.
- **The key it gets is limited** to that controller's own outputs, groups, covers,
  inputs and virtual switches, those hidden from Home Assistant included, and can be
  revoked there.

### ⚡ Faster start

- **Inputs and CAN start before the web server**, and the panel opens before all of its
  routes are built. Parts that are not used are loaded only when needed.
- **System migrations 1.7.0–1.7.4, 1.7.9 and 1.7.10** prepare GPIO, I2C and the CAN
  driver earlier, give the start page and boneIO the processor first, delay Docker where
  Caddy runs natively, and no longer make boneIO wait for the local broker. They take
  effect the next time the controller boots. On a test 1.1 controller the inputs
  answered about 55 s after the kernel started.
- **The ADC is read when its driver loads after boneIO**, without a restart.
- **A slow panel no longer delays events for the others**, and a damaged usage history
  is set aside instead of stopping the start.

### 📡 MQTT, CAN and remote devices

- **`mqtt.publish_own: false` uses the broker without publishing this controller**:
  no states, events or discovery. What it left retained is cleared once. Settings →
  MQTT has the switch. Pair Home Assistant over the native API first: the entities it
  has over MQTT disappear. It takes effect after a restart.
- **Virtual energy totals survive a restart without a broker**, also a restart from the
  panel and an update. An older version reads them only from the broker.
- **One long press of another controller's button runs its long action once**, over CAN
  and over MQTT, unless the action repeats, and a lost or briefly delayed report does
  not make it two presses or none.
- **An OFF that did not arrive at a remote output** is sent later only to a lamp that
  may be on.
- **A boneIO Black added from discovery keeps its output types, covers and tilt**, and
  inputs of an MQTT device can be added from the panel.
- **A slat step with a size works on a cover of a slave controller** over CAN.
- **A remote cover shown in Home Assistant no longer stops the announcements** of what
  comes after it.
- **With `send_boneio_autodiscovery` off, a reload no longer announces the controller**
  to the others.
- **The scan finds CANopen modules when more than one waits for a number.**

### 🖥️ Panel, saving and backups

- **A change made elsewhere is no longer undone by an open panel.** It takes the stored
  version, or keeps your unsaved edits and says that the section was changed. Saving one
  section keeps what is unsaved in the others.
- **A configuration that does not load can be repaired from the panel**: the file
  editor, backups and factory reset still open.
- **Deleting an output no longer removes triple clicks and click sequences from
  inputs**, or the actions of a cover with the same id.
- **Deleting an entry no longer changes the values of the ones after it** on the next
  save.
- **Automatic turn-off works after the outputs were saved.** It used to fail until a
  restart, with the output left on.
- **A new controller configuration starts with clean states**, and restoring the backup
  of a factory reset made by this version brings the old ones back.

### 🔒 Security

- **`!include` refuses the files that hold keys and passwords**, such as `users.json`,
  `api_keys.json` and `secrets.yaml`. A configuration that includes one does not load
  until that line is removed. `!secret` works as before.
- **The diagnostic bundle no longer carries passwords** from a configuration file that
  does not parse.

## v1.7.0.dev7 (2026-12-21) — 1.7 development line

Seventh build of the 1.7 line, cut from `dev-1.7`: cover and output groups can
use devices of other controllers, plus a few panel fixes. Still a beta. See
RELEASE_NOTES.md before installing anything.

### 🪟 Groups with remote devices

- **Cover Groups offer the covers of other devices too.** A boneIO Black over
  MQTT or CAN, ESPHome and Zigbee covers that have no `remote_outputs` entry
  are listed under the device's name; picking one creates the entry when the
  group is saved. The picker marks each item as a cover or a venetian blind,
  remote ones with a 📡.
- **Output Groups offer the outputs of other devices too**, the same way. A
  remote output without an id used to be saved into the group under an id with
  hyphens that the controller did not know, so the group never moved it.
- **A new `remote_outputs` entry made from a group no longer takes the id of
  the group.** An older member with hyphens in its id stays visible in the form
  and is saved under the right id.

### 🖥️ Panel

- **"Go to settings" on the card of a virtual switch opens that switch.** The
  card appears after a long press on the Outputs page; the link used to land on
  the list.
- **A group in Templates is as wide as its tiles.** On a wide screen a group
  with one tile stretched over half of the page; on a phone each group still
  takes its row.
- **The map in Location tells why it is missing.** A map that is switched on
  but not yet allowed by the panel's CSP (a restart is needed) is told apart
  from a browser with no internet, and "The map is switched off" no longer
  flashes while the settings load.

## v1.7.0.dev6 (2026-12-19) — 1.7 development line

Sixth build of the 1.7 line, cut from `dev-1.7`: outputs of other devices in
templates and virtual energy sensors, documentation next to the settings, a
low supply voltage warning, and a round of fixes found while going through the
panel. Still a beta. See RELEASE_NOTES.md before installing anything.

### 🔌 Outputs of other devices in templates and energy sensors

- **The thermostat, the alarm panel, irrigation (valves and water sources)
  and the virtual energy sensor can use outputs of other devices.** Their
  output lists show what a remote device reports (a boneIO Black over MQTT or
  CAN, ESPHome, Zigbee) under the device's name, the same list as in the
  action editor. Picking one creates the `remote_outputs` entry when the
  section is saved. The gate is unchanged.
- **An OFF that did not reach a device is sent when the device comes back.**
  A command to an unreachable remote device used to be lost and nobody
  repeated it. It is now remembered and sent on return (Zigbee, boneIO Black
  over CAN). The state stays as the device reported it, so the panel and Home
  Assistant do not show an OFF that never happened. A later ON, or the device
  reporting that it is off, cancels the debt; it survives a reload of
  `remote_outputs`. A device that does not report availability (ESPHome,
  boneIO Black over MQTT, WLED) counts as available.
- **A virtual energy sensor does not count time while its remote output's
  device is unreachable**, and its instantaneous power and flow are 0 then. A
  thermostat with a remote output repeats its command on every temperature
  reading while the output reports a state other than the requested one. Local
  outputs are unchanged: a relay switched by hand stays as it is.
- **A virtual energy sensor added or changed in the panel counts without a
  restart.** A power written as "60W" or a flow as "5L/min" reached the sensor
  as text, the counting loop failed on its first multiplication and the meter
  stayed at zero until the service was restarted.

### 📖 Documentation next to the settings

- **"How it works" in a settings section opens the matching boneio.eu page on
  the right.** From 1280 px it stands next to the content with an adjustable
  width, below that it is a drawer, on a phone a plain link; it follows you
  when you change the section. The frame is created only when the panel is
  opened, with no Referer and in a sandbox, and the page can only tell the
  panel that it has loaded. If it does not within 6 s, a message with a link
  appears instead, and "Try again" is no longer needed for a page that was
  just slow. The CSP allows a frame from one host, https://boneio.eu.
- **All sections have a page**, including cover groups, thresholds, the link
  matrix, sensors, API access, the Home Assistant dashboard, hostname, time
  zone, the MQTT broker and the Node-RED service.

### ⚡ Supply voltage

- **A controller powered from 12 V instead of 24 V is reported.** On 12 V
  everything but the relays seems to work: the output shows ON, but the coil
  gets half the voltage, clicks quieter and does not close the contacts. The
  voltage from the controller's own INA, visible before only in the DEBUG log,
  now raises an alarm after two readings below 20 V and clears it from 21.5 V.
  The alarm is a WARNING in the log, an entry in the hardware errors in the
  panel, a "Supply voltage" binary sensor (problem, diagnostic) in Home
  Assistant and the native API, and a line in the diagnostic bundle summary. A
  configuration with `ina219` on a controller that has an INA226 (reading ×0.4)
  turns the alarm off and reports the mismatch instead of a false warning.

### 🔑 API keys and AI proposals

- **A disabled MCP server cuts off agent keys on plain HTTP too.** The switch
  closed only `/api/mcp`; a Read, Proposals or Write key could still read the
  configuration and file proposals through the routes the MCP tools stand on,
  and a Write key could save sections, although the panel says keys can do
  nothing while the server is off. Every request with a key now gets 403
  `mcp_disabled` until a person turns the server on.
- **Usage history cannot be proposed or approved from proposals.** The HTTP
  route rejected the access sections but not the whole list of sections only a
  person sets in the panel; MCP rejected `usage_history`, plain HTTP and
  pasting did not.

### 🧭 Panel

- **The binding matrix sees remote inputs, remote covers and groups.** Remote
  inputs read fields the model does not have: they had no device name, always
  looked like events and did not open the editor. Remote covers were counted
  as local, covers without their own ID had no cells, and output and cover
  groups had no columns although actions on them were counted. The editor
  opened from the matrix did not see binary sensors in conditions. On a phone
  an input with nothing bound opens the editor.
- **A cover group lists covers without their own ID too.**
- **The thresholds list shows the return threshold** instead of ± hysteresis.
- **The Home Assistant dashboard wizard no longer gets stuck on an empty
  "Area" step.** With only irrigation or Modbus the step was empty and "Next"
  inactive; the wizard now skips it when there is nothing to choose. An
  irrigation controller that was unticked no longer ends up in the export.
- **Panel texts say "controller", not "board".** "Board" and "BeagleBone
  Black" are replaced, the sensors description names the INA226, the broker
  TLS message points to the system migrations, the dashboard wizard has its
  English texts in English, and the Write key's description lists adding a
  discovered device. R4DCB08 and N4DSC08 are described as temperature
  modules, not relay modules.

### 🕒 Time zone

- **Changing the time zone works without restarting the application.** The
  process read the zone once, at start, so "at a given hour" schedules and log
  times stayed in the old zone until a restart.
- **Sun times and schedules follow the zone that was set.** A change from the
  panel moves `/etc/localtime`, while `/etc/timezone` stays as it was in the
  image. The application read the latter first, so sun times and schedules
  were counted in the old zone even after a restart.

### 🔴 Node-RED

- **The backup limit holds for the copy made before a restore from a file
  too.** That copy bypassed the limit, so there could be more copies than the
  panel states. The oldest copies are also picked by file time, not by a name
  that starts with the version.

## v1.7.0.dev5 (2026-12-19) — 1.7 development line

Fifth build of the 1.7 line, cut from `dev-1.7`: delayed actions on clicks and
on virtual switches. Still a beta. See RELEASE_NOTES.md before installing
anything.

### ⏱️ Delayed actions

- **An action of a click or of a virtual switch can wait before it runs.**
  `delay` on the action ("2s", "500ms"; a bare number is milliseconds) turns
  "switch A on, then B two seconds later" into one press. `delay_cancel_on`
  lists the clicks (single, double, triple, long) that cancel what is still
  waiting; a long press cancels once per hold, and a hold's own delayed
  action runs once, not on every repeat of the long event.
- **A virtual switch cancels its waiting steps when it changes state**, and
  may turn itself back after a delay (an auto-off), only to the opposite
  state. A switch that is ON when the controller starts gets its auto-off
  again, counted in full from the start. An auto-off sooner than the ON
  actions waits for them, so the OFF actions still run.
- **Configurations that would never stop are refused**: a switch, or two
  switches, setting each other back and forth with a delay; `repeat` together
  with a delay (the panel hides repeat when a delay is set); a negative delay.
- **A config change cancels what it made obsolete.** A reload cancels the
  waiting steps of an input, threshold or switch that is gone or whose actions
  changed, and a quick action from the panel those of its input. A step that
  has already started runs to the end. Waiting steps do not survive a restart.
- Schedules accept `delay` but ignore it. The threshold form has no delay
  field yet.

### 🪟 Covers of a remote boneIO Black over MQTT

- **Tilt step and tilt position reach the other controller.** "Tilt by a step"
  sent only the action's name, so the panel hid the step field and the other
  side turned the default 10%; the step now travels with it
  (`TILT_STEP_OPEN 25` on `cmd/cover/<id>/set`, 1–100). Tilt to a position is
  sent on `cmd/cover/<id>/tilt`; before, the other side got a bare `TILT` and
  did nothing.
- **The cover's kind is kept in the configuration.** Adding a boneIO Black
  from the discovered devices saved `kind` and `supports_tilt` with its
  covers, but reading the configuration back dropped them, so the action
  editor did not know a cover was a venetian blind and hid the tilt actions.

## v1.7.0.dev4 (2026-12-19) — 1.7 development line

Fourth build of the 1.7 line, cut from `dev-1.7`: answers to the first reports
from testing dev3, about picking the outputs of other devices in an action and
about a newly added boneIO Black over MQTT. Still a beta. See RELEASE_NOTES.md
before installing anything.

### 🔌 Outputs of other devices in actions

- **The outputs and covers a remote device reports can be picked straight in
  an action.** Before, an action could offer only an output that already had a
  `remote_outputs` entry (and, without one, only Zigbee entities). Now the
  outputs and covers of another boneIO Black (over MQTT or CAN), of an ESPHome
  device and of a CAN slave are listed under their device, and picking one
  creates the `remote_outputs` entry when the action is saved, as it already
  did for Zigbee. WLED is unchanged.
- **A lighting output of a CAN slave picked in an action gets the type
  `light`.** It was saved as a `switch`, so an ordinary lamp showed up as a
  switch.
- **A boneIO Black added over MQTT has its outputs and covers at once.** The
  discovery message arrives once, before the device is in the configuration;
  adding the device reloaded the remote devices and built it with empty lists,
  so the panel could not offer its outputs or let you pick them in actions
  until a restart. A new device now starts from what was discovered.

### 🛠️ Panel

- **"Go to settings" on a threshold opens Thresholds**, not Remote inputs,
  where a threshold is not kept. One helper now picks the section, the same
  way the backend does, for the Inputs view and for learning mode.

## v1.7.0.dev3 (2026-12-18) — 1.7 development line

Third build of the 1.7 line, cut from `dev-1.7`: groups of covers, inputs from
MQTT devices such as an alarm panel, safer handling of the configuration file,
three paths to root closed by system migration 1.6.47, and a faster start and
restart. Still
a beta. See RELEASE_NOTES.md before installing anything.

### 🪟 Cover groups

- **A group of covers moves as one.** The new `cover_group` section lists
  members (local covers and remote ones: CAN slaves, ESPHome, MQTT,
  Zigbee2MQTT); the group shows a common state and position, and its open,
  close, stop, position and toggle work from the panel, MQTT, actions and
  Loxone. Home Assistant and the native API get it as one cover. The panel
  has a tile for the group with a compact list of its members, and groups can
  be picked in actions.
- **Tilt is offered only where a member has slats.** It is read from the
  device's description, not from a reported 0 %, which ESPHome sends for
  covers with no slats too. `restore_tilt` from an action now works for local
  blinds.
- **A member or a group that cannot be reached shows as unavailable.** A
  remote cover on a CAN slave now gets its state and availability; the panel
  tile is greyed out and blocked, and a group with no reachable member
  publishes `availability: offline` to Home Assistant instead of leaving its
  last retained state (opening, forever).
- Local and remote covers now run a command through one code path.

### 🤖 AI and usage history

- **Usage history is on unless turned off.** A controller without a
  `usage_history` section, one updated from 1.6 included, counts outputs,
  covers and clicks by the hour. It stays on the controller, and an AI reads it
  only with a key that may propose. Outputs, covers and inputs can each be
  turned off; what was counted of a kind that is turned off is deleted.
- **MCP changes some entries of a section by id.** Save and propose take
  `changes` (entries by id, fields to set and unset) and check the section
  themselves, so removing one field of one output out of 32 no longer means
  sending the whole section twice (70 s down to a few seconds).
- **The panel's setup snippets name each controller's server apart**
  (the label and serial, e.g. `black2-blk3361e9`), so a second controller
  joins the same client instead of being refused or overwriting the first.

### 🧮 Modbus

- **A writeable number without min/max is no longer limited to 0..100 in Home
  Assistant.** Without a range Home Assistant took only 0–100 while the panel
  accepted any value; the missing end now gets the range of the 32-bit
  register.

### 📡 Remote inputs from MQTT and ESPHome

- **An MQTT input can read one field of a JSON message and use the device's
  own on/off words.** `value_key` names the field (dots and list positions
  such as `status.zones.0` work), `payload_on` / `payload_off` the values; one
  of them alone makes every other value the opposite. An alarm panel's
  `{"val":1,"tmp":0}` or its "disarmed" and "triggered" no longer need
  Node-RED in between. The panel's MQTT input form has the same fields.
- **Several inputs may read one topic, and so may other components.** The
  message bus kept one listener per topic, so of several inputs on a topic
  (an alarm partition's "armed" and "alarm", zones from one status message)
  only the last one ever changed, and an input on a gate's, thermostat's,
  alarm panel's or irrigation command topic took the topic from that
  component. Every listener now gets every message.
- **A repeated state does not run the actions again.** Devices that publish
  on a timer ran the input's pressed or released actions with every message,
  and Zigbee2MQTT did the same for a contact sensor that only reported a new
  battery level. Only a change runs them now; every button press still does.
  A rebuilt MQTT or Zigbee2MQTT input keeps the state it had across a reload
  of its section, so saving the configuration no longer switches lights on.
- **An ESPHome input learns its first state without running actions.** What a
  device reports right after the controller connects is the state it is in,
  not a change; it is published, and a change on a live connection runs
  actions as before.
- **Import the inputs of a Ropam NeoGSM-IP-64 alarm panel.** Settings →
  Remote devices has "Import from a Ropam panel": it reads the Home Assistant
  file the panel's program writes, shows a preview and adds what is ticked as
  MQTT remote inputs, with the panel as a generic MQTT device: lines are
  ticked to begin with, output states and zones are not. An input already
  configured is never added again. The MCP server offers the same as
  `boneio_import_ropam`.
- **Adding a discovered device or importing inputs leaves existing entries
  alone.** Both read the sections as the running configuration serves them and
  wrote every entry back with the schema's defaults filled in. Only the new
  entries are appended now, after the last line of their section; the lines
  already there stay as they are, comments and `!secret` references included.

### 🔐 Configuration file and secrets

- **Saving a list section keeps `!secret` references inside its entries.**
  A remote device's `password: !secret name` was written to `config.yaml` as
  the password itself whenever the whole section was written: a save from the
  panel, an approved proposal. References are now written back as references;
  a password changed in an entry that has an id goes to `secrets.yaml` under
  the same name.
- **A masked password in a list entry comes from the entry with the same id.**
  The panel is shown a placeholder and posts the section back whole; the
  placeholder was resolved by position, so deleting a remote device gave its
  password to the next one. It is now matched by id.
- **The support bundle masks more.** ESPHome encryption keys and alarm codes
  in the configuration files, and an alarm code inside the JSON of an `mqtt`
  action, are masked; the rest stays readable.

### 🛡️ Hardening

- **System migration 1.6.47 closes three paths from the `boneio` account to
  root.** The container helper runs Docker Compose on a copy of the compose
  file it checked, not on the path it checked; Caddy's container mounts its
  init scripts and error page from a root-owned directory instead of one
  `boneio` owns; the migration helper's Python check can no longer be
  shadowed from the caller's directory. Smaller fixes with them: the compose
  file and its backup are written by file descriptor, a command run as the
  account gets the account's groups, and an NTP address with an IPv6 zone that
  is not an interface name is refused. A controller whose migrations stopped
  half way can still stop, start and update Node-RED.
- **A panel WebSocket closes when its session ends** (account deleted,
  password changed, signed out), instead of staying open and receiving
  every state.
- **Routes that take no login read at most 64 KiB**, and an oversized chunked
  body is answered 413 instead of exhausting memory.
- **The Modbus bus scan is admin-only and bounded**, and a scan whose client
  goes away resumes the polling it paused.
- **MQTT can no longer put a cover's relays or an irrigation setting out of
  range.** `turn_on` from MQTT or the panel is refused for a cover output, and
  a multiplier, repeat or zone duration outside what Home Assistant offers is
  refused.

### ⚡ Faster start, restart and panel

- **A restart is about five seconds shorter.** The process leaves without
  freeing the interpreter, and `boneio.service` restarts after one second
  with no start limit (1.6.47 installs the unit; it applies from the next
  restart).
- **Inputs go live sooner.** Inputs of CAN and MQTT remote devices start right
  after the first discovery (16 s after the process starts instead of 43–46 s
  on a controller with 38 of them); the log says how long it took. A controller
  without Modbus no longer imports the Modbus stack, certificate parsing is
  loaded when a certificate is read, and cloud registration runs in a worker
  thread after the first discovery.
- **CAN is ready 14 s after the start instead of 22 s**: an interface that is
  up, error-active and at the right bitrate is not brought down and up again.
- **Settings opens and saves with less waiting.** The schema is fetched with
  the config, the output pages stop asking for interlock groups on every
  render, the update, tools and errors pages ask only for what they show, the
  containers helper's verbs and the timezone list are remembered, and
  responses are compressed at gzip level 6 (60 ms instead of 150 ms for the
  schema).
- **An output's saved state is never lost to a save in progress.** A toggle
  during a write could abort the save, and a save asked for during a write was
  dropped; the same race killed the hourly usage history write.

- **System migrations 1.6.1–1.6.47**, signed; 1.6.47 is new in this build.

## v1.7.0.dev2 (2026-12-16) — 1.7 development line

Second build of the 1.7 line, cut from `dev-1.7`: one permission fix for new
Home Assistant keys and three panel fixes. Still a beta. See RELEASE_NOTES.md
before installing anything.

### 🔑 Permissions per API key

- **A new Home Assistant key may rename devices, as it may move them.** Until
  now a new integration key could put a device in an area and rename an area,
  but not rename the device. Renaming is on by default too, for a key paired
  with a code and one made in the panel alike; an administrator can still turn
  it off per key. Keys made before this build keep names off, so an update
  never widens what an existing key may do: for the keys paired in dev1, turn
  "Rename devices" on by hand in the key's permissions.

### 🛠️ Panel

- **A CAN controller's outputs switch from the panel again.** The panel built
  the id of a remote output and split it at the last underscore, so an output
  such as `OUT_18` on a controller named `black_22fda742` was looked up under
  the wrong name and the controller answered "Remote device not found". The
  id now joins device and output with a slash.
- **A CAN controller's output shows its new state right after a switch.** The
  panel polls the CAN devices every 10 s, so the old state could stay for up to
  10 s. A command now asks for the list again half a second later.
- **A rename or a saved section no longer redraws the whole page.** A config
  reload made Outputs go blank and refill card by card, and every card flashed
  as changed. The panel now keeps what it shows and replaces each card in place
  as its state comes in; only what the controller did not send again is
  dropped, once it says it has sent everything. An output is highlighted only
  when its state changes.

## v1.7.0.dev1 (2026-12-16) — 1.7 development line

The first build of the 1.7 line, cut from `dev-1.7`. It carries everything
that is in 1.7 and not in the 1.6.x series (reference point: the merge-base
with `dev-debian13`, `c1e275b6`, just after 1.6.3; later 1.6.x fixes that
were carried over are not repeated here). Still a beta. See RELEASE_NOTES.md
before installing anything.

**One way only:** the configuration is converted on the first start (schema
8 to 12) and 1.6 may not read it. Download a backup before updating; going
back means installing 1.6 and restoring that backup. The panel says this
next to the older versions, before installing one, and next to restoring a
backup.

### 🏠 Native Home Assistant API

- **Home Assistant can talk to the controller directly, without an MQTT
  broker.** A new `native_api` section (off until a client needs it) serves an
  encrypted WebSocket at `/api/native/ws`, over HTTPS only and opened only
  with an integration key. Entities, their states and availability, commands
  and areas travel over it. Clients can set and rename areas, renew their own
  key over the socket, and administrators see which clients are connected.
- **Pairing with a one-time code.** The new Home Assistant page under
  Settings issues a code; typing it into the Home Assistant integration
  creates the key, with no password handed around. The page replaces the code
  with a notice once the key appears. Pairing keeps its own rate limits and
  refuses a spent code cleanly. It needs the newest Home Assistant boneIO
  integration, 0.7.0 (with aioboneio 0.4.0), and Home Assistant 2026.12 or newer.
- **A state change says what caused it.** Every state carries its cause: the
  API, MQTT, the panel, MCP, an input, a schedule, a timer, an interlock, a
  group member or a cover's move. A republish says nothing. `boneio_get_state`
  over MCP reports it too.
- **Areas.** A client moves one entity to another area without reloading the
  section; area names are matched the way Home Assistant does; an area that
  is not in the configuration means no area, and a save that points an
  `area` at a missing one is refused.
- **Areas from Home Assistant.** A client sends the controller its list of
  areas (the controller announces in `hello` that it takes one). The panel
  offers the missing ones under Settings → Areas and in a group of their own
  in a device's area list; picking one adds it, nothing is added otherwise.
  Only lists from keys allowed to set areas are shown. MCP has
  `list_home_assistant_areas` to read them.
- A controller without its own network (a CAN slave) does not announce the
  native API over mDNS; mDNS names the effective serial and the API version.

### 🔑 Permissions per API key

- **What a client may change is set per API key.** An integration key has
  control, alarm, system, areas, area names and names; a write key has
  control, areas and names (whether it saves is its scope's to say). They are
  chosen in the form that makes the key, all on at first except renaming from
  Home Assistant, and changed later in the key's dialog after typing the
  password. Read and propose keys have none to set. Permissions do not cover MQTT; the broker's accounts
  govern that.
- **Arming and disarming the alarm is a permission of its own**, so a key
  can run the house without being able to disarm it.
- **A permission added in a later version is off for every existing key**
  until an administrator turns it on; keys that predate permissions keep the
  set they had.
- **Renaming from Home Assistant.** A client with the names permission
  renames devices, and the native API tells it what it may do.
- **A table of client permissions** under Settings > Access shows what each
  kind of client may change, and boneIO Black over CAN has its own column.
  A damaged key file grants nothing and stays out of the editors, and a
  failed config reload does not re-allow what was turned off.

### 🤖 Agents and API keys

- **API access**, one page under Settings → Access: the channels (web panel,
  native API, MCP server, each switched there), every API key with its
  permissions as chips and its live connection, and the CAN permissions.
- **API keys for agents and scripts**, made and revoked under API access
  in scopes (read, propose, write, integration). Each new key comes with the
  setup for several AI clients. Keys are limited to sixty requests a minute,
  and a key used from a new address is reported to its owner.
- **MCP server**, off until a person turns it on (with the password); while
  off it refuses every agent, even with a valid key. Agents read and configure
  the controller over MCP. Changes
  from a propose key wait for an administrator in the panel and are approved
  under Access; a restore point is taken before an agent's change (at most
  one per quarter hour, kept apart from a person's backups under its own limit
  of five, so an agent cannot push those out), and Home
  Assistant hears when a key saves or proposes. Agents can ask which devices
  the controller sees and add one, list entities as the native API sees them,
  and use a learning mode that waits for a press, shows an output and mutes
  a button's actions meanwhile.
- **Usage history** an AI can suggest automations from, off unless turned on.
- A read-only account no longer sees ESPHome keys and alarm codes.

### ⚙️ Configuration

- **Every section is checked by a Pydantic model**, on save and at start-up;
  Cerberus is gone, and the panel's schema comes from the models alone. An
  action must point at an output, cover or switch that exists.
- **Config migrations v8–v12**, run on the first start: v8 removes what never
  ran (dead actions, overridden pins, sub-second Modbus intervals); v9 turns
  `modbus` into a list of buses; v10 adds the buzzer on 1.1 controllers; v11
  turns remote actions into `remote_outputs` driven by output and cover
  actions (the legacy action types are gone); v12 keeps MQTT discovery on
  where it was always published.
- **The settings editor follows changes made outside the panel** (another
  tab, an agent, the Home Assistant page), without a refresh. An area added
  in the form is saved before the entries put in it.
- **Thresholds** turn any numeric sensor into a trigger, set up in the panel
  under Control; a thermostat can read a Zigbee temperature sensor.

### 🔌 Modbus

- **Several Modbus buses**, each with its own client, edited in the panel,
  with USB adapters picked from the serial port list; the add-device wizard
  checks addresses per bus.
- **Heat pumps**: LG Therma V R290, Kaisai with the Phnix controller, and the
  RX910-SE21 over RS232 appear in Home Assistant as a thermostat and a water
  heater, with write limits, read-only devices and a simulator for
  development.
- **Deye hybrid inverters**, single and three-phase, with additional sensors
  that sum several registers.
- **More register types**: coils (FC01/FC05), discrete inputs (FC02), FC16
  writes for devices that refuse FC06, button entities for trigger registers,
  optional register blocks, and a choice per entity of whether it shows in
  the panel and in Home Assistant.

### 🚌 CAN

- **A second boneIO Black on the bus is one device**, with its outputs,
  covers, inputs and LED brightness in Home Assistant, added from a bus scan;
  the master shows its version and notices a second master.
- **A CAN input controller** is found by a bus scan, given a node id by LSS
  fastscan, and each of its inputs is a button or a sensor. Home Assistant
  sees when it goes offline.
- **A controller hears the bus again after its interface went down**, and one
  whose `can0` appears late still joins. A configured controller refuses a
  node id change from the bus. The CAN-to-MQTT bridge is gone.

### 📡 Zigbee2MQTT and remote devices

- **A Zigbee2MQTT bridge on the same broker** as a remote device: Zigbee
  switches, lights, covers, sensors and buttons work as outputs and inputs;
  the panel API and MCP see them.
- **One Remote devices screen** in the panel; remote outputs and covers are
  driven by the same output and cover actions as local ones, and survive
  reloads with their interlocks and momentary turns.
- **Cover slat step actions** (`TILT_STEP_OPEN`, `TILT_STEP_CLOSE`) and
  outputs on an external MCP23017 set up in the panel.

### 🌞 Schedules, covers and diagnostics

- **A cover knows which way its window faces**, and a schedule can run when
  the sun reaches or leaves that window.
- **Diagnostics** say what uses the processor (processes, services and boneIO
  threads), the CPU sensor in Home Assistant names the culprit when busy, and
  a 1-Wire section was added.

### 🛠 Fixes

- **The password prompt shows above every other window**, and the Home
  Assistant page waits out a busy controller instead of timing out.
- **A restored backup keeps the controller's broker password.** A backup
  from 1.5 or from another controller brought back the password of the
  broker it was made on, and boneIO could not sign in to its own broker
  until the password was set again. Only for the local broker; a broker of
  the owner's own keeps the backup's password.
- **An output with no id keeps it when its section is saved back**, and a
  section save with an empty cache keeps masked secrets.
- **Each state reaches the broker once per connection**; a controller
  without MQTT no longer resends every state each minute.
- **An unknown API path answers 404 JSON**, not the panel's page, and a
  zone set under a minute says it runs for one.
- **Settings and forms**: key actions are outlined buttons, long select labels
  are cut instead of widening dialogs, native selects look like the panel's.

- **System migrations 1.6.1–1.6.46**, signed; no new system migration in this
  release. Config migrations v8–v12 are listed above.

## v1.6.7 (2026-12-01) — 1.6.x security series

Modbus device definitions are corrected (Thessla AirPack4 gets real control
from Home Assistant, Wanas 415 selects write again), and the CAN routes in
the panel answer instead of failing. See RELEASE_NOTES.md before updating.

### 🌬️ Thessla AirPack4

- **The AirPack4 can be controlled from Home Assistant.** The definition is
  rebuilt from the manufacturer's register table. None of the four additional
  entities were ever created before. Now there are the special mode
  (fireplace, airing, open windows, empty house), the operating mode,
  summer/winter, EKO/KOMFORT and bypass selects, an ON/OFF switch, bypass and
  comfort status, the stop alarm code and the supply/exhaust intensity.
- **The default Modbus address is now 10.**
- Temperatures that were read unsigned now show negative values, "no sensor"
  readings (0x8000) are filtered out, and binary sensors report correctly.
  Existing register names are kept, so existing entity IDs do not change.
  Temporary mode (one three-register write) is not included.

### 🔁 Wanas 415 — visible change for Home Assistant

- **The raw registers "Dzień tygodnia" and "Bieg strefy 1–5" are now named
  "Dzień tygodnia nr" and "Bieg strefy 1–5 nr".** Their sensors in Home
  Assistant get new entity IDs: automations, dashboards and history that use
  the old sensors need to be pointed at the new ones.
- **The weekday and zone selects keep their names and entity IDs, and writing
  from them works.** It used to fail, because the select shared a name with
  the register it writes and its label overwrote the register value.
- **"Temperatura zewnętrzna" and the weekday entities finally appear in Home
  Assistant.** Entity IDs containing Polish letters were dropped as illegal
  discovery topics. IDs are now folded to ASCII (ń→n, ę→e, ł→l); display
  names and MQTT payload keys keep the diacritics. This applies to every
  Modbus device with Polish letters in a name.

### 📟 Other Modbus definitions

- **sdm630:** the second `Power_VA_Phase2` is now Phase3, and the duplicated
  `Sum_Current` is gone.
- **socomec_e23:** the register block now covers `Active_Power_Phase2/3`
  (50546–50549).

### 🛠️ Panel

- **The CAN pages no longer answer with a bare 500 error.** /api/can/nodes
  and the node assign/config routes now return the node list, or "CANopen is
  disabled" when it is off. Present since 1.3.0.
- **The first-run wizard says what the password does to SSH before it is
  sent**, and no longer claims the login stays closed after a failure.

## v1.6.6 (2026-11-25) — 1.6.x security series

A backup from another controller version restores without breaking the
hardware settings, and system updates finish on every controller, including
those with an old helper. See RELEASE_NOTES.md before updating.

### 💾 Backup and restore

- **Restoring a backup made on boneIO Black 0.8 onto a 1.0 or 1.1 controller
  keeps this controller's hardware.** The whole `config.yaml` used to be
  written back, so the controller came up with the 0.8 revision (the 0.8
  input/output pin map), the old INA219 instead of INA226 and the 0.8 ADC
  pins, and a leaked `mcp23017` section with `inverted: false` would have
  driven the 1.x relays inverted. After a restore the controller keeps its own
  revision, power and temperature sensor, Modbus UART, ADC pins and board
  expander polarity.
- **The restore dialog shows the version difference and asks.** A "keep this
  controller's hardware settings" checkbox is ticked by default. Onboarding
  and the recovery page always fit the hardware, without asking.
- **ADC voltage range is yours to check.** The 0.8 range (0-1.8 V) differs
  from 1.0 and later (0-13.8 V with a buffer); the panel says so after the
  restore, and sensor scaling that depends on it has to be verified by hand.
- An empty `ina226: []` left in old backups is dropped instead of duplicating
  the key. The restore result shows the path of the backup it made first.

### 🔐 MQTT over TLS

- **The OpenSSL recipe in the panel makes a CA that Home Assistant accepts
  with OpenSSL 4.** OpenSSL 4 no longer adds the key identifiers by default,
  and Python 3.13's default context rejects such certificates. The recipe now
  adds them explicitly (same output on OpenSSL 3.x). A CA and certificates
  made with the 1.6.0-1.6.5 recipe under OpenSSL 4 should be made again.

### 🛟 System migrations

- **"Apply pending migrations" works once only the v2 helper is left.** The
  button in the panel (and the bootstrap step) checked only for the legacy
  helper, which the system migrations retire, so on every controller past that
  point it answered "helper not installed. Complete bootstrap first."
  Both now check for the v2 helper.
- **A stale v2 helper is replaced before it blocks the queue.** Controllers
  that once ran 1.6.0.dev2 keep a v2 helper without `remove_from_group`.
  Migration 1.6.11 was rejected at every start ("disallowed action type"), and
  the migrations that reinstall the helper waited behind it. Every pending
  migration whose signed plan installs `boneio-migrate-v2` now runs right
  after 1.6.5 and 1.6.6, so such a controller repairs itself after updating,
  without SSH.
- **System migrations 1.6.1–1.6.46**, signed; no new migration since 1.6.4.

## v1.6.5 (2026-11-03) — 1.6.x security series

Modbus coil devices work, and the Wanas 415 ventilation unit reads real values.
See RELEASE_NOTES.md before updating.

### 🔌 Modbus

- **Coil blocks now work, and relay modules that only accept coil commands can
  be driven.** A block of type `coil` returned no value at all, so the two coil
  sensors of the Thessla Green definition never updated. Coils are now read
  with FC01 and appear as 0/1. Entities of a coil block are written with FC05
  (write single coil); everything else is still written with FC06. Relay
  modules such as the Waveshare Modbus RTU Relay 16CH accept only FC01/FC05 for
  their relays.
- **New device: Waveshare Modbus RTU Relay 16CH** (16 relay switches; the slave
  address and baud rate can be changed from the device), contributed by a user
  in #73. `coil` can also be chosen in the device creator, and the Modbus
  helper reads, searches and writes coils.
- **Wanas 415 now shows values.** The definition followed the register numbers
  of the ST-340 V2 manual (4001 and up) literally, but on the wire the first
  register is address 0, so the unit refused the read and no entity ever got a
  value. Addresses now start at 0, and the scaling follows the manual: air
  flows are in whole m³/h and zone temperatures in whole °C, no longer
  multiplied. The exhaust and room temperatures, which were swapped, are
  back in place, and "Temperatura wywrzutowa" is now "Temperatura wyrzutowa".
  The zone entities that were named "Błąd strefy N" hold the zone fan speed
  and are now "Bieg strefy N". **Renamed entities get new entity IDs in Home
  Assistant**, and the slave address of your own unit still has to be set in
  the device.
- **System migrations 1.6.1–1.6.46**, signed; no new migration since 1.6.4.

## v1.6.4 (2026-10-28) — 1.6.x security series

Lost button presses in event mode, and settings dialogs that open over the
whole screen again. See RELEASE_NOTES.md before updating.

### ⚙️ Settings

- **Dialogs opened from a settings page open over the whole screen again.**
  Changing the controller type (for example to 32x10A) opens the "Device type
  change warning" dialog, and in 1.6.0–1.6.3 it was clipped to the form card:
  the Cancel and "Load and apply" buttons were below the card's edge and the
  change could not be confirmed. The entrance animation of the settings cards
  left a transform in effect after it ended, which made each card the
  containing block for fixed-position elements. It now leaves nothing behind
  once it finishes, and the staggered entrance stays. The same fix covers the
  other dialogs embedded in settings cards (for example Web server and
  Self-test).

### 🔘 Inputs

- **A press is no longer lost to a glitch just before it.** On some wiring the
  first sub-millisecond bounce of a press is reported as a rising edge while
  the button is still released. In event mode the detector took it as a release
  and then dropped the real press a moment later, so up to two thirds of the
  clicks of bell push buttons disappeared. A rising edge with no press in
  progress is now ignored. Inputs used as binary sensors were never affected.
- **The "release not seen" warning no longer blames boot.** When a press
  outlives `max_long_press_duration` without a release, the log said "Likely
  phantom press from boot" even on a controller that had been running for days.
  It now names both possible causes: a press left over from start-up, or a
  release edge missed while running.

### 📡 Network

- **The panel announces itself on the LAN over mDNS as `_boneio._tcp`.** Home
  Assistant and anything else on the network can find a controller without
  being told its address. It goes through the `avahi-daemon` that already runs
  in the image, as the `boneio` user; the instance name is the MAC serial and
  the TXT record carries serial, name, device type, board and protocol version.

### 📦 Dependencies

- **PyJWT 2.15.1 and a `multidict` floor of 6.9.1.** Both close upstream issues
  that do not reach the panel as configured, but the pin was what kept devices
  on the affected versions.

### 🧭 First-run wizard

- **The wizard says "controller", not "board".** English and Polish texts.

- **System migrations 1.6.1–1.6.46**, signed; no new migration in this release.

## v1.6.3 (2026-10-16) — 1.6.x security series

A calmer first minute after a restart, and invalid configuration reported
instead of crashing. See RELEASE_NOTES.md before updating.

### 🚀 Start-up

- **The panel no longer crawls in the first minute after a restart.** Right
  after start the controller made 13–16 parallel calls to the system helper
  through sudo (SSH state, system updates, MQTT TLS, the migration selftest),
  and on a single-core BeagleBone they starved the application. Threads asking
  for the same state now share one run, and the migration selftest runs once
  per process. That is about 4 calls instead of 13–16. Measured on a
  controller: the slowest request 17.6 s → 8–10 s, the average 0.66 s → 0.30 s.

### ⚙️ Settings

- **`GET /api/config` has one shape from start-up on.** Until the first save
  after a restart the panel received outputs without an `id`, and old
  `actions_<type>` keys in events that were not yet rewritten. After a save it
  was already correct; now it is correct from the start.
- **Four kinds of invalid configuration are reported, not a crash.** An
  output named with something other than text, a virtual switch with
  malformed actions, a schedule with a malformed trigger, and a controller type
  given without its version now give a configuration error that names the problem
  instead of breaking the validation.

- **System migrations 1.6.1–1.6.46**, signed; no new migration in this release.

## v1.6.2 (2026-10-15) — 1.6.x security series

Fixes to saving input actions, and a warning on inputs that matter at
start-up. See RELEASE_NOTES.md before updating.

### ⚙️ Settings

- **A quick action is checked against the schema before it is written.**
  Quick actions, and Teach mode which saves through them, wrote an input's
  actions without the schema check. A value the schema refuses — for example
  a condition with `state: OFF` instead of `is_off` — went into `config.yaml`
  and the controller refused to start at the next restart. The save is now
  refused with a 422 that names the field. On a BeagleBone this costs about
  0.12–0.16 s per save.
- **A sun condition with a non-number `above` or `below` is reported as an
  error, not a crash.** Saving it answered 500; it now answers with a
  validation error naming the field.
- **The binary sensor form warns about inputs that must not be active at
  start-up.** IN_01/02, IN_09/10, IN_19–21 and IN_29–34 are marked in the
  input list, and a note under the field says why when one is picked. Most of
  them are BeagleBone boot pins, and a reed switch or a motion sensor can
  well be closed while the controller starts.

- **System migrations 1.6.1–1.6.46**, signed; no new migration in this release.

## v1.6.1 (2026-10-13) — 1.6.x security series

The first fix after 1.6.0. Update to 1.6.0 or 1.5.6 first; see
RELEASE_NOTES.md before updating.

### 🌡️ 1-Wire

- **DS18B20 temperature sensors work again after updating to 1.6.0.** On some
  controllers the sensors stopped reporting until boneIO was restarted, with
  "Dallas sensor … not initialized, skipping update" in the log every minute.
  A sensor the kernel has not detected yet at startup is now bound on a later
  reading, so no restart is needed.
- **The "Scan" button in the 1-Wire sensor form works again.** It always
  answered "Scan failed — check the connection", because the request went out
  without the login token. The MCP23017 status request had the same problem
  and is fixed too.

### ⚙️ Settings

- **Saving the MCP23017 form no longer removes the middle expander on a
  48x4.** The form knew only the left and right expanders, so a save dropped
  `mcp_middle` and its 16 outputs stopped working; an expander added in YAML
  went the same way, and `init_sleep` was lost. Every expander in the section
  now has its own card and is saved with all its fields.
- **A new I2C sensor is saved even if its type is left as shown.** The add
  dialog showed LM75 at 0x48, but the sensor had no type until the drop-down
  was changed, and the save dropped it without a word.

### 🔧 Factory configuration

- **ADC inputs are named after the terminal's printed ADC number.** Only a
  fresh image or a reset to factory settings is affected; existing
  configurations keep their names.

- **System migrations 1.6.1–1.6.46**, signed; no new migration in this release.

## v1.6.0 (2026-10-12) — 1.6.x security series

The first stable 1.6 release: the summary of builds dev1 to dev44. Nothing
changed in the code since dev44; the version number is final. Update to
1.5.6 first. See RELEASE_NOTES.md before updating.

### 🎯 Highlights

- **Adapting to the CRA, secure from the first start** — the panel over
  HTTPS only on new controllers, no default passwords, an administrator
  account from the first-run wizard, multiple accounts with an administrator
  and a read-only role, no standing path to root, signed system migrations,
  throttled logins.
- **New panel** — first-run wizard, bottom navigation on phones, schedules and
  sun-driven actions, Modbus picker, Diagnostics with a Disk card.
- **MQTT** — password in `secrets.yaml`, TLS towards a broker and to the
  controller's own Mosquitto.
- **Whole-system updates from the panel** (Debian, kernel, boneIO), Caddy
  installed from a pinned package, faster startup, better survival of a power
  cut.
- **Hardware revision 1.1** supported end to end.
- **Home Assistant** — entities stay under their room's device, no duplicates
  after an update, saving a section does not remove entities it does not own.
- **System migrations 1.6.1–1.6.46**, signed; no new migration since dev44.

The details, build by build, follow below.

## v1.6.0.dev44 (2026-10-12) — 1.6.x security series

A pre-release, open for testing on real installations. See RELEASE_NOTES.md
before updating.

### 🔌 USB cable

- **The panel answers on the USB cable again after a fresh start.** With
  `web.expose: proxy`, from dev35 to dev43 the panel did not listen on
  192.168.7.2 after boot: `bb-usb-gadgets` starts after `boneio.service`, so
  `usb0` had no address when the panel bound, and the late listener only
  followed `docker0`. The factory station found only 127.0.0.1 and 172.17.0.1
  and could not reach a freshly flashed board. The late listener now watches
  the USB link as well.

### 🔌 Modbus

- **A device that stops answering is now visible in the panel.** A dead
  device sends no entity events, so it looked like a quiet one. The
  coordinator reports when a device starts or stops failing, and
  `/api/modbus/status` and the initial WebSocket dump carry the same flag.
- **Device picker, search and an "only failing" choice.** Previous/next
  arrows step through devices (the choice is remembered), the search covers
  entity label, name and id, and a failing device is marked in the picker and
  in its panel header. The picker is one capsule with a status dot (green, red
  when failing, grey when polling is off) and the area or the fault under the
  name.
- **Modbus devices can be grouped by area**, like Inputs; the picker and its
  arrows follow that order. On a phone the picker opens as the bottom sheet
  the rest of the panel uses.
- **The Modbus list is readable on a phone.** The sparkline is hidden below
  `sm`, controls go under the name at full width, long names wrap.

### 📱 Panel on a phone

- **The bottom section bar no longer grabs page scrolling.** In Diagnostics
  and Settings it blocked touch scrolling and opened its sheet on a short
  swipe, also from the invisible strip above it. It opens on a tap only now;
  swiping the open sheet down by its header still closes it.
- **The log's toolbar folds behind a Filters button** with a badge counting
  the filters in effect. The module pickers read "Show modules" and "Hide
  modules", and the search field's magnifier is visible again.

### 📜 Logs and schedules

- **The log stays put when you scroll up.** While auto-scroll is off the
  refresh appends only newer entries instead of replacing the window, so
  loaded older pages are not lost. The bottom threshold is 30 px.
- **A schedule that runs or is switched updates an open panel.** Its event
  was missing from the event union and was dropped before reaching the
  browser. A test now checks that every event model is in the union.

## v1.6.0.dev43 (2026-10-11) — 1.6.x security series

A pre-release, open for testing on real installations. See RELEASE_NOTES.md
before updating.

### 🏠 Home Assistant add-on

- **Settings open behind the Home Assistant add-on.** The add-on serves the
  panel under a path and rewrites only index.html to it. The preloads of lazy
  views and the `url()` references in stylesheets were built against the "/"
  base, went to Home Assistant's root and got 404; a failed preload rejects the
  view's import, so Settings stayed on a blank page. They now resolve against
  the file that names them, which works with and without a path prefix.

## v1.6.0.dev42 (2026-10-11) — 1.6.x security series

A pre-release, open for testing on real installations. See RELEASE_NOTES.md
before updating.

### 🔒 Caddy

- **Controllers installed before 1.6.15 can switch to the packaged Caddy.**
  The switch refused any compose file that was not verbatim one of its
  templates, and 1.6.15 added two variables and comments to the templates
  while leaving the live file alone — so an older controller looked edited by
  hand and was refused every time ("is not one of the Caddy templates").
  Migration 1.6.46 installs a helper that ignores comments, blank lines and
  those two variables; anything else changed is still refused. Refusals at
  the preconditions no longer use up the automatic attempts, so a controller
  that ran out of them tries again on its own.

### 🧩 Settings

- **An item cannot be saved under an id another one already has.** Two covers
  with one id shared their MQTT topics and Home Assistant entity, and the
  second silently replaced the first. Outputs, output groups, covers and
  remote devices now refuse a duplicate id, the generated one included.

## v1.6.0.dev41 (2026-10-10) — 1.6.x security series

A pre-release, open for testing on real installations. See RELEASE_NOTES.md
before updating.

### ☁️ Onboarding

- **The new cloud address is a link** in the wizard's notices, opening in a new
  tab like the button that goes there.
- **The last step's buttons fit.** "Go to blk….black.boneio.app:8443" has a
  row of its own; "Back" and "Stay at this address" share the next, instead of
  three buttons wrapping their labels in one row.
- **The wizard says that Node-RED takes the panel's login.** Node-RED keeps
  no accounts of its own; administrators sign in with their panel account.

### 🧰 Factory reset

- **The reset dialog starts from the controller's own type**, as it already did
  for the board version; both can still be changed.

## v1.6.0.dev40 (2026-10-09) — 1.6.x security series

A pre-release, open for testing on real installations. See RELEASE_NOTES.md
before updating.

### 🔒 Caddy

- **boneIO sees the packaged Caddy again.** `/etc/boneio` was created as 0700
  together with the MQTT password file, so boneIO could not read the proxy
  markers in it: a controller on the packaged Caddy looked like one on the
  container, and turning cloud registration on in the first-run wizard ended
  in "could not confirm the switch" after three minutes. Migration 1.6.45 makes
  the directory 0755 again; the password file stays 0600. An unreadable marker
  is now logged instead of silently read as absent.
- **The wizard no longer reports a failed cloud switch that worked.** Turning
  registration on is saved with a 30 s timeout instead of 5 s: the backend
  starts registration inside that request, which on a fresh controller takes
  5–8 s on a BeagleBone.
- **Turning cloud registration off in Settings → Web server takes a second, not
  16.** The packaged Caddy was restarted after the helper had already reloaded
  it, past the panel's 15 s save timeout, so the save looked failed and the
  form was left half-saved. Section saves in Settings now get 30 s.
- **No restart prompt after toggling cloud registration.** The check compared
  the saved section with defaults stripped against the loaded one with
  defaults filled in, so every save looked like another setting had changed.
- **Settings can no longer save defaults over the configuration.** Sections
  were drawn, and could be saved, before the configuration had arrived — and
  a failed read counted as an empty configuration. A save in the first
  seconds on a slow controller replaced the section with defaults
  (`web.expose: proxy` lost). Settings now wait for the configuration, and a
  failed read shows a message with a retry.
- **A failed cloud registration is retried in minutes.** It used to wait a full
  hour, even when the cloud API asked for five minutes.

### 🔌 Remote outputs

- **The output type no longer gets stuck on Cover.** Picking "Cover" disabled
  every other type; the lock now follows the selected entity, and ESPHome
  covers are listed as entities, so the type is detected automatically.
- **A configured boneIO peer keeps following its discovery.** Without outputs
  or covers in its config it took them from the first discovery message only,
  so turning two outputs into a cover on the peer showed up after a restart.

## v1.6.0.dev39 (2026-10-09) — 1.6.x security series

A pre-release, open for testing on real installations. See RELEASE_NOTES.md
before updating.

### 🔒 Caddy

- **Caddy comes from its GitHub release, not from its apt repository.** Caddy's
  Debian repository on Cloudsmith answers 402 Payment Required whenever the
  project runs out of transfer quota, which broke every `apt-get update` and
  the switch to the packaged Caddy. boneIO now installs the armhf `.deb` from
  the GitHub release, pinned by version (2.11.7) and SHA-512 in its signed
  helper. Migration 1.6.44 removes the repository, its key, pin and the
  automatic-updates entry. Caddy moves only with a boneIO release now.
- Automatic switch attempts lost to the repository's 402 no longer count.

## v1.6.0.dev38 (2026-10-09) — 1.6.x security series

A pre-release, open for testing on real installations. See RELEASE_NOTES.md
before updating.

### ☁️ Onboarding

- **Turning cloud registration on no longer ends in "could not confirm".**
  The wizard checks from the browser that the new cloud address answers, and
  the panel's Content-Security-Policy blocked that request, so after three
  minutes it gave up although the panel already worked there. The policy now
  allows this controller's own cloud address, and only that one.

## v1.6.0.dev37 (2026-10-08) — 1.6.x security series

A pre-release, open for testing on real installations. See RELEASE_NOTES.md
before updating.

### 🖥️ Factory station

- **The station notice actually shows.** dev36 looked for the station marker
  in `/etc/boneio`, which only root can read, so boneIO never saw it and the
  display went to sleep as usual. The marker now lives in `/var/lib/boneio`.

## v1.6.0.dev36 (2026-10-08) — 1.6.x security series

A pre-release, open for testing on real installations. See RELEASE_NOTES.md
before updating.

### 🔌 Relay boards 0.x

- **0.x boards no longer power up with every relay on.** Their templates now
  declare the MCP23017 as active-high (`inverted: false`), so a polarity left
  in the stored state by a 1.x board can no longer flip it. The configuration
  wins over the stored or guessed value.

### 🖥️ Factory station

- **The OLED shows the station state instead of the setup notice** on a
  flasher station: "Flasher station mode active" while the tester works, then
  "Test completed successfully" or "Test FAILED". Normal controllers are
  unchanged.

## v1.6.0.dev35 (2026-10-08) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### 🚀 Caddy moves from a Docker container to a system package

- **The proxy on :8443 becomes Caddy from the official Caddy apt
  repository**, version-pinned to 2.11.*, instead of a container. On an SD
  card the page "boneIO is starting" appears at ~73 s after power-on instead
  of ~136 s, and the panel at ~105 s instead of ~136 s (measured on a
  BeagleBone, SD card).
- **Controllers switch by themselves.** Five minutes after start, when the
  helper knows the switch, the controller is online and the package
  repository resolves, boneIO asks the helper to move Caddy and watches it
  finish. The switch takes ~3-4 minutes and the panel is off for ~40-90 s,
  once. Three failed runs end the automatic attempts.
- **A failed switch is undone.** From the moment the compose file is
  replaced, any failure - including a proxy that does not answer within
  90 s - disables the package and brings the container back. A run cut short
  by a power loss is undone at the next boot (`boneio-proxy-recover.service`)
  or before the next run. The container's local authority is carried over, so
  the root certificate people installed stays valid.
- **The panel shows how it went.** A card shows the mode, the installed
  version, the last run and its log; an administrator can start the switch
  again with the password confirmed.
- **The packaged Caddy restarts on failure** (backing off from 5 s to 2 min,
  as Docker did), and exports its root certificate right after the first
  start, so the panel offers it without a restart. A reload no longer
  discards the authority after a rename; only a start does.
- **The configuration is written from what boneIO already keeps** by
  `boneio-proxy-config`, run as root before every start and reload. Ports,
  certificates and paths from files the `boneio` account writes are
  validated: a certificate pair must load in the TLS library (an encrypted or
  mismatched key is not used), HTTP/HTTPS ports must be at least 1024 and
  distinct from each other, the panel's and Node-RED's. The admin API is a
  socket in `/run/boneio-proxy`, not a TCP port.
- **Uploaded and cloud certificates, updates and Diagnostics work with the
  package.** Caddy is updated by apt (the card shows installed and
  candidate); a panel port change needs only `.env` and a restart; the
  diagnostics bundle carries Caddy's journal; the certificate status check
  needs no sudo.
- **The panel's port may not collide with the proxy's.** 8091, 8443, 1880
  and the configured HTTP/HTTPS ports are refused when the port is *moved
  onto* them; saving other settings on a device already there still works.
  The check runs off the event loop.
- **A broken Caddy repository no longer stops the OS update.** `apt-get
  update` returning rc=100 for a rotated key now retries without
  `caddy-stable.list` and records a `caddy-repo` warning; any other failure
  still stops the run.
- Migrations **1.6.41** (the new starting page; 1.4.4 re-signed to follow it),
  **1.6.42** (stages the repository, pin, drop-in, generator, switch verbs and
  recovery unit; nothing switches until the switch creates
  `/etc/boneio/proxy-native`) and **1.6.43** (below). Plans 1.6.5, 1.6.21,
  1.6.39 and 1.6.42 were re-signed because the helper's pinned digests moved.

### ⚡ Faster start

- **After a power cut the page says "boneIO is starting"** (en/pl), refreshes
  itself every 3 s and loads nothing external, instead of a Service
  Unavailable page that needed a manual Retry. Migration 1.6.41.
- **The panel answers on the loopback at once.** With `web.expose: proxy` it
  waited up to a minute for docker0 before binding anything, so it did not
  answer even on 127.0.0.1 until Docker was up. It now binds the loopback,
  any bridge already there and the USB link immediately, and adds docker0 by
  a second listener when dockerd brings it up, without running startup again.
- **No more permanent 502 after a restart.** The wait took any Docker bridge,
  but Caddy arrives through docker0; when a compose project's `br-<id>` came
  up first, 8443 returned 502 until boneIO was restarted. It now waits for
  docker0 itself, off the event loop.
- **The security caches fill 30 s after start**, not together with the web
  server, where two sudo calls (one a slow yescrypt check) held the first
  page back by over ten seconds on a single core.
- **log2ram copies the logs with `cp`, not rsync.** Its start-up rsync grew
  with the journal (~1 s per MB) and every service waits for log2ram; it now
  ends ~17 s earlier. Takes effect at the next boot. Migration 1.6.43.

### 🏭 Board templates ship with the app

- **A factory reset gives the board its own revision's configuration.** The
  reset used to copy `example_config` and patch it, which left a 1.0 or 1.1
  board saying version 0.8 (no buzzer on 1.1, no inverted MCPs on 1.0), dropped
  `web.expose: proxy` and wrote `config_version` 4. Templates for 0.8, 1.0 and
  1.1 (48x4 added to each) now live in `boneio/factory_config/`; the image
  installs from the package and a reset copies them as they are. The reset
  keeps `secrets.yaml` and defaults to the board's revision.

### 🖥️ Panel

- **Web server settings switch the Location map on** (`web.security.map_tiles`
  needed the YAML before), saying what it allows in the CSP.
- **Inside the boneIO Dashboard add-on the bottom bar gets a "Devices" slot**
  that opens the dashboard's device list; Sensors moves under "More". Plain
  Home Assistant ingress is unchanged.
- **The sun event list says what its groups are**: opens aligned to the field,
  group headings read as headings, each group has a line on what it holds.
- **Table action buttons have tooltips in the panel's language**, on rows and
  on the phone's cards.
- **After a Node-RED update the panel suggests freeing the old image** in
  Diagnostics > Disk (about 350 MB for a minimal arm/v7 tag).
- **The input type pill stays on one line**, and the cloud switch's "open
  anyway" link gets its own row instead of wrapping over the buttons.

### 🧰 Project

- The README describes the controller and the app instead of a manual setup.
- CI actions moved off Node 20 (checkout, upload-artifact, action-gh-release,
  codecov).

## v1.6.0.dev34 (2026-10-05) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### ⚡ Virtual energy counters keep their totals

- **A counter no longer resets to 0 when MQTT is slow at boot.** A counter
  whose output was on at boot waited 5 s for its stored total, then
  published what it had — 0 — with retain. On a busy BeagleBone the broker
  connection often takes longer, so the stored total could be overwritten.
  The wait now starts once the broker holds the subscription, nothing is
  published until the total is known, and the time counted while waiting
  is added to it instead of dropped. Checked on a controller under load.
- **Switching off counts the last stretch.** Energy since the last 30 s
  update was dropped on every switch-off, so a light on for 10 s counted
  nothing; a repeated ON while already on restarted the stretch the same
  way. Checked on a controller.

### 🐳 Node-RED updates survive a slow pull

- **Pulling a new Node-RED image is no longer cut off after two minutes.**
  On a BeagleBone the pull took longer, timed out, and the update was rolled
  back to the old tag. `pull` and `pull-nodered` now get 900 s, as the Caddy
  pull already did. Shipped by system migration 1.6.39.
- **An update checks for disk space before it pulls.** A pull that fills `/`
  takes the whole controller down, not only Node-RED. It now needs four times
  the image's compressed size plus 100 MB free (never less than 500 MB) and
  stops, saying how much it needs and how much is free.

### 💽 Diagnostics shows what fills the disk

- **Diagnostics > System > Disk** shows how full `/` is, every Docker image
  with its size and whether a container uses it, the apt cache, the journal
  and the Node-RED backups. Unused images and the apt cache can be removed
  from there; nothing a container refers to is touched. Shipped by system
  migration 1.6.40.
- An image pinned by digest (Caddy) is named by its repository and the start
  of its digest instead of being listed as untagged.

### 🧭 Panel and first-run wizard

- **The panel no longer stalls after a restart.** The first migration-status
  request ran a helper self-test (about 4 s on a BeagleBone) on the event
  loop, so every request after login hit the 5 s client timeout. It runs in a
  thread now.
- **Turning the PWA on no longer ends on a dead address.** The wizard
  remembers the new address while the old one still answers, asks it directly
  once the old one has been silent for 30 s, holds Next while the switch runs
  and opens the new address in a new tab, also after a timeout.
- **The wizard asks "Which controller is this?" when the card did not say.**
  With no `DEVICE_TYPE` in `boneio.txt` the controller starts outputless and
  the wizard offers 32x10, 24x16, cover or cover_mix, then copies that
  revision's template and restarts. Administrator only, only while the
  question is open. Meant for the single image that serves every board;
  not yet checked on hardware.
- **Hardware errors are for administrators.** `GET /api/hardware/errors` is
  admin-only, the toast is neither shown nor polled for a read-only account,
  and its button opens `/settings/hardware_errors` instead of the update page.

### 🎛️ Inputs and actions

- **Closing the panel no longer stops every input action.** Removing an
  event listener that had never been added wiped every listener of that type
  off the bus, so clicks were detected but no action ran until a restart.
  An unknown listener now removes nothing.
- **MQTT output and cover actions without an action value reload again.**
  The file drops `toggle` on save, and the reload failed with `'NoneType'
  object has no attribute 'upper'`, leaving later inputs on their old
  actions. They default to toggle now.
- **MQTT remote inputs react from the first start.** They subscribe when
  registered after the broker connected, and a remote-devices reload no
  longer leaves the previous inputs running their old actions.

### 🛠️ Developer scripts

- `prepare_dev_controller.sh` prepares a freshly flashed controller for
  development (SSH key, this tree installed editable, restart rule,
  `BONEIO_DEV=1`); `remote_test.sh` reaches a controller behind its proxy
  through Caddy on :8443 when :8090 refuses.

## v1.6.0.dev33 (2026-10-04) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### 🛟 Remote outputs on MQTT devices switch again

- **ON/OFF on an output of a boneIO Black or another MQTT remote works
  again.** Every command failed with `Cannot control remote output without
  message_bus`, because the output was built without the message bus.
  Nothing in the config changes.

### 🗂️ Your config files keep only what you wrote

- **Quick actions, `restore_state`, Modbus entity labels and alarm PIN
  hashing now edit the user's own file.** Each of them used to take a
  section from the running config and write it back whole. That config
  has the board's pins, expanders and the schema's defaults merged in,
  so a single edit could fill `event.yaml`, the outputs or the Modbus
  devices with values you never wrote. The edit is now made on the
  file's own section, read under the write lock; a section the file
  does not have is left alone.
- **Listing an input's quick actions reads the file too**, so the indexes
  it hands out are the ones an edit finds. The duplicate check compares
  actions the way the file keeps them, so an identical action is caught.
- **The in-memory config matches what a reload would read** after a
  section save: inputs keep their pin, outputs their expander.
- **Naming a Modbus entity no longer forces a full reload**, which
  ran the whole validation (about 20 s on a BeagleBone) on the event loop.
- The background save queue, its pending-save counter and
  `/config/save-status` are gone: saves are synchronous now. A restart
  waits for the write lock, so it cannot cut a save off halfway.

### ⚡ Saving an input is one step and reloads less

- **An input's dialog saves it to the device itself.** Adding an action
  used to take two saves, the dialog's and the section bar's. Save now
  shows its state and the dialog stays open until the device has the
  change.
- **Only the half that changed is written and reloaded.** Editing an
  event input no longer rewrites and reloads `binary_sensor` as well.
- **A reload no longer drops remote inputs and the OLED button.** The
  first input save after start removed them from the map and sent empty
  discovery, so they vanished from Home Assistant and the panel until a
  restart.
- **Config reloads run one at a time**, including the MQTT
  `inputs_reload` button, so two quick saves cannot rebuild the input map
  on top of each other.

## v1.6.0.dev32 (2026-10-03) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### 🛟 An input action that sets a virtual switch no longer stops the start

- **boneIO starts again when an input has an action that sets a virtual
  switch.** A single input with a `boneio_virtual_switch` action — or a
  virtual switch whose own action sets another switch — made the service
  stop at startup with `AttributeError: 'Manager' object has no
  attribute 'virtual_switches'`, and the controller stayed down until the
  config was edited by hand. It has been that way since dev11.
- **Cause and fix.** The inputs were built before the virtual switches,
  but parsing such an action looks the target switch up in the manager.
  The switches are now built right after the covers, before the inputs,
  and bound to the manager before they are configured, so a switch that
  targets another resolves too. Nothing in the config changes.

### 🔐 `boneio` is out of the `kmem` group

- **The service account no longer belongs to `kmem`.** That group owns
  `/dev/mem` and `/dev/port` with group read, and the BeagleBone kernel
  is built without `CONFIG_STRICT_DEVMEM`, so anything running as
  `boneio` could read all of physical memory — shadow hashes, SSH host
  keys, root's own processes — undoing the line between `boneio` and
  root that kept it out of `docker` and sudo. Nothing boneIO runs opens
  either device; GPIO goes through `/dev/gpiochip*`.
- **A running service keeps the group until its next start.** The
  membership is only removed going forward, not forced on a process
  already up.
- Migrations 1.6.36 (teaches the migration helper to drop a group
  membership) and 1.6.37 (removes `boneio` from `kmem`) are new; 1.6.5,
  1.6.16, 1.6.19 and 1.6.23, which install that helper, are re-signed to
  match the new copy.

### 🔐 The SSH guessing penalty closes two ways around it

- **Parallel connections no longer add up faster than the penalty
  intends.** 1.6.35 charged a source when a connection closed without
  logging in, but nothing capped how many it could hold open at once,
  so guessing in batches slipped in roughly twice the rate.
  `PerSourceMaxStartups 3` caps unauthenticated connections per source.
- **IPv6 sources are counted by /64, not by address.** A host on the LAN
  can take a new address from the same /64 for every connection, which
  used to reset the penalty each time. `PerSourceNetBlockSize 32:64`
  counts IPv6 per /64; IPv4 stays per address.
- Migration 1.6.38 installs the updated drop-in on a device already past
  1.6.35; 1.6.35 itself is re-signed, since the drop-in it installs now
  carries these two lines as well.

### 🛡️ `/api/init` stops sending `pwa_name` before sign-in too

- **The short name shown on the lock screen before login is now `null`
  for a stranger, like `pwa_default` already was.** Both default to the
  same `bIO <serial suffix>` string; dev31 withheld one and missed the
  other. Signed-in callers, and devices with anonymous access on, still
  get it. The PWA manifest itself still carries the short name — it is
  fetched without credentials and cannot be gated.

### 🛟 Opening the update page no longer reports a network error

- **A page opened after the release cache had expired no longer answers
  "could not check for updates - network error".** The page asks for
  the update check and the release list at once; with the cache
  expired, each request went to GitHub on its own — the same list
  fetched twice — and the panel's timeout gave up before either
  returned, even though both finished a moment later and filled the
  cache. Concurrent callers now share a single fetch: the second waits
  for the first and is answered from the cache it fills, and a failed
  fetch leaves the next caller free to try again. The panel's own
  timeout for the pair is now 30 s.
- The automatic check on opening the page stays; it is what tells the
  owner there is something to install.

## v1.6.0.dev31 (2026-10-03) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### 🔐 Guessing an SSH password now costs the guesser time

- **A connection that ends without logging in costs its source address five
  minutes**, accumulating to an hour on repeat. 1.6.4 cut attempts to three
  per connection, but nothing stopped the next connection, so a password
  could still be guessed at network speed — and `boneio`'s password is also
  its sudo password. Migration 1.6.35 installs a drop-in with sshd's own
  `PerSourcePenalties authfail:300s max:3600s`; typing it wrong and then
  right in the same connection costs nothing, and three guesses every five
  minutes stays under nine hundred a day.
- **Password login stays on, deliberately** — owners setting up from Windows
  with PuTTY rarely have a key. No new package or daemon: fail2ban was set
  aside for its memory use on a 512 MB board.
- A file of its own, so the 1.6.4 plan keeps its signature.

### 🔐 A commented-out `adminAuth` no longer passes as a login being configured

- **The guard that restarts Node-RED's editor when it comes up open now
  looks for `adminAuth` outside comments.** It used to find the word
  anywhere in `settings.js`, so a commented-out block — or a comment
  explaining it — read as configured, and the guard would have restarted an editor
  that came back just as open. It now logs the open editor instead.

### 🛡️ Less is given away before signing in

- **`/api/init`, answered before the login form, gives an unauthenticated
  caller only `cloud: {enabled}`** — not the registered domain,
  `compose_writable`, or `last_error`, which carries docker compose's
  stderr verbatim when a switch fails; `pwa_default` is `null` instead of
  spelling out the serial. Signed-in callers, and devices with anonymous
  access on, see everything as before; the panel re-reads `/api/init` right
  after sign-in.
- **The `/docs`, `/redoc` and `/openapi.json` 404 also catches a trailing
  slash, capitals, and `/openapi.yaml`.** `/docs/`, `/redoc/`, `/DOCS` and
  `/openapi.yaml` still reached the SPA's catch-all and answered with a
  200 — no schema, but the same false lead for a scanner.
- Migration 1.6.35 is new; no plan content changed since dev30 besides it.

### 🧩 Node-RED updates and two panel fixes

- **The Node-RED update check reports what is actually running** — the
  version is read off the running container, not the compose file, which an
  update that could not pull or start its image had already rewritten.
- **Only tags with an image for this machine are offered, in the same
  flavour.** Node-RED 5 stopped publishing arm/v7 images, which is what a
  BeagleBone is, so the newest tag was one the controller could not pull.
  Tags are also kept to the running Node.js major and minimal-or-not.
- **The Node-RED status no longer reads "Stopped" on a slow answer.** The
  container check (2–5 s on a BeagleBone) moved off the event loop, the panel
  waits for it, and shows "Unknown" until it has an answer.
- **A long press on a virtual switch opens the virtual switch settings**, not
  the outputs section, which does not have it.
- **Picking a cover action in the action editor keeps it.** The pick arrived
  as two changes built on the same stale list, and the second reset the action
  to TOGGLE.

## v1.6.0.dev30 (2026-10-02) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### 🔐 Node-RED's editor requires a login again

- **A controller flashed from the dev29 image ran Node-RED's editor
  open to the network** — `GET /nodered/flows` answered with no token, and a
  flow with an exec node is code execution. The image's rootfs had already
  run migration 1.6.0, which installs `settings.js` with `adminAuth`, before
  the build step that writes the stub `settings.js` overwrote it; the
  migration itself never ran again to put it back.
- **Migration 1.6.34 installs `settings.js` once more** on every device;
  where it already matches, the helper finds the hash already correct.
- **A new guard restarts the running editor when it needs to.** An update
  restarts boneIO, not the controller, so Node-RED keeps whatever settings
  it started with — `boneio.core.nodered_guard` asks the editor itself,
  a minute after start, how it signs people in, and restarts it once if it
  answers with no login while the file on disk asks for one. No answer —
  Node-RED off, starting, or the proxy being recreated — is retried for ten
  minutes and never restarts anything on its own.

### 🔑 The session-token secret is bound to the controller it's drawn on

- **Every controller flashed from the dev27–dev29 images carried the same
  `jwt_secret`.** The images are built on a rootfs that had already run
  boneIO once, sealing does not remove the file, and the secret was reused
  as found — so anyone holding the image could sign an administrator's
  token for every device made from it.
- **The secret file now carries a hash of `/etc/machine-id` alongside it.**
  A secret with no binding, or another machine's, is replaced on start;
  `machine-id` itself is emptied when an image is sealed and drawn fresh on
  first boot, so a secret made while building the image is replaced there
  too. The file is created `0600` from its first byte and swapped in with a
  rename, instead of written and `chmod`-ed afterwards.
- **Every session is signed out once**, on the first start of this version
  — no secret from before carries the binding yet.

### 🛡️ The panel's own hardening catches up: no `'unsafe-eval'`, no API docs outside dev mode

- **The Content-Security-Policy no longer allows `'unsafe-eval'`.** Nothing
  in the panel needs it — a fresh build, Monaco and its YAML and editor
  workers included, has no `eval`, `new Function` or WebAssembly; it only
  ever helped a script that got injected. `'unsafe-inline'` stays, needed by
  the Home Assistant add-on's own injected script until it can pass the
  base path another way.
- **`/docs`, `/redoc` and `/openapi.json` now answer 404** outside of
  developer mode, instead of the SPA's catch-all serving the panel itself
  under those paths with a 200.

### 🌐 The PWA/HTTPS switch is steadier, and Settings shows a pending restart again

- **Turning registration on recreates Caddy once, not twice.** Switching
  templates ran `compose up`, which already recreates the container on the
  new service definition, and then `compose restart`, which only took the
  reverse proxy down a second time — the only way into the panel once
  `web.expose: proxy` is set. A template swap now runs `up` alone; a
  changed certificate still gets picked up, since `up` otherwise leaves the
  container running with whatever it read at start.
- **`GET /api/cloud/status` gains `serving` and `url`.** `cloud_config_active`
  turned true as soon as the template was copied, half a minute before Caddy
  actually answered on it, so it was no signal for "send the owner to the
  new address"; `serving` turns true only once Caddy is up on the cloud
  template with the name registered.
- **The onboarding wizard's PWA step waits for the switch and offers the new
  address**, instead of reloading straight into "the controller is not
  answering" while Caddy restarts. It polls the new status, offers "Go to
  `<name>`" once the browser itself can reach it (never a name a
  DNS-rebinding router would refuse to resolve), and says to sign in again
  there — another origin keeps its own storage. Past three minutes it says
  so and shows the backend's own error; a name that never answers can still
  be opened anyway.
- **The availability screen no longer replaces an open wizard.** A failed
  `/api/init` poll while Caddy restarts used to swap the wizard for "the
  controller is not answering", unmounting it and losing everything it knew.
- **Settings shows the restart banner again when one is pending.**
  `GET /api/status/restart` had answered `restart_pending`, read from an
  attribute nothing ever set, so it was always false — reopening Settings
  after saving a section that needs a restart dropped the banner early. It
  now reports `restart_required` from the same flag every other endpoint
  already uses.
- Migration 1.6.34 is new; no plan content changed since dev29 besides it.

## v1.6.0.dev29 (2026-10-02) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### 🌐 Turning the PWA on or moving behind the proxy no longer wipes the rest of the web section

`PUT /api/config/web` replaces the whole section, and the onboarding
wizard's PWA step and the security page's "move behind the proxy" switch
both merged the one setting they care about into it from the wrong level
of `GET /api/config`'s answer — `config.web` instead of `config.config.web`
— so the merge started from nothing and the save kept only the caller's
own key.

- **Finishing onboarding with the PWA on, on a fresh controller, dropped
  `expose: proxy`, the ports and `security`**, leaving the panel listening
  off the LAN only until the next start, and asked for a restart, since to
  the backend more than `cloud` had changed.
- **"Move the panel behind the proxy" dropped `cloud`**, which the backend
  reads as the PWA switched off — registration stopped and the local Caddy
  template came back.
- **Both now go through a shared `updateWebSection()` helper** that reads
  the stored section from under `config` and saves the merged result.
- No migration of its own.

## v1.6.0.dev28 (2026-10-01) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### 💾 An OS update asks apt how much room it actually needs

Reported by a user: a controller a year behind, well over a hundred
packages to bring in, had 300 MB free and passed the check — and the
upgrade still ended in `dist-upgrade failed (rc=100)` with `/` filled to
zero. The check ran before `apt-get update` and against a flat minimum that
never accounted for how much a given upgrade would actually download and
unpack; `autoremove` and `clean` ran only after a success, so the downloads
that caused it stayed on disk for the next attempt.

- **`boneio-system` now asks apt first.** After `update`, it runs
  `apt-get --assume-no dist-upgrade` and reads apt's own figures — what is
  still to download, how much the packages grow by — and requires that
  total plus a 100 MB margin for the new kernel's initramfs and dpkg's
  working copies, never less than the old 300 MB. The refusal states the
  figures it used.
- **The apt cache is cleared before every upgrade and after a failed one**,
  before the log and state are written — at 0 B free, even those could fail.
- **`dpkg --configure -a` runs before the gate**, so a device a failed run
  left full can be repaired from the panel rather than needing a console.
- **The check records the same figure (`required_mb`)**, and the OS-update
  card in the panel warns against it instead of a fixed minimum.
- Migration 1.6.33 reinstalls `boneio-system`; the plans of every earlier
  migration that installs it (1.6.5, 1.6.8, 1.6.9, 1.6.17, 1.6.18, 1.6.22,
  1.6.26, 1.6.27, 1.6.29–1.6.32) are re-signed with it, and so is the
  manifest.

### 🏳️ Virtual switches added from the panel show up in action pickers again

- **A virtual switch added from the panel has no `id` field in its form** —
  the identifier is made from its name, as the backend already does it — but
  the action picker on an input and the condition picker read `vs.id`
  directly and dropped every switch without one. A freshly added switch left
  the list empty, and the "no virtual switches" message did not show either,
  because the list itself was not empty.
- **Both pickers now resolve the id from the name**, the same way the
  switch's own form and the backend do, instead of reading a field most
  switches do not have.
- **The action summary now names the switch instead of showing its id.**
- Reported by a user.
- No migration of its own; see the plans re-signed above.

## v1.6.0.dev27 (2026-10-01) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### ⚙️ MQTT and Loxone (UDP) get their own settings entries

- **"Messaging Protocols" is gone.** It was one settings entry with two
  tabs, so saving, restoring and the unsaved-changes dot all had to treat
  MQTT and Loxone (UDP) as a single section. They are now two entries under
  Connections — MQTT and Loxone (UDP) — each with its own form, save,
  description and restart badge.
- **A bad Loxone host no longer blocks saving the MQTT broker.** The two
  sections save and restore independently now.
- No new migrations. Only the manifest is re-signed, since it names the
  release.

## v1.6.0.dev26 (2026-10-01) — 1.6.x security series

A pre-release, now open for testing on real installations. See
RELEASE_NOTES.md before updating.

### 🔒 MQTT over TLS, in both directions

- **boneIO can connect to a broker over TLS.** A new `mqtt.tls` section
  checks the broker's certificate against the system's trusted authorities
  or an owner-supplied CA, takes an optional client certificate, and an
  explicit `insecure` switch for testing. TLS that cannot be set up means no
  connection at all, never a silent fall-back to plain text — the broker
  password travels in CONNECT.
- **The MQTT settings page gets an Encryption (TLS) block**: move the
  default port between 1883 and 8883, pick what to check the broker's
  certificate against, and upload a client certificate. The log and the
  page both say whether the current session is over TLS.
- **The local Mosquitto broker can require TLS too.** A new Broker
  encryption (TLS) card makes a ten-year certificate from a one-off CA, or
  takes an uploaded one, and a mode: off, TLS beside plain 1883, or TLS only
  from the network with plain 1883 kept on loopback for boneIO itself.
  Changes go through `boneio-system` (four new verbs) and roll back if the
  broker does not come back up. TLS-only is refused while boneIO's own
  connection to this broker is still plain.
- Migration **1.6.32** installs the new `boneio-system` and opens 8883 in
  `ufw`; the plans that install the helper are re-signed with it.
- `docs/MQTT_TLS.md` covers both directions and how to make the
  certificates by hand, towards the CRA requirement for protecting data in
  transit.

### 🏠 Reloading a section no longer drops other entities from Home Assistant

Ten fixes to the same family of bug: a section reload rebuilding its own
discovery topics could remove, or silently stop updating, entities it did
not own.

- **Saving inputs** no longer removes event and binary_sensor entities
  (security events, the security alert, the OLED button) from Home
  Assistant — a reload no longer wipes the whole discovery cache, only what
  it actually stops announcing.
- **Saving outputs or covers** no longer removes the other side's entities:
  schedules, virtual switches, irrigation zones, modbus switches, remote
  outputs and output groups survive an output save; remote covers and gate
  covers survive a cover save. Home Assistant no longer recreates every
  cover and group on each save.
- **Covers, irrigation zones and water sources, thermostats, gate covers,
  alarm panels and virtual energy sensors** now pick up the new output
  objects an output reload creates, instead of going on driving ones that
  are no longer updated — a virtual energy sensor had stopped counting, an
  interlock had stopped checking.
- **Remote outputs** survive an output reload as the same objects, so MQTT
  commands, actions, groups and interlocks keep finding them.
- **Virtual switches** are announced to Home Assistant at startup, not only
  after the section is saved once.
- **A Modbus device that hasn't answered yet** keeps its discovery topics
  reserved, so it is not wrongly cleaned up as unused, and can still be
  removed from the configuration later.
- **Entities that register late at startup** (security, update entities,
  irrigation, remote inputs up to ~40 s in) are no longer removed and
  republished during the discovery-replay race at startup.
- **Irrigation** entities taken out of Home Assistant are now fully removed
  from the discovery cache, and a reload dispatches each command topic to
  the controller rebuilt by that reload instead of the one running before
  it.
- A cover whose type changes while it might be moving is now stopped
  first; a virtual energy sensor follows a changed `output_id`; the OLED's
  per-expander groups drop deleted or moved outputs after a reload.

### 🔌 v0.2/v0.3 boards: P9_11, P9_12 and P9_13 work as inputs again

- **`IN_26`, `IN_27` and `IN_28` never worked** on v0.2/v0.3 boards: the
  overlay the image installed bound `w1-gpio` and UART4 onto those pins,
  which these boards have neither of. Migration **1.6.31** ships the
  corrected overlay and reinstalls `boneio-system`; the startup check now
  asks for `overlay-repair` whenever an installed copy differs from the
  shipped one, not only when it is missing outright.

### ⚡ The security page and SSH card stop waiting on sudo

- **Security posture and OS-update state are kept warm** instead of
  recomputed on every open: up to 5.3 s (a deliberately slow password check
  plus OS-update subprocesses) drops to the last cached answer, refreshed in
  the background. The SSH login card in Accounts shares the same cache and
  no longer waits on its own.

### 📍 Group the dashboard by area

- **Outputs and inputs can be grouped into one panel per area**, in the
  configured order, with a "Group by area" button shown once areas exist.
  Output groups and covers now carry their area over the WebSocket too, so
  they can be placed correctly.
- The filter above the output, cover, remote output, template and input
  tables also matches the area, not just the name or ID.

### 🧹 Minor

- Frontend assets are gzipped at build time and cached for a year instead
  of being gzipped on the BeagleBone's CPU on every request.
- Real buttons instead of ghost ones for the log viewer toolbar, lone
  actions (CAN status, security recheck, Node-RED backups…), "Add" buttons
  and the alarm's on-disconnect toggle.
- Table row actions stay in view on a narrow screen; a card's Save button
  spans its footer again; the dashboard's sort and grouping buttons look
  like buttons.
- Number fields keep a typed decimal separator and minus sign instead of
  reformatting on every keystroke; the binary sensor bounce time is limited
  to 1–1000 ms, client- and server-side.
- Slow sections (security page, SSH card, framing card, account list) show
  "Loading…" instead of a bare spinner.
- Output groups with many outputs fold the extra ones into a "+N" badge;
  expanded input actions line up with the table; disabled action types say
  "none defined" instead of leading to an empty list.
- The setup wizard and the Accounts page say SSH always logs in as
  `boneio`, whatever the panel's own username.

Checked on 192.168.50.220: MQTT over TLS, including the broker's own TLS and
migration 1.6.32. The discovery/reload fixes too, counted against Home
Assistant's `online` status in the discovery cache — before/after: an input
reload went from 0 to 50 event/binary_sensor entries kept instead of wiped;
an output or cover reload stopped dropping other types (switch 8→0, valve
7→4, cover 4→2 before, unchanged after); a remote output stayed reachable
after an output reload; `OUT_02`'s energy sensor counted again after a
reload (0 → +0.5 Wh/min); the startup discovery race, an offline Modbus
device and irrigation were checked on the same controller by a second
session. Migration 1.6.31 (the v0.2/v0.3 overlay) is not yet tried on a
controller.

### 💾 An OS update short of room clears apt's cache first

Found on a controller with a 2.9 GB eMMC rootfs: the panel refused the
system update with 277 MB free and 300 MB needed, and greyed the button out.
144 MB of that was `/var/cache/apt/archives`: apt clears its downloads only
after a successful upgrade, so packages fetched earlier — by
unattended-upgrades too — were what kept the next upgrade from starting.

- **`boneio-system`**: when short of room, the upgrade runs `apt-get clean`
  and checks again. apt downloads whatever it needs anyway. If it is still
  short, the refusal says so ("after clearing the apt cache").
  `os-update-state` reports `apt_cache_mb`.
- **The panel** offers the upgrade when clearing the cache would make room,
  and says it will. The space warning and "restart required" no longer show
  while a run is going: the threshold is for starting one, and the kernel
  check that may say not to restart comes last.
- **A finished upgrade ends on a green notice**, "System update finished",
  with the number of updated packages and a restart hint when one is due.
  Until now a successful upgrade showed no confirmation at all.
- Migration **1.6.30** reinstalls `boneio-system`. The helper's hash is part
  of every plan that installs it, so those plans are re-signed with it.

The same controller then ran the upgrade (158 packages, kernel 6.18.0-bone10
to 6.18.54-bone56, kernel check ok) with the old helper once there was room.
The new helper and panel are covered by tests, not yet run on a
controller.

## v1.6.0.dev25 (2026-09-30) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🏠 Entities stay in their room in Home Assistant

Brought over from 1.5.6: a controller on this line showed the same fault —
a dump from .220 on dev23 had a "Gabinetowe" output group with no room.
Setup published the right discovery payload for a cover, an output group, a
Dallas or ADC sensor, or an input; right after it, the startup resend that
replays discovery whenever HA comes back online rebuilt every payload from
the entity objects, and those did not keep everything setup had read from
the config.

- **Covers** keep their area, `device_class` (shutter, blind, curtain…) and
  `show_in_ha` through the resend. A shutter no longer becomes a plain
  window in HA, and a cover with `show_in_ha: false` is no longer published
  by the resend.
- **Output groups, Dallas and ADC sensors** keep their area, so HA stops
  moving them out of their room device.
- **`show_in_ha: false` is honoured by the resend** for inputs, Dallas and
  ADC sensors too, and for remote outputs, where it is the default — all of
  these were published to HA anyway once the resend ran.
- `unique_id` does not depend on the area, so the restart after the update
  puts entities back under their room device without creating duplicates in
  HA. Not tried against a real HA instance.
- No new migrations. Only the manifest is re-signed, since it names the
  release.

## v1.6.0.dev24 (2026-09-30) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🔐 The SSH login password can be changed from the panel

- **Accounts gets an "SSH login password" card.** It shows how the `boneio`
  login stands, and a button opens a dialog for the current SSH password and
  the new one twice, checked as you type — the same shape as the panel's own
  password dialogs. Where the panel cannot help it says why instead of
  offering a form: a locked login is the wizard's to set once and then the
  flasher card's (`BONEIO_RESET_ACCOUNTS=1`), an empty one is `passwd` over
  SSH since there is nothing to check against, and a controller that hasn't
  applied migration 1.6.29 yet is told to.
- **`boneio-system` gains `service-password-change`.** It is `passwd` run as
  root and no more: the current password is checked against `/etc/shadow`
  before anything changes, a locked or empty account is refused, and five
  wrong tries in fifteen minutes — counted globally, two seconds' penalty
  each — lock out even the right password until the oldest try ages out.
  Migration 1.6.29 reinstalls `boneio-system`.
- **Admin only, and behind the 10-minute step-up** like the rest of
  `/api/accounts`: the SSH password is the root password through sudo.
- **A wrong current password counts like a wrong panel one.** It answers 403
  `current_password_wrong` with `attempts_left`; only the wrong password
  that uses up the session's last try signs it out instead (401
  `session_locked`), the same as a wrong panel password would. A throttle
  window filling reaches Home Assistant as one `password_guessing` event
  (`where: ssh_password`), not one per refused try.
- The security check for a shipped SSH password now points here instead of
  only at `passwd`; a login with no password at all still says `passwd`,
  since the panel has nothing of its own to check.

### 👤 Accounts page

- **Password and delete use dialogs, not browser prompts.** The password
  dialog asks for the new password twice, checks the policy as you type,
  and — for your own account — the current password inline instead of a
  sign-out on a typo.
- **A wrong current password no longer signs you out.** It's 403
  `current_password_wrong` with `attempts_left`; only the wrong password
  that uses the session's last try still signs it out (401
  `session_locked`).
- **The account list fits a phone.** Each row wraps instead of scrolling
  sideways, name and role on one line, the actions under them.

### 🔑 The SSH login screen shows the real system

- **An SSH login no longer shows the base image's build date as if it were
  the system's age.** Migration 1.6.28 replaces the base image's banner with
  boneIO's own text before the password prompt, and adds a dynamic MOTD
  after login: boneIO's version and state, the panel's address, the Debian
  point release and kernel, when dpkg last changed anything, and the base
  image, clearly labelled as such. The base images shipped `update-motd.d`
  without execute bits, so this was blank on every controller before.

### 📡 MQTT binary sensors are retained

- **A GPIO binary sensor's state now survives a Home Assistant restart.**
  `pressed`/`released` publish retained, and every MQTT connect re-reads and
  republishes each sensor's pin once the GPIO manager is up, so HA no longer
  sits on `unknown` until the input next moves. Click events stay
  unretained.
- **A remote MQTT input now recognises a retained replay on reconnect.** It
  takes the state in binary-sensor mode without running actions, and ignores
  it in event mode, so an input mirroring a retained source such as ESPHome
  no longer replays a phantom press on every reconnect. Reported in #70.
- Known leftover: deleting an input or switching it to event mode leaves its
  last retained state on the broker; peers ignore it in event mode, and so
  does Home Assistant's event entity.

### 🧹 Minor

- **The update list checks 100 GitHub releases, not the default 30**, so a
  stable release doesn't drop off the page behind a run of dev builds.

## v1.6.0.dev23 (2026-09-29) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🔐 A password change signs every other session out

- **Changing a password now revokes every other login.** Accounts carry a
  session version in `users.json`, bumped on every password change (panel,
  CLI and recovery alike); tokens carry the version they were issued under,
  and a mismatch is refused with 401 `session_revoked` — on the API, on
  `/api/init` and `/api/version`, and on the WebSocket, which until now
  never checked that the account still existed.
- **The session that made the change is not signed out.** It gets a fresh
  token straight away, whether it changed its own password or an admin
  reset it from the accounts page.
- **Upgrading signs nobody out.** Accounts and tokens from before this read
  as session version 0.

### 🔐 The dangerous requests ask for the password again

- **A login token is good for 30 days, but the account, config and update
  actions now want the password typed within the last 10 minutes:**
  creating, deleting or changing an account's role or password; importing a
  config archive, restoring a backup, a full or partial factory reset,
  restoring Node-RED flows; an application update or rollback, a system
  upgrade, switching automatic security updates, updating Caddy; uploading
  or removing the panel's certificate.
- **Restart, reboot, the file editor and section saves are left alone** —
  everyday actions that a password prompt on every save would just train
  people to click through.
- **One dialog, wherever it's needed.** A stale token gets 403
  `reauth_required`; the panel shows a single password prompt, retries
  whatever was refused once the new `POST /api/auth/confirm` succeeds, and
  turns a wrong password into an inline error instead of a sign-out.
- The first-run wizard's own import goes straight through (its token is
  new), and a device still on a legacy `web.auth` pair is never asked,
  having no account to check against.

### 🔐 A session that keeps guessing the password is signed out

- **Five wrong passwords in one session — at the login form, the password
  prompt or the own-password form — sign that session out** with 401
  `session_locked`. Only that session; the account's other devices carry
  on.
- **The count is cumulative and survives a restart**, kept in `users.json`
  and cleared only by the right password.
- **Tokens now carry a session id (`sid`).** One issued before this upgrade
  has none, and is identified by a hash of the token itself, so a token
  stolen before the upgrade is cut off the same way.
- The login screen now says why it signed out (too many wrong passwords,
  the password changed elsewhere, the account deleted) instead of showing a
  bare form.

### 🌐 The real client address behind the reverse proxy

- **The per-IP login throttle no longer lumps an entire household into one
  bucket.** The panel is reached through Caddy, which connects from a
  Docker bridge, so every proxied login looked like it came from the same
  address. `X-Forwarded-For` is now trusted only when the connection itself
  comes from loopback or a Docker bridge on this controller — never from
  the LAN, where trusting it would let a guesser pick a fresh address on
  every attempt.
- Failed logins now name the real client in the log.

### 🏠 Password guessing reaches Home Assistant as an event

- **A new diagnostic event entity, "Security events"**, fires on MQTT
  (`boneio/security/event`, not retained) for `password_guessing` (a
  login-throttle bucket just filled, at the login form, the password
  prompt or the own-password form — once per filling, not per refused
  attempt) and `session_signed_out` (a session cut off for too many wrong
  passwords).
- Each event carries the account, which form, a message and the client's
  address — left out when it's the controller's own loopback. Emitting
  never raises: a device without MQTT still signs people in.

### 🔄 The OS update card stays accurate through a stuck or finished run

- **The card no longer freezes mid-upgrade.** It used to stop polling the
  moment a `systemctl` read failed or timed out — exactly what happens
  while dpkg replaces `systemd` on a busy single core. A run the record
  says is still going is now believed without its unit for a minute,
  polled every 12 s, and only then shown as interrupted, with the step it
  stopped at.
- **The log folds away once a run finishes well.** It stays open for a run
  that failed, found a kernel problem or was interrupted, but a clean run
  tucks it under "Last run log" instead of leaving the old apt output on
  screen next to the new kernel tile.

### 🧹 Minor

- **The settings sidebar lines its labels up.** "Restart i wyłączenie" used
  a text-only ⏻ symbol instead of an emoji; it's now 🔄, in a fixed,
  centred icon slot.
- **A migration that a later one makes moot is logged once**, not on every
  status poll after a restart.

## v1.6.0.dev22 (2026-09-29) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🧙 The first-run wizard matches the login screen

- **Same shell as the login it hands over to.** Edge to edge on a phone, a
  card on the app's tinted field from `sm` up, theme and language pickers top
  right, the device name under the heading.
- **A segmented progress bar instead of numbered daisyUI steps**, fitting a
  320px phone at any step count, with each step opening with an icon chip, a
  heading and its intro, the way a settings card does. Solid alerts become
  the settings notices, at the same severities.
- **The card floor is re-measured for the new steps:** 36rem from `sm` up,
  less on a short screen so a 768px laptop still shows the buttons; on a
  phone the buttons sit at the bottom. The theme and language pickers scroll
  with the page, since several steps run taller than a phone.
- **The welcome step lists what's ahead**; account fields match login's;
  import is a drop zone that names the chosen file instead of the browser's
  own file input; input modes are radio cards; restore-state is a toggle
  row; the finish step leads with "the controller has an owner".
- Purely visual — onboarding logic and the API it drives are unchanged.

### 🧹 Minor

- **Four unused section translations are gone** (`binary_sensor`, `event`,
  `lox_udp` descriptions and label): those sections were folded into "Local
  inputs" and the MQTT/Lox UDP tab, so nothing rendered them, and the
  translation check warned about them on every commit.

## v1.6.0.dev21 (2026-09-29) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### ⚡ The power monitor no longer stalls the controller, and reads on demand

- **INA226 reads move off the event loop.** Each measurement is a blocking
  I2C transfer behind the bus lock; `async_update` did it inline, so a relay
  write holding the lock stalled every timer, the GPIO reader and the event
  bus until it let go. The INA219 already read in a worker thread; the
  INA226 — every v1.x board — now does the same, and one failed measurement
  no longer costs the others.
- **An INA219 wired as `ina226:` is refused instead of read as 40 V.** The
  driver now checks the manufacturer ID (register 0xFE, expects 0x5449
  "TI") before writing anything. A board before v1.0 carries an INA219 at
  the address `ina226:` expects; misconfigured, it showed 40 V on a 24 V
  supply, because the INA226 config word put the INA219 in its 16 V range
  and scaled what it saturated at by the INA226 LSB. The error now lands in
  hardware errors and tells the user to switch to `ina219:` and power-cycle
  the board.
- **New `POST /api/sensors/ina/refresh`** reads the on-board INA219/INA226
  on the spot and returns fresh values in the same list `/api/sensors/loaded`
  uses, instead of whatever the last scheduled poll saw — up to
  `update_interval` (60 s by default) old. The factory tester switches a
  bank of relays and needs the coil current within a second or two; without
  this, good boards failed with a delta of exactly 0.0 mA.
- Not checked on hardware.

### 🚌 CAN starts again

- **CAN never came up at all since the SDO feature landed.** `connect()`
  registered its SDO handlers with a method canopen-asyncio has never had
  (`sdo.add_callback()`), so it raised on every start — no heartbeat, no
  discovery, no CAN-MQTT bridge. The handlers now go through
  `LocalNode.add_write_callback`, and a Node ID write over SDO works.
  Tested on 192.168.50.220: "CANopen manager started".
- **A configuration pushed over CAN is now refused outright**, not validated
  and applied as before: nothing authenticates the sender yet, so any node
  on the bus could have replaced `config.yaml`. The push (0x2001 payload,
  0x2002 trigger) is refused with SDO abort `0x08000020` and a warning; it
  stays refused until signed payloads land (the Ed25519 plan).
- **Bus-off restarts back off instead of looping forever.** A bus with
  nothing else on it, or no termination, goes bus-off seconds after every
  restart; the monitor restarted it every time — a warning and an `ip link`
  call about every 4 s, forever, measured on 192.168.50.220 (nothing on
  `can0`). Restarts now back off from 2 s up to 5 min, the count resets once
  the bus has stayed out of bus-off for a minute, and the warning points at
  wiring and termination.

### 🔄 The panel says an update is running instead of showing a stale build

- **The panel now knows when a newer build is running.** Going from 1.5 to
  1.6, F5 used to show the old settings pages several times before the
  first-run wizard appeared: the service worker answered every navigation
  from its precache, so the old panel kept loading while the new service
  worker downloaded the whole build, and its API calls meanwhile succeeded
  against the new server. The build now carries the version from
  `boneio/version.py`; when the server reports another one, the panel drops
  its own service worker registration and caches and reloads once. Starting
  an update leaves a mark in the browser, so a controller that does not
  answer within the hour reads "update in progress, do not power off" rather
  than "API unavailable", and one that restarts back on the old version is
  reported as a failed update.
- **A short gap mid-update is not taken for a failed update.** One missed
  poll used to mark the update as "the controller restarted", so the old
  version answering again afterwards read as a failed update — exactly the
  moment the panel tells people not to power off. The restart window is now
  15 s without an answer; a restart with no migrations takes about 40 s on
  the test controller, so missing a faster one only loses the failure notice.
- **A build replaced mid-load reloads instead of leaving a blank page.**
  Found while checking the guard above in a browser: F5 right after an
  update can let the new service worker take the page over while the old
  `index.html` is still loading; its entry script then belongs to a build
  that is gone, the module fails its MIME check, and the page stays white.
  A handler ahead of the entry script, and one for `vite:preloadError`, drop
  this page's service worker and reload once, at most every 30 s.

### 🧙 The first-run wizard no longer offers cloud to a device that already has it

- **The wizard now reads the device's actual cloud state instead of always
  asking.** A controller upgraded from 1.5.x with cloud registration already
  on was still asked, on the wizard's cloud step, whether to turn it
  on — while the wizard itself was being served from its `boneio.app`
  subdomain. It read as if the upgrade had lost the setting. The wizard now
  takes `cloud.enabled` from `/api/init`, latched when the wizard opens, and
  drops the cloud step when it is already on; the back button follows the
  steps actually shown.

### 🖱️ The OS update card answers a click at once

- **The button no longer sits unchanged for seconds after a click.** Starting
  a system-update check left the card looking the same until the next state
  read caught up — several seconds on a BeagleBone, up to half a minute with
  `apt` busy. It now shows "Starting…" and a spinner right away, until the
  state shows the run or its result, and only the newest state read can flip
  the card.
- **The helper is asked for its supported verbs once per install**, not on
  every OS-update request — cached, keyed by the helper file's inode, mtime
  and size, so a migration that replaces the helper is asked again. Saves
  1-2 s of Python start-up per poll on a BeagleBone.

## v1.6.0.dev20 (2026-09-28) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🛟 The kernel check no longer cries "critical" on an early image

- **The check now reads the overlay path U-Boot actually reads.** A
  controller on an early image (kernel `6.18.2-bone12`, never upgraded) was
  told "Critical: do not restart, call support" after updating to dev19, on
  nothing worse than the layout the old UPGRADE.md itself produced — overlay
  under `/boot/dtbs/$uname_r/overlays/`, loaded from there by full path. The
  check now follows every `uboot_overlay_addrN` key, the path as written or
  the bare name in the boot kernel's directory, and repair can copy from the
  boot kernel's own directory when that is the controller's only copy.
- Clearing the false alarm needs migration 1.6.26 applied, not just the new
  code — it reinstalls `boneio-system`.
- Checked read-only on the dev controller (192.168.50.220, kernel
  `6.18.53-bone55`, overlay entered by bare name, overlay active): status
  `ok`, and the "next boot is this boot" guard returned `True`. Not checked
  on an actual `6.18.2-bone12` image.

### 📟 The screen says "Updating, do not power off" instead of looking frozen

- **A startup migration that runs for minutes no longer looks like a hang.**
  System migrations apply after the display has taken over and before the
  web server starts; on a controller several releases behind, an `apt
  install` step can take minutes with the host/version screen frozen and the
  panel not answering — exactly when someone unplugs it. The OLED, or the
  early boot screen on boards without one, now shows the share done and
  which migration is running, and the notice comes down once migrations
  finish.
- Not checked on hardware.

### 🛟 The startup overlay check can repair again

- **The safety net that restores a missing boot overlay at every start was
  dead since 1.6.6** and only logged "boneio-migrate helper not installed."
  `boneio-system` gains an `overlay-repair` verb the check now calls
  instead: it copies a boneIO overlay into `/boot/dtbs/$uname_r/` from
  `VALID_OVERLAYS`, under `/boot/dtbs` only, and also fills the boot
  kernel's `overlays/` so the check is not asked again on every boot. It
  never touches `uEnv.txt` — nobody is watching at startup.
- Migration 1.6.27 reinstalls `boneio-system`.
- Plans 1.6.5, 1.6.8, 1.6.9, 1.6.17, 1.6.18 and 1.6.22 are re-signed because
  they also install `boneio-system`, which changed twice this release.
- Not checked on hardware.

### 🪟 Covers move, stop and reverse closer to where they should

- **A stopped cover no longer loses the last poll's worth of travel.** Both
  the time-based and actuator platforms now share one movement loop
  (`BaseCover._drive_relay`): the position is recomputed once more after the
  relay turns off, the final wait is cut short so the relay drops at the
  target instead of on the next 50ms poll, and `stop()` interrupts the wait
  at once. Up to 5% of a short tilt was lost this way on every stop. Not yet
  tried on hardware.
- **Reversing direction now waits for the motor to stop first**
  (`direction_change_wait_time`, default 500ms) instead of switching the
  opposite relay on right after the other one turns off. Continuing the same
  direction is unaffected, and a stop during the wait leaves the relay off.
  This changes every existing cover on upgrade — set it to `0` to disable.
- **A full open or close now runs into the endstop** (`endstop_overrun`,
  default 10% of `open_time`/`close_time` — about 3s on a 30s cover) instead
  of stopping on the timer alone, correcting time-based position drift on
  every full travel. A cover already closed is not driven again. This
  changes every existing cover on upgrade — `0` disables it, for a motor
  without endstops.
- **A venetian blind at 0% with the slats open now responds to Close.** Only
  the position used to be checked, so Close did nothing; it now shuts the
  slats, without the endstop overrun, and the panel's Close button stays
  active until they are shut. Home Assistant's own card still disables
  Close at 0% since it looks at position — Close tilt works there.
- **`actuator_activation_duration` is applied**, not just stored. It was in
  the schema and the cover table but ignored, so a drive that ignores short
  pulses (Somfy J4 WT) never moved on a small tilt step. The relay is now
  held for the activation time plus the movement, added to the movement
  rather than subtracted from it. Default `0ms`; applied on config reload.

### 🧹 Minor

- **`scripts/build_local_wheel.sh`** builds a wheel from the working tree —
  schemas, frontend and package, uncommitted changes included — into
  `dist-local/`, so a change can be tried on a controller
  (`--boneio-wheel` / `BONEIO_WHEEL`) without cutting a dev release for each
  attempt.

## v1.6.0.dev19 (2026-09-28) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🧙 The first-run wizard no longer hides steps or loops back to a finished account

Found on a brand-new controller flashed straight from the dev18 image — not
one upgraded from 1.5. Both fixes below matter for **every** freshly flashed
controller: the first bug put every one of them on the same path as an
upgraded device, so every fresh controller also hit the second.

- **A fresh controller is no longer taken for one upgraded from 1.5.** The
  schema fills `web.auth` with its defaults (`allow_anonymous: false`) on
  every device, so the legacy-auth migration always found a non-empty block
  without a login pair, logged "web.auth is incomplete" and "Missing
  username or password", and marked the controller `configured_before` —
  which hid the Import and Devices steps from every fresh controller, the
  ones that need them most. Only a username or a password now makes
  `web.auth` count as a pre-1.6 block.
- **The wizard goes Account → Cloud → Done, and never back to Account.** On a
  controller the wizard treats as `configured_before` — every fresh one, plus
  any genuinely upgraded from 1.5 — creating the account used to jump
  straight from Account to Done, past the Cloud step the progress bar still
  showed, and "Back" from Done returned to Account and offered to create an
  account that already existed.
- Not yet tried on hardware.

### 🧹 Minor

- **Templates with nothing configured now matches Modbus and Sensors** (a
  centered, grey message) instead of a blue alert box, and Inputs' hard-coded
  "No inputs configured." is translated instead of English-only.

## v1.6.0.dev18 (2026-09-26) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🛟 A freshly flashed controller no longer boots into a black-screen loop

Since `boneio.service` stopped waiting for `multi-user.target`, a first boot
can reach a device node before udev has handed it to the `gpio` group. On a
dev17 controller that meant `PermissionError` on `/dev/i2c-2`, three times in
a row, into a crash loop — and because the image has no administrator
account yet, recovery refused too. Refusing recovery used to exit at once, so
systemd's restart came straight back into the same refusal every few
seconds, forever: a black OLED and Caddy answering 502. This is a regression
from dev14, when the recovery panel was added.

- **boneIO now waits for udev before giving up on `/dev/i2c-N`.** The first
  open of the I2C bus retries once a second for up to 60 s while the node is
  missing or not accessible, logging one WARNING when the wait starts and an
  INFO when it opens; after that the original error is raised as before.
  Reopens at runtime don't wait, and the legacy hardware scripts still fail
  fast.
- **The same wait applies to `/dev/gpiochip*`**, sharing the 60 s budget with
  the I2C bus. Before this, a chip not yet handed to `gpio` failed at once,
  was reported and skipped, and its inputs stayed dead — silently, with no
  crash and no retry — until boneIO was restarted by hand. Past the 60 s the
  chip is still reported and skipped, same as before; the wait only helps
  when udev catches up within that window, which is the common case.
- **A refused recovery now hands back to a normal start instead of looping
  forever.** The refusal (no web section, no usable account store, no
  administrator) logs why, shows "Start failed" / "Retrying in 60 s" on the
  OLED, and — under systemd — waits 60 s before exiting so the next start is
  a normal one rather than another recovery attempt. This is a trade-off,
  not a fix in itself: if the crash persists, the controller still does a
  real start that drives its outputs, roughly once a minute, instead of
  sitting in recovery. A device that does have an account, whose panel
  merely fails to serve, is unaffected — it's still offered the panel again
  on the next start.
- **Crash messages stay on the OLED instead of vanishing.** `luma`'s
  `atexit` hook switches the panel off and clears it on exit unless the
  device is marked "persist", so the crash notice used to show for about a
  second before the display went black. It now stays up until the next
  start.
- Diagnosed on a controller at 192.168.50.125 (`startup_failures.json`
  showed `PermissionError` on `/dev/i2c-2`); **none of these four fixes have
  been tried on hardware yet.**

### 📟 Warnings and errors reach the serial console without a login

- **Migration 1.6.25** installs a `journald` drop-in that forwards journal
  entries at warning level or worse to `/dev/ttyS0`, early boot included —
  journald does the forwarding itself, no extra process. The `boneio`
  account is locked by default, so the serial getty can't be used to read
  the journal. Reaching the UART header needs the enclosure open, and
  whoever has that already has the SD card and eMMC, with the whole journal
  and configuration on them — this doesn't lower that bar. The console is
  **not** masked: secrets are hidden only where the panel shows the journal
  (`/api/logs`), so the wire carries exactly what `journalctl` does. Part of
  adapting the 1.6 series to the CRA: a device that fails should be
  diagnosable without weakening its login.
- **boneIO now tells journald the level of every line it writes.** Plain
  stdout/stderr text is filed by systemd at `info` regardless of what it
  says, so none of boneIO's own warnings, errors or tracebacks reached the
  new serial console, and `journalctl -p err` and the panel's log-level
  filter didn't work either. When stderr is the stream systemd is watching,
  each line is now prefixed with its level for journald to strip; a crash
  outside the startup handlers is logged the same way via `sys.excepthook`
  and `threading.excepthook`.
- Not yet tried on Debian 13 hardware, only against a local journald.

### 🔇 A silent Modbus device warns once, then goes quiet

- **A device that stops answering logs one WARNING, not one ERROR per
  poll.** Failures are now tracked per unit and register group: the first
  is a WARNING, repeats are INFO with a running count, and the first good
  read afterwards logs — at WARNING — that it's responding again, so an
  outage visibly closes instead of burying every other warning in the
  journal.
- **pymodbus's own duplicate "No response" and "Repeating...." lines are
  filtered**, unless a pymodbus logger is named explicitly in
  `logger.logs` or boneIO runs with `-dd`.
- **An exception response is a failed read, not an online device.**
  pymodbus 3.x returns an `ExceptionResponse` with an empty registers list
  on purpose; the coordinator used to treat that as data, mark the device
  ONLINE, and then fail to decode the empty payload on every poll, at
  ERROR. It's now treated as a failed read of that group — retried, logged
  once as a WARNING and then as INFO — while the rest of the device's
  groups keep being read normally.

## v1.6.0.dev17 (2026-09-25) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 📟 "Setup required" stays on the OLED until an admin exists

- **The display now opens on a notice, not a blank panel.** A device with no
  administrator refuses its API from 1.6 on — a fresh image, or an update
  from 1.5 that had no `web.auth` to migrate — and until now the boot screen
  said so once and then went quiet, screensaver and all, leaving whoever
  walked up to the cabinet with nothing on the glass.
- **It does not sleep while the notice stands.** "Setup required",
  "Onboarding needed.", "Open in a browser:" and the panel's address replace
  the screensaver for as long as there is no administrator.
- **The button still leafs through the configured screens**; a minute
  without a press brings the notice back instead of dimming the display.
- **The address rebuilds every few seconds**, so a DHCP lease handed out
  after boot appears on the display, and a cloud address too wide for the
  panel breaks after a dot instead of losing its port.
- **The notice clears itself.** Whether an admin exists is checked every
  five seconds, so it goes away however the account was created — the
  first-run wizard, the accounts CLI, or a restored backup. Checked with a
  luma render and the test suite; not yet seen on a physical display.

### 🛟 A damaged boot partition no longer stops the boot

- **`/boot/firmware` mounts `nofail`.** It is the small FAT partition a PC
  can open — `sysconf.txt`, `boneio.txt` — and nothing the boot needs lives
  there; U-Boot reads `uEnv.txt` and the kernel from the ext4 root. FAT has
  no journal, and a power cut while it is mounted read-write leaves it
  dirty. Without `nofail`, the day `fsck.fat` or the mount gives up,
  systemd drops to emergency mode with a healthy root, no network and no
  panel.
- **Migration 1.6.23 teaches the helper a new action, `fstab_add_options`**,
  which edits only the options field of one mount point's entries, and only
  with options the helper itself lists for that mount point.
- **Migration 1.6.24 applies it** to `/boot/firmware`. Needs the helper from
  1.6.23. 1.6.24 is v2-only.
- Plans 1.6.5, 1.6.16 and 1.6.19 are re-signed because they install
  `boneio-migrate-v2`, which changed.
- New images get `nofail` on `/boot/firmware` from the eMMC flasher, so this
  is for controllers already installed.

## v1.6.0.dev16 (2026-09-25) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🔑 The MQTT password an image sets per device, kept out of the cache

Part of the 1.6.x work adapting boneIO Black to the CRA: boneIO is now ready
for images that set the broker password per device at first boot, and the
paths around that password stop working against it.

- **The config cache no longer holds secrets by value.** `.cache.pkl` used
  to pickle every `!secret` already substituted, with `secrets.yaml` outside
  the cache key — a password changed there did nothing until some unrelated
  edit invalidated the cache. `!secret` now caches as a reference and is
  resolved against the current `secrets.yaml` on every read; changing a
  secret takes effect on the next start, without the cold 20-30 s start a full
  revalidation costs.
- **Config migration v7 (`config_version: 7`) moves the broker password to
  `secrets.yaml`** (0600) for controllers installed before per-device
  passwords, leaving `password: !secret mqtt_password` in `mqtt.yaml`. A
  password already given as `!secret` is left alone; an existing different
  `mqtt_password` in `secrets.yaml` is kept and the new value goes under
  `mqtt_password_2`. Verified on the dev controller (192.168.50.220): the
  password is only in `secrets.yaml`, zero occurrences in `.cache.pkl`, MQTT
  connected.
- **Fixed: saving the MQTT page used to drop `!secret`.** Saving the MQTT
  page wrote the broker password into `mqtt.yaml` in plain text instead of
  keeping `!secret mqtt_password` — on every image since per-device
  passwords shipped. A saved section now keeps its `!secret` references, and
  a plain password entered on the MQTT page goes to `secrets.yaml`. Verified
  on .220.
- **A panel password change now reaches boneIO on its own address too.**
  Reconnecting after the `boneio` account's password changes only recognised
  the broker as "installed here" for `localhost`, `127.0.0.1` or `::1` — a
  config pointing `mqtt.host` at the controller's own IP or hostname
  (`.local`), copied from the address bar or shared with Home Assistant, was
  treated as remote and left with the stale password. The device's own
  hostname, loopback and any address the device can bind to now count as
  local (no DNS lookup); the new password goes to `secrets.yaml`.
- **A full factory reset keeps the device's MQTT password** instead of
  overwriting it with the example config's `boneio123` and deleting every
  `*.yaml` — `secrets.yaml` included, which holds the owner's credentials,
  not board configuration.

### ⏱ Longer panel timeouts

- **The first-run wizard allows 60 s.** Creating the first administrator is
  a scrypt hash plus two sudo calls, and a busy BeagleBone's first boot
  could take exactly the old global 5 s limit — the panel reported "could
  not create the account" while the server went on and created it anyway.
  Login now allows 30 s; operating-system and Caddy updates allow 30 s.

Only the manifest is re-signed for this release: no plan or system migration
changed since dev15.

## v1.6.0.dev15 (2026-09-25) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🛟 Updating the operating system, from the panel

Part of the 1.6.x work adapting boneIO Black to the CRA requirement for a
secure update channel: a controller shipped a year ago still booted the
kernel and the OpenSSL it left the factory with. Fixes now arrive without
anyone logging in, and every controller runs a Caddy that a release names.

- **A new "Operating system" card** checks for Debian updates, shows what a
  check found and a time estimate, runs the upgrade with a live log, and
  offers a restart with its reason — or refuses to offer one when the kernel
  the next boot would load is not ready.
- **A backup notice on every update screen** (boneIO, Node-RED, the operating
  system): download the configuration and the Node-RED flows first, and a
  link to the system images and recovery instructions in case the controller
  does not come back.
- **Automatic security updates, on by default.** Only Debian-Security lands
  this way, once a day, never a restart, never a removal; the BeagleBoard
  kernel stays manual, tied to the panel's own update check. A switch on the
  card turns it off and shows when it last ran; the security section says
  when it is off.
- **`dpkg` recovers after a power loss.** A boot that finds an interrupted
  `apt`/`dpkg` run now runs `dpkg --configure -a` at boot, instead of
  leaving the package database half-configured and every later `apt`
  refusing to run until someone fixes it by hand.
- **Caddy is pinned to a version boneIO names** (2.11.4), instead of
  `caddy:2-alpine` — whatever tag that happened to be the day an image was
  built. A "Caddy (HTTPS panel)" card shows the version running and moves
  the controller to the pinned one on request; the HTTPS panel drops for
  about 15 seconds while it does.
- **PackageKit and AppStream are removed** from the controller — a
  BeagleBone-unfriendly Cockpit dependency nothing boneIO uses, and the
  cause of `apt` runs ending in a D-Bus timeout instead of a clean log.
  Migrations can now remove packages as well as install them (`apt_purge`),
  simulated first and refused if apt would take anything off the device
  beyond the plan's own list.
- **New security check, `os_updates`**: critical when the next boot's kernel
  is not ready, a warning when a restart is due (with the reasons),
  informational when automatic updates are switched off.
- Fixed: the packaged `docker-compose.yaml` had lost `WEB_PORT`, so every
  image built since 1.6.15 proxied to 8090 whatever
  `web.port` said.
- Migrations 1.6.18–1.6.22 install the update helper, add `apt_purge` to the
  migration action set, purge PackageKit/AppStream, pin the Caddy image and
  turn on automatic security updates.

Verified on the dev controller: 161 packages upgraded in 1770 s, kernel
6.18.2-bone12 → 6.18.53-bone55, the overlay loaded after restart;
unattended-upgrades allowed only the Debian-Security origins; PackageKit,
AppStream and their four dependants purged, a system update check down to
36 s from 50; Caddy moved 2-alpine → 2.11.4 in 69 s with the HTTPS panel
down for about 15 s.

### 🔐 Alarm PIN codes, throttled and lockable

- **Wrong codes are throttled.** After five wrong codes in a row the alarm
  refuses every code, right one included, for 30 s, doubling with each
  further run of failures up to 15 min. One counter per panel, whatever path
  the code comes by; a command with no code is not counted, and PIN hashes
  are compared in constant time. The alarm command route now answers 403 for
  a wrong or missing code and 429 with `Retry-After` while locked, where it
  used to say "ok" to everything.
- **A "code lockout" binary_sensor in Home Assistant** goes on while codes
  are locked, with failed attempts and seconds left as attributes, so an
  automation can warn the owner or sound the siren while armed.
- **A PIN pad, not a text field.** Disarming, or arming when a code is
  needed, opens a window with an on-screen keypad — digits shown as dots,
  a physical keyboard still works — instead of a text box a phone's own
  keyboard would learn from. A wrong code clears the pad and shows the
  countdown; while locked the keys are disabled.
- **PIN codes are digits only** in the schema, or the SHA-256 the settings
  form stores in their place — Home Assistant is told `REMOTE_CODE`, a
  numeric keypad, so letters could never be typed there anyway.
- Fixed: the arming countdown now ticks every second between polls instead
  of jumping in three-second steps.

### 🗄️ Configuration integrity

- **Config writes are atomic.** Every save of `config.yaml`, an `!include`
  file, `secrets.yaml` or a migration used to truncate the file and write it
  again; a power loss mid-write left a file the controller could not boot
  from. Saves now write next to the target, fsync, rename over it and fsync
  the directory, keeping permissions and following symlinks.
- **One lock for every config save.** Section saves from the panel and the
  `yaml_patch` edits (broker password, `frame-ancestors`, removing the
  pre-1.6 login block) used to take no lock between them: each reads the
  whole file and writes it back, so two running at once left only the later
  one's change on disk and the other's silently lost. They now share one
  reentrant lock, and the routes that used to run from the event loop now
  run in a thread.
- **A configuration pushed over CAN is checked before it replaces
  `config.yaml`.** Anything on the bus could write the SDO that triggers a
  reload; the payload now goes through the same validation as a normal
  start before it replaces the file, and the previous file is kept as
  `config.yaml.sdo.bak`.
- Fixed: quick actions and Teach Mode now store what the input editor
  offers — actions were written to a key the config loader discarded, an
  edit in the flat format dropped fields it did not name, and
  `virtual_switch` was refused as unknown. Teach Mode and both action
  editors, which change the configuration, are now offered to
  administrators only.

### 🧭 Panel

- **A live card for every entity**, on long press or right click: state,
  controls and recent events in one place, in the manner of Home Assistant's
  more-info dialog, available to a viewer as well as an administrator.
- **Templates takes the phone's bottom bar** when the configuration has a
  thermostat, alarm, gate or irrigation controller.
- **The binding matrix rows are coloured by input kind**, and remote and
  local covers gain a "Set position" action.
- **The header and device details name who is signed in and as what.**
- **Lox UDP now forwards Modbus readings** (temperature, humidity, etc.) to
  the Miniserver, one datagram per entity.
- Fixed: the settings section list no longer flashes shut on a phone, and
  the bottom bar's drag handle only shows where it actually opens a sheet.

### 🐛 Fixes

- **MQTT stays connected through a bad payload or a handler error**, instead
  of ending the session loop until the service is restarted.
- The Lox Config template pointed at the Miniserver's own address instead of
  the address boneIO reaches it from, so `VirtualOut` commands and input
  filters targeted the wrong end of the link.
- A Modbus sensor JSON definition (`qdw90a`) had its pressure unit
  capitalised (`Bar` instead of `bar`).

## v1.6.0.dev14 (2026-09-24) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🛟 A recovery panel for a controller that cannot start

- **A config that does not load no longer ends in a restart loop.** boneIO
  serves a small recovery panel on the panel's own port instead, with outputs,
  buses and the broker left alone: the error with file, line and column, an
  editor for the YAML files, "Check config", the service log with secrets
  scrubbed, restoring a backup, and a restart back to normal operation.
- **Three crashed starts in a row lead there too**, and recovery retries a
  normal start by itself after 10 idle minutes.
- **Access is the regular panel's**: same accounts, token, CSRF and login
  limiter; every `/api/recovery` route is admin-only. A device without an
  account gets no panel.
- The OLED says recovery mode and shows the panel's address.

### ⏰ Schedules say what they did

- **Every run is recorded**: ran, skipped by its own condition, or failed;
  from the timer, a catch-up or by hand; with its duration and error. The last
  twenty runs per schedule are kept, and nothing is written before the clock
  is set.
- **The panel** gets a "last run" column, the run history, and an on/off
  switch, updated live over the WebSocket.
- **Home Assistant** gets each schedule as a switch plus three diagnostic
  sensors (next firing, last firing, last outcome), all from one retained
  message. A switch set from Home Assistant stands until `enabled:` in the
  YAML is changed.
- **`last_fire` changed meaning**: it is set whenever the timer fires,
  whatever the outcome, and after the actions rather than before.

### 🧭 Navigation, login and header

- **Phones and tablets (below 1280 px)**: a bottom bar with Outputs, Inputs,
  Sensors, Modbus and "More" replaces the burger and side drawer. The
  settings and diagnostics section bar sits on top of it.
- **Desktop**: a 48 px top row with the device name, version and serial as
  plain text; 40 px tabs, the active one a tinted pill readable in both
  themes; the menu row no longer lets the page show through.
- **Login**: redesigned, with theme and language pickers, visible labels,
  a show-password toggle and the device name. **Logout asks first.**
- **Language picker** is a bottom sheet on phones.
- **Templates**: thermostats, alarms, gates and irrigation share one tile —
  icon, name, state in words, 44 px controls. Groups share a row instead of
  each taking a full-width card. The alarm's modes are no longer coloured as
  if armed-away were an emergency; gates fill the button that undoes the
  current state and label Opening and Closing.
- **Irrigation**: the controller tile shows the state, the countdown, the
  cycle controls and the zones; schedules and settings open in a dialog, so
  switching between them no longer changes the tile's height. A disabled
  schedule or a skipped next cycle is said on the tile.

### ⚙️ Configuration

- **`gpio_mode` and `clear_message` removed from the schema.** Both had been
  ignored at runtime, but they stayed in `schema.yaml`. So anyone who gave
  the schema to an LLM got configs full of them.
  - `gpio_mode`: pull-up/pull-down comes from the kernel overlay.
  - `clear_message`: sent an empty MQTT message after a click, the way
    Zigbee2MQTT clears its `action` sensor. It only mattered while clicks
    reached Home Assistant as a sensor, and it quietly stopped working in the
    2025 input refactor. Its toggle is gone from the binary sensor form.

  Config migration v6 deletes both keys from `event` and `binary_sensor` on
  the next start. That includes sections kept in a separate file via
  `!include`. `config_version` goes to 6.

### 🐛 Fixes

- **A remote device can no longer take the controller down.** An exception
  while setting up remote devices ended the whole application; it is now
  logged and the controller runs without them.
- **Schedule sensors in Home Assistant** listened to topics nothing published.
- **Hostname**: names the system helper refuses (capitals, underscores) get a
  readable 400 instead of a 500.
- **Live views survive a reload**: a missing `schedule` event type killed the
  WebSocket handler after its first message.
- **Settings open faster**: the config schema is fetched and normalised once
  per page load instead of on every visit.

## v1.6.0.dev13 (2026-09-23) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🔐 The SSH password is the owner's, set once

- **The image ships the `boneio` account locked** instead of expired. Expiry
  made whoever logged in first choose the next password, which need not be the
  owner; locked, nothing logs in until a password is set.
- **The first-run wizard sets it.** The password given for the panel's first
  administrator becomes the SSH password for `boneio`, and the wizard says so
  before asking. A panel password change later leaves it alone, and says so.
- **`boneio-system` can set it exactly once** (`service-password-init`), and
  only from states that grant nothing new: locked, still on `Black`, or empty.
  A password the owner chose is refused. The password travels on stdin.
- **New security check, `ssh_password`.** `Black` or no password is critical;
  the remedy is `passwd` over SSH.
- Migration 1.6.17 reinstalls `boneio-system`.

## v1.6.0.dev12 (2026-09-23) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### 🔌 Hardware revision 1.1

1.1 is 1.0 plus the buzzer — same pinout, same expanders, same power monitor —
so the board maps are a copy and the device tree overlay is the 1.0 one. It is
selectable in the panel, accepted by the schema, and carried by the eMMC
flasher: a board identified by the DS2484 probe is stamped 1.1, because nothing
on the I2C bus tells 1.0 and 1.1 apart and 1.1 is what comes off the line.

`boneio/boards/README.md` now writes down what those directories are and what
has to change to add the next revision — four files in three languages, until
now discoverable only by grep.

### 🔇 The buzzer belongs to 1.1

It was mapped in the 1.0 board maps as well, where the part is not fitted, so a
config asking for `boneio_output: buzzer` got an output that logged sysfs write
errors instead of beeping. A 1.0 config naming it is now refused at load.

### 📱 The QR code on the display points where Home Assistant points

The two addresses were assembled separately, so a cloud-registered controller
showed its certificate name in Home Assistant and a bare IP on the OLED — the
one address a phone cannot get a clean certificate for. Both read the same
property now.

That property took its address once at startup and never updated it. On DHCP
the lease can arrive after boneIO is up, and Home Assistant then had no device
link at all until a restart; the network poll the display already runs carries
the address into it now. A missing address is reported as the string `none`,
which is truthy and had been going out as `https://none:8443`. And the old path
read the network screen's data, so enabling the web screen on a device without
it raised `KeyError`.

### 🔑 Changing the broker password no longer takes the device offline

The account the broker-password panel changes is the account boneIO itself
connects with, and the client read its credentials once, at startup. After a
change mosquitto drops the connection whose password no longer matches, and
boneIO then retried for ever with the old one — offline until somebody edited
the configuration and restarted it.

The panel now has a toggle, on by default, on the row of the account boneIO
uses on the local broker: store the new password in boneIO's own configuration
and reconnect with it. The write follows `mqtt: !include mqtt.yaml`, the layout
every shipped controller has, and a `!secret` is followed to its secrets.yaml
instead of being overwritten.

The `mqtt` section reconnects in place when only `host`, `port`, `username` or
`password` changed. Anything else in it still asks for a restart.

### 🗓️ Saving a schedule keeps its actions

The panel dropped the `actions` list of every schedule on the way out, so a
schedule with an action showed it in the table and then failed to save with "A
schedule with no actions would fire and do nothing". Inputs keep their actions
per click type, schedules as a plain list, and only the first shape was handled.

### ⚡ Shorter startup

- The packaged `schema.yaml` is trusted instead of being re-verified as a
  cerberus schema on every boot, which was 93% of a cold load: 37.0s → 2.2s on
  the dev BeagleBone. The check runs in the test suite, and
  `BONEIO_VALIDATE_SCHEMA=1` brings it back for editing the schema on a device.
- The ESPHome, WLED and mock-device backends are imported on first use, not
  when the web UI's routes are built.
- The login placeholder hash is made on first use instead of at import, which
  had cost every boot about a second of scrypt.
- Remote devices are configured after the web UI has served its first
  response, and the loop yields between them, so the UI no longer binds its
  port and then answers nothing for four seconds.
- `-d` adds a watchdog that reports anything blocking the event loop for more
  than 0.4s.

### 🧰 Config caches

A config or schema cache written by another build is treated as a miss rather
than a crash, and the boneIO version is part of the schema cache's
fingerprint. A stale 1.5-era cache that never shipped was removed from the
repository.

### 🌐 Translations

The settings headers for location, schedules and virtual switches had no
description and showed a raw key. `check-translations.cjs` now also requires a
label and a description for every section in every locale.

## v1.6.0.dev11 (2026-09-22) — 1.6.x security series

Still a beta. See RELEASE_NOTES.md before installing anything.

### ☀️ Schedules, and things that happen on their own

`schedule:` fires actions at a clock time or at a moment the Sun defines —
sunrise, the twilights, the golden and blue hours — with an offset, a random
spread, and conditions. `location:` supplies the coordinates, editable on a map
in the panel.

`earliest:` and `latest:` hold a sun anchor inside a clock window. In Warsaw
civil dusk is 21:50 on the longest day, so "living room at dusk, bed at 23:10"
collapsed to eighty minutes in exactly the season a house is empty.

### 🏳️ Virtual switches

A flag with no relay behind it, read by conditions and set by actions, and a
switch in Home Assistant. It carries `on_turn_on` / `on_turn_off` action lists
of its own, which is what lets a mode clean up after itself when it is turned
off — and catch up when it is armed after the moment a schedule was due.

`probability:` on an action runs it only some of the time. Written for presence
simulation: `jitter` randomises *when* a step happens, this randomises
*whether*, and only the second breaks a pattern an observer can read.

### 🏠 Presence simulation

Settings → Control → Schedules → Presence simulation. Four questions, and what
comes out is one virtual switch and one schedule per light — ordinary entries,
editable afterwards, with nothing extra running.

### 🐛 A clock the board cannot keep

The BeagleBone has no battery-backed RTC: it boots in the year 2000 until NTP
answers, which needs the network first. Cached sun times are now dropped when
the clock is set and when the timezone changes — the provider was answering
with the old zone until a restart.

Schedules inside the hour that the spring clock change removes used to fire an
hour late while the log and the panel both printed the time that was asked for.
They now fire at the first moment that exists.

### 🐛 A permission check that could not run is not a permission that is missing

Six async routes shelled out with blocking calls, one of which hangs when the
NTP server is unreachable — the exact moment somebody opens the Timezone page.
That stalled every other request, the browser gave up at five seconds, and the
panel turned a timeout into "the rule is not installed, apply your pending
migrations" while the migrations page correctly said all of them were applied.

### 🔒 Configuration refuses more at load time

Two names that fold to the same identifier, a virtual switch whose own actions
set itself, and a condition naming a virtual switch that does not exist. The
last one matters because of which way the runtime fails: an unresolvable
condition entity is logged and the action runs anyway, so a typo in "only while
nobody is home" fired everything it was meant to hold back.

### 📇 `name:` instead of `id:`

Entries are written with a free-text `name:` and the identifier is made from it
— "Nie ma nas w domu" becomes `nie_ma_nas_w_domu`, accents folded. `id:` is
still accepted for a reference that has to survive a rename. `description:` is
a note nobody reads.

The reliability fixes from the 1.5.x line, forward-ported.

### 🐛 The OLED no longer puts I2C in front of the GPIO reader

Drawing a screen is cheap — a 128x64 PIL image — but handing it to the panel is
an I2C transfer of about a kilobyte that first waits for the bus lock shared
with the relay expanders and every I2C sensor. That transfer ran on the event
loop, and the output and input screens redraw straight from the event bus
worker, so every relay that switched put a kilobyte of I2C ahead of the GPIO
reader.

The device is now wrapped so that only the transfer moves to its own thread;
the drawing code is unchanged and still builds its image on the caller's
thread. Frames are coalesced rather than queued — a screen is a snapshot, so a
burst of events leaves one redraw behind it instead of a backlog. The goodbye
screen is flushed before the machine powers off.

Same family as the INA219, temperature sensor and `Cover.stop()` changes in
v1.5.4.

## v1.6.0.dev10 (2026-09-19) — 1.6.x security series

Brought under the **EU Cyber Resilience Act** (Regulation (EU) 2024/2847), which
sets cybersecurity requirements for products with digital elements sold in the
EU. Its reporting obligations have applied since 11 September 2026 and its
substantive obligations apply from 11 December 2027. These releases are the work
of meeting those requirements; they are not a declaration of conformity.

### 🔐 Security

- **Signed migration plans** — plans are frozen and signed at release time with
  an Ed25519 key that CI does not hold, and verified on the device against two
  pinned trust anchors. *Delivering security updates through a secure
  mechanism.*
- **Named privileged operations** — container management, CAN setup, the device
  tree overlay, timezone and hostname moved from wildcard sudo rules to three
  helpers with closed vocabularies. *Least privilege, attack-surface
  minimisation.*
- **No endpoint collects a system password** any more, except the one-time
  bootstrap on a device with no helper at all.
- **`docker-compose.yaml` belongs to root** — `docker compose up` executes it,
  so being able to write it was being able to run a container as root with the
  host filesystem mounted.
- **The `boneio` account is out of the `docker` group**, which is root without a
  password. Fresh images no longer grant it; existing devices lose it through
  migration 1.6.11.
- **Roles enforced on the settings routes** — a viewer could reach the settings
  menu through a long press on an output and issue quick actions.
- **Onboarding, RBAC, login hardening, secret masking, Node-RED adminAuth, SSRF
  and CSRF protection** — see `SECURITY_ROADMAP_1.6.md` for the mapping from
  each to the requirement it serves.

---

## v1.6.0.dev1 (2026-08-02)

### ✨ New Features

- **Remote Cover Output support** — `remote_outputs` now supports `output_type: cover` for ESPHome covers. `RemoteCoverOutput` integrates with `CoverManager` and supports `is_open`/`is_closed` state tracking, toggle (open→close→open with stop during motion), and EventBus emission.
- **ESPHome cover callbacks** — `ESPHomeRemoteDevice` now has `register_cover_callback()` / `unregister_cover_callback()` for independent cover state subscription, alongside existing switch and binary sensor callbacks.
- **WLED cache refresh button** — New "Refresh effects & palettes cache" button in the WLED device edit form. Calls `POST /{device_id}/refresh_wled_cache` to re-fetch effects/palettes from the WLED device without removing and re-adding it.

### 🐛 Bug Fixes

- **WLED device type defaults to "boneIO Black"** — When manually adding a WLED device, changing the protocol to WLED now auto-sets `device_type` to `wled` (previously stayed at default `boneio_black`). Same fix for ESPHome API → `esphome`.
- **Discovered WLED/ESPHome devices not filtered** — WLED and ESPHome scan results now filter out already-configured devices by host/IP, preventing duplicates in the discovery table. After deleting a device, re-scanning will show it again.

### ♻️ Refactoring

- **Remove `any` from `RemoteOutputForm`** — Replaced all 5 `any` types with proper interfaces (`RemoteOutputFormData`, `RemoteOutputFormSchema`, `RemoteOutputType`). `updateField` now uses generic constraint `<K extends keyof RemoteOutputFormData>`.

---

## v1.5.6 (2026-09-30)

Prepares 1.5 controllers for the update to 1.6, and fixes Home Assistant
moving entities out of their room.

### 🏠 Entities stay in their room in Home Assistant

Field report on 1.5.5: HA first created "Black - Salon" with the room's
entities in it, then moved them to the main "Black" device; a cover set to
`shutter` in boneIO ended up as a window.

Setup published the right discovery payload. Right after it, the startup
resend rebuilt every payload from the entity objects, and those did not keep
everything setup had read from the config. The rebuilt payload replaced the
first one, and also the cached copy replayed every time HA restarts.

- **Covers** keep their area and `device_class` (shutter, blind, curtain…).
- **Output groups, Dallas and ADC sensors** keep their area.
- **`show_in_ha: false` is honoured by the resend** for covers, inputs,
  Dallas and ADC sensors, and for remote outputs, where it is the default —
  they were published to HA anyway.

The restart after the update publishes the corrected payloads, which should
put the entities back under their room devices without removing anything in
HA: `unique_id` does not depend on the area, so HA keeps the same entities.
Retained discovery topics of hidden entities left by 1.5.5 are cleared at
startup, since they are no longer in the cache.

Checked on a controller (config from 1.6, both device naming modes), reading
the retained discovery payloads after startup. Without the fix a cover with
`area: living_room` and `device_class: shutter` ended under "boneIO Black
32x10A" with no class; with it, under "boneIO Black 32x10A - Living Room" as
a shutter — the same for a venetian cover, an output group and an ADC sensor.
`unique_id` was identical in both runs, and the only other difference was
two entities no longer published: the internal OLED button and a remote
output without `show_in_ha`. Not tried against a real HA instance.

### 🧭 The panel says an update is running instead of showing a stale build

Reported going from 1.5 to 1.6.0.dev20: F5 showed the old settings pages five
times before the first-run wizard appeared. The panel's service worker answers
every page load from its own copy of the build, so the old panel kept coming
back until the new service worker had downloaded the whole new build from a
controller busy starting up — and the old panel's requests meanwhile succeeded
against the new server, which it then drew with pages written for 1.5.

- **The build knows its version** (from `boneio/version.py`). When the server
  reports another one, the panel drops its own service worker and cached copy
  and reloads once, which fetches the new panel straight from the controller.
  If that does not help, it says so, suggests Ctrl+Shift+R, and offers to go on
  anyway. It never reloads in a loop.
- **Starting an update leaves a note in this browser** for an hour. A
  controller that does not answer is then "update in progress — do not power
  off", with the target version and the time since it started, rather than
  "API unavailable". Without the note: "not responding, probably starting up or
  updating".
- **A controller that restarts back on its old version** is reported as a
  failed update, as a notice over the working panel.
- **The update page waits for the new version to answer** instead of reloading
  three seconds after "success", which could land on the old server still
  stopping or on no server at all.
- **A build replaced mid-load no longer leaves a blank page.** F5 right after
  an update can let the new service worker take over while the old page is
  still loading; its scripts are then gone and the page stayed white. A
  failed script or lazy view now drops the service worker and reloads once.

The note uses the same key and shape as 1.6.0.dev21, which reads it, so the
update from 1.5.6 to 1.6 is the first one covered from both ends. Updating
straight from 1.5.5 or older to 1.6 still shows the old panel once: a hard
refresh (Ctrl+Shift+R) skips it.

Not tried on a real controller yet. Checked in a browser with the production
builds and their service worker against the 1.6.0.dev20 test controller: a
1.5.6 panel kept by the service worker, with the 1.6 build on the server,
ends on the 1.6 panel after one automatic reload; with 1.5.6 still on the
server it stops at the manual screen without looping.

---

## v1.5.5 (2026-09-21)

Hotfix on top of `v1.5.4`. The same symptom came back from the field with
1.5.4 installed: clicking an input logged `Detected SINGLE click` but the
output action never ran, and only restarting the service brought it back.

v1.5.4 fixed one half of this and left the other. The dispatcher no longer
*dies* on a cancelled listener — but it could still *block* on one forever,
and that is what was happening.

### 🐛 A WebSocket client that stops answering no longer stops the controller

In the same journal, hypercorn logged `OSError: [Errno 113] No route to host`
— a browser whose host had left the network. Nothing raises
`WebSocketDisconnect` for a peer that has merely stopped being routable: the
socket stays in `active_connections`, the kernel send buffer fills, and
`writer.drain()` inside hypercorn waits for as long as TCP keeps retrying.

The WebSocket broadcast is a global listener for all six event types, and every
entity event is dispatched by one worker task that awaits it. So that wait
became everyone's: inputs, outputs, covers and sensors all stopped being
delivered, while the click detector — which sits upstream of the bus, on plain
event-loop timers — carried on logging clicks that no longer did anything.

- **Each frame is bounded** by `WS_SEND_TIMEOUT` (5s). A client that misses it
  is dropped, not waited on.
- **Sends run concurrently**, so a batch of unreachable clients costs one
  timeout rather than one each.
- **The manager's lock is no longer held across the sends** — held across them,
  one stuck client also blocked every other caller.

### 🔎 A stalled event bus now says so

The failure was silent twice, which is most of why it took two releases. The
dispatcher records which listener it is awaiting, and once a wait passes 20s it
logs an error naming that listener and saying that everything queued behind it
is stalled.

This is diagnostics only; it changes no behaviour and cancels nothing.

### Not fixed here

The hypercorn traceback itself (`Unhandled exception in client_connected_cb`)
is upstream: `TCPServer._close()` catches `BrokenPipeError`,
`ConnectionAbortedError`, `ConnectionResetError`, `RuntimeError` and
`CancelledError`, and `EHOSTUNREACH` is none of those; it is raised from a
`finally:` block, outside the `except OSError` in `run()`. It is log noise, it
does not affect operation, and it predates 1.5.4.

---

## v1.5.4 (2026-09-21)

Hotfix on top of `v1.5.3`, for the report of inputs that stop responding —
"sometimes" on 1.5.1, "very often" on 1.5.2 — with nothing in the log about the
button press.

The inputs were not at fault. A debug capture from an affected controller shows
the asyncio event loop standing still for 40 seconds: every MainThread log line
stops, including the once-per-7s migration status poll, while the Modbus worker
threads keep publishing and their message ids run on. Nothing reads GPIO while
the loop is stopped, so the edges are dropped in the kernel buffer and the
detector is left mid-press.

### 🐛 Blocking I2C taken off the event loop

Reading an I2C sensor is a blocking transfer that first waits for a bus lock
shared with the relay expanders, the OLED and every other device on the bus.
Both sensor readers did that wait inline in their coroutine, so it was the
event loop that waited — and with it the GPIO reader, every timer and the whole
event bus.

- **INA219** reads all of its measurements in a worker thread, in one hop.
- **Temperature sensors** (PCT2075, MCP9808) read in a worker thread.

### 🐛 The event bus no longer dies on a cancelled listener

Every input, output, cover and sensor event is dispatched by a single worker
task. `CancelledError` is a `BaseException`, so a listener raising one passed
straight through the `except Exception` handlers and ended that task — with no
traceback, because a task ending that way counts as merely cancelled, and with
nothing watching or restarting it. From then on the queue filled and nobody
drained it: every input dead at once, nothing in the log, only a restart would
bring them back. The websocket broadcast, which is a global listener for all
six event types, raises exactly this when a browser disconnects mid-send.

A cancelled listener is now contained and logged; cancellation of the worker
itself still works.

### 🐛 Orphaned long-hold timer chains

A long press runs a self-rescheduling 200ms timer chain, and only the newest
handle is kept. If a release went missing — the edge lost while the loop was
blocked, or swallowed as a bounce — the next press started a second chain while
the first was still running and now unreachable: nothing could cancel it, and
its safety timeout measured against the new press, so it never tripped. Each
such press added another chain firing LONG five times a second.

- A press now ends any chain still running from the previous one.
- A chain that stops on its own drops its handle, instead of leaving a stale
  one that made the next ordinary short click emit a phantom LONG as well.

### 🐛 Stopping a cover no longer freezes the loop

`Cover.stop()` waited for the movement thread and then de-energised both relays
over I2C, all inline in the coroutine — up to half a second of stopped event
loop. `toggle`, `toggle_open` and `toggle_close` all call `stop()` first, so an
ordinary button press on a cover paid for it, and nothing read GPIO meanwhile.
The wait and both relay writes now happen in a worker thread, in the same order
as before.

### Not changed, and why

The per-write `IODIR` verification in the MCP23017 driver and the expander
health watchdog were both considered as suspects and both cleared. One extra
one-byte register read per relay write is on the order of 100µs of bus time —
three orders of magnitude short of explaining a 40-second stall — and it guards
a failure mode seen in the field. Throttling it only traded a real protection
for nothing measurable, so it stays as it is.

---

## v1.5.3 (2026-09-19)

Hotfix release on top of `v1.5.2`. Two input-configuration bugs reported from
the field, plus three more found in the same code while fixing them — all of
which made the WebUI disagree with the running device.

### 🐛 Bug Fixes — input settings that needed an application restart

Reported after flipping **Inverted** on a binary sensor in Settings → Inputs:
the value was saved to YAML and the hot reload ran, but the input went on
reporting the old polarity until `systemctl restart boneio`.

The reload machinery itself was fine — the WebUI does `PUT /api/config/...`
followed by `POST /api/config/reload`, and the manager routes that to
`InputManager.reload_inputs()`. The gap was one level down: rather than
rebuilding an existing input, the reload updates it in place, and it updated
exactly four things — actions, name, area and device_class. Everything read in
`__init__` and baked into the GPIO detector was left on its old value, which is
why restarting the service fixed it and reloading did not.

- **`inverted` is applied to the running sensor.** `update_inverted()` swaps
  the sensor's click types, re-reads the pin and re-anchors the detector.
- **The first edge after a polarity change is no longer swallowed.** The
  detector's cached state still described the old polarity, so the next edge
  looked like "state unchanged" and was dropped; the pending debounce window
  belonged to the old polarity too. Both are reset with the change.
- **The state is republished straight away.** After a flip the reported state
  is the opposite one, so MQTT, Home Assistant and the WebUI are told at once
  instead of waiting for the next physical edge.
- **`bounce_time` is applied too**, for binary sensors and event inputs alike.

`gpio_mode` is deliberately untouched: it is deprecated, ignored at runtime
(the kernel overlay handles it) and never set from the interface.

### 🐛 Bug Fixes — time values lost on the hot-reload path

All three of the following come from one root cause. Time fields are declared
in the schema with a `positive_time_period` coercion, so at startup they reach
the input as `TimePeriod` objects. The hot-reload path deliberately skips
Cerberus validation for speed, so on a reload the very same fields arrive as
whatever the YAML holds — a bare number of milliseconds where the WebUI wrote
one (`BinarySensorForm`), or a string such as `"300ms"` where it wrote that
(`EventForm`, and any hand-written config). The code that consumed them only
understood `TimePeriod`.

- **Custom click timings no longer reset on every reload.**
  `double_click_duration`, `long_press_duration`, `sequence_window_duration`
  and `max_long_press_duration` silently fell back to 220/400/500 ms and 120 s
  each time the config was reloaded, because the helper that converted them
  returned the default for any string. A fresh boot honoured the configured
  values, so the timings changed under the user without anything in the log.
- **Adding an input no longer risks aborting the reload.**
  `GpioBaseClass.__init__` called `.total_in_seconds` straight on the value,
  which raises `AttributeError` on a number or a string. The only handler
  around that call catches `GPIOInputException`, so the exception escaped the
  reload instead of being reported against the offending input.
- **`bounce_time` resolves the same way everywhere.** An absent key means the
  WebUI stripped it as a default, so it resolves to that input type's schema
  default — 120 ms for a binary sensor, 30 ms for an event.

Every one of these now goes through `parse_time_to_ms`, which reads
`TimePeriod`, bare milliseconds and strings with a unit alike, and still falls
back to the documented default for a value it cannot parse.

### 🐛 Bug Fixes — binary sensors offered the wrong device classes

Reported from Settings → Inputs: the **Device class** list held only Button,
Doorbell and Motion regardless of input type. Those are the Home Assistant
*event* device classes; a binary sensor should be offered door, window,
opening, moisture, smoke, gas, occupancy, vibration, tamper and the rest.

- **Each input form now gets its own schema.** The merged `local_inputs`
  section used the event schema as its base, on the stated assumption that
  event is a superset of binary_sensor. It is not: `device_class`, `actions`
  and `bounce_time` differ, and `initial_send` exists only on binary_sensor.
  `BinarySensorForm` reads its options straight from the schema, so it was
  handed the event list. The section schema now carries the union of both
  property sets plus each item schema under `x-variants`, and the form renderer
  picks the variant for the type being edited.
- **Side effects of the same fix.** `BinarySensorForm` now also gets the
  pressed/released action types and the binary-sensor `bounce_time` default
  from the schema instead of falling back to hardcoded lists.

The backend schemas were already correct — `binary_sensor.schema.json` has all
27 device classes and `event.schema.json` the three event ones. Nothing in
config.yaml needs changing.
---

## v1.5.2 (2026-09-10)

Hotfix release. Branched from `v1.5.1` and carries the fixes that had accumulated
on `dev-debian13`, minus the 1.6.0 feature work (remote cover output / WLED cache
refresh button), which stays on the feature branch.

### 🐛 Bug Fixes — relay outputs stop switching until restart

Reported on a Black 32x10A: after 12-48 hours, OUT_09-OUT_15 stopped switching
physically. WebUI and Hardware Test showed the state changing, no errors in the
log, and `systemctl restart boneio` restored everything instantly. Those outputs
are Port A of one expander (`mcp_right` @ 0x24) — a whole chip, not scattered pins.

- **MCP23017 configuration loss is now detected and repaired.** A supply
  brown-out or electrical noise resets the expander to its power-on state,
  `IODIR = 0xFF`, every pin an input. Nothing in the write path could notice:
  OLAT is writable and readable regardless of IODIR, so writes kept succeeding
  and reading back correctly while the pins sat high-Z and the relays ignored
  every command. `IODIR` was written once in `__init__` and never verified again,
  which is exactly why restarting the service fixed it. A watchdog now re-checks
  `IOCON`/`IODIR` on every MCP23017 every 30 s, logs a WARNING naming the
  expander, and reconfigures it — restoring the latches *before* re-enabling the
  drivers so the relays go straight to the last commanded state.
- **`IOCON` is now set correctly regardless of the bank the chip is in.** The old
  code wrote `0x20` to `0x0A` and `0x0B` "for robustness in case of dirty
  startup", but with `BANK=1` address `0x0A` is `OLATA` — the write landed on the
  output latch (turning on pin 5) and never cleared the bank bit, leaving the
  driver addressing the wrong register map permanently. Zeroing `0x05` first
  forces `BANK=0` from either map.
- **Writes are computed from the driver's cache, not the hardware latch.**
  `_write_pin` recomputed the whole port from an OLAT read, which is wrong once
  the expander has been reset — and that is exactly when a command is most likely
  to arrive, because the user has noticed the relays are dead and started
  clicking. Switching one pin then dropped every other pin on that port from the
  cache, and the watchdog faithfully restored the corrupted value, turning a
  silently dead output into a silently wrong one. The cache only ever changes
  under the driver's lock, so it cannot drift on its own; the hardware latch can.
  The hardware read is now only used to detect that divergence — and when it is
  found, the expander is reconfigured on the spot, so recovery happens on the
  first write instead of up to 30 s later.
- **Cold-boot safe level is derived from polarity** instead of only writing
  `0xFF` when `inverted` is set. On an active-HIGH board a mis-detected polarity
  made the "keep relays OFF" branch latch `0xFF` and energise all 16 relays as
  soon as `IODIR` enabled the outputs.

### 🐛 Bug Fixes — covers silently immobile

Reported on a Black cover board: 4 of 10 blinds stopped responding to every
command and a full reboot did not help. The log showed `open_time=0ms` for
exactly those four.

- **A cover with `open_time`/`close_time` = 0 now says so.** `_move_cover`
  returned before `relay.turn_on()`, so the relay was never energised — while the
  cover still flipped to IDLE and published state, making the UI and logs look
  like the command had worked. From position 0% `close()` also short-circuits on
  `position <= 0`, so no command could ever move the cover again. The condition is
  now reported as an ERROR both at startup (naming the cover) and on every
  movement attempt, for time-based and venetian covers alike. Movement behaviour
  is unchanged — a zero time is still a misconfiguration to fix in the cover
  settings, but it is no longer invisible.

### 🐛 Bug Fixes — hostname out of sync with the MQTT serial

- **Hostname never got set on Debian 13.** `set-hostname-once.sh` read the MAC
  from `/sys/class/net/eth0/address`, but the NIC is `end0` on Debian 13, so the
  read failed silently and the hostname kept whatever it had. The MQTT topic
  prefix derives the same identifier from the live interface, so the two drifted
  apart — a device answering as `blk266957` on the console while publishing to
  `boneio/blk9e8fef`. That is not cosmetic: it makes a single device look like
  two when correlating logs against a shell session, which is exactly what
  happened while diagnosing the expander fault above.

### 📋 Carried over from `dev-debian13`

Overlay repair after kernel upgrade, journald/log2ram sizing, orphan journal
pruning, non-blocking GitHub and Docker Hub fetches, irrigation control fix,
Wanas 415 register type, WLED cache round-trip fix, frontend long-press and
LogViewer fixes, and the Debian 13 boot/login performance work.

---

## v1.5.1 (2026-08-01)

### 🐛 Bug Fixes

- **Fix HA MQTT discovery for event entities**: Home Assistant rejected MQTT discovery messages for `event` entities because `device_class: None` was sent in the payload. HA requires either a valid `EventDeviceClass` value or the field to be omitted entirely. Fixed by filtering out `None` values from discovery message kwargs.

---

## v1.5.0 (2026-07-31)

### 🎯 Highlights

- **WebUI performance overhaul** — startup from ~5 API requests down to 1, eliminated page reloads
- **Teach Mode** — batch input→output linking with area filters and diagnostics
- **Binding Matrix** — visual grid of all input-output bindings
- **Quick Action Sheet** — fast input→output linking from bottom sheet
- **Security hardening** — path traversal protection, CORS, auth improvements
- **40+ dev releases** tested in the field
- **Board v1.0 readiness** — software support for the upcoming hardware revision

### ✨ New Features

- Teach Mode — batch input→output linking with visual entity picker, area filters, test button
- Binding Matrix — visual grid of all bindings, click-to-edit, inline dialog, drag-to-scroll
- Quick Action Sheet — bottom-sheet for fast input→output linking with remote outputs/covers
- WebUI Performance — single `GET /api/init`, config cache with prefetch, deferred SW registration
- WLED remote output support — effects, palettes, segments from device cache
- Remote binary sensor in action conditions
- Kernel-only 1-Wire operation, bus scan API, DS2482 1-Wire Expanders section
- MQTT Reference dialog, QDW90A pressure sensor, SearchableEntityPicker
- NumericInput component, serial number override, OLED dynamic selects
- Node-RED backup with SHA256 checksums, Log Viewer grouping, fast config reload
- Overlay mismatch detection, Restart Application button
- Board v1.0 support: DS2484, INA226, active-LOW MCP23017, unified OLED power screen

### 🔒 Security

- Stage 1 hardening — path traversal, CORS, auth, security headers
- Defense-in-depth against sed injection, rate limiting sudo attempts

### 🐛 Bug Fixes

- Fix WebSocket race condition, irrigation interlock, Modbus text sensor crash
- Fix WLED DNS, venetian tilt restore, GPIO readback, config reload crash
- Fix Dallas family prefix, update progress in HA, migration skipping
- Various i18n fixes

### 📦 Dependencies

- aiohttp 3.14.1, hypercorn 0.18.0, psutil 7.2.2

---

## v1.5.0dev40 (2026-07-30)

### 🐛 Bug Fixes

- **Dallas sensor initialization with family prefix** — Fixed `W1ThermSensor` initialization passing the full address (e.g. `28-0b24402d6f2c`) as `sensor_id`, when the library expects only the serial number without family prefix (`0b24402d6f2c`). This caused "Could not find sensor" errors on ds2482-based boards. Now correctly splits address into family code + serial and passes explicit `sensor_type`.

---

## v1.5.0dev39 (2026-07-30)

### ✨ New Features

- **MCP23017 runtime inverted detection in WebUI** — Added `/api/mcp/status` endpoint returning auto-detected inverted state for each MCP23017 expander. The MCP23017 form now fetches runtime status and displays:
  - **⚡ Active-LOW badge** in the card header when driver detected inverted relay board
  - **Auto-detection alert** below the toggle when config doesn't have explicit `inverted` but driver detected it at runtime, with suggestion to persist in config
- **MCP23017 `address` property** — Added public `address` property to MCP23017 driver for API access.

### 🐛 Bug Fixes

- **Cross-type I2C address conflict detection** — Board sensors form now detects address conflicts across all sensor types (INA219, INA226, LM75, MCP9808), not just within the same type.
- **Migration v5 legacy detection** — `_has_legacy_fields()` now detects `ina219` in `oled.screens` as a legacy field.
- **OledForm fallback default** — Fixed hardcoded `ina219` fallback to `ina`.
- **BoardSensorsForm `any` types** — Replaced all `any` with proper interfaces.

### ♻️ Refactoring

- **OledForm CSS class ordering** — Reordered Tailwind CSS classes for consistency.

---

## v1.5.0dev38 (2026-07-30)

### 🐛 Bug Fixes

- **Cross-type I2C address conflict detection** — Board sensors form now detects address conflicts across all sensor types (INA219, INA226, LM75, MCP9808), not just within the same type. Previously, INA219@0x40 and INA226@0x40 wouldn't show a conflict. Address labels now show which sensor type occupies the address.
- **Migration v5 legacy detection** — `_has_legacy_fields()` now detects `ina219` in `oled.screens` as a legacy field, ensuring migration v5 runs even on configs with no other deprecated fields.
- **OledForm fallback default** — Fixed hardcoded `ina219` fallback in OledForm to use `ina` (matching the schema default).
- **BoardSensorsForm `any` types** — Replaced all `any` types with proper interfaces (`BoardSensorType`, `InaSensorEntry`, `BoardSensorData`) per project typing rules.

---

## v1.5.0dev36 (2026-07-30)

### ✨ New Features

- **Unified OLED Power Screen (`ina`) & INA226 support** — Consolidated OLED power screen identifier from `ina219` to generic `ina` so it dynamically displays whichever power monitor chip (INA219 or INA226) is present on the board.
- **Config Migration v5** — Automatically migrates `ina219` to `ina` in `oled.screens` configuration on startup.
- **WebUI INA226 board sensor support** — Added INA226 power monitor option to board sensors form and table in the WebUI.
- **Factory Reset Hardware v1.0 Adjustment** — Updated factory reset logic to automatically configure `ina226` for hardware version 1.0 boards.

---

## v1.5.0dev35 (2026-07-30)

### ✨ New Features

- **MCP23017 inverted (active-LOW) relay board support** — Full driver-level support for new v1.0 relay boards with active-LOW control logic. The MCP23017 driver now handles inverted pin mapping (logical HIGH → physical LOW), cold-start safety (OLAT=0xFF before IODIR=0x00), auto-detection via GPIO pull-up state, and state persistence via StateManager.
- **WebUI inverted toggle** — Per-MCP toggle in the MCP23017 configuration form to enable/disable inverted logic. Added EN/PL translations.
- **Flasher relay board detection** — The eMMC flasher now auto-detects active-LOW relay boards during system installation and pre-seeds `boneiostate.json` with inversion flags, preventing relay clicks on first boot.

### 🐛 Bug Fixes

- **Missing inverted config in 3 board files** — Added `inverted: true` to `output_cover.yaml`, `output_cover_mix.yaml`, and `output_48_4.yaml` (v1.0 boards). Previously only `output_32_10.yaml` and `output_24_16.yaml` were updated.
- **Dead state keys in flasher** — Removed `mcp_35_inverted` / `mcp_36_inverted` keys that didn't match driver's `mcp_0x{addr}_inverted` format. Added `mcp_0x25_inverted` for 48x4 boards with 3 MCPs.
- **config.schema.json not regenerated** — The main composite JSON schema was missing the `inverted` field. Regenerated via schema converter.
- **Typing violation** — Replaced `Any` with `StateManager | None` in MCP23017 driver (project rule: never use `any`).

---

## v1.5.0dev19 (2026-07-21)

### 🐛 Bug Fixes

- **Update progress not sent to HA** — `perform_update()` used blocking `subprocess.run()` for pip install, which froze the asyncio event loop for 30-120 seconds. MQTT progress messages (`in_progress`, `update_percentage`) were queued but never flushed. Replaced all 3 subprocess calls with `asyncio.create_subprocess_exec()` and added `asyncio.sleep(0.1)` after each progress report to ensure MQTT messages are sent in real-time. HA now shows a live progress bar during firmware updates.

---

## v1.5.0dev18 (2026-07-21)

### ✨ New Features

- **Help dialog** — Help page is now rendered as a dialog (bottom sheet on mobile, modal on desktop) instead of a separate route. Trigger added to both desktop and mobile navigation menus.
- **boneIO Dashboard link** — Added link to the boneIO Dashboard Home Assistant add-on in help section with translations (PL/EN).
- **Dialog maxWidthClass prop** — `DialogContent` now accepts a `maxWidthClass` prop to override the default desktop max-width without CSS specificity issues.

### ♻️ Refactoring

- **FormInputToggle card variant** — Extended `FormInputToggle` with a `card` variant (title + description in a rounded card). Replaced duplicated toggle markup in `TeachMode` with the reusable component.
- **TemplateTable strict typing** — Removed `any` usage, enforced `TemplateConfigItem` interface. Fixed badge truncation with `whitespace-nowrap`.

---

## v1.5.0dev13 (2026-07-18)

### 🐛 Bug Fixes

- **Config save timeout on large WLED configs** — Users with 7+ WLED devices experienced Axios 5s timeout when saving config. The 219 effects + 72 palettes per device created ~64KB of YAML data. Root causes:
  - **`run_in_executor`** — `update_config_section()` (synchronous YAML I/O) now runs in a thread pool instead of blocking the async event loop.
  - **Frontend timeout** — Config save timeout increased from 5s to 15s for large payloads.

### ♻️ Refactoring

- **WLED effects/palettes → JSON cache** — WLED effects, palettes, and segments (device firmware metadata) are now stored in `.wled_cache.json` instead of `config.yaml`. This reduces config size by 99% (64KB → 833 bytes) and eliminates YAML serialization bottleneck on ARM.
  - **Config migration v4** — Existing configs are automatically migrated: effects/palettes/segments are extracted to `.wled_cache.json` and stripped from YAML.
  - **Auto-populate** — Cache is automatically populated from WLED `/json` API on device connect.
  - **New API** — `GET /api/remote-devices/{id}/wled_info` and `GET /api/remote-devices/wled_info` serve cached metadata to frontend.
  - **Defense in depth** — `update_config_section()` strips WLED metadata from `remote_devices` before saving, even if frontend sends it back.
  - **Not in backup** — Cache auto-regenerates from WLED API, not included in config backups.
  - **Schema updated** — `effects`, `palettes`, `segments` removed from `remote_devices.yaml` schema.

---

## v1.5.0dev12 (2026-07-18)

### 🐛 Bug Fixes

- **WLED `.local` DNS resolution** — Force `ThreadedResolver` (system NSS/Avahi) instead of aiohttp's default `AsyncResolver` (c-ares) which cannot resolve mDNS `.local` hostnames. This caused `Name or service not known` errors even though `ping` worked fine from the same host.
- **WLED blocking all inputs** — WLED HTTP requests (with up to 10s DNS timeout) were blocking the EventBus worker, freezing ALL input events until the request completed. Now uses fire-and-forget pattern (`asyncio.create_task`) so WLED failures don't affect other inputs.
- **WLED timeout reduced** — HTTP timeout reduced from 10s to 3s total / 2s connect for faster failure detection.
- **Gate cover opening on restart** — Binary sensor `initial_send` events were routed through EventBus to gate covers, causing HA automations to trigger on every restart. Gate covers now read sensor state silently via `sync_initial_state()` during startup instead of relying on EventBus events. `publish_only` events are blocked from template routing.

---

## v1.5.0dev9 (2026-07-17)

Major UI overhaul for mobile, new configuration tools (Teach Mode, Binding Matrix, Quick Actions), serial number override for RMA exchanges, and significant performance improvements.

### ✨ New Features

- **Quick Action Sheet (Phase 2)** — Long-press any input to open a bottom sheet for one-tap output toggling. Supports remote outputs and covers. On mobile, dialogs render as native bottom sheets with swipe-to-dismiss.
- **Teach Mode (Phase 3)** — Batch input→output linking tool with area filters, auto-ignore for sensors, manual ignore picker, category tabs, bindings viewer, and a Test (Play) button. Responsive: modal on desktop, full-screen on mobile.
- **Binding Matrix** — New settings section showing all input→output bindings in a grid. Clickable cells open inline edit dialogs, drag-to-scroll on large matrices, pencil icon for editing, and full i18n support.
- **Serial Number Override (Backup/Restore)** — When restoring a backup from a different controller, the system detects serial mismatches and offers to adopt the old controller's identity. Preserves MQTT topics, HA entity IDs, and dashboard mappings across RMA exchanges. Manual override with real-time regex validation in boneIO settings.
- **OLED Extra Sensors Auto-Detection** — Extra screen sensors form now fetches available modbus coordinators and dallas sensors from `/api/sensors/screen_available` and presents dynamic select dropdowns instead of error-prone text inputs.
- **Optimized Startup (`/api/init`)** — Unified endpoint bundles version, serial, auth, PWA, and cloud data into a single HTTP request, eliminating 5 duplicate requests on page load.
- **Reusable Entity Components** — `EntityCard`, `EntityGrid`, `SearchableMultiEntityPicker`, `SettingsToggleGroup`, and `BottomPeekBar` components consolidate card styles, hover actions, and responsive layouts across all views.
- **NumericInput Component** — All `type="number"` inputs migrated to a dedicated component with select-all-on-focus for better mobile UX.

### ⚡ Performance

- **Fast Config Reload** — Skip Cerberus schema validation during reload, reducing config reload time from ~20s to ~1s.

### 🐛 Bug Fixes

- **WebSocket Race Condition** — Resolved race condition causing empty views on initial page load.
- **Quick Action Lookup** — Case-insensitive name matching and `boneio_input` parameter support when registering inputs.
- **HA Discovery Re-send** — Include `device_class` when re-sending discovery messages during reload.
- **Binding Matrix** — Fixed duplicate React keys, text selection interference, and drag-to-scroll only activating when mouse is held.

### ♻️ Improvements

- **Mobile UI Overhaul** — Dialogs and select menus render as bottom sheets on mobile with slide animations. Adjusted container padding, button/input sizing for touch.
- **Removed `serial_no` alias** — Deprecated `serial_no` property removed from `ConfigHelper`; all code uses `serial_number`.
- **Navigation label** — Serial override label changed from `(override: X)` to `(as: X)`.
- **Modbus Device Defaults** — Default update interval for `boneio-edge-temp` sensors set to 30s.

---

## v1.5.0dev8 (2026-07-17)

Consolidation of startup API requests, UI styling upgrades, reusable layout components, and configuration search improvements.

### ✨ New Features

- **Optimized Startup (/api/init)** — Added a unified `/api/init` endpoint and React `AppInitContext` to bundle startup data (version, serial number, authentication status, PWA config, and cloud registration info) into a single HTTP request, eliminating 5 duplicate requests on page load.
- **Reusable Entity Components** — Introduced `EntityCard` and `EntityGrid` components to consolidate and standardize card styles, hover actions, locking/interlocks, and responsive layouts across `InputsView`, `OutputsView`, and `ModbusView`. Removed the deprecated and duplicate `OutputItem` component.
- **Reusable Settings Widgets** — Added `SearchableMultiEntityPicker` (for multi-selection area dialogs), `SettingsToggleGroup` (for HA/iOS-style grouped toggle settings), and `BottomPeekBar` (reusable mobile bottom sheet component with swipe-to-expand gesture).

### 🐛 Bug Fixes

- **Quick Action Lookup** — Supported case-insensitive name comparisons and matching against the `boneio_input` parameter when registering or identifying inputs for quick actions.

### ♻️ Improvements

- **Mobile View & Transitions** — Added smooth slide animations for mobile dialog overlays and select menus via BaseUI attributes, adjusted container padding, and improved mobile button/input styling.
- **Modbus Device Defaults** — Updated default update interval for `boneio-edge-temp` sensors to 30s.

---

## v1.5.0dev5 (2026-06-25)

Critical crash loop fix — application restarted indefinitely (restart counter 87+) on devices with Modbus text sensors (e.g., EHT Topventil Plus).

### 🐛 Bug Fixes

- **ModbusDerivedTextSensor crash loop** — `discovery_message` was decorated with `@property` instead of being a regular method. `BaseEntity.send_ha_discovery()` calls `self.discovery_message()` with parentheses — the property returned a `dict`, then `dict()` raised `TypeError: 'dict' object is not callable`. This crashed the Modbus coordinator task inside `asyncio.gather(FIRST_COMPLETED)`, causing immediate application shutdown and infinite restart loop. Removed the `@property` decorator to make it a regular method, consistent with all other entity classes.
- **Python 3.13 executor shutdown RuntimeError** — `StateManager.save_state()` was scheduled via `call_later(1, ...)` timer handles that survive `_cancel_all_tasks()` during shutdown. When the timer fired after `shutdown_default_executor()`, `run_in_executor(None, ...)` raised `RuntimeError: Executor shutdown has been called` (new check in Python 3.13). Added `_shutting_down` flag, `try/except RuntimeError` fallback to synchronous write, and new `cancel_pending_and_save()` method for explicit cleanup.
- **Output relay executor guard** — `BasicOutput.async_turn_on()` and `async_turn_off()` now catch `RuntimeError` from executor shutdown and fall back to synchronous `turn_on()`/`turn_off()` during application exit.

### ♻️ Improvements

- **Graceful shutdown ordering** — `runner.py` cleanup now calls `state_manager.cancel_pending_and_save()` before `event_bus.stop()` to prevent new state saves from being scheduled during shutdown.
- **Modbus wizard dialog scrollable** — `AddModbusDeviceWizard` dialog is now scrollable (`max-h-[85vh] overflow-y-auto`) with tighter padding for better UX on smaller screens.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.5.0dev4...v1.5.0dev5

---

## v1.5.0dev3 (2026-06-17)

Critical irrigation schedule fix — schedule tasks were permanently killed after the first cycle completed.

### 🐛 Bug Fixes

- **Irrigation schedule dies after first cycle** — `shutdown()` called `stop_schedules()` which cancelled the `asyncio.Task` running `_run_schedule_loop()`. When a scheduled cycle completed normally (`_advance_to_next_zone` → `shutdown`), the schedule task was killed permanently — the next day's schedule would never fire, with zero log output. Split into `shutdown()` (stops active cycle only, safe to call from schedule tasks) and `full_stop()` (stops cycle + cancels schedule tasks, used by IrrigationManager for teardown/reload).
- **Cover state not retained on MQTT broker restart** — `send_state()` in `BaseCover` published state and position without `retain=True`. After an MQTT broker restart, HA would show covers as "unavailable" until the next state change. Added `retain=True` to both state and position MQTT publishes.

### ✨ Improvements

- **Resend all entity states on MQTT reconnect** — New `_resend_all_states()` method in Manager publishes current state of all outputs and covers after MQTT reconnect, ensuring HA always has correct state after a broker restart.

### 🧪 Tests

- 4 new regression tests in `TestScheduleSurvival` — verify `shutdown()` preserves schedule tasks, `full_stop()` cancels them, cycle completion preserves schedule, and `start_full_cycle()` while running preserves schedule.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.5.0dev2...v1.5.0dev3

---

## v1.5.0dev2 (2026-06-13)

Critical irrigation fix — schedule tasks were never started after v1.5.0dev1.

### 🐛 Bug Fixes

- **Irrigation schedules not starting** — Commit `c8a0841` ("fix irrigation scheduler") split `IrrigationManager.start()` into `start()` (with schedule tasks) and `reconnect()` (without schedule tasks) to prevent resetting timers on MQTT reconnect. However, `reconnect_callback()` — the only entry point for both first connection and reconnections — was changed to call `reconnect()` instead of `start()`. This meant `start_schedules()` was **never called**, silently disabling all irrigation schedules. Fixed by detecting first connection (no running schedule tasks) in `reconnect()` and starting schedules automatically.
- **PWA build failure** — Monaco editor TS worker grew to 6.9 MB after dependency updates, exceeding the 5 MB workbox precache limit. Excluded worker chunks from precache (they're loaded on-demand) and added runtime `CacheFirst` strategy for workers instead.

### 📦 Other Changes

- **Frontend dependency updates** — Bumped React 19.2.7, Vite 8.0.16, Tailwind 4.3.0, DaisyUI 5.5.23, ESLint 10.x, and other dependencies.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.5.0dev1...v1.5.0dev2

---

## v1.5.0dev1 (2026-06-08)

HA Dashboard export wizard, LoxUDP improvements, disk sensor discovery, WLED remote outputs, and various fixes.

### ✨ New Features

- **HA Dashboard Export Wizard** — New multi-step wizard in the Tools tab for generating Home Assistant Lovelace dashboard YAML sections. Supports outputs (lights, switches, valves), covers, output groups, irrigation, alarm panels, gate covers, and Modbus devices. Per-entity selection with localStorage persistence, per-area YAML copy buttons, and entity count statistics per area.
- **WLED Remote Output support** — Added support for WLED devices as remote outputs with brightness control.
- **All disk sensors** — Disk sensor discovery now finds all mounted partitions, not just the root filesystem.
- **OLED FIFO permissions migration** — New migration `v1_5_0_fix_oled_fifo_permissions` ensures correct permissions on OLED message FIFO.

### 🐛 Bug Fixes

- **Irrigation scheduler** — Fixed scheduler timing issues causing missed or delayed zone activations.
- **LoxUDP protocol** — Improved reliability of Lox UDP communication with better keepalive handling, reconnection logic, and binary value encoding.
- **Docker ghost dirs in boneio-migrate** — `install_file` now tolerates Docker overlay filesystem ghost directories during migration.
- **HA entity slugify** — `_ha_slugify()` now collapses multiple consecutive underscores into a single one, matching Home Assistant behavior for entities with stripped non-ASCII characters.

### ♻️ Refactoring

- **TemplateManager property rename** — Renamed sub-manager accessors from `alarms`/`gates`/`thermostats` to `alarm_manager`/`gate_manager`/`thermostat_manager` to clarify they return manager objects, not entity lists.
- **Dashboard card builders** — Extended `dashboard_cards.py` with generators for alarm, gate, cover, and Modbus tile cards.
- **LogViewer improvements** — Enhanced log viewer UI with better filtering and display.
- **Output table HA entity preview** — Output table now shows HA entity ID preview for each output.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.4dev1...v1.5.0dev1

---

## v1.4.3 (2026-06-04)

Migration helper fixes and OLED shutdown UX improvements.

### 🐛 Bug Fixes

- **boneio-migrate helper** — `systemctl reload/restart` actions now tolerate inactive services instead of failing the entire migration. Fixes image build failures when mosquitto was stopped during `setup_boneio.sh`.

### ✨ New Features

- **OLED late-shutdown service** — New `boneio-oled-shutdown.service` displays "System stopped. Safe to unplug." on the OLED **after** the network is down during shutdown.
- **Restart-aware ExecStopPost** — `boneio.service` only shows "Shutting down..." during actual system shutdown, not during `systemctl restart boneio`.

### 📦 Migration: v1.4.3

- Installs `boneio-oled-shutdown.service` (late-phase shutdown OLED message)
- Updates `boneio.service` with shutdown-aware `ExecStopPost`

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.2...v1.4.3

---

## v1.4.2 (2026-06-03)

Hotfix — TimePeriod object handling in input forms.

### 🐛 Bug Fixes

- **EventForm crash** — `parseMs()` called `.match()` on TimePeriod objects (`{milliseconds: 220}`) instead of strings, causing `Uncaught TypeError: val.match is not a function`. Replaced with the existing `convertTimeperiodToMilliseconds()` utility.
- **BinarySensorForm wrong bounce_time** — `typeof data.bounce_time === 'number'` always returned `false` for TimePeriod objects, displaying default `120ms` instead of the configured value. Fixed using `convertTimeperiodToMilliseconds()`.

### 🛡️ Improvements

- **Pre-commit hook** — Added `tsc --noEmit` TypeScript type-check before vitest to catch build-breaking issues (unused variables, type errors) before commit.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.1...v1.4.2

---

## v1.4.1 (2026-06-03)

Hotfix release with SSL certificate renewal and Modbus chart improvements.

### 🐛 Bug Fixes

- **SSL certificate renewal** — `_cert_needs_refresh()` was checking file modification time (`st_mtime`) instead of the actual X.509 expiry date. If the cert file was touched by backup/copy/rsync, `mtime` would reset and the certificate would never be renewed even after expiry. Now parses the real `Not After` date using `openssl x509` and refreshes when the cert expires within 14 days.
- **Modbus sparkline charts for energy meters** — `shouldRenderHistory()` only whitelisted temperature/humidity sensors (by name pattern or unit `%`, `°C`, `rh%`). Energy meters with units like `W`, `kWh`, `V`, `A`, `Hz`, `VA`, `var` were excluded. Changed to show charts for all numeric read-only sensors that have a unit of measurement.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0...v1.4.1

---

## v1.4.0 (2026-06-03)

Major release — remote device support, irrigation overhaul, AI-assisted configuration, system monitoring, and dozens of bug fixes.

---

### 🔌 Remote Devices

- **Remote Outputs (`remote_outputs`)** — register switches and lights from remote ESPHome/MQTT devices as first-class outputs with ON/OFF/TOGGLE, area assignment, and interlock groups.
- **Brightness control** — remote ESPHome lights get a real-time brightness slider with smooth animations and debounced API calls.
- **Remote Binary Sensors** — subscribe to binary sensors on ESPHome devices for use as action triggers.
- **WLED brightness support** — WLED devices support brightness via the remote device API.
- **Remote cover tilt** — tilt actions for venetian blinds on remote boneIO devices.

---

### 🌿 Irrigation

- **Multi-zone irrigation controller** — schedules, per-zone intervals (`run_every_n`), water source management, master valve/pump support, and a full dashboard UI with real-time zone countdown.
- **Sequential water source activation** — water sources with multiple outputs activate in order with configurable delays (`output_start_delay`, `output_stop_delay`). Deactivation in reverse order.
- **Interlock-aware activation** — if an output is blocked by an interlock during water source activation, already-activated outputs are rolled back and a fault notification is sent.
- **Zone enabled toggle** — each zone can be individually enabled/disabled. Reflected in HA dashboard.
- **Zone `run_every_n` skip counter** — zones with `run_every_n > 1` correctly track their skip counters across multi-cycle runs. `next_run_iso`, `next_run_pretty`, `skip_count` published as valve entity attributes in HA.
- **Next Run Time sensor** — `device_class=timestamp` sensor showing when the next scheduled run will occur (e.g. "in 19 hours").
- **HA Dashboard YAML generator** — one-click export of a complete Lovelace dashboard per controller, with zones, durations, schedules, and controls.
- **Irrigation AI assistant** — AI-powered configuration wizard for creating irrigation setups from natural language descriptions.
- **Schedule timezone fix** — schedule times are now treated as local time instead of UTC.
- **Dynamic duration max** — zone duration max is based on configured duration + 20 min (clamped to [30, 120]) instead of hardcoded 1440 min.
- **Single-zone optimization** — controllers with 1 zone skip unnecessary `auto_advance`, `reverse`, and `next_valve` entities.
- **Manual start responsiveness** — clicking "Start" responds instantly; pump/valve delays no longer block the UI.

---

### 📊 System Monitoring

- **System sensors (CPU, Disk, Memory)** — percentage-based sensors with rich attributes:
  - Disk: `disk_total_gib`, `disk_used_gib`, `disk_free_gib`
  - Memory: `memory_total_gib`, `memory_used_gib`, `memory_available_gib`
- **Instant sensor values on UI load** — system sensors are included in WebSocket initial states, eliminating the 10-60s blank period after opening the UI.
- **Sensor attributes in UI** — GraphCard displays compact attribute chips (e.g. `Total: 28.65 GiB | Used: 2.28 GiB | Free: 25.19 GiB`) with dynamic unit extraction.
- **HA `json_attributes_topic`** — system sensors publish attributes as JSON, visible in HA's "More Info" dialog without extra entities.

---

### 🏠 Home Assistant Integration

- **`suggested_area` in HA discovery** — irrigation and other entities auto-assign to the correct area.
- **`json_attributes_topic`** — system sensors expose detailed metrics as HA entity attributes.
- **Entity category reorganization** — entities placed in proper HA categories (diagnostic, config).
- **Republish states on MQTT reconnect** — ensures HA always has the latest state.
- **Output groups in HA** — groups exposed with member outputs visible.
- **Remote output interlock** — interlock checks enforced for remote outputs and dimmer brightness.

---

### 🖥️ OLED Display

- **Screensaver timer reset** — screensaver countdown now resets from the last button press instead of the first.
- **Sleep behavior fix** — fixed single-click sleep toggle.

---

### 🎛️ Covers

- **Venetian tilt restore** — new `tilt_restore_after_close` option automatically restores the previous tilt angle after moving to an intermediate position. Skipped at extremes (0% / 100%).
- **Cover relay dropdown fix** — filter now accepts outputs with `output_type` of `cover`, `none`, or missing.
- **Cover position precision** — fixed float/int rounding drift during movement.

---

### 🤖 AI Configuration Assistant

- **Output type awareness** — AI correctly distinguishes between lights (brightness actions) and switches (toggle/on/off).
- **Remote device guidance** — AI knows about remote outputs, covers, and binary sensors.
- **Irrigation valve type filter** — AI explicitly avoids "light" type outputs for irrigation.

---

### 🧩 UI / UX Improvements

- **Input type change without restart** — switching between "Event Entity" and "Binary Sensor" takes effect immediately.
- **InputsView navigation fix** — long press on an input correctly navigates to its settings (not areas).
- **Clipboard in HA addon iframe** — fixed `navigator.clipboard.writeText()` in HA ingress iframe with `document.execCommand('copy')` fallback.
- **Sidebar section grouping** — remote and restart-required sections visually grouped.
- **Template duplication** — deep-clone templates with adjusted IDs.
- **Irrigation zones — collapsible accordion** with reorder buttons and add-at-bottom.
- **Live graphs** — sparkline charts in sensor/modbus views.
- **Modbus device temporary disable** — turn off a single Modbus device without removing config.

---

### 🐛 Bug Fixes

- **Irrigation `run_every_n` skip counter desync** — `_eligible_zones()` side effects caused counters to diverge. Split into pure filter + single-call counter update.
- **Config cache staleness** — `invalidate_config_cache()` now clears `ConfigHelper._config_cache`.
- **TimePeriod empty string crash** — frontend-sent `""` for optional TimePeriod fields no longer crashes Cerberus.
- **Remote output MQTT state** — remote outputs now publish state to MQTT (previously HA showed "unavailable").
- **Interlock bypass on dimmer brightness** — brightness changes now check interlock before allowing > 0.
- **ESPHome entity type routing** — `control_output()` auto-detects entity type instead of always delegating to `control_switch()`.
- **ESPHome connect-before-lookup** — entity commands no longer silently fail when entities haven't been populated.
- **Output group form ID** — form now uses correct `boneio_output` reference.
- **Interlock Groups API** — fixed always-returning-empty due to wrong attribute reference; added config-based fallback.
- **Frontend brightness deduplication** — WebSocket now considers `brightness` field in deduplication.
- **Frontend slider jump-back** — eliminated stale ESPHome callback processing.

---

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.3.1...v1.4.0

---

## v1.4.0dev14 (2026-06-02)

### 🐛 Bug Fixes

- **Clipboard not working in HA addon iframe** — `navigator.clipboard.writeText()` silently failed inside HA ingress iframe due to missing `allow="clipboard-write"` Permissions Policy. Added `iframe.allow = 'clipboard-read; clipboard-write'` to the addon dashboard iframe and created a reusable `copyToClipboard()` utility with `document.execCommand('copy')` fallback for HTTP contexts. Replaced all 10 occurrences across the frontend.
- **Irrigation manual start delay** — Clicking "Start" on a zone took 2-4 seconds to respond in the UI due to `valve_open_delay` and pump delays blocking the MQTT state publish. Added early `publish_all_states()` immediately after setting `RUNNING` state, before any hardware sleep delays.
- **Irrigation API response delay** — HTTP API endpoints for start/resume/next_valve blocked until all pump/valve delays completed. Changed to `asyncio.create_task()` fire-and-forget dispatch so the UI receives an instant response.
- **InputsView long press navigation** — Long press on an input item navigated to the wrong settings section (e.g. `/settings/event` instead of `/settings/local_inputs`).
- **Output group form ID** — Output group form used effective ID instead of `boneio_output`, causing mismatched entity references.

### ♻️ Refactoring

- **OLED screensaver timer** — Screensaver countdown now resets from the last button press instead of the first, improving UX.
- **Input type change** — Changing input type between "Event Entity" and "Binary Sensor" now takes effect immediately without requiring app restart.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev13...v1.4.0dev14

---

## v1.4.0dev13 (2026-05-28)

### 🐛 Bug Fixes

- **Critical: run_every_n skip counter desynchronization** — `_eligible_zones()` had side effects (incrementing skip counters) and was called multiple times per cycle (once at start + once per zone advance + once per repeat). This caused skip_count values to diverge across zones even when all had the same `run_every_n`. Fixed by splitting into pure `_eligible_zones()` (no side effects) and `_apply_skip_counters()` (called exactly once per scheduled cycle).

### ✨ New Features

- **Zone next_run as valve attributes** — Zones with `run_every_n > 1` now publish `next_run_iso`, `next_run_pretty`, `skip_count`, and `run_every_n` as JSON attributes on the valve entity. Visible in HA's "more info" dialog without extra sensor entities.
- **Zone enabled toggle in HA dashboard export** — Each zone valve tile now includes an inline "Enabled" switch in the exported HA dashboard YAML.
- **EHT Top Ventil config fix** — Modbus input configuration fix for EHT Top Ventil Plus (community contribution).

### 🧪 Tests

- 4 new regression tests for multi-cycle skip counter synchronization (9 zones × 8 cycles, mixed `run_every_n`, purity check).

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev12...v1.4.0dev13

---

## v1.4.0dev12 (2026-05-24)

### 🐛 Bug Fixes

- **Irrigation schedule timezone** — `_next_fire_time()` was treating user-configured schedule times (e.g. "18:00") as UTC instead of local time, causing schedules to fire 2h late in CEST and HA sensor to show wrong time. Now builds candidate in system local timezone and converts to UTC.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev11...v1.4.0dev12

---

## v1.4.0dev11 (2026-05-24)

### 🐛 Bug Fixes

- **Remote output MQTT state** — Remote outputs now publish their state to MQTT (`boneio/{serial}/output/{id}`). Previously HA showed them as "unavailable" because `_emit_state_event()` only emitted EventBus events for WebSocket, never MQTT.
- **Interlock bypass on dimmer brightness** — `async_set_brightness()` (remote) and `SET_BRIGHTNESS` MQTT handler (local) now check interlock before allowing brightness > 0. A dimmer slider could previously bypass an active interlock group.
- **TimePeriod empty string crash** — `strip_default_values()` / `clean_dict()` now skips empty strings and `None` values. Frontend could send `""` for optional TimePeriod fields (e.g. `output_start_delay`), causing Cerberus coercion error: `Unknown value ''`.
- **Config cache staleness** — `invalidate_config_cache()` now also clears `ConfigHelper._config_cache`, fixing stale schedule data after save.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev10...v1.4.0dev11

---

## v1.4.0dev10 (2026-05-24)

### ✨ New Features

- **Single-zone controller optimization** — Controllers with only 1 zone no longer create `auto_advance`, `reverse`, and `next_valve` entities (HA discovery, MQTT subscriptions, dashboard YAML). These are only meaningful for multi-zone controllers.

### 🐛 Bug Fixes

- **slider_tile inline layout** — Zone duration tiles now use `vertical: false`, `features_position: inline`, `style: slider` instead of `buttons`.
- **Valve tiles without horizontal-stack** — Each valve tile is a separate card (easier to edit manually in HA YAML editor).

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev9...v1.4.0dev10

---

## v1.4.0dev9 (2026-05-24)

### ✨ New Features

- **HA Dashboard — inline tile cards** — All settings, schedule skips, and controls now use compact `inline_tile` cards with `features_position: inline` and entity's HA friendly name (`name: {type: entity}`).
- **New reusable `inline_tile()`** — Generic dashboard card builder for compact inline tiles. Reusable for future dashboards (covers, gates, etc.).
- **Water source — tile card with select-options** — Water source select uses tile card with `features: [select-options]` and `features_position: inline`.
- **Sterowanie — horizontal tile cards** — Pause/Resume/Next valve rendered as tile cards in horizontal-stack instead of entities card.
- **Czasy podlewania — slider tile cards** — Zone duration tiles with `numeric-input` buttons, stacked vertically under a heading.
- **Podlewanie ręczne — valve tiles** — Zone valve tiles in rows of 2 for manual control.
- **Schedule skips folded into Ustawienia** — No separate "Harmonogramy" section; schedule skip switches appear as inline tiles in Ustawienia.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev8...v1.4.0dev9

---

## v1.4.0dev8 (2026-05-24)

### ✨ New Features

- **HA Dashboard — reorganized layout** — Dashboard is now organized into clear sections: "Podlewanie ręczne" (valve tiles in rows of 2), "Czasy podlewania" (zone durations as compact inline entities card), "Ustawienia", "Sterowanie", "Harmonogramy", "Sensory", "Zdarzenia".
- **Dynamic duration max** — Zone duration number entity max is now based on configured duration + 20 min (clamped to [30, 120]) instead of hardcoded 1440 min. Prevents accidental 24-hour irrigation.
- **Modbus device: EHT-TOPVENTIL-PLUS** — Added `eht-topventil-plus` to the allowed modbus devices list in schema.

### 🐛 Bug Fixes

- **Compact action buttons** — Replaced bulky `button` cards (Pause/Resume/Next) with compact `entities` card rendering them as single-line rows.
- **Duration input style** — Changed numeric-input from full-width `slider` to compact `+/-` `buttons` mode.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev7...v1.4.0dev8

---

## v1.4.0dev7 (2026-05-24)

### ✨ New Features

- **Next Run Time sensor** — New `device_class=timestamp` sensor for irrigation controllers that shows when the next scheduled run will occur (e.g. "in 19 hours"). Uses `mdi:calendar-clock` icon. Updates on schedule/skip/standby changes.
- **HA Dashboard YAML generator** — New `/api/irrigation/dashboard?ctrl_id=` endpoint generates complete HA Lovelace dashboard YAML for irrigation controllers. Includes: heading with badges, settings entities, action buttons, sensor tiles (zone end time, next run), zone tiles with duration sliders, schedule skip switches, and event entity.
- **Dashboard export button** — Per-row `FaFileExport` button in TemplateTable for irrigation items. Copies the generated HA dashboard YAML to clipboard for the specific controller.
- **Suggested area in HA discovery** — Irrigation controllers now include `suggested_area` in their HA MQTT discovery device metadata, allowing Home Assistant to auto-assign entities to the correct area.

### ♻️ Refactoring

- **Reusable dashboard card builders** — Extracted generic HA card primitives (`heading_card`, `tile_card`, `entities_card`, `button_card`, `entity_badge`, `horizontal_stack`, `sensor_tile`, `slider_tile`, `cards_to_yaml`) into `boneio/webui/dashboard_cards.py`. Reusable for future cover/light/alarm dashboard generators.
- **`build_entity_id` with configurable prefix** — Entity ID builder now accepts a domain prefix parameter (`irrigation`, `cover`, etc.) instead of hardcoded `irrigation`.
- **`ha_irrigation_timestamp_sensor_message` icon param** — Added optional `icon` parameter with `mdi:timer-sand` default, allowing custom icons per sensor type.
- **TableActions / MobileCard** — Extended with optional `onDashboard` callback; renders `FaFileExport` icon between Duplicate and Delete buttons.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev6...v1.4.0dev7

---

## v1.4.0dev6 (2026-05-24)

### ✨ New Features

- **Irrigation zones — collapsible accordion** — Zones are now displayed as collapsible accordions with a compact summary (name, valve, duration, frequency, enabled status). New zones auto-expand for editing; existing zones are collapsed by default for better overview.
- **Irrigation zones — reorder** — Added ▲/▼ buttons to move zones up/down in the list. Zone order determines irrigation sequence.
- **Irrigation zones — add button at bottom** — "Add zone" button is now shown both at the top and bottom of the zone list to avoid scrolling.
- **Template duplication** — New 📋 (copy) button in template table. Deep-clones the template with `_copy` suffix on IDs and `(copy)` suffix on names. Opens as a new item for editing. Irrigation zone IDs are also adjusted to avoid conflicts.
- **Platform icons** — Added dedicated emoji icons for irrigation (💧) and gate/cover (🚪) templates in the table view.

### 🐛 Bug Fixes

- **Irrigation AI prompt — light output filter** — AI prompt now explicitly forbids using "light" type outputs for irrigation valves and pumps.
- **AI context — output type awareness** — Added `output_type` ("light"/"switch") to each output in AI context. Prompt now guides AI to use appropriate action types per output type.
- **AI context — remote devices guidance** — Added instructions for `remote_output` and `remote_cover` actions with `remote_device`, `output_id`, and `cover_id` fields.
- **AI context — remote binary sensors** — Added `binary_sensors` from ESPHome devices to remote device context.
- **httpx test dependency** — Added `httpx>=0.28.0` to test dependencies (required by FastAPI's `TestClient`).

### ♻️ Refactoring

- **TableActions** — Extended with optional `onDuplicate` prop; renders copy icon between Edit and Delete.
- **MobileCard** — Added `onDuplicate` support for mobile template view.
- **TableRenderer** — Passes `onDuplicate` through to TemplateTable.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev5...v1.4.0dev6

---

## v1.4.0dev5 (2026-05-23)

### ✨ New Features

- **Reusable AI Assistant Shell** — Extracted `AiAssistantShell.tsx` component shared across all AI-assisted forms (EventForm, BinarySensorForm, RemoteInputForm, IrrigationForm). Single source of truth for the collapsible accordion UI, copy/paste buttons, paste dialog, and status alerts.
- **AI prompt — output type awareness** — The AI context now includes `output_type` ("light" or "switch") for each output. Prompts guide AI to use appropriate action types (e.g., BRIGHTNESS_UP for lights, TOGGLE/ON/OFF for switches).
- **AI prompt — remote devices guidance** — Added instructions for using `remote_output` and `remote_cover` action types with proper `remote_device`, `output_id`, and `cover_id` fields.
- **AI prompt — remote binary sensors** — Added `binary_sensors` to remote device context so AI can see available remote inputs from ESPHome devices.
- **Irrigation AI — switch-only rule** — Irrigation prompt now explicitly forbids using "light" type outputs for valves and pumps.

### 🐛 Bug Fixes

- **AI Config — missing remote inputs** — `buildAiConfigContext` now includes `binary_sensors` for each remote device (merged from `binary_sensors` + `_discovered_binary_sensors`), fixing empty remote input list in AI prompt.
- **httpx test dependency** — Added `httpx>=0.28.0` to `[tool.pdm.dev-dependencies] test` — required by FastAPI's `TestClient` which is used in `test_irrigation_ai.py`.
- **LoxUDP protocol fixes** — Fixed LoxUDP protocol communication issues.
- **Remote output interlock** — Fixed remote output interlock behavior.
- **Remote cover tilt action** — Fixed missing tilt action for remote covers.

### ♻️ Refactoring

- **AiConfigAssistant simplified** — Reduced from 239 to 146 lines by delegating UI to `AiAssistantShell`.
- **IrrigationForm AI cleanup** — Removed ~100 lines of duplicated AI UI code, replaced with `AiAssistantShell` component.
- **Nested accordion removed** — The "Szczegóły" (Details) inner accordion was removed from AI assistant since the whole block is already collapsible.
- **AI state management unified** — `IrrigationForm` now uses `aiStatus` object pattern (matching `AiConfigAssistant`) instead of separate `aiError`/`aiSuccess` states.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev4...v1.4.0dev5

---

## v1.4.0dev4 (2026-05-17)

### 🐛 Bug Fixes

- **Interlock Groups API — always returning empty** — The `/api/interlock-groups` endpoint referenced `manager._output_manager`, but the Manager class stores OutputManager as `manager.outputs`. The `hasattr()` check always failed, returning `{"groups": []}`. Fixed the attribute reference and added config-based scanning as fallback.
- **Remote Output Form — interlock groups not shown** — The frontend `ArrayTableWidget` only fetched interlock groups from the API for local outputs (`sectionType === 'output'`). Extended to also fetch for `remote_outputs`. Additionally, the widget now scans all output config data (`allOutputs` + current section items) for `interlock_group` values, merging them with the API response for resilience.

### ✨ Improvements

- **Interlock Groups API — config-based discovery** — The endpoint now also scans YAML configuration (`output` and `remote_outputs` sections) for interlock group names. This ensures groups are visible in the UI even before a config reload instantiates outputs at runtime.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev3...v1.4.0dev4

---

## v1.4.0dev3 (2026-05-17)

### ✨ New Features

- **Venetian Cover Tilt Restore** — New `tilt_restore_after_close` option automatically restores the previous tilt angle after the blinds finish moving to an intermediate position. Skipped at extremes (0% fully closed, 100% fully open). Works with both `close()` and `set_cover_position()`. Configurable via WebUI (venetian platform only).
- **Irrigation — Sequential Water Source Activation** — Water sources with multiple outputs now support configurable delay between activations (`output_start_delay_s`). Outputs activate in order and deactivate in reverse.
- **Irrigation — Interlock-Aware Activation** — If an output is blocked by an interlock during water source activation, already-activated outputs are rolled back and a fault notification is sent.

### 🐛 Bug Fixes

- **Type safety in `_execute_single_action`** — Consolidated duplicate `None` guards for entity IDs and action names into a shared validation block at the top of the method, fixing 5 Pyright `reportArgumentType` errors.
- **Import path for `BasicOutput`** — Fixed wrong import in `water_source.py` (`boneio.components.template` → `boneio.components.output.basic`).
- **`BasicOutput` type annotation** — Fixed `interlock_groups: list[str] = None` to `list[str] | None = None`.
- **Binary sensor device class** — Added `sound` to `BinarySensorDeviceClass` type.
- **Blueprint picker UX** — Made button more descriptive and added cursor-pointer hover state.
- **Mobile type switcher** — Fixed buttons overlapping hint text on small screens.

### ♻️ Refactoring

- **Delay & cancel action system** — Added comprehensive test suite for delayed/cancellable actions.
- **Remote output improvements** — Remote outputs now show proper ID and 'Remote' badge in dropdowns; included in `allOutputs` for irrigation and other forms.
- **i18n** — Translated all hardcoded strings in `OutputSelectDropdown`.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev2...v1.4.0dev3

---

## v1.4.0dev2 (2026-05-15)

### 🐛 Bug Fixes

- **Cover Relay Dropdown — "No outputs available" after saving** — Cover form filter now accepts outputs with `output_type` of `cover`, `none`, or missing (race condition during config reload could cause `output_type` to be absent, making the dropdown empty).

### ✨ Improvements

- **Sidebar section grouping** — Remote sections (Remote Devices, Remote Inputs, Remote Outputs) are now visually grouped in a blue-tinted frame labeled "External Devices". Restart-required sections are similarly grouped in a warning-tinted frame labeled "Sections requiring restart".

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.4.0dev1...v1.4.0dev2

---

## v1.4.0dev1 (2026-05-15)

### ✨ New Features

- **Remote Outputs (`remote_outputs` section)** — Register switches and lights from remote ESPHome/MQTT devices as first-class outputs in boneIO. Outputs appear in the WebUI with full ON/OFF/TOGGLE control and area assignment.
- **Brightness Control for Remote ESPHome Lights** — If an ESPHome light supports brightness, the remote output gains a brightness slider in the WebUI. Includes real-time synchronization with Home Assistant, smooth animated slider transitions (ease-out cubic, 250ms), and debounced API calls with 800ms cooldown.
- **Remote Binary Sensors (ESPHome)** — Subscribe to binary sensors on ESPHome devices and use them as triggers for boneIO actions. Only sensors with registered callbacks are logged.
- **Remote Inputs Refactor** — Unified local and remote input handling with consistent state management. Remote devices can now trigger alarm panel actions.
- **WLED Brightness Support** — Merged PR #65 — WLED devices now support brightness control via the remote device API.
- **OLED Display Improvements** — Added OLED display tests, fixed sleep behavior on single click, cover change settings via OLED display.
- **Modbus Device Temporary Disable** — Temporarily turn off a single Modbus device without removing its configuration.

### 🐛 Bug Fixes

- **Frontend — Brightness State Not Updating** — WebSocket output deduplication compared only `state` and `name`, ignoring `brightness`. Changes on a light already ON were silently discarded.
- **Frontend — MQTT Discovery Shows 0 Outputs/Covers** — Backend nests outputs/covers under `mqtt` key in `to_dict()`, but frontend read top-level fields.
- **Frontend — Slider Jump-Back on Brightness Change** — Slider briefly jumped back to the old value due to stale ESPHome callbacks being processed before the new state arrived.
- **Backend — Entity Type Routing in ESPHome** — `control_output()` always delegated to `control_switch()`, failing for light entities. Now auto-detects entity type.
- **Backend — Connect Before Entity Lookup** — `control_switch()` and `control_light()` looked up entity keys before `connect()`. If entities hadn't been populated yet, commands silently failed.
- **Backend — Remote Output Lazy Resolution** — `register_remote_outputs()` was called during `Manager.__init__()` before device connections were established, causing all remote outputs to be skipped.
- **Input Selection — Case Sensitivity** — Fixed inputs not appearing in selection dropdown when named with capital letters.
- **Help Label Display** — Fixed help label rendering issues in the Settings UI.

### ♻️ Refactoring

- Cleaned up trailing whitespace and formatting in `esphome.py` (Ruff compliance)
- Shared `RangeSlider` component for both cover position/tilt and output brightness/duration
- Improved ESPHome remote device Settings UI with entity discovery workflow
- AI wizard prompt improvements for input configuration

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.3.1...v1.4.0dev1

---

## v1.3.1 (2026-05-07)

Maintenance release focused on stability, type safety, and Home Assistant integration improvements.

### ✨ New Features

- 🔧 **Support for legacy 0.2 / 0.3 boards** — added device definitions for older boneIO Black hardware revisions
- 🏠 **HA Update entity changed to binary sensor** — firmware update entity is now a binary sensor for cleaner HA integration

### 🐛 Bug Fixes

- **Cover position precision** — fixed inconsistent float/int conversion in cover position calculations, eliminating rounding drift during movement
- **Cover timestamp tracking** — fixed incorrect timestamps in cover state updates
- **HA discovery device_class** — fixed null device_class in Home Assistant autodiscovery by storing it directly on the input object
- **HA Update entity state during firmware restart** — update entity now correctly shows 'Updating' state during firmware restart instead of going offline
- **Event form click handling** — fixed click event handling in the WebUI event configuration form

### ♻️ Refactoring

- **Unified device_class** — refactored device_class to be a single source of truth on the input object (GpioBaseClass)
- **Removed gpio_mode** — deprecated gpio_mode setting, now handled by kernel overlay
- **Removed CAN System settings** — CAN configuration migrated to system migrations, manual settings no longer needed
- **Type safety improvements** — fixed multiple type checker issues across the codebase (Pyrefly/Pyright compatibility)

### ⚠️ Duplicate Entity Fix in Home Assistant

If you see **duplicated entities** for your boneIO Black device in Home Assistant after updating:

1. Go to Home Assistant → **Settings** → **Devices & Services** → **Devices** tab
2. Enter **Selection Mode**, select the boneIO Black devices with duplicated entities, and **delete** them
3. Open the boneIO controller's WebUI → **Settings** → **Communication Protocols** → **MQTT** tab
4. Click **"Delete and resend HA Discovery"**

This will cleanly re-register all entities without duplicates.

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.3.0...v1.3.1

---

## v1.3.0 (2026-04-21)

Spring release — packed with new features, protocol support, and a complete WebUI overhaul!

### ✨ New Features

- 🌿 **Multi-zone irrigation controller** — schedules, per-zone intervals, water source management, master valve support, and a full dashboard UI with real-time zone countdown. All controlled also from Home Assistant!
- 🎛️ **Conditional actions** — time ranges, date ranges, and entity state conditions with AND/OR logic. Actions fire only when conditions are met
- 🎛️ **Each output now has individual action capabilities** — fine-grained control over what each output can do
- 📊 **Live graphs** added to the WebUI dashboard for real-time data visualization
- 📊 **Simple history view** for sensors — see past values at a glance
- ⏱️ **Timed output with HA input** — change the timer value directly from Home Assistant, no YAML restart needed
- 🔌 **LoxUDP protocol** — initial integration for Lox UDP communication
- 🔌 **CANOpen protocol** — initial support for CAN bus industrial devices
- 🏠 **Experimental `ha_child_devices` mode** for HA discovery — organize entities as child devices
- 🏠 **Output groups visible in HA** — output groups are now exposed to Home Assistant with their member outputs, so you can see which outputs belong to each group
- 🏠 **Entity category reorganization** — entities moved into proper HA categories (diagnostic, config) for a cleaner HA UI
- 🏠 **Republish states on MQTT autodiscovery resend** — ensures HA always has the latest state after reconnects
- 🔧 **48×4A legacy board support** — added device type for older 48-output / 4A boards
- 🔧 **Tilt support for remote devices** — venetian blinds on remote boneIO devices now support tilt actions
- 📦 **Modbus entity naming** — custom entity names for Modbus devices
- 📦 **Temperature sensor rounding** — configurable decimal rounding for temperature readings
- 📦 **Serial number in backup filenames** — easier identification of backup files across multiple devices

### 🐛 Bug Fixes

- **OLED refresh interval** — fixed display refresh timing causing stale or flickering content
- **Modbus WebUI loading time** — significantly reduced initial load time of Modbus device view
- **Modbus communication isolation** — other Modbus traffic is now blocked while using WebUI tools, preventing bus conflicts

### ♻️ UI / UX Improvements

- **Hundreds of UI fixes** across the entire WebUI — padding consistency, card styling, shadow standardization, responsive layout improvements
- **System Settings overhaul** — redesigned Current Version, Available Versions, App Permissions, CAN Permissions, and Migrations sections
- **Migrations table** — professional table layout with descriptions, status badges, and GitHub source links

**Full Changelog**: https://github.com/boneIO-eu/app_black/compare/v1.2.0...v1.3.0
