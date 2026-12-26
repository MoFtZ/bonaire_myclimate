# Bonaire MyClimate

[![hacs][hacsbadge]][hacs]

A Home Assistant integration for the Wi-Fi module of Bonaire heating and
cooling systems. It talks to the module over your local network; the Bonaire
cloud is not used.

It is a reverse engineered implementation and is in no way associated with
Bonaire. It comes with no guarantees or warranty. Use at your own risk. The
protocol as far as it is known is in [docs/protocol.md](docs/protocol.md).

## What it does

- One climate entity for the whole system: on/off, heat, cool and fan only,
  the target temperature, heat modes as presets, and fan speed.
- One switch per zone, named after the zones on the unit.
- Whether Home Assistant can reach the unit.
- Only the modes your unit has, detected from its installation.
- Changes made at the wall controller show up within seconds.

Tested on a heat and cool unit with two zones (firmware 1.2.3). Evaporative
cooling is supported from user reports but has not been tried on hardware.

## Requirements

- Home Assistant 2024.4.1 or newer, set to Celsius.
- The Bonaire Wi-Fi module on the same network as Home Assistant; one unit
  per network.
- **The unit allows one local client at a time.** Home Assistant takes it,
  so close any other app connected to the unit.

## Installation

- **HACS:** search for "Bonaire MyClimate", download it and restart Home
  Assistant.
- **By hand:** copy `custom_components/bonaire_myclimate` into your
  `custom_components` directory and restart Home Assistant.

## Setup

Home Assistant usually discovers the unit when its Wi-Fi module joins the
network and offers it under **Settings > Devices & services**. Otherwise:
**Add integration** and search for "Bonaire MyClimate".

The form asks for one thing:

- **IP address**: leave it empty to find the unit automatically, by a
  broadcast on Home Assistant's networks. Give the unit's address if
  automatic finding fails, which happens when the unit's Wi-Fi misses
  broadcasts or the unit is on another subnet or VLAN. Then Home Assistant
  looks only at that address, so give the unit a fixed address in your
  router. If Home Assistant discovered the unit on your network, the field
  is already filled in with the unit's current address: keep it, or clear
  it to find the unit automatically.

