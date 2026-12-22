"""Config and options flow."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    AL_MANUAL_ATTRIBUTE_OPTIONS,
    CONF_AL_ENABLED,
    CONF_AL_MANUAL_ATTRIBUTES,
    CONF_AL_MARK_KINDS,
    CONF_AL_RESUME_ON_CROSS,
    CONF_AL_SETTLE_DELAY,
    CONF_ENABLE_MATTER,
    CONF_ENABLE_ZHA,
    CONF_REFRESH_INTERVAL,
    DEFAULT_AL_MANUAL_ATTRIBUTES,
    DEFAULT_AL_MARK_KINDS,
    DEFAULT_AL_RESUME_ON_CROSS,
    DEFAULT_AL_SETTLE_DELAY,
    DEFAULT_REFRESH_INTERVAL_HOURS,
    DOMAIN,
)

MARK_KIND_OPTIONS = ["hold_end", "multi", "press"]


def _schema(opts: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_ENABLE_MATTER, default=opts.get(CONF_ENABLE_MATTER, True)): bool,
            vol.Required(CONF_ENABLE_ZHA, default=opts.get(CONF_ENABLE_ZHA, True)): bool,
            vol.Required(
                CONF_REFRESH_INTERVAL,
                default=opts.get(CONF_REFRESH_INTERVAL, DEFAULT_REFRESH_INTERVAL_HOURS),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0.25, max=48, step=0.25, unit_of_measurement="h")
            ),
            vol.Required(CONF_AL_ENABLED, default=opts.get(CONF_AL_ENABLED, True)): bool,
            vol.Required(
                CONF_AL_MARK_KINDS,
                default=opts.get(CONF_AL_MARK_KINDS, DEFAULT_AL_MARK_KINDS),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=MARK_KIND_OPTIONS,
                    multiple=True,
                    translation_key="mark_kinds",
                )
            ),
            vol.Required(
                CONF_AL_MANUAL_ATTRIBUTES,
                default=opts.get(CONF_AL_MANUAL_ATTRIBUTES, DEFAULT_AL_MANUAL_ATTRIBUTES),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=AL_MANUAL_ATTRIBUTE_OPTIONS,
                    mode=selector.SelectSelectorMode.LIST,
                    translation_key="manual_attributes",
                )
            ),
            vol.Required(
                CONF_AL_RESUME_ON_CROSS,
                default=opts.get(CONF_AL_RESUME_ON_CROSS, DEFAULT_AL_RESUME_ON_CROSS),
            ): bool,
            vol.Required(
                CONF_AL_SETTLE_DELAY,
                default=opts.get(CONF_AL_SETTLE_DELAY, DEFAULT_AL_SETTLE_DELAY),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=10, step=0.1, unit_of_measurement="s")
            ),
        }
    )


class BindingAwarenessConfigFlow(ConfigFlow, domain=DOMAIN):
    """Single-instance config flow."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="Binding Awareness", data={}, options=user_input)
        return self.async_show_form(step_id="user", data_schema=_schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return BindingAwarenessOptionsFlow()


class BindingAwarenessOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init", data_schema=_schema(dict(self.config_entry.options))
        )
