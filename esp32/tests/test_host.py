"""Run the actual firmware C routines on the host against independent oracles."""

import ctypes as c
import hashlib
import hmac
import math
import re
import secrets
import struct
import unittest
from pathlib import Path

import cbor2
from authenticator import INFO, ORIGIN, PIKM_ROOT, RP, Phone, dec, enc, pi_hid
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parents[1]
LIB = c.CDLL(str(ROOT / "build-host/pikm_host.so"))
P, N, B, U8, U32, U64 = c.c_void_p, c.c_size_t, c.c_bool, c.c_uint8, c.c_uint32, c.c_uint64
ref = c.byref


def bind(name, *args):
    fn = getattr(LIB, "pk_" + name)
    fn.argtypes = args
    fn.restype = B
    return fn


class Sealed(c.Structure):
    _fields_ = [("iv", U8 * 12), ("size", c.c_uint16), ("ciphertext", U8 * 1040)]


class Passkey(c.Structure):
    _fields_ = [
        ("count", U32),
        ("id_len", c.c_uint16),
        ("id", U8 * 1023),
        ("cose", U8 * 77),
        ("be_state", U8),
    ]


class Spent(c.Structure):
    _fields_ = [("nonce", U8 * 16), ("expires", U64)]


class Challenges(c.Structure):
    _fields_ = [("key", U8 * 32), ("spent", Spent * 64)]


SEND = c.CFUNCTYPE(B, c.c_int, P, N, c.c_uint)
WAIT = c.CFUNCTYPE(None, c.c_uint)


class HidIO(c.Structure):
    _fields_ = [("send", SEND), ("wait", WAIT)]


derive = bind("derive", P, N, P, P, N)
seal = bind("seal", P, P, N, P, P, N, P)
unseal = bind("open", P, P, N, P, P)
token_matches = bind("token_matches", P, P)
encode = bind("b64_encode", P, N, P, N)
decode = bind("b64_decode", P, P, N, P)
issue = bind("issue", P, P, P, U64, P, P)
check = bind("challenge", P, P, P, U64, P, B)
register = bind("register", P, P, P, N, P, N)
verify = bind("verify", P, P, P, N, P, P, N, P)
wake = bind("wake", P)
lock = bind("lock", P)
type_text = bind("type", P, P, N, B)
click = bind("click", P, c.c_double, c.c_double, U8, B)
allow_click = bind("allow_click", P, c.c_int64, B)
fresh = bind("state_fresh", c.c_int64, c.c_int64)