Home Assistant then looks for the unit and waits up to 30 seconds for it.
If no unit answers, the form says so; check the points under
[Setup finds no unit](#setup-finds-no-unit) and submit again.

To change the address later, or go back to automatic, select
**Reconfigure** on the integration. Home Assistant reconnects with the new
setting. Reconfigure needs Home Assistant 2024.6 or later; on an older
release, delete the integration and add it again.

## Entities

- `climate.bonaire_myclimate`: the whole system, with the modes, presets and
  fan speeds your unit has.
- `switch.bonaire_myclimate_zone_<n>`: one per zone, named after the zone
  on the unit. A zone renamed on the unit shows after a reload. An
  appliance with a single zone has no switch, unless `Common` is listed
  beside it. `Common` is the whole system rather than a zone: it is always
  on and has no switch, so the other zones can all be off. A switch is
  unavailable while the appliance in use does not serve its zone, or once
  the zone is gone from the unit; delete it then if you no longer need it.
- `binary_sensor.bonaire_myclimate_connectivity`: on while Home Assistant
  can reach the unit (diagnostic). It stays available when everything
  else is not, so it is the one to use in an alert.

The entity IDs are fixed and do not depend on the unit's serial, so a
replaced Wi-Fi module just works.

## Services

### `bonaire_myclimate.set_zones`

Turns on exactly the given zones and turns the others off, as one change.
Use it to change zones from an automation or script: the switches show only
the new zones throughout, and when every new zone is higher-numbered than
every old one, Home Assistant turns the old and new zones on together for a
moment so the fan does not cut out.

```yaml
action: bonaire_myclimate.set_zones
data:
  zones: ["2"]
```

`Common` is not given: it is always on, so `zones: []` turns every other
zone off. On a system without `Common`, at least one zone must stay on.

### `bonaire_myclimate.send_raw_command`

Sends fields to the unit exactly as given, for settings Home Assistant does
not offer. It bypasses every check, so a command the unit ignores is not
reported.

```yaml
action: bonaire_myclimate.send_raw_command
data:
  raw_command:
    system: "on"
    zoneList: "1,2"
```

## Use cases

- Warm the house before you get up, or cool it before you get home.
- Turn the system off when everyone has left.
- Heat or cool only the rooms in use, by switching zones from a schedule.
- Get told when Home Assistant loses the unit, instead of finding out when
  the house is cold.

## Examples

Turn the heating on at 6:30 on weekdays:

```yaml
automation:
  - alias: "Heat before getting up"
    triggers:
      - trigger: time
        at: "06:30:00"
    conditions:
      - condition: time
        weekday: [mon, tue, wed, thu, fri]
    actions:
      - action: climate.set_temperature
        target:
          entity_id: climate.bonaire_myclimate
        data:
          hvac_mode: heat
          temperature: 21
```

Turn the system off when everyone has left:

```yaml
automation:
  - alias: "Off when the house is empty"
    triggers:
      - trigger: numeric_state
        entity_id: zone.home
        below: 1
    actions:
      - action: climate.turn_off
        target:
          entity_id: climate.bonaire_myclimate
```

Get a notification when the unit cannot be reached for ten minutes:

```yaml
automation:
  - alias: "Bonaire unreachable"
    triggers:
      - trigger: state
        entity_id: binary_sensor.bonaire_myclimate_connectivity
        to: "off"
        for: "00:10:00"
    actions:
      - action: notify.notify
        data:
          message: "Home Assistant cannot reach the Bonaire unit."
```

## Data updates

The unit reports its state by itself, so changes made at the wall
controller show within seconds; Home Assistant does not poll. When the
unit has been quiet for 30 seconds, Home Assistant asks it for its state
to check the connection. Each command is confirmed against the unit's
next report. If the unit cannot be reached, Home Assistant tries again
every 10 seconds at first, slowing to once a minute.

## Known limitations

- Only one app can be connected to the unit at a time, so no other app can
  control the unit locally while Home Assistant is connected.
- Celsius only, and one unit per network.
- Turning the system off and on several times in quick succession sends
  each change in turn, so the unit can take a few seconds to settle.
- A zone renamed on the unit shows its new name after a reload.
- Evaporative cooling has not been tested on hardware.

## Removing the integration

1. Go to **Settings > Devices & services > Bonaire MyClimate**, open the
   menu and select **Delete**.
2. If you installed it through HACS, remove it there too; otherwise delete
   `custom_components/bonaire_myclimate`. Restart Home Assistant.

Nothing on the unit needs undoing: once Home Assistant lets go of the
connection, other apps can connect again.

## Troubleshooting

### Setup finds no unit

The unit connects back to Home Assistant, so Home Assistant must be able to
**send UDP to port 10001** (to find the unit: a broadcast, or the unit's
address if you gave one) and **receive TCP connections on port 10003** (the
unit's connection). Firewalls and VLANs between the two must allow this,
and in Docker Home Assistant needs host networking. Broadcasts do not cross
subnets: if the unit is on another one, give its IP address. Also check
that no other app is connected to the unit.

### "Bonaire MyClimate cannot reach the unit"

This notice appears under **Settings > Repairs** once the unit has not
answered for about five minutes. Close any other app connected to the
unit; if that does not help, switch the unit off at the wall for a few
seconds to restart its Wi-Fi module. If you gave the unit's IP address,
check it has not changed, and change it with **Reconfigure** if it has. The
notice clears by itself once the connection has held for about 30 seconds.

### Reporting a problem

Attach the diagnostics: **Settings > Devices & services > Bonaire
MyClimate**, then **Download diagnostics** in the menu. They hold the
unit's state and its last messages, with the serial number and addresses
removed.

### Debug logging

```yaml
logger:
  default: warn
  logs:
    custom_components.bonaire_myclimate: debug
```

<a href="https://www.buymeacoffee.com/bremor" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" height=40px width=144px></a>

[hacs]: https://hacs.xyz
[hacsbadge]: https://img.shields.io/badge/HACS-Default-orange.svg?style=for-the-badge
