"""Can people reach you? Xenia checks the address its links carry, from this home.

A link is only as good as the address in it. The first outside user's external URL
was `https://<name>.synology.me:8123`, where Home Assistant answered plain http: every
link failed on the receiving phone with a TLS error, and the owner could not know.

`judge` sorts an address without any network (not set, a home address, plain http);
`probe` asks the address itself, from this home, for this home's own reach route
(`/api/xenia-reach?n=<nonce>`): does https complete, does the certificate hold and
match the name, and is it THIS Home Assistant that answers (the nonce comes back as
ours). Nothing here calls any other service: no "is my port open" site, no DNS
lookup service, nothing between the owner's home and the people they share with.

A check from inside can be wrong: many routers can't reach their own public address
from inside ("hairpin"). So "could not reach it" is never called a failure, only
"unsure", and the share card shows what really happened: the last open from outside
(grant.Share.outside, recorded in http.py).
"""
from __future__ import annotations

import asyncio
import secrets
import ssl
import time
from typing import Any, Optional
from urllib.parse import urlsplit

from . import grant as G

ROUTE = "/api/xenia-reach"
TIMEOUT_S = 6.0
CACHE_S = 120.0          # a result is reused this long (the panel asks on every open)
NONCES = 32              # outstanding probe nonces, whole home
NONCE_S = 30.0
GUIDE = "https://github.com/scifx-homes/xenia/blob/main/docs/GUIDE.md#make-your-links-work-from-outside"

# state -> (level, sentence). Levels: good | warn (links open, but...) | home (links only
# work at home) | bad (links will not open) | unsure (could not tell from here).
SAYS = {
    "ok": ("good", "People can reach you: your outside address answers over https with a valid certificate."),
    "not_set": ("home", "Your external URL is not set, so links use your home address and only open on your "
                        "home Wi-Fi. Set it in Settings > System > Network."),
    "local": ("home", "Your external URL is a home network address, so links only open on your home Wi-Fi. "
                      "Use the address people reach Home Assistant at from outside."),
    "http": ("warn", "Links open from outside, but over plain http: not encrypted, and another Home Assistant "
                     "won't accept them. Set up https (Home Assistant Cloud, a tunnel, or a reverse proxy)."),
    "http_port": ("warn", "Your external URL points straight at Home Assistant's port over plain http: links "
                          "open, but nothing is encrypted and the port is open to the whole internet. A tunnel or "
                          "a reverse proxy with https is safer."),
    "no_tls": ("bad", "Your external URL starts with https, but Home Assistant answers there without a "
                      "certificate. Links made now won't open. Fix the external URL, or set up https (Home "
                      "Assistant Cloud, a tunnel, or your router or NAS reverse proxy)."),
    "bad_cert": ("bad", "Your outside address answers with a certificate phones won't trust (made by the box "
                        "itself, or expired). Links made now won't open. Use a certificate from a public "
                        "authority, such as Let's Encrypt, or Home Assistant Cloud."),
    "wrong_name": ("bad", "Your outside address answers with a certificate made for another name. Links made "
                          "now won't open. Make the certificate and the external URL use the same name."),
    "not_this_home": ("unsure", "Your outside address answers, but not as this Home Assistant with Xenia. Check "
                                "that it points here, and that the proxy passes every path through."),
    "unreachable": ("unsure", "Xenia could not reach your outside address from inside your home. Many routers "
                              "can't reach their own address from inside, so links may still work: open one on "
                              "a phone with Wi-Fi off to be sure."),
}
# The results that mean a link handed out now will not open from outside.
CANT_OPEN = frozenset({"not_set", "local", "no_tls", "bad_cert", "wrong_name"})
SECTION = {"not_set": "set-the-outside-address", "local": "set-the-outside-address",
           "http": "use-https", "http_port": "use-https", "no_tls": "use-https",
           "bad_cert": "certificates", "wrong_name": "certificates",
           "not_this_home": "check-your-link-works", "unreachable": "check-your-link-works",
           "ok": "check-your-link-works"}


def result(state: str, url: Optional[str], **extra: Any) -> dict:
    level, say = SAYS[state]
    return {"state": state, "level": level, "say": say, "url": url, "cant_open": state in CANT_OPEN,
            "guide": GUIDE.replace("#make-your-links-work-from-outside", "#" + SECTION.get(state, "")),
            "at": time.time(), **extra}


def judge(url: Optional[str]) -> Optional[dict]:
    """What can be said without asking the network. None: ask it (`probe`)."""
    if not url:
        return result("not_set", None)
    if G.local_host(url):
        return result("local", url)
    return None


def _cert_state(err: BaseException) -> str:
    """A certificate refusal -> bad_cert or wrong_name."""
    ce = getattr(err, "certificate_error", None) or err
    code = getattr(ce, "verify_code", None)
    text = str(getattr(ce, "verify_message", "") or ce).lower()
    if code == 62 or "hostname" in text or "match" in text or "ip address mismatch" in text:
        return "wrong_name"
    return "bad_cert"


