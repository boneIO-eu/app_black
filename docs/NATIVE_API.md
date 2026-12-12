# boneIO Black native API, protocol version 1

The controller's own API for a client that wants every entity of a boneIO Black
controller, its state as it changes, and control of it: the Home Assistant
integration first, another boneIO Black later. It carries the same entities
that MQTT discovery announces, with the same ids, and obeys a command exactly
as the controller obeys the MQTT command Home Assistant would send. MQTT keeps
working beside it, unchanged.

The API is served only when the configuration turns it on:

```yaml
native_api:
  enabled: true
```

Every ```` ```json ```` block in this document is one complete message. The
tests of the controller compare the messages it really sends with these
examples, so the examples are part of the contract. A block labelled after
`json` (```` ```json rotate_key-result ````) is a second example of a type,
such as the answer to one particular message.

## Connection

- **Address:** `wss://<controller>:8443/api/native/ws`, the panel's HTTPS port.
  The certificate is the panel's: with the controller's own authority, a client
  trusts the authority from `GET /api/security/root-ca`.
- **Credential:** an API key of the kind `integration`, made by an administrator
  under Access → API keys, in the upgrade request's header:

  ```text
  Authorization: Bearer boneio_pat_...
  ```

  Only the header counts; a key in the query string is ignored. No other kind
  of key, and no panel login, opens the socket. An `integration` key opens
  nothing else: every HTTP route, `/api/mcp` included, refuses it.
- **Refusal:** the upgrade is answered with an HTTP response instead of
  `101 Switching Protocols`. The body is a JSON object `{"detail": "...",
  "code": "..."}`, as in the HTTP API:

  | Status | `code` | When |
  |---|---|---|
  | 401 | `api_key_invalid` | no key, or a key that is unknown, revoked or expired, or whose owner is no longer an administrator |
  | 403 | `https_required` | the connection did not come over HTTPS: a plain connection from anywhere but the controller itself, or a proxy's `X-Forwarded-Proto` other than `https`; checked before the key |
  | 403 | `forbidden` | a key of another kind |
  | 429 | `rate_limited` | the key opened too many connections or made too many requests; the `Retry-After` header says how many seconds to wait |
  | 503 | `too_many_clients` | the controller already serves the most clients it takes (see Limits) |

  Opening a connection counts against the key's request limit; messages on an
  open connection do not.
- **Keep-alive:** WebSocket ping and pong frames; the server pings every 20 s.
  There are no keep-alive messages of the protocol's own.
- **Frames:** text frames, each holding one JSON object. Every message has a
  `type`.
- **Unknown fields** are ignored by both sides, so either side may send fields
  the other does not know yet.
- **The key is checked again** every 5 seconds by the clock, whatever the
  traffic, and before each command. A key revoked or expired, or whose owner is
  no longer an administrator, closes the socket with 4001 within 5 seconds,
  even while states keep flowing.

## Versioning

`hello.version` is the version the server speaks, `hello.min_version` the
oldest it still serves. The client says which version it speaks in
`subscribe.version`. A version outside `[min_version, version]`, or none,
closes the socket with 4010.

Adding a field or a message does not change the version. Removing one, or
changing what one means, raises it. The server serves the current version and
the one before it.

## Server messages

### `hello`

The first message on every connection, sent unasked. `serial` is the
controller's effective serial, the one every id below is made from (see
Identity). `ready` is false while the controller is still starting.

```json
{
  "type": "hello",
  "version": 1,
  "min_version": 1,
  "serial": "blk_test01",
  "name": "black",
  "model": "boneIO Black",
  "device_type": "32x10A",
  "app_version": "1.7.0",
  "ready": true
}
```

### `snapshot`

The answer to every `subscribe`, and always the first message after it: every
area, device and entity, each entity with its `state` and `available`. With an
`entities` filter only those entities come, with their devices and the devices
those belong to.

