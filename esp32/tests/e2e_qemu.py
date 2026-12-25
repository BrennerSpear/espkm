"""End-to-end ESPKM test, using actual S3 machine code, TLS, NVS and UART."""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import http.client
import json
import secrets
import socket
import ssl
import struct
import tempfile
import time
from contextlib import closing
from pathlib import Path

import cbor2
from authenticator import ORIGIN, RP, Phone, dec, enc
from hid_reference import expected_hid
from qemu_machine import ROOT, Machine
from tools.provision import RUNTIME_OFFSET, RUNTIME_SIZE

PASSWORD = b"ESPKM-S3! A0|~?#9"
CLICK = {"x": 0.5, "y": 0.75}
OK = {"ok": True}


class Client:
    def __init__(self, vm: Machine, agent=False, timeout=15):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_verify_locations(cadata=vm.cert.decode())
        self.agent = agent
        self.vm = vm
        self.http = http.client.HTTPSConnection(
            "127.0.0.1",
            vm.agent_port if agent else vm.human_port,
            context=ctx,
            timeout=timeout,
        )

    def close(self):
        self.http.close()

    def request(self, path, body=None, expect=200, *, origin=None, auth=None, method=None):
        headers = {"Host": RP + (":8443" if self.agent else "")}
        method = method or ("POST" if body is not None else "GET")
        if origin is None and method == "POST" and not self.agent:
            origin = ORIGIN
        if origin is not None and origin is not False:
            headers["Origin"] = origin
        if auth is not None:
            headers["Authorization"] = auth
        if body is not None:
            headers["Content-Type"] = "application/json"
            if not isinstance(body, bytes):
                body = json.dumps(body, separators=(",", ":")).encode()
        self.http.request(method, path, body=body, headers=headers)
        r = self.http.getresponse()
        data = r.read()
        if path in self.vm.metrics:
            self.metric = self.vm.metrics[path].get(timeout=2)
        allowed = expect if isinstance(expect, tuple) else (expect,)
        assert r.status in allowed, (method, path, r.status, expect, data[:160])
        self.last_status = r.status
        assert r.getheader("Cache-Control") == "no-store"
        assert r.getheader("X-Content-Type-Options") == "nosniff"
        assert r.getheader("X-Frame-Options") == "DENY"
        if path == "/" and expect == 200:
            assert r.getheader("Content-Type").startswith("text/html")
            policy = r.getheader("Content-Security-Policy")
            assert "frame-ancestors 'none'" in policy and "unsafe-inline" not in policy
            for tag in ("script", "style"):
                block = data.split(f"<{tag}>".encode())[1].split(f"</{tag}>".encode())[0]
                digest = base64.b64encode(hashlib.sha256(block).digest()).decode()
                assert f"{tag}-src 'sha256-{digest}'" in policy
            return data
        assert r.getheader("Content-Type") == "application/json"
        assert self.vm.bootstrap.encode() not in data and self.vm.agent.encode() not in data
        return json.loads(data)

    def options(self, action="unlock"):
        opts = self.request("/api/assert/options", {"action": action})["options"]
        assert opts["rpId"] == RP and opts["userVerification"] == "required"
        assert len(dec(opts["challenge"])) == 40
        return opts

    def enroll_options(self):
        opts = self.request("/api/enroll/options", {"bootstrap_token": self.vm.bootstrap})[
            "options"
        ]
        assert opts["rp"] == {"id": RP, "name": "ESPKM"}
        assert opts["user"] == {"id": enc(b"espkm"), "name": "espkm", "displayName": "ESPKM"}
        assert opts["authenticatorSelection"]["userVerification"] == "required"
        assert opts["attestation"] == "none"
        assert opts["pubKeyCredParams"] == [{"type": "public-key", "alg": -7}]
        return opts


def frames(vm, device):
    result = []
    for frame in vm.frames:
        if frame["device"] != device:
            continue
        raw = bytes.fromhex(frame["hex"])
        if device == "keyboard":
            assert (frame["modifier"], frame["key"]) == (raw[0], raw[2])
        else:
            assert struct.unpack("<BHHb", raw) == (frame["buttons"], frame["x"], frame["y"], 0)
        result.append(raw)
    return result


