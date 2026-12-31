"""The panel and the phone page are translatable (docs/TRANSLATING.md): this fails when they
are not any more.

    python tools/check_i18n.py                 # en.json and every language in www/i18n/
    python tools/check_i18n.py --lang-dir DIR  # also the language files in DIR (a translation
                                               # you are working on, or tools/i18n_test/)

1. No English is left hard-coded in the scripts (tools/i18n_scan.py finds words on screen);
   share.html's text is all {{group.key}}.
2. Every tr("key") and {{key}} exists in www/i18n/en.json, and every key there is used.
   Every tr() names its key as a plain string, so all of this can be checked.
3. The {placeholders} a tr() call fills are the ones its English has, and a plural is
   given its n.
4. Each language file: only keys English has, the same {placeholders} for each, plurals
   with "other". Missing keys are fine (English is used for them).
5. The config flow's translations/ (Home Assistant's own place for them) match strings.json,
   and strings.json has words for every step, error, abort, repair, entity and exception
   the code asks Home Assistant to translate.
6. The phone page in a language (i18n.py, as the home serves it) and the panel, the
   dashboard and tr() itself in node (check_i18n.mjs, with the test-only language
   tools/i18n_test/xx.json).

No Home Assistant needed (node for part 6). XENIA_PKG=<a copy of custom_components/xenia>
checks that copy.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import i18n_scan as SCAN  # noqa: E402

PKG = os.environ.get("XENIA_PKG") or os.path.join(HERE, "..", "custom_components", "xenia")
WWW = os.path.join(PKG, "www")
I18N = os.path.join(WWW, "i18n")
TEST_DIR = os.path.join(HERE, "i18n_test")
SCRIPTS = ("panel.js", "push_panel.js", "strategy.js", "share.js", "push.js", "intercom.js",
           "announce.js", "sw.js", "i18n.js")
# Literals that look like words but are not for translating, with why
ALLOW = {
    ("panel.js", 'placeholder: "on"'): "a Home Assistant state, typed as it is",
}
results: list[bool] = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)[:400]))


def load_json(p):
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def placeholders(v) -> set[str]:
    texts = v.values() if isinstance(v, dict) else [v]
    return {p for t in texts if isinstance(t, str) for p in re.findall(r"\{(\w+)\}", t)}


def flat(d: dict) -> dict:
    return {f"{g}.{k}": v for g, keys in d.items() if isinstance(keys, dict) for k, v in keys.items()}


def shape_ok(d) -> list[str]:
    bad = []
    if not isinstance(d, dict):
        return ["not an object"]
    for g, keys in d.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]*", g) or not isinstance(keys, dict):
            bad.append(f"group {g!r}")
            continue
        for k, v in keys.items():
            if not re.fullmatch(r"[a-z0-9_]+", k):
                bad.append(f"key {g}.{k}")
            if isinstance(v, dict):
                if "other" not in v or not all(isinstance(x, str) and c in ("zero", "one", "two", "few", "many", "other")
                                               for c, x in v.items()):
                    bad.append(f"plural {g}.{k}")
            elif not isinstance(v, str):
                bad.append(f"value {g}.{k}")
    return bad


# ------------------------------------------------------------------ 1. nothing hard-coded
def scan():
    SCAN.load_classes([os.path.join(WWW, f) for f in os.listdir(WWW) if f.endswith(".css")])
    for f in SCRIPTS:
        p = os.path.join(WWW, f)
        if os.path.exists(p):
            src = open(p, encoding="utf-8").read()
            SCAN.CSS_CLASSES.update(re.findall(r"(?m)^\s*\.([A-Za-z][\w-]*)", src))
            SCAN.CSS_CLASSES.update(re.findall(r"\.([A-Za-z][\w-]*)\s*[,{]", src))
    for f in SCRIPTS:
        p = os.path.join(WWW, f)
        if not os.path.exists(p):
            continue
        src = open(p, encoding="utf-8").read()
        skip = []
        if "function errDetail(" in src:          # the raw error for the log, never on screen
            i = src.index("function errDetail(")
            skip.append((i, i + len(SCAN._block_of(src, i))))
        left = []
        for t, ctx, text, v, why, depth in SCAN.find(src):
            if v != "ui" or ctx.get("callee") == "tr" or any(a <= t.start < b for a, b in skip):
                continue
            line = src.count("\n", 0, t.start) + 1
            row = src.splitlines()[line - 1]
            if any(fn == f and snippet in row for (fn, snippet) in ALLOW):
                continue
            left.append(f"{f}:{line} {text.strip()[:60]!r}")
        ck(f"{f}: no English left in the code (all of it is tr(\"key\"))", not left, " | ".join(left[:6]))
    html = open(os.path.join(WWW, "share.html"), encoding="utf-8").read()
    body = re.sub(r"(?s)<script.*?</script>|<style.*?</style>|<!--.*?-->|<title>.*?</title>", "", html)
    texts = [t.strip() for t in re.findall(r">([^<]+)<", body) if t.strip() and not re.fullmatch(r"\{\{[a-z_]+\.[a-z0-9_]+\}\}", t.strip())]
    attrs = [m for m in re.findall(r'(?:aria-label|title|placeholder|alt)="([^"]*)"', body) if not re.fullmatch(r"\{\{[a-z_]+\.[a-z0-9_]+\}\}", m)]
    ck("share.html: its text is all {{group.key}}", not texts and not attrs, texts + attrs)
    ck("share.html: its lang is the reader's ({{lang}}) and it loads i18n.js before the page scripts",
       '<html lang="{{lang}}">' in html and html.index("i18n.js") < html.index("intercom.js") < html.index("/share.js"))


# ------------------------------------------------------------------ 2, 3. keys and placeholders
def tr_calls(src: str):
    """(key or None, [var names] or None, line) for each tr( call."""
    out = []

    def walk(toks):
        sig = [t for t in toks if t.kind != "comment"]
        for i, t in enumerate(sig):
            if t.kind == "tpl":
                for p in t.parts:
                    if p[0] == "expr":
                        walk(p[3])
            if t.kind != "ident" or t.text != "tr" or i + 1 >= len(sig) or sig[i + 1].text != "(":
                continue
            if i and sig[i - 1].text in (".", "function", "const", "let"):
                continue
            line = src.count("\n", 0, t.start) + 1
            if sig[i + 2].kind != "str":
                out.append((None, None, line))
                continue
            key = sig[i + 2].value
            if sig[i + 3].text == ")":
                out.append((key, [], line))
                continue
            if sig[i + 3].text != "," or sig[i + 4].text != "{":
                out.append((key, None, line))
                continue
            names, j, depth = [], i + 5, 0
            expect_key = True
            while j < len(sig):
                x = sig[j]
                if x.kind == "punct" and x.text in "([{":
                    depth += 1
                elif x.kind == "punct" and x.text in ")]}":
                    if depth == 0:
                        break
                    depth -= 1
                elif depth == 0 and x.kind == "punct" and x.text == ",":
                    expect_key = True
                elif depth == 0 and expect_key and x.kind in ("ident", "str"):
                    names.append(x.value if x.kind == "str" else x.text)
                    expect_key = False
                j += 1
            out.append((key, names, line))
    walk(SCAN.lex(src))
    return out


def keys_and_placeholders(en: dict):
    E = flat(en)
    used = set()
    unnamed, missing, wrong = [], [], []
    for f in SCRIPTS:
        p = os.path.join(WWW, f)
        if not os.path.exists(p):
            continue
        for key, names, line in tr_calls(open(p, encoding="utf-8").read()):
            if key is None:
                unnamed.append(f"{f}:{line}")
                continue
            used.add(key)
            if key not in E:
                missing.append(f"{f}:{line} {key}")
                continue
            if names is None:
                wrong.append(f"{f}:{line} {key}: its values are not a plain {{...}}")
                continue
            want = placeholders(E[key]) | ({"n"} if isinstance(E[key], dict) else set())
            if set(names) != want:
                wrong.append(f"{f}:{line} {key}: gives {sorted(names)}, its English has {sorted(want)}")
    html = open(os.path.join(WWW, "share.html"), encoding="utf-8").read()
    for key in re.findall(r"\{\{([a-z_]+\.[a-z0-9_]+)\}\}", html):
        used.add(key)
        if key not in E:
            missing.append(f"share.html {key}")
    ck("every tr() names its key as a plain string", not unnamed, unnamed[:6])
    ck("every key used is in en.json", not missing, missing[:6])
    unused = sorted(set(E) - used)
    ck("every key in en.json is used", not unused, unused[:8])
    ck("each tr() fills exactly the {placeholders} its English has (and n for a plural)", not wrong, wrong[:5])
    return E


# ------------------------------------------------------------------ 4. languages
def language_files(E: dict, extra_dirs):
    dirs = [I18N] + list(extra_dirs)
    for d in dirs:
        for f in sorted(os.listdir(d)):
            if not f.endswith(".json") or (d == I18N and f == "en.json"):
                continue
            name = os.path.relpath(os.path.join(d, f), os.path.join(HERE, ".."))
            try:
                data = load_json(os.path.join(d, f))
            except ValueError as err:
                ck(f"{name}: is JSON", False, err)
                continue
            ck(f"{name}: groups of keys, each a text or a plural with 'other'", not shape_ok(data), shape_ok(data)[:5])
            F = flat(data)
            unknown = sorted(set(F) - set(E))
            ck(f"{name}: only keys en.json has (none renamed or left over)", not unknown, unknown[:6])
            bad = [k for k in F if k in E and placeholders(F[k]) != placeholders(E[k])]
            ck(f"{name}: the same {{placeholders}} as English, key by key", not bad,
               [f"{k}: {sorted(placeholders(F[k]))} vs {sorted(placeholders(E[k]))}" for k in bad[:4]])
            plural = [k for k in F if k in E and isinstance(F[k], dict) and not isinstance(E[k], dict)]
            ck(f"{name}: a plural only where English has one", not plural, plural[:4])
            share = len(set(F) & set(E))
            print(f"         {name}: {share} of {len(E)} keys translated; the rest are English")
    ck("tools/i18n_test/xx.json, the test-only language, is not shipped", not os.path.exists(os.path.join(I18N, "xx.json")))


# ------------------------------------------------------------------ 5. the config flow
def config_flow():
    strings = load_json(os.path.join(PKG, "strings.json"))

    def leaves(d, pre=""):
        out = {}
        for k, v in d.items():
            if isinstance(v, dict):
                out.update(leaves(v, f"{pre}{k}."))
            elif isinstance(v, str):
                out[pre + k] = v
        return out
    S = leaves(strings)
    tdir = os.path.join(PKG, "translations")
    for f in sorted(os.listdir(tdir)):
        if not f.endswith(".json"):
            continue
        T = leaves(load_json(os.path.join(tdir, f)))
        extra = sorted(set(T) - set(S))
        ck(f"translations/{f}: only keys strings.json has", not extra, extra[:5])
        if f == "en.json":
            ck("translations/en.json: every key of strings.json", set(T) == set(S), sorted(set(S) - set(T))[:5])
        bad = [k for k in T if k in S and set(re.findall(r"\{(\w+)\}", T[k])) != set(re.findall(r"\{(\w+)\}", S[k]))]
        ck(f"translations/{f}: the same {{placeholders}} as strings.json", not bad, bad[:5])
    asked = ha_keys()
    lost = [f"{where} {key}" for where, key in asked if key not in ha_has(strings, where)]
    ck(f"strings.json: every step, error, abort, repair, entity and exception Xenia asks Home Assistant "
       f"to translate ({len(asked)})", asked and not lost, lost[:6])


def ha_keys() -> list[tuple[str, str]]:
    """What the Python code names for Home Assistant to translate: step_id, abort reason, the
    form's error, an issue's, entity's or exception's translation_key (a literal or a NAME = "x")."""
    srcs = {f: open(os.path.join(PKG, f), encoding="utf-8").read() for f in os.listdir(PKG) if f.endswith(".py")}
    consts = {}
    for src in srcs.values():
        consts.update(re.findall(r'^([A-Z_][A-Z0-9_]*)\s*=\s*"([a-z0-9_]+)"', src, re.M))
    val = lambda v: v.strip('"') if v.startswith('"') else consts.get(v)
    out = set()
    for f, src in sorted(srcs.items()):
        kind = "repair" if f == "repairs.py" else "flow" if f == "config_flow.py" else None
        for m in re.finditer(r'\bstep_id="([a-z0-9_]+)"', src):
            if kind:
                out.add((kind + "_step", m.group(1)))
        for m in re.finditer(r'async_abort\(reason="([a-z0-9_]+)"', src):
            out.add(((kind or "flow") + "_abort", m.group(1)))
        for m in re.finditer(r'\{"base": "([a-z0-9_]+)"\}', src):
            out.add(("flow_error", m.group(1)))
        for m in re.finditer(r'async_create_issue\((?:[^()]|\([^()]*\))*?translation_key=("[a-z0-9_]+"|[A-Z_][A-Z0-9_]*)', src, re.S):
            out.add(("issue", val(m.group(1))))
        for m in re.finditer(r'translation_domain=DOMAIN, translation_key="([a-z0-9_]+)"', src):
            out.add(("exception", m.group(1)))
        for m in re.finditer(r'_attr_translation_key = "([a-z0-9_]+)"', src):
            out.add(("entity", m.group(1)))
    return sorted(out, key=lambda x: (x[0], x[1] or ""))


def ha_has(strings: dict, where: str) -> set:
    """The keys strings.json has for one kind of thing Home Assistant translates."""
    def sec(*path):
        d = strings
        for p in path:
            d = d.get(p) or {}
        return d
    fix = [v.get("fix_flow", {}) for v in sec("issues").values()]
    return set({
        "flow_step": [*sec("config", "step"), *sec("options", "step")],
        "flow_abort": [*sec("config", "abort"), *sec("options", "abort")],
        "flow_error": [*sec("config", "error"), *sec("options", "error")],
        "repair_step": [k for f in fix for k in f.get("step", {})],
        "repair_abort": [k for f in fix for k in f.get("abort", {})],
        "issue": list(sec("issues")),
        "exception": list(sec("exceptions")),
        "entity": [k for plat in sec("entity").values() for k in plat],
    }[where])


# ------------------------------------------------------------------ 6. the page and node
def page():
    spec = importlib.util.spec_from_file_location("xenia_i18n", os.path.join(PKG, "i18n.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    ck("i18n.choose: the browser's first language there are words for",
       m.choose("xx-YY,xx;q=0.9,en;q=0.8", ["en", "xx"]) == "xx" and m.choose("de-DE,de;q=0.9", ["en", "xx"]) == "en"
       and m.choose("en-GB,xx;q=0.5", ["en", "xx"]) == "en" and m.choose("fr;q=0,xx;q=0.2", ["en", "xx"]) == "xx"
       and m.choose("", ["en", "xx"]) == "en" and m.choose("XX", ["en", "xx"]) == "xx" and m.choose(None, ["en"]) == "en")
    html = open(os.path.join(WWW, "share.html"), encoding="utf-8").read()
    with tempfile.TemporaryDirectory() as d:
        shutil.copy(os.path.join(I18N, "en.json"), d)
        shutil.copy(os.path.join(TEST_DIR, "xx.json"), d)
        en_page = m.page(html, "de-DE,de;q=0.9", d)
        xx_page = m.page(html, "xx", d)
        with open(os.path.join(d, "yy.json"), "w", encoding="utf-8") as fh:
            fh.write('{"page_html": {"footer": "</script><script>alert(1)</script> & <b>"}}')
        yy_page = m.page(html, "yy", d)
    en = load_json(os.path.join(I18N, "en.json"))
    xx = load_json(os.path.join(TEST_DIR, "xx.json"))

    def block(p):
        mm = re.search(r'<script type="application/json" id="xenia-words">(.*?)</script>', p, re.S)
        return json.loads(mm.group(1)) if mm else None
    ck("page in English: lang, its text and no {{ left", '<html lang="en">' in en_page and "{{" not in en_page
       and en["page_html"]["footer"] in en_page, en_page[:200])
    b = block(en_page)
    ck("page in English: the page scripts' words, English only", b and b["lang"] == "en" and list(b["words"]) == ["en"]
       and "page" in b["words"]["en"] and "shared" not in b["words"]["en"], str(b)[:200])
    ck("page in xx: lang, its translated text, English where xx has none",
       '<html lang="xx">' in xx_page and xx["page_html"]["footer"] in xx_page and en["page_html"]["reconnecting"] in xx_page)
    b = block(xx_page)
    ck("page in xx: English and xx words for the scripts", b and b["lang"] == "xx" and set(b["words"]) == {"en", "xx"}
       and b["words"]["xx"]["page"] == xx["page"], str(b)[:200])
    ck("page: words can never close the data block or add markup",
       "<script>alert(1)" not in yy_page and "&lt;b&gt;" in yy_page and block(yy_page) is not None)
    ck("page: the words come before the first script, as a data block (never run; the page's CSP has no inline script)",
       en_page.index('id="xenia-words"') < en_page.index('src="/xenia-static/i18n.js"'))
    http = open(os.path.join(PKG, "http.py"), encoding="utf-8").read()
    ck("http.py: the share page goes through i18n.page with the browser's Accept-Language",
       'I18N.page, html, request.headers.get("Accept-Language")' in http)


def node():
    exe = shutil.which("node")
    if not exe:
        ck("node is installed (the panel's checks run in it)", False)
        return
    r = subprocess.run([exe, os.path.join(HERE, "check_i18n.mjs"), PKG], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("{")]
    ck("check_i18n.mjs ran to the end", r.returncode == 0 and len(lines) >= 20,
       (r.stderr.strip().splitlines() or ["(no output)"])[-1])
    for ln in lines:
        x = json.loads(ln)
        ck(x["name"], x["ok"], f"got {x['got']!r}")


if __name__ == "__main__":
    extra = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "--lang-dir" and i + 1 < len(sys.argv)]
    en = load_json(os.path.join(I18N, "en.json"))
    print("en.json:")
    ck("en.json: groups of keys, each a text or a plural with 'other'", not shape_ok(en), shape_ok(en)[:5])
    print("\n1. nothing hard-coded:")
    scan()
    print("\n2, 3. keys and placeholders:")
    E = keys_and_placeholders(en)
    print(f"         {len(E)} keys in en.json")
    print("\n4. languages:")
    language_files(E, [TEST_DIR] + extra)
    print("\n5. the config flow (translations/):")
    config_flow()
    print("\n6. the page, and the panel in node:")
    page()
    node()
    print("\n  %d of %d" % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)
