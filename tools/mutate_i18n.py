"""Every check must fail without its fix: take each piece of the translatable panel and
page out, one at a time, and prove tools/check_i18n.py then fails. A mutant that every
check survives is a check that guards nothing, and this run says so.

    python tools/mutate_i18n.py

Each mutant is a copy of custom_components/xenia with one exact piece of text replaced (it
must occur exactly once, so a mutant can never silently not apply). No Home Assistant.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(os.path.dirname(HERE), "custom_components", "xenia")
PY = sys.executable
J = "www/i18n.js"

# (name, file in the package, the fix as it is, the fix taken out)
MUTANTS = [
    ("English hard-coded again in the panel", "www/panel.js", 'tr("common.shared_by_me")', '"Shared by me"'),
    ("English hard-coded again on the page", "www/share.js", 'text: tr("page.paused_note") }', "text: 'paused' }"),
    ("English hard-coded again in share.html", "www/share.html", "{{page_html.cancel}}", "Cancel"),
    ("a lowercase word joined to a date, hard-coded", "www/share.js",
     "tr(\"page.updated_date\", { date: new Date(t).toLocaleDateString([], { day: 'numeric', month: 'short' }) })",
     "'updated ' + new Date(t).toLocaleDateString([], { day: 'numeric', month: 'short' }) || tr(\"page.updated_date\", { date: \"\" })"),
    ("a key used that en.json lacks", "www/panel.js", 'tr("common.shared_by_me")', 'tr("common.shared_by_mee")'),
    ("a key made of code, not a plain string", "www/panel.js", 'tr("common.shared_by_me")', 'tr("common." + "shared_by_me")'),
    ("a placeholder filled under another name", "www/share.js",
     'tr("page.temperature_temperature2_allowed", { low: e.clamp.temperature[0], high: e.clamp.temperature[1] })',
     'tr("page.temperature_temperature2_allowed", { lo: e.clamp.temperature[0], high: e.clamp.temperature[1] })'),
    ("a plural without its n", "www/announce.js",
     'tr("page_announce.typed_messages_only", { names: typedOnly.join(\', \'), n: typedOnly.length })',
     'tr("page_announce.typed_messages_only", { names: typedOnly.join(\', \') })'),
    ("English for what a language lacks", J, '      if (typeof en === "string") v = en;\n', ""),
    ("plurals by the language's rules", J, "    const c = category(n);", '    const c = "other";'),
    ("a missing placeholder never says 'undefined'", J,
     "vars[k] !== undefined && vars[k] !== null ? String(vars[k]) : m", "String(vars[k])"),
    ("tables of words follow a switch", J, "      if (at !== gen) { v = fn(); at = gen; }",
     "      if (at === -1) { v = fn(); at = gen; }"),
    ("a switch is noticed", J, "    if (code !== lang) gen += 1;\n", ""),
    ("dates follow the language asked for", J, "    asked = tag(list[0]);\n", ""),
    ("an English reader keeps the browser's own dates", J,
     '      if (typeof navigator !== "undefined" && navigator.language && b(navigator.language) === b(c)) return undefined;\n', ""),
    ("the dashboard writes dates in the reader's language", "www/strategy.js",
     "const dateLocale = () => (globalThis.XeniaI18n ? globalThis.XeniaI18n.locale : undefined);",
     "const dateLocale = () => undefined;"),
    ("the panel waits for another language's words before drawing", "www/panel.js",
     "        if (first && base(h.language) !== base(was)) { this._langWait = ready; return; }\n", ""),
    ("a hass set before the panel was defined is taken", "www/panel.js",
     '    for (const k of ["narrow", "route", "panel", "hass"]) {', '    for (const k of []) {'),
    ("the dashboard follows hass.language", "www/strategy.js",
     "  await words(hass && hass.language);\n", "  await words();\n"),
    ("the page: the browser's preferred language first", "i18n.py",
     "    for _, _, code in sorted(wanted):", "    for _, _, code in sorted(wanted, reverse=True):"),
    ("the page: words can't close the data block", "i18n.py", '.replace("<", "\\\\u003c")', ""),
    ("the page: words can't add markup", "i18n.py", "html.escape(_look(mine, en, m.group(1)), quote=True)",
     "_look(mine, en, m.group(1))"),
    ("the share page is served through i18n.page", "http.py",
     '        html = await hass.async_add_executor_job(I18N.page, html, request.headers.get("Accept-Language"))\n', ""),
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


def json_mutant(name, change) -> tuple[str, bool, str]:
    dst = mutant([])
    p = os.path.join(dst, "www", "i18n", "en.json")
    d = json.load(open(p, encoding="utf-8"))
    change(d)
    json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return run(name, dst)


def ha_mutant(name, change) -> tuple[str, bool, str]:
    """strings.json and translations/en.json, changed the same way (so they still match)."""
    dst = mutant([])
    for f in ("strings.json", os.path.join("translations", "en.json")):
        p = os.path.join(dst, f)
        d = json.load(open(p, encoding="utf-8"))
        change(d)
        json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return run(name, dst)


def lang_mutant(name, words) -> tuple[str, bool, str]:
    """A language file next to en.json that is wrong in one way."""
    dst = mutant([])
    json.dump(words, open(os.path.join(dst, "www", "i18n", "zz.json"), "w", encoding="utf-8"))
    return run(name, dst)


def run(name, dst) -> tuple[str, bool, str]:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "XENIA_PKG": dst}
    r = subprocess.run([PY, os.path.join(HERE, "check_i18n.py")], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    fails = [ln.strip()[5:] for ln in r.stdout.splitlines() if ln.strip().startswith("FAIL")]
    killed = r.returncode != 0
    print(f"  {'killed  ' if killed else 'SURVIVED'} {name}  -- {('; '.join(fails[:2]) or r.stderr[-150:])[:150]}", flush=True)
    shutil.rmtree(os.path.dirname(dst), ignore_errors=True)
    return name, killed, "; ".join(fails[:2])


def main() -> int:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.pop("XENIA_PKG", None)
    r = subprocess.run([PY, os.path.join(HERE, "check_i18n.py")], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    if r.returncode != 0:
        raise SystemExit("the checks must pass before mutants mean anything:\n" + r.stdout[-2000:])
    print(f"baseline check_i18n: passes ({r.stdout.strip().splitlines()[-1].strip()})")
    res = [run(name, mutant([(f, fix, gone)])) for name, f, fix, gone in MUTANTS]
    res.append(json_mutant("en.json: a key nobody uses", lambda d: d["common"].update({"left_over": "Left over"})))
    res.append(json_mutant("en.json: a placeholder the code does not fill",
                           lambda d: d["page"].update({"paused_note": "paused {why}"})))
    res.append(json_mutant("en.json: a plural without 'other'",
                           lambda d: d["page_announce"].update({"typed_messages_only": {"one": "{names} takes"}})))
    res.append(lang_mutant("a language with a key English does not have", {"page": {"no_such_key": "x"}}))
    res.append(lang_mutant("a language with other placeholders", {"page": {"temperature_temperature2_allowed": "{a}–{b}°"}}))
    res.append(lang_mutant("a language with a plural where English has a text",
                           {"page": {"paused_note": {"one": "x", "other": "y"}}}))
    res.append(ha_mutant("Home Assistant's text: a repair Xenia raises has no words",
                         lambda d: d["issues"].pop("peer_key_changed")))
    res.append(ha_mutant("Home Assistant's text: an options step has no words",
                         lambda d: d["options"]["step"].pop("alerts")))
    alive = [n for n, k, _ in res if not k]
    print(f"\n{len(res) - len(alive)} of {len(res)} mutants killed" + (": SURVIVED " + "; ".join(alive) if alive else ""))
    return 1 if alive else 0


if __name__ == "__main__":
    sys.exit(main())