def body_limits(vm):
    with vm:
        for agent, path, limit, probe in (
            (False, "/api/assert/options", 12288, "/api/status"),
            (True, "/state", 512, "/health"),
        ):
            headers = {"Authorization": f"Bearer {vm.agent}"} if agent else {"Origin": ORIGIN}
            for length, auth, status in (
                (limit + 1, headers, 422),
                (limit, {}, 401 if agent else 403),
                (limit, headers, 422),
            ):
                with closing(Client(vm, agent, timeout=8)) as client:
                    conn = client.http
                    # IDF dispatches POST when the first body byte arrives.
                    conn.request(
                        "POST", path, body=b"{", headers=auth | {"Content-Length": str(length)}
                    )
                    start = time.monotonic()
                    slow = length == limit and bool(auth)
                    if slow:
                        # Keep the per-read timeout alive past half the total budget.
                        time.sleep(3)
                        conn.send(b" ")
                    # Retain our socket until the peer closes it, even on Connection: close.
                    with http.client.HTTPResponse(conn.sock) as response:
                        response.begin()
                        assert response.status == status, (path, response.status)
                        assert response.getheader("Connection") == "close"
                        response.read()
                    assert conn.sock.recv(1) == b""
                    elapsed = time.monotonic() - start
                    assert (4 <= elapsed < 7 if slow else elapsed < 3), (path, elapsed)
                with closing(Client(vm, agent)) as fresh:
                    assert fresh.request(probe)["hid_ready"]
        assert not vm.frames
    print("PASS both listeners close unread bodies, enforce total deadline and accept next request")


def enrollment(vm: Machine, phone: Phone):
    vm.guard(phone, PASSWORD)
    with vm, closing(Client(vm)) as web, closing(Client(vm, True)) as agent:
        print("PASS XIAO ESP32S3 with 8 MiB octal PSRAM, active-low GPIO21 and no RF switch")
        print(
            next(line.split("ESPKM ready ")[1] for line in vm.lines if "ESPKM ready " in line),
            "free bytes at mock startup",
        )
        assert web.request("/") == (ROOT / "main/static/index.html").read_bytes()
        assert web.request("/api/status") == {
            "configured": False,
            "passkey_count": 0,
            "hid_ready": True,
            "has_bootstrap_token": True,
            "mac_state": "unknown",
            "rp_id": RP,
            "origin": ORIGIN,
        }
        assert agent.request("/health") == {"hid_ready": True}
        print(
            f"PASS verified {web.http.sock.version()} on :443 and {agent.http.sock.version()} on :8443, embedded UI"
        )
        for origin in (False, ORIGIN + ":443", "https://other.test", "null"):
            web.request("/api/assert/options", {"action": "unlock"}, 403, origin=origin)
        web.request("/api/assert/options", {"action": "enroll"}, 400)
        web.request("/api/assert/options", b'{"action":"lock","action":"unlock"}', 422)
        web.request("/api/assert/options", b'{"action":"lock\\u0000extra"}', 422)
        web.request("/api/assert/options", b'{"action":' + b"[" * 32 + b"]" * 32 + b"}", 422)
        web.request("/api/enroll/options", {"bootstrap_token": "wrong"}, 401)
        assert web.request(
            "/api/enroll", {"bootstrap_token": vm.bootstrap, "credential": "bad"}, 422
        ) == {"detail": "invalid request body"}
        token = {"bootstrap_token": vm.bootstrap}
        opts = web.enroll_options()
        assert opts["excludeCredentials"] == []
        challenge = opts["challenge"]
        sealed = phone.seal(PASSWORD)
        for params in [
            {"flags": 0x41},
            {"origin": "https://other.test"},
            {"rp": "other.test"},
            {"cose": phone.cose | {3: -257}},
            {"extra": b"trailing"},
        ]:
            web.request(
                "/api/enroll",
                token
                | {
                    "encrypted_secret": sealed,
                    "credential": phone.create(challenge, **params),
                },
                401,
            )
        assert web.request("/api/status")["has_bootstrap_token"]
        registration = token | {
            "credential": phone.create(
                challenge, flags=0xDD, extra=cbor2.dumps({"hmac-secret": True})
            ),
            "encrypted_secret": sealed,
        }
        assert web.request("/api/enroll", registration) == OK
        web.request("/api/enroll", registration, 401)
        web.request("/api/enroll/options", token, 401)
        status = web.request("/api/status")
        assert (
            status["configured"]
            and not status["has_bootstrap_token"]
            and status["passkey_count"] == 1
        )
        assert not vm.frames
        print(
            "PASS PRF/HKDF/AES-GCM enrollment, bad registrations rejected, bootstrap consumed once"
        )
        assert agent.request("/state", {"state": "locked"}, auth=f"Bearer {vm.agent}") == OK
        old = web.options()["challenge"]
        web.close()
        agent.close()
        for port in (vm.human_port, vm.agent_port):
            with socket.create_connection(("127.0.0.1", port), timeout=3) as plain:
                plain.sendall(b"GET / HTTP/1.1\r\nHost: espkm.test\r\n\r\n")
                try:
                    assert not plain.recv(128).startswith(b"HTTP/")
                except ConnectionResetError:
                    pass
        print("PASS both TLS ports reject cleartext HTTP")

    image = vm.flash.read_bytes()
    for secret in (
        PASSWORD,
        phone.id,
        phone.vault_key,
        enc(phone.vault_key).encode(),
        phone.prf,
        dec(sealed["ciphertext"]),
        vm.agent.encode(),
        vm.bootstrap.encode(),
        hashlib.sha256(vm.agent.encode()).digest(),
        vm.key,
        vm.hmac,
    ):
        assert secret not in image, "Unexpected plaintext in flash"
    runtime = image[RUNTIME_OFFSET : RUNTIME_OFFSET + RUNTIME_SIZE]
    assert runtime != b"\xff" * RUNTIME_SIZE
    return old, runtime