class Nonces:
    """The probe's nonces: the reach route answers `mine` only for one of these."""

    def __init__(self) -> None:
        self._n: dict[str, float] = {}

    def new(self) -> str:
        t = time.time()
        self._n = {k: v for k, v in self._n.items() if t - v < NONCE_S}
        while len(self._n) >= NONCES:
            self._n.pop(next(iter(self._n)))
        n = secrets.token_urlsafe(18)
        self._n[n] = t
        return n

    def mine(self, n: Optional[str]) -> bool:
        t = self._n.get(n or "")
        return t is not None and time.time() - t < NONCE_S

    def done(self, n: str) -> None:
        self._n.pop(n, None)


async def probe(session: Any, url: str, nonces: Nonces, ssl_ctx: Optional[ssl.SSLContext] = None,
                timeout: float = TIMEOUT_S) -> dict:
    """Ask `url` for this home's reach route, from here. `session` is an aiohttp session."""
    early = judge(url)
    if early is not None:
        return early
    return await ask(session, url, nonces, ssl_ctx, timeout)


async def ask(session: Any, url: str, nonces: Nonces, ssl_ctx: Optional[ssl.SSLContext] = None,
              timeout: float = TIMEOUT_S) -> dict:
    """The network half of `probe` (tools/check_reach.py calls it on 127.0.0.1)."""
    import aiohttp

    base = url.rstrip("/")
    n = nonces.new()
    to = aiohttp.ClientTimeout(total=timeout)
    https = base.lower().startswith("https://")
    try:
        kw: dict = {"timeout": to, "allow_redirects": False}
        if https:
            kw["ssl"] = ssl_ctx if ssl_ctx is not None else True
        async with session.get(f"{base}{ROUTE}", params={"n": n}, **kw) as r:
            body = None
            if r.status == 200:
                try:
                    body = await r.json(content_type=None)
                except (ValueError, aiohttp.ClientError):
                    body = None
            ours = isinstance(body, dict) and body.get("xenia") is True and body.get("mine") is True
    except aiohttp.ClientConnectorCertificateError as err:
        return result(_cert_state(err), url)
    except (aiohttp.ClientSSLError, ssl.SSLError) as err:
        if isinstance(err, ssl.SSLCertVerificationError):
            return result(_cert_state(err), url)
        return result("no_tls", url)
    except aiohttp.ClientConnectorError as err:
        # An https connection that a plain-http server answered can surface as a
        # connector error wrapping an SSL error.
        os_err = getattr(err, "os_error", None)
        if https and isinstance(os_err, ssl.SSLError):
            if isinstance(os_err, ssl.SSLCertVerificationError):
                return result(_cert_state(os_err), url)
            return result("no_tls", url)
        return result("unreachable", url)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return result("unreachable", url)
    finally:
        nonces.done(n)
    if not ours:
        return result("not_this_home", url)
    if not https:
        port = urlsplit(base).port
        return result("http_port" if port == 8123 else "http", url)
    return result("ok", url)


# ------------------------------------------------------------------ in Home Assistant
def _d(hass) -> dict:
    from .const import DOMAIN
    d = hass.data.setdefault(DOMAIN, {})
    d.setdefault("reach_nonces", Nonces())
    d.setdefault("reach_cache", {})
    return d


async def async_check(hass, url: Optional[str], force: bool = False) -> dict:
    """One address, checked from this home (cached for CACHE_S)."""
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    d = _d(hass)
    key = url or ""
    hit = d["reach_cache"].get(key)
    if hit and not force and time.time() - hit["at"] < CACHE_S:
        return hit
    early = judge(url)
    out = early if early is not None else await probe(async_get_clientsession(hass), url, d["reach_nonces"])
    if len(d["reach_cache"]) > 50:
        d["reach_cache"].clear()
    d["reach_cache"][key] = out
    return out


def seen_outside(st) -> Optional[dict]:
    """The newest open from outside, any share: proof from the real world."""
    best = None
    for s in st.shares.values():
        o = s.outside or {}
        if isinstance(o.get("at"), (int, float)) and (best is None or o["at"] > best["at"]):
            best = {"at": o["at"], "https": bool(o.get("https")), "share": s.id}
    if best:
        best["at"] = G.iso(best["at"])
    return best


async def async_home(hass, force: bool = False) -> dict:
    """The address links use by default (ws.base_urls), checked, with the Repairs issue kept in step."""
    from .ws import base_urls
    urls = base_urls(hass)
    out = dict(await async_check(hass, urls["external"], force))
    st = _d(hass).get("store")
    out["seen"] = seen_outside(st) if st is not None else None
    out["internal"] = urls["internal"]
    _d(hass)["reach_last"] = out
    sync_issue(hass, out)
    return out


def sync_issue(hass, out: dict) -> None:
    """Repairs: "Xenia: share links can't open from outside", while that is so and a share is on."""
    from homeassistant.helpers import issue_registry as ir

    from .const import DOMAIN, ISSUE_REACH
    st = _d(hass).get("store")
    on = st is not None and any(s.status(opening=False) == "active" and (s.address or {}).get("mode") in (None, "auto",
                                                                                                         "external")
                                for s in st.shares.values())
    if out.get("cant_open") and on:
        ir.async_create_issue(hass, DOMAIN, ISSUE_REACH, is_fixable=False, is_persistent=False,
                              severity=ir.IssueSeverity.WARNING, translation_key=ISSUE_REACH,
                              learn_more_url=out.get("guide"),
                              translation_placeholders={"why": out["say"], "url": out.get("url") or "not set"})
    else:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_REACH)
