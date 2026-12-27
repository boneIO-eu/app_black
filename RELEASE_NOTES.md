# ⛔ DO NOT INSTALL THIS VERSION ⛔

## **BETA. NOT FOR A CONTROLLER YOU DEPEND ON.**
## **WITHOUT A BACKUP THERE IS NO WAY BACK TO 1.6.**

`1.7.0.dev10` is the tenth build of the 1.7 line, for tests on development
controllers: the native Home Assistant API, per-key permissions, the
Pydantic-checked configuration and the new Modbus, CAN and Zigbee2MQTT work. It
has not been run for long, and several parts (the heat pumps, the Deye
inverters, the Zigbee2MQTT bridge) have not been tried on real hardware at all.

> **There is no way back to 1.6 without a backup.** On the first start 1.7
> converts the configuration (schema versions 8 to 12, see below), and 1.6
> checks the configuration with its older validator, so it may refuse the
> converted one and not start. **Before updating, download a backup**
> (Settings → Maintenance → Backups). The only way back is to install 1.6 and
> restore that backup. A backup made on 1.7 cannot be restored on 1.6; one
> made on 1.6 restores on 1.7 and is converted on the way.

- **Do not install it on a device you cannot reach with a console or an SD card
  reader.**
- If your panel offers it as an update, **skip it.** It is marked as a
  pre-release and is not offered automatically; you would have to select it by
  hand.

Stay on the latest stable release. A version of this work that is meant for you
will be announced as such, and it will not look like this notice.

---

# v1.7.0.dev10 — internal test build

## Since dev9

This build is about Node-RED only; everything else is as in dev9 (below).

- **The Node-RED tab opens the editor again.** From dev6 to dev9 it stayed empty
  although Node-RED was running: the panel's security policy blocked the frame.
- **A stopped Node-RED can be started from the panel**, in Settings → Services on
  this controller → Node-RED. One that does not start says why, and shows the end
  of its log.

Tried on a boneIO Black 1.1: the tab in a browser up to the editor's sign-in, a
start, a `docker-compose.yaml` that does not belong to root, and an error in
`settings.js`. Docker that does not work at all was not tried on a controller.

What dev9 lists as not tried on real hardware still is not. The two issues in Home
Assistant's "Repairs" now have a version of the integration, 0.8.0 (a pre-release).

No system migration and no plan changed since dev9; only the manifest, which
names the release, is re-signed.

---

# v1.7.0.dev9 — internal test build

## Since dev8

**After the update:**

- A command to a cover of another controller over MQTT is refused without a
  connection to the broker, instead of moving the cover when the broker is back.
- An action under `remote_inputs` with `action_output: on` or `off` without
  quotes did nothing until now. It starts to work.
- API keys can no longer change or use an output that an alarm uses, also when it
  is a lamp. You still can in the panel, and Home Assistant switches it as before.
- There is a new overheating alarm, with the sensor "Overheating" in Home
  Assistant.

**When boneIO does not start**, the panel's address and the display say why. A
panel that fails is started again by itself and no longer takes the outputs down.

**Overheating and supply.** After an hour above 74 °C the controller warns: a red
banner in the panel, the display, the hardware errors and Home Assistant. The
supply alarm is now shown in the panel and on the display too.

**Covers of other controllers.** Covers of another boneIO Black over MQTT follow
it instead of being unavailable, and their buttons and sliders work in the panel.
One that has not told its position is "unknown", not closed.

**Buzzer.** On a boneIO Black 1.1 an action can play one of eight melodies.

> **⚠️ NOT TRIED ON REAL HARDWARE**
>
> - Covers of another controller over MQTT with two real controllers: tried with
>   one controller and a simulated second one on a real broker. Over CAN they
>   were tried with two controllers.
> - Keeping API keys away from the outputs of an alarm.
> - Outputs on a PCF8575 or PCA9685.
> - Pairing two real controllers over the API.
> - The entry in Home Assistant's "Repairs" for overheating and for a supply that
>   is too low. It needs a version of the integration that is not released yet.