def unlock_guard(vm, phone):
    with vm, closing(Client(vm)) as web, closing(Client(vm, True)) as agent:
        override = {"allow_unknown": True}
        challenge = web.request("/api/unlock/options", override)["options"]["challenge"]
        payload = {"credential": phone.get(challenge), "key_b64": enc(phone.vault_key)}
        routes = [
            ("/api/assert/options", {"action": "unlock"}),
            ("/api/unlock/options", {}),
            ("/api/unlock", payload),
        ]
        for path, body in routes:
            for invalid in (1, "true", None):
                web.request(path, body | {"allow_unknown": invalid}, 422)
            for extra in ({}, {"allow_unknown": False}):
                assert web.request(path, body | extra, 409)["detail"] == (
                    "Mac lock state is unknown - confirm FileVault/login-screen override to unlock."
                )
        assert not vm.frames
        response = payload["credential"]["response"]
        response["userHandle"] = enc(b"another-user")
        web.request("/api/unlock", payload | override, 401)
        assert not vm.frames
        response["userHandle"] = enc(b"espkm")
        assert web.request("/api/unlock", payload | override) == OK
        expected = expected_hid("wake")[0] + expected_hid("type_text", PASSWORD.decode())[0]
        assert frames(vm, "keyboard") == expected
        opts = web.request("/api/assert/options", {"action": "unlock"} | override)
        payload["credential"] = phone.get(opts["options"]["challenge"])
        # Report unlocked during wake. Only the wake reports may have been sent.
        vm.wake.clear()
        bearer = f"Bearer {vm.agent}"
        assert agent.request("/health") == {"hid_ready": True}
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            future = pool.submit(web.request, "/api/unlock", payload | override, 409)
            assert vm.wake.wait(5)
            assert agent.request("/state", {"state": "unlocked"}, auth=bearer) == OK
            assert "already unlocked" in future.result()["detail"]
        expected += expected_hid("wake")[0]
        assert frames(vm, "keyboard") == expected
        for path, body in routes:
            for extra in ({}, override):
                assert web.request(path, body | extra, 409)["detail"] == (
                    "Mac is already unlocked - refusing to type password."
                )
        assert frames(vm, "keyboard") == expected
        lock = phone.get(web.options("lock")["challenge"])
        assert web.request("/api/lock", {"credential": lock}) == OK
        assert frames(vm, "keyboard") == expected + expected_hid("lock")[0]
        assert agent.request("/click", CLICK, auth=bearer) == OK
        print("PASS unknown override, strict booleans, wake race, unlocked guard and lock")


