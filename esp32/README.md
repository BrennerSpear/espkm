# ESPKM on the Seeed Studio XIAO ESP32S3

This is a separate ESP-IDF firmware target. It presents a boot keyboard and an absolute pointer on the same native USB-C port. A verified passkey authorizes each keyboard action. A separately provisioned bearer token can click and report Mac state.

**Hardware validation is pending.** Use synthetic credentials until the [physical smoke test](BRINGUP_SMOKE_TEST.md) passes. ESPKM types into the focused field. It cannot determine focus or confirm that a login succeeded. Keep both HTTPS ports private.

## Board and build profiles

The default is the standard [Seeed Studio XIAO ESP32S3](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/), SKU `113991114`, with the ESP32-S3R8. Seeed’s [ESP-IDF guide](https://wiki.seeedstudio.com/xiao-esp32s3-freertos/) specifies octal PSRAM. Espressif’s [XIAO pin definitions](https://github.com/espressif/arduino-esp32/blob/master/variants/XIAO_ESP32S3/pins_arduino.h) identify the user LED and UART pins. The [board definitions](main/board_config.h) check the effective IDF settings.

**Snap the included FPC antenna onto the U.FL socket before connecting power, even for a bare-board desk test.** Follow [Seeed’s antenna fitting instructions](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/#installation-of-antenna). Use a USB-C data cable. Route the entire antenna and lead inside the puck without pinching the cable or loading the connector, then repeat the Wi-Fi check with the lid closed. Physical fit and radio performance still need validation.

| Parameter | XIAO ESP32S3 setting |
| --- | --- |
| Flash | 8 MiB QIO, 80 MHz on hardware |
| PSRAM | 8 MiB octal (OPI), 80 MHz, capacity checked at boot |
| Antenna | Supplied U.FL FPC, no RF switch, `CONFIG_ESPKM_ANT_SWITCH_GPIO=-1`. GPIO38 stays untouched. |
| Orange user LED | GPIO21 active-low, HIGH during initialization and LOW after both HTTPS listeners start |
| UART0 | TX GPIO43 (D6) and RX GPIO44 (D7), consoles disabled on hardware |
| Native USB OTG | D− GPIO19, D+ GPIO20, fixed by the internal PHY. TinyUSB VID:PID `303a:4008` |
| HTTPS | Phone 443, pointer 8443, configurable and required to differ |

[Startup](main/main.c) preloads the inactive LED level before enabling output. The orange LED indicates that both servers started. Check the phone’s HID status and the Mac’s USB inventory separately. The LED cannot confirm USB enumeration, current connectivity or login success.

For another ESP32-S3, disable `ESPKM_BOARD_XIAO_ESP32S3` in [Kconfig](main/Kconfig.projbuild), select the actual flash and PSRAM settings in IDF, check [partitions.csv](partitions.csv), and set the LED pin and polarity. Use `-1` for no discrete LED. Boards need an exposed native OTG port. A USB-to-UART bridge cannot carry these HID reports. A board with an RF switch would also need board-specific startup code.

## Build and test

Tested on macOS arm64 with ESP-IDF v5.5.7, Python 3.12, Xtensa GCC 14.4.0, [esp_tinyusb 3.0.1](https://components.espressif.com/components/espressif/esp_tinyusb/versions/3.0.1), Node 24 and [Espressif QEMU](https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32s3/api-guides/tools/qemu.html) `esp_develop_9.2.2_20260417`. Use the supported IDF Python environment, including its cryptography, esptool and NVS generator packages. To reproduce the user-local installation with Python 3.12 on PATH, run the following once.

```sh
mkdir -p "$HOME/esp"
export IDF_TOOLS_PATH="$HOME/esp/esp-tools"
git clone --branch v5.5.7 --depth 1 --recursive --shallow-submodules \
  https://github.com/espressif/esp-idf.git "$HOME/esp/esp-idf-v5.5.7"
cd "$HOME/esp/esp-idf-v5.5.7"
python3 tools/idf_tools.py --non-interactive install --targets=esp32s3
python3 tools/idf_tools.py --non-interactive install cmake ninja qemu-xtensa
python3 tools/idf_tools.py --non-interactive install-python-env
. ./export.sh
```

Start the rest of the commands in the repository’s `esp32/` directory. On the original build host, `. "$HOME/esp/use-idf.sh"` activates the installation. Elsewhere, set `IDF_TOOLS_PATH` as above and source `"$HOME/esp/esp-idf-v5.5.7/export.sh"`. Use a fresh build directory per profile. IDF keeps existing `sdkconfig` values when defaults change.

```sh
python -m pip install -r tests/requirements.txt
cmake -S tests -B build-host -G Ninja
cmake --build build-host
python tests/test_host.py
python tests/test_provision.py
node tests/test_phone.mjs

idf.py -B build-prod -D SDKCONFIG="$PWD/build-prod/sdkconfig" \
  -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.prod.defaults' build
idf.py -B build-qemu -D SDKCONFIG="$PWD/build-qemu/sdkconfig" \
  -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.qemu.defaults' build
python tests/check_profiles.py
python -u tests/e2e_qemu.py --stress
python -u tests/test_power_loss.py
```

The host tests compile the firmware’s C crypto, WebAuthn and report code against IDF’s Mbed TLS. They compare with Python cryptography, fixed vectors and an [independent USB report and timing fixture](tests/hid_reference.py) without opening a USB device. The phone test runs the embedded JavaScript with real WebCrypto and synthetic WebAuthn and DOM objects, including the second-prompt PRF path.

The profile check inspects the generated settings, partition tables, linked symbols and USB device and interface descriptors. It also invokes the Xtensa preprocessor on twelve deliberately incompatible configurations, including a GPIO38 RF switch, incorrect LED polarity and quad PSRAM, to verify that the firmware rejects them.

The E2E runner boots the actual Xtensa binary with `qemu-system-xtensa -M esp32s3`, 8 MiB flash, 8 MiB octal PSRAM and OpenETH. Each successful boot must report 8,388,608 bytes of PSRAM, the GPIO21 LOW command and no antenna switch. Restricted SLIRP forwards two dynamic loopback ports to guest 443 and 8443. Each run creates a fresh trusted test certificate, synthetic authenticator, encrypted provisioning partition and virtual eFuse file in a temporary directory. It checks both TLS listeners, registration, same-flash power cycles, QMP reset, app-only reflash, signed actions, replay, counters, pointer inhibition, exact UART frames and credential rotation. Use `--build /path/to/build-qemu` for an external build. The optional `--stress` flag adds 200 rejected assertions, a 200-character unlock with concurrent clicks, and rate-limit checks.

The separate power-loss test kills its own emulator at the enrollment pre-commit marker, after a successful response and at 18 seeded offsets. It reboots from each interrupted flash image and verifies either a usable credential with a spent token or an empty vault with a valid token. Every acknowledged enrollment must survive. Hardware brownouts still need a physical test.

### Verified on the emulator

The 2026-12-25 run passed 23 host tests, four offline provisioning tests and all three phone scenarios. The S3 binary served verified TLS 1.2 on both ports, rejected plain HTTP and preserved the vault across process restart, QMP reset and app-only reflash. The trace matched all 38 keyboard frames for the short unlock and all 21 pointer frames. During the 200-character unlock, 107 attempted clicks received HTTP 423. The rate-limit test then received HTTP 429 without an extra report.

Free internal heap held at 244,203 bytes across 200 rejected signatures. The internal heap low-water mark was 203,264 bytes during that boot. Of 20 power cuts, three left the registration committed and 17 rolled back. Eight rolled back after flash had changed. Both acknowledged enrollments survived and no trial split the credential from its token state. Counts and heap values vary with emulator timing.

**Never flash the QEMU build.** `CONFIG_ESPKM_HID_MOCK=y` logs every synthetic keystroke as an `ESPKM_HID` UART frame with hex and decoded fields. It also logs heap measurements. There is no network inspection endpoint. QEMU uses DIO because the tested S3 flash model failed to latch the QIO enable bit before app startup. All three hardware profiles use QIO. The emulator cannot verify physical USB, the orange LED or Wi-Fi reception with the FPC antenna installed.

For hardware builds, check `CONFIG_ESPTOOLPY_FLASHMODE_QIO=y` in the generated `sdkconfig`. Seeing `--flash_mode dio` in the generated flash arguments is expected. [ESP-IDF starts the bootloader in DIO and switches to QIO during initialization](https://github.com/espressif/esp-idf/blob/v5.5.7/components/esptool_py/Kconfig.projbuild#L76-L83).

### Additional builds

The secure overlay is an **unsigned build and inspection target**. Do not flash it. The signature check uses a fresh temporary RSA-3072 key to sign and verify disposable copies of both images, leaving the build outputs untouched.

```sh
idf.py -B build-secure -D SDKCONFIG="$PWD/build-secure/sdkconfig" \
  -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.prod.defaults;sdkconfig.secure.defaults' build
python tests/check_profiles.py --secure
```

The optional [MicroLink v2.3.0](https://github.com/CamM2325/microlink/tree/v2.3.0) component is external. Keep its environment variable scoped to that build. Use the same variable when reconfiguring or running `idf.py size` there.

```sh
git clone --depth 1 --branch v2.3.0 https://github.com/CamM2325/microlink.git \
  "$HOME/esp/microlink-v2.3.0"
test "$(git -C "$HOME/esp/microlink-v2.3.0" rev-parse HEAD)" = b454b160c47c33d2c59f0230964bfbda0a409945
ESPKM_MICROLINK_DIR="$HOME/esp/microlink-v2.3.0" idf.py -B build-microlink \
  -D SDKCONFIG="$PWD/build-microlink/sdkconfig" \
  -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.prod.defaults;sdkconfig.microlink.defaults' build
python tests/check_profiles.py --secure --microlink
```

## Networking and memory

**Use a Tailscale subnet router for first bring-up.** Assign the board a fixed IPv4 lease on an isolated 2.4 GHz WPA2/WPA3 network. Advertise only its /32 on a trusted [Tailscale subnet router](https://tailscale.com/docs/features/subnet-routers) and retain source NAT. Permit the owner’s phone to reach TCP 443 and the pointer client to reach TCP 8443. Deny the Mac access to 443. Keep the router independent of the Mac being unlocked so it works at preboot. Restrict the board VLAN to the router, block WAN forwarding, and avoid public ingress and Funnel.

The firmware checks the configured private router source address in lwIP before TLS and again on the accepted socket. SNAT hides the original peer. The router, its ACLs and the local segment are part of the trust boundary. Use private DNS for a stable hostname you control, with a trusted certificate provisioned on the board. [Let’s Encrypt DNS-01](https://letsencrypt.org/docs/challenge-types/#dns-01-challenge) works without opening a public HTTP port. Keep DNS credentials and renewal automation off the board. A private CA also works if all clients trust it.

Resolve the hostname and verify the certificate on the phone before enrollment. Advertising a subnet route does not give the board its own MagicDNS name or [Tailscale machine certificate](https://tailscale.com/docs/how-to/set-up-https-certificates). Treat a proposed `.ts.net` hostname as provisional until its DNS and certificate ownership are established. Changing the RP hostname requires new passkeys.

**MicroLink is experimental.** `CONFIG_ESPKM_TAILSCALE_MICROLINK` joins the tailnet directly using an encrypted, separately provisioned node auth key. Configure a narrowly tagged node, restrict peers and ACLs, and point private DNS at the node’s VPN IPv4. The integration waits for SNTP and a connected node. It requires verified DERP and control-plane TLS, packet filtering and the WireGuard interface. It disables the component’s configuration web server and subnet routing. It still needs the HTTPS certificate, Wi-Fi and outbound connectivity. It compiled against the pinned source. Real tailnet enrollment, reauthentication, key expiry, roaming, relay fallback and ACL behavior remain unverified. Keep the router profile as the deployment default.

Measured from `espkm.map` with `esp_idf_size` and the built binaries on 2026-12-25, in bytes. Each partition has 3,145,728 bytes available for the app. DIRAM capacity in the linker report is 341,760 bytes. The dedicated 16,384-byte IRAM region is fully assigned in each profile.

| Profile | App binary | Bootloader | Static DIRAM | Unassigned DIRAM |
| --- | ---: | ---: | ---: | ---: |
| Router / TinyUSB | 806,752 | 14,560 | 121,375 | 220,385 |
| MicroLink / TinyUSB | 1,027,600 | 14,560 | 132,867 | 208,893 |
| Secure router, unsigned | 851,968 | 24,576 | 121,487 | 220,273 |
| QEMU / OpenETH | 553,168 | 20,560 | 80,123 | 261,637 |

MicroLink adds 220,848 app bytes and 11,492 static DIRAM bytes. All hardware profiles allocate two 16 KiB HTTPS task stacks and a 4 KiB USB task stack. Each listener accepts one open TLS connection. MicroLink adds [four task stacks](https://github.com/CamM2325/microlink/blob/v2.3.0/components/microlink/include/microlink_internal.h#L65-L77) totaling 43,008 bytes, a 16-peer cap, a 524,288-byte HTTP/2 map buffer and a 524,288-byte JSON limit. The initial map [compacts JSON in place](https://github.com/CamM2325/microlink/blob/v2.3.0/components/microlink/src/ml_coord.c#L2120-L2129). That path uses one buffer. The overlay puts Mbed TLS allocations in PSRAM. The default router uses internal Mbed TLS allocations. Both enable Wi-Fi/lwIP PSRAM allocation and reserve 32 KiB of internal memory for internal-only users.

These are static and configured budgets. Actual Wi-Fi, peer-map and TLS peaks depend on workload. Measure minimum free internal heap, largest block, PSRAM and stack margins on the real board with both listeners active, especially during relay reconnects. QEMU’s OpenETH figures cannot establish that budget.

## One-time upgrade to ESPKM

The renamed firmware changes the runtime NVS key derivation, namespace, vault format, passkey user handle and PRF/HKDF inputs. Existing vaults cannot migrate. Before the first boot, confirm that you have an independent way to log in and a valid enrollment token. If enrollment is disabled or the token is unavailable, prepare fresh provisioning with a higher positive generation and the same host and HMAC key.

On the first flash of this version, erase **only the runtime `nvs` partition** (`0x21000`, length `0x20000` in [this layout](partitions.csv)). Preserve `provision` and the eFuse key. Re-enroll the passkey once and verify access. Erasing runtime NVS deletes all enrolled credentials and clears the record of spent tokens. Preserve it on subsequent updates.

## Provision a device privately

Use a trusted offline workstation. Before preparing a board, plan its [NVS encryption](https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32s3/api-reference/storage/nvs_encryption.html) and fuse allocation. This firmware expects a unique 32-byte `HMAC_UP` key in KEY0, with key read/write and purpose write protection. Keep the original material in protected offline storage for later provisioning. The app refuses unprotected or missing keys. It does not generate them on the device.

[The provisioning tool](tools/provision.py) takes file paths. It never contacts hardware. Use a fresh private output directory outside the checkout. Supply an unencrypted P-256 or RSA private key, a leaf-first certificate chain for the exact hostname, the per-device HMAC key, an SSID file and a Wi-Fi passphrase file. The last two files contain a single value apiece. No Mac password goes into provisioning.

```sh
PRIVATE="$HOME/private/espkm-board"
python tools/provision.py --output "$PRIVATE/new-device" \
  --host espkm.example.com --generation 1 --router 192.168.50.1 \
  --cert "$PRIVATE/fullchain.pem" --key "$PRIVATE/privkey.pem" \
  --hmac-key "$PRIVATE/hmac-up.bin" --ssid-file "$PRIVATE/ssid" \
  --wifi-password-file "$PRIVATE/wifi-psk"
```

For the optional native build, replace `--router` and its value with `--microlink-key-file "$PRIVATE/node-auth"`. Keep the source files, generated data and temporary storage private. The new directory is mode 0700 and the following files are mode 0600.

| Output | Destination |
| --- | --- |
| `factory.bin` | Encrypted 64 KiB `provision` partition at `0x11000`, [read-only to firmware](https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32s3/api-guides/partition-tables.html#flags). Replace only this region to renew provisioning. |
| `bootstrap.token` | Omitted with `--disable-bootstrap`. Otherwise for one enrollment on the owner’s trusted device. Keep it away from agents and transcripts. |
| `agent.token` | Trusted pointer client only, e.g. `~/.config/espkm/agent-token`. Never copy the bootstrap token to this client. |

The bootloader starts at `0x0`, partition table at `0x10000`, mutable encrypted NVS at `0x21000` (128 KiB) and factory app at `0x50000`. Use the build’s flash layout and the separate encrypted provisioning image on a prepared board. Preserve mutable NVS on routine updates after the [one-time upgrade](#one-time-upgrade-to-espkm). There is one app slot and no OTA updater. The firmware intentionally has no network provisioning, reset or raw-keyboard route.

After enrollment, use `--disable-bootstrap` in place of `--generation` and omit `--bootstrap-file` to close enrollment. Keep the same host and HMAC key, and pass `--agent-file` to retain pointer access. The new image stores generation zero and a random 32-byte placeholder hash. It takes effect only after replacing `provision` on firmware that supports generation zero. Existing passkeys keep working. Erasing mutable NVS loses those passkeys but leaves enrollment closed while this image remains installed.

For TLS renewal, repeat `--disable-bootstrap` if enrollment is closed. Otherwise reuse the same positive generation and `--bootstrap-file` for a pending enrollment. A spent token can become usable again if mutable NVS is erased or rolled back while the original provisioning image remains installed. To reopen enrollment, issue a fresh token with a generation higher than the last one used. A different RP or a positive generation below the spent generation fails startup. Omit `--agent-file` to rotate the pointer token. Back up the manufacturing inputs securely and plan for renewal and recovery before disabling physical updates.

## Security boundary and protocol

| Listener | Routes | Authorization |
| --- | --- | --- |
| Phone | `GET /`, `GET /api/status` | Private network. Reject `Authorization` headers. |
| Phone | `POST /api/enroll/options`, `POST /api/enroll` | Exact browser Origin and one-time bootstrap token. |
| Phone | `POST /api/assert/options`, `POST /api/unlock/options`, `POST /api/unlock`, `POST /api/lock` | Exact Origin. Options bind the action. Unlock and lock each require a fresh verified assertion. The unlock-options alias accepts `{}`. |
| Agent | `GET /health` | Private network. Reject any Origin, including an empty header, on every agent route. |
| Agent | `POST /click`, `POST /state` | Scoped bearer token verified against its SHA-256 digest. |

The two synchronous HTTPS server tasks use separate route tables and control ports. The [pointer handler](main/agent.c) has no keyboard, vault, NVS or raw USB imports. The linked-object check enforces that property. **FreeRTOS tasks share memory.** A firmware memory-corruption bug can cross this boundary.

The phone uses the [WebAuthn PRF extension](https://www.w3.org/TR/webauthn-3/#prf-extension) with `espkm-vault-v1`. It derives 32 bytes with HKDF-SHA256, empty salt and info `espkm-vault-v1/aes-256-gcm`. It seals 1–1024 printable US ASCII bytes using AES-256-GCM, a random 12-byte IV, the raw credential ID as AAD and a 16-byte tag. Enrollment sends `encrypted_secret` and the WebAuthn credential. Unlock sends the fresh assertion and `key_b64` over TLS. Lock sends no decryption key. The firmware verifies the signature before decrypting and wipes its key and plaintext buffers with `mbedtls_platform_zeroize`. Browser strings and TLS internals cannot offer the same explicit erasure guarantee.

Only ES256 EC2/P-256 credentials with `none` attestation are offered. Verification checks the exact origin, RP hash, ceremony type, challenge, presence, verification, backup flags, credential ID, signed data and counter. New credentials pin backup eligibility at registration. Older credentials retain the original flag checks. A nonzero count must advance. Counters of zero on both sides are supported. Each 40-byte challenge binds a nonce and five-minute boot-relative expiry to the action and origin by truncated HMAC-SHA256. Issuance allocates no server entry. A 64-entry replay cache records verified spends. Saturation rotates the key and invalidates outstanding challenges. Reboot also invalidates them.

One encrypted NVS blob holds up to four credentials and their sealed secrets, public PRF salt, RP hash, counters and consumed generation. Enrollment updates it in a single commit. Provisioning stores token hashes only. Runtime NVS uses separate HKDF-derived XTS keys. NVS encryption cannot prevent physical erase or rollback of an older flash image. Revoke old tokens promptly.

The USB interfaces have no report IDs. The 8-byte boot keyboard uses Shift wake, an 800 ms wake delay and 25 ms press/release intervals. Lock sends Control–Command–Q. The 6-byte pointer uses normalized `x` and `y` in [0, 1], rounded to 0–32767, left or right and an additional middle button, plus optional `double`. A burst of eight clicks refills at four per second. Double costs two. A mutex and inhibit flag cover the whole unlock, including a 150 ms settle period. Concurrent clicks return 423. State accepts `locked` or `unlocked` and expires after 45 seconds. It never authorizes an action.

### Before irreversible lockdown

`sdkconfig.prod.defaults` reserves native USB for TinyUSB. It disables both consoles, the [USB Serial/JTAG peripheral at application startup](https://github.com/espressif/esp-idf/blob/v5.5.7/components/esp_system/port/soc/esp32s3/clk.c#L290-L297) (`CONFIG_USJ_ENABLE_USB_SERIAL_JTAG=n`), application and bootloader logs, debugger-aware panic handling and core dumps. It enables encrypted NVS. These software settings leave ROM behavior and eFuses unchanged. The ordinary hardware build keeps Secure Boot and whole-flash encryption off for bring-up.

After supervised testing, review Espressif’s [Secure Boot v2](https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32s3/security/secure-boot-v2.html), [release flash encryption](https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32s3/security/flash-encryption.html) and [security workflow](https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32s3/security/security.html). On a sacrificial board, validate offline owner-controlled signing, per-device flash encryption, protected HMAC keys, restricted ROM download, disabled pad and USB JTAG, boot verification and recovery with a signed update. Check the eFuse allocation and read-protection ordering before Secure Boot locks future changes. Secure first boot can permanently program eFuses. Rehearse encrypted updates and certificate renewal before approving this step. No command in this guide flashes or burns a device.
