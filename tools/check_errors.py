"""Error text on screen is always words: never "[object Object]" (GitHub discussion #4).

    python tools/check_errors.py

1. Runs tools/check_errtext.mjs (node): panel.js's errText, the red banner, the Received
   tab's list, Try again and the dropped-connection refresh, fed every shape of error the
   panel can catch.
2. Reads every script the panel and the phone page use: whatever a `catch` caught may only
   reach the screen through errText, this._fail or this._showError (it may be looked at
   for .code / .name, logged, or thrown on). Anything else (String(e), `${e}`, e.message,
   text: e) is a FAIL, with its line.

No Home Assistant needed. XENIA_PKG=<a copy of custom_components/xenia> checks that copy
(tools/mutate_errtext.py uses this).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.environ.get("XENIA_PKG") or os.path.join(HERE, "..", "custom_components", "xenia")
WWW = os.path.join(PKG, "www")
results: list[bool] = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)[:300]))


# ---------------------------------------------------------------- 1. run it
def run_node():
    node = shutil.which("node")
    if not node:
        ck("node is installed (needed for the panel's own checks)", False)
        return
    r = subprocess.run([node, os.path.join(HERE, "check_errtext.mjs"), PKG], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("{")]
    ck("check_errtext.mjs ran to the end", r.returncode == 0 and len(lines) > 100,
       (r.stderr.strip().splitlines() or ["(no output)"])[-1] + f" ({len(lines)} checks)")
    for ln in lines:
        x = json.loads(ln)
        ck(x["name"], x["ok"], f"got {x['got']!r}")


# ---------------------------------------------------------------- 2. read it
SCRIPTS = ("panel.js", "push_panel.js", "share.js", "push.js", "strategy.js", "intercom.js", "intercom-mic.js",
           "announce.js", "sw.js")


def _block(src: str, start: int) -> str:
    """The text from the '{' at or after start to its matching '}' (strings and comments are
    rough-skipped; good enough for this code, and a mismatch only makes the block longer)."""
    i = src.index("{", start)
    depth, j, q = 0, i, None
    while j < len(src):
        c = src[j]
        if q:
            if c == "\\":
                j += 2
                continue
            if c == q:
                q = None
        elif c in "\"'`":
            q = c
        elif c == "/" and src[j:j + 2] == "//":
            j = src.find("\n", j)
            if j < 0:
                break
            continue
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return src[i:j + 1]
        j += 1
    return src[i:]


def _arrow_body(src: str, start: int) -> str:
    """The body of `.catch((e) => ...)`: a block, or the expression up to the closing paren."""
    k = start
    while src[k] in " \t\n":
        k += 1
    if src[k] == "{":
        return _block(src, k)
    depth, j = 1, k
    while j < len(src) and depth:
        depth += {"(": 1, ")": -1}.get(src[j], 0)
        j += 1
    return src[k:j - 1]


def allowed_uses(name: str):
    n = re.escape(name)
    return [
        rf"errText\(\s*{n}\s*\)",                 # errText(e)
        rf"_showError\(\s*{n}\b",                 # this._showError(e, "Could not ...")
        rf"_fail\((?:[^()]|\([^()]*\))*,\s*{n}\s*\)",   # this._fail("Could not ...", e)
        rf"\b{n}\s*\.\s*(?:code|name)\b",         # looked at, never shown
        rf"\btypeof\s+{n}\b",
        rf"\bthrow\s+{n}\b",                      # thrown on, to a caller that shows it
        rf"console\.(?:error|warn|log)\((?:[^()]|\([^()]*\))*\b{n}\b(?:[^()]|\([^()]*\))*\)",
        rf"(?<![\w.]){n}\s*(?:&&|\|\||\?(?!\.))",  # e && e.code, e ? ... : ...
        rf"!\s*{n}\b",
    ]


def scan(fname: str, src: str):
    bad = []
    caught = [(m.group(1), _block(src, m.end()), m.start()) for m in re.finditer(r"\bcatch\s*\(\s*(\w+)\s*\)\s*", src)]
    caught += [(m.group(1), _arrow_body(src, m.end()), m.start())
               for m in re.finditer(r"\.catch\(\s*\(?\s*(\w+)\s*\)?\s*=>", src)]
    for name, body, at in caught:
        rest = body
        for rx in allowed_uses(name):
            rest = re.sub(rx, " ", rest)
        for m in re.finditer(rf"(?<![\w.$]){re.escape(name)}(?![\w$])", rest):
            line = src.count("\n", 0, at) + 1 + rest.count("\n", 0, m.start())
            ctx = rest[max(0, m.start() - 40):m.end() + 40].replace("\n", " ")
            bad.append(f"{fname}:{line}: {ctx.strip()}")
    return bad


def read_checks():
    for f in SCRIPTS:
        p = os.path.join(WWW, f)
        if not os.path.exists(p):
            continue
        src = open(p, encoding="utf-8").read()
        bad = scan(f, src)
        ck(f"{f}: a caught error reaches the screen only through errText", not bad, " | ".join(bad[:4]))
        # the old way, anywhere: String() of an error, or an error in a template
        shown = src
        if "function errDetail(" in src:      # the raw error for the log, never on screen
            i = src.index("function errDetail(")
            shown = src[:i] + src[i + len(_block(src, i)):]
        ugly = [m.group(0) for m in re.finditer(r"String\(\s*(?:e|err|error|ex|reason)\s*(?:\|\||\))", shown)]
        ugly += [m.group(0) for m in re.finditer(r"\$\{\s*(?:e|err|error|ex|reason)\s*\}", shown)]
        ck(f"{f}: no String(e) or ${{e}} of an error", not ugly, ugly[:4])
    panel = open(os.path.join(WWW, "panel.js"), encoding="utf-8").read()
    # every red banner on the Received tab names what failed
    recv = panel[panel.index("/* ============================================================== Received */"):]
    bare = re.findall(r"_showError\(\s*\w+\s*\)", recv)
    ck("Received tab: no banner without what failed", not bare, bare)
    bare_all = re.findall(r"_showError\(\s*(?:e|err|error)\s*\)", panel)
    ck("panel.js: no banner of a bare caught error anywhere", not bare_all, bare_all)
    ck("panel.js: the dropped connection asks again when it is back",
       'addEventListener("ready", this._onReady)' in panel and 'removeEventListener("ready", this._onReady)' in panel)
    ws = open(os.path.join(PKG, "ws.py"), encoding="utf-8").read()
    ck("ws.py: xenia/panel_error is registered and logs at debug",
       '"xenia/panel_error"' in ws and "ws_panel_error," in ws and re.search(r"_LOGGER\.debug\(\"Panel", ws))
    # the scanner itself: it must catch what it is for
    probe = 'try { x(); } catch (e) { this._toast(`Oops: ${e}`); }\n' \
            'try { x(); } catch (err) { box.textContent = err.message; }\n' \
            'try { x(); } catch (e) { this._showError(e); el("p", { text: String(e) }); }\n' \
            'p.catch((e) => show(e));\n'
    ck("the reader finds each kind of slip (self-test)", len(scan("probe", probe)) >= 4, scan("probe", probe))
    ok_probe = 'try { x(); } catch (e) { if (e && e.code === "x") return; this._showError(e, "Could not x"); ' \
               'this._toast(`Could not: ${errText(e)}`); console.error("x", e); }\n'
    ck("the reader lets the right ways through (self-test)", not scan("probe", ok_probe), scan("probe", ok_probe))


if __name__ == "__main__":
    print("errText and the panel, run in node:")
    run_node()
    print("\nthe scripts, read:")
    read_checks()
    print("\n  %d of %d" % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)
