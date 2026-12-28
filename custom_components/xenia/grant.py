"""Xenia shares -- who may see or do what, until when. No Home Assistant imports.

THE ONE IDEA IN THIS FILE

Home Assistant has no per-entity permission a stranger can be given. A user or a
long-lived token sees the whole house. A share is the missing object:

    share = a label, a list of entities each at "view" or "control",
            a window (from, until), a secret, and a revoked flag

The holder of the link holds the secret. Requests are judged against its sha256
with a constant-time compare. The owner's Home Assistant also keeps the secret
itself, in its private store, so the owner can show the link or QR again later;
that store is readable only by whoever already administers the house. Every
request is judged here, on every call: secret, revoked, window, uses, entity in
scope, action allowed for that entity's domain. Nothing is cached between calls,
so a revoke takes effect on the very next request.

Everything below is pure and deterministic so `tools/check_grant.py` can test it
without a running Home Assistant.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Optional
from urllib.parse import urlsplit

ACCESS_VIEW = "view"
ACCESS_CONTROL = "control"
# intercom-seam: two more levels, for cameras only (intercom.py): live video, and live
# video with the phone's microphone.
ACCESS_WATCH = "watch"
ACCESS_TALK = "talk"
LIVE_LEVELS = (ACCESS_WATCH, ACCESS_TALK)
ACCESS_LEVELS = (ACCESS_VIEW, ACCESS_CONTROL) + LIVE_LEVELS   # intercom-seam
# announce-seam: speakers (media players, voice satellites) can take spoken messages from
# a signed-in holder (announce.py). Separate from play/pause control.
ACCESS_ANNOUNCE = "announce"
SPEAKER_DOMAINS = frozenset({"media_player", "assist_satellite"})
ACCESS_LEVELS = ACCESS_LEVELS + (ACCESS_ANNOUNCE,)   # announce-seam

# Who a share is meant for. A label only: one link opens on a phone AND connects another home.
KIND_ANY = "any"
KIND_PERSON = "person"
KIND_HOME = "home"
KINDS = (KIND_ANY, KIND_PERSON, KIND_HOME)

CODE_DIGITS = 8
MIN_CODE = 6                # an owner-chosen code is at least this long
MAX_PEOPLE = 50
MAX_SESSIONS = 200
MAX_ENTITIES = 200          # devices in one share; more are cut, and the owner is told

# How a share behaves under load. Every field is optional; a share without
# `limits` has live updates, the default caps below and a line per open.
#   every       seconds between live updates (0 = as they happen)
#   watchers    most live connections open at once on this share
#   per_minute  most requests per address per minute on this share
#   quiet       count opens per hour instead of a ledger line each
LIMIT_KEYS = ("every", "watchers", "per_minute", "quiet")
#   announce_quiet  "22:00-07:00": no spoken messages in that time (home's zone)   # announce-seam
LIMIT_KEYS = LIMIT_KEYS + ("announce_quiet",)   # announce-seam
EVERY_CHOICES = (0, 5, 30, 60, 300)
MAX_WATCHERS = 500
MAX_PER_MINUTE = 600
# Requests per address per minute on a share whose owner set none. The phone page
# makes a handful when it opens and about one a second per camera while a live
# view starts; a linked home reads at most every 5 s. Far above both.
PER_MINUTE = 240
# A public share: anyone may hold the link, so it is see-only, has no sign-in,
# and gets these limits unless the owner sets others.
PUBLIC_LIMITS = {"every": 30, "watchers": 50, "per_minute": 20, "quiet": True}
# Whole home, every share together: protects a small machine whatever the settings.
MAX_STREAMS_TOTAL = 200
# Live connections one share has open at once unless the owner set `watchers`, and
# one address (or one proven home) across every share. The last few of the total are
# kept for proven homes, so a busy share cannot cut a home-to-home link.
STREAMS_PER_SHARE = 20
STREAMS_PER_HOLDER = 10
STREAMS_FOR_HOMES = 20

SECRET_BYTES = 32

# What every answer says it speaks. The part before the dot is the major
# version: a receiver that does not know it stops and says so, instead of
# guessing.
PROTOCOL = "scifx/1"
PROTOCOL_MAJOR = 1
MAX_PASSES = 500
MAX_SESSIONS_PER_PERSON = 20

# Domains whose actions move something in the physical world that a person
# should hear about every time it happens. The owner is notified on each use.
SENSITIVE_DOMAINS = frozenset({"lock", "cover", "alarm_control_panel", "valve"})

# What a share may ask each domain to do. Anything not listed is refused, even
# with "control" access. Values are the Home Assistant service and the data
# keys the caller is allowed to pass through (everything else is dropped).
ACTIONS: dict[str, dict[str, tuple[str, tuple[str, ...]]]] = {
    "light": {"turn_on": ("turn_on", ("brightness_pct", "rgb_color", "hs_color", "color_temp_kelvin")),
              "turn_off": ("turn_off", ()), "toggle": ("toggle", ())},
    "switch": {"turn_on": ("turn_on", ()), "turn_off": ("turn_off", ()), "toggle": ("toggle", ())},
    "input_boolean": {"turn_on": ("turn_on", ()), "turn_off": ("turn_off", ()),
                      "toggle": ("toggle", ())},
    "fan": {"turn_on": ("turn_on", ("percentage",)), "turn_off": ("turn_off", ()),
            "toggle": ("toggle", ())},
    "siren": {"turn_on": ("turn_on", ()), "turn_off": ("turn_off", ())},
    "lock": {"lock": ("lock", ("code",)), "unlock": ("unlock", ("code",)), "open": ("open", ("code",))},
    "cover": {"open": ("open_cover", ()), "close": ("close_cover", ()), "stop": ("stop_cover", ()),
              "set_position": ("set_cover_position", ("position",))},
    "valve": {"open": ("open_valve", ()), "close": ("close_valve", ()),
              "set_position": ("set_valve_position", ("position",))},
    "climate": {"set_temperature": ("set_temperature", ("temperature", "target_temp_high", "target_temp_low")),
                "set_hvac_mode": ("set_hvac_mode", ("hvac_mode",)),
                "set_preset_mode": ("set_preset_mode", ("preset_mode",)),
                "set_fan_mode": ("set_fan_mode", ("fan_mode",)),
                "set_swing_mode": ("set_swing_mode", ("swing_mode",)),
                "set_humidity": ("set_humidity", ("humidity",)),
                "turn_on": ("turn_on", ()), "turn_off": ("turn_off", ())},
    "scene": {"activate": ("turn_on", ())},
    "script": {"run": ("turn_on", ())},
    "button": {"press": ("press", ())},
    "input_button": {"press": ("press", ())},
    "number": {"set_value": ("set_value", ("value",))},
    "input_number": {"set_value": ("set_value", ("value",))},
    "select": {"select": ("select_option", ("option",))},
    "input_select": {"select": ("select_option", ("option",))},
    "media_player": {"play_pause": ("media_play_pause", ()), "play": ("media_play", ()),
                     "pause": ("media_pause", ()), "turn_off": ("turn_off", ()),
                     "turn_on": ("turn_on", ()), "volume_set": ("volume_set", ("volume_level",)),
                     "volume_mute": ("volume_mute", ("is_volume_muted",)),
                     "next": ("media_next_track", ()), "previous": ("media_previous_track", ())},
    # The rest of the house.
    "water_heater": {"set_temperature": ("set_temperature", ("temperature",)),
                     "set_operation_mode": ("set_operation_mode", ("operation_mode",)),
                     "turn_on": ("turn_on", ()), "turn_off": ("turn_off", ())},
    "vacuum": {"start": ("start", ()), "pause": ("pause", ()), "stop": ("stop", ()),
               "return_to_base": ("return_to_base", ()), "locate": ("locate", ())},
    "humidifier": {"turn_on": ("turn_on", ()), "turn_off": ("turn_off", ()),
                   "set_humidity": ("set_humidity", ("humidity",)), "set_mode": ("set_mode", ("mode",))},
    "lawn_mower": {"start": ("start_mowing", ()), "pause": ("pause", ()), "dock": ("dock", ())},
    "alarm_control_panel": {"arm_home": ("alarm_arm_home", ("code",)), "arm_away": ("alarm_arm_away", ("code",)),
                            "arm_night": ("alarm_arm_night", ("code",)), "disarm": ("alarm_disarm", ("code",))},
}

# Attributes a share may carry. An allowlist, not a blocklist: a new attribute
# Home Assistant adds next year stays private until someone decides otherwise.
# Left out on purpose: entity_picture (a camera's carries a live access token),
# latitude/longitude/gps_accuracy (where a person is), user ids, ip addresses.
SAFE_ATTRS = frozenset({
    "friendly_name", "unit_of_measurement", "device_class", "state_class", "icon",
    "brightness", "color_mode", "supported_color_modes", "rgb_color", "hs_color",
    "color_temp_kelvin", "min_color_temp_kelvin", "max_color_temp_kelvin",
    "current_temperature", "temperature", "target_temp_high", "target_temp_low",
    "target_temp_step", "min_temp", "max_temp", "hvac_modes", "hvac_action",
    "current_humidity", "humidity", "current_position", "current_tilt_position",
    "percentage", "preset_mode", "preset_modes", "options", "min", "max", "step",
    "mode", "media_title", "media_artist", "is_volume_muted", "volume_level",
    "battery_level", "code_format", "changed_by_type",
    # What a thermostat, light or lock can do, so a copy in another home matches it.
    "supported_features", "fan_mode", "fan_modes", "swing_mode", "swing_modes",
    "min_humidity", "max_humidity", "target_humidity_step",
    # Water heaters, vacuums, humidifiers, events.
    "operation_mode", "operation_list", "fan_speed", "fan_speed_list", "available_modes",
    "event_type", "event_types",
})

# More per domain, where a reading only makes sense on that kind of thing. A weather
# entity's measurements and their units (a camera feed's look follows them). Not the sun's
# elevation or azimuth: with the time, they give away where the home is.
DOMAIN_SAFE_ATTRS = {
    # Whether arming asks for the code too, so a copy in another home asks for it.
    "alarm_control_panel": frozenset({"code_arm_required"}),
    "weather": frozenset({
        "temperature_unit", "apparent_temperature", "dew_point", "pressure", "pressure_unit",
        "wind_speed", "wind_speed_unit", "wind_gust_speed", "wind_bearing", "cloud_coverage",
        "visibility", "visibility_unit", "precipitation_unit", "uv_index", "ozone",
    }),
}


def safe_attrs(entity_id: str) -> frozenset:
    return SAFE_ATTRS | DOMAIN_SAFE_ATTRS.get(domain_of(entity_id), frozenset())

# History a share may show: how far back from now (hours), or one fixed period.
HISTORY_HOURS = (1, 24, 168, 720)
HISTORY_MAX_DAYS = 366          # a fixed period can be at most this long
HISTORY_SPAN_S = 7 * 86400      # one request reads at most this much


def now() -> float:
    return time.time()


def iso(t: Optional[float]) -> Optional[str]:
    if t is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def new_secret() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(SECRET_BYTES)).decode().rstrip("=")


def hash_secret(secret: str) -> str:
    return hashlib.sha256(("scifx/share/1\x00" + secret).encode()).hexdigest()


def new_id(prefix: str = "s") -> str:
    return "%s-%s" % (prefix, secrets.token_hex(6))


def domain_of(entity_id: str) -> str:
    return entity_id.split(".", 1)[0]


def actions_for(entity_id: str, access: str) -> list[str]:
    """What a holder may do to one entity. View access can do nothing."""
    if access != ACCESS_CONTROL:
        return []
    return sorted(ACTIONS.get(domain_of(entity_id), {}))


@dataclass
class Scoped:
    """One entity in a share. `reg_id` is the entity registry's own id, which
    survives a rename; `entity_id` is where it answers today."""
    entity_id: str
    access: str = ACCESS_VIEW
    reg_id: Optional[str] = None
    label: Optional[str] = None
    # {"temperature": [19, 23]} -- an action asking for a value outside is refused.
    clamp: dict = field(default_factory=dict)
    # Each action asks for the person's code again (a lock, an alarm).
    confirm: bool = False


@dataclass
class Person:
    """Someone the owner named, with their own code. Signing in with the code
    gives a session; every action under that session carries the name."""
    id: str
    name: str
    code_sha256: str
    code: Optional[str] = None             # owner side only, so the owner can read it out again
    added: float = 0.0
    removed: Optional[float] = None
    # [{"days": ["mon", ...], "from": "12:00", "to": "13:00"}] in the home's
    # time zone. Empty = whenever the share is open.
    windows: list = field(default_factory=list)


@dataclass
class Share:
    id: str
    label: str
    kind: str
    entities: list[Scoped]
    secret_sha256: str
    created: float
    created_by: Optional[str] = None
    valid_from: Optional[float] = None
    until: Optional[float] = None          # None = until revoked
    max_uses: Optional[int] = None         # None = unlimited
    uses: int = 0
    revoked: Optional[float] = None
    layout: list[dict] = field(default_factory=list)   # cards for the phone page
    source: Optional[dict] = None          # {"dashboard": url_path, "view": path}
    last_used: Optional[float] = None
    signature: Optional[str] = None
    secret: Optional[str] = None           # owner side only; never sent to a holder
    auth: bool = False                     # sign-in with a person's code required
    people: list[Person] = field(default_factory=list)
    # session sha256 -> {"person", "created", "last"}. Not signed: it changes on
    # every sign-in, and a session only ever narrows what the link already allows.
    sessions: dict = field(default_factory=dict)
    edited: Optional[float] = None
    public: bool = False                   # anyone with the link; see-only, no sign-in
    limits: dict = field(default_factory=dict)   # see LIMIT_KEYS
    history: dict = field(default_factory=dict)  # {"hours": n} or {"from": t, "to": t}; empty = none
    # Open passes, when the share counts opens (max_uses): pass sha256 ->
    # {"created", "last"}. A pass is handed out by the server at the counted
    # open; everything after needs it. Not signed, like sessions: it only
    # narrows what the link allows.
    passes: dict = field(default_factory=dict)
    # The owner lets receiving homes have this view's HACS cards (they can run
    # code in the receiving browser; the receiving home must also say yes).
    # Not signed: it changes how the view looks, never what can be reached.
    allow_custom: bool = False
    # Narrower kinds of share. Each is signed when set.
    opens_on: dict = field(default_factory=dict)   # {"entity_id", "state", "label"}: control only while true
    presence: Optional[str] = None                 # "zone": people and trackers as home / away / a zone
    stats_only: dict = field(default_factory=dict)  # {"every": "hour", "hours": 24}: summaries, no readings
    # [{"id", "kind": "wifi", "ssid", "security", "secret", "label"}]. The secret is
    # owner side like the share secret; a holder reads it only through /credential.
    credentials: list = field(default_factory=list)
    # The receiving home proves its own key. Signed when set.
    home_key: Optional[str] = None                 # the receiving home's Ed25519 key (hex), pinned on first proof
    home_pinned: Optional[float] = None            # when it was pinned
    # When the home sent its key events (recovery.py): its authority (from its FIRST
    # key, so it survives a rotation) and the last event seen. A rotated home proves
    # continuity with its events and keeps the pin. Signed with the key when set.
    home_authority: Optional[str] = None
    home_n: Optional[int] = None
    home_only: bool = False                        # the owner requires that home's proof on every request
    co_owner: Optional[str] = None                 # a co-owner home's authority (two owners, golden #5)
    # Proven-home tokens: token sha256 -> {"key", "name", "created", "last"}. Not
    # signed, like sessions: a token only ever narrows what the link allows.
    homes: dict = field(default_factory=dict)
    # Which address the link carries (`clean_address`): {"mode": "auto" | "external" |
    # "internal" | "custom", "url"}. Not signed: it changes where the link points, never
    # what the link may reach (a custom address is checked again before every use).
    address: dict = field(default_factory=dict)
    # The last open from outside the home network, as it arrived: {"at", "https", "by"}.
    # Not signed, and never used to decide anything: it is what the owner is shown.
    outside: dict = field(default_factory=dict)
    # "When this share is turned back on": "new" (a new link, the default) or "same" (the
    # old link works again). Only which button the panel puts first; not signed.
    back_on: str = "new"
    # A Home Assistant switch for this share, opt-in ("Show a switch for this share"). Any
    # user who can see the entity can flip it, so it is signed when set, with the notify
    # service the owner chose for the new link (`switch_notify`, or None: the panel only).
    switch: bool = False
    switch_notify: Optional[str] = None
    # When the link was last made new, and how ({"at", "by": "panel" | "switch" | "restore"}).
    # Not signed: what the owner is shown.
    link_made: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["entities"] = [asdict(e) for e in self.entities]
        d["people"] = [asdict(p) for p in self.people]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Share":
        d = dict(d)
        d["entities"] = [Scoped(**e) for e in d.get("entities", [])]
        d["people"] = [Person(**p) for p in d.get("people", [])]
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})

    def signed_part(self) -> bytes:
        """What the home signs: everything that decides access. Not `uses`,
        `last_used` or `signature`, which change on every use."""
        # The address is signed next to the registry id, so a share edited on
        # disk cannot be pointed at another device.
        ents = sorted([[e.reg_id or "", e.entity_id, e.access] + _scope_extra(e) for e in self.entities])
        body = {
            "v": "scifx/share/1", "id": self.id, "kind": self.kind,
            "entities": ents,
            "secret_sha256": self.secret_sha256, "valid_from": self.valid_from,
            "until": self.until, "max_uses": self.max_uses, "revoked": self.revoked,
        }
        # Optional parts are signed only when set, so the signed body stays small.
        if self.auth or self.people:
            body["auth"] = bool(self.auth)
            body["people"] = sorted([[p.id, p.name, p.code_sha256, p.removed or 0]
                                     + ([p.windows] if p.windows else []) for p in self.people])
        if self.public:
            body["public"] = True
        lim = self.limit_dict()
        if lim:
            body["limits"] = lim
        if self.history:
            body["history"] = dict(self.history)
        if self.opens_on:
            body["opens_on"] = dict(self.opens_on)
        if self.presence:
            body["presence"] = self.presence
        if self.stats_only:
            body["stats_only"] = dict(self.stats_only)
        if self.credentials:
            body["credentials"] = sorted([[c["id"], c["kind"], c.get("ssid") or "", c.get("security") or "",
                                           hashlib.sha256((c.get("secret") or "").encode()).hexdigest()]
                                          for c in self.credentials])
        if self.home_key:
            body["home"] = [self.home_key, self.home_pinned or 0] + (
                [self.home_authority, self.home_n or 0] if self.home_authority else [])
        if self.home_only:
            body["home_only"] = True
        if self.co_owner:
            body["co_owner"] = self.co_owner
        if self.switch:
            body["switch"] = [True, self.switch_notify or ""]
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()

    def limit_dict(self) -> dict:
        """The limits that are set, cleaned: nothing unknown, nothing empty."""
        return {k: self.limits[k] for k in LIMIT_KEYS
                if self.limits.get(k) not in (None, 0, False)}

    def limit(self, key: str):
        return self.limits.get(key) or None

    # ---------------------------------------------------------------- scope
    def scope(self) -> dict[str, str]:
        return {e.entity_id: e.access for e in self.entities}

    def person(self, pid: Optional[str]) -> Optional[Person]:
        return next((p for p in self.people if p.id == pid), None)

    def active_people(self) -> list[Person]:
        return [p for p in self.people if p.removed is None]

    def status(self, t: Optional[float] = None, opening: bool = True) -> str:
        """`max_uses` counts OPENS of the page. A page already open keeps working
        (live updates, actions) after the last allowed open; only a new open is
        refused. Revoke and the time window still end everything."""
        t = now() if t is None else t
        if self.revoked is not None:
            return "revoked"
        if self.valid_from is not None and t < self.valid_from:
            return "not_yet"
        if self.until is not None and t >= self.until:
            return "expired"
        if opening and self.max_uses is not None and self.uses >= self.max_uses:
            return "used_up"
        return "active"


def _scope_extra(e: "Scoped") -> list:
    """An entity's limit and code-again setting, signed only when set."""
    x = {}
    if e.clamp:
        x["clamp"] = e.clamp
    if e.confirm:
        x["confirm"] = True
    return [x] if x else []


