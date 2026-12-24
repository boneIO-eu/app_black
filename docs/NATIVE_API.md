# boneIO Black native API, protocol version 1

The controller's own API for a client that wants the entities of a boneIO Black
controller, its state as it changes, and control of it: the Home Assistant
integration first, and another boneIO Black. It carries the entities that MQTT
discovery announces, with the same ids, and, for another boneIO Black alone,
the inputs, covers and virtual switches hidden from Home Assistant. It obeys a command exactly as the controller
obeys the MQTT command Home Assistant would send. Which entities a client is
told of depends on the kind of its key: see Kinds of key. MQTT keeps working
beside it, unchanged.

The API is served only when the configuration turns it on:

```yaml
native_api:
  enabled: true
```

A controller may need an MQTT broker for its other devices (Zigbee2MQTT,
Shelly, another boneIO Black) and still speak to Home Assistant over this API
alone:

```yaml
mqtt:
  host: 192.168.1.10
  publish_own: false
```

It then stays connected to the broker, follows and commands those devices and
obeys commands sent to it, but publishes nothing of its own: no states, no
events, no discovery, no last will. After the restart that applies it, what
it left retained on the broker is cleared once, so its MQTT entities leave
Home Assistant: pair over this API first. The API carries the same entities,
states and events either way.

The totals of virtual energy sensors are then kept on the controller alone, in
its state file. An app version from before `publish_own` reads them only from
the broker, so going back to one starts these counters from 0 while the switch
is off.

To reset a virtual energy counter, deleting its retained message is not enough,
with the switch on or off. Stop boneIO, delete the sensor's entry under
`virtual_energy` in the state file (the log names it at start: `Loaded state
file from ...`) and the retained message `boneio/<serial>/energy/<id>` if there
is one, then start boneIO again.

Every ```` ```json ```` block in this document is one complete message. The
tests of the controller compare the messages it really sends with these
examples, so the examples are part of the contract. A block labelled after
`json` (```` ```json rotate_key-result ````) is a second example of a type,
such as the answer to one particular message, or under Pairing an HTTP body,
an answer a client refuses, or the code's test vector; the tests check those too.

## Connection

- **Address:** `wss://<controller>:8443/api/native/ws`, the panel's HTTPS port.
  The certificate is the panel's; how a client comes to trust it is under
  Pairing.
- **Credential:** an API key of the kind `integration` (Home Assistant) or
  `controller` (another boneIO Black), made when the client pairs or by an
  administrator, in the upgrade request's header:

  ```text
  Authorization: Bearer boneio_pat_...
  ```

  Only the header counts; a key in the query string is ignored. No other kind
  of key, and no panel login, opens the socket. A key of these two kinds opens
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

## Kinds of key

The API does not offer remote outputs and inputs that mirror a device reached
over MQTT, ESPHome, WLED or Zigbee. A CAN device's entities are offered, with
the source `can`. An `integration` key is for Home
Assistant: it is told of every entity the API offers except those the
configuration hides from Home Assistant.

A `controller` key is for another boneIO Black. It is told only of this
controller's own:

- outputs and output groups,
- covers and cover groups,
- inputs,
- virtual switches,

and of its clock (see Between two controllers).

Inputs, covers, cover groups and virtual switches with `show_in_ha: false` are
among them. A threshold is told as an input, but only when it is shown in Home
Assistant. Left out are entities of Modbus and CAN devices, remote entities,
the alarm panel, updates, buttons, every other entity (settings of outputs,
sensors, irrigation, templates and so on), and a group with a member that is
not this controller's own or that the controller does not know.

This goes for every message about an entity. A `command` for an entity the key
is not told of is answered `unknown_entity`. `devices` holds the controller and
the devices of the entities told; `areas` is always the whole list.

A `controller` key is also told when things happened, so that nothing late runs
on either side: see Between two controllers.

A `controller` key has one permission, `control`: see Permissions. An
administrator makes one by pairing with a code (below) or as an API key,
`POST /api/api-keys` with `"scope": "controller"`. Another boneIO Black pairs
in its panel, under Settings > Connections > Remote devices, with the code this
one shows.

## Between two controllers

A connection that stalls, on Wi-Fi or while a switch restarts, and thaws within
some 20 seconds is not lost: what was sent meanwhile arrives at once. A press
that opens a gate, or a command that starts something, must not be carried out
that late. So what a `controller` key gets and sends has three things more. An
`integration` key gets none of them, and for it `before` is an argument like
any other an entity does not take: ignored.

Every time here is the serving controller's own monotonic clock in whole
milliseconds. It starts anew when that controller restarts and has nothing to
do with the time of day, so the two controllers need no common time. A client
takes the lowest difference between its own monotonic clock at reception and
the time told, on this connection, as the difference of the clocks; a message
whose difference is larger is late by that much. The two clocks drift apart, so
the lowest difference has to be let rise slowly. This controller, as a client,
lets it rise by 1 ms a second. A press or an input's change over 2 seconds late
runs no action on it, nor does any later report of the same hold. Its alarm and
gate covers still hear of it, and a release still ends a hold.