Tried on a boneIO Black 1.1: the overheating and supply alarms with lowered
thresholds, the display, the buzzer melodies, and the page with the reason of a
failure in three kinds of failure.

No system migration and no plan changed since dev8; only the manifest, which
names the release, is re-signed.

---

# v1.7.0.dev8 — internal test build

## Since dev7

**After the update.** Worth a look on every controller:

- `probability` on an action works now; until now the action always ran.
  Remove it from an action that should run every time.
- "Allow control from the panel" of an alarm now holds after a restart. An
  alarm where it was ever switched on can be armed and disarmed in the panel
  again, by every account, and without a code if it has none. A triggered
  alarm also sounds again after a restart or a power cut, for its full time,
  until you disarm it.
- Watering times written as `18:00:00` or `18` run at the time written.
- If you ran an earlier development build of 1.7: actions that named their
  output or cover by `pin` were removed by it. They are in the
  `backups/*.pre-v8` copies.

The CHANGELOG lists the rest of what to check.

**Another boneIO Black over the native API.** Two controllers can be paired
with a code, without a broker: the outputs and covers of one are used in the
actions of the other, and its buttons run them. A command or a press that
arrives late does not start anything, and a controller that changed its
address is found again.

**Faster start.** Inputs and CAN come up before the web server and the panel.
System migrations prepare the hardware earlier; they take effect the next time
the controller boots.

**Updating and saving.** The update starts with whatever configuration 1.6
started with, leaves out what does not read and lists it under Settings →
Maintenance → Hardware errors. The one exception is an `!include` of a file
that holds keys or passwords, such as `secrets.yaml`: remove that line before
updating. One wrong entry no longer costs the others, a
save applies what a restart would, and an open panel no longer undoes a change
made elsewhere. A whole configuration can be loaded from one YAML text.

**Alarm, heating, gates and watering.** Saving one of them leaves the others
running, shared heaters and sirens stay on until the last one is done, and no
valve, pump, heater or gate relay is left on without an end after a change or
a power cut.

**AI agents and MQTT.** An agent can change single entries, set thermostats,
gates and irrigation (never an alarm), and ask what is wrong. With
`mqtt.publish_own: false` the controller uses the broker without publishing
itself; pair Home Assistant over the native API first, as the entities it has
over MQTT disappear.

Not tried on hardware yet: outputs on a PCF8575 or PCA9685, and pairing two
real controllers.

This build has new system migrations (1.7.0–1.7.4, 1.7.9 and 1.7.10) with
their signed plans; the manifest, which names the release, is re-signed.

---

# v1.7.0.dev7 — internal test build

## Since dev6

This build is panel fixes only; everything else is as in dev6 (below).

**Groups of outputs and covers.** Cover Groups and Output Groups now list the
covers and outputs that other devices report (a boneIO Black over MQTT or CAN,
ESPHome, Zigbee) next to the local ones, as the action form does; the entry in
`remote_outputs` is made when you save the group. The cover list marks what is
a cover and what is a venetian blind, remote ones with a 📡. A remote output
without an entry used to land in a group under an id with hyphens that the
controller did not know, and the group did not move it. Such a member is still
shown and is saved under the right id, and a new entry no longer takes the id
of the group.

**Panel.** "Go to settings" on the card of a virtual switch (long press on the
Outputs page) opens that switch, not the list. In Templates a group of one
tile no longer stretches over half of the page. The map in Location says when
it is switched on but the panel does not allow it yet (restart the controller),
tells that apart from a browser without internet, and no longer shows "The map
is switched off" while the settings are loading.

There is no system migration in this build and no plan changed; only the
manifest, which names the release, is re-signed.

---

# v1.7.0.dev6 — internal test build

## Since dev5

This build adds the outputs of other devices to the templates and the
documentation next to the settings; everything else is as in dev5 (below).

