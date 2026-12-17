"""What a holder can do to one entity, as data the page draws.

One table per domain, read off what Home Assistant already says about the
entity (its colour modes, HVAC modes, presets, min / max / step) and narrowed
by what the share allows (its actions, its limits). The share page renders the
list with a small kit -- switch, press, segments, slider, select, thermostat,
hue -- and never branches on the domain itself, so a new device type is a new
entry here, not new page code.

This decides what is OFFERED, never what is ALLOWED: every action still goes
through grant.judge_action on the way in. A control drawn here for an action
the share does not carry would simply be refused there, and the check script
(tools/check_controls.py) asserts nothing here is ever offered outside
`item["actions"]`.

Pure: no Home Assistant import, so it runs in the check script as is.
"""
from __future__ import annotations

from typing import Any, Optional

# Light colour modes, as Home Assistant names them.
COLOR_MODES = {"hs", "xy", "rgb", "rgbw", "rgbww"}
DIM_MODES = COLOR_MODES | {"brightness", "color_temp", "white"}

HVAC = {"off": "Off", "heat": "Heat", "cool": "Cool", "heat_cool": "Heat / cool",
        "auto": "Auto", "dry": "Dry", "fan_only": "Fan"}


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _opts(a: dict, key: str) -> Optional[list]:
    v = a.get(key)
    return [str(x) for x in v] if isinstance(v, list) and len(v) > 1 else None


def _narrow(item: dict, key: str, lo: float, hi: float) -> tuple:
    """A share's limit on one data key narrows the slider, so it stops where
    the judge would refuse. The judge is still the one that refuses."""
    c = (item.get("clamp") or {}).get(key)
    if c and len(c) == 2 and _num(c[0]) and _num(c[1]):
        lo, hi = max(lo, c[0]), min(hi, c[1])
    return lo, hi


def _slider(item, label, action, key, lo, hi, step, read, unit="", empty=None, paint=None):
    lo, hi = _narrow(item, key, lo, hi)
    if not (hi > lo):
        return None
    d = {"kind": "slider", "label": label, "action": action, "key": key,
         "min": lo, "max": hi, "step": step, "read": read, "unit": unit}
    if empty:
        d["empty"] = empty
    if paint:
        d["paint"] = paint
    return d


def _select(label, action, key, options_attr, read, labels=None):
    d = {"kind": "select", "label": label, "action": action, "key": key,
         "options_attr": options_attr, "read": read}
    if labels:
        d["labels"] = labels
    return d


def _seg(item, A, items):
    out = [i for i in items if i["action"] in A]
    return {"kind": "seg", "items": out} if out else None


def _light(item, A, a):
    out = []
    if "turn_on" not in A:
        return out
    modes = a.get("supported_color_modes")
    modes = set(modes) if isinstance(modes, list) else None
    dims = bool(modes & DIM_MODES) if modes is not None else a.get("brightness") is not None
    if dims:
        out.append(_slider(item, "Brightness", "turn_on", "brightness_pct", 1, 100, 1,
                           {"attr": "brightness", "scale": 100 / 255, "when": "on", "min": 1},
                           "%", empty="Off"))
    if modes and "color_temp" in modes:
        lo, hi = a.get("min_color_temp_kelvin"), a.get("max_color_temp_kelvin")
        if _num(lo) and _num(hi):
            out.append(_slider(item, "White", "turn_on", "color_temp_kelvin", lo, hi, 50,
                               {"attr": "color_temp_kelvin", "when": "on"}, "K", empty="—",
                               paint="kelvin"))
    if modes and modes & COLOR_MODES:
        out.append({"kind": "hue", "label": "Colour", "action": "turn_on", "key": "hs_color",
                    "read": {"attr": "hs_color", "when": "on"}})
    return out