**`at`** says when a message was made: in the `attributes` of every `event`, and
in the `state` object of every `state` message. A `state` that is null stays
null, and the states of a `snapshot` have no `at`. A state that differs only in
`at` is not sent.

```json event-at
{
  "type": "event",
  "entity": "boneio_blk_test01_inputin1",
  "event_type": "long",
  "attributes": {"duration": 1.2, "at": 81000000}
}
```

```json state-at
{
  "type": "state",
  "entity": "boneio_blk_test01_outputout1",
  "state": {"on": true, "at": 81000000},
  "available": true
}
```

**The clock** is one more entity of the `snapshot`, known by `"clock": true`,
with the clock as its value:

```json snapshot-clock
{
  "id": "blk_test01_clock",
  "config_id": null,
  "platform": "sensor",
  "device": "blk_test01",
  "name": "Clock",
  "source": "system",
  "dynamic": false,
  "area": null,
  "commands": [],
  "unit": "ms",
  "clock": true,
  "state": {"value": 81000000},
  "available": true
}
```

Its `state` follows right after the snapshot and then about every 30 seconds,
so the difference stays known while nothing else happens. It has no `at`. A
subscription to only some entities brings the clock only when it names it.

```json state-clock
{
  "type": "state",
  "entity": "blk_test01_clock",
  "state": {"value": 81000000},
  "available": true
}
```

**`before`** in the `args` of any `command`, an integer, says until when the
command counts. Past it, the command is not carried out and is answered
`too_late`, and the clock's `state` follows right behind the answer: a client
whose first messages came late has the difference wrong until then. Without it, or with anything but an integer, the command is carried
out whenever it arrives. A client sends it with what starts something and
leaves it out of what stops or turns off: a late stop is better than none.

```json command-before
{
  "type": "command",
  "id": 8,
  "entity": "boneio_blk_test01_outputout1",
  "command": "turn_on",
  "args": {"before": 81002000}
}
```

```json result-too-late
{
  "type": "result",
  "id": 8,
  "ok": false,
  "error": "too_late"
}
```

A controller that serves no clock entity is from before all this: its client
then takes every message as fresh and sends no `before`.

## Pairing

Pairing is how a client comes to trust the controller and gets its key. It
needs no credential to start, and it is built so that the person's password,
or a key they paste, goes only to the controller the person checked.

### Finding the controller

A controller announces itself on the local network over mDNS as
`_boneio._tcp`, under its serial. The announced port is the panel's, and the
TXT record says:

| Key | |
|---|---|
| `serial` | the hardware serial |
| `name` | the name the owner gave the controller |
| `device_type` | the controller's model variant |
| `board` | the hardware version |
| `proto` | `https` when the panel is served over HTTPS, else `http` |
| `effective_serial` | the serial its topics, entities and devices are named after |
| `api` | `1` when the native API is on; absent when it is off |

A client connects to the announced port when `proto` is `https`. When it is
`http`, that port is the panel's plain one, which refuses the native API with
`https_required`, so the client asks the person for the controller's HTTPS
address. A person may also type the address: the controller's IP address or
its `.local` name. The native API is served over HTTPS only, on the panel's
HTTPS port (8443 unless the owner changed it).

### The steps

A client goes through these steps in this order and skips none. The password,
or a pasted key, is sent only in step 4.

**1. Ask how to trust the controller,** without checking its certificate and
with no credential:

```text
GET https://192.168.1.50:8443/api/native/pairing
```

```json pairing
{
  "trust": "pinned",
  "ca": "-----BEGIN CERTIFICATE-----\nMIIBXTCCAQOgAwIBAgIUErkW/OSCJnkG9wUlUvihUGQ9G0YwCgYIKoZIzj0EAwIw\nJDEiMCAGA1UEAwwZYm9uZUlPIEJsYWNrIGV4YW1wbGUgcm9vdDAeFw0yNjEyMTIw\nNzAwNDlaFw0yNjEyMTMwNzAwNDlaMCQxIjAgBgNVBAMMGWJvbmVJTyBCbGFjayBl\neGFtcGxlIHJvb3QwWTATBgcqhkjOPQIBBggqhkjOPQMBBwNCAAQa1xwXa8O07jb4\neClsAP/Zz+UiDMJckmit9vOYfjT2VJNyxREkpYeMgbuLhF2HPHmwcWGCM/16WQDj\nVH+mOM3eoxMwETAPBgNVHRMBAf8EBTADAQH/MAoGCCqGSM49BAMCA0gAMEUCIFw2\nLtAhaLbuvOTpRiSrMTuREV7TC1APPyIDcMWFXOoqAiEAv9h4JnfOe+GdDuqV2qI0\n4XXuh3GYZ1Kuqlqs7Mn8u50=\n-----END CERTIFICATE-----\n",
  "code": "XP5Z-VM5K-5YOU-6UA6"
}
```

