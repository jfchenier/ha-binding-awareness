# Binding Awareness

A Home Assistant custom integration that reads **Matter** (and, from Phase 2, **ZHA**)
bindings directly from your devices, keeps a live map of *switch → bound lights*, and
uses it to tell **Adaptive Lighting** when you dim with a bound switch, so AL stops
reverting your brightness.

Bindings stay where they belong: on the devices. This integration is read-only toward
them. When you rebind a switch, the map updates on its own; there is nothing to configure.

## What it does (v0.4)

* **Matter provider**: reads the Binding cluster (`0x001E/0x0000`) on every node and
  expands group bindings through each node's GroupTable (`0x003F/0x0001`). Only HA's
  fabric is considered. A switch's own load endpoint is excluded. Data comes from the
  Matter integration's existing client cache and updates live on attribute changes.
* **ZHA provider**: reads each mains-powered switch's binding table with ZDO
  `Mgmt_Bind_req` (paged, one device every 2 s) and expands group bindings with ZHA's own
  group membership. Bindings to the coordinator are how HA hears presses and are not
  counted as lights. Battery remotes are skipped for now. Tables are re-read on start,
  when a device rejoins, the first time a switch is held in any 5-minute window (catches
  rebinds made in the ZHA UI, which fires no event), periodically, and on demand. A failed
  read keeps the last good table, flagged incomplete.
* **Adaptive Lighting manual control**: when a bound switch is *held* (dimming) or
  *double/triple-tapped*, the lights it's bound to (that are on) are marked as manually
  controlled in the AL instance that manages each of them. By default only **brightness**
  is marked (`manual_control: "brightness"`, AL v1.35+), so AL keeps adapting color. Set
  AL's `take_over_control_mode` to `pause_changed` for that. The option *Attributes to
  mark as manual* can be set to *All* (`manual_control: true`). If AL rejects the
  selective value, the integration logs a warning and falls back to `true`. Plain taps
  never mark. A hold with no release within 10 s is marked anyway.
* **Resume when Adaptive Lighting catches up** (option, on by default): for any light whose
  brightness is overridden in AL (however it was changed), once AL's target brightness
  reaches the level you set, from above or below, the override is released and AL takes
  over again. Example: dimmed in the afternoon and left on; at night, when AL's target
  drops below that level, the light starts following AL down. Lights whose color is also
  overridden keep the color override. Only a change of AL's target releases a light;
  adjusting the light yourself just sets a new level to wait for.
* **Diagnostics**: a `Bound lights` diagnostic sensor on each switch device (attributes:
  `lights`, `groups`, `unresolved_targets`, `press_visibility`, `last_refresh`,
  `complete`), plus a full map and raw tables in the config entry diagnostics download.

Actions:

* `binding_awareness.refresh` (optional `device_id`)
* `binding_awareness.get_bindings` (response only)

## Install

HACS → Custom repositories → add this repo as an *Integration*, install, restart, then
Settings → Devices & services → Add integration → *Binding Awareness*.

## Roadmap

| Phase | Scope |
|---|---|
| 1 | Core, Matter provider, AL feature, diagnostics, config flow |
| 2 | ZHA provider for mains-powered devices (Inovelli Blue) (this release) |
| 3 | Switch LED mirroring |
| 4 | ZHA battery remotes (cached bindings, fallback detection) |

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt matter-python-client
pytest
```

Real binding/group dumps live in `tests/fixtures/`.
