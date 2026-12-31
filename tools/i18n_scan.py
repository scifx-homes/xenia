"""Finds the user-facing English in the panel's and the phone page's scripts, for
tools/check_i18n.py: anything that would be words on screen must be tr("key") with the words
in www/i18n/en.json.

A small JavaScript lexer, enough for this repo's hand-written scripts: lex(src) -> tokens.
Strings, templates (`..${expr}..`, expressions lexed recursively), regex literals,
comments, identifiers, numbers, punctuation, each with start/end offsets into src.
Then each string or template literal gets a verdict, "ui" (words) or "code", from where it
stands (a class, a compared value, an object key, an element's tag, a message type ...) and
what it says (a sentence, a capitalised word, "…").
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

PUNCT3 = ["===", "!==", "**=", "...", "<<=", ">>=", ">>>", "&&=", "||=", "??="]
PUNCT2 = ["=>", "==", "!=", "<=", ">=", "&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=", "/=", "%=",
          "&=", "|=", "^=", "<<", ">>", "**"]
REGEX_PREV_PUNCT = set("( , = : [ ! & | ? { } ; + - * % < > ~ ^".split()) | {"=>", "==", "===", "!=", "!==", "&&",
                                                                          "||", "??", "+=", "-=", "<=", ">="}
REGEX_PREV_KW = {"return", "typeof", "case", "else", "in", "of", "new", "delete", "void", "throw", "instanceof",
                 "do", "yield", "await"}


@dataclass
class Tok:
    kind: str          # str tpl regex comment ident num punct
    start: int
    end: int
    text: str
    value: str = ""    # str: the decoded value
    parts: list = field(default_factory=list)
    depth: int = 0     # template nesting depth (0 = top)


def _str_end(src, i):
    q = src[i]
    j = i + 1
    while j < len(src):
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == q:
            return j + 1
        if c == "\n":
            raise ValueError(f"newline in string at {i}")
        j += 1
    raise ValueError(f"unterminated string at {i}")


def decode(raw):
    """The value of a JS string literal's body (common escapes only)."""
    out, j = [], 0
    while j < len(raw):
        c = raw[j]
        if c == "\\" and j + 1 < len(raw):
            n = raw[j + 1]
            m = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "`": "`", "$": "$", "0": "\0",
                 "b": "\b", "f": "\f", "v": "\v"}
            if n in m:
                out.append(m[n]); j += 2; continue
            if n == "u":
                if raw[j + 2] == "{":
                    k = raw.index("}", j)
                    out.append(chr(int(raw[j + 3:k], 16))); j = k + 1; continue
                out.append(chr(int(raw[j + 2:j + 6], 16))); j += 6; continue
            if n == "x":
                out.append(chr(int(raw[j + 2:j + 4], 16))); j += 4; continue
            if n == "\n":
                j += 2; continue
            out.append(n); j += 2; continue
        out.append(c); j += 1
    return "".join(out)