class Refused(Exception):
    """A request the share does not allow. `code` is stable; `say` is for people."""

    SAYS = {
        "unknown": "This link is not valid.",
        "bad_secret": "This link is not valid.",
        "revoked": "This share was turned off by the owner.",
        "not_yet": "This share is not open yet.",
        "expired": "This share has ended.",
        "used_up": "This share has been used as many times as allowed.",
        "out_of_scope": "That is not part of this share.",
        "view_only": "This share lets you see that, not change it.",
        "bad_action": "That action is not available for this device.",
        "bad_signature": "This share was changed outside Home Assistant, so it is no longer valid.",
        "too_many": "Too many attempts. Wait a few minutes and try again.",
        "slow_down": "Too many requests from here. Wait a minute and try again.",
        "full": "Too many people are watching this right now. Try again later.",
        "sign_in": "Sign in with the code you were given.",
        "bad_code": "That code is not right.",
        "signed_out": "The owner signed you out.",
        "no_history": "This share does not include history.",
        "history_window": "That period is outside the history this share shows.",
        "open_first": "Open the link again to continue.",
        "busy_history": "History is busy for this share. Try again in a moment.",
        "clamped": "That setting is outside what this share allows.",
        "confirm": "Type your code again to do that.",
        "outside_window": "Your access is closed right now.",
        "not_open_now": "That opens only when the owner's condition is met.",
        "presence": "A zone-only share has no history.",
        "stats_only": "This share shows summaries only.",
        "not_camera": "That is not a camera in this share.",
        "no_credential": "That is not part of this share.",
        "other_home": "Another home is already using this link. Ask the owner for a new one.",
        "home_proof": "This home could not prove its key. Connect again.",
        "home_only": "This link answers only to the home it was given to.",
        "not_co_owner": "This link was given to another home.",
        "co_owner_only": "Only the co-owner home can read this.",
        "rekeyed": "The other home changed its key. Connecting again.",
        "too_big": "That request is too large.",
        "new_link": "The owner made a new link for this share. This link no longer works.",
    }

    def __init__(self, code: str, http: int = 403, say: Optional[str] = None,
                 extra: Optional[dict] = None):
        super().__init__(code)
        self.code = code
        self.http = http
        self.say = say or self.SAYS.get(code, "Not allowed.")
        self.extra = extra or {}


