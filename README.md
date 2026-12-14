# Binding Awareness

A Home Assistant custom integration that reads **Matter** (and, from Phase 2, **ZHA**)
bindings directly from your devices, keeps a live map of *switch → bound lights*, and
uses it to tell **Adaptive Lighting** when you dim with a bound switch, so AL stops
reverting your brightness.

Bindings stay where they belong: on the devices. This integration is read-only toward
them. When you rebind a switch, the map updates on its own; there is nothing to configure.

## What it does (v0.1, Phase 1)

* **Matter provider**: reads the Binding cluster (`0x001E/0x0000`) on every node and
  expands group bindings through each node's GroupTable (`0x003F/0x0001`). Only HA's
  fabric is considered. A switch's own load endpoint is excluded. Data comes from the
  Matter integration's existing client cache and updates live on attribute changes.
* **Adaptive Lighting manual control**: when a bound switch is *held* (dimming) or
  *double/triple-tapped*, the lights it's bound to (that are on) are marked
  `manual_control: true` in the AL instance that manages each of them. Plain taps never
  mark. A hold with no release within 10 s is marked anyway.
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
| 1 | Core, Matter provider, AL feature, diagnostics, config flow (this release) |
| 2 | ZHA provider for mains-powered devices (Inovelli Blue) |
| 3 | Switch LED mirroring |
| 4 | ZHA battery remotes (cached bindings, fallback detection) |

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt matter-python-client
pytest
```

Real binding/group dumps live in `tests/fixtures/`.
