# ESPKM

Passkey-gated USB HID hardware unlocker and isolated absolute pointer for headless Macs, running natively on a **Seeed Studio XIAO ESP32S3** with built-in Wi-Fi, native Tailscale (MicroLink), and Let's Encrypt HTTPS.

Broken out from [BrennerSpear/pikm](https://github.com/BrennerSpear/pikm) as the standalone ESP32-S3 hardware track.

## Repository Layout

- `esp32/` — ESP-IDF v5.5.7 firmware, WebAuthn PRF verification, encrypted NVS vault, TinyUSB composite Boot Keyboard + Absolute Pointer, embedded phone UI, provisioning tools, and QEMU/host tests. See [`esp32/README.md`](esp32/README.md) and [`esp32/BRINGUP_SMOKE_TEST.md`](esp32/BRINGUP_SMOKE_TEST.md).
- `case-esp32/` — 48 mm rounded 12-sided Dodeca 3D-printable enclosure for the Seeed XIAO ESP32S3, parametric CAD scripts, mesh/STEP verification, and STL exports. See [`case-esp32/README.md`](case-esp32/README.md).
- `mac/` — Optional macOS LaunchAgent (`pikm-state-agent.py`) that reports live screen-lock state (`locked` / `unlocked`) to `:8443/state` so ESPKM refuses to type passwords into an already-unlocked desktop.
- `docs/esp32-pipeline.md` & `scripts/esp32-gate.sh` — Verification contract and automated gate runner.

## License

MIT — see [`LICENSE`](LICENSE).