This answer proves nothing on its own. Whoever sits between the client and the
controller can pass the controller's real authority on and stay in the middle,
so it only says what to check next.

**2. Connect again, checked.** With `pinned` trust, first take the one
authority out of `ca` (see Trust below); an answer whose `ca` is not exactly
one certificate authority is a failed pairing. Build a TLS context from that
authority, open a new connection with it, and ask for the pairing details
again. Go on only if this connection is verified and the answer is the same as
the first.

**3. Show the code.** With `pinned` trust, compute the code from the same
authority (see The code below), check that it is the `code` the controller sent, and show it to
the person, who compares it with the code under Settings → Home Assistant in
the controller's panel. With `hostname` trust there is no code: the ordinary
certificate check is the proof.

**4. Only after the person confirms that the codes are the same,** and over
the verified connection, get the key in one of two ways.

*With an administrator's password:* sign in, then make an `integration` key
with the token.

```text
POST https://192.168.1.50:8443/api/login
```

```json login
{
  "username": "admin",
  "password": "..."
}
```

```json login-result
{
  "token": "eyJhbGciOi...",
  "role": "admin",
  "username": "admin"
}
```

```text
POST https://192.168.1.50:8443/api/api-keys
Authorization: Bearer eyJhbGciOi...
```

```json api-keys
{
  "name": "Home Assistant",
  "scope": "integration",
  "days": 365
}
```

```json api-keys-result
{
  "key": {
    "id": "5e0c19a7",
    "name": "Home Assistant",
    "owner": "admin",
    "scope": "integration",
    "created_at": "2026-12-11T10:00:00+00:00",
    "expires_at": "2027-12-11T10:00:00+00:00",
    "last_used": "",
    "last_ip": "",
    "last_agent": "",
    "permissions": {
      "control": true,
      "system": true,
      "areas": true,
      "area_names": true,
      "names": true
    }
  },
  "secret": "boneio_pat_..."
}
```

The account has to be an administrator's. Making a key wants a password typed
in the last 10 minutes, which a token just issued is; an older token gets 403
`reauth_required`. The secret is in this answer only. The client then forgets
the password and the token: there is no route to sign out, and the token
expires by itself after 30 days.

*With a key the person pastes:* the person makes an `integration` key in the
panel (Settings → Access → User accounts) and pastes its secret. The client
checks it by opening the socket.

**5. Keep the authority and the key,** and connect to
`wss://<controller>:8443/api/native/ws` with the same TLS context and the key
in the `Authorization` header.

### Pairing with a code

The way that asks no password of the client. An administrator, in the panel
(Settings → Home Assistant → Pair Home Assistant), asks the controller for a
pairing code and pastes it into the client. The code replaces steps 3 and 4:
the person compares nothing and types no password, and the client still
learns whether it talks to the controller.

```text
POST https://192.168.1.50:8443/api/native/pairing-code
Authorization: Bearer eyJhbGciOi...
```

The body is optional and says which kind of key the code makes: `integration`,
the default, or `controller`.

```json pairing-code-request
{
  "scope": "controller"
}
```

Another value is refused with 422, and the code held until then stays. The
answer, here to a request without a body:

```json pairing-code
{
  "code": "HA-04106-1050r-3gg28a",
  "expires_at": "2026-12-14T10:10:00+00:00"
}
```

A code for a `controller` key starts with `BB-` instead of `HA-`, so a client
can refuse a code meant for the other kind before it sends anything. The kind
is the one the code was issued for: the client cannot choose it.

Only an administrator's token asks (and, like making a key, one issued in the
last 10 minutes). The code is 80 random bits written in Crockford's base32
(`0123456789abcdefghjkmnpqrstvwxyz`, the 10 bytes as one big-endian number, 5
bits a character, the 16 characters grouped 5-5-6 after the prefix). It looks nothing
like the comparison code. It is valid for 10 minutes and works once, one is
held at a time (a new one voids the old), and it lives in the controller's
memory only: a restart loses it. A client takes it with case, spaces, dashes
and the prefix ignored (one that tells the kinds apart reads the prefix first,
then drops it), `i` and `l` read as `1`, `o` as `0`; anything
else, or another length than 16 characters, is not a code and nothing is sent.

