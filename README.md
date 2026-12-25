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
**Add integration**, search for "Bonaire MyClimate" and submit.

Home Assistant then looks for the unit and waits up to 30 seconds for it.
If no unit answers, the form says so; check the points under
[Setup finds no unit](#setup-finds-no-unit) and submit again.

## Entities

- `climate.bonaire_myclimate`: the whole system, with the modes, presets and
  fan speeds your unit has.
- `switch.bonaire_myclimate_zone_<n>`: one per zone, named after the zone
  on the unit. A zone renamed on the unit shows after a reload. An
  appliance with a single zone has no switch. A switch is unavailable
  while the appliance in use does not serve its zone, or once the zone is
  gone from the unit; delete it then if you no longer need it.
- `binary_sensor.bonaire_myclimate_connectivity`: on while Home Assistant
  can reach the unit (diagnostic). It stays available when everything
  else is not, so it is the one to use in an alert.

The entity IDs are fixed and do not depend on the unit's serial, so a
replaced Wi-Fi module just works.

## Services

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

## Troubleshooting

### Setup finds no unit

The unit connects back to Home Assistant, so Home Assistant must be able to
**send UDP broadcasts to port 10001** (to find the unit) and **receive TCP
connections on port 10003** (the unit's connection). Firewalls and VLANs
between the two must allow this, and in Docker Home Assistant needs host
networking. Also check that no other app is connected to the unit.

### "Bonaire MyClimate cannot reach the unit"

This notice appears under **Settings > Repairs** once the unit has not
answered for about five minutes. Close any other app connected to the
unit; if that does not help, switch the unit off at the wall for a few
seconds to restart its Wi-Fi module. The notice clears by itself once the
connection has held for about 30 seconds.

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
