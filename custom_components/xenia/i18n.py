"""The phone page's words, in the reader's language (docs/TRANSLATING.md).

The panel loads its words itself (www/i18n.js). The phone page is public and must not wait
for a second request, so the home puts its words into the page: the language is the best
match for the browser's Accept-Language among the files in www/i18n/, and English is always
there too, for any key the language does not have yet. share.html's own text is filled in
here as well ({{group.key}}), so even the no-JavaScript line is in the reader's language.

No Home Assistant imports: tools/check_i18n.py runs this as it is.
"""
from __future__ import annotations

import html
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
I18N_DIR = os.path.join(HERE, "www", "i18n")
PAGE_GROUPS = ("page", "page_push", "page_intercom", "page_announce", "page_html")
_CODE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$")
_cache: dict[str, tuple[float, dict]] = {}


def languages(folder: str = I18N_DIR) -> list[str]:
    """The languages there are words for ("en" first)."""
    try:
        have = sorted(f[:-5] for f in os.listdir(folder) if f.endswith(".json") and _CODE.match(f[:-5]))
    except OSError:
        have = []
    return ["en"] + [c for c in have if c != "en"]


def choose(accept_language: str | None, have: list[str]) -> str:
    """The best language in `have` for an Accept-Language header; "en" when none fits."""
    wanted = []
    for i, part in enumerate((accept_language or "").split(",")[:20]):
        bits = part.strip().split(";")
        code = bits[0].strip().replace("_", "-")
        if not code or code == "*" or not _CODE.match(code):
            continue
        q = 1.0
        for b in bits[1:]:
            if b.strip().startswith("q="):
                try:
                    q = float(b.strip()[2:])
                except ValueError:
                    q = 0.0
        if q > 0:
            wanted.append((-q, i, code))
    lower = {c.lower(): c for c in have}
    for _, _, code in sorted(wanted):
        c = code.lower()
        if c.split("-")[0] == "en":
            return "en"
        if c in lower:
            return lower[c]
        if c.split("-")[0] in lower:
            return lower[c.split("-")[0]]
    return "en"


def words(code: str, folder: str = I18N_DIR) -> dict:
    """{group: {key: text}} for a language, read again only when its file changes."""
    p = os.path.join(folder, f"{code}.json")
    try:
        mtime = os.path.getmtime(p)
    except OSError:
        return {}
    hit = _cache.get(p)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    _cache[p] = (mtime, d)
    return d


def _look(d: dict, en: dict, key: str) -> str:
    g, _, k = key.partition(".")
    for src in (d, en):
        v = (src.get(g) or {}).get(k) if isinstance(src.get(g), dict) else None
        if isinstance(v, str):
            return v
    return key


def page(text: str, accept_language: str | None, folder: str = I18N_DIR) -> str:
    """share.html with its words filled in and the page scripts' words added."""
    code = choose(accept_language, languages(folder))
    en = words("en", folder)
    mine = words(code, folder) if code != "en" else {}
    out = re.sub(r"\{\{lang\}\}", code, text)
    out = re.sub(r"\{\{([a-z_]+\.[a-z0-9_]+)\}\}", lambda m: html.escape(_look(mine, en, m.group(1)), quote=True), out)
    data = {"lang": code, "words": {"en": {g: en.get(g, {}) for g in PAGE_GROUPS if g in en}}}
    if mine:
        data["words"][code] = {g: mine[g] for g in PAGE_GROUPS if isinstance(mine.get(g), dict)}
    # a data block, never run (the page's CSP allows no inline script); "<" escaped so no
    # text can close the element
    block = ('<script type="application/json" id="xenia-words">'
             + json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c") + "</script>\n")
    i = out.find("<script ")
    return out[:i] + block + out[i:] if i >= 0 else out.replace("</head>", block + "</head>", 1)