def unlock_and_click(vm, phone, old, stress=False):
    bearer = f"Bearer {vm.agent}"
    with vm, closing(Client(vm)) as web, closing(Client(vm, True)) as agent:
        status = web.request("/api/status")
        assert status["passkey_count"] == 1 and not status["has_bootstrap_token"]
        assert agent.request("/state", {"state": "locked"}, auth=bearer) == OK
        opts = web.options()
        assert opts["allowCredentials"] == [{"type": "public-key", "id": enc(phone.id)}]
        web.request("/api/enroll/options", {"bootstrap_token": vm.bootstrap}, 401)
        key = {"key_b64": enc(phone.vault_key)}
        web.request("/api/unlock", key | {"credential": phone.get(old)}, 401)
        print(
            "PASS same-flash power cycle, encrypted NVS retained credential, previous boot challenge rejected"
        )

        for path in (
            "/",
            "/api/status",
            "/api/enroll",
            "/api/enroll/options",
            "/api/assert/options",
            "/api/lock",
            "/api/unlock",
            "/api/unlock/options",
            "/unlock",
            "/enroll",
            "/key",
        ):
            agent.request(path, {}, 404, auth=bearer)
        for path in ("/api/unlock", "/api/lock", "/api/enroll", "/api/assert/options"):
            web.request(path, {}, 403, auth=bearer)
        web.request("/click", CLICK, 404)
        web.request("/state", {"state": "locked"}, 404)
        web.request("/health", expect=404)
        for origin in ("", "null", ORIGIN):
            agent.request("/health", expect=403, origin=origin)
            agent.request("/click", CLICK, 403, auth=bearer, origin=origin)
            agent.request("/", expect=403, origin=origin, method="OPTIONS")
        for auth in (
            None,
            "Basic abc",
            "Bearer wrong",
            "Bearer ",
            "Bearer\t" + vm.agent,
            "Bearer " + vm.agent + " x",
            "Bearer " + "a" * 256,
            "Bearer  " + vm.agent,
            "Bearer " + vm.bootstrap,
        ):
            agent.request("/click", CLICK, 401, auth=auth)
        for body in (
            {"x": 1.1, "y": 0},
            {"x": -0.1, "y": 0},
            {"x": "0.2", "y": 0},
            CLICK | {"button": "bad"},
            CLICK | {"double": "true"},
            b'{"x":NaN,"y":0}',
        ):
            agent.request("/click", body, 422, auth=bearer)
        assert not vm.frames
        print("PASS separate routes, bearer scope, browser rejection, input validation")

        challenge = opts["challenge"]
        for changes in (
            {"flags": 1},
            {"flags": 4},
            {"flags": 0x05},  # Valid signature, but BE changed since registration.
            {"flags": 0x15},
            {"flags": 0x45},
            {"cross": True},
            {"origin": ORIGIN + ":443"},
            {"rp": "other.test"},
            {"kind": "webauthn.create"},
            {"extra": b"\x00"},
            {"flags": 0x8D, "extra": b"\xff"},
        ):
            bad = phone.get(challenge, **changes)
            web.request("/api/unlock", key | {"credential": bad}, 401)
        forged = phone.get(challenge)
        sig = bytearray(dec(forged["response"]["signature"]))
        sig[-1] ^= 1
        forged["response"]["signature"] = enc(sig)
        web.request("/api/unlock", key | {"credential": forged}, 401)
        if stress:
            # Reconnect after the rejected agent requests. Keep the 45-second
            # lock-state guard fresh while QEMU verifies 200 signatures.
            assert agent.request("/state", {"state": "locked"}, auth=bearer) == OK
            web.request("/api/status")
            before = web.metric["free"]
            for i in range(200):
                if i and i % 40 == 0:
                    assert agent.request("/state", {"state": "locked"}, auth=bearer) == OK
                web.request("/api/unlock", key | {"credential": forged}, 401)
            web.request("/api/status")
            after = web.metric["free"]
            assert after >= before - 1024, (before, after)
            print(f"PASS 200 rejected assertions, internal heap {before} -> {after} bytes")
        good = phone.get(challenge)
        web.request("/api/lock", {"credential": good}, 401)
        web.request(
            "/api/unlock", {"credential": good, "key_b64": enc(secrets.token_bytes(32))}, 400
        )
        web.request("/api/unlock", key | {"credential": good}, 401)
        assert not vm.frames
        print("PASS origin, RP, UP/UV, flags, action, signature, GCM and replay checks")

        signed = phone.get(
            web.options()["challenge"], flags=0x9D, extra=cbor2.dumps({"hmac-secret": b"x" * 32})
        )
        payload = key | {"credential": signed}
        assert agent.request("/health") == {"hid_ready": True}
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(web.request, "/api/unlock", payload)
            if not vm.wake.wait(5):
                raise AssertionError(f"Missing wake frame, unlock returned {future.result()}")
            assert agent.request("/click", CLICK, 423, auth=bearer) == {
                "detail": "unlock in progress"
            }
            assert not future.done()
            assert future.result(timeout=15) == OK
        expected = expected_hid("wake")[0] + expected_hid("type_text", PASSWORD.decode())[0]
        assert frames(vm, "keyboard") == expected and not frames(vm, "pointer")
        web.request("/api/unlock", payload, 401)
        assert frames(vm, "keyboard") == expected
        print(
            f"PASS unlock, {len(expected)} exact keyboard frames including wake and Enter, concurrent click HTTP 423"
        )

        lock = phone.get(web.options("lock")["challenge"])
        web.request("/api/unlock", key | {"credential": lock}, 401)
        assert web.request("/api/lock", {"credential": lock}) == OK
        expected += expected_hid("lock")[0]
        assert frames(vm, "keyboard") == expected
        pointer = []
        for x, y, button, twice in [
            (0, 1, "left", False),
            (0.02, 0.98, "left", False),
            (0.5, 0.75, "right", True),
            (1, 0, "right", True),
            (1, 0, "middle", False),
        ]:
            body = {"x": x, "y": y, "button": button, "double": twice}
            assert agent.request("/click", body, auth=bearer) == OK
            if button == "middle":
                pointer += [struct.pack("<BHHb", b, 32767, 0, 0) for b in (0, 4, 0)]
            else:
                pointer += expected_hid("click", x, y, button, twice)[0]
            assert frames(vm, "pointer") == pointer
        assert frames(vm, "keyboard") == expected
        print(
            f"PASS lock shortcut, {len(pointer)} exact absolute pointer frames including double and middle"
        )

        agent.request("/state", {"state": "locked"}, 401)
        agent.request("/state", {"state": "sleeping"}, 422, auth=bearer)
        for state in ("locked", "unlocked"):
            assert agent.request("/state", {"state": state}, auth=bearer) == OK
            assert web.request("/api/status")["mac_state"] == state
        assert agent.request("/health") == {"hid_ready": True}
        print("PASS POST /state and GET /health")
        assert min(agent.metric["minimum"], web.metric["minimum"]) >= 40960
        print("QEMU internal heap and stack low-water marks (bytes)", web.metric, agent.metric)


