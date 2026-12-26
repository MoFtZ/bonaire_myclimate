# Architecture

Two layers. The **protocol package**,
`custom_components/bonaire_myclimate/myclimate`, talks to the unit and knows
nothing about Home Assistant: it imports nothing from it, and its tests run
on the standard library alone. The **Home Assistant layer** (the other
modules in `custom_components/bonaire_myclimate`) turns its state into
entities and its methods into services. The wire format and what the unit
does are in [protocol.md](protocol.md).

## Who owns what

| Class or module | Owns |
|---|---|
| `MyClimateClient` | The facade callers use. Builds the pieces below and publishes one immutable `MyClimateState` through a callback. Keeps the last messages, the serial and addresses masked (`records`). |
| `Session` | The TCP server on port 10003, discovery, the handshake, the keep-alive, and the connection state (`connected`, `reconnect_failures`, `failing_since`, `session_started`). |
| `Channel` | Requests on the live session: one in flight (callers take turns), paired with the next reply of its kind. The session opens it after the handshake and closes it when the session ends; a request with no reply in time ends the session. |
| `CommandQueue` | Which command runs next: merging, the merge window, the zone bridge, verification, deadlines, and the `pending` fields of commands not yet finished. |
| `commands` | Builds and validates the fields of a command (pure functions). |
| `messages`, `models` | Builds requests and parses the unit's messages. |
| `BonaireCoordinator` | The client's state as Home Assistant data (`BonaireData`, with the pending fields applied), and availability after repeated failures. |
| Entities | Show `BonaireData` and build commands through `commands`; they hold no connection state. |

`Session` owns connection state, `CommandQueue` owns command state, and
neither reads the other's: the queue sees the session only through the
channel and the latest zone info.

## Connection life cycle

1. **Discovery.** The session sends a UDP discovery request on port 10001
   to each target the caller gives. The Home Assistant layer gives one per
   network, to its broadcast address, or, when the entry has the unit's
   address (`host`), only that address: never both.
2. **Connect back.** The unit connects to the TCP server on port 10003. Any
   address is accepted only while discovering; otherwise only the unit's.
3. **Handshake.** The unit's discovery reply, then the installation and the
   zone info. The channel opens and the state is published as connected.
4. **Live.** Pushes and replies update the state; commands go through the
   queue.
5. **Keep-alive.** The unit stops serving a session left without requests
   for about four minutes, and never closes it itself. So once 30 s have
   passed since the last request ended, the session asks for zone info. A request with no
   reply in time, a reset or a closed connection ends the session as lost,
   and reconnecting starts at once.
6. **Stable.** A session counts as good once it has lasted 30 s, and only
   then are earlier failures forgotten. One lost sooner counts as a failed
   reconnect, so a unit that keeps dropping the session shows as failing.
7. **Backoff.** Each failed attempt counts. Attempts start at most every
   10 s for the first two minutes, then every 30 s, then every 60 s.
   After three failures in a row the entities become unavailable; they
   come back once a session is stable.
8. **Stop.** The session ends with a delete; the unit closes the
   connection about 2.4 s later. The config flow's connection test waits
   for that close, at most 3 s, so the entry's setup right after finds the
   unit free.

The values are in `Timings`, and the Home Assistant layer's own in the
coordinator's `Thresholds`; tests scale both down.

## Rules not to break

- **One request at a time** on a connection. The unit's replies carry no
  request id, so the channel pairs a reply with the one request in flight.
  A request that gets no reply ends its session, and replies count only on
  their own connection, so no late reply needs to be skipped.
- **The keep-alive never comes between a command's requests.** It takes its
  turn on the channel like any request, and is due only 30 s after the
  last request ended.
- **Verification happens after the ack.** A command is confirmed by the zone
  info requested after the ack, never by a push, which may carry the state
  from before it. A field still at its old value was not applied; a third
  value means it was changed elsewhere, which counts as done.
- **A lost session is not a failed command.** A command whose session ends
  before its answer, also because it got none, goes out again on the next
  session, within its 30 s deadline. After three tries that went out
  unanswered it fails, so a command the unit ignores cannot churn sessions;
  a send that finds the session down is no try.
- **Commands sent together go out together.** A setting reaching an idle
  queue waits 0.2 s, and one waiting for its turn absorbs newer ones (later
  values win), so a scene or a burst of clicks is one post. Turning the
  system off, a raw command and a refresh never wait. A setting whose
  fields all match the latest zone info is not sent.
- **A context change is never merged with settings meant for the previous
  context.** Nothing merges with turning the system off, in either
  direction: settings meant for while it is on go out while it is on. A
  type switch does not absorb a waiting mode or set point it does not set
  itself: those belong to the old type (the unit keeps them per type), so
  they go first. Zones are shared by all types, so a zone change may merge
  into a switch, and settings sent after a switch may too.
- **Zones that swap entirely go through the union first** (both sets on,
  then the new one) when they go from lower-numbered zones to higher ones:
  the direction in which the unit turns the fan off. Zone ids that are not
  numbers always go through the union, to be safe.
- **Pending fields are shown until the command finishes**, so controls do
  not bounce back while it runs. A field changed elsewhere meanwhile stops
  being pending, so a change at the wall is never hidden.
  `ZoneInfo.with_fields` shows them over the reported zone info. During a
  type switch it shows no mode or set point the switch does not set, as
  the new type's own are unknown until the unit reports them, and keeps
  the zones as reported, which hold for every type, so a zone switch acts
  on what is shown.
- **The protocol package imports nothing from Home Assistant.**