class CryptoTests(unittest.TestCase):
    def setUp(self):
        self.phone = Phone()
        self.id = self.phone.id
        self.key = self.phone.vault_key
        self.iv = secrets.token_bytes(12)
        self.out = Sealed()
        self.plain = (U8 * 1024)()

    def test_prf_hkdf_webcrypto_interop(self):
        buf = (U8 * 32)()
        self.assertTrue(derive(self.phone.prf, 32, INFO, buf, 32))
        self.assertEqual(bytes(buf), self.key)

    def test_fixed_browser_seal_vector(self):
        material, credential, iv = bytes(range(32)), bytes(range(160, 176)), bytes(range(16, 28))
        plaintext = b"correct-Horse-battery-staple-42!"
        expected = bytes.fromhex(
            "24660927916d1029615b43cb017583feba6182a1d4e5ed56cc35f47bccb134e6"
            "e7d0cbca859338670d161e1b41467141"
        )
        key = (U8 * 32)()
        self.assertTrue(derive(material, len(material), INFO, key, len(key)))
        self.assertEqual(
            bytes(key).hex(), "bc2b6c707babb87205cbe4faad01898e0e3741f1ba048365d633dc8bded9ac0c"
        )
        self.assertTrue(seal(key, credential, 16, iv, plaintext, len(plaintext), ref(self.out)))
        self.assertEqual(bytes(self.out.ciphertext[: self.out.size]), expected)
        self.assertTrue(unseal(key, credential, 16, ref(self.out), self.plain))
        self.assertEqual(bytes(self.plain).rstrip(b"\x00"), plaintext)

    def test_seal_and_open_password_limits(self):
        for text in (b"!", bytes(range(32, 127)), b"A" * 1024):
            self.assertTrue(seal(self.key, self.id, 32, self.iv, text, len(text), ref(self.out)))
            expected = AESGCM(self.key).encrypt(self.iv, text, self.id)
            self.assertEqual(bytes(self.out.ciphertext[: self.out.size]), expected)
            self.assertEqual(bytes(self.out.iv), self.iv)
            self.assertTrue(unseal(self.key, self.id, 32, ref(self.out), self.plain))
            self.assertEqual(bytes(self.plain[: len(text)]), text)
        for text in (b"", b"x" * 1025, b"tab\t", b"bad\x7f"):
            self.assertFalse(seal(self.key, self.id, 32, self.iv, text, len(text), ref(self.out)))

    def test_bad_tag_key_or_aad_wipes_output(self):
        self.assertTrue(seal(self.key, self.id, 32, self.iv, b"safe", 4, ref(self.out)))
        for key, aad in ((bytes(32), self.id), (self.key, bytes(32)), (self.key, self.id)):
            if aad == self.id and key == self.key:
                self.out.ciphertext[self.out.size - 1] ^= 1
            c.memset(self.plain, 0x77, 1024)
            self.assertFalse(unseal(key, aad, 32, ref(self.out), self.plain))
            self.assertEqual(bytes(self.plain), bytes(1024))

    def test_invalid_plaintext_after_authenticated_decrypt(self):
        self.out.iv[:] = self.iv
        for value in (b"", b"a\0b", b"xyz\n", b"\x80", "é".encode()):
            encrypted = AESGCM(self.key).encrypt(self.iv, value, self.id)
            self.out.ciphertext[: len(encrypted)] = encrypted
            self.out.size = len(encrypted)
            self.assertFalse(unseal(self.key, self.id, 32, ref(self.out), self.plain))
            self.assertEqual(bytes(self.plain), bytes(1024))

    def test_token_and_base64_canonical_encoding(self):
        token = secrets.token_urlsafe(32).encode()
        digest = hashlib.sha256(token).digest()
        self.assertTrue(token_matches(token, digest))
        self.assertFalse(token_matches(token + b"x", digest))
        self.assertFalse(token_matches(None, digest))
        self.assertFalse(token_matches(b"", hashlib.sha256(b"").digest()))
        result = c.create_string_buffer(4200)
        length = N()
        for size in (1, 2, 3, 4, 32, 40, 71, 72, 1023, 1040, 3072):
            data = secrets.token_bytes(size)
            self.assertTrue(encode(data, size, result, len(result)))
            self.assertEqual(result.value, enc(data).encode())
            out = (U8 * size)()
            self.assertTrue(decode(result.value, out, size, ref(length)))
            self.assertEqual((bytes(out), length.value), (data, size))
            self.assertFalse(decode(result.value, out, size - 1, ref(length)))
        for value in (b"", b"a", b"AA=", b"AA==", b"A B", b"AB", b"AAB", b"+/", b"AA\n"):
            self.assertFalse(decode(value, result, len(result), ref(length)))


