"""Activity: the home's history, read back for a person.

One vocabulary for every history kind: its group, and the plain sentence it is
said in. The panel's Activity tab, the CSV export, the needs-attention summary
and the Logbook (logbook.py) all say a line the same way, from here. The table
in docs/EVENTS.md is this vocabulary written out (tools/check_activity.py keeps
the two equal).

No Home Assistant imports: what HA knows (share labels, device names, people,
other homes' names, the time zone) comes in as a `Names` object, so this file is
tested offline.

The history holds no secret (no link secret, no code, no session; see
check_scifx.py, "Nothing secret"). Search runs over the sentence and the names
shown with it, never over the raw line (so not over addresses either).
"""
from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

# ------------------------------------------------------------------ groups
GROUPS: list[tuple[str, str]] = [
    ("signin", "Sign-ins"),
    ("actions", "Actions"),
    ("refused", "Refused and lockouts"),
    ("live", "Live and talk"),
    ("announce", "Announcements"),
    ("notify", "Notifications"),
    ("alerts", "Alerts"),
    ("owner", "Owner changes"),
    ("links", "Links between homes"),
    ("other", "Other"),
]
GROUP_KEYS = [g for g, _ in GROUPS]

MAX_LIMIT = 200          # entries per page
MAX_SCAN = 4000          # history lines read per call, whatever the filter
ATTENTION_DAYS = 7
ATTENTION_SCAN = 20000
REPEATED = 3             # refusals of one kind that make a "needs attention" item
ATTENTION_ITEMS = 20     # items listed; the counts cover them all
CSV_MAX_ROWS = 50000

# Why a request was refused, short, for inside a sentence.
REASONS = {
    "view_only": "the share lets them see it, not change it", "out_of_scope": "not part of the share",
    "bad_action": "that action is not allowed", "revoked": "the share is turned off",
    "expired": "the share had ended", "used_up": "no opens left", "not_yet": "the share was not open yet",
    "unknown": "not a valid link", "bad_secret": "not a valid link",
    "bad_signature": "the share was changed outside Home Assistant", "too_many": "too many attempts",
    "sign_in": "not signed in", "bad_code": "wrong code", "signed_out": "you signed them out",
    "slow_down": "too many requests from one place", "full": "too many watching at once",
    "no_history": "the share has no history", "history_window": "outside the history period",
    "open_first": "the link had to be opened again", "busy_history": "history was busy",
    "clamped": "outside the allowed range", "confirm": "a wrong code was typed",
    "outside_window": "outside their times", "not_open_now": "the share's condition was not met",
    "presence": "a zone-only share", "stats_only": "the share shows summaries only",
    "not_camera": "not a camera in the share", "no_credential": "not part of the share",
    "other_home": "another home holds the link", "home_proof": "the home could not prove its key",
    "home_only": "only the home on the link may use it", "not_co_owner": "the link is for another home",
    "co_owner_only": "only the co-owner home may read it", "rekeyed": "the other home changed its key",
    "too_big": "the request was too large", "paused": "the share is paused",
    # live and talk (intercom), announcements, notifications
    "no_live": "the share shows a picture, not live video", "live_full": "live view was busy",
    "no_webrtc": "the camera cannot show live video", "talk_busy": "someone else was talking",
    "no_talk": "the share does not allow talking", "no_announce": "the share does not allow announcements",
    "announce_busy": "too many messages on the share this hour", "no_push": "the share has no notifications",
    "no_talk_here": "the camera could not take their voice", "talk_failed": "the camera did not take the sound",
    "bad_offer": "the live view request was not valid", "live_failed": "the camera did not start live video",
    "live_ended": "the live view had ended", "quiet_hours": "quiet hours for messages",
    "announce_wait": "too soon after their last message", "announce_hour": "too many messages this hour",
    "no_speaker": "no speaker was picked", "empty_text": "the message was empty", "long_text": "the message was too long",
    "bad_audio": "the recording could not be played", "audio_type": "that kind of recording is not accepted",
    "long_audio": "the recording was too long", "short_audio": "the recording was too short",
    "big_audio": "the recording was too large", "typed_only": "those speakers take typed messages only",
    "no_voice": "the home has no voice for typed messages", "push_full": "too many phones with notifications",
    "push_bad": "the phone's notification address was not accepted", "push_sign_in": "not signed in",
}

# What a person asked for. Home Assistant accepting the command is not the device doing it
# (a cloud lock can accept "unlock" and stay locked), so an action is said as asked; the
# device's own change is its own line.
ACT_VERBS = {
    "turn_on": "asked to turn on", "turn_off": "asked to turn off", "toggle": "asked to switch",
    "lock": "asked to lock", "unlock": "asked to unlock", "open": "asked to open", "close": "asked to close",
    "stop": "asked to stop", "set_position": "asked to move", "activate": "asked to start",
    "run": "asked to run", "press": "asked to press",
    "set_temperature": "asked to set the temperature of", "set_hvac_mode": "asked to change the mode of",
    "set_value": "asked to set", "select": "asked to change", "play_pause": "asked to play or pause",
    "arm_home": "asked to arm (home)", "arm_away": "asked to arm (away)", "arm_night": "asked to arm (night)",
    "disarm": "asked to disarm", "trigger": "asked to trigger", "media_play": "asked to play",
    "media_pause": "asked to pause", "volume_set": "asked to change the volume of",
    "set_fan_mode": "asked to change the fan of", "set_percentage": "asked to change the speed of",
    "announce": "asked to announce on",
}

PUSH_KINDS = {"ring": "a doorbell", "alert": "an alert", "ends": "an ending-soon", "test": "a test"}
SOURCES = ("phone", "home", "assistant", "owner", "system")