```json
{
  "type": "snapshot",
  "areas": [
    {"id": "salon", "name": "Salon"}
  ],
  "devices": [
    {
      "id": "blk_test01",
      "name": "black",
      "kind": "controller",
      "parent": null,
      "area": null,
      "model": "boneIO Black",
      "sw_version": "1.7.0",
      "serial": "blka2b3c4"
    },
    {
      "id": "blk_test01_cover_c2",
      "name": "Kitchen blind",
      "kind": "child",
      "parent": "blk_test01",
      "area": "salon"
    },
    {
      "id": "blk_test01_can_s1",
      "name": "Garage controller",
      "kind": "via",
      "parent": "blk_test01",
      "area": null,
      "model": "boneIO Black",
      "manufacturer": "boneIO",
      "sw_version": "1.7.0"
    },
    {
      "id": "blk_test01_can_s1_led1",
      "name": "Desk lamp",
      "kind": "child",
      "parent": "blk_test01_can_s1",
      "area": null
    }
  ],
  "entities": [
    {
      "id": "boneio_blk_test01_coverc2",
      "platform": "cover",
      "device": "blk_test01_cover_c2",
      "name": "Kitchen blind",
      "source": "cover",
      "dynamic": false,
      "area": "salon",
      "commands": ["open", "close", "stop", "set_position", "set_tilt", "toggle", "toggle_open",
                   "toggle_close", "tilt_open", "tilt_close", "tilt_step_open", "tilt_step_close"],
      "device_class": "blind",
      "position": true,
      "tilt": true,
      "state": {"state": "open", "position": 40, "tilt": 70},
      "available": true
    },
    {
      "id": "boneio_blk_test01_can_outputcan_s1_led1",
      "platform": "light",
      "device": "blk_test01_can_s1_led1",
      "name": "Desk lamp",
      "source": "can",
      "dynamic": true,
      "area": null,
      "commands": ["turn_on", "turn_off", "toggle"],
      "brightness": true,
      "state": {"on": true, "brightness": 128},
      "available": true
    }
  ]
}
```

### `state`

An entity's state or availability changed. Sent only when the decoded value
differs from the last one sent, so a Modbus device polled every few seconds
without change sends nothing. The shape of `state` depends on the platform
(see Platforms).

```json
{
  "type": "state",
  "entity": "boneio_blk_test01_coverc2",
  "state": {"state": "closing", "position": 35, "tilt": 70},
  "available": true
}
```

### `event`

Something happened that has no lasting state: a button press, an irrigation
or a security event. Sent for entities of the platform `event`, never stored
and never replayed in a `snapshot`. `event_type` is one of the entity's
`event_types`; anything else the controller said about it is in `attributes`
(`{}` when nothing).

An input's events are exactly those MQTT gets on `<prefix>/input/<id>`, after
the input's own filters (`mqtt_sequences`, `long_press_mqtt_mode`): a client
moving from MQTT to this API sees the same events, no more and no fewer. An
input hidden from Home Assistant has no entity and sends no events.

```json
{
  "type": "event",
  "entity": "boneio_blk_test01_inputin1",
  "event_type": "long",
  "attributes": {"duration": 1.2}
}
```

### `entity_added`, `entity_updated`

An entity was announced, or its description changed (name, area, options and
so on). The entity's state follows in a `state` message of its own.

```json
{
  "type": "entity_added",
  "entity": {
    "id": "boneio_blk_test01_outputout1",
    "platform": "switch",
    "device": "blk_test01_output_out1",
    "name": "Out 1",
    "source": "output",
    "dynamic": false,
    "area": null,
    "commands": ["turn_on", "turn_off", "toggle"]
  }
}
```

```json
{
  "type": "entity_updated",
  "entity": {
    "id": "boneio_blk_test01_outputout1",
    "platform": "switch",
    "device": "blk_test01_output_out1",
    "name": "Hall light",
    "source": "output",
    "dynamic": false,
    "area": "salon",
    "commands": ["turn_on", "turn_off", "toggle"]
  }
}
```

### `entity_removed`

An entity stayed gone for the quiet period (see Removal).

```json
{
  "type": "entity_removed",
  "entity": "boneio_blk_test01_outputout1"
}
```

### `device_updated`

A device is new or changed: an upsert. A device left without entities is not
announced; it is simply missing from the next `snapshot`.

```json
{
  "type": "device_updated",
  "device": {
    "id": "blk_test01_output_out1",
    "name": "Hall light",
    "kind": "child",
    "parent": "blk_test01",
    "area": "salon"
  }
}
```

### `areas`

The list of areas changed, for example an area was renamed. Always the whole
list, in the order of the configuration. An area that no entity uses yet is
seen in the next `snapshot`.

```json
{
  "type": "areas",
  "areas": [
    {"id": "salon", "name": "Living room"}
  ]
}
```

### `ready`

The controller finished starting. Sent once, to every connected client, when
`hello.ready` was false; also before `subscribe`.