def app_and_warm_reset(vm, phone):
    vm.reflash_app()
    with vm:
        for stage in ("app-only reflash", "warm reset via QMP"):
            if stage.startswith("warm"):
                vm.reset()
            with closing(Client(vm)) as web, closing(Client(vm, True)) as agent:
                status = web.request("/api/status")
                assert status["passkey_count"] == 1 and not status["has_bootstrap_token"]
                assert agent.request("/state", {"state": "locked"}, auth=f"Bearer {vm.agent}") == OK
                challenge = web.request("/api/unlock/options", {})["options"]["challenge"]
                assert (
                    web.request(
                        "/api/unlock",
                        {"credential": phone.get(challenge), "key_b64": enc(phone.vault_key)},
                    )
                    == OK
                )
                assert (
                    frames(vm, "keyboard")
                    == expected_hid("wake")[0] + expected_hid("type_text", PASSWORD.decode())[0]
                )
                print(f"PASS {stage} preserved agent authorization and encrypted unlock")


def long_unlock(vm, web, phone, text):
    with closing(Client(vm, True)) as reporter:
        assert reporter.request("/state", {"state": "locked"}, auth=f"Bearer {vm.agent}") == OK
    signed = phone.get(web.options()["challenge"], count=8)
    payload = {"credential": signed, "key_b64": enc(phone.vault_key)}
    bearer = f"Bearer {vm.agent}"
    expected = (
        expected_hid("lock")[0]
        + expected_hid("wake")[0]
        + expected_hid("type_text", text.decode())[0]
    )
    with closing(Client(vm, True)) as agent, concurrent.futures.ThreadPoolExecutor(1) as pool:
        assert agent.request("/health") == {"hid_ready": True}
        future = pool.submit(web.request, "/api/unlock", payload)
        assert vm.wake.wait(5)
        blocked = 0
        while not future.done():
            start = time.monotonic()
            agent.request("/click", CLICK, (423, 200), auth=bearer)
            if agent.last_status == 200:
                # The final release may have completed while this HTTP request was in flight.
                assert frames(vm, "keyboard") == expected
                break
            blocked += 1
            concurrent.futures.wait([future], timeout=max(0, 0.1 - (time.monotonic() - start)))
        assert future.result(timeout=30) == OK
        assert blocked > 1 and frames(vm, "keyboard") == expected
        assert all(frame["device"] == "keyboard" for frame in vm.frames[: len(expected)])
        print(f"PASS {blocked} concurrent clicks returned 423 during a {len(text)}-byte unlock")

        # A rejected click cannot spend the bucket or emit a partial pointer frame.
        double = CLICK | {"double": True}
        for accepted in range(20):
            before = len(vm.frames)
            agent.request("/click", double, (200, 429), auth=bearer)
            if agent.last_status == 429:
                assert len(vm.frames) == before and accepted >= 3
                print(f"PASS rate limit returned 429 after {accepted} double clicks, no extra HID")
                return
        raise AssertionError("Rate limit not reached with consecutive double clicks")


