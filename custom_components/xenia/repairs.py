"""Repairs: after a restore, the owner confirms each paused control share (or leaves it paused).

A share left unticked stays paused: it still shows, but controls nothing, until it is
confirmed here or in the Xenia panel, or turned off.
"""
from __future__ import annotations

import voluptuous as vol

from homeassistant import data_entry_flow
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, ISSUE_RESTORED
from .guard import paused_rows, sync_issues


class RestoredFlow(RepairsFlow):
    async def async_step_init(self, user_input=None) -> data_entry_flow.FlowResult:
        st = self.hass.data.get(DOMAIN, {}).get("store")
        if st is None:
            return self.async_abort(reason="not_ready")
        rows = paused_rows(self.hass, st)
        if user_input is not None:
            await st.async_confirm(list(user_input.get("shares") or []))
            sync_issues(self.hass, st)
            return self.async_create_entry(data={})
        if not rows:
            await st.async_clear_restore()       # nothing paused: the owner has seen what was revoked again
            sync_issues(self.hass, st)
            return self.async_create_entry(data={})
        choices = {r["id"]: "%s (%s)" % (r["label"] or r["id"], ", ".join(r["control"]) or "control")
                   for r in rows}
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema({vol.Optional("shares", default=[]): cv.multi_select(choices)}),
            description_placeholders={"n": str(len(rows)),
                                      "date": ((st.restore or {}).get("from") or "an unknown date")[:10]})


class RecordAudioFlow(RepairsFlow):
    """A shared Reolink camera's Record audio is off (record_audio.py): the fix turns it on."""

    def __init__(self, data) -> None:
        self.switch = (data or {}).get("switch")

    async def async_step_init(self, user_input=None) -> data_entry_flow.FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input=None) -> data_entry_flow.FlowResult:
        if user_input is not None:
            if self.switch:
                await self.hass.services.async_call("switch", "turn_on", {"entity_id": self.switch}, blocking=True)
            return self.async_create_entry(data={})
        from homeassistant.helpers import issue_registry as ir
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)
        return self.async_show_form(step_id="confirm", data_schema=vol.Schema({}),
                                    description_placeholders=issue.translation_placeholders if issue else None)


async def async_create_fix_flow(hass: HomeAssistant, issue_id: str, data) -> RepairsFlow:
    if issue_id == ISSUE_RESTORED:
        return RestoredFlow()
    if issue_id.startswith("record_audio_"):
        return RecordAudioFlow(data)
    from homeassistant.components.repairs import ConfirmRepairFlow
    return ConfirmRepairFlow()
