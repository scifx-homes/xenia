"""proof.py with known answers: an answer about a scifx id that anyone can check. No home needed.

    python tools/check_proof.py

Every refusal is reached by its own route (a different home's key, an edited
answer, an old key after a rotation, a replay, another share), and the pure
verifier (for a Python without `cryptography`) must agree with `cryptography` on every case.
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "custom_components"))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from xenia import proof as PF  # noqa: E402
from xenia import recovery as R  # noqa: E402
from xenia.identity import authority_from_pubkey  # noqa: E402

res = []


def ck(name, cond, detail=""):
    res.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else "  -> %r" % (detail,)))


def run_checks(tag):
    k0, n1, n2, other = (Ed25519PrivateKey.generate() for _ in range(4))
    p0 = R.pub_of(k0)
    log = [R.inception(k0, R.pub_of(n1))]
    home = authority_from_pubkey(p0)
    ident = "scifx://%s/things/light-0123456789ab" % home
    body = {"ok": True, "id": ident, "thing": "light-0123456789ab", "where": {"position": {"m": [2.5, 1.0, 0.9]}},
            "share": "s1", "nonce": "n0nce-abcdef"}
    a = PF.sign_answer(k0, p0, log, body, "2026-11-04T10:00:00Z")
    c = PF.check_answer(a, ident, nonce="n0nce-abcdef", share="s1")
    ck("%s: the home's own answer checks" % tag, c.ok, c)

    def code(ans, u=ident, **kw):
        return PF.check_answer(ans, u, **kw).code

    plain = dict(a)
    plain.pop("proof")
    ck("%s: no proof is 'unsigned'" % tag, code(plain) == "unsigned")
    ck("%s: an answer about another thing is 'wrong_thing'" % tag,
       code(a, "scifx://%s/things/light-ffffffffffff" % home) == "wrong_thing")
    edited = PF.json.loads(PF.json.dumps(a))
    edited["where"]["position"]["m"][0] = 9.5
    ck("%s: moving the lamp in transit is 'bad_signature'" % tag, code(edited) == "bad_signature")
    ck("%s: a replay to a new question is 'stale'" % tag, code(a, nonce="another-nonce") == "stale")
    ck("%s: an answer given to another share is 'wrong_share'" % tag, code(a, share="s2") == "wrong_share")
    # Another house signs, honestly, an answer claiming my id.
    po = R.pub_of(other)
    fake = PF.sign_answer(other, po, [R.inception(other, R.pub_of(n2))], body, "2026-11-04T10:00:00Z")
    ck("%s: another house's key is 'wrong_home'" % tag, code(fake) == "wrong_home")
    # ... and borrows my public key log to look like me: the signature is still its own.
    borrowed = PF.json.loads(PF.json.dumps(fake))
    borrowed["proof"]["key_events"] = log
    ck("%s: my key events under another key are 'old_key'/refused" % tag, code(borrowed) in ("old_key", "wrong_home"))
    borrowed["proof"]["pub"], borrowed["proof"]["kid"] = PF.b64u(p0), PF.kid_of(p0)
    ck("%s: ... and claiming my key too is 'bad_signature'" % tag, code(borrowed) == "bad_signature")
    bad_log = PF.json.loads(PF.json.dumps(a))
    bad_log["proof"]["key_events"][0]["next"] = PF.digest(po)
    ck("%s: an edited key log is 'bad_key_events'" % tag, code(bad_log) == "bad_key_events")
    # Rotation: the name stays (it comes from the first key), the old key stops counting.
    log2 = log + [R.rotation(log, n1, R.pub_of(n2), "stolen", old_key=k0)]
    p1 = R.pub_of(n1)
    a2 = PF.sign_answer(n1, p1, log2, body, "2026-11-04T11:00:00Z")
    ck("%s: after a rotation the new key answers for the same id" % tag,
       PF.check_answer(a2, ident, nonce="n0nce-abcdef", share="s1").ok)
    thief = PF.json.loads(PF.json.dumps(a))
    thief["proof"]["key_events"] = log2
    ck("%s: the stolen old key, shown the new log, is 'old_key'" % tag, code(thief) == "old_key")
    ck("%s: not a scifx id is 'not_an_id'" % tag, code(a, "https://example.invalid/x") == "not_an_id")


print("proof.py")
ck("recovery reads the one log verifier (no second opinion)", R.verify_log is PF.verify_log and R.names_of is PF.names_of)

# RFC 8032 section 7.1, TEST 1 (empty message).
pub = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                    "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
ck("RFC 8032 test 1 verifies, pure", PF.verify_pure(pub, sig, b""))
ck("RFC 8032 test 1 with one bit flipped does not", not PF.verify_pure(pub, sig[:-1] + bytes([sig[-1] ^ 1]), b""))

agree, n = 0, 60
for i in range(n):
    k = Ed25519PrivateKey.generate()
    p, m = R.pub_of(k), os.urandom(i * 7)
    s = k.sign(m)
    cases = [(p, s, m), (p, s, m + b"x"), (p, s[:5] + bytes([s[5] ^ 4]) + s[6:], m),
             (R.pub_of(Ed25519PrivateKey.generate()), s, m)]
    agree += all(PF.verify_pure(*c) == PF._verify_lib(*c) for c in cases)
ck("pure and cryptography agree on %d keys x 4 cases" % n, agree == n, agree)

t0 = time.perf_counter()
for _ in range(5):
    PF.verify_pure(pub, sig, b"")
ms = (time.perf_counter() - t0) / 5 * 1000
ck("one pure verify is fast enough (%.0f ms)" % ms, ms < 250, ms)

run_checks("cryptography")
was = PF.HAVE_LIB
PF.HAVE_LIB = False                      # as in a Python without `cryptography`
try:
    run_checks("pure")
finally:
    PF.HAVE_LIB = was

print("%d of %d" % (sum(res), len(res)))
sys.exit(0 if all(res) else 1)
