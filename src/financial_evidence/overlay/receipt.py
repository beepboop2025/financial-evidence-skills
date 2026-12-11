"""Fused receipts: public evidence and the customer's private evidence, kept apart.

A receipt has two partitions. The public partition carries what LiquiLens
served (observation and fact ids, values, clocks, policy version and the
served review digest). The private partition carries the customer's own book:
row digests, book clocks, aggregates and the rules that used them. It is marked
internal-only and is never exported.

A manifest binds the two by digest, and an HMAC-SHA256 signature covers the
manifest. The private partition holds a random salt, so its digest reveals
nothing about the book. ``export_public`` drops the private partition but keeps
the manifest, so a key holder can still check the public part was not edited.

The key stays with the customer. HMAC proves integrity to whoever holds the
key; it is not a public signature and it does not certify the evidence.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets

from ..runtime.contracts import digest, encode
from . import AUTHORITY

SCHEMA = "liquilens.fused-receipt.v1"
PROFILE = "hmac-sha256"
MIN_KEY_BYTES = 32


def key_from_env(name="LIQUILENS_RECEIPT_KEY"):
    value = os.environ.get(name, "")
    raw = value.encode("utf-8")
    if len(raw) < MIN_KEY_BYTES:
        raise ValueError(f"{name} must hold at least {MIN_KEY_BYTES} bytes of secret")
    return raw


def _manifest(header, public, private):
    return dict(header, public_sha256=digest(public),
                private_sha256=None if private is None else digest(private))


def new_salt():
    return secrets.token_hex(16)


def issue(*, subject, public, private=None, issued_at, key: bytes, key_id: str):
    if not isinstance(key, bytes) or len(key) < MIN_KEY_BYTES:
        raise ValueError(f"receipt key must be at least {MIN_KEY_BYTES} bytes")
    if not isinstance(key_id, str) or not key_id.strip():
        raise ValueError("key_id names the key so it can be rotated")
    if private is not None:
        private = dict(private, rights={"scope": "internal_only", "export": False, "redistribute": False})
        private.setdefault("salt", secrets.token_hex(16))
    header = {"schema": SCHEMA, "issued_at": issued_at, "subject": subject, "authority": dict(AUTHORITY)}
    manifest = _manifest(header, public, private)
    receipt_id = digest(manifest)[:32]
    signature = hmac.new(key, encode(dict(manifest, receipt_id=receipt_id)), hashlib.sha256).hexdigest()
    receipt = dict(header, receipt_id=receipt_id, partitions={"public": public},
                   manifest={"public_sha256": manifest["public_sha256"],
                             "private_sha256": manifest["private_sha256"]},
                   integrity={"profile": PROFILE, "key_id": key_id, "signature": signature})
    if private is not None:
        receipt["partitions"]["private"] = private
    return receipt


def verify(receipt, key: bytes):
    """Return a list of problems; an empty list means the receipt is intact."""
    problems = []
    try:
        if receipt.get("schema") != SCHEMA:
            return ["unknown receipt schema"]
        header = {name: receipt[name] for name in ("schema", "issued_at", "subject", "authority")}
        if header["authority"] != AUTHORITY:
            problems.append("authority block differs from the fixed research-only boundary")
        public = receipt["partitions"]["public"]
        private = receipt["partitions"].get("private")
        manifest = receipt["manifest"]
        if digest(public) != manifest["public_sha256"]:
            problems.append("public partition does not match its manifest digest")
        if private is not None and digest(private) != manifest["private_sha256"]:
            problems.append("private partition does not match its manifest digest")
        signed = dict(header, public_sha256=manifest["public_sha256"],
                      private_sha256=manifest["private_sha256"])
        if digest(signed)[:32] != receipt["receipt_id"]:
            problems.append("receipt id does not match its manifest")
        expected = hmac.new(key, encode(dict(signed, receipt_id=receipt["receipt_id"])),
                            hashlib.sha256).hexdigest()
        integrity = receipt["integrity"]
        if integrity.get("profile") != PROFILE or not hmac.compare_digest(expected, integrity.get("signature", "")):
            problems.append("signature does not verify with this key")
    except (KeyError, TypeError, AttributeError) as exc:
        problems.append(f"malformed receipt: {exc}")
    return problems


def export_public(receipt):
    """The shareable view: public partition and manifest only; the book stays home."""
    partitions = {"public": receipt["partitions"]["public"]}
    view = dict(receipt, partitions=partitions)
    view["private_partition"] = "withheld" if receipt["manifest"].get("private_sha256") else "none"
    return view
