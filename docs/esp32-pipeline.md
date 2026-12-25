# PiKM on ESP32-S3: Gate-Checked Build and Verification Pipeline

This document governs the ESP32-S3 port from pre-hardware work through a 10-minute physical bring-up. Each phase ends in a gate. A gate is a list of checks with an ID, a command or procedure, and a pass criterion that leaves no room for judgement. `scripts/esp32-gate.sh` runs the automatable gates and writes evidence.

It was derived from the Pi Zero 2 W version: every commit from `340ef4f` to `88a0069`, `src/pikm/`, `tests/`, `AGENTS.md`, `README.md` and `case/`. Platform facts were checked against the toolchain installed on this machine (ESP-IDF v5.5.7, Espressif QEMU `esp_develop_9.2.2_20260417`, Blender 5.2.2 LTS) and the vendor documents cited inline.

## 1. Gate rules

1. **A missing check fails.** A test that is absent, skipped or deselected counts as a failure. The gate script looks for every required test ID in the JUnit report and fails if one is not there.
2. **Gates read generated artifacts, never intentions.** Configuration is asserted from `build-*/config/sdkconfig.json`, not from `sdkconfig*.defaults`. A misspelt Kconfig line in a defaults file is silently ignored by ESP-IDF, so a defaults file proves nothing.
3. **One build directory and one `SDKCONFIG` per profile.** Defaults only seed a new `sdkconfig`. Reusing a build directory keeps the old profile's settings.
4. **Pinned inputs.** Versions in section 3 are part of the contract. Cite versioned documentation only (`/en/v5.5.7/`); Espressif's `/en/stable/` now serves v6.1.x.
5. **Each claim is labelled by the phase that can prove it.** QEMU cannot prove anything about USB, Wi-Fi, GPIO, watchdogs or real timing. A render cannot close a fit, thermal or RF check. Those are marked **HW-only** and closed in Phase 5.
6. **Secrets never enter a transcript.** No gate prints, logs, or passes in `argv` a bootstrap token, agent token, Wi-Fi password, TLS private key, HMAC key, vault key or password. Test runs use synthetic values only.
7. **One-way steps need a named human approval.** eFuse burns and `erase_flash` are listed in section 9.5 and are never run by a gate script.
8. **Phases are ordered.** Phase N may start early, but its gate cannot be declared passed while an earlier gate is red. Phase 5 additionally requires `lock.status == "measured"` in the board spec.

Gate IDs have the form `P<phase>-<area>-<nn>`. Automated tests carry the ID in the test name, lower-cased with underscores (`P1-HID-03` is `test_p1_hid_03_...`).

```bash
scripts/esp32-gate.sh p0            # board contract (add --require-measured before P5)
scripts/esp32-gate.sh p1            # host crypto, HID and protocol tests
scripts/esp32-gate.sh p2            # firmware builds, budgets, hardening config
scripts/esp32-gate.sh p3            # QEMU end-to-end
scripts/esp32-gate.sh p4            # case CAD
scripts/esp32-gate.sh all           # p0..p4 in order; exits non-zero if any check is not green
```

Evidence lands in `${PIKM_GATE_OUT:-$TMPDIR/pikm-gates}`, outside the repository. The script builds firmware there too (`build-qemu`, `build-prod`, `build-secure`), so it never disturbs a developer's `esp32/build-*` tree. Each check prints one status:

| Status | Meaning | Counts as |
| :-- | :-- | :-- |
| `PASS` | The criterion was checked and holds | Green |
| `FAIL` | The criterion was checked and does not hold | Red |
| `TODO` | Nothing checks this gate yet | Red |
| `MAP` | A test in the firmware or case track passes and is mapped to this gate by name, but its assertions have not been audited against the criterion here | Neither. Reported separately |
| `INFO` | A number recorded for the reader | Not counted |

Rows named `P1-REF`, `P1-SUITE`, `P1-PAGE-JS`, `P3-SUITE` and `P4-SUITE` report whole test suites. A gate is green only when a test carries its ID or the script measures it directly.

## 2. What the Pi Zero 2 W rounds taught us

Each row is a lesson from the Pi history and the gate that carries it forward.

| # | Lesson from the Pi version | Evidence | Carried by |
| :-- | :-- | :-- | :-- |
| L1 | The first design kept a decryption key, a lockout counter and a bounded challenge store on the device. All three were removed: the key moved to the phone (PRF), the lockout was a denial-of-service lever, and the store could be flooded. | `340ef4f` `src/pikey/auth.py`, `vault.py`; replaced in `f443d13` | P1-CHAL, P1-VAULT, P3-E2E-09 |
| L2 | A challenge is `nonce(16) ‖ expiry_u64_be(8) ‖ HMAC-SHA256(key, body ‖ 0x00 ‖ action ‖ 0x00 ‖ origin)[:16]`. The key lives in RAM for one boot. A nonce is recorded as spent only after the signature verifies, so junk traffic stores nothing. | `src/pikm/passkey.py:44-141` | P1-CHAL-01..07 |
| L3 | Actions are bound into the MAC. A `lock` assertion cannot unlock, and a rejected attempt does not burn the challenge for its real action. | `tests/test_web.py:270-296` | P1-CHAL-04, P3-E2E-06 |
| L4 | Apple passkeys return `prf.enabled` on `create()` and the PRF output only on `get()`, so enrollment prompts twice on iOS 18+. `clientExtensionResults` is never sent to the device. | `static/index.html:187,294-307` | P1-VAULT-01, P5-S9 |
| L5 | The sealing key is HKDF-SHA256 over the PRF output (empty salt, info `pikm-vault-v1/aes-256-gcm`), and the credential ID is the AES-GCM AAD, so one passkey cannot open another passkey's ciphertext. | `tests/test_web.py:231-258` | P1-VAULT-01..05 |
| L6 | Synced passkeys report signature counter 0. The counter rule is "reject only when either value is non-zero and the new one did not grow". | `src/pikm/vault.py:258-264` | P1-WA-09 |
| L7 | The bootstrap token is stored as a hash and spent in the same write that stores the credential. A failed ceremony or a failed write leaves the token usable. | `tests/test_web.py:355-401` | P1-VAULT-06, P3-E2E-03 |
| L8 | Error bodies are fixed strings. The framework's default 422 echoed the offending input, which could be a token or a key. | `src/pikm/web.py:105-108` | P1-HTTP-03, P3-LOG-01 |
| L9 | HID typing validates the whole string before the first report, releases keys in a cleanup path with a longer deadline than the press, and never blocks forever on a suspended host. | `src/pikm/hid.py:47-104` | P1-HID-04..07 |
| L10 | The key table is 95 printable ASCII characters on a US ANSI layout. Usage `0x32` is skipped. macOS opens Keyboard Setup Assistant on first enumeration and the answer must be ANSI (US). | `src/pikm/hid.py:19-30`, `AGENTS.md` step 0 | P1-HID-01, P5-S6, P5-X1 |
| L11 | The mouse changed from a relative boot mouse to an absolute pointer (`0..32767`) so that agents can click a screenshot coordinate. Keyboard and pointer are two interfaces with no report IDs. | `f443d13` `scripts/usb-gadget.sh` | P1-HID-02, P1-HID-08, P5-S5 |
| L12 | A generic "send key" endpoint and special keys were removed. A passkey may sign exactly two things: unlock and lock. | `6997bef` | P2-ISO-03, P3-E2E-07 |
| L13 | The click lane yields during an unlock: inhibit is set before the first key report for `max(5.0, 2.0 + 0.06·len)` seconds, typing starts after a 0.15 s settle, and a click in that window gets `423`. On the Pi the two lanes do not share a lock, so a double click (0.22 s) can overlap the wake tap. | `src/pikm/web.py:33-34,202-214` | P1-ARB-01..05, P3-E2E-08 |
| L14 | The human and agent lanes were separated by Unix users, device cgroups and import-boundary tests. None of that exists on a microcontroller. | `systemd/*.service`, `tests/test_isolation.py` | P2-ISO-01..04, section 10 |
| L15 | The agent lane rejects any request that carries an `Origin` header, compares a SHA-256 of the bearer token in constant time, and rate-limits with a bucket of 8 refilled at 4 per second. | `src/pikm/agent.py:39-63,88-96` | P1-AGT-01..06 |
| L16 | Plaintext tokens never cross the agent transcript. The copy command was rewritten after it truncated the existing token to zero bytes on an SSH failure. Reinstalling must not reissue or wipe credentials. | `c936b40` `AGENTS.md` step 5, `install.sh:57-69` | P5-S8, P5-PRE-05, P3-PERSIST-03 |
| L17 | Renaming the Tailscale host changed the WebAuthn RP ID and invalidated every passkey. | `ef7569d` README gotchas | P0-09, P5-PRE-03 |
| L18 | Setup failures were physical: the power-only port, a charge-only cable, a locked Mac refusing a new accessory, a config key that looked set but applied to another board (`[cm5]`), and a hang that needed a human to unplug the cable because Apple Silicon cannot cycle VBUS in software. | `ef7569d`, `b41fbac`, `install.sh:12-19` | P5-S1, P5-S5, section 9.4 |
| L19 | Flashing the wrong disk is unrecoverable. The target was changed from "the card" to "explicitly confirm the exact `/dev/diskN`". | `c936b40` | P5-S2 |
| L20 | The case shipped as three STLs with no source, was never printed, and its README states a `10 × 5.4 mm` plug clearance that exists in no mesh (the real opening is `13.0 × 9.8 mm`). The fit ribs have 0.05 mm of interference, below FDM tolerance. The cable route exists only as a render. | `910274b`, `1ed7f73`, `88a0069`; mesh measurements | P4-SRC-01, P4-DOC-01, P4-FIT, P4-USB |
| L21 | Nobody considered the antenna on the Pi case. An ESP32-S3 antenna next to an aluminium Mac is a first-order risk. | `case/README.md` (absent) | P4-ANT, P5-X4 |

## 3. Pinned toolchain

| Item | Pin | Note |
| :-- | :-- | :-- |
| ESP-IDF | `v5.5.7` at `~/esp/esp-idf-v5.5.7`, entered with `. ~/esp/use-idf.sh` | Bundles mbedTLS 3.6.8, esptool 4.14, esp-idf-size 1.8 |
| TinyUSB device | `espressif/esp_tinyusb` `3.0.1`, with `esp32/dependencies.lock` committed | The v5.5 `tusb_hid` example uses the 2.x API and one interface with report IDs. Do not copy it. |
| QEMU | `esp_develop_9.2.2_20260417` (`qemu-system-xtensa -machine esp32s3`) | Installed by `idf_tools.py install qemu-xtensa`. Espressif gives no support for the fork and ESP-IDF CI does not test the S3 machine. |
| Blender | 5.2.2 LTS, `blender -b --factory-startup` | The 3D-Print Toolbox is not bundled since 4.2. Gates use `bmesh` and `BVHTree` directly. |
| Host Python | 3.12 with `cryptography`, `cbor2`, `pytest`, `jsonschema` | Pi reference suite runs with `uv run --extra dev pytest tests` |

Spell the QEMU flag `-machine`. A local shell guard on this Mac pattern-matches `-M` after a variable expansion and blocks the command.

## 4. Phase 0: hardware lock contract

One file describes the board. Firmware and case both read it, so they cannot disagree about where the connector is or how much flash there is.

**Location.** `case-esp32/board_spec.json` selects a preset from `case-esp32/board_presets.json` and may override fields. The *resolved spec* is the preset deep-merged with `board_overrides`, plus the top-level `identity`, `firmware` and `lock` objects. `scripts/esp32-gate.sh p0` computes the resolved spec, validates it against the schema below, and writes it to the evidence directory.

**Coordinates.** Millimetres. Origin at the centre of the PCB outline. `X` across the board, `+Y` toward the USB plug, `Z` up. `z_above_top` is measured from the top copper surface of the PCB. Button and antenna positions are `[x, y]`.

