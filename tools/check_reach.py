"""Checks for reach.py ("Can people reach you?"), without a running home.

    python tools/check_reach.py

Small web servers on 127.0.0.1 stand in for the owner's outside address: one answering
plain http (asked over https too: the first outside user's case, an https external URL
where Home Assistant answers without a certificate), one with a certificate the box made
itself, one with a certificate for another name, one that is right, one that answers but
is not Xenia, and a port where nothing answers. Certificates are made here, for this run.
Nothing is asked of any other machine or service.
"""
from __future__ import annotations

import asyncio
import datetime
import importlib.util
import ipaddress
import os
import re
import ssl
import sys
import tempfile

import aiohttp
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(HERE, "..", "custom_components", "xenia")
results = []


def _load(name):
    spec = importlib.util.spec_from_file_location("xenia." + name, os.path.join(PKG, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# reach.py imports `from . import grant`: give it a package to import from.
pkg = type(sys)("xenia")
pkg.__path__ = [PKG]
sys.modules["xenia"] = pkg
G = _load("grant")
pkg.grant = G
RCH = _load("reach")


def ck(name, cond, detail=""):
    results.append(bool(cond))
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or not detail else "  -- " + str(detail)[:300]))


# ---------------------------------------------------------------- certificates for this run
def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _cert(subject_cn, sans, key, issuer_cn, issuer_key, ca=False):
    now = datetime.datetime.now(datetime.timezone.utc)
    b = (x509.CertificateBuilder().subject_name(_name(subject_cn)).issuer_name(_name(issuer_cn))
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=2)))
    if ca:
        b = b.add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        b = b.add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                          content_commitment=False, key_encipherment=False, data_encipherment=False,
                                          key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
    else:
        b = b.add_extension(x509.SubjectAlternativeName(sans), critical=False)
        b = b.add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    if ca:
        b = b.add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    else:
        b = b.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
    return b.sign(issuer_key, hashes.SHA256())