def judge_open(share: Optional[Share], secret: Optional[str], t: Optional[float] = None,
               opening: bool = True) -> Share:
    """May this secret open this share right now? Raises Refused, or returns the share.
    Unknown share and wrong secret give the same answer so ids cannot be probed."""
    if share is None:
        hmac.compare_digest(hash_secret(secret or ""), "0" * 64)   # same work as a wrong secret
        raise Refused("unknown", 404)
    if not secret or not hmac.compare_digest(hash_secret(secret), share.secret_sha256):
        raise Refused("bad_secret", 404)
    st = share.status(t, opening)
    if st != "active":
        raise Refused(st, 410 if st in ("revoked", "expired", "used_up") else 403)
    return share


def judge_action(share: Share, entity_id: str, action: str, data: Optional[dict] = None,
                 bound: Optional[set] = None, person: Optional[Person] = None,
                 confirm: Optional[str] = None, cond: Optional[str] = None) -> tuple[str, str, dict]:
    """May the holder do `action` to `entity_id`? Returns (domain, service, data)
    with the data cut down to the keys that action allows. `bound`: the entity
    ids that still belong to the device that was shared (see `still_bound`).
    `cond` is the state of the share's `opens_on` entity now; `confirm` the
    code typed again for an entity that asks for it; values are kept inside
    the entity's clamp."""
    access = share.scope().get(entity_id)
    if access is None or (bound is not None and entity_id not in bound):
        raise Refused("out_of_scope")
    if access != ACCESS_CONTROL or share.public or share.stats_only or share.presence:
        raise Refused("view_only")
    if share.opens_on and cond != share.opens_on.get("state"):
        o = share.opens_on
        raise Refused("not_open_now", 403, "This opens only while %s is %s."
                      % (o.get("label") or o.get("entity_id"), o.get("state")))
    sc = next((e for e in share.entities if e.entity_id == entity_id), None)
    dom = domain_of(entity_id)
    spec = ACTIONS.get(dom, {}).get(action)
    if spec is None:
        raise Refused("bad_action", 400)
    service, allowed = spec
    clean = {k: v for k, v in (data or {}).items() if k in allowed}
    if sc is not None and sc.clamp:
        service, clean = _clamp_sibling(sc, dom, action, service, clean)
    for k, v in clean.items():
        if isinstance(v, bool) and k in BOOL_KEYS:
            continue
        if isinstance(v, list) and k in COLOR_KEYS:
            if not 2 <= len(v) <= 3 or not all(_num(x) for x in v):
                raise Refused("bad_action", 400)
            continue
        if not isinstance(v, (int, float, str)) or isinstance(v, bool):
            raise Refused("bad_action", 400)
    for k, v in clean.items():
        rng = clamp_for(sc, k)
        if rng is None:
            continue
        if not _num(v):
            raise Refused("bad_action", 400)     # "27" would slip past a number check
        if not rng[0] <= v <= rng[1]:
            raise Refused("clamped", 403, "This share allows %s from %s to %s." % (
                k.replace("_", " "), _n(rng[0]), _n(rng[1])), {"key": k, "range": list(rng)})
    if sc is not None and sc.confirm:
        if person is None or not confirm or not hmac.compare_digest(
                hash_code(share.id, confirm), person.code_sha256):
            raise Refused("confirm", 403)
    clean["entity_id"] = entity_id
    return dom, service, clean


def _n(x: Any) -> str:
    return str(int(x)) if _num(x) and float(x).is_integer() else str(x)


def clamp_for(sc: Optional["Scoped"], key: str) -> Optional[tuple]:
    """The range one data key must stay in. A thermostat's `temperature` clamp
    also holds its low and high targets (heat/cool mode) unless they have their own."""
    if sc is None or not sc.clamp:
        return None
    r = sc.clamp.get(key)
    if r is None and key in ("target_temp_low", "target_temp_high"):
        r = sc.clamp.get("temperature")
    return tuple(r) if r else None


COLOR_KEYS = ("rgb_color", "hs_color")
BOOL_KEYS = ("is_volume_muted",)       # the only data that is true or false

# A clamp holds whatever sets that quantity, not only the action that names it.
#   OPENS_AT: open / close move a cover or valve to an end; the end must be inside the range.
#   FILL:     turning on without the clamped value would use the last one; the upper limit is used.
#   BLOCKS:   actions that set the quantity in a way no range can check (a toggle back to the
#             last brightness, a preset with its own temperature) are refused while it is set.
OPENS_AT = {("cover", "open"): 100, ("cover", "close"): 0, ("valve", "open"): 100, ("valve", "close"): 0}
FILL = {("light", "turn_on"): "brightness_pct", ("fan", "turn_on"): "percentage"}
BLOCKS = {
    "brightness_pct": {("light", "toggle")},
    "percentage": {("fan", "toggle")},
    "temperature": {("climate", "set_preset_mode"), ("water_heater", "set_operation_mode")},
    "target_temp_low": {("climate", "set_preset_mode")},
    "target_temp_high": {("climate", "set_preset_mode")},
    "humidity": {("climate", "set_preset_mode"), ("humidifier", "set_mode")},
}


def clamp_blocked(sc: Optional["Scoped"]) -> set:
    """The actions a clamp on this entity refuses outright (see BLOCKS)."""
    out: set = set()
    if sc is None or not sc.clamp:
        return out
    dom = domain_of(sc.entity_id)
    for key in sc.clamp:
        out |= {a for d, a in BLOCKS.get(key, ()) if d == dom}
    rng = sc.clamp.get("position")
    if rng:
        out |= {a for (d, a), at in OPENS_AT.items() if d == dom and not rng[0] <= at <= rng[1]}
    return out


def _clamp_sibling(sc: "Scoped", dom: str, action: str, service: str, clean: dict) -> tuple[str, dict]:
    """Make every action that sets a clamped quantity stay inside the clamp."""
    if action in clamp_blocked(sc):
        keys = ", ".join(k.replace("_", " ") for k in sorted(sc.clamp))
        raise Refused("clamped", 403, "This share limits %s, so that is not available." % keys,
                      {"key": sorted(sc.clamp)[0]})
    fill = FILL.get((dom, action))
    if fill and fill in sc.clamp and fill not in clean:
        clean = {**clean, fill: sc.clamp[fill][1]}
    return service, clean


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def still_bound(share: Share, registry_id_of) -> set:
    """The shared entity ids that still answer for the device that was shared.
    `registry_id_of(entity_id)` -> the registry id there now, or None. A device
    deleted and its name taken by another (a new lock paired as `lock.shed`)
    has a different registry id, so it is not in the share. Entities shared
    without a registry entry (YAML helpers) have nothing to compare and stay."""
    out = set()
    for e in share.entities:
        if not e.reg_id or registry_id_of(e.entity_id) == e.reg_id:
            out.add(e.entity_id)
    return out


def stable_key(share_id: str, scoped: "Scoped") -> str:
    """What a receiving home keys its copy on. Derived from the registry id when
    there is one, so renaming the entity on the owner's side does not break the
    other home's automations. Hashed with the share id so it reveals nothing."""
    raw = "%s\x00%s" % (share_id, scoped.reg_id or scoped.entity_id)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def project_state(entity_id: str, state: Optional[str], attrs: Optional[dict],
                  last_changed: Optional[str], access: str, label: Optional[str] = None,
                  key: Optional[str] = None) -> dict:
    """The only shape a holder ever sees for one entity. Built new, never the
    Home Assistant state object, so nothing rides along by accident."""
    allowed = safe_attrs(entity_id)
    a = {k: v for k, v in (attrs or {}).items() if k in allowed}
    if label:
        a["friendly_name"] = label
    return {
        "entity_id": entity_id,
        "key": key or entity_id,
        "domain": domain_of(entity_id),
        "state": state if state is not None else "unavailable",
        "attributes": a,
        "last_changed": last_changed,
        "access": access,
        "actions": actions_for(entity_id, access),
    }


# ------------------------------------------------------------------ people
def norm_code(code: Optional[str]) -> str:
    """Spaces, dashes and case do not matter: "1234 5678" == "12345678"."""
    return re.sub(r"[\s\-]", "", str(code or "")).lower()


def hash_code(share_id: str, code: str) -> str:
    raw = "scifx/code/1\x00%s\x00%s" % (share_id, norm_code(code))
    return hashlib.sha256(raw.encode()).hexdigest()


def new_code() -> str:
    return "".join(secrets.choice("0123456789") for _ in range(CODE_DIGITS))


def check_code_ok(share: Share, code: str, except_id: Optional[str] = None) -> None:
    """An owner-chosen code: 6-32 characters, not already someone else's in this share."""
    c = norm_code(code)
    if not MIN_CODE <= len(c) <= 32:
        raise ValueError(f"A code needs {MIN_CODE} to 32 letters or digits.")
    h = hash_code(share.id, c)
    if any(p.code_sha256 == h and p.removed is None and p.id != except_id for p in share.people):
        raise ValueError("Someone in this share already has that code.")


def add_person(share: Share, name: str, code: Optional[str] = None,
               t: Optional[float] = None) -> Person:
    name = (name or "").strip()[:60]
    if not name:
        raise ValueError("Give the person a name.")
    if len(share.active_people()) >= MAX_PEOPLE:
        raise ValueError("This share has as many people as it can hold.")
    if code and norm_code(code):
        check_code_ok(share, code)
    else:
        taken = {p.code_sha256 for p in share.active_people()}
        while True:
            code = new_code()
            if hash_code(share.id, code) not in taken:
                break
    p = Person(id=new_id("p"), name=name, code_sha256=hash_code(share.id, code),
               code=norm_code(code), added=now() if t is None else t)
    share.people.append(p)
    return p


def remove_person(share: Share, pid: str, t: Optional[float] = None) -> Optional[Person]:
    p = share.person(pid)
    if p is None or p.removed is not None:
        return p
    # Sessions stay, pointing at a removed person: they answer "signed_out"
    # (not just "sign in"), so that device can say why. The cap trims them.
    p.removed = now() if t is None else t
    return p


def hash_session(token: str) -> str:
    return hashlib.sha256(("scifx/session/1\x00" + token).encode()).hexdigest()