<!-- board-spec-schema:begin -->
```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "PiKM ESP32-S3 resolved board spec",
  "type": "object",
  "required": ["schema_version", "lock", "identity", "pcb", "keepout", "usb", "buttons", "antenna", "firmware"],
  "properties": {
    "schema_version": {"const": 1},
    "lock": {
      "type": "object",
      "required": ["status", "locked_on", "locked_by", "evidence"],
      "properties": {
        "status": {"enum": ["selected", "measured"], "description": "selected: model and SKU fixed from the vendor datasheet. measured: every dimension confirmed with calipers on the unit that will be enclosed"},
        "locked_on": {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"},
        "locked_by": {"type": "string", "minLength": 1},
        "evidence": {"type": "array", "minItems": 1, "items": {"type": "string"}, "description": "datasheet section, vendor STEP, caliper photo, esptool flash_id output"}
      }
    },
    "identity": {
      "type": "object",
      "required": ["vendor", "model", "sku", "revision", "module"],
      "properties": {
        "vendor": {"type": "string", "minLength": 1},
        "model": {"type": "string", "minLength": 1},
        "sku": {"type": "string", "minLength": 1, "description": "orderable part number; variants of one model differ in antenna and packaging"},
        "revision": {"type": "string", "minLength": 1},
        "module": {"type": "string", "minLength": 1, "description": "exact chip or module marking, for example ESP32-S3R8 or ESP32-S3-WROOM-1-N16R8"},
        "source": {"type": "string", "description": "URL of the drawing or STEP file the dimensions came from"}
      }
    },
    "pcb": {
      "type": "object",
      "required": ["length", "width", "thickness", "corner"],
      "properties": {
        "length": {"type": "number", "exclusiveMinimum": 10, "maximum": 80, "description": "along Y"},
        "width": {"type": "number", "exclusiveMinimum": 10, "maximum": 40, "description": "along X"},
        "thickness": {"type": "number", "minimum": 0.6, "maximum": 2.0},
        "corner": {"type": "number", "minimum": 0}
      }
    },
    "keepout": {
      "type": "object",
      "required": ["top", "bottom", "edge_land"],
      "properties": {
        "top": {"type": "number", "minimum": 1.0, "description": "tallest part above the top surface, excluding the USB shell"},
        "bottom": {"type": "number", "minimum": 0, "description": "tallest part or solder joint below the bottom surface"},
        "edge_land": {"type": "number", "minimum": 0.5, "description": "component-free margin on the long edges that a rail may touch"}
      }
    },
    "usb": {
      "type": "object",
      "required": ["connector", "role", "x", "overhang", "z_above_top", "width", "height", "depth", "second_port"],
      "properties": {
        "connector": {"const": "usb-c"},
        "role": {"const": "native-otg", "description": "wired to GPIO19 (D-) and GPIO20 (D+); a UART-bridge port cannot be the HID port"},
        "x": {"type": "number", "description": "receptacle centre offset from the PCB centreline"},
        "overhang": {"type": "number", "minimum": -2.0, "maximum": 4.0, "description": "receptacle mouth beyond the +Y PCB edge; negative means recessed"},
        "z_above_top": {"type": "number", "minimum": 0.5, "maximum": 3.0, "description": "receptacle centre axis above the top surface"},
        "width": {"type": "number", "minimum": 8.3, "maximum": 9.5, "description": "outer shell width"},
        "height": {"type": "number", "minimum": 2.5, "maximum": 3.6, "description": "outer shell height"},
        "depth": {"type": "number", "minimum": 6.0, "maximum": 9.0, "description": "outer shell depth"},
        "second_port": {"enum": ["none", "uart-bridge"], "description": "a second port is a readable console and must be closed off by the case"}
      }
    },
    "buttons": {
      "type": "object",
      "required": ["boot", "reset", "boot_access", "reset_access"],
      "properties": {
        "boot": {"oneOf": [{"type": "null"}, {"$ref": "#/$defs/xy"}]},
        "reset": {"oneOf": [{"type": "null"}, {"$ref": "#/$defs/xy"}]},
        "boot_access": {"enum": ["pinhole", "open-case", "blocked"], "description": "how a human reaches BOOT (GPIO0) on an assembled unit"},
        "reset_access": {"enum": ["pinhole", "open-case", "replug", "blocked"]}
      }
    },
    "antenna": {
      "type": "object",
      "required": ["type", "center", "width", "length"],
      "properties": {
        "type": {"enum": ["onboard", "external"]},
        "select_gpio": {"type": "integer", "minimum": 0, "maximum": 48, "description": "pin of the RF switch, on a board that has one"},
        "onboard_level": {"enum": [0, 1], "description": "level on select_gpio that connects the onboard antenna"},
        "center": {"$ref": "#/$defs/xy"},
        "width": {"type": "number", "exclusiveMinimum": 0},
        "length": {"type": "number", "exclusiveMinimum": 0}
      }
    },
    "firmware": {
      "type": "object",
      "required": ["flash_mb", "psram_mb", "psram_mode", "led", "usb_vid", "usb_pid", "uart0_exposed", "rp_host"],
      "properties": {
        "rp_host": {"type": "string", "pattern": "^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", "description": "WebAuthn RP ID and HTTPS host name. Changing it invalidates every enrolled passkey"},
        "flash_mb": {"enum": [4, 8, 16], "description": "QEMU accepts 2, 4, 8 or 16 MB only; 2 MB does not fit the partition table"},
        "psram_mb": {"enum": [0, 2, 8, 16, 32]},
        "psram_mode": {"enum": ["none", "quad", "octal"]},
        "led": {
          "type": "object",
          "required": ["type", "gpio"],
          "properties": {
            "type": {"enum": ["none", "gpio", "ws2812"]},
            "gpio": {"type": "integer", "minimum": -1, "maximum": 48},
            "active_low": {"type": "boolean"},
            "power_gpio": {"type": "integer", "minimum": 0, "maximum": 48, "description": "pin that switches power to an addressable LED"}
          }
        },
        "usb_vid": {"type": "string", "pattern": "^0x[0-9A-F]{4}$"},
        "usb_pid": {"type": "string", "pattern": "^0x[0-9A-F]{4}$"},
        "uart0_exposed": {"type": "boolean", "description": "true if GPIO43/GPIO44 are reachable on pads or a header of the assembled unit"}
      }
    }
  },
  "$defs": {
    "xy": {"type": "array", "prefixItems": [{"type": "number"}, {"type": "number"}], "minItems": 2, "maxItems": 2}
  }
}
```
<!-- board-spec-schema:end -->

### Locked target

The board is the **Seeed Studio XIAO ESP32S3, SKU `113991114`** (Mouser order `#41520442`, already placed). This is the final lock, confirmed by Brenner on 2026-12-23. The whole pipeline targets this unit and no other.

The lock moved twice that day: XIAO, then the Unexpected Maker TinyS3[D] (Adafruit `6401`), then back to the XIAO. The TinyS3[D] was considered because the XIAO's antenna is an external FPC element on a coax lead. The final design keeps the XIAO and solves that in the case instead: a puck about 47 mm across encloses the FPC element and its coax completely.

| Field | Locked value |
| :-- | :-- |
| Board | Seeed Studio XIAO ESP32S3, SKU `113991114` (case preset `xiao-esp32s3`) |
| SoC and memory | `ESP32-S3R8`: 8 MB flash, 8 MB octal (OPI) PSRAM (`SPIRAM_MODE_OCT`) |
| PCB outline | 21.0 × 17.8 ± 0.1 mm (Seeed datasheet, Nov 2026, section 7.5) |
| USB | One USB-C receptacle on the native USB-OTG pins (GPIO19 D-, GPIO20 D+). Body 8.98 mm wide, overhang 1.80 ± 0.10 mm |
| Antenna | The included FPC element, 37.4 × 17.5 mm, on an 80 mm coax to the board's U.FL connector, mounted **inside** the shell. No coax exit, no notch |
| RF switch | None (`PIKM_ANT_SWITCH_GPIO=-1`) |
| LED | User LED on GPIO21, active-low (`PIKM_LED_GPIO=21`, `PIKM_LED_ACTIVE_LOW=y`) |
| Buttons | BOOT and RESET both `open-case`. No holes in the top face |
| Case | Rounded puck about 47 mm across. The USB-C opening is the only opening to the outside |
| UART0 | GPIO43 and GPIO44 are on pads D6 and D7 (`uart0_exposed: true`) |
| SKUs | `113991114` and `102010573` include the antenna. Do not buy the `TR` SKUs `101991469` or `100092361` |

The top-level blocks of `case-esp32/board_spec.json` for this target:

```json
{
  "schema_version": 1,
  "preset": "xiao-esp32s3",
  "identity": {"vendor": "Seeed Studio", "model": "XIAO ESP32S3", "sku": "113991114", "revision": "datasheet 2026-11",
               "module": "ESP32-S3R8", "source": "Seeed XIAO ESP32S3 datasheet, Nov 2026, section 7.5"},
  "firmware": {"flash_mb": 8, "psram_mb": 8, "psram_mode": "octal",
               "led": {"type": "gpio", "gpio": 21, "active_low": true},
               "usb_vid": "0x303A", "usb_pid": "0x4008", "uart0_exposed": true,
               "rp_host": "<the WebAuthn host name, decision D2>"},
  "lock": {"status": "selected", "locked_on": "2026-12-23", "locked_by": "Brenner, via the Hardware Selection thread",
           "evidence": ["Seeed XIAO ESP32S3 datasheet, Nov 2026, section 7.5", "Mouser order #41520442"]}
}
```

`usb_vid` and `usb_pid` are the TinyUSB defaults and stay provisional until decision D4. The `xiao-esp32s3` preset needs `usb.connector: "usb-c"`, `usb.role: "native-otg"`, `usb.second_port: "none"`, `buttons.boot_access: "open-case"`, `buttons.reset_access: "open-case"` and `antenna.type: "external"`. It must not carry `antenna.select_gpio`: this board has no RF switch.

`antenna.type` stays `external` because the radiator is a separate element on a lead, not part of the PCB. "Internal" describes where the case puts it.

**What has to change back.** The table was written at the moment of the final lock, when both tracks were on the TinyS3[D]. By the last gate run that day the firmware track had returned to `SPIRAM_MODE_OCT`, `PIKM_LED_GPIO=21` and `PIKM_ANT_SWITCH_GPIO=-1`, so its rows are done. `case-esp32/board_spec.json` still selected `tinys3d`, which left P0-03, P0-04, P0-10, P0-11 and P0-13 red; the other seven Phase 0 checks passed.

| Item | Locked value | Found in the tree | Owner and gate |
| :-- | :-- | :-- | :-- |
| Preset and identity | `xiao-esp32s3`, `113991114`, `ESP32-S3R8` | `case-esp32/board_spec.json` selects `tinys3d` with the Unexpected Maker identity | Case, P0-10 |
| PSRAM mode | Octal | `CONFIG_SPIRAM_MODE_QUAD=y` in `esp32/sdkconfig.defaults` | Firmware, P0-03. A quad setting on an octal part fails PSRAM initialisation at boot. The QEMU harness must pass `-m 8M` and `-global driver=ssi_psram,property=is_octal,value=true` |
| LED | GPIO21, active-low | `CONFIG_PIKM_LED_GPIO=-1` | Firmware, P0-04 |
| RF switch | None | `CONFIG_PIKM_ANT_SWITCH_GPIO=38`, and the Kconfig range is fixed at 38 | Firmware, P0-13. The option needs to accept `-1`. Driving GPIO38 on the XIAO would toggle an unrelated pin |
| Outline | 21.0 × 17.8 mm | The preset in use is 36.30 × 17.78 mm | Case, P0-11 |
| Case meshes | A 47 mm zero-hole puck with the FPC element inside | The checked-in STL files and `verification.json` are the first XIAO puck: 34.4 mm across, with two probe holes and no room for the element | Case, all of Phase 4 |

The lock does not state PCB thickness, receptacle axis height, button coordinates or component heights. Those come from the vendor STEP through the preset and are confirmed with calipers in P5-PRE-07.