def rotation(vm, first, previous_runtime, stress=False):
    old_agent = vm.agent
    old_boot = vm.bootstrap
    vm.generation += 1
    vm.bootstrap = secrets.token_urlsafe(32)
    vm.agent = secrets.token_urlsafe(32)
    vm.provision()
    assert vm.flash.read_bytes()[RUNTIME_OFFSET : RUNTIME_OFFSET + RUNTIME_SIZE] == previous_runtime
    second = Phone(1023)
    text = (PASSWORD * 13)[:200] if stress else PASSWORD
    vm.guard(second, text)
    with vm, closing(Client(vm)) as web, closing(Client(vm, True)) as agent:
        assert web.request("/api/status")["mac_state"] == "unknown"
        agent.request("/click", CLICK, 401, auth=f"Bearer {old_agent}")
        web.request("/api/enroll/options", {"bootstrap_token": old_boot}, 401)
        opts = web.enroll_options()
        assert opts["excludeCredentials"] == [{"type": "public-key", "id": enc(first.id)}]
        body = {
            "bootstrap_token": vm.bootstrap,
            "credential": second.create(opts["challenge"], count=5),
            "encrypted_secret": second.seal(text),
        }
        assert web.request("/api/enroll", body) == OK
        assert len(web.options("lock")["allowCredentials"]) == 2
        signed = second.get(web.options("lock")["challenge"], count=6)
        assert web.request("/api/lock", {"credential": signed}) == OK
    with vm, closing(Client(vm, timeout=40)) as web:
        assert web.request("/api/status")["passkey_count"] == 2
        challenge = web.options("lock")["challenge"]
        for count in (0, 5, 6):
            web.request("/api/lock", {"credential": second.get(challenge, count=count)}, 401)
        assert not vm.frames
        assert web.request("/api/lock", {"credential": second.get(challenge, count=7)}) == OK
        assert frames(vm, "keyboard") == expected_hid("lock")[0]
        if stress:
            long_unlock(vm, web, second, text)
    print(
        "PASS agent rotation, second credential (1023-byte ID), counter persisted and enforced after reboot"
    )


