"""Read a Home Assistant dashboard into the cards a share shows. Pure functions.

Sharing "a working dashboard" cannot mean Home Assistant's own dashboard page:
that page needs a full login, and a full login sees the whole house. So a share
keeps the SHAPE of the dashboard -- its views, card titles and which entities sit
in which card -- and the phone page draws its own versions of the cards. The
entities in those cards are the share's scope, nothing else.

Cards are reduced to one small form:

    {"type": "tile" | "entities" | "glance" | "thermostat" | "button" | "heading",
     "title": str | None, "entities": [entity_id, ...]}

Any card type not listed becomes "entities", so nothing in a view is silently
dropped. Cards with no entities (markdown, iframes, pictures) are skipped and
counted, because their content can carry anything.
"""
from __future__ import annotations

from typing import Any, Iterable

SINGLE = {  # card type -> the reduced type, for cards about one entity
    "tile": "tile", "entity": "tile", "sensor": "tile", "light": "tile",
    "button": "button", "thermostat": "thermostat", "humidifier": "tile",
    "gauge": "tile", "alarm-panel": "tile", "media-control": "tile",
    "picture-entity": "tile", "plant-status": "tile", "weather-forecast": "tile",
}
MULTI = {"entities": "entities", "glance": "glance", "history-graph": "entities",
         "statistics-graph": "entities", "map": None, "logbook": "entities", "area": "entities"}
NESTING = {"vertical-stack", "horizontal-stack", "grid", "conditional"}


def _eid(x: Any) -> str | None:
    if isinstance(x, str) and "." in x:
        return x
    if isinstance(x, dict):
        e = x.get("entity")
        if isinstance(e, str) and "." in e:
            return e
    return None


def _walk(card: Any, out: list[dict], skipped: list[str]) -> None:
    if not isinstance(card, dict):
        return
    t = str(card.get("type", ""))
    title = card.get("title") or card.get("name") or card.get("heading")
    if t in NESTING or "cards" in card or "card" in card:
        if isinstance(title, str) and title:
            out.append({"type": "heading", "title": title, "entities": []})
        for sub in card.get("cards", []) or []:
            _walk(sub, out, skipped)
        if isinstance(card.get("card"), dict):
            _walk(card["card"], out, skipped)
        return
    if t == "heading":
        txt = card.get("heading")
        if isinstance(txt, str) and txt:
            out.append({"type": "heading", "title": txt, "entities": []})
        return
    if t in SINGLE or (t not in MULTI and isinstance(card.get("entity"), str)):
        e = _eid(card.get("entity"))
        if e:
            out.append({"type": SINGLE.get(t, "tile"), "title": card.get("name"), "entities": [e]})
            return
    ents = [x for x in (_eid(v) for v in card.get("entities", []) or []) if x]
    if ents and MULTI.get(t, "entities") is not None:
        out.append({"type": MULTI.get(t) or "entities", "title": title if isinstance(title, str) else None,
                    "entities": ents})
        return
    skipped.append(t or "unknown")


def view_cards(view: dict) -> tuple[list[dict], list[str]]:
    """One dashboard view -> (cards, skipped card types). Handles the classic
    `cards` list and the sections layout (`sections[].cards`)."""
    out: list[dict] = []
    skipped: list[str] = []
    for card in view.get("cards", []) or []:
        _walk(card, out, skipped)
    for sec in view.get("sections", []) or []:
        for card in sec.get("cards", []) or []:
            _walk(card, out, skipped)
    for badge in view.get("badges", []) or []:
        e = _eid(badge)
        if e:
            out.insert(0, {"type": "glance", "title": None, "entities": [e]})
    return out, skipped


def _has_custom(node: Any, depth: int = 0) -> bool:
    """A HACS (`custom:`) card, row or feature anywhere in this part of a view."""
    if depth > 20:
        return False
    if isinstance(node, dict):
        t = node.get("type")
        if isinstance(t, str) and t.startswith("custom:"):
            return True
        return any(_has_custom(v, depth + 1) for v in node.values())
    if isinstance(node, list):
        return any(_has_custom(v, depth + 1) for v in node)
    return False


def views(config: dict) -> list[dict]:
    """Every view in a dashboard config: [{"path", "title", "cards", "skipped", "custom"}].
    `custom`: the view has HACS cards (the panel then offers to pass them on)."""
    res = []
    for i, v in enumerate(config.get("views", []) or []):
        if not isinstance(v, dict):
            continue
        cards, skipped = view_cards(v)
        res.append({"path": v.get("path") or str(i), "title": v.get("title") or "View %d" % (i + 1),
                    "cards": cards, "skipped": skipped,
                    "custom": _has_custom([v.get("cards"), v.get("sections"), v.get("badges")])})
    return res


def entities_in(cards: Iterable[dict]) -> list[str]:
    seen: dict[str, None] = {}
    for c in cards:
        for e in c.get("entities", []):
            seen.setdefault(e, None)
    return list(seen)


def restrict(cards: list[dict], allowed: set[str]) -> list[dict]:
    """Drop every entity not in the share from a layout; drop cards left empty
    (headings stay only if something follows them)."""
    out: list[dict] = []
    for c in cards:
        if c["type"] == "heading":
            out.append(dict(c))
            continue
        ents = [e for e in c.get("entities", []) if e in allowed]
        if ents:
            out.append({**c, "entities": ents})
    cleaned: list[dict] = []
    for i, c in enumerate(out):
        nxt = out[i + 1] if i + 1 < len(out) else None
        if c["type"] == "heading" and (nxt is None or nxt["type"] == "heading"):
            continue
        cleaned.append(c)
    return cleaned


CARD_TYPES = {"tile", "entities", "glance", "thermostat", "button", "heading"}


def clean_layout(cards: Any, limit: int = 200) -> list[dict]:
    """A layout from outside (the panel) in the reduced form only: known card
    types, short string titles, entity ids as strings. Anything else is dropped."""
    out: list[dict] = []
    if not isinstance(cards, list):
        return out
    for c in cards[:limit]:
        if not isinstance(c, dict) or c.get("type") not in CARD_TYPES:
            continue
        title = c.get("title")
        title = title[:80] if isinstance(title, str) and title else None
        ents = [e for e in (c.get("entities") or []) if isinstance(e, str) and "." in e][:100]
        out.append({"type": c["type"], "title": title, "entities": ents})
    return out


def default_layout(entity_ids: list[str]) -> list[dict]:
    """No dashboard picked: one tile per entity, in the order chosen."""
    return [{"type": "tile", "title": None, "entities": [e]} for e in entity_ids]
