"""Checks for the HACS review fixes in 1.0.3. No Home Assistant needed (one part uses it when it is there).

    python tools/check_hacs_review.py

1. Xenia never reaches into another integration: no runtime_data, no Reolink
   connection, none of its private members, and the Reolink talk files are gone.
2. The "HACS cards" option is gone on both sides: no allow_custom, no view_full,
   no link_option, no custom-card rendering. Code only: comments and docstrings
   may still say what older versions stored.
3. The sign-in code in the Configure dialog is a password field.
4. The blocking calls run in the executor: the clip's file check, the PyAV import,
   the notification key (made or read), each phone's encryption and signing,
   and the Wi-Fi QR code (1.0.4).
"""
from __future__ import annotations

import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
PKG = os.path.join(ROOT, "custom_components", "xenia")
results = []


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)))


def read(*p):
    with open(os.path.join(*p), encoding="utf-8") as f:
        return f.read()


def py_files():
    for d, _dirs, files in os.walk(PKG):
        for f in files:
            if f.endswith(".py"):
                yield os.path.join(d, f)


def js_files():
    for d, _dirs, files in os.walk(PKG):
        for f in files:
            if f.endswith(".js"):
                yield os.path.join(d, f)


def code_words(path):
    """Every name, attribute, keyword, import and string in a Python file's code:
    not its comments and not its docstrings."""
    tree = ast.parse(read(path), path)
    docs = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list):
            for st in body:
                if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) and isinstance(st.value.value, str):
                    docs.add(id(st.value))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.append(node.id)
        elif isinstance(node, ast.Attribute):
            out.append(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            out.append(node.arg)
        elif isinstance(node, ast.arg):
            out.append(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.append(node.name)
        elif isinstance(node, ast.alias):
            out.extend(node.name.split("."))
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.extend(node.module.split("."))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            out.append(node.value)
    return out


def js_code(path):
    """A JavaScript file without its comments (roughly: enough for these names)."""
    src = read(path)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)(^|[^:\"'`\\])//.*$", r"\1", src)


# ------------------------------------------------------------------ 1. no other integration's internals
print("\n1. Never inside another integration")
FORBIDDEN = ("runtime_data", "baichuan", "Baichuan", "_mess_id", "_aes_encrypt", "_connection", "reolink_aio",
             "reolink_talk", "ReolinkTalk")
hits = []
for p in py_files():
    words = code_words(p)
    for w in FORBIDDEN:
        if any(w == x or (len(x) < 300 and w in x and not x.startswith("Xenia")) for x in words):
            hits.append((os.path.relpath(p, ROOT), w))
ck("no code uses runtime_data, a Reolink connection or its private members", not hits, hits)
ck("reolink_talk.py is gone", not os.path.exists(os.path.join(PKG, "reolink_talk.py")))
ck("intercom-mic.js (the audio worklet for it) is gone", not os.path.exists(os.path.join(PKG, "www", "intercom-mic.js")))
ck("tools/reolink_checks.py is gone", not os.path.exists(os.path.join(HERE, "reolink_checks.py")))
man = read(PKG, "manifest.json")
ck("the manifest asks for no requirement and no Reolink dependency", '"requirements": []' in man and "reolink" not in man)
_old = re.compile(r"import reolink_checks|_load\(\"reolink_talk\"\)|TalkSocket|talk_silent|\"stream\"\)")
ck("no tool still tests the Reolink path (only that nothing reaches the fake NVR)", not [
    f for f in os.listdir(HERE) if f.endswith(".py") and f != os.path.basename(__file__) and _old.search(read(HERE, f))])

# ------------------------------------------------------------------ 2. no HACS cards option
print("\n2. The HACS cards option is gone")
GONE_PY = ("allow_custom", "view_full", "custom_cards", "custom_offered", "link_option", "ws_link_option",
           "xenia/link_option", "_has_custom", "_in_text", "IN_TEXT", "hacs_cards")
hits = []
for p in py_files():
    words = set(code_words(p))
    hits += [(os.path.relpath(p, ROOT), w) for w in GONE_PY if w in words]
ck("no Python code names the option, its field or its command", not hits, hits)
hits = []
for p in js_files():
    src = js_code(p)
    hits += [(os.path.relpath(p, ROOT), w) for w in
             ("allow_custom", "allowCustom", "custom_cards", "custom_offered", "link_option", "HACS_OWNER_SAY",
              "HACS_RECV_SAY", "_setCustom", "customCb", "_customWrap", "simplify(", "missingOf", "customTypes",
              "Show HACS cards", "Let other homes use HACS cards") if w in src]
ck("no page or panel code offers or renders HACS cards", not hits, hits)
view_src = read(PKG, "view.py")
ck("scope_view takes no `custom` argument", re.search(r"def scope_view\(view: Any, resolve: Resolve\)", view_src))
ck("_clean takes no `custom` argument", re.search(r"def _clean\(node: Any, resolve: Resolve, refs: list\[str\], depth: int = 0\)",
                                                   view_src))
sys.path.insert(0, os.path.join(HERE, ".."))
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location("xenia_g", os.path.join(PKG, "grant.py"))
G = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = G
spec.loader.exec_module(G)
old = G.Share(id="s1", label="Old", kind=G.KIND_ANY, entities=[], secret_sha256="x" * 64,
               created=1_796_600_000.0).to_dict()
old["allow_custom"] = True                              # as 1.0.2 stored it with the option on
try:
    back = G.Share.from_dict(old)
    ck("a share stored by 1.0.2 with the option on loads", back.id == "s1")
    ck("... and works as if it were off (the flag is not kept)", "allow_custom" not in back.to_dict()
       and not hasattr(back, "allow_custom"))
except Exception as err:  # noqa: BLE001
    ck("a share stored by 1.0.2 with the option on loads", False, repr(err))
spec = importlib.util.spec_from_file_location("xenia_v", os.path.join(PKG, "view.py"))
V = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = V
spec.loader.exec_module(V)
hv = {"cards": [{"type": "custom:button-card", "entity": "light.lamp", "name": "[[[ return 1 ]]]"}]}
ck("a received view of HACS cards becomes Home Assistant's own card on the same device",
   V.scope_view(hv, {"light.lamp": "light.b_lamp"}.get) == {"cards": [{"type": "tile", "entity": "light.b_lamp"}]})
try:
    import logging
    logging.disable(logging.WARNING)
    from custom_components.xenia import ws as WS     # needs Home Assistant installed
    from custom_components.xenia import live as LV
    HA = True
except Exception as err:  # noqa: BLE001
    HA = False
    print("  skip Home Assistant not importable here:", type(err).__name__)
if HA:
    ck("the owner's side builds no second view", "view_full" not in LV.Shown.__dataclass_fields__)
    import inspect
    ck("received_view takes no option", list(inspect.signature(WS.received_view).parameters) == ["rt", "local"])
    import types
    rt = types.SimpleNamespace(view={"cards": [{"type": "tile", "entity": "light.lamp"}]},
                               view_full={"cards": [{"type": "custom:x", "entity": "light.lamp"}]})
    ck("a link stored with the option on, from a 1.0.2 home that sends view_full: built-in cards",
       WS.received_view(rt, {"light.lamp": "light.b_lamp"}) == {"cards": [{"type": "tile", "entity": "light.b_lamp"}]})
    ck("no xenia/link_option command is registered", not hasattr(WS, "ws_link_option"))

# ------------------------------------------------------------------ 3. the code is a password field
print("\n3. The sign-in code is a password field")
cf = ast.parse(read(PKG, "config_flow.py"))
found = None
for node in ast.walk(cf):
    if isinstance(node, ast.Dict):
        for k, v in zip(node.keys, node.values):
            if (isinstance(k, ast.Call) and k.args and isinstance(k.args[0], ast.Constant)
                    and k.args[0].value == "code"):
                found = ast.unparse(v)
ck("the code field is TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))",
   found == "TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))", found)
if HA:
    try:
        from homeassistant.helpers.selector import TextSelector, TextSelectorType
        from custom_components.xenia import config_flow as CF
        import asyncio
        flow = CF.XeniaOptions()
        flow.hass = None
        flow.handler, flow.flow_id = "xenia", "f1"
        form = asyncio.run(flow.async_step_connect(None))
        sch = form["data_schema"].schema
        code = next(v for k, v in sch.items() if str(k) == "code")
        ck("Home Assistant gets a password selector for the code", isinstance(code, TextSelector)
           and code.config.get("type") == TextSelectorType.PASSWORD, code)
        ck("the link and name stay plain text", all(v is str for k, v in sch.items() if str(k) in ("link", "name")))
    except Exception as err:  # noqa: BLE001
        ck("Home Assistant gets a password selector for the code", False, repr(err))


# ------------------------------------------------------------------ 4. blocking work in the executor
print("\n4. Blocking work runs in the executor")


def calls(tree, name):
    """Direct calls of `name` (a function or a dotted attribute)."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = ast.unparse(node.func)
            if f == name or f.endswith("." + name):
                out.append(node)
    return out


def passed_to_executor(tree, name):
    return any(ast.unparse(a) in (name, "self." + name) for c in calls(tree, "async_add_executor_job") for a in c.args)


def enclosing(tree, target):
    """The name of the function a node is in."""
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(n is target for n in ast.walk(fn)) and not any(
                    isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)) and x is not fn
                    and any(n is target for n in ast.walk(x)) for x in ast.walk(fn)):
                return fn.name
    return None


an = ast.parse(read(PKG, "announce.py"))
ck("announce: the clip's file check (os.path.isfile) is never called on the loop",
   not calls(an, "os.path.isfile") and passed_to_executor(an, "os.path.isfile"))
ck("announce: the PyAV import (have_av) is never called on the loop",
   not calls(an, "have_av") and passed_to_executor(an, "have_av"))
ck("announce: async_setup awaits it, and __init__.py awaits async_setup",
   "an.av = await hass.async_add_executor_job(have_av)" in read(PKG, "announce.py")
   and "await _announce_setup(hass, entry)" in read(PKG, "__init__.py"))
ck("announce: the PyAV work itself (build_clip, voice_clip) still runs in the executor",
   passed_to_executor(an, "build_clip") and passed_to_executor(an, "voice_clip")
   and not calls(an, "build_clip") and not calls(an, "voice_clip"))
pu = ast.parse(read(PKG, "push.py"))
enc = [enclosing(pu, c) for c in calls(pu, "encrypt") if isinstance(c.func, ast.Name)]   # not AESGCM(..).encrypt
ck("push: encrypt() is called only inside _seal", enc == ["_seal"], enc)
ck("push: _seal (encrypt per phone) runs in the executor", passed_to_executor(pu, "_seal") and not calls(pu, "_seal"))
ck("push: the key made at first start (new_private) runs in the executor (else only inside encrypt, itself in _seal)",
   passed_to_executor(pu, "new_private") and all(enclosing(pu, c) == "encrypt" for c in calls(pu, "new_private")))
ck("push: the stored key read back (private_from) runs in the executor",
   passed_to_executor(pu, "private_from") and not calls(pu, "private_from"))
ck("push: the VAPID signature (vapid_jwt) runs in the executor",
   passed_to_executor(pu, "vapid_jwt") and not calls(pu, "vapid_jwt"))
ht = ast.parse(read(PKG, "http.py"))
ck("http: the Wi-Fi QR code (_qr_svg: PyQRCode import and drawing) runs in the executor",
   passed_to_executor(ht, "_qr_svg") and not calls(ht, "_qr_svg"))

print("\n  %d of %d" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