def lex(src, i=0, stop_at_brace=False, depth=0):
    """Tokens from i; with stop_at_brace, stops at the '}' that closes a template ${ (returns
    (tokens, index of that brace))."""
    toks: list[Tok] = []
    braces = 0

    def prev_sig():
        for t in reversed(toks):
            if t.kind != "comment":
                return t
        return None

    n = len(src)
    while i < n:
        c = src[i]
        if c in " \t\r\n":
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            toks.append(Tok("comment", i, j, src[i:j])); i = j; continue
        if src.startswith("/*", i):
            j = src.index("*/", i + 2) + 2
            toks.append(Tok("comment", i, j, src[i:j])); i = j; continue
        if c in "\"'":
            j = _str_end(src, i)
            toks.append(Tok("str", i, j, src[i:j], decode(src[i + 1:j - 1]), depth=depth)); i = j; continue
        if c == "`":
            j = i + 1
            parts = []
            lit_start = j
            while True:
                if j >= n:
                    raise ValueError(f"unterminated template at {i}")
                ch = src[j]
                if ch == "\\":
                    j += 2; continue
                if ch == "`":
                    parts.append(("lit", src[lit_start:j], lit_start, j)); j += 1; break
                if src.startswith("${", j):
                    parts.append(("lit", src[lit_start:j], lit_start, j))
                    sub, k = lex(src, j + 2, stop_at_brace=True, depth=depth + 1)
                    parts.append(("expr", j + 2, k, sub))
                    j = k + 1
                    lit_start = j
                    continue
                j += 1
            toks.append(Tok("tpl", i, j, src[i:j], parts=parts, depth=depth)); i = j; continue
        if c == "/":
            p = prev_sig()
            is_re = p is None or (p.kind == "punct" and p.text in REGEX_PREV_PUNCT) or \
                (p.kind == "ident" and p.text in REGEX_PREV_KW)
            if is_re:
                j = i + 1
                cls = False
                while True:
                    ch = src[j]
                    if ch == "\\":
                        j += 2; continue
                    if ch == "[":
                        cls = True
                    elif ch == "]":
                        cls = False
                    elif ch == "/" and not cls:
                        break
                    elif ch == "\n":
                        raise ValueError(f"newline in regex at {i}: {src[i:i+40]!r}")
                    j += 1
                j += 1
                while j < n and src[j].isalpha():
                    j += 1
                toks.append(Tok("regex", i, j, src[i:j])); i = j; continue
        m = re.match(r"[A-Za-z_$][\w$]*", src[i:i + 200])
        if m:
            toks.append(Tok("ident", i, i + m.end(), m.group(0))); i += m.end(); continue
        m = re.match(r"\d[\w.]*", src[i:i + 100])
        if m:
            toks.append(Tok("num", i, i + m.end(), m.group(0))); i += m.end(); continue
        if c == "." and i + 1 < n and src[i + 1].isdigit():
            m = re.match(r"\.\d[\w]*", src[i:])
            toks.append(Tok("num", i, i + m.end(), m.group(0))); i += m.end(); continue
        for p3 in PUNCT3:
            if src.startswith(p3, i):
                toks.append(Tok("punct", i, i + 3, p3)); i += 3; break
        else:
            for p2 in PUNCT2:
                if src.startswith(p2, i):
                    toks.append(Tok("punct", i, i + 2, p2)); i += 2; break
            else:
                if stop_at_brace and c == "}" and braces == 0:
                    return toks, i
                if c == "{":
                    braces += 1
                elif c == "}":
                    braces -= 1
                toks.append(Tok("punct", i, i + 1, c)); i += 1
    if stop_at_brace:
        raise ValueError("unterminated ${")
    return toks


# ---------------------------------------------------------------- what is words


CODE_CALLEES = {
    "createElement", "createElementNS", "querySelector", "querySelectorAll", "getElementById", "closest",
    "matches", "getAttribute", "removeAttribute", "hasAttribute", "toggleAttribute", "addEventListener",
    "removeEventListener", "dispatchEvent", "CustomEvent", "Event", "toggle", "contains", "startsWith", "endsWith",
    "includes", "indexOf", "lastIndexOf", "split", "join", "replace", "replaceAll", "padStart", "padEnd",
    "getItem", "setItem", "removeItem", "has", "delete", "Set", "Map", "fetch", "fetchWithAuth", "import",
    "URL", "URLSearchParams", "matchMedia", "RegExp", "test", "exec", "localeCompare", "encodeURIComponent",
    "decodeURIComponent", "postMessage", "icon", "attachShadow", "define", "whenDefined", "log", "warn", "debug",
    "info", "parse", "stringify", "createObjectURL", "querySelectorAll", "getContext", "canPlayType",
    "isTypeSupported", "MediaRecorder", "Blob", "File", "request", "subscribeMessage", "subscribeEvents",
    "callService", "callApi", "send", "sendBeacon", "open", "close", "domainOf", "entries", "keys", "values",
    "Intl", "NumberFormat", "DateTimeFormat", "PluralRules", "toLocaleString", "toLocaleDateString",
    "toLocaleTimeString", "localeCompare", "at", "slice", "substring", "charAt", "replaceState", "pushState",
    "assign", "register", "getRegistration", "subscribe", "permissionState", "vibrate", "setPointerCapture",
    "RTCPeerConnection", "WebSocket", "AudioContext", "getUserMedia", "addTrack", "addTransceiver", "setCodecPreferences",
    "createAnswer", "createOffer", "setLocalDescription", "setRemoteDescription", "addIceCandidate",
    "uaLogo", "apiUrl", "apiInit", "url", "init", "api", "ws", "_ws", "callWS", "svg", "path", "node",
    "readAsText", "readAsDataURL", "_readFile", "focus", "item", "getTracks", "error",
}
CODE_KEYS = {
    "class", "className", "type", "role", "id", "for", "href", "src", "autocomplete", "inputmode", "inputMode",
    "spellcheck", "maxlength", "minlength", "min", "max", "step", "name", "value", "pattern", "d", "viewBox",
    "fill", "stroke", "mode", "url_path", "icon", "strategy", "key", "accept", "rel", "target", "method", "lang",
    "hour", "minute", "second", "day", "month", "weekday", "year", "dateStyle", "timeStyle", "style", "enterkeyhint",
    "capture", "kind", "entity", "entity_id", "state", "domain", "service", "view", "path", "show_name",
    "show_state", "layout", "dir", "rows", "cols", "tabindex", "draggable", "inert", "loading", "decoding",
    "referrerpolicy", "credentials", "cache", "redirect", "headers", "body_type", "sizes", "media", "width",
    "height", "x", "y", "cx", "cy", "r", "rx", "ry", "points", "transform", "stroke-width", "stroke-linecap",
    "stroke-linejoin", "xmlns", "preload", "playsinline", "autoplay", "muted", "controls", "crossorigin",
    "format", "unit", "unit_of_measurement", "device_class", "status", "outcome", "source", "what", "level",
    "access", "action", "code", "tag", "scope", "share_id", "link_id", "person_id", "preset_id", "url",
    "dashboard", "card", "cards", "theme", "card_mod", "entities", "attribute", "data", "hold_action",
    "tap_action", "double_tap_action", "navigation_path", "sort", "order", "kind_of", "outcomes", "sources",
    "event", "events", "every", "secret", "security", "ssid", "pin", "credentials_kind", "fk", "fragment",
    "tab", "base", "authority", "home", "slug", "language", "typ", "frame", "aspect_ratio", "camera_view",
    "camera_image", "image", "stream_type", "features", "feature", "display", "show_icon", "content_type",
    "sdp", "candidate", "sdpMid", "codec", "mimeType", "audioBitsPerSecond", "sampleRate", "channelCount",
    "echoCancellation", "noiseSuppression", "autoGainControl", "facingMode", "kinds", "when", "condition",
    "after", "rules", "entity_ids", "via", "voice", "media_content_id", "media_content_type", "speaker",
    "speakers", "lead", "style_key", "accent", "variant", "badge", "dot", "icon_name", "behavior", "block",
    "inline", "passive", "once", "capture_", "bubbles", "composed", "cancelable", "detail_kind",
}
UI_KEYS = {"text", "title", "placeholder", "aria-label", "aria-description", "label", "say", "hint", "alt",
           "note", "msg", "message", "okText", "tip", "help", "summary", "heading", "caption", "sub", "lead_text",
           "body", "empty", "none", "done", "warn", "why", "ask", "verb", "line", "name_say", "say_off", "say_on",
           "quiet_say", "fact", "facts", "short", "long", "on", "off", "one", "many", "header", "desc", "detail"}