```json
{
  "type": "ready"
}
```

### `result`

The answer to a `command`, `rotate_key`, `set_area` or `rename_area`, with its `id`. For a command,
`ok: true` means the command was accepted and passed on to the controller, not
that the device did it: the effect arrives as a `state`. On failure `ok` is
false and `error` holds one of the codes in Errors.

```json
{
  "type": "result",
  "id": 7,
  "ok": true
}
```

## Client messages

### `subscribe`

Starts or restarts the stream. The server answers with a `snapshot`, then
sends changes as they happen. `entities`, optional, is a list of entity ids:
`state`, `event`, `entity_added`, `entity_updated` and `entity_removed` then
come for those entities only, while `device_updated`, `areas` and `ready` come
always. Without `entities` the client gets everything. A later `subscribe`
replaces the filter and brings a fresh `snapshot`.

```json
{
  "type": "subscribe",
  "version": 1,
  "entities": ["boneio_blk_test01_coverc2", "boneio_blk_test01_can_outputcan_s1_led1"]
}
```

### `command`

Tells an entity to do one of its `commands`. `id` is the client's own, an
integer or a string, and comes back in the `result`. `args` depends on the
command (see Platforms) and may be left out when it takes none. Commands work
before `subscribe` too. A connection has one command in progress at a time:
the next message is read when the `result` is out.

```json
{
  "type": "command",
  "id": 7,
  "entity": "boneio_blk_test01_coverc2",
  "command": "set_tilt",
  "args": {"tilt": 70}
}
```

### `rotate_key`

Renews the key the connection was opened with, never another: no key is named
in the message. `id` is the client's own, as in `command`.

```json
{
  "type": "rotate_key",
  "id": 8
}
```

The `result` carries the new key. Its secret is in this answer only; the
controller keeps no copy it could show again.

```json rotate_key-result
{
  "type": "result",
  "id": 8,
  "ok": true,
  "key": {
    "id": "5e0c19a7",
    "secret": "boneio_pat_...",
    "expires_at": "2027-12-11T10:00:00+00:00"
  }
}
```

The new key has the old one's name and kind and, normally, its lifetime. The
connection stays open on the old key, which keeps working until the new key is
first used; from then on the old key is refused and a connection still open on
it closes with 4001 within 5 seconds. So a client stores the new key first and
then connects again with it. Renewing again before the new key was used
replaces it, so a client that lost the answer just asks again. The owner of the
key is told of the renewal as of a key made in the panel.

### `set_area`

Puts one device in an area, or in none. `device` is a device id from the
`snapshot`; `area_name` is the area's name, or null for no area. `id` is the
client's own, as in `command`.

```json
{
  "type": "set_area",
  "id": 9,
  "device": "blk_test01_output_out1",
  "area_name": "Kitchen"
}
```

Names are compared as Home Assistant compares area names: case and spaces do
not matter, so "Living Room" and "living room" are one area, while "Lazienka"
and "Łazienka" are two. Of two areas whose names compare equal, the first in
the configuration is used. A name no area has yet makes a new area, with an
id the controller picks. A name is 1 to 100 characters once its leading and
trailing spaces are taken off, and holds no control characters or line breaks.

Only a device of its own for one output, output group, cover or input of this
controller can be moved: a device whose `kind` is `child` with `source`
`output`, `group`, `cover` or `input`. The controller itself, a Modbus or CAN
device and anything on one, a template and an irrigation controller answer
`area_not_supported`. An input without an area is on the controller, so it
cannot be moved this way; it is given an area in the panel.

The change is saved in the configuration, and the device and its entities
move without the output switching or anything restarting. They come again as
`entity_updated` and `device_updated` with the new area, and an area that was
made comes in an `areas`. Asking for the area the device is in already saves
nothing and answers `ok: true`.

### `rename_area`

Gives an area another name. `area_name` is its name now, compared as in
`set_area`; `new_name` is the new one. The area keeps its id, so every device
and entity in it stays there; they come again with the new name, and the new
list in an `areas`.

```json
{
  "type": "rename_area",
  "id": 10,
  "area_name": "Salon",
  "new_name": "Living room"
}
```

A new name that another area has already is `area_name_taken`; only the case
of the name may change. Renaming an area to the name it has saves nothing and
answers `ok: true`.

## Objects

### Area

