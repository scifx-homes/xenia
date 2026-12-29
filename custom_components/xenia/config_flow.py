"""Adding Xenia: one entry, for sharing out and for connecting to other homes.

Connecting is done from the Xenia panel, or from this entry's Configure dialog
(paste the link, and the code if the share asks for one).
"""
from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback

from .const import CONF_LINK, DOMAIN


class XeniaFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        # One entry only: manifest.json says "single_config_entry".
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="Xenia", data={})

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return XeniaOptions()


class XeniaOptions(OptionsFlow):
    """Configure -> connect to a share from another home, or choose where alerts go."""

    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["connect", "alerts"])

    async def async_step_alerts(self, user_input: dict | None = None) -> ConfigFlowResult:
        from homeassistant.helpers import selector

        from .alerts import CONF_NOTIFY_SCRIPT
        opts = dict(self.config_entry.options)
        if user_input is not None:
            script = user_input.get(CONF_NOTIFY_SCRIPT)
            if script:
                opts[CONF_NOTIFY_SCRIPT] = script
            else:
                opts.pop(CONF_NOTIFY_SCRIPT, None)
            return self.async_create_entry(data=opts)
        cur = opts.get(CONF_NOTIFY_SCRIPT)
        return self.async_show_form(
            step_id="alerts",
            data_schema=vol.Schema({vol.Optional(CONF_NOTIFY_SCRIPT, description={"suggested_value": cur}):
                                    selector.EntitySelector(selector.EntitySelectorConfig(domain="script"))}))

    async def async_step_connect(self, user_input: dict | None = None) -> ConfigFlowResult:
        from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

        from .alerts import md
        from .connect import ConnectError, async_connect

        errors: dict[str, str] = {}
        why = ""
        if user_input is not None:
            try:
                rt = await async_connect(self.hass, user_input.get(CONF_LINK, ""),
                                         user_input.get("name"), user_input.get("code"))
            except ConnectError as err:
                # The sentence may come from the other home: inert in the form's Markdown.
                errors, why = {"base": "refused"}, md(err.say)
            else:
                return self.async_abort(reason="connected",
                                        description_placeholders={"title": md(rt.title)})
        return self.async_show_form(
            step_id="connect", errors=errors, description_placeholders={"why": why},
            # The sign-in code is a secret: a password field, never shown as plain text.
            data_schema=vol.Schema({vol.Required(CONF_LINK): str, vol.Optional("name"): str,
                                    vol.Optional("code"): TextSelector(
                                        TextSelectorConfig(type=TextSelectorType.PASSWORD))}))
