# CAN bus (CANopen)

boneIO Black talks CANopen at 125 kbit/s on `can0`. On one bus there is one
**master** — the Black that looks after the bus — and any number of:

- **slave** Blacks, which take output commands from the master and send it
  their inputs. A slave with `own_network: true` keeps its own MQTT and Home
  Assistant; without it (the default) it has no MQTT and routes messages on
  the controller,
- **CAN input controllers**: four isolated inputs that detect clicks
  themselves,
- other CANopen devices, which the master sees but leaves alone.

```yaml
can:
  enabled: true
  mode: master          # or slave
  node_id: 1            # 1-127, or auto (from the MAC)
```

## What the master knows about each node

Every node that sends a heartbeat is asked for its identity (object 0x1018)
before anything it sends is interpreted:

| Identity (vendor / product) | Is       | What the master does                                  |
| --------------------------- | -------- | ----------------------------------------------------- |
| 0 / `BLK1`                  | Black    | available in actions as `can_<node-id>`               |
| 0 / `EIN4`                  | CAN input controller | inputs, availability, node-id assignment          |
| anything else, or no 0x1018 | other device | listed in Diagnostics, its frames ignored         |

The CAN panel in **Diagnostics** lists the nodes, what each is, and the
history of node-ids the master gave out. A second master on the bus - two
controllers both in `mode: master` - is noticed from its LSS requests: the
panel shows a warning and the log says to set one of them to slave. **Scan bus** asks every node-id who is
there and numbers waiting modules at once.

## CAN input controller

A new module has no node-id and stays silent. The master looks for modules
waiting for one every 10 s (LSS fastscan, CiA 305) and gives each the lowest
free node-id from 2 up; node-ids of Blacks and other devices are never handed
out. The scan only answers to boneIO modules — it compares vendor and product
in whole — so a device of someone else waiting for a node-id gets none from
here (it shows up once in the history). A scan takes a few seconds per module.

A module is known by its **serial** (0x1018:4), not by its node-id. Moved to
another bus, it gives up a node-id that is taken there and gets a new one; its
configuration follows the serial.

Add it in **Settings → Remote devices → Scan CAN → Add**: this writes the
device and its four inputs (click events, shown in Home Assistant). By hand:

```yaml
remote_devices:
  - id: ein4_hall
    name: Hall inputs
    protocol: can
    device_type: edge_input4
    can:
      serial: a83c6b64

remote_inputs:
  - id: hall_button_1
    remote_source: can
    device_id: ein4_hall
    input_id: "1"        # 1-4
    mode: event          # or binary_sensor
    show_in_ha: true
```

`mode` also sets the module itself: an `event` input sends click events, a
`binary_sensor` input (a motion sensor, a contact) only its state, so a held
sensor never reports a long press. The master writes this to the module
(`0x2100:n`, then "save") when it recognises it and after `remote_inputs` is
reloaded - only what differs. An input without an entry is left as it is.

Inputs work like Black's own: actions, Home Assistant entities, conditions.
What differs, because the module detects clicks itself:

- fixed timings: 220 ms between clicks, 400 ms for a long press;
- one long-press event, no periodic long press;
- no sequences (`double_then_long` …);
- three clicks are `triple` with `enable_triple_click`, otherwise `double`
  then `single`, as on Black.

A module is unavailable in Home Assistant while its heartbeat is missing (three
heartbeat periods, at least 5 s). Lost click frames are counted in Diagnostics.

Only the master looks after modules; a slave with an input of one skips
it with a warning.

## Slaves and output commands

A slave runs an output command (RPDO) only when it names the slave's master as
sender, and none at all until that is set:

```yaml
can:
  enabled: true
  mode: slave
  master_node_id: 1
```

Without it the log says the line to add.

An output command names the slave's output by its place in the board's output
list (`boneio/boards/<version>/output_<type>.yaml`), counted from 0: OUT_01
is 0 on a relay board, `01_up` 0 and `01_down` 1 on a cover board. The order
of outputs in the slave's configuration does not change it; an output not on
one of the board's terminals (no `boneio_output`) cannot be switched over CAN.
A slave without a board (no `device_type`, pins given by hand) numbers its
outputs in the configuration's order. The slave logs its numbers at start
("CAN outputs of this slave").

A toggle goes to the slave as a toggle: it knows its output's state. A slave
of an older CAN revision takes only on and off, so the master sends the
opposite of the state that slave last reported.

A slave also sends the state of its outputs over CAN. A slave without a
network has them in Home Assistant through the master - see below.

## Inputs of a slave Black

A slave sends the master what its inputs do: the click events of an event
input (single, double, triple, long) and the state of a binary sensor, by IN
number. Sequences (`double_then_long` …) stay on the slave. On the master they
are remote inputs, like a CAN input controller's - actions, conditions, Home
Assistant if `show_in_ha` is on (off by default: a slave with its own MQTT
shows them itself).

```yaml
remote_devices:
  - id: salon
    name: Salon Black
    protocol: can
    device_type: boneio_black
    can:
      serial: cc123456     # the slave's serial, from the CAN panel

remote_inputs:
  - id: salon_in_05
    remote_source: can
    device_id: salon
    input_id: "5"          # IN_05
    mode: event            # the same mode as the input on the slave
```

