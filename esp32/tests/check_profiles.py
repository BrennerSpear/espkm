"""Inspect the actual linked Xtensa artifacts and the effective sdkconfigs."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parents[1]
NM = "xtensa-esp32s3-elf-nm"
sys.path.insert(0, str(Path(os.environ["IDF_PATH"]) / "components/partition_table"))
sys.path.insert(0, str(ROOT))
from gen_esp32part import PartitionTable
from tools.provision import FACTORY_OFFSET, FACTORY_SIZE, RUNTIME_OFFSET, RUNTIME_SIZE


def symbols(path: Path, *flags: str) -> set[str]:
    lines = subprocess.check_output([NM, *flags, str(path)], text=True).splitlines()
    return {line.split()[-1] for line in lines if line.strip()}


def check_usb(image: bytes, mock: bool):
    # The Seeed board SKU is unrelated to the USB identity. Check the
    # actual TinyUSB device and configuration bytes that a Mac will receive.
    device = bytes.fromhex("12 01 00 02 00 00 00 40 3a 30 08 40 00 01 01 02 03 01")
    composite = bytes.fromhex(
        "09 02 3b 00 02 01 00 a0 fa "  # Two interfaces, remote wake, 500 mA
        "09 04 00 00 01 03 01 01 04 "  # Interface 0, boot keyboard
        "09 21 11 01 00 01 22 3f 00 "  # 63-byte report descriptor
        "07 05 81 03 08 00 05 "  # Interrupt IN 1, 8-byte packets, 5 ms
        "09 04 01 00 01 03 00 00 05 "  # Interface 1, non-boot absolute pointer
        "09 21 11 01 00 01 22 3a 00 "  # 58-byte report descriptor
        "07 05 82 03 08 00 05"  # Interrupt IN 2, 8-byte packets, 5 ms
    )
    assert (device in image) != mock, "Unexpected USB device descriptor (VID:PID 303a:4008)"
    assert (composite in image) != mock, "Unexpected composite HID configuration"


def check_board_guards(build: Path):
    """Deliberately incompatible variants must fail in the firmware header itself."""
    variants = {
        "ESPTOOLPY_FLASHMODE_QIO": (0, "QIO flash"),
        "ESPTOOLPY_FLASHSIZE_8MB": (0, "QIO flash"),
        "SPIRAM_MODE_OCT": (0, "octal PSRAM"),
        "SPIRAM_MODE_QUAD": (1, "octal PSRAM"),
        "SPIRAM_SPEED_80M": (0, "octal PSRAM"),
        "ESPKM_ANT_SWITCH_GPIO": (38, "no antenna switch"),
        "ESPKM_LED_GPIO": (38, "active-low user LED on GPIO21"),
        "ESPKM_LED_ACTIVE_LOW": (0, "active-low user LED on GPIO21"),
        "ESPKM_USB_DP_GPIO": (21, "internal PHY"),
        "ESPKM_AGENT_PORT": (443, "distinct TLS ports"),
        "USJ_ENABLE_USB_SERIAL_JTAG": (1, "USB Serial/JTAG peripheral"),
        "ESPKM_HID_MOCK": (1, "exclusive to the QEMU"),
    }
    with tempfile.TemporaryDirectory(prefix="espkm-config-test-") as td:
        header = Path(td) / "sdkconfig.h"
        original = (build / "config/sdkconfig.h").read_text()
        command = ["xtensa-esp32s3-elf-gcc", "-E", "-I", td, "-I", str(ROOT / "main"), "-"]
        header.write_text(original)
        source = '#include "board_config.h"\n'
        subprocess.run(command, input=source, text=True, check=True, stdout=subprocess.DEVNULL)
        for name, (value, message) in variants.items():
            header.write_text(original + f"\n#undef CONFIG_{name}\n#define CONFIG_{name} {value}\n")
            result = subprocess.run(
                command, input=source, text=True, capture_output=True, check=False
            )
            assert result.returncode and message in result.stderr, (name, result.stderr)
    print(f"PASS firmware guards reject {len(variants)} incompatible hardware configurations")


def check_offline_signing(build: Path):
    """Sign disposable copies only, using a temporary key that is never deployed."""
    with tempfile.TemporaryDirectory(prefix="espkm-signature-test-") as td:
        root = Path(td)
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        (root / "test.pem").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        (root / "public.pem").write_bytes(
            key.public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        cmd = [sys.executable, "-m", "espsecure"]
        for source, limit in [
            (build / "bootloader/bootloader.bin", 0x10000),
            (build / "espkm.bin", 0x300000),
        ]:
            dest = root / source.name
            subprocess.run(
                [
                    *cmd,
                    "sign_data",
                    "--version",
                    "2",
                    "--keyfile",
                    "test.pem",
                    "--output",
                    str(dest),
                    str(source),
                ],
                cwd=root,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            assert dest.stat().st_size == source.stat().st_size + 4096 <= limit
            subprocess.run(
                [*cmd, "verify_signature", "--version", "2", "--keyfile", "public.pem", str(dest)],
                cwd=root,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            print(
                f"PASS disposable RSA-3072 signature on {source.name} ({dest.stat().st_size:,} bytes)"
            )


def check(profile: str):
    build = ROOT / f"build-{profile}"
    table = PartitionTable.from_binary((build / "partition_table/partition-table.bin").read_bytes())
    table.verify_size_fits(8 * 1024 * 1024)
    parts = {entry.name: entry for entry in table}
    for name, offset, size, readonly in [
        ("provision", FACTORY_OFFSET, FACTORY_SIZE, True),
        ("nvs", RUNTIME_OFFSET, RUNTIME_SIZE, False),
        ("app", 0x50000, 0x300000, False),
    ]:
        part = parts[name]
        assert (part.offset, part.size, part.readonly) == (offset, size, readonly)
        if name != "app":
            assert not part.encrypted, "NVS uses its own XTS scheme"
    mock = profile == "qemu"
    native = profile == "microlink"
    config = dict(
        line.removeprefix("CONFIG_").split("=", 1)
        for line in (build / "sdkconfig").read_text().splitlines()
        if line.startswith("CONFIG_")
    )

    def require(**values):
        for option, value in values.items():
            actual = config.get(option, "n")
            if actual != str(value):
                raise AssertionError(f"{profile}: expected CONFIG_{option}={value}, got {actual}")

    require(
        IDF_TARGET_ESP32S3="y",
        ESPKM_BOARD_XIAO_ESP32S3="y",
        ESPKM_ANT_SWITCH_GPIO=-1,
        ESPTOOLPY_FLASHSIZE_8MB="y",
        SPIRAM="y",
        SPIRAM_MODE_QUAD="n",
        SPIRAM_MODE_OCT="y",
        SPIRAM_SPEED_80M="y",
        ESPKM_LED_GPIO=21,
        ESPKM_LED_ACTIVE_LOW="y",
        ESPKM_USB_DM_GPIO=19,
        ESPKM_USB_DP_GPIO=20,
        ESPKM_HUMAN_PORT=443,
        ESPKM_AGENT_PORT=8443,
        NVS_ENCRYPTION="y",
        NVS_SEC_KEY_PROTECT_USING_HMAC="y",
        NVS_SEC_HMAC_EFUSE_KEY_ID=0,
        ESPTOOLPY_FLASHFREQ_80M="y",
        FREERTOS_HZ=1000,
        PARTITION_TABLE_OFFSET="0x10000",
        ESPKM_TAILSCALE_MICROLINK="y" if native else "n",
    )
    if mock:
        require(
            ESPKM_HID_MOCK="y",
            ETH_USE_OPENETH="y",
            ESP_CONSOLE_UART_DEFAULT="y",
            ESPTOOLPY_FLASHMODE_DIO="y",
        )
    else:
        require(
            ESPKM_HID_MOCK="n",
            ETH_USE_OPENETH="n",
            ESP_CONSOLE_NONE="y",
            ESP_CONSOLE_SECONDARY_NONE="y",
            ESP_CONSOLE_USB_SERIAL_JTAG_ENABLED="n",
            ESP_CONSOLE_USB_CDC="n",
            USJ_ENABLE_USB_SERIAL_JTAG="n",
            ESP_DEBUG_OCDAWARE="n",
            ESP_SYSTEM_GDBSTUB_RUNTIME="n",
            ESP_SYSTEM_PANIC_GDBSTUB="n",
            ESP_TASK_WDT_PANIC="y",
            ESP_INT_WDT="y",
            ESP_SYSTEM_MEMPROT_FEATURE_LOCK="y",
            EFUSE_VIRTUAL="n",
            TINYUSB_HID_COUNT=2,
            TINYUSB_DEBUG_LEVEL=0,
            TINYUSB_CDC_ENABLED="n",
            TINYUSB_MSC_ENABLED="n",
            ESP_COREDUMP_ENABLE_TO_NONE="y",
            ESP_SYSTEM_PANIC_SILENT_REBOOT="y",
            LOG_MAXIMUM_LEVEL=0,
            BOOTLOADER_LOG_LEVEL_NONE="y",
            ESPTOOLPY_FLASHMODE_QIO="y",
        )
    if native:
        require(
            ML_TAILSCALE_AUTH_KEY='""',
            ML_DERP_VERIFY_CERT="y",
            ML_CTRL_TLS="y",
            ML_CTRL_TLS_VERIFY_CERT="y",
            ML_PACKET_FILTER_ENFORCE="y",
            ML_ENABLE_CONFIG_HTTPD="n",
            ML_SUBNET_ROUTER="n",
            ML_MAX_PEERS=16,
            ML_H2_BUFFER_SIZE_KB=512,
            ML_JSON_BUFFER_SIZE_KB=512,
            MBEDTLS_EXTERNAL_MEM_ALLOC="y",
        )
    if profile == "secure":
        require(
            SECURE_BOOT="y",
            SECURE_BOOT_V2_ENABLED="y",
            SECURE_SIGNED_APPS_RSA_SCHEME="y",
            SECURE_BOOT_INSECURE="n",
            SECURE_BOOT_BUILD_SIGNED_BINARIES="n",
            SECURE_FLASH_ENC_ENABLED="y",
            SECURE_FLASH_ENCRYPTION_MODE_RELEASE="y",
            SECURE_ENABLE_SECURE_ROM_DL_MODE="y",
            SECURE_BOOT_ALLOW_JTAG="n",
        )
        check_offline_signing(build)
    else:
        require(SECURE_BOOT="n", SECURE_FLASH_ENC_ENABLED="n")

    image = (build / "espkm.bin").read_bytes()
    check_usb(image, mock)
    assert (ROOT / "main/static/index.html").read_bytes() in image, "Stale embedded phone UI"
    for domain in (b"espkm/runtime-nvs-xts/v1", b"espkm/challenge-rotation", b"ZXNwa20"):
        assert domain in image, f"{profile} missing {domain!r}"
    assert (b"ESPKM_HID " in image) == mock
    assert (b"ESPKM_HEAP " in image) == mock
    assert (b"ESPKM_ENROLL_COMMIT" in image) == mock
    assert (b"ESPKM ready internal=" in image) == mock
    assert (b"XIAO ESP32S3 octal PSRAM=" in image) == mock
    # Mbed TLS's PEM parser links the delimiters themselves as string literals.
    assert not re.search(rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----\s+[A-Za-z0-9+/]{24}", image)
    assert b"espkm.test" not in image
    assert len(image) <= 0x300000
    linked = symbols(build / "espkm.elf", "--defined-only")
    assert {"espkm_tcp_input", "pk_open", "pk_verify", "pk_register", "vault_advance"} <= linked
    assert ("esp_eth_mac_new_openeth" in linked) == mock
    assert ("esp_wifi_init" in linked) != mock
    assert ("tud_hid_n_report" in linked) != mock
    assert ("microlink_start" in linked) == native
    assert "pk_seal" not in linked

    # Startup should drive only the discrete LED. The XIAO has no RF switch.
    objects = build / "esp-idf/main/CMakeFiles/__idf_main.dir"
    startup = symbols(objects / "main.c.obj", "-u")
    assert "esp_psram_get_size" in startup
    assert {name for name in startup if name.startswith("gpio_")} == {
        "gpio_set_direction",
        "gpio_set_level",
    }

    # This catches accidental cross-listener references in the pointer API.
    # The tasks still share one address space on the microcontroller.
    agent = objects / "agent.c.obj"
    imports = symbols(agent, "-u")
    assert {"pk_token_matches", "pointer_click", "mac_state_set"} <= imports
    prohibited = ("pk_", "vault_", "nvs_", "keyboard_", "tud_", "hid_", "human_", "provision_")
    unexpected = {
        name for name in imports if name.startswith(prohibited) and name != "pk_token_matches"
    }
    assert not unexpected, f"{profile} agent imports {unexpected}"
    print(f"PASS {profile} {len(image):,} bytes, board, NVS, USB, transport and agent imports")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--microlink", action="store_true", help="also require a native MicroLink build"
    )
    parser.add_argument(
        "--secure", action="store_true", help="test an unsigned offline-signing build"
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Python assertions must be enabled")
    check("prod")
    check_board_guards(ROOT / "build-prod")
    check("qemu")
    if args.microlink:
        check("microlink")
    if args.secure:
        check("secure")


if __name__ == "__main__":
    main()
