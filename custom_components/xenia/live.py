"""What a share shows, read from its dashboard each time, not copied once.

A share made from a dashboard view remembers which view (`share.source`). Every
time a page or a connected home reads the share, the view is read again and cut
down to the share, so editing the dashboard edits what they see. Access never
follows the dashboard: a device added to the view stays private until the owner
adds it to the share; the panel lists those as "not shared yet".

If the view is gone (dashboard deleted, view renamed), the layout kept from when
the share was made is used, as before.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from homeassistant.core import HomeAssistant

from . import dashboard as D
from . import grant as G
from . import view as V
from .const import DOMAIN


@dataclass
class Shown:
    view: Optional[dict] = None          # Home Assistant cards, for another home
    view_full: Optional[dict] = None     # with HACS cards, when the owner allows them
    layout: list = field(default_factory=list)   # reduced cards, for a phone
    unshared: list = field(default_factory=list)  # devices on the view, not in the share
    follows: bool = False                # read from the dashboard just now


def fit_layout(cards: list, entity_ids: list[str]) -> list[dict]:
    """Reduced cards cut to the share, then a tile for every shared device the
    cards did not place."""
    allowed = set(entity_ids)
    layout = D.restrict(D.clean_layout(cards or []), allowed)
    placed = set(D.entities_in(layout))
    return layout + D.default_layout([e for e in entity_ids if e not in placed])


def _source(share: G.Share) -> Optional[tuple]:
    src = share.source if isinstance(share.source, dict) else None
    if not src or "view" not in src:
        return None
    return src.get("dashboard"), src.get("view")


def _shown(hass: HomeAssistant, share: G.Share, cfg: Optional[dict]) -> Shown:
    src = _source(share)
    v = V.find_view(cfg, src[1]) if (src and cfg) else None
    if v is None:
        return Shown(layout=share.layout)
    allowed = share.scope()
    ids = [e.entity_id for e in share.entities]
    view = V.scope_view(v, lambda e: e if e in allowed else None)
    full = (V.scope_view(v, lambda e: e if e in allowed else None, custom=True)
            if share.allow_custom else None)
    layout = fit_layout(D.view_cards(v)[0], ids)
    unshared = [e for e in V.devices_in(v) if e not in allowed and hass.states.get(e) is not None]
    return Shown(view=view, view_full=full, layout=layout, unshared=unshared, follows=True)


async def shown(hass: HomeAssistant, share: G.Share) -> Shown:
    src = _source(share)
    cfg = await hass.data[DOMAIN]["dash"].load(src[0]) if src else None
    return _shown(hass, share, cfg)


def shown_cached(hass: HomeAssistant, share: G.Share) -> Shown:
    """Same, from what was read last; for lists that cannot wait."""
    src = _source(share)
    cfg = hass.data[DOMAIN]["dash"].cached(src[0]) if src else None
    return _shown(hass, share, cfg)


async def warm(hass: HomeAssistant, shares) -> None:
    """Read every dashboard these shares follow, so `shown_cached` has them."""
    for key in {(_source(s) or (None,))[0] for s in shares if _source(s)}:
        await hass.data[DOMAIN]["dash"].load(key)
