"""A real dashboard view, cut down to a share. Pure functions.

Another Home Assistant can draw the owner's cards as they are, with its own card
code, on its own copies of the shared devices. So for a home the view travels as
Home Assistant card settings, not as Xenia's reduced cards (`dashboard.py`, kept
for phones). Nothing here knows any card type except the few that hold other
cards. A card type that appears next year, or one from HACS, goes through the
same one rule:

    Every string that looks like a device ("light.kitchen") must be one the
    share allows. If not, the smallest list item that holds it is removed:
    one row of an entities card, or the whole card.

Also removed, at any depth, whatever could carry something other than devices:
taps and holds (they can run any action), visibility rules (they name users),
links, images, styles (`card_mod`, `style`, `theme`), free text and templates.
With built-in cards only, a string stays only when it is a device, a short
setting word (`heat`, `mdi:lamp`, `last-changed`), or a card's `title`, `name`
or `heading` as plain text of at most 60 characters. A card left with no shared
device in it is removed, so the view can never be used to pass along content of
its own.

What arrives from another home is checked once on arrival (`sane_view`): a view
nested deeper than MAX_DEPTH, larger than MAX_REMOTE_BYTES or not made of JSON
objects is dropped whole. Every walk below stops at MAX_DEPTH as well.

ONLY HOME ASSISTANT'S OWN CARDS TRAVEL. Some cards from HACS run code
written in their settings (button-card's [[[ ]]], ${ } templates, EVAL:). A home
that sent such a card could run code in the other home's browser. So a card
that is not one of Home Assistant's built-in cards is turned into a built-in
one showing its devices (a tile for one, a list for more), and the same for
card features, badges and view types. Built-in cards never run their settings.

HACS CARDS, WHEN BOTH HOMES SAY YES. The owner can let a share send its HACS
cards, and the receiving home can choose to show them, each after a warning.
Then `custom=True`: card types and their text pass, but the same device rule
holds INSIDE text too. Every device named in a template (`states['light.a']`)
must be in the share and is renamed to the other home's copy; a template that
names anything else removes its card. Taps, links and images still go.

The same function runs twice: on the owner's side with "is it shared?", and on
the receiving side with "which local copy is it?", because the receiving home
does not have to trust the home that sent the view either.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

ENTITY_RE = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z0-9_]+$")

# Keys removed wherever they appear.
STRIP_KEYS = frozenset({
    "tap_action", "hold_action", "double_tap_action",
    "icon_tap_action", "icon_hold_action", "icon_double_tap_action",
    "actions", "action", "service", "service_data", "perform_action", "data", "target",
    "visibility", "users", "user",
    "url", "url_path", "navigation_path", "image", "camera_image", "camera_view",
    "state_image", "dark_mode_image", "entity_picture", "background",
    "content", "template", "iframe",
    # Styles: card-mod applies them to built-in cards too, and they can load addresses.
    "card_mod", "style", "styles", "theme", "css", "extra_styles",
})
# Card types that are content, not devices, or show where people are.
DROP_TYPES = frozenset({"markdown", "iframe", "webpage", "picture", "picture-elements",
                        "picture-glance", "map", "conditional"})
# Card types whose job is to hold other cards; kept while they hold something.
HOLDERS = frozenset({"vertical-stack", "horizontal-stack", "grid"})
VIEW_TYPES = frozenset({"masonry", "sections", "panel", "sidebar"})
# Text some HACS cards evaluate as code. Never sent, even inside built-in cards.
CODE_MARKS = ("[[[", "${", "EVAL:", "{{", "{%", "<script", "javascript:")
MAX_DEPTH = 30
# Devices named inside text (templates), found by their domain so that
# `hass.states` or `entity.state` are not taken for devices.
DOMAINS = ("alarm_control_panel|automation|binary_sensor|button|calendar|camera|climate|counter|cover|"
           "date|datetime|device_tracker|event|fan|group|humidifier|image|input_boolean|input_button|"
           "input_datetime|input_number|input_select|input_text|lawn_mower|light|lock|media_player|"
           "number|person|remote|scene|schedule|script|select|sensor|siren|sun|switch|text|time|"
           "timer|todo|update|vacuum|valve|water_heater|weather|zone")
IN_TEXT = re.compile(r"(?<![A-Za-z0-9_])(?:%s)\.[a-z0-9_]+(?![A-Za-z0-9_])" % DOMAINS)
TEXT_ONLY = frozenset({"heading"})
VIEW_KEYS = ("title", "path", "type", "icon", "max_columns", "dense_section_placement",
             "cards", "sections", "badges")
MAX_BYTES = 200_000
MAX_REMOTE_BYTES = 400_000      # a view as another home sends it, before the cut
# Free text a built-in card may keep: plain, short, never a link or code.
TEXT_KEYS = frozenset({"title", "name", "heading"})
MAX_TEXT = 60
# A setting word: no spaces, nothing that opens a link, markup or code.
TOKEN_RE = re.compile(r"^[^\s/(){}<>`\\\"'@\[\]]{0,40}$")


class _Out(Exception):
    """This node names a device that is not allowed here."""


Resolve = Callable[[str], Optional[str]]


def _bad_link(s: str) -> bool:
    return "://" in s or "//" in s or "url(" in s.lower() or s.startswith("/")


def _plain_text(s: str) -> bool:
    """A card's title, name or heading, as built-in cards may keep it."""
    return (len(s) <= MAX_TEXT and not _bad_text(s) and "//" not in s and "url(" not in s.lower()
            and not any(c in s for c in "<>") and all(c >= " " for c in s))