### Phase 0 gate

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P0-01 | Resolved spec validates against the schema | Zero validation errors |
| P0-02 | Flash size agrees with firmware | `firmware.flash_mb` equals `ESPTOOLPY_FLASHSIZE` in the generated `prod` configuration (`build-prod/config/sdkconfig.json`) |
| P0-03 | PSRAM agrees with firmware | `psram_mb > 0` exactly when `SPIRAM` is true; `psram_mode == "octal"` exactly when `SPIRAM` and `SPIRAM_MODE_OCT` are both true, and `psram_mode == "quad"` exactly when `SPIRAM` and `SPIRAM_MODE_QUAD` are both true. For the locked board that means `SPIRAM_MODE_OCT` |
| P0-04 | LED pin is safe and agrees | `led.type == "gpio"` implies `led.gpio == PIKM_LED_GPIO` and `led.active_low == PIKM_LED_ACTIVE_LOW`. Otherwise `PIKM_LED_GPIO == -1`. `led.gpio` is not 0, 3, 19, 20, 45 or 46 (USB pins and strapping pins) |
| P0-05 | Partition table fits | Highest `offset + size` in `esp32/partitions.csv` is at most `flash_mb` MiB |
| P0-06 | The HID port is the native port and is USB-C | Enforced by the `const` values in the schema |
| P0-07 | Recovery path exists | `buttons.boot` is not null and `boot_access` is not `blocked`. A board that cannot reach ROM download mode cannot be reflashed once the HID firmware owns the port |
| P0-08 | Second console is declared | `usb.second_port` and `firmware.uart0_exposed` are both present in the resolved spec. When either says a console exists, P4-PORT-01 has to close it |
| P0-09 | Origin is in the contract | `firmware.rp_host` is a lowercase DNS name with at least two labels. An IP address or `.local` name fails. If `PIKM_RP_HOST` is set for the run it must be the same name |
| P0-10 | Locked identity | The preset is `xiao-esp32s3`, `identity.vendor` is `Seeed Studio`, `identity.model` is `XIAO ESP32S3`, `identity.sku` is `113991114`, `identity.module` is `ESP32-S3R8`, `firmware.flash_mb` is 8, `firmware.psram_mb` is 8, `firmware.psram_mode` is `octal`, `firmware.led` is `gpio` on 21 with `active_low` true, `antenna.type` is `external`, `antenna.select_gpio` is absent, and both `buttons.boot_access` and `buttons.reset_access` are `open-case` |
| P0-11 | Preset agrees with the datasheet | Resolved `pcb.length` is 21.0 ± 0.1, `pcb.width` is 17.8 ± 0.1, `usb.width` is 8.98 ± 0.1 and `usb.overhang` is 1.80 ± 0.10 (Seeed datasheet, Nov 2026, section 7.5). The vendor STEP gives 1.527 mm of overhang, 0.27 mm less, which is more than the alignment tolerance in P4-USB-03, so calipers on the real unit decide. Once `lock.status` is `measured`, a caliper value recorded in `board_overrides` replaces the datasheet value and this check is reported as superseded |
| P0-12 | Measured (only with `--require-measured`) | `lock.status == "measured"` |
| P0-13 | No RF switch | The resolved spec has no `antenna.select_gpio`, and `PIKM_ANT_SWITCH_GPIO` in the generated `prod` configuration is `-1`. For a board that does have a switch, the two must name the same pin |

Until the board arrives, P0 passes with `lock.status == "selected"` so later phases can proceed. Phase 5 and the final case print require `--require-measured`.

## 5. Phase 1: host crypto, HID and protocol gate

The firmware's pure logic (challenge, WebAuthn verification, CBOR and COSE parsing, vault, key table, report encoding, arbiter, bearer check, token bucket) is compiled for the host from the same C sources and tested with no hardware. The Pi suite stays green alongside it, because it is the reference implementation.

```bash
uv run --extra dev pytest tests -q                           # Pi reference: must stay green
cmake -S esp32/tests -B esp32/build-host && cmake --build esp32/build-host
(cd esp32/tests && python3 -m unittest -v test_host test_provision && node test_phone.mjs)
```

Those are the commands the firmware track ships today, and the gate script runs them. Its tests do not carry gate IDs yet, so the script maps them by name (see the `ALIASES` table in the script) and reports `MAP`. On 2026-12-23 that gave 27 gates mapped and 26 with no test at all: P1-HID-07, P1-HID-10, P1-CHAL-05, P1-CHAL-09, P1-WA-01, P1-WA-02, P1-WA-06, P1-WA-10, P1-VAULT-05 to 08, all of P1-ARB, P1-AGT-01 to 03 and 05, and all of P1-HTTP.

Tests that need a clock use an injected monotonic clock. Tests that need randomness use an injected generator. No test sleeps.

### 5.1 HID bytes (parity with `src/pikm/hid.py`)

| ID | Criterion |
| :-- | :-- |
| P1-HID-01 | Key table has exactly 95 entries for `0x20..0x7E`. `space=0x2C`; `a-z=0x04..0x1D`; `1-9,0=0x1E..0x27`; `- = [ ] \` are `0x2D..0x31`; `; ' `` ` `` , . /` are `0x33..0x38`; shifted forms use modifier `0x02`. No entry uses usage `0x32`. The table equals one generated from `pikm.hid._KEYS` |
| P1-HID-02 | Keyboard report descriptor is byte-identical to the 63 bytes in `scripts/usb-gadget.sh:67-70`. Pointer descriptor is byte-identical to the 58 bytes at `:75-78`. The Pi test asserts only the keyboard length; this gate asserts content |
| P1-HID-03 | `type("aZ!0|~ ?")` with Enter emits press/release pairs `(0,04) (2,1D) (2,1E) (0,27) (2,31) (2,35) (0,2C) (2,38) (0,28)`. Each press is `[mod, 00, key, 00×5]` and each release is eight zero bytes |
| P1-HID-04 | For each suffix `\n`, `\t`, `\0`, `0x7F`, `0xC3 0xA9`: zero reports are emitted and the error text does not contain the input |
| P1-HID-05 | Wake emits `02 00 00 00 00 00 00 00` then eight zeros. Lock emits `09 00 14 00 00 00 00 00` then eight zeros |
| P1-HID-06 | If a press fails or times out, a release is still attempted with a 3.0 s budget. Press and move budgets are 1.0 s. Ready-polling interval is 5 ms |
| P1-HID-07 | Reports are never queued for later. If the host is not ready by the deadline the action fails and nothing is retained |
| P1-HID-08 | Pointer report is 6 bytes `<BHHb`: buttons, X, Y, wheel 0. `coord` is `v × 32767` in IEEE double, rounded half to even as Python's `round()` does (C: `lrint()` in the default rounding mode, not `lround()`): `0.0→00 00`, `0.02→8F 02`, `0.5→00 40`, `0.98→70 7D`, `1.0→FF 7F`, and the tie `7.629627368999298e-05→02 00` (the product is exactly 2.5; `lround()` would give 3). Left is `0x01`, right is `0x02` |
| P1-HID-09 | A single click is move, down, up at the same coordinates, with 30 ms and 40 ms waits. A double click repeats the triple after 80 ms. `NaN`, `±Inf`, `-0.1`, `1.1` and button `middle` emit zero reports |
| P1-HID-10 | Timing constants: key press 25 ms, gap after release 25 ms, wake settle 800 ms |

### 5.2 Stateless challenges and replay

Known-answer vector: HMAC key = `0B` × 32, nonce = `30 31 … 3F`, expiry = 1000, origin = `https://pikm.test`.

| Action | MAC (16 bytes) | Challenge, base64url |
| :-- | :-- | :-- |
| `unlock` | `c3e2081665793938ef56709f55f945e5` | `MDEyMzQ1Njc4OTo7PD0-PwAAAAAAAAPow-IIFmV5OTjvVnCfVflF5Q` |
| `lock` | `f74809f82963caee998da888c09d1871` | `MDEyMzQ1Njc4OTo7PD0-PwAAAAAAAAPo90gJ-Cljyu6ZjaiIwJ0YcQ` |
| `enroll` | `71a335245fb6df6cba08f3df9c2d5887` | `MDEyMzQ1Njc4OTo7PD0-PwAAAAAAAAPocaM1JF-232y6CPPfnC1Yhw` |

| ID | Criterion |
| :-- | :-- |
| P1-CHAL-01 | The three vectors above reproduce exactly. Total length is 40 bytes |
| P1-CHAL-02 | Expiry is `uptime_seconds + 300` from a monotonic clock (`esp_timer_get_time`). Source for the challenge and arbiter modules contains none of `time(`, `gettimeofday`, `sntp`. A challenge is rejected when `expiry <= now` |
| P1-CHAL-03 | Rejected with `401` and body exactly `{"detail":"passkey verification failed"}`: wrong length, one flipped bit, 40 random bytes, a challenge made with a different key (a previous boot) |
| P1-CHAL-04 | An `unlock` challenge is rejected for `lock` and the reverse. After the rejection the same challenge still succeeds for its own action. An `enroll` challenge signed as an assertion returns `401` on `/api/unlock` and `/api/lock` and emits zero reports. An `unlock` or `lock` challenge used in a registration returns `401` and leaves the bootstrap token valid |
| P1-CHAL-05 | Actions `enroll`, `key:lock`, `space`, `unlock ` (trailing space) are refused with `400` at the options step. Comparison is exact bytes |
| P1-CHAL-06 | A verified assertion replayed with counter 0 is rejected by the spent set. A fresh challenge then succeeds |
| P1-CHAL-07 | Flood: 100 junk and forged unlock requests interleaved with 100 options requests. The spent set is byte-identical before and after, heap in use is unchanged, the pre-issued challenge still unlocks, and the set then grows by exactly one |
| P1-CHAL-08 | The spent set is a fixed-size table. When full of unexpired nonces a new ceremony is refused. An unexpired nonce is never evicted |
| P1-CHAL-09 | The passkey lane has no failure counter and never returns `429` |

### 5.3 WebAuthn verification (ES256, CBOR, COSE)

The Pi delegates this to `py_webauthn`. On the ESP32 it is hand-written, so it gets the densest test coverage in the project.

| ID | Criterion |
| :-- | :-- |
| P1-WA-01 | Wycheproof `ecdsa_secp256r1_sha256_test.json`: all 484 cases agree (174 valid, 310 invalid). Any non-zero return from `mbedtls_ecdsa_read_signature` is a rejection, including `MBEDTLS_ERR_ECP_SIG_LEN_MISMATCH` |
| P1-WA-02 | W3C WebAuthn Level 3 section 16.2 (ES256, no attestation) registration and authentication vectors verify with RP ID `example.org`. Sections 16.4 (`crossOrigin: true`) and 16.5 (`topOrigin`) are rejected. Section 16.6 exercises a 1023-byte credential ID |
| P1-WA-03 | Registration options offer `alg: -7` only. The COSE key parser accepts only the canonical 77-byte ES256 form `A5 01 02 03 26 20 01 21 58 20 <x> 22 58 20 <y>` and runs `mbedtls_ecp_check_pubkey` |
| P1-WA-04 | `attestationObject` parsing rejects: indefinite lengths, tags, non-shortest integers, duplicate top-level keys, trailing bytes, any `fmt` other than `none`, and a non-empty `attStmt`. A length field larger than the remaining input is rejected before any copy |
| P1-WA-05 | `authData` checks: at least 37 bytes; `rpIdHash == SHA-256(rp_id)`; UP and UV set; AT set at registration; `credIdLen` between 1 and 1023 and within the remaining bytes; bytes after the key are allowed only when ED is set and form one CBOR map |
| P1-WA-06 | `clientDataJSON` is parsed as JSON. `type` matches exactly, `challenge` matches after strict base64url decoding (no padding, no `+` or `/`), `origin` equals the configured origin byte for byte, duplicate keys are rejected |
| P1-WA-07 | The signature is verified over `authData ‖ SHA-256(clientDataJSON)` using the received bytes. Nothing is re-serialized |
| P1-WA-08 | An assertion without UV returns `401` and types nothing. A correctly signed assertion whose `rawId` is not enrolled returns `401` and types nothing |
| P1-WA-09 | Counter rule: stored 5, new 6 succeeds and stores 6; reuse of 6 returns `401`; stored 0 and new 0 succeeds with zero storage writes |
| P1-WA-10 | Fuzzing: the CBOR, `authData`, `clientDataJSON` and base64url parsers each run `-seed=1 -runs=2000000` under libFuzzer with AddressSanitizer and UndefinedBehaviorSanitizer and exit 0. The corpus is seeded from P1-WA-02. This needs an LLVM clang with the libFuzzer runtime; Apple's clang does not ship it, and no such compiler is pinned in section 3 yet |