STRONG_UI_KEYS = {"text", "title", "placeholder", "aria-label", "alt", "label"}
UI_ATTRS = {"aria-label", "title", "placeholder", "aria-description", "alt"}
DENY_WORDS = {"AbortError", "NotAllowedError", "NotFoundError", "NotReadableError", "OverconstrainedError",
              "SecurityError", "TypeError", "GET", "POST", "PUT", "DELETE", "PATCH", "Content-Disposition",
              "Content-Type", "Authorization", "X-Scifx-Key", "X-Scifx-Session", "Accept", "Space", " "}


def literal_text(tok: Tok, src: str):
    """(text with {placeholders} as X, list of expression parts) for a str or tpl token."""
    if tok.kind == "str":
        return tok.value, []
    out, exprs = [], []
    for p in tok.parts:
        if p[0] == "lit":

            out.append(decode(p[1]))
        else:
            out.append("\x00")
            exprs.append(p)
    return "".join(out), exprs


CSS_DECLS = re.compile(r"^\s*(?:[a-z-]+\s*:\s*[^;:]+;\s*)+$")
STRICT_CODE_KEYS = {"class", "className", "type", "role", "id", "for", "href", "src", "d", "viewBox", "style",
                    "autocomplete", "inputmode", "inputMode", "pattern", "mode", "url_path", "icon", "strategy",
                    "accept", "rel", "target", "method", "lang", "spellcheck", "fill", "stroke", "entity_id",
                    "entity", "service", "domain", "share_id", "link_id", "person_id", "preset_id", "url",
                    "navigation_path", "path", "dashboard", "sdp", "candidate", "mimeType", "facingMode",
                    "media_content_id", "media_content_type", "tag", "code", "status", "outcome", "access", "action",
                    "hour", "minute", "second", "day", "month", "weekday", "year", "dateStyle", "timeStyle", "kind",
                    "level", "what", "scope", "maxlength", "minlength", "min", "max", "step", "name", "key"}