# ------------------------------------------------------------------ names
@dataclass
class Names:
    """What Home Assistant knows, handed in. Every function may return None."""
    shares: dict = field(default_factory=dict)        # share id -> label
    people: dict = field(default_factory=dict)        # person id -> (share id, name)
    entities: dict = field(default_factory=dict)      # entity id -> friendly name
    homes: dict = field(default_factory=dict)         # authority -> name
    me: Optional[str] = None                          # this home's authority
    tz: Any = timezone.utc

    def share(self, sid: Optional[str]) -> Optional[str]:
        return self.shares.get(sid) if sid else None

    def entity(self, eid: Optional[str]) -> Optional[str]:
        if not eid:
            return None
        return self.entities.get(eid) or str(eid).split(".", 1)[-1].replace("_", " ").capitalize()

    def home(self, auth: Any, fallback: Optional[str] = None) -> Optional[str]:
        if not auth:
            return fallback
        auth = str(auth)
        if auth == self.me:
            return "This home"
        return self.homes.get(auth) or fallback or ("a home (" + auth[:8] + "…)")

    def person_id(self, sid: Optional[str], name: Optional[str]) -> Optional[str]:
        if not sid or not name:
            return None
        for pid, (s, n) in self.people.items():
            if s == sid and n == name:
                return pid
        return None

    def when(self, iso_t: Optional[str]) -> str:
        t = parse_time(iso_t)
        if t is None:
            return "later"
        return datetime.fromtimestamp(t, tz=self.tz).strftime("%a %d %b %H:%M")