The slave keeps its own click timings and actions; set `enable_triple_click`
here when its input has triple clicks on ("Add" does), or a triple arrives as
a double and a single. Its input must exist in
its configuration, by `boneio_input` (an input given only by pin is not
sent), and with the same mode as here: an event input sends no state, a
binary sensor no clicks. The master reads the binary sensors' states when it
recognises the slave, so one held while the master restarted is right from
the start.

## What a slave tells the master

A slave keeps a description of itself in its object dictionary (0x2120,
UTF-8 JSON; its CRC in 0x2121): its outputs (CAN number, id, name, switch,
light or valve), covers (by the number of the open relay; name, device class,
tilt) and inputs (IN number, id, name, event or binary sensor), and whether it
has its own network. The master reads it when it recognises the slave, with
the slave's output states (0x2112) and its LEDs' brightness (0x2114), and again when the slave sends a new CRC
in TPDO4 - the slave rebuilds the description every few seconds, so a
reloaded configuration reaches the master on its own. The master keeps the
last one it read, for a start while the slave is off. A Black from before
this has no description and works as before.

## A slave Black as a device of the master

**Settings → Remote devices → Scan CAN → Add** lists a slave Black next to
CAN input controllers and adds it with its inputs, named and in the mode the
slave describes (shown in Home Assistant unless the slave has its own
network). By hand, a slave is one device on the master, by its serial:

```yaml
remote_devices:
  - id: salon
    name: Salon Black
    protocol: can
    device_type: boneio_black
    can:
      serial: cc123456
```

- **Actions** reach a slave's output through an entry of `remote_outputs`
  naming it by its own id, from its description - it keeps working when the
  slave's node-id or output numbering changes:

  ```yaml
  remote_outputs:
    - id: salon_hall_light
      name: Hall light
      remote_source: can
      device_id: salon
      output_id: hall_light
  ```

  An ordinary output action targets it (`action: output`, `boneio_output:
  salon_hall_light`), and a cover action a `output_type: cover` entry. The
  action editor lists them with the local outputs and covers. `can_<node-id>`
  as `device_id` stays for entries written with it. A LED
  output takes the light actions too: on with a brightness, set brightness,
  brightness up and down (and their cycles), stepping from the brightness
  the slave last reported.
- **Home Assistant**: a slave without its own network has no way there but
  through the master, which shows its outputs as a device of its own, linked
  to the master's (switch, light or valve as on the slave, its names; a LED
  output is a light with brightness). They
  are unavailable while the slave is silent, and kept - from the description
  read last time - when the master starts without the slave. A slave with
  `own_network: true` shows them itself; the master adds none. The slave's
  inputs added with "Add" are on that device too, unless given an area.
  Topics: `<topic_prefix>/can_output/can_<device>_<output>` (JSON state) and
  `<topic_prefix>/cmd/can_output/can_<device>_<output>/set`.
- **Covers** move through the slave's cover - its timing, positions and
  interlock - never by their relays: a command for a cover's relay is
  refused. Actions take every cover action (open, close, stop, toggles,
  position, tilt); Home Assistant gets a cover entity with position, and
  tilt on a venetian cover (`<topic_prefix>/can_cover/can_<device>_<cover>/state`,
  `/pos`, and the same under `cmd/` for commands). A cover is numbered by its
  open relay's CAN number.

| Frame                  | Direction       | Bytes                                    |
| ---------------------- | --------------- | ---------------------------------------- |
| RPDO1 `0x200 + slave`  | master -> slave | output, 0 off / 1 on / 2 toggle, brightness (LED, 1-255; 0 none), sender |
| RPDO2 `0x300 + slave`  | master -> slave | cover, command, value, sender            |
| TPDO1 `0x180 + slave`  | slave -> all    | output, state, brightness (LED, 0-255) (8 bytes) |
| TPDO2 `0x280 + slave`  | slave -> all    | IN, click or state, sequence, flags      |
| TPDO3 `0x380 + slave`  | slave -> all    | cover, 0 idle / 1 opening / 2 closing, position, tilt (255 none) |
| TPDO4 `0x480 + slave`  | slave -> all    | description CRC (u32)                    |

The cover command is the action's place in stop, open, close, toggle,
toggle open, toggle close, smart toggle, set position, tilt, tilt open, tilt
close (0-10); its value the position, the tilt or smart toggle's "open till".

## Versions

A Black gives its boneIO version (0x100A) and its CAN revision (0x1018:3),
raised when what goes over CAN changes. The master's CAN panel shows another
Black's version, in red when its CAN revision differs - outputs and inputs over
CAN may then not match - and in yellow when only the version does. CAN does
not carry updates: update each Black over the network, both to the same
version.

## Security assumption

**CAN has no authentication.** Anything connected to the bus can send output
commands and can claim to be the master: `master_node_id` stops a mistaken
sender (a second master, a misconfigured node), not an attacker. Treat the CAN
bus as a physically protected segment — wiring inside the cabinet, like the
input wires themselves; whoever can touch it can switch outputs.

A configuration pushed over CAN is refused: it would replace the whole
configuration, credentials included.

## Vendor-ID

Blacks and CAN input controllers use vendor-ID 0 ("no CiA vendor-ID") until
boneIO has one from CiA; the product code tells them apart. Conformance to CiA
301 needs a registered vendor-ID.