CSS_CLASSES: set[str] = set()
STRONG_CLASSES = {"btn", "pill", "card", "muted", "small", "danger", "solid", "primary", "compact", "seg", "big",
                  "chip", "rcard", "full", "lim", "erow", "ok", "err", "warn", "facts", "raw", "dialog", "sheet",
                  "chips", "days", "day", "att", "afilt", "aret", "result", "links", "seeall",
                  "reachnote", "rowbtn"}
NOT_WORDS = {"use strict", "Xenia"}


def looks_ui(text: str) -> bool:
    v = text.replace("\x00", "X").strip()
    if not v:
        return False
    if v in NOT_WORDS:
        return False
    toks_ = text.split()
    if CSS_CLASSES and toks_ and all(w in CSS_CLASSES or "\x00" in w for w in toks_) and \
            any(w in STRONG_CLASSES or "-" in w for w in toks_):
        return False
    if re.fullmatch(r"[MmLlHhVvCcSsQqTtAaZz\d\s.,\x00-]+", text.strip()) and re.search(r"[\d\x00]", text) and \
            re.match(r"[MmHhVvAaLlZz]", text.strip()):
        return False
    if all(re.fullmatch(r"[\w.+*-]+/[\w.+*-]+,?", w) for w in v.split()):
        return False
    if re.fullmatch(r"https?://\S*", v):
        return False
    if re.match(r"(?:hsla?|rgba?|calc|var|url|translate|rotate|scale)\(", v):
        return False
    if v in DENY_WORDS:
        return False
    if ("{" in text and "}" in text and ";" in text and ":" in text) or CSS_DECLS.match(text) or "var(--" in text:
        return False
    if re.match(r"^M[\d.\s,-]", v) or re.match(r"^[\d\s.,-]+$", v):
        return False
    if re.search(r"https?://|^/|^\./|^#|^mdi:|^data:|^xenia[-_/]|^ha-|^hui-|^custom:", v) and " " not in v.strip():
        return False
    words = re.findall(r"[A-Za-z]{2,}", v)
    if not words:
        return v.endswith("…") and len(v) > 1
    if " " in v:
        # selectors and attribute lists
        if re.search(r"\[[\w-]+(?:[~|^$*]?=[^\]]*)?\]|:not\(|^[.#][\w-]+\s", v) and not re.search(r"[a-z]{3,} [a-z]{3,} [a-z]{3,}", v):
            return False
        return True
    if v.endswith("…"):
        return True
    if text.endswith(" ") and not text.startswith(" ") and re.fullmatch(r"[a-z]{3,}", v) and v not in CSS_CLASSES:   # "updated " + a date
        return True
    if re.fullmatch(r"[A-Z][a-z]+(?:[-'][A-Za-z]+)*[.!?:]?", v):     # a capitalised word
        return True
    if re.fullmatch(r"[A-Z][a-z]+[A-Z][\w]*", v):                    # CamelCase: code
        return False
    if re.search(r"[a-z]{2,}[.!?]$", v) and not re.search(r"[._/]\w", v[:-1]):   # "done."
        return True
    return False


def contexts(toks: list[Tok]):
    """Yield (index, tok, ctx) for each str/tpl token, with ctx: prev, prev2, next, callee,
    argi, key, attr (setAttribute's first arg when this is its second)."""
    stack = []     # (char, callee, argi, key)
    sig = [i for i, t in enumerate(toks) if t.kind != "comment"]
    pos = {i: n for n, i in enumerate(sig)}

    def at(n):
        return toks[sig[n]] if 0 <= n < len(sig) else None

    for n, i in enumerate(sig):
        t = toks[i]
        if t.kind == "punct" and t.text in "([{":
            callee = None
            if t.text == "(":
                p = at(n - 1)
                if p is not None and p.kind == "ident" and p.text not in ("if", "while", "for", "switch", "catch",
                                                                           "return", "typeof", "await", "function"):
                    callee = p.text
                elif p is not None and p.kind == "punct" and p.text == ")":
                    callee = "(call)"
            stack.append([t.text, callee, 0, None, n])
            continue
        if t.kind == "punct" and t.text in ")]}":
            if stack:
                stack.pop()
            continue
        if t.kind == "punct" and t.text == "," and stack:
            stack[-1][2] += 1
            continue
        if t.kind in ("str", "tpl"):
            prev, prev2, prev3, nxt = at(n - 1), at(n - 2), at(n - 3), at(n + 1)
            ctx = {"prev": prev.text if prev else None, "prev2": prev2.text if prev2 else None,
                   "next": nxt.text if nxt else None, "callee": None, "argi": None, "key": None, "attr": None,
                   "objkey": False}
            # innermost call
            for fr in reversed(stack):
                if fr[0] == "(":
                    ctx["callee"], ctx["argi"] = fr[1], fr[2]
                    break
                if fr[0] == "{":
                    break
            if stack and stack[-1][0] == "(" and stack[-1][1] == "setAttribute" and stack[-1][2] == 1:
                first = at(stack[-1][4] + 1)
                if first is not None and first.kind == "str":
                    ctx["attr"] = first.value
            if nxt is not None and nxt.text == ":" and prev is not None and prev.text in ("{", ","):
                ctx["objkey"] = True
            if prev is not None and prev.text == ":" and prev2 is not None and prev2.kind in ("ident", "str") and \
                    prev3 is not None and prev3.text in ("{", ","):
                ctx["key"] = prev2.value if prev2.kind == "str" else prev2.text
            yield i, t, ctx