def _climate(item, A, a):
    out = []
    if "set_temperature" in A or a.get("temperature") is not None or a.get("target_temp_low") is not None:
        lo = a.get("min_temp") if _num(a.get("min_temp")) else 7
        hi = a.get("max_temp") if _num(a.get("max_temp")) else 35
        lo, hi = _narrow(item, "temperature", lo, hi)
        out.append({"kind": "thermostat", "action": "set_temperature" if "set_temperature" in A else None,
                    "min": lo, "max": hi,
                    "step": a.get("target_temp_step") if _num(a.get("target_temp_step")) else 0.5,
                    "unit": "°"})
    if "set_hvac_mode" in A and _opts(a, "hvac_modes"):
        out.append(_select("Mode", "set_hvac_mode", "hvac_mode", "hvac_modes", {"state": True}, HVAC))
    if "set_preset_mode" in A and _opts(a, "preset_modes"):
        out.append(_select("Preset", "set_preset_mode", "preset_mode", "preset_modes", {"attr": "preset_mode"}))
    if "set_fan_mode" in A and _opts(a, "fan_modes"):
        out.append(_select("Fan", "set_fan_mode", "fan_mode", "fan_modes", {"attr": "fan_mode"}))
    if "set_swing_mode" in A and _opts(a, "swing_modes"):
        out.append(_select("Swing", "set_swing_mode", "swing_mode", "swing_modes", {"attr": "swing_mode"}))
    if "set_humidity" in A and a.get("humidity") is not None:
        lo = a.get("min_humidity") if _num(a.get("min_humidity")) else 30
        hi = a.get("max_humidity") if _num(a.get("max_humidity")) else 99
        out.append(_slider(item, "Humidity", "set_humidity", "humidity", lo, hi,
                           a.get("target_humidity_step") if _num(a.get("target_humidity_step")) else 1,
                           {"attr": "humidity"}, "%"))
    return out


def _position(item, A, a, label="Position"):
    if "set_position" in A and a.get("current_position") is not None:
        return _slider(item, label, "set_position", "position", 0, 100, 1, {"attr": "current_position"}, "%")
    return None


OPEN_CLOSE = [{"action": "open", "label": "Open", "icon": "up", "current": "open"},
              {"action": "stop", "label": "Stop", "icon": "stop"},
              {"action": "close", "label": "Close", "icon": "down", "current": "closed"}]