def sign_in(share: Share, code: Optional[str], t: Optional[float] = None) -> tuple[str, Person]:
    """A code -> (session token, person). Raises Refused("bad_code").
    Every active person's hash is compared, constant time each, no early exit."""
    h = hash_code(share.id, code or "")
    hit = None
    for p in share.active_people():
        if hmac.compare_digest(h, p.code_sha256):
            hit = p
    if hit is None or not norm_code(code):
        raise Refused("bad_code", 403)
    t = now() if t is None else t
    token = new_secret()
    mine = sorted((k for k, v in share.sessions.items() if v.get("person") == hit.id),
                  key=lambda k: share.sessions[k].get("last") or 0)
    for k in mine[:max(0, len(mine) - MAX_SESSIONS_PER_PERSON + 1)]:
        share.sessions.pop(k, None)    # one person cannot push everyone else out
    if len(share.sessions) >= MAX_SESSIONS:
        oldest = sorted(share.sessions, key=lambda k: share.sessions[k].get("last") or 0)
        for k in oldest[:len(share.sessions) - MAX_SESSIONS + 1]:
            share.sessions.pop(k, None)
    share.sessions[hash_session(token)] = {"person": hit.id, "created": t, "last": t}
    return token, hit


def issue_pass(share: Share, t: Optional[float] = None) -> str:
    """At a counted open of a share that counts opens: the pass that the rest
    of this visit (or this connected home) uses."""
    t = now() if t is None else t
    token = new_secret()
    if len(share.passes) >= MAX_PASSES:
        oldest = sorted(share.passes, key=lambda k: share.passes[k].get("last") or 0)
        for k in oldest[:len(share.passes) - MAX_PASSES + 1]:
            share.passes.pop(k, None)
    share.passes[hash_session(token)] = {"created": t, "last": t}
    return token


def judge_pass(share: Share, token: Optional[str], t: Optional[float] = None) -> None:
    """A share that counts opens needs a pass from a counted open for anything
    past hello. Without it, a forwarded link could be used for ever without
    being opened. Raises Refused("open_first")."""
    if not share.max_uses:
        return
    rec = share.passes.get(hash_session(token or ""))
    if not token or rec is None:
        raise Refused("open_first", 403)
    rec["last"] = now() if t is None else t


def judge_session(share: Share, token: Optional[str]) -> Optional[Person]:
    """Who is this? None when the share does not ask for sign-in.
    Raises Refused("sign_in") with no or unknown session, Refused("signed_out")
    when that person was removed."""
    if not share.auth:
        return None
    if not token:
        raise Refused("sign_in", 401)
    rec = share.sessions.get(hash_session(token))
    if rec is None:
        raise Refused("sign_in", 401)
    p = share.person(rec.get("person"))
    if p is None or p.removed is not None:
        raise Refused("signed_out", 401)
    return p


def whoami(share: Share, token: Optional[str]) -> Optional[Person]:
    """Like judge_session but never raises, and answers even when sign-in is off."""
    if not token:
        return None
    rec = share.sessions.get(hash_session(token))
    p = share.person(rec.get("person")) if rec else None
    return p if p is not None and p.removed is None else None


def sign_out(share: Share, token: Optional[str]) -> bool:
    return share.sessions.pop(hash_session(token or ""), None) is not None


def clean_limits(raw: Optional[dict]) -> dict:
    """Owner input -> stored limits. Raises ValueError with a sentence."""
    out: dict = {}
    for k, v in (raw or {}).items():
        if k not in LIMIT_KEYS or v in (None, "", False):
            continue
        if k == "quiet":
            out[k] = bool(v)
            continue
        if k == "announce_quiet":   # announce-seam: "HH:MM-HH:MM", over midnight when it ends earlier
            a, _, b = str(v).partition("-")
            ma, mb = _hm(a), _hm(b)
            if ma == mb:
                raise ValueError("Quiet hours have to end at another time than they start.")
            out[k] = "%02d:%02d-%02d:%02d" % (divmod(ma, 60) + divmod(mb, 60))
            continue
        if isinstance(v, bool):
            raise ValueError("That setting needs a number.")
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise ValueError("That setting needs a number.") from None
        if k == "every":
            if n not in EVERY_CHOICES:
                raise ValueError("Updates can be live, or every 5 s, 30 s, 1 min or 5 min.")
            if n:
                out[k] = n
        elif k == "watchers":
            if not 1 <= n <= MAX_WATCHERS:
                raise ValueError(f"People watching at once: 1 to {MAX_WATCHERS}.")
            out[k] = n
        elif k == "per_minute":
            if not 5 <= n <= MAX_PER_MINUTE:
                raise ValueError(f"Requests per minute: 5 to {MAX_PER_MINUTE}.")
            out[k] = n
    return out


def clean_history(raw: Optional[dict], t: Optional[float] = None) -> dict:
    """Owner input -> the stored history setting. Raises ValueError with a sentence.
    {"hours": 1|24|168|720}: the last so many hours, rolling.
    {"from": t, "to": t}: one fixed period (seconds since 1970)."""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("History needs a number of hours or a period.")
    if raw.get("hours") not in (None, 0):
        h = raw["hours"]
        if isinstance(h, bool) or h not in HISTORY_HOURS:
            raise ValueError("History can go back 1 hour, 24 hours, 7 days or 30 days.")
        return {"hours": int(h)}
    a, b = raw.get("from"), raw.get("to")
    if a is None and b is None:
        return {}
    if not (_num(a) and _num(b)):
        raise ValueError("A history period needs a start and an end.")
    if b <= a:
        raise ValueError("A history period has to end after it starts.")
    if b - a > HISTORY_MAX_DAYS * 86400:
        raise ValueError(f"A history period can be at most {HISTORY_MAX_DAYS} days.")
    return {"from": float(a), "to": float(b)}


def history_window(share: Share, t: Optional[float] = None) -> tuple[float, float]:
    """The period this share's history covers right now. Raises Refused."""
    t = now() if t is None else t
    h = share.history or {}
    if h.get("hours"):
        return t - h["hours"] * 3600, t
    if h.get("from") is not None and h.get("to") is not None:
        return float(h["from"]), min(float(h["to"]), t)
    raise Refused("no_history")


def judge_history(share: Share, entity_id: Optional[str], start: Optional[float],
                  end: Optional[float], t: Optional[float] = None,
                  bound: Optional[set] = None) -> tuple[float, float, bool]:
    """May the holder read this device's history for this period? Returns
    (start, end, cut): the asked period kept inside the share's window and at
    most HISTORY_SPAN_S long; `cut` is True when it was shortened."""
    if entity_id is not None and (entity_id not in share.scope()
                                  or (bound is not None and entity_id not in bound)):
        raise Refused("out_of_scope")
    if share.presence:
        raise Refused("presence")          # a trail of zones is a trail of where someone was
    if share.stats_only:
        raise Refused("stats_only")
    for x in (start, end):
        if x is not None and not math.isfinite(x):
            raise Refused("history_window", 400)
    lo, hi = history_window(share, t)
    s = lo if start is None else max(float(start), lo)
    e = hi if end is None else min(float(end), hi)
    if e <= s:
        raise Refused("history_window", 400)
    cut = (start is not None and start < lo) or (end is not None and end > hi)
    if e - s > HISTORY_SPAN_S:
        s, cut = e - HISTORY_SPAN_S, True
    return s, e, cut


def make_public(share: Share, limits: Optional[dict] = None) -> None:
    """Turn a share public: every device see-only, sign-in off, and the public
    limits filled in where the owner did not choose their own."""
    share.public = True
    share.auth = False
    for e in share.entities:
        e.access = ACCESS_VIEW
    share.limits = {**PUBLIC_LIMITS, **clean_limits(limits)}


def check_public(share: Share) -> None:
    """A public share must stay see-only. Raises ValueError."""
    if share.public and any(e.access == ACCESS_CONTROL for e in share.entities):
        raise ValueError("A public link can only show devices, not control them.")
    if share.public and share.auth:
        raise ValueError("A public link has no sign-in. Turn off public to ask for codes.")
    if share.public and any(e.access in LIVE_LEVELS for e in share.entities):   # intercom-seam
        raise ValueError("A public link shows camera pictures only, not live video.")
    if share.public and any(e.access == ACCESS_ANNOUNCE for e in share.entities):   # announce-seam
        raise ValueError("A public link can't speak in the house.")


def who_key(addr: Optional[str]) -> str:
    """A source address as limits count it: IPv6 by its /64, since one home or
    phone network hands out a whole /64 and can rotate within it."""
    if not addr:
        return "?"
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return addr
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


class RateLimiter:
    """Requests per (share, address) per minute. In memory, sliding window."""

    def __init__(self, window: float = 60.0):
        self.window = window
        self.hits: dict[tuple[str, str], list[float]] = {}

    def allow(self, share_id: str, who: str, per_minute: Optional[int],
              t: Optional[float] = None) -> bool:
        if not per_minute:
            return True
        t = now() if t is None else t
        key = (share_id, who)
        hits = [x for x in self.hits.get(key, []) if t - x < self.window]
        if len(hits) >= per_minute:
            self.hits[key] = hits
            return False
        hits.append(t)
        self.hits[key] = hits
        if len(self.hits) > 5000:   # forget idle addresses
            self.hits = {k: v for k, v in self.hits.items() if v and t - v[-1] < self.window}
        return True


class AttemptLimiter:
    """Wrong secrets and unknown share ids per source address. 10 misses in 10
    minutes block that address for wrong secrets for 10 minutes; a request with
    the right secret still goes through (one guesser behind a shared address does
    not lock out the people with the link). In memory: a restart forgives."""

    MAX_ADDRESSES = 5000

    def __init__(self, limit: int = 10, window: float = 600.0):
        self.limit, self.window = limit, window
        self.misses: dict[str, list[float]] = {}

    def blocked(self, who: str, t: Optional[float] = None) -> bool:
        t = now() if t is None else t
        hits = [x for x in self.misses.get(who, []) if t - x < self.window]
        if hits:
            self.misses[who] = hits
        else:
            self.misses.pop(who, None)      # no entry kept for addresses that never missed
        return len(hits) >= self.limit

    def miss(self, who: str, t: Optional[float] = None) -> None:
        t = now() if t is None else t
        self.misses.setdefault(who, []).append(t)
        if len(self.misses) > self.MAX_ADDRESSES:
            self.misses = {k: v for k, v in self.misses.items() if v and t - v[-1] < self.window}
            while len(self.misses) > self.MAX_ADDRESSES:
                self.misses.pop(next(iter(self.misses)))