**Outputs of other devices in templates.** The thermostat, the alarm panel,
irrigation and the virtual energy sensor list what remote devices report (a
boneIO Black over MQTT or CAN, ESPHome, Zigbee) next to local outputs, as the
action form does; the entry in `remote_outputs` is made when you save. An OFF
sent to a device that was out of reach used to be lost; for Zigbee and a
boneIO Black over CAN it is now sent when the device returns. The energy
sensor does not count while that device is unreachable, and a thermostat
repeats its command until the output reports the requested state. A virtual
energy sensor added in the panel now counts without a restart.

**Documentation in the panel.** "How it works" in a settings section opens the
matching boneio.eu page beside it, for every section.

**Supply voltage.** A controller powered from 12 V instead of 24 V now reports
it: a warning in the log, an entry in the hardware errors, a "Supply voltage"
sensor in Home Assistant and a line in the diagnostic bundle.

**API keys.** With the MCP server off, agent keys no longer work on plain HTTP
either, and usage history can no longer be proposed or approved from
proposals.

**Panel and time zone.** The binding matrix shows remote inputs, remote covers
and groups; the thresholds list shows the return threshold; the dashboard
wizard skips an empty step; panel texts say "controller". A changed time zone
takes effect without a restart, and sun times follow it after a restart.
Node-RED backups obey their limit when restoring from a file.

There is no system migration in this build and no plan changed; only the
manifest, which names the release, is re-signed.

---

# v1.7.0.dev5 — internal test build

## Since dev4

This build adds delayed actions; everything else is as in dev4 (below).

**Delayed actions.** An action of a click or of a virtual switch can wait
before it runs: set its delay in the action form, for example "switch the hall
lamp on, and the stairs two seconds later". You can choose which clicks cancel
what is still waiting. A virtual switch cancels its waiting steps whenever it
is switched, and it can turn itself back after a while (an auto-off); after a
restart, a switch that is on starts that wait again from the beginning.
Settings that would never stop, such as two switches turning each other on and
off, are refused when you save. Waiting steps are cancelled when you change
the input or switch they belong to, and they do not survive a restart.
Schedules ignore the delay, and the threshold form has no delay field yet.
Tried on a boneIO Black over MQTT; ESPHome devices only in automated tests.

**Covers of a remote boneIO Black over MQTT.** Tilting by a step and tilting
to a position now reach the other controller; before, the step was lost and a
tilt to a position did nothing. A venetian blind added from the discovered
devices stays a venetian blind, so its tilt actions are offered in the action
form.

There is no system migration in this build and no plan changed; only the
manifest, which names the release, is re-signed.

---

# v1.7.0.dev4 — internal test build

## Since dev3

This build answers the first reports from testing dev3; everything else is as
in dev3 (below).

**Outputs of other devices in an action.** The action form used to offer only
an output that already had an entry in the remote outputs, and without one,
only Zigbee entities. Now the outputs and covers that another boneIO Black
(over MQTT or CAN), an ESPHome device or a CAN slave reports are listed under
that device, and you pick one directly. The entry in `remote_outputs` is made
for you when the action is saved. A lighting output of a CAN slave is saved as
a light, not a switch. WLED is as before. The ESPHome part has been covered by
automated tests only, not tried on a real device.

**A boneIO Black added over MQTT.** Right after you added one from the
discovered devices, the panel showed it with no outputs and no covers, and
you could not pick them in actions until the controller was restarted. It now
has them at once.

**Thresholds.** "Go to settings" on a threshold opens Thresholds instead of
Remote inputs, where there is nothing to find.

There is no system migration in this build and no plan changed; only the
manifest, which names the release, is re-signed.

---

# v1.7.0.dev3 — internal test build

## Since dev2

**Cover groups.** A new `cover_group` section moves several covers as one,
local or remote (CAN slave, ESPHome, MQTT, Zigbee2MQTT). The group has a
tile in the panel, one cover in Home Assistant and the native API, and works
from MQTT, actions and Loxone. Slats are offered only where a member has
them. When a member or the whole group cannot be reached, the panel shows it
as unavailable and Home Assistant stops showing its last state.