With `R` the code's 10 bytes, `K = HMAC-SHA256(R, "boneio-pair-v1 key")` and
`B = trust ‖ 0x00 ‖ CA_DER` (`CA_DER` is the DER of the authority from step 1,
empty for `hostname`), the client, over a connection checked against that
authority (for `hostname`, against the system's), sends one request:

```text
POST https://192.168.1.50:8443/api/native/pair
```

```json pair
{
  "client_nonce": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
  "name": "Home Assistant",
  "answer": "ecYtedkb-yvjAnHvp2NfdkTKhU1texXgHNbjYE9hcmQ"
}
```

`client_nonce` is 32 random bytes and `answer = HMAC-SHA256(K, "client" ‖ B ‖
client_nonce)`; bytes are base64url without padding. `name` is up to 64
characters, no control characters. The request needs no login and goes over
HTTPS only. The controller computes `answer` for its own authority and
compares it in constant time. If it matches, the code is used up, a key of the
code's kind, of 365 days and named `name`, is made for the administrator who
issued the code, and the answer is that of `POST /api/api-keys` plus a
`proof`. For an `integration` key:

```json pair-result
{
  "key": {
    "id": "5e0c19a7",
    "name": "Home Assistant",
    "owner": "admin",
    "scope": "integration",
    "created_at": "2026-12-14T10:00:00+00:00",
    "expires_at": "2027-12-14T10:00:00+00:00",
    "last_used": "",
    "last_ip": "",
    "last_agent": "",
    "permissions": {
      "control": true,
      "system": true,
      "areas": true,
      "area_names": true,
      "names": true
    }
  },
  "secret": "bk_example_secret",
  "proof": "7sj6zida4zwsZnIl3mWk5viKEEtk69ml6u39-rxjlvg"
}
```

`proof = HMAC-SHA256(K, "controller" ‖ B ‖ client_nonce ‖
SHA256(secret))`. The client keeps the key only if the `proof` is what it
computes itself (constant-time comparison); otherwise whoever answered did not
know the code, and the key is dropped. For this example the code is
`HA-04106-1050r-3gg28a` and `CA_DER` is `3003020101` (the nonce is the bytes
0 to 31); with `hostname` trust and an empty `CA_DER`, `answer` is
`L8T0C-7XCWTqPeSNE8EFD0FRZz0sZ3hEp_evbhmcbGc` and `proof`
`r1Q9pH6VNumRLFeGD0pNdXah95GF-e3zpTlMeKUvf9s`.

| Status | `code` | When |
|---|---|---|
| 401 | `wrong_code` | `answer` does not match for this controller's authority; nothing was made and the code stays valid |
| 403 | `https_required` | not over HTTPS |
| 404 | | the native API is off |
| 409 | `no_pairing_code` | no code is held, or it expired |
| 422 | `invalid_request` | a body of the wrong shape, or a `name` too long or with control characters (never echoed) |
| 429 | `rate_limited` | too many wrong answers from this address; `Retry-After` says when |

**The attack this prevents.** In step 1 the connection is not yet checked, so
someone on the way can answer with an authority of their own and stay in the
middle. The client then sends an `answer` computed for *their* authority;
passed on to the real controller it does not match, as the controller
computes it for its own. They cannot make a `proof` without the code, so they
cannot pose as the controller to the client either. All the person in the
middle gets is the `answer`, which is why the code has **80 bits**: it can be
guessed offline from one `answer`, and in 10 minutes 80 bits are out of reach
(a short PIN would need a password-authenticated key exchange, and this is
not one). Someone not on the way gets nothing to guess: the code is never in
an answer. There is no counter that burns a code after some wrong answers,
as anybody on the network could then keep pairing from ever succeeding;
wrong answers only slow the address down (10 in 5 minutes).

**`hostname` trust.** The certificate is then one the owner installed and a
public authority vouches for, and no authority can be put in its place
without breaking the public PKI. The code there authenticates mainly the
client: it is the administrator's consent to this client.

### Trust

`trust` says how a client checks the controller's certificate from then on:

- **`pinned`:** the controller vouches for itself with its own certificate
  authority, given in `ca` as PEM. The client takes `ca` only if it is exactly
  one PEM certificate, with nothing but white space around it, and that
  certificate is a certificate authority (its basic constraints say CA);
  anything else is a failed pairing. Both the code and the TLS context are
  built from that one certificate's DER encoding (`cadata=der` in Python's
  `ssl`): a TLS context trusts every certificate it is given while the code
  names only one, so a second certificate in `ca` would be trusted without
  the person ever comparing it. The client trusts that authority and no
  other, does not check the host name, and connects by the IP address or
  `.local` name it paired with. Not by the cloud name (`*.black.boneio.app`)
  of a controller registered in the cloud: that name is served with another
  certificate.
- **`hostname`:** the controller serves a certificate the owner installed, and
  is not registered in the cloud. The client checks it as any other, against
  the system's authorities and by name; `ca` and `code` are null.

### The code

The code is the first 10 bytes (80 bits) of the SHA-256 fingerprint of the
authority's certificate, its DER encoding, in base32 (RFC 4648, upper case,
no padding), in four groups of four joined by `-`. Fewer bits would let an
attacker search for an authority of their own with the same code. For the
authority in the `pairing` example above:

```json comparison-code
{
  "sha256": "bbfb9ab3aaee1d4f501e2b7cbc23f5375fc0731a648dafbfabd9aa98513ceb98",
  "code": "XP5Z-VM5K-5YOU-6UA6"
}
```