def _token(s: str) -> bool:
    return bool(TOKEN_RE.match(s)) and not _bad_text(s)


def _bad_text(s: str) -> bool:
    return any(m in s for m in CODE_MARKS) or "://" in s or s.startswith("/")


def _devices(node: Any, out: list, depth: int = 0) -> list:
    if depth > MAX_DEPTH:
        return out
    if isinstance(node, str):
        if ENTITY_RE.match(node) and node not in out:
            out.append(node)
    elif isinstance(node, list):
        for x in node[:500]:
            _devices(x, out, depth + 1)
    elif isinstance(node, dict):
        for k, v in list(node.items())[:200]:
            if k not in STRIP_KEYS:
                _devices(v, out, depth + 1)
    return out


def sane_view(view: Any) -> Optional[dict]:
    """A view as another home sent it, checked once on arrival: a dict of JSON
    values, at most MAX_DEPTH deep and MAX_REMOTE_BYTES long. Anything else is
    None (the share then shows without its view). No recursion: a hostile view
    cannot exhaust the stack here."""
    if not isinstance(view, dict):
        return None
    stack: list[tuple[Any, int]] = [(view, 0)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if depth > MAX_DEPTH or nodes > 200_000:
            return None
        if isinstance(node, dict):
            for k, v in node.items():
                if not isinstance(k, str):
                    return None
                stack.append((v, depth + 1))
        elif isinstance(node, list):
            stack.extend((x, depth + 1) for x in node)
        elif not (node is None or isinstance(node, (str, bool, int, float))):
            return None
    try:
        if len(json.dumps(view, separators=(",", ":"))) > MAX_REMOTE_BYTES:
            return None
    except (TypeError, ValueError):
        return None
    return view


def builtin_only(node: Any, depth: int = 0) -> Any:
    """Every card that is not Home Assistant's own, rebuilt as one that is.
    Custom features and badges are dropped; a custom view type is dropped."""
    if depth > MAX_DEPTH:
        return None
    if isinstance(node, list):
        out = [builtin_only(x, depth + 1) for x in node[:500]]
        return [x for x in out if x is not None]
    if not isinstance(node, dict):
        return node
    t = node.get("type")
    if isinstance(t, str) and (t.startswith("custom:") or ":" in t):
        ents = _devices(node, [])
        if not ents:
            return None
        if len(ents) == 1:
            return {"type": "tile", "entity": ents[0]}
        return {"type": "entities", "entities": ents}
    return {k: builtin_only(v, depth + 1) for k, v in list(node.items())[:200]}


def _in_text(text: str, resolve: Resolve, refs: list[str]) -> str:
    """Devices named inside text, each checked and renamed. Raises _Out."""
    def one(m: "re.Match") -> str:
        new = resolve(m.group(0))
        if new is None:
            raise _Out(m.group(0))
        refs.append(new)
        return new
    return IN_TEXT.sub(one, text)


def _clean(node: Any, resolve: Resolve, refs: list[str], depth: int = 0, custom: bool = False) -> Any:
    """Raises _Out when this node must go; returns the cleaned node otherwise."""
    if depth > MAX_DEPTH:
        raise _Out("deep")
    if isinstance(node, str):
        if ENTITY_RE.match(node):
            new = resolve(node)
            if new is None:
                raise _Out(node)
            refs.append(new)
            return new
        if custom:
            return _in_text(node[:20000], resolve, [])
        if not _token(node):
            raise _Out("text")     # free text in a list (built-in cards): that item goes
        return node
    if isinstance(node, bool) or isinstance(node, (int, float)) or node is None:
        return node
    if isinstance(node, list):
        out = []
        for item in node[:500]:
            mine: list[str] = []
            try:
                out.append(_clean(item, resolve, mine, depth + 1, custom))
            except _Out:
                continue
            refs.extend(mine)
        return out
    if isinstance(node, dict):
        t = node.get("type")
        if t in DROP_TYPES or (not custom and isinstance(t, str) and ":" in t):
            raise _Out(str(t))
        out = {}
        for k, v in list(node.items())[:200]:
            if not isinstance(k, str) or k in STRIP_KEYS:
                continue
            if isinstance(v, str):
                if custom:
                    if _bad_link(v):
                        continue
                elif not (ENTITY_RE.match(v) or _token(v) or (k in TEXT_KEYS and _plain_text(v))):
                    continue       # free text, a style, a link: built-in cards keep none of it
            if ENTITY_RE.match(k):          # a device named as a key counts too
                k2 = resolve(k)
                if k2 is None:
                    raise _Out(k)
                refs.append(k2)
                k = k2
            if isinstance(v, str) and not custom and not ENTITY_RE.match(v):
                out[k] = v         # a setting word, or a plain title / name / heading
                continue
            out[k] = _clean(v, resolve, refs, depth + 1, custom)
        return out
    raise _Out("?")   # anything that is not JSON


def _count(node: Any) -> int:
    """Devices anywhere inside (already resolved)."""
    if isinstance(node, str):
        return 1 if ENTITY_RE.match(node) else 0
    if isinstance(node, list):
        return sum(_count(x) for x in node)
    if isinstance(node, dict):
        return sum(_count(v) for k, v in node.items() if k != "type")
    return 0


def _prune_cards(cards: Any) -> list:
    out = []
    for c in cards if isinstance(cards, list) else []:
        if not isinstance(c, dict):
            continue
        t = c.get("type")
        if t in HOLDERS or "cards" in c:
            kids = _prune_cards(c.get("cards"))
            if kids:
                out.append({**c, "cards": kids})
            continue
        if t in TEXT_ONLY:
            out.append(c)
            continue
        if _count(c):
            out.append(c)
    # A heading with nothing after it is dropped.
    return [c for i, c in enumerate(out)
            if c.get("type") not in TEXT_ONLY
            or (i + 1 < len(out) and out[i + 1].get("type") not in TEXT_ONLY)]


def scope_view(view: Any, resolve: Resolve, custom: bool = False) -> Optional[dict]:
    """One dashboard view -> the same view holding only what `resolve` allows,
    with each device renamed to what `resolve` returns. None if nothing is left
    or the view is too big to send. `custom=True` keeps HACS cards (see top)."""
    if not isinstance(view, dict):
        return None
    base = {k: view[k] for k in VIEW_KEYS if k in view}
    if not custom:
        if base.get("type") not in VIEW_TYPES:
            base.pop("type", None)
        base = builtin_only(base)
    try:
        got = _clean(base, resolve, [], 0, custom)
    except _Out:
        return None
    out: dict = {k: got[k] for k in ("title", "path", "type", "icon", "max_columns",
                                     "dense_section_placement") if k in got}
    cards = _prune_cards(got.get("cards"))
    if cards:
        out["cards"] = cards
    secs = []
    for s in got.get("sections") or []:
        if not isinstance(s, dict):
            continue
        kids = _prune_cards(s.get("cards"))
        if any(k.get("type") not in TEXT_ONLY for k in kids):
            secs.append({**s, "cards": kids})
    if secs:
        out["sections"] = secs
    badges = [b for b in got.get("badges") or [] if _count(b)]
    if badges:
        out["badges"] = badges
    if not (cards or secs or badges):
        return None
    if len(json.dumps(out)) > MAX_BYTES:
        return None
    return out


def devices_in(view: Any) -> list[str]:
    """Every device a view mentions, in order (for "not shared yet")."""
    seen: dict[str, None] = {}

    def walk(n: Any, depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        if isinstance(n, str) and ENTITY_RE.match(n):
            seen.setdefault(n, None)
        elif isinstance(n, list):
            for x in n:
                walk(x, depth + 1)
        elif isinstance(n, dict):
            for k, v in n.items():
                if k not in STRIP_KEYS:
                    walk(v, depth + 1)
    walk(view, 0)
    return list(seen)


def find_view(config: Any, path: Any) -> Optional[dict]:
    """The view a share points at, by its path, or by its position for views
    without a path."""
    views = config.get("views") if isinstance(config, dict) else None
    if not isinstance(views, list):
        return None
    for i, v in enumerate(views):
        if isinstance(v, dict) and (v.get("path") or str(i)) == str(path):
            return v
    return None