class CodeGuard:
    """Wrong codes (sign-in and "type your code again"), counted three ways:

    - per share and address: 10 in 10 minutes stop that address trying codes on that share;
    - per share, from anywhere: 20 in an hour pause sign-in on that share for an hour,
      doubling each time it trips again within a day (at most a day). People already
      signed in keep working. `miss` returns "share" when this trips, so the owner is told;
    - per person, for a code typed again: 5 wrong ones and that person's sessions end.

    In memory: a restart forgives, but no faster than the pauses allow guessing anyway."""

    ADDR_LIMIT, ADDR_WINDOW = 10, 600.0
    SHARE_LIMIT, SHARE_WINDOW = 20, 3600.0
    PAUSE_S, PAUSE_MAX_S = 3600.0, 86400.0
    PERSON_LIMIT = 5
    MAX_KEYS = 5000

    def __init__(self) -> None:
        self.addr: dict[tuple[str, str], list[float]] = {}
        self.share: dict[str, list[float]] = {}
        self.paused: dict[str, tuple[float, float]] = {}     # share -> (until, pause length)
        self.person: dict[tuple[str, str], int] = {}

    def blocked(self, share_id: str, who: str, t: Optional[float] = None) -> Optional[float]:
        """None when codes may be tried, else until when (seconds since 1970)."""
        t = now() if t is None else t
        p = self.paused.get(share_id)
        if p and t < p[0]:
            return p[0]
        hits = [x for x in self.addr.get((share_id, who), []) if t - x < self.ADDR_WINDOW]
        if hits:
            self.addr[(share_id, who)] = hits
        else:
            self.addr.pop((share_id, who), None)
        if len(hits) >= self.ADDR_LIMIT:
            return hits[0] + self.ADDR_WINDOW
        return None

    def miss(self, share_id: str, who: str, t: Optional[float] = None) -> Optional[str]:
        """A wrong code. Returns "share" when this one paused sign-in on the share."""
        t = now() if t is None else t
        self.addr.setdefault((share_id, who), []).append(t)
        hits = [x for x in self.share.get(share_id, []) if t - x < self.SHARE_WINDOW] + [t]
        self.share[share_id] = hits
        self._trim(t)
        if len(hits) >= self.SHARE_LIMIT:
            last = self.paused.get(share_id)
            length = self.PAUSE_S
            if last and t - last[0] < self.PAUSE_MAX_S:
                length = min(last[1] * 2, self.PAUSE_MAX_S)
            self.paused[share_id] = (t + length, length)
            self.share[share_id] = []
            return "share"
        return None

    def confirm_miss(self, share_id: str, person_id: str) -> bool:
        """A wrong code typed again. True when the person's sessions must end."""
        k = (share_id, person_id)
        self.person[k] = self.person.get(k, 0) + 1
        if self.person[k] >= self.PERSON_LIMIT:
            self.person.pop(k, None)
            return True
        return False

    def confirm_ok(self, share_id: str, person_id: str) -> None:
        self.person.pop((share_id, person_id), None)

    def _trim(self, t: float) -> None:
        if len(self.addr) > self.MAX_KEYS:
            self.addr = {k: v for k, v in self.addr.items() if v and t - v[-1] < self.ADDR_WINDOW}
            while len(self.addr) > self.MAX_KEYS:
                self.addr.pop(next(iter(self.addr)))


def end_sessions(share: Share, person_id: str) -> int:
    """Every session of one person, ended. Returns how many."""
    gone = [k for k, v in share.sessions.items() if v.get("person") == person_id]
    for k in gone:
        share.sessions.pop(k, None)
    return len(gone)


# ------------------------------------------------------------------ signing
def sign(private_key: Any, share: Share) -> str:
    """Sign the share's access-deciding part (entity ids included)."""
    return base64.b64encode(private_key.sign(share.signed_part())).decode()


# ------------------------------------------------------------------ home to home
# A receiving home never sends the link secret. Both homes prove their keys before
# anything about the share is said, and the secret only ever goes into a key that
# both sides work out on their own:
#
#   1. GET  hello   X-Scifx-Home: H, X-Scifx-Nonce: nR        (no secret)
#      <- {"home_key": O, "challenge": nO, "proof"}      proof = O signs HELLO_DOMAIN | sid | nR | nO | H
#   2. POST home    {"key": H, "nonce": nR, "challenge": nO, "proof", "mac"}
#                                       proof = H signs HOME_DOMAIN | sid | nR | nO | O | H
#                                       mac   = HMAC(K, "scifx/home-secret/1")
#      K = HMAC(sha256 of the secret, LINK_DOMAIN | sid | nR | nO | H | O)
#      <- {"token"} with X-Scifx-Mac
#   3. every later request: X-Scifx-Home-Token, X-Scifx-Seq and X-Scifx-Mac over the
#      method, path, query, body, session and pass; every reply and every streamed
#      event carries a MAC under K too.
#
# Both nonces and both keys are in every proof and in K. Someone at a taken-over
# address who forwards the challenge to the real home gets a reply bound to the real
# home's key and the receiving home's key, but cannot work out K without the secret:
# it can pass the traffic along or cut it, never read the secret, change a reply or
# make a request of its own. A phone page is not a home: it sends the secret in
# X-Scifx-Key, over HTTPS, to the address it opened.
HELLO_DOMAIN = b"scifx/hello/1\x00"
HOME_DOMAIN = b"scifx/home-proof/1\x00"
NOT_HERE_DOMAIN = b"scifx/not-here/1\x00"
LINK_DOMAIN = b"scifx/link/1\x00"
MAX_HOME_TOKENS = 20
CHALLENGE_S = 120.0
NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


def is_key_hex(x: Any) -> bool:
    return isinstance(x, str) and len(x) == 64 and all(c in "0123456789abcdef" for c in x)


def is_nonce(x: Any) -> bool:
    return isinstance(x, str) and bool(NONCE_RE.match(x))


def _join(domain: bytes, *parts: str) -> bytes:
    return domain + b"\x00".join(p.encode() for p in parts)


def _sign(private_key: Any, msg: bytes) -> str:
    return base64.b64encode(private_key.sign(msg)).decode()


def _check(pub_hex: str, msg: bytes, proof: Optional[str]) -> bool:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if not isinstance(proof, str) or not is_key_hex(pub_hex):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(base64.b64decode(proof), msg)
        return True
    except Exception:  # noqa: BLE001 - any failure is "not proven"
        return False


def hello_proof(private_key: Any, share_id: str, nonce: str, challenge: str, home_hex: str) -> str:
    """The owner's answer to a receiving home: whoever answers holds the owner key."""
    return _sign(private_key, _join(HELLO_DOMAIN, share_id, nonce, challenge, home_hex))


def check_hello_proof(owner_hex: str, share_id: str, nonce: str, challenge: str, home_hex: str,
                      proof: Optional[str]) -> bool:
    return _check(owner_hex, _join(HELLO_DOMAIN, share_id, nonce, challenge, home_hex), proof)


def home_proof(private_key: Any, share_id: str, nonce: str, challenge: str, owner_hex: str, home_hex: str) -> str:
    """The receiving home's answer to the owner's challenge."""
    return _sign(private_key, _join(HOME_DOMAIN, share_id, nonce, challenge, owner_hex, home_hex))


def check_home_proof(home_hex: str, share_id: str, nonce: str, challenge: str, owner_hex: str,
                     proof: Optional[str]) -> bool:
    if not challenge or not nonce:
        return False
    return _check(home_hex, _join(HOME_DOMAIN, share_id, nonce, challenge, owner_hex, home_hex), proof)


def not_here_proof(private_key: Any, share_id: str, nonce: str, challenge: str, home_hex: str) -> str:
    """The owner's word, to a home that proved its key, that its link is not valid here
    (a new link was made, or the share is gone). Bound to that home's fresh nonce and the
    owner's one-time challenge, so it cannot be replayed or sent by whoever answers at
    the address: only then does the home stop for good instead of trying again (1.0.2)."""
    return _sign(private_key, _join(NOT_HERE_DOMAIN, share_id, nonce, challenge, home_hex))


def check_not_here_proof(owner_hex: str, share_id: str, nonce: str, challenge: str, home_hex: str,
                         proof: Optional[str]) -> bool:
    if not challenge or not nonce:
        return False
    return _check(owner_hex, _join(NOT_HERE_DOMAIN, share_id, nonce, challenge, home_hex), proof)


def conn_key(secret_sha256: str, share_id: str, nonce: str, challenge: str, home_hex: str, owner_hex: str) -> bytes:
    """The key of one home-to-home connection. Only the two homes can make it: it
    needs the link secret (the owner keeps its sha256, the other home the secret)."""
    return hmac.new(bytes.fromhex(secret_sha256),
                    _join(LINK_DOMAIN, share_id, nonce, challenge, home_hex, owner_hex), hashlib.sha256).digest()


def _mac(k: bytes, *parts: Any) -> str:
    msg = b"\x00".join(p if isinstance(p, bytes) else str(p if p is not None else "").encode() for p in parts)
    return base64.urlsafe_b64encode(hmac.new(k, msg, hashlib.sha256).digest()).decode().rstrip("=")


def home_mac(k: bytes) -> str:
    """Shows the other home made K, so it holds the secret, without sending it."""
    return _mac(k, b"scifx/home-secret/1")


def canon_query(q: Any) -> str:
    return "&".join("%s=%s" % (a, b) for a, b in sorted((str(a), str(b)) for a, b in dict(q or {}).items()))


def req_mac(k: bytes, method: str, path: str, query: Any, seq: Any, body: bytes,
            session: Optional[str] = None, pass_token: Optional[str] = None) -> str:
    return _mac(k, b"scifx/req/1", method.upper(), path, canon_query(query), seq,
                hashlib.sha256(body or b"").hexdigest(), session or "", pass_token or "")


def resp_mac(k: bytes, request_mac: str, status: int, body: bytes) -> str:
    return _mac(k, b"scifx/resp/1", request_mac, status, hashlib.sha256(body or b"").hexdigest())


def event_mac(k: bytes, request_mac: str, n: int, event: str, data: str) -> str:
    return _mac(k, b"scifx/event/1", request_mac, n, event, data)


def same(a: Optional[str], b: Optional[str]) -> bool:
    return isinstance(a, str) and isinstance(b, str) and hmac.compare_digest(a, b)


def home_required(share: Share) -> bool:
    """Does every request need the pinned home's proof? A co-owned share always does."""
    return bool(share.home_only or share.co_owner)


def pin_home(share: Share, key: str, authorities: tuple, t: Optional[float] = None,
             authority: Optional[str] = None, n: Optional[int] = None) -> bool:
    """A home that proved `key` (named by `authorities`: its name, and any earlier
    name its key events carry). Pins it on first use; returns True when it was pinned now. Raises Refused when another home
    holds the link, or when the share is co-owned by a different home."""
    if share.co_owner and share.co_owner not in authorities:
        raise Refused("not_co_owner", 403)
    if share.home_key:
        if not hmac.compare_digest(share.home_key, key):
            raise Refused("other_home", 403)
        return False
    share.home_key, share.home_pinned = key, now() if t is None else t
    share.home_authority, share.home_n = authority, (n if authority else None)
    return True


def rekey_home(share: Share, key: str, authority: str, n: int) -> None:
    """The pinned home rotated its key and proved it (the CALLER checked its key
    events carry the pinned key forward, `recovery.successor`). Same home, new key:
    tokens for the old key stop working."""
    share.home_key, share.home_authority, share.home_n = key, authority, n
    share.homes = {k: v for k, v in share.homes.items() if v.get("key") == key}