def parse_time(v: Any) -> Optional[float]:
    if not isinstance(v, str):
        return None
    try:
        return datetime.strptime(v, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def duration(secs: Any) -> str:
    try:
        s = int(round(float(secs)))
    except (TypeError, ValueError):
        return ""
    if s < 60:
        return f"{s} s"
    if s < 3600:
        m, r = divmod(s, 60)
        return f"{m} min" + (f" {r} s" if r and m < 5 else "")
    h, m = divmod(s // 60, 60)
    return f"{h} h" + (f" {m} min" if m else "")


def plural(n: Any, one: str, many: str) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return many
    return f"{n} {one if n == 1 else many}"


def _human(kind: str) -> str:
    t = str(kind or "something").replace("_", " ").strip()
    return t[:1].upper() + t[1:]


def _join(names: list[str]) -> str:
    names = [n for n in names if n]
    if len(names) <= 1:
        return names[0] if names else "a speaker"
    return ", ".join(names[:-1]) + " and " + names[-1]


# ------------------------------------------------------------------ the sentences
class _Say:
    """One line in words. `r` is the raw history line, `n` the Names."""

    def __init__(self, r: dict, n: Names) -> None:
        self.r, self.n = r, n

    @property
    def share(self) -> str:
        label = self.r.get("label") if isinstance(self.r.get("label"), str) else None
        return self.n.share(self.r.get("share")) or label or ("a removed share" if self.r.get("share") else "a share")

    @property
    def dev(self) -> str:
        return self.n.entity(self.r.get("entity")) or "a device"

    @property
    def home(self) -> str:
        return self.n.home(self.r.get("home"), self.r.get("name") if isinstance(self.r.get("name"), str) else None) \
            or "A home"

    @property
    def actor(self) -> Optional[str]:
        who, by = self.r.get("who"), self.r.get("by")
        who = str(who) if who else ""
        by = str(by) if by else ""
        if who and by:
            return f"{who} ({by})"
        if who or by:
            return who or by
        if self.r.get("home"):
            return self.home
        return None

    def a(self, default: str = "Someone with the link") -> str:
        return self.actor or default


def act_phrase(action: Any, device: str) -> str:
    """'asked to unlock Front door': the verb an action is said with, shared with the Logbook."""
    verb = ACT_VERBS.get(str(action)) if action else None
    if verb is None:
        verb = f"asked for “{str(action).replace('_', ' ')}” on" if action else "asked to use"
    return f"{verb} {device}"


def _reason(r: dict) -> Optional[str]:
    c = r.get("code")
    return REASONS.get(str(c), str(c).replace("_", " ")) if c else None


def _refused(s: _Say) -> str:
    r = s.r
    code = r.get("code")
    if code == "bad_code":
        return f"A wrong code was typed on {s.share}"
    if code == "home_proof":
        return f"{s.home if r.get('home') else 'A home'} could not prove its key on {s.share}"
    if code in ("unknown", "bad_secret"):
        return "Someone tried a link that is not valid" if code == "unknown" or not r.get("share") \
            else f"Someone tried {s.share} with a wrong link"
    where = f" at {s.dev}" if r.get("entity") else f" on {s.share}"
    if r.get("action") == "announce":
        where = f" announcing on {s.share}"
    who = s.actor
    head = f"{who} was refused{where}" if who else f"Refused{where}"
    rsn = _reason(r)
    return f"{head}: {rsn}" if rsn else head


def _count(s: _Say) -> str:
    r = s.r
    k, n = r.get("of"), r.get("times")
    if k == "open":
        return f"{s.share} was opened {plural(n, 'time', 'times')}"
    if k == "stream":
        return f"{s.share} was watched live {plural(n, 'time', 'times')}"
    if k == "refused":
        rsn = REASONS.get(str(r.get("code")), str(r.get("code") or "").replace("_", " "))
        return f"{s.share} refused {plural(n, 'request', 'requests')}" + (f": {rsn}" if rsn else "")
    if k == "ring":
        return f"{s.share}: the doorbell rang {plural(n, 'time', 'times')}"
    return f"{s.share}: {_human(k).lower()} {plural(n, 'time', 'times')}"


def _count_group(r: dict) -> str:
    return {"open": "signin", "stream": "live", "refused": "refused", "ring": "live"}.get(r.get("of"), "other")


def _live_end(s: _Say) -> str:
    r = s.r
    d = duration(r.get("seconds"))
    d = f" for {d}" if d else ""
    if r.get("talked"):
        return f"{s.a()} talked at {s.dev}{d}"
    return f"{s.a()} watched {s.dev} live{d}"


def _announce(s: _Say) -> str:
    r = s.r
    to = r.get("to") if isinstance(r.get("to"), list) else ([r["to"]] if r.get("to") else [])
    names = [s.n.entity(e) or e for e in to] or ([s.dev] if r.get("entity") else [])
    what = "a voice message" if r.get("kind") == "voice" else None
    out = f"{s.a()} announced on {_join(names)}" if not what else f"{s.a()} sent {what} to {_join(names)}"
    sent = r.get("sent")
    if isinstance(sent, int) and to and sent < len(to):
        out += f" ({sent} of {len(to)} played)"
    return out


def _push(s: _Say) -> str:
    r = s.r
    kind = PUSH_KINDS.get(str(r.get("kind")), "a")
    n = r.get("devices")
    if not n and r.get("limited"):
        return f"{kind[:1].upper() + kind[1:]} notification for {s.share} was held back (too many at once)"
    out = f"Sent {kind} notification for {s.share} to {plural(n or 0, 'phone', 'phones')}"
    if r.get("failed"):
        out += f", {r['failed']} failed"
    return out


def _push_off(s: _Say) -> str:
    r = s.r
    why = r.get("why")
    who = r.get("who")
    n = r.get("devices")
    if why == "stopped":
        return f"{who or 'Someone'} turned off notifications from {s.share}"
    if why == "gone":
        return f"A phone{f' of {who}' if who else ''} stopped taking notifications from {s.share}"
    if why == "failing":
        return f"Notifications from {s.share} kept failing on a phone and were turned off"
    if why == "new_link":
        return (f"Notifications from {s.share} ended on {plural(n or 1, 'phone', 'phones')}: "
                "the share has a new link")
    return f"Notifications from {s.share} ended on {plural(n or 1, 'phone', 'phones')}" + (
        f": {str(why).replace('_', ' ')}" if why else "")


def _owner_act(s: _Say) -> str:
    r = s.r
    state = str(r.get("state") or "?").replace("_", " ")
    if r.get("by"):
        return f"{r['by']} changed {s.dev} to {state}"
    if r.get("how") == "automation":
        return f"An automation changed {s.dev} to {state}"
    return f"{s.dev} changed to {state}"


def _restore(s: _Say) -> str:
    r = s.r
    bits = []
    if r.get("revoked"):
        bits.append(f"{plural(r['revoked'], 'share', 'shares')} turned off again")
    if r.get("reopened"):
        bits.append(f"{plural(r['reopened'], 'share', 'shares')} turned on again, as you had left them")
    if r.get("rekeyed"):
        bits.append(f"{plural(r['rekeyed'], 'share', 'shares')} given a new link, never the old one")
    if r.get("paused"):
        bits.append(f"{plural(r['paused'], 'share', 'shares')} paused until you confirm")
    if r.get("key"):
        bits.append("the key was older than the one in use")
    return "An older backup was restored" + (": " + ", ".join(bits) if bits else "")


def _the_share(s: _Say) -> str:
    """"The Guest room share": how a share's switch is named."""
    lbl = s.n.share(s.r.get("share"))
    if not lbl:
        return "A removed share" if s.r.get("share") else "A share"
    return f"The {lbl}" if lbl.lower().endswith(" share") else f"The {lbl} share"


def _by_user(s: _Say) -> str:
    u = s.r.get("user")
    return f" by {u}" if isinstance(u, str) and u else ""


def _link_refused(s: _Say) -> str:
    title = s.r.get("title") if isinstance(s.r.get("title"), str) and s.r.get("title") else "a shared link"
    if s.r.get("code") == "new_link":
        return f"{s.home} made a new link for {title}, so the old one stopped here. Paste the new link to connect again"
    return f"The link {title} from {s.home} is no longer valid; it is not tried again. Paste a new link to connect"


# kind -> (group, sentence(say) -> str, outcome)
# outcome: ok | refused | failed | warn | info
KINDS: dict[str, tuple[Any, Callable[[_Say], str], str]] = {
    # sign-ins
    "open": ("signin", lambda s: f"{s.a()} opened {s.share}"
                               + (" from a notification" if s.r.get("via") == "notification" else ""), "ok"),
    "signin": ("signin", lambda s: f"{s.a('Someone')} signed in to {s.share}", "ok"),
    "signout": ("signin", lambda s: f"{s.a('Someone')} signed out of {s.share}", "ok"),
    # actions
    "act": ("actions", lambda s: f"{s.a()} {act_phrase(s.r.get('action'), s.dev)}", "ok"),
    "failed": ("actions", lambda s: (f"The announcement did not play on {s.dev}" if s.r.get("action") == "announce"
                                     else f"{s.dev} did not respond" + (f" to {s.actor}" if s.actor else "")),
               "failed"),
    "owner_act": ("actions", _owner_act, "ok"),
    "snapshot": ("actions", lambda s: f"{s.a()} looked at a picture from {s.dev}", "ok"),
    "history": ("actions", lambda s: f"{s.a()} looked at the history of "
                                     f"{s.dev if s.r.get('entity') else s.share}", "ok"),
    "credential": ("actions", lambda s: f"{s.a()} looked at the "
                                        f"{'Wi-Fi' if s.r.get('kind') == 'wifi' else str(s.r.get('kind') or '')} "
                                        f"details on {s.share}".replace("the  details", "the details"), "ok"),
    # refused and lockouts
    "refused": ("refused", _refused, "refused"),
    "codes_paused": ("refused", lambda s: f"Too many wrong codes: signing in to {s.share} is paused until "
                                          f"{s.n.when(s.r.get('until'))}", "warn"),
    "signed_out": ("refused", lambda s: f"{s.r.get('who') or 'Someone'} was signed out of {s.share}"
                                        + (f" after {s.r['why']}" if s.r.get("why") else ""), "warn"),
    # live and talk
    "stream": ("live", lambda s: f"{s.a()} watched {s.share} live", "ok"),
    "live": ("live", lambda s: f"{s.a()} started live video at {s.dev}"
                               + (" (talk allowed)" if s.r.get("talk") else ""), "ok"),
    "live_end": ("live", _live_end, "ok"),
    "talk": ("live", lambda s: f"{s.a()} started talking at {s.dev}", "ok"),
    "ring": ("live", lambda s: f"{s.dev} rang ({s.share})", "info"),
    # announcements
    "announce": ("announce", _announce, "ok"),
    # notifications
    "push": ("notify", _push, "info"),
    "push_on": ("notify", lambda s: f"{s.a('Someone')} turned on notifications from {s.share}", "ok"),
    "push_off": ("notify", _push_off, "info"),
    "push_rules": ("notify", lambda s: f"You changed the notification rules of {s.share}", "ok"),
    # alerts
    "alert": ("alerts", lambda s: f"Alert: {s.r.get('title') or 'Xenia'}", "warn"),
    "restore_found": ("alerts", _restore, "warn"),
    "revoked_again": ("alerts", lambda s: f"{s.share} was turned off again after a restore", "warn"),
    "paused": ("alerts", lambda s: f"{s.share} is paused until you confirm it", "warn"),
    "reopened": ("alerts", lambda s: f"{s.share} was turned on again after a restore, as you had left it", "warn"),
    "new_link_restored": ("alerts", lambda s: f"{s.share} got a new link after a restore, so no older link works. "
                                              "Give out the new link",
                          "warn"),
    "over_budget": ("alerts", lambda s: f"This month's activity is full: {s.r.get('n_left_out') or 'some'} "
                                        "opens and refusals were counted, not listed", "warn"),
    # owner changes
    "created": ("owner", lambda s: f"You created {s.share}", "ok"),
    "edited": ("owner", lambda s: f"You changed {s.share}"
                                  + (f" ({str(s.r['changed']).replace(',', ', ').replace('_', ' ')})"
                                     if s.r.get("changed") else ""), "ok"),
    "updated": ("owner", lambda s: f"You changed {s.share}", "ok"),
    "revoked": ("owner", lambda s: f"You turned off {s.share}", "ok"),
    "deleted": ("owner", lambda s: f"You removed {s.share}", "ok"),
    "renamed": ("owner", lambda s: f"A device was renamed from {s.r.get('old') or '?'} to {s.r.get('new') or '?'}; "
                                   f"{s.share} follows it", "info"),
    "removed": ("owner", lambda s: f"{s.dev} was deleted from Home Assistant, so it left {s.share}", "info"),
    "person_added": ("owner", lambda s: f"You added {s.r.get('who') or 'a person'} to {s.share}", "ok"),
    "person_windows": ("owner", lambda s: f"You changed {s.r.get('who') or 'a person'}'s times on {s.share}", "ok"),
    "person_removed": ("owner", lambda s: f"You removed {s.r.get('who') or 'a person'} from {s.share}", "ok"),
    "confirmed": ("owner", lambda s: f"You confirmed {s.share} after a restore", "ok"),
    "extended": ("owner", lambda s: f"You extended {s.share} "
                                    + (f"until {s.n.when(s.r['until'])}" if s.r.get("until") else "with no end"), "ok"),
    "opens_added": ("owner", lambda s: f"You added {plural(s.r.get('opens'), 'open', 'opens')} to {s.share}", "ok"),
    "shared_again": ("owner", lambda s: f"You shared {s.share} again as {s.n.share(s.r.get('again')) or 'a new share'}",
                     "ok"),
    "copied": ("owner", lambda s: f"You created {s.share}, copied from {s.n.share(s.r.get('copy_of')) or 'a removed share'}",
               "ok"),
    "turned_on_again": ("owner", lambda s: f"You turned {s.share} on again", "warn"),
    "turned_on_new_link": ("owner", lambda s: f"You turned {s.share} on again with a new link; the old link no longer "
                                              "works", "ok"),
    "new_link": ("owner", lambda s: f"You made a new link for {s.share}; the old link no longer works", "ok"),
    "switched_on": ("owner", lambda s: f"{_the_share(s)} was turned on from its switch{_by_user(s)}, with a new link",
                    "ok"),
    "switched_off": ("owner", lambda s: f"{_the_share(s)} was turned off from its switch{_by_user(s)}", "ok"),
    "link_sent": ("notify", lambda s: f"The new link for {s.share} was sent with {s.r.get('notify') or 'a notification'}",
                  "ok"),
    "link_not_sent": ("alerts", lambda s: f"The new link for {s.share} could not be sent with "
                                          f"{s.r.get('notify') or 'a notification'}; copy it from the Xenia panel",
                      "failed"),
    "back_on_set": ("owner", lambda s: f"You chose {'the same link' if s.r.get('back_on') == 'same' else 'a new link'} "
                                       f"for when {s.share} is turned back on", "ok"),
    "switch_shown": ("owner", lambda s: f"You showed a switch for {s.share}"
                                        + (f" that sends its new link with {s.r['notify']}"
                                           if s.r.get("notify") not in (None, "none") else ""), "ok"),
    "switch_hidden": ("owner", lambda s: f"You took away the switch for {s.share}", "ok"),
    "preset_saved": ("owner", lambda s: f"You saved {s.share} as the ready-made share {s.r.get('preset') or ''}".rstrip(),
                     "ok"),
    "preset_changed": ("owner", lambda s: f"You changed the ready-made share {s.r.get('preset') or ''}".rstrip(), "ok"),
    "preset_deleted": ("owner", lambda s: f"You deleted the ready-made share {s.r.get('preset') or ''}".rstrip(), "ok"),
    "from_preset": ("owner", lambda s: f"You shared {s.share} from the ready-made share {s.r.get('preset') or ''}".rstrip(),
                    "ok"),
    "kit_made": ("owner", lambda s: "You made a recovery kit", "ok"),
    "kit_saved": ("owner", lambda s: "You confirmed the recovery kit is saved", "ok"),
    "key_rotated": ("owner", lambda s: {"routine": "You replaced this home's key (routine)",
                                        "stolen": "You replaced this home's key: the old one may be stolen",
                                        "lost": "This home's key was replaced: the old box was lost"}.get(
        str(s.r.get("why")), "This home's key was replaced"), "warn"),
    "recovered": ("owner", lambda s: f"This home was recovered on a new box (the old one was "
                                     f"{s.r.get('why') or 'lost'})", "warn"),
    "exported": ("owner", lambda s: "You exported the home", "ok"),
    "pruned": ("owner", lambda s: f"Activity through {s.r.get('through') or '?'} was removed (retention)", "info"),
    "retention": ("owner", lambda s: "You set activity to be kept "
                                     + (f"for {s.r['months']} months" if s.r.get("months") else "forever"), "ok"),
    # links between homes
    "home_pinned": ("links", lambda s: f"{s.home} started using {s.share}", "ok"),
    "home_left": ("links", lambda s: f"{s.home} disconnected from {s.share}", "info"),
    "co_owner_joined": ("links", lambda s: f"{s.home} connected to {s.share} as co-owner", "ok"),
    "co_owner_left": ("links", lambda s: f"Co-owner {s.home} left {s.share}", "warn"),
    "co_owner_set": ("links", lambda s: f"You made {s.home} co-owner of {s.share}", "ok"),
    "co_owner_withdrawn": ("links", lambda s: f"You withdrew co-ownership of {s.share} from {s.home}", "ok"),
    "home_forgotten": ("links", lambda s: f"You let {s.home} go from {s.share}", "ok"),
    "home_required": ("links", lambda s: f"Only the home on the link may use {s.share} now", "ok"),
    "home_not_required": ("links", lambda s: f"Phones may use {s.share} again", "ok"),
    "home_rekeyed": ("links", lambda s: f"{s.home} changed its key on {s.share}", "warn"),
    "peer_rekeyed": ("links", lambda s: f"{s.home} changed its key; the link here follows it", "warn"),
    "link_refused": ("links", _link_refused, "refused"),
    # where things are (named here so their lines read well wherever they come from)
    "placed": ("actions", lambda s: f"{s.a()} placed a thing of {s.share}"
                                    + (f" in {s.r['app']}" if s.r.get("app") else ""), "ok"),
    "place_shown": ("owner", lambda s: f"You set how much of where things are {s.share} shows "
                                       f"({s.r.get('where') or 'none'})", "ok"),
    "place_bound": ("owner", lambda s: "You changed where a thing is", "ok"),
    # Xenia itself
    "started": ("other", lambda s: "Xenia started", "info"),
    "stopped": ("other", lambda s: "Xenia stopped", "info"),
}

# Kinds written by Home Assistant itself, not by a person.
SYSTEM_KINDS = {"count", "over_budget", "renamed", "removed", "restore_found", "revoked_again", "paused", "reopened",
                "push", "push_off", "alert", "pruned", "started", "stopped", "ring", "failed", "new_link_restored",
                "link_sent", "link_not_sent", "link_refused"}
# Kinds the owner does in the panel.
OWNER_KINDS = {"created", "edited", "updated", "revoked", "deleted", "person_added", "person_windows",
               "person_removed", "confirmed", "kit_made", "kit_saved", "key_rotated", "recovered", "exported",
               "co_owner_set", "co_owner_withdrawn", "home_forgotten", "home_required", "home_not_required",
               "push_rules", "retention", "place_shown", "place_bound", "extended", "opens_added", "shared_again",
               "copied", "turned_on_again", "preset_saved", "preset_changed", "preset_deleted", "from_preset",
               "turned_on_new_link", "new_link", "switched_on", "switched_off", "back_on_set", "switch_shown",
               "switch_hidden"}
OUTCOMES = ("ok", "refused", "failed", "warn", "info")


def group_of(r: dict) -> str:
    what = r.get("what")
    if what == "count":
        return _count_group(r)
    k = KINDS.get(what)
    return k[0] if k else "other"


def source_of(r: dict) -> str:
    what = r.get("what")
    by = str(r.get("by") or "")
    if by.endswith("(assistant)") or by == "an assistant":
        return "assistant"
    if what == "owner_act":
        return "owner" if r.get("how") == "person" or r.get("by") else "system"
    if what in OWNER_KINDS:
        return "owner"
    if r.get("home"):
        return "home"
    if what in SYSTEM_KINDS and not r.get("src"):
        return "system"
    if r.get("src") or r.get("who"):
        return "phone"
    return "system"


def sentence(r: dict, n: Names) -> tuple[str, str]:
    """(the sentence, its outcome) for one history line. A kind this version does not
    know is still said: its name in words, and who."""
    s = _Say(r, n)
    what = r.get("what")
    if what == "count":
        return _count(s), "refused" if r.get("of") == "refused" else "info"
    k = KINDS.get(what)
    if k is None:
        actor = s.actor
        text = _human(what)
        tail = f" ({s.share})" if r.get("share") else ""
        return (f"{actor}: {text.lower()}{tail}" if actor else f"{text}{tail}"), "info"
    try:
        return k[1](s), k[2]
    except Exception:  # noqa: BLE001 - an odd line must never stop the list
        return _human(what), k[2]


def entry(pos: str, r: dict, n: Names) -> dict:
    """One line as the panel, the CSV and the API return it. The shape is stable."""
    say, outcome = sentence(r, n)
    sid = r.get("share")
    who = r.get("who") if isinstance(r.get("who"), str) else None
    eid = r.get("entity") if isinstance(r.get("entity"), str) else None
    home = r.get("home") if isinstance(r.get("home"), str) else None
    return {
        "pos": pos,
        "time": r.get("at"),
        "kind": r.get("what"),
        "group": group_of(r),
        "say": say,
        "share": {"id": sid, "label": n.share(sid) or (r.get("label") if isinstance(r.get("label"), str) else None)}
        if sid else None,
        "person": {"id": (r.get("pid") if isinstance(r.get("pid"), str) else None) or n.person_id(sid, who),
                   "name": who} if who else None,
        "by": r.get("by") if isinstance(r.get("by"), str) else None,
        "device": {"entity_id": eid, "name": n.entity(eid)} if eid else None,
        "home": {"authority": home, "name": n.home(home, r.get("name") if isinstance(r.get("name"), str) else None)}
        if home else None,
        "outcome": outcome,
        "reason": _reason(r) if r.get("what") in ("refused", "count") else (
            str(r["why"]).replace("_", " ") if isinstance(r.get("why"), str) else None),
        "source": source_of(r),
        "raw": r,
    }


# ------------------------------------------------------------------ filters
@dataclass
class Filter:
    share: Optional[str] = None
    person: Optional[tuple[str, str, str]] = None     # (share id, name, person id)
    groups: Optional[set] = None
    start: Optional[float] = None
    end: Optional[float] = None
    q: list = field(default_factory=list)          # lower-case words, all must be found

    @classmethod
    def make(cls, names: Names, share: Optional[str] = None, person: Optional[str] = None,
             groups: Optional[Iterable[str]] = None, start: Optional[float] = None,
             end: Optional[float] = None, q: Optional[str] = None) -> "Filter":
        p = (*names.people[person], person) if person and person in names.people else None
        if person and p is None:
            p = ("\x00", "\x00", "\x00")       # a person nobody has: nothing matches
        gs = {g for g in (groups or []) if g} or None
        return cls(share=share or None, person=tuple(p) if p else None, groups=gs,
                   start=start, end=end, q=[w for w in (q or "").lower().split() if w][:8])

    def months(self) -> tuple[Optional[str], Optional[str]]:
        fmt = lambda t: datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m")  # noqa: E731
        return (fmt(self.start) if self.start is not None else None,
                fmt(self.end) if self.end is not None else None)

    def raw_ok(self, r: dict) -> bool:
        """Checks that need no sentence: cheap, done first."""
        if self.share and r.get("share") != self.share:
            return False
        if self.person:
            # By the person's id, so two people of the same name are told apart. A line with
            # no single person id (none was written) falls back to the share and the name.
            if r.get("pid") is not None:
                if r.get("pid") != self.person[2]:
                    return False
            elif r.get("share") != self.person[0] or r.get("who") != self.person[1]:
                return False
        if self.groups and group_of(r) not in self.groups:
            return False
        if self.start is not None or self.end is not None:
            t = parse_time(r.get("at"))
            if t is None:
                return False
            if self.start is not None and t < self.start:
                return False
            if self.end is not None and t >= self.end:
                return False
        return True

    def text_ok(self, e: dict) -> bool:
        if not self.q:
            return True
        hay = search_text(e)
        return all(w in hay for w in self.q)


def search_text(e: dict) -> str:
    """What search looks in: the sentence and the names shown with it. Never the raw line."""
    bits = [e.get("say"), e.get("kind"), e.get("reason"), e.get("by")]
    for k, f in (("share", "label"), ("person", "name"), ("device", "name"), ("device", "entity_id"),
                 ("home", "name")):
        v = e.get(k)
        if isinstance(v, dict):
            bits.append(v.get(f))
    return " ".join(str(b) for b in bits if b).lower()


# ------------------------------------------------------------------ reading
def query(home: Any, names: Names, flt: Filter, before: Optional[str] = None, limit: int = 50,
          max_scan: int = MAX_SCAN, stream: str = "access") -> dict:
    """Newest first. Reads at most `max_scan` lines; `cursor` continues where this stopped
    (None: the start of the history was reached)."""
    limit = max(1, min(int(limit or 50), MAX_LIMIT))
    oldest, newest = flt.months()
    out: list[dict] = []
    scanned = 0
    cursor = None
    reached = None
    done = True
    slack = 3600.0      # lines are written in time order; a queued one may be a little older
    for pos, ln in home.iter_back(stream, before, oldest, newest):
        if scanned >= max_scan:
            done = False
            break
        scanned += 1
        cursor = pos
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        reached = r.get("at") or reached
        if flt.start is not None:
            t = parse_time(r.get("at"))
            if t is not None and t < flt.start - slack:
                break
        if not flt.raw_ok(r):
            continue
        e = entry(pos, r, names)
        if not flt.text_ok(e):
            continue
        out.append(e)
        if len(out) >= limit:
            done = False
            break
    if done:
        cursor = None
    return {"entries": out, "cursor": cursor, "more": cursor is not None, "scanned": scanned, "reached": reached}


# ------------------------------------------------------------------ needs attention
ATTENTION_KINDS = {"lockouts": "Lockouts", "refusals": "Repeated refusals", "home_proofs": "Failed home proofs",
                   "rekeys": "Key changes", "alerts": "Alerts"}


def attention(home: Any, names: Names, now: float, dismissed: Optional[dict] = None,
              days: int = ATTENTION_DAYS, max_scan: int = ATTENTION_SCAN, stream: str = "access") -> dict:
    """Lockouts, repeated refusals, failed home proofs, key changes and alerts of the last
    `days`, each an item the owner can dismiss (`dismissed`: item id -> time dismissed;
    an item comes back when something new happens to it)."""
    dismissed = dismissed or {}
    since = now - days * 86400
    oldest = datetime.fromtimestamp(since, tz=timezone.utc).strftime("%Y-%m")
    items: dict[str, dict] = {}
    scanned = 0
    complete = True

    def add(key: str, cat: str, t: float, pos: str, r: dict, say: str, n: int = 1) -> None:
        it = items.get(key)
        if it is None:
            it = items[key] = {"id": key, "kind": cat, "count": 0, "time": r.get("at"), "pos": pos, "t": t,
                               "share": ({"id": r.get("share"), "label": names.share(r.get("share")) or r.get("label")}
                                         if r.get("share") else None), "say": say, "first": r.get("at")}
        it["count"] += n
        it["first"] = r.get("at")

    for pos, ln in home.iter_back(stream, None, oldest, None):
        if scanned >= max_scan:
            complete = False
            break
        scanned += 1
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        t = parse_time(r.get("at"))
        if t is None:
            continue
        if t < since:
            if t < since - 3600:
                break
            continue
        what = r.get("what")
        sid = r.get("share") or ""
        if what in ("codes_paused",) or (what == "signed_out" and "code" in str(r.get("why") or "")):
            add(f"lockout:{what}:{sid}:{r.get('who') or ''}", "lockouts", t, pos, r, sentence(r, names)[0])
        elif what == "refused" and r.get("code") == "home_proof":
            add(f"home_proof:{sid}", "home_proofs", t, pos, r, "")
        elif what == "refused" or (what == "count" and r.get("of") == "refused"):
            code = str(r.get("code") or "")
            if code == "home_proof":
                add(f"home_proof:{sid}", "home_proofs", t, pos, r, "", int(r.get("times") or 1))
                continue
            who = r.get("who") if what == "refused" else None
            add(f"refused:{sid}:{who or ''}:{code}", "refusals", t, pos, r, "",
                int(r.get("times") or 1) if what == "count" else 1)
            items[f"refused:{sid}:{who or ''}:{code}"].setdefault("who", who)
            items[f"refused:{sid}:{who or ''}:{code}"].setdefault("code", code)
        elif what in ("home_rekeyed", "peer_rekeyed", "key_rotated", "recovered"):
            add(f"rekey:{what}:{sid}:{r.get('home') or r.get('link') or ''}", "rekeys", t, pos, r,
                sentence(r, names)[0])
        elif what in ("alert", "restore_found", "over_budget", "paused", "co_owner_left", "new_link_restored",
                      "link_not_sent"):
            add(f"alert:{what}:{sid}:{r.get('title') or ''}", "alerts", t, pos, r, sentence(r, names)[0])
    out = []
    for key, it in items.items():
        if it["kind"] == "refusals":
            if it["count"] < REPEATED:
                continue
            share = (it["share"] or {}).get("label") or "a removed share"
            code, who = it.get("code"), it.get("who")
            rsn = REASONS.get(code, code.replace("_", " ")) if code else "not allowed"
            if code == "bad_code":
                it["say"] = f"Wrong codes were typed on {share} {plural(it['count'], 'time', 'times')}"
            elif code in ("confirm", "outside_window", "sign_in") and who:
                it["say"] = f"{who}'s code was refused {plural(it['count'], 'time', 'times')} on {share}: {rsn}"
            elif who:
                it["say"] = f"{who} was refused {plural(it['count'], 'time', 'times')} on {share}: {rsn}"
            else:
                it["say"] = f"{share} refused {plural(it['count'], 'request', 'requests')}: {rsn}"
        elif it["kind"] == "home_proofs":
            share = (it["share"] or {}).get("label") or "a removed share"
            it["say"] = f"A home failed to prove its key on {share} {plural(it['count'], 'time', 'times')}"
        elif it["count"] > 1:
            it["say"] += f" ({plural(it['count'], 'time', 'times')})"
        it["say"] = it["say"][:1].upper() + it["say"][1:]
        d = parse_time(dismissed.get(key))
        if d is not None and it["t"] <= d:
            continue
        it.pop("t", None)
        out.append(it)
    order = list(ATTENTION_KINDS)
    out.sort(key=lambda x: (order.index(x["kind"]), -(parse_time(x["time"]) or 0)))
    counts = {k: sum(x["count"] for x in out if x["kind"] == k) for k in ATTENTION_KINDS}
    return {"items": out[:ATTENTION_ITEMS], "more": max(0, len(out) - ATTENTION_ITEMS), "counts": counts, "labels": ATTENTION_KINDS, "days": days,
            "since": datetime.fromtimestamp(since, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "complete": complete}


# ------------------------------------------------------------------ CSV
CSV_COLUMNS = ["time", "local_time", "kind", "group", "sentence", "share", "person", "device", "outcome",
               "reason", "source", "home", "by", "line"]
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def csv_cell(v: Any) -> Any:
    """A cell a spreadsheet will not run: text starting with = + - @ (or a tab or CR)
    gets a leading apostrophe."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else ""
    if isinstance(v, (int, float)):
        return v
    v = str(v)
    return "'" + v if v.startswith(_FORMULA) else v


def csv_line(values: list) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerow([csv_cell(v) for v in values])
    return buf.getvalue()


def csv_header() -> str:
    return csv_line(CSV_COLUMNS)


def csv_row(e: dict, tz: Any = timezone.utc) -> str:
    t = parse_time(e.get("time"))
    local = datetime.fromtimestamp(t, tz=tz).strftime("%Y-%m-%d %H:%M:%S") if t is not None else ""
    g = dict(GROUPS).get(e.get("group"), e.get("group"))
    return csv_line([e.get("time"), local, e.get("kind"), g, e.get("say"),
                     (e.get("share") or {}).get("label") or (e.get("share") or {}).get("id"),
                     (e.get("person") or {}).get("name"),
                     (e.get("device") or {}).get("name"), e.get("outcome"), e.get("reason"), e.get("source"),
                     (e.get("home") or {}).get("name"), e.get("by"), (e.get("raw") or {}).get("n")])


# ------------------------------------------------------------------ retention
RETENTION_CHOICES = (3, 6, 12, 24, 0)     # months; 0 = forever
RETENTION_DEFAULT = 12


def keep_from(now: float, months: int) -> Optional[str]:
    """The oldest month kept ("YYYY-MM") when activity is kept `months` months
    (this month counts as one). None = forever."""
    if not months:
        return None
    d = datetime.fromtimestamp(now, tz=timezone.utc)
    y, m = d.year, d.month - (months - 1)
    while m <= 0:
        m += 12
        y -= 1
    return f"{y:04d}-{m:02d}"


def vocabulary() -> list[tuple[str, str, str]]:
    """(kind, group, sentence with sample names), for docs/EVENTS.md and its check."""
    n = Names(shares={"s1": "Weekend sitter", "s2": "Weekend sitter (again)"}, entities={"lock.front": "Front door lock",
                                                     "camera.front": "Front door camera",
                                                     "media_player.kitchen": "Kitchen speaker"},
              people={"p1": ("s1", "Sam")}, homes={"abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq": "Jordan's home"}, me="meqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq")
    sample = {"share": "s1", "who": "Sam", "entity": "lock.front", "action": "unlock", "code": "outside_window",
              "home": "abcqqqqqqqqqqqqqqqqqqqqqqqqqqqqq", "seconds": 42, "talked": True, "to": ["media_player.kitchen"],
              "kind": "ring", "devices": 2, "old": "Hall", "new": "Hallway", "title": "Shared device used",
              "through": "2025-11", "months": 12, "why": "wrong codes", "until": "2026-12-05T18:00:00Z",
              "state": "unlocked", "by": "Jordan", "n_left_out": 120, "revoked": 1, "paused": 1,
              "again": "s2", "copy_of": "s1", "opens": 5, "preset": "Guest room", "user": "Anna",
              "notify": "notify.mobile_app_anna", "back_on": "new"}
    out = []
    for kind, (g, _f, _o) in KINDS.items():
        r = {"what": kind, **sample}
        if kind in ("key_rotated", "recovered"):
            r["why"] = "stolen"
        if kind in ("live", "live_end", "talk", "snapshot", "ring"):
            r["entity"] = "camera.front"
        if kind in ("announce",):
            r["kind"] = "text"
            r.pop("entity", None)
            r["who"] = "Jordan"
        if kind in ("owner_act",):
            r.pop("who", None)
        if kind in ("act", "open", "signin", "signout", "stream", "live", "live_end", "talk", "refused",
                    "snapshot", "history", "credential", "push_on", "announce", "failed"):
            r.pop("home", None)
            r.pop("by", None)
        if kind == "credential":
            r["kind"] = "wifi"
        if kind in ("push",):
            r["kind"] = "ring"
        if kind == "push_off":
            r["why"] = "stopped"
        if kind == "failed":
            r.pop("who", None)
        if kind == "link_refused":
            r.update(share=None, title="Grandma's lights", code="new_link")
        out.append((kind, g, sentence(r, n)[0]))
    for of in ("open", "stream", "refused"):
        r = {"what": "count", "of": of, "times": 3, "share": "s1", "code": "bad_code" if of == "refused" else None}
        out.append((f"count ({of})", _count_group(r), sentence(r, n)[0]))
    return out


# ------------------------------------------------------------------ the Logbook
def logbook_message(d: dict) -> str:
    """What follows the person's name in Home Assistant's Logbook for a `xenia_access`
    event: the Activity sentence's own words, the device said as "it" (the Logbook
    shows the device next to the line), and the share named with "via"."""
    share = d.get("label") or "a share"
    what = d.get("what")
    if what == "act":
        return f"{act_phrase(d.get('action'), 'it')} via {share}"
    if what == "signin":
        return f"signed in to {share}"
    if what == "signout":
        return f"signed out of {share}"
    if what in ("open", None):
        return f"opened {share}"
    if what == "live":
        return f"started live video at it via {share}"
    if what == "live_end":
        dur = duration(d.get("seconds"))
        dur = f" for {dur}" if dur else ""
        return (f"talked at it{dur} via {share}" if d.get("talked") else f"watched it live{dur} via {share}")
    if what == "talk":
        return f"started talking at it via {share}"
    if what == "announce":
        return (f"sent a voice message to it via {share}" if d.get("kind") == "voice"
                else f"announced on it via {share}")
    if what == "snapshot":
        return f"looked at a picture from it via {share}"
    return f"{_human(what).lower()} via {share}"


def iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def month_name(file_name: str) -> str:
    return file_name[:-len(".jsonl")] if file_name.endswith(".jsonl") else file_name
