# boneIO Black 1.7.0

Home Assistant without an MQTT broker, permissions for every API key, an AI
agent that can configure the controller, more devices on Modbus, CAN and
Zigbee, and a controller that says what is wrong with it.

What is new in plain words, and which settings moved where:
https://boneio.eu/en/docs/black/whats-new-1-7

## Before you update

- **Download a backup first: there is no way back to 1.6 without it.** Go to
  Settings → Maintenance → Backups, make one and download it. On its first start
  1.7 rewrites the configuration in its own format, and 1.6 may refuse to start on
  that. The way back is to install 1.6 and restore this backup. The update does
  not make one for you.
- **Coming from 1.5.x, update to 1.6.7 first**, and read
  [its notes](https://github.com/boneIO-eu/app_black/releases/tag/v1.6.7). That is
  the way we have tried; straight from 1.5.x to 1.7 is not.
- **Be able to reach the controller physically**: an SD card reader or a serial
  console. The update also installs system migrations, which run as root.
- **Controllers on one CAN bus must all run the same version.** Update them
  together.
- **Do not cut the power during the update.** From 1.6.7 it took about two minutes
  on our controller, plus the system migrations on the first start.

## After the update

Your outputs, inputs, covers and actions keep working, and entities in Home
Assistant keep their IDs. New ones appear: "Supply voltage", "Overheating" and, on a
controller 1.1, the buzzer. Worth a look:

- **Settings → Maintenance → Hardware errors** lists every place in config.yaml that
  1.7 could not read or that never did anything, for example an action without a
  target. The controller starts without it. The originals are in the `backups` folder,
  under names ending in `.pre-v8` to `.pre-v12`.
- **`probability` on an action works now.** Until now the action always ran. Remove it
  from an action that should run every time.
- **The shortest and longest hold of a long press hold after a restart.** Until now
  they were forgotten, and the action ran on every long press.
- **Alarm: "Allow control from the panel" is kept over a restart**, so an alarm where
  it was ever switched on can be armed and disarmed in the panel by every account,
  without a code if it has none. A triggered alarm sounds again after a restart or a
  power cut until you disarm it.
- **Watering times such as `18:00:00` or `18` are read as they are meant.** They did
  not water at that time before.
- **Two alarms you may see for the first time.** The controller warns when its supply
  is below 20 V: on 12 V the relays click but may not close. It also warns after an
  hour above 74 °C.
- **A command to a cover of another controller over MQTT is refused without a
  connection to the broker**, instead of moving the cover when the broker is back.
- **Usage history is on**: the controller counts by the hour how often outputs, covers
  and buttons are used. It stays on the controller, and you can turn it off.

## What is new

- **Home Assistant without MQTT.** The controller talks to Home Assistant over its own
  encrypted connection. You pair them with a one-time code from the panel, and every
  state says what caused it. It needs the boneIO Black integration and Home Assistant
  2026.12 or newer. MQTT works as before and stays the default; nothing changes until
  you turn the new connection on.
- **Permissions for every API key**: control, alarm, system actions, areas and names,
  each on its own. Home Assistant can run the house without being able to disarm the
  alarm. What an alarm turns on is closed to API keys.
- **AI agents (MCP).** An agent can read the configuration, find out what is wrong,
  and set up lights, covers, thermostats, gates and irrigation. The server is off until
  you turn it on, and changes from a "propose" key wait for your approval in the panel.
  Alarms and their codes stay yours.
- **Another boneIO Black** can be added over CAN, over MQTT or, new, directly over the
  network with a pairing code. Its outputs, covers and inputs are used like local ones.
- **Remote devices on one screen**: boneIO Black, ESPHome, WLED, Zigbee2MQTT and MQTT
  devices, with outputs, covers and inputs picked by name. Groups, thermostats, alarms
  and irrigation can use them too. The inputs of a Ropam alarm panel can be imported
  from its file.
- **Cover groups**, slat steps, and schedules that run when the sun reaches a window.
- **Delayed actions**: switch A, then B two seconds later, from one press.
- **Thresholds**: any numeric sensor can start an action.
- **Modbus**: several buses, also on USB adapters, heat pumps as a thermostat and a
  water heater, Deye hybrid inverters.
- **When boneIO does not start**, the panel's address and the display say why, with the
  file and line of a mistake. A configuration that does not load can be repaired from
  the panel.
- **A faster start.** Inputs and CAN work before the panel opens.
- **Buzzer melodies** on a controller 1.1, **documentation next to the settings**,
  starting Node-RED from the panel, and loading a whole configuration from one YAML
  text.

And many fixes: outputs with a momentary or automatic turn-off no longer stay on after
the outputs were saved, saving one section leaves the others and your comments alone,
and changing the time zone works at once. The full list is in
[CHANGELOG.md](https://github.com/boneIO-eu/app_black/blob/v1.7.0/CHANGELOG.md).

## Not tried on real devices

These parts passed automated tests or were tried against a simulator only. If you use
one, please tell us how it went:

- heat pumps (LG Therma V R290, Kaisai with the Phnix controller, RX910-SE21) and Deye
  inverters: written from the makers' register tables,
- outputs on a PCF8575 or PCA9685,
- the Zigbee2MQTT bridge: tried with a simulated bridge on a real broker,
- pairing two controllers over the network: tried with one controller and a second one
  running on a computer,
- covers of another boneIO Black over MQTT: tried the same way; over CAN they were
  tried with two controllers.

## Found a problem?

Please report it with the version you updated from, what you saw, and, if you can, the
output of `journalctl -u boneio -b`. Settings → Maintenance also has a diagnostic
bundle, without your passwords.

---

System migrations 1.6.47, 1.7.0–1.7.4, 1.7.9 and 1.7.10 are new since 1.6.7 and signed
with the plans. They close three ways from the `boneio` account to root and make the
controller start faster; most take effect the next time it boots.