def _write(d, name, cert, key):
    cp, kp = os.path.join(d, name + ".crt"), os.path.join(d, name + ".key")
    with open(cp, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(kp, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    return cp, kp


def certs(d):
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = _cert("Xenia test CA", None, ca_key, "Xenia test CA", ca_key, ca=True)
    ca_path, _ = _write(d, "ca", ca, ca_key)
    localhost = [x509.DNSName("localhost")]
    good_key = ec.generate_private_key(ec.SECP256R1())
    good = _write(d, "good", _cert("localhost", localhost, good_key, "Xenia test CA", ca_key), good_key)
    other_key = ec.generate_private_key(ec.SECP256R1())
    other = _write(d, "other", _cert("other.example", [x509.DNSName("other.example")], other_key,
                                     "Xenia test CA", ca_key), other_key)
    self_key = ec.generate_private_key(ec.SECP256R1())
    selfc = _write(d, "self", _cert("localhost", localhost, self_key, "localhost", self_key), self_key)
    return ca_path, good, other, selfc


# ---------------------------------------------------------------- stand-in homes
async def serve(handler, ssl_files=None):
    app = web.Application()
    app.router.add_get(RCH.ROUTE, handler)
    runner = web.AppRunner(app)
    await runner.setup()
    ctx = None
    if ssl_files:
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(*ssl_files)
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ctx)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, port


def xenia(nonces):
    async def h(request):
        return web.json_response({"xenia": True, "mine": nonces.mine(request.query.get("n"))})
    return h


async def not_xenia(request):
    return web.Response(status=404, text="404: Not Found")


async def main():
    print("\n1. Said without asking anyone")
    ck("no external URL: links only at home", RCH.judge(None)["state"] == "not_set"
       and RCH.judge("")["level"] == "home")
    for u in ("http://192.168.1.20:8123", "http://10.0.0.5:8123", "https://homeassistant.local:8123",
              "http://homeassistant:8123", "http://127.0.0.1:8123", "https://172.16.4.4"):
        ck(f"a home network address is said as one: {u}", RCH.judge(u)["state"] == "local")
    ck("a public address is asked", RCH.judge("https://home.example.org") is None
       and RCH.judge("http://81.2.69.160:8123") is None)
    for st, (level, say) in RCH.SAYS.items():
        ck(f"'{st}': one plain sentence and a guide section",
           level in ("good", "warn", "home", "bad", "unsure") and say.endswith(".") and "entity" not in say.lower()
           and "_" not in say and RCH.SECTION.get(st) and RCH.result(st, None)["guide"].endswith("#" + RCH.SECTION[st]))
    ck("the first outside user's case says exactly what the plan says", RCH.SAYS["no_tls"][1].startswith(
        "Your external URL starts with https, but Home Assistant answers there without a certificate. "
        "Links made now won't open."))
    ck("'can't open' is exactly: not set, home address, no certificate, untrusted or wrong-name certificate",
       RCH.CANT_OPEN == {"not_set", "local", "no_tls", "bad_cert", "wrong_name"})
    ck("could-not-reach is never a failure (routers that can't reach their own address)",
       RCH.SAYS["unreachable"][0] == "unsure" and "unreachable" not in RCH.CANT_OPEN)

    print("\n2. Nonces")
    nn = RCH.Nonces()
    a = nn.new()
    ck("a new nonce is ours, another is not", nn.mine(a) and not nn.mine("x" * 24) and not nn.mine(None))
    nn.done(a)
    ck("used once", not nn.mine(a))
    many = [nn.new() for _ in range(RCH.NONCES + 10)]
    ck("at most NONCES outstanding", len(nn._n) <= RCH.NONCES and nn.mine(many[-1]) and not nn.mine(many[0]))

    print("\n3. Asking a stand-in home")
    d = tempfile.mkdtemp(prefix="xenia-reach-")
    ca_path, good, other, selfc = certs(d)
    nonces = RCH.Nonces()
    trust = ssl.create_default_context(cafile=ca_path)
    runners = []
    try:
        r, p_http = await serve(xenia(nonces))
        runners.append(r)
        r, p_404 = await serve(not_xenia)
        runners.append(r)
        r, p_self = await serve(xenia(nonces), selfc)
        runners.append(r)
        r, p_other = await serve(xenia(nonces), other)
        runners.append(r)
        r, p_good = await serve(xenia(nonces), good)
        runners.append(r)
        import socket
        sk = socket.socket()
        sk.bind(("127.0.0.1", 0))
        p_dead = sk.getsockname()[1]
        sk.close()
        async with aiohttp.ClientSession() as s:
            got = await RCH.ask(s, f"https://localhost:{p_http}", nonces)
            ck("https to a home that answers plain http: no certificate, links won't open",
               got["state"] == "no_tls" and got["cant_open"], got)
            got = await RCH.ask(s, f"http://localhost:{p_http}", nonces)
            ck("plain http that answers as Xenia: works, not encrypted", got["state"] == "http" and not got["cant_open"],
               got)
            got = await RCH.ask(s, f"https://localhost:{p_self}", nonces)
            ck("a certificate the box made itself: not trusted", got["state"] == "bad_cert" and got["cant_open"], got)
            got = await RCH.ask(s, f"https://localhost:{p_other}", nonces, ssl_ctx=trust)
            ck("a trusted certificate for another name: the wrong name", got["state"] == "wrong_name", got)
            got = await RCH.ask(s, f"https://localhost:{p_good}", nonces, ssl_ctx=trust)
            ck("a trusted certificate for its own name, answering as this home: good",
               got["state"] == "ok" and got["level"] == "good", got)
            got = await RCH.ask(s, f"https://localhost:{p_good}", RCH.Nonces(), ssl_ctx=trust)
            ck("the same address answering with another home's nonces: not this home", got["state"] == "not_this_home",
               got)
            got = await RCH.ask(s, f"http://localhost:{p_404}", nonces)
            ck("an address that answers, but not as Xenia: not this home", got["state"] == "not_this_home", got)
            got = await RCH.ask(s, f"http://localhost:{p_dead}", nonces, timeout=3)
            ck("nothing answers: unsure, not a failure", got["state"] == "unreachable" and not got["cant_open"], got)
            got = await RCH.probe(s, "http://192.168.1.20:8123", nonces)
            ck("probe never asks a home network address", got["state"] == "local")
            ck("every nonce is spent after its question", not nonces._n)
    finally:
        for r in runners:
            await r.cleanup()

    print("\n4. No outside services")
    src = open(os.path.join(PKG, "reach.py"), encoding="utf-8").read()
    calls = re.findall(r"session\.(get|post|put|request)\(([^,)]*)", src)
    ck("reach.py asks only the address it was given, its own route",
       calls == [("get", 'f"{base}{ROUTE}"')], calls)
    hosts = set(re.findall(r"https?://([a-z0-9.-]+)", src)) - {"github.com"}
    ck("no other host is named in it (the guide link is only shown)", not hosts, hosts)

    print("\n  %d of %d" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