def issue_home_token(share: Share, key: str, name: Optional[str] = None, t: Optional[float] = None,
                     pending: bool = False) -> str:
    t = now() if t is None else t
    token = new_secret()
    mine = sorted(share.homes, key=lambda k: share.homes[k].get("last") or 0)
    for k in mine[:max(0, len(mine) - MAX_HOME_TOKENS + 1)]:
        share.homes.pop(k, None)
    rec = {"key": key, "name": (name or "")[:60] or None, "created": t, "last": t}
    if pending:
        rec["pending"] = True
    share.homes[hash_session(token)] = rec
    return token


def judge_home(share: Share, token: Optional[str], t: Optional[float] = None,
               pending_ok: bool = False) -> Optional[dict]:
    """The proven home behind a request, or None when it sent no token. A token
    that is unknown, or for a key that is no longer the pinned one, is refused:
    the home proves itself again. A home that proved its key on a sign-in share
    but has not signed in yet is not pinned (`pending`): it may only say hello
    and sign in (`pending_ok`)."""
    if not token:
        return None
    rec = share.homes.get(hash_session(token))
    pending = rec is not None and rec.get("pending") and not share.home_key
    if rec is None or (not pending and (not share.home_key or rec.get("key") != share.home_key)):
        raise Refused("home_proof", 401)
    if pending and not pending_ok:
        raise Refused("sign_in", 401)
    rec["last"] = now() if t is None else t
    return rec


def drop_home_token(share: Share, token: Optional[str]) -> Optional[dict]:
    return share.homes.pop(hash_session(token or ""), None)


def forget_home(share: Share) -> None:
    """The owner lets the link go to a home again (the next one to prove is pinned)."""
    share.home_key = share.home_pinned = share.home_authority = share.home_n = None
    share.homes = {}


def home_row(share: Share, authority_of=None) -> dict:
    """What the owner sees about the receiving home. `authority_of(key_hex)` names it."""
    auth = share.home_authority
    if share.home_key and not auth and authority_of is not None:
        try:
            auth = authority_of(share.home_key)
        except Exception:  # noqa: BLE001
            auth = None
    names = [r.get("name") for r in share.homes.values() if r.get("key") == share.home_key and r.get("name")]
    last = max((r.get("last") or 0 for r in share.homes.values() if r.get("key") == share.home_key), default=0)
    return {"key_id": share.home_key[:16] if share.home_key else None, "authority": auth,
            "name": names[-1] if names else None, "pinned": iso(share.home_pinned), "key_n": share.home_n,
            "last_seen": iso(last or None), "required": home_required(share), "co_owner": share.co_owner}


def clean_authority(raw: Any) -> str:
    """`scifx://<authority>[/...]` or `<authority>` -> the authority. ValueError."""
    a = str(raw or "").strip()
    if a.startswith("scifx://"):
        a = a[8:].split("/", 1)[0]
    a = a.lower()
    if not re.fullmatch(r"[a-z2-7]{32}", a):      # the first key's name: 32 base32 characters, nothing else
        raise ValueError("Name the other home by its authority (Xenia panel → This home): 32 letters and digits.")
    return a


def verify(public_key: Any, share: Share) -> bool:
    if not share.signature:
        return False
    try:
        public_key.verify(base64.b64decode(share.signature), share.signed_part())
        return True
    except Exception:  # noqa: BLE001 - any failure is "not verified"
        return False


# ------------------------------------------------------------------ links
def make_link(base_url: str, share_id: str, secret: str) -> str:
    """The secret rides in the #fragment: browsers never send it to a server,
    so it is not in any access log, proxy log or Referer header."""
    return "%s/scifx-share/%s#k=%s" % (base_url.rstrip("/"), share_id, secret)


def parse_link(link: str) -> tuple[str, str, str]:
    """`<base>/scifx-share/<id>#k=<secret>` -> (base, id, secret). Raises ValueError."""
    link = (link or "").strip()
    if "#k=" not in link or "/scifx-share/" not in link:
        raise ValueError("That does not look like a Xenia share link.")
    head, secret = link.split("#k=", 1)
    base, sid = head.split("/scifx-share/", 1)
    sid = sid.strip("/")
    if not base.startswith(("http://", "https://")) or not sid or not secret:
        raise ValueError("That does not look like a Xenia share link.")
    if base.startswith("http://") and not local_host(base):
        raise ValueError("That link is not encrypted (http). Share links outside the home network must use https.")
    return base.rstrip("/"), sid, secret


def local_host(base: str) -> bool:
    """A link may be plain http only inside the home network: a private or
    loopback address, a `.local` name, or a name without dots."""
    host = urlsplit(base).hostname or ""
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return host.endswith(".local") or "." not in host


# ------------------------------------------------------------------ scoping
# Keys a clamp may hold: numbers an action passes through. Only those the
# entity's own actions take are accepted, so a clamp always means something.
CLAMP_KEYS = frozenset({"temperature", "target_temp_high", "target_temp_low", "humidity",
                        "brightness_pct", "position", "percentage", "value", "volume_level"})
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MAX_WINDOWS = 14
PRESENCE_DOMAINS = frozenset({"person", "device_tracker"})
STATS_HOURS = (24, 168)
CRED_KINDS = ("wifi",)
WIFI_SECURITY = ("WPA", "WEP", "nopass")
MAX_CREDENTIALS = 4


def cap_entities(ents: list[dict]) -> tuple[list[dict], int]:
    """The devices a share keeps, each once, and how many were cut past MAX_ENTITIES."""
    seen, out = set(), []
    for e in ents:
        if e["entity_id"] not in seen:
            seen.add(e["entity_id"])
            out.append(e)
    return out[:MAX_ENTITIES], max(0, len(out) - MAX_ENTITIES)


def cut_sentence(cut: int) -> str:
    """What the owner reads when a share was cut. Empty when nothing was."""
    if not cut:
        return ""
    return (f"Only the first {MAX_ENTITIES} devices are shared. A share holds at most {MAX_ENTITIES}, "
            f"so {cut} {'was' if cut == 1 else 'were'} left out.")


def clean_clamp(entity_id: str, raw: Any) -> dict:
    """Owner input -> {key: [low, high]}. Raises ValueError with a sentence."""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("A limit needs a setting and a range.")
    takes = {k for _, keys in ACTIONS.get(domain_of(entity_id), {}).values() for k in keys}
    out = {}
    for k, v in raw.items():
        if k not in CLAMP_KEYS or k not in takes:
            raise ValueError(f"{k} can't be limited on {entity_id}.")
        if not (isinstance(v, (list, tuple)) and len(v) == 2 and all(_num(x) and math.isfinite(x) for x in v)
                and v[0] <= v[1]):
            raise ValueError("A limit needs a lowest and a highest value, lowest first.")
        out[k] = [v[0], v[1]]
    return out


def _hm(text: Any) -> int:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(text or "").strip())
    if not m:
        raise ValueError("A time looks like 12:00 or 07:30.")
    return int(m.group(1)) * 60 + int(m.group(2))


def clean_windows(raw: Any) -> list:
    """Owner input -> [{"days": [...], "from": "HH:MM", "to": "HH:MM"}]. A window
    that ends before it starts runs over midnight (22:00-06:00)."""
    if not raw:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_WINDOWS:
        raise ValueError(f"Up to {MAX_WINDOWS} time windows.")
    out = []
    for w in raw:
        if not isinstance(w, dict):
            raise ValueError("A time window needs days, a start and an end.")
        days = w.get("days") or list(DAYS)
        if not isinstance(days, list) or not days or any(d not in DAYS for d in days):
            raise ValueError("Days are mon, tue, wed, thu, fri, sat, sun.")
        a, b = _hm(w.get("from")), _hm(w.get("to"))
        if a == b:
            raise ValueError("A time window has to end at another time than it starts.")
        out.append({"days": [d for d in DAYS if d in days],
                    "from": "%02d:%02d" % divmod(a, 60), "to": "%02d:%02d" % divmod(b, 60)})
    return out


def in_windows(windows: list, local) -> bool:
    """Is `local` (an aware datetime in the home's zone) inside one of them?"""
    wd, prev = DAYS[local.weekday()], DAYS[(local.weekday() - 1) % 7]
    m = local.hour * 60 + local.minute
    for w in windows:
        a, b = _hm(w["from"]), _hm(w["to"])
        if a < b:
            if wd in w["days"] and a <= m < b:
                return True
        elif (wd in w["days"] and m >= a) or (prev in w["days"] and m < b):
            return True
    return False


def next_opening(windows: list, local):
    """The next time one of them opens after `local`, in the same zone, or None."""
    from datetime import datetime as _dt, timedelta
    best = None
    for d in range(0, 8):
        day = (local + timedelta(days=d)).date()
        for w in windows:
            if DAYS[day.weekday()] not in w["days"]:
                continue
            h, mi = divmod(_hm(w["from"]), 60)
            start = _dt(day.year, day.month, day.day, h, mi, tzinfo=local.tzinfo)
            if start > local and (best is None or start < best):
                best = start
        if best is not None:
            return best
    return best


def _zone(zone: Optional[str]):
    from datetime import timezone as _tz
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(zone) if zone else _tz.utc
    except Exception:  # noqa: BLE001 - an unknown zone name: judge in UTC rather than not at all
        return _tz.utc


def window_closes(windows: list, t: float, zone: Optional[str] = None) -> Optional[float]:
    """When the window that is open at `t` closes (seconds since 1970), or None when
    none is open. A window over midnight closes the next day."""
    from datetime import datetime as _dt, timedelta
    local = _dt.fromtimestamp(t, _zone(zone))
    wd, prev = DAYS[local.weekday()], DAYS[(local.weekday() - 1) % 7]
    m = local.hour * 60 + local.minute
    best = None
    for w in windows:
        a, b = _hm(w["from"]), _hm(w["to"])
        day = None
        if a < b:
            if wd in w["days"] and a <= m < b:
                day = local.date()
        elif wd in w["days"] and m >= a:
            day = local.date() + timedelta(days=1)
        elif prev in w["days"] and m < b:
            day = local.date()
        if day is None:
            continue
        h, mi = divmod(b, 60)
        end = _dt(day.year, day.month, day.day, h, mi, tzinfo=local.tzinfo).timestamp()
        best = end if best is None else min(best, end)
    return best


def judge_windows(person: Optional[Person], t: Optional[float] = None, zone: Optional[str] = None) -> None:
    """Refuses a person outside their time windows, saying when they open."""
    if person is None or not person.windows:
        return
    from datetime import datetime as _dt
    local = _dt.fromtimestamp(now() if t is None else t, _zone(zone))
    if in_windows(person.windows, local):
        return
    nxt = next_opening(person.windows, local)
    if nxt is None:
        raise Refused("outside_window", 403)
    when = ("today" if nxt.date() == local.date() else
            "tomorrow" if (nxt.date() - local.date()).days == 1 else DAY_NAMES[nxt.weekday()])
    raise Refused("outside_window", 403, "Your access opens %s at %s." % (when, nxt.strftime("%H:%M")),
                  {"opens_at": iso(nxt.timestamp()), "opens_local": nxt.isoformat()})