The code is computed from the one certificate the client took out of `ca`,
never from `ca` as text. The controller never sends more than one
certificate, so an answer like this one, where someone in the middle put an
authority of their own after the controller's, is refused: read as one
certificate it shows the controller's code, while a TLS context built from it
would also trust the second authority.

```json pairing-two-authorities
{
  "trust": "pinned",
  "ca": "-----BEGIN CERTIFICATE-----\nMIIBXTCCAQOgAwIBAgIUErkW/OSCJnkG9wUlUvihUGQ9G0YwCgYIKoZIzj0EAwIw\nJDEiMCAGA1UEAwwZYm9uZUlPIEJsYWNrIGV4YW1wbGUgcm9vdDAeFw0yNjEyMTIw\nNzAwNDlaFw0yNjEyMTMwNzAwNDlaMCQxIjAgBgNVBAMMGWJvbmVJTyBCbGFjayBl\neGFtcGxlIHJvb3QwWTATBgcqhkjOPQIBBggqhkjOPQMBBwNCAAQa1xwXa8O07jb4\neClsAP/Zz+UiDMJckmit9vOYfjT2VJNyxREkpYeMgbuLhF2HPHmwcWGCM/16WQDj\nVH+mOM3eoxMwETAPBgNVHRMBAf8EBTADAQH/MAoGCCqGSM49BAMCA0gAMEUCIFw2\nLtAhaLbuvOTpRiSrMTuREV7TC1APPyIDcMWFXOoqAiEAv9h4JnfOe+GdDuqV2qI0\n4XXuh3GYZ1Kuqlqs7Mn8u50=\n-----END CERTIFICATE-----\n-----BEGIN CERTIFICATE-----\nMIIBVDCB+6ADAgECAhRK6Gmnkmm+n4W/jUkwF2k8hqkMdDAKBggqhkjOPQQDAjAg\nMR4wHAYDVQQDDBVJbnRydWRlciBleGFtcGxlIHJvb3QwHhcNMjYxMjEyMDcwMDQ5\nWhcNMjYxMjEzMDcwMDQ5WjAgMR4wHAYDVQQDDBVJbnRydWRlciBleGFtcGxlIHJv\nb3QwWTATBgcqhkjOPQIBBggqhkjOPQMBBwNCAASWXVQIlxlPkQrL1dQTMhGOp+6i\niI/7ei8mUbx7cAWtDfeEzwMX/kkr7X4ZXimIOnz19hCXY4grGPX8nQAIq30voxMw\nETAPBgNVHRMBAf8EBTADAQH/MAoGCCqGSM49BAMCA0gAMEUCID3Yq67XKWqEzgqS\nI0Rbsv5AB2+TXRK9UrzFQ4gunzMjAiEA9A2xLfB3gx0tGSnRPeogJvOsvqfkkaxk\nhGlgKWiTlyY=\n-----END CERTIFICATE-----\n",
  "code": "XP5Z-VM5K-5YOU-6UA6"
}
```

### When the authority changes

The controller makes a new authority when its host name changes or its system
is installed afresh, and the trust becomes `hostname` when the owner installs
a certificate (on a controller not registered in the cloud). A paired client then no longer connects: the certificate does
not check against what it kept. It shows the person the old code and the new
one and sends nothing, neither password nor key, until the person pairs it
again.

### Errors

`GET /api/native/pairing` answers an error with the body `{"detail": "...", "code": "..."}`:

| Status | `code` | When |
|---|---|---|
| 403 | `https_required` | the request did not come over HTTPS, as for the socket (see Connection) |
| 404 | | the native API is off; it comes on at the restart after the owner turns it on (body `{"detail": "Not Found"}`) |
| 503 | `ca_not_ready` | the controller has no authority yet, as just after its first start; ask again in a minute |

`POST /api/login` answers 401 for a wrong user name or password, and 429 with
`Retry-After` after too many attempts. `POST /api/api-keys` answers 403
`reauth_required` for a token not issued just now, and 422 for a name or
lifetime it does not take.

## Keeping the key

A key made in pairing lasts a year: its `expires_at` says
until when. A client renews it over the socket with `rotate_key`, with no
password, well before then, for example once fewer than 30 days are left. The
new key lasts as long as the old one did. The old key keeps working until the
new one is first used, so a client stores the new key first and then connects
again with it; a client that lost the answer renews again. `rotate_key` below
has the messages.

A key stops working when it is revoked (in the panel, under Settings → Home
Assistant or among the API keys), when it expires, or when the account that
made it is deleted or is no longer an administrator. An open socket on it
closes with 4001 within 5 seconds, and every HTTP request with it is refused
with 401 at once. The client then pairs again.

## Versioning

`hello.version` is the version the server speaks, `hello.min_version` the
oldest it still serves. The client says which version it speaks in
`subscribe.version`. A version outside `[min_version, version]`, or none,
closes the socket with 4010.

`hello.accepts` lists the client messages this server takes beyond those
every server of version 1 takes: today only `client_areas`. A server that
sends no `accepts` takes none of them, and closes the socket with 1003 on one,
as on any type it does not know; so a client sends such a message only when
its name is in `accepts`.

