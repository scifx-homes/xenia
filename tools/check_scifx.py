"""Check a home's .scifx as Xenia writes it, against the format's own definitions.

    python tools/check_scifx.py <Home Assistant config folder> [--strict]

Reads <config>/scifx and checks:
- home.scifx against the format's record schema (RECORD_SCHEMA), its seal and the hash of every file it refers to;
- home.memory.json (MEMORY_SCHEMA): structure, a dense ledger, ids that are not entity ids;
- records/grants.json (GRANT_SCHEMA): the schema, and every signature with the home key from home.scifx;
- actions files (RECORDS_SCHEMA), the chained history, received slices;
- optional, only when $SCIFX_GRANT_TOOL names a folder holding a second, independent grant
  verifier: its verdict on every signature, and shares that go further than its access policy
  allows, listed as FINDINGS (`--strict` makes findings fail). Skipped when it is not set;
- that nothing secret is written;
- `python -m scifx check` on home.scifx and records/grants.json, when the format's checker is installed
  (or in $SCIFX_CLI_ROOT).

The schemas are read from tools/scifx_schemas by file name; the format's own (scifx-*.schema.json)
are bundled byte for byte.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys

import jsonschema

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMAS = os.path.join(HERE, "scifx_schemas")
GRANT_TOOL = os.environ.get("SCIFX_GRANT_TOOL")   # optional: a folder holding an independent grant verifier
SCIFX_CLI = os.environ.get("SCIFX_CLI_ROOT")       # a checkout of the format, if it is not installed
RECORD_SCHEMA = "scifx-0.1.schema.json"           # the format's: any record (home.scifx, a received slice)
GRANT_SCHEMA = "scifx-grant-0.1.schema.json"      # the format's: records/grants.json
MEMORY_SCHEMA = "home-memory-1.0.schema.json"     # Xenia's: home.memory.json
RECORDS_SCHEMA = "record-1.1.schema.json"         # Xenia's: the other records/*.json
results: list[tuple[str, bool]] = []
findings: list[str] = []


def ck(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)[:300]))


def canon(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def unb64u(t):
    return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))


def load(*p):
    with open(os.path.join(*p), encoding="utf-8") as f:
        return json.load(f)


def _b32name(context, pub):
    return base64.b32encode(hashlib.sha256(context + pub).digest()).decode().rstrip("=").lower()[:32]


def key_log(events):
    """The key event log, checked on its own (not with Xenia's code): (ok, why, first key, key in force, every key)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    def ok_sig(pub, sig, msg):
        try:
            Ed25519PublicKey.from_public_bytes(pub).verify(unb64u(sig), msg)
            return True
        except Exception:  # noqa: BLE001
            return False
    pubs, cur, nxt, prev = [], None, None, None
    for i, ev in enumerate(events or []):
        pub = unb64u(ev["pub"])
        msg = b"scifx/key-event/1\x00" + canon({k: v for k, v in ev.items() if k not in ("sig", "sig_old")})
        if ev.get("n") != i or ev.get("kid") != hashlib.sha256(pub).hexdigest()[:16]:
            return False, f"event {i} malformed", None, None, pubs
        if i == 0 and ev.get("type") != "inception":
            return False, "the first event is not the inception", None, None, pubs
        if i > 0:
            if ev.get("prev") != "sha256:" + hashlib.sha256(canon(prev)).hexdigest():
                return False, f"event {i} does not follow {i - 1}", None, None, pubs
            if ev.get("type") == "rotation":
                if "sha256:" + hashlib.sha256(pub).hexdigest() != nxt:
                    return False, f"event {i} rotates to an uncommitted key", None, None, pubs
                if "sig_old" in ev and not ok_sig(cur, ev["sig_old"], msg):
                    return False, f"event {i}: the old key's signature fails", None, None, pubs
            elif ev.get("type") != "recommit" or pub != cur:
                return False, f"event {i}: unknown type or wrong key", None, None, pubs
        if not ok_sig(pub, ev.get("sig"), msg):
            return False, f"event {i}: signature fails", None, None, pubs
        if pub not in pubs:
            pubs.append(pub)
        cur, nxt, prev = pub, ev["next"], ev
    if not pubs:
        return False, "no events", None, None, pubs
    return True, f"{len(events)} event(s)", pubs[0], cur, pubs


def _registry():
    """The schemas refer to each other by their web address; resolve them from the local copies."""
    from referencing import Registry, Resource
    reg = Registry()
    for f in os.listdir(SCHEMAS):
        if f.endswith(".schema.json"):
            s = load(SCHEMAS, f)
            if s.get("$id"):
                reg = reg.with_resource(s["$id"], Resource.from_contents(s))
    return reg


def validator(name):
    return jsonschema.Draft202012Validator(load(SCHEMAS, name), registry=_registry())


def main(config: str, strict: bool) -> int:
    root = os.path.join(config, "scifx")
    print("Home .scifx at", root)
    ck("the folder exists", os.path.isdir(root))
    if not os.path.isdir(root):
        return 1

    print("\n1. home.scifx")
    man = load(root, "home.scifx")
    errs = list(validator(RECORD_SCHEMA).iter_errors(man))
    ck(f"valid against {RECORD_SCHEMA}", not errs, [e.message for e in errs[:3]])
    ck("no member outside the format's root (the four words, the seal, x-)",
       set(man) <= {"scifx", "id", "name", "kind", "profile", "def", "owner", "created",
                    "identity", "description", "permissions", "history", "seal"}, sorted(man))
    rest = {k: v for k, v in man.items() if k != "seal"}
    ck("the seal matches (seal taken out, the rest hashed)",
       man.get("seal", {}).get("hash") == "sha256:" + hashlib.sha256(canon(rest)).hexdigest())
    nref = 0
    for word in ("identity", "description", "permissions", "history"):
        for k, ref in (man.get(word) or {}).items():
            if not (isinstance(ref, dict) and "ref" in ref):
                continue
            nref += 1
            got = "sha256:" + hashlib.sha256(canon(load(root, *ref["at"].split("/")))).hexdigest()
            ck(f"{word}.{k}: {ref['at']} matches its hash", got == ref["hash"] and ref["hash_of"] == "canonical")
    ck(f"every file is referred to with a sha256: hash ({nref})", nref >= 3)
    l0 = man["identity"]
    key = l0["keys"][0]
    pub_raw = unb64u(key["pub"])
    ck("key id is derived from the key", hashlib.sha256(pub_raw).hexdigest()[:16] == key["kid"])
    first, log_pubs = pub_raw, [pub_raw]
    if l0.get("key_events"):
        events = load(root, *l0["key_events"]["at"].split("/"))["events"]
        okl, why, first, cur, log_pubs = key_log(events)
        ck(f"the key event log verifies ({why})", okl, why)
        ck("the key in force is the log's last key", okl and cur == pub_raw)
        ck("the manifest commits to the log's next key", okl and l0.get("next") == events[-1]["next"])
        first = first or pub_raw
    want = _b32name(b"scifx/authority/1\x00", first)
    ck("the authority is the one key-derived form (32 base32 characters of the first key, nothing else)",
       l0["authority"] == want and man["id"] == "scifx://" + want, l0["authority"])
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    abad = []
    for a in l0.get("also_known_as") or []:
        try:
            Ed25519PublicKey.from_public_bytes(pub_raw).verify(
                unb64u(a["sig"]), a["over"].encode() + b"\x00" + a["authority"].encode() + b"\x00" + l0["authority"].encode())
        except Exception:  # noqa: BLE001
            abad.append(a.get("authority"))
    ck(f"every earlier name is signed by the home key ({len(l0.get('also_known_as') or [])})", not abad, abad)
    # A signature by the current key proves nothing about a name ANOTHER key held. An
    # earlier key-derived name must be one a key of THIS home's key log derives
    # (a log key's own name).
    ours = {_b32name(b"scifx/authority/1\x00", k) for k in log_pubs}
    foreign = [a.get("authority") for a in l0.get("also_known_as") or []
               if re.fullmatch(r"[a-z2-7]{32}", str(a.get("authority", ""))) and a.get("authority") not in ours]
    ck("no earlier key-derived name that another key held", not foreign, foreign)

    print("\n2. What the home is (home.memory)")
    mem = load(root, "home.memory.json")
    errs = list(validator(MEMORY_SCHEMA).iter_errors(mem))
    ck(f"valid against {MEMORY_SCHEMA}", not errs, [f"{list(e.path)[:4]}: {e.message}" for e in errs[:3]])
    ns = [e["n"] for e in mem["ledger"]]
    ck("ledger is dense and starts at 1", ns == list(range(1, len(ns) + 1)))
    ck("first entry opened the memory", mem["ledger"][0]["kind"] == "opened")
    things = mem["structure"]["things"]
    ids = [t["id"] for t in things]
    ck("every thing has its own id", len(ids) == len(set(ids)))
    ck("no thing is identified by its Home Assistant name", not any(t["id"] == t.get("entity_id") or "." in t["id"]
                                                                  for t in things))
    ck("things with no known shape say why", all(t["geometry"]["id"] is not None or t["geometry"].get("why")
                                                 for t in things))

    print("\n3. Permissions (grants)")
    gpath = os.path.join(root, "records", "grants.json")
    grants = load(gpath)["grants"] if os.path.isfile(gpath) else []
    if os.path.isfile(gpath):
        errs = list(validator(GRANT_SCHEMA).iter_errors(load(gpath)))
        ck(f"valid against {GRANT_SCHEMA}", not errs, [f"{list(e.path)[:4]}: {e.message}" for e in errs[:3]])
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    pk = Ed25519PublicKey.from_public_bytes(pub_raw)
    bad = []
    for g in grants:
        clone = json.loads(json.dumps(g))
        clone.pop("revoked", None)
        value = clone["signature"]["value"]
        clone["signature"]["value"] = ""
        try:
            pk.verify(unb64u(value), clone["signature"]["over"].encode() + b"\x00" + canon(clone))
        except Exception:  # noqa: BLE001
            bad.append(g["id"])
    ck(f"every grant's signature checks with the home key ({len(grants)})", not bad, bad[:3])
    try:
        if not GRANT_TOOL:
            raise ImportError("SCIFX_GRANT_TOOL not set")
        sys.path.insert(0, GRANT_TOOL)
        import scifx_grant  # an independent verifier, from $SCIFX_GRANT_TOOL
        fbad = []
        for g in grants:
            clone = json.loads(json.dumps(g))
            clone.pop("revoked", None)
            ok, why = scifx_grant.verify_doc("grant", clone, pub_raw)
            if not ok:
                fbad.append((g["id"], why))
        ck("the independent grant verifier accepts every signature", not fbad, fbad[:3])
        for g in grants:
            if "revoked" in g:
                continue
            cls = scifx_grant.grant_class(g)
            w = g["window"]
            if w["until"] is None and cls in ("low", "high", "private"):
                findings.append(f"{g['id']}: {cls}-consequence access with no end (the format allows no end only for reading)")
            if cls == "high":
                if g.get("uses") == "unlimited":
                    findings.append(f"{g['id']}: high-consequence access without a use budget")
                if w["until"] and w["from"]:
                    from datetime import datetime
                    span = (datetime.fromisoformat(w["until"].replace("Z", "+00:00"))
                            - datetime.fromisoformat(w["from"].replace("Z", "+00:00"))).total_seconds()
                    if span > 43200:
                        findings.append(f"{g['id']}: high-consequence access longer than 12 hours")
    except ImportError:
        print("  (SCIFX_GRANT_TOOL not set or not usable: the independent grant cross-check is skipped)")
    if findings:
        print("  FINDINGS (Xenia allows these; the stricter access policy does not):")
        for f in findings:
            print("    -", f)
    if strict:
        ck("no policy findings", not findings)

    print("\n4. Actions, history, received")
    rv = validator(RECORDS_SCHEMA)
    for f in sorted(os.listdir(os.path.join(root, "records"))) if os.path.isdir(os.path.join(root, "records")) else []:
        if f.startswith("actions-"):
            doc = load(root, "records", f)
            errs = list(rv.iter_errors(doc))
            ck(f"{f} valid against {RECORDS_SCHEMA}", not errs, [e.message for e in errs[:3]])
            ck(f"{f}: each action has exactly one subject",
               all(sum(1 for a in x["about"] if a["role"] == "subject") == 1 for x in doc["actions"]))
            steps = [s for x in doc["actions"] for s in x["log"]]
            ck(f"{f}: an action is declared, or measured with its source",
               all(s.get("kind") == "declared" or (s.get("kind") == "measured" and s.get("source")) for s in steps),
               [s for s in steps if s.get("kind") not in ("declared", "measured")][:2])
    hdir = os.path.join(root, "history")
    for stream in sorted(os.listdir(hdir)) if os.path.isdir(hdir) else []:
        # Old months may have been pruned: then the chain starts where a `pruned` line,
        # signed by one of this home's keys (records/keys.json), says it goes on.
        prev, n, okc, start, anchors, lines = None, None, True, None, set(), 0
        pubs = {}
        for ev in (load(root, "records", "keys.json") or {}).get("events", []) \
                if os.path.isfile(os.path.join(root, "records", "keys.json")) else []:
            pub = base64.urlsafe_b64decode(ev["pub"] + "=" * (-len(ev["pub"]) % 4))
            pubs[hashlib.sha256(pub).hexdigest()[:16]] = pub
        for name in sorted(f for f in os.listdir(os.path.join(hdir, stream)) if f.endswith(".jsonl")):
            with open(os.path.join(hdir, stream, name), "rb") as fh:
                for ln in (x for x in fh.read().splitlines() if x.strip()):
                    row = json.loads(ln)
                    lines += 1
                    if n is None:
                        start = (row.get("n"), row.get("prev"))
                    elif row.get("n") != n + 1 or row.get("prev") != prev:
                        okc = False
                    if row.get("what") == "pruned":
                        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
                        body = {k: row.get(k) for k in ("what", "through", "removed", "next", "kid")}
                        try:
                            Ed25519PublicKey.from_public_bytes(pubs[row["kid"]]).verify(
                                base64.urlsafe_b64decode(row["sig"] + "=" * (-len(row["sig"]) % 4)),
                                b"scifx/history-pruned/1\x00" + canon(body))
                            anchors.add((row["next"]["n"], row["next"]["prev"]))
                        except Exception:  # noqa: BLE001
                            okc = False
                    n = row.get("n")
                    prev = hashlib.sha256(ln).hexdigest()
        if start is not None and start != (1, None) and start not in anchors:
            okc = False
        ck(f"history '{stream}': {lines} lines, every line chained to the last"
           + ("" if start in (None, (1, None)) else f" (starts at line {start[0]}: earlier months pruned" + (", signed)" if start in anchors else ", with no signed pruning line)")), okc)
    rdir = os.path.join(root, "received")
    for link in sorted(os.listdir(rdir)) if os.path.isdir(rdir) else []:
        rm = load(rdir, link, "home.scifx")
        errs = list(validator(RECORD_SCHEMA).iter_errors(rm))
        ck(f"received '{link}': home.scifx valid", not errs, [e.message for e in errs[:2]])
        rrest = {k: v for k, v in rm.items() if k != "seal"}
        ck(f"received '{link}': its seal matches",
           rm.get("seal", {}).get("hash") == "sha256:" + hashlib.sha256(canon(rrest)).hexdigest())
        rt = load(rdir, link, "records", "things.json")
        ck(f"received '{link}': things valid against {RECORDS_SCHEMA}", not list(rv.iter_errors(rt)))

    print("\n5. Nothing secret")
    blob = ""
    for d, _, fs in os.walk(root):
        if os.path.basename(d) == "exports":
            continue
        for f in fs:
            if not f.endswith(".tmp"):
                blob += open(os.path.join(d, f), encoding="utf-8", errors="replace").read()
    ck("no secret, session or pass field anywhere",
       not re.search(r'"(secret|secret_sha256|session|code_sha256|pass|key_hash)"\s*:', blob))
    ck("no sign-in code anywhere (refusal reasons like view_only are fine)",
       not re.search(r'"code"\s*:\s*"[0-9 -]{4,}"', blob))
    ck("no private key", not re.search(r'"ed25519"\s*:\s*"[0-9a-f]{64}"', blob))

    print("\n6. The format's validator")
    try:
        import importlib.util
        if not SCIFX_CLI and importlib.util.find_spec("scifx") is None:
            raise FileNotFoundError("scifx")
        for rel in ("home.scifx", "records/grants.json"):
            if not os.path.isfile(os.path.join(root, *rel.split("/"))):
                continue
            got = subprocess.run([sys.executable, "-m", "scifx", "check", os.path.abspath(os.path.join(root, *rel.split("/")))],
                                 cwd=SCIFX_CLI, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=120, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            ck(f"`scifx check` passes {rel}", got.returncode == 0 and "1 clean" in (got.stdout or ""),
               ((got.stdout or "") + (got.stderr or ""))[-300:])
    except (FileNotFoundError, NotADirectoryError):
        print("  (the validator is not on this machine; skipped)")

    ok = sum(1 for _, r in results if r)
    print(f"\n  {ok} of {len(results)}" + (f", {len(findings)} policy finding(s)" if findings else ""))
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 1:
        sys.exit(__doc__)
    sys.exit(main(args[0], "--strict" in sys.argv))