| Field | Type | |
|---|---|---|
| `id` | string | the area's id in the configuration |
| `name` | string | its name |

### Device

| Field | Type | |
|---|---|---|
| `id` | string | see Identity |
| `name` | string | |
| `kind` | `"controller"`, `"child"` or `"via"` | the controller itself; a device of its own for one output, cover, group, irrigation controller, template or input with an area; a device the controller reaches over Modbus or CAN |
| `parent` | string or null | the device it hangs on; null for the controller |
| `area` | string or null | an area id |
| `model`, `manufacturer`, `sw_version`, `serial` | string | only when known |

A child's name is the name of its main entity: the one whose id is the
shortest, as an output's `boneio_..._outputout1` is to its
`boneio_..._outputout1_duration`.

### Entity

| Field | Type | |
|---|---|---|
| `id` | string | see Identity |
| `platform` | string | one of the rows of Platforms |
| `device` | string | the id of its device |
| `name` | string or null | |
| `source` | string | what made it: `output`, `input`, `cover`, `group`, `irrigation`, `template`, `modbus`, `can`, `system` and so on |
| `dynamic` | bool | true for `modbus` and `can`: devices that come and go with the bus (see Removal) |
| `area` | string or null | an area id |
| `commands` | list of strings | what it obeys, in no particular order; empty for a sensor |
| `device_class`, `unit`, `state_class`, `entity_category`, `icon` | string | only when it has one |

plus the fields of its platform. A snapshot adds `state` and `available`.

## Identity

- `entity.id` is the entity's `unique_id` from MQTT discovery, for example
  `boneio_blk_test01_outputout1`. It contains the controller's effective
  serial: the serial, or `serial_override` when set, so a controller replaced
  and restored from a backup with its serial overridden keeps every id.
- `device.id`:

  | Device | `id` |
  |---|---|
  | the controller | `<serial>` |
  | a child | `<serial>_<source>_<id>`, e.g. `blk_test01_output_out1` |
  | a Modbus or CAN device | `<serial>_<modbus\|can>_<parent>`, e.g. `blk_test01_modbus_sdm630` |
  | a child of a CAN device | `<serial>_can_<parent>_<id>`, e.g. `blk_test01_can_s1_led1` |

- Ids stay the same across restarts. Renaming in the panel changes the name,
  never the id; the one known exception is a switch derived from a Modbus
  register, whose id is made from the names.

## Platforms

`state` is the value in `snapshot` and `state` messages: an object whose
fields are null while unknown. An entity whose discovery carries a
`json_attributes_topic` (a CPU sensor, an irrigation valve, a gate) has one
more field in `state`: `attributes`, the whole JSON object, or null.

`args` of a number must be finite and lie in `[min, max]`, where a bound the
entity does not have does not bound it; a position or a tilt must be a whole
number. A mode, an option or a value outside what the entity lists is refused
with `invalid_args`.

| Platform | Entity fields | `state` | Commands (`args`) |
|---|---|---|---|
| `switch` | `members` (a group: ids of its members) | `{on: bool\|null}` | `turn_on`, `turn_off`; `toggle` on an output, a group, a virtual switch and an output of a CAN device |
| `light` | `brightness: bool` (dimmable), `members` (a group) | `{on: bool\|null, brightness: 0-255\|null}`, `brightness` when dimmable | `turn_on {brightness?: 0-255}` (0 turns it off; brightness on a light that is not dimmable is `invalid_args`), `turn_off`; `toggle` as `switch` |
| `cover` | `position: bool`, `tilt: bool` | `{state: "open"\|"closed"\|"opening"\|"closing"\|"stop"\|null, position: 0-100\|null, tilt: 0-100\|null}`, `position` and `tilt` when it has them | `open`, `close`, `stop`; `set_position {position: 0-100}` with `position`; `set_tilt {tilt: 0-100}` with `tilt`. A cover of this controller or of a CAN device also: `toggle`, `toggle_open`, `toggle_close`, and with `tilt` `tilt_open`, `tilt_close`, `tilt_step_open`, `tilt_step_close`. A gate: `open`, `close`, `stop` only |
| `valve` | | `{open: bool\|null}` | `open`, `close` |
| `binary_sensor` | | `{on: bool\|null}` | none |
| `event` | `event_types: [string]` | `null`; events come as `event` messages | none |
| `sensor` | | `{value: number\|string\|null}` | none |
| `number` | `min`, `max`, `step`, `mode` (each when it has one) | `{value: number\|null}` | `set_value {value: number}` |
| `select` | `options: [string]` | `{value: string\|null}` | `select_option {option: string}` |
| `button` | | `null` | `press` |
| `update` | | `{installed_version, latest_version, in_progress, update_percentage, title, release_url, release_summary}` | `install` |
| `climate` | `modes: [string]`, `min_temp`, `max_temp`, `temp_step` (when it has one) | `{mode, target_temperature, current_temperature, action}` | `set_mode {mode: string}`, `set_temperature {temperature: number}` |
| `water_heater` | `modes: [string]`, `min_temp`, `max_temp`, `temp_step` (when it has one) | `{mode, target_temperature, current_temperature}` | `set_mode {mode: string}`, `set_temperature {temperature: number}` |
| `alarm_control_panel` | `supported_features: [string]`, `code_required: bool`, `code_arm_required: bool`, `code_disarm_required: bool` | `{state: string\|null}` | `arm_home`, `arm_away`, `arm_night`, `trigger` (as `supported_features` says), `disarm`; each `{code?: string}`. The panel's code itself is never sent |

