"""Shared alarm panels, as alarm panels here. See-only ones show the state.
Ones you may control can arm (home, away, night) and disarm, as far as the panel
over there can. A panel that asks for a code asks for it here too; the code goes
to the panel over there with the one request and is kept nowhere. The owner is
notified of every use."""
from __future__ import annotations

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity, AlarmControlPanelEntityFeature, AlarmControlPanelState, CodeFormat)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import XeniaEntity, setup_platform

F = AlarmControlPanelEntityFeature
STATES = {s.value for s in AlarmControlPanelState}
# Feature -> the share action that needs to be allowed for it.
NEEDS = {F.ARM_HOME: "arm_home", F.ARM_AWAY: "arm_away", F.ARM_NIGHT: "arm_night"}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    setup_platform(hass, entry, add, "alarm_control_panel", SharedAlarm)


class SharedAlarm(XeniaEntity, AlarmControlPanelEntity):
    @property
    def _a(self) -> dict:
        return self.shared.get("attributes", {})

    @property
    def supported_features(self):
        acts = set(self.shared.get("actions", []))
        sf = self._a.get("supported_features")
        theirs = sf if isinstance(sf, int) and not isinstance(sf, bool) else 0
        out = F(0)
        for f, act in NEEDS.items():
            if theirs & f and act in acts:
                out |= f
        return out

    @property
    def alarm_state(self):
        st = self.shared.get("state")
        return AlarmControlPanelState(st) if st in STATES else None

    @property
    def code_format(self):
        if not self.shared.get("actions"):
            return None
        cf = self._a.get("code_format")
        return CodeFormat(cf) if cf in (CodeFormat.NUMBER, CodeFormat.TEXT) else None

    @property
    def code_arm_required(self) -> bool:
        return self.code_format is not None and self._a.get("code_arm_required") is not False

    async def _send(self, action: str, code: str | None) -> None:
        await self._act(action, {"code": str(code)} if code not in (None, "") else None)

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._send("arm_home", code)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._send("arm_away", code)

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        await self._send("arm_night", code)

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        await self._send("disarm", code)
