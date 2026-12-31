"""Every check must fail without its fix: take each piece of the "[object Object]" fix
(GitHub discussion #4) out, one at a time, and prove tools/check_errors.py then fails.
A mutant that every check survives is a check that guards nothing, and this run says so.

    python tools/mutate_errtext.py            # offline: each mutant against tools/check_errors.py
    python tools/mutate_errtext.py --live     # also the server's log line, on a dev home:
                                              #   e2e_xenia's XENIA_HOME_A / XENIA_PORT_A (and B running),
                                              #   against tools/check_panel_msgs.py

Each mutant is a copy of custom_components/xenia with one exact piece of text replaced (it
must occur exactly once, so a mutant can never silently not apply). Live mutants point the
dev home's custom_components/xenia junction at the copy, restart the home, run the check,
then put the junction back and restart it again. Dev homes only; nothing here touches a
real house.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = os.path.join(ROOT, "custom_components", "xenia")
PY = sys.executable
P = "www/panel.js"

# (name, file in the package, the fix as it is, the fix taken out)
OFFLINE = [
    ("the old errText, String(e) at the end", P,
     "  return ERR_FALLBACK();\n}\nglobalThis.__xeniaErrText",
     '  return String(e || "Something went wrong.");\n}\nglobalThis.__xeniaErrText'),
    ("a nested {error: {code, message}} is read", P,
     'const inner = e.error !== e ? errPlain(e.error, depth + 1) : "";', 'const inner = "";'),
    ("an Event says the connection was lost", P, "  if (isEvent(e)) return ERR_LOST();\n", ""),
    ("home-assistant-js-websocket's code 3 in an object", P,
     "  if (typeof e.code === \"number\" && HAWS_CODES()[e.code]) return HAWS_CODES()[e.code];\n", ""),
    ("a bare code from home-assistant-js-websocket", P,
     'if (typeof e === "number") return depth === 0 || depth === 1 ? HAWS_CODES()[e] || "" : "";',
     'if (typeof e === "number") return String(e);'),
    ("a message that is not a string", P,
     'const m = typeof e.message === "number" ? "" : errPlain(e.message, depth + 1);',
     'const m = e.message ? String(e.message) : "";'),
    ("'[object Object]' text is not words", P,
     'return s && !/\\[object [A-Za-z]*\\]/.test(s) ? s : "";', "return s;"),
    ("what can't be read goes to the console", P,
     '  try { console.error("Xenia:", e); } catch (_) { /* no console */ }\n', ""),
    ("a getter that throws can't break the banner", P,
     "  try { t = errPlain(e, 0); } catch (_) { /* a getter that throws: unreadable */ }\n", "  t = errPlain(e, 0);\n"),
    ("errors inside errors are read only so deep", P,
     'if (e === null || e === undefined || depth > 4) return "";', 'if (e === null || e === undefined) return "";'),
    ("a string banner is tidied too", P,
     "this._bannerMsg.textContent = errText(e);     // already a sentence", "this._bannerMsg.textContent = e;     //"),
    ("refresh names what failed (the Received tab's banner)", P,
     "this._showError(e, REFRESH_FAIL());", "this._showError(e);"),
    ("the refresh banner goes when the connection is back", P,
     "      if (this._bannerOf === REFRESH_FAIL()) this._showError(null);   // the connection is back\n", ""),
    ("Try again names what failed", P,
     'catch (e) { this._showError(e, tr("received.could_not_try_again")); }', "catch (e) { this._showError(e); }"),
    ("Disconnect names what failed", P,
     'this._showError(e, tr("received.could_not_disconnect"));', "this._showError(e);"),
    ("the received list names what failed", P,
     "this._recvErr = this._fail(RECV_FAIL(), e);", "this._recvErr = errText(e);"),
    ("a failure is sent to the Home Assistant log", P,
     "    this._reports = (this._reports || []).concat([item]).slice(-5);\n    this._flushReports();\n",
     "    this._reports = (this._reports || []).concat([item]).slice(-5);\n"),
    ("the same failure is logged once a minute", P,
     "    if (now - (this._reported.get(sig) || 0) < 60000) return;\n", ""),
    ("a log line Home Assistant refuses is dropped", P,
     '      if (err && typeof err.code === "string") this._reports.shift();\n', ""),
    ("after a dropped connection, ask again when it is ready", P,
     '    c.addEventListener("ready", this._onReady);\n', ""),
    ("push_panel.js gets panel.js's errText", P, "globalThis.__xeniaErrText = errText;", ""),
    ("the server takes the log line", "ws.py", "COMMANDS = (ws_panel_error, ws_reach,", "COMMANDS = (ws_reach,"),
]

# (name, file, fix, taken out): run against check_panel_msgs on a running dev home
LIVE = [
    ("the log line is at debug, where debug logging shows it", "ws.py",
     '    _LOGGER.debug("Panel (%s tab)', '    _LOGGER.log(5, "Panel (%s tab)'),
    ("the server takes the log line", "ws.py", "COMMANDS = (ws_panel_error, ws_reach,", "COMMANDS = (ws_reach,"),
    ("an over-long text is refused", "ws.py",
     'vol.Required("text"): vol.All(str, vol.Length(max=500)),', 'vol.Required("text"): str,'),
]


def mutant(edits) -> str:
    d = tempfile.mkdtemp(prefix="xenia-mutant-")
    dst = os.path.join(d, "xenia")
    shutil.copytree(PKG, dst, ignore=shutil.ignore_patterns("__pycache__"))
    for f, fix, out in edits:
        p = os.path.join(dst, f)
        t = open(p, encoding="utf-8").read()
        n = t.count(fix)
        if n != 1:
            raise SystemExit(f"mutant does not apply: {f} has the fix {n} times: {fix[:60]!r}")
        open(p, "w", encoding="utf-8", newline="\n").write(t.replace(fix, out))
    return dst


def offline() -> list[tuple[str, bool, str]]:
    out = []
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.pop("XENIA_PKG", None)
    r = subprocess.run([PY, os.path.join(HERE, "check_errors.py")], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    if r.returncode != 0:
        raise SystemExit("the checks must pass before mutants mean anything:\n" + r.stdout[-2000:])
    print(f"baseline check_errors: passes ({r.stdout.strip().splitlines()[-1].strip()})")
    for name, f, fix, gone in OFFLINE:
        dst = mutant([(f, fix, gone)])
        r = subprocess.run([PY, os.path.join(HERE, "check_errors.py")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env={**env, "XENIA_PKG": dst})
        fails = [ln.strip()[5:] for ln in r.stdout.splitlines() if ln.strip().startswith("FAIL")]
        killed = r.returncode != 0
        out.append((name, killed, "; ".join(fails[:2]) or "(no failing check)"))
        print(f"  {'killed  ' if killed else 'SURVIVED'} {name}  -- {out[-1][2][:150]}", flush=True)
        shutil.rmtree(os.path.dirname(dst), ignore_errors=True)
    return out


def _junction(link: str, target: str) -> None:
    if os.path.lexists(link):
        os.rmdir(link)            # removes the junction only, never what it points at
    subprocess.run(["cmd", "/c", "mklink", "/J", link, target], check=True, capture_output=True)


def live() -> list[tuple[str, bool, str]]:
    sys.path.insert(0, HERE)
    import e2e_xenia as X
    dev, home, port = X.DEV, X.HA_A, X.PORT_A
    link = os.path.join(dev, home, "custom_components", "xenia")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

    def restart():
        subprocess.run(["bash", os.path.join(dev, "restart.sh"), home, str(port)], capture_output=True, text=True)
        time.sleep(8)

    out = []
    try:
        for name, f, fix, gone in LIVE:
            dst = mutant([(f, fix, gone)])
            _junction(link, dst)
            restart()
            r = subprocess.run([PY, "-u", os.path.join(HERE, "check_panel_msgs.py")], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", env=env, timeout=1800)
            fails = [ln.strip()[5:] for ln in r.stdout.splitlines() if ln.strip().startswith("FAIL")]
            killed = r.returncode != 0
            out.append((name, killed, "; ".join(fails[:3]) or "(no failing check)"))
            print(f"  {'killed  ' if killed else 'SURVIVED'} {name}  -- {out[-1][2][:200]}", flush=True)
            shutil.rmtree(os.path.dirname(dst), ignore_errors=True)
    finally:
        _junction(link, PKG)
        restart()
    return out


def main() -> int:
    print("Offline mutants (tools/check_errors.py)")
    res = offline()
    if "--live" in sys.argv:
        print("\nLive mutants (the dev home, restarted for each; tools/check_panel_msgs.py)")
        res += live()
    alive = [n for n, k, _ in res if not k]
    print(f"\n{len(res) - len(alive)} of {len(res)} mutants killed" + (": SURVIVED " + "; ".join(alive) if alive else ""))
    return 1 if alive else 0


if __name__ == "__main__":
    sys.exit(main())