def clean_opens_on(raw: Any, label: Optional[str] = None) -> dict:
    """{"entity_id", "state"} -> stored, with the entity's name to say in a refusal."""
    if not raw:
        return {}
    if not isinstance(raw, dict) or not isinstance(raw.get("entity_id"), str) or "." not in raw["entity_id"]:
        raise ValueError("Access that opens on an event needs a device and a state.")
    state = str(raw.get("state") or "").strip()
    if not state or len(state) > 60:
        raise ValueError("Access that opens on an event needs the state it opens on.")
    out = {"entity_id": raw["entity_id"], "state": state}
    if label:
        out["label"] = str(label)[:80]
    return out


def clean_presence(raw: Any) -> Optional[str]:
    if raw in (None, "", False):
        return None
    if raw != "zone":
        raise ValueError("Presence can be shared as a zone only.")
    return "zone"


def clean_stats(raw: Any) -> dict:
    if not raw:
        return {}
    if not isinstance(raw, dict) or raw.get("every", "hour") != "hour":
        raise ValueError("Summaries are made per hour.")
    hours = raw.get("hours") or 24
    if hours not in STATS_HOURS:
        raise ValueError("Summaries cover the last 24 hours or the last 7 days.")
    return {"every": "hour", "hours": int(hours)}


def clean_credentials(raw: Any) -> list:
    """Owner input -> stored credentials (the secret kept owner side). ValueError."""
    if not raw:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_CREDENTIALS:
        raise ValueError(f"Up to {MAX_CREDENTIALS} credentials in one share.")
    out = []
    for c in raw:
        if not isinstance(c, dict) or c.get("kind") not in CRED_KINDS:
            raise ValueError("A credential is a Wi-Fi network for now.")
        ssid = str(c.get("ssid") or "")
        sec = c.get("security") or ("nopass" if not c.get("secret") else "WPA")
        secret = str(c.get("secret") or "")
        if not 1 <= len(ssid.encode()) <= 32:
            raise ValueError("A Wi-Fi name is 1 to 32 characters.")
        if sec not in WIFI_SECURITY:
            raise ValueError("Wi-Fi security is WPA, WEP or none.")
        if sec == "WPA" and not 8 <= len(secret) <= 63:
            raise ValueError("A WPA password is 8 to 63 characters.")
        if sec == "nopass":
            secret = ""
        out.append({"id": c.get("id") or new_id("c"), "kind": "wifi", "ssid": ssid, "security": sec,
                    "secret": secret, "label": str(c.get("label") or "Wi-Fi")[:60]})
    return out


def credential_public(c: dict) -> dict:
    """What anyone allowed to open the share sees before asking for the secret."""
    return {"id": c["id"], "kind": c["kind"], "label": c.get("label"), "ssid": c.get("ssid"),
            "security": c.get("security")}


def wifi_qr_text(c: dict) -> str:
    """The text a phone camera reads to join a network (the de-facto WIFI: scheme)."""
    def esc(x: str) -> str:
        return re.sub(r'([\\;,:"])', r"\\\1", x or "")
    return "WIFI:T:%s;S:%s;P:%s;;" % (c.get("security") or "nopass", esc(c.get("ssid")), esc(c.get("secret")))


def check_scoping(share: Share) -> None:
    """The share settings that only make sense together. Raises ValueError."""
    doms = {domain_of(e.entity_id) for e in share.entities}
    if any(e.confirm for e in share.entities) and not share.auth:
        raise ValueError("Asking for the code again needs sign-in with codes.")
    if share.presence:
        if not doms <= PRESENCE_DOMAINS:
            raise ValueError("A zone-only share holds people and trackers only.")
        if any(e.access == ACCESS_CONTROL for e in share.entities) or share.history:
            raise ValueError("A zone-only share is see-only and has no history.")
    if share.stats_only:
        if doms != {"sensor"}:
            raise ValueError("Summaries are for sensors with numbers.")
        if any(e.access == ACCESS_CONTROL for e in share.entities) or share.history:
            raise ValueError("A summaries share is see-only and shows no history.")
    if share.public and share.credentials:
        raise ValueError("A public link can't carry a Wi-Fi password.")
    if share.opens_on and not any(e.access == ACCESS_CONTROL for e in share.entities):
        raise ValueError("Access that opens on an event needs something to control.")
    # intercom-seam: live video and talk are for cameras; talking needs sign-in with codes.
    for e in share.entities:
        if e.access in LIVE_LEVELS and domain_of(e.entity_id) != "camera":
            raise ValueError("Watch live and talk are for cameras only.")
        if e.access in LIVE_LEVELS and (share.public or share.stats_only or share.presence):
            raise ValueError("This kind of share shows camera pictures only, not live video.")
        if e.access == ACCESS_TALK and not share.auth:
            raise ValueError("Talking through a camera needs sign-in with codes.")
    # announce-seam: spoken messages are for speakers, never on a public, summaries or zone
    # share, and need sign-in with codes so every message carries a name.
    for e in share.entities:
        if e.access == ACCESS_ANNOUNCE and domain_of(e.entity_id) not in SPEAKER_DOMAINS:
            raise ValueError("Messages can be spoken on speakers only.")
        if e.access == ACCESS_ANNOUNCE and (share.public or share.stats_only or share.presence):
            raise ValueError("This kind of share can't speak in the house.")
        if e.access == ACCESS_ANNOUNCE and not share.auth:
            raise ValueError("Speaking in the house needs sign-in with codes.")
    for p in share.people:
        if p.windows and not share.auth:
            raise ValueError("Time windows per person need sign-in with codes.")
    check_co_owned(share)


def check_co_owned(share: Share) -> None:
    """Two owners of one device: the co-owner home has the same standing as this
    one under the share -- full control, no end, no count, no conditions. A
    co-owned share is never narrowed in place (that would lock the other owner
    out silently): withdraw co-ownership first, which the other home is told."""
    if not share.co_owner:
        return
    if share.public or share.stats_only or share.presence or share.opens_on or share.auth:
        raise ValueError("A co-owned share is full control for one other home: no public link, codes, "
                         "conditions or summaries.")
    if share.until is not None or share.max_uses:
        raise ValueError("A co-owned share has no end and no count. Withdraw co-ownership first.")
    if not share.entities or any(e.access != ACCESS_CONTROL or e.clamp or e.confirm for e in share.entities):
        raise ValueError("Co-owners control everything in the share, without limits. "
                         "Withdraw co-ownership before narrowing it.")


def project_for(share: Share, sc: Optional[Scoped], state: Optional[str], attrs: Optional[dict],
                last_changed: Optional[str]) -> dict:
    """project_state with what the share's own settings change: a clamp narrows
    min/max so the holder's slider (or the other home's thermostat) stops there;
    a zone-only share shows home / away / a zone and nothing else."""
    access = sc.access if sc else ACCESS_VIEW
    eid = sc.entity_id if sc else ""
    if share.presence and domain_of(eid) in PRESENCE_DOMAINS:
        st = {"home": "home", "not_home": "away"}.get(state or "", state)
        a = {k: v for k, v in (attrs or {}).items() if k == "friendly_name"}
        out = project_state(eid, st, a, None, access, sc.label if sc else None,
                            stable_key(share.id, sc) if sc else None)
        out["presence"] = "zone"
        return out
    out = project_state(eid, state, attrs, last_changed, access, sc.label if sc else None,
                        stable_key(share.id, sc) if sc else None)
    if sc is not None and sc.clamp:
        a = out["attributes"]
        t = sc.clamp.get("temperature")
        if t:
            a["min_temp"] = max(a.get("min_temp", t[0]), t[0]) if _num(a.get("min_temp")) else t[0]
            a["max_temp"] = min(a.get("max_temp", t[1]), t[1]) if _num(a.get("max_temp")) else t[1]
        h = sc.clamp.get("humidity")
        if h:
            a["min_humidity"], a["max_humidity"] = h[0], h[1]
        v = sc.clamp.get("value")
        if v:
            a["min"], a["max"] = v[0], v[1]
        out["clamp"] = dict(sc.clamp)
        blocked = clamp_blocked(sc)
        out["actions"] = [x for x in out["actions"] if x not in blocked]
    if sc is not None and sc.confirm:
        out["confirm"] = True
    return out


def buckets(points: list, start: float, end: float, every: int = 3600) -> list[dict]:
    """Numeric points [{"t", "s"}] -> per-period {from, min, mean, max}. The mean
    is time-weighted (a reading counts for as long as it held); a period with no
    number in it is left out, never filled with a guess."""
    first = math.floor(start / every) * every
    edges = list(range(int(first), int(end) + every, every))
    vals = []
    for p in points:
        try:
            v = float(p.get("s"))
        except (TypeError, ValueError):
            v = None
        if v is not None and not math.isfinite(v):
            v = None
        vals.append((p.get("t") or start, v))
    out = []
    for i in range(len(edges) - 1):
        lo, hi = edges[i], min(edges[i + 1], end)
        if hi <= lo:
            continue
        mn, mx, wsum, tsum = None, None, 0.0, 0.0
        for j, (t, v) in enumerate(vals):
            t2 = vals[j + 1][0] if j + 1 < len(vals) else end
            a, b = max(t, lo), min(t2, hi)
            if b <= a or v is None:
                continue
            mn = v if mn is None else min(mn, v)
            mx = v if mx is None else max(mx, v)
            wsum += v * (b - a)
            tsum += b - a
        if tsum > 0:
            out.append({"from": lo, "min": round(mn, 3), "mean": round(wsum / tsum, 3), "max": round(mx, 3)})
    return out


# ------------------------------------------------------------------ the link's address
ADDRESS_MODES = ("auto", "external", "internal", "custom")
MAX_ADDRESS = 200


def clean_address(raw: Any) -> dict:
    """Owner input -> the stored address choice. Raises ValueError with a sentence.
    A custom address is an https domain name with an optional port, nothing else:
    no path, query, fragment or user name, never a home address."""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("Choose which address the link uses.")
    mode = raw.get("mode") or "auto"
    if mode not in ADDRESS_MODES:
        raise ValueError("Choose automatic, outside address, home network or your own https address.")
    if mode == "auto":
        return {}
    if mode != "custom":
        return {"mode": mode}
    return {"mode": "custom", "url": clean_custom_url(raw.get("url"))}


def clean_custom_url(url: Any) -> str:
    """`https://name.example[:port]` or ValueError. The one place a typed address is judged."""
    bad = "Type your own address as https://your.domain (with a port if it needs one), and nothing after it."
    if not isinstance(url, str) or not url.strip() or len(url.strip()) > MAX_ADDRESS:
        raise ValueError(bad)
    u = url.strip().rstrip("/")
    if not u.lower().startswith("https://"):
        raise ValueError("Your own address must start with https://, so links are encrypted.")
    try:
        parts = urlsplit(u)
        port = parts.port
    except ValueError:
        raise ValueError(bad) from None
    host = (parts.hostname or "").lower()
    if parts.path or parts.query or parts.fragment or parts.username or parts.password or "@" in parts.netloc:
        raise ValueError(bad)
    if not host or "." not in host or host.endswith(".") or len(host) > 253:
        raise ValueError(bad)
    try:
        ipaddress.ip_address(host.strip("[]"))
        raise ValueError("Use a domain name, not a number address: certificates are made for names.")
    except ValueError as err:
        if "domain name" in str(err):
            raise
    if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in host.split(".")):
        raise ValueError(bad)
    if local_host("https://" + host):
        raise ValueError("That is a home network name. Use the name people reach you at from outside.")
    return "https://" + host + (f":{port}" if port and port != 443 else "")