class ChallengeTests(unittest.TestCase):
    def setUp(self):
        self.state = Challenges()
        self.state.key[:] = secrets.token_bytes(32)
        self.origin = ORIGIN.encode()

    def mint(self, i=1):
        out = (U8 * 40)()
        self.assertTrue(
            issue(ref(self.state), self.origin, b"unlock", 100, i.to_bytes(16, "big"), out)
        )
        return bytes(out)

    def valid(self, challenge, *, origin=None, action=b"unlock", now=100, spend=False):
        return check(ref(self.state), origin or self.origin, action, now, challenge, spend)

    def test_pi_wire_format_and_expiry(self):
        challenge = self.mint()
        body = (1).to_bytes(16, "big") + struct.pack(">Q", 400)
        message = b"\0".join((body, b"unlock", self.origin))
        self.assertEqual(
            challenge, body + hmac.digest(bytes(self.state.key), message, "sha256")[:16]
        )
        self.assertTrue(self.valid(challenge, now=399))
        self.assertFalse(self.valid(challenge, now=400))

    def test_fixed_action_bound_challenges(self):
        self.state.key[:] = b"\x0b" * 32
        out = (U8 * 40)()
        for action, mac in (
            (b"unlock", "c3e2081665793938ef56709f55f945e5"),
            (b"lock", "f74809f82963caee998da888c09d1871"),
            (b"enroll", "71a335245fb6df6cba08f3df9c2d5887"),
        ):
            nonce = bytes(range(48, 64))
            self.assertTrue(issue(ref(self.state), self.origin, action, 700, nonce, out))
            self.assertEqual(bytes(out), nonce + struct.pack(">Q", 1000) + bytes.fromhex(mac))
            self.assertTrue(self.valid(out, action=action, now=999))

    def test_action_origin_mac_and_replay(self):
        challenge = self.mint()
        self.assertFalse(self.valid(challenge, origin=b"https://other.test", spend=True))
        self.assertFalse(self.valid(challenge, action=b"lock", spend=True))
        for pos in range(40):
            altered = bytearray(challenge)
            altered[pos] ^= 1
            self.assertFalse(self.valid(bytes(altered), spend=True))
        self.assertTrue(self.valid(challenge))
        self.assertTrue(self.valid(challenge, spend=True))
        self.assertFalse(self.valid(challenge, spend=True))
        self.assertFalse(self.valid(challenge))

    def test_issuance_is_stateless_and_verified_saturation_cannot_reopen_nonce(self):
        before = bytes(self.state)
        old = self.mint()
        for i in range(2, 1024):
            self.mint(i)
        self.assertEqual(bytes(self.state), before)
        for i in range(1, 66):
            self.assertTrue(self.valid(self.mint(i), spend=True))
        self.assertFalse(self.valid(old))
        self.assertTrue(self.valid(self.mint(66), spend=True))


