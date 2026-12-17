"""Xenia — what a thing IS, as opposed to where it currently answers.

THE ONE IDEA IN THIS FILE

Home Assistant names a device by where it answers: `light.kitchen_3`. That is an
ADDRESS. Rename the entity and the address changes; delete it and the address is
free for something else to take. Anything keyed on it is keyed on a coincidence.

The registry also carries a `unique_id`, which the integration takes from the
device itself -- a MAC, a serial, a Zigbee IEEE address. That survives a rename
AND a re-pair. It is unique per (platform, domain), not globally, so the anchor
is the triple.

    anchor   = (platform, domain, unique_id)   what it IS      -> the key
    entity_id                                  where it answers -> an address

MEASURED against a live install (Home Assistant 2026.9.3, 1,772
states, 2,913 registry entries): `unique_id` is present over the WEBSOCKET
registry API (`config/entity_registry/list`) and **absent from the REST API**.
So a connector written against REST alone cannot see identity at all, and will
silently key on the address -- which works perfectly until somebody renames a
light, and then a grant points at a device that no longer exists or, worse, at
a different one.

WHY THE ID IS NOT THE NAME

`scifx://<home>/devices/front-hall` reads beautifully and breaks on rename, which
is the entire failure this file exists to avoid. The slug is derived from the
anchor and is deliberately unreadable; the human label is a PROPERTY of the
binding, resolved for display and free to change.

THE AUTHORITY IS THE HOME'S KEY

Two homes both have `light.hall`. That collision is only resolved if the part
before the path is globally unique AND nobody is in the middle handing out
names. So the authority is derived from the home's own Ed25519 public key --
self-issued, collision-resistant, and unregistered. A home that has not
generated a key has no authority, and this module says so rather than inventing
one: an identity minted under a placeholder is an identity that collides with
every other home that did the same.
"""
from __future__ import annotations

import base64
import hashlib
from typing import NamedTuple, Optional

# How many hex characters of the anchor digest go into a device slug. 12 gives
# 48 bits: for a home with 10,000 devices the chance of any collision is about
# 1.8e-7. Not a security boundary -- the authority is -- just a name.
SLUG_HEX = 12

# Whose definitions are whose. Each company names its definitions under its own key-derived
# authority, like any home: the hash of the company's first key.
HOMES_AUTHORITY = "4bxbqupctl3duv55sopr6wgqlqoubwn3"    # SciFX Homes Inc.: Xenia's definitions
FORMAT_AUTHORITY = "i56xde6mhrzwdfwsdv5a4acsazu45tpx"   # SciFX Corp.: the format's (access.grant)


class Anchor(NamedTuple):
    """What a device is. Never its entity_id."""
    platform: str      # the integration that owns it: 'hue', 'zwave_js', 'mqtt'
    domain: str        # 'light', 'lock', 'binary_sensor'
    unique_id: str     # the integration's id FOR THE DEVICE, from the device

    def digest(self) -> str:
        # NUL-separated so ('a','b','c') and ('ab','','c') cannot collide. A
        # naive join on '.' would let a platform named 'hue.light' collide with
        # platform 'hue' + domain 'light'.
        raw = "\x00".join((self.platform, self.domain, self.unique_id))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def slug(self) -> str:
        return "%s-%s" % (self.domain, self.digest()[:SLUG_HEX])


def authority_from_pubkey(pub: bytes) -> str:
    """A globally unique home name, self-issued, with nobody in the middle.

    Registries are the middle. DNS is the middle. A name derived from the
    home's own key is neither: it cannot collide without a hash collision and
    it cannot be revoked by anyone but the holder.

    The form is 32 lowercase base32 characters and nothing else -- base32
    because a hostname is case-insensitive and base64 is not, and this has to
    survive being written down, read aloud and put in a URL. A reader reaches
    a home through the link that carries its address, never a DNS lookup.
    ONE form for every issuer.
    """
    return _derive(b"scifx/authority/1\x00", pub)


def _derive(context: bytes, pub: bytes) -> str:
    if not isinstance(pub, (bytes, bytearray)) or len(pub) != 32:
        raise ValueError(
            "an Ed25519 public key is 32 raw bytes; got %r of length %d"
            % (type(pub).__name__, len(pub) if pub is not None else 0))
    d = hashlib.sha256(context + bytes(pub)).digest()
    b32 = base64.b32encode(d).decode("ascii").rstrip("=").lower()
    return b32[:32]


def anchor_from_registry_entry(entry: dict) -> Optional[Anchor]:
    """One entity-registry row -> an Anchor, or None if it cannot be identified.

    None is a real answer and callers must handle it. Some entities genuinely
    have no `unique_id` -- helpers, templates, anything created in YAML -- and
    those CANNOT be given a durable identity. Inventing one from the entity_id
    would produce a name that breaks on rename while looking like one that does
    not, which is worse than refusing.
    """
    uid = entry.get("unique_id")
    plat = entry.get("platform")
    eid = entry.get("entity_id") or ""
    if not uid or not plat or "." not in eid:
        return None
    return Anchor(platform=plat, domain=eid.split(".", 1)[0], unique_id=str(uid))
