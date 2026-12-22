"""Constants for Binding Awareness."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "binding_awareness"

# Cluster ids
CLUSTER_ON_OFF: Final = 0x0006
CLUSTER_LEVEL_CONTROL: Final = 0x0008
CLUSTER_BINDING: Final = 0x001E
CLUSTER_SWITCH: Final = 0x003B
CLUSTER_OPERATIONAL_CREDENTIALS: Final = 0x003E
CLUSTER_GROUP_KEY_MANAGEMENT: Final = 0x003F

ATTR_BINDING: Final = 0x0000
ATTR_GROUP_TABLE: Final = 0x0001
ATTR_CURRENT_FABRIC_INDEX: Final = 0x0005

# Bindings with these clusters (or no cluster) count as "controls brightness".
DIMMING_CLUSTERS: Final = frozenset({CLUSTER_ON_OFF, CLUSTER_LEVEL_CONTROL, None})

# Options
CONF_ENABLE_MATTER: Final = "enable_matter"
CONF_ENABLE_ZHA: Final = "enable_zha"
CONF_REFRESH_INTERVAL: Final = "refresh_interval_hours"
CONF_AL_ENABLED: Final = "al_enabled"
CONF_AL_MARK_KINDS: Final = "al_mark_kinds"
CONF_AL_SETTLE_DELAY: Final = "al_settle_delay"
CONF_AL_MANUAL_ATTRIBUTES: Final = "al_manual_attributes"
CONF_AL_RESUME_ON_CROSS: Final = "al_resume_on_cross"

DEFAULT_REFRESH_INTERVAL_HOURS: Final = 6
DEFAULT_AL_MARK_KINDS: Final = ["hold_end", "multi"]
DEFAULT_AL_SETTLE_DELAY: Final = 1.5
# "brightness" pauses only brightness in AL (needs take_over_control_mode:
# pause_changed to keep color adapting); "all" is set_manual_control: true.
AL_MANUAL_BRIGHTNESS: Final = "brightness"
AL_MANUAL_ALL: Final = "all"
AL_MANUAL_ATTRIBUTE_OPTIONS: Final = [AL_MANUAL_BRIGHTNESS, AL_MANUAL_ALL]
DEFAULT_AL_MANUAL_ATTRIBUTES: Final = AL_MANUAL_BRIGHTNESS
DEFAULT_AL_RESUME_ON_CROSS: Final = True
HOLD_TIMEOUT: Final = timedelta(seconds=10)

# Debounce for rebuilds triggered by attribute / registry events.
REBUILD_DEBOUNCE_SECONDS: Final = 2.0

SERVICE_REFRESH: Final = "refresh"
SERVICE_GET_BINDINGS: Final = "get_bindings"

SIGNAL_MAP_CHANGED: Final = f"{DOMAIN}_map_changed"

AL_DOMAIN: Final = "adaptive_lighting"
AL_SERVICE_SET_MANUAL_CONTROL: Final = "set_manual_control"