### 5.4 Vault (HKDF-SHA256, AES-256-GCM, zeroization)

Known-answer vector: PRF output = `00 01 … 1F`, credential ID = `A0 A1 … AF`, IV = `10 11 … 1B`, password = `correct-Horse-battery-staple-42!`.

```
vault key  = bc2b6c707babb87205cbe4faad01898e0e3741f1ba048365d633dc8bded9ac0c
ct ‖ tag   = 24660927916d1029615b43cb017583feba6182a1d4e5ed56cc35f47bccb134e6
             e7d0cbca859338670d161e1b41467141
```

| ID | Criterion |
| :-- | :-- |
| P1-VAULT-01 | The firmware's AES-256-GCM decrypt opens the vector above with the vault key and the credential ID as AAD. The embedded page's JavaScript, run under Node `crypto.subtle`, produces the same key and ciphertext from the same inputs. The page's `serializeCredential()`, given a credential whose `getClientExtensionResults()` returns a PRF result, returns an object whose keys are exactly `id`, `rawId`, `type`, `response`, and whose JSON contains neither `clientExtensionResults` nor the PRF bytes in base64url. RFC 5869 A.1 to A.3 pass for the HKDF used by the test harness |
| P1-VAULT-02 | Each of these returns `400`, emits zero reports and leaves no inhibit set: a random 32-byte key, a 16-byte key, a ciphertext sealed with another credential ID as AAD, passkey A's assertion with passkey B's key. A correct unlock then succeeds |
| P1-VAULT-03 | Bounds: key 32 bytes, IV 12, tag 16, ciphertext 17 to 1040 bytes, credential ID 1 to 1023 bytes. Plaintext is non-empty and every byte is in `0x20..0x7E` |
| P1-VAULT-04 | After an unlock, successful or not, the key buffer, the plaintext buffer and the JSON body buffer contain only zeros. The test reads the buffers through a test-only accessor. Zeroing uses `mbedtls_platform_zeroize` |
| P1-VAULT-05 | The stored record holds exactly: format version, bootstrap token hash or empty, and per credential ID, public key, counter, ciphertext, IV. A dump of the storage image contains none of: the test password, the vault key, the PRF output, the plaintext bootstrap token |
| P1-VAULT-06 | Enrollment spends the token and stores the credential in one commit. A wrong-origin attestation returns `401` and the token stays valid. A malformed ciphertext returns `400` and the token stays valid. An injected commit failure leaves the token valid and the credential count at 0. After success the same request returns `401`. A wrong token returns `401` from the options step and no registration challenge is issued. Enrolling an already-enrolled credential ID with a valid token returns `400` and leaves the token valid |
| P1-VAULT-07 | A stored blob with an unknown version or truncated length makes status and options return `500`. It is never overwritten and never treated as empty. "Key not found" and "read error" are different results |
| P1-VAULT-08 | Wycheproof `aes_gcm_test.json` cases with a 256-bit key, 96-bit IV and 128-bit tag all agree |

### 5.5 Arbiter, agent lane and HTTP surface

The ESP32 has one HID arbiter that both lanes go through. It is stricter than the Pi, which coordinates two processes with a file.