def disable_bootstrap(vm, phone):
    vm.generation = 0
    vm.provision()
    with vm, closing(Client(vm)) as web:
        status = web.request("/api/status")
        assert status["passkey_count"] == 2 and not status["has_bootstrap_token"]
        signed = phone.get(web.options("lock")["challenge"])
        assert web.request("/api/lock", {"credential": signed}) == OK
        web.request("/api/enroll/options", {"bootstrap_token": vm.bootstrap}, 401)
    # Erase just the disposable VM's runtime partition, preserving provision.
    with vm.flash.open("r+b") as flash:
        flash.seek(RUNTIME_OFFSET)
        flash.write(b"\xff" * RUNTIME_SIZE)
    with vm, closing(Client(vm)) as web:
        status = web.request("/api/status")
        assert status["passkey_count"] == 0 and not status["has_bootstrap_token"]
        web.request("/api/enroll/options", {"bootstrap_token": vm.bootstrap}, 401)
    print("PASS generation zero preserves enrolled keys and stays disabled after runtime NVS erase")


def restricted_network(vm):
    vm.provision(router="10.0.2.3")
    with vm:
        for is_agent in (False, True):
            with closing(Client(vm, is_agent, timeout=1.5)) as client:
                try:
                    client.http.connect()
                except (TimeoutError, ConnectionError, ssl.SSLEOFError):
                    continue
                raise AssertionError("Unapproved router reached TLS")
        assert vm.process.poll() is None and not vm.frames
        assert not any("performing session handshake" in line for line in vm.lines)
    print("PASS unapproved router blocked before TLS on both ports")


def unprotected_key(vm):
    efuse = bytearray(vm.efuse.read_bytes())
    efuse[4] &= ~1  # Clear the simulated read protection on KEY0.
    vm.efuse.write_bytes(efuse)
    try:
        with vm:
            raise AssertionError("Unprotected NVS key was accepted")
    except RuntimeError:
        assert any(
            "ESP_ERROR_CHECK failed: esp_err_t 0x103 (ESP_ERR_INVALID_STATE)" in line
            for line in vm.lines
        ), vm.lines[-10:]
        assert not any("ESPKM ready" in line for line in vm.lines)
    assert vm.efuse.read_bytes()[4] == efuse[4]
    print("PASS unprotected HMAC_UP key blocked startup without auto-programming")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, default=ROOT / "build-qemu")
    parser.add_argument(
        "--stress",
        action="store_true",
        help="exercise 200 failed assertions, long unlock and rate limits",
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Python assertions must be enabled")
    with tempfile.TemporaryDirectory(prefix="espkm-e2e-") as tmp:
        vm = Machine(Path(tmp), args.build.resolve())
        phone = Phone(backup_eligible=True)
        try:
            body_limits(vm)
            old, runtime = enrollment(vm, phone)
            unlock_guard(vm, phone)
            unlock_and_click(vm, phone, old, args.stress)
            app_and_warm_reset(vm, phone)
            rotation(vm, phone, runtime, args.stress)
            disable_bootstrap(vm, phone)
            restricted_network(vm)
            unprotected_key(vm)
        except Exception:
            print("Last synthetic QEMU messages:", *vm.lines[-16:], sep="\n")
            raise
    print("PASS ESPKM ESP32-S3 QEMU E2E")


if __name__ == "__main__":
    main()