Adding a field or a message does not change the version. Removing one, or
changing what one means, raises it. The server serves the current version and
the one before it.

## Server messages

### `hello`

The first message on every connection, sent unasked. `serial` is the
controller's effective serial, the one every id below is made from (see
Identity). `ready` is false while the controller is still starting.
`permissions` is what the administrator lets the key this connection was opened
with do: see Permissions. `accepts` names the client messages this server
takes that not every server does: see Versioning. A controller from before permissions sends no
`permissions`; a client then takes it
as `control`, `alarm`, `system`, `areas` and `area_names` allowed and `names` not.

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
  "ready": true,
  "permissions": {
    "control": true,
    "alarm": true,
    "system": true,
    "areas": true,
    "area_names": true,
    "names": false
  },
  "accepts": ["client_areas"]
}
```

### `snapshot`

The answer to every `subscribe`, and always the first message after it: every
area, and every entity the key is told of (see Kinds of key) with their
devices, each entity with its `state` and `available`. With an `entities`
filter only those entities come, with their devices and the devices those
belong to.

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
      "config_id": "c2",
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
      "config_id": "led1",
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
(see Platforms). The optional `cause` says what started the change (see Cause).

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
input hidden from Home Assistant has no entity and sends no events for an
`integration` key; a `controller` key has both.
When the press started changes of state, the optional `seq` is the `seq` of
their `cause` (see Cause).

```json
{
  "type": "event",
  "entity": "boneio_blk_test01_inputin1",
  "event_type": "long",
  "attributes": {"duration": 1.2}
}
```

### Cause

A `state` message may carry `cause`, an object saying what started the change;
an `event` message may carry `seq`. Both are optional and sit at the top level
of the message. A client that does not know them ignores them, as it ignores
any unknown field: adding them does not change the protocol version.

```json state-caused
{
  "type": "state",
  "entity": "boneio_blk_test01_outputout1",
  "state": {"on": true},
  "available": true,
  "cause": {"kind": "input", "seq": 17, "id": "in1", "name": "Kitchen button", "event_type": "single"}
}
```

```json event-caused
{
  "type": "event",
  "entity": "boneio_blk_test01_inputin1",
  "event_type": "single",
  "attributes": {},
  "seq": 17
}
```

`cause.kind` says who started the change; the other fields depend on it. A
client skips a `kind` it does not know and fields it does not know.

| `kind` | When | Extra fields |
|---|---|---|
| `input` | Actions and templates of an input (local, remote or over CAN) | `id` (the input's id), `name` (its name, when it has one), `event_type` (the kind of press) |
| `api` | A command of this API | none |
| `mqtt` | A command from the broker for an entity of the controller | none |
| `panel` | The web panel (outputs, groups, covers, virtual switches, "test action") | none |
| `schedule` | A schedule | `id` and `name` of the entry, when it has them |
| `timer` | An output switching itself off or on after a time (`momentary_*`) | none |
| `interlock` | A forced switch-off by an interlock | none |
| `mcp` | An MCP tool that switches something (`boneio_identify_output`) | none |

`seq` is an integer from 1, rising within one run of the controller: one for
each thing that started a change. Every `state` message of one chain has the
same `seq`, and it starts again from 1 after the controller restarts. An
`event` has `seq` only when it was sent inside a cause of the kind `input`, so
a button's event and the states it caused share a number. The event is always
sent before those states.
Several `event` messages of one hold may carry the same `seq` (modes that
publish every long-press report): a client treats a `seq` it already knows as
the same press.

An irrigation cycle's zone changes carry the cause of what started (or
resumed) the cycle. What a timer of the alarm fires later (the alarm after
an entry delay, the automatic disarm) carries no cause; a zone that triggers the alarm at once
carries its input, and with an entry delay only the pending state does.

The cause is not part of the state: a `snapshot` never has it, it is not
compared when deciding whether a state changed, and a state that did not
change sends nothing, so no cause either. A state that was announced again
without a new change, or that nothing started, has no `cause`.

### `entity_added`, `entity_updated`

An entity was announced, or its description changed (name, area, options and
so on). `entity_added` also comes when an entity the key was not told of
becomes one it is, such as one that is no longer hidden from Home Assistant.
The entity's state follows in a `state` message of its own.

```json
{
  "type": "entity_added",
  "entity": {
    "id": "boneio_blk_test01_outputout1",
    "config_id": "out1",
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
    "config_id": "out1",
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

An entity stayed gone for the quiet period (see Removal). It also comes, at
once, when the key is no longer told of an entity that is still there: one
now hidden from Home Assistant, or for a `controller` key a group that got a
member that is not this controller's own.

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

### `permissions`

What the key may do changed: the administrator saved its permissions. Always the
whole set, as in `hello`, and sent to the connections opened with that key,
subscribed or not, and to no other. A client that sees a field turn off stops sending what it
needs; one it sends anyway is answered `not_permitted`.

```json
{
  "type": "permissions",
  "permissions": {
    "control": true,
    "alarm": true,
    "system": true,
    "areas": true,
    "area_names": true,
    "names": true
  }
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

The answer to a `command`, `rotate_key`, `set_area`, `rename_area` or `rename`, with its `id`. For a command,
`ok: true` means the command was accepted and passed on to the controller, not
that it had an effect: the effect arrives as a `state`. A command the
controller then turns down still answers `ok: true` and changes nothing, such
as an alarm command with a wrong code: the alarm panel's state does not move.
So a client reads the outcome from the state, never from `ok`. On failure `ok`
is false and `error` holds one of the codes in Errors.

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
always. Without `entities` the client gets everything its key is told of. A later `subscribe`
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
command (see Platforms) and may be left out when it takes none; another
controller may add `before` (see Between two controllers). Commands work
before `subscribe` too. A connection has one command in progress at a time:
the next message is read when the `result` is out. The `result` says the
command was passed on, not that it had an effect (see `result`).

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

`null` takes the device out of its area. An input out of its area is on the
controller, so its own device is gone. There is no message for that in this
version: its entities come as `entity_updated` naming the controller's device,
and the old device is missing from the next `snapshot`. So through this API an
input can lose its device of its own, but never gain one.

Saving works as a save from the panel does. The controller backs up its
configuration first, unless it did so in the last 15 minutes. It then rewrites
only the section holding the device's entry (and `areas` for a new area), in
the file that section is kept in, an `!include`d one included. Comments inside
that section are not kept; the rest of the file stays as it was.

### `rename_area`

Gives an area another name. `area_name` is its name now, compared as in
`set_area`; `new_name` is the new one. The area keeps its id, so every device
and entity in it stays there and names it as before; the new name comes in an
`areas`.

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
answers `ok: true`. The new name is saved as `set_area` saves, in `areas`.

### `rename`

Gives a device of this controller another name. `device` is a device id from
the `snapshot`, of the kind `set_area` takes; `name` is the new name, 1 to 100
characters once its leading and trailing spaces are taken off, with no control
characters or line breaks. `id` is the client's own, as in `command`.

```json
{
  "type": "rename",
  "id": 11,
  "device": "blk_test01_output_out1",
  "name": "Reading lamp"
}
```

Only a client that saw `hello.permissions.names` true may send it: a controller
from before this message closes the connection with 1003 on a type it does not
know. The administrator may turn `names` off in the panel; off, the answer is
`not_permitted`. A device of a CAN slave, a Modbus device or anything else
`set_area` cannot move is `name_not_supported`: its name belongs to whoever owns
it.

The name is saved in the configuration entry of the device, the section is
reloaded and the panel shows it at once; the device and its entities then come
again as `entity_updated` and `device_updated`, and the name goes to MQTT
discovery as well. The entry's `id` does not change: an output given no `id`
in the configuration gets its id from its name, so the controller writes that
id into the entry before it changes the name, and every id in this document,
the entities' and devices', stays. Asking for the name the device has saves
nothing and answers `ok: true`. Saving works as for `set_area`, with its backup
and its `!include` handling.

### `client_areas`

The client's own areas, by name: for Home Assistant, every area of its area
registry. The controller does not take them on its own; it offers the ones it
does not have yet in its panel, where an administrator may add them to the
configuration. Sent only to a server whose `hello.accepts` names it.

```json
{
  "type": "client_areas",
  "areas": ["Salon", "Kuchnia", "Pokój dziecka"]
}
```

Always the whole list, in the client's order; it replaces the one sent before
on this connection, and it is forgotten when the connection closes. A client
sends it after connecting, before or after `subscribe`, and again whenever its
areas change. There is no `id` and no `result`: nothing is written. Names are
taken as `set_area` takes them: one that cannot name an area is left out, and
of names that compare equal only the first is kept, up to 1000 names. An
`areas` that is not a list of strings closes the socket with 1003.

The panel offers these areas only while the key the connection was opened
with has `areas` on, by its permissions at that moment.

## Permissions

Permissions are per key. The administrator sets an `integration` key's in the panel
(Settings → Access → API keys → Permissions, or the Home Assistant page for the
clients paired with a code), and any key's with
`PUT /api/api-keys/<id>/permissions`, with the password; the key's own are announced in
`hello.permissions` and in `permissions`. A key made without a choice has the
defaults shown below; one made before permissions existed has them too, but
with `names` off, as it had then. A key
renewed with `rotate_key` keeps them. No key can change its own or another's:
there is no message for it.

| Field | Default | Allows |
|---|---|---|
| `control` | on | `command` on every platform but `alarm_control_panel`, `update` and `button`: switches, lights, covers, numbers, selections (Modbus's too) |
| `alarm` | on | `command` on an `alarm_control_panel`: arming, disarming, triggering |
| `system` | on | `command` on an `update` or a `button` entity, so an irrigation or Modbus button too |
| `areas` | on | `set_area`; and the panel offering the areas of `client_areas` for import |
| `area_names` | on | `rename_area` |
| `names` | on | `rename` |

The table is an `integration` key's. A `controller` key has `control` alone,
and its `hello.permissions` and `permissions` hold only that field: `set_area`,
`rename_area` and `rename` are answered `not_permitted`.

A request the key's permissions do not allow is answered `not_permitted` and
changes nothing: nothing is delivered, written or backed up. Permissions only
narrow what the key's scope allows. MQTT does not pass through them: Home
Assistant over MQTT discovery acts as before, and the broker's accounts govern
it.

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
| `config_id` | string or null | the id of what it was made from: its entry in the configuration, or the Modbus entity. Not unique: an output and its duration share one |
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
entity does not have does not bound it; a position, a tilt or a slat step must
be a whole number. A mode, an option or a value outside what the entity lists is refused
with `invalid_args`.

| Platform | Entity fields | `state` | Commands (`args`) |
|---|---|---|---|
| `switch` | `members` (a group: ids of its members) | `{on: bool\|null}` | `turn_on`, `turn_off`; `toggle` on an output, a group, a virtual switch and an output of a CAN device |
| `light` | `brightness: bool` (dimmable), `members` (a group) | `{on: bool\|null, brightness: 0-255\|null}`, `brightness` when dimmable | `turn_on {brightness?: 0-255}` (0 turns it off; brightness on a light that is not dimmable is `invalid_args`), `turn_off`; `toggle` as `switch` |
| `cover` | `position: bool`, `tilt: bool` | `{state: "open"\|"closed"\|"opening"\|"closing"\|"stop"\|null, position: 0-100\|null, tilt: 0-100\|null}`, `position` and `tilt` when it has them | `open`, `close`, `stop`; `set_position {position: 0-100}` with `position`; `set_tilt {tilt: 0-100}` with `tilt`. A cover of this controller or of a CAN device also: `toggle`, `toggle_open`, `toggle_close`, and with `tilt` `tilt_open`, `tilt_close`, `tilt_step_open`, `tilt_step_close`; these two take `{step?: 1-100}`, the percent the slats turn, 10 without it. A gate: `open`, `close`, `stop` only |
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
| `alarm_control_panel` | `supported_features: [string]`, `code_required: bool`, `code_arm_required: bool`, `code_disarm_required: bool` | `{state: string\|null}` | `arm_home`, `arm_away`, `arm_night`, `trigger` (as `supported_features` says), `disarm`; each `{code?: string}`. The panel's code itself is never sent; a wrong code changes nothing, the `result` is still `ok: true` and the state does not move |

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
30 seconds; announced again within that time, it was never removed. An entity
that is still there but that a kind of key is no longer told of (see
`entity_removed`) is removed for that kind at once.

A client removes an entity from its own registry only when the entity is not
`dynamic`, and only after `ready`. A `dynamic` entity that is gone is simply
missing from the next `snapshot` and stays unavailable on the client, for the
user to remove.

## Errors

`result.error`:

| Code | |
|---|---|
| `unknown_entity` | no entity with that id that the key is told of |
| `unsupported_command` | the entity does not obey that command |
| `invalid_args` | `args` missing, of the wrong type, or out of range; an area name missing or not one a name can be (`set_area`, `rename_area`); a device name missing or not one a name can be (`rename`) |
| `not_permitted` | the key's permissions do not allow it, see Permissions (`command`, `set_area`, `rename_area`, `rename`) |
| `too_late` | the command's `before` is over, see Between two controllers (`command`) |
| `unknown_device` | no device with that id (`set_area`, `rename`) |
| `area_not_supported` | that device cannot be put in an area this way (`set_area`) |
| `name_not_supported` | the name of that device cannot be changed this way (`rename`) |
| `unknown_area` | no area of that name (`rename_area`) |
| `area_name_taken` | another area has that name already (`rename_area`) |
| `rate_limited` | the key made too many requests; try again later (`rotate_key`, `set_area`, `rename_area`, `rename`) |
| `internal` | the controller failed to pass it on, or to save or make the change; its log says why |

Close codes:

| Code | |
|---|---|
| 1001 | the controller is restarting or stopping |
| 1003 | a binary frame, or a message that is not JSON, not an object, or of an unknown `type`; a `command`, `rotate_key`, `set_area`, `rename_area` or `rename` whose `id` is missing or neither an integer nor a string, a `command` whose `entity` or `command` is not a string, or a `set_area` or `rename` whose `device` is not a string; a `subscribe` whose `entities` is not a list of strings; a `client_areas` whose `areas` is not a list of strings |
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
  announced again; those that changed come as `entity_updated`, and one that is
  gone is removed only after the quiet period. One that the reload hides from a
  kind of key is removed for it at once (see Removal).
- **Restarting the controller** closes the socket with 1001, or the TCP
  connection simply drops. The client connects again and gets a fresh `hello`.