class WebAuthnTests(unittest.TestCase):
    def setUp(self):
        self.phone = Phone()
        self.pk = Passkey()
        self.challenge = enc(secrets.token_bytes(40))
        self.att = self.attestation()
        self.assertTrue(self.accept(self.att))

    def attestation(self, **kw):
        return dec(self.phone.create(self.challenge, **kw)["response"]["attestationObject"])

    def accept(self, att, cid=None):
        cid = self.phone.id if cid is None else cid
        return register(ref(self.pk), RP.encode(), cid, len(cid), att, len(att))

    def assertion(self, **kw):
        response = self.phone.get(self.challenge, **kw)["response"]
        auth = dec(response["authenticatorData"])
        digest = hashlib.sha256(dec(response["clientDataJSON"])).digest()
        return auth, digest, dec(response["signature"])

    def valid(self, auth, digest, sig):
        self.next = U32()
        return verify(
            ref(self.pk), RP.encode(), auth, len(auth), digest, sig, len(sig), ref(self.next)
        )

    def test_roundtrip_cose_and_signature(self):
        self.assertEqual(bytes(self.pk.id[: self.pk.id_len]), self.phone.id)
        self.assertEqual(cbor2.loads(bytes(self.pk.cose)), self.phone.cose)
        self.assertTrue(self.valid(*self.assertion()))
        self.assertEqual(self.next.value, 0)
        auth, digest, sig = self.assertion(count=1)
        self.assertTrue(self.valid(auth, digest, sig))
        self.assertEqual(self.next.value, 1)
        self.assertFalse(self.valid(auth, bytes(32), sig))
        self.assertFalse(self.valid(auth, digest, sig + b"\0"))
        self.assertFalse(self.valid(auth, digest, sig[:-1]))
        self.assertFalse(self.valid(auth, digest, bytes(len(sig))))

    def test_backup_eligibility_pinned_in_legacy_padding(self):
        self.assertEqual(c.sizeof(Passkey), 1108)
        self.assertEqual(Passkey.be_state.offset, 1106)
        for registration, expected in ((0x45, 1), (0x4D, 2), (0x5D, 2)):
            self.assertTrue(self.accept(self.attestation(flags=registration)))
            self.assertEqual(self.pk.be_state, expected)
            for flags in (0x05, 0x0D, 0x1D):
                self.assertEqual(
                    self.valid(*self.assertion(flags=flags)), (flags & 8) == (registration & 8)
                )
        self.pk.be_state = 0
        for flags in (0x05, 0x0D, 0x1D):
            self.assertTrue(self.valid(*self.assertion(flags=flags)))
        self.assertFalse(self.valid(*self.assertion(flags=0x15)))

    def test_counter(self):
        self.pk.count = 9
        for count in (0, 8, 9):
            self.assertFalse(self.valid(*self.assertion(count=count)))
        self.assertTrue(self.valid(*self.assertion(count=10)))
        self.assertEqual(self.next.value, 10)

    def test_non_es256_or_invalid_points(self):
        reversed_key = dict(reversed(list(self.phone.cose.items())))
        self.assertFalse(self.accept(self.attestation(cose=reversed_key)))
        for key, value in (
            (1, 3),
            (3, -8),
            (-1, 2),
            (-2, bytes(32)),
            (-3, bytes(31)),
            (-4, bytes(32)),
        ):
            self.assertFalse(self.accept(self.attestation(cose=self.phone.cose | {key: value})))
        raw = cbor2.dumps(self.phone.cose)
        self.assertFalse(
            self.accept(self.att.replace(raw, raw.replace(b"\x22\x58\x20", b"\x21\x58\x20", 1)))
        )

    def test_attestation_truncation_format_and_id(self):
        for i in range(len(self.att)):
            self.assertFalse(self.accept(self.att[:i]))
        self.assertFalse(self.accept(self.att + b"\0"))
        self.assertFalse(self.accept(self.att, b""))
        self.assertFalse(self.accept(self.att, bytes(32)))
        self.assertFalse(self.accept(self.att, bytes(1024)))
        att = cbor2.loads(self.att)
        for change in (
            {"fmt": "packed"},
            {"attStmt": {"alg": -7}},
            {"authData": b""},
            {"extra": 0},
        ):
            self.assertFalse(self.accept(cbor2.dumps(att | change)))
        self.assertFalse(self.accept(b"\xbf" + self.att[1:] + b"\xff"))
        self.assertFalse(self.accept(b"\xb8\x03" + self.att[1:]))

    def test_authenticator_flags_rp_and_extensions(self):
        for flags in (1, 4, 5, 0x41, 0x44, 0x47, 0x55, 0xC5):
            self.assertFalse(self.accept(self.attestation(flags=flags)))
        for flags in (0, 1, 4, 7, 0x15, 0x25, 0x45, 0x85):
            self.assertFalse(self.valid(*self.assertion(flags=flags)))
        self.assertFalse(self.accept(self.attestation(rp="elsewhere.test")))
        self.assertFalse(self.valid(*self.assertion(rp="elsewhere.test")))
        self.assertTrue(
            self.accept(self.attestation(flags=0xDD, extra=cbor2.dumps({"hmac-secret": True})))
        )
        self.assertTrue(
            self.valid(*self.assertion(flags=0x9D, extra=cbor2.dumps({"hmac-secret": bytes(32)})))
        )
        for extra in (
            b"\xa0\x00",
            b"\xbf",
            b"\xa2\x61a\x01\x61a\x02",
            b"\x80",
            b"\xa1\x61x" * 5 + b"\x01",
        ):
            self.assertFalse(self.valid(*self.assertion(flags=0x85, extra=extra)))


