"""Independent P-256 + PRF authenticator for the PiKM wire protocol."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

sys.dont_write_bytecode = True
# The independent Pi HID oracle lives in the sibling PiKM checkout.
PIKM_ROOT = Path(os.environ.get("PIKM_ROOT", Path(__file__).resolve().parents[3] / "pikm"))
sys.path.insert(0, str(PIKM_ROOT / "src"))
from pikm import hid

RP = "pikm.test"
ORIGIN = f"https://{RP}"
INFO = b"pikm-vault-v1/aes-256-gcm"


def enc(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def dec(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class Phone:
    def __init__(self, credential_size: int = 32, *, backup_eligible=False):
        self.flags = 0x0D if backup_eligible else 0x05
        self.id = secrets.token_bytes(credential_size)
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.seed = secrets.token_bytes(32)
        numbers = self.key.public_key().public_numbers()
        self.cose = {
            1: 2,
            3: -7,
            -1: 1,
            -2: numbers.x.to_bytes(32, "big"),
            -3: numbers.y.to_bytes(32, "big"),
        }

    @property
    def prf(self):
        salt = hashlib.sha256(b"WebAuthn PRF\x00pikm-vault-v1").digest()
        return hmac.digest(self.seed, salt, "sha256")

    @property
    def vault_key(self):
        return HKDF(hashes.SHA256(), 32, b"", INFO).derive(self.prf)

    def seal(self, text: bytes, aad: bytes | None = None) -> dict:
        iv = secrets.token_bytes(12)
        ct = AESGCM(self.vault_key).encrypt(iv, text, self.id if aad is None else aad)
        return {"ciphertext": enc(ct), "iv": enc(iv)}

    def envelope(self, client: bytes, **response):
        return {
            "id": enc(self.id),
            "rawId": enc(self.id),
            "type": "public-key",
            "response": {"clientDataJSON": enc(client), **response},
        }

    @staticmethod
    def client(challenge, kind, origin=ORIGIN, cross=False):
        return json.dumps(
            {
                "type": kind,
                "challenge": challenge,
                "origin": origin,
                "crossOrigin": cross,
            },
            separators=(",", ":"),
        ).encode()

    @staticmethod
    def header(flags, count, rp=RP):
        return hashlib.sha256(rp.encode()).digest() + struct.pack(">BI", flags, count)

    def create(self, challenge, *, flags=None, count=0, rp=RP, origin=ORIGIN, cose=None, extra=b""):
        if flags is None:
            flags = self.flags | 0x40
        auth = self.header(flags, count, rp) + bytes(16) + struct.pack(">H", len(self.id)) + self.id
        auth += cbor2.dumps(self.cose if cose is None else cose) + extra
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return self.envelope(
            self.client(challenge, "webauthn.create", origin),
            attestationObject=enc(att),
            transports=["internal"],
        )

    def get(
        self,
        challenge,
        *,
        flags=None,
        count=0,
        rp=RP,
        origin=ORIGIN,
        cross=False,
        extra=b"",
        kind="webauthn.get",
        client=None,
    ):
        client = self.client(challenge, kind, origin, cross) if client is None else client
        auth = self.header(self.flags if flags is None else flags, count, rp) + extra
        sig = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self.envelope(
            client, authenticatorData=enc(auth), signature=enc(sig), userHandle=None
        )


def pi_hid(action, *args):
    """Capture the original Pi implementation's reports and timing. Never access USB."""
    frames, delays = [], []
    with (
        patch.object(hid, "_device", return_value=nullcontext(1)),
        patch.object(hid, "time", SimpleNamespace(sleep=delays.append)),
        patch.object(hid, "_write", side_effect=lambda fd, data, **kw: frames.append(data)),
    ):
        device = hid.PointerHID() if action == "click" else hid.KeyboardHID()
        getattr(device, action)(*args)
    return frames, [round(t * 1000) for t in delays]
