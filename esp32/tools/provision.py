"""Create an encrypted ESPKM factory partition offline. No serial or eFuse I/O."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import ipaddress
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

FACTORY_OFFSET = 0x11000
FACTORY_SIZE = 0x10000
RUNTIME_OFFSET = 0x21000
RUNTIME_SIZE = 0x20000


def check_identity(host: str, pem: bytes, key: bytes) -> None:
    labels = host.split(".")
    if (
        len(host) > 253
        or len(labels) < 2
        or labels[-1].isdigit()
        or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels)
    ):
        raise ValueError("Use a lowercase DNS hostname, without scheme, port or path")
    if max(len(pem), len(key)) > 8192:
        raise ValueError("Certificate chain and key must each fit 8192 bytes")
    cert = x509.load_pem_x509_certificates(pem)[0]
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    if not {host, "*." + host.partition(".")[2]}.intersection(
        names.get_values_for_type(x509.DNSName)
    ):
        raise ValueError("The certificate SAN does not match the configured RP hostname")
    now = dt.datetime.now(dt.UTC)
    if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
        raise ValueError("Certificate is outside its validity period")
    private = serialization.load_pem_private_key(key, password=None)
    if not (
        isinstance(private, ec.EllipticCurvePrivateKey)
        and isinstance(private.curve, ec.SECP256R1)
        or isinstance(private, rsa.RSAPrivateKey)
        and private.key_size >= 2048
    ):
        raise ValueError("Use an ECDSA P-256 or RSA (at least 2048 bits) server key")
    if private.public_key() != cert.public_key():
        raise ValueError("Certificate and private key do not match")


def make_factory(
    *,
    host: str,
    cert: bytes,
    key: bytes,
    hmac_key: bytes,
    bootstrap: str | None,
    agent: str,
    generation: int,
    router: str | None = None,
    ml_key: str | None = None,
    ssid: bytes | None = None,
    psk: bytes | None = None,
) -> bytes:
    check_identity(host, cert, key)
    if len(hmac_key) != 32 or not 0 <= generation < 2**32:
        raise ValueError("Need a 32-byte HMAC_UP key and a u32 generation")
    if (generation == 0) != (bootstrap is None):
        raise ValueError("Only disabled bootstrap (generation zero) requires an absent token")
    tokens = (agent,) if bootstrap is None else (agent, bootstrap)
    if agent == bootstrap or any(
        not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", token) for token in tokens
    ):
        raise ValueError("Use separate random base64url tokens of at least 32 bytes each")
    if bool(router) == bool(ml_key):
        raise ValueError("Choose exactly one private transport")
    boot_hash = (
        secrets.token_hex(32)
        if bootstrap is None
        else hashlib.sha256(bootstrap.encode()).hexdigest()
    )
    values = [
        ("format", "u32", 1),
        ("host", "string", host),
        ("boot_gen", "u32", generation),
        ("boot_hash", "hex2bin", boot_hash),
        ("agent_hash", "hex2bin", hashlib.sha256(agent.encode()).hexdigest()),
        ("tls_cert", "hex2bin", cert.hex()),
        ("tls_key", "hex2bin", key.hex()),
    ]
    if router:
        address = ipaddress.IPv4Address(router)
        if not any(
            address in ipaddress.ip_network(n)
            for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ):
            raise ValueError("The SNAT router must have an RFC 1918 LAN address")
        values.append(("router", "string", router))
    else:
        if not ml_key or not re.fullmatch(r"tskey-auth-[-_a-zA-Z0-9]{10,240}", ml_key):
            raise ValueError("Invalid MicroLink node auth key")
        values.append(("ml_key", "string", ml_key))
    if ssid is not None or psk is not None:
        if (
            not ssid
            or not psk
            or len(ssid) > 32
            or not 8 <= len(psk) <= 63
            or b"\x00" in ssid + psk
        ):
            raise ValueError("Need a 1–32 byte SSID and 8–63 byte WPA2/WPA3 passphrase")
        values += [("ssid", "hex2bin", ssid.hex()), ("wifi_psk", "hex2bin", psk.hex())]

    with tempfile.TemporaryDirectory(prefix="espkm-factory-") as td:
        root = Path(td)
        (root / "hmac.bin").write_bytes(hmac_key)
        with (root / "factory.csv").open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["key", "type", "encoding", "value"])
            writer.writerow(["provision", "namespace", "", ""])
            for name, encoding, value in values:
                writer.writerow([name, "data", encoding, value])
        # Keep IDF's intermediate key material in the disposable, private directory.
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "esp_idf_nvs_partition_gen",
                "encrypt",
                "--keygen",
                "--key_protect_hmac",
                "--kp_hmac_inputkey",
                "hmac.bin",
                "factory.csv",
                "factory.bin",
                hex(FACTORY_SIZE),
            ],
            cwd=root,
            capture_output=True,
            check=False,
        )
        if proc.returncode:
            raise RuntimeError(
                "NVS generation failed. Use the activated ESP-IDF 5.5.7 environment."
            )
        image = (root / "factory.bin").read_bytes()
        if len(image) != FACTORY_SIZE:
            raise RuntimeError("Unexpected factory partition size")
        return image


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="new private directory outside the repository"
    )
    parser.add_argument("--host", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generation", type=int, help="increase only to issue another enrollment")
    mode.add_argument(
        "--disable-bootstrap",
        action="store_true",
        help="disable enrollment and omit bootstrap.token",
    )
    parser.add_argument("--cert", type=Path, required=True, help="leaf first PEM chain")
    parser.add_argument("--key", type=Path, required=True, help="matching unencrypted PEM file")
    parser.add_argument(
        "--hmac-key", type=Path, required=True, help="existing 32-byte per-device HMAC_UP material"
    )
    parser.add_argument("--ssid-file", type=Path, required=True)
    parser.add_argument("--wifi-password-file", type=Path, required=True)
    parser.add_argument("--bootstrap-file", type=Path, help="reuse current token when renewing TLS")
    parser.add_argument(
        "--agent-file", type=Path, help="reuse current pointer token when renewing TLS"
    )
    transport = parser.add_mutually_exclusive_group(required=True)
    transport.add_argument("--router", help="fixed private source IPv4 of Tailscale subnet router")
    transport.add_argument("--microlink-key-file", type=Path)
    args = parser.parse_args()
    if args.disable_bootstrap and args.bootstrap_file:
        parser.error("--disable-bootstrap cannot be combined with --bootstrap-file")
    if args.generation == 0:
        parser.error("Use --disable-bootstrap to disable enrollment")
    if args.output.resolve().is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("Choose a private directory outside the repository")
    os.umask(0o077)
    bootstrap = None
    if not args.disable_bootstrap:
        bootstrap = (
            args.bootstrap_file.read_text().strip()
            if args.bootstrap_file
            else secrets.token_urlsafe(32)
        )
    agent = args.agent_file.read_text().strip() if args.agent_file else secrets.token_urlsafe(32)
    image = make_factory(
        host=args.host,
        cert=args.cert.read_bytes(),
        key=args.key.read_bytes(),
        hmac_key=args.hmac_key.read_bytes(),
        bootstrap=bootstrap,
        agent=agent,
        generation=0 if args.disable_bootstrap else args.generation,
        router=args.router,
        ml_key=args.microlink_key_file.read_text().strip() if args.microlink_key_file else None,
        ssid=args.ssid_file.read_bytes().rstrip(b"\r\n"),
        psk=args.wifi_password_file.read_bytes().rstrip(b"\r\n"),
    )
    args.output.mkdir(mode=0o700)
    if bootstrap is not None:
        (args.output / "bootstrap.token").write_text(bootstrap + "\n")
    (args.output / "agent.token").write_text(agent + "\n")
    (args.output / "factory.bin").write_bytes(image)
    outputs = (
        "agent.token (bootstrap disabled)"
        if bootstrap is None
        else "agent.token and bootstrap.token"
    )
    print(f"Created encrypted factory.bin and {outputs}. No device was contacted.")


if __name__ == "__main__":
    main()