| ID | Criterion |
| :-- | :-- |
| P1-ARB-01 | Inhibit duration is `max(5.0, 2.0 + 0.06 × len)` seconds: `0→5.00`, `50→5.00`, `51→5.06`, `64→5.84`, `100→8.00`, `128→9.68` |
| P1-ARB-02 | Order within an unlock: inhibit set, 150 ms settle, wake, type, Enter, inhibit cleared. With a recording sink, no pointer report appears between the first keyboard report and the last key release |
| P1-ARB-03 | A click that is mid-flight when an unlock begins finishes before the first keyboard report. This closes the Pi overlap in lesson L13 |
| P1-ARB-04 | Inhibit is both a held flag and a deadline. A click during a stalled typing run that has passed its deadline still gets `423`. A typing failure mid-password clears the flag and the next click succeeds |
| P1-ARB-05 | Check order for a click: Origin `403`, bearer `401`, body `422`, inhibit `423`, bucket `429`, HID `503`. A `423` spends no bucket tokens |
| P1-AGT-01 | Bearer table: empty, `Basic t`, `Bearer wrong`, `Bearer `, `Bearer  t` (two spaces), `Bearer\tt`, `Bearer t x` and a header longer than the buffer all return `401`. `bearer t` and `BEARER t` are accepted |
| P1-AGT-02 | The token is compared as SHA-256 digests in constant time (`mbedtls_ct_memcmp`). A missing or malformed stored hash returns `401` for every request and never crashes |
| P1-AGT-03 | Any request carrying an `Origin` header returns `403`, including an empty value, `null`, and `OPTIONS`. The test must send `Origin:` with an empty value, because `httpd_req_get_hdr_value_len` returns 0 for both "absent" and "empty" |
| P1-AGT-04 | Token bucket with an injected clock: capacity 8, refill 4 per second, double costs 2. Four doubles succeed, a single returns `429`, after 250 ms one single succeeds and the next returns `429` |
| P1-AGT-05 | Coordinates `NaN`, `Infinity`, `-Infinity`, `-1`, `1.01` and a string return `422` with the fixed body and no pointer call |
| P1-AGT-06 | `/state` accepts only `locked` and `unlocked`. Status shows `unknown` at boot, when the last report is more than 45 s old (still shown at exactly 45.000 s, `unknown` at 45.001 s), and for a timestamp in the future. `/state` without a valid bearer returns `401`. The value is read only by the status handler |
| P1-HTTP-01 | Human lane: a `POST` whose `Origin` is not exactly the configured origin returns `403` (wrong host, `:443` appended, header absent) |
| P1-HTTP-02 | Origin normalization matches `tests/test_web.py:418-441`: default ports stripped, lower-cased, `https` required off loopback, no path, query, fragment or userinfo |
| P1-HTTP-03 | A body with `bootstrap_token: "super-secret-token"` and a non-object credential returns `422` with body exactly `{"detail":"invalid request body"}`. The token appears nowhere in the response. Every error body is `{"detail":"<text>"}` with a fixed text, compared byte for byte. Human lane: `401 passkey verification failed`, `401 invalid or already used bootstrap token`, `400 unsupported action`, `400 vault key rejected`, `403 invalid origin`, `500 vault error`, `503 USB HID device error`. Agent lane: `403 browser origins are not allowed`, `401 unauthorized`, `423 unlock in progress`, `429 rate limit exceeded`, `503 pointer unavailable` |
| P1-HTTP-04 | Every response carries `X-Content-Type-Options: nosniff`. Human lane adds `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on `/api/*`. Agent lane adds `Cache-Control: no-store` on everything, including `404` |
| P1-HTTP-05 | Body size is capped from `Content-Length` before reading (8 KiB on the human lane, 256 bytes on the agent lane). Chunked uploads are refused. Field caps match `src/pikm/web.py:39-59` |

## 6. Phase 2: ESP-IDF build and hardening gate

### 6.1 Build profiles

| Profile | Defaults, in order | Purpose |
| :-- | :-- | :-- |
| `qemu` | `sdkconfig.defaults;sdkconfig.qemu.defaults` | Phase 3 only. UART console, OpenCores Ethernet, HID log sink. The OpenETH driver refuses to run on a real chip. |
| `prod` | `sdkconfig.defaults;sdkconfig.prod.defaults` | What Phase 5 flashes. No console, TinyUSB HID, Wi-Fi, encrypted NVS. The firmware burns nothing. It refuses to open storage until the HMAC key has been burned by hand (one-way step O1), and P3-PERSIST-06 checks that refusal. |
| `secure` | `sdkconfig.defaults;sdkconfig.prod.defaults;sdkconfig.secure.defaults` | Secure Boot v2 and flash encryption in release mode. Built and inspected in Phase 2, never flashed until section 9.5 is approved. |

```bash
. ~/esp/use-idf.sh
for p in qemu prod; do
  idf.py -C esp32 -B "$OUT/build-$p" -D "SDKCONFIG=$OUT/build-$p/sdkconfig" \
         -D "SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.$p.defaults" build
done
```

An optional transport overlay such as `sdkconfig.microlink.defaults` is a variant of `prod`. If it is ever flashed, it must pass every `prod` row below in its own build directory.

### 6.2 Build and artifact checks

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P2-BLD-01 | Clean build of `qemu` and `prod` from an empty build directory | Exit 0, zero compiler warnings in `esp32/main` (`-Werror` for project sources) |
| P2-BLD-02 | Target and toolchain | `project_description.json` has `"target": "esp32s3"` and `"git_revision": "v5.5.7"` |
| P2-BLD-03 | Dependencies are pinned | `esp32/dependencies.lock` is tracked and unchanged by the build (`git diff --exit-code`) |
| P2-BLD-04 | Mock sink is absent from `prod` | `strings build-prod/pikm.bin` contains no `PIKM_HID` line prefix |
| P2-BLD-05 | No secret-shaped format strings | `strings build-prod/pikm.bin` matches none of `password`, `key_b64`, `bootstrap_token=%`, `Bearer %` as log format text. Field names inside the embedded page and JSON keys are allow-listed in the script |

### 6.3 Size budgets

Numbers come from `python -m esp_idf_size --ng --format json2 build-prod/pikm.map` and from file sizes. On 2026-12-23 the `prod` build measured 803,072 bytes of app image (25.5 % of the partition), a 14,560-byte bootloader and 121,391 bytes of static DIRAM (35.5 %). `idf.py size --format json` switches to the legacy tool, which reports zero DRAM on the S3; do not use it.

| ID | Budget | Pass criterion |
| :-- | :-- | :-- |
| P2-SIZE-01 | App image | `pikm.bin` is at most 85 % of the smallest app partition in `partitions.csv` |
| P2-SIZE-02 | Bootloader | `bootloader.bin` is at most `CONFIG_PARTITION_TABLE_OFFSET - CONFIG_BOOTLOADER_OFFSET_IN_FLASH` bytes (the S3 bootloader sits at `0x0`, so 65,536 with the table at `0x10000`). For `secure`, measure the signed bootloader |
| P2-SIZE-03 | Static RAM | `DIRAM.used` is at most 60 % of `DIRAM.total` (341,760 bytes on this target), leaving at least 136 KB for heap before the bootloader region is returned |
| P2-SIZE-04 | IRAM | Reported for the record. IRAM shows 100 % used on a normal S3 build because overflow spills into DIRAM; it is not a failure |
| P2-SIZE-05 | Partition layout | Every offset in `esp32/partitions.csv` is explicit. No partition overlaps another, none starts below `CONFIG_PARTITION_TABLE_OFFSET + 0x1000`, and the table ends within `flash_mb` MiB. The `nvs` partitions do not carry the `encrypted` flag. App offsets are 64 KiB aligned |
| P2-SIZE-06 | Runtime heap (budget set here, measured by P3-MEM-01) | Minimum free internal heap after four concurrent TLS sessions plus one unlock is at least 40 KB |

The 85 %, 60 % and 40 KB figures are the pass criteria. They change only in a commit that edits this table and the constants in `scripts/esp32-gate.sh` together. The intended ratchet is the measured value × 1.15.

### 6.4 Configuration assertions

Read from `build-<profile>/config/sdkconfig.json` (keys have no `CONFIG_` prefix). A symbol whose dependencies are unmet is absent from that file; absent counts as false.

**`prod` and `secure` must have:**

| ID | Key | Required value | Reason |
| :-- | :-- | :-- | :-- |
| P2-CFG-01 | `IDF_TARGET` | `"esp32s3"` | |
| P2-CFG-02 | `PIKM_HID_MOCK`, `ETH_USE_OPENETH` | `false` | The mock logs every keystroke |
| P2-CFG-03 | `ESP_CONSOLE_NONE`, `ESP_CONSOLE_SECONDARY_NONE` | `true` | The default secondary console is USB-Serial/JTAG. UART0 TX is a physical pin |
| P2-CFG-04 | `ESP_CONSOLE_USB_SERIAL_JTAG`, `ESP_CONSOLE_USB_CDC` | `false` | HID mode owns the PHY; no serial endpoint is offered to the Mac |
| P2-CFG-05 | `TINYUSB_HID_COUNT` | `2` | Two interfaces, no report IDs |
| P2-CFG-06 | `TINYUSB_CDC_ENABLED`, `TINYUSB_MSC_ENABLED` | `false` | The Mac-facing device exposes HID only |
| P2-CFG-07 | `LOG_DEFAULT_LEVEL_NONE`, `BOOTLOADER_LOG_LEVEL_NONE` | `true` | |
| P2-CFG-08 | `ESP_COREDUMP_ENABLE_TO_NONE` | `true` | A core dump would persist RAM that held a password |
| P2-CFG-09 | `ESP_SYSTEM_PANIC_GDBSTUB`, `ESP_DEBUG_OCDAWARE` | `false` | |
| P2-CFG-10 | `ESP_TASK_WDT_EN`, `ESP_TASK_WDT_PANIC`, `ESP_INT_WDT`; `ESP_SYSTEM_PANIC_PRINT_HALT` | `true`; `false` | A hang must reboot by itself: a headless Mac cannot power-cycle the port (L18) |
| P2-CFG-11 | `NVS_ENCRYPTION`, `NVS_SEC_KEY_PROTECT_USING_HMAC` | `true` | The HMAC scheme works without flash encryption |
| P2-CFG-12 | `NVS_SEC_HMAC_EFUSE_KEY_ID` | integer `0..5` | `-1` is the unset default. `BLOCK_KEY5` cannot hold a flash-encryption key but can hold `HMAC_UP`, so block 5 leaves the most room for decision D7 |
| P2-CFG-13 | `COMPILER_STACK_CHECK_MODE_STRONG` or `_ALL` | `true` | The names are `_NORM`, `_STRONG`, `_ALL` |
| P2-CFG-14 | `ESP_SYSTEM_MEMPROT_FEATURE`, `ESP_SYSTEM_MEMPROT_FEATURE_LOCK` | `true` | |
| P2-CFG-15 | `EFUSE_VIRTUAL` | `false` | |
| P2-CFG-16 | `MBEDTLS_ECDSA_C`, `MBEDTLS_ECP_DP_SECP256R1_ENABLED`, `MBEDTLS_GCM_C` | `true` | |
| P2-CFG-17 | `MBEDTLS_DYNAMIC_FREE_CONFIG_DATA` | `false` | It frees the server certificate after the first handshake |
| P2-CFG-18 | `HTTPD_MAX_REQ_HDR_LEN` | at least `2048` | Safari request headers exceed the 1024 default |
| P2-CFG-19 | `LWIP_MAX_SOCKETS` | at least `14` | Each server needs `max_open_sockets + 3` sockets and ESP-IDF checks that per server only, so two servers can start and then run out under load. 14 covers two servers at the default of 4. Raise it in the same commit as any larger `max_open_sockets` |

| P2-CFG-21 | Antenna switch level and order | Only for a board with an RF switch: the firmware sets `PIKM_ANT_SWITCH_GPIO` to `antenna.onboard_level` before Wi-Fi starts. The locked board has none, so P0-13 requiring `-1` is the whole check and the script reports this row as `INFO` | A stray write to an unused switch pin toggles whatever else is on it |

**`qemu` must have** `PIKM_HID_MOCK`, `ETH_USE_OPENETH` and `ESP_CONSOLE_UART_DEFAULT` true (P2-CFG-20), and its binary is never passed to a flash command (the script refuses to flash at all).

**`secure` additionally must have:**

| ID | Key | Required value |
| :-- | :-- | :-- |
| P2-SEC-01 | `SECURE_BOOT`, `SECURE_BOOT_V2_ENABLED`, `SECURE_SIGNED_APPS_RSA_SCHEME` | `true` (the S3 supports RSA-3072 only; ECDSA Secure Boot does not exist on this chip) |
| P2-SEC-02 | `SECURE_BOOT_INSECURE`, `SECURE_BOOT_ALLOW_JTAG`, `SECURE_BOOT_V2_ALLOW_EFUSE_RD_DIS` | `false` |
| P2-SEC-03 | `SECURE_FLASH_ENC_ENABLED`, `SECURE_FLASH_ENCRYPTION_MODE_RELEASE` | `true` (the default mode is Development, which Espressif labels not secure) |
| P2-SEC-04 | `SECURE_FLASH_UART_BOOTLOADER_ALLOW_ENC`, `SECURE_FLASH_UART_BOOTLOADER_ALLOW_CACHE`, `SECURE_INSECURE_ALLOW_DL_MODE` | `false`. `..._ALLOW_DEC` exists only on the original ESP32, so a check for it passes vacuously |
| P2-SEC-05 | Exactly one of `SECURE_ENABLE_SECURE_ROM_DL_MODE`, `SECURE_DISABLE_ROM_DL_MODE` | `true` |
| P2-SEC-06 | Signature | The `secure` overlay signs offline, so the built image is unsigned. The gate signs copies of the app and bootloader with a throwaway RSA-3072 key made in the evidence directory. `espsecure.py signature_info_v2 <copy>` shows one RSA-3072 block and `espsecure.py verify_signature --version 2 --keyfile <test key> <copy>` exits 0. The production-signed files get the same two commands with the real public key in P5-PRE-02 |
| P2-SEC-07 | Signing key hygiene | The private signing key is outside the repository; `git ls-files` matches no `*.pem`, `*.key` or `*.token`, and no `*.bin` under `esp32/` |
| P2-SEC-08 | eFuse rehearsal | The full burn sequence in section 9.5 runs against `espefuse.py --chip esp32s3 --virt --path-efuse-file` and the resulting `summary --format json` matches the expected table |

### 6.5 Isolation checks that replace the Unix boundary

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P2-ISO-01 | Agent code cannot name the unlock path | `xtensa-esp32s3-elf-nm -u` on every agent object (`agent*.c.obj` in the built archive) lists no imports starting with `pk_` except the exact name `pk_token_matches`. Also reject `vault_`, `webauthn_`, `passkey_`, `keyboard_`, `kbd_`, `human_`, `nvs_`, `esp_partition_`, `esp_flash_`, `spi_flash_`, `esp_efuse_`, `tud_hid` and `tinyusb_` prefixes |
| P2-ISO-02 | The check is not vacuous | On every run the matcher must reject planted `vault_decrypt`, `pk_open`, `pk_verify` and `pk_token_matches_extra` imports while allowing `pk_token_matches` and `memcpy`. P2-ISO-01 fails if it finds no agent object, or an agent object with no undefined symbols. When the agent sources are restructured, a build with a planted `vault_decrypt()` call is run once by hand to confirm the gate goes red |
| P2-ISO-03 | Route tables are closed | The registered URI set on the agent server is exactly `GET /health`, `POST /click`, `POST /state`. On the human server it is exactly `GET /`, `GET /api/status`, `POST /api/enroll/options`, `POST /api/enroll`, `POST /api/assert/options`, `POST /api/unlock`, `POST /api/lock`. Each list is a checked-in file and adding a route changes it in the same commit |
| P2-ISO-04 | Only the arbiter talks to USB | Symbols beginning `tud_hid_n_` are undefined in exactly one object file |
| P2-ISO-05 | The agent token hash is handed over at start-up | The agent object references no storage API. `app_main` reads the 32-byte hash and passes a copy |

These checks catch accidental coupling. They do not stop an attacker who has code execution; section 10 says so plainly.

The script does not yet automate P2-BLD-05, P2-ISO-03, P2-ISO-05, P2-SEC-06 or P2-SEC-08. The firmware track's `esp32/tests/check_profiles.py` covers part of that ground against its own build tree; wiring it to these IDs is open (D14). P2-BLD-01's zero-warning rule is enforced by `-Werror` in the project's own CMake, not by the script.

## 7. Phase 3: QEMU end-to-end gate

### 7.1 What QEMU can and cannot prove

| Emulated on `esp32s3` | Not emulated, so **HW-only** |
| :-- | :-- |
| Dual-core CPU, UART0 and UART1, SPI flash and MMU, PSRAM, eFuse (file-backed), RNG, AES, SHA, RSA, HMAC, DS, XTS-AES, timer groups, OpenCores Ethernet | USB-OTG and USB-Serial/JTAG (a stub that discards output), Wi-Fi, Bluetooth, GPIO matrix, RMT (so no LED), RTC watchdog, real timing |

Consequences for the harness:

- The `qemu` build compiles TinyUSB out and sends each report to a UART sink as one line: `PIKM_HID {"device":"keyboard","hex":"0200000000000000",...}`. The sink is fed by the same arbiter code path as the TinyUSB backend, below the point where the two differ.
- Networking is `-nic user,model=open_eth,hostfwd=tcp:127.0.0.1:<H>-:443,hostfwd=tcp:127.0.0.1:<A>-:8443`.
- `idf.py qemu` rebuilds the flash image on every run, which erases NVS, and it forces 32 MB of PSRAM. The harness therefore launches `qemu-system-xtensa` directly with its own image, with `-m` equal to `firmware.psram_mb` (or no `-m` for 0), and with `-global driver=timer.esp32s3.timg,property=wdt_disable,value=true`. The `timer.esp32c3.timg` name in Espressif's S3 notes is stale and is ignored with a warning.
- The eFuse file is QEMU's 1024-byte image with BLOCK0 at offset 0. The harness starts from the S3 default and writes the `HMAC_UP` key purpose, the key bytes and the protection bits straight into that image before first boot. A file made by `espefuse.py --virt --path-efuse-file` has a different layout and cannot be used as the QEMU drive; `--virt` is for the rehearsal in P2-SEC-08 only.
- The flash image is `esptool.py --chip esp32s3 merge_bin --fill-flash-size <flash_mb>MB`, with the factory partition produced by `esp32/tools/provision.py` from synthetic values.
- The test client connects to `127.0.0.1:<H>` with SNI and `Origin` set to the test RP (`pikm.test`), trusting only the test certificate. `--insecure` is not used.
- Secure Boot and flash encryption are **not** gated in QEMU. Espressif's own documents disagree about Secure Boot on the S3 machine, and flash-encryption bugs were still being fixed after the pinned release.

```bash
(cd esp32/tests && python3 e2e_qemu.py --build "$OUT/build-qemu" --stress)
```

That is the firmware track's end-to-end script, and the gate script runs it after an incremental `qemu` build. It is one script with no per-gate results, so a pass maps 16 gates by name (`MAP`) and leaves P3-E2E-07, P3-PERSIST-02, 04 and 05, P3-LOG-01 and P3-MEM-01 with no test. It passed on 2026-12-23.

### 7.2 Checks

The client is a software authenticator modelled on `SoftAuthenticator` in `tests/test_web.py`, with the RP ID as a parameter (the original hashes a module constant): a real P-256 key, `none` attestation, PRF output, the same HKDF and AES-GCM as the page. It talks TLS to the emulated device as RP `pikm.test`.

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P3-BOOT-01 | Boot | A line containing `PiKM ready` appears on UART0 within 60 s. Both ports accept TLS |
| P3-TLS-01 | TLS | Handshake completes with certificate verification on, protocol TLS 1.2 or later. A plain-HTTP request to either port gets no HTTP response |
| P3-E2E-01 | Status before enrollment | The status object has exactly the keys `configured`, `passkey_count`, `hid_ready`, `has_bootstrap_token`, `mac_state`, `rp_id`, `origin`, with values `false`, `0`, `true`, `true`, `"unknown"`, `"pikm.test"`, `"https://pikm.test"` |
| P3-E2E-02 | Enrollment | Options then enroll return `200`. `passkey_count` becomes 1 |
| P3-E2E-03 | Token is spent | Repeating the enrollment request and requesting options with the same token both return `401`. `has_bootstrap_token` is `false` |
| P3-E2E-04 | Unlock bytes | The synthetic password is the 95 printable ASCII characters in order. Captured keyboard lines are exactly: wake press, release, then for each character a press and a release matching the P1-HID-01 table, then Enter press and release. Nothing else is captured. The HTTP response does not contain the password |
| P3-E2E-05 | Wrong key | A random 32-byte key returns `400`, captures zero reports, and the next correct unlock succeeds |
| P3-E2E-06 | Action binding | A `lock` assertion posted to `/api/unlock` returns `401` and captures nothing. The same assertion posted to `/api/lock` returns `200` and captures `0900140000000000` then zeros |
| P3-E2E-07 | Closed surface | `POST` with body `{}` and no `Origin` header to every path in `tests/test_isolation.py:60-71` returns `404` on the agent port. On the human port `GET /health` returns `404`, and `POST /click` and `POST /state` sent with the configured `Origin` and a valid agent token return `404` and capture nothing |
| P3-E2E-08 | Inhibit window | With a 200-character synthetic password, a client posts `/click` every 100 ms from the unlock request until its response. In the UART capture no pointer line lies between the first and last keyboard line. At least one click returned `423`. Every click that returned `200` has its three pointer lines wholly before the first or after the last keyboard line. A click after the response returns `200` |
| P3-E2E-09 | Flood | 200 forged unlock requests leave free heap within 1 KB of its starting value (read from a `qemu`-only debug line), and the owner's pre-issued challenge still unlocks |
| P3-E2E-10 | Replay | Re-posting a successful unlock body returns `401` and captures nothing |
| P3-AGT-01 | Bearer | No header, wrong token and `Origin: null` return `401`, `401` and `403`. The correct token returns `200` |
| P3-AGT-02 | Click bytes | `{"x":0.02,"y":0.98}` captures exactly `008f02707d00`, `018f02707d00`, `008f02707d00`. A double right click at `(1,0)` captures exactly `00ff7f000000`, `02ff7f000000`, `00ff7f000000`, `00ff7f000000`, `02ff7f000000`, `00ff7f000000` |
| P3-AGT-03 | Rate limit | 40 double clicks are sent back to back. At least one returns `429`, and the summed cost of the `200` responses (2 per double) is at most `8 + 4 × t + 2`, where `t` is the wall-clock length of the run in seconds. The exact 8, 4 and 2 arithmetic is asserted with an injected clock in P1-AGT-04 |
| P3-PERSIST-01 | Warm reset | After enrollment, a QMP `system_reset`, then a fresh assertion unlocks. `passkey_count` is still 1 |
| P3-PERSIST-02 | Cold boot | Kill QEMU, relaunch on the same flash and eFuse files, unlock succeeds. A challenge issued before the restart returns `401` |
| P3-PERSIST-03 | Reflash keeps credentials | Rewrite only the app region of the flash image with a rebuilt binary. The passkey still unlocks, the agent token still authorizes, and no bootstrap token is pending |
| P3-PERSIST-04 | Counter persists | With a counter-bearing authenticator, the stored counter survives a cold boot and a stale counter returns `401` |
| P3-PERSIST-05 | Torn write | QEMU is killed during enrollment at 20 delays drawn from a fixed-seed generator (0 to 2 s after the request is sent). Every relaunch shows either zero credentials with the token valid, or one credential with the token spent. Wall-clock kill points are not exactly reproducible; the invariant must hold at all of them |
| P3-PERSIST-06 | No silent eFuse burn | Booted on an eFuse image whose HMAC key block is empty or unprotected, the firmware does not open storage, serves nothing, and the eFuse image is byte-identical afterwards |
| P3-LOG-01 | Nothing secret on the console | The complete UART0 capture and every HTTP response body of the run contain none of: the synthetic password, the vault key in hex or base64url, the bootstrap token, the agent token, the PRF output. `PIKM_HID` lines are excluded from this search because the mock prints keystrokes by design |
| P3-MEM-01 | Heap | With four TLS sessions held open during one unlock, the minimum free internal heap printed by a `qemu`-only debug line at the end of the run is at least 40,960 bytes |

Timing in QEMU is not real. P3 asserts order and content. The 25 ms, 30 ms, 40 ms, 80 ms and 800 ms intervals are asserted with an injected clock in Phase 1 and observed on hardware in P5-X2.

## 8. Phase 4: parametric case CAD gate

The Pi case had no tracked source and no automated check beyond "watertight". This gate requires a generator, measures the exported files, and tests the case against solids that stand for the board, the plug and the antenna.

```bash
python3 case-esp32/generate_case.py --preset xiao-esp32s3 --out <new directory>   # runs Blender on the Studio host
python3 case-esp32/verify_meshes.py --input case-esp32                            # writes verification.json
python3 case-esp32/test_case.py                                                   # no Blender needed
```

Those are the case track's commands. The Blender steps run on a remote host, so the gate script does not start them. It runs `test_case.py`, reads the checked-in `case-esp32/verification.json`, and first confirms that the SHA-256 of every STL on disk equals the hash recorded in that file, so the numbers cannot describe a different mesh. From that file it can decide P4-MESH-01 to 05, P4-FIT-01 and P4-USB-02. Every other P4 gate reads `TODO` until the verifier reports it, either as new fields or as a `case-esp32/gates.json` of the form `{"P4-WALL-01": {"pass": true, "detail": "min 1.21 mm"}}`, which the script prefers when it exists.

All checks run on the exported binary STL bytes, read without Blender's import repair, in millimetres, in world space.

### 8.1 Source and mesh integrity

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P4-SRC-01 | Reproducible | Two generator runs from the same spec produce byte-identical STL files (SHA-256). The generator is tracked in git |
| P4-SRC-02 | Driven by the spec | Changing `usb.x` by +1.0 mm in a scratch copy of the spec moves the plug opening centre by 1.0 ± 0.01 mm |
| P4-MESH-01 | File | Size is `84 + 50 × triangles`. No non-finite coordinate. Triangle count under the part's `max_triangles` in `case-esp32/parts.json` |
| P4-MESH-02 | Watertight | Every directed edge appears once and its reverse appears once. Zero non-manifold vertices |
| P4-MESH-03 | Sound faces | Zero triangles with area at or below `1e-7 mm²`. Signed volume is positive |
| P4-MESH-04 | Single body | Exactly one connected component per part |
| P4-MESH-05 | No self-intersection | `BVHTree.overlap` of the mesh with itself returns no pair of triangles that share no vertex |
| P4-MESH-06 | On the bed | Minimum Z is 0 ± `1e-5` in print orientation |
| P4-MESH-07 | Package | Every member of the STL archive has the same SHA-256 as the loose file |

### 8.2 Printability (0.4 mm nozzle, 0.2 mm layers)

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P4-WALL-01 | Minimum wall | Inward ray cast from the centroid and three interior points of every triangle: minimum at least 0.80 mm everywhere. Structural walls at least 1.20 mm. Regions on a declared thin-feature list (crush ribs, antenna skin) are exempt and listed in the report |
| P4-WALL-02 | Skins | Horizontal skins at least 0.60 mm, except a declared LED window of 0.40 to 0.60 mm |
| P4-OVH-01 | Support-free | In each part's print orientation, every face steeper than 45° from vertical and not on the bed is either a bridge supported at both ends with span at most 10 mm or a cantilever of at most 0.4 mm |
| P4-OVH-02 | Layer grid | Every horizontal face Z is a multiple of 0.2 mm within 0.01 mm |
| P4-FIT-01 | Board pocket | Intersection volume of the board keep-in solid (outline, `keepout.top`, `keepout.bottom`) with every case part is 0. Gap from PCB edge to locating features is 0.15 to 0.40 mm. At least 0.5 mm above the tallest component |
| P4-FIT-02 | Board cannot slide | The board is constrained in all six directions. Total play per axis is at most 0.8 mm before crush ribs and at most 0.1 mm once the declared ribs are counted. A stop face at least 1.2 mm thick at the `-Y` end overlaps the PCB edge by at least 3 mm and reacts plug insertion force |
| P4-FIT-03 | Mating parts | Clearance between mating walls is 0.15 to 0.30 mm. Declared crush ribs interfere by 0.10 to 0.20 mm, are at least 0.8 mm wide and 0.4 mm proud. Engagement depth at least 3.0 mm |
| P4-FIT-04 | Naming | The README uses one word for the joint that matches the geometry: `snap` requires an undercut of at least 0.5 mm; otherwise `friction` |

Interference checks use three measures together: BVH overlap pair count, exact boolean intersection volume, and minimum distance. A minimum distance on its own reports a small positive number even when one part is inside another.

### 8.3 USB-C plug, strain and service access

Dimensions are from the USB Type-C specification release 2.0: plug shell 8.25 × 2.40 mm and 6.65 mm long, overmold at most 12.35 × 6.5 mm, receptacle effective depth 6.20 ± 0.20 mm.

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P4-USB-01 | Plug envelope | A plug solid (shell 8.25 × 2.40 × 6.65 mm plus overmold 12.35 × 6.5 × 35 mm) placed fully seated on the receptacle axis has intersection volume 0 with every case part and at least 0.25 mm clearance on all four sides of the overmold |
| P4-USB-02 | Full seating | Either the receptacle mouth is within 0.3 mm of the outer case face, or the opening is at least 12.85 mm wide and 7.0 mm tall so the overmold enters. An opening that wide cannot have a closed lintel under P4-USB-05, so it is open to the parting line. A plug that stops short gives intermittent data lines, which shows up as HID dropouts |
| P4-USB-03 | Alignment | Opening centre is within 0.25 mm of the receptacle axis in X and Z, computed from `usb.x` and `usb.z_above_top` |
| P4-USB-04 | Assembly with the cable in | The opening is open to the parting line, or the opening passes the overmold, so the case can close around a plugged cable |
| P4-USB-05 | Bridge | No lintel over the opening spans more than 10 mm unsupported |
| P4-USB-06 | Reference cable | The plug solid uses the measured overmold of the cable in the bill of materials when that is larger than the specification maximum |
| P4-USB-07 | Strain path | A cable modelled as a 35 mm straight run from the overmold then a bend of radius at least four cable diameters reaches the target Mac port without intersecting the case or the Mac body |
| P4-PORT-01 | One opening | No straight line from a second USB receptacle or exposed UART pad to the exterior misses plastic. Required when P0-08 recorded a second console |
| P4-BTN-01 | BOOT and RESET | For each button, access matches `buttons.*_access`. `pinhole`: a through-hole of 2.0 to 3.5 mm whose axis is within 0.5 mm of the actuator. Otherwise at least 1.0 mm of air above the actuator so the case cannot hold it down. For the locked board both buttons are `open-case`: no ray from either actuator along `+Z` reaches the exterior, the lid comes off without tools, and both buttons can be pressed with the board still seated in the tray and the cable plugged in |
| P4-LED-01 | Status light | If `led.type` is not `none`, a ray from the LED along its axis meets a hole of at least 2.0 mm or a window skin of 0.40 to 0.60 mm |

### 8.4 Antenna

Espressif recommends at least 15 mm of clearance in all directions around the antenna inside a housing and requires testing the end product. That guidance does not mention metal or plastic by name. The thresholds below are engineering judgement.

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P4-ANT-01 | No metal near the element | The locked board's radiator is the 37.4 × 17.5 mm FPC element inside the shell. No screw, insert or magnet lies within 15 mm of it. In plan view it does not overlap the PCB, the USB receptacle, the plug shell or the USB cable, and it is at least 5 mm from each. Its own coax is exempt. For a board with an onboard antenna the same rule applies to the antenna rectangle. P4-ANT-02 to 04 measure the element, not the U.FL connector that `antenna.center` describes |
| P4-ANT-02 | Distance to the Mac | Distance from the antenna rectangle to the plane the case rests on: at least 15 mm passes, 10 to 15 mm passes with a warning that makes P5-X4 mandatory, under 10 mm fails |
| P4-ANT-03 | Orientation | The antenna end points away from or parallel to the Mac surface. The antenna is not on the face that lies against the Mac |
| P4-ANT-04 | Plastic near the antenna | Plastic over the antenna rectangle is at most 2.0 mm thick |
| P4-ANT-05 | Element and coax fit inside | The element lies flat on a named interior face with no fold or crease, so that face has at least 37.4 × 17.5 mm of flat area. The 80 mm coax has a modelled path inside the shell with at least 5 mm of bend clearance everywhere and is not pinched at the parting line. There is at least 3.0 mm of clear height over the U.FL receptacle. The shell has no coax exit: the USB-C opening is the only path from inside to outside (with P4-PORT-01) |

### 8.5 Render review

Renders are produced by a fixed script: Workbench engine, 1600 × 1200, `Standard` view transform, orthographic cameras scaled to 1.25 × the assembly diagonal, fixed colours for case, board, plug, antenna keep-out and Mac plane. Files: `01_front`, `02_rear_port`, `03_top`, `04_bottom`, `05_iso`, `06_exploded`, `07_section_usbc`, `08_section_antenna`, `09_print_orientation_<part>`. Each image is stamped with the view name, git hash and spec hash.

A reviewer answers every question with yes or no and cites the image. Any "no" or "cannot tell" fails P4-VIS-01.

1. `02`: is the whole receptacle visible and unobstructed?
2. `02`: does the opening contain the overmold outline with margin on all four sides?
3. `07`: is the plug shell fully inserted, with the overmold not touching plastic?
4. `07`: does the board sit on its supports with no overlap into a wall?
5. `07`: is there a stop behind the board opposite the connector?
6. `03` and `08`: does the antenna end point away from the Mac plane, clear of fasteners?
7. `08`: is the keep-out solid clear of the Mac plane, or is the warning from P4-ANT-02 shown?
8. `06`: is every part present and separate, with a visible retention feature for the board and for the lid?
9. `09`: are there no unsupported overhangs or long bridges?
10. `04`: is the underside flat, with nothing that stops it sitting on the Mac?
11. All views: no floating fragments, holes or flickering coincident faces?
12. Do button and light openings line up with the board features?

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P4-VIS-01 | Checklist | Twelve "yes" answers, each with an image name |
| P4-DOC-01 | Documentation matches the mesh | Every number in the case README (plug opening, wall, clearance, fastener) is asserted by a test against the exported mesh. Every image is labelled render or photo |
| P4-PRINT-01 | Tolerance coupon, **HW-only** | A printed coupon with gaps of 0.10, 0.15, 0.20, 0.25 and 0.30 mm is measured on the real printer and material, and the chosen clearance is recorded as `case.coupon_clearance` (0.10 to 0.30) in `case-esp32/board_spec.json` before the full case is printed. The script reports this as `INFO` until `--require-measured` is given, then requires it |

## 9. Phase 5: hardware arrival and the 10-minute Mac smoke test

### 9.1 Before the clock starts

| ID | Precondition | Pass criterion |
| :-- | :-- | :-- |
| P5-PRE-01 | Earlier gates | `scripts/esp32-gate.sh all --require-measured` is green on the commit being flashed |
| P5-PRE-02 | Artifacts | A directory outside the repository holds `flash_args`, `bootloader/bootloader.bin`, `partition_table/partition-table.bin` and `pikm.bin` in the layout `flash_args` refers to, the factory image, and a `SHA256SUMS` file, all from the `prod` profile of that commit. `shasum -a 256 -c SHA256SUMS` exits 0 |
| P5-PRE-03 | Origin works from the phone | The RP host name resolves from the phone on the network path it will use, and the certificate for it is publicly trusted and has at least 14 days left |
| P5-PRE-04 | Recovery kit | A wired keyboard is plugged into the Mac or within reach. The human knows the Mac password. A second known-good USB-C data cable is at hand |
| P5-PRE-05 | Secrets are staged without being read | The provisioning directory is mode `0700`. The bootstrap token file is opened only by the human. The agent token is moved to `~/.config/pikm/agent-token` with the temp-file, non-empty check, rename sequence from `AGENTS.md` step 5, and an existing token is byte-identical afterwards if the step is repeated |
| P5-PRE-06 | Mac state | Unlocked. On an Apple Silicon laptop, *Privacy & Security → Allow accessories to connect* is set so a new accessory can be approved |
| P5-PRE-07 | Board matches the contract | Calipers confirm `pcb`, `usb` and button positions within 0.2 mm of the spec, or the measured values are recorded in `board_overrides` and Phase 4 is re-run. `lock.status` is then set to `measured`. This comes before P5-PRE-01, which needs it |
| P5-PRE-08 | Lid off, antenna on | S1 and recovery step R3 need the BOOT button, which is reachable only with the lid removed, so Phase 5 runs with the board in the open tray. The FPC antenna's U.FL plug is clicked onto the board before power is applied and stays on: this board has no onboard antenna. The lid goes on after S14, and S7 is repeated with it closed to confirm the coax was not pulled off |

### 9.2 The sequence

Steps marked **H** need human hands or eyes. A step that fails stops the run and goes to the named recovery in 9.4.

S1 to S3 are untimed. They include the one irreversible step of this phase, and nobody should approve an eFuse burn against a stopwatch. The 10-minute clock starts at S4.

| Step | Time | Action | Pass criterion | On failure |
| :-- | :-- | :-- | :-- | :-- |
| S1 | untimed | **H** Hold BOOT while plugging the board's USB-C port into the Mac, then release. This forces ROM download mode whatever firmware the board shipped with | A new `/dev/cu.usbmodem*` node appears (compare the listing before and after) and `system_profiler SPUSBHostDataType` (`SPUSBDataType` on macOS 15 and earlier) lists vendor `0x303a`, product `0x1001`. Empty output is a failure | R1 |
| S2 | untimed | `esptool.py --chip esp32s3 -p <port> flash_id` with the port given explicitly | Chip is ESP32-S3. Detected flash size equals `firmware.flash_mb` | R1 |
| S3 | untimed | **H approves** `espefuse.py -p <port> summary`. If the key block for `NVS_SEC_HMAC_EFUSE_KEY_ID` is unused, burn the HMAC key (one-way step O1 in 9.5) from the same key file the provisioning tool was given | The block's key purpose reads `HMAC_UP` and the block is read- and write-protected | R6 |
| S4 | 0:00 | From the artifact directory: `esptool.py --chip esp32s3 -p <port> --after no_reset write_flash @flash_args <provision partition offset> <factory image>` | `Hash of data verified` for every region | R2 |
| S5 | 1:30 | **H** Press RESET or replug | Within 10 s the serial node from S1 is gone. `system_profiler SPUSBHostDataType` shows the expected `usb_vid` and `usb_pid` with the PiKM product string. `hidutil list` shows one keyboard and one pointer from that vendor. No serial or storage interface is present | R2, R3 |
| S6 | 2:00 | **H** If Keyboard Setup Assistant opens, choose **ANSI (US)** | Recorded as shown or not shown. Either passes | |
| S7 | 2:30 | From the Mac: `curl -fsS https://<host>:8443/health`. The request has to reach the device by the provisioned network path; the firmware drops other sources | `{"hid_ready":true}` within 60 s of S5 | R4 |
| S8 | 3:30 | Test click at `(0.02, 0.98)`. The token goes to curl on standard input so it never appears in a process list: `printf 'header = "Authorization: Bearer %s"\n' "$(< ~/.config/pikm/agent-token)" \| curl -fsS -K - -X POST https://<host>:8443/click -H 'Content-Type: application/json' -d '{"x":0.02,"y":0.98}'` | `200`. `NSEvent.mouseLocation` divided by the primary screen size, with Y flipped because AppKit measures from the bottom, is within 0.02 of `(0.02, 0.98)`, and it differed before the click | R4 |
| S9 | 4:30 | **H** copies the bootstrap token in their own terminal (`pbcopy < <file>`), opens `https://<host>` on the phone, pastes the token, types the Mac password, enrolls. The agent never opens the token file | Face ID prompts once or twice. Status shows `passkey_count: 1` and `has_bootstrap_token: false` | R5 |
| S10 | 6:00 | **H** Lock the Mac with the phone's **Lock Mac** button | `ioreg -n Root -d1` shows `CGSSessionScreenIsLocked` within 3 s | R4 |
| S11 | 6:30 | **H** Tap **Unlock Mac** once, with the Lock Screen showing | `CGSSessionScreenIsLocked` is gone within 10 s. No stray characters. **Stop after two failed attempts** | R7 |
| S12 | 7:30 | **H** runs `tccutil reset AppleEvents com.apple.Terminal`, then `osascript -e 'tell application "System Events" to count processes'` in Terminal. The agent screenshots the Automation prompt and posts one click on **Don't Allow** | The `osascript` command exits non-zero within 5 s of the click. Choosing Don't Allow leaves the Mac's privacy settings as they were | R4 |
| S13 | 8:30 | **H** Lock again. The agent runs `pmset displaysleepnow` and waits 5 s. **H** taps **Unlock Mac** | `CGSSessionScreenIsLocked` is gone within 10 s. This exercises the wake tap and its 0.8 s settle | R7 |
| S14 | 9:30 | `curl -fsS https://<host>:8443/health`, then list `/dev/cu.*` and run `system_profiler SPUSBHostDataType` | Health is true. No `/dev/cu.usbmodem*` node exists that was absent before S1, and no `0x303a:0x1001` device is listed, so the running firmware offers no flashing interface | R3 |
| P5-POST-01 | after | **H** moves the provisioning directory (TLS private key, HMAC key file, Wi-Fi password, factory image, bootstrap token) to another device they control and deletes it from the Mac | Listing the provisioning directory fails. Only `~/.config/pikm/agent-token`, mode `0600`, remains. A process on the Mac holding the TLS key could impersonate the origin to the phone; this is the ESP32 form of "revoke the setup agent's SSH key" | |

The smoke test passes when S4 to S14 each pass on the first attempt and S14 completes within 10:00.

### 9.3 Extended bring-up, same day

These need more than ten minutes or a second enrollment. They close the HW-only items.

| ID | Check | Pass criterion |
| :-- | :-- | :-- |
| P5-X1 | All 95 characters | Enroll a second passkey whose sealed secret is the 95 printable ASCII characters in order. With a text editor focused, tap Unlock. The typed line equals the expected string exactly. With an ISO answer in Keyboard Setup Assistant, `` ` `` and `~` would differ |
| P5-X2 | Report timing | A USB capture or a host-side HID listener shows at least 25 ms between a press and its release and between a release and the next press. A password containing `aa11!!` is not merged |
| P5-X3 | FileVault pre-boot | Restart the Mac with FileVault on. At the pre-boot prompt, tap Unlock from the phone. The Mac boots to the desktop. This checks boot-protocol behaviour, device restart after a power dip, and the network path while the Mac is down. No source confirms that a TinyUSB boot keyboard works at this prompt on Apple Silicon, so this is the first time it is known |
| P5-X4 | Radio in place | With the device in its case in its final position on the Mac, the RSSI the access point reports for the device's MAC address is no worse than -70 dBm and within 6 dB of the bare board held in free air at the same spot. Zero failed health checks over 30 minutes at one request per 10 s. The `prod` firmware has no console and reports no RSSI itself |
| P5-X5 | Suspended host | Put the Mac to sleep, wait 5 minutes, tap Unlock. Record whether the bus was suspended and whether the host had enabled remote wakeup. Pass if the Mac unlocks, or if the request returns `503` within 5 s and types nothing. A password typed late, after the host resumes, is a failure |
| P5-X6 | Unplug during typing | Pull the cable mid-password. On replug the device sends nothing until a new request, and no key is held |
| P5-X7 | Soak | 100 unlock and lock cycles and 500 clicks. Every health poll returns `hid_ready: true`, and the device's USB location and registry entry in `ioreg` are the same at the end as at the start, so it never re-enumerated. Heap cannot be read from the `prod` firmware; the heap budget is closed by P3-MEM-01 |
| P5-X8 | Reflash procedure | Hold BOOT, tap RESET, confirm the `0x303a:0x1001` device appears, flash the same artifacts, press RESET. The enrolled passkey still unlocks and the agent token still works |
| P5-X9 | Mac cannot read the device | From the Mac with the HID firmware running, `esptool.py read_flash` finds no port. Record separately what is reachable with BOOT held; without the steps in 9.5 that is the whole flash |
| P5-X10 | Thermal | After 60 minutes idle on a powered-on Mac with the lid closed, a thermocouple taped to the shield can reads at most 65 °C. The case has no vents. The 65 °C figure is a reviewer's reading of the ESP32-S3R8 ambient limit; confirm it against the datasheet before relying on it |
| P5-X11 | Accessory approval on a laptop | On an Apple Silicon laptop: lock the Mac, replug the device, confirm it still types at the Lock Screen. Record the behaviour after the Mac has been locked for three days, when macOS may ask for approval again |

### 9.4 Recovery

| ID | Situation | Action |
| :-- | :-- | :-- |
| R1 | Nothing enumerates, or the wrong chip answers | Check that the cable carries data and that it is in the native USB port, not a UART-bridge port. Try the second cable. Do not run any flash command until S1 passes |
| R2 | Flashed, but the device is still the serial device | A reset over USB-Serial/JTAG does not re-read the strapping pins. Press RESET or unplug and replug |
| R3 | Need to reflash a device that is running HID firmware | Hold BOOT, tap RESET, release BOOT (or hold BOOT while plugging in). Confirm `0x303a:0x1001`. Flash. Press RESET |
| R4 | HID enumerates but the network, click or lock fails | First open the lid and check the U.FL antenna plug is seated. Then reflash the `prod` artifacts with R3. If it still fails, flash the last known-good bootloader and app only, which keeps NVS. A positive generation below the last spent one fails startup. Generation zero closes enrollment on firmware supporting `--disable-bootstrap`. Older firmware rejects zero. Never fix forward on the Mac under test |
| R5 | Enrollment fails or the passkey is lost | Re-run the provisioning tool with a generation higher than the last positive generation used and with the current agent token file passed in, otherwise the agent token is rotated and the Mac's copy stops working. Write only the factory partition with R3 and enroll again. The old bootstrap token is dead. Passkeys already enrolled stay enrolled; removing a lost one needs R10 |
| R6 | An eFuse step shows an unexpected value | Stop. Do not burn anything else. Record `espefuse.py summary --format json --file` and escalate. A wrong key purpose cannot be undone; the remedy is another key block or another board |
| R7 | Unlock typed the wrong thing, or nothing | Stop after two failed attempts to avoid a macOS lockout delay. Unlock with the wired keyboard. Check the input source is US and the Keyboard Setup Assistant answer was ANSI. Run P5-X1 before trying the real password again |
| R8 | Keys repeat or the pointer runs away | Unplug the cable. That is the kill switch. Then R3 |
| R9 | The device hangs | The watchdog should reboot it within its timeout. If not, a human must unplug it: an Apple Silicon port cannot be power-cycled from software |
| R10 | Full reset | Enter download mode with R3, run `erase_flash`, then S4 onward with a freshly made factory image. This destroys every enrolled passkey, the sealed password, both token hashes, and the provisioned TLS key and Wi-Fi credentials. eFuses are untouched, so the same HMAC key file is needed to build the new factory image. Needs the owner's approval (O6) |

### 9.5 One-way steps

None of these are run by a gate script. Each needs the owner's explicit approval for the specific unit.

| ID | Step | Consequence |
| :-- | :-- | :-- |
| O1 | Burn the `HMAC_UP` key into `BLOCK_KEY<n>` | Uses one of six key blocks for good. Required for encrypted NVS. Must happen before O2, because Secure Boot locks eFuse read-protection on first boot and the key could then no longer be protected |
| O2 | Enable Secure Boot v2 (`secure` profile first boot) | Permanent. Disables JTAG. The ROM's USB-OTG download path stops working. Only signed images boot |
| O3 | Enable flash encryption in release mode | Permanent. Plaintext flashing no longer works. With no OTA slot and a device-generated key, the unit can never be updated |
| O4 | ROM download-mode fuse, chosen in the `secure` build (P2-SEC-05) | Permanent, and burned automatically on the first `secure` boot together with O2 and O3. It is not a later step. Secure download mode leaves esptool able to write flash but stops read-back and all of espefuse, so R6's summary no longer works. Disabled download mode ends esptool and espefuse access for good |
| O5 | Burn `USB_PHY_SEL`, `DIS_USB_SERIAL_JTAG` or `DIS_USB_JTAG` | Permanent. Changes or removes the wired flashing path. Flash encryption write-protects these fields on first boot, so any that are wanted must be burned before O3 |
| O6 | `erase_flash` | Not a fuse, but it destroys the vault and the provisioning data (R10) |

Order when all are approved: O1, O5 (if any), then O2, O3 and O4 together on the first `secure` boot. The owner approves the exact `secure` configuration, including the O4 choice, before that boot. Rehearse the whole order with P2-SEC-08 first.

## 10. Honest limits compared with the Pi

- **One address space.** On the Pi, a bug in the agent service yields clicks. On the ESP32-S3, code execution anywhere (the agent parser, the TLS stack, the Wi-Fi stack) yields the keyboard interface, the vault ciphertext, and the password in RAM at the next unlock. P2-ISO and the fuzzing in P1-WA-10 reduce the chance of such a bug. They are not a boundary. Do not describe the ESP32 lanes as "OS-isolated".
- **What still holds.** The password is sealed by a key that only the phone's passkey can derive. A stolen or dumped device does not reveal it.
- **The cable is a privileged channel.** With default eFuses, anyone who can hold BOOT while the device is plugged into a computer can read and rewrite the flash. The Pi equivalent was "revoke the setup agent's SSH key". The ESP32 equivalent is section 9.5, and it is irreversible.
- **Shared fate.** A crash in one lane restarts both.
- **One source rule for both lanes.** The firmware accepts connections only from the provisioned router address, on both ports. It cannot tell the Mac from the phone behind that router, so keeping the Mac off the unlock port still needs a rule on the router path (D10). Unlike the Pi, whose listeners were loopback-only behind Tailscale (AGENTS.md rule 4), these listeners are on the Wi-Fi network behind that filter, and a publicly trusted certificate puts the host name in Certificate Transparency logs.
- **AGENTS.md rules 1 and 2 carry over unchanged.** The Mac password is typed only on the phone, and no agent reads the bootstrap token (S9). Rule 3 cannot carry over: there are no separate users or devices to isolate.

## 11. Top Pi pitfalls this pipeline prevents

1. **A key or lockout state on the device.** The device stores ciphertext and a public key. There is no failure counter to trip. (P1-VAULT-05, P1-CHAL-09)
2. **Replay and cross-action reuse.** Challenges are MAC-bound to action and origin, expire on a monotonic clock, and are spent only after verification. (P1-CHAL)
3. **A click landing in the middle of a password.** One arbiter serializes both lanes; inhibit is a held flag and a deadline. (P1-ARB, P3-E2E-08)
4. **Wrong characters from a layout mismatch.** The table is tested for all 95 characters on host, in QEMU and on the real Mac; the setup step says ANSI (US). (P1-HID-01, P3-E2E-04, P5-X1)
5. **A stuck key or a late-typed password.** Releases run in a cleanup path with their own deadline; reports are never queued. (P1-HID-06, P1-HID-07, P5-X5, P5-X6)
6. **Tokens in a transcript, or a token file truncated by a failed copy.** Tokens are generated on the trusted side, only hashes reach the device, and the copy is temp-file then rename. (P5-PRE-05, P3-LOG-01)
7. **Re-provisioning that silently wipes or reissues credentials.** Reflashing the app keeps the vault; a new enrollment needs an explicit generation bump. (P3-PERSIST-03, R5)
8. **A changed host name invalidating every passkey.** The host name is a field of the board contract, fixed before any enrollment. (P0-09, P5-PRE-03)
9. **A configuration line that looks set but is not in effect.** Gates read the generated configuration, and one profile never shares a build directory with another. (rule 2, P2-CFG)
10. **Flashing the wrong device or the wrong port.** The port is explicit and the chip and flash size are checked before any write. (P5-S1, P5-S2)
11. **A board that hangs where no human can reach it.** Watchdogs must be on and must reset; every step that needs hands is marked. (P2-CFG-10, R9)
12. **A case that was never checked against the board, the plug or a printer.** Board, plug and antenna solids are tested against the exported meshes, and a coupon is printed before the case. (P4-FIT, P4-USB, P4-ANT, P4-PRINT-01)
13. **Documentation that drifts from the artifact.** Every number in the case README is asserted against the mesh. (P4-DOC-01)

New on this platform, with no Pi precedent: the reflash port disappears once the firmware runs (P0-07, R3), the USB port exposes a flash interface in download mode (9.5), and QEMU cannot see USB at all (7.1).

## 12. Open contract decisions

The orchestrator should confirm these once hardware is locked. Each one changes a gate.

| # | Decision | Why it matters | Default assumed here |
| :-- | :-- | :-- | :-- |
| D1 | Board (**final, 2026-12-23**) | Seeed Studio XIAO ESP32S3, SKU `113991114`, `ESP32-S3R8`. The TinyS3[D] detour is closed | Locked. See "What has to change back" in section 4 |
| D1a | Ready light inside a closed puck | The XIAO's LED is a plain GPIO on 21, which the firmware supports. The case has no opening except USB-C | Decide whether the lid gets a thin light window (P4-LED-01) or the light is simply not visible. Until then P4-LED-01 is red |
| D1b | Is a sealed puck acceptable for flash readout? | With both buttons behind the lid, reaching download mode needs the lid off. That is the intended barrier, and it is friction, not security: section 9.5 is still the only real protection | As locked |
| D2 | How the phone reaches a trusted HTTPS origin | WebAuthn refuses IP addresses and untrusted certificates. MicroLink gives a tailnet address but no certificate. A helper node that terminates TLS would see every assertion and the vault key | A public DNS name with a publicly trusted certificate provisioned to the device, reached through a Tailscale subnet router. Who renews the certificate, and where the DNS credential lives, is undecided. If it lives on the Mac being unlocked, the boundary is weaker than the Pi's |
| D3 | Certificate renewal | Certificates last 90 days today and are moving to 45. The device has no clock and cannot notice expiry; the symptom is that WebAuthn stops working | An external monitor and a renewal that rewrites the factory partition. Needs a gate of its own |
| D4 | USB vendor and product ID | Decides whether macOS treats the device as new, and so whether Keyboard Setup Assistant and accessory approval appear. The Pi's `1d6b:0104` belongs to the Linux Foundation | TinyUSB's default `303A:4008`, shared with every other two-HID TinyUSB device. A dedicated Espressif PID is available on request |
| D5 | Secure Boot, flash encryption and download-mode policy | Irreversible, and with the current single-app partition table and no OTA, release-mode encryption means the unit can never be updated | Not burned in Phase 5. `secure` is built and rehearsed only |
| D6 | OTA slots | Needed for any update after D5, and for rollback | None. The current layout has one 3 MB app partition. The locked board's 8 MB fits two app slots |
| D7 | Which eFuse block holds the HMAC key | Six blocks are shared between Secure Boot digests, flash encryption and HMAC | Block 0 |
| D8 | Wake strategy | A Shift tap cannot reach a host whose bus is suspended; that needs USB remote wakeup, which works once per suspend and only if the host enabled it | Shift tap only, as on the Pi. P5-X5 measures whether that is enough |
| D9 | Behaviour when typing fails mid-password | The Pi leaves a partial password in the field | Fail with `503`, clear inhibit, send nothing further. Whether to send a select-all and delete is open |
| D10 | Mac to unlock-port separation | The Pi used a Tailscale ACL | A source-address rule on the subnet router or in firmware. Needs a P5 check once chosen |
| D11 | BOOT access on the assembled unit | Exposed is convenient for reflashing and is also the way in for flash readout | Reachable only by opening the case |
| D12 | Where the FPC element sits | The element is larger than the board and has to lie flat inside a 47 mm puck, clear of the PCB, the USB plug and any metal, and away from the Mac. The 15 mm and 6 dB figures are judgement | On the inside of the lid, on the side away from the Mac. Thresholds as in P4-ANT and P5-X4. P5-X4 is mandatory for this design, because an antenna folded into a small closed shell next to an aluminium Mac cannot be judged from geometry |
| D13 | Contract files must return to the XIAO | `case-esp32/board_spec.json` selects `tinys3d`, and the `xiao-esp32s3` preset still says `pinhole` access. Both tracks need the values in section 4 | Case and firmware tracks. The exact JSON is in section 4 |
| D14 | Gate IDs in the tracks' tests | The script runs the real suites (`esp32/tests/test_host.py`, `test_provision.py`, `test_phone.mjs`, `e2e_qemu.py`, `case-esp32/test_case.py`) and reads `case-esp32/verification.json`. None of them names a gate, so most gates can only be `MAP` or `TODO` | To turn a gate green: put its ID in a test name (`test_p1_hid_07_...`), or print `p3_e2e_07 ok`-style lines from the end-to-end script, or emit `case-esp32/gates.json`. Then audit each `MAP` row against its criterion and delete it from `ALIASES` |
| D15 | Budgets | The 85 %, 60 % and 40 KB figures are placeholders until the first full `prod` build is measured | Ratchet after first green build |