def link_base(share: Share, urls: dict) -> tuple[Optional[str], Optional[str]]:
    """The address this share's link carries, from the home's addresses (`ws.base_urls`):
    (base, None) or (None, why there is none)."""
    a = share.address or {}
    mode = a.get("mode") or "auto"
    if mode == "external":
        if urls.get("external"):
            return urls["external"], None
        return None, "This home has no outside address set, so a link that must use it can't be made."
    if mode == "internal":
        if urls.get("internal"):
            return urls["internal"], None
        return None, "This home has no home network address set."
    if mode == "custom":
        try:
            return clean_custom_url(a.get("url")), None
        except ValueError as err:
            return None, str(err)
    if urls.get("base"):
        return urls["base"], None
    return None, "Home Assistant has no address to put in the link. Set one in Settings > System > Network."


# ------------------------------------------------------------------ bringing a share back
def again_from(old: Share, label: str, t: Optional[float] = None,
               until: Optional[float] = None) -> tuple[Share, str, list]:
    """Share again: a NEW share with the old one's devices, access, limits, people,
    times and settings, under a new id and a newly made secret. The old share is not
    touched: its link stays dead. People are copied with their codes, hashed again for
    the new share; nobody is signed in (no session, pass or home token is copied, and
    no home is pinned). Returns (share, secret, people who could not be copied)."""
    t = now() if t is None else t
    secret = new_secret()
    s = Share(id=new_id(), label=(label or old.label).strip()[:80] or old.label, kind=old.kind,
              entities=[Scoped(entity_id=e.entity_id, access=e.access, reg_id=e.reg_id, label=e.label,
                               clamp=json.loads(json.dumps(e.clamp or {})), confirm=bool(e.confirm))
                        for e in old.entities],
              secret_sha256=hash_secret(secret), secret=secret, created=t, valid_from=t, until=until,
              max_uses=old.max_uses, layout=json.loads(json.dumps(old.layout or [])),
              source=dict(old.source) if isinstance(old.source, dict) else None,
              auth=bool(old.auth), public=bool(old.public), limits=dict(old.limits or {}),
              allow_custom=bool(old.allow_custom), opens_on=dict(old.opens_on or {}), presence=old.presence,
              stats_only=dict(old.stats_only or {}),
              credentials=[dict(c, id=new_id("c")) for c in (old.credentials or [])],
              home_only=bool(old.home_only), address=dict(old.address or {}),
              back_on=old.back_on if old.back_on in BACK_ON else "new")
    h = old.history or {}
    if h.get("hours"):
        s.history = {"hours": h["hours"]}
    elif h.get("from") is not None and h.get("to") is not None and h["to"] > t - HISTORY_MAX_DAYS * 86400:
        s.history = {"from": h["from"], "to": h["to"]}
    left = []
    for p in old.active_people():
        try:
            np_ = add_person(s, p.name, p.code or None, t)
        except ValueError:
            np_ = add_person(s, p.name, None, t)
            left.append(p.name)
        np_.windows = json.loads(json.dumps(p.windows or []))
    return s, secret, left


def new_link(share: Share, t: Optional[float] = None, by: str = "panel") -> tuple[str, dict]:
    """"New link" and "Turn on with a new link": the SAME share (id, settings, people,
    history) under a newly made secret, so the old link and the old secret never work
    again. People keep their codes (a code is tied to the share id, not the link), but
    everything handed out under the old secret is dropped: sessions (people sign in
    again), open passes, proven-home tokens and the pinned home (a home pastes the new
    link and is pinned again; a co-owner stays named, so only that home can). The CALLER
    signs it and writes the rollback guard's journal. Returns (secret, what was dropped)."""
    t = now() if t is None else t
    dropped = {"sessions": len(share.sessions), "homes": 1 if share.home_key else 0}
    secret = new_secret()
    while hmac.compare_digest(hash_secret(secret), share.secret_sha256):   # never the same, however unlikely
        secret = new_secret()
    share.secret, share.secret_sha256 = secret, hash_secret(secret)
    share.sessions, share.passes = {}, {}
    forget_home(share)
    share.link_made = {"at": t, "by": by if by in ("panel", "switch", "restore") else "panel"}
    return secret, dropped


def renew_ended(share: Share, t: Optional[float] = None) -> list:
    """Turning a share on from its switch: an end that passed starts again, as long as it
    was; opens that were used up start again, as many as it had. Returns what changed."""
    t = now() if t is None else t
    did = []
    if share.until is not None and share.until <= t:
        span = share.until - (share.valid_from or share.created)
        share.valid_from, share.until = t, t + max(span, 180.0)
        did.append("until")
    if share.max_uses is not None and share.uses >= share.max_uses:
        share.max_uses = share.uses + max(1, share.max_uses)
        share.passes = {}
        did.append("max_uses")
    return did


BACK_ON = ("new", "same")


def clean_back_on(raw: Any) -> str:
    if raw not in BACK_ON:
        raise ValueError("Choose a new link or the same link.")
    return raw


def clean_notify(raw: Any) -> Optional[str]:
    """The notify service the new link may be sent to when the switch turns a share on:
    `notify.<name>`, never the notification everyone in Home Assistant sees. ValueError."""
    if raw in (None, ""):
        return None
    v = str(raw).strip().lower()
    if not v.startswith("notify."):
        v = "notify." + v
    if not re.fullmatch(r"notify\.[a-z0-9_]{1,80}", v):
        raise ValueError("Choose a notify service, like notify.mobile_app_your_phone.")
    if v in ("notify.persistent_notification", "notify.send_message"):
        raise ValueError("Every user of Home Assistant sees that one. Choose your own phone's notify service.")
    return v


def opens_left(share: Share) -> Optional[int]:
    if share.max_uses is None:
        return None
    return max(0, share.max_uses - share.uses)


# ------------------------------------------------------------------ ready-made shares
PRESET_FORMAT = "xenia/ready-made/1"
MAX_PRESETS = 50
PRESET_HOURS_MAX = 24 * 3650


def preset_from(share: Share, name: str, t: Optional[float] = None) -> dict:
    """A ready-made share from any share: what it shares and how, and for how long,
    never who. No link secret, no person, no code, no session and no home: each use
    makes a new share with a new secret. Wi-Fi passwords are kept (owner side, like
    the share's own) so a guest room still gets its network."""
    name = (name or "").strip()[:80]
    if not name:
        raise ValueError("Give the ready-made share a name, for example Guest room.")
    t = now() if t is None else t
    dur: dict
    if share.until is None:
        dur = {"no_end": True}
    else:
        start = share.valid_from or share.created
        dur = {"hours": max(0.05, min(PRESET_HOURS_MAX, round((share.until - start) / 3600.0, 2)))}
    wins = []
    for p in share.active_people():
        if p.windows:
            wins = json.loads(json.dumps(p.windows))
            break
    return {"v": PRESET_FORMAT, "id": new_id("r"), "name": name, "created": t, "edited": None,
            "kind": share.kind,
            "entities": [{"entity_id": e.entity_id, "reg_id": e.reg_id, "access": e.access,
                          "clamp": json.loads(json.dumps(e.clamp or {})), "confirm": bool(e.confirm)}
                         for e in share.entities],
            "layout": json.loads(json.dumps(share.layout or [])),
            "source": dict(share.source) if isinstance(share.source, dict) else None,
            "dur": dur, "max_uses": share.max_uses, "auth": bool(share.auth), "windows": wins,
            "public": bool(share.public), "limits": dict(share.limits or {}),
            "history": dict(share.history) if (share.history or {}).get("hours") else {},
            "allow_custom": bool(share.allow_custom), "opens_on": dict(share.opens_on or {}),
            "presence": share.presence, "stats_only": dict(share.stats_only or {}),
            "credentials": [dict(c) for c in (share.credentials or [])],
            "home_only": bool(share.home_only), "address": dict(share.address or {})}


def clean_preset_dur(raw: Any) -> dict:
    """{"hours": n} or {"no_end": true}. ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("Choose how long a share made from it lasts.")
    if raw.get("no_end"):
        return {"no_end": True}
    h = raw.get("hours")
    if isinstance(h, bool) or not _num(h) or not (0.05 <= float(h) <= PRESET_HOURS_MAX):
        raise ValueError("Choose how long a share made from it lasts.")
    return {"hours": round(float(h), 2)}


def share_from_preset(p: dict, label: str, person: Optional[str], t: Optional[float] = None
                      ) -> tuple[Share, str]:
    """Using a ready-made share: exactly what the owner saved in it, as a new share with a
    new secret. Nothing in the use itself can widen it: the only inputs are the name and,
    when it asks for codes, the one person it is for. Raises ValueError."""
    t = now() if t is None else t
    label = (label or "").strip()[:80] or p.get("name") or "Share"
    secret = new_secret()
    d = p.get("dur") or {}
    until = None if d.get("no_end") else t + float(d.get("hours") or 3) * 3600
    ents = []
    for e in p.get("entities") or []:
        acc = e.get("access") if e.get("access") in ACCESS_LEVELS else ACCESS_VIEW
        ents.append(Scoped(entity_id=e["entity_id"], access=acc, reg_id=e.get("reg_id"),
                           clamp=json.loads(json.dumps(e.get("clamp") or {})), confirm=bool(e.get("confirm"))))
    s = Share(id=new_id(), label=label, kind=p.get("kind") if p.get("kind") in KINDS else KIND_ANY,
              entities=ents, secret_sha256=hash_secret(secret), secret=secret, created=t, valid_from=t,
              until=until, max_uses=p.get("max_uses"), layout=json.loads(json.dumps(p.get("layout") or [])),
              source=p.get("source") if isinstance(p.get("source"), dict) else None,
              auth=bool(p.get("auth")), limits=clean_limits(p.get("limits")),
              history=clean_history(p.get("history")), allow_custom=bool(p.get("allow_custom")),
              home_only=bool(p.get("home_only")), address=clean_address(p.get("address")))
    if p.get("public"):
        make_public(s, p.get("limits"))
    # Cleaned again like an owner's own input: a ready-made share on disk is never
    # trusted further than the form would take it.
    s.opens_on = dict(p.get("opens_on") or {})
    s.presence = clean_presence(p.get("presence"))
    s.stats_only = clean_stats(p.get("stats_only"))
    s.credentials = clean_credentials([{k: v for k, v in c.items() if k != "id"}
                                       for c in (p.get("credentials") or []) if isinstance(c, dict)])
    if s.auth:
        who = (person or "").strip()
        if not who:
            raise ValueError("This ready-made share asks for a code: type the name of the person it is for.")
        add_person(s, who, None, t).windows = clean_windows(p.get("windows"))
    check_public(s)
    check_scoping(s)
    return s, secret