def verdict(tok: Tok, ctx: dict, text: str) -> tuple[str, str]:
    """('ui'|'code', why)."""
    cmp_ops = {"===", "!==", "==", "!="}
    if ctx["objkey"]:
        return "code", "object key"
    if ctx["prev"] in cmp_ops or ctx["next"] in cmp_ops:
        return "code", "compared"
    if ctx["prev"] == "case":
        return "code", "case"
    if ctx["next"] in ("in",):
        return "code", "in"
    if ctx["prev"] == "[" and ctx["next"] == "]" and ctx["prev2"] not in ("(", ",", "[", "=", ":", "return", "?", "=>"):
        return "code", "index"
    if ctx["attr"] is not None:
        return ("ui", "ui attribute") if ctx["attr"] in UI_ATTRS and looks_ui(text) else ("code", "attribute")
    if ctx["key"] in STRICT_CODE_KEYS or (ctx["key"] or "").startswith("data-") or \
            ((ctx["key"] or "").startswith("aria-") and ctx["key"] not in UI_ATTRS):
        return "code", f"key {ctx['key']}"
    if ctx["key"] in CODE_KEYS and not (" " in text.strip() or re.fullmatch(r"[A-Z][a-z]+.*", text.strip())):
        return "code", f"key {ctx['key']}"
    if ctx["callee"] in CODE_CALLEES:
        return "code", f"arg of {ctx['callee']}"
    if ctx["callee"] == "el" and ctx["argi"] == 0:
        return "code", "tag"
    if ctx["callee"] == "h" and ctx["argi"] == 0:
        return "code", "tag"
    if ctx["callee"] == "setAttribute" and ctx["argi"] == 0:
        return "code", "attribute name"
    if ctx["callee"] == "set" and ctx["argi"] == 0:
        return "code", "set key"
    if ctx["callee"] == "get" and ctx["argi"] == 0:
        return "code", "get key"
    if ctx["callee"] == "append" and ctx["argi"] == 0 and ctx["next"] == ",":
        return "code", "form field"
    if ctx["callee"] == "Error" and not re.match(r"\s*[A-Z]", text):
        return "code", "internal error"
    if ctx["key"] in STRONG_UI_KEYS and re.search(r"[A-Za-z]{2,}", text) and text.strip() not in NOT_WORDS and \
            not re.match(r"\s*https?://", text) and \
            not re.fullmatch(r"[\w.:/#-]*[_.:/#][\w.:/#-]*", text.strip()) and looks_ui(text + " x"):
        return "ui", f"key {ctx['key']}"
    if ctx["key"] in UI_KEYS:
        return ("ui", f"key {ctx['key']}") if looks_ui(text) else ("code", "no words")
    return ("ui", "looks like words") if looks_ui(text) else ("code", "no words")


def load_classes(paths):
    for p in paths:
        try:
            css = open(p, encoding="utf-8").read()
        except OSError:
            continue
        CSS_CLASSES.update(re.findall(r"\.([A-Za-z][\w-]*)", css))


def find(src: str):
    """All literals with verdicts, including those inside templates' expressions."""
    out = []

    def walk(toks, depth):
        for i, t, ctx in contexts(toks):
            text, exprs = literal_text(t, src)
            v, why = verdict(t, ctx, text)
            out.append((t, ctx, text, v, why, depth))
            for p in exprs:
                walk(p[3], depth + 1)

    walk(lex(src), 0)
    return out


def _block_of(src: str, start: int) -> str:
    """The text from the '{' at or after start to its matching '}'."""
    toks = lex(src[start:])
    depth = 0
    for t in toks:
        if t.kind == "punct" and t.text == "{":
            depth += 1
        elif t.kind == "punct" and t.text == "}":
            depth -= 1
            if depth == 0:
                return src[start:start + t.end]
    return src[start:]