## Availability

`available` of an entity is true when every availability topic it has, other
than the controller's own `<prefix>/state`, last carried `online`: a Modbus
device answering, a CAN device heard from. A topic not heard from yet counts as
`offline`. An entity with no such topic, which is most of them, is always
available.

The controller itself is available while the socket is open: the connection,
not a topic, says the controller is there.

## Removal

The controller announces its entities again when a section is reloaded, and a
Modbus or CAN device announces its entities only when it answers. So an entity
that disappears is reported as `entity_removed` only after it stayed gone for
30 seconds; announced again within that time, it was never removed.

A client removes an entity from its own registry only when the entity is not
`dynamic`, and only after `ready`. A `dynamic` entity that is gone is simply
missing from the next `snapshot` and stays unavailable on the client, for the
user to remove.

## Errors

`result.error`:

| Code | |
|---|---|
| `unknown_entity` | no entity with that id |
| `unsupported_command` | the entity does not obey that command |
| `invalid_args` | `args` missing, of the wrong type, or out of range; an area name missing or not one a name can be (`set_area`, `rename_area`) |
| `unknown_device` | no device with that id (`set_area`) |
| `area_not_supported` | that device cannot be put in an area this way (`set_area`) |
| `unknown_area` | no area of that name (`rename_area`) |
| `area_name_taken` | another area has that name already (`rename_area`) |
| `rate_limited` | the key made too many requests; try again later (`rotate_key`, `set_area`, `rename_area`) |
| `internal` | the controller failed to pass it on, or to save or make the change; its log says why |

Close codes:

| Code | |
|---|---|
| 1001 | the controller is restarting or stopping |
| 1003 | a binary frame, or a message that is not JSON, not an object, or of an unknown `type`; a `command`, `rotate_key`, `set_area` or `rename_area` whose `id` is missing or neither an integer nor a string, a `command` whose `entity` or `command` is not a string, or a `set_area` whose `device` is not a string; a `subscribe` whose `entities` is not a list of strings |
| 1009 | a message larger than 64 KiB |
| 1011 | the controller failed on its side; its log says why |
| 4001 | the key was revoked or expired, or its owner is no longer an administrator: the client needs a new key |
| 4008 | the client is too slow: its queue went past the limit, or a send took longer than 5 seconds |
| 4010 | `subscribe.version` is missing or not an integer the server serves |

## Limits

- 8 clients at a time; the ninth is refused with 503.
- 64 KiB per client message.
- 1000 messages queued per client. States coalesce per entity: a slow client
  gets the latest state of each entity, not every one in between. Events and
  changes to the entities, devices and areas never coalesce and are never
  dropped; a client whose queue fills up is closed with 4008 and starts again
  with a `snapshot`.
- 5 seconds to send one message to a client.

## Start-up and reload

- **Connecting while the controller starts:** `hello.ready` is false. The
  `snapshot` holds what is announced so far, `entity_added` brings the rest as
  it comes, and `ready` comes last.
- **Reloading a section** in the panel does not close the socket. Entities are
  announced again; those that changed come as `entity_updated`, and none is
  removed unless it stays gone for the quiet period.
- **Restarting the controller** closes the socket with 1001, or the TCP
  connection simply drops. The client connects again and gets a fresh `hello`.