def controls_for(item: dict) -> list:
    """The controls one projected entity offers, in the order they are drawn.
    The on / off switch is not listed: the page puts it in the row itself."""
    if item.get("access") != "control" or item.get("paused"):
        return []
    A = set(item.get("actions") or [])
    if not A:
        return []
    d, a = item.get("domain"), item.get("attributes") or {}
    out: list = []
    if d == "light":
        out += _light(item, A, a)
    elif d == "fan":
        if "turn_on" in A and a.get("percentage") is not None:
            out.append(_slider(item, "Speed", "turn_on", "percentage", 1, 100, 1,
                               {"attr": "percentage", "when": "on", "min": 1}, "%", empty="Off"))
    elif d == "climate":
        out += _climate(item, A, a)
    elif d == "water_heater":
        if "set_temperature" in A:
            lo = a.get("min_temp") if _num(a.get("min_temp")) else 30
            hi = a.get("max_temp") if _num(a.get("max_temp")) else 70
            lo, hi = _narrow(item, "temperature", lo, hi)
            out.append({"kind": "thermostat", "action": "set_temperature", "min": lo, "max": hi,
                        "step": a.get("target_temp_step") if _num(a.get("target_temp_step")) else 1,
                        "unit": "°"})
        if "set_operation_mode" in A and _opts(a, "operation_list"):
            out.append(_select("Mode", "set_operation_mode", "operation_mode", "operation_list",
                               {"attr": "operation_mode"}))
    elif d == "humidifier":
        if "set_humidity" in A and a.get("humidity") is not None:
            lo = a.get("min_humidity") if _num(a.get("min_humidity")) else 0
            hi = a.get("max_humidity") if _num(a.get("max_humidity")) else 100
            out.append(_slider(item, "Humidity", "set_humidity", "humidity", lo, hi, 1, {"attr": "humidity"}, "%"))
        if "set_mode" in A and _opts(a, "available_modes"):
            out.append(_select("Mode", "set_mode", "mode", "available_modes", {"attr": "mode"}))
    elif d == "media_player":
        out.append(_seg(item, A, [{"action": "previous", "label": "Previous", "icon": "prev"},
                                  {"action": "play_pause", "label": "Play / pause", "icon": "play"},
                                  {"action": "next", "label": "Next", "icon": "next"}]))
        if "volume_set" in A and a.get("volume_level") is not None:
            out.append(_slider(item, "Volume", "volume_set", "volume_level", 0, 100, 1,
                               {"attr": "volume_level", "scale": 100}, "%"))
            if out[-1]:
                out[-1]["send_scale"] = 0.01      # the page shows 0-100, HA wants 0-1
    elif d == "lock":
        out.append(_seg(item, A, [{"action": "lock", "label": "Lock", "icon": "lock", "current": "locked"},
                                  {"action": "unlock", "label": "Unlock", "icon": "lockOpen", "current": "unlocked"},
                                  {"action": "open", "label": "Open", "icon": "doorOpen"}]
                            if int(a.get("supported_features") or 0) & 1 else      # LockEntityFeature.OPEN
                            [{"action": "lock", "label": "Lock", "icon": "lock", "current": "locked"},
                             {"action": "unlock", "label": "Unlock", "icon": "lockOpen", "current": "unlocked"}]))
    elif d in ("cover", "valve"):
        out.append(_seg(item, A, [i for i in OPEN_CLOSE if d == "cover" or i["action"] != "stop"]))
        out.append(_position(item, A, a))
    elif d == "alarm_control_panel":
        out.append(_seg(item, A, [{"action": "arm_home", "label": "Home", "icon": "shield", "current": "armed_home"},
                                  {"action": "arm_away", "label": "Away", "icon": "shield", "current": "armed_away"},
                                  {"action": "arm_night", "label": "Night", "icon": "shield", "current": "armed_night"},
                                  {"action": "disarm", "label": "Disarm", "icon": "lockOpen", "current": "disarmed"}]))
    elif d == "vacuum":
        out.append(_seg(item, A, [{"action": "start", "label": "Start", "icon": "play", "current": "cleaning"},
                                  {"action": "pause", "label": "Pause", "icon": "pause", "current": "paused"},
                                  {"action": "return_to_base", "label": "Dock", "icon": "down", "current": "docked"}]))
    elif d == "lawn_mower":
        out.append(_seg(item, A, [{"action": "start", "label": "Mow", "icon": "play", "current": "mowing"},
                                  {"action": "pause", "label": "Pause", "icon": "pause", "current": "paused"},
                                  {"action": "dock", "label": "Dock", "icon": "down", "current": "docked"}]))
    elif d in ("number", "input_number"):
        if "set_value" in A:
            lo = a.get("min") if _num(a.get("min")) else 0
            hi = a.get("max") if _num(a.get("max")) else 100
            st = a.get("step") if _num(a.get("step")) and a.get("step") > 0 else 1
            out.append(_slider(item, "Value", "set_value", "value", lo, hi, st, {"state": True},
                               a.get("unit_of_measurement") or ""))
    elif d in ("select", "input_select"):
        if "select" in A and _opts(a, "options"):
            out.append(_select("Choose", "select", "option", "options", {"state": True}))
    elif d in ("scene", "script", "button", "input_button"):
        act = {"scene": "activate", "script": "run"}.get(d, "press")
        if act in A:
            out.append({"kind": "press", "action": act, "label": "Run" if act != "press" else "Press",
                        "inline": True})
    return [c for c in out if c]
