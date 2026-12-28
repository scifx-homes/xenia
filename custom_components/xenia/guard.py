"""The rollback guard in Home Assistant: the repair the owner sees after a restore.

"Restored from <date>: confirm N control shares" -- one row per paused share in its
fix flow (repairs.py). The decisions themselves are recovery.py's and store.py's.
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, ISSUE_KEY, ISSUE_NEW_LINKS, ISSUE_RESTORED


def _date(at) -> str:
    return (at or "an unknown date")[:10]


def sync_issues(hass: HomeAssistant, st) -> None:
    """Make the repairs say what the store holds now (call after any change)."""
    r = st.restore or {}
    if st.paused or r.get("revoked"):
        ir.async_create_issue(
            hass, DOMAIN, ISSUE_RESTORED, is_fixable=True, is_persistent=False,
            severity=ir.IssueSeverity.WARNING, translation_key=ISSUE_RESTORED,
            translation_placeholders={"date": _date(r.get("from")), "n": str(len(st.paused)),
                                      "revoked": str(len(r.get("revoked") or [])),
                                      "known": ("This home knew what changed since, so shares revoked after "
                                                "that date are revoked again."
                                                if r.get("known") else
                                                "This home can't tell what changed after that date.")})
    else:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_RESTORED)
    # Until the owner turns the share off or makes another new link (or ignores the issue).
    rk = [sid for sid in (r.get("rekeyed") or []) if sid in st.shares and st.shares[sid].revoked is None
          and (st.shares[sid].link_made or {}).get("by") == "restore"]
    if rk:
        ir.async_create_issue(
            hass, DOMAIN, ISSUE_NEW_LINKS, is_fixable=False, is_persistent=False,
            severity=ir.IssueSeverity.WARNING, translation_key=ISSUE_NEW_LINKS,
            translation_placeholders={"date": _date(r.get("from")), "n": str(len(rk)),
                                      "names": ", ".join(st.shares[sid].label for sid in rk)[:400]})
    else:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_NEW_LINKS)
    if st.newer_events:
        ir.async_create_issue(hass, DOMAIN, ISSUE_KEY, is_fixable=False, severity=ir.IssueSeverity.ERROR,
                              translation_key=ISSUE_KEY,
                              translation_placeholders={"date": _date(r.get("from"))})
    else:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_KEY)


def paused_rows(hass: HomeAssistant, st) -> list[dict]:
    """The paused shares, for the panel and the repair: never a secret."""
    out = []
    for sid, info in st.paused.items():
        s = st.shares.get(sid)
        if s is None:
            continue
        ctl = [e.entity_id for e in s.entities if e.access == "control"]
        out.append({"id": sid, "label": s.label, "control": ctl, "since": info.get("since"),
                    "restored_from": info.get("from"), "why": info.get("why")})
    return sorted(out, key=lambda r: r["label"] or r["id"])
