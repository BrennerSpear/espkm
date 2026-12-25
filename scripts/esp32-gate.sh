#!/bin/bash
# Gate runner for docs/esp32-pipeline.md. Read that document first.
#
# Runs the automatable gates and writes evidence outside the repository.
# It never flashes a device, never burns an eFuse and never prints a secret.
# Anything it cannot check is reported as TODO, which counts as red.
set -uo pipefail

usage() {
    cat >&2 <<'USAGE'
usage: scripts/esp32-gate.sh <p0|p1|p2|p3|p4|all> [--require-measured]

  ESPKM_GATE_OUT   evidence directory          (default: $TMPDIR/espkm-gates)
  ESPKM_RP_HOST    optional; if set it must equal firmware.rp_host in the board spec (P0-09)
  ESPKM_PYTHON     host interpreter with jsonschema (default: python3 on PATH)
  ESPKM_IDF_ENV    script that enters ESP-IDF  (default: ~/esp/use-idf.sh)
  ESPKM_P1_CMD     pytest command replacing the default host run (must accept --junitxml)
                  default: unittest on esp32/tests/test_host.py and test_provision.py
  ESPKM_P3_CMD     pytest command replacing the default QEMU run (must accept --junitxml)
                  default: esp32/tests/e2e_qemu.py --stress
  ESPKM_P4_VERIFY  optional command that regenerates the case verification before it is read
  ESPKM_P4_VERIFICATION  verification file    (default: case-esp32/verification.json)
  ESPKM_P4_GATES   per-gate file, used instead when present (default: case-esp32/gates.json)
USAGE
    exit 2
}

[[ $# -ge 1 ]] || usage
phase=$1
shift
require_measured=0
for arg in "$@"; do
    case $arg in
        --require-measured) require_measured=1 ;;
        *) usage ;;
    esac