**AI and usage history.** Usage history is on by default now, with outputs,
covers and inputs each switchable, and what was counted of a kind turned off
is deleted. MCP can change single entries of a section by id, much faster than
rewriting the section, and the panel names each controller's MCP server apart
so two controllers can share one client.

**Modbus.** A writeable number with no min/max is no longer limited to
0..100 in Home Assistant.

**Inputs from MQTT devices.** An MQTT remote input can now read one field of
a JSON message and use the device's own on and off values, so an alarm panel
that publishes `{"val":1}` is set up in the panel, without Node-RED. Several
inputs can read the same topic, and an input no longer takes a topic from the
gate, thermostat or irrigation component that listens on it. A state that is
only repeated does not run the actions again, and a saved configuration no
longer switches lights on because a timer-driven device sent its state once
more. An ESPHome input takes the state a device reports on connecting without
running actions. Settings → Remote devices can import the inputs of a Ropam
NeoGSM-IP-64 alarm panel from the file its program writes for Home Assistant.

**The configuration file.** Adding a discovered device or importing inputs
changes only the new entries; before, every existing remote entry was written
back with defaults filled in. Saving a list section keeps `!secret`
references instead of writing the password into `config.yaml`, and a masked
password is matched to its device by id, so deleting one remote device no
longer gives its password to the next. The support bundle masks ESPHome
encryption keys and alarm codes.

**Security.** System migration 1.6.47 closes three paths from the `boneio`
account to root in the container and migration helpers, and a number of
smaller holes: panel sockets close when the session ends, routes that need
no login accept only small bodies, the Modbus scan is admin-only, and MQTT cannot
switch a cover's relays or push an irrigation setting out of range.

**Speed.** A restart is about five seconds shorter, CAN is ready 14 s after
the start instead of 22 s, inputs of CAN and MQTT remote devices go live
16 s after the start instead of 43–46 s on a controller with 38 of them, and
Settings opens and saves with less waiting. An output's saved state can no
longer be lost to a save that is still running.

This build adds system migration 1.6.47. Its plan is new and signed; the
older plans that install a helper were signed again because the helpers
changed, and the manifest, which names the release, is signed again.

---

# v1.7.0.dev2 — internal test build

## Since dev1

This build changes four things; everything else is as in dev1 (below).

**Renaming devices from Home Assistant.** A new integration key could already
move a device between areas and rename an area, but not rename the device
itself. Now it can, for a key paired with a code and for one made in the
panel; an administrator can still switch it off per key. Keys made before
this build, including the ones paired in dev1, keep renaming switched off,
because an update never widens what an existing key may do. **If you want
Home Assistant to rename devices with a key paired in dev1, turn "Rename
devices" on in that key's permissions** (Settings → API keys, with your
password).

**A second boneIO Black on CAN.** Its outputs did not switch from the panel
at all when the output name contained an underscore (`OUT_18` and the like):
the controller answered "Remote device not found". They switch now. The new
state also shows within about half a second instead of after the next 10 s
poll.

**Fewer redraws.** A rename, or saving a configuration section, used to make
the Outputs page go blank and refill card by card, with every card flashing.
The panel now replaces each card in place and highlights only what really
changed.

There is no system migration in this build and no plan changed; only the
manifest, which names the release, is re-signed.

---

# v1.7.0.dev1 — internal test build

## What this build is

There is no earlier 1.7 build, so this is everything in 1.7 that is not in
1.6.x. The full list is in [CHANGELOG.md](CHANGELOG.md); what follows is what
changes for a person with a controller.

## Home Assistant without MQTT

The controller can now be reached by Home Assistant directly, over an
encrypted WebSocket, with no MQTT broker in between. It is off until you
turn it on. The new Home Assistant page under Settings issues a one-time
code; you type it into the integration and the key is made for you. Nobody
has to copy a key or a password. States say what caused them (a button, a
schedule, Home Assistant, an agent), and Home Assistant can rename devices
and move them between areas on the controller.

