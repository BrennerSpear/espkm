"""Private, disposable ESP32-S3 emulation. All inputs are synthetic."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
from pathlib import Path

from authenticator import RP, enc
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
BOARD_READY = "XIAO ESP32S3 octal PSRAM=8388608 LED GPIO21 set=0 ant_switch=-1"
sys.path.insert(0, str(ROOT))
from tools.provision import FACTORY_OFFSET, FACTORY_SIZE, make_factory


def certificate() -> tuple[bytes, bytes]:
    private = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, RP)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(hours=12))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(RP), x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(private, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM), private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def free_ports() -> tuple[int, int]:
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        return a.getsockname()[1], b.getsockname()[1]


class Machine:
    def __init__(self, directory: Path, build: Path):
        config = (build / "sdkconfig").read_text().splitlines()
        if (
            "CONFIG_ESPKM_ANT_SWITCH_GPIO=-1" not in config
            or "CONFIG_ESPKM_LED_GPIO=21" not in config
            or "CONFIG_SPIRAM_MODE_QUAD=y" in config
        ):
            raise ValueError("Wrong XIAO ESP32S3 antenna, LED or PSRAM configuration")
        if not all(
            f"CONFIG_{flag}=y" in config
            for flag in (
                "ESPKM_HID_MOCK",
                "ETH_USE_OPENETH",
                "NVS_ENCRYPTION",
                "IDF_TARGET_ESP32S3",
                "ESPTOOLPY_FLASHSIZE_8MB",
                "ESPTOOLPY_FLASHMODE_DIO",
                "ESPKM_BOARD_XIAO_ESP32S3",
                "ESPKM_LED_ACTIVE_LOW",
                "SPIRAM",
                "SPIRAM_MODE_OCT",
                "SPIRAM_SPEED_80M",
            )
        ):
            raise ValueError("Use the ESP32-S3 QEMU profile")
        self.directory = directory
        self.flash = directory / "flash.bin"
        self.efuse = directory / "efuse.bin"
        self.app = build / "espkm.bin"
        self.qmp = directory / "monitor.sock"
        self.cert, self.key = certificate()
        self.hmac = secrets.token_bytes(32)
        self.agent = secrets.token_urlsafe(32)
        self.bootstrap = secrets.token_urlsafe(32)
        self.generation = 1
        self.process = None
        self.frames = []
        self.lines = []
        self.metrics = {}
        self.secrets = set()
        self.ready = threading.Event()
        self.wake = threading.Event()
        self.committing = threading.Event()
        self.reader = None
        # IDF's QEMU 0.3 image, plus a synthetic MAC and HMAC_UP in KEY0.
        # ESP QEMU stores two 24-byte blocks, then nine 32-byte blocks.
        # This edits an ordinary file only. No serial port or fuse utility is used.
        efuse = bytearray(1024)
        efuse[38] = 0x0C
        efuse[24:30] = bytes.fromhex("020000123456")[::-1]
        efuse[11] = 8  # KEY_PURPOSE_0 (BLK0 bit 88)
        efuse[4] = 1  # RD_DIS.KEY0
        efuse[1] = 1  # WR_DIS.KEY_PURPOSE_0
        efuse[2] = 0x80  # WR_DIS.KEY0
        efuse[112:144] = self.hmac
        self.efuse.write_bytes(efuse)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "esptool",
                "--chip",
                "esp32s3",
                "merge_bin",
                "--output",
                str(self.flash),
                "--fill-flash-size",
                "8MB",
                "@flash_args",
            ],
            cwd=build,
            stdout=subprocess.DEVNULL,
            check=True,
        )
        self.provision()

    def provision(self, router: str = "10.0.2.2"):
        if self.process:
            raise RuntimeError("Cannot reprovision a running VM")
        self.secrets.update((self.agent, self.bootstrap, self.hmac.hex()))
        image = make_factory(
            host=RP,
            cert=self.cert,
            key=self.key,
            hmac_key=self.hmac,
            bootstrap=self.bootstrap if self.generation else None,
            agent=self.agent,
            generation=self.generation,
            router=router,
        )
        assert (
            len(image) == FACTORY_SIZE
            and self.key not in image
            and self.agent.encode() not in image
        )
        with self.flash.open("r+b") as f:
            f.seek(FACTORY_OFFSET)
            f.write(image)

    def reflash_app(self):
        if self.process:
            raise RuntimeError("Stop QEMU before replacing the application")
        offset, length = 0x50000, 0x300000
        binary = self.app.read_bytes()
        assert len(binary) < length
        with self.flash.open("r+b") as f:
            f.seek(offset)
            f.write(binary.ljust(length, b"\xff"))

    def guard(self, phone, text):
        self.secrets.add(text.decode())
        for value in (phone.vault_key, phone.prf):
            self.secrets.update((value.hex(), enc(value)))

    def reset(self):
        # QMP uses a socket inside the private fixture directory, never a TCP listener.
        start = len(self.lines)
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(5)
            sock.connect(str(self.qmp))
            with sock.makefile("rwb", buffering=0) as channel:
                assert "QMP" in json.loads(channel.readline())
                self.ready.clear()
                self.wake.clear()
                self.frames.clear()
                for command in ("qmp_capabilities", "system_reset"):
                    channel.write(json.dumps({"execute": command}).encode() + b"\n")
                    while "event" in (reply := json.loads(channel.readline())):
                        continue
                    assert "return" in reply, reply
        assert self.ready.wait(25) and self.process.poll() is None
        assert any(BOARD_READY in line for line in self.lines[start:])
        assert any("ESPKM ready" in line for line in self.lines[start:])

    def _uart(self):
        for data in self.process.stdout:
            line = data.decode(errors="replace").strip()
            self.lines.append(line)
            if os.environ.get("ESPKM_TEST_UART"):
                print(line, flush=True)
            if "ESPKM_HID " in line:
                frame = json.loads(line.split("ESPKM_HID ", 1)[1])
                self.frames.append(frame)
                if frame["hex"] == "0200000000000000":
                    self.wake.set()
            if "ESPKM_HEAP " in line:
                path, *values = line.split("ESPKM_HEAP ")[1].split()
                self.metrics[path].put({k: int(v) for k, v in (item.split("=") for item in values)})
            if "ESPKM ready" in line:
                self.ready.set()
            if "ESPKM_ENROLL_COMMIT" in line:
                self.committing.set()
            if "abort() was called" in line or "Guru Meditation" in line or "Rebooting..." in line:
                self.ready.set()
        self.ready.set()  # A process that exits before readiness failed to boot.

    def __enter__(self):
        self.human_port, self.agent_port = free_ports()
        self.frames.clear()
        self.lines.clear()
        self.metrics = {"/api/status": queue.Queue(), "/health": queue.Queue()}
        self.qmp.unlink(missing_ok=True)
        self.ready.clear()
        self.wake.clear()
        self.committing.clear()
        self.process = subprocess.Popen(
            [
                "qemu-system-xtensa",
                "-M",
                "esp32s3",
                "-m",
                "8M",
                "-nographic",
                "-monitor",
                "none",
                "-qmp",
                "unix:monitor.sock,server=on,wait=off",
                "-global",
                "driver=ssi_psram,property=is_octal,value=true",
                "-serial",
                "stdio",
                "-drive",
                f"file={self.flash},if=mtd,format=raw",
                "-drive",
                f"file={self.efuse},if=none,format=raw,id=efuse",
                "-global",
                "driver=nvram.esp32s3.efuse,property=drive,value=efuse",
                "-nic",
                (
                    "user,model=open_eth,restrict=on,"
                    f"hostfwd=tcp:127.0.0.1:{self.human_port}-:443,"
                    f"hostfwd=tcp:127.0.0.1:{self.agent_port}-:8443"
                ),
            ],
            cwd=self.directory,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        self.reader = threading.Thread(target=self._uart, daemon=True)
        self.reader.start()
        if (
            not self.ready.wait(25)
            or not any(BOARD_READY in s for s in self.lines)
            or not any("ESPKM ready" in s for s in self.lines)
        ):
            self.__exit__(None, None, None)
            raise RuntimeError("QEMU did not boot:\n" + "\n".join(self.lines[-30:]))
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.reader.join(timeout=3)
        self.process.stdout.close()
        self.process.stdin.close()
        self.process = None
        trace = "\n".join(line for line in self.lines if "ESPKM_HID " not in line)
        if any(secret in trace for secret in self.secrets):
            raise AssertionError("A synthetic secret appeared in a non-HID UART message")