done

ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT=${ESPKM_GATE_OUT:-${TMPDIR:-/tmp}/espkm-gates}
IDF_ENV=${ESPKM_IDF_ENV:-$HOME/esp/use-idf.sh}
DOC=$ROOT/docs/esp32-pipeline.md
mkdir -p "$OUT"
chmod 700 "$OUT"
OUT=$(cd "$OUT" && pwd -P)
case $OUT/ in
    "$ROOT"/*) echo "ESPKM_GATE_OUT must be outside the repository" >&2; exit 2 ;;
    *[[:space:]]*) echo "ESPKM_GATE_OUT must not contain whitespace" >&2; exit 2 ;;
esac
LIB=$OUT/gatelib.py
# Resolved before ESP-IDF's environment replaces python3 on PATH.
HOST_PYTHON=${ESPKM_PYTHON:-$(command -v python3)}
[[ -n $HOST_PYTHON && -x $HOST_PYTHON ]] || { echo "no python3 found (set ESPKM_PYTHON)" >&2; exit 2; }
RESULTS=$OUT/results.tsv

# ---------------------------------------------------------------- python side

cat > "$LIB" <<'PY'
"""Checks for scripts/esp32-gate.sh. Prints one `ID<TAB>STATUS<TAB>detail` line per check."""
import csv
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def emit(gate, ok, detail=""):
    status = ok if isinstance(ok, str) else ("PASS" if ok else "FAIL")
    print(f"{gate}\t{status}\t{detail}")


def load_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def merge(base, over):
    out = dict(base)
    for key, value in over.items():
        out[key] = merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def parse_size(text):
    text = str(text).strip()
    for suffix, scale in (("K", 1024), ("M", 1024 * 1024)):
        if text.upper().endswith(suffix):
            return int(text[:-1], 0) * scale
    return int(text, 0)


def partitions(path):
    rows = []
    for row in csv.reader(line for line in Path(path).read_text().splitlines() if line.strip() and not line.lstrip().startswith("#")):
        row = [cell.strip() for cell in row] + [""] * 6
        rows.append({"name": row[0], "type": row[1], "subtype": row[2], "offset": parse_size(row[3]), "size": parse_size(row[4]), "flags": row[5]})
    return rows


# ---- P0

def p0(root, doc, sdkconfig, rp_host, require_measured, out):
    root = Path(root)
    text = Path(doc).read_text()
    match = re.search(r"<!-- board-spec-schema:begin -->\s*```json\n(.*?)\n```\s*<!-- board-spec-schema:end -->", text, re.S)
    schema = json.loads(match.group(1)) if match else None
    spec = load_json(root / "case-esp32/board_spec.json")
    presets = load_json(root / "case-esp32/board_presets.json")
    if not (schema and spec is not None and presets is not None):
        emit("P0-01", False, "schema block, board_spec.json or board_presets.json unreadable")
        return
    preset = presets.get(spec.get("preset"), {})
    resolved = merge(preset, spec.get("board_overrides") or {})
    for key in ("identity", "firmware", "lock"):
        if key in spec:
            resolved[key] = spec[key]
    resolved.setdefault("schema_version", spec.get("schema_version"))
    Path(out, "resolved_board_spec.json").write_text(json.dumps(resolved, indent=2, sort_keys=True) + "\n")

    try:
        import jsonschema
    except ImportError:
        emit("P0-01", False, "python module jsonschema is not installed (set ESPKM_PYTHON to an interpreter that has it)")
    else:
        errors = sorted(jsonschema.Draft202012Validator(schema).iter_errors(resolved), key=lambda e: [str(p) for p in e.absolute_path])
        emit("P0-01", not errors, "; ".join(f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}" for e in errors[:8]))

    fw = resolved.get("firmware") or {}
    cfg = load_json(sdkconfig)
    if cfg is None:
        for gate in ("P0-02", "P0-03", "P0-04"):
            emit(gate, False, f"no generated config at {sdkconfig}")
    else:
        emit("P0-02", f"{fw.get('flash_mb')}MB" == cfg.get("ESPTOOLPY_FLASHSIZE"),
             f"spec {fw.get('flash_mb')} MB, build {cfg.get('ESPTOOLPY_FLASHSIZE')}")
        spiram = bool(cfg.get("SPIRAM"))
        octal = spiram and bool(cfg.get("SPIRAM_MODE_OCT"))
        quad = spiram and bool(cfg.get("SPIRAM_MODE_QUAD"))
        psram_ok = ((fw.get("psram_mb") or 0) > 0) == spiram and (fw.get("psram_mode") == "octal") == octal \
            and (fw.get("psram_mode") == "quad") == quad
        emit("P0-03", psram_ok, f"spec {fw.get('psram_mb')} MB {fw.get('psram_mode')}, build SPIRAM={spiram} quad={quad} octal={octal}")
        led = fw.get("led") or {}
        want = led.get("gpio") if led.get("type") == "gpio" else -1
        led_ok = cfg.get("ESPKM_LED_GPIO") == want and want not in (0, 3, 19, 20, 45, 46)
        if led.get("type") == "gpio":
            led_ok = led_ok and bool(cfg.get("ESPKM_LED_ACTIVE_LOW")) == bool(led.get("active_low"))
        emit("P0-04", led_ok, f"spec gpio {want}, build ESPKM_LED_GPIO={cfg.get('ESPKM_LED_GPIO')}")

    try:
        end = max(p["offset"] + p["size"] for p in partitions(root / "esp32/partitions.csv"))
        emit("P0-05", end <= int(fw.get("flash_mb") or 0) * 1024 * 1024, f"table ends at {end:#x}, spec flash {fw.get('flash_mb')} MB")
    except (OSError, ValueError, KeyError):
        emit("P0-05", False, "esp32/partitions.csv unreadable (blank offsets are not supported by this check)")

    usb = resolved.get("usb") or {}
    emit("P0-06", usb.get("connector") == "usb-c" and usb.get("role") == "native-otg", f"{usb.get('connector')} {usb.get('role')}")
    buttons = resolved.get("buttons") or {}
    emit("P0-07", buttons.get("boot") is not None and buttons.get("boot_access") in ("pinhole", "open-case"),
         f"boot_access={buttons.get('boot_access')}")
    declared = "second_port" in usb and "uart0_exposed" in fw
    second = usb.get("second_port") == "uart-bridge" or bool(fw.get("uart0_exposed"))
    emit("P0-08", declared, ("a second console exists: P4-PORT-01 must close it" if second else "no second console")
         if declared else "usb.second_port or firmware.uart0_exposed is not declared")
    host = str(fw.get("rp_host") or "")
    labels = host.split(".")
    host_ok = (len(labels) >= 2 and host == host.lower() and not labels[-1].isdigit() and labels[-1] != "local"
               and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels))
    if host_ok and rp_host and rp_host != host:
        emit("P0-09", False, "ESPKM_RP_HOST differs from firmware.rp_host in the board spec")
    else:
        emit("P0-09", host_ok, "firmware.rp_host is a DNS name" if host_ok else "firmware.rp_host is missing or is not a DNS name")

    identity = resolved.get("identity") or {}
    # Final lock: Seeed Studio XIAO ESP32S3, SKU 113991114 (docs/esp32-pipeline.md section 4).
    antenna = resolved.get("antenna") or {}
    led = fw.get("led") or {}
    locked = {
        "preset": (spec.get("preset"), "xiao-esp32s3"),
        "identity.vendor": (identity.get("vendor"), "Seeed Studio"),
        "identity.model": (identity.get("model"), "XIAO ESP32S3"),
        "identity.sku": (str(identity.get("sku")), "113991114"),
        "identity.module": (identity.get("module"), "ESP32-S3R8"),
        "firmware.flash_mb": (fw.get("flash_mb"), 8),
        "firmware.psram_mb": (fw.get("psram_mb"), 8),
        "firmware.psram_mode": (fw.get("psram_mode"), "octal"),
        "firmware.led.type": (led.get("type"), "gpio"),
        "firmware.led.gpio": (led.get("gpio"), 21),
        "firmware.led.active_low": (led.get("active_low"), True),
        "antenna.type": (antenna.get("type"), "external"),
        "antenna.select_gpio": (antenna.get("select_gpio"), None),
        "buttons.boot_access": (buttons.get("boot_access"), "open-case"),
        "buttons.reset_access": (buttons.get("reset_access"), "open-case"),
    }
    wrong = [f"{name}={have!r} (locked {want!r})" for name, (have, want) in locked.items() if have != want]
    emit("P0-10", not wrong, "; ".join(wrong) if wrong else "xiao-esp32s3, SKU 113991114")
    # A board with no RF switch must leave the switch option at -1; one with a switch must name the same pin.
    switch = antenna.get("select_gpio")
    built = (cfg or {}).get("ESPKM_ANT_SWITCH_GPIO")
    emit("P0-13", built == (switch if switch is not None else -1),
         f"spec antenna.select_gpio={switch}, build ESPKM_ANT_SWITCH_GPIO={built}")

    status = (resolved.get("lock") or {}).get("status")
    pcb = resolved.get("pcb") or {}
    # Seeed XIAO ESP32S3 datasheet, Nov 2026, section 7.5; calipers replace these once the board arrives.
    datasheet = (("pcb.length", pcb.get("length"), 21.0, 0.1), ("pcb.width", pcb.get("width"), 17.8, 0.1),
                 ("usb.width", usb.get("width"), 8.98, 0.1), ("usb.overhang", usb.get("overhang"), 1.80, 0.10))
    overrides = spec.get("board_overrides") or {}
    off, unsupported = [], []
    for name, value, nominal, tol in datasheet:
        if isinstance(value, (int, float)) and abs(value - nominal) <= tol + 1e-9:
            continue
        off.append(f"{name}={value} (datasheet {nominal}±{tol})")
        group, field = name.split(".")
        if field not in (overrides.get(group) or {}):
            unsupported.append(name)
    if off and not unsupported and status == "measured":
        emit("P0-11", "PASS", "superseded by measured overrides: " + "; ".join(off))
    else:
        emit("P0-11", not off, "; ".join(off))
    if require_measured == "1":
        emit("P0-12", status == "measured", f"lock.status={status}")


# ---- P2 configuration

TRUE, FALSE = "true", "false"
COMMON = [
    ("P2-CFG-01", "IDF_TARGET", "esp32s3"),
    ("P2-CFG-02", "ESPKM_HID_MOCK", FALSE), ("P2-CFG-02", "ETH_USE_OPENETH", FALSE),
    ("P2-CFG-03", "ESP_CONSOLE_NONE", TRUE), ("P2-CFG-03", "ESP_CONSOLE_SECONDARY_NONE", TRUE),
    ("P2-CFG-04", "ESP_CONSOLE_USB_SERIAL_JTAG", FALSE), ("P2-CFG-04", "ESP_CONSOLE_USB_CDC", FALSE),
    ("P2-CFG-05", "TINYUSB_HID_COUNT", 2),
    ("P2-CFG-06", "TINYUSB_CDC_ENABLED", FALSE), ("P2-CFG-06", "TINYUSB_MSC_ENABLED", FALSE),
    ("P2-CFG-07", "LOG_DEFAULT_LEVEL_NONE", TRUE), ("P2-CFG-07", "BOOTLOADER_LOG_LEVEL_NONE", TRUE),
    ("P2-CFG-08", "ESP_COREDUMP_ENABLE_TO_NONE", TRUE),
    ("P2-CFG-09", "ESP_SYSTEM_PANIC_GDBSTUB", FALSE), ("P2-CFG-09", "ESP_DEBUG_OCDAWARE", FALSE),
    ("P2-CFG-10", "ESP_TASK_WDT_EN", TRUE), ("P2-CFG-10", "ESP_TASK_WDT_PANIC", TRUE), ("P2-CFG-10", "ESP_INT_WDT", TRUE),
    ("P2-CFG-10", "ESP_SYSTEM_PANIC_PRINT_HALT", FALSE),
    ("P2-CFG-11", "NVS_ENCRYPTION", TRUE), ("P2-CFG-11", "NVS_SEC_KEY_PROTECT_USING_HMAC", TRUE),
    ("P2-CFG-14", "ESP_SYSTEM_MEMPROT_FEATURE", TRUE), ("P2-CFG-14", "ESP_SYSTEM_MEMPROT_FEATURE_LOCK", TRUE),
    ("P2-CFG-15", "EFUSE_VIRTUAL", FALSE),
    ("P2-CFG-16", "MBEDTLS_ECDSA_C", TRUE), ("P2-CFG-16", "MBEDTLS_ECP_DP_SECP256R1_ENABLED", TRUE), ("P2-CFG-16", "MBEDTLS_GCM_C", TRUE),
    ("P2-CFG-17", "MBEDTLS_DYNAMIC_FREE_CONFIG_DATA", FALSE),
]
SECURE = [
    ("P2-SEC-01", "SECURE_BOOT", TRUE), ("P2-SEC-01", "SECURE_BOOT_V2_ENABLED", TRUE), ("P2-SEC-01", "SECURE_SIGNED_APPS_RSA_SCHEME", TRUE),
    ("P2-SEC-02", "SECURE_BOOT_INSECURE", FALSE), ("P2-SEC-02", "SECURE_BOOT_ALLOW_JTAG", FALSE),
    ("P2-SEC-02", "SECURE_BOOT_V2_ALLOW_EFUSE_RD_DIS", FALSE),
    ("P2-SEC-03", "SECURE_FLASH_ENC_ENABLED", TRUE), ("P2-SEC-03", "SECURE_FLASH_ENCRYPTION_MODE_RELEASE", TRUE),
    ("P2-SEC-04", "SECURE_FLASH_UART_BOOTLOADER_ALLOW_ENC", FALSE), ("P2-SEC-04", "SECURE_FLASH_UART_BOOTLOADER_ALLOW_CACHE", FALSE),
    ("P2-SEC-04", "SECURE_INSECURE_ALLOW_DL_MODE", FALSE),
]
QEMU = [("P2-CFG-20", "ESPKM_HID_MOCK", TRUE), ("P2-CFG-20", "ETH_USE_OPENETH", TRUE), ("P2-CFG-20", "ESP_CONSOLE_UART_DEFAULT", TRUE)]


def holds(cfg, key, want):
    # A symbol whose dependencies are unmet is absent from sdkconfig.json: absent means "not set".
    have = cfg.get(key)
    if want == TRUE:
        return have is True
    if want == FALSE:
        return have in (False, None)
    return have == want


def table(cfg, rows, profile):
    grouped = {}
    for gate, key, want in rows:
        grouped.setdefault(gate, []).append((key, want))
    for gate, checks in grouped.items():
        bad = [f"{key}={cfg.get(key)!r} (want {want})" for key, want in checks if not holds(cfg, key, want)]
        emit(f"{gate}[{profile}]", not bad, "; ".join(bad))


def p2_config(profile, sdkconfig):
    cfg = load_json(sdkconfig)
    if cfg is None:
        emit(f"P2-CFG[{profile}]", False, f"no generated config at {sdkconfig}")
        return
    if profile == "qemu":
        table(cfg, QEMU, profile)
        return
    table(cfg, COMMON, profile)
    key_id = cfg.get("NVS_SEC_HMAC_EFUSE_KEY_ID")
    emit(f"P2-CFG-12[{profile}]", isinstance(key_id, int) and 0 <= key_id <= 5, f"NVS_SEC_HMAC_EFUSE_KEY_ID={key_id}")
    emit(f"P2-CFG-13[{profile}]", cfg.get("COMPILER_STACK_CHECK_MODE_STRONG") is True or cfg.get("COMPILER_STACK_CHECK_MODE_ALL") is True)
    emit(f"P2-CFG-18[{profile}]", int(cfg.get("HTTPD_MAX_REQ_HDR_LEN") or 0) >= 2048, f"HTTPD_MAX_REQ_HDR_LEN={cfg.get('HTTPD_MAX_REQ_HDR_LEN')}")
    emit(f"P2-CFG-19[{profile}]", int(cfg.get("LWIP_MAX_SOCKETS") or 0) >= 14,
         f"LWIP_MAX_SOCKETS={cfg.get('LWIP_MAX_SOCKETS')} (14 covers two servers at the default 4 sockets; raise if max_open_sockets grows)")
    if profile == "secure":
        table(cfg, SECURE, profile)
        modes = [cfg.get("SECURE_ENABLE_SECURE_ROM_DL_MODE") is True, cfg.get("SECURE_DISABLE_ROM_DL_MODE") is True]
        emit("P2-SEC-05[secure]", sum(modes) == 1, f"secure_dl={modes[0]} disabled_dl={modes[1]}")


# ---- P2 sizes

def p2_sizes(profile, build, csv_path, size_json, flash_mb):
    build = Path(build)
    cfg = load_json(build / "config/sdkconfig.json") or {}
    try:
        parts = partitions(csv_path)
    except (OSError, ValueError):
        emit(f"P2-SIZE-05[{profile}]", False, "partition CSV unreadable")
        return
    apps = [p for p in parts if p["type"] == "app"]
    app_bin = build / "espkm.bin"
    if apps and app_bin.exists():
        smallest = min(p["size"] for p in apps)
        used = app_bin.stat().st_size
        emit(f"P2-SIZE-01[{profile}]", used <= 0.85 * smallest, f"{used} of {smallest} bytes ({100 * used / smallest:.1f} %)")
    else:
        emit(f"P2-SIZE-01[{profile}]", False, "espkm.bin or an app partition is missing")
    boot = build / "bootloader/bootloader.bin"
    table_offset = int(cfg.get("PARTITION_TABLE_OFFSET") or 0)
    limit = table_offset - int(cfg.get("BOOTLOADER_OFFSET_IN_FLASH") or 0)  # the S3 bootloader sits at 0x0
    emit(f"P2-SIZE-02[{profile}]", boot.exists() and boot.stat().st_size <= limit,
         f"{boot.stat().st_size if boot.exists() else 'missing'} of {limit} bytes")
    layout = {entry.get("name"): entry for entry in (load_json(size_json) or {}).get("layout", [])}
    diram = layout.get("DIRAM")
    if diram and diram.get("total"):
        emit(f"P2-SIZE-03[{profile}]", diram["used"] <= 0.60 * diram["total"],
             f"DIRAM {diram['used']} of {diram['total']} bytes ({100 * diram['used'] / diram['total']:.1f} %)")
    else:
        emit(f"P2-SIZE-03[{profile}]", False, "no DIRAM entry in the esp_idf_size json2 output")
    iram = layout.get("IRAM")
    emit(f"P2-SIZE-04[{profile}]", "INFO", f"IRAM {iram.get('used')} of {iram.get('total')} bytes" if iram else "no IRAM entry")
    ordered = sorted(parts, key=lambda p: p["offset"])
    overlap = [f"{a['name']}/{b['name']}" for a, b in zip(ordered, ordered[1:]) if a["offset"] + a["size"] > b["offset"]]
    flagged = [p["name"] for p in parts if p["subtype"] == "nvs" and "encrypted" in p["flags"]]
    unaligned = [p["name"] for p in apps if p["offset"] % 0x10000]
    flash = int(flash_mb) * 1024 * 1024
    too_big = "unknown: board spec has no firmware.flash_mb" if not flash else bool(ordered and ordered[-1]["offset"] + ordered[-1]["size"] > flash)
    low = [p["name"] for p in parts if p["offset"] < table_offset + 0x1000]
    emit(f"P2-SIZE-05[{profile}]", not (overlap or flagged or unaligned or too_big or low),
         f"overlap={overlap} nvs_with_encrypted_flag={flagged} unaligned_apps={unaligned} exceeds_flash={too_big} below_table={low}")


# ---- P2 isolation

FORBIDDEN = re.compile(r"^(pk_(?!token_matches$)|vault_|webauthn_|passkey_|keyboard_|kbd_|human_|nvs_|esp_partition_|esp_flash_|spi_flash_|esp_efuse_|tud_hid|tinyusb_)")


def undefined_by_object(nm_text):
    current, table_ = None, {}
    for line in nm_text.splitlines():
        if line.endswith(":") and not line.startswith(" "):
            current = line[:-1]
            table_[current] = []
        elif current and line.split()[:1] == ["U"]:
            table_[current].append(line.split()[1])
    return table_


def p2_isolation(profile, nm_file):
    blocked = ["vault_decrypt", "pk_open", "pk_verify", "pk_token_matches_extra"]
    symbols = blocked + ["memcpy", "pk_token_matches"]
    planted = undefined_by_object("agent.c.obj:\n" + "".join(f"         U {s}\n" for s in symbols))
    emit("P2-ISO-02", [s for s in planted["agent.c.obj"] if FORBIDDEN.match(s)] == blocked,
         "reject vault and pk_ imports except exact pk_token_matches")
    try:
        objects = undefined_by_object(Path(nm_file).read_text())
    except OSError:
        emit(f"P2-ISO-01[{profile}]", False, "nm output missing")
        return
    agents = {name: syms for name, syms in objects.items() if re.match(r"agent.*\.c\.obj$", name)}
    hits = sorted({f"{name}:{sym}" for name, syms in agents.items() for sym in syms if FORBIDDEN.match(sym)})
    nonvacuous = bool(agents) and all(agents.values())
    emit(f"P2-ISO-01[{profile}]", nonvacuous and not hits,
         "; ".join(hits) if hits else (f"{len(agents)} agent object(s) clean" if nonvacuous else "no agent*.c.obj with undefined symbols was found"))
    users = sorted(name for name, syms in objects.items() if any(s.startswith("tud_hid_n_") for s in syms))
    emit(f"P2-ISO-04[{profile}]", len(users) == 1, f"TinyUSB HID callers: {users}")


# ---- required test IDs

REQUIRED = {
    "p1": [f"P1-HID-{n:02d}" for n in range(1, 11)] + [f"P1-CHAL-{n:02d}" for n in range(1, 10)]
    + [f"P1-WA-{n:02d}" for n in range(1, 11)] + [f"P1-VAULT-{n:02d}" for n in range(1, 9)]
    + [f"P1-ARB-{n:02d}" for n in range(1, 6)] + [f"P1-AGT-{n:02d}" for n in range(1, 7)]
    + [f"P1-HTTP-{n:02d}" for n in range(1, 6)],
    "p3": ["P3-BOOT-01", "P3-TLS-01"] + [f"P3-E2E-{n:02d}" for n in range(1, 11)]
    + [f"P3-AGT-{n:02d}" for n in range(1, 4)] + [f"P3-PERSIST-{n:02d}" for n in range(1, 7)] + ["P3-LOG-01", "P3-MEM-01"],
    "p4": [f"P4-SRC-{n:02d}" for n in (1, 2)] + [f"P4-MESH-{n:02d}" for n in range(1, 8)]
    + ["P4-WALL-01", "P4-WALL-02", "P4-OVH-01", "P4-OVH-02"] + [f"P4-FIT-{n:02d}" for n in range(1, 5)]
    + [f"P4-USB-{n:02d}" for n in range(1, 8)] + ["P4-PORT-01", "P4-BTN-01", "P4-LED-01"]
    + [f"P4-ANT-{n:02d}" for n in range(1, 6)] + ["P4-VIS-01", "P4-DOC-01"],
}


def junit(phase, path):
    try:
        cases = list(ET.parse(path).getroot().iter("testcase"))
    except (OSError, ET.ParseError):
        for gate in REQUIRED[phase]:
            emit(gate, False, "no JUnit report")
        return
    for gate in REQUIRED[phase]:
        needle = gate.lower().replace("-", "_")
        mine = [case for case in cases if needle in (case.get("name") or "").lower()]
        bad = [case.get("name") for case in mine if any(case.find(tag) is not None for tag in ("failure", "error", "skipped"))]
        emit(gate, bool(mine) and not bad, f"{len(mine)} test(s)" if mine and not bad else ("failed or skipped: " + ", ".join(bad) if bad else "no test carries this ID"))


def gates_json(phase, path):
    data = load_json(path)
    for gate in REQUIRED[phase]:
        entry = (data or {}).get(gate)
        ok = isinstance(entry, dict) and entry.get("pass") is True
        emit(gate, ok, str(entry.get("detail", "")) if isinstance(entry, dict) else "missing from gates.json")


# ---- bridge to the tests the firmware and case tracks actually ship
#
# These tests do not carry gate IDs yet. A gate whose mapped tests all pass is reported as MAP:
# matched by test name, criterion not audited line by line. MAP is not red and is not PASS.

ALIASES = {
    "p1": {
        "P1-HID-01": ["test_printable_ascii_enter_wake_lock"], "P1-HID-02": ["test_both_usb_descriptors"],
        "P1-HID-03": ["test_printable_ascii_enter_wake_lock"], "P1-HID-04": ["test_invalid_input_before_first_report"],
        "P1-HID-05": ["test_printable_ascii_enter_wake_lock"], "P1-HID-06": ["test_release_after_failed_press"],
        "P1-HID-08": ["test_pointer_coordinates_ties_buttons_and_timing"],
        "P1-HID-09": ["test_pointer_coordinates_ties_buttons_and_timing"],
        "P1-CHAL-01": ["test_fixed_action_bound_challenges"], "P1-CHAL-02": ["test_wire_format_and_expiry"],
        "P1-CHAL-03": ["test_action_origin_mac_and_replay"], "P1-CHAL-04": ["test_fixed_action_bound_challenges"],
        "P1-CHAL-06": ["test_action_origin_mac_and_replay"],
        "P1-CHAL-07": ["test_issuance_is_stateless_and_verified_saturation_cannot_reopen_nonce"],
        "P1-CHAL-08": ["test_issuance_is_stateless_and_verified_saturation_cannot_reopen_nonce"],
        "P1-WA-03": ["test_roundtrip_cose_and_signature", "test_non_es256_or_invalid_points"],
        "P1-WA-04": ["test_attestation_truncation_format_and_id"], "P1-WA-05": ["test_authenticator_flags_rp_and_extensions"],
        "P1-WA-07": ["test_roundtrip_cose_and_signature"], "P1-WA-08": ["test_authenticator_flags_rp_and_extensions"],
        "P1-WA-09": ["test_counter"],
        "P1-VAULT-01": ["test_prf_hkdf_webcrypto_interop", "test_fixed_browser_seal_vector"],
        "P1-VAULT-02": ["test_bad_tag_key_or_aad_wipes_output"],
        "P1-VAULT-03": ["test_seal_and_open_password_limits", "test_invalid_plaintext_after_authenticated_decrypt"],
        "P1-VAULT-04": ["test_bad_tag_key_or_aad_wipes_output"],
        "P1-AGT-04": ["test_pointer_burst_and_refill"], "P1-AGT-06": ["test_badge_expires_and_future_timestamps_fail_closed"],
    },
    # esp32/tests/e2e_qemu.py is one script; its stages are named here for the reader.
    "p3": {gate: ["e2e_qemu"] for gate in (
        "P3-BOOT-01", "P3-TLS-01", "P3-E2E-01", "P3-E2E-02", "P3-E2E-03", "P3-E2E-04", "P3-E2E-05", "P3-E2E-06",
        "P3-E2E-08", "P3-E2E-09", "P3-E2E-10", "P3-AGT-01", "P3-AGT-02", "P3-AGT-03", "P3-PERSIST-01", "P3-PERSIST-03", "P3-PERSIST-06")},
}


def unittest_status(log_path):
    """Parse `python -m unittest -v` output into {test name: ok|bad}, plus bare `name<TAB>ok` lines."""
    status = {}
    try:
        lines = Path(log_path).read_text(errors="replace").splitlines()
    except OSError:
        return status
    for line in lines:
        match = re.match(r"^(test_\w+) \(.*\) \.\.\. (\w+)", line) or re.match(r"^(\w+)\t(\w+)$", line)
        if match:
            status[match.group(1)] = "ok" if match.group(2) == "ok" else "bad"
    return status


def bridged(phase, log_path, junit_path):
    try:
        cases = list(ET.parse(junit_path).getroot().iter("testcase"))
    except (OSError, ET.ParseError):
        cases = []
    seen = unittest_status(log_path)
    for gate in REQUIRED[phase]:
        needle = gate.lower().replace("-", "_")
        tagged = {name: state for name, state in seen.items() if needle in name.lower()}
        for case in cases:
            if needle in (case.get("name") or "").lower():
                bad = any(case.find(tag) is not None for tag in ("failure", "error", "skipped"))
                tagged[case.get("name")] = "bad" if bad else "ok"
        if tagged:
            bad = sorted(name for name, state in tagged.items() if state != "ok")
            emit(gate, not bad, "failed or skipped: " + ", ".join(bad) if bad else f"{len(tagged)} test(s) carry this ID")
            continue
        names = ALIASES.get(phase, {}).get(gate, [])
        if not names:
            emit(gate, "TODO", "no test carries this ID and none is mapped to it")
        elif any(seen.get(name) == "bad" for name in names):
            emit(gate, False, "mapped test failed: " + ", ".join(n for n in names if seen.get(n) == "bad"))
        elif all(seen.get(name) == "ok" for name in names):
            emit(gate, "MAP", "by name: " + ", ".join(names))
        else:
            emit(gate, "TODO", "mapped test did not run: " + ", ".join(n for n in names if n not in seen))


def p4_verification(path, case_dir, spec_path):
    import hashlib
    data = load_json(path)
    done = set()

    def put(gate, ok, detail=""):
        done.add(gate)
        emit(gate, ok, detail)

    if not data or not data.get("meshes"):
        for gate in REQUIRED["p4"]:
            emit(gate, "TODO", f"no verification data at {path}")
        return
    meshes = data["meshes"]
    want_preset = (load_json(spec_path) or {}).get("preset")
    if data.get("preset") != want_preset:
        # Internally consistent meshes for another board prove nothing about this one.
        for gate in REQUIRED["p4"]:
            emit(gate, False if gate.startswith("P4-MESH") else "TODO",
                 f"verification.json describes preset {data.get('preset')!r}, the board spec selects {want_preset!r}")
        return
    stale = [m["file"] for m in meshes
             if not (Path(case_dir) / m["file"]).is_file()
             or hashlib.sha256((Path(case_dir) / m["file"]).read_bytes()).hexdigest() != m.get("sha256")]
    if stale:
        # The numbers describe some other mesh, so none of them may be used.
        for gate in REQUIRED["p4"]:
            emit(gate, False if gate.startswith("P4-MESH") else "TODO", "verification.json does not match the STL bytes: " + ", ".join(stale))
        return
    names = ", ".join(m["file"] for m in meshes)
    put("P4-MESH-01", all(m.get("triangles", 0) > 0 for m in meshes), f"sha256 of {len(meshes)} STL file(s) matches verification.json")
    put("P4-MESH-02", all(m.get("non_manifold_edges") == 0 and m.get("non_manifold_vertices") == 0 for m in meshes), names)
    put("P4-MESH-03", all(m.get("degenerate_faces") == 0 and m.get("volume_mm3", 0) > 0 for m in meshes),
        f"min triangle area {min(m.get('min_area_mm2', 0) for m in meshes)} mm2")
    put("P4-MESH-04", all(m.get("bodies") == 1 for m in meshes))
    put("P4-MESH-05", all(m.get("non_adjacent_intersections") == 0 for m in meshes))
    fit = data.get("fit") or {}
    gap = fit.get("pcb_side_end_and_keeper_gap_mm")
    put("P4-FIT-01", fit.get("pcb_envelope_and_component_keepouts") == "clear" and isinstance(gap, (int, float)) and 0.15 <= gap <= 0.40,
        f"keep-outs {fit.get('pcb_envelope_and_component_keepouts')}, gap {gap} mm (height above tallest part is not reported)")
    sweep = fit.get("plug_sweep_mm_including_gap") or [0, 0]
    put("P4-USB-02", sweep[0] >= 12.85 and sweep[1] >= 7.0, f"plug sweep {sweep[0]} x {sweep[1]} mm")
    access = fit.get("button_access") or {}
    probe = fit.get("probe_diameter_mm")
    sealed = access and all(v == "open-case" for v in access.values()) and probe == 0
    holed = access and isinstance(probe, (int, float)) and 2.0 <= probe <= 3.5
    put("P4-BTN-01", "MAP" if sealed or holed else "TODO",
        f"access {access}, probe {probe} mm; " + ("no button holes reported; clearance above the actuators is not reported"
                                                  if sealed else "axis alignment is not reported"))
    for gate in REQUIRED["p4"]:
        if gate not in done:
            emit(gate, "TODO", "not reported by case-esp32/verification.json")


def coupon(spec, require_measured):
    value = ((load_json(spec) or {}).get("case") or {}).get("coupon_clearance")
    if value is None:
        emit("P4-PRINT-01", "TODO" if require_measured == "1" else "INFO",
             "hardware only: print the tolerance coupon and record case.coupon_clearance before Phase 5")
    else:
        emit("P4-PRINT-01", isinstance(value, (int, float)) and 0.10 <= value <= 0.30, f"case.coupon_clearance={value}")


def flash_mb(resolved):
    print(int(((load_json(resolved) or {}).get("firmware") or {}).get("flash_mb") or 0))


if __name__ == "__main__":
    globals()[sys.argv[1]](*sys.argv[2:])
PY

# ------------------------------------------------------------------ shell side

: > "$RESULTS"

record() { # reads `ID<TAB>STATUS<TAB>detail` lines
    while IFS=$'\t' read -r gate status detail; do
        [[ -n $gate ]] || continue
        printf '%s\t%s\t%s\n' "$gate" "$status" "$detail" >> "$RESULTS"
        printf '  %-5s %-22s %s\n' "$status" "$gate" "$detail"
    done
}

one() { printf '%s\t%s\t%s\n' "$1" "$2" "${3:-}" | record; }

lib() {
    "$HOST_PYTHON" "$LIB" "$@" | record
    local rc=${PIPESTATUS[0]}
    # A crashed check group must not look like "nothing to report".
    [[ $rc -eq 0 ]] || one "LIB-$1" FAIL "gatelib $1 exited $rc; later checks in this group did not run"
}

enter_idf() {
    [[ -n ${IDF_PATH:-} ]] && return 0
    [[ -r $IDF_ENV ]] || return 1
    # shellcheck disable=SC1090
    . "$IDF_ENV" > "$OUT/idf-env.log" 2>&1
}

defaults_for() {
    case $1 in
        qemu) echo "sdkconfig.defaults;sdkconfig.qemu.defaults" ;;
        prod) echo "sdkconfig.defaults;sdkconfig.prod.defaults" ;;
        secure) echo "sdkconfig.defaults;sdkconfig.prod.defaults;sdkconfig.secure.defaults" ;;
    esac
}

# Builds live in the evidence directory so a developer's esp32/build-* tree is never touched.
idf_action() { # profile action
    local build=$OUT/build-$1
    idf.py -C "$ROOT/esp32" -B "$build" -D "SDKCONFIG=$build/sdkconfig" \
        -D "SDKCONFIG_DEFAULTS=$(defaults_for "$1")" "$2" > "$OUT/idf-$1-$2.log" 2>&1
}

run_p0() {
    echo "Phase 0: hardware lock contract"
    mkdir -p "$OUT/p0"
    local config=$OUT/build-prod/config/sdkconfig.json
    # Regenerate every time: a configuration left by an earlier run proves nothing about today's defaults.
    rm -f "$OUT/p0/resolved_board_spec.json" "$config" "$OUT/build-prod/sdkconfig"
    if enter_idf; then
        idf_action prod reconfigure || true
    fi
    lib p0 "$ROOT" "$DOC" "$config" "${ESPKM_RP_HOST:-}" "$require_measured" "$OUT/p0"
}

run_p1() {
    echo "Phase 1: host crypto, HID and protocol"
    mkdir -p "$OUT/p1"
    if (cd "$ROOT" && /usr/bin/python3 mac/test_state_agent.py > "$OUT/p1/mac-state.log" 2>&1); then
        one P1-MAC PASS "Mac state agent tests"
    else
        one P1-MAC FAIL "Mac state agent tests, see $OUT/p1/mac-state.log"
    fi
    : > "$OUT/p1/host.log"
    rm -f "$OUT/p1/junit.xml"
    if [[ -n ${ESPKM_P1_CMD:-} ]]; then
        (cd "$ROOT" && $ESPKM_P1_CMD --junitxml "$OUT/p1/junit.xml" > "$OUT/p1/host.log" 2>&1) \
            || one P1-RUN FAIL "test command exited non-zero, see $OUT/p1/host.log"
    elif enter_idf; then
        # The firmware track's host tests load esp32/build-host/espkm_host.so, so the library is built there.
        if cmake -S "$ROOT/esp32/tests" -B "$ROOT/esp32/build-host" > "$OUT/p1/host-build.log" 2>&1 \
            && cmake --build "$ROOT/esp32/build-host" >> "$OUT/p1/host-build.log" 2>&1 \
            && (cd "$ROOT/esp32/tests" && python3 -m unittest -v test_host test_provision > "$OUT/p1/host.log" 2>&1); then
            one P1-SUITE PASS "esp32/tests/test_host.py and test_provision.py"
        else
            one P1-SUITE FAIL "see $OUT/p1/host-build.log and $OUT/p1/host.log"
        fi
        if command -v node > /dev/null && [[ -f $ROOT/esp32/tests/test_phone.mjs ]]; then
            if (cd "$ROOT/esp32/tests" && node test_phone.mjs > "$OUT/p1/phone-js.log" 2>&1); then
                one P1-PAGE-JS PASS "esp32/tests/test_phone.mjs"
            else
                one P1-PAGE-JS FAIL "see $OUT/p1/phone-js.log"
            fi
        else
            one P1-PAGE-JS TODO "node or esp32/tests/test_phone.mjs is missing"
        fi
    else
        one P1-SUITE FAIL "cannot enter ESP-IDF with $IDF_ENV"
    fi
    lib bridged p1 "$OUT/p1/host.log" "$OUT/p1/junit.xml"
}

run_p2() {
    echo "Phase 2: firmware build and hardening"
    mkdir -p "$OUT/p2"
    if ! enter_idf; then
        one P2-BLD-01 FAIL "cannot enter ESP-IDF with $IDF_ENV"
        return
    fi
    local flash_mb
    flash_mb=$("$HOST_PYTHON" "$LIB" flash_mb "$OUT/p0/resolved_board_spec.json" 2>/dev/null || echo 0)
    local profile build
    for profile in qemu prod secure; do
        build=$OUT/build-$profile
        if [[ $profile == secure && ! -f $ROOT/esp32/sdkconfig.secure.defaults ]]; then
            one "P2-SEC[secure]" TODO "esp32/sdkconfig.secure.defaults does not exist yet"
            continue
        fi
        rm -rf "$build"
        if idf_action "$profile" build; then
            one "P2-BLD-01[$profile]" PASS "clean build"
        else
            one "P2-BLD-01[$profile]" FAIL "see $OUT/idf-$profile-build.log"
            continue
        fi
        if grep -q '"target": *"esp32s3"' "$build/project_description.json" \
            && grep -q '"git_revision": *"v5.5.7"' "$build/project_description.json"; then
            one "P2-BLD-02[$profile]" PASS "esp32s3 on ESP-IDF v5.5.7"
        else
            one "P2-BLD-02[$profile]" FAIL "target is not esp32s3 or ESP-IDF is not the pinned v5.5.7"
        fi
        lib p2_config "$profile" "$build/config/sdkconfig.json"
        [[ $profile == qemu ]] && continue

        # grep reads the file itself: `strings | grep -q` under pipefail reports a match as a failure.
        if LC_ALL=C grep -aq 'ESPKM_HID' "$build/espkm.bin"; then
            one "P2-BLD-04[$profile]" FAIL "mock HID sink text is present in the image"
        else
            one "P2-BLD-04[$profile]" PASS
        fi
        python3 -m esp_idf_size --ng --format json2 "$build/espkm.map" > "$OUT/p2/size-$profile.json" 2> "$OUT/p2/size-$profile.log" || true
        lib p2_sizes "$profile" "$build" "$ROOT/esp32/partitions.csv" "$OUT/p2/size-$profile.json" "$flash_mb"
        xtensa-esp32s3-elf-nm -u "$build/esp-idf/main/libmain.a" > "$OUT/p2/nm-$profile.txt" 2>/dev/null || true
        lib p2_isolation "$profile" "$OUT/p2/nm-$profile.txt"
    done
    if git -C "$ROOT" ls-files --error-unmatch esp32/dependencies.lock > /dev/null 2>&1 \
        && git -C "$ROOT" diff --quiet -- esp32/dependencies.lock; then
        one P2-BLD-03 PASS
    else
        one P2-BLD-03 FAIL "esp32/dependencies.lock is untracked or was changed by the build"
    fi
    local tracked
    tracked=$(git -C "$ROOT" ls-files | grep -Ec '\.(pem|key|token)$|^esp32/.*\.bin$' || true)
    if [[ $tracked -gt 0 ]]; then
        one P2-SEC-07 FAIL "$tracked key, token or firmware image file(s) are tracked in git"
    else
        one P2-SEC-07 PASS
    fi
    one P2-SIZE-06 INFO "runtime heap budget, measured by P3-MEM-01"
    local gate
    one P2-CFG-21 INFO "applies only to a board with an RF switch; the locked board has none (see P0-13)"
    for gate in P2-BLD-05 P2-ISO-03 P2-ISO-05 P2-SEC-06 P2-SEC-08; do
        one "$gate" TODO "not automated by this script yet; see docs/esp32-pipeline.md"
    done
}

run_p3() {
    echo "Phase 3: QEMU end-to-end"
    mkdir -p "$OUT/p3"
    : > "$OUT/p3/status.tsv"
    rm -f "$OUT/p3/junit.xml"
    if [[ -n ${ESPKM_P3_CMD:-} ]]; then
        enter_idf || true
        (cd "$ROOT" && $ESPKM_P3_CMD --junitxml "$OUT/p3/junit.xml" > "$OUT/p3/qemu.log" 2>&1) \
            || one P3-RUN FAIL "test command exited non-zero, see $OUT/p3/qemu.log"
    elif enter_idf; then
        # Always rebuild (incremental): a stale image tests yesterday's firmware.
        idf_action qemu build || one "P2-BLD-01[qemu]" FAIL "see $OUT/idf-qemu-build.log"
        if (cd "$ROOT/esp32/tests" && python3 e2e_qemu.py --build "$OUT/build-qemu" --stress > "$OUT/p3/qemu.log" 2>&1); then
            printf 'e2e_qemu\tok\n' > "$OUT/p3/status.tsv"
            one P3-SUITE PASS "esp32/tests/e2e_qemu.py --stress"
        else
            printf 'e2e_qemu\tbad\n' > "$OUT/p3/status.tsv"
            one P3-SUITE FAIL "see $OUT/p3/qemu.log"
        fi
    else
        one P3-SUITE FAIL "cannot enter ESP-IDF with $IDF_ENV"
    fi
    lib bridged p3 "$OUT/p3/status.tsv" "$OUT/p3/junit.xml"
}

run_p4() {
    echo "Phase 4: case CAD"
    mkdir -p "$OUT/p4"
    # The case track's Blender entry points run on a remote host, so this script only reads what
    # they checked in and ties it to the STL bytes. Set ESPKM_P4_VERIFY to regenerate first.
    if [[ -n ${ESPKM_P4_VERIFY:-} ]]; then
        (cd "$ROOT" && $ESPKM_P4_VERIFY > "$OUT/p4/verify.log" 2>&1) || one P4-VERIFY FAIL "verifier exited non-zero, see $OUT/p4/verify.log"
    fi
    if [[ -f $ROOT/case-esp32/test_case.py ]]; then
        if (cd "$ROOT" && "$HOST_PYTHON" case-esp32/test_case.py > "$OUT/p4/test_case.log" 2>&1); then
            one P4-SUITE PASS "case-esp32/test_case.py"
        else
            one P4-SUITE FAIL "see $OUT/p4/test_case.log"
        fi
    fi
    local gates=${ESPKM_P4_GATES:-$ROOT/case-esp32/gates.json}
    if [[ -f $gates ]]; then
        lib gates_json p4 "$gates"
    else
        lib p4_verification "${ESPKM_P4_VERIFICATION:-$ROOT/case-esp32/verification.json}" "$ROOT/case-esp32" "$ROOT/case-esp32/board_spec.json"
    fi
    lib coupon "$ROOT/case-esp32/board_spec.json" "$require_measured"
}

case $phase in
    p0) run_p0 ;;
    p1) run_p1 ;;
    p2) run_p0 > /dev/null; : > "$RESULTS"; run_p2 ;;
    p3) run_p3 ;;
    p4) run_p4 ;;
    all) run_p0; run_p1; run_p2; run_p3; run_p4 ;;
    *) usage ;;
esac

red=$(awk -F'\t' '$2 == "FAIL" || $2 == "TODO"' "$RESULTS" | wc -l | tr -d ' ')
green=$(awk -F'\t' '$2 == "PASS"' "$RESULTS" | wc -l | tr -d ' ')
mapped=$(awk -F'\t' '$2 == "MAP"' "$RESULTS" | wc -l | tr -d ' ')
echo
echo "$green passed, $mapped mapped by test name (audit pending), $red not passed. Evidence: $OUT"
[[ $red -eq 0 ]]