Home Assistant also tells the controller which areas it has. The panel
offers the ones the controller lacks, under Settings → Areas ("Import areas
from Home Assistant") and in the area list of a device's form, in a group of
their own; nothing is added until you pick one. It takes a key allowed to
set areas.

This needs the newest Home Assistant boneIO integration, **0.7.0**, and Home
Assistant **2026.12** or newer. The integration installs the aioboneio
library 0.4.0 itself. Both go out together with this build.

## An MCP server for AI agents

The controller has an MCP server at `/api/mcp`, so an AI agent (Claude Code, Codex,
Gemini CLI, Cursor and others) can read the configuration and work on it.
**It is off until you turn it on** under Settings → Access → API access →
Channels; while it is off it refuses every agent, even one with a valid key.
An agent comes in only with an API key made on the same page, and the key's
scope decides what it may do:

- **read**: the configuration, the entities and their states, the devices the
  controller sees around it;
- **propose**: changes that wait in the panel (Settings → Access) until an
  administrator approves them;
- **write**: saving sections directly, with a restore point taken before an
  agent's changes (at most one per quarter hour; the backup list marks them,
  and they have their own limit of five, so they never push out your own
  backups); never sections that hold secrets or that need a restart.

A new key comes with ready setup text for several AI clients. An agent can
also use a learning mode: it waits for a press of a wall button, shows which
output is which by switching it on for a moment, and mutes a button's actions
while it is being learned. Keys are limited to sixty requests a minute, and a
key used from a new address is reported to its owner.

A Home Assistant key cannot reach the MCP server at all.

## API access: one page for who reaches the controller

Settings → Access → **API access** brings together what used to be on the
accounts page, on the Home Assistant page and in a section of its own:

- **Channels**: the web panel (always on, with a login), the native API and
  the MCP server, each switched on here. Turning one on asks for the password.
- **Every API key** in one list, AI agents apart from integrations, each with
  its permissions shown as chips and, for Home Assistant, whether it is
  connected now.
- What **another boneIO Black** may do over CAN.

The Home Assistant page keeps pairing and shows the paired clients' state;
the accounts page is for people's accounts only.

## Permissions per API key

Each API key now carries its own permissions, set by an administrator in the
key's dialog after typing their password. An integration key can be allowed
to control outputs, to arm and disarm the alarm, to run system actions, to
change areas and area names, and to rename devices; a write key has its own
set. Keys that existed before keep what they had, and every permission added
in a later version starts off for existing keys until an administrator turns
it on.

The permissions cover the panel and the native API. They do not cover MQTT:
that is governed by the broker's accounts, as before.

## Configuration, Modbus, CAN, Zigbee2MQTT

- Every configuration section is checked by a model on save and at start-up,
  and the editor shows changes made from outside the panel without a refresh.
- Modbus takes several buses, heat pumps (LG, Kaisai, RX910), Deye inverters
  and more register types.
- A second boneIO Black on CAN appears as one device with its outputs, covers
  and inputs, and a CAN input controller can be found by a bus scan.
- A Zigbee2MQTT bridge on the same broker brings Zigbee devices in as outputs
  and inputs, on one Remote devices screen.

## Small fixes

The password prompt shows above every other window, and the Home Assistant
page waits out a busy controller instead of giving up. Restoring a backup
from 1.5 or from another controller keeps this controller's MQTT broker
password, so boneIO still reaches its own broker afterwards.

## Migrations

Configuration migrations v8 to v12 run on the first start and are not
reversible by going back to 1.6 (see the warning at the top). The panel now
says so where it offers older versions, in the confirmation before
installing one that cannot read the configuration, and next to restoring a
backup. System migrations 1.6.1 to 1.6.46 are signed
with the plans; this build adds none. No plan changed, only the manifest,
which names the release, is re-signed.