class ReportTests(unittest.TestCase):
    def test_pointer_burst_and_refill(self):
        bucket = (c.c_int64 * 2)(0, 8 * 250000)
        for _ in range(4):
            self.assertTrue(allow_click(bucket, 0, True))
        self.assertFalse(allow_click(bucket, 0, False))
        self.assertFalse(allow_click(bucket, 249999, False))
        self.assertTrue(allow_click(bucket, 250000, False))
        self.assertFalse(allow_click(bucket, 250001, False))
        self.assertFalse(allow_click(bucket, 249999, False))
        self.assertFalse(allow_click(bucket, 749999, True))
        self.assertTrue(allow_click(bucket, 750000, True))
        for _ in range(8):
            self.assertTrue(allow_click(bucket, 50000000, False))
        self.assertFalse(allow_click(bucket, 50000000, False))

    def test_badge_expires_and_future_timestamps_fail_closed(self):
        self.assertFalse(fresh(0, 1))
        self.assertFalse(fresh(10, 9))
        self.assertTrue(fresh(10, 10))
        self.assertTrue(fresh(10, 45000010))
        self.assertFalse(fresh(10, 45000011))

    def setUp(self):
        self.frames, self.delays, self.timeouts = [], [], []
        self.fail = 0

        def send(device, frame, length, timeout):
            self.frames.append((device, c.string_at(frame, length)))
            self.timeouts.append(timeout)
            return len(self.frames) != self.fail

        self.io = HidIO(SEND(send), WAIT(self.delays.append))

    def compare(self, action, *args):
        expected, delays = pi_hid(action, *args)
        self.assertEqual(self.frames, [(int(action == "click"), data) for data in expected])
        self.assertEqual(self.delays, delays)
        self.frames.clear()
        self.delays.clear()

    def test_both_usb_descriptors(self):
        script = (PIKM_ROOT / "scripts/usb-gadget.sh").read_text()
        expected = re.findall(r"<<'HEX'\n(.*?)\nHEX", script, re.DOTALL)
        self.assertEqual(len(expected), 2)
        for name, hex_text in zip(("keyboard", "pointer"), expected, strict=True):
            raw = bytes.fromhex(hex_text)
            self.assertEqual(bytes((U8 * len(raw)).in_dll(LIB, f"pk_{name}_descriptor")), raw)

    def test_printable_ascii_enter_wake_lock(self):
        ascii_text = bytes(range(32, 127))
        for enter in (True, False):
            self.assertTrue(type_text(ref(self.io), ascii_text, len(ascii_text), enter))
            self.compare("type_text", ascii_text.decode(), enter)
        self.assertTrue(wake(ref(self.io)))
        self.compare("wake")
        self.assertTrue(lock(ref(self.io)))
        self.compare("lock")

    def test_pointer_coordinates_ties_buttons_and_timing(self):
        for x in (0.0, 1.0, 0.12345, 0.5, 0.5 / 32767, 2.5 / 32767):
            for name, mask, twice in (("left", 1, False), ("right", 2, True)):
                self.assertTrue(click(ref(self.io), x, 1 - x, mask, twice))
                self.compare("click", x, 1 - x, name, twice)
        self.assertTrue(click(ref(self.io), 0.5, 1, 4, False))
        self.assertEqual(
            self.frames, [(1, struct.pack("<BHHb", b, 16384, 32767, 0)) for b in (0, 4, 0)]
        )

    def test_invalid_input_before_first_report(self):
        for bad in (b"ok\n", b"ok\x7f", b"ok\x00", b"ok\xff"):
            self.assertFalse(type_text(ref(self.io), bad, len(bad), True))
        for bad in (-0.01, 1.01, math.inf, -math.inf, math.nan):
            self.assertFalse(click(ref(self.io), bad, 0, 1, False))
            self.assertFalse(click(ref(self.io), 0, bad, 1, False))
        self.assertFalse(click(ref(self.io), 0, 0, 3, False))
        self.assertFalse(self.frames)

    def test_release_after_failed_press(self):
        self.fail = 1
        self.assertFalse(type_text(ref(self.io), b"a", 1, True))
        self.assertEqual(self.frames[-1], (0, bytes(8)))
        self.assertEqual(self.timeouts[-1], 3000)
        self.frames.clear()
        self.fail = 2
        self.assertFalse(click(ref(self.io), 0, 1, 1, True))
        self.assertEqual(self.frames[-1], (1, struct.pack("<BHHb", 0, 0, 32767, 0)))
        self.assertEqual(self.timeouts[-1], 3000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
